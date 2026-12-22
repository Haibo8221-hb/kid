#!/usr/bin/env python3
"""P0 修复自检：#1 错题增删接口、#2 child 白名单、#3 密码/Cookie、#4 登出吊销。"""
import json, os, sys, tempfile

tmp = tempfile.mkdtemp(prefix='kidverify_')
os.environ['DATA_DIR'] = tmp
os.environ['APP_PASSWORD'] = 'verify-pass-123'
os.environ['COOKIE_SECURE'] = '1'
# 下列 HTTP/HTTPS 自适应断言需要未强制值；在测试中临时置 None（真实生产未设该环境变量）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import api_server as A

app = A.app
app.config['TESTING'] = True

# R-2：服务端读缓存 ttl=15s，会跨用例污染「写后立刻读」的断言（CI 偶发失败根因之一）
try:
    A._json_cache.clear()
except Exception:
    pass
FAILS = []

def check(cond, msg):
    if cond:
        print('  PASS  ' + msg)
    else:
        print('  FAIL  ' + msg)
        FAILS.append(msg)

class Authed:
    """带会话 cookie 的客户端（Flask 3 需用 set_cookie 注入）"""
    def __init__(self, tok):
        self.cl = app.test_client()
        self.cl.set_cookie('kid_auth', tok, domain='localhost')
    def get(self, u, **kw):    return self.cl.get(u, **kw)
    def post(self, u, **kw):   return self.cl.post(u, **kw)
    def delete(self, u, **kw): return self.cl.delete(u, **kw)
    def put(self, u, **kw):    return self.cl.put(u, **kw)

c = app.test_client()

print('== #3 密码 / Cookie ==')
r = c.post('/api/auth/login', json={'password': 'wrong'})
check(r.status_code == 401, f'错误密码 401（实际 {r.status_code}）')
r = c.post('/api/auth/login', json={'password': 'verify-pass-123'})
check(r.status_code == 200, f'正确密码 200（实际 {r.status_code}）')
sc = r.headers.get('Set-Cookie', '')
print('  Set-Cookie:', sc)
# 2026-12-14: cookie 改为按请求协议自适应——HTTP 公网入口不能带 Secure，否则浏览器拒收会循环登录
check('Secure' in sc, 'HTTPS/默认测试检查下 Cookie 带 Secure')
check('HttpOnly' in sc, 'Cookie 带 HttpOnly')
check('SameSite=Lax' in sc, 'Cookie 带 SameSite=Lax')
A.COOKIE_SECURE = None
r_http = app.test_client().post('/api/auth/login', json={'password': 'verify-pass-123'}, base_url='http://112.74.40.8')
sc_http = r_http.headers.get('Set-Cookie', '')
check('Secure' not in sc_http and 'HttpOnly' in sc_http, 'HTTP 登录 Cookie 不带 Secure（避免公网 http 循环）')
r_https = app.test_client().post('/api/auth/login', json={'password': 'verify-pass-123'}, base_url='https://112.74.40.8')
sc_https = r_https.headers.get('Set-Cookie', '')
check('Secure' in sc_https, 'HTTPS 登录 Cookie 仍带 Secure')
A.COOKIE_SECURE = True
check(A.PASSWORD_CONFIGURED, 'APP_PASSWORD 已配置（非内置默认）')

print('== #4 登出吊销 ==')
tok = A._make_token()
cc = Authed(tok)
r = cc.get('/api/auth/status')
check(r.status_code == 200, f'登出前会话有效（实际 {r.status_code}）')
r = cc.post('/api/auth/logout')
check(r.status_code == 200, f'登出接口 200（实际 {r.status_code}）')
r = Authed(tok).get('/api/auth/status')
check(r.status_code == 401, f'登出后旧 token 401（实际 {r.status_code}）')
r = Authed(A._make_token()).get('/api/auth/status')
check(r.status_code == 200, f'登出后新登录 token 有效（实际 {r.status_code}）')

print('== #4b 登出→重签 毫秒截断竞态（iat 截断后必须严格晚于水位线）==')
from unittest.mock import patch
A._mark_logout(now=1000.000123)
with patch.object(A.time, 'time', return_value=1000.000456):
    check(A._verify_token(A._make_token()), '登出同毫秒窗口内重签的 token 有效')
with patch.object(A.time, 'time', return_value=1000.000123):
    check(A._verify_token(A._make_token()), 'now==epoch 时重签的 token 有效')
A._mark_logout(now=0.0)   # 还原水位线，避免污染后续用例

print('== #2 child/user 白名单（路径穿越）==')
cc = Authed(A._make_token())
for ep, payload in [('/api/planner', {'user': '../../evil', 'plan': {'a': 1}}),
                    ('/api/tasks', {'user': '../../evil', 'tasks': {}}),
                    ('/api/review', {'user': '../../evil', 'x': 1}),
                    ('/api/chat/stream', {'user': '../../evil', 'message': 'x'}),
                    ('/api/errors/diya', {'child': '../../evil', 'question': 'Q'})]:
    r = cc.post(ep, json=payload)
    writes = [p for p in os.listdir(tmp) if 'evil' in p]
    # 安全断言的核心：绝不能在 data/ 之外（或以其名）落盘。
    # 状态码不纳入断言：chat/stream 在无 LLM 配置时按设计返回 503，不代表白名单失效。
    check(not writes, f'{ep} 未写出穿越文件（返回 {r.status_code}，落盘 {writes}）')

print('== #1 错题 POST / DELETE ==')
import shutil
shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp, exist_ok=True)   # 清掉前面用例写入的样例数据
cc = Authed(A._make_token())
r = cc.post('/api/errors/diya', json={'subject': 'Maths', 'question': 'Q1', 'solution': 'S1', 'type': 'algebra', 'tags': 't1'})
print('  POST ->', r.status_code, r.get_json())
check(r.status_code == 200, 'POST /api/errors/<child> 200（原 405）')
eid = (r.get_json() or {}).get('id')
check(bool(eid), '返回记录 id')
r = cc.get('/api/errors/diya')
n = len(r.get_json().get('errors', []))
check(n == 1, f'GET 可见新记录（实际 {n}）')
r = cc.delete(f'/api/errors/diya/{eid}')
print('  DELETE ->', r.status_code, r.get_json())
check(r.status_code == 200, 'DELETE /api/errors/<child>/<id> 200（原 405）')
r = cc.get('/api/errors/diya')
check(len(r.get_json().get('errors', [])) == 0, 'DELETE 后记录数归零')
r = cc.delete('/api/errors/diya/not-exist')
check(r.status_code == 404, f'删除不存在记录 404（实际 {r.status_code}）')
r = cc.post('/api/errors/diya', json={'subject': 'Maths', 'question': ''})
check(r.status_code == 400, f'空题目 400（实际 {r.status_code}）')

print('== 存量无 id 自动补齐 ==')
p = os.path.join(tmp, 'errors_diya.json')
open(p, 'w').write(json.dumps([{'subject': 'Phy', 'question': 'legacy', 'solution': '', 'type': 'x'}]))
A._json_cache.pop(p, None)
cc = Authed(A._make_token())
recs = cc.get('/api/errors/diya').get_json().get('errors', [])
check(bool(recs and recs[0].get('id')), '存量记录已自动补 id')
if recs:
    r = cc.delete(f"/api/errors/diya/{recs[0]['id']}")
    check(r.status_code == 200, f'存量记录可删除（实际 {r.status_code}）')


print('== #11 Notes 服务端持久化 ==')
_cc = Authed(A._make_token())
r = _cc.get('/api/notes/diya')
check(r.status_code == 200, f'GET notes 200（实际 {r.status_code}）')
check(r.get_json().get('payload') == {}, 'GET notes 初始 payload 为空对象')
r = _cc.put('/api/notes/diya', json={'payload': {'Maths': [{'id': 'n1', 'content': 'x'}], 'text': 'jemma-style'}, 'updatedAt': '2026-10-15T16:00:00'})
check(r.status_code == 200 and r.get_json().get('ok'), f'PUT notes 成功（实际 {r.status_code}）')
r = _cc.get('/api/notes/diya')
d = r.get_json()
check(d.get('updatedAt') == '2026-10-15T16:00:00', 'PUT 后 updatedAt 回读一致')
check(d['payload'].get('Maths') and d['payload']['Maths'][0]['id'] == 'n1', 'PUT 后 payload 回读一致（自由形态，不规定结构）')
r = _cc.put('/api/notes/diya', json={'payload': 'not-an-object'})
check(r.status_code == 400, f'payload 非对象应 400（实际 {r.status_code}）')
r = _cc.get('/api/notes/../../evil')
check(r.status_code != 200 or 'evil' not in str(r.get_json()), 'notes 接口受 _safe_child 白名单保护')
_np = os.path.join(tmp, 'notes_diya.json')
check(os.path.exists(_np), 'notes 落盘到 data/notes_<child>.json')
# 未登录不得读写（用全新客户端，避免复用前面用例的会话 cookie）
_fresh = app.test_client()
r = _fresh.get('/api/notes/diya')
check(r.status_code == 401, f'未登录 GET notes 应 401（实际 {r.status_code}）')
r = _fresh.put('/api/notes/diya', json={'payload': {}})
check(r.status_code == 401, f'未登录 PUT notes 应 401（实际 {r.status_code}）')

print('== #12 错题分页 ==')
_cc = Authed(A._make_token())
# 造 120 条样本，覆盖 113 条的真实规模
import shutil as _sh
_sh.rmtree(tmp, ignore_errors=True); os.makedirs(tmp, exist_ok=True)
for i in range(120):
    _cc.post('/api/errors/diya', json={'question': f'Q{i}', 'subject': ['Maths','Physics'][i % 2],
                                       'priority': ['high','medium','low'][i % 3],
                                       'date': f'2026-01-{(i % 28) + 1:02d}'})
d = _cc.get('/api/errors/diya?page=1&limit=50').get_json()
check(d['total'] == 120, f'分页 total=120（实际 {d["total"]}）')
check(len(d['errors']) == 50, f'第1页 50 条（实际 {len(d["errors"])}）')
check(d['has_more'] is True, '第1页 has_more=True')
d2 = _cc.get('/api/errors/diya?page=3&limit=50').get_json()
check(len(d2['errors']) == 20, f'第3页 20 条（实际 {len(d2["errors"])}）')
check(d2['has_more'] is False, '末页 has_more=False')
# 分页切片顺序必须与不分页一致（服务端已统一排序）
allq = [e['question'] for e in _cc.get('/api/errors/diya').get_json()['errors']]
paged = []
for pg in (1, 2, 3):
    paged += [e['question'] for e in _cc.get(f'/api/errors/diya?page={pg}&limit=50').get_json()['errors']]
