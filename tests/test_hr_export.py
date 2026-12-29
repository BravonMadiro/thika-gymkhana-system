import io
import os
import unittest
from datetime import date, timedelta

from openpyxl import load_workbook

os.environ['DATABASE_URL'] = 'sqlite://'

import app as app_module


class AttendanceExportTests(unittest.TestCase):
    def setUp(self):
        self.app = app_module.app
        self.app.config['TESTING'] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            app_module.db.session.remove()
            app_module.db.drop_all()
            app_module.db.create_all()
            app_module.db.session.add_all([
                app_module.User(
                    username='admin',
                    name='Test Administrator',
                    password_hash=app_module.generate_password_hash(
                        'admin-pass-123'
                    ),
                    role='admin'
                ),
                app_module.Staff(
                    id='STF001',
                    name='Amina Test',
                    department='Housekeeping'
                )
            ])
            app_module.db.session.commit()
        with self.client.session_transaction() as session:
            session['user'] = 'admin'
            session['role'] = 'admin'

    def tearDown(self):
        with self.app.app_context():
            app_module.db.session.remove()
            app_module.db.drop_all()

    def previous_month(self):
        first_this_month = date.today().replace(day=1)
        end = first_this_month - timedelta(days=1)
        return end.replace(day=1), end

    def test_holiday_marks_add_automatic_note_through_api_and_day_form(self):
        day = date.today() - timedelta(days=1)
        response = self.client.post('/api/hr/attendance/mark', json={
            'date': day.isoformat(),
            'staff_id': 'STF001',
            'status': 'PRESENT',
            'hours_worked': 8,
            'is_holiday_work': True,
            'notes': ''
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['entry']['notes'], 'Public holiday')
        with self.app.app_context():
            entry = app_module.Attendance.query.filter_by(
                date=day.isoformat(), staff_id='STF001'
            ).one()
            self.assertEqual(entry.notes, 'Public holiday')

        another_day = day - timedelta(days=1)
        posted = self.client.post('/hr/attendance', data={
            'date': another_day.isoformat(),
            'end_date': another_day.isoformat(),
            'status_STF001': 'PRESENT',
            'hours_STF001': '8',
            'holiday_STF001': 'on',
            'notes_STF001': 'Manual note'
        })
        self.assertEqual(posted.status_code, 302)
        with self.app.app_context():
            entry = app_module.Attendance.query.filter_by(
                date=another_day.isoformat(), staff_id='STF001'
            ).one()
            self.assertEqual(entry.notes, 'Manual note; Public holiday')

    def test_attendance_excel_export_uses_monthly_register_format(self):
        start, end = self.previous_month()
        holiday_day = start.replace(day=15) if end.day >= 15 else end
        other_day = start
        with self.app.app_context():
            app_module.db.session.add_all([
                app_module.Attendance(
                    date=holiday_day.isoformat(),
                    staff_id='STF001',
                    status='PRESENT',
                    hours_worked=8,
                    is_holiday_work=True,
                    notes='Public holiday'
                ),
                app_module.Attendance(
                    date=other_day.isoformat(),
                    staff_id='STF001',
                    status='ABSENT',
                    hours_worked=0
                )
            ])
            app_module.db.session.commit()

        response = self.client.get('/hr/export/excel', query_string={
            'start_date': start.isoformat(),
            'end_date': end.isoformat(),
            'department': 'ALL'
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            response.content_type
        )
        self.assertIn('.xlsx', response.headers['Content-Disposition'])

        workbook = load_workbook(io.BytesIO(response.data))
        sheet = workbook.active
        self.assertEqual(
            sheet.title,
            f"{app_module.MONTH_ABBR[start.month - 1]} {start.year}"
        )
        self.assertIn(
            f"{app_module.MONTH_NAMES[start.month - 1].upper()} {start.year}",
            sheet['A1'].value
        )
        self.assertIn('(1 EMPLOYEES)', sheet['A1'].value)
        self.assertEqual(sheet['A3'].value, 'EMPLOYEE DETAILS')
        self.assertEqual(sheet['C4'].value, 1)
        self.assertEqual(sheet['A5'].value, 1)
        self.assertEqual(sheet['B5'].value, 'AMINA TEST')

        day_columns = 2 + (end - start).days + 1
        holiday_column = 3 + holiday_day.day - 1
        self.assertEqual(sheet.cell(row=5, column=holiday_column).value, 'P')
        self.assertEqual(sheet.cell(row=5, column=3).value, 'A')
        analysis_start = 2 + (end - start).days + 2
        self.assertTrue(str(sheet.cell(
            row=5, column=analysis_start
        ).value).startswith('=COUNTIF('))
        self.assertIn('"P"', sheet.cell(row=5, column=analysis_start).value)
        self.assertEqual(analysis_start, day_columns + 1)

        notes = '\n'.join(
            str(sheet.cell(row=row, column=1).value or '')
            for row in range(1, sheet.max_row + 1)
        )
        self.assertIn('public holidays all to be paid', notes)


if __name__ == '__main__':
    unittest.main()
