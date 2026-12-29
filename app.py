from flask import (
    Flask, render_template, request, redirect, url_for, Response, flash,
    get_flashed_messages, abort,
    session, send_from_directory
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, or_, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
import calendar
import csv
import hashlib
import hmac
import io
import json
import math
import os
import random
import re
import secrets
import sqlite3
import string
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlparse
from xml.sax.saxutils import escape
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash, generate_password_hash
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

app = Flask(__name__)
if os.environ.get('TRUST_PROXY_HEADERS', '0').lower() in {'1', 'true', 'yes'}:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_host=1, x_proto=1)
configured_secret_key = os.environ.get('FLASK_SECRET_KEY')
if os.environ.get('APP_ENV', 'development').lower() == 'production' and not configured_secret_key:
    raise RuntimeError("FLASK_SECRET_KEY must be configured in production.")
app.secret_key = configured_secret_key or secrets.token_hex(32)
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
if os.environ.get('SESSION_COOKIE_SECURE', '0').lower() in {'1', 'true', 'yes'}:
    app.config['SESSION_COOKIE_SECURE'] = True

os.makedirs('instance', exist_ok=True)
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get(
    'DATABASE_URL',
    'sqlite:///club.db'
)
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['MAX_CONTENT_LENGTH'] = 10 * 1024 * 1024
db = SQLAlchemy(app)

LEGACY_UPLOAD_FOLDER = 'static/uploads'
UPLOAD_FOLDER = 'instance/uploads'
ALLOWED_EXTENSIONS = {'pdf', 'png', 'jpg', 'jpeg'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

MAX_PASSWORD_LENGTH = 256


def password_session_signature(password_hash):
    key = app.secret_key
    if isinstance(key, str):
        key = key.encode('utf-8')
    return hmac.new(
        key, str(password_hash).encode('utf-8'), hashlib.sha256
    ).hexdigest()


def is_same_origin(url):
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return False
    origin = f"{parsed.scheme}://{parsed.netloc}".lower()
    return origin == request.host_url.rstrip('/').lower()


@app.before_request
def enforce_security_and_session_state():
    if request.path.startswith('/static/uploads'):
        abort(404)

    if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        origin = request.headers.get('Origin')
        if origin is not None:
            if origin == 'null' or not is_same_origin(origin):
                app.logger.warning(
                    'Rejected cross-origin request: method=%s path=%s '
                    'origin=%s host_url=%s forwarded_host=%s '
                    'forwarded_proto=%s',
                    request.method,
                    request.path,
                    origin,
                    request.host_url,
                    request.headers.get('X-Forwarded-Host'),
                    request.headers.get('X-Forwarded-Proto')
                )
                abort(403)
        else:
            referer = request.headers.get('Referer')
            if referer and not is_same_origin(referer):
                abort(403)

    if 'user' in session:
        user = db.session.get(User, session.get('user'))
        if user is None:
            if User.query.limit(1).first() is not None:
                session.clear()
        else:
            if session.get('role') != user.role:
                session['role'] = user.role
            display_name = user.name or user.username.capitalize()
            if session.get('display_name') != display_name:
                session['display_name'] = display_name
            if not user.is_active:
                session.clear()
                return
            auth_signature = session.get('auth_sig')
            if auth_signature is not None and not hmac.compare_digest(
                str(auth_signature),
                password_session_signature(user.password_hash)
            ):
                session.clear()


@app.after_request
def add_security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'same-origin')
    response.headers.setdefault(
        'Permissions-Policy', 'camera=(), microphone=(), geolocation=()'
    )
    if not request.path.startswith('/static/'):
        response.headers.setdefault('Cache-Control', 'no-store')
    return response

PAYBILL_NUMBER = "123456"
MPESA_PAYMENT_METHODS = {'M-Pesa', 'M-Pesa Paybill'}

def display_payment_method(payment_method):
    return 'M-Pesa' if payment_method in MPESA_PAYMENT_METHODS else payment_method

ADJUSTMENT_REASON_CODES = {
    'COUNT_CORRECTION': 'Count correction',
    'DAMAGE': 'Damage',
    'THEFT': 'Theft / loss',
    'EXPIRY': 'Expiry',
    'OTHER': 'Other'
}

def item_unit_cost(item):
    """Return the item's current weighted-average cost as a finite Decimal."""
    if not item or item.unit_cost is None:
        return None
    try:
        cost = Decimal(str(item.unit_cost))
    except (InvalidOperation, ValueError):
        return None
    return cost if cost.is_finite() else None

def parse_quantity(value, allow_zero=False):
    try:
        quantity = Decimal(str(value)).quantize(
            Decimal('0.001'), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not quantity.is_finite() or quantity < 0:
        return None
    if quantity == 0 and not allow_zero:
        return None
    return quantity

def item_purchase_factor(item):
    try:
        factor = Decimal(str(item.units_per_purchase_unit or 1))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal('1')
    return factor if factor.is_finite() and factor > 0 else Decimal('1')

def quantity_to_base(quantity, item, uom='base'):
    if str(uom or 'base').lower() == 'purchase':
        return (quantity * item_purchase_factor(item)).quantize(
            Decimal('0.001'), rounding=ROUND_HALF_UP
        )
    return quantity

def movement_value(quantity, unit_cost):
    if unit_cost is None:
        return None
    return (
        Decimal(str(quantity)) * Decimal(str(unit_cost))
    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

def inventory_item_value(item):
    return movement_value(item.current_stock, item_unit_cost(item))

def record_stock_movement(
    item, movement_type, quantity, reference, unit_cost=None,
    balance_after=None, department_id=None, reason_code=None,
    expense_id=None, goods_receipt_id=None, location_id=None
):
    """Write one valued stock-ledger line with a cost snapshot and balance."""
    movement = StockMovement(
        item_id=item.id,
        movement_type=movement_type,
        quantity=quantity,
        unit_cost=unit_cost,
        total_value=movement_value(quantity, unit_cost),
        balance_after=balance_after,
        reference=reference,
        department_id=department_id,
        location_id=location_id or (item.location_id if item else None),
        reason_code=reason_code,
        expense_id=expense_id,
        goods_receipt_id=goods_receipt_id,
        movement_date=datetime.utcnow(),
        created_by=session.get('user')
    )
    db.session.add(movement)
    return movement

def clean_customer_name(value):
    """Strip the pax suffix that older bills baked into the customer name."""
    if not value:
        return value
    return re.sub(
        r'\s*\(\s*\d+\s*pax\s*\)\s*$', '', str(value), flags=re.IGNORECASE
    ).strip()

def log_audit_event(action, entity_type, entity_id, summary, details=None):
    """Queue an immutable control-trail entry on the current transaction."""
    detail_text = None
    if details is not None:
        try:
            detail_text = json.dumps(details, default=str, sort_keys=True)
        except (TypeError, ValueError):
            detail_text = json.dumps({'detail': str(details)})
    entry = AuditLog(
        actor=session.get('user') or 'system',
        action=str(action)[:60],
        entity_type=str(entity_type)[:60],
        entity_id=str(entity_id)[:80] if entity_id is not None else None,
        summary=str(summary)[:500],
        details=detail_text
    )
    db.session.add(entry)
    return entry

def unique_reference(prefix, model):
    while True:
        code = f"{prefix}-{datetime.now():%Y%m%d}-{secrets.token_hex(2).upper()}"
        if not model.query.filter_by(reference=code).first():
            return code

def serialize_stock_count(stock_count):
    return {
        'id': stock_count.id,
        'reference': stock_count.reference,
        'status': stock_count.status,
        'notes': stock_count.notes,
        'created_by': stock_count.created_by,
        'created_at': (
            stock_count.created_at.isoformat()
            if stock_count.created_at else None
        ),
        'approved_by': stock_count.approved_by,
        'approved_at': (
            stock_count.approved_at.isoformat()
            if stock_count.approved_at else None
        ),
        'rejected_by': stock_count.rejected_by,
        'rejected_at': (
            stock_count.rejected_at.isoformat()
            if stock_count.rejected_at else None
        ),
        'rejection_reason': stock_count.rejection_reason,
        'lines': [{
            'id': line.id,
            'item_id': line.item_id,
            'item': line.item.name if line.item else None,
            'unit_of_measure': (
                line.item.unit_of_measure if line.item else None
            ),
            'system_quantity': float(line.system_quantity),
            'counted_quantity': float(line.counted_quantity),
            'difference': float(line.difference),
            'unit_cost': (
                str(line.unit_cost) if line.unit_cost is not None else None
            ),
            'value_difference': (
                str(line.value_difference)
                if line.value_difference is not None else None
            ),
            'reason_code': line.reason_code,
            'note': line.note
        } for line in stock_count.lines]
    }

def serialize_supplier_return(record):
    return {
        'id': record.id,
        'reference': record.reference,
        'item_id': record.item_id,
        'item': record.item.name if record.item else None,
        'unit_of_measure': (
            record.item.unit_of_measure if record.item else None
        ),
        'supplier_id': record.supplier_id,
        'supplier': record.supplier.name if record.supplier else None,
        'quantity': float(record.quantity),
        'unit_cost': (
            str(record.unit_cost) if record.unit_cost is not None else None
        ),
        'total_value': (
            str(record.total_value) if record.total_value is not None else None
        ),
        'credit_note_ref': record.credit_note_ref,
        'reason': record.reason,
        'created_by': record.created_by,
        'created_at': (
            record.created_at.isoformat() if record.created_at else None
        )
    }


class User(db.Model):
    __tablename__ = 'users'
    username = db.Column(db.String(64), primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='cashier')
    is_active = db.Column(
        db.Boolean, nullable=False, default=True, server_default='1'
    )

class Service(db.Model):
    __tablename__ = 'services'
    name = db.Column(db.String(100), primary_key=True)
    price = db.Column(db.Float, nullable=False)
    account_number = db.Column(db.String(50), nullable=True)
    charge_per_guest = db.Column(
        db.Boolean, nullable=False, default=False, server_default='0'
    )

class Transaction(db.Model):
    __tablename__ = 'transactions'
    id = db.Column(db.String(32), primary_key=True)
    date = db.Column(db.String(30), nullable=False)
    customer_name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(100), nullable=False)
    pax = db.Column(db.Integer, nullable=False, default=1)
    guest_pax = db.Column(
        db.Integer, nullable=False, default=1, server_default='1'
    )
    amount = db.Column(db.String(32), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='Pending')
    payment_method = db.Column(db.String(30), nullable=False, default='Unpaid')
    reference = db.Column(db.String(50), nullable=False, default='Pending')
    account_number = db.Column(db.String(50), nullable=True)
    created_by = db.Column(db.String(64), nullable=True)
    confirmed_by = db.Column(db.String(64), nullable=True)
    voided_at = db.Column(db.DateTime, nullable=True)
    voided_by = db.Column(db.String(64), nullable=True)
    void_reason = db.Column(db.String(500), nullable=True)
    is_legacy = db.Column(db.Boolean, nullable=False, default=False, server_default='0')

    lines = db.relationship(
        'TransactionLine', back_populates='transaction',
        cascade='all, delete-orphan'
    )

    @property
    def customer_display(self):
        """The customer name without a pax suffix, for bills and receipts."""
        return clean_customer_name(self.customer_name)

class TransactionLine(db.Model):
    __tablename__ = 'transaction_lines'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    transaction_id = db.Column(
        db.String(32), db.ForeignKey('transactions.id'), nullable=False
    )
    line_no = db.Column(db.Integer, nullable=False, default=1)
    service_name = db.Column(db.String(100), nullable=False)
    inventory_item_id = db.Column(
        db.Integer, db.ForeignKey('inventory_items.id'), nullable=True
    )
    account_number = db.Column(db.String(50), nullable=True)
    quantity = db.Column(db.Integer, nullable=False, default=1)
    unit_price = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    amount = db.Column(db.Numeric(16, 2), nullable=False, default=0)

    transaction = db.relationship('Transaction', back_populates='lines')

class Expense(db.Model):
    __tablename__ = 'expenses'
    id = db.Column(db.String(32), primary_key=True)
    doc_type = db.Column(db.String(30), nullable=False, default='LPO')
    date_created = db.Column(db.String(30), nullable=False)
    caretaker_name = db.Column(db.String(100), nullable=False)
    item_description = db.Column(db.Text, nullable=False)
    estimated_amount = db.Column(db.String(32), nullable=False, default='0.00')
    actual_amount = db.Column(db.String(32), nullable=False, default='0.00')
    invoice_ref = db.Column(db.String(50), nullable=False, default='Pending')
    invoice_date = db.Column(db.String(30), nullable=True)
    due_date = db.Column(db.String(30), nullable=True)
    receipt_file = db.Column(db.String(255), nullable=False, default='N/A')
    receipt_note = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(30), nullable=False, default='Pending Purchase')
    logged_by = db.Column(db.String(64), nullable=True)
    fulfilled_by = db.Column(db.String(64), nullable=True)
    last_payment_date = db.Column(db.String(30), nullable=True)
    last_payment_by = db.Column(db.String(64), nullable=True)
    variance_type = db.Column(db.String(50), nullable=True)
    variance_amount = db.Column(db.String(32), nullable=True)
    audit_ref = db.Column(db.String(50), nullable=True)
    linked_transfer_id = db.Column(db.String(32), nullable=True)
    linked_asset_tracking_id = db.Column(db.Integer, nullable=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey('suppliers.id'), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=True)
    receipt_status = db.Column(db.String(30), nullable=False, default='NOT_REQUIRED')
    approved_by = db.Column(db.String(64), nullable=True)
    approved_at = db.Column(db.String(30), nullable=True)
    rejected_by = db.Column(db.String(64), nullable=True)
    rejection_reason = db.Column(db.String(500), nullable=True)

    supplier = db.relationship('Supplier')
    department = db.relationship('Department')
    lines = db.relationship(
        'ExpenseLine', back_populates='expense',
        cascade='all, delete-orphan', order_by='ExpenseLine.line_no'
    )
    receipts = db.relationship(
        'GoodsReceipt', back_populates='expense',
        cascade='all, delete-orphan', order_by='GoodsReceipt.received_at'
    )

class PaymentHistory(db.Model):
    __tablename__ = 'payment_history'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    expense_id = db.Column(db.String(32), db.ForeignKey('expenses.id'), nullable=False)
    amount = db.Column(db.String(32), nullable=False)
    date = db.Column(db.String(30), nullable=False)
    paid_by = db.Column(db.String(64), nullable=True)
    invoice_ref = db.Column(db.String(50), nullable=True)
    receipt_file = db.Column(db.String(255), nullable=True)
    receipt_note = db.Column(db.String(500), nullable=True)
    variance_reason = db.Column(db.String(500), nullable=True)

class Supplier(db.Model):
    __tablename__ = 'suppliers'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    contact_person = db.Column(db.String(120), nullable=True)
    phone = db.Column(db.String(40), nullable=True)
    email = db.Column(db.String(120), nullable=True)
    address = db.Column(db.String(255), nullable=True)
    is_active = db.Column(
        db.Boolean, nullable=False, default=True, server_default=db.true()
    )
    payment_terms_days = db.Column(db.Integer, nullable=False, default=30)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

class ExpenseLine(db.Model):
    __tablename__ = 'expense_lines'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    expense_id = db.Column(db.String(32), db.ForeignKey('expenses.id'), nullable=False)
    line_no = db.Column(db.Integer, nullable=False, default=1)
    inventory_item_id = db.Column(
        db.Integer, db.ForeignKey('inventory_items.id'), nullable=True
    )
    description = db.Column(db.String(500), nullable=False)
    category = db.Column(db.String(60), nullable=False, default='Services & Other')
    quantity_ordered = db.Column(db.Numeric(14, 3), nullable=False, default=1)
    unit_cost = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    line_total = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    quantity_received = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    quantity_rejected = db.Column(db.Numeric(14, 3), nullable=False, default=0)

    expense = db.relationship('Expense', back_populates='lines')
    inventory_item = db.relationship('InventoryItem')

class GoodsReceipt(db.Model):
    __tablename__ = 'goods_receipts'
    id = db.Column(db.String(32), primary_key=True)
    expense_id = db.Column(db.String(32), db.ForeignKey('expenses.id'), nullable=False)
    supplier_id = db.Column(db.Integer, db.ForeignKey('suppliers.id'), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=True)
    received_at = db.Column(db.DateTime, default=datetime.utcnow)
    received_by = db.Column(db.String(64), nullable=True)
    delivery_note_ref = db.Column(db.String(100), nullable=True)
    notes = db.Column(db.Text, nullable=True)

    expense = db.relationship('Expense', back_populates='receipts')
    supplier = db.relationship('Supplier')
    department = db.relationship('Department')
    lines = db.relationship(
        'GoodsReceiptLine', backref='receipt', cascade='all, delete-orphan'
    )

class GoodsReceiptLine(db.Model):
    __tablename__ = 'goods_receipt_lines'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    goods_receipt_id = db.Column(
        db.String(32), db.ForeignKey('goods_receipts.id'), nullable=False
    )
    expense_line_id = db.Column(
        db.Integer, db.ForeignKey('expense_lines.id'), nullable=False
    )
    inventory_item_id = db.Column(
        db.Integer, db.ForeignKey('inventory_items.id'), nullable=True
    )
    quantity_received = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    quantity_rejected = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    unit_cost = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    price_variance = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    variance_reason = db.Column(db.String(500), nullable=True)

    expense_line = db.relationship('ExpenseLine')
    inventory_item = db.relationship('InventoryItem')

class AssetTransfer(db.Model):
    __tablename__ = 'asset_transfers'
    id = db.Column(db.String(32), primary_key=True)
    date_sent = db.Column(db.String(30), nullable=False)
    origin = db.Column(db.String(100), nullable=False)
    destination = db.Column(db.String(100), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=True)
    requested_by = db.Column(db.String(100), nullable=False)
    approved_by = db.Column(db.String(64), nullable=True)
    custodian = db.Column(db.String(100), nullable=False)
    return_date = db.Column(db.String(30), nullable=True)
    status = db.Column(db.String(30), nullable=False, default='Active')
    discrepancy_notes = db.Column(db.Text, nullable=True, default='N/A')
    recovery_bill_id = db.Column(db.String(32), nullable=True)
    reconciled_by = db.Column(db.String(64), nullable=True)

    department = db.relationship('Department')

class TransferItem(db.Model):
    __tablename__ = 'transfer_items'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    transfer_id = db.Column(db.String(32), db.ForeignKey('asset_transfers.id'), nullable=False)
    item_id = db.Column(db.Integer, db.ForeignKey('inventory_items.id'), nullable=True)
    asset_tracking_id = db.Column(db.Integer, db.ForeignKey('asset_tracking.id'), nullable=True)
    name = db.Column(db.String(150), nullable=False)
    sent = db.Column(db.Numeric(14, 3), nullable=False, default=1)
    returned_good = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    damaged = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    missing = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    unit_cost_at_issue = db.Column(db.Numeric(10, 2), nullable=True)

    inventory_item = db.relationship('InventoryItem')
    asset_tracking = db.relationship('AssetTracking')

class Department(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)

    def __repr__(self):
        return f"<Department {self.name}>"

class AppSetting(db.Model):
    __tablename__ = 'app_settings'
    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.String(255), nullable=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_by = db.Column(db.String(64), nullable=True)

def get_setting(key, default=None):
    setting = db.session.get(AppSetting, key)
    return setting.value if setting and setting.value is not None else default

def set_setting(key, value, updated_by=None):
    setting = db.session.get(AppSetting, key)
    if not setting:
        setting = AppSetting(key=key)
        db.session.add(setting)
    setting.value = value
    setting.updated_by = updated_by
    setting.updated_at = datetime.utcnow()
    return setting

class InventoryLocation(db.Model):
    __tablename__ = 'inventory_locations'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    is_active = db.Column(
        db.Boolean, nullable=False, default=True, server_default=db.true()
    )

class InventoryItem(db.Model):
    __tablename__ = 'inventory_items'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)
    category = db.Column(db.String(50), nullable=False, default='Consumables')
    subcategory = db.Column(db.String(60), nullable=False, default='Other')
    unit_of_measure = db.Column(db.String(30), nullable=False, default='Units')
    purchase_unit = db.Column(db.String(30), nullable=False, default='Units')
    units_per_purchase_unit = db.Column(
        db.Numeric(14, 3), nullable=False, default=1
    )
    current_stock = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    reorder_level = db.Column(db.Numeric(14, 3), nullable=False, default=10)
    unit_cost = db.Column(db.Numeric(10, 2), nullable=True)
    billing_price = db.Column(db.Numeric(12, 2), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=True)
    preferred_supplier_id = db.Column(
        db.Integer, db.ForeignKey('suppliers.id'), nullable=True
    )
    location_id = db.Column(
        db.Integer, db.ForeignKey('inventory_locations.id'), nullable=True
    )
    is_consumable = db.Column(
        db.Boolean, nullable=False, default=True, server_default=db.true()
    )
    is_active = db.Column(
        db.Boolean, nullable=False, default=True, server_default=db.true()
    )

    department = db.relationship('Department', backref='inventory_items')
    preferred_supplier = db.relationship('Supplier')
    location = db.relationship('InventoryLocation')

    def __repr__(self):
        item_type = 'Consumable' if self.is_consumable else 'Asset'
        return f"<InventoryItem {self.name} ({item_type})>"

class InventoryImportBatch(db.Model):
    __tablename__ = 'inventory_import_batches'
    id = db.Column(db.String(32), primary_key=True)
    created_by = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    payload = db.Column(db.Text, nullable=False)

class StoreRequisition(db.Model):
    __tablename__ = 'store_requisitions'
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey('inventory_items.id'), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=False)
    location_id = db.Column(
        db.Integer, db.ForeignKey('inventory_locations.id'), nullable=True
    )
    quantity = db.Column(db.Numeric(14, 3), nullable=False)
    requester_name = db.Column(db.String(100), nullable=False)
    status = db.Column(db.String(30), default='PENDING')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    submitted_by = db.Column(db.String(64), nullable=True)
    issued_by = db.Column(db.String(64), nullable=True)
    issued_at = db.Column(db.DateTime, nullable=True)
    unit_cost_at_issue = db.Column(db.Numeric(10, 2), nullable=True)
    issued_value = db.Column(db.Numeric(16, 2), nullable=True)
    rejected_by = db.Column(db.String(64), nullable=True)
    rejection_reason = db.Column(db.String(500), nullable=True)

    item = db.relationship('InventoryItem')
    department = db.relationship('Department')
    location = db.relationship('InventoryLocation')

class AssetTracking(db.Model):
    __tablename__ = 'asset_tracking'
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey('inventory_items.id'), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=False)
    location_id = db.Column(
        db.Integer, db.ForeignKey('inventory_locations.id'), nullable=True
    )
    transfer_id = db.Column(db.String(32), db.ForeignKey('asset_transfers.id'), nullable=True)
    borrower_name = db.Column(db.String(100), nullable=False)
    quantity = db.Column(db.Numeric(14, 3), nullable=False)
    borrowed_at = db.Column(db.DateTime, default=datetime.utcnow)
    returned_at = db.Column(db.DateTime, nullable=True)
    status = db.Column(db.String(30), default='OUT')
    inspection_notes = db.Column(db.Text, nullable=True)
    recovery_triggered = db.Column(db.Boolean, default=False)
    issued_by = db.Column(db.String(64), nullable=True)
    returned_by = db.Column(db.String(64), nullable=True)
    unit_cost_at_issue = db.Column(db.Numeric(10, 2), nullable=True)
    recovery_expense_id = db.Column(db.String(32), nullable=True, unique=True)

    item = db.relationship('InventoryItem')
    department = db.relationship('Department')
    location = db.relationship('InventoryLocation')
    transfer = db.relationship('AssetTransfer')

class StockMovement(db.Model):
    __tablename__ = 'stock_movements'
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey('inventory_items.id'), nullable=False)
    movement_type = db.Column(db.String(20), nullable=False)
    quantity = db.Column(db.Numeric(14, 3), nullable=False)
    unit_cost = db.Column(db.Numeric(10, 2), nullable=True)
    total_value = db.Column(db.Numeric(16, 2), nullable=True)
    balance_after = db.Column(db.Numeric(14, 3), nullable=True)
    reference = db.Column(db.String(100), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=True)
    location_id = db.Column(
        db.Integer, db.ForeignKey('inventory_locations.id'), nullable=True
    )
    reason_code = db.Column(db.String(30), nullable=True)
    expense_id = db.Column(db.String(32), db.ForeignKey('expenses.id'), nullable=True)
    goods_receipt_id = db.Column(
        db.String(32), db.ForeignKey('goods_receipts.id'), nullable=True
    )
    movement_date = db.Column(db.DateTime, default=datetime.utcnow, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    created_by = db.Column(db.String(64), nullable=True)

    item = db.relationship('InventoryItem', backref='movements')
    department = db.relationship('Department')
    expense = db.relationship('Expense')
    goods_receipt = db.relationship('GoodsReceipt')
    location = db.relationship('InventoryLocation')

class AuditLog(db.Model):
    __tablename__ = 'audit_logs'
    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(
        db.DateTime, default=datetime.utcnow, nullable=False, index=True
    )
    actor = db.Column(db.String(64), nullable=True)
    action = db.Column(db.String(60), nullable=False, index=True)
    entity_type = db.Column(db.String(60), nullable=False, index=True)
    entity_id = db.Column(db.String(80), nullable=True)
    summary = db.Column(db.String(500), nullable=False)
    details = db.Column(db.Text, nullable=True)

class StockCount(db.Model):
    __tablename__ = 'stock_counts'
    id = db.Column(db.Integer, primary_key=True)
    reference = db.Column(db.String(40), unique=True, nullable=False)
    status = db.Column(
        db.String(20), nullable=False, default='PENDING', index=True
    )
    notes = db.Column(db.String(500), nullable=True)
    created_by = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    approved_by = db.Column(db.String(64), nullable=True)
    approved_at = db.Column(db.DateTime, nullable=True)
    rejected_by = db.Column(db.String(64), nullable=True)
    rejected_at = db.Column(db.DateTime, nullable=True)
    rejection_reason = db.Column(db.String(500), nullable=True)

    lines = db.relationship(
        'StockCountLine', back_populates='stock_count',
        cascade='all, delete-orphan', order_by='StockCountLine.id'
    )

class StockCountLine(db.Model):
    __tablename__ = 'stock_count_lines'
    id = db.Column(db.Integer, primary_key=True)
    stock_count_id = db.Column(
        db.Integer, db.ForeignKey('stock_counts.id'), nullable=False
    )
    item_id = db.Column(
        db.Integer, db.ForeignKey('inventory_items.id'), nullable=False
    )
    system_quantity = db.Column(db.Numeric(14, 3), nullable=False)
    counted_quantity = db.Column(db.Numeric(14, 3), nullable=False)
    difference = db.Column(db.Numeric(14, 3), nullable=False)
    unit_cost = db.Column(db.Numeric(10, 2), nullable=True)
    value_difference = db.Column(db.Numeric(16, 2), nullable=True)
    reason_code = db.Column(db.String(30), nullable=False, default='COUNT_CORRECTION')
    note = db.Column(db.String(500), nullable=True)

    stock_count = db.relationship('StockCount', back_populates='lines')
    item = db.relationship('InventoryItem')

class SupplierReturn(db.Model):
    __tablename__ = 'supplier_returns'
    id = db.Column(db.Integer, primary_key=True)
    reference = db.Column(db.String(40), unique=True, nullable=False)
    item_id = db.Column(
        db.Integer, db.ForeignKey('inventory_items.id'), nullable=False
    )
    supplier_id = db.Column(
        db.Integer, db.ForeignKey('suppliers.id'), nullable=True
    )
    quantity = db.Column(db.Numeric(14, 3), nullable=False)
    unit_cost = db.Column(db.Numeric(10, 2), nullable=True)
    total_value = db.Column(db.Numeric(16, 2), nullable=True)
    credit_note_ref = db.Column(db.String(100), nullable=True)
    reason = db.Column(db.String(500), nullable=False)
    created_by = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    item = db.relationship('InventoryItem')
    supplier = db.relationship('Supplier')

class MpesaStatementLine(db.Model):
    __tablename__ = 'mpesa_statement_lines'
    id = db.Column(db.Integer, primary_key=True)
    reference = db.Column(db.String(30), unique=True, nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    paid_at = db.Column(db.String(30), nullable=True)
    payer_name = db.Column(db.String(120), nullable=True)
    account_number = db.Column(db.String(50), nullable=True)
    matched_transaction_id = db.Column(
        db.String(32), db.ForeignKey('transactions.id'), nullable=True, unique=True
    )
    matched_by = db.Column(db.String(64), nullable=True)
    matched_at = db.Column(db.DateTime, nullable=True)
    imported_by = db.Column(db.String(64), nullable=True)
    imported_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    transaction = db.relationship('Transaction')

class FixedAsset(db.Model):
    __tablename__ = 'fixed_assets'
    id = db.Column(db.Integer, primary_key=True)
    asset_tag = db.Column(db.String(32), unique=True, nullable=False)
    name = db.Column(db.String(150), nullable=False)
    category = db.Column(db.String(60), nullable=False, default='Other')
    subcategory = db.Column(db.String(60), nullable=True)
    description = db.Column(db.String(500), nullable=True)
    serial_number = db.Column(db.String(120), nullable=True)
    inventory_item_id = db.Column(
        db.Integer, db.ForeignKey('inventory_items.id'), nullable=True
    )
    supplier_id = db.Column(db.Integer, db.ForeignKey('suppliers.id'), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=True)
    location = db.Column(db.String(120), nullable=True)
    custodian = db.Column(db.String(120), nullable=True)
    acquisition_date = db.Column(db.Date, nullable=False)
    acquisition_cost = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    quantity = db.Column(db.Numeric(14, 3), nullable=False, default=1)
    salvage_value = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    useful_life_months = db.Column(db.Integer, nullable=False, default=60)
    depreciation_method = db.Column(
        db.String(30), nullable=False, default='STRAIGHT_LINE'
    )
    accumulated_depreciation = db.Column(
        db.Numeric(16, 2), nullable=False, default=0
    )
    last_depreciated_period = db.Column(db.String(7), nullable=True)
    status = db.Column(db.String(30), nullable=False, default='IN_USE')
    disposal_date = db.Column(db.Date, nullable=True)
    disposal_proceeds = db.Column(db.Numeric(16, 2), nullable=True)
    disposal_reason = db.Column(db.String(500), nullable=True)
    gain_loss_on_disposal = db.Column(db.Numeric(16, 2), nullable=True)
    asset_tracking_id = db.Column(
        db.Integer, db.ForeignKey('asset_tracking.id'), nullable=True
    )
    transfer_item_id = db.Column(
        db.Integer, db.ForeignKey('transfer_items.id'), nullable=True
    )
    is_capitalized = db.Column(
        db.Boolean, nullable=False, default=True, server_default=db.true()
    )
    capitalized_at = db.Column(db.DateTime, default=datetime.utcnow)
    decapitalized_at = db.Column(db.DateTime, nullable=True)
    recovery_basis = db.Column(db.Numeric(16, 2), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    created_by = db.Column(db.String(64), nullable=True)

    inventory_item = db.relationship('InventoryItem')
    supplier = db.relationship('Supplier')
    department = db.relationship('Department')
    asset_tracking = db.relationship('AssetTracking')
    transfer_item = db.relationship('TransferItem')
    depreciation_entries = db.relationship(
        'DepreciationEntry', back_populates='fixed_asset',
        cascade='all, delete-orphan', order_by='DepreciationEntry.period'
    )

    @property
    def depreciable_base(self):
        cost = Decimal(str(self.acquisition_cost or 0))
        salvage = Decimal(str(self.salvage_value or 0))
        return max(cost - salvage, Decimal('0.00'))

    @property
    def monthly_depreciation(self):
        if not self.useful_life_months or self.useful_life_months <= 0:
            return Decimal('0.00')
        return (
            self.depreciable_base / Decimal(self.useful_life_months)
        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    @property
    def net_book_value(self):
        if not self.is_capitalized or self.status in {'DISPOSED', 'LOST'}:
            return Decimal('0.00')
        cost = Decimal(str(self.acquisition_cost or 0))
        accumulated = Decimal(str(self.accumulated_depreciation or 0))
        salvage = Decimal(str(self.salvage_value or 0))
        return max(cost - accumulated, salvage, Decimal('0.00'))

class DepreciationEntry(db.Model):
    __tablename__ = 'depreciation_entries'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    fixed_asset_id = db.Column(
        db.Integer, db.ForeignKey('fixed_assets.id'), nullable=False
    )
    period = db.Column(db.String(7), nullable=False)
    amount = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    accumulated_after = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    created_by = db.Column(db.String(64), nullable=True)

    fixed_asset = db.relationship('FixedAsset', back_populates='depreciation_entries')

    __table_args__ = (
        db.UniqueConstraint(
            'fixed_asset_id', 'period',
            name='uq_depreciation_asset_period'
        ),
    )

class RecoveryReceivable(db.Model):
    __tablename__ = 'recovery_receivables'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    reference = db.Column(db.String(32), unique=True, nullable=False)
    asset_tracking_id = db.Column(
        db.Integer, db.ForeignKey('asset_tracking.id'), nullable=True
    )
    transfer_id = db.Column(
        db.String(32), db.ForeignKey('asset_transfers.id'), nullable=True
    )
    transfer_item_id = db.Column(
        db.Integer, db.ForeignKey('transfer_items.id'), nullable=True
    )
    fixed_asset_id = db.Column(
        db.Integer, db.ForeignKey('fixed_assets.id'), nullable=True
    )
    legacy_expense_id = db.Column(
        db.String(32), db.ForeignKey('expenses.id'), nullable=True, unique=True
    )
    borrower_name = db.Column(db.String(120), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=True)
    description = db.Column(db.String(500), nullable=False)
    basis = db.Column(db.String(30), nullable=False, default='ISSUE_COST')
    amount = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    amount_settled = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    issue_date = db.Column(db.Date, nullable=False)
    due_date = db.Column(db.Date, nullable=True)
    status = db.Column(db.String(30), nullable=False, default='OPEN')
    notes = db.Column(db.String(500), nullable=True)
    written_off_at = db.Column(db.DateTime, nullable=True)
    written_off_by = db.Column(db.String(64), nullable=True)
    write_off_reason = db.Column(db.String(500), nullable=True)
    created_by = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    asset_tracking = db.relationship('AssetTracking')
    transfer = db.relationship('AssetTransfer')
    transfer_item = db.relationship('TransferItem')
    fixed_asset = db.relationship('FixedAsset')
    legacy_expense = db.relationship('Expense')
    department = db.relationship('Department')
    settlements = db.relationship(
        'RecoverySettlement', back_populates='receivable',
        cascade='all, delete-orphan', order_by='RecoverySettlement.settled_on'
    )

    @property
    def balance(self):
        amount = Decimal(str(self.amount or 0))
        settled = Decimal(str(self.amount_settled or 0))
        return max(amount - settled, Decimal('0.00'))

    @property
    def is_overdue(self):
        return bool(
            self.status in {'OPEN', 'PARTIALLY_SETTLED'}
            and self.due_date and self.due_date < datetime.now().date()
        )

    __table_args__ = (
        db.UniqueConstraint(
            'asset_tracking_id', name='uq_recovery_asset_tracking'
        ),
        db.UniqueConstraint('transfer_id', name='uq_recovery_transfer'),
    )

class RecoverySettlement(db.Model):
    __tablename__ = 'recovery_settlements'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    receivable_id = db.Column(
        db.Integer, db.ForeignKey('recovery_receivables.id'), nullable=False
    )
    amount = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    settled_on = db.Column(db.Date, nullable=False)
    method = db.Column(db.String(30), nullable=False, default='CASH')
    reference = db.Column(db.String(100), nullable=True)
    notes = db.Column(db.String(500), nullable=True)
    recorded_by = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    receivable = db.relationship(
        'RecoveryReceivable', back_populates='settlements'
    )

INVENTORY_CATEGORIES = {
    'Housekeeping': (
        'Cleaning Supplies', 'Paper & Tissue', 'Laundry & Linen',
        'Waste & Hygiene', 'Other'
    ),
    'Food & Beverage': (
        'Bar Beverages', 'Kitchen Supplies', 'Food Ingredients',
        'Service Disposables', 'Other'
    ),
    'Maintenance & Engineering': (
        'Electrical', 'Plumbing', 'Building & Carpentry', 'Paint & Hardware',
        'Tools', 'Other'
    ),
    'Events & Banqueting': (
        'Tableware', 'Event Furniture', 'Decor', 'Audio-Visual Equipment',
        'Other'
    ),
    'Sports & Recreation': (
        'Sports Equipment', 'Pool Supplies', 'Grounds & Landscaping', 'Other'
    ),
    'Office & Administration': (
        'Stationery', 'Printing', 'IT Accessories', 'Other'
    ),
    'Safety & Security': (
        'Personal Protective Equipment', 'First Aid', 'Fire Safety',
        'Security Equipment', 'Other'
    ),
    'Furniture & Appliances': (
        'Furniture', 'Kitchen Appliances', 'Other Equipment', 'Other'
    )
}

PROCUREMENT_CATEGORIES = tuple(INVENTORY_CATEGORIES.keys()) + ('Services & Other',)
FIXED_ASSET_CATEGORIES = tuple(INVENTORY_CATEGORIES.keys()) + ('Other',)
FIXED_ASSET_DEFAULT_LIVES = {
    'Housekeeping': 60,
    'Food & Beverage': 60,
    'Maintenance & Engineering': 60,
    'Events & Banqueting': 60,
    'Sports & Recreation': 60,
    'Office & Administration': 36,
    'Safety & Security': 36,
    'Furniture & Appliances': 120,
    'Other': 60
}
DEPRECIABLE_STATUSES = {'IN_USE', 'IN_STORE', 'UNDER_REPAIR'}
FIXED_ASSET_STATUSES = {
    'IN_USE', 'IN_STORE', 'UNDER_REPAIR', 'DISPOSED', 'LOST'
}
try:
    FIXED_ASSET_CAPITALIZATION_THRESHOLD = Decimal(
        os.environ.get('FIXED_ASSET_CAPITALIZATION_THRESHOLD', '0')
    )
except InvalidOperation:
    FIXED_ASSET_CAPITALIZATION_THRESHOLD = Decimal('0')
if not FIXED_ASSET_CAPITALIZATION_THRESHOLD.is_finite():
    FIXED_ASSET_CAPITALIZATION_THRESHOLD = Decimal('0')
RECOVERY_STATUSES = {'OPEN', 'PARTIALLY_SETTLED', 'SETTLED', 'WRITTEN_OFF'}
RECOVERY_BASIS = {'NBV', 'ISSUE_COST', 'REPLACEMENT', 'AGREED'}
RECOVERY_SETTLEMENT_METHODS = {
    'CASH', 'MPESA', 'BANK', 'PAYROLL', 'OTHER'
}

class Staff(db.Model):
    __tablename__ = 'staff'
    id = db.Column(db.String(32), primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    department = db.Column(db.String(100), nullable=False)

class Attendance(db.Model):
    __tablename__ = 'attendance'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    date = db.Column(db.String(20), nullable=False)
    staff_id = db.Column(db.String(32), db.ForeignKey('staff.id'), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='PRESENT')
    hours_worked = db.Column(db.Float, nullable=False, default=8.0)
    is_off_day_work = db.Column(db.Boolean, nullable=False, default=False)
    is_holiday_work = db.Column(db.Boolean, nullable=False, default=False)
    notes = db.Column(db.Text, nullable=True)

def backfill_fixed_assets():
    """Create asset records for dispatches that never got one.

    Covers items still out, items already returned, and items recorded as
    damaged or lost, so the register is complete and a recovery can price an
    item at what it was worth rather than what it cost.
    """
    existing_tags = {asset.asset_tag for asset in FixedAsset.query.all()}
    linked_tracking_ids = {
        asset.asset_tracking_id
        for asset in FixedAsset.query.filter(
            FixedAsset.asset_tracking_id.isnot(None)
        ).all()
    }
    today = datetime.now().date()
    tag_sequence = 1
    created = 0
    for tracking in AssetTracking.query.all():
        if tracking.id in linked_tracking_ids:
            continue
        item = tracking.item
        if not item:
            continue
        cost = (
            Decimal(str(tracking.unit_cost_at_issue))
            if tracking.unit_cost_at_issue is not None
            else item_unit_cost(item)
        )
        if cost is None or not cost.is_finite() or cost <= 0:
            continue
        total_cost = (cost * tracking.quantity).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
        if (
            total_cost <= 0
            or total_cost < FIXED_ASSET_CAPITALIZATION_THRESHOLD
        ):
            continue

        transfer_line = TransferItem.query.filter_by(
            asset_tracking_id=tracking.id
        ).first()
        transfer = (
            db.session.get(AssetTransfer, tracking.transfer_id)
            if tracking.transfer_id else None
        )
        acquisition_date = None
        if tracking.borrowed_at:
            acquisition_date = tracking.borrowed_at.date()
        elif transfer and transfer.date_sent:
            try:
                acquisition_date = datetime.strptime(
                    transfer.date_sent[:10], '%Y-%m-%d'
                ).date()
            except ValueError:
                acquisition_date = None
        acquisition_date = acquisition_date or today

        while f"FA{tag_sequence:05d}" in existing_tags:
            tag_sequence += 1
        asset_tag = f"FA{tag_sequence:05d}"
        existing_tags.add(asset_tag)
        category = (
            item.category
            if item.category in FIXED_ASSET_CATEGORIES else 'Other'
        )
        useful_life = FIXED_ASSET_DEFAULT_LIVES.get(category, 60)
        asset = FixedAsset(
            asset_tag=asset_tag,
            name=item.name,
            category=category,
            subcategory=item.subcategory,
            inventory_item_id=item.id,
            department_id=tracking.department_id,
            custodian=tracking.borrower_name,
            acquisition_date=acquisition_date,
            acquisition_cost=total_cost,
            quantity=tracking.quantity,
            salvage_value=Decimal('0.00'),
            useful_life_months=useful_life,
            depreciation_method='STRAIGHT_LINE',
            accumulated_depreciation=Decimal('0.00'),
            status='IN_USE',
            is_capitalized=True,
            capitalized_at=tracking.borrowed_at or datetime.utcnow(),
            asset_tracking_id=tracking.id,
            transfer_item_id=transfer_line.id if transfer_line else None,
            created_by='system-backfill'
        )

        # Bring the book value up to date so a recovery charges what the item
        # is worth now. Depreciation starts the month after acquisition.
        months = max(
            0,
            (today.year - acquisition_date.year) * 12
            + (today.month - acquisition_date.month) - 1
        )
        months = min(months, useful_life)
        if months:
            amount = min(
                asset.monthly_depreciation * months, asset.depreciable_base
            )
            if amount > 0:
                asset.accumulated_depreciation = amount
                last_index = acquisition_date.month - 1 + months
                asset.last_depreciated_period = (
                    f"{acquisition_date.year + last_index // 12:04d}-"
                    f"{last_index % 12 + 1:02d}"
                )

        returned_at = (
            tracking.returned_at or tracking.borrowed_at or datetime.utcnow()
        )
        if tracking.status == 'DAMAGED_LOST':
            quantity = Decimal(str(asset.quantity or 1))
            affected = (
                Decimal(str(transfer_line.damaged))
                + Decimal(str(transfer_line.missing))
                if transfer_line else quantity
            )
            if affected > 0:
                asset.recovery_basis = (
                    asset.net_book_value / quantity * affected
                ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            asset.status = 'LOST'
            asset.is_capitalized = False
            asset.decapitalized_at = returned_at
        elif tracking.status != 'OUT':
            asset.status = 'IN_STORE'
            asset.is_capitalized = False
            asset.decapitalized_at = returned_at

        db.session.add(asset)
        linked_tracking_ids.add(tracking.id)
        created += 1
    return created

def init_db():
    with app.app_context():
        db.create_all()
        migrations = {
            'users': {
                'is_active': 'BOOLEAN NOT NULL DEFAULT 1'
            },
            'inventory_items': {
                'is_consumable': 'BOOLEAN NOT NULL DEFAULT TRUE',
                'subcategory': "VARCHAR(60) NOT NULL DEFAULT 'Other'",
                'purchase_unit': "VARCHAR(30) NOT NULL DEFAULT 'Units'",
                'units_per_purchase_unit': 'NUMERIC(14, 3) NOT NULL DEFAULT 1',
                'is_active': 'BOOLEAN NOT NULL DEFAULT TRUE',
                'preferred_supplier_id': 'INTEGER',
                'location_id': 'INTEGER',
                'billing_price': 'NUMERIC(12, 2)'
            },
            'payment_history': {
                'invoice_ref': 'VARCHAR(50)',
                'receipt_file': 'VARCHAR(255)',
                'receipt_note': 'VARCHAR(500)',
                'variance_reason': 'VARCHAR(500)'
            },
            'suppliers': {
                'payment_terms_days': 'INTEGER NOT NULL DEFAULT 30'
            },
            'services': {
                'account_number': 'VARCHAR(50)',
                'charge_per_guest': 'BOOLEAN NOT NULL DEFAULT 0'
            },
            'transactions': {
                'account_number': 'VARCHAR(50)',
                'guest_pax': 'INTEGER NOT NULL DEFAULT 1',
                'voided_at': 'DATETIME',
                'voided_by': 'VARCHAR(64)',
                'void_reason': 'VARCHAR(500)',
                'is_legacy': 'BOOLEAN NOT NULL DEFAULT 0'
            },
            'transaction_lines': {
                'inventory_item_id': 'INTEGER'
            },
            'store_requisitions': {
                'submitted_by': 'VARCHAR(64)',
                'issued_by': 'VARCHAR(64)',
                'issued_at': 'DATETIME',
                'location_id': 'INTEGER',
                'unit_cost_at_issue': 'NUMERIC(10, 2)',
                'issued_value': 'NUMERIC(16, 2)',
                'rejected_by': 'VARCHAR(64)',
                'rejection_reason': 'VARCHAR(500)'
            },
            'asset_tracking': {
                'issued_by': 'VARCHAR(64)',
                'returned_by': 'VARCHAR(64)',
                'transfer_id': 'VARCHAR(32)',
                'location_id': 'INTEGER',
                'unit_cost_at_issue': 'NUMERIC(10, 2)',
                'recovery_expense_id': 'VARCHAR(32)'
            },
            'asset_transfers': {
                'department_id': 'INTEGER',
                'reconciled_by': 'VARCHAR(64)'
            },
            'transfer_items': {
                'item_id': 'INTEGER',
                'asset_tracking_id': 'INTEGER',
                'unit_cost_at_issue': 'NUMERIC(10, 2)'
            },
            'expenses': {
                'linked_asset_tracking_id': 'INTEGER',
                'supplier_id': 'INTEGER',
                'department_id': 'INTEGER',
                'receipt_status': "VARCHAR(30) NOT NULL DEFAULT 'NOT_REQUIRED'",
                'invoice_date': 'VARCHAR(30)',
                'due_date': 'VARCHAR(30)',
                'approved_by': 'VARCHAR(64)',
                'approved_at': 'VARCHAR(30)',
                'rejected_by': 'VARCHAR(64)',
                'rejection_reason': 'VARCHAR(500)'
            },
            'fixed_assets': {
                'asset_tracking_id': 'INTEGER',
                'transfer_item_id': 'INTEGER',
                'is_capitalized': 'BOOLEAN NOT NULL DEFAULT TRUE',
                'capitalized_at': 'DATETIME',
                'decapitalized_at': 'DATETIME',
                'recovery_basis': 'NUMERIC(16, 2)'
            },
            'stock_movements': {
                'created_by': 'VARCHAR(64)',
                'unit_cost': 'NUMERIC(10, 2)',
                'total_value': 'NUMERIC(16, 2)',
                'balance_after': 'INTEGER',
                'movement_date': 'DATETIME',
                'reason_code': 'VARCHAR(30)',
                'location_id': 'INTEGER',
                'expense_id': 'VARCHAR(32)',
                'goods_receipt_id': 'VARCHAR(32)'
            }
        }
        pending_columns = {}
        with db.engine.connect() as connection:
            for table, columns in migrations.items():
                existing_columns = {
                    column['name']
                    for column in inspect(connection).get_columns(table)
                }
                missing = [
                    column for column in columns
                    if column not in existing_columns
                ]
                if missing:
                    pending_columns[table] = missing
        if pending_columns:
            backup_path = backup_sqlite_database('before-migration')
            if backup_path:
                app.logger.info('Database backup created at %s', backup_path)
        with db.engine.begin() as connection:
            for table, columns in migrations.items():
                existing_columns = {
                    column['name']
                    for column in inspect(connection).get_columns(table)
                }
                for column, definition in columns.items():
                    if column not in existing_columns:
                        connection.exec_driver_sql(
                            f'ALTER TABLE {table} ADD COLUMN {column} {definition}'
                        )
            duplicate_attendance = connection.exec_driver_sql(
                'SELECT 1 FROM attendance GROUP BY date, staff_id '
                'HAVING COUNT(*) > 1 LIMIT 1'
            ).first()
            if duplicate_attendance:
                app.logger.warning(
                    'Attendance uniqueness index was not created because '
                    'duplicate date/staff records already exist.'
                )
            else:
                connection.exec_driver_sql(
                    'CREATE UNIQUE INDEX IF NOT EXISTS uq_attendance_date_staff '
                    'ON attendance (date, staff_id)'
                )
            connection.exec_driver_sql(
                'CREATE UNIQUE INDEX IF NOT EXISTS uq_fixed_asset_tracking '
                'ON fixed_assets (asset_tracking_id) '
                'WHERE asset_tracking_id IS NOT NULL'
            )
            connection.exec_driver_sql(
                'CREATE UNIQUE INDEX IF NOT EXISTS uq_fixed_asset_transfer_item '
                'ON fixed_assets (transfer_item_id) '
                'WHERE transfer_item_id IS NOT NULL'
            )
            try:
                connection.exec_driver_sql(
                    'CREATE UNIQUE INDEX IF NOT EXISTS uq_service_account_number '
                    'ON services (account_number) '
                    "WHERE account_number IS NOT NULL AND account_number != ''"
                )
            except SQLAlchemyError:
                app.logger.warning(
                    'Service account-number index was not created because '
                    'duplicate account numbers already exist.'
                )
        legacy_backfill = Transaction.query.filter(
            Transaction.is_legacy.is_(False),
            Transaction.customer_name.like('% (Legacy)')
        ).all()
        for legacy in legacy_backfill:
            legacy.is_legacy = True
        if legacy_backfill:
            db.session.commit()

        default_location = InventoryLocation.query.filter_by(
            name='Main Store'
        ).first()
        if not default_location:
            default_location = InventoryLocation(name='Main Store')
            db.session.add(default_location)
            db.session.commit()

        # Phase 1 backfill: give legacy records a usable cost/value snapshot and
        # move date. Historical balances are left null because they cannot be
        # reconstructed reliably from the old quantity-only ledger.
        try:
            for movement in StockMovement.query.filter(
                StockMovement.unit_cost.is_(None)
            ).all():
                if movement.movement_date is None:
                    movement.movement_date = movement.created_at or datetime.utcnow()
                cost = item_unit_cost(movement.item)
                if cost is not None:
                    movement.unit_cost = cost
                    movement.total_value = movement_value(movement.quantity, cost)
            for requisition in StoreRequisition.query.filter_by(status='ISSUED').all():
                if requisition.issued_at is None:
                    requisition.issued_at = requisition.created_at or datetime.utcnow()
                if requisition.unit_cost_at_issue is None:
                    cost = item_unit_cost(requisition.item)
                    if cost is not None:
                        requisition.unit_cost_at_issue = cost
                        requisition.issued_value = movement_value(
                            requisition.quantity, cost
                        )
            for tracking in AssetTracking.query.all():
                if tracking.unit_cost_at_issue is None:
                    tracking.unit_cost_at_issue = item_unit_cost(tracking.item)
            for line in TransferItem.query.all():
                if line.unit_cost_at_issue is None:
                    line.unit_cost_at_issue = item_unit_cost(line.inventory_item)
            for transfer in AssetTransfer.query.filter(
                AssetTransfer.department_id.is_(None)
            ).all():
                destination = (transfer.destination or '').strip().lower()
                if not destination:
                    continue
                department = Department.query.filter(
                    db.func.lower(Department.name) == destination
                ).first()
                if department:
                    transfer.department_id = department.id
            # Legacy LPOs had a free-text description and a single amount. Give
            # them one line so receipts, matching, and category reporting work.
            for expense in Expense.query.filter(
                Expense.doc_type.in_({'LPO', 'Bill'})
            ).all():
                if ExpenseLine.query.filter_by(expense_id=expense.id).first():
                    continue
                try:
                    amount = Decimal(expense.estimated_amount)
                except (InvalidOperation, TypeError):
                    amount = Decimal('0.00')
                if not amount.is_finite() or amount < 0:
                    amount = Decimal('0.00')
                description = (expense.item_description or 'Legacy procurement line')[:500]
                db.session.add(ExpenseLine(
                    expense_id=expense.id,
                    line_no=1,
                    description=description,
                    category='General',
                    quantity_ordered=1,
                    unit_cost=amount,
                    line_total=amount
                ))
                expense.receipt_status = 'NOT_REQUIRED'
            # Legacy recoveries were stored as Recovery expenses. Move them into
            # the receivable register while retaining the original expense link.
            legacy_sequence = 1
            existing_references = {
                receivable.reference
                for receivable in RecoveryReceivable.query.all()
            }
            for expense in Expense.query.filter_by(doc_type='Recovery').all():
                if RecoveryReceivable.query.filter_by(
                    legacy_expense_id=expense.id
                ).first():
                    continue
                while f"RCV{legacy_sequence:05d}" in existing_references:
                    legacy_sequence += 1
                reference = f"RCV{legacy_sequence:05d}"
                existing_references.add(reference)
                try:
                    amount = Decimal(expense.estimated_amount)
                except (InvalidOperation, TypeError):
                    amount = Decimal('0.00')
                if not amount.is_finite() or amount < 0:
                    amount = Decimal('0.00')
                try:
                    settled = Decimal(expense.actual_amount)
                except (InvalidOperation, TypeError):
                    settled = Decimal('0.00')
                if not settled.is_finite() or settled < 0:
                    settled = Decimal('0.00')
                settled = min(settled, amount)
                issue_date = datetime.now().date()
                try:
                    issue_date = datetime.strptime(
                        (expense.date_created or '')[:10], '%Y-%m-%d'
                    ).date()
                except ValueError:
                    pass
                borrower = expense.caretaker_name or 'Unknown'
                department_id = expense.department_id
                if expense.linked_asset_tracking_id:
                    tracking = db.session.get(
                        AssetTracking, expense.linked_asset_tracking_id
                    )
                    if tracking:
                        borrower = tracking.borrower_name or borrower
                        department_id = tracking.department_id or department_id
                elif expense.linked_transfer_id:
                    transfer = db.session.get(
                        AssetTransfer, expense.linked_transfer_id
                    )
                    if transfer:
                        borrower = transfer.custodian or borrower
                        department_id = transfer.department_id or department_id
                if amount > 0 and settled >= amount:
                    legacy_status = 'SETTLED'
                elif settled > 0:
                    legacy_status = 'PARTIALLY_SETTLED'
                else:
                    legacy_status = 'OPEN'
                receivable = RecoveryReceivable(
                    reference=reference,
                    asset_tracking_id=expense.linked_asset_tracking_id,
                    transfer_id=expense.linked_transfer_id,
                    legacy_expense_id=expense.id,
                    borrower_name=borrower,
                    department_id=department_id,
                    description=(
                        expense.item_description or 'Legacy recovery'
                    )[:500],
                    basis='ISSUE_COST',
                    amount=amount,
                    amount_settled=settled,
                    issue_date=issue_date,
                    due_date=issue_date + timedelta(days=30),
                    status=legacy_status,
                    created_by=expense.logged_by
                )
                db.session.add(receivable)
                db.session.flush()
                if settled > 0:
                    db.session.add(RecoverySettlement(
                        receivable_id=receivable.id,
                        amount=settled,
                        settled_on=issue_date,
                        method='OTHER',
                        reference=expense.invoice_ref,
                        notes='Legacy recovery settlement migrated',
                        recorded_by=expense.fulfilled_by or expense.logged_by
                    ))
            backfill_fixed_assets()
            location_id = default_location.id
            for item in InventoryItem.query.filter(
                InventoryItem.location_id.is_(None)
            ).all():
                item.location_id = location_id
            for movement in StockMovement.query.filter(
                StockMovement.location_id.is_(None)
            ).all():
                movement.location_id = (
                    movement.item.location_id
                    if movement.item and movement.item.location_id
                    else location_id
                )
            for requisition in StoreRequisition.query.filter(
                StoreRequisition.location_id.is_(None)
            ).all():
                requisition.location_id = (
                    requisition.item.location_id
                    if requisition.item and requisition.item.location_id
                    else location_id
                )
            for tracking in AssetTracking.query.filter(
                AssetTracking.location_id.is_(None)
            ).all():
                tracking.location_id = (
                    tracking.item.location_id
                    if tracking.item and tracking.item.location_id
                    else location_id
                )
            for expense in Expense.query.filter(
                or_(
                    Expense.invoice_date.is_(None),
                    Expense.due_date.is_(None)
                )
            ).all():
                invoice_date = datetime.now().date()
                try:
                    invoice_date = datetime.strptime(
                        (expense.date_created or '')[:10], '%Y-%m-%d'
                    ).date()
                except ValueError:
                    pass
                terms = (
                    expense.supplier.payment_terms_days
                    if expense.supplier else 30
                )
                expense.invoice_date = invoice_date.isoformat()
                expense.due_date = (
                    invoice_date + timedelta(days=max(terms or 30, 0))
                ).isoformat()
            # Bills used to store the party size inside the customer name.
            for bill in Transaction.query.all():
                cleaned = clean_customer_name(bill.customer_name)
                if cleaned != bill.customer_name:
                    bill.customer_name = cleaned
            # A transfer whose recovery is already closed should not stay in
            # custody waiting for a reconciliation that can no longer happen.
            for receivable in RecoveryReceivable.query.filter(
                RecoveryReceivable.transfer_id.isnot(None),
                RecoveryReceivable.status.in_({'SETTLED', 'WRITTEN_OFF'})
            ).all():
                transfer = db.session.get(
                    AssetTransfer, receivable.transfer_id
                )
                if not transfer or transfer.status != 'Discrepancy':
                    continue
                transfer.status = (
                    'Resolved & Paid'
                    if receivable.status == 'SETTLED' else 'Resolved'
                )
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("Failed to backfill inventory accounting fields")
        # Seed default services if empty. Account numbers are used on
        # M-Pesa payment instructions and can be changed from Service Pricing.
        default_services = {
            'Temporary Guest Fee': (200.0, 'GUEST', True),
            'Swimming Fee': (200.0, 'SWIM', True),
            'Sports Fee': (150.0, 'SPORTS', True),
            'Hiring Fee': (300.0, 'HIRING', False)
        }
        if not Service.query.first():
            for name, (price, account_number, per_guest) in default_services.items():
                db.session.add(Service(
                    name=name,
                    price=price,
                    account_number=account_number,
                    charge_per_guest=per_guest
                ))
            db.session.commit()
        else:
            for name, (_, account_number, _) in default_services.items():
                service = db.session.get(Service, name)
                if service and not service.account_number:
                    service.account_number = account_number
            db.session.commit()

        if not User.query.first():
            initial_password = os.environ.get('INITIAL_ADMIN_PASSWORD')
            if initial_password:
                if not 8 <= len(initial_password) <= MAX_PASSWORD_LENGTH:
                    raise RuntimeError(
                        "INITIAL_ADMIN_PASSWORD must be at least 8 characters "
                        f"and no more than {MAX_PASSWORD_LENGTH} characters."
                    )
                username = os.environ.get('INITIAL_ADMIN_USERNAME', 'admin').strip().lower()
                name = os.environ.get('INITIAL_ADMIN_NAME', 'Administrator').strip()
                if not username or not name:
                    raise RuntimeError(
                        "INITIAL_ADMIN_USERNAME and INITIAL_ADMIN_NAME cannot be empty."
                    )
                admin_user = User(
                    username=username,
                    name=name,
                    password_hash=generate_password_hash(initial_password),
                    role='admin'
                )
                db.session.add(admin_user)
                db.session.commit()

def generate_prefixed_id(doc_type, category_name=None, existing_records=None):
    doc_type_upper = doc_type.upper().strip()

    if doc_type_upper in {'RECONCILIATION', 'REC'}:
        prefix = 'REC'
    elif doc_type_upper in {'REQUISITION', 'BIL', 'BILL_OF_REQUISITION'}:
        prefix = 'BIL'
    elif doc_type_upper in {'TRANSFER', 'TRF'}:
        prefix = 'TRF'
    elif doc_type_upper == 'LPO':
        prefix = 'LPO'
    elif doc_type_upper in {'GRN', 'GOODS_RECEIPT'}:
        prefix = 'GRN'
    elif doc_type_upper in {'RECOVERY_RECEIVABLE', 'RECOVERY', 'RCV'}:
        prefix = 'RCV'
    elif doc_type_upper == 'SERVICE_BILL' and category_name:
        words = category_name.strip().split()
        prefix = ''.join(word[0] for word in words).upper() if words else 'BIL'
    else:
        prefix = doc_type_upper[:3]

    while True:
        random_digits = ''.join(random.choices(string.digits, k=4))
        full_code = f"{prefix}{random_digits}"
        # Check uniqueness across database tables depending on doc type
        exists = False
        if prefix == 'LPO' or prefix == 'BIL' or prefix == 'REC':
            exists = Expense.query.get(full_code) is not None
        elif prefix == 'GRN':
            exists = GoodsReceipt.query.get(full_code) is not None
        elif prefix == 'RCV':
            exists = RecoveryReceivable.query.filter_by(
                reference=full_code
            ).first() is not None
        elif prefix == 'TRF':
            exists = AssetTransfer.query.get(full_code) is not None
        else:
            exists = Transaction.query.get(full_code) is not None

        if not exists:
            return full_code

def fmt_kes(val):
    try:
        amount = Decimal(str(val))
        return f"{amount:,.2f}" if amount.is_finite() else "0.00"
    except (InvalidOperation, ValueError, TypeError):
        return "0.00"

app.jinja_env.filters['fmt_kes'] = fmt_kes
app.jinja_env.filters['kes'] = fmt_kes

@app.template_filter('comma')
def format_comma(value):
    try:
        if value is None or value == '':
            return "0.00"
        amount = Decimal(str(value))
        return f"{amount:,.2f}" if amount.is_finite() else "0.00"
    except (InvalidOperation, ValueError, TypeError):
        return str(value)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def validate_receipt_upload(upload):
    """Return the safe extension when the uploaded bytes match their type."""
    safe_name = secure_filename(upload.filename or '')
    if not safe_name or '.' not in safe_name:
        return None
    extension = safe_name.rsplit('.', 1)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        return None
    stream = upload.stream
    try:
        position = stream.tell()
    except (AttributeError, OSError):
        position = 0
    header = stream.read(16)
    stream.seek(position)
    signatures = {
        'pdf': (b'%PDF',),
        'png': (b'\x89PNG\r\n\x1a\n',),
        'jpg': (b'\xff\xd8\xff',),
        'jpeg': (b'\xff\xd8\xff',),
    }
    if not header or not header.startswith(signatures[extension]):
        return None
    return extension


def validate_xlsx_archive(data, max_uncompressed=50 * 1024 * 1024, max_entries=250):
    """Reject corrupt or zip-bomb Office workbooks before parsing them."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > max_entries:
                raise ValueError('The workbook contains too many entries.')
            if sum(entry.file_size for entry in entries) > max_uncompressed:
                raise ValueError('The workbook expands beyond the safe size limit.')
    except zipfile.BadZipFile:
        raise ValueError('Upload a valid .xlsx workbook.')


def sqlite_database_file():
    try:
        if db.engine.url.get_backend_name() != 'sqlite':
            return None
        path = db.engine.url.database
    except Exception:
        return None
    if not path or path == ':memory:' or str(path).startswith('file:'):
        return None
    return os.path.abspath(path)


def backup_sqlite_database(label='backup'):
    """Create a consistent SQLite copy beside the live database."""
    source_path = sqlite_database_file()
    if not source_path or not os.path.isfile(source_path):
        return None
    backup_dir = os.path.join(os.path.dirname(source_path), 'backups')
    os.makedirs(backup_dir, exist_ok=True)
    try:
        os.chmod(backup_dir, 0o700)
    except OSError:
        pass
    safe_label = re.sub(r'[^a-z0-9-]+', '-', label.lower()).strip('-') or 'backup'
    stem = os.path.splitext(os.path.basename(source_path))[0]
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    destination = os.path.join(
        backup_dir, f'{stem}-{safe_label}-{stamp}.db'
    )
    counter = 1
    while os.path.exists(destination):
        destination = os.path.join(
            backup_dir, f'{stem}-{safe_label}-{stamp}-{counter}.db'
        )
        counter += 1
    source = sqlite3.connect(source_path, timeout=30)
    target = sqlite3.connect(destination, timeout=30)
    try:
        source.backup(target)
    except Exception:
        target.close()
        source.close()
        try:
            os.remove(destination)
        except OSError:
            pass
        raise
    target.close()
    source.close()
    try:
        os.chmod(destination, 0o600)
    except OSError:
        pass
    return destination


init_db()


def receipt_filename_is_safe(filename):
    return bool(
        filename and filename != 'N/A' and os.path.basename(filename) == filename
        and filename not in {'.', '..'}
    )


def remove_receipt_files(filenames):
    folders = {app.config['UPLOAD_FOLDER'], UPLOAD_FOLDER, LEGACY_UPLOAD_FOLDER}
    removed = 0
    for filename in filenames:
        if not receipt_filename_is_safe(filename):
            continue
        for folder in folders:
            path = os.path.join(folder, filename)
            if not os.path.isfile(path):
                continue
            try:
                os.remove(path)
                removed += 1
            except OSError:
                app.logger.exception('Unable to remove receipt file %s', path)
    return removed


def spreadsheet_safe_cell(value):
    text = '' if value is None else str(value)
    if text.startswith(('=', '+', '-', '@', '\t', '\r', '\n')) or text.lstrip().startswith(('=', '+', '-', '@')):
        return f"'{text}"
    return text

BILL_EXPORT_HEADERS = [
    'Bill', 'Date', 'Guest', 'Pax', 'Service', 'Amount', 'Status',
    'Payment method', 'Reference', 'Staff', 'Confirmed by'
]

def filtered_bills(args):
    """Bill search filters shared by the page, the API and the exports."""
    search = (args.get('q') or '').strip()
    status_filter = (args.get('status') or '').strip()
    date_filter = (args.get('date') or '').strip()
    query = Transaction.query
    if search:
        like = f'%{search.lower()}%'
        query = query.filter(or_(
            db.func.lower(Transaction.id).like(like),
            db.func.lower(Transaction.customer_name).like(like),
            db.func.lower(Transaction.category).like(like),
            db.func.lower(Transaction.reference).like(like),
            Transaction.date.like(like),
            Transaction.amount.like(like)
        ))
    if status_filter in {'Paid', 'Pending', 'Void'}:
        query = query.filter(Transaction.status == status_filter)
    if date_filter and is_valid_iso_date(date_filter):
        query = query.filter(Transaction.date.like(f'{date_filter}%'))
    return query.order_by(Transaction.date.desc(), Transaction.id.desc())

def bill_export_rows(bills):
    rows = []
    for bill in bills:
        rows.append([
            bill.id,
            bill.date,
            bill.customer_display,
            int(bill.guest_pax or 1),
            bill_service_names(bill),
            bill.amount,
            bill.status,
            display_payment_method(bill.payment_method),
            bill.reference,
            bill.created_by or '',
            bill.confirmed_by or ''
        ])
    return rows

class TemplateRecord(dict):
    def __getattr__(self, name):
        return self.get(name)

def is_valid_iso_date(value):
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value or ''):
        return False
    try:
        datetime.strptime(value, '%Y-%m-%d')
    except ValueError:
        return False
    return True

def is_valid_period(value):
    if not re.fullmatch(r'\d{4}-\d{2}', value or ''):
        return False
    year, month = (int(part) for part in value.split('-'))
    return 1 <= month <= 12 and year >= 1900

def parse_period(value):
    if not is_valid_period(value):
        return None
    year, month = (int(part) for part in value.split('-'))
    return year, month

def period_string(year, month):
    return f"{year:04d}-{month:02d}"

def add_period_months(year, month, delta):
    total = year * 12 + (month - 1) + delta
    return total // 12, total % 12 + 1

def next_period(period):
    year, month = parse_period(period)
    if year is None:
        return None
    year, month = add_period_months(year, month, 1)
    return period_string(year, month)

def period_end_date(period):
    year, month = parse_period(period)
    if year is None:
        return None
    if month == 12:
        next_month = datetime(year + 1, 1, 1)
    else:
        next_month = datetime(year, month + 1, 1)
    return (next_month - timedelta(days=1)).date()

def fixed_asset_default_life(category):
    return FIXED_ASSET_DEFAULT_LIVES.get(category, 60)

def generate_fixed_asset_tag():
    last = FixedAsset.query.order_by(FixedAsset.id.desc()).first()
    sequence = (last.id + 1) if last else 1
    while True:
        tag = f"FA{sequence:05d}"
        if not FixedAsset.query.filter_by(asset_tag=tag).first():
            return tag
        sequence += 1

def capitalize_tracking_asset(tracking, unit_cost=None, transfer_item_id=None):
    """Capitalise a placed-in-service durable asset from its issue snapshot."""
    if not tracking or not tracking.item:
        return None
    if FixedAsset.query.filter_by(asset_tracking_id=tracking.id).first():
        return None
    item = tracking.item
    cost = (
        Decimal(str(unit_cost)) if unit_cost is not None
        else (
            Decimal(str(tracking.unit_cost_at_issue))
            if tracking.unit_cost_at_issue is not None
            else item_unit_cost(item)
        )
    )
    if cost is None or not cost.is_finite() or cost <= 0:
        return None
    total_cost = (cost * tracking.quantity).quantize(
        Decimal('0.01'), rounding=ROUND_HALF_UP
    )
    if (
        total_cost <= 0
        or total_cost < FIXED_ASSET_CAPITALIZATION_THRESHOLD
    ):
        return None
    acquisition_date = datetime.now().date()
    asset = FixedAsset(
        asset_tag=generate_fixed_asset_tag(),
        name=item.name,
        category=(
            item.category if item.category in FIXED_ASSET_CATEGORIES else 'Other'
        ),
        subcategory=item.subcategory,
        inventory_item_id=item.id,
        department_id=tracking.department_id,
        custodian=tracking.borrower_name,
        acquisition_date=acquisition_date,
        acquisition_cost=total_cost,
        quantity=tracking.quantity,
        salvage_value=Decimal('0.00'),
        useful_life_months=fixed_asset_default_life(
            item.category if item.category in FIXED_ASSET_CATEGORIES else 'Other'
        ),
        depreciation_method='STRAIGHT_LINE',
        accumulated_depreciation=Decimal('0.00'),
        status='IN_USE',
        is_capitalized=True,
        capitalized_at=datetime.utcnow(),
        asset_tracking_id=tracking.id,
        transfer_item_id=transfer_item_id,
        created_by=session.get('user')
    )
    db.session.add(asset)
    return asset


def get_services():
    return {s.name: s.price for s in Service.query.all()}

def get_users():
    return {
        u.username: {
            'name': u.name,
            'role': u.role,
            'is_active': u.is_active
        }
        for u in User.query.all()
    }


def is_valid_username(value):
    return bool(
        value and len(value) <= 64
        and re.fullmatch(r'[a-z0-9][a-z0-9._-]*', value)
    )

def get_expenses():
    return Expense.query.filter(
        Expense.doc_type != 'Recovery'
    ).order_by(Expense.date_created.desc()).all()

def get_transfers():
    return AssetTransfer.query.order_by(AssetTransfer.date_sent.desc()).all()

def get_transfer_items(transfer):
    items = TransferItem.query.filter_by(transfer_id=transfer.id).all()
    if items:
        return [{'name': i.name, 'sent': i.sent, 'returned_good': i.returned_good, 'damaged': i.damaged, 'missing': i.missing} for i in items]
    return []

@app.context_processor
def inject_initial_identity():
    authenticated = 'user' in session
    return {
        'initial_identity': {
            'authenticated': authenticated,
            'user': session.get('user') if authenticated else None,
            'display_name': (
                session.get('display_name') or session.get('user')
                if authenticated else None
            ),
            'role': session.get('role') if authenticated else None,
            'bootstrap_required': (
                False if authenticated else User.query.count() == 0
            )
        }
    }

def expense_requires_receipt(expense):
    return any(line.inventory_item_id for line in expense.lines)

def expense_line_outstanding(line):
    return line.quantity_ordered - line.quantity_received - line.quantity_rejected

def expense_received_value(expense):
    total = Decimal('0.00')
    for receipt in expense.receipts:
        for line in receipt.lines:
            total += Decimal(str(line.unit_cost)) * line.quantity_received
    return total

def expense_ordered_value(expense):
    return sum(
        (Decimal(str(line.line_total)) for line in expense.lines),
        Decimal('0.00')
    )

def expense_price_variance(expense):
    return sum(
        (
            Decimal(str(line.price_variance))
            for receipt in expense.receipts
            for line in receipt.lines
        ),
        Decimal('0.00')
    )

def expense_receipt_status(expense):
    inventory_lines = [
        line for line in expense.lines if line.inventory_item_id
    ]
    if not inventory_lines:
        return 'NOT_REQUIRED'
    if all(expense_line_outstanding(line) <= 0 for line in inventory_lines):
        return 'RECEIVED'
    if any(
        line.quantity_received + line.quantity_rejected > 0
        for line in inventory_lines
    ):
        return 'PARTIALLY_RECEIVED'
    return 'PENDING'

def expense_match_status(expense):
    status = expense.receipt_status or expense_receipt_status(expense)
    if status in {'PENDING', 'PARTIALLY_RECEIVED'}:
        return 'AWAITING_RECEIPT'
    if status == 'NOT_REQUIRED':
        paid = Decimal(str(expense.actual_amount or '0'))
        estimated = Decimal(str(expense.estimated_amount or '0'))
        return 'MATCHED' if paid <= estimated else 'VARIANCE'
    received = expense_received_value(expense)
    paid = Decimal(str(expense.actual_amount or '0'))
    variance = expense_price_variance(expense)
    if variance != Decimal('0.00') or paid > received:
        return 'VARIANCE'
    return 'MATCHED' if paid >= received else 'AWAITING_INVOICE'

def serialize_expense(expense, payments=None):
    lines = []
    for line in expense.lines:
        receipt_lines = [
            receipt_line
            for receipt in expense.receipts
            for receipt_line in receipt.lines
            if receipt_line.expense_line_id == line.id
        ]
        received_value = sum(
            (
                Decimal(str(receipt_line.unit_cost))
                * receipt_line.quantity_received
                for receipt_line in receipt_lines
            ),
            Decimal('0.00')
        )
        price_variance = sum(
            (
                Decimal(str(receipt_line.price_variance))
                for receipt_line in receipt_lines
            ),
            Decimal('0.00')
        )
        outstanding = max(expense_line_outstanding(line), 0)
        lines.append({
            'id': line.id,
            'line_no': line.line_no,
            'inventory_item_id': line.inventory_item_id,
            'item': line.inventory_item.name if line.inventory_item else None,
            'description': line.description,
            'category': line.category,
            'unit_of_measure': (
                line.inventory_item.unit_of_measure if line.inventory_item else None
            ),
            'purchase_unit': (
                line.inventory_item.purchase_unit if line.inventory_item else None
            ),
            'units_per_purchase_unit': (
                float(line.inventory_item.units_per_purchase_unit)
                if line.inventory_item else 1
            ),
            'quantity_ordered': float(line.quantity_ordered),
            'quantity_received': float(line.quantity_received),
            'quantity_rejected': float(line.quantity_rejected),
            'outstanding': float(outstanding),
            'unit_cost': str(line.unit_cost),
            'line_total': str(line.line_total),
            'received_value': str(received_value),
            'price_variance': str(price_variance)
        })
    receipts = []
    for receipt in expense.receipts:
        receipts.append({
            'id': receipt.id,
            'received_at': receipt.received_at.isoformat() if receipt.received_at else None,
            'received_by': receipt.received_by,
            'delivery_note_ref': receipt.delivery_note_ref,
            'notes': receipt.notes,
            'lines': [{
                'expense_line_id': receipt_line.expense_line_id,
                'item': (
                    receipt_line.expense_line.description
                    if receipt_line.expense_line else ''
                ),
                'quantity_received': float(receipt_line.quantity_received),
                'quantity_rejected': float(receipt_line.quantity_rejected),
                'unit_cost': str(receipt_line.unit_cost),
                'price_variance': str(receipt_line.price_variance),
                'variance_reason': receipt_line.variance_reason
            } for receipt_line in receipt.lines]
        })
    received_value = expense_received_value(expense)
    ordered_value = expense_ordered_value(expense)
    price_variance = expense_price_variance(expense)
    outstanding_value = sum(
        (
            Decimal(str(line.unit_cost)) * max(expense_line_outstanding(line), 0)
            for line in expense.lines
        ),
        Decimal('0.00')
    )
    requires_receipt = expense_requires_receipt(expense)
    can_receive = (
        requires_receipt
        and expense.status not in {'Pending Approval', 'Rejected'}
        and any(expense_line_outstanding(line) > 0 for line in expense.lines)
    )
    paid_value = Decimal(str(expense.actual_amount or '0'))
    payable_cap = (
        received_value if requires_receipt
        else Decimal(str(expense.estimated_amount or '0'))
    )
    can_pay = (
        expense.status in {'Pending Purchase', 'Partially Paid'}
        and (not requires_receipt or received_value > 0)
        and paid_value < payable_cap
    )
    return {
        'id': expense.id,
        'doc_type': expense.doc_type,
        'date_created': expense.date_created,
        'caretaker_name': expense.caretaker_name,
        'supplier_id': expense.supplier_id,
        'supplier': expense.supplier.name if expense.supplier else None,
        'department_id': expense.department_id,
        'department': expense.department.name if expense.department else None,
        'item_description': expense.item_description,
        'estimated_amount': expense.estimated_amount,
        'actual_amount': expense.actual_amount,
        'received_value': str(received_value),
        'ordered_value': str(ordered_value),
        'outstanding_value': str(outstanding_value),
        'price_variance': str(price_variance),
        'receipt_status': expense.receipt_status or expense_receipt_status(expense),
        'match_status': expense_match_status(expense),
        'requires_receipt': requires_receipt,
        'can_receive': can_receive,
        'can_pay': can_pay,
        'invoice_ref': expense.invoice_ref,
        'receipt_file': expense.receipt_file,
        'receipt_note': expense.receipt_note,
        'status': expense.status,
        'logged_by': expense.logged_by,
        'approved_by': expense.approved_by,
        'rejected_by': expense.rejected_by,
        'rejection_reason': expense.rejection_reason,
        'lines': lines,
        'receipts': receipts,
        'payments': payments or []
    }

def serialize_fixed_asset(asset):
    return {
        'id': asset.id,
        'asset_tag': asset.asset_tag,
        'name': asset.name,
        'category': asset.category,
        'subcategory': asset.subcategory,
        'description': asset.description,
        'serial_number': asset.serial_number,
        'inventory_item_id': asset.inventory_item_id,
        'inventory_item': (
            asset.inventory_item.name if asset.inventory_item else None
        ),
        'supplier_id': asset.supplier_id,
        'supplier': asset.supplier.name if asset.supplier else None,
        'department_id': asset.department_id,
        'department': asset.department.name if asset.department else None,
        'location': asset.location,
        'custodian': asset.custodian,
        'acquisition_date': (
            asset.acquisition_date.isoformat() if asset.acquisition_date else None
        ),
        'acquisition_cost': str(asset.acquisition_cost),
        'quantity': float(asset.quantity),
        'salvage_value': str(asset.salvage_value),
        'useful_life_months': asset.useful_life_months,
        'depreciation_method': asset.depreciation_method,
        'monthly_depreciation': str(asset.monthly_depreciation),
        'accumulated_depreciation': str(asset.accumulated_depreciation),
        'net_book_value': str(asset.net_book_value),
        'last_depreciated_period': asset.last_depreciated_period,
        'status': asset.status,
        'disposal_date': (
            asset.disposal_date.isoformat() if asset.disposal_date else None
        ),
        'disposal_proceeds': (
            str(asset.disposal_proceeds)
            if asset.disposal_proceeds is not None else None
        ),
        'disposal_reason': asset.disposal_reason,
        'gain_loss_on_disposal': (
            str(asset.gain_loss_on_disposal)
            if asset.gain_loss_on_disposal is not None else None
        ),
        'asset_tracking_id': asset.asset_tracking_id,
        'transfer_item_id': asset.transfer_item_id,
        'is_capitalized': asset.is_capitalized,
        'capitalized_at': (
            asset.capitalized_at.isoformat()
            if asset.capitalized_at else None
        ),
        'decapitalized_at': (
            asset.decapitalized_at.isoformat()
            if asset.decapitalized_at else None
        ),
        'recovery_basis': (
            str(asset.recovery_basis)
            if asset.recovery_basis is not None else None
        ),
        'created_at': asset.created_at.isoformat() if asset.created_at else None,
        'created_by': asset.created_by
    }

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET' and 'user' in session:
        logged_in_user = db.session.get(User, session.get('user'))
        if logged_in_user and logged_in_user.is_active:
            return redirect(url_for('index'))
        session.clear()
    if request.method == 'POST':
        credentials = request.get_json(silent=True) or request.form
        raw_username = credentials.get('username', '')
        raw_password = credentials.get('password', '')
        username = (
            raw_username.strip().lower()
            if isinstance(raw_username, str) else ''
        )
        password = raw_password if isinstance(raw_password, str) else ''
        if len(username) > 64 or len(password) > MAX_PASSWORD_LENGTH:
            username = ''
            password = ''
        
        user_rec = db.session.get(User, username) if username else None
        if (
            user_rec
            and user_rec.is_active
            and check_password_hash(user_rec.password_hash, password)
        ):
            session.clear()
            session['user'] = username
            session['role'] = user_rec.role
            session['display_name'] = user_rec.name or username.capitalize()
            session['auth_sig'] = password_session_signature(
                user_rec.password_hash
            )
            if request.is_json:
                return {
                    'authenticated': True,
                    'user': username,
                    'display_name': session['display_name'],
                    'role': user_rec.role
                }
            flash(f"Welcome back, {session['display_name']}.", "success")
            return redirect(url_for('index'))
        else:
            if request.is_json:
                return {'error': 'Invalid username or password.'}, 401
            flash("Invalid username or password.", "error")
            
    if User.query.count() == 0:
        return render_template('login.html', bootstrap_required=True)
    return render_template('react_app.html')

@app.route('/logout')
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for('login'))

@app.route('/')
def index():
    if 'user' not in session:
        return redirect(url_for('login'))
        
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')

    today_str = datetime.now().strftime('%Y-%m-%d')
    selected_date = request.args.get('date', today_str)
    search_query = request.args.get('search', '').strip().lower()
    selected_cashier = request.args.get('cashier_filter', 'all').lower()
    selected_status = request.args.get('status_filter', 'all').lower()
    
    query = Transaction.query
    if selected_date:
        query = query.filter(Transaction.date.startswith(selected_date))
    
    transactions = query.all()
    filtered_transactions = []
    
    for t in transactions:
        matches_search = (
            not search_query or 
            search_query in t.customer_name.lower() or 
            search_query in t.id.lower() or
            search_query in t.reference.lower()
        )
        
        creator = (t.created_by or '').lower()
        confirmer = (t.confirmed_by or '').lower()
        matches_cashier = (selected_cashier == 'all') or (selected_cashier in [creator, confirmer])
        
        status_val = t.status.lower()
        matches_status = (selected_status == 'all') or (selected_status == status_val)
        
        if matches_search and matches_cashier and matches_status:
            filtered_transactions.append({
                'id': t.id,
                'date': t.date,
                'customer_name': t.customer_display,
                'category': t.category,
                'pax': t.pax,
                'amount': t.amount,
                'status': t.status,
                'payment_method': display_payment_method(t.payment_method),
                'reference': t.reference,
                'created_by': t.created_by,
                'confirmed_by': t.confirmed_by
            })
    
    date_filtered_txs = Transaction.query.filter(Transaction.date.startswith(selected_date)).all()
    paid_txs = [t for t in date_filtered_txs if t.status == 'Paid']
    
    mpesa_revenue = sum(
        (Decimal(t.amount) for t in paid_txs if t.payment_method in MPESA_PAYMENT_METHODS),
        Decimal('0.00')
    )
    cash_revenue = sum(
        (Decimal(t.amount) for t in paid_txs if t.payment_method == 'Cash'),
        Decimal('0.00')
    )
    other_revenue = sum(
        (
            Decimal(t.amount) for t in paid_txs
            if t.payment_method not in MPESA_PAYMENT_METHODS | {'Cash'}
        ),
        Decimal('0.00')
    )
    total_revenue = mpesa_revenue + cash_revenue + other_revenue
    
    services = get_services()
    categories = {cat: Decimal('0.00') for cat in services.keys()}
    for t in paid_txs:
        if t.category in categories:
            categories[t.category] += Decimal(t.amount)
            
    users = get_users()
    
    return render_template(
        'index.html', 
        transactions=filtered_transactions, 
        total_revenue=total_revenue, 
        mpesa_revenue=mpesa_revenue,
        cash_revenue=cash_revenue,
        other_revenue=other_revenue,
        categories=categories,
        fee_rates=services,
        users=users,
        selected_date=selected_date,
        search_query=search_query,
        selected_cashier=selected_cashier,
        selected_status=selected_status,
        user=session.get('user'),
        role=session.get('role')
    )

@app.route('/shift_report')
def shift_report():
    if 'user' not in session:
        return redirect(url_for('login'))
    report_date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))
    if not is_valid_iso_date(report_date):
        return "Date must use YYYY-MM-DD format.", 400
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')

    transactions = Transaction.query.filter(
        Transaction.date.startswith(report_date),
        Transaction.status == 'Paid'
    ).order_by(Transaction.date, Transaction.id).all()
    mpesa_revenue = sum(
        (
            Decimal(tx.amount) for tx in transactions
            if tx.payment_method in MPESA_PAYMENT_METHODS
        ),
        Decimal('0.00')
    )
    cash_revenue = sum(
        (Decimal(tx.amount) for tx in transactions if tx.payment_method == 'Cash'),
        Decimal('0.00')
    )
    other_revenue = sum(
        (
            Decimal(tx.amount) for tx in transactions
            if tx.payment_method not in MPESA_PAYMENT_METHODS | {'Cash'}
        ),
        Decimal('0.00')
    )
    return render_template(
        'shift_report.html',
        date=report_date,
        transactions=transactions,
        mpesa_rev=mpesa_revenue,
        cash_rev=cash_revenue,
        other_rev=other_revenue,
        total_rev=mpesa_revenue + cash_revenue + other_revenue
    )

@app.route('/analytics')
def analytics():
    if 'user' not in session:
        return redirect(url_for('login'))
    selected_date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))
    if not is_valid_iso_date(selected_date):
        return "Date must use YYYY-MM-DD format.", 400
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')

    service_query = request.args.get('service_search', '').strip()
    all_transactions = Transaction.query.filter(
        Transaction.date.startswith(selected_date)
    ).all()
    services = get_services()
    categories = set(services)
    categories.update(tx.category for tx in all_transactions)
    all_categories = sorted(categories)
    filtered_categories = [
        category for category in all_categories
        if not service_query or category == service_query
    ]
    category_bills = {
        category: [tx for tx in all_transactions if tx.category == category]
        for category in filtered_categories
    }
    category_revenue = {
        category: sum(
            (
                Decimal(tx.amount) for tx in all_transactions
                if tx.category == category and tx.status == 'Paid'
            ),
            Decimal('0.00')
        )
        for category in all_categories
    }
    category_counts = {
        category: sum(tx.pax for tx in category_bills[category])
        for category in filtered_categories
    }
    category_bills_count = {
        category: category_bills[category]
        for category in filtered_categories
    }
    total_revenue = sum(
        (category_revenue[category] for category in filtered_categories),
        Decimal('0.00')
    )
    total_transactions = sum(
        1 for tx in all_transactions
        if tx.status == 'Paid'
        and (not service_query or tx.category == service_query)
    )
    report_transactions = [
        tx for tx in all_transactions
        if not service_query or tx.category == service_query
    ]
    paid_transactions = [tx for tx in report_transactions if tx.status == 'Paid']
    pending_transactions = [
        tx for tx in report_transactions if tx.status == 'Pending'
    ]
    mpesa_revenue = sum(
        (
            Decimal(tx.amount) for tx in paid_transactions
            if tx.payment_method in MPESA_PAYMENT_METHODS
        ),
        Decimal('0.00')
    )
    cash_revenue = sum(
        (
            Decimal(tx.amount) for tx in paid_transactions
            if tx.payment_method == 'Cash'
        ),
        Decimal('0.00')
    )
    pending_bill_total = sum(
        (Decimal(tx.amount) for tx in pending_transactions), Decimal('0.00')
    )
    category_percentages = {
        category: round(
            category_revenue[category] / total_revenue * 100, 1
        ) if total_revenue else 0
        for category in filtered_categories
    }
    return render_template(
        'analytics.html',
        selected_date=selected_date,
        service_query=service_query,
        categories=category_revenue,
        filtered_categories=filtered_categories,
        category_counts=category_counts,
        category_bills=category_bills_count,
        category_percentages=category_percentages,
        total_revenue=total_revenue,
        total_transactions=total_transactions,
        mpesa_revenue=mpesa_revenue,
        cash_revenue=cash_revenue,
        pending_bill_count=len(pending_transactions),
        pending_bill_total=pending_bill_total,
        total_bill_count=len(report_transactions),
        fee_rates=services,
        role=session.get('role')
    )

@app.route('/create_bill', methods=['POST'])
def create_bill():
    if 'user' not in session:
        return redirect(url_for('login'))

    services = get_services()
    customer_name = request.form.get('customer_name', '').strip()
    line_kinds = request.form.getlist('line_kind[]')
    line_refs = request.form.getlist('line_ref[]')
    service_names = request.form.getlist('service[]')
    quantities = request.form.getlist('quantity[]')
    custom_amounts = request.form.getlist('custom_amount[]')
    custom_account = request.form.get('mpesa_account', '').strip().upper()
    had_line_form = bool(line_kinds or line_refs or service_names)

    if line_kinds and line_refs:
        pass
    elif service_names:
        line_kinds = ['service'] * len(service_names)
        line_refs = service_names
    else:
        line_kinds = ['service']
        line_refs = [request.form.get('category', '').strip()]
        quantities = [request.form.get('pax', '')]
        custom_amounts = [request.form.get('custom_amount', '')]

    if (
        not customer_name or len(customer_name) > 120
        or not line_kinds or len(line_kinds) != len(line_refs)
        or len(line_kinds) != len(quantities)
    ):
        flash("Enter a guest name and at least one bill line.", "error")
        return redirect(url_for('billing_panel'))
    if custom_account and not re.fullmatch(r'[A-Z0-9][A-Z0-9 _-]{0,49}', custom_account):
        flash("Enter a valid custom M-Pesa account number.", "error")
        return redirect(url_for('billing_panel'))

    lines_data = []
    total_amount = Decimal('0.00')
    for index, raw_kind in enumerate(line_kinds):
        kind = (raw_kind or '').strip().lower()
        ref = (line_refs[index] or '').strip()
        try:
            quantity = int(quantities[index])
        except (TypeError, ValueError):
            quantity = 0
        if quantity < 1 or quantity > 100000:
            flash(f"Enter a valid quantity on line {index + 1}.", "error")
            return redirect(url_for('billing_panel'))

        raw_custom = (
            custom_amounts[index].strip()
            if index < len(custom_amounts) and custom_amounts[index]
            else ''
        )
        item = None
        service = None
        if kind == 'inventory':
            try:
                item_id = int(ref)
            except (TypeError, ValueError):
                item_id = 0
            item = db.session.get(InventoryItem, item_id) if item_id else None
            if (
                not item or not item.is_active
                or item.billing_price is None
                or Decimal(str(item.billing_price)) <= 0
            ):
                flash(f"Select a billable store item on line {index + 1}.", "error")
                return redirect(url_for('billing_panel'))
            service_name = item.name
            account_number = None
            unit_price = Decimal(str(item.billing_price)).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
        elif kind == 'service':
            service_name = ref
            if service_name not in services:
                flash(f"Select a valid service on line {index + 1}.", "error")
                return redirect(url_for('billing_panel'))
            service = db.session.get(Service, service_name)
            account_number = (
                service.account_number
                if service and service.account_number else None
            )
            unit_price = Decimal(str(services[service_name])).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
        else:
            flash(f"Select a valid bill line type on line {index + 1}.", "error")
            return redirect(url_for('billing_panel'))

        try:
            if raw_custom:
                line_amount = Decimal(raw_custom).quantize(
                    Decimal('0.01'), rounding=ROUND_HALF_UP
                )
                if not line_amount.is_finite() or line_amount <= 0:
                    raise InvalidOperation
                unit_price = (line_amount / quantity).quantize(
                    Decimal('0.01'), rounding=ROUND_HALF_UP
                )
            else:
                line_amount = (unit_price * quantity).quantize(
                    Decimal('0.01'), rounding=ROUND_HALF_UP
                )
        except (InvalidOperation, ValueError):
            flash(f"Enter a valid amount on line {index + 1}.", "error")
            return redirect(url_for('billing_panel'))
        if (
            not line_amount.is_finite() or line_amount <= 0
            or line_amount > Decimal('999999999.99')
        ):
            flash(f"The amount on line {index + 1} is outside the supported range.", "error")
            return redirect(url_for('billing_panel'))

        lines_data.append({
            'service_name': service_name,
            'inventory_item_id': item.id if item else None,
            'item': item,
            'account_number': account_number,
            'quantity': quantity,
            'unit_price': unit_price,
            'amount': line_amount
        })
        total_amount += line_amount

    if total_amount <= 0 or total_amount > Decimal('999999999.99'):
        flash("The bill total is outside the supported range.", "error")
        return redirect(url_for('billing_panel'))

    raw_guest_pax = request.form.get('guest_pax', '').strip()
    if raw_guest_pax:
        try:
            guest_pax = int(raw_guest_pax)
        except (TypeError, ValueError):
            guest_pax = 0
    elif had_line_form:
        guest_pax = 1
    else:
        guest_pax = int(quantities[0])
    if guest_pax < 1 or guest_pax > 100000:
        flash("Enter a valid number of guests.", "error")
        return redirect(url_for('billing_panel'))

    required_stock = {}
    for line in lines_data:
        if line['inventory_item_id']:
            required_stock[line['inventory_item_id']] = (
                required_stock.get(line['inventory_item_id'], 0)
                + line['quantity']
            )
    for item_id, quantity in required_stock.items():
        item = db.session.get(InventoryItem, item_id)
        if not item or item.current_stock < quantity:
            available = item.current_stock if item else 0
            flash(
                f"Only {available} units of {item.name if item else 'the item'} "
                f"are available for line quantity {quantity}.",
                "error"
            )
            return redirect(url_for('billing_panel'))

    distinct_services = {line['service_name'] for line in lines_data}
    category = (
        lines_data[0]['service_name']
        if len(distinct_services) == 1 else 'Multiple services'
    )
    accounts = [line['account_number'] for line in lines_data]
    account_number = custom_account or (
        accounts[0]
        if accounts and all(accounts) and len(set(accounts)) == 1 else None
    )
    new_id = generate_prefixed_id('SERVICE_BILL', lines_data[0]['service_name'])
    total_pax = sum(line['quantity'] for line in lines_data)

    for item_id, quantity in required_stock.items():
        item = db.session.get(InventoryItem, item_id)
        prior_stock = item.current_stock
        new_stock = prior_stock - quantity
        updated = db.session.execute(
            update(InventoryItem)
            .where(
                InventoryItem.id == item_id,
                InventoryItem.current_stock >= quantity
            )
            .values(current_stock=new_stock)
        )
        if updated.rowcount != 1:
            db.session.rollback()
            flash(
                f"Stock for {item.name} changed while the bill was being created. Try again.",
                "error"
            )
            return redirect(url_for('billing_panel'))
        record_stock_movement(
            item, 'OUT', quantity, f'Bill {new_id}',
            unit_cost=item_unit_cost(item), balance_after=new_stock,
            reason_code='BILL'
        )

    new_tx = Transaction(
        id=new_id,
        date=datetime.now().strftime('%Y-%m-%d %H:%M'),
        customer_name=customer_name,
        category=category,
        pax=total_pax,
        guest_pax=guest_pax,
        amount=f"{total_amount:.2f}",
        status='Pending',
        payment_method='Unpaid',
        reference='Pending',
        account_number=account_number,
        created_by=session.get('user'),
        confirmed_by='N/A'
    )
    for index, line in enumerate(lines_data, start=1):
        new_tx.lines.append(TransactionLine(
            line_no=index,
            service_name=line['service_name'],
            inventory_item_id=line['inventory_item_id'],
            account_number=line['account_number'],
            quantity=line['quantity'],
            unit_price=line['unit_price'],
            amount=line['amount']
        ))
    db.session.add(new_tx)
    log_audit_event(
        'BILL_CREATED', 'transaction', new_id,
        f"Bill {new_id} created for {customer_name}: KSh {total_amount:,.2f}",
        {
            'customer': customer_name,
            'amount': f"{total_amount:.2f}",
            'line_count': len(lines_data),
            'stock_deducted': {
                str(item_id): quantity
                for item_id, quantity in required_stock.items()
            }
        }
    )
    db.session.commit()
    return redirect(url_for('view_invoice', tx_id=new_id))

@app.route('/invoice/<tx_id>')
def view_invoice(tx_id):
    if 'user' not in session:
        return redirect(url_for('login'))
    tx = Transaction.query.get(tx_id)
    if not tx:
        return "Bill not found", 404
    service = db.session.get(Service, tx.category)
    mpesa_account = (
        tx.account_number
        or (service.account_number if service else None)
        or tx.id
    )
    return render_template(
        'invoice.html',
        tx=tx,
        paybill=get_setting('mpesa_paybill', PAYBILL_NUMBER),
        mpesa_account=mpesa_account,
        role=session.get('role')
    )

@app.route('/invoice/<tx_id>/void', methods=['POST'])
def void_bill(tx_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    tx = Transaction.query.get(tx_id)
    if not tx:
        return "Bill not found", 404
    if tx.status != 'Pending':
        flash("Only pending bills can be voided.", "error")
        return redirect(url_for('view_invoice', tx_id=tx_id))
    reason = request.form.get('reason', '').strip()
    if not reason or len(reason) > 500:
        flash("Enter a void reason of 500 characters or fewer.", "error")
        return redirect(url_for('view_invoice', tx_id=tx_id))
    tx.status = 'Void'
    tx.voided_at = datetime.utcnow()
    tx.voided_by = session.get('user')
    tx.void_reason = reason
    for line in tx.lines:
        if not line.inventory_item_id:
            continue
        item = db.session.get(InventoryItem, line.inventory_item_id)
        if not item:
            continue
        new_stock = item.current_stock + line.quantity
        item.current_stock = new_stock
        record_stock_movement(
            item, 'IN', line.quantity, f'Void {tx.id}',
            unit_cost=item_unit_cost(item), balance_after=new_stock,
            reason_code='BILL_VOID'
        )
    log_audit_event(
        'BILL_VOIDED', 'transaction', tx.id,
        f"Bill {tx.id} voided by {session.get('user')}: {reason}",
        {'reason': reason, 'amount': tx.amount}
    )
    db.session.commit()
    flash(f"Bill {tx.id} voided.", "success")
    return redirect(url_for('view_invoice', tx_id=tx_id))

@app.route('/confirm_payment/<tx_id>', methods=['POST'])
def confirm_payment(tx_id):
    if 'user' not in session:
        return redirect(url_for('login'))
        
    tx = Transaction.query.get(tx_id)
    if not tx:
        return "Bill not found", 404

    current_date_prefix = tx.date[:10]
    if tx.status != 'Pending':
        flash(f"Bill {tx_id} is not pending.", "error")
        return redirect(url_for('index', date=current_date_prefix))

    try:
        bill_amount = Decimal(tx.amount)
    except InvalidOperation:
        bill_amount = Decimal('NaN')
    if not bill_amount.is_finite() or bill_amount <= 0:
        flash("This bill has an invalid amount and cannot be paid.", "error")
        return redirect(url_for('index', date=current_date_prefix))

    payment_method = request.form.get('payment_method', 'M-Pesa')
    ref_code = request.form.get('reference', '').strip().upper()
    if payment_method not in {'Cash', 'M-Pesa'}:
        flash("Choose Cash or M-Pesa.", "error")
        return redirect(url_for('index', date=current_date_prefix))

    if payment_method == 'Cash':
        existing_refs = {transaction.reference for transaction in Transaction.query.all()}
        while True:
            ref_code = f"CASH{secrets.randbelow(9000) + 1000}"
            if ref_code not in existing_refs:
                break
    else:
        if not ref_code or len(ref_code) != 10 or not ref_code.isalnum():
            flash("Enter a 10-character alphanumeric M-Pesa reference.", "error")
            return redirect(url_for('index', date=current_date_prefix))
        existing_ref = Transaction.query.filter_by(
            status='Paid', reference=ref_code
        ).first()
        if existing_ref:
            flash(f"M-Pesa code '{ref_code}' has already been used.", "error")
            return redirect(url_for('index', date=current_date_prefix))

    tx.status = 'Paid'
    tx.payment_method = payment_method
    tx.reference = ref_code
    tx.confirmed_by = session.get('user')
    tx.date = datetime.now().strftime('%Y-%m-%d %H:%M')
    log_audit_event(
        'PAYMENT_CONFIRMED', 'transaction', tx.id,
        f"Payment confirmed for {tx.id}: KSh {tx.amount} by {payment_method} ({ref_code})",
        {
            'amount': tx.amount,
            'payment_method': payment_method,
            'reference': ref_code,
            'customer': tx.customer_display
        }
    )
    db.session.commit()
    
    return redirect(url_for('index', date=tx.date[:10]))

@app.route('/admin')
def admin_panel():
    if 'user' not in session or session.get('role') != 'admin':
        flash("Access denied.", "error")
        return redirect(url_for('index'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return render_template('admin.html', users=get_users(), user=session.get('user'), role=session.get('role'))

@app.route('/admin/legacy-bills')
def legacy_bills_panel():
    if 'user' not in session or session.get('role') != 'admin':
        flash('Administrator access required.', 'error')
        return redirect(url_for('index'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return redirect(url_for('admin_panel'))

@app.route('/admin/users/<username>/update', methods=['POST'])
def update_user(username):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    user = db.session.get(User, username)
    new_username = request.form.get('username', '').strip().lower()
    name = request.form.get('name', '').strip()
    role = request.form.get('role', '')
    if not user:
        return "User not found", 404
    if not is_valid_username(new_username) or not name or len(name) > 120 or role not in {'admin', 'cashier'}:
        flash("Enter a valid username, name, and role.", "error")
        return redirect(url_for('admin_panel'))
    if new_username != username and db.session.get(User, new_username):
        flash(f"User '{new_username}' already exists.", "error")
        return redirect(url_for('admin_panel'))
    if (
        user.is_active
        and user.role == 'admin'
        and role != 'admin'
        and User.query.filter_by(role='admin', is_active=True).count() <= 1
    ):
        flash("The last administrator cannot be changed to a cashier.", "error")
        return redirect(url_for('admin_panel'))

    previous_role = user.role
    user.username = new_username
    user.name = name
    user.role = role
    log_audit_event(
        'USER_UPDATED', 'user', new_username,
        f"User '{username}' updated by {session.get('user')}",
        {
            'previous_username': username,
            'username': new_username,
            'name': name,
            'role_before': previous_role,
            'role_after': role
        }
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash(f"User '{new_username}' already exists.", "error")
        return redirect(url_for('admin_panel'))
    if session.get('user') == username:
        session['user'] = new_username
        session['role'] = role
        session['display_name'] = name
    flash(f"User '{new_username}' updated.", "success")
    return redirect(url_for('admin_panel'))

@app.route('/admin/users/<username>/password', methods=['POST'])
def change_user_password(username):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    user = db.session.get(User, username)
    if not user:
        return "User not found", 404
    password = request.form.get('password', '')
    if not 8 <= len(password) <= MAX_PASSWORD_LENGTH:
        flash(
            "Password must be between 8 and "
            f"{MAX_PASSWORD_LENGTH} characters long.",
            "error"
        )
        return redirect(url_for('admin_panel'))
    user.password_hash = generate_password_hash(password)
    log_audit_event(
        'USER_PASSWORD_RESET', 'user', username,
        f"Password reset for '{username}' by {session.get('user')}"
    )
    db.session.commit()
    flash(f"Password changed for '{username}'.", "success")
    return redirect(url_for('admin_panel'))

@app.route('/manage_services', methods=['GET', 'POST'])
def manage_services():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('index'))

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            name = request.form.get('service_name', '').strip()
            account_number = request.form.get('account_number', '').strip()
            raw_price = request.form.get('price', '').strip()
            charge_per_guest = request.form.get('charge_per_guest') == 'on'
            try:
                price = Decimal(raw_price)
            except InvalidOperation:
                price = Decimal('NaN')
            conflicting_account = (
                Service.query.filter(
                    db.func.lower(Service.account_number) == account_number.lower()
                ).first()
                if account_number else None
            )
            if (
                name and len(name) <= 100 and len(account_number) <= 50
                and price.is_finite() and price > 0
                and price <= Decimal('999999999.99')
                and not Service.query.get(name)
                and not conflicting_account
            ):
                db.session.add(Service(
                    name=name,
                    price=float(price),
                    account_number=account_number or None,
                    charge_per_guest=charge_per_guest
                ))
                db.session.commit()
                flash(f"Service '{name}' added.", "success")
            elif conflicting_account:
                flash(
                    "That account number is already linked to another service.",
                    "error"
                )
            else:
                flash(
                    "Enter a unique service name, account number, and positive price.",
                    "error"
                )
        elif action == 'update':
            old_name = request.form.get('old_name', '').strip()
            new_name = request.form.get('new_name', '').strip()
            raw_account = request.form.get('account_number')
            raw_price = request.form.get('price', '').strip()
            charge_per_guest = request.form.get('charge_per_guest') == 'on'
            service = db.session.get(Service, old_name)
            try:
                price = Decimal(raw_price)
            except InvalidOperation:
                price = Decimal('NaN')
            account_number = (
                service.account_number if raw_account is None
                else raw_account.strip()
            ) or None
            conflicting_service = (
                db.session.get(Service, new_name) if new_name != old_name else None
            )
            conflicting_account = (
                Service.query.filter(
                    Service.name != old_name,
                    db.func.lower(Service.account_number) == account_number.lower()
                ).first()
                if account_number else None
            )
            if (
                service and new_name and len(new_name) <= 100
                and len(account_number or '') <= 50
                and not conflicting_service and not conflicting_account
                and price.is_finite() and price > 0
                and price <= Decimal('999999999.99')
            ):
                service.name = new_name
                service.price = float(price)
                service.account_number = account_number
                service.charge_per_guest = charge_per_guest
                db.session.commit()
                flash(f"Service '{new_name}' updated.", "success")
            elif conflicting_account:
                flash(
                    "That account number is already linked to another service.",
                    "error"
                )
            else:
                flash(
                    "Enter a valid service name, account number, and positive price.",
                    "error"
                )
        elif action == 'delete':
            name = request.form.get('service_name', '')
            srv = Service.query.get(name)
            if srv:
                db.session.delete(srv)
                db.session.commit()
                flash(f"Service '{name}' removed.", "success")
        return redirect(url_for('manage_services'))

    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return render_template(
        'manage_services.html',
        services=get_services(),
        service_records=Service.query.order_by(Service.name).all(),
        user=session.get('user'),
        role=session.get('role')
    )

@app.route('/admin/mpesa', methods=['POST'])
def update_mpesa_paybill():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    paybill = re.sub(r'\s+', '', request.form.get('mpesa_paybill', ''))
    if not re.fullmatch(r'\d{3,10}', paybill):
        flash('Enter a valid M-Pesa Paybill number using 3 to 10 digits.', 'error')
        return redirect(url_for('admin_panel'))
    set_setting('mpesa_paybill', paybill, session.get('user'))
    db.session.commit()
    flash('M-Pesa Paybill updated. New bills will use this number.', 'success')
    return redirect(url_for('admin_panel'))

@app.route('/admin/add_user', methods=['POST'])
def add_user():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
        
    username = request.form.get('username', '').strip().lower()
    name = request.form.get('name', '').strip()
    password = request.form.get('password', '')
    role = request.form.get('role', 'cashier')

    if not is_valid_username(username):
        flash("Username must use lowercase letters, numbers, dots, dashes, or underscores.", "error")
    elif not name or len(name) > 120:
        flash("Enter a full name of 120 characters or fewer.", "error")
    elif not 8 <= len(password) <= MAX_PASSWORD_LENGTH:
        flash(
            "Password must be between 8 and "
            f"{MAX_PASSWORD_LENGTH} characters long.",
            "error"
        )
    elif role not in {'admin', 'cashier'}:
        flash("Choose a valid user role.", "error")
    elif db.session.get(User, username):
        flash(f"User '{username}' already exists.", "error")
    else:
        new_u = User(
            username=username,
            name=name,
            password_hash=generate_password_hash(password),
            role=role
        )
        db.session.add(new_u)
        log_audit_event(
            'USER_CREATED', 'user', username,
            f"User '{username}' created by {session.get('user')}",
            {'username': username, 'name': name, 'role': role}
        )
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash(f"User '{username}' already exists.", "error")
        else:
            flash(f"User '{username}' created.", "success")
    return redirect(url_for('admin_panel'))

@app.route('/admin/users/<username>/deactivate', methods=['POST'])
def deactivate_user(username):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    if username == session.get('user'):
        flash("You cannot deactivate your own account.", "error")
        return redirect(url_for('admin_panel'))

    user = db.session.get(User, username)
    if not user:
        return "User not found", 404
    if not user.is_active:
        flash(f"User '{username}' is already inactive.", "error")
        return redirect(url_for('admin_panel'))
    if (
        user.role == 'admin'
        and User.query.filter_by(role='admin', is_active=True).count() <= 1
    ):
        flash("The last active administrator cannot be deactivated.", "error")
        return redirect(url_for('admin_panel'))

    user.is_active = False
    log_audit_event(
        'USER_DEACTIVATED', 'user', username,
        f"User '{username}' deactivated by {session.get('user')}",
        {'username': username, 'role': user.role}
    )
    db.session.commit()
    flash(f"User '{username}' deactivated.", "success")
    return redirect(url_for('admin_panel'))

@app.route('/admin/users/<username>/reactivate', methods=['POST'])
def reactivate_user(username):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    user = db.session.get(User, username)
    if not user:
        return "User not found", 404
    if user.is_active:
        flash(f"User '{username}' is already active.", "error")
        return redirect(url_for('admin_panel'))

    user.is_active = True
    log_audit_event(
        'USER_REACTIVATED', 'user', username,
        f"User '{username}' reactivated by {session.get('user')}",
        {'username': username, 'role': user.role}
    )
    db.session.commit()
    flash(f"User '{username}' reactivated.", "success")
    return redirect(url_for('admin_panel'))

@app.route('/admin/users/<username>/delete', methods=['POST'])
def delete_user(username):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    if username == session.get('user'):
        flash("You cannot delete your own account.", "error")
    else:
        u = db.session.get(User, username)
        if u:
            if (
                u.is_active
                and u.role == 'admin'
                and User.query.filter_by(role='admin', is_active=True).count() <= 1
            ):
                flash("The last active administrator account cannot be deleted.", "error")
            else:
                log_audit_event(
                    'USER_DELETED', 'user', username,
                    f"User '{username}' deleted by {session.get('user')}",
                    {'username': username, 'role': u.role}
                )
                db.session.delete(u)
                db.session.commit()
                flash(f"User '{username}' deleted.", "success")
    return redirect(url_for('admin_panel'))

@app.route('/admin/clear-operational-data', methods=['POST'])
def clear_operational_data():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    administrator = db.session.get(User, session.get('user'))
    password = request.form.get('current_password', '')
    if (
        not administrator or administrator.role != 'admin'
        or not check_password_hash(administrator.password_hash, password)
    ):
        flash("Operational data was not cleared. The administrator password is incorrect.", "error")
        return redirect(url_for('admin_panel'))

    try:
        backup_path = backup_sqlite_database('before-clear')
    except (OSError, sqlite3.Error):
        app.logger.exception('Could not back up the database before clearing data')
        flash(
            "Operational data was not cleared because a safety backup could not be created.",
            "error"
        )
        return redirect(url_for('admin_panel'))

    receipt_files = {
        filename
        for filename in (
            [payment.receipt_file for payment in PaymentHistory.query.all()]
            + [expense.receipt_file for expense in Expense.query.all()]
        )
        if receipt_filename_is_safe(filename)
    }

    deletion_order = [
        ('inventory import batches', InventoryImportBatch),
        ('attendance records', Attendance),
        ('staff records', Staff),
        ('stock count lines', StockCountLine),
        ('stock counts', StockCount),
        ('supplier returns', SupplierReturn),
        ('mpesa statement lines', MpesaStatementLine),
        ('recovery settlements', RecoverySettlement),
        ('recovery receivables', RecoveryReceivable),
        ('goods receipt lines', GoodsReceiptLine),
        ('stock movements', StockMovement),
        ('goods receipts', GoodsReceipt),
        ('purchase order lines', ExpenseLine),
        ('payment records', PaymentHistory),
        ('procurement documents', Expense),
        ('guest bill lines', TransactionLine),
        ('sales transactions', Transaction),
        ('asset transfer items', TransferItem),
        ('asset tracking records', AssetTracking),
        ('asset transfers', AssetTransfer),
        ('store requisitions', StoreRequisition),
        ('fixed asset depreciation entries', DepreciationEntry),
        ('fixed asset register', FixedAsset),
        ('inventory items', InventoryItem),
    ]
    try:
        deleted_counts = []
        for label, model in deletion_order:
            deleted = db.session.query(model).delete(synchronize_session=False)
            if deleted:
                deleted_counts.append(f"{deleted} {label}")
        log_audit_event(
            'OPERATIONAL_DATA_CLEARED', 'system', None,
            "Operational data cleared: " + (
                ", ".join(deleted_counts) or "no operational records were present"
            ),
            {
                'deleted_counts': deleted_counts,
                'receipt_files_removed': len(receipt_files),
                'backup_file': (
                    os.path.basename(backup_path) if backup_path else None
                )
            }
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Failed to clear operational data")
        flash("Operational data could not be cleared. No changes were saved.", "error")
        return redirect(url_for('admin_panel'))

    remove_receipt_files(receipt_files)
    summary = ", ".join(deleted_counts) or "no operational records were present"
    flash(f"Operational data cleared: {summary}. User accounts, service pricing, suppliers, store locations, and departments were retained.", "success")
    return redirect(url_for('admin_panel'))

LEGACY_BILL_HEADERS = [
    ('Customer Name', 'customer_name'),
    ('Historical Date', 'historical_date'),
    ('Service / Category', 'category'),
    ('Amount', 'amount'),
    ('Payment Method', 'payment_method'),
    ('Reference Code', 'reference'),
    ('Guests / Pax', 'pax'),
]

LEGACY_BILL_ALIASES = {
    'customer name': 'customer_name', 'customer': 'customer_name',
    'guest': 'customer_name', 'guest name': 'customer_name',
    'historical date': 'historical_date', 'date': 'historical_date',
    'service category': 'category', 'service': 'category',
    'category': 'category',
    'amount': 'amount', 'total': 'amount',
    'payment method': 'payment_method', 'payment': 'payment_method',
    'reference': 'reference', 'reference code': 'reference',
    'receipt number': 'reference', 'receipt reference': 'reference',
    'reference number': 'reference',
    'm pesa reference': 'reference', 'mpesa reference': 'reference',
    'm pesa code': 'reference', 'mpesa code': 'reference',
    'transaction code': 'reference',
    'm pesa account': 'reference', 'mpesa account': 'reference',
    'account number': 'reference', 'account': 'reference',
    'guests pax': 'pax', 'guests': 'pax', 'pax': 'pax',
    'quantity': 'pax',
}

def legacy_import_text(value):
    return '' if value is None else str(value).strip()

def legacy_import_header(value):
    return re.sub(r'[^a-z0-9]+', ' ', legacy_import_text(value).lower()).strip()

def build_legacy_bill_template():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Legacy Bills'
    header_fill = PatternFill('solid', fgColor='123D2E')
    header_font = Font(color='FFFFFF', bold=True)
    for column, (label, _) in enumerate(LEGACY_BILL_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column, value=label)
        cell.fill = header_fill
        cell.font = header_font
        sheet.column_dimensions[cell.column_letter].width = max(18, len(label) + 3)
    sheet.freeze_panes = 'A2'

    instructions = workbook.create_sheet('Instructions')
    instructions.append(['Field', 'Required', 'Notes'])
    notes = {
        'Customer Name': ('Yes', 'Name of the guest or customer.'),
        'Historical Date': ('Yes', 'Use YYYY-MM-DD. The bill is recorded under this date.'),
        'Service / Category': ('Yes', 'Service or category name. Matching service pricing accounts are used.'),
        'Amount': ('Yes', 'Paid amount, for example 1500.00.'),
        'Payment Method': ('No', 'Cash, M-Pesa, M-Pesa Paybill, Bank Transfer, or Cheque. Defaults to Cash.'),
        'Reference Code': ('No', 'M-Pesa transaction code or receipt reference. Defaults to LEGACY.'),
        'Guests / Pax': ('No', 'Whole number. Defaults to 1.'),
    }
    for label, _ in LEGACY_BILL_HEADERS:
        required, note = notes[label]
        instructions.append([label, required, note])
    instructions.column_dimensions['A'].width = 24
    instructions.column_dimensions['B'].width = 12
    instructions.column_dimensions['C'].width = 85
    instructions.append([])
    instructions.append(['Payment methods', '', 'Cash, M-Pesa, M-Pesa Paybill, Bank Transfer, Cheque'])
    instructions.append(['Note', '', 'Every imported row is marked Paid. Bill IDs are generated by the system.'])

    example = workbook.create_sheet('Example')
    example.append([label for label, _ in LEGACY_BILL_HEADERS])
    example.append([
        'Legacy Guest', '2024-06-15', 'Temporary Guest Fee', 1500.00,
        'M-Pesa', 'QK47ABCD12', 1
    ])
    for column, (label, _) in enumerate(LEGACY_BILL_HEADERS, start=1):
        example.column_dimensions[example.cell(row=1, column=column).column_letter].width = max(18, len(label) + 3)
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return output.getvalue()

def parse_legacy_bill_date(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if hasattr(value, 'isoformat') and not isinstance(value, str):
        return value.isoformat()
    raw = legacy_import_text(value)
    return raw if is_valid_iso_date(raw) else ''

def parse_legacy_payment_method(value):
    raw = legacy_import_text(value).lower().replace('-', ' ')
    if not raw:
        return 'Cash'
    if raw in {'cash'}:
        return 'Cash'
    if raw in {'m pesa', 'mpesa'}:
        return 'M-Pesa'
    if raw in {'m pesa paybill', 'mpesa paybill', 'paybill'}:
        return 'M-Pesa Paybill'
    if raw in {'bank', 'bank transfer'}:
        return 'Bank Transfer'
    if raw in {'cheque', 'check'}:
        return 'Cheque'
    return ''

def parse_legacy_bill_workbook(workbook):
    sheet = workbook['Legacy Bills'] if 'Legacy Bills' in workbook.sheetnames else workbook.active
    row_iterator = sheet.iter_rows(values_only=True)
    header_row = next(row_iterator, None)
    if header_row is None:
        raise ValueError('The legacy bill sheet is empty.')
    header_index = {}
    for index, value in enumerate(header_row):
        key = LEGACY_BILL_ALIASES.get(legacy_import_header(value))
        if key and key not in header_index:
            header_index[key] = index
    missing = [
        label for label, key in LEGACY_BILL_HEADERS[:4]
        if key not in header_index
    ]
    if missing:
        raise ValueError(
            'The template is missing required columns: ' + ', '.join(missing)
        )
    parsed_rows = []
    for row_number, row in enumerate(row_iterator, start=2):
        if not any(legacy_import_text(value) for value in row):
            continue
        if len(parsed_rows) >= 500:
            raise ValueError('The import is limited to 500 bill rows.')

        def value(key):
            index = header_index.get(key)
            return row[index] if index is not None and index < len(row) else None

        errors = []
        customer_name = legacy_import_text(value('customer_name'))
        historical_date = parse_legacy_bill_date(value('historical_date'))
        category = legacy_import_text(value('category'))
        amount_raw = legacy_import_text(value('amount'))
        payment_method = parse_legacy_payment_method(value('payment_method'))
        reference = legacy_import_text(value('reference')).upper() or 'LEGACY'
        raw_pax = legacy_import_text(value('pax'))
        if not customer_name or len(customer_name) > 120:
            errors.append('Customer name is required and must be 120 characters or fewer.')
        if not historical_date:
            errors.append('Historical date must be a valid YYYY-MM-DD date.')
        if not category or len(category) > 100:
            errors.append('Service or category is required and must be 100 characters or fewer.')
        try:
            amount = Decimal(amount_raw).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
        except InvalidOperation:
            amount = None
        if amount is None or not amount.is_finite() or amount <= 0 or amount > Decimal('999999999.99'):
            errors.append('Amount must be between 0.01 and 999,999,999.99.')
        if not payment_method:
            errors.append('Payment method must be Cash, M-Pesa, M-Pesa Paybill, Bank Transfer, or Cheque.')
        if len(reference) > 50:
            errors.append('Reference must be 50 characters or fewer.')
        try:
            pax = int(Decimal(raw_pax)) if raw_pax else 1
        except (InvalidOperation, ValueError):
            pax = 0
        if pax < 1 or pax > 100000:
            errors.append('Guests / pax must be a whole number between 1 and 100000.')
        if not errors:
            existing = Transaction.query.filter(
                Transaction.is_legacy.is_(True),
                db.func.lower(Transaction.customer_name) == customer_name.lower(),
                Transaction.date.like(f'{historical_date}%'),
                Transaction.amount == f'{amount:.2f}',
                Transaction.reference == reference
            ).first()
            if existing:
                errors.append(
                    f'Possible duplicate of existing legacy bill {existing.id}.'
                )
        parsed_rows.append({
            'row': row_number,
            'customer_name': customer_name,
            'historical_date': historical_date,
            'category': category,
            'amount': str(amount) if amount is not None else '',
            'payment_method': payment_method,
            'reference': reference,
            'pax': pax,
            'errors': errors
        })
    return parsed_rows

@app.route('/admin/legacy-bills/template')
def download_legacy_bill_template():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    return Response(
        build_legacy_bill_template(),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={
            'Content-Disposition':
            'attachment;filename=thika_gymkhana_legacy_bills_template.xlsx'
        }
    )

@app.route('/admin/legacy-bills/import', methods=['POST'])
def import_legacy_bills_bulk():
    if 'user' not in session or session.get('role') != 'admin':
        return {'error': 'Administrator access required.'}, 403
    uploaded = request.files.get('file')
    if not uploaded or not uploaded.filename.lower().endswith('.xlsx'):
        return {'error': 'Upload an .xlsx file from the downloaded template.'}, 400
    data = uploaded.read()
    if len(data) > 5 * 1024 * 1024:
        return {'error': 'The file is larger than 5 MB.'}, 400
    try:
        validate_xlsx_archive(data)
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        rows = parse_legacy_bill_workbook(workbook)
    except Exception as exc:
        return {'error': str(exc)}, 400

    imported = 0
    errors = []
    try:
        for row in rows:
            if row['errors']:
                errors.append({
                    'row': row['row'],
                    'message': ' '.join(row['errors'])
                })
                continue
            amount = Decimal(row['amount'])
            pax = row['pax']
            service = db.session.get(Service, row['category'])
            account_number = (
                service.account_number if service and service.account_number else None
            )
            new_id = generate_prefixed_id('SERVICE_BILL', row['category'])
            transaction = Transaction(
                id=new_id,
                date=f"{row['historical_date']} 00:00",
                customer_name=row['customer_name'],
                category=row['category'],
                pax=pax,
                guest_pax=pax,
                amount=f'{amount:.2f}',
                status='Paid',
                payment_method=row['payment_method'],
                reference=row['reference'],
                account_number=account_number,
                created_by=session.get('user'),
                confirmed_by=session.get('user'),
                is_legacy=True
            )
            unit_price = (amount / pax).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            transaction.lines.append(TransactionLine(
                line_no=1,
                service_name=row['category'],
                account_number=account_number,
                quantity=pax,
                unit_price=unit_price,
                amount=amount
            ))
            db.session.add(transaction)
            db.session.flush()
            imported += 1
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return {'error': 'The legacy bills could not be saved. No rows were imported.'}, 500
    return {
        'imported': imported,
        'skipped': len(errors),
        'errors': errors
    }

@app.route('/inventory', methods=['GET'])
def inventory_dashboard():
    if 'user' not in session:
        return redirect(url_for('login'))

    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')

    items = InventoryItem.query.order_by(InventoryItem.name.asc()).all()
    departments = Department.query.order_by(Department.name.asc()).all()
    recent_movements = StockMovement.query.order_by(
        StockMovement.created_at.desc()
    ).limit(15).all()
    requisitions = StoreRequisition.query.order_by(
        StoreRequisition.created_at.desc()
    ).all()
    active_assets = AssetTracking.query.filter_by(status='OUT').order_by(
        AssetTracking.borrowed_at.desc()
    ).all()
    recovery_cases = AssetTracking.query.filter(
        AssetTracking.recovery_triggered.is_(True),
        AssetTracking.transfer_id.is_(None)
    ).order_by(AssetTracking.returned_at.desc()).all()
    recovery_receivable_by_tracking = {
        receivable.asset_tracking_id: receivable
        for receivable in RecoveryReceivable.query.filter(
            RecoveryReceivable.asset_tracking_id.isnot(None)
        ).all()
    }

    return render_template(
        'inventory.html',
        items=items,
        departments=departments,
        movements=recent_movements,
        requisitions=requisitions,
        active_assets=active_assets,
        recovery_cases=recovery_cases,
        recovery_receivable_by_tracking=recovery_receivable_by_tracking,
        is_admin=session.get('role') == 'admin',
        user=session.get('user')
    )

@app.route('/api/session', methods=['GET'])
def api_session():
    if 'user' not in session:
        return {'authenticated': False}, 401
    return {
        'authenticated': True,
        'user': session.get('user'),
        'display_name': session.get('display_name', session.get('user')),
        'role': session.get('role')
    }

@app.route('/api/bootstrap', methods=['GET'])
def api_bootstrap():
    if 'user' not in session:
        return {
            'authenticated': False,
            'bootstrap_required': User.query.count() == 0
        }, 401

    today = datetime.now().strftime('%Y-%m-%d')
    transactions = Transaction.query.filter(
        Transaction.date.startswith(today)
    ).all()
    paid_transactions = [transaction for transaction in transactions if transaction.status == 'Paid']
    return {
        'authenticated': True,
        'user': session.get('user'),
        'display_name': session.get('display_name', session.get('user')),
        'role': session.get('role'),
        'date': today,
        'inventory': {
            'item_count': InventoryItem.query.count(),
            'low_stock_count': InventoryItem.query.filter(
                InventoryItem.current_stock <= InventoryItem.reorder_level
            ).count(),
            'pending_requisitions': StoreRequisition.query.filter_by(
                status='PENDING'
            ).count(),
            'active_assets': float(db.session.query(
                db.func.coalesce(db.func.sum(AssetTracking.quantity), 0)
            ).filter_by(status='OUT').scalar() or 0),
        },
        'staff_count': Staff.query.count(),
        'services': [{
            'name': service.name,
            'price': str(service.price),
            'account_number': service.account_number
        } for service in Service.query.order_by(Service.name.asc()).all()],
        'transactions': [{
            'id': transaction.id,
            'date': transaction.date,
            'customer_name': transaction.customer_display,
            'category': transaction.category,
            'guest_pax': transaction.guest_pax,
            'service_summary': bill_service_names(transaction),
            'pax': transaction.pax,
            'amount': transaction.amount,
            'status': transaction.status,
            'payment_method': display_payment_method(transaction.payment_method),
            'reference': transaction.reference,
            'created_by': transaction.created_by
        } for transaction in sorted(transactions, key=lambda row: row.date, reverse=True)],
        'revenue': str(sum(
            (Decimal(transaction.amount) for transaction in paid_transactions),
            Decimal('0.00')
        )),
        'messages': [
            {'category': category, 'message': message}
            for category, message in get_flashed_messages(with_categories=True)
        ]
    }

@app.route('/api/inventory', methods=['GET'])
def api_inventory():
    if 'user' not in session:
        return {'error': 'Authentication required.'}, 401

    items = InventoryItem.query.order_by(InventoryItem.name.asc()).all()
    departments = Department.query.order_by(Department.name.asc()).all()
    movements = StockMovement.query.order_by(
        StockMovement.created_at.desc()
    ).limit(25).all()
    requisitions = StoreRequisition.query.order_by(
        StoreRequisition.created_at.desc()
    ).limit(100).all()
    recovery_cases = AssetTracking.query.filter(
        AssetTracking.recovery_triggered.is_(True),
        AssetTracking.transfer_id.is_(None)
    ).order_by(AssetTracking.returned_at.desc()).all()
    recovery_receivable_by_tracking = {
        receivable.asset_tracking_id: receivable
        for receivable in RecoveryReceivable.query.filter(
            RecoveryReceivable.asset_tracking_id.isnot(None)
        ).all()
    }

    total_value = Decimal('0.00')
    consumable_value = Decimal('0.00')
    durable_value = Decimal('0.00')
    low_stock_value = Decimal('0.00')
    low_stock_count = 0
    cost_missing_count = 0
    valuation_by_category = {}
    item_views = []
    for item in items:
        cost = item_unit_cost(item)
        value = inventory_item_value(item)
        if cost is None:
            cost_missing_count += 1
        if value is not None:
            total_value += value
            if item.is_consumable:
                consumable_value += value
            else:
                durable_value += value
        if item.is_active and item.current_stock <= item.reorder_level:
            low_stock_count += 1
            if value is not None:
                low_stock_value += value
        bucket = valuation_by_category.setdefault(item.category, {
            'category': item.category,
            'items': 0,
            'quantity': 0,
            'value': Decimal('0.00')
        })
        bucket['items'] += 1
        bucket['quantity'] += item.current_stock
        if value is not None:
            bucket['value'] += value
        item_views.append({
            'id': item.id,
            'name': item.name,
            'category': item.category,
            'subcategory': item.subcategory,
            'unit_of_measure': item.unit_of_measure,
            'purchase_unit': item.purchase_unit,
            'units_per_purchase_unit': float(item.units_per_purchase_unit),
            'current_stock': float(item.current_stock),
            'reorder_level': float(item.reorder_level),
            'unit_cost': str(cost) if cost is not None else None,
            'billing_price': (
                str(item.billing_price)
                if item.billing_price is not None else None
            ),
            'stock_value': str(value) if value is not None else None,
            'is_consumable': item.is_consumable,
            'is_active': item.is_active,
            'department': item.department.name if item.department else None,
            'department_id': item.department_id,
            'preferred_supplier_id': item.preferred_supplier_id,
            'preferred_supplier': (
                item.preferred_supplier.name if item.preferred_supplier else None
            ),
            'location_id': item.location_id,
            'location': item.location.name if item.location else None
        })

    pending_requisition_value = Decimal('0.00')
    requisition_views = []
    for requisition in requisitions:
        cost = (
            Decimal(requisition.unit_cost_at_issue)
            if requisition.unit_cost_at_issue is not None
            else item_unit_cost(requisition.item)
        )
        value = (
            Decimal(requisition.issued_value)
            if requisition.issued_value is not None
            else movement_value(requisition.quantity, cost)
        )
        if requisition.status == 'PENDING' and value is not None:
            pending_requisition_value += value
        requisition_views.append({
            'id': requisition.id,
            'item': requisition.item.name,
            'department': requisition.department.name,
            'location': (
                requisition.location.name if requisition.location else None
            ),
            'quantity': float(requisition.quantity),
            'unit_of_measure': requisition.item.unit_of_measure,
            'requester': requisition.requester_name,
            'status': requisition.status,
            'created_at': requisition.created_at.isoformat() if requisition.created_at else None,
            'issued_at': requisition.issued_at.isoformat() if requisition.issued_at else None,
            'unit_cost': str(cost) if cost is not None else None,
            'value': str(value) if value is not None else None,
            'rejection_reason': requisition.rejection_reason
        })

    movement_views = []
    for movement in movements:
        movement_date = movement.movement_date or movement.created_at
        movement_views.append({
            'id': movement.id,
            'item': movement.item.name,
            'movement_type': movement.movement_type,
            'quantity': float(movement.quantity),
            'unit_cost': str(movement.unit_cost) if movement.unit_cost is not None else None,
            'total_value': str(movement.total_value) if movement.total_value is not None else None,
            'balance_after': (
                float(movement.balance_after)
                if movement.balance_after is not None else None
            ),
            'reference': movement.reference,
            'reason_code': movement.reason_code,
            'department': movement.department.name if movement.department else None,
            'location': movement.location.name if movement.location else None,
            'created_at': movement_date.isoformat() if movement_date else None
        })

    active_assets_views = []
    for tracking in AssetTracking.query.filter_by(status='OUT').order_by(
        AssetTracking.borrowed_at.desc()
    ).all():
        cost = (
            Decimal(tracking.unit_cost_at_issue)
            if tracking.unit_cost_at_issue is not None
            else item_unit_cost(tracking.item)
        )
        value = movement_value(tracking.quantity, cost)
        active_assets_views.append({
            'id': tracking.id,
            'tracking_id': tracking.id,
            'transfer_id': tracking.transfer_id,
            'source': 'transfer' if tracking.transfer_id else 'direct',
            'item': tracking.item.name,
            'department': tracking.department.name,
            'location': (
                tracking.location.name if tracking.location
                else (tracking.item.location.name if tracking.item.location else None)
            ),
            'borrower': tracking.borrower_name,
            'quantity': float(tracking.quantity),
            'unit_of_measure': tracking.item.unit_of_measure,
            'unit_cost': str(cost) if cost is not None else None,
            'value': str(value) if value is not None else None,
            'borrowed_at': tracking.borrowed_at.isoformat() if tracking.borrowed_at else None,
            'status': tracking.status
        })
    # Legacy multi-item transfers created before custody rows were linked still
    # need to appear in the single inventory custody view.
    for transfer in AssetTransfer.query.filter(
        AssetTransfer.status.in_({'Active', 'Discrepancy'})
    ).all():
        for line in TransferItem.query.filter_by(transfer_id=transfer.id).all():
            if line.asset_tracking_id or not line.item_id:
                continue
            remaining = (
                line.sent - line.returned_good - line.damaged - line.missing
            )
            if remaining <= 0:
                continue
            inventory_item = db.session.get(InventoryItem, line.item_id)
            if not inventory_item:
                continue
            cost = (
                Decimal(line.unit_cost_at_issue)
                if line.unit_cost_at_issue is not None
                else item_unit_cost(inventory_item)
            )
            value = movement_value(remaining, cost)
            active_assets_views.append({
                'id': f"transfer-{transfer.id}-{line.id}",
                'tracking_id': None,
                'transfer_id': transfer.id,
                'source': 'transfer',
                'item': inventory_item.name,
                'department': (
                    transfer.department.name if transfer.department
                    else transfer.destination
                ),
                'location': (
                    inventory_item.location.name
                    if inventory_item.location else None
                ),
                'borrower': transfer.custodian,
                'quantity': float(remaining),
                'unit_of_measure': inventory_item.unit_of_measure,
                'unit_cost': str(cost) if cost is not None else None,
                'value': str(value) if value is not None else None,
                'borrowed_at': transfer.date_sent,
                'status': transfer.status
            })
    active_assets_views.sort(
        key=lambda asset: str(asset.get('borrowed_at') or ''), reverse=True
    )
    assets_out_value = sum(
        (
            Decimal(asset['value'])
            for asset in active_assets_views
            if asset['value'] is not None
        ),
        Decimal('0.00')
    )

    consumption_rows = db.session.query(
        Department.name,
        db.func.count(StockMovement.id),
        db.func.coalesce(db.func.sum(StockMovement.quantity), 0),
        db.func.coalesce(db.func.sum(StockMovement.total_value), 0)
    ).select_from(StockMovement).join(
        Department, StockMovement.department_id == Department.id
    ).join(
        InventoryItem, StockMovement.item_id == InventoryItem.id
    ).filter(
        StockMovement.movement_type == 'OUT',
        InventoryItem.is_consumable.is_(True),
        StockMovement.department_id.isnot(None)
    ).group_by(Department.name).order_by(
        db.func.coalesce(db.func.sum(StockMovement.total_value), 0).desc()
    ).all()
    consumption_total_value = Decimal('0.00')
    consumption_by_department = []
    for name, count, quantity, value in consumption_rows:
        row_value = Decimal(str(value or 0))
        consumption_total_value += row_value
        consumption_by_department.append({
            'department': name,
            'movements': count,
            'quantity': float(quantity or 0),
            'value': str(row_value)
        })

    return {
        'categories': INVENTORY_CATEGORIES,
        'items': item_views,
        'summary': {
            'total_value': str(total_value),
            'assets_out_value': str(assets_out_value),
            'consumable_value': str(consumable_value),
            'durable_value': str(durable_value),
            'low_stock_count': low_stock_count,
            'low_stock_value': str(low_stock_value),
            'pending_requisition_count': sum(
                requisition.status == 'PENDING' for requisition in requisitions
            ),
            'pending_requisition_value': str(pending_requisition_value),
            'cost_missing_count': cost_missing_count,
            'consumption_total_value': str(consumption_total_value)
        },
        'valuation_by_category': sorted(
            [
                {
                    'category': bucket['category'],
                    'items': bucket['items'],
                    'quantity': float(bucket['quantity']),
                    'value': str(bucket['value'])
                }
                for bucket in valuation_by_category.values()
            ],
            key=lambda bucket: Decimal(bucket['value']),
            reverse=True
        ),
        'departments': [{
            'id': department.id,
            'name': department.name
        } for department in departments],
        'locations': [{
            'id': location.id,
            'name': location.name,
            'is_active': location.is_active
        } for location in InventoryLocation.query.order_by(
            InventoryLocation.name
        ).all()],
        'suppliers': [{
            'id': supplier.id,
            'name': supplier.name,
            'is_active': supplier.is_active,
            'payment_terms_days': supplier.payment_terms_days
        } for supplier in Supplier.query.order_by(Supplier.name).all()],
        'movements': movement_views,
        'requisitions': requisition_views,
        'active_assets': active_assets_views,
        'consumption_by_department': consumption_by_department,
        'recovery_cases': [{
            'id': tracking.id,
            'item': tracking.item.name,
            'department': tracking.department.name,
            'borrower': tracking.borrower_name,
            'quantity': float(tracking.quantity),
            'status': tracking.status,
            'recovery_expense_id': tracking.recovery_expense_id,
            'recovery_receivable_id': (
                recovery_receivable_by_tracking[tracking.id].id
                if tracking.id in recovery_receivable_by_tracking else None
            ),
            'recovery_receivable_reference': (
                recovery_receivable_by_tracking[tracking.id].reference
                if tracking.id in recovery_receivable_by_tracking else None
            ),
            'unit_cost': (
                str(tracking.unit_cost_at_issue)
                if tracking.unit_cost_at_issue is not None
                else (
                    str(item_unit_cost(tracking.item))
                    if item_unit_cost(tracking.item) is not None else None
                )
            )
        } for tracking in recovery_cases]
    }

STORE_IMPORT_HEADERS = [
    ('Item Name', 'name', True),
    ('Category', 'category', True),
    ('Subcategory', 'subcategory', False),
    ('Unit of Measure', 'unit_of_measure', False),
    ('Purchase Unit', 'purchase_unit', False),
    ('Units per Purchase Unit', 'units_per_purchase_unit', False),
    ('Opening Stock', 'current_stock', False),
    ('Reorder Level', 'reorder_level', False),
    ('Unit Cost', 'unit_cost', False),
    ('Billing Price', 'billing_price', False),
    ('Item Type', 'is_consumable', False),
    ('Preferred Supplier', 'supplier', False),
    ('Store Location', 'location', False),
    ('Department', 'department', False),
    ('Active', 'is_active', False),
]

STORE_IMPORT_ALIASES = {
    'item name': 'name', 'name': 'name', 'item': 'name',
    'category': 'category',
    'subcategory': 'subcategory', 'sub category': 'subcategory',
    'unit of measure': 'unit_of_measure', 'unit': 'unit_of_measure',
    'purchase unit': 'purchase_unit',
    'units per purchase unit': 'units_per_purchase_unit',
    'conversion factor': 'units_per_purchase_unit',
    'opening stock': 'current_stock', 'opening quantity': 'current_stock',
    'stock': 'current_stock', 'quantity': 'current_stock',
    'reorder level': 'reorder_level',
    'unit cost': 'unit_cost', 'cost': 'unit_cost',
    'billing price': 'billing_price', 'guest billing price': 'billing_price',
    'item type': 'is_consumable', 'type': 'is_consumable',
    'preferred supplier': 'supplier', 'supplier': 'supplier',
    'store location': 'location', 'location': 'location',
    'department': 'department',
    'active': 'is_active', 'status': 'is_active',
}

STORE_IMPORT_FIELD_LABELS = {
    'name': 'Item name', 'category': 'Category',
    'subcategory': 'Subcategory', 'unit_of_measure': 'Unit of measure',
    'purchase_unit': 'Purchase unit',
    'units_per_purchase_unit': 'Units per purchase unit',
    'current_stock': 'Opening stock', 'reorder_level': 'Reorder level',
    'unit_cost': 'Unit cost', 'billing_price': 'Billing price',
    'is_consumable': 'Item type', 'supplier_id': 'Preferred supplier',
    'location_id': 'Store location', 'department_id': 'Department',
    'is_active': 'Active'
}

def store_import_text(value):
    return '' if value is None else str(value).strip()

def store_import_header(value):
    return re.sub(r'[^a-z0-9]+', ' ', store_import_text(value).lower()).strip()

def store_import_decimal(value, label, errors, default=None, allow_zero=True):
    raw = store_import_text(value)
    if not raw:
        return default
    try:
        number = Decimal(raw).quantize(
            Decimal('0.001' if label in {'Opening stock', 'Reorder level', 'Units per purchase unit'} else '0.01'),
            rounding=ROUND_HALF_UP
        )
    except InvalidOperation:
        errors.append(f"{label} must be a number.")
        return default
    if not number.is_finite() or number < 0 or (not allow_zero and number == 0):
        errors.append(f"{label} must be a valid positive number.")
        return default
    return number

def store_import_int(value, label, errors, default=None):
    raw = store_import_text(value)
    if not raw:
        return default
    try:
        number = int(Decimal(raw))
    except (InvalidOperation, ValueError):
        errors.append(f"{label} must be a whole number.")
        return default
    if number < 0:
        errors.append(f"{label} cannot be negative.")
        return default
    return number

def store_import_bool(value, label, errors, default=True, true_values=None, false_values=None):
    raw = store_import_text(value)
    if not raw:
        return default
    normalized = raw.lower()
    if normalized in (true_values or {'yes', 'true', '1', 'y'}):
        return True
    if normalized in (false_values or {'no', 'false', '0', 'n'}):
        return False
    errors.append(f"{label} must be Yes or No.")
    return default

def store_import_lookup(model, name, label, errors):
    raw = store_import_text(name)
    if not raw:
        return None
    record = model.query.filter(
        db.func.lower(model.name) == raw.lower()
    ).first()
    if not record:
        errors.append(f"{label} '{raw}' was not found.")
    return record

def build_store_import_template():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Items'
    header_fill = PatternFill('solid', fgColor='123D2E')
    header_font = Font(color='FFFFFF', bold=True)
    for column, (label, _, _) in enumerate(STORE_IMPORT_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column, value=label)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical='center')
        sheet.column_dimensions[cell.column_letter].width = max(16, len(label) + 3)
    sheet.freeze_panes = 'A2'

    instructions = workbook.create_sheet('Instructions')
    instructions.append(['Field', 'Required', 'Notes'])
    notes = {
        'Item Name': ('Yes', 'Must be unique. Existing names are matched for reconciliation.'),
        'Category': ('Yes', 'Use one of the categories listed below.'),
        'Subcategory': ('No', 'Must belong to the chosen category when the category is known.'),
        'Unit of Measure': ('No', 'Defaults to Units.'),
        'Purchase Unit': ('No', 'Defaults to the unit of measure.'),
        'Units per Purchase Unit': ('No', 'Defaults to 1.'),
        'Opening Stock': ('No', 'Used only when creating a new item.'),
        'Reorder Level': ('No', 'Defaults to 10.'),
        'Unit Cost': ('No', 'Optional. Used for stock value and weighted cost when available.'),
        'Billing Price': ('No', 'Price used on guest bills.'),
        'Item Type': ('No', 'Consumable or Durable asset. Defaults to Consumable.'),
        'Preferred Supplier': ('No', 'Must match an existing supplier name.'),
        'Store Location': ('No', 'Must match an existing store location name.'),
        'Department': ('No', 'Must match an existing department name.'),
        'Active': ('No', 'Yes or No. Defaults to Yes.'),
    }
    for label, _, _ in STORE_IMPORT_HEADERS:
        required, note = notes[label]
        instructions.append([label, required, note])
    instructions.column_dimensions['A'].width = 30
    instructions.column_dimensions['B'].width = 12
    instructions.column_dimensions['C'].width = 80
    instructions.append([])
    instructions.append(['Allowed categories', '', ', '.join(INVENTORY_CATEGORIES)])
    for category, subcategories in INVENTORY_CATEGORIES.items():
        instructions.append([category, '', ', '.join(subcategories)])

    example = workbook.create_sheet('Example')
    example.append([label for label, _, _ in STORE_IMPORT_HEADERS])
    example.append([
        'Spoons', 'Events & Banqueting', 'Tableware', 'Pieces', 'Box', 12,
        50, 10, 20.00, 50.00, 'Durable asset', '', 'Main Store', '', 'Yes'
    ])
    for column, (label, _, _) in enumerate(STORE_IMPORT_HEADERS, start=1):
        example.column_dimensions[example.cell(row=1, column=column).column_letter].width = max(16, len(label) + 3)
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return output.getvalue()

def parse_store_import_workbook(workbook):
    if 'Items' not in workbook.sheetnames:
        raise ValueError("The workbook must contain an 'Items' sheet. Use the downloaded template.")
    sheet = workbook['Items']
    row_iterator = sheet.iter_rows(values_only=True)
    header_row = next(row_iterator, None)
    if header_row is None:
        raise ValueError('The Items sheet is empty.')
    header_index = {}
    for index, value in enumerate(header_row):
        key = STORE_IMPORT_ALIASES.get(store_import_header(value))
        if key and key not in header_index:
            header_index[key] = index
    missing = [
        label for label, key, required in STORE_IMPORT_HEADERS
        if required and key not in header_index
    ]
    if missing:
        raise ValueError(
            'The template is missing required columns: ' + ', '.join(missing)
        )

    parsed_rows = []
    seen_names = set()
    for row_number, row in enumerate(row_iterator, start=2):
        if not any(store_import_text(value) for value in row):
            continue
        if len(parsed_rows) >= 500:
            raise ValueError('The import is limited to 500 item rows.')

        def value(key):
            index = header_index.get(key)
            return row[index] if index is not None and index < len(row) else None

        def provided(key):
            return bool(store_import_text(value(key)))

        errors = []
        name = store_import_text(value('name'))
        category = store_import_text(value('category'))
        subcategory = store_import_text(value('subcategory')) or 'Other'
        unit_of_measure = store_import_text(value('unit_of_measure')) or 'Units'
        purchase_unit = store_import_text(value('purchase_unit')) or unit_of_measure
        if not name:
            errors.append('Item name is required.')
        elif name.lower() in seen_names:
            errors.append('This item name appears more than once in the file.')
        seen_names.add(name.lower())
        if not category:
            errors.append('Category is required.')
        elif (
            category in INVENTORY_CATEGORIES
            and subcategory not in INVENTORY_CATEGORIES[category]
        ):
            errors.append(f"Subcategory '{subcategory}' is not valid for {category}.")

        factor = store_import_decimal(
            value('units_per_purchase_unit'), 'Units per purchase unit',
            errors, Decimal('1.000'), allow_zero=False
        )
        opening_stock = store_import_decimal(
            value('current_stock'), 'Opening stock', errors, Decimal('0.000')
        )
        reorder_level = store_import_decimal(
            value('reorder_level'), 'Reorder level', errors, Decimal('10.000')
        )
        unit_cost = store_import_decimal(value('unit_cost'), 'Unit cost', errors)
        billing_price = store_import_decimal(value('billing_price'), 'Billing price', errors)
        type_raw = store_import_text(value('is_consumable')).lower()
        if type_raw in ('', 'consumable', 'consumable item'):
            is_consumable = True
        elif type_raw in ('durable', 'durable asset', 'asset', 'durable item'):
            is_consumable = False
        else:
            errors.append("Item type must be 'Consumable' or 'Durable asset'.")
            is_consumable = True
        is_active = store_import_bool(value('is_active'), 'Active', errors)
        supplier = store_import_lookup(Supplier, value('supplier'), 'Supplier', errors)
        location = store_import_lookup(InventoryLocation, value('location'), 'Store location', errors)
        department = store_import_lookup(Department, value('department'), 'Department', errors)

        existing = None
        if name:
            existing = InventoryItem.query.filter(
                db.func.lower(InventoryItem.name) == name.lower()
            ).first()
        provided_fields = {
            key for key in header_index
            if provided(key)
        }
        if 'supplier' in provided_fields:
            provided_fields.add('supplier_id')
        if 'location' in provided_fields:
            provided_fields.add('location_id')
        if 'department' in provided_fields:
            provided_fields.add('department_id')
        values = {
            'name': name,
            'category': category,
            'subcategory': subcategory,
            'unit_of_measure': unit_of_measure,
            'purchase_unit': purchase_unit,
            'units_per_purchase_unit': str(factor),
            'current_stock': str(opening_stock),
            'reorder_level': str(reorder_level),
            'unit_cost': str(unit_cost) if unit_cost is not None else None,
            'billing_price': str(billing_price) if billing_price is not None else None,
            'is_consumable': is_consumable,
            'is_active': is_active,
            'supplier_id': supplier.id if supplier else None,
            'location_id': location.id if location else None,
            'department_id': department.id if department else None
        }
        differences = []
        if existing and not errors:
            comparisons = [
                ('category', 'Category', existing.category, category),
                ('subcategory', 'Subcategory', existing.subcategory, subcategory),
                ('unit_of_measure', 'Unit of measure', existing.unit_of_measure, unit_of_measure),
                ('purchase_unit', 'Purchase unit', existing.purchase_unit, purchase_unit),
                ('units_per_purchase_unit', 'Units per purchase unit', str(existing.units_per_purchase_unit), str(factor)),
                ('current_stock', 'Opening stock', str(existing.current_stock), str(opening_stock)),
                ('reorder_level', 'Reorder level', str(existing.reorder_level), str(reorder_level)),
                ('unit_cost', 'Unit cost', str(existing.unit_cost) if existing.unit_cost is not None else '', str(unit_cost) if unit_cost is not None else ''),
                ('billing_price', 'Billing price', str(existing.billing_price) if existing.billing_price is not None else '', str(billing_price) if billing_price is not None else ''),
                ('is_consumable', 'Item type', 'Consumable' if existing.is_consumable else 'Durable asset', 'Consumable' if is_consumable else 'Durable asset'),
                ('supplier_id', 'Preferred supplier', existing.preferred_supplier.name if existing.preferred_supplier else '', supplier.name if supplier else ''),
                ('location_id', 'Store location', existing.location.name if existing.location else '', location.name if location else ''),
                ('department_id', 'Department', existing.department.name if existing.department else '', department.name if department else ''),
                ('is_active', 'Active', 'Yes' if existing.is_active else 'No', 'Yes' if is_active else 'No'),
            ]
            for key, label, current, incoming in comparisons:
                if key not in provided_fields:
                    continue
                if str(current or '').strip() != str(incoming or '').strip():
                    differences.append({'field': label, 'current': current or '—', 'incoming': incoming or '—'})

        status = 'error' if errors else ('existing' if existing else 'new')
        action = 'skip' if status == 'error' or existing else 'create'
        parsed_rows.append({
            'row': row_number,
            'name': name,
            'category': category,
            'type': 'Consumable' if is_consumable else 'Durable asset',
            'stock': str(opening_stock),
            'status': status,
            'action': action,
            'errors': errors,
            'differences': differences,
            'existing_id': existing.id if existing else None,
            'provided': sorted(provided_fields),
            'values': values
        })
    return parsed_rows

@app.route('/inventory/import')
def inventory_import_panel():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/import/template')
def download_store_import_template():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    payload = build_store_import_template()
    return Response(
        payload,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={
            'Content-Disposition':
            'attachment;filename=thika_gymkhana_store_item_template.xlsx'
        }
    )

@app.route('/inventory/import/preview', methods=['POST'])
def preview_store_import():
    if 'user' not in session or session.get('role') != 'admin':
        return {'error': 'Administrator access required.'}, 403
    uploaded = request.files.get('file')
    if not uploaded or not uploaded.filename.lower().endswith('.xlsx'):
        return {'error': 'Upload an .xlsx file from the downloaded template.'}, 400
    data = uploaded.read()
    if len(data) > 5 * 1024 * 1024:
        return {'error': 'The file is larger than 5 MB.'}, 400
    try:
        validate_xlsx_archive(data)
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        rows = parse_store_import_workbook(workbook)
    except Exception as exc:
        return {'error': str(exc)}, 400
    token = 'IMP' + secrets.token_hex(8).upper()
    batch = InventoryImportBatch(
        id=token,
        created_by=session.get('user'),
        payload=json.dumps(rows, default=str)
    )
    db.session.add(batch)
    db.session.commit()
    summary = {
        'new': sum(1 for row in rows if row['status'] == 'new'),
        'existing': sum(1 for row in rows if row['status'] == 'existing'),
        'errors': sum(1 for row in rows if row['status'] == 'error')
    }
    preview_rows = [{key: row[key] for key in (
        'row', 'name', 'category', 'type', 'stock', 'status', 'action',
        'errors', 'differences', 'existing_id'
    )} for row in rows]
    return {'token': token, 'rows': preview_rows, 'summary': summary}

@app.route('/inventory/import/apply', methods=['POST'])
def apply_store_import():
    if 'user' not in session or session.get('role') != 'admin':
        return {'error': 'Administrator access required.'}, 403
    payload = request.get_json(silent=True) or {}
    token = payload.get('token', '')
    actions = payload.get('actions') or {}
    batch = db.session.get(InventoryImportBatch, token)
    if not batch:
        return {'error': 'The import preview has expired. Upload the file again.'}, 400
    rows = json.loads(batch.payload)
    created = 0
    updated = 0
    skipped = 0
    errors = []
    try:
        for row in rows:
            action = actions.get(str(row['row']), row['action'])
            if row['status'] == 'error' or action not in {'create', 'update', 'skip'}:
                skipped += 1
                continue
            if action == 'skip':
                skipped += 1
                continue
            values = row['values']
            provided = set(row.get('provided') or [])
            existing = (
                db.session.get(InventoryItem, row['existing_id'])
                if row.get('existing_id') else None
            )
            name = values['name']
            duplicate = InventoryItem.query.filter(
                db.func.lower(InventoryItem.name) == name.lower()
            ).first()
            if action == 'create' and duplicate:
                errors.append({
                    'row': row['row'], 'name': name,
                    'message': 'An item with this name already exists.'
                })
                skipped += 1
                continue
            if action == 'update' and not existing:
                errors.append({
                    'row': row['row'], 'name': name,
                    'message': 'The existing item could not be found.'
                })
                skipped += 1
                continue
            try:
                factor = Decimal(values['units_per_purchase_unit'])
                stock = Decimal(values['current_stock'])
                reorder = Decimal(values['reorder_level'])
                unit_cost = (
                    Decimal(values['unit_cost'])
                    if values.get('unit_cost') else None
                )
                billing_price = (
                    Decimal(values['billing_price'])
                    if values.get('billing_price') else None
                )
            except (InvalidOperation, TypeError):
                errors.append({
                    'row': row['row'], 'name': name,
                    'message': 'One or more numeric values are invalid.'
                })
                skipped += 1
                continue
            if action == 'update':
                becoming_consumable = (
                    'is_consumable' in provided
                    and values['is_consumable'] is True
                    and existing.is_consumable is False
                )
                if becoming_consumable and (
                    AssetTracking.query.filter_by(item_id=existing.id).first()
                    or FixedAsset.query.filter_by(inventory_item_id=existing.id).first()
                ):
                    errors.append({
                        'row': row['row'], 'name': name,
                        'message': 'Cannot change this durable item to consumable because it has custody or fixed-asset history.'
                    })
                    skipped += 1
                    continue
                field_map = {
                    'name': name,
                    'category': values['category'],
                    'subcategory': values['subcategory'],
                    'unit_of_measure': values['unit_of_measure'],
                    'purchase_unit': values['purchase_unit'],
                    'units_per_purchase_unit': factor,
                    'reorder_level': reorder,
                    'unit_cost': unit_cost,
                    'billing_price': billing_price,
                    'is_consumable': values['is_consumable'],
                    'is_active': values['is_active'],
                    'preferred_supplier_id': values.get('supplier_id'),
                    'location_id': values.get('location_id'),
                    'department_id': values.get('department_id')
                }
                for field, field_value in field_map.items():
                    if field == 'name' or field in provided:
                        setattr(existing, field, field_value)
                updated += 1
            else:
                new_item = InventoryItem(
                    name=name,
                    category=values['category'],
                    subcategory=values['subcategory'],
                    unit_of_measure=values['unit_of_measure'],
                    purchase_unit=values['purchase_unit'],
                    units_per_purchase_unit=factor,
                    current_stock=stock,
                    reorder_level=reorder,
                    unit_cost=unit_cost,
                    billing_price=billing_price,
                    is_consumable=values['is_consumable'],
                    is_active=values['is_active'],
                    preferred_supplier_id=values.get('supplier_id'),
                    location_id=values.get('location_id'),
                    department_id=values.get('department_id')
                )
                db.session.add(new_item)
                db.session.flush()
                if stock > 0:
                    record_stock_movement(
                        new_item, 'IN', stock, 'Excel import',
                        unit_cost=unit_cost, balance_after=stock
                    )
                created += 1
        db.session.delete(batch)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return {'error': 'The import could not be saved. No changes were applied.'}, 500
    return {
        'created': created, 'updated': updated, 'skipped': skipped,
        'errors': errors
    }

@app.route('/export_inventory_csv')
def export_inventory_csv():
    if 'user' not in session:
        return redirect(url_for('login'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Item ID', 'Item', 'Category', 'Subcategory', 'Type', 'Unit',
        'On Hand', 'Reorder Level', 'Unit Cost', 'Billing Price',
        'Stock Value', 'Department', 'Location', 'Status'
    ])
    for item in InventoryItem.query.order_by(InventoryItem.name.asc()).all():
        stock_value = inventory_item_value(item)
        writer.writerow([
            spreadsheet_safe_cell(cell)
            for cell in (
                item.id,
                item.name,
                item.category,
                item.subcategory,
                'Consumable' if item.is_consumable else 'Durable asset',
                item.unit_of_measure,
                item.current_stock,
                item.reorder_level,
                f"{Decimal(item.unit_cost):.2f}" if item.unit_cost is not None else '',
                f"{Decimal(item.billing_price):.2f}" if item.billing_price is not None else '',
                f"{stock_value:.2f}" if stock_value is not None else '',
                item.department.name if item.department else '',
                item.location.name if item.location else '',
                'Active' if item.is_active else 'Inactive'
            )
        ])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={
            'Content-Disposition':
            'attachment;filename=thika_gymkhana_store_items.csv'
        }
    )

@app.route('/export_fixed_assets_csv')
def export_fixed_assets_csv():
    if 'user' not in session:
        return redirect(url_for('login'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Asset Tag', 'Name', 'Category', 'Subcategory', 'Status', 'Serial',
        'Acquisition Date', 'Acquisition Cost', 'Quantity', 'Salvage Value',
        'Useful Life Months', 'Monthly Depreciation', 'Accumulated Depreciation',
        'Net Book Value', 'Department', 'Location', 'Custodian', 'Supplier',
        'Disposal Date', 'Disposal Proceeds', 'Gain / Loss'
    ])
    total_cost = Decimal('0.00')
    total_accumulated = Decimal('0.00')
    total_nbv = Decimal('0.00')
    for asset in FixedAsset.query.order_by(FixedAsset.asset_tag.asc()).all():
        cost = Decimal(str(asset.acquisition_cost))
        accumulated = Decimal(str(asset.accumulated_depreciation))
        total_cost += cost
        total_accumulated += accumulated
        total_nbv += asset.net_book_value
        writer.writerow([
            spreadsheet_safe_cell(cell)
            for cell in (
                asset.asset_tag,
                asset.name,
                asset.category,
                asset.subcategory or '',
                asset.status,
                asset.serial_number or '',
                asset.acquisition_date.isoformat() if asset.acquisition_date else '',
                f"{cost:.2f}",
                asset.quantity,
                f"{Decimal(str(asset.salvage_value)):.2f}",
                asset.useful_life_months,
                f"{asset.monthly_depreciation:.2f}",
                f"{accumulated:.2f}",
                f"{asset.net_book_value:.2f}",
                asset.department.name if asset.department else '',
                asset.location or '',
                asset.custodian or '',
                asset.supplier.name if asset.supplier else '',
                asset.disposal_date.isoformat() if asset.disposal_date else '',
                (
                    f"{Decimal(str(asset.disposal_proceeds)):.2f}"
                    if asset.disposal_proceeds is not None else ''
                ),
                (
                    f"{Decimal(str(asset.gain_loss_on_disposal)):.2f}"
                    if asset.gain_loss_on_disposal is not None else ''
                )
            )
        ])
    writer.writerow([])
    writer.writerow([
        '', '', '', '', '', '', '', f"{total_cost:.2f}", '', '', '', '',
        f"{total_accumulated:.2f}", f"{total_nbv:.2f}"
    ])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={
            'Content-Disposition':
            'attachment;filename=thika_gymkhana_fixed_assets.csv'
        }
    )

@app.route('/export_depreciation_csv')
def export_depreciation_csv():
    if 'user' not in session:
        return redirect(url_for('login'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Period', 'Asset Tag', 'Asset Name', 'Amount',
        'Accumulated After', 'Created At', 'Created By'
    ])
    entries = DepreciationEntry.query.order_by(
        DepreciationEntry.period.desc(),
        DepreciationEntry.id.desc()
    ).all()
    for entry in entries:
        writer.writerow([
            spreadsheet_safe_cell(cell)
            for cell in (
                entry.period,
                entry.fixed_asset.asset_tag if entry.fixed_asset else '',
                entry.fixed_asset.name if entry.fixed_asset else '',
                f"{Decimal(str(entry.amount)):.2f}",
                f"{Decimal(str(entry.accumulated_after)):.2f}",
                entry.created_at.isoformat() if entry.created_at else '',
                entry.created_by or ''
            )
        ])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={
            'Content-Disposition':
            'attachment;filename=thika_gymkhana_depreciation.csv'
        }
    )

def transaction_service_lines(transaction):
    if transaction.lines:
        return [
            (
                line.service_name,
                int(line.quantity),
                Decimal(str(line.amount))
            )
            for line in transaction.lines
        ]
    return [(
        transaction.category,
        transaction.pax,
        Decimal(str(transaction.amount))
    )]

def bill_service_names(transaction):
    """Service names for list views. Quantities are a separate column."""
    return ', '.join(
        name for name, _quantity, _amount in transaction_service_lines(transaction)
    )

def filtered_audit_logs(args):
    query = AuditLog.query
    action = (args.get('action') or '').strip().upper()
    entity_type = (args.get('entity_type') or '').strip()
    search = (args.get('q') or '').strip()
    if action:
        query = query.filter(AuditLog.action == action)
    if entity_type:
        query = query.filter(AuditLog.entity_type == entity_type)
    if search:
        like = f'%{search.lower()}%'
        query = query.filter(or_(
            db.func.lower(db.func.coalesce(AuditLog.actor, '')).like(like),
            db.func.lower(AuditLog.action).like(like),
            db.func.lower(AuditLog.entity_type).like(like),
            db.func.lower(db.func.coalesce(AuditLog.entity_id, '')).like(like),
            db.func.lower(AuditLog.summary).like(like)
        ))
    return query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())

MPESA_STATEMENT_ALIASES = {
    'receipt': 'reference', 'receipt no': 'reference',
    'receipt number': 'reference', 'reference': 'reference',
    'ref': 'reference', 'mpesa code': 'reference',
    'm pesa code': 'reference', 'transaction code': 'reference',
    'code': 'reference',
    'amount': 'amount', 'paid amount': 'amount', 'value': 'amount',
    'credit': 'amount',
    'date': 'paid_at', 'paid at': 'paid_at', 'payment date': 'paid_at',
    'transaction date': 'paid_at', 'time': 'paid_at',
    'payer': 'payer_name', 'payer name': 'payer_name', 'name': 'payer_name',
    'customer': 'payer_name', 'customer name': 'payer_name',
    'account': 'account_number', 'account no': 'account_number',
    'account number': 'account_number', 'bill reference': 'account_number',
    'phone': 'account_number', 'msisdn': 'account_number'
}

def parse_mpesa_statement_csv(raw_text):
    rows = list(csv.reader(io.StringIO(raw_text)))
    rows = [
        row for row in rows
        if any(str(cell or '').strip() for cell in row)
    ]
    if not rows:
        raise ValueError("The statement file is empty.")
    header_index = {}
    for index, heading in enumerate(rows[0]):
        normalized = re.sub(
            r'[^a-z0-9]+', ' ', str(heading or '').strip().lower()
        ).strip()
        key = MPESA_STATEMENT_ALIASES.get(normalized)
        if key and key not in header_index:
            header_index[key] = index
    if 'reference' not in header_index or 'amount' not in header_index:
        raise ValueError(
            "The statement CSV must include Receipt/Reference and Amount columns."
        )

    parsed = []
    errors = []
    seen_references = set()

    def cell(row, key):
        index = header_index.get(key)
        if index is None or index >= len(row):
            return ''
        return str(row[index] or '').strip()

    for row_number, row in enumerate(rows[1:], start=2):
        if len(parsed) >= 2000:
            errors.append("The statement is limited to 2000 rows.")
            break
        reference = re.sub(r'\s+', '', cell(row, 'reference').upper())
        if not reference:
            errors.append(f"Row {row_number}: receipt/reference is required.")
            continue
        if len(reference) > 30 or not re.fullmatch(r'[A-Z0-9._-]+', reference):
            errors.append(
                f"Row {row_number}: receipt/reference must use up to 30 letters, digits, dots, dashes, or underscores."
            )
            continue
        if reference in seen_references:
            errors.append(
                f"Row {row_number}: duplicate receipt {reference} in the file."
            )
            continue
        seen_references.add(reference)
        raw_amount = cell(row, 'amount').replace(',', '').replace(' ', '')
        try:
            amount = Decimal(raw_amount).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
        except (InvalidOperation, ValueError):
            errors.append(f"Row {row_number}: amount is not a valid number.")
            continue
        if (
            not amount.is_finite() or amount <= 0
            or amount > Decimal('999999999.99')
        ):
            errors.append(f"Row {row_number}: amount must be positive and within range.")
            continue
        parsed.append({
            'reference': reference,
            'amount': amount,
            'paid_at': cell(row, 'paid_at')[:30] or None,
            'payer_name': cell(row, 'payer_name')[:120] or None,
            'account_number': cell(row, 'account_number')[:50] or None
        })

    if errors:
        message = '; '.join(errors[:3])
        if len(errors) > 3:
            message += f" (+{len(errors) - 3} more)"
        raise ValueError(f"Import rejected: {message}. No rows were imported.")
    if not parsed:
        raise ValueError("No statement rows were found.")
    return parsed

@app.route('/audit-log')
def audit_log_page():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    if os.path.isfile(
        os.path.join(app.static_folder, 'react', 'assets', 'index.js')
    ):
        return render_template('react_app.html')
    return redirect(url_for('admin_panel'))

@app.route('/mpesa-reconciliation')
def mpesa_reconciliation_page():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    if os.path.isfile(
        os.path.join(app.static_folder, 'react', 'assets', 'index.js')
    ):
        return render_template('react_app.html')
    return redirect(url_for('admin_panel'))

@app.route('/mpesa-reconciliation/template')
def download_mpesa_statement_template():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Receipt', 'Amount', 'Date', 'Payer', 'Account'])
    writer.writerow(['SXY1234567', '1500.00', '2026-01-31', 'Jane Guest', 'GUEST'])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={
            'Content-Disposition':
            'attachment;filename=mpesa_statement_template.csv'
        }
    )

@app.route('/mpesa-reconciliation/import', methods=['POST'])
def import_mpesa_statement():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    uploaded = request.files.get('file')
    if not uploaded or not uploaded.filename:
        flash("Choose a CSV statement file to import.", "error")
        return redirect(url_for('mpesa_reconciliation_page'))
    if not uploaded.filename.lower().endswith('.csv'):
        flash("The statement must be a CSV file.", "error")
        return redirect(url_for('mpesa_reconciliation_page'))
    raw = uploaded.read()
    if len(raw) > 2 * 1024 * 1024:
        flash("The statement file is larger than 2 MB.", "error")
        return redirect(url_for('mpesa_reconciliation_page'))
    try:
        parsed_rows = parse_mpesa_statement_csv(
            raw.decode('utf-8-sig', errors='replace')
        )
    except (ValueError, csv.Error) as exc:
        flash(str(exc), "error")
        return redirect(url_for('mpesa_reconciliation_page'))

    new_rows = []
    duplicates = 0
    for row in parsed_rows:
        if MpesaStatementLine.query.filter_by(
            reference=row['reference']
        ).first():
            duplicates += 1
            continue
        new_rows.append(row)
    if not new_rows:
        flash(
            f"No new statement rows were imported; {duplicates} already existed.",
            "error"
        )
        return redirect(url_for('mpesa_reconciliation_page'))

    matched_tx_ids = {
        line.matched_transaction_id
        for line in MpesaStatementLine.query.filter(
            MpesaStatementLine.matched_transaction_id.isnot(None)
        ).all()
    }
    matched_count = 0
    mismatch_count = 0
    unmatched_count = 0
    for row in new_rows:
        candidates = Transaction.query.filter(
            Transaction.status == 'Paid',
            Transaction.payment_method.in_(MPESA_PAYMENT_METHODS),
            db.func.upper(Transaction.reference) == row['reference']
        ).all()
        tx = None
        for candidate in candidates:
            try:
                candidate_amount = Decimal(str(candidate.amount))
            except InvalidOperation:
                continue
            if (
                candidate_amount == row['amount']
                and candidate.id not in matched_tx_ids
            ):
                tx = candidate
                break
        line = MpesaStatementLine(
            reference=row['reference'],
            amount=row['amount'],
            paid_at=row['paid_at'],
            payer_name=row['payer_name'],
            account_number=row['account_number'],
            imported_by=session.get('user')
        )
        if tx:
            line.matched_transaction_id = tx.id
            line.matched_by = session.get('user')
            line.matched_at = datetime.utcnow()
            matched_tx_ids.add(tx.id)
            matched_count += 1
        elif candidates:
            mismatch_count += 1
        else:
            unmatched_count += 1
        db.session.add(line)

    log_audit_event(
        'MPESA_STATEMENT_IMPORTED', 'mpesa_statement', None,
        f"M-Pesa statement imported: {len(new_rows)} new line(s), {matched_count} matched",
        {
            'imported': len(new_rows),
            'duplicates_skipped': duplicates,
            'matched': matched_count,
            'amount_mismatch': mismatch_count,
            'unmatched': unmatched_count
        }
    )
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        flash("The statement could not be saved. No rows were imported.", "error")
        return redirect(url_for('mpesa_reconciliation_page'))
    flash(
        f"Imported {len(new_rows)} statement line(s): {matched_count} matched, "
        f"{mismatch_count} amount mismatch(es), {unmatched_count} unmatched"
        + (f", {duplicates} duplicate(s) skipped." if duplicates else "."),
        "success"
    )
    return redirect(url_for('mpesa_reconciliation_page'))

@app.route('/mpesa-reconciliation/<int:line_id>/match', methods=['POST'])
def match_mpesa_statement_line(line_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    line = db.session.get(MpesaStatementLine, line_id)
    if not line:
        return "Statement line not found.", 404
    if line.matched_transaction_id:
        flash("This statement line is already matched.", "error")
        return redirect(url_for('mpesa_reconciliation_page'))
    transaction_id = request.form.get('transaction_id', '').strip()
    tx = db.session.get(Transaction, transaction_id) if transaction_id else None
    if (
        not tx or tx.status != 'Paid'
        or tx.payment_method not in MPESA_PAYMENT_METHODS
    ):
        flash("Select a paid M-Pesa bill to match.", "error")
        return redirect(url_for('mpesa_reconciliation_page'))
    try:
        tx_amount = Decimal(str(tx.amount))
    except InvalidOperation:
        tx_amount = Decimal('NaN')
    if not tx_amount.is_finite() or tx_amount != line.amount:
        flash(
            f"Amount mismatch: statement KSh {line.amount} and bill "
            f"KSh {tx.amount}. Correct the record before matching.",
            "error"
        )
        return redirect(url_for('mpesa_reconciliation_page'))
    if MpesaStatementLine.query.filter(
        MpesaStatementLine.id != line.id,
        MpesaStatementLine.matched_transaction_id == tx.id
    ).first():
        flash("That bill is already matched to another statement line.", "error")
        return redirect(url_for('mpesa_reconciliation_page'))
    line.matched_transaction_id = tx.id
    line.matched_by = session.get('user')
    line.matched_at = datetime.utcnow()
    log_audit_event(
        'MPESA_LINE_MATCHED', 'mpesa_statement', line.id,
        f"Statement line {line.reference} manually matched to bill {tx.id}",
        {
            'statement_reference': line.reference,
            'statement_amount': str(line.amount),
            'bill_id': tx.id,
            'bill_reference': tx.reference
        }
    )
    db.session.commit()
    flash(f"Statement line {line.reference} matched to bill {tx.id}.", "success")
    return redirect(url_for('mpesa_reconciliation_page'))

@app.route('/mpesa-reconciliation/<int:line_id>/unmatch', methods=['POST'])
def unmatch_mpesa_statement_line(line_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    line = db.session.get(MpesaStatementLine, line_id)
    if not line:
        return "Statement line not found.", 404
    if not line.matched_transaction_id:
        flash("This statement line is not matched.", "error")
        return redirect(url_for('mpesa_reconciliation_page'))
    old_transaction_id = line.matched_transaction_id
    line.matched_transaction_id = None
    line.matched_by = None
    line.matched_at = None
    log_audit_event(
        'MPESA_LINE_UNMATCHED', 'mpesa_statement', line.id,
        f"Statement line {line.reference} unmatched from bill {old_transaction_id}",
        {
            'statement_reference': line.reference,
            'bill_id': old_transaction_id
        }
    )
    db.session.commit()
    flash(f"Statement line {line.reference} unmatched.", "success")
    return redirect(url_for('mpesa_reconciliation_page'))

@app.route('/api/portal/<section>', methods=['GET'])
def api_portal(section):
    if 'user' not in session:
        return {'error': 'Authentication required.'}, 401

    if section == 'audit-log':
        if session.get('role') != 'admin':
            return {'error': 'Administrator access required.'}, 403
        try:
            page = max(1, int(request.args.get('page', '1')))
        except (TypeError, ValueError):
            page = 1
        per_page = 50
        query = filtered_audit_logs(request.args)
        total = query.count()
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        entries = query.offset((page - 1) * per_page).limit(per_page).all()
        serialized = []
        for entry in entries:
            details = None
            if entry.details:
                try:
                    details = json.loads(entry.details)
                except (TypeError, ValueError):
                    details = entry.details
            serialized.append({
                'id': entry.id,
                'created_at': (
                    entry.created_at.isoformat() if entry.created_at else None
                ),
                'actor': entry.actor,
                'action': entry.action,
                'entity_type': entry.entity_type,
                'entity_id': entry.entity_id,
                'summary': entry.summary,
                'details': details
            })
        return {
            'entries': serialized,
            'page': page,
            'pages': pages,
            'total': total,
            'filters': {
                'q': (request.args.get('q') or '').strip(),
                'action': (request.args.get('action') or '').strip().upper(),
                'entity_type': (request.args.get('entity_type') or '').strip()
            },
            'actions': [
                row[0] for row in db.session.query(AuditLog.action)
                .distinct().order_by(AuditLog.action).all()
            ],
            'entity_types': [
                row[0] for row in db.session.query(AuditLog.entity_type)
                .distinct().order_by(AuditLog.entity_type).all()
            ]
        }

    if section == 'stock-counts':
        counts = StockCount.query.order_by(
            StockCount.created_at.desc(), StockCount.id.desc()
        ).limit(100).all()
        return {
            'stock_counts': [
                serialize_stock_count(stock_count) for stock_count in counts
            ],
            'pending_count': StockCount.query.filter_by(
                status='PENDING'
            ).count()
        }

    if section == 'supplier-returns':
        returns = SupplierReturn.query.order_by(
            SupplierReturn.created_at.desc(), SupplierReturn.id.desc()
        ).limit(100).all()
        return {
            'supplier_returns': [
                serialize_supplier_return(record) for record in returns
            ]
        }

    if section == 'mpesa-reconciliation':
        if session.get('role') != 'admin':
            return {'error': 'Administrator access required.'}, 403
        lines = MpesaStatementLine.query.order_by(
            MpesaStatementLine.imported_at.desc(),
            MpesaStatementLine.id.desc()
        ).limit(500).all()
        paid_mpesa = Transaction.query.filter(
            Transaction.status == 'Paid',
            Transaction.payment_method.in_(MPESA_PAYMENT_METHODS)
        ).order_by(Transaction.date.desc(), Transaction.id.desc()).all()
        paid_by_id = {transaction.id: transaction for transaction in paid_mpesa}
        matched_ids = {
            line.matched_transaction_id
            for line in MpesaStatementLine.query.filter(
                MpesaStatementLine.matched_transaction_id.isnot(None)
            ).all()
        }
        reference_candidates = {}
        for transaction in paid_mpesa:
            key = (transaction.reference or '').strip().upper()
            reference_candidates.setdefault(key, []).append(transaction)
        line_rows = []
        statement_total = Decimal('0.00')
        matched_total = Decimal('0.00')
        unmatched_count = 0
        unmatched_total = Decimal('0.00')
        mismatch_count = 0
        match_count = 0
        for line in lines:
            statement_total += line.amount
            matched_tx = (
                paid_by_id.get(line.matched_transaction_id)
                or (
                    db.session.get(Transaction, line.matched_transaction_id)
                    if line.matched_transaction_id else None
                )
            )
            candidates = reference_candidates.get(
                (line.reference or '').strip().upper(), []
            )
            if matched_tx:
                status = 'MATCHED'
                match_count += 1
                matched_total += line.amount
            else:
                amount_matches = False
                for candidate in candidates:
                    try:
                        if Decimal(str(candidate.amount)) == line.amount:
                            amount_matches = True
                            break
                    except InvalidOperation:
                        continue
                if candidates and not amount_matches:
                    status = 'AMOUNT_MISMATCH'
                    mismatch_count += 1
                else:
                    status = 'UNMATCHED'
                unmatched_count += 1
                unmatched_total += line.amount
            line_rows.append({
                'id': line.id,
                'reference': line.reference,
                'amount': str(line.amount),
                'paid_at': line.paid_at,
                'payer_name': line.payer_name,
                'account_number': line.account_number,
                'imported_by': line.imported_by,
                'imported_at': (
                    line.imported_at.isoformat() if line.imported_at else None
                ),
                'status': status,
                'matched_bill': {
                    'id': matched_tx.id,
                    'date': matched_tx.date,
                    'customer_name': matched_tx.customer_display,
                    'amount': matched_tx.amount,
                    'reference': matched_tx.reference,
                    'status': matched_tx.status,
                    'payment_method': display_payment_method(
                        matched_tx.payment_method
                    )
                } if matched_tx else None,
                'matched_by': line.matched_by,
                'matched_at': (
                    line.matched_at.isoformat() if line.matched_at else None
                )
            })
        unmatched_bills = []
        missing_total = Decimal('0.00')
        for transaction in paid_mpesa:
            if transaction.id in matched_ids:
                continue
            try:
                bill_amount = Decimal(str(transaction.amount))
            except InvalidOperation:
                bill_amount = Decimal('0.00')
            missing_total += bill_amount
            unmatched_bills.append({
                'id': transaction.id,
                'date': transaction.date,
                'customer_name': transaction.customer_display,
                'amount': transaction.amount,
                'reference': transaction.reference,
                'payment_method': display_payment_method(
                    transaction.payment_method
                ),
                'confirmed_by': transaction.confirmed_by,
                'category': transaction.category,
                'service_summary': bill_service_names(transaction)
            })
        return {
            'lines': line_rows,
            'unmatched_bills': unmatched_bills[:250],
            'summary': {
                'statement_count': len(lines),
                'statement_total': str(statement_total),
                'matched_count': match_count,
                'matched_total': str(matched_total),
                'unmatched_count': unmatched_count,
                'unmatched_total': str(unmatched_total),
                'mismatch_count': mismatch_count,
                'missing_bill_count': len(unmatched_bills),
                'missing_bill_total': str(missing_total)
            },
            'paybill': get_setting('mpesa_paybill', PAYBILL_NUMBER)
        }

    if section == 'bills':
        search = request.args.get('q', '').strip()
        status_filter = request.args.get('status', '').strip()
        date_filter = request.args.get('date', '').strip()
        try:
            page = max(1, int(request.args.get('page', '1')))
        except (TypeError, ValueError):
            page = 1
        per_page = 25
        query = filtered_bills(request.args)
        total = query.count()
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        bills = query.offset(
            (page - 1) * per_page
        ).limit(per_page).all()
        return {
            'query': search,
            'status': status_filter,
            'date': date_filter,
            'page': page,
            'pages': pages,
            'total': total,
            'bills': [{
                'id': bill.id,
                'date': bill.date,
                'customer_name': bill.customer_display,
                'category': bill.category,
                'service_summary': bill_service_names(bill),
                'amount': bill.amount,
                'status': bill.status,
                'payment_method': display_payment_method(
                    bill.payment_method
                ),
                'reference': bill.reference,
                'guest_pax': bill.guest_pax or 1,
                'pax': bill.pax
            } for bill in bills]
        }

    if section == 'legacy-bills':
        if session.get('role') != 'admin':
            return {'error': 'Administrator access required.'}, 403
        search = request.args.get('q', '').strip().lower()
        query = Transaction.query.filter(Transaction.is_legacy.is_(True))
        if search:
            like = f'%{search}%'
            query = query.filter(or_(
                db.func.lower(Transaction.id).like(like),
                db.func.lower(Transaction.customer_name).like(like),
                db.func.lower(Transaction.category).like(like),
                db.func.lower(Transaction.reference).like(like),
                Transaction.date.like(like)
            ))
        total = query.count()
        bills = query.order_by(
            Transaction.date.desc(), Transaction.id.desc()
        ).limit(200).all()
        return {
            'total': total,
            'bills': [{
                'id': bill.id,
                'date': bill.date,
                'customer_name': bill.customer_display,
                'category': bill.category,
                'amount': bill.amount,
                'payment_method': display_payment_method(
                    bill.payment_method
                ),
                'reference': bill.reference,
                'pax': bill.guest_pax,
                'created_by': bill.created_by
            } for bill in bills]
        }

    if section == 'admin':
        if session.get('role') != 'admin':
            return {'error': 'Administrator access required.'}, 403
        return {
            'users': [{
                'username': user.username,
                'name': user.name,
                'role': user.role,
                'is_active': bool(user.is_active)
            } for user in User.query.order_by(User.username).all()],
            'mpesa_paybill': get_setting('mpesa_paybill', PAYBILL_NUMBER),
            'services': [{
                'name': service.name,
                'price': str(service.price),
                'account_number': service.account_number,
                'charge_per_guest': bool(service.charge_per_guest)
            } for service in Service.query.order_by(Service.name).all()]
        }

    if section in {'expenses', 'procurement-analytics'}:
        expenses = get_expenses()
        payments = PaymentHistory.query.order_by(PaymentHistory.id.asc()).all()
        payments_by_expense = {}
        for payment in payments:
            payments_by_expense.setdefault(payment.expense_id, []).append({
                'id': payment.id,
                'amount': payment.amount,
                'date': payment.date,
                'paid_by': payment.paid_by,
                'invoice_ref': payment.invoice_ref,
                'receipt_file': payment.receipt_file,
                'receipt_note': payment.receipt_note,
                'variance_reason': payment.variance_reason
            })
        if section == 'expenses':
            selected_type = request.args.get('type', 'ALL').upper()
            filtered = [
                expense for expense in expenses
                if selected_type == 'ALL' or expense.doc_type.upper() == selected_type
            ]
            return {
                'expenses': [
                    serialize_expense(
                        expense,
                        payments_by_expense.get(expense.id, [])
                    )
                    for expense in filtered
                ],
                'suppliers': [{
                    'id': supplier.id,
                    'name': supplier.name,
                    'contact_person': supplier.contact_person,
                    'phone': supplier.phone,
                    'email': supplier.email,
                    'address': supplier.address,
                    'is_active': supplier.is_active,
                    'payment_terms_days': supplier.payment_terms_days
                } for supplier in Supplier.query.order_by(Supplier.name).all()],
                'departments': [{
                    'id': department.id,
                    'name': department.name
                } for department in Department.query.order_by(Department.name).all()],
                'categories': list(PROCUREMENT_CATEGORIES),
                'inventory_items': [{
                    'id': item.id,
                    'name': item.name,
                    'category': item.category,
                    'subcategory': item.subcategory,
                    'unit_of_measure': item.unit_of_measure,
                    'purchase_unit': item.purchase_unit,
                    'units_per_purchase_unit': float(item.units_per_purchase_unit),
                    'current_stock': float(item.current_stock),
                    'unit_cost': (
                        str(item_unit_cost(item))
                        if item_unit_cost(item) is not None else None
                    ),
                    'is_consumable': item.is_consumable,
                    'is_active': item.is_active
                } for item in InventoryItem.query.order_by(InventoryItem.name).all()],
                'counts': {
                    'all': len(expenses),
                    'lpo': sum(expense.doc_type == 'LPO' for expense in expenses),
                    'bill': sum(expense.doc_type == 'Bill' for expense in expenses),
                    'recovery': sum(expense.doc_type == 'Recovery' for expense in expenses)
                },
                'spend_month': str(sum(
                    (Decimal(payment.amount) for payment in payments
                     if payment.date.startswith(datetime.now().strftime('%Y-%m'))),
                    Decimal('0.00')
                )),
                'spend_year': str(sum(
                    (Decimal(payment.amount) for payment in payments
                     if payment.date.startswith(datetime.now().strftime('%Y'))),
                    Decimal('0.00')
                ))
            }

        status_counts = {
            'Fulfilled': 0, 'Partially Paid': 0, 'Pending': 0,
            'Pending Approval': 0, 'Rejected': 0
        }
        records = []
        cost_centers = {}
        totals = {'committed': Decimal('0.00'), 'savings': Decimal('0.00'),
                  'overpay': Decimal('0.00'), 'partial': Decimal('0.00')}
        for expense in expenses:
            estimated = Decimal(expense.estimated_amount)
            actual = Decimal(expense.actual_amount)
            if expense.doc_type == 'LPO' and expense.status not in {'Pending Approval', 'Rejected'}:
                totals['committed'] += estimated
            if expense.status == 'Fulfilled':
                status_counts['Fulfilled'] += 1
                variance = estimated - actual
                if variance > 0:
                    totals['savings'] += variance
                    variance_type = 'Favorable Savings'
                elif variance < 0:
                    totals['overpay'] += abs(variance)
                    variance_type = 'Overpayment'
                else:
                    variance_type = 'Exact Match'
            elif expense.status == 'Partially Paid':
                status_counts['Partially Paid'] += 1
                totals['partial'] += max(estimated - actual, Decimal('0.00'))
                variance_type = 'Partial Balance Due'
            elif expense.status in {'Pending Approval', 'Rejected'}:
                status_counts[expense.status] += 1
                variance_type = None
            else:
                status_counts['Pending'] += 1
                variance_type = None
            cost_centers[expense.caretaker_name] = (
                cost_centers.get(expense.caretaker_name, Decimal('0.00')) + actual
            )
            if variance_type:
                records.append({
                    'id': expense.id,
                    'date': expense.date_created,
                    'item': expense.item_description,
                    'audit_ref': expense.audit_ref,
                    'invoice_ref': expense.invoice_ref,
                    'variance_type': variance_type,
                    'variance_amount': str(
                        abs(estimated - actual) if expense.status == 'Fulfilled'
                        else max(estimated - actual, Decimal('0.00'))
                    )
                })
        spend_by_supplier = {}
        spend_by_department = {}
        spend_by_category = {}
        receipt_status_counts = {}
        match_status_counts = {}
        price_variance_total = Decimal('0.00')
        price_variance_records = []
        received_value_total = Decimal('0.00')
        outstanding_receipt_value = Decimal('0.00')
        for expense in expenses:
            receipt_status = (
                expense.receipt_status or expense_receipt_status(expense)
            )
            receipt_status_counts[receipt_status] = (
                receipt_status_counts.get(receipt_status, 0) + 1
            )
            match_status = expense_match_status(expense)
            match_status_counts[match_status] = (
                match_status_counts.get(match_status, 0) + 1
            )
            received = expense_received_value(expense)
            received_value_total += received
            outstanding_receipt_value += sum(
                (
                    Decimal(str(line.unit_cost))
                    * max(expense_line_outstanding(line), 0)
                    for line in expense.lines
                ),
                Decimal('0.00')
            )
            variance = expense_price_variance(expense)
            price_variance_total += variance
            if variance != Decimal('0.00'):
                price_variance_records.append({
                    'id': expense.id,
                    'date': expense.date_created,
                    'supplier': (
                        expense.supplier.name if expense.supplier
                        else 'Unassigned supplier'
                    ),
                    'amount': str(variance)
                })
            expense_payments = payments_by_expense.get(expense.id, [])
            paid_total = sum(
                (Decimal(str(payment['amount'])) for payment in expense_payments),
                Decimal('0.00')
            )
            supplier_name = (
                expense.supplier.name if expense.supplier
                else 'Unassigned supplier'
            )
            department_name = (
                expense.department.name if expense.department
                else 'Unassigned department'
            )
            spend_by_supplier[supplier_name] = (
                spend_by_supplier.get(supplier_name, Decimal('0.00')) + paid_total
            )
            spend_by_department[department_name] = (
                spend_by_department.get(department_name, Decimal('0.00'))
                + paid_total
            )
            ordered_total = expense_ordered_value(expense)
            if ordered_total > 0 and paid_total > 0:
                for line in expense.lines:
                    share = (
                        paid_total * Decimal(str(line.line_total)) / ordered_total
                    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    spend_by_category[line.category] = (
                        spend_by_category.get(line.category, Decimal('0.00'))
                        + share
                    )
            elif paid_total > 0:
                spend_by_category['General'] = (
                    spend_by_category.get('General', Decimal('0.00'))
                    + paid_total
                )
        ap_buckets = {
            'current': Decimal('0.00'),
            '1_30': Decimal('0.00'),
            '31_60': Decimal('0.00'),
            '61_90': Decimal('0.00'),
            'over_90': Decimal('0.00')
        }
        ap_rows = []
        ap_total = Decimal('0.00')
        ap_overdue = Decimal('0.00')
        today_date = datetime.now().date()
        for expense in expenses:
            if expense.status not in {'Pending Purchase', 'Partially Paid'}:
                continue
            try:
                estimated = Decimal(expense.estimated_amount)
                actual = Decimal(expense.actual_amount)
            except InvalidOperation:
                continue
            balance = max(estimated - actual, Decimal('0.00'))
            if balance <= 0:
                continue
            due_date = None
            try:
                if expense.due_date:
                    due_date = datetime.strptime(
                        expense.due_date[:10], '%Y-%m-%d'
                    ).date()
                elif expense.invoice_date:
                    due_date = datetime.strptime(
                        expense.invoice_date[:10], '%Y-%m-%d'
                    ).date() + timedelta(days=30)
                else:
                    due_date = datetime.strptime(
                        (expense.date_created or '')[:10], '%Y-%m-%d'
                    ).date() + timedelta(days=30)
            except ValueError:
                due_date = today_date
            days_overdue = (today_date - due_date).days
            if days_overdue <= 0:
                bucket = 'current'
            elif days_overdue <= 30:
                bucket = '1_30'
            elif days_overdue <= 60:
                bucket = '31_60'
            elif days_overdue <= 90:
                bucket = '61_90'
            else:
                bucket = 'over_90'
            ap_buckets[bucket] += balance
            ap_total += balance
            if days_overdue > 0:
                ap_overdue += balance
            ap_rows.append({
                'id': expense.id,
                'doc_type': expense.doc_type,
                'supplier': (
                    expense.supplier.name if expense.supplier
                    else 'Unassigned supplier'
                ),
                'department': (
                    expense.department.name if expense.department
                    else 'Unassigned department'
                ),
                'invoice_ref': expense.invoice_ref,
                'invoice_date': expense.invoice_date,
                'due_date': due_date.isoformat(),
                'balance': str(balance),
                'days_overdue': max(days_overdue, 0),
                'bucket': bucket
            })
        ap_rows.sort(key=lambda row: row['days_overdue'], reverse=True)
        return {
            **{name: str(amount) for name, amount in totals.items()},
            'status_counts': status_counts,
            'receipt_status_counts': receipt_status_counts,
            'match_status_counts': match_status_counts,
            'received_value_total': str(received_value_total),
            'outstanding_receipt_value': str(outstanding_receipt_value),
            'price_variance_total': str(price_variance_total),
            'price_variance_records': price_variance_records,
            'ap_aging': {
                'buckets': {
                    key: str(value) for key, value in ap_buckets.items()
                },
                'total': str(ap_total),
                'overdue_total': str(ap_overdue),
                'rows': ap_rows
            },
            'spend_by_supplier': [
                {'name': name, 'amount': str(amount)}
                for name, amount in sorted(
                    spend_by_supplier.items(),
                    key=lambda pair: pair[1], reverse=True
                )
            ],
            'spend_by_department': [
                {'name': name, 'amount': str(amount)}
                for name, amount in sorted(
                    spend_by_department.items(),
                    key=lambda pair: pair[1], reverse=True
                )
            ],
            'spend_by_category': [
                {'name': name, 'amount': str(amount)}
                for name, amount in sorted(
                    spend_by_category.items(),
                    key=lambda pair: pair[1], reverse=True
                )
            ],
            'cost_centers': [
                {'name': name, 'amount': str(amount)}
                for name, amount in sorted(
                    cost_centers.items(), key=lambda pair: pair[1], reverse=True
                )
            ],
            'records': records
        }

    if section == 'locations':
        locations = InventoryLocation.query.order_by(
            InventoryLocation.name
        ).all()
        rows = []
        for location in locations:
            movements = StockMovement.query.filter_by(
                location_id=location.id
            ).all()
            by_item = {}
            for movement in movements:
                if movement.movement_type in {'IN', 'ADJUSTMENT_IN'}:
                    sign = 1
                elif movement.movement_type in {'OUT', 'ADJUSTMENT_OUT'}:
                    sign = -1
                else:
                    continue
                unit_cost = item_unit_cost(movement.item) or Decimal('0.00')
                entry = by_item.setdefault(movement.item_id, {
                    'name': movement.item.name,
                    'unit_of_measure': movement.item.unit_of_measure,
                    'quantity': Decimal('0.000'),
                    'value': Decimal('0.00')
                })
                entry['quantity'] += sign * movement.quantity
                entry['value'] += sign * movement.quantity * unit_cost
            item_rows = [
                {
                    'id': item_id,
                    'name': data['name'],
                    'unit_of_measure': data['unit_of_measure'],
                    'quantity': float(data['quantity']),
                    'value': float(data['value'])
                }
                for item_id, data in by_item.items()
                if data['quantity'] != 0
            ]
            rows.append({
                'id': location.id,
                'name': location.name,
                'is_active': location.is_active,
                'item_count': len(item_rows),
                'total_units': float(sum(
                    (Decimal(str(row['quantity'])) for row in item_rows),
                    Decimal('0.000')
                )),
                'total_value': float(sum(
                    (Decimal(str(row['value'])) for row in item_rows),
                    Decimal('0.00')
                )),
                'items': item_rows
            })
        return {'locations': rows}

    if section == 'billing':
        services = Service.query.order_by(Service.name).all()
        items = InventoryItem.query.filter(
            InventoryItem.is_active.is_(True),
            InventoryItem.billing_price.isnot(None),
            InventoryItem.billing_price > 0
        ).order_by(InventoryItem.name).all()
        recent = Transaction.query.order_by(
            Transaction.date.desc(), Transaction.id.desc()
        ).limit(12).all()
        return {
            'services': [{
                'name': service.name,
                'price': str(service.price),
                'account_number': service.account_number,
                'charge_per_guest': bool(service.charge_per_guest)
            } for service in services],
            'items': [{
                'id': item.id,
                'name': item.name,
                'category': item.category,
                'unit_of_measure': item.unit_of_measure,
                'current_stock': float(item.current_stock),
                'billing_price': str(item.billing_price),
                'location': item.location.name if item.location else None
            } for item in items],
            'transactions': [{
                'id': transaction.id,
                'date': transaction.date,
                'customer_name': transaction.customer_display,
                'category': transaction.category,
                'service_summary': bill_service_names(transaction),
                'guest_pax': transaction.guest_pax,
                'amount': transaction.amount,
                'status': transaction.status,
                'payment_method': display_payment_method(
                    transaction.payment_method
                ),
                'reference': transaction.reference
            } for transaction in recent]
        }

    if section == 'reorder-worklist':
        items = InventoryItem.query.filter(
            InventoryItem.is_active.is_(True),
            InventoryItem.current_stock <= InventoryItem.reorder_level
        ).order_by(InventoryItem.name).all()
        rows = []
        total_value = Decimal('0.00')
        for item in items:
            suggested = max(
                item.reorder_level * 2 - item.current_stock,
                item.reorder_level,
                Decimal('0.001')
            ).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)
            cost = item_unit_cost(item)
            value = (
                (cost * suggested).quantize(
                    Decimal('0.01'), rounding=ROUND_HALF_UP
                )
                if cost is not None else None
            )
            if value is not None:
                total_value += value
            rows.append({
                'id': item.id,
                'name': item.name,
                'category': item.category,
                'unit_of_measure': item.unit_of_measure,
                'current_stock': float(item.current_stock),
                'reorder_level': float(item.reorder_level),
                'suggested_quantity': float(suggested),
                'unit_cost': str(cost) if cost is not None else None,
                'estimated_value': str(value) if value is not None else None,
                'preferred_supplier_id': item.preferred_supplier_id,
                'preferred_supplier': (
                    item.preferred_supplier.name
                    if item.preferred_supplier else None
                ),
                'location': item.location.name if item.location else None
            })
        return {
            'items': rows,
            'summary': {
                'count': len(rows),
                'estimated_value': str(total_value)
            },
            'suppliers': [{
                'id': supplier.id,
                'name': supplier.name,
                'is_active': supplier.is_active,
                'payment_terms_days': supplier.payment_terms_days
            } for supplier in Supplier.query.filter_by(
                is_active=True
            ).order_by(Supplier.name).all()],
            'departments': [{
                'id': department.id,
                'name': department.name
            } for department in Department.query.order_by(Department.name).all()]
        }

    if section == 'recovery-receivables':
        receivables = RecoveryReceivable.query.order_by(
            RecoveryReceivable.created_at.desc()
        ).all()
        today = datetime.now().date()
        rows = []
        summary_outstanding = Decimal('0.00')
        summary_overdue_amount = Decimal('0.00')
        summary_settled = Decimal('0.00')
        summary_written_off = Decimal('0.00')
        open_count = 0
        overdue_count = 0
        settled_count = 0
        written_off_count = 0
        aging = {
            'current': Decimal('0.00'),
            '1_30': Decimal('0.00'),
            '31_60': Decimal('0.00'),
            '61_90': Decimal('0.00'),
            'over_90': Decimal('0.00')
        }
        for receivable in receivables:
            balance = receivable.balance
            settled = Decimal(str(receivable.amount_settled))
            amount = Decimal(str(receivable.amount))
            summary_settled += settled
            days_overdue = 0
            if receivable.due_date and receivable.due_date < today:
                days_overdue = (today - receivable.due_date).days
            if receivable.status in {'OPEN', 'PARTIALLY_SETTLED'}:
                open_count += 1
                summary_outstanding += balance
                if days_overdue > 0:
                    overdue_count += 1
                    summary_overdue_amount += balance
                    if days_overdue <= 30:
                        aging['1_30'] += balance
                    elif days_overdue <= 60:
                        aging['31_60'] += balance
                    elif days_overdue <= 90:
                        aging['61_90'] += balance
                    else:
                        aging['over_90'] += balance
                else:
                    aging['current'] += balance
            elif receivable.status == 'SETTLED':
                settled_count += 1
            elif receivable.status == 'WRITTEN_OFF':
                written_off_count += 1
                summary_written_off += max(amount - settled, Decimal('0.00'))
            rows.append({
                'id': receivable.id,
                'reference': receivable.reference,
                'asset_tracking_id': receivable.asset_tracking_id,
                'transfer_id': receivable.transfer_id,
                'fixed_asset_id': receivable.fixed_asset_id,
                'legacy_expense_id': receivable.legacy_expense_id,
                'borrower': receivable.borrower_name,
                'department_id': receivable.department_id,
                'department': (
                    receivable.department.name if receivable.department else None
                ),
                'description': receivable.description,
                'basis': receivable.basis,
                'amount': str(amount),
                'amount_settled': str(settled),
                'balance': str(balance),
                'issue_date': (
                    receivable.issue_date.isoformat()
                    if receivable.issue_date else None
                ),
                'due_date': (
                    receivable.due_date.isoformat()
                    if receivable.due_date else None
                ),
                'status': receivable.status,
                'is_overdue': receivable.is_overdue,
                'days_overdue': days_overdue,
                'notes': receivable.notes,
                'written_off_at': (
                    receivable.written_off_at.isoformat()
                    if receivable.written_off_at else None
                ),
                'written_off_by': receivable.written_off_by,
                'write_off_reason': receivable.write_off_reason,
                'created_by': receivable.created_by,
                'created_at': (
                    receivable.created_at.isoformat()
                    if receivable.created_at else None
                ),
                'settlements': [{
                    'id': settlement.id,
                    'amount': str(settlement.amount),
                    'settled_on': (
                        settlement.settled_on.isoformat()
                        if settlement.settled_on else None
                    ),
                    'method': settlement.method,
                    'reference': settlement.reference,
                    'notes': settlement.notes,
                    'recorded_by': settlement.recorded_by,
                    'created_at': (
                        settlement.created_at.isoformat()
                        if settlement.created_at else None
                    )
                } for settlement in receivable.settlements]
            })
        return {
            'receivables': rows,
            'summary': {
                'open_count': open_count,
                'outstanding': str(summary_outstanding),
                'overdue_count': overdue_count,
                'overdue_amount': str(summary_overdue_amount),
                'settled_count': settled_count,
                'total_settled': str(summary_settled),
                'written_off_count': written_off_count,
                'written_off_amount': str(summary_written_off)
            },
            'aging': {key: str(value) for key, value in aging.items()},
            'methods': sorted(RECOVERY_SETTLEMENT_METHODS)
        }

    if section == 'fixed-assets':
        assets = FixedAsset.query.order_by(FixedAsset.asset_tag.asc()).all()
        active_assets = [
            asset for asset in assets
            if asset.status in DEPRECIABLE_STATUSES and asset.is_capitalized
        ]
        total_cost = sum(
            (Decimal(str(asset.acquisition_cost)) for asset in active_assets),
            Decimal('0.00')
        )
        total_accumulated = sum(
            (
                Decimal(str(asset.accumulated_depreciation))
                for asset in active_assets
            ),
            Decimal('0.00')
        )
        total_nbv = sum(
            (asset.net_book_value for asset in active_assets),
            Decimal('0.00')
        )
        monthly_depreciation = sum(
            (asset.monthly_depreciation for asset in active_assets),
            Decimal('0.00')
        )
        entries = DepreciationEntry.query.order_by(
            DepreciationEntry.period.desc(),
            DepreciationEntry.id.desc()
        ).limit(250).all()
        periods = sorted(
            {entry.period for entry in DepreciationEntry.query.all()},
            reverse=True
        )
        return {
            'assets': [serialize_fixed_asset(asset) for asset in assets],
            'summary': {
                'total_cost': str(total_cost),
                'total_accumulated': str(total_accumulated),
                'total_nbv': str(total_nbv),
                'monthly_depreciation': str(monthly_depreciation),
                'active_count': len(active_assets),
                'disposed_count': sum(
                    asset.status in {'DISPOSED', 'LOST'} for asset in assets
                ),
                'entry_count': DepreciationEntry.query.count(),
                'current_period': datetime.now().strftime('%Y-%m'),
                'periods': periods
            },
            'depreciation_entries': [{
                'id': entry.id,
                'fixed_asset_id': entry.fixed_asset_id,
                'asset_tag': (
                    entry.fixed_asset.asset_tag if entry.fixed_asset else None
                ),
                'asset_name': (
                    entry.fixed_asset.name if entry.fixed_asset else None
                ),
                'period': entry.period,
                'amount': str(entry.amount),
                'accumulated_after': str(entry.accumulated_after),
                'created_at': (
                    entry.created_at.isoformat() if entry.created_at else None
                ),
                'created_by': entry.created_by
            } for entry in entries],
            'categories': list(FIXED_ASSET_CATEGORIES),
            'departments': [{
                'id': department.id,
                'name': department.name
            } for department in Department.query.order_by(Department.name).all()],
            'suppliers': [{
                'id': supplier.id,
                'name': supplier.name,
                'is_active': supplier.is_active
            } for supplier in Supplier.query.order_by(Supplier.name).all()],
            'inventory_items': [{
                'id': item.id,
                'name': item.name,
                'category': item.category,
                'subcategory': item.subcategory,
                'unit_of_measure': item.unit_of_measure,
                'purchase_unit': item.purchase_unit,
                'units_per_purchase_unit': float(item.units_per_purchase_unit),
                'current_stock': float(item.current_stock),
                'unit_cost': (
                    str(item_unit_cost(item))
                    if item_unit_cost(item) is not None else None
                ),
                'is_active': item.is_active,
                'location': item.location.name if item.location else None
            } for item in InventoryItem.query.filter_by(
                is_consumable=False
            ).order_by(InventoryItem.name).all()]
        }

    if section == 'transfers':
        transfers = []
        today = datetime.now().date()
        recovery_by_transfer = {
            receivable.transfer_id: receivable.reference
            for receivable in RecoveryReceivable.query.filter(
                RecoveryReceivable.transfer_id.isnot(None)
            ).all()
        }
        for transfer in get_transfers():
            try:
                overdue = (
                    transfer.status == 'Active' and bool(transfer.return_date)
                    and datetime.strptime(transfer.return_date, '%Y-%m-%d').date() < today
                )
            except ValueError:
                overdue = False
            transfers.append({
                'id': transfer.id,
                'date_sent': transfer.date_sent,
                'origin': transfer.origin,
                'destination': transfer.destination,
                'department_id': transfer.department_id,
                'department': (
                    transfer.department.name if transfer.department
                    else transfer.destination
                ),
                'requested_by': transfer.requested_by,
                'approved_by': transfer.approved_by,
                'reconciled_by': transfer.reconciled_by,
                'custodian': transfer.custodian,
                'return_date': transfer.return_date,
                'status': transfer.status,
                'discrepancy_notes': transfer.discrepancy_notes,
                'recovery_bill_id': transfer.recovery_bill_id,
                'recovery_receivable_reference': recovery_by_transfer.get(transfer.id),
                'is_overdue': overdue,
                'items': [{
                    'item_id': item.item_id,
                    'asset_tracking_id': item.asset_tracking_id,
                    'name': item.name,
                    'sent': float(item.sent),
                    'returned_good': float(item.returned_good),
                    'damaged': float(item.damaged),
                    'missing': float(item.missing),
                    'unit_cost_at_issue': (
                        str(item.unit_cost_at_issue)
                        if item.unit_cost_at_issue is not None else None
                    ),
                    'recovery_value': (
                        str((
                            Decimal(item.unit_cost_at_issue)
                            * (item.damaged + item.missing)
                        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
                        if item.unit_cost_at_issue is not None else None
                    )
                } for item in TransferItem.query.filter_by(transfer_id=transfer.id).all()]
            })
        durable_items = InventoryItem.query.filter_by(
            is_consumable=False
        ).order_by(InventoryItem.name).all()
        durable_ids = [item.id for item in durable_items]
        location_balances = {}
        if durable_ids:
            movement_totals = db.session.query(
                StockMovement.item_id,
                StockMovement.location_id,
                StockMovement.movement_type,
                db.func.sum(StockMovement.quantity)
            ).filter(
                StockMovement.item_id.in_(durable_ids),
                StockMovement.location_id.isnot(None)
            ).group_by(
                StockMovement.item_id,
                StockMovement.location_id,
                StockMovement.movement_type
            ).all()
            for item_id, location_id, movement_type, quantity in movement_totals:
                if movement_type in {'IN', 'ADJUSTMENT_IN'}:
                    sign = 1
                elif movement_type in {'OUT', 'ADJUSTMENT_OUT'}:
                    sign = -1
                else:
                    continue
                location_balances.setdefault(item_id, {})
                key = str(location_id)
                location_balances[item_id][key] = (
                    location_balances[item_id].get(key, Decimal('0')) +
                    sign * quantity
                )
        inventory_items = []
        for item in durable_items:
            balances = {
                key: float(value)
                for key, value in location_balances.get(item.id, {}).items()
                if value != 0
            }
            if not balances and item.location_id and item.current_stock > 0:
                balances[str(item.location_id)] = float(item.current_stock)
            inventory_items.append({
                'id': item.id,
                'name': item.name,
                'current_stock': float(item.current_stock),
                'unit_of_measure': item.unit_of_measure,
                'purchase_unit': item.purchase_unit,
                'units_per_purchase_unit': float(item.units_per_purchase_unit),
                'unit_cost': (
                    str(item_unit_cost(item))
                    if item_unit_cost(item) is not None else None
                ),
                'is_active': item.is_active,
                'location': item.location.name if item.location else None,
                'location_balances': balances
            })
        return {
            'transfers': transfers,
            'inventory_items': inventory_items,
            'departments': [{
                'id': department.id,
                'name': department.name
            } for department in Department.query.order_by(Department.name).all()],
            'locations': [{
                'id': location.id,
                'name': location.name,
                'is_active': location.is_active
            } for location in InventoryLocation.query.order_by(InventoryLocation.name).all()],
            'today': datetime.now().date().isoformat(),
            'active_count': sum(transfer['status'] in {'Active', 'Discrepancy'} for transfer in transfers),
            'overdue_count': sum(transfer['is_overdue'] for transfer in transfers),
            'discrepancy_count': sum(transfer['status'] == 'Discrepancy' for transfer in transfers)
        }

    if section == 'attendance':
        selected_date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))
        selected_end_date = request.args.get('end_date', selected_date)
        max_date = attendance_current_month_end().isoformat()
        if not is_valid_iso_date(selected_date) or not is_valid_iso_date(selected_end_date):
            return {'error': 'Dates must use YYYY-MM-DD format.'}, 400
        start_day = datetime.strptime(selected_date, '%Y-%m-%d').date()
        end_day = datetime.strptime(selected_end_date, '%Y-%m-%d').date()
        if (
            end_day < start_day
            or selected_end_date > max_date
            or (end_day - start_day).days >= 31
        ):
            return {'error': 'Attendance date range is invalid.'}, 400
        return attendance_register_data(
            selected_date,
            selected_end_date,
            attendance_recording_max_date(session.get('role'))
        )

    if section == 'hr-report':
        start_date = request.args.get('start_date', '')
        end_date = request.args.get('end_date', '')
        department = request.args.get('department', 'ALL')
        if not validated_report_dates(start_date, end_date):
            return {'error': 'Invalid date range.'}, 400
        return {
            'start_date': start_date,
            'end_date': end_date,
            'department': department,
            'departments': sorted(set(
                row[0] for row in db.session.query(Staff.department).distinct().all()
            )),
            'rows': get_staff_attendance_report(start_date, end_date, department)
        }

    if section == 'staff':
        staff_id = request.args.get('id', '')
        staff = db.session.get(Staff, staff_id) if staff_id else None
        if staff:
            start_date = request.args.get('start_date', '')
            end_date = request.args.get('end_date', '')
            if not validated_report_dates(start_date, end_date):
                return {'error': 'Invalid date range.'}, 400
            query = Attendance.query.filter_by(staff_id=staff.id)
            if start_date and end_date:
                query = query.filter(
                    Attendance.date >= start_date,
                    Attendance.date <= end_date
                )
            history = query.order_by(Attendance.date.desc()).all()
            worked = [entry for entry in history if entry.status != 'ABSENT']
            return {
                'staff': {'id': staff.id, 'name': staff.name, 'department': staff.department},
                'start_date': start_date,
                'end_date': end_date,
                'summary': {
                    'total_days': len(worked),
                    'total_hours': sum(entry.hours_worked for entry in worked),
                    'off_day_shifts': sum(entry.is_off_day_work for entry in worked),
                    'holiday_shifts': sum(entry.is_holiday_work for entry in worked)
                },
                'history': [{
                    'date': entry.date, 'status': entry.status,
                    'hours_worked': entry.hours_worked,
                    'is_off_day_work': entry.is_off_day_work,
                    'is_holiday_work': entry.is_holiday_work,
                    'notes': entry.notes or ''
                } for entry in history]
            }
        return {'staff_count': Staff.query.count()}

    if section in {'sales-analytics', 'shift-report'}:
        selected_date = request.args.get(
            'date', datetime.now().strftime('%Y-%m-%d')
        )
        if not is_valid_iso_date(selected_date):
            return {'error': 'Date must use YYYY-MM-DD format.'}, 400
        all_transactions = Transaction.query.filter(
            Transaction.date.startswith(selected_date)
        ).order_by(Transaction.date, Transaction.id).all()
        transactions = (
            [tx for tx in all_transactions if tx.status == 'Paid']
            if section == 'shift-report' else all_transactions
        )
        services = get_services()
        service_filter = request.args.get('service_search', '').strip()
        category_names = set(services)
        for transaction in transactions:
            for service_name, _, _ in transaction_service_lines(transaction):
                category_names.add(service_name)
        categories = sorted(
            category for category in category_names
            if not service_filter or category == service_filter
        )
        summary = {}
        for category in categories:
            entries = [
                (transaction, service_name, quantity, amount)
                for transaction in transactions
                for service_name, quantity, amount
                in transaction_service_lines(transaction)
                if service_name == category
            ]
            matching_ids = {transaction.id for transaction, _, _, _ in entries}
            paid_entries = [
                entry for entry in entries if entry[0].status == 'Paid'
            ]
            pending_entries = [
                entry for entry in entries if entry[0].status == 'Pending'
            ]
            paid_ids = {transaction.id for transaction, _, _, _ in paid_entries}
            pending_ids = {transaction.id for transaction, _, _, _ in pending_entries}
            summary[category] = {
                'count': len(matching_ids),
                'quantity': sum(quantity for _, _, quantity, _ in entries),
                'revenue': str(sum(
                    (amount for _, _, _, amount in paid_entries),
                    Decimal('0.00')
                )),
                'paid_count': len(paid_ids),
                'pending_count': len(pending_ids),
                'pending_total': str(sum(
                    (amount for _, _, _, amount in pending_entries),
                    Decimal('0.00')
                )),
                'mpesa_revenue': str(sum(
                    (
                        amount for transaction, _, _, amount in paid_entries
                        if transaction.payment_method in MPESA_PAYMENT_METHODS
                    ),
                    Decimal('0.00')
                )),
                'cash_revenue': str(sum(
                    (
                        amount for transaction, _, _, amount in paid_entries
                        if transaction.payment_method == 'Cash'
                    ),
                    Decimal('0.00')
                )),
                'transactions': [{
                    'id': transaction.id,
                    'date': transaction.date,
                    'customer_name': transaction.customer_display,
                    'amount': str(amount),
                    'status': transaction.status,
                    'payment_method': display_payment_method(
                        transaction.payment_method
                    ),
                    'reference': transaction.reference,
                    'pax': quantity
                } for transaction, _, quantity, amount in entries]
            }

        report_entries = [
            (transaction, amount)
            for transaction in transactions
            for service_name, _, amount in transaction_service_lines(transaction)
            if service_name in categories
        ]
        report_ids = {transaction.id for transaction, _ in report_entries}
        paid_entries = [
            (transaction, amount)
            for transaction, amount in report_entries
            if transaction.status == 'Paid'
        ]
        pending_entries = [
            (transaction, amount)
            for transaction, amount in report_entries
            if transaction.status == 'Pending'
        ]
        paid_ids = {transaction.id for transaction, _ in paid_entries}
        pending_ids = {transaction.id for transaction, _ in pending_entries}
        return {
            'date': selected_date,
            'categories': summary,
            'total_revenue': str(sum(
                (amount for _, amount in paid_entries), Decimal('0.00')
            )),
            'mpesa_revenue': str(sum(
                (
                    amount for transaction, amount in paid_entries
                    if transaction.payment_method in MPESA_PAYMENT_METHODS
                ),
                Decimal('0.00')
            )),
            'cash_revenue': str(sum(
                (
                    amount for transaction, amount in paid_entries
                    if transaction.payment_method == 'Cash'
                ),
                Decimal('0.00')
            )),
            'total_transactions': len(paid_ids),
            'paid_bill_count': len(paid_ids),
            'pending_bill_count': len(pending_ids),
            'pending_bill_total': str(sum(
                (amount for _, amount in pending_entries), Decimal('0.00')
            )),
            'total_bill_count': len(report_ids),
            'services': sorted(services),
            'transactions': [{
                'id': transaction.id,
                'date': transaction.date,
                'customer_name': transaction.customer_display,
                'category': transaction.category,
                'service_summary': bill_service_names(transaction),
                'amount': transaction.amount,
                'status': transaction.status,
                'payment_method': display_payment_method(
                    transaction.payment_method
                ),
                'reference': transaction.reference,
                'pax': transaction.guest_pax or 1
            } for transaction in transactions if transaction.id in report_ids]
        }

    return {'error': 'Unknown portal section.'}, 404

@app.route('/expense_payment_receipt/<int:payment_id>')
def view_payment_receipt(payment_id):
    if 'user' not in session:
        return redirect(url_for('login'))
    payment = db.session.get(PaymentHistory, payment_id)
    if (
        not payment or not payment.receipt_file
        or not receipt_filename_is_safe(payment.receipt_file)
    ):
        return "Receipt not found.", 404
    filename = payment.receipt_file
    folders = [app.config['UPLOAD_FOLDER']]
    if (
        os.path.abspath(app.config['UPLOAD_FOLDER'])
        == os.path.abspath(UPLOAD_FOLDER)
    ):
        folders.append(LEGACY_UPLOAD_FOLDER)
    for folder in folders:
        if os.path.isfile(os.path.join(folder, filename)):
            return send_from_directory(folder, filename, as_attachment=True)
    return "Receipt not found.", 404

@app.route('/inventory/add', methods=['POST'])
def add_inventory_item():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    name = request.form.get('name', '').strip()
    category = request.form.get('category', 'Consumables').strip()
    subcategory = request.form.get('subcategory', 'Other').strip()
    unit_of_measure = request.form.get('unit_of_measure', 'Units').strip()
    purchase_unit = request.form.get('purchase_unit', '').strip() or unit_of_measure
    raw_factor = request.form.get('units_per_purchase_unit', '1').strip()
    raw_is_consumable = request.form.get('is_consumable', 'true').strip().lower()
    raw_reorder_level = request.form.get('reorder_level', '10').strip()
    raw_current_stock = request.form.get('current_stock', '0').strip()
    raw_unit_cost = request.form.get('unit_cost', '').strip()
    raw_billing_price = request.form.get('billing_price', '').strip()
    preferred_supplier_id = request.form.get('preferred_supplier_id', type=int)
    location_id = request.form.get('location_id', type=int)

    reorder_level = parse_quantity(raw_reorder_level, allow_zero=True)
    current_stock = parse_quantity(raw_current_stock, allow_zero=True)
    purchase_factor = parse_quantity(raw_factor or '1')
    if (
        reorder_level is None or current_stock is None
        or purchase_factor is None
    ):
        flash("Enter valid stock and reorder quantities.", "error")
        return redirect(url_for('inventory_dashboard'))
    preferred_supplier = (
        db.session.get(Supplier, preferred_supplier_id)
        if preferred_supplier_id else None
    )
    if preferred_supplier_id and not preferred_supplier:
        flash("Select a valid preferred supplier.", "error")
        return redirect(url_for('inventory_dashboard'))
    location = (
        db.session.get(InventoryLocation, location_id)
        if location_id else None
    )
    if location_id and not location:
        flash("Select a valid store location.", "error")
        return redirect(url_for('inventory_dashboard'))
    if not location:
        location = InventoryLocation.query.filter_by(
            name='Main Store'
        ).first() or InventoryLocation.query.filter_by(
            is_active=True
        ).first()

    try:
        unit_cost = (
            Decimal(raw_unit_cost).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            if raw_unit_cost else None
        )
    except InvalidOperation:
        flash("Enter a valid unit cost.", "error")
        return redirect(url_for('inventory_dashboard'))
    try:
        billing_price = (
            Decimal(raw_billing_price).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            if raw_billing_price else None
        )
    except InvalidOperation:
        flash("Enter a valid guest billing price.", "error")
        return redirect(url_for('inventory_dashboard'))

    if (
        not name or len(name) > 120
        or not category or len(category) > 50
        or not subcategory or len(subcategory) > 60
        or (
            category in INVENTORY_CATEGORIES
            and subcategory not in INVENTORY_CATEGORIES[category]
        )
        or not unit_of_measure or len(unit_of_measure) > 30
        or not purchase_unit or len(purchase_unit) > 30
        or purchase_factor <= 0 or purchase_factor > Decimal('1000000')
        or raw_is_consumable not in {'true', 'false'}
        or current_stock < 0 or reorder_level < 0
        or (
            unit_cost is not None and (
                not unit_cost.is_finite() or unit_cost < 0
                or unit_cost > Decimal('99999999.99')
            )
        )
        or (
            billing_price is not None and (
                not billing_price.is_finite() or billing_price < 0
                or billing_price > Decimal('99999999.99')
            )
        )
    ):
        flash("Enter valid inventory details.", "error")
        return redirect(url_for('inventory_dashboard'))

    existing = InventoryItem.query.filter(
        db.func.lower(InventoryItem.name) == name.lower()
    ).first()
    if existing:
        flash("An inventory item with this name already exists.", "error")
        return redirect(url_for('inventory_dashboard'))

    item = InventoryItem(
        name=name,
        category=category,
        subcategory=subcategory,
        unit_of_measure=unit_of_measure,
        purchase_unit=purchase_unit,
        units_per_purchase_unit=purchase_factor,
        reorder_level=reorder_level,
        current_stock=current_stock,
        unit_cost=unit_cost,
        billing_price=billing_price,
        is_consumable=raw_is_consumable == 'true',
        preferred_supplier_id=preferred_supplier.id if preferred_supplier else None,
        location_id=location.id if location else None
    )
    db.session.add(item)
    db.session.flush()
    if current_stock > 0:
        record_stock_movement(
            item, 'IN', current_stock, 'Initial Stock Opening',
            unit_cost=unit_cost, balance_after=current_stock
        )
    log_audit_event(
        'INVENTORY_ITEM_CREATED', 'inventory_item', item.id,
        f"Inventory item '{item.name}' created with opening stock {current_stock}",
        {
            'item': item.name,
            'category': item.category,
            'opening_stock': float(current_stock),
            'unit_cost': str(unit_cost) if unit_cost is not None else None,
            'is_consumable': item.is_consumable
        }
    )
    db.session.commit()

    flash(f"Added '{name}' to inventory.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/<int:item_id>/toggle', methods=['POST'])
def toggle_inventory_item(item_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    item = db.session.get(InventoryItem, item_id)
    if not item:
        return "Inventory item not found.", 404
    item.is_active = not item.is_active
    log_audit_event(
        'INVENTORY_ITEM_STATUS_CHANGED', 'inventory_item', item.id,
        f"Inventory item '{item.name}' {'activated' if item.is_active else 'deactivated'}",
        {'item': item.name, 'is_active': item.is_active}
    )
    db.session.commit()
    flash(
        f"'{item.name}' {'activated' if item.is_active else 'deactivated'}.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/<int:item_id>/delete', methods=['POST'])
def delete_inventory_item(item_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    item = db.session.get(InventoryItem, item_id)
    if not item:
        return "Inventory item not found.", 404
    if item.current_stock > 0:
        flash(
            "This item still has stock. Set the stock to zero before deleting it.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))
    linked = any([
        StockMovement.query.filter_by(item_id=item.id).first(),
        StoreRequisition.query.filter_by(item_id=item.id).first(),
        AssetTracking.query.filter_by(item_id=item.id).first(),
        ExpenseLine.query.filter_by(inventory_item_id=item.id).first(),
        GoodsReceiptLine.query.filter_by(inventory_item_id=item.id).first(),
        TransferItem.query.filter_by(item_id=item.id).first(),
        FixedAsset.query.filter_by(inventory_item_id=item.id).first(),
        TransactionLine.query.filter_by(inventory_item_id=item.id).first(),
    ])
    if linked:
        flash(
            "This item has stock history or linked records. Deactivate it instead.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))
    item_name = item.name
    item_id = item.id
    db.session.delete(item)
    log_audit_event(
        'INVENTORY_ITEM_DELETED', 'inventory_item', item_id,
        f"Inventory item '{item_name}' deleted",
        {'item': item_name}
    )
    db.session.commit()
    flash(f"'{item_name}' deleted.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/<int:item_id>/edit', methods=['POST'])
def edit_inventory_item(item_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    item = db.session.get(InventoryItem, item_id)
    if not item:
        return "Inventory item not found.", 404

    name = request.form.get('name', '').strip()
    category = request.form.get('category', '').strip()
    subcategory = request.form.get('subcategory', '').strip()
    unit_of_measure = request.form.get('unit_of_measure', '').strip()
    purchase_unit = request.form.get('purchase_unit', '').strip()
    raw_factor = request.form.get('units_per_purchase_unit', '').strip()
    raw_reorder = request.form.get('reorder_level', '').strip()
    raw_unit_cost = request.form.get('unit_cost', '').strip()
    raw_billing_price = request.form.get('billing_price', '').strip()
    raw_is_consumable = request.form.get(
        'is_consumable', 'true'
    ).strip().lower()
    preferred_supplier_id = request.form.get('preferred_supplier_id', type=int)
    location_id = request.form.get('location_id', type=int)

    factor = parse_quantity(raw_factor or '1')
    reorder_level = parse_quantity(raw_reorder, allow_zero=True)
    if factor is None or reorder_level is None:
        flash("Enter valid purchase and reorder quantities.", "error")
        return redirect(url_for('inventory_dashboard'))
    try:
        unit_cost = (
            Decimal(raw_unit_cost).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            if raw_unit_cost else None
        )
        billing_price = (
            Decimal(raw_billing_price).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            if raw_billing_price else None
        )
    except InvalidOperation:
        flash("Enter valid cost and billing prices.", "error")
        return redirect(url_for('inventory_dashboard'))
    if (
        not name or len(name) > 120
        or not category or len(category) > 50
        or not subcategory or len(subcategory) > 60
        or not unit_of_measure or len(unit_of_measure) > 30
        or not purchase_unit or len(purchase_unit) > 30
        or factor <= 0 or factor > Decimal('1000000')
        or raw_is_consumable not in {'true', 'false'}
        or (
            category in INVENTORY_CATEGORIES
            and subcategory not in INVENTORY_CATEGORIES[category]
        )
        or (
            unit_cost is not None and (
                not unit_cost.is_finite() or unit_cost < 0
                or unit_cost > Decimal('99999999.99')
            )
        )
        or (
            billing_price is not None and (
                not billing_price.is_finite() or billing_price < 0
                or billing_price > Decimal('99999999.99')
            )
        )
    ):
        flash("Enter valid item details.", "error")
        return redirect(url_for('inventory_dashboard'))

    duplicate = InventoryItem.query.filter(
        db.func.lower(InventoryItem.name) == name.lower(),
        InventoryItem.id != item.id
    ).first()
    if duplicate:
        flash("An inventory item with this name already exists.", "error")
        return redirect(url_for('inventory_dashboard'))
    supplier = (
        db.session.get(Supplier, preferred_supplier_id)
        if preferred_supplier_id else None
    )
    location = db.session.get(InventoryLocation, location_id) if location_id else None
    if preferred_supplier_id and not supplier:
        flash("Select a valid preferred supplier.", "error")
        return redirect(url_for('inventory_dashboard'))
    if location_id and not location:
        flash("Select a valid store location.", "error")
        return redirect(url_for('inventory_dashboard'))

    becoming_consumable = item.is_consumable is False and raw_is_consumable == 'true'
    if becoming_consumable:
        has_custody = AssetTracking.query.filter_by(item_id=item.id).first()
        has_fixed_asset = FixedAsset.query.filter_by(
            inventory_item_id=item.id
        ).first()
        if has_custody or has_fixed_asset:
            flash(
                "This durable item has custody or fixed-asset history. "
                "It cannot be changed to a consumable.",
                "error"
            )
            return redirect(url_for('inventory_dashboard'))

    item.name = name
    item.category = category
    item.subcategory = subcategory
    item.unit_of_measure = unit_of_measure
    item.purchase_unit = purchase_unit
    item.units_per_purchase_unit = factor
    item.reorder_level = reorder_level
    item.unit_cost = unit_cost
    item.billing_price = billing_price
    item.is_consumable = raw_is_consumable == 'true'
    item.preferred_supplier_id = supplier.id if supplier else None
    item.location_id = location.id if location else None
    log_audit_event(
        'INVENTORY_ITEM_UPDATED', 'inventory_item', item.id,
        f"Inventory item '{item.name}' updated",
        {
            'item': item.name,
            'category': item.category,
            'unit_of_measure': item.unit_of_measure,
            'reorder_level': float(item.reorder_level),
            'unit_cost': str(unit_cost) if unit_cost is not None else None,
            'billing_price': str(billing_price) if billing_price is not None else None,
            'is_consumable': item.is_consumable,
            'location_id': item.location_id
        }
    )
    db.session.commit()
    flash(f"'{item.name}' updated.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/<int:item_id>/billing', methods=['POST'])
def set_inventory_billing(item_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    item = db.session.get(InventoryItem, item_id)
    if not item:
        return "Inventory item not found.", 404
    raw_price = request.form.get('billing_price', '').strip()
    try:
        price = (
            Decimal(raw_price).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            if raw_price else None
        )
    except InvalidOperation:
        flash("Enter a valid guest billing price.", "error")
        return redirect(url_for('inventory_dashboard'))
    if price is not None and (
        not price.is_finite() or price < 0
        or price > Decimal('99999999.99')
    ):
        flash("Enter a valid guest billing price.", "error")
        return redirect(url_for('inventory_dashboard'))
    item.billing_price = price if price else None
    log_audit_event(
        'INVENTORY_BILLING_PRICE_UPDATED', 'inventory_item', item.id,
        f"Guest billing price for '{item.name}' set to {price if price else 'none'}",
        {'item': item.name, 'billing_price': str(price) if price else None}
    )
    db.session.commit()
    flash(
        f"Guest billing price updated for '{item.name}'.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/<int:item_id>/location', methods=['POST'])
def set_inventory_location(item_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    item = db.session.get(InventoryItem, item_id)
    if not item:
        return "Inventory item not found.", 404
    location_id = request.form.get('location_id', type=int)
    location = db.session.get(InventoryLocation, location_id) if location_id else None
    if not location:
        flash("Select a valid store location.", "error")
        return redirect(url_for('inventory_dashboard'))
    old_location_id = item.location_id
    if old_location_id != location.id and item.current_stock > 0:
        cost = item_unit_cost(item)
        reference = f"Location move to {location.name}"[:100]
        if old_location_id:
            record_stock_movement(
                item, 'ADJUSTMENT_OUT', item.current_stock, reference,
                unit_cost=cost, balance_after=item.current_stock,
                location_id=old_location_id
            )
        record_stock_movement(
            item, 'ADJUSTMENT_IN', item.current_stock, reference,
            unit_cost=cost, balance_after=item.current_stock,
            location_id=location.id
        )
    item.location_id = location.id
    log_audit_event(
        'INVENTORY_LOCATION_CHANGED', 'inventory_item', item.id,
        f"Inventory item '{item.name}' moved to {location.name}",
        {
            'item': item.name,
            'from_location_id': old_location_id,
            'to_location_id': location.id,
            'quantity': float(item.current_stock)
        }
    )
    db.session.commit()
    flash(f"'{item.name}' moved to {location.name}.", "success")
    return redirect(url_for('inventory_dashboard'))

def inventory_location_balance(item_id, location_id):
    balance = Decimal('0.000')
    for movement in StockMovement.query.filter_by(
        item_id=item_id, location_id=location_id
    ).all():
        if movement.movement_type in {'IN', 'ADJUSTMENT_IN'}:
            balance += movement.quantity
        elif movement.movement_type in {'OUT', 'ADJUSTMENT_OUT'}:
            balance -= movement.quantity
    return balance

@app.route('/inventory/<int:item_id>/move-stock', methods=['POST'])
def move_inventory_stock(item_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    item = db.session.get(InventoryItem, item_id)
    if not item:
        return "Inventory item not found.", 404
    source_id = request.form.get('source_location_id', type=int)
    destination_id = request.form.get('destination_location_id', type=int)
    quantity = parse_quantity(request.form.get('quantity', ''))
    source = db.session.get(InventoryLocation, source_id) if source_id else None
    destination = (
        db.session.get(InventoryLocation, destination_id)
        if destination_id else None
    )
    if not source or not destination or source.id == destination.id:
        flash("Select two different store locations.", "error")
        return redirect(url_for('inventory_dashboard'))
    if quantity is None or quantity <= 0:
        flash("Enter a positive quantity to move.", "error")
        return redirect(url_for('inventory_dashboard'))
    available = inventory_location_balance(item.id, source.id)
    if quantity > available:
        flash(
            f"Only {available:.3f} {item.unit_of_measure} of {item.name} "
            f"are available at {source.name}.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))
    reference = f"Stock move {source.name} to {destination.name}"[:100]
    cost = item_unit_cost(item)
    record_stock_movement(
        item, 'ADJUSTMENT_OUT', quantity, reference,
        unit_cost=cost, balance_after=item.current_stock,
        location_id=source.id, reason_code='LOCATION_TRANSFER'
    )
    record_stock_movement(
        item, 'ADJUSTMENT_IN', quantity, reference,
        unit_cost=cost, balance_after=item.current_stock,
        location_id=destination.id, reason_code='LOCATION_TRANSFER'
    )
    log_audit_event(
        'STOCK_LOCATION_TRANSFERRED', 'inventory_item', item.id,
        f"Moved {quantity:.3f} {item.unit_of_measure} of {item.name} from {source.name} to {destination.name}",
        {
            'item': item.name,
            'quantity': float(quantity),
            'source_location': source.name,
            'destination_location': destination.name
        }
    )
    db.session.commit()
    flash(
        f"Moved {quantity:.3f} {item.unit_of_measure} of {item.name} "
        f"from {source.name} to {destination.name}.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/locations/<int:location_id>/edit', methods=['POST'])
def edit_inventory_location(location_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    location = db.session.get(InventoryLocation, location_id)
    if not location:
        return "Store location not found.", 404
    name = request.form.get('name', '').strip()
    is_active = request.form.get('is_active') == 'on'
    if not name or len(name) > 100:
        flash("Enter a valid store location name.", "error")
        return redirect(url_for('inventory_dashboard'))
    duplicate = InventoryLocation.query.filter(
        db.func.lower(InventoryLocation.name) == name.lower(),
        InventoryLocation.id != location.id
    ).first()
    if duplicate:
        flash("A store location with this name already exists.", "error")
        return redirect(url_for('inventory_dashboard'))
    location.name = name
    location.is_active = is_active
    log_audit_event(
        'STORE_LOCATION_UPDATED', 'inventory_location', location.id,
        f"Store location '{name}' updated",
        {'name': name, 'is_active': is_active}
    )
    db.session.commit()
    flash(f"Store location '{name}' updated.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/locations/<int:location_id>/delete', methods=['POST'])
def delete_inventory_location(location_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    location = db.session.get(InventoryLocation, location_id)
    if not location:
        return "Store location not found.", 404
    used = (
        InventoryItem.query.filter_by(location_id=location.id).first()
        or StockMovement.query.filter_by(location_id=location.id).first()
        or StoreRequisition.query.filter_by(location_id=location.id).first()
        or AssetTracking.query.filter_by(location_id=location.id).first()
    )
    if used:
        flash(
            "This location has stock, movement, requisition, or asset history. "
            "Deactivate it instead of deleting it.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))
    location_name = location.name
    location_id = location.id
    db.session.delete(location)
    log_audit_event(
        'STORE_LOCATION_DELETED', 'inventory_location', location_id,
        f"Store location '{location_name}' deleted",
        {'name': location_name}
    )
    db.session.commit()
    flash(f"Store location '{location_name}' deleted.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/locations/add', methods=['POST'])
def add_inventory_location():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    name = request.form.get('name', '').strip()
    if not name or len(name) > 100:
        flash("Enter a valid location name.", "error")
        return redirect(url_for('inventory_dashboard'))
    existing = InventoryLocation.query.filter(
        db.func.lower(InventoryLocation.name) == name.lower()
    ).first()
    if existing:
        flash("A location with this name already exists.", "error")
        return redirect(url_for('inventory_dashboard'))
    location = InventoryLocation(name=name)
    db.session.add(location)
    db.session.flush()
    log_audit_event(
        'STORE_LOCATION_CREATED', 'inventory_location', location.id,
        f"Store location '{name}' created",
        {'name': name}
    )
    db.session.commit()
    flash(f"Store location '{name}' added.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/receive', methods=['POST'])
def receive_inventory_stock():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    item_id = request.form.get('item_id', type=int)
    raw_quantity = request.form.get('quantity', '').strip()
    quantity_uom = request.form.get('quantity_uom', 'base').strip().lower()
    quantity = parse_quantity(raw_quantity)
    reference = request.form.get('reference', '').strip()
    raw_unit_cost = request.form.get('unit_cost', '').strip()
    item = db.session.get(InventoryItem, item_id) if item_id else None
    if not item:
        flash("Select a valid inventory item.", "error")
        return redirect(url_for('inventory_dashboard'))
    location_id = request.form.get('location_id', type=int)
    if location_id:
        location = db.session.get(InventoryLocation, location_id)
        if not location or not location.is_active:
            flash("Select a valid active receiving store.", "error")
            return redirect(url_for('inventory_dashboard'))
    else:
        location = item.location
    if quantity is None:
        flash("Enter a positive quantity.", "error")
        return redirect(url_for('inventory_dashboard'))
    quantity = quantity_to_base(quantity, item, quantity_uom)

    try:
        unit_cost = Decimal(raw_unit_cost).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
    except InvalidOperation:
        flash("Enter a valid received unit cost.", "error")
        return redirect(url_for('inventory_dashboard'))
    if (
        not quantity or quantity <= 0 or len(reference) > 100 or not reference
        or not unit_cost.is_finite() or unit_cost <= 0
        or unit_cost > Decimal('99999999.99')
    ):
        flash(
            "Enter a positive quantity, valid unit cost, and supplier/invoice reference.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))

    duplicate = StockMovement.query.filter(
        StockMovement.item_id == item.id,
        StockMovement.movement_type == 'IN',
        db.func.lower(StockMovement.reference) == reference.lower()
    ).first()
    if duplicate:
        flash(
            "This supplier/invoice reference has already been received for this item.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))

    receipt_unit_cost = unit_cost
    prior_stock = item.current_stock
    prior_cost = item_unit_cost(item)
    new_stock = prior_stock + quantity
    if prior_stock and prior_cost is not None:
        new_cost = (
            (prior_cost * prior_stock + receipt_unit_cost * quantity)
            / Decimal(new_stock)
        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    else:
        new_cost = receipt_unit_cost
    # Apply the stock and weighted-average cost in one conditional update. If
    # another receipt changed the same item, this fails instead of losing stock.
    updated = db.session.execute(
        update(InventoryItem)
        .where(
            InventoryItem.id == item.id,
            InventoryItem.current_stock == prior_stock
        )
        .values(current_stock=new_stock, unit_cost=new_cost)
    )
    if updated.rowcount != 1:
        db.session.rollback()
        flash("Stock changed while receiving. Reload and try again.", "error")
        return redirect(url_for('inventory_dashboard'))
    record_stock_movement(
        item, 'IN', quantity, reference,
        unit_cost=receipt_unit_cost, balance_after=new_stock,
        location_id=location.id if location else None
    )
    log_audit_event(
        'STOCK_RECEIVED', 'inventory_item', item.id,
        f"Received {quantity} {item.unit_of_measure} of {item.name} at {receipt_unit_cost:.2f} each",
        {
            'item': item.name,
            'quantity': float(quantity),
            'unit_cost': f"{receipt_unit_cost:.2f}",
            'new_balance': float(new_stock),
            'weighted_unit_cost': f"{new_cost:.2f}",
            'reference': reference,
            'location_id': location.id if location else None
        }
    )
    db.session.commit()
    destination_text = f" into {location.name}" if location else ""
    flash(
        f"Received {quantity:.3f} {item.unit_of_measure} of {item.name}"
        f"{destination_text}.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/adjust', methods=['POST'])
def adjust_inventory_stock():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    item_id = request.form.get('item_id', type=int)
    counted_stock = parse_quantity(
        request.form.get('counted_stock', ''), allow_zero=True
    )
    reason = request.form.get('reason', '').strip()
    reason_code = request.form.get(
        'reason_code', 'COUNT_CORRECTION'
    ).strip().upper()
    item = db.session.get(InventoryItem, item_id) if item_id else None
    if not item:
        flash("Select a valid inventory item.", "error")
        return redirect(url_for('inventory_dashboard'))
    if reason_code not in ADJUSTMENT_REASON_CODES:
        flash("Select a valid adjustment reason code.", "error")
        return redirect(url_for('inventory_dashboard'))
    if counted_stock is None or counted_stock < 0 or not reason or len(reason) > 500:
        flash("Enter a non-negative physical count and adjustment reason.", "error")
        return redirect(url_for('inventory_dashboard'))

    prior_stock = item.current_stock
    difference = counted_stock - prior_stock
    if difference == 0:
        flash("Physical count matches the book balance; no adjustment was posted.", "success")
        return redirect(url_for('inventory_dashboard'))

    updated = db.session.execute(
        update(InventoryItem)
        .where(
            InventoryItem.id == item.id,
            InventoryItem.current_stock == prior_stock
        )
        .values(current_stock=counted_stock)
    )
    if updated.rowcount != 1:
        db.session.rollback()
        flash("Stock changed while counting. Reload and try again.", "error")
        return redirect(url_for('inventory_dashboard'))
    record_stock_movement(
        item,
        'ADJUSTMENT_IN' if difference > 0 else 'ADJUSTMENT_OUT',
        abs(difference),
        reason,
        unit_cost=item_unit_cost(item),
        balance_after=counted_stock,
        reason_code=reason_code
    )
    log_audit_event(
        'STOCK_ADJUSTED', 'inventory_item', item.id,
        f"Quick stock adjustment for {item.name}: {difference:+.3f} {item.unit_of_measure}",
        {
            'item': item.name,
            'book_quantity': float(prior_stock),
            'counted_quantity': float(counted_stock),
            'difference': float(difference),
            'reason_code': reason_code,
            'reason': reason
        }
    )
    db.session.commit()
    flash(
        f"Stock adjusted by {difference:+.3f} {item.unit_of_measure} for {item.name}.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/stock-counts', methods=['POST'])
def submit_stock_count():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    raw_item_ids = request.form.getlist('item_id[]')
    raw_counted = request.form.getlist('counted_quantity[]')
    raw_reasons = request.form.getlist('reason_code[]')
    raw_notes = request.form.getlist('line_note[]')
    notes = request.form.get('notes', '').strip()
    if len(notes) > 500:
        flash("Stock count notes must be 500 characters or fewer.", "error")
        return redirect(url_for('inventory_dashboard'))
    if not raw_item_ids:
        flash("Add at least one counted item to the stock count.", "error")
        return redirect(url_for('inventory_dashboard'))

    def field(values, index):
        return values[index].strip() if index < len(values) else ''

    width = max(len(raw_item_ids), len(raw_counted), len(raw_reasons), len(raw_notes))
    rows = []
    seen_items = set()
    for index in range(width):
        item_raw = field(raw_item_ids, index)
        counted_raw = field(raw_counted, index)
        reason_raw = field(raw_reasons, index).upper() or 'COUNT_CORRECTION'
        note = field(raw_notes, index)
        if not item_raw and not counted_raw and not note:
            continue
        try:
            item_id = int(item_raw)
        except (TypeError, ValueError):
            item_id = 0
        item = db.session.get(InventoryItem, item_id) if item_id else None
        if not item:
            flash(f"Select a valid item on count row {index + 1}.", "error")
            return redirect(url_for('inventory_dashboard'))
        if item.id in seen_items:
            flash(f"{item.name} appears more than once in the same stock count.", "error")
            return redirect(url_for('inventory_dashboard'))
        seen_items.add(item.id)
        counted = parse_quantity(counted_raw, allow_zero=True)
        if counted is None:
            flash(f"Enter a non-negative counted quantity for {item.name}.", "error")
            return redirect(url_for('inventory_dashboard'))
        if reason_raw not in ADJUSTMENT_REASON_CODES:
            flash(f"Select a valid reason code for {item.name}.", "error")
            return redirect(url_for('inventory_dashboard'))
        if len(note) > 500:
            flash(f"The note for {item.name} must be 500 characters or fewer.", "error")
            return redirect(url_for('inventory_dashboard'))
        open_line = (
            db.session.query(StockCountLine.id)
            .join(StockCount, StockCountLine.stock_count_id == StockCount.id)
            .filter(
                StockCountLine.item_id == item.id,
                StockCount.status == 'PENDING'
            )
            .first()
        )
        if open_line:
            flash(
                f"{item.name} is already on a stock count awaiting approval.",
                "error"
            )
            return redirect(url_for('inventory_dashboard'))
        cost = item_unit_cost(item)
        difference = (counted - item.current_stock).quantize(
            Decimal('0.001'), rounding=ROUND_HALF_UP
        )
        rows.append({
            'item': item,
            'system_quantity': item.current_stock,
            'counted_quantity': counted,
            'difference': difference,
            'unit_cost': cost,
            'value_difference': (
                movement_value(difference, cost) if cost is not None else None
            ),
            'reason_code': reason_raw,
            'note': note or None
        })

    if not rows:
        flash("Enter at least one counted item and quantity.", "error")
        return redirect(url_for('inventory_dashboard'))

    reference = unique_reference('COUNT', StockCount)
    stock_count = StockCount(
        reference=reference,
        status='PENDING',
        notes=notes or None,
        created_by=session.get('user')
    )
    for row in rows:
        stock_count.lines.append(StockCountLine(
            item_id=row['item'].id,
            system_quantity=row['system_quantity'],
            counted_quantity=row['counted_quantity'],
            difference=row['difference'],
            unit_cost=row['unit_cost'],
            value_difference=row['value_difference'],
            reason_code=row['reason_code'],
            note=row['note']
        ))
    db.session.add(stock_count)
    log_audit_event(
        'STOCK_COUNT_SUBMITTED', 'stock_count', reference,
        f"Stock count {reference} submitted with {len(rows)} line(s) for approval",
        {
            'reference': reference,
            'notes': notes or None,
            'lines': [{
                'item': row['item'].name,
                'system_quantity': float(row['system_quantity']),
                'counted_quantity': float(row['counted_quantity']),
                'difference': float(row['difference']),
                'reason_code': row['reason_code']
            } for row in rows]
        }
    )
    db.session.commit()
    flash(
        f"Stock count {reference} submitted for approval by a second administrator.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/stock-counts/<int:count_id>/approve', methods=['POST'])
def approve_stock_count(count_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    stock_count = db.session.get(StockCount, count_id)
    if not stock_count:
        return "Stock count not found.", 404
    if stock_count.status != 'PENDING':
        flash("This stock count has already been processed.", "error")
        return redirect(url_for('inventory_dashboard'))
    if (
        stock_count.created_by
        and stock_count.created_by == session.get('user')
    ):
        flash(
            "A different administrator must approve this stock count.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))
    if not stock_count.lines:
        flash("The stock count has no lines to approve.", "error")
        return redirect(url_for('inventory_dashboard'))

    items = {}
    for line in stock_count.lines:
        item = db.session.get(InventoryItem, line.item_id)
        if not item:
            flash("An item on this stock count no longer exists.", "error")
            return redirect(url_for('inventory_dashboard'))
        if item.current_stock != line.system_quantity:
            flash(
                f"Stock for {item.name} changed after the count was submitted "
                f"(book {line.system_quantity}, now {item.current_stock}). "
                "Reject the count and recount.",
                "error"
            )
            return redirect(url_for('inventory_dashboard'))
        items[line.id] = item

    claimed = db.session.execute(
        update(StockCount)
        .where(
            StockCount.id == stock_count.id,
            StockCount.status == 'PENDING'
        )
        .values(
            status='APPROVED',
            approved_by=session.get('user'),
            approved_at=datetime.utcnow()
        )
    )
    if claimed.rowcount != 1:
        db.session.rollback()
        flash("This stock count was already processed.", "error")
        return redirect(url_for('inventory_dashboard'))

    adjusted = 0
    for line in stock_count.lines:
        item = items[line.id]
        if line.difference == 0:
            continue
        updated = db.session.execute(
            update(InventoryItem)
            .where(
                InventoryItem.id == item.id,
                InventoryItem.current_stock == line.system_quantity
            )
            .values(current_stock=line.counted_quantity)
        )
        if updated.rowcount != 1:
            db.session.rollback()
            flash(
                f"Stock for {item.name} changed while approving. No adjustments were posted.",
                "error"
            )
            return redirect(url_for('inventory_dashboard'))
        record_stock_movement(
            item,
            'ADJUSTMENT_IN' if line.difference > 0 else 'ADJUSTMENT_OUT',
            abs(line.difference),
            f"Stock count {stock_count.reference}",
            unit_cost=(
                line.unit_cost if line.unit_cost is not None
                else item_unit_cost(item)
            ),
            balance_after=line.counted_quantity,
            reason_code=line.reason_code
        )
        adjusted += 1

    log_audit_event(
        'STOCK_COUNT_APPROVED', 'stock_count', stock_count.reference,
        f"Stock count {stock_count.reference} approved: {adjusted} adjustment(s) posted",
        {
            'reference': stock_count.reference,
            'submitted_by': stock_count.created_by,
            'approved_by': session.get('user'),
            'adjustment_count': adjusted
        }
    )
    db.session.commit()
    flash(
        f"Stock count {stock_count.reference} approved and {adjusted} "
        "adjustment(s) posted.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/stock-counts/<int:count_id>/reject', methods=['POST'])
def reject_stock_count(count_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    stock_count = db.session.get(StockCount, count_id)
    if not stock_count:
        return "Stock count not found.", 404
    if stock_count.status != 'PENDING':
        flash("Only pending stock counts can be rejected.", "error")
        return redirect(url_for('inventory_dashboard'))
    reason = request.form.get('reason', '').strip()
    if not reason or len(reason) > 500:
        flash("Provide a rejection or withdrawal reason of 500 characters or fewer.", "error")
        return redirect(url_for('inventory_dashboard'))
    updated = db.session.execute(
        update(StockCount)
        .where(
            StockCount.id == stock_count.id,
            StockCount.status == 'PENDING'
        )
        .values(
            status='REJECTED',
            rejected_by=session.get('user'),
            rejected_at=datetime.utcnow(),
            rejection_reason=reason
        )
    )
    if updated.rowcount != 1:
        db.session.rollback()
        flash("This stock count was already processed.", "error")
        return redirect(url_for('inventory_dashboard'))
    log_audit_event(
        'STOCK_COUNT_REJECTED', 'stock_count', stock_count.reference,
        f"Stock count {stock_count.reference} rejected by {session.get('user')}: {reason}",
        {'reference': stock_count.reference, 'reason': reason}
    )
    db.session.commit()
    flash(f"Stock count {stock_count.reference} rejected.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/inventory/supplier-returns', methods=['POST'])
def record_supplier_return():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    item_id = request.form.get('item_id', type=int)
    supplier_id = request.form.get('supplier_id', type=int)
    quantity = parse_quantity(request.form.get('quantity', ''))
    credit_note_ref = request.form.get('credit_note_ref', '').strip()
    reason = request.form.get('reason', '').strip()
    item = db.session.get(InventoryItem, item_id) if item_id else None
    supplier = (
        db.session.get(Supplier, supplier_id) if supplier_id else None
    )
    if not item:
        flash("Select a valid item to return.", "error")
        return redirect(url_for('inventory_dashboard'))
    if supplier_id and not supplier:
        flash("Select a valid supplier.", "error")
        return redirect(url_for('inventory_dashboard'))
    if quantity is None:
        flash("Enter a positive return quantity.", "error")
        return redirect(url_for('inventory_dashboard'))
    if quantity > item.current_stock:
        flash(
            f"Cannot return {quantity} {item.unit_of_measure}; only "
            f"{item.current_stock} are on hand.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))
    if not reason or len(reason) > 500:
        flash("Provide a return reason of 500 characters or fewer.", "error")
        return redirect(url_for('inventory_dashboard'))
    if len(credit_note_ref) > 100:
        flash("Credit note reference must be 100 characters or fewer.", "error")
        return redirect(url_for('inventory_dashboard'))
    if credit_note_ref and SupplierReturn.query.filter(
        SupplierReturn.item_id == item.id,
        db.func.lower(SupplierReturn.credit_note_ref) == credit_note_ref.lower()
    ).first():
        flash(
            "This credit note reference has already been recorded for this item.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))

    prior_stock = item.current_stock
    new_stock = prior_stock - quantity
    cost = item_unit_cost(item)
    updated = db.session.execute(
        update(InventoryItem)
        .where(
            InventoryItem.id == item.id,
            InventoryItem.current_stock == prior_stock
        )
        .values(current_stock=new_stock)
    )
    if updated.rowcount != 1:
        db.session.rollback()
        flash("Stock changed while recording the return. Reload and try again.", "error")
        return redirect(url_for('inventory_dashboard'))

    reference = unique_reference('SRET', SupplierReturn)
    return_record = SupplierReturn(
        reference=reference,
        item_id=item.id,
        supplier_id=supplier.id if supplier else None,
        quantity=quantity,
        unit_cost=cost,
        total_value=movement_value(quantity, cost),
        credit_note_ref=credit_note_ref or None,
        reason=reason,
        created_by=session.get('user')
    )
    db.session.add(return_record)
    record_stock_movement(
        item, 'OUT', quantity, f"Supplier return {reference}",
        unit_cost=cost, balance_after=new_stock,
        reason_code='SUPPLIER_RETURN'
    )
    log_audit_event(
        'SUPPLIER_RETURN_RECORDED', 'supplier_return', reference,
        f"Supplier return {reference}: {quantity} {item.unit_of_measure} of {item.name}",
        {
            'reference': reference,
            'item': item.name,
            'quantity': float(quantity),
            'supplier': supplier.name if supplier else None,
            'credit_note_ref': credit_note_ref or None,
            'reason': reason,
            'value': str(movement_value(quantity, cost))
        }
    )
    db.session.commit()
    flash(
        f"Supplier return {reference} recorded for {quantity} "
        f"{item.unit_of_measure} of {item.name}.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/store/request', methods=['POST'])
def submit_requisition():
    if 'user' not in session:
        return redirect(url_for('login'))

    item_id = request.form.get('item_id', type=int)
    department_id = request.form.get('department_id', type=int)
    quantity = parse_quantity(request.form.get('quantity', ''))
    requester = request.form.get('requester_name', '').strip()

    item = db.session.get(InventoryItem, item_id) if item_id else None
    department = db.session.get(Department, department_id) if department_id else None
    if not item or not department:
        flash("Select a valid inventory item and department.", "error")
        return redirect(url_for('inventory_dashboard'))

    if not item.is_active:
        flash("This item is inactive and cannot be requisitioned.", "error")
        return redirect(url_for('inventory_dashboard'))
    if not item.is_consumable:
        flash(
            "This is a durable asset. Use the Asset Transfer / Borrowing module instead.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))

    if not quantity or quantity <= 0 or not requester or len(requester) > 100:
        flash("Enter a valid quantity and requester name.", "error")
        return redirect(url_for('inventory_dashboard'))

    db.session.add(StoreRequisition(
        item_id=item.id,
        department_id=department.id,
        location_id=item.location_id,
        quantity=quantity,
        requester_name=requester,
        status='PENDING',
        submitted_by=session.get('user')
    ))
    log_audit_event(
        'REQUISITION_SUBMITTED', 'inventory_item', item.id,
        f"Requisition submitted: {quantity} {item.unit_of_measure} of {item.name} for {department.name}",
        {
            'item': item.name,
            'quantity': float(quantity),
            'department': department.name,
            'requester': requester
        }
    )
    db.session.commit()
    flash("Store requisition submitted for admin approval.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/store/approve-issue/<int:req_id>', methods=['POST'])
def approve_and_issue_requisition(req_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    req = db.session.get(StoreRequisition, req_id)
    if not req:
        return "Requisition not found.", 404
    if req.status != 'PENDING':
        flash("Requisition has already been processed.", "error")
        return redirect(url_for('inventory_dashboard'))
    if req.submitted_by == session.get('user'):
        flash("A different administrator must approve this requisition.", "error")
        return redirect(url_for('inventory_dashboard'))

    item = req.item
    if not item.is_consumable:
        flash("Only consumable items can be issued through requisitions.", "error")
        return redirect(url_for('inventory_dashboard'))
    if req.quantity > item.current_stock:
        flash(
            f"Cannot issue. Only {item.current_stock} available.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))

    prior_stock = item.current_stock
    unit_cost = item_unit_cost(item)
    issued_value = movement_value(req.quantity, unit_cost)
    claimed = db.session.execute(
        update(StoreRequisition)
        .where(
            StoreRequisition.id == req.id,
            StoreRequisition.status == 'PENDING'
        )
        .values(
            status='ISSUED',
            issued_by=session.get('user'),
            issued_at=datetime.utcnow(),
            unit_cost_at_issue=unit_cost,
            issued_value=issued_value
        )
    )
    if claimed.rowcount != 1:
        db.session.rollback()
        flash("Requisition has already been processed.", "error")
        return redirect(url_for('inventory_dashboard'))

    updated = db.session.execute(
        update(InventoryItem)
        .where(
            InventoryItem.id == item.id,
            InventoryItem.current_stock == prior_stock
        )
        .values(current_stock=prior_stock - req.quantity)
    )
    if updated.rowcount != 1:
        db.session.rollback()
        flash("Cannot issue: stock changed or is insufficient.", "error")
        return redirect(url_for('inventory_dashboard'))
    record_stock_movement(
        item, 'OUT', req.quantity, f"Requisition #{req.id}",
        unit_cost=unit_cost,
        balance_after=prior_stock - req.quantity,
        department_id=req.department_id,
        location_id=req.location_id
    )
    log_audit_event(
        'REQUISITION_ISSUED', 'store_requisition', req.id,
        f"Requisition #{req.id} approved and issued by {session.get('user')}",
        {
            'item': item.name,
            'quantity': float(req.quantity),
            'department': req.department.name,
            'value': str(movement_value(req.quantity, unit_cost)),
            'submitted_by': req.submitted_by
        }
    )
    db.session.commit()

    flash(
        f"Approved and issued {req.quantity} {item.unit_of_measure} "
        f"of {item.name} to {req.department.name}.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/store/reject/<int:req_id>', methods=['POST'])
def reject_requisition(req_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    requisition = db.session.get(StoreRequisition, req_id)
    if not requisition:
        return "Requisition not found.", 404
    if requisition.status != 'PENDING':
        flash("Only pending requisitions can be rejected.", "error")
        return redirect(url_for('inventory_dashboard'))
    if requisition.submitted_by == session.get('user'):
        flash("A different administrator must reject this requisition.", "error")
        return redirect(url_for('inventory_dashboard'))
    reason = request.form.get('reason', '').strip()
    if not reason or len(reason) > 500:
        flash("Provide a rejection reason of 500 characters or fewer.", "error")
        return redirect(url_for('inventory_dashboard'))

    requisition.status = 'REJECTED'
    requisition.rejection_reason = reason
    requisition.rejected_by = session.get('user')
    log_audit_event(
        'REQUISITION_REJECTED', 'store_requisition', req_id,
        f"Requisition #{req_id} rejected by {session.get('user')}: {reason}",
        {'reason': reason, 'item': requisition.item.name if requisition.item else None}
    )
    db.session.commit()
    flash(f"Requisition #{req_id} rejected.", "success")
    return redirect(url_for('inventory_dashboard'))

@app.route('/assets/transfer', methods=['POST'])
def transfer_asset():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    item_id = request.form.get('item_id', type=int)
    department_id = request.form.get('department_id', type=int)
    quantity = parse_quantity(request.form.get('quantity', ''))
    borrower = request.form.get('borrower_name', '').strip()

    item = db.session.get(InventoryItem, item_id) if item_id else None
    department = db.session.get(Department, department_id) if department_id else None
    if not item or not department:
        flash("Select a valid inventory item and department.", "error")
        return redirect(url_for('inventory_dashboard'))

    if not item.is_active:
        flash("This item is inactive and cannot be issued.", "error")
        return redirect(url_for('inventory_dashboard'))
    if item.is_consumable:
        flash(
            "This item is marked as a consumable. Use store requisitions instead.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))

    if not quantity or quantity <= 0 or not borrower or len(borrower) > 100:
        flash("Enter a valid quantity and borrower name.", "error")
        return redirect(url_for('inventory_dashboard'))
    if quantity > item.current_stock:
        flash(
            f"Asset transfer failed. Only {item.current_stock} available in store.",
            "error"
        )
        return redirect(url_for('inventory_dashboard'))

    prior_stock = item.current_stock
    unit_cost = item_unit_cost(item)
    updated = db.session.execute(
        update(InventoryItem)
        .where(
            InventoryItem.id == item.id,
            InventoryItem.current_stock == prior_stock
        )
        .values(current_stock=prior_stock - quantity)
    )
    if updated.rowcount != 1:
        db.session.rollback()
        flash("Asset transfer failed: stock changed or is insufficient.", "error")
        return redirect(url_for('inventory_dashboard'))
    tracking = AssetTracking(
        item_id=item.id,
        department_id=department.id,
        location_id=item.location_id,
        quantity=quantity,
        borrower_name=borrower,
        status='OUT',
        issued_by=session.get('user'),
        unit_cost_at_issue=unit_cost
    )
    db.session.add(tracking)
    db.session.flush()
    record_stock_movement(
        item, 'OUT', quantity, f"Asset transfer #{tracking.id}",
        unit_cost=unit_cost,
        balance_after=prior_stock - quantity,
        department_id=department.id
    )
    capitalize_tracking_asset(tracking, unit_cost)
    log_audit_event(
        'ASSET_ISSUED', 'asset_tracking', tracking.id,
        f"Issued {quantity:.3f} {item.unit_of_measure} of {item.name} to {department.name} ({borrower})",
        {
            'item': item.name,
            'quantity': float(quantity),
            'department': department.name,
            'borrower': borrower,
            'unit_cost': str(unit_cost) if unit_cost is not None else None
        }
    )
    db.session.commit()

    flash(
        f"Asset transfer recorded: {quantity:.3f} {item.unit_of_measure} "
        f"{item.name} sent to {department.name}.",
        "success"
    )
    return redirect(url_for('inventory_dashboard'))

@app.route('/assets/return/<int:track_id>', methods=['POST'])
def return_asset(track_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    tracking = db.session.get(AssetTracking, track_id)
    if not tracking:
        return "Asset tracking record not found.", 404
    if tracking.transfer_id:
        flash(
            "This asset belongs to a multi-item transfer. Reconcile it from the transfers register.",
            "error"
        )
        return redirect(url_for('transfers_panel'))
    if tracking.status != 'OUT':
        flash("This asset tracking record is already closed.", "error")
        return redirect(url_for('inventory_dashboard'))
    if tracking.issued_by == session.get('user'):
        flash("A different administrator must verify the asset return.", "error")
        return redirect(url_for('inventory_dashboard'))

    condition = request.form.get('condition', 'GOOD')
    notes = request.form.get('inspection_notes', '').strip()
    if (
        condition not in {'GOOD', 'DAMAGED_LOST'} or len(notes) > 2000
        or (condition == 'DAMAGED_LOST' and not notes)
    ):
        flash("Enter a valid return condition and inspection note.", "error")
        return redirect(url_for('inventory_dashboard'))

    returned_at = datetime.utcnow()
    tracking_status = 'RETURNED_GOOD' if condition == 'GOOD' else 'DAMAGED_LOST'
    claimed = db.session.execute(
        update(AssetTracking)
        .where(
            AssetTracking.id == tracking.id,
            AssetTracking.status == 'OUT',
            or_(
                AssetTracking.issued_by.is_(None),
                AssetTracking.issued_by != session.get('user')
            )
        )
        .values(
            status=tracking_status,
            returned_at=returned_at,
            inspection_notes=notes or None,
            recovery_triggered=condition == 'DAMAGED_LOST',
            returned_by=session.get('user')
        )
    )
    if claimed.rowcount != 1:
        db.session.rollback()
        flash("This asset tracking record has already been closed.", "error")
        return redirect(url_for('inventory_dashboard'))

    if condition == 'GOOD':
        item = db.session.get(InventoryItem, tracking.item_id)
        if not item:
            db.session.rollback()
            return "Inventory item not found.", 404
        unit_cost = (
            Decimal(tracking.unit_cost_at_issue)
            if tracking.unit_cost_at_issue is not None
            else item_unit_cost(item)
        )
        prior_stock = item.current_stock
        new_stock = prior_stock + tracking.quantity
        updated = db.session.execute(
            update(InventoryItem)
            .where(
                InventoryItem.id == item.id,
                InventoryItem.current_stock == prior_stock
            )
            .values(current_stock=new_stock)
        )
        if updated.rowcount != 1:
            db.session.rollback()
            flash("Stock changed while returning the asset. Reload and try again.", "error")
            return redirect(url_for('inventory_dashboard'))
        record_stock_movement(
            item, 'IN', tracking.quantity, f"Asset return #{tracking.id}",
            unit_cost=unit_cost,
            balance_after=new_stock,
            department_id=tracking.department_id
        )
        flash("Asset returned in good condition and restocked.", "success")
    else:
        flash(
            f"Damage/loss recorded. Recovery workflow flagged for "
            f"{tracking.quantity} {tracking.item.name}.",
            "error"
        )

    fixed_asset = FixedAsset.query.filter_by(
        asset_tracking_id=tracking.id
    ).first()
    if fixed_asset and fixed_asset.is_capitalized:
        if condition == 'GOOD':
            fixed_asset.status = 'IN_STORE'
            fixed_asset.is_capitalized = False
            fixed_asset.decapitalized_at = datetime.utcnow()
            fixed_asset.recovery_basis = None
        else:
            fixed_asset.recovery_basis = fixed_asset.net_book_value
            fixed_asset.status = 'LOST'
            fixed_asset.is_capitalized = False
            fixed_asset.decapitalized_at = datetime.utcnow()

    log_audit_event(
        'ASSET_RETURNED', 'asset_tracking', tracking.id,
        f"Asset return #{tracking.id} recorded as {condition}: {tracking.quantity} {tracking.item.name}",
        {
            'item': tracking.item.name,
            'quantity': float(tracking.quantity),
            'condition': condition,
            'inspection_notes': notes or None,
            'borrower': tracking.borrower_name
        }
    )
    db.session.commit()
    return redirect(url_for('inventory_dashboard'))

@app.route('/assets/recovery/<int:track_id>', methods=['POST'])
def create_asset_recovery_bill(track_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    tracking = db.session.get(AssetTracking, track_id)
    if not tracking:
        return "Asset tracking record not found.", 404
    if tracking.transfer_id:
        flash(
            "This asset belongs to a multi-item transfer. Use the transfer recovery workflow.",
            "error"
        )
        return redirect(url_for('transfers_panel'))
    if tracking.status != 'DAMAGED_LOST' or not tracking.recovery_triggered:
        flash("Only recorded damaged or lost assets can be sent for recovery.", "error")
        return redirect(url_for('inventory_dashboard'))
    if RecoveryReceivable.query.filter_by(
        asset_tracking_id=tracking.id
    ).first():
        flash("A recovery receivable already exists for this asset record.", "error")
        return redirect(url_for('inventory_dashboard'))
    if tracking.returned_by == session.get('user'):
        flash("A different administrator must raise the recovery receivable.", "error")
        return redirect(url_for('inventory_dashboard'))
    fixed_asset = FixedAsset.query.filter_by(
        asset_tracking_id=tracking.id
    ).first()
    if (
        fixed_asset and fixed_asset.recovery_basis is not None
        and Decimal(str(fixed_asset.recovery_basis)) > 0
    ):
        recovery_amount = Decimal(str(fixed_asset.recovery_basis)).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
        recovery_basis = 'NBV'
    else:
        unit_cost = (
            Decimal(tracking.unit_cost_at_issue)
            if tracking.unit_cost_at_issue is not None
            else item_unit_cost(tracking.item)
        )
        if unit_cost is None or unit_cost <= 0:
            flash("Set a valid inventory unit cost before estimating recovery.", "error")
            return redirect(url_for('inventory_dashboard'))
        recovery_amount = (
            unit_cost * tracking.quantity
        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        recovery_basis = 'ISSUE_COST'
    if not recovery_amount.is_finite() or recovery_amount > Decimal('999999999.99'):
        flash("The asset recovery estimate is outside the supported amount range.", "error")
        return redirect(url_for('inventory_dashboard'))

    reference = generate_prefixed_id('RECOVERY_RECEIVABLE')
    issue_date = datetime.now().date()
    receivable = RecoveryReceivable(
        reference=reference,
        asset_tracking_id=tracking.id,
        fixed_asset_id=fixed_asset.id if fixed_asset else None,
        borrower_name=tracking.borrower_name,
        department_id=tracking.department_id,
        description=(
            f"Asset recovery for {tracking.quantity} "
            f"{tracking.item.unit_of_measure} {tracking.item.name} "
            f"(asset record #{tracking.id})"
        )[:500],
        basis=recovery_basis,
        amount=recovery_amount,
        amount_settled=Decimal('0.00'),
        issue_date=issue_date,
        due_date=issue_date + timedelta(days=30),
        status='OPEN',
        created_by=session.get('user')
    )
    try:
        db.session.add(receivable)
        log_audit_event(
            'RECOVERY_RECEIVABLE_CREATED', 'recovery_receivable', reference,
            f"Recovery receivable {reference} raised for {tracking.borrower_name}: KSh {recovery_amount:,.2f}",
            {
                'reference': reference,
                'borrower': tracking.borrower_name,
                'amount': str(recovery_amount),
                'basis': recovery_basis,
                'asset_tracking_id': tracking.id
            }
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("A recovery receivable already exists for this asset record.", "error")
        return redirect(url_for('inventory_dashboard'))
    flash(
        f"Recovery receivable {reference} raised for {tracking.borrower_name}.",
        "success"
    )
    return redirect(url_for('recovery_receivables_panel'))

@app.route('/bills')
def bill_search_panel():
    if 'user' not in session:
        return redirect(url_for('login'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return redirect(url_for('index'))

@app.route('/billing')
def billing_panel():
    if 'user' not in session:
        return redirect(url_for('login'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return redirect(url_for('index'))

@app.route('/expenses')
def expenses_panel():
    if 'user' not in session:
        return redirect(url_for('login'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    
    all_expenses = get_expenses()
    doc_filter = request.args.get('type', 'ALL').upper()
    expenses = [e for e in all_expenses if doc_filter == 'ALL' or e.doc_type.upper() == doc_filter]
    
    now = datetime.now()
    all_payments = PaymentHistory.query.order_by(PaymentHistory.id.asc()).all()
    payments_by_expense = {}
    for payment in all_payments:
        payments_by_expense.setdefault(payment.expense_id, []).append(payment)
    spend_month = sum(
        (
            Decimal(payment.amount) for payment in all_payments
            if payment.date.startswith(now.strftime('%Y-%m'))
        ),
        Decimal('0.00')
    )
    spend_year = sum(
        (
            Decimal(payment.amount) for payment in all_payments
            if payment.date.startswith(now.strftime('%Y'))
        ),
        Decimal('0.00')
    )
    total_pending = [
        expense for expense in all_expenses
        if expense.status in {
            'Pending Approval', 'Pending Purchase', 'Partially Paid'
        }
    ]

    return render_template(
        'expenses.html', 
        expenses=[{
            'id': e.id, 'doc_type': e.doc_type, 'date_created': e.date_created,
            'caretaker_name': e.caretaker_name, 'item_description': e.item_description,
            'estimated_amount': e.estimated_amount, 'actual_amount': e.actual_amount,
            'invoice_ref': e.invoice_ref, 'receipt_file': e.receipt_file,
            'receipt_note': e.receipt_note, 'status': e.status,
            'logged_by': e.logged_by, 'approved_by': e.approved_by,
            'rejected_by': e.rejected_by
        } for e in expenses], 
        total_pending_count=len(total_pending),
        total_pending_amount=sum(
            (
                max(
                    Decimal(e.estimated_amount) - Decimal(e.actual_amount),
                    Decimal('0.00')
                )
                for e in total_pending
            ),
            Decimal('0.00')
        ),
        total_fulfilled_count=sum(
            1 for e in all_expenses if e.status == 'Fulfilled'
        ),
        spend_year=spend_year,
        all_count=len(all_expenses),
        lpo_count=sum(1 for e in all_expenses if e.doc_type == 'LPO'),
        bill_count=sum(1 for e in all_expenses if e.doc_type == 'Bill'),
        recovery_count=sum(1 for e in all_expenses if e.doc_type == 'Recovery'),
        current_filter=doc_filter,
        payments_by_expense=payments_by_expense,
        users=get_users(), 
        spend_month=spend_month,
        user=session.get('user'),
        role=session.get('role')
    )

@app.route('/procurement_analytics')
def procurement_analytics():
    if 'user' not in session:
        return redirect(url_for('login'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')

    expenses = get_expenses()
    total_committed = sum(
        (
            Decimal(expense.estimated_amount)
            for expense in expenses
            if expense.doc_type == 'LPO'
            and expense.status not in {'Pending Approval', 'Rejected'}
        ),
        Decimal('0.00')
    )
    total_savings = Decimal('0.00')
    total_overpay = Decimal('0.00')
    total_partial = Decimal('0.00')
    status_counts = {
        'Fulfilled': 0,
        'Partially Paid': 0,
        'Pending': 0,
        'Pending Approval': 0,
        'Rejected': 0
    }
    cost_centers = {}
    records = []
    for expense in expenses:
        estimated = Decimal(expense.estimated_amount)
        actual = Decimal(expense.actual_amount)
        if expense.status == 'Fulfilled':
            status_counts['Fulfilled'] += 1
            variance = estimated - actual
            if variance > 0:
                total_savings += variance
                variance_type = 'Favorable Savings'
            elif variance < 0:
                total_overpay += abs(variance)
                variance_type = 'Overpayment'
            else:
                variance_type = 'Exact Match'
        elif expense.status == 'Partially Paid':
            status_counts['Partially Paid'] += 1
            balance = max(estimated - actual, Decimal('0.00'))
            total_partial += balance
            variance_type = 'Partial Balance Due'
        elif expense.status == 'Pending Approval':
            status_counts['Pending Approval'] += 1
            variance_type = None
        elif expense.status == 'Rejected':
            status_counts['Rejected'] += 1
            variance_type = None
        else:
            status_counts['Pending'] += 1
            variance_type = None

        cost_centers[expense.caretaker_name] = (
            cost_centers.get(expense.caretaker_name, Decimal('0.00')) + actual
        )
        if variance_type:
            variance_amount = (
                abs(estimated - actual)
                if expense.status == 'Fulfilled'
                else max(estimated - actual, Decimal('0.00'))
            )
            records.append({
                'id': expense.id,
                'date': expense.date_created,
                'item': expense.item_description,
                'audit_ref': expense.audit_ref,
                'invoice_ref': expense.invoice_ref,
                'variance_type': variance_type,
                'variance_amount': variance_amount
            })

    return render_template(
        'procurement_analytics.html',
        total_committed=total_committed,
        total_savings=total_savings,
        total_overpay=total_overpay,
        total_partial=total_partial,
        sorted_cost_centers=sorted(
            cost_centers.items(), key=lambda item: item[1], reverse=True
        ),
        status_counts=status_counts,
        records=records
    )

@app.route('/fixed_assets')
def fixed_assets_panel():
    if 'user' not in session:
        return redirect(url_for('login'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return render_template(
        'fixed_assets.html',
        assets=FixedAsset.query.order_by(FixedAsset.asset_tag).all(),
        user=session.get('user'),
        role=session.get('role')
    )

@app.route('/recovery_receivables')
def recovery_receivables_panel():
    if 'user' not in session:
        return redirect(url_for('login'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return render_template(
        'recovery_receivables.html',
        receivables=RecoveryReceivable.query.order_by(
            RecoveryReceivable.created_at.desc()
        ).all(),
        user=session.get('user'),
        role=session.get('role')
    )

@app.route('/fixed_assets/add', methods=['POST'])
def add_fixed_asset():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    name = request.form.get('name', '').strip()
    category = request.form.get('category', '').strip()
    subcategory = request.form.get('subcategory', '').strip()
    description = request.form.get('description', '').strip()
    serial_number = request.form.get('serial_number', '').strip()
    location = request.form.get('location', '').strip()
    custodian = request.form.get('custodian', '').strip()
    asset_tag = request.form.get('asset_tag', '').strip().upper()
    inventory_item_id = request.form.get('inventory_item_id', type=int)
    supplier_id = request.form.get('supplier_id', type=int)
    department_id = request.form.get('department_id', type=int)
    acquisition_date_raw = request.form.get('acquisition_date', '').strip()
    raw_cost = request.form.get('acquisition_cost', '').strip()
    raw_salvage = request.form.get('salvage_value', '0').strip()
    raw_quantity = request.form.get('quantity', '1').strip()
    raw_life = request.form.get('useful_life_months', '').strip()
    status = request.form.get('status', 'IN_USE').strip().upper()

    inventory_item = (
        db.session.get(InventoryItem, inventory_item_id)
        if inventory_item_id else None
    )
    supplier = db.session.get(Supplier, supplier_id) if supplier_id else None
    department = db.session.get(Department, department_id) if department_id else None
    if inventory_item_id and (
        not inventory_item or inventory_item.is_consumable
    ):
        flash("Select a valid durable inventory item, or leave the link blank.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if supplier_id and not supplier:
        flash("Select a valid supplier.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if department_id and not department:
        flash("Select a valid department.", "error")
        return redirect(url_for('fixed_assets_panel'))

    if inventory_item:
        name = name or inventory_item.name
        category = category or inventory_item.category
        subcategory = subcategory or inventory_item.subcategory
    category = category or 'Other'
    if category not in FIXED_ASSET_CATEGORIES:
        flash("Select a valid fixed-asset category.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if not name or len(name) > 150:
        flash("Enter a valid asset name.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if (
        len(subcategory) > 60 or len(description) > 500
        or len(serial_number) > 120 or len(location) > 120
        or len(custodian) > 120 or len(asset_tag) > 32
    ):
        flash("One or more asset fields exceed the allowed length.", "error")
        return redirect(url_for('fixed_assets_panel'))

    try:
        acquisition_date = (
            datetime.strptime(acquisition_date_raw, '%Y-%m-%d').date()
            if acquisition_date_raw else datetime.now().date()
        )
    except ValueError:
        flash("Acquisition date must use YYYY-MM-DD format.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if acquisition_date > datetime.now().date():
        flash("Acquisition date cannot be in the future.", "error")
        return redirect(url_for('fixed_assets_panel'))

    quantity = parse_quantity(raw_quantity)
    try:
        useful_life_months = (
            int(raw_life) if raw_life else fixed_asset_default_life(category)
        )
        salvage_value = Decimal(raw_salvage or '0').quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
        acquisition_cost = (
            Decimal(raw_cost).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            if raw_cost else None
        )
    except (InvalidOperation, ValueError):
        flash("Enter valid quantity, cost, salvage, and useful-life values.", "error")
        return redirect(url_for('fixed_assets_panel'))

    if acquisition_cost is None and inventory_item:
        item_cost = item_unit_cost(inventory_item)
        if item_cost is not None:
            acquisition_cost = (item_cost * quantity).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
    if (
        acquisition_cost is None or not acquisition_cost.is_finite()
        or acquisition_cost <= 0
        or acquisition_cost > Decimal('999999999.99')
        or quantity is None or quantity <= 0 or quantity > 1000000
        or not salvage_value.is_finite() or salvage_value < 0
        or salvage_value > acquisition_cost
        or useful_life_months <= 0 or useful_life_months > 600
        or status not in {'IN_USE', 'IN_STORE', 'UNDER_REPAIR'}
    ):
        flash(
            "Enter a positive acquisition cost and valid quantity, salvage, "
            "useful life, and status.", "error"
        )
        return redirect(url_for('fixed_assets_panel'))

    if asset_tag:
        if FixedAsset.query.filter(
            db.func.lower(FixedAsset.asset_tag) == asset_tag.lower()
        ).first():
            flash("That asset tag is already in use.", "error")
            return redirect(url_for('fixed_assets_panel'))
    else:
        asset_tag = generate_fixed_asset_tag()

    asset = FixedAsset(
        asset_tag=asset_tag,
        name=name,
        category=category,
        subcategory=subcategory or None,
        description=description or None,
        serial_number=serial_number or None,
        inventory_item_id=inventory_item.id if inventory_item else None,
        supplier_id=supplier.id if supplier else None,
        department_id=department.id if department else None,
        location=location or None,
        custodian=custodian or None,
        acquisition_date=acquisition_date,
        acquisition_cost=acquisition_cost,
        quantity=quantity,
        salvage_value=salvage_value,
        useful_life_months=useful_life_months,
        depreciation_method='STRAIGHT_LINE',
        accumulated_depreciation=Decimal('0.00'),
        status=status,
        created_by=session.get('user')
    )
    db.session.add(asset)
    db.session.flush()
    log_audit_event(
        'FIXED_ASSET_CREATED', 'fixed_asset', asset.id,
        f"Fixed asset {asset.asset_tag} ({asset.name}) added at KSh {asset.acquisition_cost:,.2f}",
        {
            'asset_tag': asset.asset_tag,
            'name': asset.name,
            'category': asset.category,
            'acquisition_cost': str(asset.acquisition_cost),
            'quantity': float(asset.quantity),
            'useful_life_months': asset.useful_life_months,
            'status': asset.status
        }
    )
    db.session.commit()
    flash(f"Fixed asset {asset.asset_tag} added to the register.", "success")
    return redirect(url_for('fixed_assets_panel'))

@app.route('/fixed_assets/<int:asset_id>/update', methods=['POST'])
def update_fixed_asset(asset_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    asset = db.session.get(FixedAsset, asset_id)
    if not asset:
        return "Fixed asset not found.", 404
    if asset.status in {'DISPOSED', 'LOST'}:
        flash("Disposed or lost assets cannot be edited.", "error")
        return redirect(url_for('fixed_assets_panel'))

    name = request.form.get('name', '').strip()
    category = request.form.get('category', '').strip()
    subcategory = request.form.get('subcategory', '').strip()
    description = request.form.get('description', '').strip()
    serial_number = request.form.get('serial_number', '').strip()
    location = request.form.get('location', '').strip()
    custodian = request.form.get('custodian', '').strip()
    department_id = request.form.get('department_id', type=int)
    supplier_id = request.form.get('supplier_id', type=int)
    raw_life = request.form.get('useful_life_months', '').strip()
    raw_salvage = request.form.get('salvage_value', '').strip()
    raw_life = raw_life or str(asset.useful_life_months)
    raw_salvage = raw_salvage or str(asset.salvage_value)
    status = request.form.get('status', asset.status).strip().upper()

    department = db.session.get(Department, department_id) if department_id else None
    supplier = db.session.get(Supplier, supplier_id) if supplier_id else None
    if department_id and not department:
        flash("Select a valid department.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if supplier_id and not supplier:
        flash("Select a valid supplier.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if (
        not name or len(name) > 150 or category not in FIXED_ASSET_CATEGORIES
        or len(subcategory) > 60 or len(description) > 500
        or len(serial_number) > 120 or len(location) > 120
        or len(custodian) > 120 or status not in DEPRECIABLE_STATUSES
    ):
        flash("Enter valid fixed-asset details.", "error")
        return redirect(url_for('fixed_assets_panel'))

    try:
        useful_life_months = int(raw_life)
        salvage_value = Decimal(raw_salvage).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, ValueError):
        flash("Enter a valid useful life and salvage value.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if (
        useful_life_months <= 0 or useful_life_months > 600
        or not salvage_value.is_finite() or salvage_value < 0
        or salvage_value > Decimal(str(asset.acquisition_cost))
    ):
        flash("Useful life and salvage value are outside the allowed range.", "error")
        return redirect(url_for('fixed_assets_panel'))

    if Decimal(str(asset.accumulated_depreciation)) > 0 and (
        useful_life_months != asset.useful_life_months
        or salvage_value != Decimal(str(asset.salvage_value))
    ):
        flash(
            "Useful life and salvage value cannot be changed after depreciation has been posted.",
            "error"
        )
        return redirect(url_for('fixed_assets_panel'))

    asset.name = name
    asset.category = category
    asset.subcategory = subcategory or None
    asset.description = description or None
    asset.serial_number = serial_number or None
    asset.location = location or None
    asset.custodian = custodian or None
    asset.department_id = department.id if department else None
    asset.supplier_id = supplier.id if supplier else None
    asset.useful_life_months = useful_life_months
    asset.salvage_value = salvage_value
    asset.status = status
    log_audit_event(
        'FIXED_ASSET_UPDATED', 'fixed_asset', asset.id,
        f"Fixed asset {asset.asset_tag} updated",
        {
            'asset_tag': asset.asset_tag,
            'name': asset.name,
            'status': asset.status,
            'useful_life_months': asset.useful_life_months,
            'salvage_value': str(asset.salvage_value),
            'location': asset.location,
            'custodian': asset.custodian
        }
    )
    db.session.commit()
    flash(f"Fixed asset {asset.asset_tag} updated.", "success")
    return redirect(url_for('fixed_assets_panel'))

@app.route('/fixed_assets/<int:asset_id>/dispose', methods=['POST'])
def dispose_fixed_asset(asset_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    asset = db.session.get(FixedAsset, asset_id)
    if not asset:
        return "Fixed asset not found.", 404
    if asset.status in {'DISPOSED', 'LOST'}:
        flash("This asset has already been disposed or written off.", "error")
        return redirect(url_for('fixed_assets_panel'))

    disposal_type = request.form.get('disposal_type', 'DISPOSED').strip().upper()
    disposal_date_raw = request.form.get('disposal_date', '').strip()
    raw_proceeds = request.form.get('disposal_proceeds', '0').strip()
    reason = request.form.get('disposal_reason', '').strip()
    if disposal_type not in {'DISPOSED', 'LOST'}:
        flash("Select a valid disposal type.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if not disposal_date_raw or not is_valid_iso_date(disposal_date_raw):
        flash("Disposal date must use YYYY-MM-DD format.", "error")
        return redirect(url_for('fixed_assets_panel'))
    try:
        disposal_date = datetime.strptime(disposal_date_raw, '%Y-%m-%d').date()
        proceeds = Decimal(raw_proceeds or '0').quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, ValueError):
        flash("Enter a valid disposal date and proceeds amount.", "error")
        return redirect(url_for('fixed_assets_panel'))
    if (
        disposal_date < asset.acquisition_date
        or disposal_date > datetime.now().date()
        or not proceeds.is_finite() or proceeds < 0
        or proceeds > Decimal('999999999.99')
        or not reason or len(reason) > 500
    ):
        flash("Enter a valid disposal date, proceeds amount, and reason.", "error")
        return redirect(url_for('fixed_assets_panel'))

    net_book_value = asset.net_book_value
    asset.status = disposal_type
    asset.disposal_date = disposal_date
    asset.disposal_proceeds = proceeds
    asset.disposal_reason = reason
    asset.gain_loss_on_disposal = (proceeds - net_book_value).quantize(
        Decimal('0.01'), rounding=ROUND_HALF_UP
    )
    asset.is_capitalized = False
    asset.decapitalized_at = datetime.utcnow()
    log_audit_event(
        'FIXED_ASSET_DISPOSED', 'fixed_asset', asset.id,
        f"Fixed asset {asset.asset_tag} marked {disposal_type.lower()}: {reason}",
        {
            'asset_tag': asset.asset_tag,
            'name': asset.name,
            'disposal_type': disposal_type,
            'disposal_date': disposal_date.isoformat(),
            'proceeds': f"{proceeds:.2f}",
            'net_book_value_at_disposal': str(net_book_value),
            'gain_loss': str(asset.gain_loss_on_disposal),
            'reason': reason
        }
    )
    db.session.commit()
    flash(
        f"Fixed asset {asset.asset_tag} marked {disposal_type.lower()} with "
        f"gain/loss of {asset.gain_loss_on_disposal:.2f}.",
        "success"
    )
    return redirect(url_for('fixed_assets_panel'))

@app.route('/fixed_assets/depreciate', methods=['POST'])
def run_depreciation():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    period = request.form.get('period', '').strip()
    if not is_valid_period(period):
        flash("Depreciation period must use YYYY-MM format.", "error")
        return redirect(url_for('fixed_assets_panel'))
    year, month = parse_period(period)
    today = datetime.now()
    if (year, month) > (today.year, today.month):
        flash("Depreciation cannot be posted for a future period.", "error")
        return redirect(url_for('fixed_assets_panel'))
    period_end = period_end_date(period)

    entry_count = 0
    total_amount = Decimal('0.00')
    try:
        for asset in FixedAsset.query.all():
            if asset.status not in DEPRECIABLE_STATUSES or not asset.is_capitalized:
                continue
            if not asset.acquisition_date or asset.acquisition_date > period_end:
                continue
            start_year, start_month = add_period_months(
                asset.acquisition_date.year, asset.acquisition_date.month, 1
            )
            start_period = period_string(start_year, start_month)
            next_p = (
                next_period(asset.last_depreciated_period)
                if asset.last_depreciated_period else start_period
            )
            if not next_p or next_p < start_period:
                next_p = start_period
            if next_p > period:
                continue
            if asset.disposal_date:
                disposal_period = period_string(
                    asset.disposal_date.year, asset.disposal_date.month
                )
                if next_p >= disposal_period:
                    continue
            while next_p and next_p <= period:
                if asset.disposal_date:
                    disposal_period = period_string(
                        asset.disposal_date.year, asset.disposal_date.month
                    )
                    if next_p >= disposal_period:
                        break
                existing = DepreciationEntry.query.filter_by(
                    fixed_asset_id=asset.id, period=next_p
                ).first()
                if existing:
                    asset.last_depreciated_period = next_p
                    next_p = next_period(next_p)
                    continue
                remaining = (
                    asset.depreciable_base
                    - Decimal(str(asset.accumulated_depreciation))
                )
                amount = min(asset.monthly_depreciation, remaining)
                if amount <= 0:
                    break
                asset.accumulated_depreciation = (
                    Decimal(str(asset.accumulated_depreciation)) + amount
                )
                asset.last_depreciated_period = next_p
                db.session.add(DepreciationEntry(
                    fixed_asset_id=asset.id,
                    period=next_p,
                    amount=amount,
                    accumulated_after=asset.accumulated_depreciation,
                    created_by=session.get('user')
                ))
                entry_count += 1
                total_amount += amount
                next_p = next_period(next_p)
        if entry_count:
            log_audit_event(
                'DEPRECIATION_POSTED', 'fixed_asset', None,
                f"Depreciation posted for {period}: {entry_count} entry(s), KSh {total_amount:,.2f}",
                {
                    'period': period,
                    'entry_count': entry_count,
                    'total_amount': str(total_amount)
                }
            )
        db.session.commit()
    except (IntegrityError, SQLAlchemyError):
        db.session.rollback()
        app.logger.exception("Failed to post fixed-asset depreciation")
        flash("Depreciation could not be posted. No changes were saved.", "error")
        return redirect(url_for('fixed_assets_panel'))

    if entry_count:
        flash(
            f"Posted {entry_count} depreciation entr"
            f"{'y' if entry_count == 1 else 'ies'} totalling "
            f"{total_amount:,.2f} through {period}.",
            "success"
        )
    else:
        flash(f"No depreciation was due through {period}.", "success")
    return redirect(url_for('fixed_assets_panel'))

@app.route('/suppliers/add', methods=['POST'])
def add_supplier():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    name = request.form.get('name', '').strip()
    contact_person = request.form.get('contact_person', '').strip()
    phone = request.form.get('phone', '').strip()
    email = request.form.get('email', '').strip()
    address = request.form.get('address', '').strip()
    raw_terms = request.form.get('payment_terms_days', '30').strip()
    try:
        payment_terms_days = int(raw_terms)
    except ValueError:
        payment_terms_days = -1
    if (
        not name or len(name) > 120
        or len(contact_person) > 120
        or len(phone) > 40
        or len(email) > 120
        or len(address) > 255
        or payment_terms_days < 0 or payment_terms_days > 365
    ):
        flash("Enter a valid supplier name, terms, and contact details.", "error")
        return redirect(url_for('expenses_panel'))
    existing = Supplier.query.filter(
        db.func.lower(Supplier.name) == name.lower()
    ).first()
    if existing:
        flash("A supplier with this name already exists.", "error")
        return redirect(url_for('expenses_panel'))
    supplier = Supplier(
        name=name,
        contact_person=contact_person or None,
        phone=phone or None,
        email=email or None,
        address=address or None,
        payment_terms_days=payment_terms_days
    )
    db.session.add(supplier)
    db.session.flush()
    log_audit_event(
        'SUPPLIER_CREATED', 'supplier', supplier.id,
        f"Supplier '{name}' added",
        {'name': name, 'payment_terms_days': payment_terms_days}
    )
    db.session.commit()
    flash(f"Supplier '{name}' added.", "success")
    return redirect(url_for('expenses_panel'))

@app.route('/suppliers/<int:supplier_id>/toggle', methods=['POST'])
def toggle_supplier(supplier_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    supplier = db.session.get(Supplier, supplier_id)
    if not supplier:
        return "Supplier not found.", 404
    supplier.is_active = not supplier.is_active
    log_audit_event(
        'SUPPLIER_STATUS_CHANGED', 'supplier', supplier.id,
        f"Supplier '{supplier.name}' {'activated' if supplier.is_active else 'deactivated'}",
        {'name': supplier.name, 'is_active': supplier.is_active}
    )
    db.session.commit()
    flash(
        f"Supplier '{supplier.name}' "
        f"{'activated' if supplier.is_active else 'deactivated'}.",
        "success"
    )
    return redirect(url_for('expenses_panel'))

@app.route('/reorder/create_lpo', methods=['POST'])
def create_reorder_lpo():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    raw_item_ids = request.form.getlist('item_ids[]')
    try:
        item_ids = sorted({int(value) for value in raw_item_ids})
    except ValueError:
        flash("Select valid low-stock items.", "error")
        return redirect(url_for('inventory_dashboard'))
    buyer = request.form.get('caretaker_name', '').strip()
    supplier_id = request.form.get('supplier_id', type=int)
    supplier = db.session.get(Supplier, supplier_id) if supplier_id else None
    if supplier_id and (not supplier or not supplier.is_active):
        flash("Select a valid active supplier.", "error")
        return redirect(url_for('inventory_dashboard'))
    if not item_ids or not buyer or len(buyer) > 100:
        flash("Select at least one low-stock item and a buyer.", "error")
        return redirect(url_for('inventory_dashboard'))
    items = InventoryItem.query.filter(
        InventoryItem.id.in_(item_ids),
        InventoryItem.is_active.is_(True)
    ).all()
    if len(items) != len(item_ids):
        flash("One or more selected items are no longer available.", "error")
        return redirect(url_for('inventory_dashboard'))
    lines_data = []
    total_amount = Decimal('0.00')
    for item in items:
        if item.current_stock > item.reorder_level:
            flash(f"{item.name} is no longer below its reorder level.", "error")
            return redirect(url_for('inventory_dashboard'))
        unit_cost = item_unit_cost(item)
        if unit_cost is None or unit_cost <= 0:
            flash(f"Set a unit cost for {item.name} before creating an LPO.", "error")
            return redirect(url_for('inventory_dashboard'))
        quantity = max(
            item.reorder_level * 2 - item.current_stock,
            item.reorder_level,
            Decimal('0.001')
        ).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)
        line_total = (unit_cost * quantity).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
        lines_data.append((item, quantity, unit_cost, line_total))
        total_amount += line_total
    if total_amount <= 0 or total_amount > Decimal('999999999.99'):
        flash("The reorder LPO total is outside the supported range.", "error")
        return redirect(url_for('inventory_dashboard'))

    new_id = generate_prefixed_id('LPO')
    invoice_date = datetime.now().date()
    terms = supplier.payment_terms_days if supplier else 30
    new_exp = Expense(
        id=new_id,
        doc_type='LPO',
        date_created=datetime.now().strftime('%Y-%m-%d %H:%M'),
        caretaker_name=buyer,
        item_description=('Reorder: ' + '; '.join(
            f"{item.name} x{quantity}" for item, quantity, _, _ in lines_data
        ))[:2000],
        estimated_amount=f"{total_amount:.2f}",
        actual_amount='0.00',
        status='Pending Approval',
        supplier_id=supplier.id if supplier else None,
        invoice_date=invoice_date.isoformat(),
        due_date=(
            invoice_date + timedelta(days=max(terms or 30, 0))
        ).isoformat(),
        receipt_status='PENDING',
        logged_by=session.get('user')
    )
    for index, (item, quantity, unit_cost, line_total) in enumerate(
        lines_data, start=1
    ):
        new_exp.lines.append(ExpenseLine(
            line_no=index,
            inventory_item_id=item.id,
            description=item.name,
            category=item.category,
            quantity_ordered=quantity,
            unit_cost=unit_cost,
            line_total=line_total
        ))
    db.session.add(new_exp)
    log_audit_event(
        'REORDER_LPO_CREATED', 'expense', new_id,
        f"Reorder LPO {new_id} created for {len(lines_data)} item(s): KSh {total_amount:,.2f}",
        {
            'doc_type': 'LPO',
            'amount': str(total_amount),
            'buyer': buyer,
            'supplier': supplier.name if supplier else None,
            'items': [{
                'item_id': item.id,
                'item': item.name,
                'quantity': str(quantity),
                'unit_cost': str(unit_cost)
            } for item, quantity, unit_cost, _ in lines_data]
        }
    )
    db.session.commit()
    flash(f"Reorder LPO {new_id} created for {len(lines_data)} item(s).", "success")
    return redirect(url_for('expenses_panel'))

@app.route('/create_expense_order', methods=['POST'])

def create_expense_order():
    if 'user' not in session:
        return redirect(url_for('login'))

    doc_type = request.form.get('doc_type', 'LPO').strip().upper()
    caretaker_name = request.form.get('caretaker_name', '').strip()
    item_description = request.form.get('item_description', '').strip()
    supplier_id = request.form.get('supplier_id', type=int)
    department_id = request.form.get('department_id', type=int)
    supplier = db.session.get(Supplier, supplier_id) if supplier_id else None
    department = db.session.get(Department, department_id) if department_id else None
    if supplier_id and (not supplier or not supplier.is_active):
        flash("Select a valid active supplier.", "error")
        return redirect(url_for('expenses_panel'))
    if department_id and not department:
        flash("Select a valid department / cost centre.", "error")
        return redirect(url_for('expenses_panel'))
    if doc_type not in {'LPO', 'BILL'} or not caretaker_name or len(caretaker_name) > 100:
        flash("Enter a valid document type and buyer / caretaker.", "error")
        return redirect(url_for('expenses_panel'))

    descriptions = request.form.getlist('line_description[]')
    item_ids = request.form.getlist('line_item_id[]')
    quantities = request.form.getlist('line_quantity[]')
    unit_costs = request.form.getlist('line_unit_cost[]')
    categories = request.form.getlist('line_category[]')
    lines_data = []

    if descriptions:
        if (
            len(quantities) != len(descriptions)
            or len(unit_costs) != len(descriptions)
        ):
            flash("Each purchase line needs a description, quantity, and unit cost.", "error")
            return redirect(url_for('expenses_panel'))
        if len(item_ids) != len(descriptions):
            item_ids = [''] * len(descriptions)
        for index, raw_description in enumerate(descriptions):
            description = raw_description.strip()
            raw_item_id = item_ids[index].strip()
            inventory_item = None
            if raw_item_id:
                try:
                    inventory_item = db.session.get(
                        InventoryItem, int(raw_item_id)
                    )
                except ValueError:
                    inventory_item = None
                if not inventory_item or not inventory_item.is_active:
                    flash("Select valid active inventory items for purchase lines.", "error")
                    return redirect(url_for('expenses_panel'))
            if not description or len(description) > 500:
                flash("Each purchase line needs a valid description.", "error")
                return redirect(url_for('expenses_panel'))
            quantity = parse_quantity(quantities[index])
            try:
                unit_cost = Decimal(unit_costs[index]).quantize(
                    Decimal('0.01'), rounding=ROUND_HALF_UP
                )
            except (InvalidOperation, ValueError):
                flash("Purchase quantities and unit costs must be valid.", "error")
                return redirect(url_for('expenses_panel'))
            if (
                quantity is None or quantity <= 0 or quantity > 1000000
                or not unit_cost.is_finite() or unit_cost <= 0
                or unit_cost > Decimal('99999999.99')
            ):
                flash("Purchase quantities and unit costs must be positive and within range.", "error")
                return redirect(url_for('expenses_panel'))
            category = (
                inventory_item.category if inventory_item
                else (categories[index].strip() if index < len(categories) else '')
            )
            if not category:
                category = 'Services & Other'
            if category not in PROCUREMENT_CATEGORIES and category != 'General':
                flash("Select a valid procurement category for each line.", "error")
                return redirect(url_for('expenses_panel'))
            line_total = (unit_cost * quantity).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            lines_data.append({
                'description': description,
                'inventory_item_id': inventory_item.id if inventory_item else None,
                'category': category,
                'quantity': quantity,
                'unit_cost': unit_cost,
                'line_total': line_total
            })
    else:
        # Backward-compatible single-line form used by the server-rendered page.
        try:
            amount = Decimal(request.form.get('amount', '')).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
        except InvalidOperation:
            flash("Enter a valid estimated amount.", "error")
            return redirect(url_for('expenses_panel'))
        if (
            not item_description or len(item_description) > 2000
            or not amount.is_finite() or amount <= 0
            or amount > Decimal('999999999.99')
        ):
            flash("Enter a valid description and amount.", "error")
            return redirect(url_for('expenses_panel'))
        lines_data.append({
            'description': item_description[:500],
            'inventory_item_id': None,
            'category': 'Services & Other',
            'quantity': 1,
            'unit_cost': amount,
            'line_total': amount
        })

    total_amount = sum(
        (line['line_total'] for line in lines_data), Decimal('0.00')
    )
    if total_amount <= 0 or total_amount > Decimal('999999999.99'):
        flash("The purchase total is outside the supported amount range.", "error")
        return redirect(url_for('expenses_panel'))

    stored_doc_type = 'LPO' if doc_type == 'LPO' else 'Bill'
    new_id = generate_prefixed_id('LPO' if doc_type == 'LPO' else 'REQUISITION')
    summary = '; '.join(
        f"{line['description']} x{line['quantity']}" for line in lines_data
    )[:2000]
    requires_receipt = any(
        line['inventory_item_id'] for line in lines_data
    )
    invoice_date = datetime.now().date()
    payment_terms_days = (
        supplier.payment_terms_days if supplier else 30
    )
    new_exp = Expense(
        id=new_id,
        doc_type=stored_doc_type,
        date_created=datetime.now().strftime('%Y-%m-%d %H:%M'),
        caretaker_name=caretaker_name,
        item_description=summary or item_description,
        estimated_amount=f"{total_amount:.2f}",
        actual_amount='0.00',
        status='Pending Approval',
        supplier_id=supplier.id if supplier else None,
        department_id=department.id if department else None,
        invoice_date=invoice_date.isoformat(),
        due_date=(
            invoice_date + timedelta(days=max(payment_terms_days or 30, 0))
        ).isoformat(),
        receipt_status='PENDING' if requires_receipt else 'NOT_REQUIRED',
        logged_by=session.get('user')
    )
    for index, line in enumerate(lines_data, start=1):
        new_exp.lines.append(ExpenseLine(
            line_no=index,
            inventory_item_id=line['inventory_item_id'],
            description=line['description'],
            category=line['category'],
            quantity_ordered=line['quantity'],
            unit_cost=line['unit_cost'],
            line_total=line['line_total']
        ))
    db.session.add(new_exp)
    log_audit_event(
        'EXPENSE_SUBMITTED', 'expense', new_id,
        f"{stored_doc_type} {new_id} submitted for approval: KSh {total_amount:,.2f}",
        {
            'doc_type': stored_doc_type,
            'amount': f"{total_amount:.2f}",
            'supplier': supplier.name if supplier else None,
            'caretaker': caretaker_name,
            'logged_by': session.get('user')
        }
    )
    db.session.commit()
    flash(f"{stored_doc_type} {new_id} submitted for approval.", "success")
    return redirect(url_for('expenses_panel'))

@app.route('/approve_expense/<exp_id>', methods=['POST'])
def approve_expense(exp_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    expense = db.session.get(Expense, exp_id)
    if not expense:
        return "Expense record not found.", 404
    if expense.doc_type == 'Recovery':
        flash("Legacy recovery documents are managed as recovery receivables.", "error")
        return redirect(url_for('expenses_panel'))
    if expense.status != 'Pending Approval':
        flash("Only documents pending approval can be approved.", "error")
        return redirect(url_for('expenses_panel'))
    if expense.logged_by == session.get('user'):
        flash("A different administrator must approve this document.", "error")
        return redirect(url_for('expenses_panel'))

    approved_at = datetime.now().strftime('%Y-%m-%d %H:%M')
    approved = db.session.execute(
        update(Expense)
        .where(
            Expense.id == expense.id,
            Expense.status == 'Pending Approval',
            or_(Expense.logged_by.is_(None), Expense.logged_by != session.get('user'))
        )
        .values(
            status='Pending Purchase',
            approved_by=session.get('user'),
            approved_at=approved_at
        )
    )
    if approved.rowcount != 1:
        db.session.rollback()
        flash("This document was already processed.", "error")
        return redirect(url_for('expenses_panel'))
    log_audit_event(
        'EXPENSE_APPROVED', 'expense', exp_id,
        f"{expense.doc_type} {exp_id} approved for purchase by {session.get('user')}",
        {'amount': expense.estimated_amount, 'prepared_by': expense.logged_by}
    )
    db.session.commit()
    flash(f"Document {exp_id} approved for purchase.", "success")
    return redirect(url_for('expenses_panel'))

@app.route('/reject_expense/<exp_id>', methods=['POST'])
def reject_expense(exp_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    expense = db.session.get(Expense, exp_id)
    if not expense:
        return "Expense record not found.", 404
    if expense.doc_type == 'Recovery':
        flash("Legacy recovery documents are managed as recovery receivables.", "error")
        return redirect(url_for('expenses_panel'))
    if expense.status != 'Pending Approval':
        flash("Only documents pending approval can be rejected.", "error")
        return redirect(url_for('expenses_panel'))
    if expense.logged_by == session.get('user'):
        flash("A different administrator must reject this document.", "error")
        return redirect(url_for('expenses_panel'))
    reason = request.form.get('reason', '').strip()
    if not reason or len(reason) > 500:
        flash("Provide a rejection reason of 500 characters or fewer.", "error")
        return redirect(url_for('expenses_panel'))

    rejected = db.session.execute(
        update(Expense)
        .where(
            Expense.id == expense.id,
            Expense.status == 'Pending Approval',
            or_(Expense.logged_by.is_(None), Expense.logged_by != session.get('user'))
        )
        .values(
            status='Rejected',
            rejected_by=session.get('user'),
            rejection_reason=reason
        )
    )
    if rejected.rowcount != 1:
        db.session.rollback()
        flash("This document was already processed.", "error")
        return redirect(url_for('expenses_panel'))
    log_audit_event(
        'EXPENSE_REJECTED', 'expense', exp_id,
        f"{expense.doc_type} {exp_id} rejected by {session.get('user')}: {reason}",
        {'reason': reason, 'amount': expense.estimated_amount}
    )
    db.session.commit()
    flash(f"Document {exp_id} rejected.", "success")
    return redirect(url_for('expenses_panel'))

@app.route('/receive_goods/<exp_id>', methods=['POST'])
def receive_goods(exp_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    expense = db.session.get(Expense, exp_id)
    if not expense:
        return "Purchase document not found.", 404
    if expense.doc_type not in {'LPO', 'Bill'}:
        flash("Goods receipts can only be recorded against purchase documents.", "error")
        return redirect(url_for('expenses_panel'))
    if expense.status in {'Pending Approval', 'Rejected'}:
        flash("Approve this document before receiving goods.", "error")
        return redirect(url_for('expenses_panel'))
    if not expense.lines:
        flash("This document has no purchase lines to receive.", "error")
        return redirect(url_for('expenses_panel'))

    delivery_note_ref = request.form.get('delivery_note_ref', '').strip()
    notes = request.form.get('notes', '').strip()
    received_date_raw = request.form.get('received_date', '').strip()
    if not delivery_note_ref or len(delivery_note_ref) > 100:
        flash("Provide a delivery note / GRN reference.", "error")
        return redirect(url_for('expenses_panel'))
    if len(notes) > 2000:
        flash("Receipt notes must be 2000 characters or fewer.", "error")
        return redirect(url_for('expenses_panel'))
    if received_date_raw and not is_valid_iso_date(received_date_raw):
        flash("Received date must use YYYY-MM-DD format.", "error")
        return redirect(url_for('expenses_panel'))
    duplicate = GoodsReceipt.query.filter(
        GoodsReceipt.expense_id == expense.id,
        db.func.lower(GoodsReceipt.delivery_note_ref) == delivery_note_ref.lower()
    ).first()
    if duplicate:
        flash("This delivery note reference has already been received for this document.", "error")
        return redirect(url_for('expenses_panel'))

    line_ids = request.form.getlist('line_id[]')
    quantities = request.form.getlist('quantity_received[]')
    rejected_quantities = request.form.getlist('quantity_rejected[]')
    quantity_uoms = request.form.getlist('quantity_uom[]')
    unit_costs = request.form.getlist('unit_cost[]')
    variance_reasons = request.form.getlist('variance_reason[]')
    if (
        not line_ids
        or len(line_ids) != len(quantities)
        or len(line_ids) != len(rejected_quantities)
        or len(line_ids) != len(unit_costs)
    ):
        flash("Enter at least one received line with quantity and unit cost.", "error")
        return redirect(url_for('expenses_panel'))

    lines_by_id = {line.id: line for line in expense.lines}
    parsed_lines = []
    seen_line_ids = set()
    for index, raw_line_id in enumerate(line_ids):
        try:
            line_id = int(raw_line_id)
            received_quantity = parse_quantity(
                quantities[index], allow_zero=True
            )
            rejected_quantity = parse_quantity(
                rejected_quantities[index], allow_zero=True
            )
            unit_cost = Decimal(unit_costs[index]).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
        except (InvalidOperation, ValueError):
            flash("Received quantities and unit costs must be valid.", "error")
            return redirect(url_for('expenses_panel'))
        if received_quantity is None or rejected_quantity is None:
            flash("Received quantities must be valid.", "error")
            return redirect(url_for('expenses_panel'))
        line = lines_by_id.get(line_id)
        if not line or line_id in seen_line_ids:
            flash("Select valid purchase lines for this receipt.", "error")
            return redirect(url_for('expenses_panel'))
        quantity_uom = (
            quantity_uoms[index].strip().lower()
            if index < len(quantity_uoms) else 'base'
        )
        if line.inventory_item and quantity_uom == 'purchase':
            received_quantity = quantity_to_base(
                received_quantity, line.inventory_item, 'purchase'
            )
            rejected_quantity = quantity_to_base(
                rejected_quantity, line.inventory_item, 'purchase'
            )
        seen_line_ids.add(line_id)
        if received_quantity < 0 or rejected_quantity < 0:
            flash("Received and rejected quantities cannot be negative.", "error")
            return redirect(url_for('expenses_panel'))
        if received_quantity + rejected_quantity == 0:
            continue
        outstanding = expense_line_outstanding(line)
        if received_quantity + rejected_quantity > outstanding:
            flash(
                f"Cannot receive more than the outstanding quantity for {line.description}.",
                "error"
            )
            return redirect(url_for('expenses_panel'))
        if (
            not unit_cost.is_finite() or unit_cost <= 0
            or unit_cost > Decimal('99999999.99')
        ):
            flash("Receipt unit costs must be positive and within range.", "error")
            return redirect(url_for('expenses_panel'))
        price_variance = (
            (unit_cost - Decimal(str(line.unit_cost))) * received_quantity
        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        variance_reason = (
            variance_reasons[index].strip()
            if index < len(variance_reasons) else ''
        )
        if price_variance != Decimal('0.00') and not variance_reason:
            flash("Explain the price variance for each line before receiving.", "error")
            return redirect(url_for('expenses_panel'))
        if len(variance_reason) > 500:
            flash("Variance reasons must be 500 characters or fewer.", "error")
            return redirect(url_for('expenses_panel'))
        parsed_lines.append((
            line, received_quantity, rejected_quantity, unit_cost,
            price_variance, variance_reason or None
        ))

    if not parsed_lines:
        flash("Enter at least one received quantity.", "error")
        return redirect(url_for('expenses_panel'))

    grn_id = generate_prefixed_id('GRN')
    received_at = (
        datetime.strptime(received_date_raw, '%Y-%m-%d')
        if received_date_raw else datetime.utcnow()
    )
    receipt = GoodsReceipt(
        id=grn_id,
        expense_id=expense.id,
        supplier_id=expense.supplier_id,
        department_id=expense.department_id,
        received_at=received_at,
        received_by=session.get('user'),
        delivery_note_ref=delivery_note_ref,
        notes=notes or None
    )
    db.session.add(receipt)
    db.session.flush()

    for line, received_quantity, rejected_quantity, unit_cost, price_variance, reason in parsed_lines:
        if line.inventory_item_id and received_quantity > 0:
            item = db.session.get(InventoryItem, line.inventory_item_id)
            if not item:
                db.session.rollback()
                flash("An inventory item on this document no longer exists.", "error")
                return redirect(url_for('expenses_panel'))
            prior_stock = item.current_stock
            prior_cost = item_unit_cost(item)
            new_stock = prior_stock + received_quantity
            if prior_stock and prior_cost is not None:
                new_cost = (
                    (prior_cost * prior_stock + unit_cost * received_quantity)
                    / Decimal(new_stock)
                ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            else:
                new_cost = unit_cost
            updated = db.session.execute(
                update(InventoryItem)
                .where(
                    InventoryItem.id == item.id,
                    InventoryItem.current_stock == prior_stock
                )
                .values(current_stock=new_stock, unit_cost=new_cost)
            )
            if updated.rowcount != 1:
                db.session.rollback()
                flash("Stock changed while receiving. Reload and try again.", "error")
                return redirect(url_for('expenses_panel'))
            record_stock_movement(
                item, 'IN', received_quantity, f"GRN {grn_id}",
                unit_cost=unit_cost,
                balance_after=new_stock,
                department_id=expense.department_id,
                expense_id=expense.id,
                goods_receipt_id=grn_id
            )
        receipt.lines.append(GoodsReceiptLine(
            expense_line_id=line.id,
            inventory_item_id=line.inventory_item_id,
            quantity_received=received_quantity,
            quantity_rejected=rejected_quantity,
            unit_cost=unit_cost,
            price_variance=price_variance,
            variance_reason=reason
        ))
        line.quantity_received += received_quantity
        line.quantity_rejected += rejected_quantity

    expense.receipt_status = expense_receipt_status(expense)
    log_audit_event(
        'GOODS_RECEIVED', 'goods_receipt', grn_id,
        f"Goods receipt {grn_id} recorded for {expense.id} ({len(parsed_lines)} lines)",
        {
            'expense_id': expense.id,
            'supplier': expense.supplier.name if expense.supplier else None,
            'delivery_note_ref': delivery_note_ref,
            'lines': [{
                'item_id': line.inventory_item_id,
                'received': float(received_quantity),
                'rejected': float(rejected_quantity),
                'unit_cost': str(unit_cost),
                'price_variance': str(price_variance)
            } for line, received_quantity, rejected_quantity, unit_cost, price_variance, reason in parsed_lines]
        }
    )
    db.session.commit()
    flash(
        f"Goods receipt {grn_id} recorded for {expense.id}.",
        "success"
    )
    return redirect(url_for('expenses_panel'))

@app.route('/fulfill_expense/<exp_id>', methods=['POST'])
def fulfill_expense(exp_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    exp = db.session.get(Expense, exp_id)
    if not exp:
        return "Expense record not found.", 404
    if exp.doc_type == 'Recovery':
        flash("Legacy recovery documents are managed as recovery receivables.", "error")
        return redirect(url_for('expenses_panel'))

    if exp.status not in {'Pending Purchase', 'Partially Paid'}:
        flash(f"Expense {exp_id} is not awaiting payment.", "error")
        return redirect(url_for('expenses_panel'))
    if exp.logged_by == session.get('user'):
        flash("A different administrator must record payment for this document.", "error")
        return redirect(url_for('expenses_panel'))

    invoice_ref = request.form.get('invoice_ref', '').strip()
    receipt_note = request.form.get('service_ref_note', '').strip()
    variance_reason = request.form.get('variance_reason', '').strip()
    upload = request.files.get('receipt_file')
    if len(invoice_ref) > 50 or len(receipt_note) > 500 or len(variance_reason) > 500:
        flash("Payment references and notes exceed the allowed length.", "error")
        return redirect(url_for('expenses_panel'))

    receipt_filename = None
    if upload and upload.filename:
        extension = validate_receipt_upload(upload)
        if not extension:
            flash("Receipt must be a valid PDF, PNG, JPG, or JPEG file.", "error")
            return redirect(url_for('expenses_panel'))
        receipt_filename = f"{secrets.token_hex(16)}.{extension}"

    if not invoice_ref and not receipt_note and not receipt_filename:
        flash("Provide an invoice/payment reference, receipt file, or service note.", "error")
        return redirect(url_for('expenses_panel'))
    if invoice_ref and PaymentHistory.query.filter(
        db.func.lower(PaymentHistory.invoice_ref) == invoice_ref.lower()
    ).first():
        flash("This invoice/payment reference has already been recorded.", "error")
        return redirect(url_for('expenses_panel'))

    try:
        payment_amount = Decimal(
            request.form.get('actual_amount', '')
        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        flash("Payment amount must be a valid number.", "error")
        return redirect(url_for('expenses_panel'))
    if (
        not payment_amount.is_finite() or payment_amount <= 0
        or payment_amount > Decimal('999999999.99')
    ):
        flash("Payment amount must be a valid positive amount.", "error")
        return redirect(url_for('expenses_panel'))

    payments = PaymentHistory.query.filter_by(expense_id=exp.id).all()
    history_paid = sum(
        (Decimal(payment.amount) for payment in payments), Decimal('0.00')
    )
    try:
        recorded_paid = Decimal(exp.actual_amount)
        estimated_amount = Decimal(exp.estimated_amount)
    except InvalidOperation:
        flash("This document has invalid stored amounts and cannot be paid.", "error")
        return redirect(url_for('expenses_panel'))
    if (
        not recorded_paid.is_finite() or recorded_paid < 0
        or not estimated_amount.is_finite() or estimated_amount <= 0
    ):
        flash("This document has invalid stored amounts and cannot be paid.", "error")
        return redirect(url_for('expenses_panel'))
    if history_paid != recorded_paid:
        app.logger.warning(
            "Expense %s has recorded paid total %s but payment history totals %s",
            exp.id, recorded_paid, history_paid
        )
    already_paid = max(recorded_paid, history_paid)
    total_actual = already_paid + payment_amount
    if expense_requires_receipt(exp):
        received_value = expense_received_value(exp)
        if received_value <= 0:
            flash("Record a goods receipt before recording payment.", "error")
            return redirect(url_for('expenses_panel'))
        if total_actual > received_value and not variance_reason:
            flash(
                "Payment exceeds the value of goods received. Explain the variance before paying.",
                "error"
            )
            return redirect(url_for('expenses_panel'))
    if total_actual > estimated_amount and not variance_reason:
        flash("Explain the cost overrun before recording this payment.", "error")
        return redirect(url_for('expenses_panel'))

    payment_date = datetime.now().strftime('%Y-%m-%d %H:%M')
    payment_status = 'Fulfilled' if total_actual >= estimated_amount else 'Partially Paid'
    updated = db.session.execute(
        update(Expense)
        .where(
            Expense.id == exp.id,
            Expense.status.in_({'Pending Purchase', 'Partially Paid'}),
            Expense.actual_amount == exp.actual_amount,
            or_(
                Expense.logged_by.is_(None),
                Expense.logged_by != session.get('user')
            )
        )
        .values(
            actual_amount=f"{total_actual:.2f}",
            invoice_ref=invoice_ref or 'N/A',
            receipt_file=receipt_filename or 'N/A',
            receipt_note=receipt_note or None,
            fulfilled_by=session.get('user'),
            last_payment_date=payment_date,
            last_payment_by=session.get('user'),
            status=payment_status
        )
    )
    if updated.rowcount != 1:
        db.session.rollback()
        flash("This document was updated by another administrator. Reload before recording payment.", "error")
        return redirect(url_for('expenses_panel'))

    saved_receipt_path = None
    if receipt_filename:
        os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
        saved_receipt_path = os.path.join(
            app.config['UPLOAD_FOLDER'], receipt_filename
        )
        upload.save(saved_receipt_path)

    db.session.add(PaymentHistory(
        expense_id=exp.id,
        amount=f"{payment_amount:.2f}",
        date=payment_date,
        paid_by=session.get('user'),
        invoice_ref=invoice_ref or None,
        receipt_file=receipt_filename,
        receipt_note=receipt_note or None,
        variance_reason=variance_reason or None
    ))
    if exp.linked_transfer_id and payment_status == 'Fulfilled':
        transfer = db.session.get(AssetTransfer, exp.linked_transfer_id)
        if transfer:
            transfer.status = 'Resolved & Paid'
    log_audit_event(
        'EXPENSE_PAYMENT_RECORDED', 'expense', exp_id,
        f"Payment of KSh {payment_amount:,.2f} recorded for {exp_id} by {session.get('user')}",
        {
            'amount': f"{payment_amount:.2f}",
            'invoice_ref': invoice_ref or None,
            'variance_reason': variance_reason or None,
            'status_after': payment_status,
            'receipt_file': receipt_filename
        }
    )
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        if saved_receipt_path:
            try:
                os.remove(saved_receipt_path)
            except OSError:
                pass
        app.logger.exception("Failed to record expense payment for %s", exp_id)
        flash("The payment could not be saved. No changes were recorded.", "error")
        return redirect(url_for('expenses_panel'))
    flash(f"Payment recorded for {exp_id}.", "success")
    return redirect(url_for('expenses_panel'))

@app.route('/lpo/<exp_id>')
def view_lpo(exp_id):
    if 'user' not in session:
        return redirect(url_for('login'))
    exp = Expense.query.get(exp_id)
    if not exp:
        return "Document not found", 404
    if exp.status in {'Pending Approval', 'Rejected'}:
        flash("Only approved procurement documents can be printed.", "error")
        return redirect(url_for('expenses_panel'))
    return render_template('lpo_print.html', exp=exp)

@app.route('/lpo_thermal/<exp_id>')
def view_lpo_thermal(exp_id):
    if 'user' not in session:
        return redirect(url_for('login'))
    exp = Expense.query.get(exp_id)
    if not exp:
        return "Document not found", 404
    if exp.status in {'Pending Approval', 'Rejected'}:
        flash("Only approved procurement documents can be printed.", "error")
        return redirect(url_for('expenses_panel'))
    return render_template('lpo_thermal.html', exp=exp)

@app.route('/cash_voucher/<exp_id>')
def view_cash_voucher(exp_id):
    if 'user' not in session:
        return redirect(url_for('login'))
    exp = Expense.query.get(exp_id)
    if not exp:
        return "Expense record not found", 404
    if exp.status in {'Pending Approval', 'Rejected'}:
        flash("Only approved expenses can have a cash voucher.", "error")
        return redirect(url_for('expenses_panel'))
    return render_template('cash_voucher.html', expense=exp)

@app.route('/transfers')
def transfers_panel():
    if 'user' not in session:
        return redirect(url_for('login'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    today = datetime.now().date()
    transfer_views = []
    overdue_count = 0
    discrepancy_count = 0
    for transfer in get_transfers():
        try:
            is_overdue = (
                transfer.status == 'Active'
                and bool(transfer.return_date)
                and datetime.strptime(transfer.return_date, '%Y-%m-%d').date() < today
            )
        except ValueError:
            is_overdue = False
        overdue_count += int(is_overdue)
        discrepancy_count += int(transfer.status == 'Discrepancy')
        recovery_receivable = RecoveryReceivable.query.filter_by(
            transfer_id=transfer.id
        ).first()
        transfer_views.append(TemplateRecord({
            'id': transfer.id,
            'date_sent': transfer.date_sent,
            'origin': transfer.origin,
            'destination': transfer.destination,
            'department': (
                transfer.department.name if transfer.department
                else transfer.destination
            ),
            'requested_by': transfer.requested_by,
            'approved_by': transfer.approved_by,
            'reconciled_by': transfer.reconciled_by,
            'custodian': transfer.custodian,
            'return_date': transfer.return_date,
            'status': transfer.status,
            'discrepancy_notes': transfer.discrepancy_notes,
            'recovery_bill_id': transfer.recovery_bill_id,
            'recovery_receivable_reference': (
                recovery_receivable.reference if recovery_receivable else None
            ),
            'reconciled_by': transfer.reconciled_by,
            'is_overdue': is_overdue,
            'items': [
                TemplateRecord({
                    'name': item.name,
                    'sent': item.sent,
                    'returned_good': item.returned_good,
                    'damaged': item.damaged,
                    'missing': item.missing,
                    'unit_cost_at_issue': item.unit_cost_at_issue,
                    'recovery_value': (
                        (
                            Decimal(item.unit_cost_at_issue)
                            * (item.damaged + item.missing)
                        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                        if item.unit_cost_at_issue is not None else None
                    )
                })
                for item in TransferItem.query.filter_by(
                    transfer_id=transfer.id
                ).all()
            ]
        }))
    return render_template(
        'transfers.html',
        transfers=transfer_views,
        inventory_items=InventoryItem.query.filter_by(
            is_consumable=False
        ).order_by(InventoryItem.name.asc()).all(),
        departments=Department.query.order_by(Department.name.asc()).all(),
        active_count=sum(1 for t in transfer_views if t.status in {'Active', 'Discrepancy'}),
        overdue_count=overdue_count,
        discrepancy_count=discrepancy_count,
        users=get_users(),
        user=session.get('user'),
        role=session.get('role')
    )

@app.route('/create_transfer', methods=['POST'])
def create_transfer():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
        
    raw_item_ids = request.form.getlist('item_id[]')
    raw_item_names = request.form.getlist('item_name[]')
    quantities = request.form.getlist('qty_sent[]')
    if not all(request.form.get(key, '').strip() for key in (
        'destination', 'requested_by', 'custodian', 'return_date'
    )) or not (raw_item_ids or raw_item_names):
        flash("Complete the transfer details and add at least one item.", "error")
        return redirect(url_for('transfers_panel'))
    return_date = request.form.get('return_date', '').strip()
    if not raw_item_ids and raw_item_names:
        resolved_ids = []
        for raw_name in raw_item_names:
            item = InventoryItem.query.filter(
                db.func.lower(InventoryItem.name) == raw_name.strip().lower(),
                InventoryItem.is_consumable.is_(False),
                InventoryItem.is_active.is_(True)
            ).first()
            if not item:
                flash(f"Unknown durable item: {raw_name}.", "error")
                return redirect(url_for('transfers_panel'))
            resolved_ids.append(str(item.id))
        raw_item_ids = resolved_ids
    try:
        parsed_return_date = datetime.strptime(return_date, '%Y-%m-%d').date()
        parsed_item_ids = [int(item_id) for item_id in raw_item_ids]
        parsed_quantities = [parse_quantity(qty) for qty in quantities]
    except ValueError:
        flash("Select valid inventory items and enter valid quantities.", "error")
        return redirect(url_for('transfers_panel'))
    if len(parsed_item_ids) != len(parsed_quantities) or any(
        item_id <= 0 for item_id in parsed_item_ids
    ) or len(parsed_item_ids) != len(set(parsed_item_ids)) or any(
        quantity is None or quantity <= 0 for quantity in parsed_quantities
    ):
        flash("Choose each inventory item once and use quantities greater than zero.", "error")
        return redirect(url_for('transfers_panel'))
    if parsed_return_date < datetime.now().date() or any(
        len(request.form.get(field, '').strip()) > limit
        for field, limit in (
            ('origin', 100), ('destination', 100),
            ('requested_by', 100), ('custodian', 100)
        )
    ):
        flash("Enter a future return date and valid transfer details.", "error")
        return redirect(url_for('transfers_panel'))

    department_id = request.form.get('department_id', type=int)
    department = db.session.get(Department, department_id) if department_id else None
    if department_id and not department:
        flash("Select a valid destination department or leave it blank.", "error")
        return redirect(url_for('transfers_panel'))
    if not department:
        department = Department.query.filter(
            db.func.lower(Department.name) == 'general'
        ).first()
        if not department:
            department = Department(name='General')
            db.session.add(department)
            db.session.flush()

    inventory_items = {
        item.id: item for item in InventoryItem.query.filter(
            InventoryItem.id.in_(parsed_item_ids),
            InventoryItem.is_consumable.is_(False),
            InventoryItem.is_active.is_(True)
        ).all()
    }
    if len(inventory_items) != len(parsed_item_ids):
        flash("Select valid durable inventory items.", "error")
        return redirect(url_for('transfers_panel'))
    origin_name = request.form.get('origin', 'Main Store').strip()
    origin_location = InventoryLocation.query.filter(
        db.func.lower(InventoryLocation.name) == origin_name.lower()
    ).first()
    for item_id, quantity in zip(parsed_item_ids, parsed_quantities):
        item = inventory_items[item_id]
        available = (
            inventory_location_balance(item.id, origin_location.id)
            if origin_location else item.current_stock
        )
        if (
            origin_location and available == 0
            and item.location_id == origin_location.id
        ):
            available = item.current_stock
        if quantity > available:
            flash(
                f"Only {available:.3f} {item.unit_of_measure} of {item.name} "
                f"are available at {origin_name}.",
                "error"
            )
            return redirect(url_for('transfers_panel'))

    prior_stocks = {
        item_id: item.current_stock for item_id, item in inventory_items.items()
    }
    unit_costs = {
        item_id: item_unit_cost(item) for item_id, item in inventory_items.items()
    }
    new_id = generate_prefixed_id('TRANSFER')
    new_trf = AssetTransfer(
        id=new_id,
        date_sent=datetime.now().strftime('%Y-%m-%d %H:%M'),
        origin=origin_name,
        destination=request.form.get('destination', ''),
        department_id=department.id,
        requested_by=request.form.get('requested_by', ''),
        approved_by=session.get('user'),
        custodian=request.form.get('custodian', ''),
        return_date=request.form.get('return_date', ''),
        status='Active'
    )
    db.session.add(new_trf)
    db.session.flush()

    for item_id, quantity in zip(parsed_item_ids, parsed_quantities):
        item = inventory_items[item_id]
        prior_stock = prior_stocks[item_id]
        unit_cost = unit_costs[item_id]
        updated = db.session.execute(
            update(InventoryItem)
            .where(
                InventoryItem.id == item_id,
                InventoryItem.is_consumable.is_(False),
                InventoryItem.current_stock == prior_stock
            )
            .values(current_stock=prior_stock - quantity)
        )
        if updated.rowcount != 1:
            db.session.rollback()
            flash("Transfer failed because stock changed or is insufficient.", "error")
            return redirect(url_for('transfers_panel'))
        tracking = AssetTracking(
            item_id=item_id,
            department_id=department.id,
            location_id=origin_location.id if origin_location else item.location_id,
            transfer_id=new_id,
            quantity=quantity,
            borrower_name=request.form.get('custodian', ''),
            status='OUT',
            issued_by=session.get('user'),
            unit_cost_at_issue=unit_cost
        )
        db.session.add(tracking)
        db.session.flush()
        transfer_line = TransferItem(
            transfer_id=new_id,
            item_id=item_id,
            asset_tracking_id=tracking.id,
            name=item.name,
            sent=quantity,
            unit_cost_at_issue=unit_cost
        )
        db.session.add(transfer_line)
        db.session.flush()
        record_stock_movement(
            item, 'OUT', quantity, f"Transfer {new_id}",
            unit_cost=unit_cost,
            balance_after=prior_stock - quantity,
            department_id=department.id,
            location_id=origin_location.id if origin_location else None
        )
        capitalize_tracking_asset(
            tracking, unit_cost, transfer_item_id=transfer_line.id
        )

    log_audit_event(
        'ASSET_TRANSFER_CREATED', 'asset_transfer', new_id,
        f"Asset transfer {new_id} to {new_trf.destination} logged for {len(parsed_item_ids)} line(s)",
        {
            'transfer_id': new_id,
            'origin': new_trf.origin,
            'destination': new_trf.destination,
            'custodian': new_trf.custodian,
            'requested_by': new_trf.requested_by,
            'lines': [{
                'item_id': item_id,
                'item': inventory_items[item_id].name,
                'quantity': str(quantity)
            } for item_id, quantity in zip(parsed_item_ids, parsed_quantities)]
        }
    )
    db.session.commit()
    flash(f"Transfer {new_id} logged.", "success")
    return redirect(url_for('transfers_panel'))

@app.route('/transfer_slip/<transfer_id>')
def view_transfer_slip(transfer_id):
    if 'user' not in session:
        return redirect(url_for('login'))
    transfer = AssetTransfer.query.get(transfer_id)
    if not transfer:
        return "Transfer not found", 404
    return render_template(
        'transfer_slip.html',
        trf=TemplateRecord({
            'id': transfer.id,
            'date_sent': transfer.date_sent,
            'origin': transfer.origin,
            'destination': transfer.destination,
            'requested_by': transfer.requested_by,
            'approved_by': transfer.approved_by,
            'custodian': transfer.custodian,
            'return_date': transfer.return_date,
            'items': [
                TemplateRecord({
                    'name': item.name,
                    'sent': item.sent,
                    'returned_good': item.returned_good,
                    'damaged': item.damaged,
                    'missing': item.missing
                })
                for item in TransferItem.query.filter_by(
                    transfer_id=transfer.id
                ).all()
            ]
        })
    )

@app.route('/transfer_return_slip/<transfer_id>')
def view_transfer_return_slip(transfer_id):
    if 'user' not in session:
        return redirect(url_for('login'))
    transfer = AssetTransfer.query.get(transfer_id)
    if not transfer:
        return "Transfer not found", 404
    return render_template(
        'transfer_return_slip.html',
        trf=TemplateRecord({
            'id': transfer.id,
            'origin': transfer.origin,
            'destination': transfer.destination,
            'requested_by': transfer.requested_by,
            'custodian': transfer.custodian,
            'status': transfer.status,
            'discrepancy_notes': transfer.discrepancy_notes,
            'recovery_bill_id': transfer.recovery_bill_id,
            'items': [
                TemplateRecord({
                    'name': item.name,
                    'sent': item.sent,
                    'returned_good': item.returned_good,
                    'damaged': item.damaged,
                    'missing': item.missing
                })
                for item in TransferItem.query.filter_by(
                    transfer_id=transfer.id
                ).all()
            ]
        })
    )

def build_transfer_recovery(transfer):
    lines = TransferItem.query.filter_by(transfer_id=transfer.id).all()
    discrepant = [line for line in lines if line.damaged + line.missing > 0]
    if not discrepant:
        return None, "This transfer has no damaged or missing items to recover."
    total_amount = Decimal('0.00')
    description_parts = []
    used_nbv = True
    first_fixed_asset_id = None
    for line in discrepant:
        fixed_asset = None
        if line.asset_tracking_id:
            fixed_asset = FixedAsset.query.filter_by(
                asset_tracking_id=line.asset_tracking_id
            ).first()
        if not fixed_asset:
            fixed_asset = FixedAsset.query.filter_by(
                transfer_item_id=line.id
            ).first()
        affected = line.damaged + line.missing
        if (
            fixed_asset and fixed_asset.recovery_basis is not None
            and Decimal(str(fixed_asset.recovery_basis)) > 0
        ):
            line_amount = Decimal(str(fixed_asset.recovery_basis)).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            if first_fixed_asset_id is None:
                first_fixed_asset_id = fixed_asset.id
        else:
            used_nbv = False
            unit_cost = (
                Decimal(line.unit_cost_at_issue)
                if line.unit_cost_at_issue is not None else None
            )
            if unit_cost is None and line.asset_tracking_id:
                tracking = db.session.get(AssetTracking, line.asset_tracking_id)
                if tracking and tracking.unit_cost_at_issue is not None:
                    unit_cost = Decimal(tracking.unit_cost_at_issue)
            if unit_cost is None:
                unit_cost = item_unit_cost(line.inventory_item)
            if unit_cost is None or unit_cost <= 0:
                return None, (
                    f"Set a valid unit cost for {line.name} before recovery."
                )
            line_amount = (unit_cost * affected).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
        total_amount += line_amount
        if total_amount > Decimal('999999999.99'):
            return None, "The recovery estimate is outside the supported range."
        description_parts.append(f"{line.name} x{affected}")
    reference = generate_prefixed_id('RECOVERY_RECEIVABLE')
    issue_date = datetime.now().date()
    receivable = RecoveryReceivable(
        reference=reference,
        transfer_id=transfer.id,
        fixed_asset_id=first_fixed_asset_id,
        borrower_name=transfer.custodian,
        department_id=transfer.department_id,
        description=(
            f"Asset recovery for transfer {transfer.id}: "
            + ", ".join(description_parts)
        )[:500],
        basis='NBV' if used_nbv else 'ISSUE_COST',
        amount=total_amount,
        amount_settled=Decimal('0.00'),
        issue_date=issue_date,
        due_date=issue_date + timedelta(days=30),
        status='OPEN',
        created_by=session.get('user')
    )
    return receivable, None

def resolve_transfer_recovery(receivable, new_status):
    """Release the parent transfer from custody once its recovery is closed."""
    if not receivable.transfer_id:
        return False
    updated = db.session.execute(
        update(AssetTransfer)
        .where(
            AssetTransfer.id == receivable.transfer_id,
            AssetTransfer.status == 'Discrepancy'
        )
        .values(status=new_status)
    )
    return updated.rowcount == 1

@app.route('/return_transfer/<transfer_id>', methods=['POST'])
def return_transfer(transfer_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    transfer = AssetTransfer.query.get(transfer_id)
    if not transfer:
        return "Transfer not found", 404
    if transfer.status in {'Fully Returned', 'Resolved & Paid', 'Resolved'} or (
        transfer.status == 'Discrepancy' and (
            transfer.recovery_bill_id
            or RecoveryReceivable.query.filter_by(
                transfer_id=transfer.id
            ).first()
        )
    ):
        flash("This transfer has already been reconciled.", "error")
        return redirect(url_for('transfers_panel'))
    if transfer.approved_by == session.get('user'):
        flash("A different administrator must reconcile this transfer.", "error")
        return redirect(url_for('transfers_panel'))
    if transfer.reconciled_by == session.get('user'):
        flash("A different administrator must verify this reconciliation.", "error")
        return redirect(url_for('transfers_panel'))

    items = TransferItem.query.filter_by(transfer_id=transfer.id).all()
    return_location = InventoryLocation.query.filter(
        db.func.lower(InventoryLocation.name) == (transfer.origin or '').lower()
    ).first()
    current_status = transfer.status
    return_values = []
    try:
        for index, item in enumerate(items):
            if (
                f'good_{index}' not in request.form
                or f'damaged_{index}' not in request.form
            ):
                raise ValueError
            good = parse_quantity(
                request.form.get(f'good_{index}', '0'), allow_zero=True
            )
            damaged = parse_quantity(
                request.form.get(f'damaged_{index}', '0'), allow_zero=True
            )
            if (
                good is None or damaged is None
                or good < 0 or damaged < 0 or good + damaged > item.sent
            ):
                raise ValueError
            return_values.append((item, good, damaged, item.sent - good - damaged))
    except ValueError:
        flash("Returned and damaged quantities must be valid and cannot exceed sent quantities.", "error")
        return redirect(url_for('transfers_panel'))

    has_discrepancy = any(damaged or missing for _, _, damaged, missing in return_values)
    discrepancy_notes = request.form.get('discrepancy_notes', '').strip()
    if has_discrepancy and not discrepancy_notes:
        flash("Explain the shortage or damage before reconciling this transfer.", "error")
        return redirect(url_for('transfers_panel'))
    if len(discrepancy_notes) > 2000:
        flash("Discrepancy notes must be 2000 characters or fewer.", "error")
        return redirect(url_for('transfers_panel'))
    new_status = 'Discrepancy' if has_discrepancy else 'Fully Returned'
    update_conditions = [
        AssetTransfer.id == transfer.id,
        AssetTransfer.status == current_status,
        or_(
            AssetTransfer.approved_by.is_(None),
            AssetTransfer.approved_by != session.get('user')
        ),
        or_(
            AssetTransfer.reconciled_by.is_(None),
            AssetTransfer.reconciled_by != session.get('user')
        )
    ]
    claimed = db.session.execute(
        update(AssetTransfer)
        .where(*update_conditions)
        .values(
            status=new_status,
            discrepancy_notes=discrepancy_notes or 'N/A',
            reconciled_by=session.get('user')
        )
    )
    if claimed.rowcount != 1:
        db.session.rollback()
        flash("This transfer was updated by another administrator.", "error")
        return redirect(url_for('transfers_panel'))

    for line, good, damaged, missing in return_values:
        unit_cost = (
            Decimal(line.unit_cost_at_issue)
            if line.unit_cost_at_issue is not None else None
        )
        tracking = (
            db.session.get(AssetTracking, line.asset_tracking_id)
            if line.asset_tracking_id else None
        )
        if tracking:
            if unit_cost is None:
                unit_cost = (
                    Decimal(tracking.unit_cost_at_issue)
                    if tracking.unit_cost_at_issue is not None
                    else item_unit_cost(tracking.item)
                )
            tracking.status = (
                'RETURNED_GOOD'
                if good == line.sent and not damaged and not missing
                else 'DAMAGED_LOST'
            )
            tracking.returned_at = datetime.utcnow()
            tracking.inspection_notes = discrepancy_notes or None
            tracking.recovery_triggered = bool(damaged or missing)
            tracking.returned_by = session.get('user')
        fixed_asset = None
        if tracking:
            fixed_asset = FixedAsset.query.filter_by(
                asset_tracking_id=tracking.id
            ).first()
        if not fixed_asset:
            fixed_asset = FixedAsset.query.filter_by(
                transfer_item_id=line.id
            ).first()
        if fixed_asset and fixed_asset.is_capitalized:
            if good == line.sent and not damaged and not missing:
                fixed_asset.status = 'IN_STORE'
                fixed_asset.is_capitalized = False
                fixed_asset.decapitalized_at = datetime.utcnow()
                fixed_asset.recovery_basis = None
            else:
                affected = damaged + missing
                per_unit_nbv = (
                    fixed_asset.net_book_value
                    / Decimal(str(fixed_asset.quantity or 1))
                )
                fixed_asset.recovery_basis = (
                    per_unit_nbv * affected
                ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                fixed_asset.status = 'LOST'
                fixed_asset.is_capitalized = False
                fixed_asset.decapitalized_at = datetime.utcnow()
        line.returned_good = good
        line.damaged = damaged
        line.missing = missing
        if (line.item_id or tracking) and good:
            inventory_item = db.session.get(
                InventoryItem, line.item_id or tracking.item_id
            )
            if not inventory_item:
                db.session.rollback()
                flash("An inventory item on this transfer no longer exists.", "error")
                return redirect(url_for('transfers_panel'))
            if unit_cost is None:
                unit_cost = item_unit_cost(inventory_item)
            prior_stock = inventory_item.current_stock
            new_stock = prior_stock + good
            updated = db.session.execute(
                update(InventoryItem)
                .where(
                    InventoryItem.id == inventory_item.id,
                    InventoryItem.current_stock == prior_stock
                )
                .values(current_stock=new_stock)
            )
            if updated.rowcount != 1:
                db.session.rollback()
                flash("Stock changed while reconciling the transfer. Reload and try again.", "error")
                return redirect(url_for('transfers_panel'))
            record_stock_movement(
                inventory_item, 'IN', good, f"Transfer return {transfer.id}",
                unit_cost=unit_cost,
                balance_after=new_stock,
                department_id=(
                    transfer.department_id
                    or (tracking.department_id if tracking else None)
                ),
                location_id=return_location.id if return_location else None
            )
    log_audit_event(
        'ASSET_TRANSFER_RETURNED', 'asset_transfer', transfer.id,
        f"Transfer {transfer.id} reconciled as {new_status} by {session.get('user')}",
        {
            'transfer_id': transfer.id,
            'status': new_status,
            'discrepancy_notes': discrepancy_notes or None,
            'lines': [{
                'name': line.name,
                'sent': str(line.sent),
                'returned_good': str(good),
                'damaged': str(damaged),
                'missing': str(missing)
            } for line, good, damaged, missing in return_values]
        }
    )
    db.session.commit()
    recovery_reference = None
    if new_status == 'Discrepancy':
        existing_receivable = RecoveryReceivable.query.filter_by(
            transfer_id=transfer.id
        ).first()
        if not existing_receivable:
            receivable, recovery_error = build_transfer_recovery(transfer)
            if receivable:
                db.session.add(receivable)
                log_audit_event(
                    'RECOVERY_RECEIVABLE_CREATED', 'recovery_receivable',
                    receivable.reference,
                    f"Recovery receivable {receivable.reference} raised for transfer {transfer.id}: KSh {receivable.amount:,.2f}",
                    {
                        'reference': receivable.reference,
                        'transfer_id': transfer.id,
                        'amount': str(receivable.amount),
                        'basis': receivable.basis
                    }
                )
                db.session.commit()
                recovery_reference = receivable.reference
            elif recovery_error:
                flash(
                    f"Return saved, but recovery could not be created: {recovery_error}",
                    "error"
                )
    if recovery_reference:
        flash(
            f"Return details saved. Recovery receivable {recovery_reference} "
            "was raised automatically.",
            "success"
        )
    else:
        flash(f"Return details saved for transfer {transfer.id}.", "success")
    return redirect(url_for('transfers_panel'))

@app.route('/create_recovery_bill/<transfer_id>', methods=['POST'])
def create_recovery_bill(transfer_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    transfer = AssetTransfer.query.get(transfer_id)
    if not transfer:
        return "Transfer not found", 404
    if transfer.status != 'Discrepancy' or transfer.recovery_bill_id:
        flash("A recovery can only be raised once for an unresolved discrepancy.", "error")
        return redirect(url_for('transfers_panel'))
    if RecoveryReceivable.query.filter_by(transfer_id=transfer.id).first():
        flash("A recovery receivable already exists for this transfer.", "error")
        return redirect(url_for('transfers_panel'))
    if (
        not transfer.discrepancy_notes
        or transfer.discrepancy_notes == 'N/A'
        or transfer.reconciled_by == session.get('user')
    ):
        flash(
            "A different administrator and a documented discrepancy are required for recovery.",
            "error"
        )
        return redirect(url_for('transfers_panel'))

    receivable, recovery_error = build_transfer_recovery(transfer)
    if not receivable:
        flash(recovery_error or "The recovery could not be created.", "error")
        return redirect(url_for('transfers_panel'))
    try:
        db.session.add(receivable)
        log_audit_event(
            'RECOVERY_RECEIVABLE_CREATED', 'recovery_receivable',
            receivable.reference,
            f"Recovery receivable {receivable.reference} raised for transfer {transfer.id}: KSh {receivable.amount:,.2f}",
            {
                'reference': receivable.reference,
                'transfer_id': transfer.id,
                'borrower': transfer.custodian,
                'amount': str(receivable.amount),
                'basis': receivable.basis
            }
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("A recovery receivable already exists for this transfer.", "error")
        return redirect(url_for('transfers_panel'))
    flash(
        f"Recovery receivable {receivable.reference} raised for "
        f"{transfer.custodian}.",
        "success"
    )
    return redirect(url_for('recovery_receivables_panel'))

@app.route('/recovery_receivables/<int:receivable_id>/settle', methods=['POST'])
def settle_recovery_receivable(receivable_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    receivable = db.session.get(RecoveryReceivable, receivable_id)
    if not receivable:
        return "Recovery receivable not found.", 404
    if receivable.status in {'SETTLED', 'WRITTEN_OFF'}:
        flash("This receivable is already closed.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    raw_amount = request.form.get('amount', '').strip()
    settled_on_raw = request.form.get('settled_on', '').strip()
    method = request.form.get('method', 'CASH').strip().upper()
    reference = request.form.get('reference', '').strip()
    notes = request.form.get('notes', '').strip()
    try:
        amount = Decimal(raw_amount).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
    except InvalidOperation:
        flash("Enter a valid settlement amount.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    if (
        not amount.is_finite() or amount <= 0
        or amount > Decimal('999999999.99')
    ):
        flash("Settlement amount must be positive and within range.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    balance = receivable.balance
    if amount > balance:
        flash(f"Settlement exceeds the outstanding balance of {balance:.2f}.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    if settled_on_raw:
        if not is_valid_iso_date(settled_on_raw):
            flash("Settlement date must use YYYY-MM-DD format.", "error")
            return redirect(url_for('recovery_receivables_panel'))
        settled_on = datetime.strptime(settled_on_raw, '%Y-%m-%d').date()
        if settled_on > datetime.now().date():
            flash("Settlement date cannot be in the future.", "error")
            return redirect(url_for('recovery_receivables_panel'))
    else:
        settled_on = datetime.now().date()
    if method not in RECOVERY_SETTLEMENT_METHODS:
        flash("Select a valid settlement method.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    if len(reference) > 100 or len(notes) > 500:
        flash("Settlement reference or notes exceed the allowed length.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    if not reference and not notes:
        flash("Provide a settlement reference or note.", "error")
        return redirect(url_for('recovery_receivables_panel'))

    current_settled = Decimal(str(receivable.amount_settled))
    new_settled = current_settled + amount
    new_status = (
        'SETTLED'
        if new_settled >= Decimal(str(receivable.amount))
        else 'PARTIALLY_SETTLED'
    )
    updated = db.session.execute(
        update(RecoveryReceivable)
        .where(
            RecoveryReceivable.id == receivable.id,
            RecoveryReceivable.amount_settled == current_settled,
            RecoveryReceivable.status.in_({'OPEN', 'PARTIALLY_SETTLED'})
        )
        .values(amount_settled=new_settled, status=new_status)
    )
    if updated.rowcount != 1:
        db.session.rollback()
        flash("This receivable was updated by another administrator. Reload before settling.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    db.session.add(RecoverySettlement(
        receivable_id=receivable.id,
        amount=amount,
        settled_on=settled_on,
        method=method,
        reference=reference or None,
        notes=notes or None,
        recorded_by=session.get('user')
    ))
    if new_status == 'SETTLED':
        resolve_transfer_recovery(receivable, 'Resolved & Paid')
    log_audit_event(
        'RECOVERY_SETTLED', 'recovery_receivable', receivable.id,
        f"Recovery settlement of KSh {amount:,.2f} recorded against {receivable.reference}",
        {
            'reference': receivable.reference,
            'amount': f"{amount:.2f}",
            'method': method,
            'reference_code': reference or None,
            'status_after': new_status,
            'borrower': receivable.borrower_name
        }
    )
    db.session.commit()
    flash(
        f"Settlement of {amount:,.2f} recorded against {receivable.reference}.",
        "success"
    )
    return redirect(url_for('recovery_receivables_panel'))

@app.route('/recovery_receivables/<int:receivable_id>/write_off', methods=['POST'])
def write_off_recovery_receivable(receivable_id):
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    receivable = db.session.get(RecoveryReceivable, receivable_id)
    if not receivable:
        return "Recovery receivable not found.", 404
    if receivable.status in {'SETTLED', 'WRITTEN_OFF'}:
        flash("This receivable is already closed.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    reason = request.form.get('reason', '').strip()
    if not reason or len(reason) > 500:
        flash("Provide a write-off reason of 500 characters or fewer.", "error")
        return redirect(url_for('recovery_receivables_panel'))
    receivable.status = 'WRITTEN_OFF'
    receivable.written_off_at = datetime.utcnow()
    receivable.written_off_by = session.get('user')
    receivable.write_off_reason = reason
    resolve_transfer_recovery(receivable, 'Resolved')
    log_audit_event(
        'RECOVERY_WRITTEN_OFF', 'recovery_receivable', receivable.id,
        f"Recovery receivable {receivable.reference} written off: {reason}",
        {
            'reference': receivable.reference,
            'outstanding_balance': str(receivable.balance),
            'reason': reason,
            'borrower': receivable.borrower_name
        }
    )
    db.session.commit()
    flash(f"Recovery receivable {receivable.reference} written off.", "success")
    return redirect(url_for('recovery_receivables_panel'))

@app.route('/export_audit_log_csv')
def export_audit_log_csv():
    if 'user' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Timestamp', 'Actor', 'Action', 'Entity Type', 'Entity ID',
        'Summary', 'Details'
    ])
    for entry in filtered_audit_logs(request.args).limit(10000).all():
        writer.writerow([
            spreadsheet_safe_cell(cell)
            for cell in (
                entry.created_at.isoformat() if entry.created_at else '',
                entry.actor or '',
                entry.action,
                entry.entity_type,
                entry.entity_id or '',
                entry.summary,
                entry.details or ''
            )
        ])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={
            'Content-Disposition':
            'attachment;filename=thika_gymkhana_audit_log.csv'
        }
    )

@app.route('/export_ap_aging_csv')
def export_ap_aging_csv():
    if 'user' not in session:
        return redirect(url_for('login'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Document', 'Type', 'Supplier', 'Department', 'Invoice Ref',
        'Invoice Date', 'Due Date', 'Balance', 'Days Overdue'
    ])
    today_date = datetime.now().date()
    for expense in get_expenses():
        if expense.status not in {'Pending Purchase', 'Partially Paid'}:
            continue
        try:
            balance = max(
                Decimal(expense.estimated_amount)
                - Decimal(expense.actual_amount),
                Decimal('0.00')
            )
        except InvalidOperation:
            continue
        if balance <= 0:
            continue
        due_date = None
        try:
            if expense.due_date:
                due_date = datetime.strptime(
                    expense.due_date[:10], '%Y-%m-%d'
                ).date()
            elif expense.invoice_date:
                due_date = datetime.strptime(
                    expense.invoice_date[:10], '%Y-%m-%d'
                ).date() + timedelta(days=30)
        except ValueError:
            due_date = today_date
        due_date = due_date or today_date
        writer.writerow([
            spreadsheet_safe_cell(cell)
            for cell in (
                expense.id,
                expense.doc_type,
                expense.supplier.name if expense.supplier else '',
                expense.department.name if expense.department else '',
                expense.invoice_ref,
                expense.invoice_date or '',
                due_date.isoformat(),
                f"{balance:.2f}",
                max((today_date - due_date).days, 0)
            )
        ])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={
            'Content-Disposition':
            'attachment;filename=thika_gymkhana_ap_aging.csv'
        }
    )

@app.route('/export_recovery_receivables_csv')
def export_recovery_receivables_csv():
    if 'user' not in session:
        return redirect(url_for('login'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Reference', 'Borrower', 'Department', 'Description', 'Basis',
        'Amount', 'Settled', 'Balance', 'Issue Date', 'Due Date',
        'Status', 'Days Overdue', 'Created By'
    ])
    today = datetime.now().date()
    for receivable in RecoveryReceivable.query.order_by(
        RecoveryReceivable.created_at.desc()
    ).all():
        days_overdue = 0
        if receivable.due_date and receivable.due_date < today:
            days_overdue = (today - receivable.due_date).days
        writer.writerow([
            spreadsheet_safe_cell(cell)
            for cell in (
                receivable.reference,
                receivable.borrower_name,
                receivable.department.name if receivable.department else '',
                receivable.description,
                receivable.basis,
                f"{Decimal(str(receivable.amount)):.2f}",
                f"{Decimal(str(receivable.amount_settled)):.2f}",
                f"{receivable.balance:.2f}",
                receivable.issue_date.isoformat() if receivable.issue_date else '',
                receivable.due_date.isoformat() if receivable.due_date else '',
                receivable.status,
                days_overdue,
                receivable.created_by or ''
            )
        ])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={
            'Content-Disposition':
            'attachment;filename=thika_gymkhana_recovery_receivables.csv'
        }
    )

ATTENDANCE_STATUSES = ('PRESENT', 'ABSENT', 'LATE', 'LEAVE')
PUBLIC_HOLIDAY_NOTE = 'Public holiday'


def attendance_current_month_end(today=None):
    today = today or datetime.now().date()
    return today.replace(day=calendar.monthrange(today.year, today.month)[1])


def attendance_recording_max_date(role, today=None):
    today = today or datetime.now().date()
    if role == 'admin':
        return attendance_current_month_end(today).isoformat()
    return today.isoformat()


def normalize_attendance_notes(notes, is_holiday_work=False):
    """Keep manual notes and automatically tag days marked as holidays."""
    parts = [
        part.strip()
        for part in str(notes or '').split(';')
        if part.strip()
    ]
    parts = [
        part for part in parts
        if part.lower() != PUBLIC_HOLIDAY_NOTE.lower()
    ]
    if is_holiday_work:
        parts.append(PUBLIC_HOLIDAY_NOTE)
    return '; '.join(parts)


def attendance_register_data(selected_date, selected_end_date, max_date=None):
    """Attendance register for the selected date or inclusive date range."""
    max_date = max_date or attendance_recording_max_date(
        session.get('role')
    )
    start_day = datetime.strptime(selected_date, '%Y-%m-%d').date()
    end_day = datetime.strptime(selected_end_date, '%Y-%m-%d').date()
    attendance_dates = [
        (start_day + timedelta(days=offset)).isoformat()
        for offset in range((end_day - start_day).days + 1)
    ]
    range_entries = Attendance.query.filter(
        Attendance.date >= selected_date,
        Attendance.date <= selected_end_date
    ).order_by(Attendance.date, Attendance.staff_id).all()
    entries_by_date = {}
    for entry in range_entries:
        entries_by_date.setdefault(entry.date, []).append(entry)
    selected_entries = {
        entry.staff_id: entry
        for entry in entries_by_date.get(selected_date, [])
    }
    staff_records = Staff.query.order_by(Staff.name).all()
    staff_list = []
    existing_log = {}
    for staff in staff_records:
        entry = selected_entries.get(staff.id)
        attendance = None
        if entry:
            attendance = {
                'status': entry.status,
                'hours_worked': entry.hours_worked,
                'is_off_day_work': entry.is_off_day_work,
                'is_holiday_work': entry.is_holiday_work,
                'notes': entry.notes or ''
            }
            existing_log[staff.id] = attendance
        staff_list.append({
            'id': staff.id,
            'name': staff.name,
            'department': staff.department,
            'attendance': attendance
        })
    staff_count = len(staff_records)
    dates = []
    for attendance_date in attendance_dates:
        day_entries = entries_by_date.get(attendance_date, [])
        dates.append({
            'date': attendance_date,
            'marked': bool(day_entries),
            'count': len(day_entries),
            'complete': bool(staff_count) and len(day_entries) >= staff_count
        })
    return {
        'date': selected_date,
        'end_date': selected_end_date,
        'max_date': max_date,
        'attendance_marked': bool(range_entries),
        'dates': dates,
        'marked_dates': [day['date'] for day in dates if day['marked']],
        'staff': staff_list,
        'existing_log': existing_log,
        'entries': [{
            'date': entry.date,
            'staff_id': entry.staff_id,
            'status': entry.status,
            'hours_worked': entry.hours_worked,
            'is_off_day_work': entry.is_off_day_work,
            'is_holiday_work': entry.is_holiday_work,
            'notes': entry.notes or ''
        } for entry in range_entries]
    }

@app.route('/hr/attendance', methods=['GET', 'POST'])
def daily_attendance():
    if 'user' not in session:
        return redirect(url_for('login'))

    if request.method == 'GET' and os.path.isfile(
        os.path.join(app.static_folder, 'react', 'assets', 'index.js')
    ):
        return render_template('react_app.html')

    today_iso = datetime.now().strftime('%Y-%m-%d')
    max_date = attendance_recording_max_date(session.get('role'))
    selected_date = (
        request.form.get('date') if request.method == 'POST'
        else request.args.get('date', today_iso)
    ) or today_iso
    selected_end_date = (
        request.form.get('end_date') if request.method == 'POST'
        else request.args.get('end_date', selected_date)
    ) or selected_date

    if request.method == 'POST':
        end_date = selected_end_date
        if not is_valid_iso_date(selected_date):
            flash("Enter a valid attendance date in YYYY-MM-DD format.", "error")
            return redirect(url_for('daily_attendance', date=today_iso))
        if not is_valid_iso_date(end_date):
            flash("Enter a valid end date in YYYY-MM-DD format.", "error")
            return redirect(url_for('daily_attendance', date=selected_date))
        if selected_date > max_date or end_date > max_date:
            message = (
                "Administrators can only record attendance through the end "
                "of the current month."
                if session.get('role') == 'admin'
                else "Attendance cannot be recorded for a future date."
            )
            flash(message, "error")
            return redirect(url_for('daily_attendance', date=today_iso))
        start_day = datetime.strptime(selected_date, '%Y-%m-%d').date()
        end_day = datetime.strptime(end_date, '%Y-%m-%d').date()
        if end_day < start_day:
            flash("The end date cannot be earlier than the start date.", "error")
            return redirect(url_for('daily_attendance', date=selected_date))
        if (end_day - start_day).days >= 31:
            flash("Attendance can be marked for a maximum of 31 days at a time.", "error")
            return redirect(url_for('daily_attendance', date=selected_date))

        staff_list = Staff.query.order_by(Staff.name).all()
        if not staff_list:
            flash("Add staff before marking attendance.", "error")
            return redirect(url_for(
                'daily_attendance', date=selected_date, end_date=end_date
            ))

        attendance_dates = [
            (start_day + timedelta(days=offset)).isoformat()
            for offset in range((end_day - start_day).days + 1)
        ]
        existing_entries = Attendance.query.filter(
            Attendance.date.in_(attendance_dates)
        ).all()
        existing_by_date = {}
        for entry in existing_entries:
            existing_by_date.setdefault(entry.date, {})[entry.staff_id] = entry
        update_existing = (
            request.form.get('update_existing') or ''
        ).strip().lower() in {'on', '1', 'true', 'yes'}
        dates_to_write = []
        skipped_dates = []
        for attendance_date in attendance_dates:
            if attendance_date in existing_by_date and not update_existing:
                skipped_dates.append(attendance_date)
            else:
                dates_to_write.append(attendance_date)
        if not dates_to_write:
            flash(
                f"Attendance for {skipped_dates[0]} has already been marked. "
                "No dates were changed. Select update to correct saved records.",
                "error"
            )
            return redirect(url_for(
                'daily_attendance', date=selected_date, end_date=end_date
            ))

        staff_attendance = []
        for staff in staff_list:
            status = (request.form.get(f'status_{staff.id}') or '').strip().upper()
            hours_value = request.form.get(f'hours_{staff.id}', '')
            try:
                hours = float(hours_value)
            except (TypeError, ValueError):
                flash(f"Enter valid hours for {staff.name}.", "error")
                return redirect(url_for(
                    'daily_attendance', date=selected_date, end_date=end_date
                ))
            if (
                status not in ATTENDANCE_STATUSES
                or not math.isfinite(hours) or not 0 <= hours <= 24
            ):
                flash(f"Enter a valid attendance status and hours for {staff.name}.", "error")
                return redirect(url_for(
                    'daily_attendance', date=selected_date, end_date=end_date
                ))
            is_off_day_work = request.form.get(f'off_day_{staff.id}') == 'on'
            is_holiday_work = request.form.get(f'holiday_{staff.id}') == 'on'
            notes = normalize_attendance_notes(
                request.form.get(f'notes_{staff.id}', '').strip(),
                is_holiday_work
            )
            staff_attendance.append((
                staff.id,
                status,
                hours,
                is_off_day_work,
                is_holiday_work,
                notes
            ))

        created = 0
        updated = 0
        for attendance_date in dates_to_write:
            day_existing = existing_by_date.get(attendance_date, {})
            for (
                staff_id, status, hours, is_off_day_work,
                is_holiday_work, notes
            ) in staff_attendance:
                entry = day_existing.get(staff_id)
                if entry is not None:
                    entry.status = status
                    entry.hours_worked = hours
                    entry.is_off_day_work = is_off_day_work
                    entry.is_holiday_work = is_holiday_work
                    entry.notes = notes
                    updated += 1
                else:
                    db.session.add(Attendance(
                        date=attendance_date,
                        staff_id=staff_id,
                        status=status,
                        hours_worked=hours,
                        is_off_day_work=is_off_day_work,
                        is_holiday_work=is_holiday_work,
                        notes=notes
                    ))
                    created += 1
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash(
                "Attendance for at least one date was already saved. "
                "No dates in this range were changed.",
                "error"
            )
            return redirect(url_for(
                'daily_attendance', date=selected_date, end_date=end_date
            ))
        if skipped_dates:
            flash(
                f"Attendance saved for {created} record(s) on {len(dates_to_write)} date(s). "
                f"{len(skipped_dates)} already-marked date(s) were left unchanged.",
                "success"
            )
        elif updated:
            flash(
                f"Attendance updated for {selected_date} through {end_date}.",
                "success"
            )
        else:
            flash(
                f"Attendance saved for {selected_date} through {end_date}.",
                "success"
            )
        return redirect(url_for(
            'daily_attendance', date=selected_date, end_date=end_date
        ))

    if not is_valid_iso_date(selected_date):
        return "Date must use YYYY-MM-DD format.", 400
    if not is_valid_iso_date(selected_end_date):
        return "End date must use YYYY-MM-DD format.", 400
    start_day = datetime.strptime(selected_date, '%Y-%m-%d').date()
    end_day = datetime.strptime(selected_end_date, '%Y-%m-%d').date()
    if end_day < start_day or selected_end_date > max_date:
        return "Attendance date range is invalid.", 400
    if (end_day - start_day).days >= 31:
        return "Attendance can be viewed for a maximum of 31 days at a time.", 400

    register = attendance_register_data(
        selected_date, selected_end_date, max_date
    )
    return render_template(
        'hr_attendance.html',
        staff_list=register['staff'],
        selected_date=register['date'],
        selected_end_date=register['end_date'],
        max_date=register['max_date'],
        existing_log=register['existing_log'],
        attendance_marked=register['attendance_marked'],
        range_dates=register['dates'],
        marked_dates=register['marked_dates'],
        user=session.get('user'),
        role=session.get('role')
    )

@app.route('/api/hr/attendance/mark', methods=['POST'])
def api_mark_attendance():
    if 'user' not in session:
        return {'error': 'Authentication required.'}, 401
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {'error': 'Invalid attendance request.'}, 400
    date_value = payload.get('date')
    staff_id = payload.get('staff_id')
    if not is_valid_iso_date(date_value or ''):
        return {'error': 'Date must use YYYY-MM-DD format.'}, 400
    max_date = attendance_recording_max_date(session.get('role'))
    if date_value > max_date:
        message = (
            'Administrators can only record attendance through the end of '
            'the current month.'
            if session.get('role') == 'admin'
            else 'Attendance cannot be recorded for a future date.'
        )
        return {'error': message}, 400
    staff = db.session.get(Staff, staff_id) if staff_id else None
    if not staff:
        return {'error': 'Staff member not found.'}, 404
    entry = Attendance.query.filter_by(
        date=date_value, staff_id=staff.id
    ).first()
    if payload.get('action') == 'delete':
        if entry is not None:
            db.session.delete(entry)
            db.session.commit()
            return {
                'message': f'Attendance cleared for {staff.name} on {date_value}.',
                'entry': None
            }
        return {'message': 'No attendance record to clear.', 'entry': None}

    status = (payload.get('status') or '').strip().upper()
    try:
        hours = float(payload.get('hours_worked'))
    except (TypeError, ValueError):
        return {'error': 'Enter valid hours worked.'}, 400
    if (
        status not in ATTENDANCE_STATUSES
        or not math.isfinite(hours) or not 0 <= hours <= 24
    ):
        return {'error': 'Enter a valid attendance status and hours (0-24).'}, 400
    is_off_day_work = bool(payload.get('is_off_day_work'))
    is_holiday_work = bool(payload.get('is_holiday_work'))
    notes = normalize_attendance_notes(
        str(payload.get('notes') or '').strip(),
        is_holiday_work
    )
    created = entry is None
    if created:
        entry = Attendance(
            date=date_value,
            staff_id=staff.id,
            status=status,
            hours_worked=hours,
            is_off_day_work=is_off_day_work,
            is_holiday_work=is_holiday_work,
            notes=notes
        )
        db.session.add(entry)
    else:
        entry.status = status
        entry.hours_worked = hours
        entry.is_off_day_work = is_off_day_work
        entry.is_holiday_work = is_holiday_work
        entry.notes = notes
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return {
            'error': 'Attendance changed elsewhere. Refresh and try again.'
        }, 409
    return {
        'message': f'{staff.name}: {status} saved for {date_value}.',
        'created': created,
        'entry': {
            'date': entry.date,
            'staff_id': entry.staff_id,
            'status': entry.status,
            'hours_worked': entry.hours_worked,
            'is_off_day_work': entry.is_off_day_work,
            'is_holiday_work': entry.is_holiday_work,
            'notes': entry.notes or ''
        }
    }

@app.route('/hr/staff/add', methods=['GET', 'POST'])
def add_staff():
    if 'user' not in session:
        return redirect(url_for('login'))

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        department = request.form.get('department', '').strip()
        if name and department:
            count = Staff.query.count() + 1
            new_id = f"STF{count:03d}"
            db.session.add(Staff(id=new_id, name=name, department=department))
            db.session.commit()
            flash(f"Staff member {name} added.", "success")
            return redirect(url_for('daily_attendance'))
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return render_template('add_staff.html', user=session.get('user'), role=session.get('role'))

@app.route('/hr/report', methods=['GET'])
def hr_payroll_report():
    if 'user' not in session:
        return redirect(url_for('login'))
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    dept_filter = request.args.get('department', 'ALL')
    if start_date or end_date:
        if not is_valid_iso_date(start_date) or not is_valid_iso_date(end_date):
            return "Start and end dates must use YYYY-MM-DD format.", 400
        start = datetime.strptime(start_date, '%Y-%m-%d').date()
        end = datetime.strptime(end_date, '%Y-%m-%d').date()
        if end < start:
            return "End date cannot be earlier than start date.", 400

    report_data = []
    staff_query = Staff.query
    if dept_filter != 'ALL':
        staff_query = staff_query.filter_by(department=dept_filter)

    for staff in staff_query.all():
        logs = Attendance.query.filter(Attendance.staff_id == staff.id, Attendance.date >= start_date, Attendance.date <= end_date).all() if start_date and end_date else []
        days_worked = sum(1 for l in logs if l.status != 'ABSENT')
        total_hours = sum(l.hours_worked for l in logs if l.status != 'ABSENT')
        report_data.append({
            'staff': {'id': staff.id, 'name': staff.name, 'department': staff.department},
            'days_worked': days_worked,
            'off_day_work': sum(1 for l in logs if l.is_off_day_work),
            'holiday_work': sum(1 for l in logs if l.is_holiday_work),
            'total_hours': total_hours,
            'overtime_hours': sum(max(0.0, l.hours_worked - 8) for l in logs if l.status != 'ABSENT'),
            'undertime_hours': sum(max(0.0, 8 - l.hours_worked) for l in logs if l.status == 'PRESENT' and l.hours_worked < 8)
        })

    departments = [d[0] for d in db.session.query(Staff.department).distinct().all()]
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    return render_template('hr_report.html', report_data=report_data, start_date=start_date, end_date=end_date, dept_filter=dept_filter, departments=departments, user=session.get('user'), role=session.get('role'))

def get_staff_attendance_report(start_date='', end_date='', department='ALL'):
    staff_query = Staff.query
    if department != 'ALL':
        staff_query = staff_query.filter_by(department=department)
    report_data = []
    for staff in staff_query.order_by(Staff.name).all():
        attendance_query = Attendance.query.filter_by(staff_id=staff.id)
        if start_date and end_date:
            attendance_query = attendance_query.filter(
                Attendance.date >= start_date,
                Attendance.date <= end_date
            )
        logs = attendance_query.order_by(Attendance.date).all()
        report_data.append({
            'staff': {'id': staff.id, 'name': staff.name, 'department': staff.department},
            'days_worked': sum(1 for log in logs if log.status != 'ABSENT'),
            'off_day_work': sum(1 for log in logs if log.is_off_day_work),
            'holiday_work': sum(1 for log in logs if log.is_holiday_work),
            'total_hours': sum(
                log.hours_worked for log in logs if log.status != 'ABSENT'
            ),
            'overtime_hours': sum(
                max(0.0, log.hours_worked - 8)
                for log in logs if log.status != 'ABSENT'
            ),
            'undertime_hours': sum(
                max(0.0, 8 - log.hours_worked)
                for log in logs
                if log.status == 'PRESENT' and log.hours_worked < 8
            )
        })
    return report_data

def validated_report_dates(start_date, end_date):
    if not start_date and not end_date:
        return True
    if not is_valid_iso_date(start_date) or not is_valid_iso_date(end_date):
        return False
    start = datetime.strptime(start_date, '%Y-%m-%d').date()
    end = datetime.strptime(end_date, '%Y-%m-%d').date()
    return end >= start

def attendance_rows(report_data):
    for row in report_data:
        staff = row['staff']
        yield (
            staff['id'], staff['name'], staff['department'],
            row['days_worked'], row['off_day_work'], row['holiday_work'],
            f"{row['total_hours']:.2f}", f"{row['overtime_hours']:.2f}",
            f"{row['undertime_hours']:.2f}"
        )

ATTENDANCE_EXPORT_CODES = {
    'PRESENT': 'P',
    'ABSENT': 'A',
    'LEAVE': 'L',
    'LATE': 'T',
}
MONTH_NAMES = (
    'January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December'
)
MONTH_ABBR = (
    'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
    'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'
)


def attendance_export_dates(start_date='', end_date=''):
    if start_date and end_date:
        start = datetime.strptime(start_date, '%Y-%m-%d').date()
        end = datetime.strptime(end_date, '%Y-%m-%d').date()
    else:
        today = datetime.now().date()
        start = today.replace(day=1)
        end = (
            (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        )
    days = [
        start + timedelta(days=offset)
        for offset in range((end - start).days + 1)
    ]
    return start, end, days


def attendance_export_filename(start, end):
    if start.year == end.year and start.month == end.month:
        return f"Staff Attendance {MONTH_ABBR[start.month - 1]} {start.year}.xlsx"
    return (
        f"Staff Attendance {start.strftime('%d %b %Y')} to "
        f"{end.strftime('%d %b %Y')}.xlsx"
    )


def build_attendance_register_workbook(start_date='', end_date='', department='ALL'):
    """Build the styled monthly attendance register workbook."""
    start, end, days = attendance_export_dates(start_date, end_date)
    same_month = start.year == end.year and start.month == end.month
    sheet_title = (
        f"{MONTH_ABBR[start.month - 1]} {start.year}" if same_month
        else 'Attendance'
    )
    period_title = (
        f"{MONTH_NAMES[start.month - 1].upper()} {start.year}"
        if same_month else
        f"{start.strftime('%d %b %Y').upper()} – {end.strftime('%d %b %Y').upper()}"
    )
    period_label = (
        f"{MONTH_NAMES[start.month - 1]} {start.year}"
        if same_month else
        f"{start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}"
    )

    staff_query = Staff.query
    if department != 'ALL':
        staff_query = staff_query.filter_by(department=department)
    staff_list = staff_query.order_by(Staff.name).all()
    staff_ids = {staff.id for staff in staff_list}
    staff_names = {staff.id: staff.name for staff in staff_list}
    entries = [
        entry for entry in Attendance.query.filter(
            Attendance.date >= start.isoformat(),
            Attendance.date <= end.isoformat()
        ).order_by(Attendance.date, Attendance.staff_id).all()
        if entry.staff_id in staff_ids
    ]
    entries_by_key = {
        (entry.staff_id, entry.date): entry for entry in entries
    }

    last_day_col = 2 + len(days)
    start_analysis_col = last_day_col + 1
    total_cols = start_analysis_col + 3
    last_col_letter = get_column_letter(total_cols)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_title[:31]
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = 'C5'

    navy = '1B365D'
    teal = '335C67'
    white = 'FFFFFF'
    alt = 'F7F9FC'
    weekend = 'EDF2F7'
    muted = '64748B'
    notes_fill = 'E8EEF5'
    border_line = 'CBD5E1'
    thin = Side(style='thin', color=border_line)
    medium = Side(style='medium', color=navy)
    border_all = Border(left=thin, right=thin, top=thin, bottom=thin)
    border_header = Border(left=thin, right=thin, top=medium, bottom=medium)
    navy_fill = PatternFill('solid', fgColor=navy)
    teal_fill = PatternFill('solid', fgColor=teal)
    white_fill = PatternFill('solid', fgColor=white)
    alt_fill = PatternFill('solid', fgColor=alt)
    weekend_fill = PatternFill('solid', fgColor=weekend)
    notes_header_fill = PatternFill('solid', fgColor=notes_fill)
    font_white_bold = Font(name='Calibri', size=10, bold=True, color=white)
    font_weekend_header = Font(
        name='Calibri', size=10, bold=True, color='CBD5E1'
    )
    font_body_bold = Font(name='Calibri', size=10, bold=True, color='000000')
    font_body = Font(name='Calibri', size=10, color='000000')
    font_weekend = Font(name='Calibri', size=10, color=muted)
    font_notes = Font(name='Calibri', size=10, italic=True, color=navy)
    font_note_line = Font(name='Calibri', size=10, color='000000')
    center = Alignment(horizontal='center', vertical='center')
    left = Alignment(horizontal='left', vertical='center')
    left_wrap = Alignment(
        horizontal='left', vertical='center', wrap_text=True
    )

    sheet.column_dimensions['A'].width = 6.3
    sheet.column_dimensions['B'].width = 20
    for column in range(3, last_day_col + 1):
        sheet.column_dimensions[get_column_letter(column)].width = 4.6
    for column in range(start_analysis_col, total_cols + 1):
        sheet.column_dimensions[get_column_letter(column)].width = 13.42

    # Title row
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols)
    title_cell = sheet.cell(
        row=1, column=1,
        value=(
            f"ATTENDANCE  REGISTER — {period_title} "
            f"({len(staff_list)} EMPLOYEES)"
        )
    )
    title_cell.fill = navy_fill
    title_cell.font = font_white_bold
    title_cell.alignment = left
    sheet.row_dimensions[1].height = 30

    # Weekday header row
    sheet.merge_cells(start_row=3, start_column=1, end_row=3, end_column=2)
    details_cell = sheet.cell(row=3, column=1, value='EMPLOYEE DETAILS')
    details_cell.fill = teal_fill
    details_cell.font = font_white_bold
    details_cell.alignment = left
    details_cell.border = border_all
    for day_index, day in enumerate(days):
        column = 3 + day_index
        cell = sheet.cell(row=3, column=column, value=day.strftime('%a'))
        cell.fill = teal_fill
        cell.font = font_weekend_header if day.weekday() >= 5 else font_white_bold
        cell.alignment = center
        cell.border = border_all
    sheet.merge_cells(
        start_row=3, start_column=start_analysis_col,
        end_row=3, end_column=total_cols
    )
    analysis_cell = sheet.cell(row=3, column=start_analysis_col, value='ANALYSIS')
    analysis_cell.fill = teal_fill
    analysis_cell.font = font_white_bold
    analysis_cell.alignment = center
    analysis_cell.border = border_all
    sheet.row_dimensions[3].height = 19.5

    # Column heading row
    for column, label in ((1, 'SN'), (2, 'Employee Name')):
        cell = sheet.cell(row=4, column=column, value=label)
        cell.fill = navy_fill
        cell.font = font_white_bold
        cell.alignment = center if column == 1 else left_wrap
        cell.border = border_header
    for day_index, day in enumerate(days):
        cell = sheet.cell(row=4, column=3 + day_index, value=day.day)
        cell.fill = navy_fill
        cell.font = font_white_bold
        cell.alignment = center
        cell.border = border_header
    for offset, label in enumerate(
        ('Present (P)', 'Paid Leave (L)', 'Absent (A)', 'Late (T)')
    ):
        cell = sheet.cell(
            row=4, column=start_analysis_col + offset, value=label
        )
        cell.fill = navy_fill
        cell.font = font_white_bold
        cell.alignment = left_wrap
        cell.border = border_header
    sheet.row_dimensions[4].height = 25.5

    # Employee rows
    first_data_row = 5
    for staff_index, staff in enumerate(staff_list):
        row = first_data_row + staff_index
        row_fill = white_fill if staff_index % 2 == 0 else alt_fill
        sn_cell = sheet.cell(row=row, column=1, value=staff_index + 1)
        sn_cell.fill = row_fill
        sn_cell.font = font_body_bold
        sn_cell.alignment = center
        sn_cell.border = border_all
        name_cell = sheet.cell(
            row=row, column=2, value=(staff.name or '').upper()
        )
        name_cell.fill = row_fill
        name_cell.font = font_body_bold
        name_cell.alignment = left
        name_cell.border = border_all
        for day_index, day in enumerate(days):
            day_key = day.isoformat()
            entry = entries_by_key.get((staff.id, day_key))
            code = ''
            if entry is not None:
                code = ATTENDANCE_EXPORT_CODES.get(
                    entry.status, str(entry.status or '')[:2]
                )
            cell = sheet.cell(row=row, column=3 + day_index, value=code)
            cell.border = border_all
            cell.alignment = center
            if day.weekday() >= 5:
                cell.fill = weekend_fill
                cell.font = font_weekend
            else:
                cell.fill = row_fill
                cell.font = font_body_bold
        day_range = (
            f"C{row}:{get_column_letter(last_day_col)}{row}"
        )
        for offset, code in enumerate(('P', 'L', 'A', 'T')):
            cell = sheet.cell(
                row=row, column=start_analysis_col + offset,
                value=f'=COUNTIF({day_range},"{code}")'
            )
            cell.fill = row_fill
            cell.font = font_body
            cell.alignment = center
            cell.border = border_all
            cell.number_format = '0'
        sheet.row_dimensions[row].height = 21.75

    # Legend row
    legend_row = first_data_row + len(staff_list)
    sheet.merge_cells(
        start_row=legend_row, start_column=1,
        end_row=legend_row, end_column=total_cols
    )
    legend_cell = sheet.cell(
        row=legend_row, column=1,
        value=(
            f"Period: {period_label} ({len(days)} Days)  |  "
            "Standard Shift: 8 Hrs/Day  |  "
            "Codes: P = Present, A = Absent, L = Paid Leave, "
            "T = Late, OFF = Rest Day"
        )
    )
    legend_cell.fill = alt_fill
    legend_cell.font = font_notes
    legend_cell.alignment = left
    legend_cell.border = border_all
    sheet.row_dimensions[legend_row].height = 21.75

    # Notes section
    notes_header_row = legend_row + 1
    sheet.merge_cells(
        start_row=notes_header_row, start_column=1,
        end_row=notes_header_row, end_column=total_cols
    )
    notes_header = sheet.cell(
        row=notes_header_row, column=1, value='NOTES'
    )
    notes_header.fill = notes_header_fill
    notes_header.font = font_notes
    notes_header.alignment = left
    notes_header.border = border_all
    sheet.row_dimensions[notes_header_row].height = 15

    holiday_dates = sorted({
        entry.date for entry in entries if entry.is_holiday_work
    })
    manual_notes = []
    for entry in entries:
        note = (entry.notes or '').strip()
        remaining = '; '.join(
            part.strip() for part in note.split(';')
            if part.strip()
            and part.strip().lower() != PUBLIC_HOLIDAY_NOTE.lower()
        )
        if remaining:
            manual_notes.append((entry.date, staff_names.get(
                entry.staff_id, entry.staff_id
            ), remaining))
    note_lines = []
    for date_value in holiday_dates:
        holiday_date = datetime.strptime(date_value, '%Y-%m-%d').date()
        note_lines.append(
            f"{holiday_date.strftime('%d/%m/%y')}  "
            "public holidays all to be paid"
        )
    for date_value, staff_name, note in manual_notes:
        note_date = datetime.strptime(date_value, '%Y-%m-%d').date()
        note_lines.append(
            f"{note_date.strftime('%d/%m/%y')}  {staff_name}: {note}"
        )
    if not note_lines:
        note_lines = ['No attendance notes recorded for this period.']
    for offset, line in enumerate(note_lines):
        row = notes_header_row + 1 + offset
        sheet.merge_cells(
            start_row=row, start_column=1,
            end_row=row, end_column=total_cols
        )
        cell = sheet.cell(row=row, column=1, value=line)
        cell.fill = white_fill
        cell.font = font_note_line
        cell.alignment = left_wrap
        cell.border = Border(left=thin, right=thin, bottom=thin)
        sheet.row_dimensions[row].height = 15.75

    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return output.getvalue(), attendance_export_filename(start, end)


def csv_download(filename, headers, rows):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(
        [spreadsheet_safe_cell(value) for value in row] for row in rows
    )
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={filename}'}
    )

def excel_download(filename, headers, rows):
    head = ''.join(f'<th>{escape(str(value))}</th>' for value in headers)
    body = ''.join(
        '<tr>' + ''.join(
            f'<td>{escape(spreadsheet_safe_cell(value))}</td>'
            for value in row
        ) + '</tr>'
        for row in rows
    )
    content = (
        '<html><head><meta charset="utf-8"></head><body><table>'
        f'<thead><tr>{head}</tr></thead><tbody>{body}</tbody>'
        '</table></body></html>'
    )
    return Response(
        content,
        mimetype='application/vnd.ms-excel',
        headers={'Content-Disposition': f'attachment; filename={filename}'}
    )

@app.route('/bills/export/csv')
def export_bills_csv():
    if 'user' not in session:
        return redirect(url_for('login'))
    bills = filtered_bills(request.args).all()
    stamp = datetime.now().strftime('%Y%m%d-%H%M')
    return csv_download(
        f'bills-{stamp}.csv', BILL_EXPORT_HEADERS, bill_export_rows(bills)
    )

@app.route('/bills/export/xlsx')
def export_bills_xlsx():
    if 'user' not in session:
        return redirect(url_for('login'))
    bills = filtered_bills(request.args).all()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Bills'
    header_fill = PatternFill('solid', fgColor='1D3FA6')
    header_font = Font(color='FFFFFF', bold=True)
    for column, label in enumerate(BILL_EXPORT_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column, value=label)
        cell.fill = header_fill
        cell.font = header_font
        sheet.column_dimensions[cell.column_letter].width = max(
            14, len(label) + 4
        )
    amount_column = BILL_EXPORT_HEADERS.index('Amount') + 1
    for row in bill_export_rows(bills):
        sheet.append([
            spreadsheet_safe_cell(value) if isinstance(value, str) else value
            for value in row
        ])
        try:
            amount_cell = sheet.cell(
                row=sheet.max_row, column=amount_column,
                value=float(Decimal(str(row[amount_column - 1])))
            )
            amount_cell.number_format = '#,##0.00'
        except (InvalidOperation, TypeError, ValueError):
            pass
    sheet.freeze_panes = 'A2'
    output = io.BytesIO()
    workbook.save(output)
    stamp = datetime.now().strftime('%Y%m%d-%H%M')
    return Response(
        output.getvalue(),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={
            'Content-Disposition': f'attachment;filename=bills-{stamp}.xlsx'
        }
    )

@app.route('/hr/export/csv')
@app.route('/hr/export_csv')
def export_hr_csv():
    if 'user' not in session:
        return redirect(url_for('login'))
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    department = request.args.get('department', 'ALL')
    if not validated_report_dates(start_date, end_date):
        return "Invalid date range.", 400
    data = get_staff_attendance_report(start_date, end_date, department)
    return csv_download(
        'hr_attendance_report.csv',
        ['Staff ID', 'Employee Name', 'Department', 'Days Worked',
         'Off Days', 'Holidays', 'Total Hours', 'Overtime Hours',
         'Undertime Hours'],
        attendance_rows(data)
    )

@app.route('/hr/export/excel')
@app.route('/hr/export_excel')
def export_hr_excel():
    if 'user' not in session:
        return redirect(url_for('login'))
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    department = request.args.get('department', 'ALL')
    if not validated_report_dates(start_date, end_date):
        return "Invalid date range.", 400
    content, filename = build_attendance_register_workbook(
        start_date, end_date, department
    )
    return Response(
        content,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"'
        }
    )

@app.route('/hr/staff/<staff_id>')
def individual_staff_report(staff_id):
    if 'user' not in session:
        return redirect(url_for('login'))
    staff = Staff.query.get(staff_id)
    if not staff:
        return "Staff member not found", 404
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    if not validated_report_dates(start_date, end_date):
        return "Invalid date range.", 400
    if os.path.isfile(os.path.join(app.static_folder, 'react', 'assets', 'index.js')):
        return render_template('react_app.html')
    query = Attendance.query.filter_by(staff_id=staff.id)
    if start_date and end_date:
        query = query.filter(
            Attendance.date >= start_date,
            Attendance.date <= end_date
        )
    history = query.order_by(Attendance.date.desc()).all()
    worked = [entry for entry in history if entry.status != 'ABSENT']
    return render_template(
        'staff_ledger.html',
        staff=staff,
        history=history,
        start_date=start_date,
        end_date=end_date,
        summary={
            'total_days': len(worked),
            'total_hours': sum(entry.hours_worked for entry in worked),
            'off_day_shifts': sum(1 for entry in worked if entry.is_off_day_work),
            'holiday_shifts': sum(1 for entry in worked if entry.is_holiday_work)
        }
    )

def staff_ledger_export(staff_id, spreadsheet=False):
    if 'user' not in session:
        return redirect(url_for('login'))
    staff = Staff.query.get(staff_id)
    if not staff:
        return "Staff member not found", 404
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    if not validated_report_dates(start_date, end_date):
        return "Invalid date range.", 400
    query = Attendance.query.filter_by(staff_id=staff.id)
    if start_date and end_date:
        query = query.filter(
            Attendance.date >= start_date,
            Attendance.date <= end_date
        )
    logs = query.order_by(Attendance.date).all()
    headers = [
        'Staff ID', 'Employee Name', 'Department', 'Date', 'Status',
        'Hours Worked', 'Off Day Work', 'Holiday Work', 'Notes'
    ]
    rows = (
        (
            staff.id, staff.name, staff.department, log.date, log.status,
            f'{log.hours_worked:.2f}', log.is_off_day_work,
            log.is_holiday_work, log.notes or ''
        )
        for log in logs
    )
    if not spreadsheet:
        return csv_download(f'{staff.id}_attendance.csv', headers, rows)

    return excel_download(f'{staff.id}_attendance.xls', headers, rows)

@app.route('/hr/staff/<staff_id>/export/csv')
def export_staff_ledger_csv(staff_id):
    return staff_ledger_export(staff_id)

@app.route('/hr/staff/<staff_id>/export/xls')
def export_staff_ledger_xls(staff_id):
    return staff_ledger_export(staff_id, spreadsheet=True)

@app.route('/export_csv')
def export_csv():
    if 'user' not in session:
        return redirect(url_for('login'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['ID', 'Date', 'Customer Name', 'Category', 'Pax', 'Amount', 'Status', 'Payment Method', 'Reference'])
    for t in Transaction.query.all():
        writer.writerow([
            spreadsheet_safe_cell(value)
            for value in (
                t.id, t.date, t.customer_name, t.category, t.pax, t.amount,
                t.status, t.payment_method, t.reference
            )
        ])
    output.seek(0)
    return Response(output, mimetype="text/csv", headers={"Content-Disposition": "attachment;filename=thika_gymkhana_transactions.csv"})

if __name__ == '__main__':
    debug = os.environ.get('FLASK_DEBUG', '0').lower() in {'1', 'true', 'yes'}
    app.run(debug=debug, port=5000)