check(allq == paged, '分页拼接顺序与全量顺序一致（排序口径未漂移）')
# 科目筛选
d3 = _cc.get('/api/errors/diya?page=1&limit=50&subject=Maths').get_json()
check(d3['total'] == 60, f'subject=Maths 过滤后 60 条（实际 {d3["total"]}）')
check(all(e['subject'] == 'Maths' for e in d3['errors']), '筛选结果全部命中科目')
# 不传 page/limit 时保持旧行为（返回全部）
d4 = _cc.get('/api/errors/diya').get_json()
check(len(d4['errors']) == 120, f'不分页时返回全部 120 条（实际 {len(d4["errors"])}）')
# stats 增强字段
st = _cc.get('/api/errors/diya?stats=1').get_json()
check(st['total'] == 120 and 'mastered_total' in st and 'new_this_week' in st,
      'stats=1 提供 mastered_total / new_this_week（供分页前端计数）')
# 首屏传输量
import json as _json
first = len(_json.dumps(_cc.get('/api/errors/diya?page=1&limit=50').get_json(), ensure_ascii=False).encode())
full = len(_json.dumps(_cc.get('/api/errors/diya').get_json(), ensure_ascii=False).encode())
check(first < full * 0.6, f'首屏传输量显著下降：{first//1024}KB vs 全量 {full//1024}KB')

print('== 登录限流（新增-D）==')
_ip = '203.0.113.7'
for i in range(5):
    c.post('/api/auth/login', json={'password': 'definitely-wrong'}, environ_base={'REMOTE_ADDR': _ip})
r = c.post('/api/auth/login', json={'password': 'definitely-wrong'}, environ_base={'REMOTE_ADDR': _ip})
check(r.status_code == 429, f'连续失败达阈值后锁定（实际 {r.status_code}）')
r = c.post('/api/auth/login', json={'password': 'verify-pass-123'}, environ_base={'REMOTE_ADDR': _ip})
check(r.status_code == 429, f'锁定期内正确密码也被拒（实际 {r.status_code}）')
r = c.post('/api/auth/login', json={'password': 'verify-pass-123'}, environ_base={'REMOTE_ADDR': '198.51.100.9'})
check(r.status_code == 200, f'未失败来源不受影响（实际 {r.status_code}）')
A._login_rate_clear(_ip)
r = c.post('/api/auth/login', json={'password': 'verify-pass-123'}, environ_base={'REMOTE_ADDR': _ip})
check(r.status_code == 200, f'清除计数后可正常登录（实际 {r.status_code}）')


print('== Decide 决定卡持久化接口（2026-10-19：Latin 等自主选择）==')
dc = Authed(A._make_token())
r = app.test_client().get('/api/decide/jemma')
check(r.status_code == 401, f'未登录访问 decide 401（实际 {r.status_code}）')
r = dc.get('/api/decide/jemma')
d = r.get_json()
check(r.status_code == 200 and d['child'] == 'jemma' and d['payload'] == {},
      '初始 decide 快照为空')
r = dc.put('/api/decide/jemma', json={'payload': {'kid-stamp-jemma-latin': '继续学 Latin'},
                                      'updatedAt': '2026-10-18T22:10:00+00:00'})
check(r.status_code == 200 and (r.get_json() or {}).get('ok'), 'PUT decide 快照成功')
r = dc.get('/api/decide/jemma')
d = r.get_json()
check(d['payload'].get('kid-stamp-jemma-latin') == '继续学 Latin', 'GET 读回已存选择（刷新/跨设备真源）')
check(d['updatedAt'] == '2026-10-18T22:10:00+00:00', 'updatedAt 原样返回供前端比较新旧')
r = dc.put('/api/decide/jemma', json={'payload': 'not-a-dict'})
check(r.status_code == 400, f'payload 非对象 400（实际 {r.status_code}）')
check(A._safe_child('../../etc') == 'diya', '非法 child 回退白名单默认值（防路径穿越）')


print('== TWP 三周计划接口（R5：2026-10-19 数据外置）==')
tc = Authed(A._make_token())
r = app.test_client().get('/api/twp/diya')
check(r.status_code == 401, f'未登录访问 twp 401（实际 {r.status_code}）')
r = tc.get('/api/twp/diya')
d = r.get_json()
check(r.status_code == 200 and d['child'] == 'diya', 'GET twp 返回孩子标识')
check(isinstance(d.get('weeks'), list) and len(d['weeks']) >= 1,
      f'GET twp 有周数据（weeks={len(d.get("weeks") or [])}；种子或运行时）')
if d.get('weeks'):
    w1 = d['weeks'][0]
    check(all(k in w1 for k in ('label', 'start', 'end')),
          'weeks[0] 含 label/start/end 必填字段')
# PUT 全量覆盖 + 读回
_weeks = [{'id': 'tw1', 'label': 'Test Week', 'start': '2026-11-05', 'end': '2026-11-11',
           'goal': 'g', 'focus': 'f', 'actions': [{'id': 'a1', 'label': 'x', 'sub': 'y'}]}]
r = tc.put('/api/twp/diya', json={'weeks': _weeks, 'nextCycleEnd': '2026-11-11'})
check(r.status_code == 200 and (r.get_json() or {}).get('ok') and r.get_json()['version'] >= 1,
      'PUT twp 全量覆盖成功且版本号递增')
r = tc.get('/api/twp/diya')
d = r.get_json()
check(d['weeks'][0]['id'] == 'tw1' and d['nextCycleEnd'] == '2026-11-11',
      'GET 读回更新后的计划（改计划无需发版）')
r = tc.put('/api/twp/diya', json={'weeks': [{'label': '缺字段'}]})
check(r.status_code == 400, f'weeks 结构非法 400（实际 {r.status_code}）')
r = tc.put('/api/twp/diya', json={'weeks': []})
check(r.status_code == 400, f'空 weeks 400（实际 {r.status_code}）')
# 恢复种子内容（避免污染后续断言环境）
_seed = _json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                     'data-seed', 'twp_diya.json'), encoding='utf-8'))
tc.put('/api/twp/diya', json=_seed)

# R12：已有 holiday 的运行时文件补发 December focus 微任务；家长 PUT 的计划绝不覆盖
print('== TWP 假期 days 补发（R12）==')
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_seed_h = _json.load(open(os.path.join(_root, 'data-seed', 'twp_jemma_holiday.json'), encoding='utf-8'))
_runtime_j = os.path.join(A.DATA_DIR, 'twp_jemma.json')
try:
    _old = dict(_seed_h)
    _old['days'] = []
    with open(_runtime_j, 'w', encoding='utf-8') as f:
        _json.dump(_old, f, ensure_ascii=False)
    A._json_cache.pop(_runtime_j, None)
    d = tc.get('/api/twp/jemma').get_json()
    _has_focus = any('-r' in (it.get('id') or '')
                     for day in d.get('days', []) for it in (day.get('items') or []))
    check(_has_focus, '已有 holiday 的旧 days 自动补发 December focus 微任务')
    _custom = [{'id': 'custom', 'label': 'Custom Week', 'start': '2027-01-06',
                'end': '2027-01-12', 'actions': []}]
    tc.put('/api/twp/jemma', json={'weeks': _custom, 'nextCycleEnd': '2027-01-12'})
    A._json_cache.pop(_runtime_j, None)
    d = tc.get('/api/twp/jemma').get_json()
    check(d['weeks'][0]['id'] == 'custom' and not d.get('days'),
          '家长 PUT 新计划后 days 不被种子覆盖')
finally:
    with open(_runtime_j, 'w', encoding='utf-8') as f:
        _json.dump(_seed_h, f, ensure_ascii=False)
    A._json_cache.pop(_runtime_j, None)

A._json_cache.clear()
print('== R7 错因字段（cause PUT 读写回环 + stats 聚合）==')
ac = Authed(A._make_token())
r = ac.post('/api/errors/diya', json={'subject': 'Maths', 'question': 'R7 cause test', 'date': '2026-10-19'})
check(r.status_code == 200 and (r.get_json() or {}).get('ok'), 'POST 错题（R7 测试用）')
_errs = ac.get('/api/errors/diya').get_json()
_errs = _errs if isinstance(_errs, list) else (_errs.get('errors') or [])
_rid = next((e['id'] for e in _errs if e.get('question') == 'R7 cause test'), None)
check(_rid is not None, '新错题有 id（R7 前置）')
r = ac.put(f'/api/errors/diya/{_rid}', json={'cause': 'concept', 'mastered': False})
check(r.status_code == 200 and (r.get_json() or {}).get('ok'), 'PUT cause=concept 成功（R7 自测回写）')
def _err_list():
    d = ac.get('/api/errors/diya').get_json()
    return d if isinstance(d, list) else (d.get('errors') or d.get('entries') or [])
_hit = next((e for e in _err_list() if isinstance(e, dict) and e.get('id') == _rid), {})
check(_hit.get('cause') == 'concept', 'GET 读回 cause 字段')
r = ac.get('/api/errors/diya?stats=1')
d = r.get_json()
check(d.get('by_cause', {}).get('concept') == 1, f"stats by_cause 聚合正确（{d.get('by_cause')}）")
r = ac.put(f'/api/errors/diya/{_rid}', json={'cause': ''})
_hit = next((e for e in _err_list() if isinstance(e, dict) and e.get('id') == _rid), {})
check(_hit.get('cause', '') == '', 'PUT 空串清除错因（自评会了时复用）')
r = ac.delete(f'/api/errors/diya/{_rid}')
check(r.status_code == 200, '清理 R7 测试错题')

A._json_cache.clear()
print('== Dashboard twp 聚合（R2：三周计划勾选与日常任务分开统计）==')
ac = Authed(A._make_token())
r = ac.post('/api/tasks', json={'user': 'diya', 'tasks': {
    'general-maths-drill': True,
    'english-petal': {'done': False, 'name': 'PETAL'},
    'twp-diya-w1-d1': True,
    'twp-diya-w1-d2': False,
}})
check(r.status_code == 200 and (r.get_json() or {}).get('ok'), 'POST /api/tasks 写入含 twp 键的任务集')
r = ac.get('/api/dashboard/diya')
d = r.get_json()
check(d['tasks_total'] == 2 and d['tasks_done'] == 1,
      f"日常任务统计不含 twp 键（total={d['tasks_total']}, done={d['tasks_done']}）")
check(d.get('twp_total') == 2 and d.get('twp_done') == 1,
      f"twp 完成度单独聚合（done={d.get('twp_done')}/{d.get('twp_total')}）")
# 清理：恢复空任务集，避免影响其他用例
ac.post('/api/tasks', json={'user': 'diya', 'tasks': {}})


