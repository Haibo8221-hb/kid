#!/usr/bin/env python3
"""Hermes watchdog installation: clone delivery safely and remain idempotent."""
import datetime as dt
import importlib.util
import json
import os
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, 'internal', 'reloc-server', 'reloc_hermes_job.py')
SPEC = importlib.util.spec_from_file_location('reloc_hermes_job', PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class HermesJobTests(unittest.TestCase):
    def test_install_is_idempotent_and_preserves_existing_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'jobs.json')
            original = {
                'id': '1859aaa47b8b', 'name': 'reloc-daily-wechat', 'prompt': '',
                'script': 'kid_reloc_relay.sh', 'no_agent': True,
                'schedule': {'kind': 'cron', 'expr': '15 12 * * 1', 'display': '15 12 * * 1'},
                'enabled': True, 'state': 'scheduled', 'deliver': 'origin',
                'origin': {'platform': 'weixin', 'chat_id': 'private-test-id'},
                'repeat': {'times': None, 'completed': 8}, 'last_status': 'ok',
            }
            with open(path, 'w', encoding='utf-8') as fh:
                json.dump({'jobs': [original]}, fh)
            now = dt.datetime(2026, 12, 10, 23, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
            first = MODULE.install(path, now)
            self.assertEqual(first['action'], 'created')
            self.assertEqual(first['platform'], 'weixin')
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
            self.assertEqual(len(data['jobs']), 2)
            self.assertEqual(data['jobs'][0], original)
            created = data['jobs'][1]
            self.assertEqual(created['schedule']['expr'], '10 6 * * *')
            self.assertEqual(created['next_run_at'], '2026-12-11T06:10:00+08:00')
            self.assertEqual(created['repeat']['completed'], 0)
            created['repeat']['completed'] = 3
            created['last_status'] = 'ok'
            with open(path, 'w', encoding='utf-8') as fh:
                json.dump(data, fh)
            second = MODULE.install(path, now + dt.timedelta(hours=1))
            self.assertEqual(second['action'], 'updated')
            self.assertEqual(second['id'], first['id'])
            with open(path, encoding='utf-8') as fh:
                final = json.load(fh)
            self.assertEqual(len(final['jobs']), 2)
            self.assertEqual(final['jobs'][1]['repeat']['completed'], 3)
            self.assertEqual(final['jobs'][1]['last_status'], 'ok')
            self.assertEqual(final['jobs'][0], original)


if __name__ == '__main__':
    unittest.main(verbosity=2)
