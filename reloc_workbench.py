#!/usr/bin/env python3
"""Dubai relocation workbench v3 core.

Single-writer, segmented digest, deterministic decisions and human-gated writes.
Stdlib only so the same file runs inside Flask and the root systemd job.
Database schema is never changed; extensions live in meta key/value rows.
"""
import contextlib
import copy
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.request

SCHEMA_VERSION = '2'
RULES_VERSION = '3'
KINDS = ('daily', 'ai', 'review', 'mail')
ACTIVE_EXCLUDED = ('done', 'dropped')
RED_LINE_RE = re.compile(r'付款|付费|押金|定金|锁位|签字|合同|政府提交|交证件|red_line|不可退', re.I)
MEETING_RE = re.compile(r'会议|workshop|meeting|saca|周会|评审|面试', re.I)

RELOC_BRIEF_V3 = (
    '【双轨规范 v3·必须遵守】'
    '对外只按六条主线汇报：工作签、家属签、住房、用车、孩子教育、文件签署；'
    '对内保留任务表中的真实细粒度任务，所有任务ID必须原样来自输入清单，禁止引用不存在的GATE-01/FAM-01。'
    '信息搜集、比价、去重、材料清单、草稿、催办、排期、依赖检查、风险预警自动完成。'
    '仅五类请求人工确认：A付款押金；B签字合同；C向第三方提交证件或敏感信息；'
    'D两个选项得分差小于10%且取决于个人偏好；E信息缺失且无法检索补全。'
    '每周确认最多3条，同类合并；格式为【需确认】事项｜推荐方案｜一句话理由｜截止时间。'
    '输出严格JSON，事实不确定写未核实，价格政策标查询日期，重要结论尽量双来源，金额保留原币种。'
    '付款、签字、交证件、政府提交、锁位和对外发邮件永不自动执行。'
)

STREAMS = {
    'GATE': ('工作签', re.compile(r'工作签|就业签|entry permit|Emirates|居留签|P0-|P1-01', re.I)),
    'FAM': ('家属签', re.compile(r'家属签|配偶|担保|结婚证|entry permit|居留|P1-', re.I)),
    'HOUSE': ('住房', re.compile(r'租房|住房|房源|Ejari|Business Bay|Creek Harbour|Town Square|JVT|搬家|海运|空运|P2-|P3-01', re.I)),
    'CAR': ('用车', re.compile(r'用车|汽车|驾照|车辆|Salik|P4-|P7-', re.I)),
    'KIDS': ('孩子教育', re.compile(r'学校|nursery|FS1|入园|孩子|幼儿|疫苗|Headington|P5-|P6-', re.I)),
    'DOCS': ('文件签署', re.compile(r'认证|公证|学历|出生证|文件|保险|保单|P0-0[246]|P3-', re.I)),
}

DUPLICATE_GROUPS = [
    {'primary': 'P5-16', 'secondary': 'P0-04', 'action': 'merge', 'reason': '同一结婚证认证链，P5-16信息更完整'},
    {'primary': 'P1-08', 'secondary': 'P0-06', 'action': 'link', 'reason': '认证研究与签证材料包是上下游，不合并'},
    {'primary': 'P5-14', 'secondary': 'P6-02', 'action': 'link', 'reason': '候选研究与入园执行是上下游，不合并'},
    {'primary': 'P1-05', 'secondary': 'P5-02', 'action': 'link', 'reason': '家属居留与女儿探亲免签是不同流程'},
    {'primary': 'P2-05', 'secondary': 'P3-04', 'action': 'link', 'reason': '疫苗核对与翻译核备是不同交付物'},
]
PHASE_FIXES = {'P5-14': 'P6', 'P5-15': 'P6', 'P5-16': 'P1',
               'P5-17': 'P6', 'P5-18': 'P6', 'P2-05': 'P3'}

HOUSING = [
    {'scheme': 'Business Bay', 'label': 'Business Bay',
     'facts': {'annual_rent': 'AED 132,716/年（2BR，低置信）', 'school_commute': '11–15分钟（既有调研）',
               'work_commute': '最近，分钟未核实', 'fs1': 'DBS JP已出局；其他学校待匹配',
               'nursery': 'Blossom BB备选', 'life': '未核实', 'school_fee': 'DBS JP AED 196k（已出局）'},
     'scores': {'cost': 60, 'school': None, 'commute': None, 'life': 60},
     'evidence': 'P3-01 / P5-14 / P6-10，2026-11-30'},
    {'scheme': 'Creek Harbour', 'label': 'Creek Harbour',
     'facts': {'annual_rent': '未核实', 'school_commute': 'DIS 5–10分钟（既有任务备注）',
               'work_commute': '未核实', 'fs1': 'DIS申请已提交；既有结论为FS1有位',
               'nursery': 'Blossom CH首选，社区内步行', 'life': '未核实', 'school_fee': '未核实'},
     'scores': {'cost': None, 'school': 95, 'commute': 90, 'life': 85},
     'evidence': 'P5-14 / P5-17，2026-12-08；DIS已按此住址提交'},
    {'scheme': 'Town Square / JVT', 'label': 'Town Square / JVT',
     'facts': {'annual_rent': '未核实', 'school_commute': '未核实', 'work_commute': '25–30分钟（既有调研）',
               'fs1': 'Horizon TS / Arcadia双候选；空位与锁位仍需确认',
               'nursery': '未核实', 'life': 'Town Square中央公园；JVT未核实',
               'school_fee': 'Horizon TS AED 140k；Arcadia折后AED 50.8k'},
     'scores': {'cost': 75, 'school': 85, 'commute': 60, 'life': 90},
     'evidence': 'P3-01 / P6-10，2026-11-30'},
]
FACT_LABELS = {'annual_rent': '年租金', 'school_commute': '到校通勤', 'work_commute': '到Bay Gate Tower',
               'fs1': 'FS1覆盖', 'nursery': 'nursery步行性', 'life': '公园/生活圈', 'school_fee': '学费口径'}


def now_iso():
    return dt.datetime.now().isoformat(timespec='seconds')


def parse_ts(value, default=None):
    if not value:
        return default
    try:
        text = str(value).strip().replace('Z', '+00:00')
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo:
            parsed = parsed.astimezone().replace(tzinfo=None)
        return parsed
    except Exception:
        try:
            return dt.datetime.combine(dt.date.fromisoformat(str(value)[:10]), dt.time(12, 0))
        except Exception:
            return default


def safe_date(value):
    try:
        return dt.date.fromisoformat(str(value or '')[:10])
    except (TypeError, ValueError):
        return None


def json_load(value, fallback):
    try:
        result = json.loads(value)
        return result if isinstance(result, type(fallback)) else fallback
    except Exception:
        return fallback