A._json_cache.clear()
print('== 目标台 API（seed / ai 端点）==')
ac2 = Authed(A._make_token())
r = ac2.get('/api/goals')
check(r.status_code == 200 and 'goals' in (r.get_json() or {}), 'GET /api/goals 返回三段结构')
r = ac2.post('/api/goals/seed', json={})
_d = r.get_json() or {}
check(r.status_code == 200 and _d.get('ok') is True and _d.get('goals', 0) >= 8,
      f"POST /api/goals/seed 注入示例目标（{_d.get('goals')} 个）")
r = ac2.post('/api/goals/seed', json={})
_d2 = r.get_json() or {}
check(_d2.get('ok') is False and _d2.get('reason') == 'already_has_goals',
      'seed 幂等保护：已有目标时拒绝覆盖')
_goals = (ac2.get('/api/goals').get_json() or {}).get('goals') or []
check(len(_goals) >= 8 and _goals[0].get('目标名称'), f"seed 后目标可读（{len(_goals)} 个）")
_g0 = _goals[0]
check(all(k in _g0 for k in ('目标ID', '目标名称', '单位', '目标总量', '截止日期', '状态', '休息日')),
      'seed 目标含页面渲染所需字段')


def _make_client(content):
    """构造只返回固定模型输出的假 httpx.Client（避免测试走真实网络）。"""
    class _R:
        status_code = 200
        def json(self):
            return {'choices': [{'message': {'content': content}}]}
    class _C:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def post(self, *a, **k):
            return _R()
    return _C


_cfg_backup = A._load_config
_httpx_backup = A.httpx.Client
_name0 = _g0.get('目标名称')
try:
    A._load_config = lambda: {'api_key': 'test-key', 'base_url': 'https://example.invalid/v1',
                               'model': 'test-model', 'temperature': 0.2}
    # ① 正常路径：模型返回 Markdown 包裹的 JSON，含 update_goal + create_goal（必填字段齐全）
    _deadline = (A.datetime.now() + A.timedelta(days=45)).strftime('%Y-%m-%d')
    A.httpx.Client = _make_client(
        'Regrouped by subject and added a daily review:\n```json\n'
        '{"reply":"Regrouped by subject and added a daily review goal.","operations":['
        '{"op":"update_goal","target":"' + _name0 + '","patch":{"领域":"fldMa","每日上限":15}},'
        '{"op":"create_goal","goal":{"目标名称":"每日复习 20 个单词","单位":"个","目标总量":600,'
        '"截止日期":"' + _deadline + '","每日上限":20,"领域":"fldEn","状态":"stDoing"}}]}'
        '\n```')
    _before = len(_goals)
    r = ac2.post('/api/goals/ai', json={'message': '把学习目标改成按学科分类，再加一个每日复习任务'})
    d = r.get_json() or {}
    check(r.status_code == 200 and d.get('ok') is True, 'AI 端点成功解析模型指令')
    check('Regrouped by subject' in str(d.get('reply') or ''), 'AI 回显模型 reply')
    _applied = d.get('applied') or []
    check(any(a.get('op') == 'update_goal' for a in _applied), 'AI 产出 update_goal 操作')
    check(any(a.get('op') == 'create_goal' for a in _applied), 'AI 产出 create_goal 操作')
    _after = (ac2.get('/api/goals').get_json() or {}).get('goals') or []
    check(len(_after) == _before + 1, f'AI 新建目标已落库（{_before} → {len(_after)}）')
    _hit = [g for g in _after if g.get('目标名称') == '每日复习 20 个单词']
    check(bool(_hit) and _hit[0].get('领域') == 'fldEn', 'AI 新建目标使用稳定选项 id（fldEn）')
    check(bool(_hit) and str(_hit[0].get('每日上限')) in ('20', '20.0'), 'AI 新建目标落库每日上限=20')
    check(bool(_hit) and _hit[0].get('状态') == 'stDoing', 'AI 新建目标状态用稳定 id（stDoing）')
    _t = [g for g in _after if g.get('目标名称') == _name0]
    check(bool(_t) and str(_t[0].get('每日上限')) in ('15', '15.0'), 'AI 修改字段已落库（每日上限=15）')
    check(bool(_t) and _t[0].get('领域') == 'fldMa', 'AI 按学科分类已落库（领域=fldMa）')
    # ② 白名单：非法字段被忽略，合法字段照常生效
    A.httpx.Client = _make_client(
        '{"reply":"x","operations":[{"op":"update_goal","target":"' + _name0 +
        '","patch":{"未知字段":"v","领域":"fldSci"}}]}')
    ac2.post('/api/goals/ai', json={'message': '改个字段'})
    _t2 = [g for g in (ac2.get('/api/goals').get_json() or {}).get('goals') or []
           if g.get('目标名称') == _name0]
    check(bool(_t2) and '未知字段' not in _t2[0], 'AI 白名单：非法字段被忽略')
    check(bool(_t2) and _t2[0].get('领域') == 'fldSci', 'AI 白名单内的字段正常生效')
    # ②b 严格策略（红队 P0-2）：create_goal 必填字段缺失 → 不创建 + reply 如实说明
    A.httpx.Client = _make_client(
        '{"reply":"Added a review goal.","operations":['
        '{"op":"create_goal","goal":{"目标名称":"缺字段目标","单位":"个","目标总量":100}}]}')
    _cnt2 = len((ac2.get('/api/goals').get_json() or {}).get('goals') or [])
    r = ac2.post('/api/goals/ai', json={'message': '加个目标'})
    d = r.get_json() or {}
    check(r.status_code == 200 and d.get('ok') is True, 'AI 缺字段请求仍正常返回')
    check('create_goal' not in [a.get('op') for a in (d.get('applied') or [])],
          'AI 缺必填字段时拒绝创建（无 create_goal 落库）')
    check('NOT created' in str(d.get('reply') or ''), 'AI 缺字段时 reply 如实说明未创建')
    check(len((ac2.get('/api/goals').get_json() or {}).get('goals') or []) == _cnt2, '缺字段时目标数不变')
    # ②d delete_goal → 归档（数据保留），不得硬删除
    A.httpx.Client = _make_client(
        '{"reply":"Archived it.","operations":['
        '{"op":"delete_goal","target":"' + _name0 + '"}]}')
    r = ac2.post('/api/goals/ai', json={'message': '删掉这个目标'})
    d = r.get_json() or {}
    check('archive_goal' in [a.get('op') for a in (d.get('applied') or [])],
          'AI 删除请求转为归档（archive_goal）')
    _after2 = (ac2.get('/api/goals').get_json() or {}).get('goals') or []
    check(any(g.get('目标名称') == _name0 for g in _after2), '归档后目标数据仍保留（未硬删除）')
    _t3 = [g for g in _after2 if g.get('目标名称') == _name0]
    check(bool(_t3) and _t3[0].get('状态') == 'stGive', '归档目标状态=stGive')
    # ③ 模型返回非 JSON → 不改数据
    A.httpx.Client = _make_client('我看了一下，建议你先休息')
    _cnt = len((ac2.get('/api/goals').get_json() or {}).get('goals') or [])
    r = ac2.post('/api/goals/ai', json={'message': '随便聊聊'})
    d3 = r.get_json() or {}
    check(d3.get('ok') is False and d3.get('error') == 'bad_llm_output', 'AI 遇到非 JSON 回复时不误改数据')
    check(len((ac2.get('/api/goals').get_json() or {}).get('goals') or []) == _cnt, '非 JSON 回复后目标数不变')
finally:
    A._load_config = _cfg_backup
    A.httpx.Client = _httpx_backup

r = ac2.post('/api/goals/ai', json={'message': '  '})
check(r.status_code == 400, 'AI 端点拒绝空消息')
check(A._parse_ai_json('```json\n{"reply":"ok","operations":[]}\n```') is not None,
      'AI 解析器容忍 ```json 代码块')
check(A._parse_ai_json('好的，已处理：{"reply":"x","operations":[]}') is not None,
      'AI 解析器从夹带文字中抽取 JSON')
check(A._parse_ai_json('完全不是 JSON') is None, 'AI 解析器对不可解析内容返回 None（不误改数据）')
r = app.test_client().post('/api/goals/ai', json={'message': 'x'})
check(r.status_code == 401, '目标台 API 复用平台鉴权（未登录 401）')


A._json_cache.clear()
print('== 目标台 child 隔离（Diya / Jemma 各自数据）==')
_ac = Authed(A._make_token())
# jemma 建一个、diya 建一个
r = _ac.post('/api/goals/goal', json={'child': 'jemma', 'goal': {'目标ID': 'jj1', '目标名称': 'ZZJMARKZZ'}})
check(r.status_code == 200, 'jemma 建目标成功')
r = _ac.post('/api/goals/goal', json={'child': 'diya', 'goal': {'目标ID': 'dd1', '目标名称': 'ZZDMARKZZ'}})
check(r.status_code == 200, 'diya 建目标成功')
_j = (_ac.get('/api/goals?child=jemma').get_json() or {})
_d = (_ac.get('/api/goals?child=diya').get_json() or {})
_jn = [g.get('目标名称') for g in (_j.get('goals') or [])]
_dn = [g.get('目标名称') for g in (_d.get('goals') or [])]
check('ZZJMARKZZ' in _jn and 'ZZDMARKZZ' not in _jn, f'jemma 只看到自己的目标（{_jn}）')
check('ZZDMARKZZ' in _dn and 'ZZJMARKZZ' not in _dn, f'diya 只看到自己的目标（{_dn}）')
# 不传 child 时默认 diya（向后兼容）
_anon = [g.get('目标名称') for g in (_ac.get('/api/goals').get_json() or {}).get('goals') or []]
check('ZZDMARKZZ' in _anon and 'ZZJMARKZZ' not in _anon, f'不传 child 等同 diya（{_anon}）')
# 非法 child 回落 diya（防越权读取）
_bad = [g.get('目标名称') for g in (_ac.get('/api/goals?child=hacker').get_json() or {}).get('goals') or []]
check('ZZDMARKZZ' in _bad and 'ZZJMARKZZ' not in _bad, '非法 child 回落 diya，不泄露 jemma 数据')
# checkin 隔离
_ac.post('/api/goals/checkin', json={'child': 'jemma', 'check': {'记录ID': 'ck-j1', '目标ID': 'jj1',
                                                          '打卡日期': '2026-10-21', '本次完成量': 5},
                                     'goal_patch': {'已完成量': 5}})
