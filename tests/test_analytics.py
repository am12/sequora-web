"""Aggregate traffic persistence, UTC windows, and account/query pagination."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server.db import Store, utc_day_start


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'site.db'
        self.now = utc_day_start() + 3600
        with patch('server.db.time.time', return_value=self.now):
            self.store = Store(self.path)

    def tearDown(self):
        self.store._db.close()
        self.temp.cleanup()

    def test_empty_history_distinguishes_unrecorded_traffic(self):
        with patch('server.db.time.time', return_value=self.now):
            data = self.store.admin_overview(7)
        self.assertEqual(data['users_summary']['total'], 0)
        self.assertEqual(data['period']['queries'], 0)
        self.assertTrue(all(day['page_views'] is None for day in data['daily'][:-1]))
        self.assertEqual(data['daily'][-1]['page_views'], 0)

    def test_traffic_persists_and_utc_window_excludes_old_days(self):
        with patch('server.db.time.time', return_value=self.now):
            self.store.record_page_view('/')
            self.store.record_page_view('/app')
            self.store.record_page_view('/api/admin')
            self.store.record_page_view('/?private=not-stored')
        self.store._db.close()
        with patch('server.db.time.time', return_value=self.now + 8 * 86400):
            self.store = Store(self.path)
            self.store.record_page_view('/')
            week = self.store.admin_overview(7)
            month = self.store.admin_overview(30)
        self.assertEqual(week['traffic']['period_views'], 1)
        self.assertEqual(week['traffic']['total_views'], 3)
        self.assertEqual(month['traffic']['period_views'], 3)
        self.assertEqual(week['traffic']['started_at'], self.now)

    def test_totals_are_not_limited_to_displayed_accounts_and_queries(self):
        with patch('server.db.time.time', return_value=self.now):
            for i in range(55):
                user = self.store.create_user(f'person{i}@example.org')
                result = self.store.create_run({
                    'id': str(i), 'user_id': user['id'], 'created_at': self.now,
                    'status': 'done', 'model': 'test', 'seq_type': 'protein', 'seq_length': 10,
                    'sequence': 'MKKLLIIVGG', 'question': 'What is it?', 'title': f'Query {i}', 'hold_usd': 0,
                }, 5)
                self.assertEqual(result, 'ok')
            first = self.store.admin_overview(7)
            second = self.store.admin_overview(7, 50, 50)
        self.assertEqual(first['users_summary']['total'], 55)
        self.assertEqual(first['period']['queries'], 55)
        self.assertEqual(first['period']['querying_users'], 55)
        self.assertEqual(len(first['users']), 50)
        self.assertEqual(len(first['queries']), 50)
        self.assertEqual(len(second['users']), 5)
        self.assertEqual(len(second['queries']), 5)
        self.assertFalse({u['id'] for u in first['users']} & {u['id'] for u in second['users']})
        self.assertFalse({q['id'] for q in first['queries']} & {q['id'] for q in second['queries']})
        with patch('server.db.time.time', return_value=self.now + 8 * 86400):
            later = self.store.admin_overview(7)
        self.assertEqual(later['period']['queries'], 0)
        self.assertEqual(later['users_summary']['new'], 0)
        self.assertEqual(later['runs']['total'], 55)


if __name__ == '__main__':
    unittest.main()