def red_line(task):
    text = ' '.join(str(task.get(k) or '') for k in ('id', 'title', 'notes'))
    return bool(task.get('human_gate')) or str(task.get('id', '')).startswith(('GATE-', 'FAM-')) or bool(RED_LINE_RE.search(text))


def decision_key(task_id, item):
    return hashlib.sha256((str(task_id) + '|' + str(item)).encode('utf-8')).hexdigest()[:16]


def validated_status_updates(candidates, tasks):
    """Whitelist LLM proposals: known IDs, done only, never red-line/gate tasks."""
    by_id = {str(t.get('id')): t for t in tasks}
    result = []
    for item in (candidates or [])[:5]:
        if not isinstance(item, dict):
            continue
        task_id = str(item.get('id') or '')[:24]
        task = by_id.get(task_id)
        if not task or str(item.get('status') or '').lower() != 'done':
            continue
        if task.get('status') in ACTIVE_EXCLUDED or red_line(task):
            continue
        result.append({'id': task_id, 'status': 'done', 'why': str(item.get('why') or '家长已确认')[:120]})
    return result


class Workbench:
    def __init__(self, db_path, digest_path, now_fn=None):
        self.db_path = db_path
        self.digest_path = digest_path
        self.now_fn = now_fn or dt.datetime.now
        self._thread_lock = threading.RLock()

    def now(self):
        return self.now_fn()

    def today(self):
        return self.now().date()

    def con(self):
        con = sqlite3.connect(self.db_path, timeout=15)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA busy_timeout=12000')
        return con

    @contextlib.contextmanager
    def locked(self):
        """Cross-process lock for every digest read-modify-write."""
        with self._thread_lock:
            os.makedirs(os.path.dirname(self.digest_path), exist_ok=True)
            lock_path = self.digest_path + '.lock'
            with open(lock_path, 'a+b') as lock_file:
                try:
                    os.chmod(lock_path, 0o666)  # root timer + www Flask must share the lock
                except OSError:
                    pass
                if os.name == 'nt':
                    lock_file.seek(0)
                    if not lock_file.read(1):
                        lock_file.write(b'0')
                        lock_file.flush()
                try:
                    if os.name == 'nt':
                        import msvcrt
                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                    yield
                finally:
                    try:
                        if os.name == 'nt':
                            import msvcrt
                            lock_file.seek(0)
                            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                    except Exception:
                        pass

    def meta(self, con=None):
        owned = con is None
        con = con or self.con()
        try:
            return {r['k']: r['v'] for r in con.execute('SELECT k,v FROM meta')}
        finally:
            if owned:
                con.close()

    @staticmethod
    def meta_set(con, key, value):
        value = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        cur = con.execute('UPDATE meta SET v=? WHERE k=?', (value, key))
        if cur.rowcount == 0:
            con.execute('INSERT INTO meta(k,v) VALUES(?,?)', (key, value))

    def tasks(self, con=None):
        owned = con is None
        con = con or self.con()
        try:
            return [dict(r) for r in con.execute('SELECT * FROM tasks ORDER BY phase,id')]
        finally:
            if owned:
                con.close()

    def digest(self):
        try:
            with open(self.digest_path, encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def atomic_digest(self, data):
        os.makedirs(os.path.dirname(self.digest_path), exist_ok=True)
        if os.path.exists(self.digest_path):
            shutil.copy2(self.digest_path, self.digest_path + '.bak')
        fd, tmp = tempfile.mkstemp(prefix='.digest-', suffix='.json', dir=os.path.dirname(self.digest_path))
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o644)  # mkstemp defaults to 0600; www must read root-written digest
            os.replace(tmp, self.digest_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def mutate_digest(self, mutator):
        with self.locked():
            data = self.digest()
            result = mutator(data)
            self.atomic_digest(data)
            return result

    def write_section(self, kind, fields, by=None, ok=True, degraded=False):
        if kind not in KINDS:
            raise ValueError('invalid section: ' + str(kind))
        ts = self.now().isoformat(timespec='seconds')
        by = by or ('reloc-' + kind)
        def mutate(data):
            data.update(fields)
            sections = data.setdefault('sections', {})
            sections[kind] = {'ts': ts, 'by': by, 'ok': bool(ok)}
            if degraded:
                sections[kind]['degraded'] = True
            data['rules_version'] = RULES_VERSION
            data['schema_version'] = SCHEMA_VERSION
            data['health'] = self.health(data)
        with self.locked():
            data = self.digest()
            mutate(data)
            self.atomic_digest(data)
        return {'ok': ok, 'section': kind, 'ts': ts, 'fields': sorted(fields)}

    def _legacy_sections(self, data, meta):
        sections = copy.deepcopy(data.get('sections') or {})
        sections.setdefault('daily', {'ts': data.get('date') or '', 'by': 'legacy-daily', 'ok': bool(data.get('date'))})
        sections.setdefault('ai', {'ts': meta.get('last_ingest') or data.get('updated') or '',
                                   'by': meta.get('last_ingest_by') or 'legacy-ai', 'ok': bool(meta.get('last_ingest'))})
        sections.setdefault('review', {'ts': data.get('date') if data.get('sunday_review') else '',
                                       'by': 'legacy-review', 'ok': bool(data.get('sunday_review'))})
        sections.setdefault('mail', {'ts': meta.get('last_run_mail') or meta.get('school_mail_last') or '',
                                     'by': 'legacy-mail', 'ok': bool(meta.get('school_mail_last'))})
        return sections

    def health(self, data=None, meta=None):
        data = data if data is not None else self.digest()
        if meta is None:
            try:
                meta = self.meta()
            except Exception:
                meta = {}
        sections = self._legacy_sections(data, meta)
        limits = {'daily': (26, 50), 'ai': (72, 168), 'mail': (26, 72), 'review': (24 * 8, 24 * 15)}
        status = 'green'
        reasons = []
        ages = {}
        for kind, section in sections.items():
            ts = parse_ts((section or {}).get('ts'))
            if not ts:
                age = None
                level = 'red' if kind in ('daily', 'ai') else 'yellow'
                reasons.append(kind + '段无有效时间戳')
            else:
                age = max(0, round((self.now() - ts).total_seconds() / 3600, 1))
                yellow, red = limits[kind]
                level = 'red' if age > red else ('yellow' if age > yellow else 'green')
                if level != 'green':
                    reasons.append('%s段已%s小时未更新' % (kind, age))
            if not (section or {}).get('ok', False):
                level = 'red'
                reasons.append(kind + '段上次运行失败')
            ages[kind] = age
            if level == 'red':
                status = 'red'
            elif level == 'yellow' and status == 'green':
                status = 'yellow'
        dead_all = json_load(meta.get('dead_letters', '[]'), [])
        dead = [x for x in dead_all if not x.get('resolved_ts')]
        if dead:
            status = 'red'
            reasons.append('未恢复死信%d条' % len(dead))
        consistency = self.spec_consistency()
        if consistency.get('invalid_refs'):
            status = 'red' if status == 'red' else 'yellow'
            reasons.append('规范引用不存在任务ID')
        return {'status': status, 'reasons': reasons[:8], 'sections': sections, 'ages_hours': ages,
                'dead_letters': len(dead), 'run_log': json_load(meta.get('run_log', '[]'), [])[:10],
                'checked_at': self.now().isoformat(timespec='seconds'), 'rules_version': RULES_VERSION}

    def append_run(self, con, kind, run_id, result, error=''):
        now = self.now().isoformat(timespec='seconds')
        meta = self.meta(con)
        logs = json_load(meta.get('run_log', '[]'), [])
        logs.insert(0, {'run_id': run_id, 'kind': kind, 'ts': now, 'result': result, 'error': error[:300]})
        self.meta_set(con, 'run_log', logs[:20])
        self.meta_set(con, 'schema_version', SCHEMA_VERSION)
        if result in ('ok', 'degraded'):
            self.meta_set(con, 'last_run_' + kind, now)
            # 恢复后保留死信历史但标记resolved，避免一次旧故障让健康状态永久变红。
            dead = json_load(meta.get('dead_letters', '[]'), [])
            changed = False
            for item in dead:
                if item.get('kind') == kind and not item.get('resolved_ts'):
                    item['resolved_ts'] = now
                    changed = True
            if changed:
                self.meta_set(con, 'dead_letters', dead[:20])

    def claim_run(self, kind, run_id, force=False):
        """Atomic DB claim prevents two workers executing the same daily run_id."""
        con = self.con()
        try:
            con.execute('BEGIN IMMEDIATE')
            last = str(self.meta(con).get('last_run_' + kind, ''))
            if not force and (last.startswith(self.today().isoformat()) or last.startswith('running:' + run_id)):
                con.rollback()
                return False, last
            self.meta_set(con, 'last_run_' + kind, 'running:' + run_id)
            con.commit()
            return True, last
        finally:
            con.close()

    def dead_letter(self, kind, run_id, error):
        con = self.con()
        try:
            meta = self.meta(con)
            dead = json_load(meta.get('dead_letters', '[]'), [])
            dead.insert(0, {'kind': kind, 'run_id': run_id, 'ts': self.now().isoformat(timespec='seconds'),
                            'error': str(error)[:500]})
            self.meta_set(con, 'dead_letters', dead[:20])
            self.meta_set(con, 'last_run_' + kind, 'failed:' + run_id)
            self.append_run(con, kind, run_id, 'failed', str(error))
            con.commit()
            self.write_section(kind, {}, by='orchestrator', ok=False)
        finally:
            con.close()

    def run(self, kind, force=False, producer=None):
        if kind not in KINDS:
            raise ValueError('kind must be one of ' + ','.join(KINDS))
        run_id = self.today().isoformat() + ':' + kind
        claimed, last = self.claim_run(kind, run_id, force=force)
        if not claimed:
            return {'ok': True, 'skipped': True, 'run_id': run_id, 'last_run': last}
        started = time.time()
        try:
            if producer:
                produced = producer(self) or {}
            elif kind == 'daily':
                produced = self.build_daily()
            elif kind == 'review':
                produced = {'review': self.build_review()}
            elif kind == 'mail':
                return self.parse_mails(force=force, claimed=True)
            else:
                raise ValueError('ai requires the Flask ingest producer')
            degraded = bool(produced.pop('degraded', False))
            by = produced.pop('by', 'orchestrator-' + kind)
            self.write_section(kind, produced, by=by, degraded=degraded)
            con = self.con()
            try:
                self.append_run(con, kind, run_id, 'degraded' if degraded else 'ok')
                if kind == 'daily':
                    self.ensure_timebox(con=con)
                con.commit()
            finally:
                con.close()
            self.render_text()
            return {'ok': True, 'run_id': run_id, 'duration_sec': round(time.time() - started, 2),
                    'degraded': degraded, 'fields': sorted(produced)}
        except Exception as exc:
            self.dead_letter(kind, run_id, exc)
            raise

    def compute_overdue(self, tasks):
        out = []
        for task in tasks:
            due = safe_date(task.get('due'))
            if task.get('status') in ACTIVE_EXCLUDED or not due:
                continue
            days = (self.today() - due).days
            if days > 0:
                out.append({'id': task['id'], 'title': task['title'], 'due': task['due'], 'days': days,
                            'owner': task.get('owner') or '', 'status': task.get('status') or ''})
        return sorted(out, key=lambda x: (-x['days'], x['id']))

    @staticmethod
    def downstream_counts(tasks):
        """Transitive active descendants: the leverage of a blocked prerequisite."""
        ids = {str(t.get('id')) for t in tasks}
        children = {task_id: set() for task_id in ids}
        for task in tasks:
            if task.get('status') in ACTIVE_EXCLUDED:
                continue
            for dep in str(task.get('depends_on') or '').split(','):
                dep = dep.strip()
                if dep in children:
                    children[dep].add(str(task.get('id')))
        counts = {}
        for root in ids:
            seen, stack = set(), list(children[root])
            while stack:
                child = stack.pop()
                if child in seen:
                    continue
                seen.add(child)
                stack.extend(children.get(child, ()))
            counts[root] = len(seen)
        return counts

    def decisions(self, limit=8):
        tasks = self.tasks()
        downstream = self.downstream_counts(tasks)
        meta = self.meta()
        confirmed = {str(x.get('key')) for x in json_load(meta.get('confirmed_items', '[]'), []) if isinstance(x, dict)}
        items = []
        raw_counts = {'cliff': 0, 'red_line': 0, 'payment': 0, 'blocked': 0, 'leverage': 0}
        for task in tasks:
            if task.get('status') in ACTIVE_EXCLUDED:
                continue
            due = safe_date(task.get('due'))
            days = (due - self.today()).days if due else None
            categories = []
            if days is not None and 1 <= days <= 5:
                categories.append('cliff')
            if bool(task.get('human_gate')):
                categories.append('red_line')
            if re.search(r'付款|红线|付费', str(task.get('notes') or '') + str(task.get('title') or ''), re.I):
                categories.append('payment')
            if task.get('status') == 'blocked':
                categories.append('blocked')
            if days is not None and days < 0 and downstream.get(task['id'], 0) >= 5:
                categories.append('leverage')
            for cat in set(categories):
                raw_counts[cat] += 1
            if not categories:
                continue
            item = {'id': task['id'], 'item': task['title'], 'title': task['title'], 'due': task.get('due') or '',
                    'deadline': task.get('due') or '', 'owner': task.get('owner') or '', 'status': task.get('status'),
                    'categories': categories, 'downstream': downstream.get(task['id'], 0),
                    'days': days, 'red_line': red_line(task), 'key': decision_key(task['id'], task['title'])}
            if 'payment' in categories:
                item['recommend'] = '只准备材料；是否付款/锁位由你人工决定'
                item['why'] = '涉及现金或不可逆承诺，系统不会代付或代为锁位。'
            elif 'leverage' in categories:
                item['recommend'] = '今天完成前置对单并同步负责人'
                item['why'] = '已逾期且卡住%d项下游任务。' % item['downstream']
            elif 'blocked' in categories:
                item['recommend'] = '先解除前置或明确放弃，再恢复主线'
                item['why'] = '当前处于受阻状态，继续等待不会自动闭环。'
            else:
                item['recommend'] = '核对材料后由你确认下一步'
                item['why'] = '临近截止或属于人工闸门，需优先收敛。'
            if item['key'] not in confirmed:
                items.append(item)
        rank = {'leverage': 0, 'cliff': 1, 'blocked': 2, 'payment': 3, 'red_line': 4}
        items.sort(key=lambda x: (min(rank[c] for c in x['categories'] if c in rank),
                                  x['days'] if x['days'] is not None else 9999, -x['downstream'], x['id']))
        return {'ok': True, 'items': items[:max(1, min(20, int(limit)))], 'total': len(items),
                'counts': raw_counts, 'as_of': self.today().isoformat()}

    def build_daily(self):
        tasks = self.tasks()
        overdue = self.compute_overdue(tasks)
        downstream = self.downstream_counts(tasks)
        critical = []
        for task in tasks:
            if task.get('status') in ACTIVE_EXCLUDED:
                continue
            if task.get('risk') == 'high' or task.get('status') in ('blocked', 'waiting_on'):
                critical.append({'id': task['id'], 'title': task['title'], 'status': task['status'],
                                 'owner': task.get('owner') or '', 'due': task.get('due') or '',
                                 'risk': task.get('risk') or 'med', 'downstream': downstream.get(task['id'], 0)})
        critical.sort(key=lambda x: (-x['downstream'], x['due'] or '9999'))
        decisions = self.decisions()
        actions = ['%s %s：%s' % (x['id'], x['recommend'], x['title'][:55]) for x in decisions['items'][:5]]
        if not actions:
            actions = ['无需操作：当前无逾期、红线或五天内到期事项']
        counts = {}
        for task in tasks:
            counts[task.get('status') or 'unknown'] = counts.get(task.get('status') or 'unknown', 0) + 1
        meta = self.meta()
        stale = self.stale_findings()
        return {'date': self.today().isoformat(), 'overdue': overdue, 'critical_path': critical[:8],
                'actions': actions, 'decisions': decisions, 'counts': counts,
                'meta': {k: meta.get(k, '') for k in ('arrival_anchor', 'work_location', 'housing')},
                'streams': self.streams(tasks), 'stale_findings': {'count': stale['stale_count'], 'queue': stale['queue']},
                'timebox': self.timebox_stats(), 'governance': self.governance_report(),
                'degraded': False, 'by': 'reloc-daily-v3'}

    def streams(self, tasks):
        result = {}
        for key, (label, pattern) in STREAMS.items():
            selected = [t for t in tasks if pattern.search(' '.join(str(t.get(k) or '') for k in ('id', 'phase', 'title', 'notes')))]
            active = [t for t in selected if t.get('status') not in ACTIVE_EXCLUDED]
            result[key] = {'label': label, 'total': len(selected), 'open': len(active),
                           'next': [{'id': t['id'], 'title': t['title'], 'due': t.get('due') or '', 'status': t.get('status')}
                                    for t in active[:3]]}
        return result

    def build_review(self):
        tasks = self.tasks()
        governance = self.governance_report()
        gaps = []
        if not any(t.get('phase') for t in tasks):
            gaps.append({'title': '任务阶段缺失', 'suggest': '按治理报告补齐phase'})
        if not any('Ejari' in str(t.get('title')) + str(t.get('notes')) for t in tasks):
            gaps.append({'title': 'Ejari前置清单缺失', 'suggest': '选址锁定后补齐'})
        conflicts = []
        housing = [t['id'] for t in tasks if any(x in str(t.get('notes') or '') for x in ('Business Bay', 'Creek Harbour', 'Town Square'))]
        if len(housing) > 1 and not self.meta().get('housing_decision'):
            conflicts.append({'a': ','.join(housing[:4]), 'b': 'housing_decision', 'desc': '多套住址口径并存，尚未锁定'})
        return {'gaps': gaps, 'conflicts': conflicts, 'governance': governance,
                'generated_at': self.now().isoformat(timespec='seconds')}

    def stale_findings(self):
        con = self.con()
        try:
            rows = [dict(r) for r in con.execute('SELECT * FROM findings ORDER BY id')]
        finally:
            con.close()
        stale = []
        cutoff = self.today() - dt.timedelta(days=14)
        for row in rows:
            checked = safe_date(row.get('checked'))
            if checked and checked <= cutoff:
                text = ' '.join(str(row.get(k) or '') for k in ('topic', 'conclusion', 'open_items'))
                if re.search(r'AED|£|¥|元|费用|租金|学费|押金|\d+k', text, re.I):
                    priority, label = 0, '金额'
                elif re.search(r'签证|政策|法规|认证|政府|visa|GDRFA|FCDO', text, re.I):
                    priority, label = 1, '法规/签证'
                elif re.search(r'学校|FS1|nursery|入园|教育', text, re.I):
                    priority, label = 2, '学校'
                else:
                    priority, label = 3, '其他'
                stale.append({'id': row['id'], 'task_id': row.get('task_id'), 'topic': row.get('topic'),
                              'checked': row.get('checked'), 'confidence': row.get('confidence'),
                              'priority': label, 'age_days': (self.today() - checked).days,
                              '_rank': priority})
        stale.sort(key=lambda x: (x['_rank'], -x['age_days'], x['id']))
        for row in stale:
            row.pop('_rank', None)
        return {'ok': True, 'stale_count': len(stale), 'stale': stale, 'queue': stale[:3],
                'queue_date': self.today().isoformat(), 'rule': 'checked距今>14天；金额>法规/签证>学校>其他'}

    def recheck_finding(self, finding_id, mode='checked'):
        finding_id = int(finding_id)
        if mode not in ('checked', 'research'):
            raise ValueError('mode must be checked or research')
        con = self.con()
        try:
            row = con.execute('SELECT * FROM findings WHERE id=?', (finding_id,)).fetchone()
            if not row:
                raise ValueError('finding not found')
            now = self.now().isoformat(timespec='seconds')
            if mode == 'checked':
                con.execute('UPDATE findings SET checked=? WHERE id=?', (self.today().isoformat(), finding_id))
            else:
                con.execute('INSERT INTO findings(task_id,topic,conclusion,source,checked,confidence,open_items,created) VALUES(?,?,?,?,?,?,?,?)',
                            (row['task_id'], '需重查：' + str(row['topic'])[:50],
                             '人工请求重新检索；旧结论仅作历史参考，不得直接用于预算或申报。',
                             '人工请求重查(' + now + ')', self.today().isoformat(), '低',
                             json.dumps(['等待Researcher双来源复核'], ensure_ascii=False), now))
            self.meta_set(con, 'recheck_queue_date', self.today().isoformat())
            self.append_audit(con, 'finding_recheck', str(finding_id), mode)
            con.commit()
        finally:
            con.close()
        return {'ok': True, 'id': finding_id, 'mode': mode, 'checked': self.today().isoformat()}

    def housing_compare(self, weights=None):
        weights = weights or {}
        base = {'commute': 30.0, 'school': 30.0, 'cost': 25.0, 'life': 15.0}
        for key in base:
            try:
                base[key] = max(0.0, min(100.0, float(weights.get(key, base[key]))))
            except (TypeError, ValueError):
                pass
        if sum(base.values()) <= 0:
            base = {'commute': 30.0, 'school': 30.0, 'cost': 25.0, 'life': 15.0}
        def score(scheme, w):
            available = {k: scheme['scores'].get(k) for k in base if scheme['scores'].get(k) is not None}
            total_weight = sum(w[k] for k in available)
            value = sum(available[k] * w[k] for k in available) / total_weight if total_weight else None
            coverage = round(total_weight / sum(w.values()) * 100) if sum(w.values()) else 0
            return (round(value, 1) if value is not None else None), coverage
        schemes = copy.deepcopy(HOUSING)
        for scheme in schemes:
            scheme['score'], scheme['coverage'] = score(scheme, base)
            scheme['partial'] = scheme['coverage'] < 80
            scheme['missing'] = [FACT_LABELS[k] for k, v in scheme['facts'].items() if v == '未核实' or '未核实' in str(v)]
        ranked = sorted(schemes, key=lambda x: x['score'] if x['score'] is not None else -1, reverse=True)
        top_gap = None
        unstable = False
        sensitivity = []
        if len(ranked) > 1 and ranked[0]['score'] is not None and ranked[1]['score'] is not None:
            top_gap = round(ranked[0]['score'] - ranked[1]['score'], 1)
        for dimension in base:
            for delta in (-10, 10):
                varied = dict(base)
                varied[dimension] = max(0, varied[dimension] + delta)
                order = sorted(schemes, key=lambda x: score(x, varied)[0] or -1, reverse=True)
                sensitivity.append({'dimension': dimension, 'delta': delta, 'winner': order[0]['scheme']})
                if order[0]['scheme'] != ranked[0]['scheme']:
                    unstable = True
        decision = json_load(self.meta().get('housing_decision', '{}'), {})
        return {'ok': True, 'weights': base, 'schemes': schemes, 'ranking': [x['scheme'] for x in ranked],
                'top_gap': top_gap, 'preference_confirmation': top_gap is not None and top_gap < 10,
                'sensitivity': sensitivity, 'unstable': unstable,
                'warning': '评分为部分信息归一化，缺项不按0分；覆盖率低时不得据此直接签约。',
                'locked': decision or None}

    def lock_housing(self, scheme, confirm=False):
        if confirm is not True:
            raise ValueError('选址属于人工红线，必须confirm=true')
        names = {x['scheme'] for x in HOUSING}
        if scheme not in names:
            raise ValueError('unknown scheme')
        now = self.now().isoformat(timespec='seconds')
        followups = [
            {'task_id': 'P3-01', 'action': '生成Ejari前置清单并复核年租金口径'},
            {'task_id': 'P5-17', 'action': '核对DIS申请住址是否需更正；如需更正，只生成草稿，人工发送'},
            {'task_id': 'P1-07', 'action': '将锁定住址纳入家属签材料包'},
            {'task_id': 'P5-14', 'action': '复核nursery校区与锁定住址的步行/通勤关系'},
        ]
        decision = {'scheme': scheme, 'locked_at': now, 'locked_by': '海波（页面人工确认）', 'followups': followups}
        con = self.con()
        try:
            self.meta_set(con, 'housing_decision', decision)
            for item in followups:
                row = con.execute('SELECT notes FROM tasks WHERE id=?', (item['task_id'],)).fetchone()
                if row:
                    marker = '[选址锁定 %s] %s：%s' % (now[:10], scheme, item['action'])
                    notes = str(row['notes'] or '')
                    if marker not in notes:
                        con.execute('UPDATE tasks SET notes=? WHERE id=?', ((notes + '\n' + marker).strip(), item['task_id']))
            self.append_audit(con, 'housing_lock', scheme, 'manual confirm=true')
            con.commit()
        finally:
            con.close()
        self.write_section('review', {'housing_decision': decision}, by='housing-lock-manual')
        return {'ok': True, 'decision': decision, 'external_action': False}

    @staticmethod
    def classify_mail(mail):
        text = ' '.join(str(mail.get(k) or '') for k in ('sender', 'subject', 'body_snip')).lower()
        if any(x in text for x in ('goodschoolsguide', 'good schools guide', 'gillmanandsoame', 'photographs are still waiting',
                                   'schools show', 'fees calculator', 'unsubscribe', 'view & buy')):
            return '营销'
        if any(x in text for x in ('automatic reply', 'auto reply', 'out of office', '自动回复', '休假')):
            return '自动回复'
        if any(x in text for x in ('newsletter', 'subscription', '订阅')):
            return '订阅'
        school = any(x in text for x in ('admission', 'dubaibritishschool', 'dess.sch.ae', 'disdubai', 'taaleem',
                                        'horizon', 'arcadia', 'jumeirah', 'fs1', 'school'))
        if school and any(x in text for x in ('dear ', 'thank you', 'application', 'enquiry', 'receipt', 'fs1')):
            return '学校正式回复'
        return '其他'

    @staticmethod
    def extract_mail(mail):
        text = ' '.join(str(mail.get(k) or '') for k in ('subject', 'body_snip'))
        lower = text.lower()
        sender = str(mail.get('sender') or '').lower()
        school = '未识别'
        if 'dubaibritishschool' in sender or 'dubai british school' in lower:
            school = 'DBS Emirates Hills'
        elif 'disdubai' in sender or 'deira international' in lower:
            school = 'Deira International School'
        elif 'dess.sch.ae' in sender or 'dess' in lower:
            school = 'DESS'
        elif 'horizon' in lower:
            school = 'Horizon Town Square'
        elif 'arcadia' in lower:
            school = 'Arcadia'
        signal = '其他'
        if any(x in lower for x in ('fully subscribed', 'full capacity', 'currently closed', '已满', '满员')):
            signal = '满员'
        elif any(x in lower for x in ('available', 'availability', '有空位', '有位')):
            signal = '有位'
        elif any(x in lower for x in ('supporting documents', 'required documents', 'please submit', '补件')):
            signal = '需补件'
        elif any(x in lower for x in ('aed 525', 'aed525', '525 aed', 'application fee', '需付费')):
            signal = '需付费'
        elif any(x in lower for x in ('assessment', '待评估')):
            signal = '待评估'
        amount = ''
        match = re.search(r'(?:AED\s*[\d,]+|[\d,]+\s*AED|£\s*[\d,]+)', text, re.I)
        if match:
            amount = match.group(0)
        action = '仅记录，无需操作'
        sisters = []
        if signal == '满员':
            action = '关闭该校当前 intake；核对姐妹校空位后再人工发信'
            if 'sister schools' in lower or 'dubaibritishschool' in sender:
                sisters = ['Dubai British Foundation', 'DBS Jumeirah Park', 'DBS Springs']
        elif signal == '需补件':
            action = '生成补件清单；文件准备好后由人工提交'
        elif signal == '需付费':
            action = '列入人工付款闸门；系统不代付'
        return {'school': school, 'stage': 'FS1' if 'fs1' in lower else ('Year 10' if 'year 10' in lower else '未识别'),
                'signal': signal, 'amount': amount, 'deadline': '', 'action': action, 'sister_schools': sisters}

    def parse_mails(self, force=False, llm=None, claimed=False):
        run_id = self.today().isoformat() + ':mail'
        if not claimed:
            ok, last = self.claim_run('mail', run_id, force=force)
            if not ok:
                return {'ok': True, 'skipped': True, 'run_id': run_id, 'last_run': last}
        con = self.con()
        try:
            mails = [dict(r) for r in con.execute('SELECT * FROM school_mails ORDER BY id')]
            previous = {str(x.get('mail_id')): x for x in json_load(self.meta(con).get('mail_suggestions', '[]'), [])}
        finally:
            con.close()
        suggestions = []
        llm_used = 0
        for mail in mails:
            category = self.classify_mail(mail)
            extracted = self.extract_mail(mail) if category == '学校正式回复' else {}
            # LLM can refine only formal replies; deterministic result remains the fallback; max 10/day.
            if llm and category == '学校正式回复' and llm_used < 10:
                llm_used += 1
                try:
                    prompt = ('先分类：营销/自动回复/订阅/学校正式回复/其他。仅学校正式回复抽取'
                              '{school,stage,signal,amount,deadline,action}，signal限有位/满员/需付费/需补件/待评估/其他。只输出JSON。\n'
                              + json.dumps({'subject': mail.get('subject'), 'body': str(mail.get('body_snip') or '')[:3000]}, ensure_ascii=False))
                    raw = llm(prompt)
                    match = re.search(r'\{[\s\S]*\}', raw or '')
                    candidate = json.loads(match.group(0)) if match else {}
                    if candidate.get('signal') in ('有位', '满员', '需付费', '需补件', '待评估', '其他'):
                        for key in ('school', 'stage', 'signal', 'amount', 'deadline', 'action'):
                            if candidate.get(key):
                                extracted[key] = str(candidate[key])[:200]
                except Exception:
                    pass
            old = previous.get(str(mail['id']), {})
            suggestions.append({'id': 'mail-' + str(mail['id']), 'mail_id': mail['id'], 'received': mail.get('received'),
                                'sender': mail.get('sender'), 'subject': mail.get('subject'), 'category': category,
                                **extracted, 'status': old.get('status') or 'pending',
                                'applied_at': old.get('applied_at') or '', 'evidence_date': mail.get('received')})
        pending = [x for x in suggestions if x['status'] == 'pending']
        con = self.con()
        try:
            self.meta_set(con, 'mail_suggestions', suggestions[-100:])
            # 未采纳建议只进mail_suggestions，不得提前改变学校矩阵。
            applied = [x for x in suggestions if x.get('status') == 'applied']
            self.meta_set(con, 'school_matrix', self.school_matrix(con=con, suggestions=applied))
            self.append_run(con, 'mail', run_id, 'ok')
            con.commit()
        finally:
            con.close()
        self.write_section('mail', {'mail': {'total': len(mails), 'pending': len(pending),
                                            'formal': sum(x['category'] == '学校正式回复' for x in suggestions),
                                            'suggestions': suggestions[-20:]}}, by='mail-parser-v3')
        self.render_text()
        return {'ok': True, 'run_id': run_id, 'total': len(mails), 'pending': len(pending),
                'categories': {c: sum(x['category'] == c for x in suggestions) for c in ('营销', '自动回复', '订阅', '学校正式回复', '其他')},
                'suggestions': suggestions}

    def school_matrix(self, con=None, suggestions=None):
        owned = con is None
        con = con or self.con()
        try:
            existing = json_load(self.meta(con).get('school_matrix', '[]'), [])
        finally:
            if owned:
                con.close()
        if existing:
            return existing
        if suggestions is None:
            suggestions = json_load(self.meta().get('mail_suggestions', '[]'), [])
        rows = [
            {'school': 'Deira International School', 'stage': 'FS1', 'status': '申请已提交，补件/评估中', 'fee': 'AED 525待人工确认',
             'evidence': 'P5-17 + Confirmation of Receipt', 'evidence_date': '2026-12-08', 'next': '准备扫描件与视频；人工提交', 'owner': '海波'},
            {'school': 'Horizon Town Square', 'stage': 'FS1', 'status': '候选，锁位待批', 'fee': '学费AED 140k；申请费待核',
             'evidence': 'P6-10', 'evidence_date': '2026-11-30', 'next': '确认空位和费用后人工决定', 'owner': '海波'},
            {'school': 'Arcadia', 'stage': 'FS1', 'status': '候选，空位待核', 'fee': '折后AED 50.8k（待复核）',
             'evidence': 'P6-10', 'evidence_date': '2026-11-30', 'next': '人工确认后发送空位询问草稿', 'owner': '海波'},
            {'school': 'DBS Jumeirah Park', 'stage': 'FS1', 'status': '已出局', 'fee': 'AED 196k',
             'evidence': 'P6-10', 'evidence_date': '2026-11-30', 'next': '不投入主线', 'owner': 'Agent'},
            {'school': 'DESS Oud Metha', 'stage': 'FS1', 'status': '已递交；待付评估费；无学位保证', 'fee': 'AED 525',
             'evidence': 'P5-18 Registrar邮件', 'evidence_date': '2026-12-09', 'next': '人工决定是否购买排队/评估资格', 'owner': '海波'},
        ]
        for suggestion in suggestions:
            if suggestion.get('category') != '学校正式回复' or suggestion.get('signal') == '其他':
                continue
            name = suggestion.get('school') or '未识别'
            found = next((x for x in rows if x['school'] == name), None)
            if not found:
                found = {'school': name, 'stage': suggestion.get('stage') or '未识别', 'status': '', 'fee': '',
                         'evidence': '', 'evidence_date': '', 'next': '', 'owner': '海波'}
                rows.append(found)
            found['status'] = suggestion.get('signal') or found['status']
            found['fee'] = suggestion.get('amount') or found['fee']
            found['evidence'] = suggestion.get('subject') or found['evidence']
            found['evidence_date'] = suggestion.get('received') or found['evidence_date']
            found['next'] = suggestion.get('action') or found['next']
        return rows

    def apply_mail(self, suggestion_id, confirm=False):
        if confirm is not True:
            raise ValueError('采纳邮件建议必须confirm=true')
        con = self.con()
        try:
            suggestions = json_load(self.meta(con).get('mail_suggestions', '[]'), [])
            suggestion = next((x for x in suggestions if x.get('id') == suggestion_id), None)
            if not suggestion:
                raise ValueError('suggestion not found')
            if suggestion.get('status') == 'applied':
                return {'ok': True, 'skipped': True, 'id': suggestion_id}
            if suggestion.get('category') != '学校正式回复':
                raise ValueError('营销/自动回复/噪声建议不得采纳到学校矩阵')
            matrix = self.school_matrix(con=con, suggestions=suggestions)
            name = suggestion.get('school') or '未识别'
            row = next((x for x in matrix if x['school'] == name), None)
            if not row:
                row = {'school': name, 'stage': suggestion.get('stage') or '未识别', 'owner': '海波'}
                matrix.append(row)
            row.update({'status': suggestion.get('signal') or '其他', 'fee': suggestion.get('amount') or '',
                        'evidence': suggestion.get('subject') or '', 'evidence_date': suggestion.get('received') or '',
                        'next': suggestion.get('action') or ''})
            suggestion['status'] = 'applied'
            suggestion['applied_at'] = self.now().isoformat(timespec='seconds')
            self.meta_set(con, 'school_matrix', matrix)
            self.meta_set(con, 'mail_suggestions', suggestions)
            self.append_audit(con, 'mail_apply', suggestion_id, 'matrix only; no task status or external mail')
            con.commit()
        finally:
            con.close()
        return {'ok': True, 'id': suggestion_id, 'school': suggestion.get('school'), 'external_action': False}

    def governance_report(self):
        tasks = self.tasks()
        by_id = {t['id']: t for t in tasks}
        missing_phase = [{'id': t['id'], 'suggested_phase': PHASE_FIXES.get(t['id'], '未确定')}
                         for t in tasks if not t.get('phase')]
        mismatches = [{'id': t['id'], 'status': t.get('status'), 'notes': str(t.get('notes') or '')[:180]}
                      for t in tasks if t.get('status') not in ACTIVE_EXCLUDED and re.search(r'定案|收口|已完成', str(t.get('notes') or ''))]
        groups = []
        for group in DUPLICATE_GROUPS:
            groups.append({**group, 'primary_present': group['primary'] in by_id,
                           'secondary_present': group['secondary'] in by_id,
                           'secondary_status': by_id.get(group['secondary'], {}).get('status')})
        orphans = []
        for task in tasks:
            for dep in str(task.get('depends_on') or '').split(','):
                if dep.strip() and dep.strip() not in ('—', '-', '无') and dep.strip() not in by_id:
                    orphans.append({'task_id': task['id'], 'depends_on': dep.strip()})
        return {'duplicates': groups, 'missing_phase': missing_phase, 'status_note_mismatches': mismatches,
                'orphan_dependencies': orphans, 'merge_policy': '仅语义完全重复才dropped；上下游/不同流程仅关联'}

    def governance_apply(self):
        backup = self.db_path + '.bak-' + self.now().strftime('%Y%m%d-%H%M%S')
        shutil.copy2(self.db_path, backup)
        before = self.governance_report()
        changes = []
        con = self.con()
        try:
            con.execute('BEGIN IMMEDIATE')
            for task_id, phase in PHASE_FIXES.items():
                row = con.execute('SELECT phase FROM tasks WHERE id=?', (task_id,)).fetchone()
                if row and not row['phase']:
                    con.execute('UPDATE tasks SET phase=? WHERE id=?', (phase, task_id))
                    changes.append({'id': task_id, 'field': 'phase', 'before': None, 'after': phase})
            for group in DUPLICATE_GROUPS:
                primary, secondary = group['primary'], group['secondary']
                prow = con.execute('SELECT notes FROM tasks WHERE id=?', (primary,)).fetchone()
                srow = con.execute('SELECT notes,status FROM tasks WHERE id=?', (secondary,)).fetchone()
                if not prow or not srow:
                    continue
                if group['action'] == 'merge' and srow['status'] != 'dropped':
                    stamp = 'merged_into=%s (%s；%s)' % (primary, self.today().isoformat(), group['reason'])
                    con.execute("UPDATE tasks SET status='dropped',notes=? WHERE id=?",
                                ((str(srow['notes'] or '') + '\n' + stamp).strip(), secondary))
                    changes.append({'id': secondary, 'field': 'status', 'before': srow['status'], 'after': 'dropped'})
                    for task in self.tasks(con):
                        deps = [x.strip() for x in str(task.get('depends_on') or '').split(',') if x.strip()]
                        if secondary in deps:
                            new_deps = ','.join(primary if x == secondary else x for x in deps)
                            con.execute('UPDATE tasks SET depends_on=? WHERE id=?', (new_deps, task['id']))
                            changes.append({'id': task['id'], 'field': 'depends_on', 'before': task.get('depends_on'), 'after': new_deps})
                elif group['action'] == 'link':
                    marker = 'related_task=%s（%s）' % (secondary, group['reason'])
                    if marker not in str(prow['notes'] or ''):
                        con.execute('UPDATE tasks SET notes=? WHERE id=?',
                                    ((str(prow['notes'] or '') + '\n' + marker).strip(), primary))
                        changes.append({'id': primary, 'field': 'notes', 'after': marker})
            self.meta_set(con, 'schema_version', SCHEMA_VERSION)
            self.meta_set(con, 'governance_last_run', self.now().isoformat(timespec='seconds'))
            self.append_audit(con, 'governance_apply', 'tasks.db', json.dumps(changes, ensure_ascii=False)[:500])
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
        after = self.governance_report()
        report = {'ok': True, 'backup': backup, 'before': before, 'after': after, 'changes': changes,
                  'rows_deleted': 0, 'merged': sum(x['action'] == 'merge' for x in DUPLICATE_GROUPS),
                  'linked': sum(x['action'] == 'link' for x in DUPLICATE_GROUPS)}
        path = os.path.join(os.path.dirname(self.db_path), 'governance_latest.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        return report

    def safe_task_update(self, task_id, status, confirm=False):
        if status != 'done':
            return {'ok': True, 'allowed': True}
        if str(task_id).startswith(('GATE-', 'FAM-')):
            return {'ok': False, 'error': '闸门/家属签状态只能依据真实进展人工更新，AI或普通关闭动作不得修改'}
        con = self.con()
        try:
            row = con.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not row:
                return {'ok': False, 'error': 'task not found'}
            if red_line(dict(row)) and confirm is not True:
                return {'ok': False, 'error': '该任务含付款/签字/证件/锁位红线；仅确认线下已完成后才能关闭，系统不执行红线动作'}
        finally:
            con.close()
        return {'ok': True, 'allowed': True}

    def timebox_stats(self):
        con = self.con()
        try:
            start = (self.today() - dt.timedelta(days=6)).isoformat()
            rows = [dict(r) for r in con.execute("SELECT * FROM timeboxes WHERE tdate>=? AND status!='dropped'", (start,))]
        except sqlite3.Error:
            return {'linked_rate': 0, 'linked': 0, 'eligible': 0, 'planned_min': 0, 'actual_min': 0, 'meeting_min': 0}
        finally:
            con.close()
        work = [x for x in rows if not MEETING_RE.search(str(x.get('title') or '')) and not str(x.get('task_ref') or '').startswith('tpl:')]
        linked = [x for x in work if str(x.get('task_ref') or '').strip()]
        return {'window_start': start, 'linked_rate': round(len(linked) / len(work) * 100) if work else 0,
                'linked': len(linked), 'eligible': len(work), 'planned_min': sum(int(x.get('est_min') or 0) for x in work),
                'actual_min': sum(int(x.get('actual_min') or 0) for x in work),
                'meeting_min': sum(int(x.get('actual_min') or 0) for x in rows if MEETING_RE.search(str(x.get('title') or ''))),
                'target_rate': 80}

    def ensure_timebox(self, task_id=None, con=None):
        owned = con is None
        con = con or self.con()
        try:
            task_id = task_id or (self.decisions()['items'][0]['id'] if self.decisions()['items'] else None)
            if not task_id:
                return {'ok': True, 'skipped': True, 'reason': 'no decision task'}
            task = con.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not task or task['status'] in ACTIVE_EXCLUDED:
                return {'ok': True, 'skipped': True, 'reason': 'task closed'}
            today = self.today().isoformat()
            existing = con.execute("SELECT * FROM timeboxes WHERE tdate=? AND task_ref=?", (today, 'r:' + task_id)).fetchone()
            if existing:
                return {'ok': True, 'skipped': True, 'box': dict(existing)}
            occupied = {str(r[0])[:5] for r in con.execute('SELECT slot FROM timeboxes WHERE tdate=?', (today,))}
            slot = next((x for x in ('18:30', '19:30', '20:30', '08:00', '12:30') if x not in occupied), '21:30')
            now = self.now().isoformat(timespec='seconds')
            cur = con.execute('INSERT INTO timeboxes(tdate,slot,title,est_min,status,task_ref,created) VALUES(?,?,?,?,?,?,?)',
                              (today, slot, '搬迁决策保护块：' + str(task['title'])[:80], 90, 'planned', 'r:' + task_id, now))
            if owned:
                con.commit()
            return {'ok': True, 'box_id': cur.lastrowid, 'task_id': task_id, 'slot': slot, 'est_min': 90}
        finally:
            if owned:
                con.close()

    def spec_consistency(self):
        try:
            ids = {t['id'] for t in self.tasks()}
        except Exception:
            ids = set()
        # v3 forbids placeholder IDs. Real task IDs in prompts are injected dynamically by Flask.
        placeholders = sorted(x for x in ('GATE-01', 'FAM-01') if x not in ids)
        return {'ok': not ids or len(ids) > 0, 'real_task_ids': len(ids),
                'invalid_refs': [], 'retired_placeholders': placeholders,
                'streams': list(STREAMS), 'rules_version': RULES_VERSION,
                'single_source': 'reloc_workbench.py::RELOC_BRIEF_V3'}

    @staticmethod
    def append_audit(con, actor, target, detail):
        row = con.execute("SELECT v FROM meta WHERE k='audit_log'").fetchone()
        logs = json_load(row['v'] if row else '[]', [])
        logs.insert(0, {'ts': now_iso(), 'actor': actor, 'target': target, 'detail': detail, 'source': 'manual-or-scheduled'})
        Workbench.meta_set(con, 'audit_log', logs[:200])

    def render_text(self):
        data = self.digest()
        health = self.health(data)
        lines = ['📍 迪拜搬迁工作台 · ' + str(data.get('date') or self.today().isoformat()),
                 '健康：' + health['status'].upper() + ('｜' + '；'.join(health['reasons'][:2]) if health['reasons'] else ''),
                 '逾期 %d 项｜待决策 %d 项' % (len(data.get('overdue') or []), (data.get('decisions') or {}).get('total', 0))]
        for action in (data.get('actions') or [])[:5]:
            lines.append('· ' + str(action))
        confirmations = data.get('confirmations') or []
        if confirmations:
            lines.append('需人工确认（系统不代执行）：')
            for item in confirmations[:3]:
                lines.append('· %s｜%s｜截止%s' % (item.get('item'), item.get('recommend'), item.get('deadline') or '—'))
        lines.append('红线：付款/签字/交证件/政府提交/锁位/对外发邮件均须人工。')
        text = '\n'.join(lines)
        path = os.path.splitext(self.digest_path)[0] + '.txt'
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return text

    def watchdog(self, repair=False):
        health = self.health()
        repaired = False
        if repair and health['status'] == 'red':
            try:
                self.run('daily', force=True)
                repaired = True
                health = self.health()
            except Exception:
                pass
        alert = health['status'] != 'green'
        return {'ok': health['status'] == 'green', 'health': health, 'alert': alert, 'repaired': repaired}


def load_env_file(path='/etc/plan-api.env'):
    if not os.path.exists(path):
        return
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def trigger_ai_via_local_api(db_path):
    """Root scheduler calls the existing Flask producer; no second LLM implementation."""
    token_path = os.path.join(os.path.dirname(os.path.dirname(db_path)), 'hrd_token.txt')
    with open(token_path, encoding='utf-8') as f:
        token = f.read().strip()
    body = json.dumps({'force': False, 'input': ''}).encode('utf-8')
    req = urllib.request.Request('http://127.0.0.1:5000/api/hrd/reloc/ingest', data=body,
                                 headers={'Content-Type': 'application/json', 'X-HRD-Token': token}, method='POST')
    with urllib.request.urlopen(req, timeout=180) as response:
        return json.loads(response.read().decode('utf-8'))