_jc = len((_ac.get('/api/goals?child=jemma').get_json() or {}).get('checks') or [])
_dc = len((_ac.get('/api/goals?child=diya').get_json() or {}).get('checks') or [])
check(_jc == 1 and _dc == 0, f'打卡按 child 隔离（jemma={_jc} diya={_dc}）')
# PUT 隔离：jemma 不能改 diya 的目标
r = _ac.put('/api/goals/goal/dd1', json={'child': 'jemma', '目标总量': 999})
check(r.status_code == 404, f'jemma 不能修改 diya 的目标（返回 {r.status_code}）')
_dd = [g for g in ((_ac.get('/api/goals?child=diya').get_json() or {}).get('goals') or [])
       if g.get('目标ID') == 'dd1']
check(_dd and _dd[0].get('目标总量') != 999, 'diya 目标未被越权修改')
# seed 隔离：给 jemma 播种不影响 diya
_before_d = len((_ac.get('/api/goals?child=diya').get_json() or {}).get('goals') or [])
_ac.post('/api/goals/seed', json={'child': 'jemma', 'keep': True})
_after_d = len((_ac.get('/api/goals?child=diya').get_json() or {}).get('goals') or [])
_j2 = len((_ac.get('/api/goals?child=jemma').get_json() or {}).get('goals') or [])
check(_after_d == _before_d, f'给 jemma 播种不影响 diya 数据（{_before_d} → {_after_d}）')
check(_j2 >= 8, f'jemma 播种成功（{_j2} 个目标）')
# AI 端点隔离
_seen = {}


def _spy_client(content):
    class _R:
        status_code = 200

        def json(self):
            _seen['prompt_goals'] = content
            return {'choices': [{'message': {'content': content}}]}

    class _C:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, *a, **k):
            # 记录真实发给模型的 messages（隔离验证要看的就是 prompt 里有哪些目标）
            body = k.get('json')
            if body is None and a:
                body = a[0]
            if isinstance(body, dict) and body.get('messages'):
                _seen['messages'] = str(body['messages'])
            elif isinstance(body, str):
                _seen['messages'] = body
            return _R()
    return _C


_cfg2 = A._load_config
_hx2 = A.httpx.Client
try:
    A._load_config = lambda: {'api_key': 'k', 'base_url': 'https://example.invalid/v1',
                               'model': 'm', 'temperature': 0.2}
    # 前面的 seed(keep=True) 会整体替换该孩子的目标，所以这里先重建两个标记目标
    _ac.post('/api/goals/goal', json={'child': 'jemma', 'goal': {'目标ID': 'jj1', '目标名称': 'ZZJMARKZZ'}})
    _ac.post('/api/goals/goal', json={'child': 'diya', 'goal': {'目标ID': 'dd1', '目标名称': 'ZZDMARKZZ'}})
    A.httpx.Client = _spy_client('{"reply":"ok","operations":[]}')
    _ac.post('/api/goals/ai', json={'child': 'jemma', 'message': 'check my goals'})
    _pj = str(_seen.get('messages', ''))
    check('ZZJMARKZZ' in _pj and 'ZZDMARKZZ' not in _pj,
          'AI 端点只看到该孩子的目标（不把对方的发给模型）')
finally:
    A._load_config = _cfg2
    A.httpx.Client = _hx2


print('== AI 代打卡上限与归档（置于隔离计数断言之后，避免污染计数）==')
_cap_goal = '每日复习 20 个单词'
try:
    A._load_config = lambda: {'api_key': 'k', 'base_url': 'https://example.invalid/v1',
                               'model': 'm', 'temperature': 0.2}
    A.httpx.Client = _make_client(
        '{"reply":"Logged 50.","operations":['
        '{"op":"create_checkin","target":"' + _cap_goal + '","check":{"本次完成量":50}}]}')
    r = ac2.post('/api/goals/ai', json={'message': '今天做了 50'})
    d = r.get_json() or {}
    _ck = [a for a in (d.get('applied') or []) if a.get('op') == 'create_checkin']
    check(bool(_ck) and str(_ck[0].get('amount')) in ('20', '20.0'), 'AI 代打卡被每日上限截断（50→20）')
    check(bool(_ck) and _ck[0].get('by_ai') is True, 'AI 代打卡带 by_ai 标记（前端可见）')
    check('capped' in str(d.get('reply') or ''), 'AI 代打卡截断时 reply 如实说明')
    _ckrows = (ac2.get('/api/goals').get_json() or {}).get('checks') or []
    check(any(c.get('备注') == 'AI helper logged' for c in _ckrows), 'AI 代打卡备注为英文可见标记')
    check(any(c.get('打卡类型') == 'ckNormal' and c.get('当时状态') == 'stSmooth' for c in _ckrows),
          'AI 代打卡选项字段用稳定 id（ckNormal/stSmooth）')
finally:
    A._load_config = _cfg2
    A.httpx.Client = _hx2


print('== Reloc ingest 降级分支（human_gate 缺列不得崩）==')
try:
    import sqlite3 as _sq, json as _js
    # 用旧 schema（无 human_gate 列）验证兼容：SELECT * + .get 都要稳
    _rdb = A.RELOC_DB
    import os as _os
    _os.makedirs(_os.path.dirname(_rdb), exist_ok=True)
    _rc = _sq.connect(_rdb)
    _rc.execute('CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY,phase TEXT,title TEXT,status TEXT,owner TEXT,due TEXT,depends_on TEXT,risk TEXT,notes TEXT)')
    _rc.execute("INSERT OR REPLACE INTO tasks(id,phase,title,status,due,risk) VALUES('GATE-01','GATE','居留签','todo','2027-01-02','high')")
    _rc.execute('CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)')
    _rc.execute('CREATE TABLE IF NOT EXISTS findings (id INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT,topic TEXT,conclusion TEXT,source TEXT,checked TEXT,confidence TEXT,open_items TEXT DEFAULT "",created TEXT)')
    _rc.commit(); _rc.close()
    with open(A._hrd_token_path(), 'w', encoding='utf-8') as _f:
        _f.write('p0reloc_token_123')
    _orig_llm = A._reloc_llm
    A._reloc_llm = lambda messages, timeout=120: _js.dumps({'actions': ['p0 action'], 'focus': [], 'countdown': []})
    try:
        _rh = {'X-HRD-Token': 'p0reloc_token_123'}
        _rr = c.post('/api/hrd/reloc/ingest', json={'force': True, 'input': 'p0测试'}, headers=_rh)
        _rd = _rr.get_json() or {}
        check(_rr.status_code == 200 and _rd.get('ok') is True,
              'ingest 降级分支（LLM 无 confirmations）正常返回（实际 %s %s）' % (_rr.status_code, str(_rd.get('error') or '')))
        check('human_gate' not in str(_rd.get('error') or ''),
              '旧库无 human_gate 列时不再抛 KeyError')
        check(bool(_rd.get('confirmations')), '降级分支仍产出闸门确认项')
    finally:
        A._reloc_llm = _orig_llm
except Exception as _e:
    check(False, 'Reloc ingest 降级分支自检异常：%s' % _e)

print('== Reloc ingest 自动闭环（已核实→改状态→销账）==')
try:
    import sqlite3 as _sq, json as _js, tempfile as _tf, os as _os
    # 隔离临时 DATA_DIR，重建模块级路径常量
    _tmp = _tf.mkdtemp(prefix='p0close_')
    _old_db, _old_dg, _old_ht = A.RELOC_DB, A.RELOC_DIGEST, A._HRD_TOKEN_FILE
    A.RELOC_DB = _os.path.join(_tmp, 'reloc', 'tasks.db')
    A.RELOC_DIGEST = _os.path.join(_tmp, 'reloc', 'digest_latest.json')
    _os.makedirs(_os.path.dirname(A.RELOC_DB), exist_ok=True)
    with open(A._hrd_token_path(), 'w', encoding='utf-8') as _f:
        _f.write('p0close_token')
    _co = _sq.connect(A.RELOC_DB)
    _co.execute('CREATE TABLE tasks (id TEXT PRIMARY KEY,phase TEXT,title TEXT,status TEXT,owner TEXT,due TEXT,depends_on TEXT,risk TEXT,human_gate INTEGER DEFAULT 0,docs TEXT,source TEXT DEFAULT "",checked TEXT DEFAULT "",notes TEXT DEFAULT "")')
    _co.execute('CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)')
    _co.execute('CREATE TABLE findings (id INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT,topic TEXT,conclusion TEXT,source TEXT,checked TEXT,confidence TEXT,open_items TEXT DEFAULT "",created TEXT)')
    _co.executemany('INSERT INTO tasks(id,phase,title,status,due,risk,human_gate) VALUES(?,?,?,?,?,?,?)', [
        ('X-01','X','普通任务','research','2026-11-30','med',0),
        ('X-02','X','红线任务','todo','2026-12-10','high',1),
        ('GATE-01','GATE','闸门','todo','2027-01-02','high',1)])
    _co.commit(); _co.close()
    _orig_llm = A._reloc_llm
    A._reloc_llm = lambda messages, timeout=120: _js.dumps({
        'actions': ['更新X-01为done：已核实'],
        'status_updates': [{'id':'X-01','status':'done','why':'家长已确认'},
                           {'id':'X-02','status':'done','why':'尝试改红线'},
                           {'id':'GATE-01','status':'done','why':'尝试改闸门'}],
        'confirmations': [{'id':'X-02','item':'需签字','recommend':'签字','why':'红线','deadline':'x'}],
        'focus': [], 'countdown': [], 'note': ''})
    try:
        _rh = {'X-HRD-Token': 'p0close_token'}
        _r = c.post('/api/hrd/reloc/ingest', json={'force':True,'input':'X-01已确认'}, headers=_rh)
        _d = _r.get_json() or {}
        check(_d.get('ok') is True, 'ingest 闭环正常返回')
        _co = _sq.connect(A.RELOC_DB)
        _st = dict(_co.execute('SELECT id,status FROM tasks').fetchall())
        _co.close()
        check(_st.get('X-01') == 'done', 'AI 判定已核实 → 普通任务自动改 done')
        check(_st.get('X-02') == 'todo', 'human_gate 红线任务不被自动改')
        check(_st.get('GATE-01') == 'todo', '闸门任务不被自动改')
        check(any(x['id']=='X-01' for x in (_d.get('auto_closed') or [])), '返回 auto_closed 含已关闭任务')
        _r2 = c.post('/api/hrd/reloc/confirm', json={'id':'X-02','item':'需签字'}, headers=_rh)
        check((_r2.get_json() or {}).get('ok') is True, '确认销账端点正常')
        _r3 = c.post('/api/hrd/reloc/ingest', json={'force':True}, headers=_rh)
        _cf = (_r3.get_json() or {}).get('confirmations') or []
        check(not any(x['id']=='X-02' for x in _cf), '销账后确认项不再生成')
    finally:
        A._reloc_llm = _orig_llm
        A.RELOC_DB, A.RELOC_DIGEST = _old_db, _old_dg
