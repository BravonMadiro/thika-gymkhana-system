import io
import os
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from werkzeug.middleware.proxy_fix import ProxyFix

os.environ['DATABASE_URL'] = 'sqlite://'

import app as app_module


class SecurityHardeningTests(unittest.TestCase):
    def setUp(self):
        self.app = app_module.app
        self.app.config['TESTING'] = True
        self.original_upload_folder = self.app.config['UPLOAD_FOLDER']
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
        self.app.config['UPLOAD_FOLDER'] = self.original_upload_folder
        with self.app.app_context():
            app_module.db.session.remove()
            app_module.db.drop_all()

    def login_as(self, username, role):
        with self.client.session_transaction() as session:
            session['user'] = username
            session['role'] = role
            session['display_name'] = username.title()

    def add_payable_expense(self, expense_id='LPO-SEC-1'):
        with self.app.app_context():
            app_module.db.session.add(app_module.Expense(
                id=expense_id,
                doc_type='LPO',
                date_created='2026-12-29 10:00',
                caretaker_name='Secure Buyer',
                item_description='Office supplies',
                estimated_amount='100.00',
                actual_amount='0.00',
                status='Pending Purchase',
                logged_by='approver',
                receipt_status='NOT_REQUIRED'
            ))
            app_module.db.session.commit()

    def test_security_headers_and_direct_static_upload_access(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers.get('X-Content-Type-Options'), 'nosniff'
        )
        self.assertEqual(response.headers.get('X-Frame-Options'), 'DENY')
        self.assertEqual(response.headers.get('Cache-Control'), 'no-store')

        blocked = self.client.get('/static/uploads/receipt.pdf')
        self.assertEqual(blocked.status_code, 404)

    def test_cross_origin_writes_are_rejected(self):
        payload = {
            'action': 'add',
            'service_name': 'Blocked Cross Origin Service',
            'price': '100.00'
        }
        evil_origin = self.client.post(
            '/manage_services', data=payload,
            headers={'Origin': 'https://evil.example'}
        )
        self.assertEqual(evil_origin.status_code, 403)
        evil_referer = self.client.post(
            '/manage_services', data=payload,
            headers={'Referer': 'https://evil.example/form'}
        )
        self.assertEqual(evil_referer.status_code, 403)
        with self.app.app_context():
            self.assertIsNone(app_module.db.session.get(
                app_module.Service, 'Blocked Cross Origin Service'
            ))

        same_origin = self.client.post(
            '/manage_services', data=payload,
            headers={'Origin': 'http://localhost'}
        )
        self.assertEqual(same_origin.status_code, 302)
        with self.app.app_context():
            self.assertIsNotNone(app_module.db.session.get(
                app_module.Service, 'Blocked Cross Origin Service'
            ))

    def test_https_origin_matches_when_forwarded_host_and_protocol_are_trusted(self):
        original_wsgi_app = self.app.wsgi_app
        self.app.wsgi_app = ProxyFix(
            original_wsgi_app, x_host=1, x_proto=1
        )
        try:
            response = self.app.test_client().post(
                '/login',
                json={'username': 'missing-user', 'password': 'invalid'},
                base_url='http://localhost:5000',
                headers={
                    'Origin': 'https://tunnel.example',
                    'X-Forwarded-Host': 'tunnel.example',
                    'X-Forwarded-Proto': 'https'
                }
            )
        finally:
            self.app.wsgi_app = original_wsgi_app

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.get_json()['error'],
                         'Invalid username or password.')

    def test_database_migration_can_create_pre_migration_backup(self):
        with self.app.app_context(), app_module.db.engine.begin() as connection:
            connection.exec_driver_sql(
                'ALTER TABLE users DROP COLUMN is_active'
            )

        with patch.object(
            app_module,
            'backup_sqlite_database',
            wraps=app_module.backup_sqlite_database
        ) as backup:
            app_module.init_db()

        backup.assert_called_once_with('before-migration')
        with self.app.app_context():
            columns = {
                column['name']
                for column in app_module.inspect(
                    app_module.db.engine
                ).get_columns('users')
            }
        self.assertIn('is_active', columns)

    def test_login_session_revalidates_role_password_and_deleted_user(self):
        client = self.app.test_client()
        logged_in = client.post('/login', json={
            'username': 'admin',
            'password': 'admin-pass-123'
        })
        self.assertEqual(logged_in.status_code, 200)

        with self.app.app_context():
            admin = app_module.db.session.get(app_module.User, 'admin')
            admin.role = 'cashier'
            app_module.db.session.commit()
        downgraded = client.get('/admin')
        self.assertEqual(downgraded.status_code, 302)
        with client.session_transaction() as session:
            self.assertEqual(session.get('role'), 'cashier')

        with self.app.app_context():
            admin = app_module.db.session.get(app_module.User, 'admin')
            admin.password_hash = app_module.generate_password_hash(
                'changed-pass-456'
            )
            app_module.db.session.commit()
        revoked = client.get('/api/session')
        self.assertEqual(revoked.status_code, 401)

        cashier_client = self.app.test_client()
        self.assertEqual(cashier_client.post('/login', json={
            'username': 'cashier',
            'password': 'cashier-pass-123'
        }).status_code, 200)
        with self.app.app_context():
            cashier = app_module.db.session.get(app_module.User, 'cashier')
            app_module.db.session.delete(cashier)
            app_module.db.session.commit()
        self.assertEqual(cashier_client.get('/api/session').status_code, 401)

    def test_user_can_be_deactivated_reactivated_and_cannot_login_while_inactive(self):
        deactivated_login = self.app.test_client()
        self.assertEqual(deactivated_login.post('/login', json={
            'username': 'cashier',
            'password': 'cashier-pass-123'
        }).status_code, 200)

        self.assertEqual(
            self.client.post('/admin/users/cashier/deactivate').status_code,
            302
        )
        with self.app.app_context():
            cashier = app_module.db.session.get(app_module.User, 'cashier')
            self.assertFalse(cashier.is_active)

        self.assertEqual(deactivated_login.get('/api/session').status_code, 401)
        inactive_login = self.app.test_client()
        self.assertEqual(inactive_login.post('/login', json={
            'username': 'cashier',
            'password': 'cashier-pass-123'
        }).status_code, 401)

        self.assertEqual(
            self.client.post('/admin/users/cashier/reactivate').status_code,
            302
        )
        with self.app.app_context():
            cashier = app_module.db.session.get(app_module.User, 'cashier')
            self.assertTrue(cashier.is_active)

    def test_user_creation_validation_auditing_and_hash_non_disclosure(self):
        for payload in (
            {'username': 'blankpass', 'name': 'Blank Pass', 'password': '',
             'role': 'cashier'},
            {'username': 'shortpass', 'name': 'Short Pass', 'password': 'short',
             'role': 'cashier'},
            {'username': 'bad role', 'name': 'Bad Role',
             'password': 'valid-pass-123', 'role': 'owner'},
            {'username': 'validuser', 'name': 'Valid User',
             'password': 'valid-pass-123', 'role': 'owner'},
        ):
            response = self.client.post('/admin/add_user', data=payload)
            self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertIsNone(
                app_module.db.session.get(app_module.User, 'shortpass')
            )
            self.assertIsNone(
                app_module.db.session.get(app_module.User, 'validuser')
            )

        created = self.client.post('/admin/add_user', data={
            'username': 'new.cashier',
            'name': 'New Cashier',
            'password': 'strong-pass-123',
            'role': 'cashier'
        })
        self.assertEqual(created.status_code, 302)
        with self.app.app_context():
            user = app_module.db.session.get(app_module.User, 'new.cashier')
            self.assertIsNotNone(user)
            self.assertTrue(app_module.check_password_hash(
                user.password_hash, 'strong-pass-123'
            ))
            audit = app_module.AuditLog.query.filter_by(
                action='USER_CREATED', entity_id='new.cashier'
            ).one()
            self.assertEqual(audit.actor, 'admin')
            self.assertNotIn(
                'password_hash', app_module.get_users()['new.cashier']
            )

        changed = self.client.post(
            '/admin/users/new.cashier/password',
            data={'password': 'x' * 300}
        )
        self.assertEqual(changed.status_code, 302)
        with self.app.app_context():
            user = app_module.db.session.get(app_module.User, 'new.cashier')
            self.assertTrue(app_module.check_password_hash(
                user.password_hash, 'strong-pass-123'
            ))

    def test_receipt_upload_validation_private_storage_and_cleanup(self):
        self.add_payable_expense('LPO-SEC-1')
        with tempfile.TemporaryDirectory() as upload_dir:
            self.app.config['UPLOAD_FOLDER'] = upload_dir
            rejected = self.client.post('/fulfill_expense/LPO-SEC-1', data={
                'actual_amount': '100.00',
                'invoice_ref': 'BAD-RECEIPT-1',
                'receipt_file': (
                    io.BytesIO(b'<html><script>alert(1)</script></html>'),
                    'receipt.pdf'
                )
            }, content_type='multipart/form-data')
            self.assertEqual(rejected.status_code, 302)
            with self.app.app_context():
                self.assertEqual(app_module.PaymentHistory.query.count(), 0)
                self.assertEqual(
                    app_module.db.session.get(
                        app_module.Expense, 'LPO-SEC-1'
                    ).status,
                    'Pending Purchase'
                )
            self.assertEqual(os.listdir(upload_dir), [])

            recorded = self.client.post('/fulfill_expense/LPO-SEC-1', data={
                'actual_amount': '100.00',
                'invoice_ref': 'GOOD-RECEIPT-1',
                'receipt_file': (
                    io.BytesIO(b'%PDF-1.4 test receipt'),
                    'statement.pdf'
                )
            }, content_type='multipart/form-data')
            self.assertEqual(recorded.status_code, 302)
            with self.app.app_context():
                payment = app_module.PaymentHistory.query.one()
                payment_id = payment.id
                receipt_name = payment.receipt_file
                self.assertTrue(receipt_name.endswith('.pdf'))
                self.assertTrue(os.path.isfile(
                    os.path.join(upload_dir, receipt_name)
                ))
                self.assertFalse(os.path.exists(os.path.join(
                    app_module.LEGACY_UPLOAD_FOLDER, receipt_name
                )))

            receipt = self.client.get(f'/expense_payment_receipt/{payment_id}')
            self.assertEqual(receipt.status_code, 200)
            self.assertIn(
                'attachment', receipt.headers.get('Content-Disposition', '')
            )
            receipt.close()

            cleared = self.client.post(
                '/admin/clear-operational-data',
                data={'current_password': 'admin-pass-123'}
            )
            self.assertEqual(cleared.status_code, 302)
            self.assertEqual(os.listdir(upload_dir), [])
            with self.app.app_context():
                self.assertEqual(app_module.PaymentHistory.query.count(), 0)
                self.assertEqual(app_module.Expense.query.count(), 0)

    def test_receipt_route_rejects_path_traversal_records(self):
        self.add_payable_expense('LPO-SEC-2')
        with tempfile.TemporaryDirectory() as upload_dir:
            self.app.config['UPLOAD_FOLDER'] = upload_dir
            self.client.post('/fulfill_expense/LPO-SEC-2', data={
                'actual_amount': '100.00',
                'invoice_ref': 'GOOD-RECEIPT-2',
                'receipt_file': (
                    io.BytesIO(b'%PDF-1.4 test receipt'),
                    'statement.pdf'
                )
            }, content_type='multipart/form-data')
            with self.app.app_context():
                payment = app_module.PaymentHistory.query.one()
                payment_id = payment.id
                payment.receipt_file = '../club.db'
                app_module.db.session.commit()
            response = self.client.get(f'/expense_payment_receipt/{payment_id}')
            self.assertEqual(response.status_code, 404)

    def test_workbook_archive_limits_and_backup_helper(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            for index in range(251):
                archive.writestr(f'entry-{index}.txt', 'data')
        with self.assertRaises(ValueError):
            app_module.validate_xlsx_archive(buffer.getvalue())
        with self.assertRaises(ValueError):
            app_module.validate_xlsx_archive(b'not a zip file')

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'club.db'
            connection = sqlite3.connect(database)
            try:
                connection.execute('CREATE TABLE sample (value TEXT)')
                connection.execute("INSERT INTO sample VALUES ('safe')")
                connection.commit()
            finally:
                connection.close()
            with patch.object(
                app_module, 'sqlite_database_file', return_value=str(database)
            ):
                backup = app_module.backup_sqlite_database('test-backup')
            self.assertTrue(os.path.isfile(backup))
            self.assertEqual(os.path.dirname(backup), str(Path(directory) / 'backups'))
            copied = sqlite3.connect(backup)
            try:
                self.assertEqual(
                    copied.execute('SELECT value FROM sample').fetchone()[0],
                    'safe'
                )
            finally:
                copied.close()


if __name__ == '__main__':
    unittest.main()
