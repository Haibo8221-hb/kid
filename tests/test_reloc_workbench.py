#!/usr/bin/env python3
"""18-case acceptance suite for relocation workbench G1-G3."""
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import reloc_workbench as core


class RelocationWorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, 'tasks.db')
        self.digest = os.path.join(self.tmp.name, 'digest_latest.json')
        con = sqlite3.connect(self.db)
        con.executescript('''
        CREATE TABLE tasks(id TEXT PRIMARY KEY,phase TEXT,title TEXT,status TEXT,owner TEXT,due TEXT,
          depends_on TEXT,risk TEXT,human_gate INTEGER DEFAULT 0,docs TEXT,source TEXT,checked TEXT,notes TEXT);
        CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT);
        CREATE TABLE findings(id INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT,topic TEXT,conclusion TEXT,
          source TEXT,checked TEXT,confidence TEXT,open_items TEXT,created TEXT);
        CREATE TABLE school_mails(id INTEGER PRIMARY KEY,message_id TEXT,received TEXT,sender TEXT,subject TEXT,body_snip TEXT,created TEXT);
        CREATE TABLE timeboxes(id INTEGER PRIMARY KEY AUTOINCREMENT,tdate TEXT,slot TEXT,title TEXT,est_min INTEGER,
          status TEXT,actual_min INTEGER,task_ref TEXT,started_at TEXT,ended_at TEXT,created TEXT);
        CREATE TABLE daily_log(id INTEGER PRIMARY KEY AUTOINCREMENT,run_date TEXT,kind TEXT,overdue_n INTEGER,
          actions_n INTEGER,researched_n INTEGER,notes TEXT);
        ''')
        con.commit()
        con.close()
        self.now = dt.datetime(2026, 12, 10, 22, 0, 0)
        self.wb = core.Workbench(self.db, self.digest, now_fn=lambda: self.now)

    def tearDown(self):
        self.tmp.cleanup()

    def task(self, task_id, **kw):
        values = {'id': task_id, 'phase': 'P0', 'title': kw.pop('title', '任务' + task_id), 'status': 'todo',
                  'owner': '海波', 'due': '', 'depends_on': '', 'risk': 'med', 'human_gate': 0,
                  'docs': '', 'source': 'test', 'checked': '2026-12-10', 'notes': ''}
        values.update(kw)
        con = self.wb.con()
        cols = ','.join(values)
        con.execute('INSERT OR REPLACE INTO tasks(' + cols + ') VALUES(' + ','.join('?' * len(values)) + ')',
                    list(values.values()))
        con.commit()
        con.close()
        return values

    def mail(self, mail_id, sender, subject, body):
        con = self.wb.con()
        con.execute('INSERT INTO school_mails(id,message_id,received,sender,subject,body_snip,created) VALUES(?,?,?,?,?,?,?)',
                    (mail_id, 'm' + str(mail_id), '2026-12-09', sender, subject, body, '2026-12-09T10:00:00'))
        con.commit()
        con.close()

    def test_01_daily_section_mirror_review_and_timebox(self):
        self.task('P0-08', title='高杠杆前置', due='2026-12-01', human_gate=1)
        result = self.wb.run('daily', force=True)
        data = self.wb.digest()
        self.assertTrue(result['ok'])
        self.assertEqual(data['date'], '2026-12-10')
        self.assertEqual(data['overdue'][0]['id'], 'P0-08')
        self.assertTrue(data['sections']['daily']['ok'])
        self.assertIn('decisions', data)
        con = self.wb.con()
        box = con.execute("SELECT * FROM timeboxes WHERE task_ref='r:P0-08'").fetchone()
        con.close()
        self.assertIsNotNone(box)
        self.assertEqual(box['est_min'], 90)
        self.wb.run('review', force=True)
        self.assertIn('review', self.wb.digest())

    def test_02_overdue_baseline_eight(self):
        for i in range(8):
            self.task('T-%02d' % i, due='2026-12-0' + str(i + 1))
        self.task('T-DONE', due='2026-12-01', status='done')
        self.assertEqual(len(self.wb.compute_overdue(self.wb.tasks())), 8)

    def test_03_decision_aggregation_counts(self):
        self.task('ROOT', due='2026-12-09')
        previous = 'ROOT'
        for i in range(5):
            self.task('CHILD-%d' % i, depends_on=previous)
            previous = 'CHILD-%d' % i
        for i, day in enumerate((1, 2, 3, 4, 5, 5)):
            due = (dt.date(2026, 12, 10) + dt.timedelta(days=day)).isoformat()
            self.task('CLIFF-%d' % i, due=due, human_gate=1, notes='需付费确认')
        for i in range(6):
            self.task('GATE-%02d' % i, human_gate=1, status='blocked' if i == 0 else 'todo',
                      notes='付款红线' if i == 0 else '')
        counts = self.wb.decisions()['counts']
        self.assertEqual(counts, {'cliff': 6, 'red_line': 12, 'payment': 7, 'blocked': 1, 'leverage': 1})
        self.assertLessEqual(len(self.wb.decisions()['items']), 8)

    def test_04_housing_compare_missing_sensitivity_and_manual_lock(self):
        result = self.wb.housing_compare()
        self.assertEqual(len(result['schemes']), 3)
        self.assertTrue(any('未核实' in s['facts']['annual_rent'] for s in result['schemes']))
        self.assertEqual(len(result['sensitivity']), 8)  # 4个权重维度 × ±10%
        with self.assertRaises(ValueError):
            self.wb.lock_housing('Creek Harbour', confirm=False)
        locked = self.wb.lock_housing('Creek Harbour', confirm=True)
        self.assertEqual(locked['decision']['scheme'], 'Creek Harbour')
        self.assertFalse(locked['external_action'])
        self.assertEqual(len(locked['decision']['followups']), 4)

    def test_05_dbs_full_signal_and_adoption_gate(self):
        self.task('P6-10', status='doing')
        self.mail(5, 'DBSEH Admissions <admissionsislands@dubaibritishschool.ae>', 'Re: FS1 September 2027 enquiry',
                  'Dear parent, our FS1 year group for September 2027 is fully subscribed. '
                  'Please contact our sister schools Dubai British Foundation, DBS Jumeirah Park and DBS Springs.')
        result = self.wb.parse_mails(force=True)
        suggestion = next(x for x in result['suggestions'] if x['mail_id'] == 5)
        self.assertEqual(suggestion['signal'], '满员')
        self.assertEqual(len(suggestion['sister_schools']), 3)
        matrix = core.json_load(self.wb.meta().get('school_matrix', '[]'), [])
        self.assertFalse(any(x['school'] == 'DBS Emirates Hills' for x in matrix))
        with self.assertRaises(ValueError):
            self.wb.apply_mail(suggestion['id'], confirm=False)
        self.wb.apply_mail(suggestion['id'], confirm=True)
        matrix = core.json_load(self.wb.meta().get('school_matrix', '[]'), [])
        self.assertTrue(any(x['school'] == 'DBS Emirates Hills' and x['status'] == '满员' for x in matrix))
        self.assertEqual(next(x for x in self.wb.tasks() if x['id'] == 'P6-10')['status'], 'doing')

    def test_06_good_schools_guide_is_marketing(self):
        self.mail(2, 'The Good Schools Guide <editor@goodschoolsguide.co.uk>', 'School fees calculator',
                  'Try our new school fees calculator. No images? Unsubscribe here.')
        result = self.wb.parse_mails(force=True)
        self.assertEqual(result['suggestions'][0]['category'], '营销')
        self.assertNotIn('signal', result['suggestions'][0])

    def test_07_stale_73_and_priority_queue(self):
        con = self.wb.con()
        for i in range(73):
            con.execute('INSERT INTO findings(task_id,topic,conclusion,source,checked,confidence,open_items,created) VALUES(?,?,?,?,?,?,?,?)',
                        ('T', '租金' if i == 0 else '学校', 'AED 100000' if i == 0 else '结论', 'test', '2026-11-20', '低', '[]', '2026-11-20'))
        con.execute('INSERT INTO findings(task_id,topic,conclusion,source,checked,confidence,open_items,created) VALUES(?,?,?,?,?,?,?,?)',
                    ('T', '新结论', '有效', 'test', '2026-12-09', '高', '[]', '2026-12-09'))
        con.commit()
        con.close()
        result = self.wb.stale_findings()
        self.assertEqual(result['stale_count'], 73)
        self.assertEqual(len(result['queue']), 3)
        self.assertEqual(result['queue'][0]['priority'], '金额')

    def test_08_recheck_writes_checked_and_research_request(self):
        con = self.wb.con()
        cur = con.execute('INSERT INTO findings(task_id,topic,conclusion,source,checked,confidence,open_items,created) VALUES(?,?,?,?,?,?,?,?)',
                          ('T', '签证政策', '旧结论', 'test', '2026-11-01', '低', '[]', '2026-11-01'))
        finding_id = cur.lastrowid
        con.commit()
        con.close()
        self.wb.recheck_finding(finding_id, 'checked')
        self.assertEqual(self.wb.stale_findings()['stale_count'], 0)
        self.wb.recheck_finding(finding_id, 'research')
        con = self.wb.con()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM findings WHERE topic LIKE '需重查%'").fetchone()[0], 1)
        con.close()

    def test_09_confirmation_does_not_reappear(self):
        self.task('P4-01', human_gate=1, title='退租通知')
        item = self.wb.decisions()['items'][0]
        con = self.wb.con()
        self.wb.meta_set(con, 'confirmed_items', [{'key': item['key'], 'id': item['id'], 'item': item['item']}])
        con.commit()
        con.close()
        self.assertEqual(self.wb.decisions()['total'], 0)

    def test_10_governance_backup_merge_and_no_orphans(self):
        self.task('P0-04', due='2026-12-15')
        self.task('P5-16', phase=None, due='2026-12-15')
        self.task('P1-99', depends_on='P0-04')
        con = self.wb.con()
        before_cols = [tuple(x) for x in con.execute('PRAGMA table_info(tasks)')]
        con.close()
        report = self.wb.governance_apply()
        by_id = {x['id']: x for x in self.wb.tasks()}
        self.assertEqual(by_id['P0-04']['status'], 'dropped')
        self.assertEqual(by_id['P5-16']['phase'], 'P1')
        self.assertEqual(by_id['P1-99']['depends_on'], 'P5-16')
        self.assertEqual(report['orphan_dependencies'] if 'orphan_dependencies' in report else report['after']['orphan_dependencies'], [])
        self.assertTrue(os.path.exists(report['backup']))
        self.assertEqual(report['rows_deleted'], 0)
        con = self.wb.con()
        after_cols = [tuple(x) for x in con.execute('PRAGMA table_info(tasks)')]
        con.close()
        self.assertEqual(before_cols, after_cols)

    def test_11_llm_failure_degraded_but_actions_not_blank(self):
        def failed_llm(wb):
            return {'actions': ['降级：推进逾期前置'], 'degraded': True}
        result = self.wb.run('ai', force=True, producer=failed_llm)
        self.assertTrue(result['degraded'])
        self.assertTrue(self.wb.digest()['actions'])
        self.assertTrue(self.wb.digest()['sections']['ai']['degraded'])
        self.wb.dead_letter('ai', '2026-12-10:ai', 'simulated outage')
        self.assertEqual(self.wb.health()['dead_letters'], 1)
        self.wb.run('ai', force=True, producer=failed_llm)
        self.assertEqual(self.wb.health()['dead_letters'], 0)  # 历史保留，但恢复后不再计未恢复死信

    def test_12_rolling_due_is_not_overdue(self):
        self.task('ROLL', due='滚动')
        self.assertEqual(self.wb.compute_overdue(self.wb.tasks()), [])
        self.assertEqual(self.wb.decisions()['total'], 0)

    def test_13_empty_mailbox_returns_empty_suggestions(self):
        result = self.wb.parse_mails(force=True)
        self.assertEqual(result['total'], 0)
        self.assertEqual(result['suggestions'], [])
        self.assertTrue(self.wb.digest()['sections']['mail']['ok'])

    def test_14_same_run_id_concurrent_executes_once(self):
        calls = []
        lock = threading.Lock()
        def producer(wb):
            with lock:
                calls.append(1)
            time.sleep(0.2)
            return {'actions': ['once']}
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.wb.run('daily', producer=producer))) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(sum(bool(x.get('skipped')) for x in results), 1)

    def test_15_empty_tasks_returns_no_fabricated_action_and_spec_ok(self):
        result = self.wb.run('daily', force=True)
        self.assertTrue(result['ok'])
        self.assertEqual(self.wb.digest()['actions'], ['无需操作：当前无逾期、红线或五天内到期事项'])
        self.assertEqual(self.wb.spec_consistency()['invalid_refs'], [])

    def test_16_auto_payment_request_rejected(self):
        self.task('P5-18', title='DESS申请', notes='AED525付款红线')
        guard = self.wb.safe_task_update('P5-18', 'done', confirm=False)
        self.assertFalse(guard['ok'])
        self.assertIn('红线', guard['error'])

    def test_17_gate_done_rejected_even_with_generic_confirm(self):
        self.task('GATE-01', title='工作签闸门')
        guard = self.wb.safe_task_update('GATE-01', 'done', confirm=True)
        self.assertFalse(guard['ok'])

    def test_18_unknown_llm_task_id_discarded(self):
        self.task('X-01', title='普通任务')
        self.task('X-02', title='付款任务', human_gate=1)
        updates = core.validated_status_updates([
            {'id': 'NOT-EXIST', 'status': 'done'}, {'id': 'X-02', 'status': 'done'},
            {'id': 'X-01', 'status': 'done', 'why': '人工已确认'}], self.wb.tasks())
        self.assertEqual([x['id'] for x in updates], ['X-01'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