except Exception as _e:
    check(False, 'Reloc 自动闭环自检异常：%s' % _e)

print('\n== 2026-12-15 Diya 报告改版迁移（只补缺、不覆盖）==')
try:
    _seed_map = os.path.join(os.path.dirname(A.__file__), 'data-seed', 'error_causes_diya.json')
    check(os.path.exists(_seed_map), '错因种子映射文件存在')
    _seed_doc = json.load(open(_seed_map, encoding='utf-8'))
    check(len(_seed_doc.get('causes') or {}) == 113, '错因种子覆盖 113 条历史错题')
    _sample = [{'id': 'diya_math_q20_surds', 'question': 'x'}, {'id': 'diya_math_q4a_sequences'},
               {'id': 'diya_math_q13_recurring', 'cause': 'careless'}]
    A.atomic_write(os.path.join(tmp, 'errors_diya.json'), _sample, ensure_ascii=False)
    _added = A._migrate_diya_error_causes()
    _after = json.load(open(os.path.join(tmp, 'errors_diya.json'), encoding='utf-8'))
    check(_added == 2, f'迁移只补缺 cause 的 2 条（实际 {_added}）')
    check(_after[2]['cause'] == 'careless', '已有 cause 不被迁移覆盖（仍为 careless）')
    check(_after[0]['cause'] == 'careless' and _after[1]['cause'] == 'concept', '缺项按真实种子补齐')
    A.atomic_write(os.path.join(tmp, 'reports_diya.json'),
                   {'child': 'diya', 'updated': '2026-12-14', 'reports': [{'period': 'December 2026'}]},
                   ensure_ascii=False)
    check(A._migrate_diya_report_updated_at() is True, '报告 updatedAt 迁移执行')
    _rep = json.load(open(os.path.join(tmp, 'reports_diya.json'), encoding='utf-8'))
    check(bool(_rep.get('updatedAt')), '报告 updatedAt 已落盘')
except Exception as _e:
    check(False, 'Diya 改版迁移自检异常：%s' % _e)

print('\n== 2026-12-15 圣诞新年专项页 API（/api/holiday · /api/habits · /api/reviews）==')
try:
    import re as _re
    _seed_d = json.load(open(os.path.join(A.TWP_SEED_DIR, 'twp_diya_holiday_v2.json'), encoding='utf-8'))
    _seed_j = json.load(open(os.path.join(A.TWP_SEED_DIR, 'twp_jemma_holiday_v2.json'), encoding='utf-8'))
    check(len(_seed_d.get('days') or []) == 20 and sum(len(x.get('items') or []) for x in _seed_d['days']) == 43,
          'Diya v2 种子：20 天 43 项任务')
    check(len(_seed_j.get('days') or []) == 20 and sum(len(x.get('items') or []) for x in _seed_j['days']) == 38,
          'Jemma v2 种子：20 天 38 项任务')
    check(len(_seed_d.get('weeks') or []) == 3 and len(_seed_j.get('weeks') or []) == 3, '两个孩子均为 3 周结构')
    _ids = [it['id'] for d in _seed_d['days'] for it in (d.get('items') or [])]
    check(len(_ids) == len(set(_ids)) and all(_re.match(r'^[A-Za-z0-9_\-]+$', x) for x in _ids),
          'Diya 任务 id 唯一且满足写入白名单字符集')
    # 未登录访问 401
    _anon = app.test_client()
    r = _anon.get('/api/holiday/diya')
    check(r.status_code == 401, f'未登录 GET /api/holiday/diya 401（实际 {r.status_code}）')
    r = _anon.post('/api/holiday/diya/task', json={'id': 'D-D1-T1', 'done': True})
    check(r.status_code == 401, f'未登录 POST 任务 401（实际 {r.status_code}）')
    r = _anon.post('/api/habits/diya', json={'date': '2026-12-17', 'habit': 'sleep', 'done': True})
    check(r.status_code == 401, f'未登录 POST 习惯 401（实际 {r.status_code}）')
    r = _anon.post('/api/reviews/diya', json={'week': 1, 'weekStart': '2026-12-17'})
    check(r.status_code == 401, f'未登录 POST 回顾 401（实际 {r.status_code}）')
    hc = Authed(A._make_token())
    # 干净起点
    A.atomic_write(os.path.join(tmp, 'tasks_diya.json'), {}, ensure_ascii=False)
    for _fn in ('habits_diya.json', 'reviews_diya.json', 'habits_jemma.json', 'reviews_jemma.json'):
        try:
            os.remove(os.path.join(tmp, _fn))
        except OSError:
            pass
    A._json_cache.clear()
    r = hc.get('/api/holiday/diya')
    d = r.get_json() or {}
    check(r.status_code == 200 and d.get('child') == 'diya' and len(d.get('days') or []) == 20,
          'GET /api/holiday/diya 200 且返回 20 天计划')
    check(isinstance(d.get('tasksDone'), dict) and isinstance(d.get('habitRecords'), dict) and isinstance(d.get('reviews'), list),
          '聚合字段 tasksDone / habitRecords / reviews 形状正确')
    check(isinstance(d.get('habits'), list) and len(d.get('habits') or []) == 4,
          '种子 habits 键列表未被打卡记录覆盖（仍为 4 个习惯键）')
    check((d.get('holiday') or {}).get('start') == '2026-12-17' and (d.get('holiday') or {}).get('end') == '2027-01-05',
          '假期窗口 2026-12-17 → 2027-01-05')
    r = hc.get('/api/holiday/jemma')
    dj = r.get_json() or {}
    check(r.status_code == 200 and dj.get('child') == 'jemma' and len(dj.get('days') or []) == 20,
          'GET /api/holiday/jemma 200 且返回 20 天计划')
    check(bool(r.headers.get('Access-Control-Allow-Origin')), 'GET /api/holiday 带 CORS 头')
    r = hc.get('/api/holiday/evil')
    check(r.status_code == 400, f'未知 child GET 400（实际 {r.status_code}）')
    # 任务勾选：写 tasks_<child>.json 的 twp- 键（与 KidTasksBridge 同源）
    r = hc.post('/api/holiday/diya/task', json={'id': 'D-D1-T1', 'done': True})
    check(r.status_code == 200 and (r.get_json() or {}).get('ok') is True, 'POST 任务勾选 200')
    _tf = json.load(open(os.path.join(tmp, 'tasks_diya.json'), encoding='utf-8'))
    check(isinstance(_tf.get('twp-D-D1-T1'), dict) and _tf['twp-D-D1-T1'].get('done') is True,
          '任务写入 tasks_diya.json 的 twp-D-D1-T1 键（done=True）')
    A._json_cache.clear()
    r = hc.get('/api/holiday/diya')
    check((r.get_json() or {}).get('tasksDone', {}).get('D-D1-T1') is True, 'GET 聚合反映已勾选任务')
    # 再次 POST 其它键不应覆盖已有任务（/api/tasks 是全量覆盖语义：先取回再追加，模拟前端桥接）
    _cur_tasks = hc.get('/api/tasks?user=diya').get_json() or {}
    _cur_tasks['general-1'] = {'done': False, 'name': '日常'}
    hc.post('/api/tasks', json={'user': 'diya', 'tasks': _cur_tasks})
    r = hc.post('/api/holiday/diya/task', json={'id': 'D-D2-T1', 'done': True})
    _tf = json.load(open(os.path.join(tmp, 'tasks_diya.json'), encoding='utf-8'))
    check('general-1' in _tf and _tf.get('twp-D-D1-T1', {}).get('done') is True and _tf.get('twp-D-D2-T1', {}).get('done') is True,
          '任务勾选合并不覆盖日常任务与已勾选假期任务')
    r = hc.post('/api/holiday/diya/task', json={'id': 'D-D2-T1', 'done': False})
    _tf = json.load(open(os.path.join(tmp, 'tasks_diya.json'), encoding='utf-8'))
    check((r.get_json() or {}).get('done') is False and _tf['twp-D-D2-T1'].get('done') is False,
          '取消勾选写回 done=False')
    for bad_id in ('../evil', 'a b', '', 'x' * 130, 'D-D1-T1;rm'):
        r = hc.post('/api/holiday/diya/task', json={'id': bad_id, 'done': True})
        check(r.status_code == 400, f'非法任务 id {bad_id[:10]!r} 400（实际 {r.status_code}）')
    r = hc.post('/api/holiday/evil/task', json={'id': 'D-D1-T1', 'done': True})
    check(r.status_code == 400, f'未知 child 任务 400（实际 {r.status_code}）')
    # 习惯打卡
    r = hc.post('/api/habits/diya', json={'date': '2026-12-17', 'habit': 'sleep', 'done': True})
    d = r.get_json() or {}
    check(r.status_code == 200 and d.get('ok') is True and bool(d.get('time')), 'POST 习惯打卡 200 且写入 time')
    _hf = json.load(open(os.path.join(tmp, 'habits_diya.json'), encoding='utf-8'))
    check(_hf.get('child') == 'diya' and _hf['records']['2026-12-17']['sleep']['done'] is True,
          '习惯写入 habits_diya.json（按日期 + habit）')
    hc.post('/api/habits/diya', json={'date': '2026-12-17', 'habit': 'exercise', 'done': True})
    r = hc.get('/api/habits/diya')
    h = r.get_json() or {}
    check(r.status_code == 200 and h['records']['2026-12-17']['sleep']['done'] is True
          and h['records']['2026-12-17']['exercise']['done'] is True, '同日多习惯独立保存（互不覆盖）')
    r = hc.post('/api/habits/diya', json={'date': '2026-12-17', 'habit': 'sleep', 'done': False})
    _hf = json.load(open(os.path.join(tmp, 'habits_diya.json'), encoding='utf-8'))
    check(_hf['records']['2026-12-17']['sleep']['done'] is False and _hf['records']['2026-12-17']['sleep']['time'] is None
          and _hf['records']['2026-12-17']['exercise']['done'] is True,
          '取消打卡 done=False 且不动其它习惯')
    for payload, label in [
        ({'date': '2026-12-17', 'habit': 'smoke', 'done': True}, '非法 habit'),
        ({'date': '2026/12/17', 'habit': 'sleep', 'done': True}, '非法 date'),
        ({'date': '../2026-12-17', 'habit': 'sleep', 'done': True}, '路径式 date'),
        ({'habit': 'sleep', 'done': True}, '缺 date'),
    ]:
        r = hc.post('/api/habits/diya', json=payload)
        check(r.status_code == 400, f'POST 习惯 {label} 400（实际 {r.status_code}）')
    r = hc.post('/api/habits/evil', json={'date': '2026-12-17', 'habit': 'sleep', 'done': True})
    check(r.status_code == 400, f'未知 child 习惯 400（实际 {r.status_code}）')
    # 周末回顾
    r = hc.post('/api/reviews/diya', json={'week': 2, 'weekStart': '2026-12-24', 'highlight': 'English 写顺了', 'tweak': '数学提前到上午'})
    d = r.get_json() or {}
    check(r.status_code == 200 and d.get('ok') is True and (d.get('review') or {}).get('highlight') == 'English 写顺了',
          'POST 周末回顾 200')
    r = hc.post('/api/reviews/diya', json={'week': 2, 'weekStart': '2026-12-24', 'highlight': '改：写作更稳', 'tweak': ''})
    check(r.status_code == 200, '同周回顾再次提交 200')
    r = hc.get('/api/reviews/diya')
    _revs = (r.get_json() or {}).get('reviews') or []
    check(len(_revs) == 1 and _revs[0].get('highlight') == '改：写作更稳', '同 weekStart 覆盖（仅 1 条最新）')
    hc.post('/api/reviews/diya', json={'week': 1, 'weekStart': '2026-12-17', 'highlight': 'W1', 'tweak': 'T1'})
    r = hc.get('/api/reviews/diya')
    _revs = (r.get_json() or {}).get('reviews') or []
    check([x['week'] for x in _revs] == [1, 2], '多条回顾按 weekStart 升序保存')
    for payload, label in [
        ({'week': 2, 'weekStart': 'not-a-date'}, '非法 weekStart'),
        ({'week': 9, 'weekStart': '2026-12-24'}, 'week 超范围'),
        ({'week': 0, 'weekStart': '2026-12-24'}, 'week=0'),
    ]:
        r = hc.post('/api/reviews/diya', json=payload)
        check(r.status_code == 400, f'POST 回顾 {label} 400（实际 {r.status_code}）')
    # 超长内容截断 400 字
    r = hc.post('/api/reviews/diya', json={'week': 3, 'weekStart': '2026-12-31', 'highlight': '字' * 600, 'tweak': ''})
    check(r.status_code == 200 and len((r.get_json() or {}).get('review', {}).get('highlight', '')) == 400,
          '回顾内容截断至 400 字')
    # 习惯项定义可增删（/api/habits/<child>/defs）：默认由种子推导，支持自定义 key
    r = hc.get('/api/habits/diya/defs')
    _defs = (r.get_json() or {}).get('habitDefs') or []
    check(r.status_code == 200 and [x.get('key') for x in _defs] == ['sleep', 'exercise', 'screen', 'study']
          and _defs[-1].get('auto') is True, 'GET 习惯定义默认 4 项且 study auto=True')
    r = hc.get('/api/holiday/diya')
    _plan = r.get_json() or {}
    check([x.get('key') for x in (_plan.get('habitDefs') or [])] == ['sleep', 'exercise', 'screen', 'study']
          and _plan.get('habits') == ['sleep', 'exercise', 'screen', 'study'],
          'GET /api/holiday 返回 habitDefs 且与 habits 键列表一致')
    _new_defs = [
        {'key': 'sleep', 'icon': '😴', 'name': '睡眠', 'standard': '8h+ 达标'},
        {'key': 'exercise', 'icon': '🏃', 'name': '运动', 'standard': '1h 户外'},
        {'key': 'reading', 'icon': '📚', 'name': '阅读', 'standard': '20 页'},
    ]
    r = hc.post('/api/habits/diya/defs', json={'habits': _new_defs})
    _saved_defs = (r.get_json() or {}).get('habitDefs') or []
    check(r.status_code == 200 and (r.get_json() or {}).get('ok') is True
          and [x.get('key') for x in _saved_defs] == ['sleep', 'exercise', 'reading'],
          'POST /api/habits/diya/defs 200 且保存 3 项（删除 screen 并新增 reading）')
    _hf = json.load(open(os.path.join(tmp, 'habits_diya.json'), encoding='utf-8'))
    check([x.get('key') for x in (_hf.get('habitDefs') or [])] == ['sleep', 'exercise', 'reading'],
          '习惯定义持久化到 habits_diya.json 的 habitDefs')
    check((_hf.get('records', {}).get('2026-12-17', {}).get('exercise') or {}).get('done') is True
          and 'screen' not in _hf.get('records', {}).get('2026-12-17', {}),
          '更新定义保留仍存在习惯的打卡记录并清理已删习惯')
    r = hc.get('/api/holiday/diya')
    _plan = r.get_json() or {}
    check(_plan.get('habits') == ['sleep', 'exercise', 'reading']
          and (_plan.get('habitLabels') or {}).get('reading', {}).get('name') == '阅读'
          and 'screen' not in (_plan.get('habitLabels') or {}),
          'GET /api/holiday 聚合反映新的 habitDefs / habits / habitLabels')
    r = hc.post('/api/habits/diya', json={'date': '2026-12-18', 'habit': 'reading', 'done': True})
    check(r.status_code == 200 and (r.get_json() or {}).get('ok') is True, '新增习惯 reading 可打卡')
    r = hc.post('/api/habits/diya', json={'date': '2026-12-18', 'habit': 'screen', 'done': True})
    check(r.status_code == 400, '已删除习惯 screen 打卡 400')
    for _payload, _label in [
        ({'habits': []}, '空习惯列表'),
        ({'habits': [{'key': 'a', 'name': 'A'}] * 13}, '超过 12 项'),
        ({'habits': [{'key': 'a', 'name': 'A'}, {'key': 'a', 'name': 'B'}]}, '重复 key'),
        ({'habits': [{'key': '../x', 'name': 'X'}]}, '非法 key'),
        ({'habits': [{'key': 'ok', 'name': '  '}]}, '空名称'),
        ({'habits': 'notalist'}, '非列表'),
    ]:
        r = hc.post('/api/habits/diya/defs', json=_payload)
        check(r.status_code == 400, f'POST 习惯定义 {_label} 400（实际 {r.status_code}）')
    r = hc.post('/api/habits/evil/defs', json={'habits': _new_defs})
    check(r.status_code == 400, f'未知 child 习惯定义 400（实际 {r.status_code}）')
    r = hc.post('/api/habits/diya/defs', json={'habits': [
        {'key': 'sleep', 'icon': '😴', 'name': '睡眠', 'standard': '8h+ 达标'},
        {'key': 'exercise', 'icon': '🏃', 'name': '运动', 'standard': '1h 户外'},
        {'key': 'screen', 'icon': '📱', 'name': '屏幕', 'standard': '学习块无手机'},
        {'key': 'study', 'icon': '📖', 'name': '学习块', 'standard': '完成今日任务', 'auto': True},
    ]})
    check(r.status_code == 200 and len((r.get_json() or {}).get('habitDefs') or []) == 4,
          '恢复默认 4 项习惯定义 200')
    # 家长视角依赖：报告 / 错题 stats 端点仍可用
    r = hc.get('/api/reports/diya')
    check(r.status_code in (200, 404), f'家长视角报告端点可达（实际 {r.status_code}）')
    r = hc.get('/api/errors/diya?stats=1')
    check(r.status_code == 200 and 'by_cause' in (r.get_json() or {}), '家长视角错题 stats 端点含 by_cause')
