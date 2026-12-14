#!/usr/bin/env python3
"""Flask contract smoke for all new relocation v3 endpoints."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_reloc_workbench import RelocationWorkbenchTests
import api_server as A


class RelocationApiV3Tests(unittest.TestCase):
    def setUp(self):
        self.fixture = RelocationWorkbenchTests('test_01_daily_section_mirror_review_and_timebox')
        self.fixture.setUp()
        self.old = (A.RELOC_DB, A.RELOC_DIGEST, A._HRD_TOKEN_FILE)
        A.RELOC_DB = self.fixture.db
        A.RELOC_DIGEST = self.fixture.digest
        A._HRD_TOKEN_FILE = os.path.join(self.fixture.tmp.name, 'hrd_token.txt')
        with open(A._HRD_TOKEN_FILE, 'w') as f:
            f.write('v3-test-token')
        self.client = A.app.test_client()
        self.headers = {'X-HRD-Token': 'v3-test-token'}
        self.wb = self.fixture.wb

    def tearDown(self):
        A.RELOC_DB, A.RELOC_DIGEST, A._HRD_TOKEN_FILE = self.old
        self.fixture.tearDown()

    def get(self, path):
        response = self.client.get(path, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.data)
        return response.get_json()

    def post(self, path, body):
        response = self.client.post(path, json=body, headers=self.headers)
        self.assertIn(response.status_code, (200, 400), response.data)
        return response.get_json()

    def test_all_v3_contracts_and_auth(self):
        self.assertEqual(self.client.get('/api/hrd/reloc/health').status_code, 401)
        self.fixture.task('P4-01', human_gate=1, due='2026-12-15')
        self.assertEqual(self.get('/api/hrd/reloc/health')['rules_version'], '3')
        self.assertEqual(self.get('/api/hrd/reloc/decisions')['counts']['red_line'], 1)
        self.assertTrue(self.post('/api/hrd/reloc/run', {'kind': 'daily', 'force': True})['ok'])
        self.assertEqual(len(self.get('/api/hrd/reloc/housing/compare')['schemes']), 3)
        self.assertFalse(self.post('/api/hrd/reloc/housing/lock', {'scheme': 'Business Bay'})['ok'])
        self.assertTrue(self.post('/api/hrd/reloc/housing/lock', {'scheme': 'Business Bay', 'confirm': True})['ok'])
        self.assertEqual(len(self.get('/api/hrd/reloc/schools/matrix')['schools']), 5)
        self.assertEqual(self.post('/api/hrd/reloc/mail/parse', {'force': True, 'llm': False})['total'], 0)
        self.assertEqual(self.get('/api/hrd/reloc/findings/stale')['stale_count'], 0)
        self.assertTrue(self.get('/api/hrd/reloc/governance')['ok'])
        protected = self.post('/api/hrd/reloc/timebox', {})
        self.assertTrue(protected['ok'])
        rejected = self.post('/api/hrd/reloc/task', {'id': 'P4-01', 'status': 'done'})
        self.assertFalse(rejected['ok'])
        closed = self.post('/api/hrd/reloc/task', {'id': 'P4-01', 'status': 'done', 'confirm': True})
        self.assertTrue(closed['ok'])
        self.assertTrue(self.get('/api/hrd/reloc/timebox')['ok'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
