import io
import os
import unittest
from datetime import date, datetime

os.environ['DATABASE_URL'] = 'sqlite://'

import app as app_module


class FinancialControlTests(unittest.TestCase):
    def setUp(self):
        self.app = app_module.app
        self.app.config['TESTING'] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            app_module.db.session.remove()
            app_module.db.drop_all()
            app_module.db.create_all()
            app_module.db.session.add_all([
                app_module.Service(name='Temporary Guest Fee', price=200.0),
                app_module.User(
                    username='admin',
                    name='Test Administrator',
                    password_hash=app_module.generate_password_hash(
                        'admin-pass-123'
                    ),
                    role='admin'
                ),
                app_module.User(
                    username='approver',
                    name='Second Administrator',
                    password_hash=app_module.generate_password_hash(
                        'approver-pass-123'
                    ),
                    role='admin'
                ),
                app_module.User(
                    username='cashier',
                    name='Test Cashier',
                    password_hash=app_module.generate_password_hash(
                        'cashier-pass-123'
                    ),
                    role='cashier'
                ),
            ])
            app_module.db.session.commit()
        self.login_as('admin', 'admin')

    def tearDown(self):
        with self.app.app_context():
            app_module.db.session.remove()
            app_module.db.drop_all()

    def login_as(self, username, role):
        with self.client.session_transaction() as session:
            session['user'] = username
            session['role'] = role
            session['display_name'] = username.title()

    def create_item(self, name='Test Soap', stock='10.000', cost='25.00'):
        with self.app.app_context():
            item = app_module.InventoryItem(
                name=name,
                category='Housekeeping',
                subcategory='Cleaning Supplies',
                unit_of_measure='Pieces',
                current_stock=stock,
                reorder_level='2',
                unit_cost=cost,
                is_consumable=True,
                is_active=True
            )
            app_module.db.session.add(item)
            app_module.db.session.commit()
            return item.id

    def test_stock_count_requires_second_admin_and_posts_only_once(self):
        item_id = self.create_item(stock='10.000', cost='25.00')
        response = self.client.post('/inventory/stock-counts', data={
            'item_id[]': [str(item_id)],
            'counted_quantity[]': ['8.000'],
            'reason_code[]': ['COUNT_CORRECTION'],
            'line_note[]': ['Monthly count sheet'],
            'notes': 'Month end count'
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            count = app_module.StockCount.query.one()
            count_id = count.id
            self.assertEqual(item.current_stock, 10)
            self.assertEqual(count.status, 'PENDING')
            self.assertEqual(count.created_by, 'admin')
            self.assertEqual(count.lines[0].difference, -2)
            self.assertEqual(
                app_module.StockMovement.query.filter_by(item_id=item_id).count(),
                0
            )
            self.assertTrue(app_module.AuditLog.query.filter_by(
                action='STOCK_COUNT_SUBMITTED'
            ).first())

        payload = self.client.get('/api/portal/stock-counts').get_json()
        self.assertEqual(payload['pending_count'], 1)
        self.assertEqual(payload['stock_counts'][0]['reference'], count.reference)

        self.client.post(f'/inventory/stock-counts/{count_id}/approve')
        with self.app.app_context():
            count = app_module.db.session.get(app_module.StockCount, count_id)
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            self.assertEqual(count.status, 'PENDING')
            self.assertEqual(item.current_stock, 10)

        self.login_as('approver', 'admin')
        response = self.client.post(
            f'/inventory/stock-counts/{count_id}/approve'
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            count = app_module.db.session.get(app_module.StockCount, count_id)
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            self.assertEqual(count.status, 'APPROVED')
            self.assertEqual(count.approved_by, 'approver')
            self.assertEqual(item.current_stock, 8)
            movement = app_module.StockMovement.query.filter_by(
                item_id=item_id
            ).one()
            self.assertEqual(movement.movement_type, 'ADJUSTMENT_OUT')
            self.assertEqual(movement.quantity, 2)
            self.assertEqual(movement.reason_code, 'COUNT_CORRECTION')
            self.assertTrue(app_module.AuditLog.query.filter_by(
                action='STOCK_COUNT_APPROVED'
            ).first())

        self.client.post(f'/inventory/stock-counts/{count_id}/approve')
        with self.app.app_context():
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            self.assertEqual(item.current_stock, 8)
            self.assertEqual(
                app_module.StockMovement.query.filter_by(item_id=item_id).count(),
                1
            )

    def test_stock_count_blocks_stale_book_quantity_and_supports_reject(self):
        item_id = self.create_item(stock='10.000')
        self.client.post('/inventory/stock-counts', data={
            'item_id[]': [str(item_id)],
            'counted_quantity[]': ['6.000'],
            'reason_code[]': ['THEFT'],
            'line_note[]': ['Missing items']
        })
        with self.app.app_context():
            count = app_module.StockCount.query.one()
            count_id = count.id
            reference = count.reference
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            item.current_stock = 9
            app_module.db.session.commit()

        self.login_as('approver', 'admin')
        response = self.client.post(
            f'/inventory/stock-counts/{count_id}/approve'
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            count = app_module.db.session.get(app_module.StockCount, count_id)
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            self.assertEqual(count.status, 'PENDING')
            self.assertEqual(item.current_stock, 9)
            self.assertEqual(
                app_module.StockMovement.query.filter_by(item_id=item_id).count(),
                0
            )

        response = self.client.post(
            f'/inventory/stock-counts/{count_id}/reject',
            data={'reason': 'Stock moved during count'}
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            count = app_module.db.session.get(app_module.StockCount, count_id)
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            self.assertEqual(count.status, 'REJECTED')
            self.assertEqual(count.rejection_reason, 'Stock moved during count')
            self.assertEqual(item.current_stock, 9)
            audit = app_module.AuditLog.query.filter_by(
                action='STOCK_COUNT_REJECTED'
            ).one()
            self.assertIn(reference, audit.summary)

    def test_stock_count_submission_requires_admin_and_open_item_exclusivity(self):
        item_id = self.create_item(stock='10.000')
        self.login_as('cashier', 'cashier')
        response = self.client.post('/inventory/stock-counts', data={
            'item_id[]': [str(item_id)],
            'counted_quantity[]': ['5'],
            'reason_code[]': ['COUNT_CORRECTION']
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(app_module.StockCount.query.count(), 0)

        self.login_as('admin', 'admin')
        self.client.post('/inventory/stock-counts', data={
            'item_id[]': [str(item_id)],
            'counted_quantity[]': ['5'],
            'reason_code[]': ['COUNT_CORRECTION']
        })
        self.client.post('/inventory/stock-counts', data={
            'item_id[]': [str(item_id)],
            'counted_quantity[]': ['4'],
            'reason_code[]': ['COUNT_CORRECTION']
        })
        with self.app.app_context():
            self.assertEqual(app_module.StockCount.query.count(), 1)

    def test_supplier_return_decrements_stock_and_blocks_duplicates(self):
        item_id = self.create_item(stock='5.000', cost='40.00')
        with self.app.app_context():
            supplier = app_module.Supplier(name='Test Supplier')
            app_module.db.session.add(supplier)
            app_module.db.session.commit()
            supplier_id = supplier.id

        response = self.client.post('/inventory/supplier-returns', data={
            'item_id': item_id,
            'supplier_id': supplier_id,
            'quantity': '2',
            'credit_note_ref': 'CN-001',
            'reason': 'Damaged cartons returned to supplier'
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            record = app_module.SupplierReturn.query.one()
            self.assertEqual(item.current_stock, 3)
            self.assertEqual(record.quantity, 2)
            self.assertEqual(record.total_value, 80)
            movement = app_module.StockMovement.query.filter_by(
                item_id=item_id
            ).one()
            self.assertEqual(movement.movement_type, 'OUT')
            self.assertEqual(movement.reason_code, 'SUPPLIER_RETURN')
            self.assertTrue(app_module.AuditLog.query.filter_by(
                action='SUPPLIER_RETURN_RECORDED'
            ).first())

        self.client.post('/inventory/supplier-returns', data={
            'item_id': item_id,
            'supplier_id': supplier_id,
            'quantity': '1',
            'credit_note_ref': 'cn-001',
            'reason': 'Duplicate credit note'
        })
        self.client.post('/inventory/supplier-returns', data={
            'item_id': item_id,
            'supplier_id': supplier_id,
            'quantity': '10',
            'credit_note_ref': 'CN-002',
            'reason': 'Too many'
        })
        with self.app.app_context():
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            self.assertEqual(item.current_stock, 3)
            self.assertEqual(app_module.SupplierReturn.query.count(), 1)

        self.login_as('cashier', 'cashier')
        self.client.post('/inventory/supplier-returns', data={
            'item_id': item_id,
            'supplier_id': supplier_id,
            'quantity': '1',
            'credit_note_ref': 'CN-003',
            'reason': 'Not permitted'
        })
        with self.app.app_context():
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            self.assertEqual(item.current_stock, 3)

    def test_legacy_adjustment_still_posts_and_is_audited(self):
        item_id = self.create_item(stock='10.000', cost='12.50')
        response = self.client.post('/inventory/adjust', data={
            'item_id': item_id,
            'counted_stock': '7',
            'reason_code': 'DAMAGE',
            'reason': 'Legacy quick adjustment'
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            item = app_module.db.session.get(app_module.InventoryItem, item_id)
            self.assertEqual(item.current_stock, 7)
            audit = app_module.AuditLog.query.filter_by(
                action='STOCK_ADJUSTED'
            ).one()
            self.assertIn('Legacy quick adjustment', audit.details)
            self.assertIsNotNone(app_module.StockMovement.query.filter_by(
                item_id=item_id, movement_type='ADJUSTMENT_OUT'
            ).first())

    def test_audit_log_api_requires_admin_filters_and_exports_safely(self):
        item_id = self.create_item(stock='10.000')
        self.client.post('/inventory/adjust', data={
            'item_id': item_id,
            'counted_stock': '8',
            'reason_code': 'COUNT_CORRECTION',
            'reason': 'Admin adjustment'
        })
        with self.app.app_context():
            app_module.db.session.add(app_module.AuditLog(
                actor='admin',
                action='FORMULA_TEST',
                entity_type='system',
                entity_id='x',
                summary='=CMD()',
                details='{"note": "=1+1"}'
            ))
            app_module.db.session.commit()

        self.login_as('cashier', 'cashier')
        self.assertEqual(
            self.client.get('/api/portal/audit-log').status_code, 403
        )
        self.assertEqual(self.client.get('/audit-log').status_code, 302)

        self.login_as('admin', 'admin')
        page = self.client.get('/audit-log')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            self.client.get('/mpesa-reconciliation').status_code, 200
        )
        payload = self.client.get(
            '/api/portal/audit-log?action=STOCK_ADJUSTED'
        ).get_json()
        self.assertEqual(payload['total'], 1)
        entry = payload['entries'][0]
        self.assertEqual(entry['action'], 'STOCK_ADJUSTED')
        self.assertEqual(entry['actor'], 'admin')
        self.assertIsInstance(entry['details'], dict)

        exported = self.client.get('/export_audit_log_csv')
        self.assertEqual(exported.status_code, 200)
        body = exported.get_data(as_text=True)
        self.assertIn('Timestamp,Actor,Action', body)
        self.assertIn("'=CMD()", body)

        self.login_as('cashier', 'cashier')
        self.assertEqual(
            self.client.get('/export_audit_log_csv').status_code, 302
        )

    def test_bill_lifecycle_records_audit_events(self):
        response = self.client.post('/create_bill', data={
            'category': 'Temporary Guest Fee',
            'pax': '1',
            'customer_name': 'Audit Guest',
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            tx = app_module.Transaction.query.one()
            tx_id = tx.id
            self.assertTrue(app_module.AuditLog.query.filter_by(
                action='BILL_CREATED', entity_id=tx_id
            ).first())

        self.client.post(f'/confirm_payment/{tx_id}', data={
            'payment_method': 'Cash'
        })
        with self.app.app_context():
            tx = app_module.db.session.get(app_module.Transaction, tx_id)
            self.assertEqual(tx.status, 'Paid')
            self.assertTrue(app_module.AuditLog.query.filter_by(
                action='PAYMENT_CONFIRMED', entity_id=tx_id
            ).first())

        self.client.post('/create_bill', data={
            'category': 'Temporary Guest Fee',
            'pax': '1',
            'customer_name': 'Void Guest',
        })
        with self.app.app_context():
            tx = app_module.Transaction.query.filter_by(
                customer_name='Void Guest'
            ).one()
            void_id = tx.id
        self.client.post(f'/invoice/{void_id}/void', data={
            'reason': 'Guest cancelled'
        })
        with self.app.app_context():
            tx = app_module.db.session.get(app_module.Transaction, void_id)
            self.assertEqual(tx.status, 'Void')
            audit = app_module.AuditLog.query.filter_by(
                action='BILL_VOIDED', entity_id=void_id
            ).one()
            self.assertIn('Guest cancelled', audit.summary)

    def test_mpesa_statement_import_matches_exact_amount_and_manual_unmatch(self):
        with self.app.app_context():
            app_module.db.session.add_all([
                app_module.Transaction(
                    id='BILL-MATCH-1', date='2026-01-31 10:00',
                    customer_name='Jane Guest', category='Temporary Guest Fee',
                    pax=1, guest_pax=1, amount='1500.00', status='Paid',
                    payment_method='M-Pesa', reference='SXY1234567',
                    confirmed_by='admin'
                ),
                app_module.Transaction(
                    id='BILL-MISMATCH-1', date='2026-01-31 11:00',
                    customer_name='John Guest', category='Temporary Guest Fee',
                    pax=1, guest_pax=1, amount='500.00', status='Paid',
                    payment_method='M-Pesa', reference='ABC1234567',
                    confirmed_by='admin'
                ),
                app_module.Transaction(
                    id='BILL-MANUAL-1', date='2026-01-31 12:00',
                    customer_name='Mary Guest', category='Temporary Guest Fee',
                    pax=1, guest_pax=1, amount='400.00', status='Paid',
                    payment_method='M-Pesa', reference='XYZ1234567',
                    confirmed_by='admin'
                ),
            ])
            app_module.db.session.commit()

        statement = (
            'Receipt,Amount,Date,Payer,Account\n'
            'SXY1234567,1500.00,2026-01-31,Jane Guest,GUEST\n'
            'ABC1234567,400.00,2026-01-31,John Guest,GUEST\n'
            'UNM9999999,200.00,2026-01-31,Unknown Guest,GUEST\n'
        )
        response = self.client.post(
            '/mpesa-reconciliation/import',
            data={'file': (io.BytesIO(statement.encode()), 'statement.csv')},
            content_type='multipart/form-data'
        )
        self.assertEqual(response.status_code, 302)

        payload = self.client.get(
            '/api/portal/mpesa-reconciliation'
        ).get_json()
        statuses = {row['reference']: row['status'] for row in payload['lines']}
        self.assertEqual(statuses['SXY1234567'], 'MATCHED')
        self.assertEqual(statuses['ABC1234567'], 'AMOUNT_MISMATCH')
        self.assertEqual(statuses['UNM9999999'], 'UNMATCHED')
        self.assertEqual(payload['summary']['matched_count'], 1)
        self.assertEqual(payload['summary']['mismatch_count'], 1)
        self.assertEqual(payload['summary']['missing_bill_count'], 2)
        self.assertEqual(
            {bill['id'] for bill in payload['unmatched_bills']},
            {'BILL-MISMATCH-1', 'BILL-MANUAL-1'}
        )
        with self.app.app_context():
            self.assertTrue(app_module.AuditLog.query.filter_by(
                action='MPESA_STATEMENT_IMPORTED'
            ).first())

        mismatch_id = next(
            row['id'] for row in payload['lines']
            if row['reference'] == 'ABC1234567'
        )
        response = self.client.post(
            f'/mpesa-reconciliation/{mismatch_id}/match',
            data={'transaction_id': 'BILL-MISMATCH-1'}
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            line = app_module.db.session.get(
                app_module.MpesaStatementLine, mismatch_id
            )
            self.assertIsNone(line.matched_transaction_id)

        response = self.client.post(
            f'/mpesa-reconciliation/{mismatch_id}/match',
            data={'transaction_id': 'BILL-MANUAL-1'}
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            line = app_module.db.session.get(
                app_module.MpesaStatementLine, mismatch_id
            )
            self.assertEqual(line.matched_transaction_id, 'BILL-MANUAL-1')
            self.assertTrue(app_module.AuditLog.query.filter_by(
                action='MPESA_LINE_MATCHED'
            ).first())

        response = self.client.post(
            f'/mpesa-reconciliation/{mismatch_id}/unmatch'
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            line = app_module.db.session.get(
                app_module.MpesaStatementLine, mismatch_id
            )
            self.assertIsNone(line.matched_transaction_id)
            self.assertTrue(app_module.AuditLog.query.filter_by(
                action='MPESA_LINE_UNMATCHED'
            ).first())

    def test_mpesa_reconciliation_endpoints_require_admin(self):
        self.login_as('cashier', 'cashier')
        self.assertEqual(
            self.client.get('/api/portal/mpesa-reconciliation').status_code,
            403
        )
        self.assertEqual(
            self.client.get('/mpesa-reconciliation').status_code, 302
        )
        response = self.client.post('/mpesa-reconciliation/import', data={})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(app_module.MpesaStatementLine.query.count(), 0)


if __name__ == '__main__':
    unittest.main()