except Exception as _e:
    import traceback as _tb
    _tb.print_exc()
    check(False, 'Holiday API 自检异常：%s' % _e)

print('\n== 儿童账号登录与在线规划编辑（2026-12-15）==')
try:
    import re as _re2
    os.environ['DIYA_PASSWORD'] = 'diya-test-pw'
    os.environ['JEMMA_PASSWORD'] = 'jemma-test-pw'
    anon = app.test_client()
    # 未登录访问新编辑接口 → 401
    for _m, _ep, _pl in [
        ('put', '/api/holiday/diya/plan', {'name': 'x'}),
        ('post', '/api/holiday/diya/tasks', {'date': '2026-12-17', 'label': 'x'}),
        ('put', '/api/holiday/diya/tasks/D-D1-T1', {'label': 'x'}),
        ('delete', '/api/holiday/diya/tasks/D-D1-T1', None),
    ]:
        if _m == 'delete':
            r = getattr(anon, _m)(_ep)
        else:
            r = getattr(anon, _m)(_ep, json=_pl)
        check(r.status_code == 401, f'未登录 {_m.upper()} {_ep} 401（实际 {r.status_code}）')
    # 登录：未知账号 400 / 孩子密码错误 401 / 正确 200 且带角色
    r = app.test_client().post('/api/auth/login', json={'user': '../evil', 'password': 'x'},
                               environ_base={'REMOTE_ADDR': '198.51.100.21'})
    check(r.status_code == 400, f'登录未知账号 400（实际 {r.status_code}）')
    r = app.test_client().post('/api/auth/login', json={'user': 'diya', 'password': 'wrong'},
                               environ_base={'REMOTE_ADDR': '198.51.100.22'})
    check(r.status_code == 401, f'孩子密码错误 401（实际 {r.status_code}）')
    dc = app.test_client()
    r = dc.post('/api/auth/login', json={'user': 'diya', 'password': 'diya-test-pw'},
                environ_base={'REMOTE_ADDR': '198.51.100.23'})
    _dj = r.get_json() or {}
    _sc = r.headers.get('Set-Cookie', '')
    check(r.status_code == 200 and _dj.get('role') == 'child' and _dj.get('child') == 'diya'
          and _dj.get('name') == 'Diya' and 'kid_auth=' in _sc,
          'Diya 儿童登录 200，返回 role=child/child=diya 并签发 cookie')
    _dtok = _sc.split('kid_auth=')[1].split(';')[0]
    check(len(_dtok.split('.')) == 4, '儿童 token 使用四段格式 exp.iat.sub.sig')
    r = dc.get('/api/auth/status')
    _st = r.get_json() or {}
    check(r.status_code == 200 and _st.get('authenticated') is True and _st.get('role') == 'child'
          and _st.get('child') == 'diya' and _st.get('name') == 'Diya',
          'auth/status 返回儿童会话角色与身份')
    pc = Authed(A._make_token())
    _pst = (pc.get('/api/auth/status').get_json() or {})
    check(_pst.get('role') == 'parent' and _pst.get('child') is None, '家长 token（无 sub）仍按家长会话处理')
    # 越权：Diya 账号访问 / 修改 Jemma 的规划全部 403，且给出明确中文提示
    r = dc.get('/api/holiday/jemma')
    _fj = r.get_json() or {}
    check(r.status_code == 403 and _fj.get('error') == 'forbidden' and _fj.get('code') == 'cross_child'
          and 'Diya' in str(_fj.get('message', '')) and '自己的规划' in str(_fj.get('message', ''))
          and 'days' not in _fj,
          'Diya 账号 GET Jemma 规划 403 + 明确无权限提示（不泄露数据）')
    for _m, _ep, _pl in [
        ('post', '/api/holiday/jemma/task', {'id': 'J-D1-T1', 'done': True}),
        ('put', '/api/holiday/jemma/plan', {'name': 'hack'}),
        ('post', '/api/holiday/jemma/tasks', {'date': '2026-12-17', 'label': 'hack'}),
        ('put', '/api/holiday/jemma/tasks/J-D1-T1', {'label': 'hack'}),
        ('delete', '/api/holiday/jemma/tasks/J-D1-T1', None),
        ('get', '/api/habits/jemma', None),
        ('post', '/api/reviews/jemma', {'week': 1, 'weekStart': '2026-12-17'}),
        ('get', '/api/reports/diya', None),
        ('get', '/api/errors/diya', None),
        ('get', '/api/dashboard/jemma', None),
        ('get', '/api/planner?user=diya', None),
    ]:
        if _m == 'delete':
            r = getattr(dc, _m)(_ep)
        elif _pl is None:
            r = dc.get(_ep)
        else:
            r = getattr(dc, _m)(_ep, json=_pl)
        _j = r.get_json() or {}
        check(r.status_code == 403 and (_j.get('error') == 'forbidden' or _j.get('code')),
              f'Diya 儿童会话 {_m.upper()} {_ep} 403（实际 {r.status_code}）')
    check(not os.path.exists(os.path.join(tmp, 'holiday_plan_jemma.json')),
          '越权写入未生成 holiday_plan_jemma.json')
    # 伪造 token：把 sub 改成 jemma → 签名校验失败 401
    _forged = _dtok.replace('.diya.', '.jemma.')
    r = Authed(_forged).get('/api/holiday/jemma')
    check(r.status_code == 401, f'篡改 sub 的儿童 token 401（实际 {r.status_code}）')
    # 家长仍可访问两个孩子规划
    check(pc.get('/api/holiday/diya').status_code == 200 and pc.get('/api/holiday/jemma').status_code == 200,
          '家长会话可读取两个孩子规划')
    # 读取自己规划：带 planName；种子保持不变
    _seed_diya = A._holiday_v2_seed_path('diya')
    _seed_before = open(_seed_diya, encoding='utf-8').read()
    r = dc.get('/api/holiday/diya')
    _plan0 = r.get_json() or {}
    check(r.status_code == 200 and _plan0.get('planName') == 'Diya 的圣诞新年三周计划',
          'GET 自己规划 200 且返回默认 planName')
    # 修改规划名称 / 说明 → 实时持久化
    r = dc.put('/api/holiday/diya/plan', json={'name': 'Diya 的圣诞冲刺计划', 'note': '每天先做最小的一步'})
    _pr = r.get_json() or {}
    check(r.status_code == 200 and _pr.get('ok') is True and _pr.get('planName') == 'Diya 的圣诞冲刺计划'
          and _pr.get('note') == '每天先做最小的一步',
          'PUT /api/holiday/diya/plan 修改规划名称/说明 200')
    _rt_file = os.path.join(tmp, 'holiday_plan_diya.json')
    check(os.path.exists(_rt_file) and json.load(open(_rt_file, encoding='utf-8')).get('planName') == 'Diya 的圣诞冲刺计划',
          '规划名称写入运行时文件 holiday_plan_diya.json')
    A._json_cache.clear()
    _reload = dc.get('/api/holiday/diya').get_json() or {}
    check(_reload.get('planName') == 'Diya 的圣诞冲刺计划'
          and (_reload.get('holiday') or {}).get('note') == '每天先做最小的一步',
          '重新 GET（模拟刷新）返回最新规划名称/说明')
    check(open(_seed_diya, encoding='utf-8').read() == _seed_before,
          '在线编辑不改写 data-seed 种子文件')
    for _pl, _lb in [({'name': ''}, '空名称'), ({'name': '字' * 61}, '名称超 60 字'),
                     ({'note': '字' * 301}, '说明超 300 字'), ({}, '空载荷')]:
        r = dc.put('/api/holiday/diya/plan', json=_pl)
        check(r.status_code == 400, f'PUT 规划信息 {_lb} 400（实际 {r.status_code}）')
    r = pc.put('/api/holiday/evil/plan', json={'name': 'x'})
    check(r.status_code == 400, f'PUT 规划信息未知 child 400（实际 {r.status_code}）')
    # 新增任务：内容 / 日期 / 开始时间 / 时长
    _new_payload = {'date': '2026-12-18', 'label': 'Physics 错题重做 2 道', 'sub': '遮住答案写完整过程',
                    'time': '09:30', 'minutes': 30}
    r = dc.post('/api/holiday/diya/tasks', json=_new_payload)
    _nj = r.get_json() or {}
    _new_task = _nj.get('task') or {}
    _new_id = _new_task.get('id') or ''
    check(r.status_code == 200 and _nj.get('ok') is True
          and _re2.match(r'^[A-Za-z0-9_\-]+$', _new_id)
          and _new_task.get('label') == _new_payload['label'] and _new_task.get('time') == '09:30'
          and _new_task.get('minutes') == 30,
          'POST /api/holiday/diya/tasks 新增任务 200（返回新 id 与时间字段）')
    _days18 = [d for d in (_nj.get('days') or []) if d.get('date') == '2026-12-18'][0]
    check(any(it.get('id') == _new_id for it in _days18.get('items') or []),
          '新任务加入 2026-12-18 当天任务列表')
    _reload = dc.get('/api/holiday/diya').get_json() or {}
    _d18 = [d for d in _reload.get('days') or [] if d.get('date') == '2026-12-18'][0]
    check(any(it.get('id') == _new_id for it in _d18.get('items') or []),
          '刷新后（重新 GET）仍能看到新增任务')
    for _pl, _lb in [
        ({'date': '2026-12-18', 'label': ''}, '空内容'),
        ({'date': '2026-12-18', 'label': '字' * 61}, '内容超 60 字'),
        ({'date': '2026-12-18', 'label': 'ok', 'sub': '字' * 201}, '说明超 200 字'),
        ({'date': '2026-12-18', 'label': 'ok', 'time': '9:30'}, '非法时间 9:30'),
        ({'date': '2026-12-18', 'label': 'ok', 'time': '25:00'}, '非法时间 25:00'),
        ({'date': '2026-12-18', 'label': 'ok', 'minutes': 3}, '时长过小'),
        ({'date': '2026-12-18', 'label': 'ok', 'minutes': 241}, '时长过大'),
        ({'date': '2026-12-18', 'label': 'ok', 'minutes': 'abc'}, '时长非数字'),
        ({'date': '2027-01-06', 'label': 'ok'}, '超出规划窗口'),
        ({'date': 'bad-date', 'label': 'ok'}, '非法日期'),
    ]:
        r = dc.post('/api/holiday/diya/tasks', json=_pl)
        check(r.status_code == 400 and (r.get_json() or {}).get('message'), f'POST 新增任务 {_lb} 400 且有明确提示')
    # 休息日允许灵活安排：2026-12-20 新增任务 200，保留 rest 标记并可勾选
    r = dc.post('/api/holiday/diya/tasks', json={
        'date': '2026-12-20', 'label': '休息日家庭桌游', 'sub': '一起玩 1 小时',
        'time': '15:00', 'minutes': 60})
    _rj = r.get_json() or {}
    _rtid = (_rj.get('task') or {}).get('id', '')
    check(r.status_code == 200 and _rtid.startswith('D-E-') and _rj.get('date') == '2026-12-20',
          f'休息日 2026-12-20 新增任务 200（实际 {r.status_code}）')
    _reload = dc.get('/api/holiday/diya').get_json() or {}
    _d20 = [d for d in _reload.get('days') or [] if d.get('date') == '2026-12-20'][0]
    check(_d20.get('rest') is True
          and any(it.get('id') == _rtid and it.get('time') == '15:00' and it.get('minutes') == 60 for it in _d20.get('items') or []),
          '休息日新增任务写入 2026-12-20 且当天仍为 rest 日')
    r = dc.post('/api/holiday/diya/task', json={'id': _rtid, 'done': True})
    check(r.status_code == 200 and (r.get_json() or {}).get('done') is True, '休息日任务可勾选完成 200')
    r = dc.delete(f'/api/holiday/diya/tasks/{_rtid}')
    check(r.status_code == 200 and (r.get_json() or {}).get('deleted') == _rtid, '休息日任务可删除 200')
    # 修改任务（改内容 / 改时间 / 跨天移动）
    r = dc.put(f'/api/holiday/diya/tasks/{_new_id}', json={
        'date': '2026-12-19', 'label': '改：Physics 错题重做', 'sub': '换成 3 道并计时',
        'time': '10:15', 'minutes': 45})
    _uj = r.get_json() or {}
    _ut = _uj.get('task') or {}
    check(r.status_code == 200 and _ut.get('label') == '改：Physics 错题重做' and _ut.get('time') == '10:15'
          and _ut.get('minutes') == 45 and _uj.get('fromDate') == '2026-12-18' and _uj.get('toDate') == '2026-12-19',
          'PUT 修改任务内容/时间并跨天移动到 2026-12-19 200')
    _reload = dc.get('/api/holiday/diya').get_json() or {}
    _d18 = [d for d in _reload['days'] if d['date'] == '2026-12-18'][0]
    _d19 = [d for d in _reload['days'] if d['date'] == '2026-12-19'][0]
    check(not any(it.get('id') == _new_id for it in _d18['items'])
          and any(it.get('id') == _new_id and it.get('minutes') == 45 for it in _d19['items']),
          '移动后原日期不再包含该任务，目标日期包含修改后的任务')
    for _pl, _lb in [
        ({'date': '2026-12-19', 'label': ''}, '空内容'),
        ({'date': '2026-12-19', 'label': 'ok', 'time': 'bad'}, '非法时间'),
        ({'date': '2026-12-19', 'label': 'ok', 'minutes': 999}, '非法时长'),
    ]:
        r = dc.put(f'/api/holiday/diya/tasks/{_new_id}', json=_pl)
        check(r.status_code == 400, f'PUT 修改任务 {_lb} 400（实际 {r.status_code}）')
    # 休息日也允许跨天移入：12-19 → 12-20
    r = dc.put(f'/api/holiday/diya/tasks/{_new_id}', json={'date': '2026-12-20', 'label': '改：Physics 错题重做', 'minutes': 45})
    _uj = r.get_json() or {}
    check(r.status_code == 200 and _uj.get('fromDate') == '2026-12-19' and _uj.get('toDate') == '2026-12-20',
          f'PUT 任务跨天移入休息日 2026-12-20 200（实际 {r.status_code}）')
    _reload = dc.get('/api/holiday/diya').get_json() or {}
    _d19 = [d for d in _reload['days'] if d['date'] == '2026-12-19'][0]
    _d20 = [d for d in _reload['days'] if d['date'] == '2026-12-20'][0]
    check(not any(it.get('id') == _new_id for it in _d19['items'])
          and _d20.get('rest') is True and any(it.get('id') == _new_id for it in _d20['items']),
          '移入休息日后原日期移除任务、休息日保留任务且仍为 rest 日')
    r = dc.put('/api/holiday/diya/tasks/NOPE-1234', json={'label': 'x'})
    check(r.status_code == 404 and '不存在' in str((r.get_json() or {}).get('message', '')),
          'PUT 不存在的任务 404 且提示已删除/不存在')
    r = dc.put('/api/holiday/diya/tasks/bad%20id', json={'label': 'x'})
    check(r.status_code in (400, 404), f'PUT 非法任务 id 被拒（实际 {r.status_code}）')
    # 完成状态：勾选新任务 → 刷新仍保留 → 删除任务同步清理勾选
    r = dc.post('/api/holiday/diya/task', json={'id': _new_id, 'done': True})
    check(r.status_code == 200 and (r.get_json() or {}).get('done') is True, 'POST 新任务勾选 200')
    _reload = dc.get('/api/holiday/diya').get_json() or {}
    check((_reload.get('tasksDone') or {}).get(_new_id) is True, '刷新后完成状态保留')
    r = dc.delete(f'/api/holiday/diya/tasks/{_new_id}')
    check(r.status_code == 200 and (r.get_json() or {}).get('deleted') == _new_id, 'DELETE 删除任务 200')
    _reload = dc.get('/api/holiday/diya').get_json() or {}
    check(not any(it.get('id') == _new_id for d in _reload['days'] for it in d.get('items') or []),
          '刷新后任务已被删除')
    check(_new_id not in (_reload.get('tasksDone') or {}), '删除任务同步清理 tasksDone')
    _tf_after = json.load(open(os.path.join(tmp, 'tasks_diya.json'), encoding='utf-8'))
    check(('twp-' + _new_id) not in _tf_after and 'general-1' in _tf_after,
          '删除任务清理 twp- 勾选键且不影响日常任务')
    r = dc.post('/api/holiday/diya/task', json={'id': _new_id, 'done': True})
    check(r.status_code == 404 and '不存在' in str((r.get_json() or {}).get('message', '')),
          '对已删除任务勾选 404 且有明确提示')
    r = dc.delete(f'/api/holiday/diya/tasks/{_new_id}')
    check(r.status_code == 404, f'重复删除任务 404（实际 {r.status_code}）')
    # Jemma 账号只看/改自己的规划，且与 Diya 隔离
    jc = app.test_client()
    r = jc.post('/api/auth/login', json={'user': 'jemma', 'password': 'jemma-test-pw'},
                environ_base={'REMOTE_ADDR': '198.51.100.24'})
    check(r.status_code == 200 and (r.get_json() or {}).get('child') == 'jemma', 'Jemma 儿童登录 200')
    r = jc.get('/api/holiday/jemma')
    check(r.status_code == 200 and (r.get_json() or {}).get('child') == 'jemma', 'Jemma 可读取自己的规划')
    r = jc.get('/api/holiday/diya')
    _jj = r.get_json() or {}
    check(r.status_code == 403 and 'Jemma' in str(_jj.get('message', '')) and '自己的规划' in str(_jj.get('message', '')),
          'Jemma 读取 Diya 规划 403 + 明确提示')
    r = jc.put('/api/holiday/diya/plan', json={'name': '被 Jemma 改了'})
    check(r.status_code == 403, 'Jemma 修改 Diya 规划名称 403')
    r = pc.put('/api/holiday/jemma/plan', json={'name': 'Jemma 的轻松假期计划'})
    check(r.status_code == 200 and (r.get_json() or {}).get('planName') == 'Jemma 的轻松假期计划',
          '家长账号可修改 Jemma 规划名称')
    _dj_plan = jc.get('/api/holiday/jemma').get_json() or {}
    check(_dj_plan.get('planName') == 'Jemma 的轻松假期计划'
          and (dc.get('/api/holiday/diya').get_json() or {}).get('planName') == 'Diya 的圣诞冲刺计划',
          '两个孩子规划名称互不串改')
    # 登出后儿童 token 立即失效
    r = dc.post('/api/auth/logout')
    check(r.status_code == 200, '儿童账号登出 200')
    r = Authed(_dtok).get('/api/holiday/diya')
    check(r.status_code == 401, f'登出后儿童 token 401（实际 {r.status_code}）')
    os.environ.pop('DIYA_PASSWORD', None)
    os.environ.pop('JEMMA_PASSWORD', None)
except Exception as _e2:
    import traceback as _tb2
    _tb2.print_exc()
    check(False, '儿童账号 / 在线规划编辑自检异常：%s' % _e2)

print('== 全站页面登录门控（2026-12-15）==')
try:
    from urllib.parse import parse_qs, urlparse
    _site_root = tempfile.mkdtemp(prefix='kidsite_')
    os.makedirs(os.path.join(_site_root, 'assets'), exist_ok=True)
    open(os.path.join(_site_root, 'index.html'), 'w', encoding='utf-8').write('<h1>SITE-HOME-OK</h1>')
    open(os.path.join(_site_root, 'app.html'), 'w', encoding='utf-8').write('<h1>SITE-APP-OK</h1>')
    open(os.path.join(_site_root, 'login.html'), 'w', encoding='utf-8').write('<h1>LOGIN-OK</h1>')
    open(os.path.join(_site_root, 'assets', 'kid.css'), 'w', encoding='utf-8').write('body{}')
    A.SITE_STATIC_ROOTS.add(os.path.realpath(_site_root))
    _site_hdr = {'X-Site-Root': _site_root}
    _anon = app.test_client()
    r = _anon.get('/?x=1', headers=_site_hdr)
    _q = parse_qs(urlparse(r.headers.get('Location', '')).query)
    check(r.status_code == 302 and _q.get('next') == ['/?x=1'],
          f'匿名首页 302 跳登录且 next 回原页（实际 {r.status_code} next={_q}）')
    r = _anon.get('/app.html', headers=_site_hdr)
    check(r.status_code == 302 and '/login.html' in r.headers.get('Location', ''),
          f'匿名 HTML 页面 302 跳登录（实际 {r.status_code}）')
    r = _anon.get('/hrd/m.html')
    _q2 = parse_qs(urlparse(r.headers.get('Location', '')).query)
    check(r.status_code == 302 and _q2.get('next') == ['/hrd/m.html'],
          f'匿名 HRD 子页 next 回真实来源页（实际 {r.status_code} next={_q2}）')
    r = _anon.get('/login.html', headers=_site_hdr)
    check(r.status_code == 200 and b'LOGIN-OK' in r.data, f'登录页本身可匿名访问（实际 {r.status_code}）')
    r = _anon.get('/assets/kid.css', headers=_site_hdr)
    check(r.status_code == 200, f'登录页所需静态资源可匿名访问（实际 {r.status_code}）')
    r = _anon.get('/data/llm_config.json', headers=_site_hdr)
    check(r.status_code == 404, f'数据/配置类文件不得经静态路由暴露（实际 {r.status_code}）')
    _site_authed = Authed(A._make_token())
    r = _site_authed.get('/', headers=_site_hdr)
    check(r.status_code == 200 and b'SITE-HOME-OK' in r.data, f'登录后首页正常返回（实际 {r.status_code}）')
    r = _anon.get('/api/llm/model', headers={'X-Site-Auth-Gate': '1'})
    check(r.status_code == 401, f'公网 /llm 代理未登录应 401（实际 {r.status_code}）')
except Exception as _e3:
    import traceback as _tb3
    _tb3.print_exc()
    check(False, '全站页面门控自检异常：%s' % _e3)

print('== AI Skill 反向删除队列（2026-12-22）==')
try:
    open(os.path.join(A.DATA_DIR, 'hrd_token.txt'), 'w', encoding='utf-8').write('p0skilldel_token')
    _h = {'X-HRD-Token': 'p0skilldel_token'}
    _c = app.test_client()
    r = _c.get('/api/hrd/skill-deletes')
    check(r.status_code == 401, f'匿名拉取删除队列 401（实际 {r.status_code}）')
    r = _c.get('/api/hrd/skill-deletes', headers=_h)
    check(r.status_code == 200 and isinstance(r.get_json().get('items'), list),
          f'持有令牌可拉取删除队列（实际 {r.status_code}）')
    _base = {'app': 'hrd-workbench', 'ver': 1,
             'data': {'tasks': [], 'notes': [], 'skills': [], 'knowledge': [], 'prompts': []},
             'tombs': {'tasks': {}, 'notes': {}, 'skills': {}, 'knowledge': {}, 'prompts': {}}}
    _del = json.loads(json.dumps(_base))
    _del['data']['skills'] = [{'技能ID': 'p0-fake-skill', '归属': 'workbuddy',
                               '来源': 'self', '_fp': 'p0fakefp', '_deleted': 1}]
    _del['tombs']['skills'] = {'p0fakefp': 1}
    r = _c.put('/api/hrd/state', headers=_h, json=_del)
    check(r.status_code == 200, f'PUT 记墓碑成功（实际 {r.status_code}）')
    q = _c.get('/api/hrd/skill-deletes', headers=_h).get_json()
    _pending = [x for x in q['items'] if x['fp'] == 'p0fakefp' and x['status'] == 'pending']
    check(len(_pending) == 1 and _pending[0]['id'] == 'p0-fake-skill',
          f'墓碑变化自动生成待删队列（实际 {len(_pending)}）')
    r = _c.put('/api/hrd/state', headers=_h, json=_base)
    check(r.status_code == 200, f'撤销后 PUT 成功（实际 {r.status_code}）')
    q = _c.get('/api/hrd/skill-deletes', headers=_h).get_json()
    check(not any(x['fp'] == 'p0fakefp' and x['status'] == 'pending' for x in q['items']),
          'Ctrl+Z 撤销墓碑自动取消 pending')
    r = _c.post('/api/hrd/skill-deletes/ack', headers=_h, json={'fps': ['p0fakefp'], 'action': 'done'})
    check(r.status_code == 200, f'ACK 端点可用（实际 {r.status_code}）')
except Exception as _e4:
    import traceback as _tb4
    _tb4.print_exc()
    check(False, 'AI Skill 删除队列自检异常：%s' % _e4)

print('\n结果:', 'ALL PASS' if not FAILS else f'{len(FAILS)} FAILED -> {FAILS}')
if FAILS:
    import sys as _sys
    print('FAILED_ITEMS=' + ' | '.join(FAILS), file=_sys.stderr)
    _sys.exit(1)
sys.exit(1 if FAILS else 0)
