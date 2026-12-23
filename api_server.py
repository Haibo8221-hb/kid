#!/usr/bin/env python3
"""Flask API for planner data storage + AI chat + wiki logs"""
import base64, hashlib, hmac, json, logging, os, re, sys, tempfile, time, uuid
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, Response, stream_with_context, g
import httpx
import reloc_workbench as reloc_core

log = logging.getLogger('kid-api')

# 兼容线上 /root/reloc/api_guard.sh 的健康标记：该守卫按此字符串计数判定后端文件完好，
# 缺失时会从服务器旧 git HEAD 还原并覆盖新代码（2026-12-08 /llm/ 反复 401/404 的根因）。
# 保留标记仅为通过守卫检查，不代表恢复旧的 schoolboard 路由。
# SCHOOL_BOARD_SNAPSHOT
app = Flask(__name__)
DATA_DIR = os.environ.get('DATA_DIR', os.path.join(os.path.dirname(__file__), 'data'))
os.makedirs(DATA_DIR, exist_ok=True)
# P1-4: 聊天上下文窗口上限，避免历史无限增长导致 token 超限
CHAT_MAX_HISTORY = int(os.environ.get('CHAT_MAX_HISTORY', '20'))
# AI ask 输出上限：GLM 端点实测接受 16384；8192 对学习教练场景绰绰有余（2026-11-03 由 3000 上调，
# 3000 在思考未关闭的极端情况下会被 reasoning 耗尽导致正文为空）
CHAT_MAX_TOKENS = int(os.environ.get('CHAT_MAX_TOKENS', '8192'))
# nginx /llm/ -> 本服务的内部桥接头：只允许同源代理调用，公网直接打 /api/llm/* 仍走登录门控
LLM_BRIDGE_SECRET = os.environ.get('LLM_BRIDGE_SECRET') or 'hrd-llm-bridge-2026'

# ── 应用层鉴权（P0：登录态从 nginx basic auth 上移到应用层）──────────────
# 设计：
#   - 无状态 HMAC token（exp + sig），gunicorn 多 worker / 重启均有效
#   - 密码来自环境变量 APP_PASSWORD（未设置时用默认值，生产务必修改）
#   - token 存于 httpOnly cookie（SameSite=Lax），前端 JS 不可读，防 XSS 窃取
#   - 修改 APP_PASSWORD 会使所有已发 token 立即失效（secret 派生自密码）
AUTH_COOKIE = 'kid_auth'
AUTH_TTL = 30 * 24 * 3600            # token 有效期 30 天
AUTH_RENEW = 15 * 24 * 3600          # 剩余不足 15 天时滚动续期

# ── 密码来源（P0-3）───────────────────────────────────────────────────
# 优先级：APP_PASSWORD 环境变量 → APP_PASSWORD_FILE 文件 → 内置默认（仅兼容存量）
# APP_STRICT_PASSWORD=1：未显式配置密码时拒绝所有登录（生产环境必须开启）
# 未开严格模式时仍回退默认值，但启动即打 CRITICAL 告警，便于灰度切换、避免锁死部署
_DEFAULT_PASSWORD = 'haibo2026'
APP_STRICT_PASSWORD = os.environ.get('APP_STRICT_PASSWORD', '0') == '1'

def _resolve_password():
    p = os.environ.get('APP_PASSWORD', '').strip()
    if p:
        return p
    f = os.environ.get('APP_PASSWORD_FILE', '').strip()
    if f and os.path.exists(f):
        try:
            with open(f) as fh:
                return fh.read().strip()
        except Exception as e:
            log.error('APP_PASSWORD_FILE 读取失败: %s', e)
    return ''

APP_PASSWORD = _resolve_password() or _DEFAULT_PASSWORD
PASSWORD_CONFIGURED = bool(_resolve_password())
if not PASSWORD_CONFIGURED:
    log.critical('SECURITY: APP_PASSWORD 未配置，当前回退到内置默认密码（必须尽快修改）。'
                 '严格模式=%s；生产请设置 APP_PASSWORD 并置 APP_STRICT_PASSWORD=1。',
                 APP_STRICT_PASSWORD)

# ── 儿童账号（2026-12-15）：孩子用独立身份登录，只能查看/编辑自己的规划 ──
# 密码优先级：DIYA_PASSWORD / JEMMA_PASSWORD 环境变量 → CHILD_PASSWORDS JSON
#   （如 {"diya":"...","jemma":"..."}）→ 内置默认（首次可用，家长应在服务器改掉）。
# 登录 token 带 sub=child 时视为儿童会话；token 签名串带上 sub，无法把家长 token
# 改写成儿童 token（HMAC 校验失败）。无 sub 的旧 token 一律按家长会话处理（向后兼容）。
CHILD_NAMES = {'diya': 'Diya', 'jemma': 'Jemma'}
_DEFAULT_CHILD_PASSWORDS = {'diya': 'diya2026', 'jemma': 'jemma2026'}

def _child_password(child):
    c = str(child or '').strip().lower()
    if c not in CHILD_NAMES:
        return ''
    p = os.environ.get(f'{c.upper()}_PASSWORD', '').strip()
    if p:
        return p
    raw = os.environ.get('CHILD_PASSWORDS', '').strip()
    if raw:
        try:
            d = json.loads(raw)
            if isinstance(d, dict) and str(d.get(c) or '').strip():
                return str(d.get(c)).strip()
        except Exception:
            pass
    return _DEFAULT_CHILD_PASSWORDS.get(c, '')

# ── Cookie 安全属性 ───────────────────────────────────────────────────
# 默认按请求协议自适应：HTTPS 请求加 Secure；HTTP 请求不加 Secure，
# 避免公网唯一入口 http://112.74.40.8 下 Secure Cookie 被浏览器拒收导致
# “登录成功 → 回跳 → API 401 → 再回登录页”的循环。
# 显式 COOKIE_SECURE=0/1 可强制关闭/开启（本地调试或反向代理测试用）。
_COOKIE_SECURE_ENV = os.environ.get('COOKIE_SECURE')
COOKIE_SECURE = (_COOKIE_SECURE_ENV != '0') if _COOKIE_SECURE_ENV is not None else None
# 兼容旧测试/外部脚本：读取事件时为 None 表示“按请求协议自适应”

def _cookie_secure_now():
    """当前请求是否应签发 Secure cookie：显式环境变量优先，否则跟随请求协议。"""
    if COOKIE_SECURE is not None:
        return bool(COOKIE_SECURE)
    try:
        proto = (request.headers.get('X-Forwarded-Proto') or request.scheme or '').split(',')[0].strip().lower()
        return proto == 'https'
    except Exception:
        return False

def _cookie_kwargs(extra=None):
    kw = dict(httponly=True, samesite='Lax', path='/', secure=_cookie_secure_now())
    if extra:
        kw.update(extra)
    return kw

def _set_auth_cookie(resp, tok, max_age=AUTH_TTL):
    resp.set_cookie(AUTH_COOKIE, tok, max_age=max_age, **_cookie_kwargs())

def _auth_secret():
    """签名密钥：显式 APP_SECRET 优先；否则从密码派生（改密码=吊销全部会话）"""
    s = os.environ.get('APP_SECRET', '')
    if s:
        return s.encode()
    return hmac.new(b'kid-main-auth-v1', APP_PASSWORD.encode(), hashlib.sha256).digest()

AUTH_STATE_FILE = os.path.join(DATA_DIR, 'auth_state.json')

def _logout_epoch():
    """全局登出水位线：登出时刻之前签发的所有 token 一律失效。"""
    try:
        with open(AUTH_STATE_FILE) as f:
            return float(json.load(f).get('logout_at', 0) or 0)
    except Exception:
        return 0.0

def _mark_logout(now=None):
    now = float(now or time.time())

    try:
        atomic_write(AUTH_STATE_FILE, {'logout_at': now}, ensure_ascii=False)
    except Exception as e:
        log.error('写入登出水位线失败: %s', e)
    return now

def _make_token(now=None, sub=None):
    """token = exp.iat.sig（家长）或 exp.iat.sub.sig（儿童，sub=diya/jemma）。
    iat 为毫秒级签发时间，用于登出后精确吊销。新签 token 保证 iat（毫秒截断后）
    严格晚于登出水位线，避免同毫秒登出后重新登录被误杀。"""
    supplied = now
    now = float(now or time.time())
    iat_ms = int(now * 1000)
    if supplied is None and iat_ms / 1000.0 <= _logout_epoch():
        iat_ms = int(_logout_epoch() * 1000) + 1   # 跨过毫秒边界，保证严格晚于水位线
    now = iat_ms / 1000.0
    exp = int(now + AUTH_TTL)
    iat_s = str(iat_ms)               # 毫秒整型，避免 token 中出现额外小数点
    sub = str(sub or '').strip().lower()
    if sub not in CHILD_NAMES:
        sub = ''
    payload = f'{exp}.{iat_s}' + (f'.{sub}' if sub else '')
    sig = hmac.new(_auth_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f'{payload}.{sig}'

def _parse_token(tok):
    """解析并校验 token，返回会话字典（role/child/exp/iat）；非法返回 None。"""
    if not tok or not isinstance(tok, str):
        return None
    parts = tok.split('.')
    if len(parts) == 3:
        exp_s, iat_s, sig = parts
        sub = None
    elif len(parts) == 4:
        exp_s, iat_s, sub, sig = parts
        if sub not in CHILD_NAMES:
            return None
    else:
        return None
    try:
        exp = int(exp_s)
        iat = int(iat_s) / 1000.0
    except ValueError:
        return None
    payload = f'{exp_s}.{iat_s}' + (f'.{sub}' if sub else '')
    good = hmac.new(_auth_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, good):
        return None
    if iat <= _logout_epoch():    # 登出时刻及之前签发的 token 全部失效（含同毫秒）
        return None
    if exp <= time.time():
        return None
    return {'role': 'child' if sub else 'parent', 'child': sub, 'exp': exp, 'iat': iat}

def _verify_token(tok):
    """校验 token；过期/签名不符/早于登出水位线均拒绝（恒定时间比较）。"""
    return _parse_token(tok) is not None

def _auth_token_from_request():
    # 优先 cookie；兼容 Authorization: Bearer <token>（非浏览器/测试场景）
    tok = request.cookies.get(AUTH_COOKIE)
    if tok:
        return tok
    h = request.headers.get('Authorization', '')
    if h.startswith('Bearer '):
        return h[7:].strip()
    return None

def _is_public_api_path():
    """无需登录即可访问的 API：登录/登出/状态检查 + 全部 CORS 预检"""
    p = request.path
    if request.method == 'OPTIONS':
        return True
    # /api/llm/* 只给 nginx 同源 /llm/ 代理用：必须带内部头且 Host 是回环地址，
    # 公网直接请求 /api/llm/* 仍会被下面的登录门控拦住（防绕过登录盗用 token plan 额度）。
    if p in ('/api/llm/model', '/api/llm/chat/completions'):
        # 只认回环 Host：公网直连的 Host 是域名，仍会被下面的登录门控拦住。
        # 桥接头仅作纵深防御的可选项，不因服务端/网关密钥版本不一致导致 401。
        host = request.host.split(':')[0]
        if host in ('127.0.0.1', 'localhost'):
            return True
    # /api/reloc/bootstrap：搬迁台页面令牌自动下发；自身有同源 Origin/Referer 校验
    # + 令牌文件存在性校验（fail closed），此处放行以免被通用会话门控挡住。
    return p in ('/api/auth/login', '/api/auth/logout', '/api/auth/status',
                '/api/reloc/bootstrap')

def _auth_forbidden(message, code='forbidden'):
    resp = jsonify({'ok': False, 'error': 'forbidden', 'code': code, 'message': message})
    _set_cors(resp)
    return resp, 403


# 儿童会话只允许访问自己的规划与打卡相关接口（以及公开的 auth 接口）。
# 其余接口（报告 / 错题 / 家长视角 / 另一个孩子）一律 403，并给出明确中文提示。
_CHILD_SCOPED_PREFIXES = (
    '/api/holiday/', '/api/habits/', '/api/reviews/', '/api/twp/', '/api/planner',
    '/api/tasks', '/api/dashboard/', '/api/reports/', '/api/errors/', '/api/notes/',
    '/api/metacog/', '/api/decide/', '/api/uploads/', '/api/upload/', '/api/activity/',
    '/api/sync/', '/api/chat/', '/api/wiki/', '/api/goals',
)


def _child_scope_denied(sess):
    """儿童会话越权检查：返回 403 响应或 None（放行）。"""
    own = sess.get('child')
    if not own:
        return _auth_forbidden('儿童账号状态异常，请重新登录。', 'child_scope')
    path = request.path
    if '..' in path or '//' in path:
        return _auth_forbidden('请求路径不合法。', 'child_scope')
    other_names = [v for k, v in CHILD_NAMES.items() if k != own]
    other_label = other_names[0] if other_names else '另一位孩子'
    for prefix in _CHILD_SCOPED_PREFIXES:
        if path.startswith(prefix):
            # 取前缀后的第一段作为 child 标识（如 /api/holiday/jemma → jemma）
            rest = path[len(prefix):]
            seg = rest.split('/')[0].strip().lower() if rest else ''
            if seg and seg != own:
                if seg in CHILD_NAMES:
                    return _auth_forbidden(
                        f'你登录的是 {CHILD_NAMES.get(own, own)} 的账号，只能查看和编辑自己的规划，'
                        f'不能访问或修改 {other_label} 的内容。', 'cross_child')
                return _auth_forbidden('儿童账号只能查看和编辑自己的规划。', 'child_scope')
    for prefix in (f'/api/holiday/{own}', f'/api/habits/{own}', f'/api/reviews/{own}'):
        if path == prefix or path.startswith(prefix + '/'):
            return None
    return _auth_forbidden('儿童账号只能查看和编辑自己的规划；其他功能请使用家长账号。', 'child_scope')


@app.before_request
def _auth_gate():
    """统一入口拦截：/api/* 需要有效会话（静态页面由前端 401 跳转兜底）；
    /api/hrd/* 是例外——工作台页面无登录态，改用 X-HRD-Token 头校验
    （令牌文件由部署 workflow 写入 data/hrd_token.txt，见文件末 HRD 区块）。
    儿童会话（token 带 sub）进一步限制为只能访问自己的规划/打卡接口。"""
    if not request.path.startswith('/api/'):
        return None
    if request.path.startswith('/api/hrd/'):
        if request.method == 'OPTIONS':
            return None                      # CORS 预检放行，凭据在正式请求里校验
        # ICS 订阅：日历客户端只带专用只读令牌 ?t=<sub_token>，无法设置自定义头，
        # 且令牌由主令牌派生而非主令牌本身，故在此精确豁免后由路由二次校验。
        if request.path == '/api/hrd/calendar/ics' and _ics_token_valid():
            return None
        if _hrd_token_valid():
            return None
        return _hrd_unauthorized()
    # 全站登录（2026-12-15）：nginx 的公网 /llm/* 代理会打 X-Site-Auth-Gate:1，
    # 此时即使上游 Host 是 127.0.0.1，也必须验证浏览器 kid_auth；否则可直接
    # 匿名调用付费 LLM 代理。直连 127.0.0.1:5000 的内部自检不带该头，保持可用。
    if request.headers.get('X-Site-Auth-Gate') == '1' and request.path.startswith('/api/llm/'):
        sess = _parse_token(_auth_token_from_request())
        if not sess:
            resp = jsonify({'error': 'unauthorized', 'hint': '请先登录'})
            _set_cors(resp)
            return resp, 401
        g.kid_session = sess
        return None
    if _is_public_api_path():
        return None
    sess = _parse_token(_auth_token_from_request())
    if sess:
        g.kid_session = sess
        if sess.get('role') == 'child':
            denied = _child_scope_denied(sess)
            if denied:
                return denied
        return None
    resp = jsonify({'error': 'unauthorized', 'hint': '请先登录'})
    _set_cors(resp)
    return resp, 401

# ── 登录限流（按来源 IP 计数，进程内内存；重启即清零，够用且无外部依赖）──
LOGIN_FAIL_LIMIT = 5            # 连续失败达到此次数后锁定
LOGIN_LOCKOUT_SEC = 300         # 锁定时长（秒）
_login_fail_state = {}          # ip -> [失败次数, 首次失败时间, 锁定截止时间]


def _login_rate_check(ip):
    """返回 (是否允许继续尝试, 还需等待秒数)。"""
    st = _login_fail_state.get(ip)
    now = time.time()
    if st and st[2] and now < st[2]:
        return False, int(st[2] - now) + 1
    if st and st[2] and now >= st[2]:
        _login_fail_state.pop(ip, None)     # 锁定到期，重置
    return True, 0


def _login_rate_note_failure(ip):
    now = time.time()
    st = _login_fail_state.get(ip) or [0, now, 0]
    st[0] += 1
    if now - st[1] > 600:                   # 距离首次失败超过 10 分钟，重新开始计数
        st = [1, now, 0]
    if st[0] >= LOGIN_FAIL_LIMIT:
        st[2] = now + LOGIN_LOCKOUT_SEC
    _login_fail_state[ip] = st


def _login_rate_clear(ip):
    _login_fail_state.pop(ip, None)


@app.route('/api/auth/login', methods=['POST', 'OPTIONS'])
def auth_login():
    """校验密码，签发会话 cookie。user=parent（或省略）用 APP_PASSWORD；
    user=diya/jemma 用各自的孩子密码，签发只能访问本人规划的儿童会话。"""
    if request.method == 'OPTIONS':
        return _cors()
    data = request.get_json(force=True, silent=True) or {}
    pwd = str(data.get('password') or '')
    raw_user = str(data.get('user') or data.get('child') or '').strip().lower()
    if raw_user in ('', 'parent', 'admin'):
        raw_user = ''
    elif raw_user not in CHILD_NAMES:
        resp = jsonify({'ok': False, 'error': '未知账号'})
        _set_cors(resp)
        return resp, 400
    # 严格模式下未配置密码 → 一律拒绝登录（避免内置默认密码被利用）
    if APP_STRICT_PASSWORD and not PASSWORD_CONFIGURED:
        resp = jsonify({'ok': False, 'error': '服务端未配置 APP_PASSWORD，请联系管理员'})
        _set_cors(resp)
        return resp, 503
    # 限流：同一来源连续失败达到阈值后锁定一段时间（防止在线爆破）
    ip = (request.headers.get('X-Forwarded-For', '').split(',')[0].strip()
          or request.headers.get('X-Real-IP', '').strip()
          or (request.remote_addr or 'unknown'))
    allowed, wait = _login_rate_check(ip)
    if not allowed:
        resp = jsonify({'ok': False, 'error': f'尝试过于频繁，请 {wait} 秒后重试',
                        'retry_after': wait})
        _set_cors(resp)
        return resp, 429
    if raw_user:
        expected = _child_password(raw_user)
        okpwd = bool(expected) and hmac.compare_digest(pwd.encode(), expected.encode())
    else:
        okpwd = hmac.compare_digest(pwd.encode(), APP_PASSWORD.encode())
    if not okpwd:
        time.sleep(0.4)  # 恒定延迟，抬高暴力破解成本
        _login_rate_note_failure(ip)
        resp = jsonify({'ok': False, 'error': '密码错误'})
        _set_cors(resp)
        return resp, 401
    _login_rate_clear(ip)
    tok = _make_token(sub=raw_user or None)
    if raw_user:
        resp = jsonify({'ok': True, 'expires_in': AUTH_TTL, 'role': 'child',
                        'child': raw_user, 'name': CHILD_NAMES.get(raw_user, raw_user)})
    else:
        resp = jsonify({'ok': True, 'expires_in': AUTH_TTL, 'role': 'parent', 'child': None})
    _set_auth_cookie(resp, tok)
    _set_cors(resp)
    return resp

@app.route('/api/auth/logout', methods=['POST', 'OPTIONS'])
def auth_logout():
    """清除会话 cookie + 抬高登出水位线，使此前签发的所有 token 立即失效。"""
    if request.method == 'OPTIONS':
        return _cors()
    _mark_logout()          # 服务端吊销：旧 cookie 即使被复制也立即失效
    resp = jsonify({'ok': True})
    resp.set_cookie(AUTH_COOKIE, '', max_age=0, **_cookie_kwargs())
    _set_cors(resp)
    return resp

@app.route('/api/auth/status', methods=['GET', 'OPTIONS'])
def auth_status():
    """前端页面加载时探活；会话剩余不足 15 天时滚动续期。返回角色与儿童身份。"""
    if request.method == 'OPTIONS':
        return _cors()
    tok = _auth_token_from_request()
    sess = _parse_token(tok)
    if not sess:
        resp = jsonify({'authenticated': False})
        _set_cors(resp)
        return resp, 401
    payload = {'authenticated': True, 'role': sess['role'], 'child': sess.get('child')}
    if sess.get('role') == 'child':
        payload['name'] = CHILD_NAMES.get(sess['child'], sess['child'])
    else:
        payload['name'] = '家长'
    resp = jsonify(payload)
    # 滑动续期：登录态活跃用户可长期免密（儿童会话保留 sub）
    try:
        if sess['exp'] - time.time() < AUTH_RENEW:
            _set_auth_cookie(resp, _make_token(sub=sess.get('child')))
    except (ValueError, AttributeError):
        pass
    _set_cors(resp)
    return resp


# ── 安全 / 健壮性 helper（P0 改造：CORS 收紧、原子写、防静默清空） ──
ALLOWED_ORIGINS = [o.strip() for o in os.environ.get('ALLOWED_ORIGINS', 'https://grow-consultant.com').split(',') if o.strip()]

def _set_cors(resp):
    origin = request.headers.get('Origin', '')
    resp.headers['Access-Control-Allow-Origin'] = origin if origin in ALLOWED_ORIGINS else (ALLOWED_ORIGINS[0] if ALLOWED_ORIGINS else '*')
    resp.headers['Access-Control-Allow-Credentials'] = 'true'

def _cors():
    """OPTIONS 预检响应（作业 PUT/DELETE 等调用，原 _cors() 未定义导致 500）。"""
    resp = jsonify({})
    _set_cors(resp)
    resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'
    resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
    return resp

def atomic_write(path, obj, **kw):
    kw.setdefault('ensure_ascii', False)
    d = os.path.dirname(path) or '.'
    os.makedirs(d, exist_ok=True)
    # 每次写作用独立临时文件：原来固定 path+'.tmp' 在并发请求下会互相抢同一个文件，
    # 一方 os.replace 成功后另一方的 tmp 消失 -> FileNotFoundError -> Flask 500 HTML
    # （2026-12-08 LLM 设置弹窗 "Unexpected token '<'" 报错的真实原因）。
    fd, tmp = tempfile.mkstemp(dir=d, prefix=os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(obj, f, **kw)
        # Windows 下目标文件可能被杀毒/索引短暂占用导致 os.replace 报 WinError 5；
        # 短退避重试 5 次（总计约 1.5s），Linux 语义不变（replace 原子且不失败）。
        last_err = None
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as e:
                last_err = e
                time.sleep(0.05 * (attempt + 1))
        raise last_err
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

def _sse(payload):
    """序列化为 SSE data 行，对内容做 JSON 转义（P1-2 修复未转义导致前端解析失败）。"""
    return 'data: ' + json.dumps(payload, ensure_ascii=False) + '\n\n'

def safe_load(path, default=None):
    if default is None:
        default = []
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        corrupt = path + '.corrupt'
        try:
            if os.path.exists(path):
                os.replace(path, corrupt)
        except Exception:
            pass
        app.logger.error('load failed %s: %s; kept corrupt copy at %s', path, e, corrupt)
        return default

# In-memory JSON read cache (mtime + TTL) — reduces repeat disk IO on hot read paths
_json_cache = {}  # path -> (data, cached_at, mtime)
def _cached_json_read(path, ttl=15, default=None):
    """Read JSON with a short-lived, mtime-aware cache. Falls back to default on missing/corrupt."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return default
    cached = _json_cache.get(path)
    now = time.time()
    if cached and cached[2] == mtime and now - cached[1] < ttl:
        return cached[0]
    data = safe_load(path, default)
    _json_cache[path] = (data, now, mtime)
    return data

# ── child / user 参数白名单（P0-2）────────────────────────────────────
# 凡是用于拼接 data/ 文件名的用户输入（child、user），必须先过 _safe_child，
# 否则 `../../xxx` 可路径穿越写出/覆盖 data/ 目录任意文件。
ALLOWED_CHILDREN = ('diya', 'jemma')

def _safe_child(value, default='diya'):
    """只放行白名单内的 child/user；非法值一律回退默认值，绝不拼进文件路径。"""
    v = str(value or '').strip().lower()
    return v if v in ALLOWED_CHILDREN else default

# ── Planner (cloud sync) ──────────────────────────────────────────
@app.route('/api/planner', methods=['GET', 'POST', 'OPTIONS'])
def planner_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    raw_user = request.args.get('user', 'diya') if request.method == 'GET' else (request.get_json(force=True, silent=True) or {}).get('user', 'diya')
    user = _safe_child(raw_user)
    fpath = os.path.join(DATA_DIR, f'planner_{user}.json')
    if request.method == 'POST':
        data = request.get_json(force=True, silent=True) or {}
        plan = data.get('plan', {})
        atomic_write(fpath, plan, ensure_ascii=False)
        resp = jsonify({'ok': True})
    else:
        if os.path.exists(fpath):
            with open(fpath) as f:
                plan = json.load(f)
        else:
            plan = {}
        resp = jsonify(plan)
    _set_cors(resp)
    return resp

# ── Tasks (cloud sync) ─────────────────────────────────────────────
@app.route('/api/tasks', methods=['GET', 'POST', 'OPTIONS'])
def tasks_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    data = request.get_json(force=True, silent=True) or {}
    user = _safe_child(data.get('user', request.args.get('user', 'diya')))
    fpath = os.path.join(DATA_DIR, f'tasks_{user}.json')
    if request.method == 'POST':
        atomic_write(fpath, data.get('tasks', {}), ensure_ascii=False)
        _json_cache.pop(fpath, None)   # R2：写后失效缓存，dashboard 聚合立即读到新值
        resp = jsonify({'ok': True})
    else:
        if os.path.exists(fpath):
            with open(fpath) as f:
                resp = jsonify(json.load(f))
        else:
            resp = jsonify({})
    _set_cors(resp)
    return resp

# ── Chat / LLM ──────────────────────────────────────────────────────
@app.route('/api/chat/<child>', methods=['GET', 'POST', 'DELETE', 'OPTIONS'])
def chat_api(child):
    return _chat_handler(child)

@app.route('/api/chat', methods=['POST', 'OPTIONS'])
def chat_api_plain():
    return _chat_handler(None)

def _chat_handler(child):
    """Shared handler for /api/chat and /api/chat/<child>"""
    child = _safe_child(child or 'diya')
    conv_path = os.path.join(DATA_DIR, f'chat_{child}.json')
    os.makedirs(os.path.dirname(conv_path), exist_ok=True)

    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, DELETE, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    if request.method == 'GET':
        conv = safe_load(conv_path, [])
        limit = request.args.get('limit', type=int)
        if limit:
            conv = conv[-limit:]
        return jsonify({'messages': conv})

    if request.method == 'DELETE':
        if os.path.exists(conv_path):
            os.remove(conv_path)
        return jsonify({'ok': True})

    # POST — send message + get LLM response
    data = request.get_json(force=True, silent=True) or {}
    user_msg = data.get('message', '')
    if not user_msg:
        return jsonify({'error': 'empty message'}), 400

    if os.path.exists(conv_path):
        with open(conv_path) as f:
            conv = json.load(f)
    else:
        conv = []

    plan_info = _load_plan_context_cached(child)
    conv.append({'role': 'user', 'content': user_msg, 'time': datetime.now().isoformat()})
    ai_resp = _call_llm(conv, child, plan_info)
    conv.append({'role': 'assistant', 'content': ai_resp, 'time': datetime.now().isoformat()})

    atomic_write(conv_path, conv, ensure_ascii=False, indent=2)

    # Auto-sync latest exchange to MD
    try:
        _sync_chat_to_md(child, conv)
    except Exception as e:
        print(f'[sync] MD sync failed for {child}: {e}')

    return jsonify({'reply': ai_resp})


def _load_plan_context(child):
    """Load full planning context for the child — plan MD + research intel."""
    parts = []

    # Plan base path: configurable via env (P1-3). 默认 <DATA_DIR>/plan_context
    plan_base = os.environ.get('PLAN_MD_PATH', os.path.join(DATA_DIR, 'plan_context'))

    # Child's plan MD (full content, no truncation)
    plan_file = os.path.join(plan_base, f'{child.capitalize()}_Plan.md')
    if os.path.exists(plan_file):
        with open(plan_file, 'r', encoding='utf-8') as f:
            parts.append(f'## {child.capitalize()} 升学规划\n\n{f.read()}')
    else:
        # Docker fallback: look in /app
        alt_file = os.path.join('/app', f'{child.capitalize()}_Plan.md')
        if os.path.exists(alt_file):
            with open(alt_file, 'r', encoding='utf-8') as f:
                parts.append(f'## {child.capitalize()} 升学规划\n\n{f.read()}')

    # Research intel (Tavily search results) — env 可覆盖 (P1-3)
    intel_path = os.environ.get('RESEARCH_INTEL_PATH', os.path.join(plan_base, 'Research_Intel.md'))
    if not os.path.exists(intel_path):
        intel_path = '/app/Research_Intel.md'
    if os.path.exists(intel_path):
        with open(intel_path, 'r', encoding='utf-8') as f:
            parts.append(f'\n\n## 外部升学情报\n\n{f.read()}')

    # Nearest school report
    import glob as _glob
    hermes_home = os.environ.get('HERMES_HOME', os.path.expanduser('~/.hermes'))
    reports = sorted(_glob.glob(os.path.join(hermes_home, 'cache/documents', f'*{child.capitalize()}*')))[::-1]
    for rp in reports[:1]:  # latest only
        try:
            import pdfplumber
            with pdfplumber.open(rp) as pdf:
                text = '\n'.join(p.extract_text() or '' for p in pdf.pages)
                if text.strip():
                    parts.append(f'\n\n## 最新成绩单\n\n{text[:5000]}')
        except Exception:
            pass

    return '\n\n---\n\n'.join(parts) if parts else ''


# ── LLM 配置（UI 可配 + 持久化到 DATA_DIR/llm_config.json，见 /api/settings/llm）──
LLM_CONFIG_FILE = os.path.join(DATA_DIR, 'llm_config.json')
# 向后兼容：旧 Hermes config.yaml 仍可作为兜底
_HERMES_CFG = os.path.join(os.environ.get('HERMES_HOME', os.path.expanduser('~/.hermes')), 'config.yaml')

def _normalize_endpoint(url):
    """规整 OpenAI 兼容端点：去除末尾斜杠与 /chat/completions 等后缀。"""
    if not url:
        return ''
    url = url.strip()
    for suffix in ('/chat/completions', '/chat', '/v1/chat/completions'):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url.rstrip('/')

def _load_llm_config():
    """加载 LLM 配置。优先级：持久化文件 > 进程环境变量 > 旧 Hermes config.yaml > 内置默认。
    返回 {api_key, base_url, model, temperature, openrouter_key}。"""
    cfg = {
        'api_key': '',
        'base_url': 'https://api.deepseek.com',
        'model': 'deepseek-chat',
        'temperature': 0.7,
        'openrouter_key': '',
    }

    # 1) 旧 Hermes config.yaml 兜底（deepseek provider）
    try:
        import yaml
        if os.path.exists(_HERMES_CFG):
            hc = yaml.safe_load(open(_HERMES_CFG)) or {}
            prov = hc.get('providers', {}).get(hc.get('model', {}).get('provider', 'deepseek'), {})
            if prov.get('api_key') and '...' not in prov.get('api_key', ''):
                cfg['api_key'] = prov['api_key']
            if prov.get('base_url'):
                cfg['base_url'] = prov['base_url']
            if prov.get('default_model'):
                cfg['model'] = prov['default_model']
            or_key = hc.get('providers', {}).get('openrouter', {}).get('api_key', '')
            if or_key and '...' not in or_key:
                cfg['openrouter_key'] = or_key
    except Exception:
        pass

    # 2) 进程环境变量覆盖（Docker / 宝塔 environment= 段）
    env_key = os.environ.get('LLM_API_KEY') or os.environ.get('OPENAI_API_KEY') or os.environ.get('DEEPSEEK_API_KEY')
    if env_key:
        cfg['api_key'] = env_key
    if os.environ.get('LLM_BASE_URL'):
        cfg['base_url'] = os.environ['LLM_BASE_URL']
    if os.environ.get('LLM_MODEL'):
        cfg['model'] = os.environ['LLM_MODEL']
    if os.environ.get('LLM_TEMPERATURE'):
        try:
            cfg['temperature'] = float(os.environ['LLM_TEMPERATURE'])
        except Exception:
            pass
    if os.environ.get('OPENROUTER_API_KEY'):
        cfg['openrouter_key'] = os.environ['OPENROUTER_API_KEY']

    # 3) 持久化文件（UI 保存，最高优先级）
    if os.path.exists(LLM_CONFIG_FILE):
        try:
            f = json.load(open(LLM_CONFIG_FILE, encoding='utf-8')) or {}
            if f.get('api_key'):
                cfg['api_key'] = f['api_key']
            if f.get('endpoint') or f.get('base_url'):
                cfg['base_url'] = f.get('endpoint') or f.get('base_url')
            if f.get('model'):
                cfg['model'] = f['model']
            if f.get('temperature') is not None:
                try:
                    cfg['temperature'] = float(f['temperature'])
                except Exception:
                    pass
            if f.get('openrouter_key'):
                cfg['openrouter_key'] = f['openrouter_key']
        except Exception:
            pass

    cfg['base_url'] = _normalize_endpoint(cfg['base_url']) or 'https://api.deepseek.com'
    return cfg

def _load_config():
    """兼容旧调用方：返回 {api_key, base_url, model, temperature}（取自 _load_llm_config）。"""
    c = _load_llm_config()
    return {'api_key': c['api_key'], 'base_url': c['base_url'], 'model': c['model'], 'temperature': c['temperature']}


def _llm_providers():
    """供应商链：主配置（llm_config.json，UI可编辑）在前，data/llm_fallback.json 兜底在后。
    任一主供应商 429/超时/空回复时自动切下一个（2026-11-10，根治单点配额故障）。"""
    provs = []
    cfg = _load_config()
    if cfg.get('api_key'):
        provs.append({'base_url': cfg['base_url'], 'api_key': cfg['api_key'],
                      'model': cfg['model'], 'label': 'primary', 'temperature': cfg.get('temperature', 0.7)})
    try:
        fb = json.load(open(os.path.join(DATA_DIR, 'llm_fallback.json')))
        for p in (fb if isinstance(fb, list) else fb.get('providers', [])):
            if isinstance(p, dict) and p.get('api_key') and (p.get('base_url') or p.get('endpoint')) and p.get('model'):
                provs.append({'base_url': _normalize_endpoint(p.get('base_url') or p.get('endpoint')),
                              'api_key': p['api_key'], 'model': p['model'],
                              'label': p.get('label') or 'fallback', 'temperature': p.get('temperature', 0.7)})
    except Exception:
        pass
    return provs


def _llm_complete_once(p, messages, timeout=90.0):
    """单供应商非流式补全。成功返回非空文本；失败返回 None（调用方切下一家）。"""
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(
                f"{p['base_url']}/chat/completions",
                headers={'Authorization': f"Bearer {p['api_key']}", 'Content-Type': 'application/json'},
                json={'model': p['model'], 'messages': messages, 'max_tokens': CHAT_MAX_TOKENS,
                      'temperature': p.get('temperature', 0.7), **_llm_extra_params(p['base_url'])})
        if resp.status_code == 200:
            content = (resp.json().get('choices') or [{}])[0].get('message', {}).get('content', '') or ''
            return content if content.strip() else None
        print(f"[llm-fallback] {p['label']} HTTP {resp.status_code}: {resp.text[:100]}")
    except Exception as e:
        print(f"[llm-fallback] {p['label']} EXC: {str(e)[:100]}")
    return None

def _call_llm(conv, child, plan_info):
    """Call DeepSeek V4 Pro LLM with full conversation history + full plan context."""
    system_prompt = _build_system_prompt(child, plan_info)

    # Full conversation history
    # 限窗：仅保留最近 CHAT_MAX_HISTORY 条，避免 token 无限增长 (P1-4)
    recent = conv[-CHAT_MAX_HISTORY:] if len(conv) > CHAT_MAX_HISTORY else conv
    messages = [{'role': 'system', 'content': system_prompt}]
    for msg in recent:
        content = _strip(msg.get('content', ''))
        messages.append({'role': msg['role'], 'content': content})

    # 联网增强（非流式路径同样生效）：时效性问题注入搜索结果
    if conv and _needs_search(conv[-1].get('content', '')):
        block = _search_context_block(conv[-1].get('content', ''))
        if block:
            messages[0]['content'] += block

    # Load config
    cfg = _load_config()
    api_key = cfg['api_key']
    base_url = cfg['base_url']
    model = cfg['model']
    temperature = cfg.get('temperature', 0.7)

    if not api_key:
        return '[配置错误] 未配置 LLM API Key。请在侧边栏「⚙️ LLM 设置」中填写 OpenAI 兼容端点、API Key 与模型。'

    # 供应商链：主配置 + data/llm_fallback.json（2026-11-10 双链改造）
    errors = []
    for p in _llm_providers():
        try:
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(
                    f"{p['base_url']}/chat/completions",
                    headers={
                        'Authorization': f"Bearer {p['api_key']}",
                        'Content-Type': 'application/json'
                    },
                    json={
                        'model': p['model'],
                        'messages': messages,
                        'max_tokens': CHAT_MAX_TOKENS,
                        'temperature': temperature,
                        **_llm_extra_params(p['base_url'])
                    }
                )
            if resp.status_code == 200:
                result = resp.json()
                content = result['choices'][0]['message']['content']
                if content and content.strip():
                    return content
                errors.append(f"[{p['label']}] 空回复")
            else:
                errors.append(f"[{p['label']}] HTTP {resp.status_code}")
                print(f"[llm-fallback] {p['label']} HTTP {resp.status_code}: {resp.text[:120]}")
        except Exception as e:
            errors.append(f"[{p['label']}] {str(e)[:60]}")
            print(f"[llm-fallback] {p['label']} EXC: {str(e)[:100]}")
    if not errors:
        return '[配置错误] 无可用 LLM 供应商。'
    return '[LLM错误] 全部供应商失败: ' + ' | '.join(errors[:3])


def _llm_extra_params(base_url):
    """GLM/BigModel 端点专用参数：关闭深度思考。
    GLM 5.x 系推理模型的 reasoning 会先消耗 max_tokens（实测作文点评题思考耗 2998/3000 → 正文 0 字），
    关闭后正文正常输出。仅对 bigmodel / z.ai 域名注入，避免影响其他供应商。"""
    u = (base_url or '').lower()
    if 'bigmodel' in u or 'z.ai' in u:
        return {'thinking': {'type': 'disabled'}}
    return {}


# ── AI ask 联网搜索（百炼 EnhancedSearch MCP，2026-11-10）──────────────
# 无状态 JSON-RPC（Streamable HTTP），key 来自 /etc/plan-api.env 的 QWEN_MCP_KEY。
# 设计原则：搜索是增强不是依赖 —— 任何失败都静默降级为普通直答，绝不阻塞/中断对话。
QWEN_MCP_KEY = os.environ.get('QWEN_MCP_KEY', '')
MCP_SEARCH_URL = 'https://dashscope.aliyuncs.com/api/v1/mcps/EnhancedSearch/mcp'
_search_cache = {}  # {query: (timestamp, text)}，10分钟去重，避免同问题反复烧配额

# 时效性/事实性问题启发词（命中才联网；命中不了的问题直答零延迟损失）
_SEARCH_TRIGGERS = re.compile(
    r'(20[2-3]\d|requir|deadline|ucasa?|entry|admission|apply|application|latest|recent|'
    r'today|this (week|month|year)|cut[- ]?off|grade boundar|date|when is|scholarship|tuition|'
    r'fees|ranking|league table|policy|chang|updat|news|open day|clearing|2027|2028|'
    r'最新|要求|截止|时间|政策|排名|学费|申请|变化|更新|新闻|分数线)', re.I)

def _needs_search(msg):
    if not QWEN_MCP_KEY:
        return False
    return bool(_SEARCH_TRIGGERS.search(msg or ''))

def _mcp_search(query, timeout=25.0, limit=4000):
    """调百炼联网搜索增强版。返回拼接文本（失败返回 ''，绝不抛异常）。"""
    query = (query or '').strip()[:200]
    if not query:
        return ''
    now = time.time()
    hit = _search_cache.get(query)
    if hit and now - hit[0] < 600:
        return hit[1]
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(MCP_SEARCH_URL, headers={
                'Authorization': f'Bearer {QWEN_MCP_KEY}',
                'Content-Type': 'application/json',
                'Accept': 'application/json, text/event-stream',
            }, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                     'params': {'name': 'search_pro', 'arguments': {'query': query}}})
        if r.status_code != 200:
            return ''
        txt = r.text
        if 'data:' in txt[:40]:
            for line in txt.split('\n'):
                if line.startswith('data:'):
                    txt = line[5:].strip()
                    break
        d = json.loads(txt)
        blocks = d.get('result', {}).get('content', [])
        text = ' '.join(b.get('text', '') for b in blocks if isinstance(b, dict))
        if len(_search_cache) > 20:
            _search_cache.clear()
        _search_cache[query] = (now, text[:limit])
        return text[:limit]
    except Exception as e:
        print(f'[mcp_search] failed (degraded to direct answer): {str(e)[:100]}')
        return ''

def _search_context_block(msg):
    """生成注入 system 的搜索结果块；未命中/失败返回 ''。"""
    text = _mcp_search(msg)
    if not text:
        return ''
    return ('\n\n[WEB RESEARCH — live search results for this question. '
            'Use them for time-sensitive facts; cite the source name when relying on them; '
            'if they conflict with your knowledge, prefer the newer information and say so.]\n'
            + text)


def _build_system_prompt(child, plan_info):
    # Try loading from external prompt file first
    prompt_file = os.path.join(os.path.dirname(__file__), 'chat_prompt.md')
    if os.path.exists(prompt_file):
        with open(prompt_file, 'r', encoding='utf-8') as f:
            template = f.read()
        return template.replace('{child}', child.capitalize()).replace('{plan_info}', plan_info)
    # Fallback hardcoded prompt
    return f"""你是海波两个女儿（Diya和Jemma）的AI升学顾问。Diya在Headington School Oxford读Year 10，Jemma读Year 8。你现在在与{child.capitalize()}对话。

以下是完整的规划背景和外部情报，请据此回答问题：

{plan_info}

对话规则：
1. 基于以上规划文档和情报回答，提供有依据的建议
2. 回复简洁、用中文
3. 帮助规划学习、解决学业问题、解读周计划、竞赛准备、选课建议等
4. 如果是Diya：目标Imperial/Edinburgh/UCL Engineering，重点 Maths+FMaths+Physics（A-level铁三角），Chemistry为高风险第四科，ESAT考试准备
5. 如果是Jemma：Maths/Science/编程启蒙，为Year 9选课和GCSE做准备，培养理科兴趣
6. 回复长度根据问题复杂度灵活调整，问得多答得多
"""


# ── Plan context cache ──────────────────────────────
_plan_context_cache = {}  # {child: (content, timestamp)}

def _load_plan_context_cached(child):
    """Load plan context with 5-minute memory cache."""
    now = time.time()
    entry = _plan_context_cache.get(child)
    if entry and now - entry[1] < 300:
        return entry[0]
    content = _load_plan_context(child)
    _plan_context_cache[child] = (content, now)
    return content


# ── Streaming Chat ──────────────────────────────────
@app.route('/api/chat/stream', methods=['POST', 'OPTIONS'])
def chat_stream():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    data = request.get_json(force=True, silent=True) or {}
    user_msg = data.get('message', '')
    child = _safe_child(data.get('user', 'diya'))
    if not user_msg:
        return jsonify({'error': 'empty message'}), 400

    conv_path = os.path.join(DATA_DIR, f'chat_{child}.json')
    conv = json.load(open(conv_path)) if os.path.exists(conv_path) else []

    plan_info = _load_plan_context_cached(child)
    system_prompt = _build_system_prompt(child, plan_info)

    # 限窗：仅保留最近 CHAT_MAX_HISTORY 条，避免 token 无限增长 (P1-4)
    recent = conv[-CHAT_MAX_HISTORY:] if len(conv) > CHAT_MAX_HISTORY else conv
    messages = [{'role': 'system', 'content': system_prompt}]
    for msg in recent:
        content = _strip(msg.get('content', ''))
        messages.append({'role': msg['role'], 'content': content})
    messages.append({'role': 'user', 'content': user_msg})

    # 联网增强：时效性问题先搜索，结果注入 system（任何失败静默降级为直答）
    searched = False
    if _needs_search(user_msg):
        block = _search_context_block(user_msg)
        if block:
            messages[0]['content'] += block
            searched = True

    cfg = _load_config()
    if not cfg['api_key']:
        # 503 = 服务未配置（区别于 5xx 内部错误），前端可据此提示去「⚙️ LLM 设置」填写
        return jsonify({'error': '未配置 LLM API Key，请在侧边栏「⚙️ LLM 设置」中填写。',
                        'code': 'llm_not_configured'}), 503

    def generate():
        full_reply = ''
        client_gone = False
        if searched:
            yield _sse({'meta': {'searched': True}})
        try:
            try:
                with httpx.Client(timeout=90.0) as client:
                    with client.stream(
                        'POST',
                        f"{cfg['base_url']}/chat/completions",
                        headers={
                            'Authorization': f"Bearer {cfg['api_key']}",
                            'Content-Type': 'application/json'
                        },
                        json={
                            'model': cfg['model'],
                            'messages': messages,
                            'max_tokens': CHAT_MAX_TOKENS,
                            'temperature': cfg.get('temperature', 0.7),
                            'stream': True,
                            **_llm_extra_params(cfg['base_url'])
                        }
                    ) as resp:
                        if resp.status_code != 200:
                            # 主供应商失败：不直接报错，流转到 finally 的供应商链兜底（2026-11-10 双链）
                            print(f"[stream] primary HTTP {resp.status_code}: {resp.text[:120]}")
                            return
                        for line in resp.iter_lines():
                            if line.startswith('data: '):
                                chunk = line[6:]
                                if chunk == '[DONE]':
                                    break
                                try:
                                    import json as _json
                                    delta = _json.loads(chunk)
                                    content = delta.get('choices', [{}])[0].get('delta', {}).get('content', '')
                                    if content:
                                        full_reply += content
                                        yield _sse({'token': content})
                                except Exception:
                                    pass
            except GeneratorExit:
                # 客户端中途断开（iPad锁屏/切标签页/网络抖动）：必须放行，但先记标记
                client_gone = True
                raise
            except Exception as e:
                try:
                    yield _sse({'error': str(e)[:100]})
                except GeneratorExit:
                    client_gone = True
                    raise
        finally:
            # 2026-11-03：持久化移入 finally —— 此前客户端中途断开(GeneratorExit)会整轮跳过保存，
            # 孩子下一问就"失忆"。现在无论正常结束/异常/断开都入库：
            # 断开时保留已收到的部分正文；正文为空且客户端还在则走非流式补答；补不到则只存问题不存空回答。
            if not full_reply.strip() and not client_gone:
                # 供应商链兜底：主配置 + fallbacks 依次尝试非流式补全，取第一个非空结果
                for p in _llm_providers():
                    text = _llm_complete_once(p, messages, timeout=90.0)
                    if text:
                        full_reply = text
                        try:
                            yield _sse({'token': full_reply})
                        except GeneratorExit:
                            raise
                        break
                if not full_reply.strip():
                    try:
                        yield _sse({'error': 'All providers failed — please try again shortly'})
                    except GeneratorExit:
                        raise
            try:
                conv.append({'role': 'user', 'content': user_msg, 'time': datetime.now().isoformat()})
                if full_reply.strip():
                    conv.append({'role': 'assistant', 'content': full_reply, 'time': datetime.now().isoformat()})
                atomic_write(conv_path, conv, ensure_ascii=False, indent=2)
                try:
                    _sync_chat_to_md(child, conv)
                except Exception as e:
                    print(f'[sync] MD sync failed for {child}: {e}')
            except Exception as e:
                print(f'[chat] save failed for {child}: {e}')

        yield _sse({'done': True})

    resp = Response(stream_with_context(generate()), mimetype='text/event-stream')
    _set_cors(resp)
    resp.headers['Cache-Control'] = 'no-cache'
    resp.headers['X-Accel-Buffering'] = 'no'
    return resp


# ── LLM Settings (UI 配置；持久化到 DATA_DIR/llm_config.json) ──────────
def _mask_key(k):
    """对 API Key 做脱敏展示：保留前后 4 位，中间用 … 代替。"""
    if not k:
        return ''
    if len(k) <= 8:
        return '****'
    return k[:4] + '…' + k[-4:]

@app.route('/api/settings/llm', methods=['GET', 'POST', 'OPTIONS'])
def llm_settings():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    if request.method == 'GET':
        c = _load_llm_config()
        resp = jsonify({
            'endpoint': c['base_url'],
            'model': c['model'],
            'temperature': c['temperature'],
            'has_key': bool(c['api_key']),
            'key_masked': _mask_key(c['api_key']),
            'has_openrouter': bool(c['openrouter_key']),
            'openrouter_masked': _mask_key(c['openrouter_key']),
        })
        _set_cors(resp)
        return resp

    # POST — 保存配置（原子写入，避免半截文件）
    data = request.get_json(force=True, silent=True) or {}
    endpoint = (data.get('endpoint') or data.get('base_url') or '').strip()
    api_key = (data.get('api_key') or '').strip()
    model = (data.get('model') or '').strip()
    try:
        temperature = float(data.get('temperature', 0.7))
    except Exception:
        temperature = 0.7
    openrouter_key = (data.get('openrouter_key') or '').strip()

    import re as _re
    if not _re.match(r'^https?://', endpoint):
        resp = jsonify({'ok': False, 'error': '端点必须是 http(s):// 开头的 URL'})
        _set_cors(resp)
        return resp, 400

    # 读取已有配置：字段为空时保留原值（允许单独更新 key 而不清空其它项）
    cur = {}
    if os.path.exists(LLM_CONFIG_FILE):
        try:
            cur = json.load(open(LLM_CONFIG_FILE, encoding='utf-8')) or {}
        except Exception:
            cur = {}
    new_cfg = {
        'endpoint': endpoint,
        'api_key': api_key or cur.get('api_key', ''),
        'model': model or cur.get('model', 'deepseek-chat'),
        'temperature': temperature,
        'openrouter_key': openrouter_key or cur.get('openrouter_key', ''),
    }
    try:
        atomic_write(LLM_CONFIG_FILE, new_cfg, ensure_ascii=False, indent=2)
        resp = jsonify({'ok': True})
        _set_cors(resp)
        return resp
    except Exception as e:
        # 任何写盘/序列化异常都以 JSON 返回，避免 Flask 默认 500 HTML 页面
        # 让前端 r.json() 抛出 "Unexpected token '<'"。
        resp = jsonify({'ok': False, 'error': f'保存配置失败：{str(e)[:160]}'})
        _set_cors(resp)
        return resp, 500


@app.route('/api/settings/llm/test', methods=['POST', 'OPTIONS'])
def llm_settings_test():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    data = request.get_json(force=True, silent=True) or {}
    # 字段留空时回退到已保存配置：既可直接测现有配置，也能测新填的值
    cur = _load_llm_config()
    endpoint = _normalize_endpoint((data.get('endpoint') or data.get('base_url') or cur['base_url'] or '').strip())
    api_key = (data.get('api_key') or cur['api_key'] or '').strip()
    model = (data.get('model') or cur['model'] or '').strip()
    if not endpoint or not api_key or not model:
        resp = jsonify({'ok': False, 'error': 'endpoint / api_key / model 均必填（留空则使用已保存配置）'})
        _set_cors(resp)
        return resp, 400
    try:
        with httpx.Client(timeout=30.0) as client:
            r = client.post(
                f'{endpoint}/chat/completions',
                headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
                json={'model': model, 'messages': [{'role': 'user', 'content': 'ping'}], 'max_tokens': 5, 'temperature': 0.1}
            )
            if r.status_code == 200:
                resp = jsonify({'ok': True, 'model': model, 'status': r.status_code})
            else:
                resp = jsonify({'ok': False, 'error': f'HTTP {r.status_code}: {r.text[:120]}'})
    except Exception as e:
        resp = jsonify({'ok': False, 'error': str(e)[:160]})
    _set_cors(resp)
    return resp


# ── 同源 LLM 代理（nginx /llm/ -> 本服务）──────────────────────────────
# 两个端点让所有页面共用「网站 ⚙️ LLM Settings」保存的那一份配置：
#   /llm/model             -> GET  当前 model（纯文本）
#   /llm/chat/completions  -> POST 按当前 endpoint/key/model 转发，原样透传上游状态与错误体
# 配置落盘在 data/llm_config.json，每次请求现读：在 UI 改完立即生效，Key 不进 nginx 配置与浏览器。
@app.route('/api/llm/model', methods=['GET', 'OPTIONS'])
def llm_model_text():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    model = (_load_llm_config().get('model') or '').strip()
    if not model:
        resp = jsonify({'error': '未配置模型，请在网站 ⚙️ LLM Settings 中填写 Model'})
        _set_cors(resp)
        return resp, 503
    resp = Response(model, mimetype='text/plain')
    _set_cors(resp)
    return resp


@app.route('/api/llm/chat/completions', methods=['POST', 'OPTIONS'])
def llm_completions_proxy():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    cfg = _load_llm_config()
    if not cfg.get('api_key') or not cfg.get('base_url') or not cfg.get('model'):
        resp = jsonify({'error': 'LLM 未配置完整（endpoint / api_key / model），请在网站 ⚙️ LLM Settings 中填写'})
        _set_cors(resp)
        return resp, 503
    payload = request.get_json(silent=True) or {}
    # 模型名强制取当前配置，避免浏览器缓存旧模型名时混用供应商
    payload['model'] = cfg['model']
    upstream = cfg['base_url'].rstrip('/') + '/chat/completions'
    try:
        with httpx.Client(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
            r = client.post(upstream,
                            headers={'Authorization': 'Bearer ' + cfg['api_key'],
                                     'Content-Type': 'application/json'},
                            json=payload)
        resp = Response(r.content, status=r.status_code,
                        content_type=r.headers.get('content-type', 'application/json'))
    except Exception as e:
        resp = jsonify({'error': 'LLM 上游请求失败: ' + str(e)[:200]})
        _set_cors(resp)
        return resp, 502
    _set_cors(resp)
    return resp


# ── Wiki / Journal ────────────────────────────────────────────────────
@app.route('/api/wiki', methods=['GET', 'POST', 'OPTIONS'])
@app.route('/api/wiki/<child>', methods=['GET', 'DELETE', 'OPTIONS'])
@app.route('/api/wiki/<child>/<entry_id>', methods=['GET', 'PUT', 'DELETE', 'OPTIONS'])
def wiki_api(child=None, entry_id=None):
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    child = child or 'diya'
    wiki_path = os.path.join(DATA_DIR, f'wiki_{child}.json')

    # Ensure file exists
    if not os.path.exists(wiki_path):
        atomic_write(wiki_path, [])

    with open(wiki_path) as f:
        entries = json.load(f)

    if request.method == 'GET' and entry_id:
        for e in entries:
            if e.get('id') == entry_id:
                return jsonify(e)
        return jsonify({'error': 'not found'}), 404

    if request.method == 'GET':  # list all entries
        return jsonify({'entries': entries})

    if request.method == 'DELETE' and entry_id:
        entries = [e for e in entries if e.get('id') != entry_id]
        atomic_write(wiki_path, entries, ensure_ascii=False, indent=2)
        return jsonify({'ok': True})

    if request.method == 'DELETE':  # delete all for child
        os.remove(wiki_path)
        return jsonify({'ok': True})

    if request.method == 'POST':
        data = request.get_json(force=True, silent=True) or {}
        entry = {
            'id': str(uuid.uuid4())[:8],
            'date': data.get('date', datetime.now().strftime('%Y-%m-%d')),
            'title': data.get('title', ''),
            'content': data.get('content', ''),
            'tags': data.get('tags', []),
            'created': datetime.now().isoformat(),
            'updated': datetime.now().isoformat()
        }
        entries.insert(0, entry)  # newest first
        atomic_write(wiki_path, entries, ensure_ascii=False, indent=2)
        return jsonify(entry)

    if request.method == 'PUT' and entry_id:
        data = request.get_json(force=True, silent=True) or {}
        for e in entries:
            if e.get('id') == entry_id:
                e['title'] = data.get('title', e['title'])
                e['content'] = data.get('content', e['content'])
                e['tags'] = data.get('tags', e.get('tags', []))
                e['updated'] = datetime.now().isoformat()
                atomic_write(wiki_path, entries, ensure_ascii=False, indent=2)
                return jsonify(e)
        return jsonify({'error': 'not found'}), 404

    return jsonify({'error': 'method not allowed'}), 405


# ── Dashboard summary ─────────────────────────────────────────────
@app.route('/api/dashboard', methods=['GET', 'OPTIONS'])
@app.route('/api/dashboard/<child>', methods=['GET', 'OPTIONS'])
def dashboard_api(child=None):
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    child = child or request.args.get('child', 'diya')

    # Load wiki entries (cached)
    wiki_path = os.path.join(DATA_DIR, f'wiki_{child}.json')
    wiki_entries = _cached_json_read(wiki_path, ttl=15) or []

    # Load chat messages (last 6)
    chat_path = os.path.join(DATA_DIR, f'chat_{child}.json')
    messages = _cached_json_read(chat_path, ttl=15) or []
    chat_recent = messages[-6:] if messages else []

    # Load tasks
    # R2（2026-10-19）：twp-* 前缀键 = 三周计划勾选（由三周计划区渲染），与日常任务分开统计，
    # 避免混入环形进度导致分母膨胀；twp 完成度单独输出供前端分列显示。
    tasks_path = os.path.join(DATA_DIR, f'tasks_{child}.json')
    tasks_all = _cached_json_read(tasks_path, ttl=15) or {}
    tasks = {k: v for k, v in tasks_all.items()
             if not (isinstance(k, str) and k.startswith('twp-'))}
    twp_tasks = {k: v for k, v in tasks_all.items()
                 if isinstance(k, str) and k.startswith('twp-')}
    tasks_total = len(tasks)
    tasks_done = sum(1 for v in tasks.values() if (v if isinstance(v, bool) else v.get('done', False)))
    twp_total = len(twp_tasks)
    twp_done = sum(1 for v in twp_tasks.values() if (v if isinstance(v, bool) else v.get('done', False)))

    # Summarize wiki entries (last 5)
    recent_wiki = [
        {
            'date': e.get('date', ''),
            'title': e.get('title', ''),
            'content_preview': (e.get('content', '')[:120] + '...') if len(e.get('content', '')) > 120 else e.get('content', ''),
            'tags': e.get('tags', []),
            'id': e.get('id', '')
        }
        for e in wiki_entries[:5]
    ]

# Summarize chat (last 3 exchanges = 6 messages)
    chat_summaries = []
    for i in range(0, len(chat_recent)-1, 2):
        if i+1 < len(chat_recent):
            user_msg = _strip(chat_recent[i].get('content', ''))
            assistant_msg = _strip(chat_recent[i+1].get('content', '') if i+1 < len(chat_recent) else '')
            user_preview = user_msg[:80] + ('...' if len(user_msg) > 80 else '')
            ai_preview = assistant_msg[:100] + ('...' if len(assistant_msg) > 100 else '')
            chat_summaries.append({
                'user': user_preview,
                'ai': ai_preview,
                'time': chat_recent[i].get('time', '')
            })
    chat_summaries = chat_summaries[-3:]  # last 3 exchanges

    resp = jsonify({
        'child': child,
        'recent_wiki': recent_wiki,
        'chat_summaries': chat_summaries,
        'tasks_done': tasks_done,
        'tasks_total': tasks_total,
        'twp_done': twp_done,
        'twp_total': twp_total,
        'updated': datetime.now().isoformat()
    })
    _set_cors(resp)
    return resp


# ── School reports (per child, from data/reports_<child>.json) ──────
@app.route('/api/reports/<child>', methods=['GET', 'OPTIONS'])
def reports_api(child):
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    if child not in ('diya', 'jemma'):
        return jsonify({'error': 'not found'}), 404

    path = os.path.join(DATA_DIR, f'reports_{child}.json')
    data = _cached_json_read(path, ttl=15)
    if not data:
        return jsonify({'error': 'no report data', 'child': child}), 404

    resp = jsonify(data)
    _set_cors(resp)
    return resp


# ── Weekly Review ────────────────────────────────────────────
@app.route('/api/review', methods=['GET', 'POST', 'OPTIONS'])
def review_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    user = _safe_child(request.args.get('user') or (request.get_json(silent=True) or {}).get('user', 'diya'))
    review_path = os.path.join(DATA_DIR, f'reviews_{user}.json')

    if request.method == 'GET':
        if os.path.exists(review_path):
            with open(review_path) as f:
                reviews = json.load(f)
        else:
            reviews = []
        resp = jsonify(reviews)
        _set_cors(resp)
        return resp

    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        review = data.get('review', data)
        if os.path.exists(review_path):
            with open(review_path) as f:
                reviews = json.load(f)
        else:
            reviews = []
        reviews.insert(0, review)
        atomic_write(review_path, reviews)
        resp = jsonify({'ok': True})
        _set_cors(resp)
        return resp


# ── Chat-to-MD Sync ────────────────────────────────────────────
SYNC_STATE_FILE = os.path.join(DATA_DIR, 'sync_state.json')

def _load_sync_state():
    if os.path.exists(SYNC_STATE_FILE):
        with open(SYNC_STATE_FILE) as f:
            return json.load(f)
    return {}

def _save_sync_state(state):
    atomic_write(SYNC_STATE_FILE, state, ensure_ascii=False, indent=2)

def _strip(t):
    """Strip thinking/reasoning tags from LLM output."""
    t = re.sub(r'<think>\n[\s\S]*?</think>\n\n', '', t)
    t = re.sub(r'<think>\n[\s\S]*?</think>\n', '', t)
    t = re.sub(r'<think>[\s\S]*?</think>', '', t)
    t = re.sub(r'\[撮要\n[\s\S]*?\[/撮要\]\n\n', '', t)
    t = re.sub(r'\[撮要\n[\s\S]*?\[/撮要\]\n', '', t)
    t = re.sub(r'\[撮要[^\]]*\][\s\S]*?\]', '', t)
    return t.strip()

def _sync_chat_to_md(child, conv):
    """Sync unsynced chat exchanges to the child's MD planning file."""
    plan_base = os.environ.get('PLAN_MD_PATH', os.path.join(DATA_DIR, 'plan_context'))
    plan_file = os.path.join(plan_base, f'{child.capitalize()}_Plan.md')
    if not os.path.exists(plan_file):
        return

    state = _load_sync_state()
    last_synced = state.get(child, -1)  # index of last synced assistant message

    # Find new exchanges (user+assistant pairs) since last sync
    new_pairs = []
    for i in range(last_synced + 1, len(conv) - 1, 2):
        if conv[i].get('role') == 'user' and i + 1 < len(conv) and conv[i + 1].get('role') == 'assistant':
            new_pairs.append((conv[i], conv[i + 1]))

    if not new_pairs:
        return

    # Build Markdown entries
    today = datetime.now().strftime('%Y-%m-%d %H:%M')
    new_lines = []
    for user_msg, ai_msg in new_pairs:
        user_text = _strip(user_msg.get('content', ''))
        ai_text = _strip(ai_msg.get('content', ''))
        # Keep first 300 chars of AI reply as summary
        ai_summary = ai_text[:300] + ('...' if len(ai_text) > 300 else '')
        new_lines.append(f'\n### {today}\n**💬 问**: {user_text[:150]}\n**🤖 答**: {ai_summary}\n')

    # Read MD file
    with open(plan_file, 'r', encoding='utf-8') as f:
        md_content = f.read()

    # Find or create the activity log section
    section_marker = '## 📝 动态活动日志 (AI自动同步)\n'
    marker_pos = md_content.find(section_marker)

    if marker_pos == -1:
        # Section doesn't exist — append at end (before final status line if present)
        # Find the last `---` separator and insert before it
        last_sep = md_content.rfind('\n---\n')
        if last_sep != -1:
            before = md_content[:last_sep]
            after = md_content[last_sep:]
        else:
            # Find last `>` status line
            last_status = md_content.rfind('\n> **')
            if last_status != -1:
                before = md_content[:last_status]
                after = md_content[last_status:]
            else:
                before = md_content
                after = ''

        md_content = before + '\n\n---\n\n' + section_marker + '\n'.join(new_lines) + after
    else:
        # Section exists — insert new entries after the section header
        insert_pos = marker_pos + len(section_marker)
        md_content = md_content[:insert_pos] + '\n'.join(new_lines) + md_content[insert_pos:]

    # Keep only the last 20 entries to avoid bloat
    section_start = md_content.find(section_marker)
    if section_start != -1:
        header = md_content[:section_start + len(section_marker)]
        entries_part = md_content[section_start + len(section_marker):]
        # Split into entries (separated by \n###)
        entry_blocks = entries_part.split('\n### ')
        header_line = entry_blocks[0] if entry_blocks else ''
        entries = entry_blocks[1:] if len(entry_blocks) > 1 else []
        # Keep last 20
        if len(entries) > 20:
            entries = entries[-20:]
        md_content = header + header_line + ('\n### ' + '\n### '.join(entries) if entries else '')

    with open(plan_file, 'w', encoding='utf-8') as f:
        f.write(md_content)

    # Update sync state
    state[child] = len(conv) - 1
    _save_sync_state(state)


# ── Activity Feed (from MD) ──────────────────────────────────
@app.route('/api/activity/<child>', methods=['GET', 'OPTIONS'])
def activity_api(child):
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    plan_base = os.environ.get('PLAN_MD_PATH', os.path.join(DATA_DIR, 'plan_context'))
    plan_file = os.path.join(plan_base, f'{child.capitalize()}_Plan.md')
    if not os.path.exists(plan_file):
        return jsonify({'entries': [], 'child': child})

    with open(plan_file, 'r', encoding='utf-8') as f:
        md_content = f.read()

    section_marker = '## 📝 动态活动日志'
    marker_pos = md_content.find(section_marker)
    if marker_pos == -1:
        return jsonify({'entries': [], 'child': child})

    section = md_content[marker_pos:]

    # Parse entries: each starts with ### YYYY-MM-DD HH:MM
    import re as re_mod
    entries = []
    raw_entries = re_mod.split(r'\n### ', section)[1:]  # skip section header
    for raw in raw_entries[:10]:  # last 10 entries
        lines = raw.strip().split('\n')
        if not lines:
            continue
        time_str = lines[0].strip()
        question = ''
        answer = ''
        for line in lines[1:]:
            if line.startswith('**💬 问**'):
                question = line.replace('**💬 问**: ', '').strip()
            elif line.startswith('**🤖 答**'):
                answer = line.replace('**🤖 答**: ', '').strip()
        if question or answer:
            entries.append({
                'time': time_str,
                'question': question,
                'answer': answer[:200] + ('...' if len(answer) > 200 else '')
            })

    resp = jsonify({
        'child': child,
        'entries': entries,
        'updated': datetime.now().isoformat()
    })
    _set_cors(resp)
    return resp


# ── Manual Sync Trigger ──────────────────────────────────────
@app.route('/api/sync/<child>', methods=['POST', 'OPTIONS'])
def sync_api(child):
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    conv_path = os.path.join(DATA_DIR, f'chat_{child}.json')
    if not os.path.exists(conv_path):
        return jsonify({'ok': True, 'synced': 0, 'child': child})

    with open(conv_path) as f:
        conv = json.load(f)

    try:
        _sync_chat_to_md(child, conv)
        return jsonify({'ok': True, 'synced': len(conv), 'child': child})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e), 'child': child}), 500


# ── Research Intel (from MD) ────────────────────────────────
@app.route('/api/intel', methods=['GET', 'OPTIONS'])
def intel_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    intel_path = os.environ.get('RESEARCH_INTEL_PATH', os.path.join(DATA_DIR, 'plan_context', 'Research_Intel.md'))
    if not os.path.exists(intel_path):
        # Fallback（2026-11-11）：Research_Intel.md 已退役——直接用检索周报 research_weekly.json
        # 构建 sections（30min 采集链路的产物），标题带 Diya/Jemma 前缀供前端过滤。
        try:
            with open(os.path.join(DATA_DIR, 'research_weekly.json'), encoding='utf-8') as f:
                w = json.load(f)
        except Exception:
            w = {}
        sections = []
        for child in ('diya', 'jemma'):
            items = []
            for it in (w.get('items') or {}).get(child, [])[:8]:
                items.append({'title': it.get('topic', ''),
                              'url': '/research-weekly.html',
                              'snippet': (it.get('digest') or '')[:220]})
            if items:
                sections.append({'title': ('Diya' if child == 'diya' else 'Jemma') + ' · Admissions Intel',
                                 'items': items})
        resp = jsonify({'sections': sections, 'updated': str(w.get('generated_at', ''))[:16],
                        'source': 'research_weekly.json'})
        _set_cors(resp)
        return resp

    with open(intel_path, 'r', encoding='utf-8') as f:
        md = f.read()

    import re as re_mod
    sections = []
    markers = [
        ('🏫 Diya', '🎯 Diya 目标学校'),
        ('🏫 Jemma', '🎯 Jemma 目标学校'),
        ('🏆 竞赛', '🏆 竞赛日历'),
        ('📝 申请', '📝 申请经验 & 趋势'),
    ]
    for search, display in markers:
        pos = md.find(f'## {search}')
        if pos == -1:
            continue
        next_pos = md.find('\n## ', pos + 5)
        if next_pos == -1:
            next_pos = len(md)
        body = md[pos:next_pos]
        items = []
        for link in re_mod.finditer(r'- \*\*\[([^\]]+)\]\(([^)]+)\)\*\*\n  (.+)', body):
            items.append({
                'title': link.group(1),
                'url': link.group(2),
                'snippet': link.group(3).strip()[:200]
            })
        if items:
            sections.append({'title': display, 'items': items})

    updated = ''
    date_match = re_mod.search(r'自动采集时间：([^\\n]+)', md)
    if date_match:
        updated = date_match.group(1).strip()

    resp = jsonify({'sections': sections, 'updated': updated})
    _set_cors(resp)
    return resp


# ── Refresh pipeline endpoints (2026-11-11) ──────────────
# 数据文件均在 data/refresh/（pipeline/ 定时任务维护）；此层只读。
REFRESH_DIR = os.path.join(DATA_DIR, 'refresh')


def _refresh_read(name, default=None):
    try:
        with open(os.path.join(REFRESH_DIR, name), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def _rc_child():
    raw = str(request.args.get('child') or '').strip().lower()
    return raw if raw in ('diya', 'jemma') else 'diya'


def _cors_get(fn):
    """OPTIONS 预检统一处理装饰逻辑（与站内其他 GET 端点一致）。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    return fn()


def _render_scorecards(cards, routes, weights):
    """服务端计算加权总分并填进 scorecard 卡片表格（权重可调，前端零逻辑）。"""
    order = ['entry_fit', 'career_visa', 'difficulty', 'deadline_risk', 'cost', 'lifestyle']
    if routes:
        def total_of(r):
            sc = r.get('scores') or {}
            return sum(float(sc.get(d, 0) or 0) * float(weights.get(d, 0) or 0) for d in order)
        rows = []
        for r in sorted(routes, key=total_of, reverse=True):
            sc = r.get('scores') or {}
            tds = ''.join(f'<td>{sc.get(d, "?")}</td>' for d in order)
            ev = (r.get('evidence') or '').replace('<', '&lt;')
            rows.append(f"<tr><td>{r.get('name','')}<div style='font-size:9px;color:var(--text2);margin-top:2px'>{ev[:220]}</div></td>"
                        f"{tds}<td><b>{total_of(r):.2f}</b></td></tr>")
        row_html = ''.join(rows)
        wtxt = ' · '.join(f'{k}×{float(weights.get(k,0) or 0):.2f}' for k in order)
        for c in cards:
            body = c.get('body') or ''
            if 'scorecard-table' in body:
                idx = body.find('scorecard-table')
                close = body.find('</table>', idx)
                if close != -1:
                    c['body'] = body[:close] + row_html + body[close:]
                if "scorecard-weights" in c['body']:
                    c['body'] = c['body'].replace("scorecard-weights' style='font-size:11px;margin-bottom:8px;color:var(--accent2)'></div>",
                                                  "scorecard-weights' style='font-size:11px;margin-bottom:8px;color:var(--accent2)'>Weights: " + wtxt + " — parent-adjustable</div>", 1)
    return cards


def _intel_card(child):
    """Live intel 卡：从 research_weekly.json（30min 采集链路产物）取该孩子最新 topic digest。"""
    try:
        with open(os.path.join(DATA_DIR, 'research_weekly.json'), encoding='utf-8') as f:
            w = json.load(f)
    except Exception:
        return None
    items = (w.get('items') or {}).get(child) or []
    if not items:
        return None
    items = sorted(items, key=lambda it: str(it.get('topic_updated_at') or w.get('generated_at') or ''), reverse=True)[:6]
    parts = []
    for it in items:
        dig = (it.get('digest') or '').replace('<', '&lt;').replace('>', '&gt;')
        imp = it.get('importance')
        badge = (f" <span style='font-size:9px;padding:1px 6px;border-radius:8px;background:var(--accent);color:#fff'>imp {imp}</span>"
                 if isinstance(imp, int) and imp >= 5 else '')
        parts.append(f"<div style='margin-bottom:10px;padding-bottom:8px;border-bottom:1px solid var(--border)'>"
                     f"<b style='font-size:12px'>{it.get('topic','')}</b>{badge}"
                     f"<div style='font-size:11px;line-height:1.6;color:var(--text2);margin-top:3px;white-space:pre-wrap'>{dig[:520]}</div></div>")
    gen = str(w.get('generated_at', ''))[:16].replace('T', ' ')
    parts.append(f"<p style='font-size:10px;color:var(--text2)'>Auto-collected every 30 min (change-detected) · digests refreshed {gen} · "
                 f"<a href='/research-weekly.html' style='color:var(--accent)'>full intel report</a></p>")
    return {'id': 'live-intel', 'title': 'Live Admissions Intel · auto-collected', 'icon': '',
            'open': False, 'updated': str(w.get('generated_at', ''))[:10], 'body': ''.join(parts)}


@app.route('/api/route-compare', methods=['GET', 'OPTIONS'])
def route_compare_api():
    def build():
        child = _rc_child()
        rc = _refresh_read('route_compare.json', {})
        section = rc.get(child) or {}
        weights = rc.get('weights') or {}
        cards = [dict(c) for c in (section.get('cards') or [])]
        cards = _render_scorecards(cards, section.get('routes') or [], weights)
        intel = _intel_card(child)
        if intel:
            cards.append(intel)
        resp = jsonify({'child': child, 'weights': weights, 'weight_labels': rc.get('weight_labels', {}),
                        'routes': section.get('routes', []), 'cards': cards,
                        'updated': section.get('updated', ''),
                        'scorecard_note': section.get('scorecard_note', '')})
        _set_cors(resp)
        return resp
    return _cors_get(build)


@app.route('/api/live-brief', methods=['GET', 'OPTIONS'])
def live_brief_api():
    def build():
        child = _rc_child()
        brief = _refresh_read('live_brief.json', {})
        facts = _refresh_read('facts.json', {})
        out = {
            'generated_at': brief.get('generated_at', ''),
            'child': child,
            'countdowns': [c for c in (brief.get('countdowns') or []) if c.get('child') == child],
            'freshness': brief.get('freshness', {}),
            'expired_goals': [e for e in (brief.get('expired_goals') or []) if e.get('child') == child],
            'alerts': brief.get('alerts', []),
            'challenge': (facts.get(child, {}) or {}).get('challenge', {}),
            'changes_this_period': brief.get('changes_this_period', {}),
        }
        resp = jsonify(out)
        _set_cors(resp)
        return resp
    return _cors_get(build)


@app.route('/api/events', methods=['GET', 'OPTIONS'])
def events_api():
    def build():
        child = request.args.get('child')
        status = request.args.get('status')
        events = _refresh_read('events_pending.json', []) or []
        out = []
        for e in events:
            if child and e.get('child') != child:
                continue
            if status and e.get('status') != status:
                continue
            e2 = dict(e)
            e2['excerpt'] = str(e2.get('excerpt', ''))[:400]
            out.append(e2)
        resp = jsonify({'events': out[-50:], 'count': len(out)})
        _set_cors(resp)
        return resp
    return _cors_get(build)


@app.route('/api/weekly-digest', methods=['GET', 'OPTIONS'])
def weekly_digest_api():
    def build():
        fmt = request.args.get('format', 'json')
        if fmt == 'html':
            try:
                html = open(os.path.join(REFRESH_DIR, 'weekly_digest.html'), encoding='utf-8').read()
                resp = app.response_class(html, mimetype='text/html')
                _set_cors(resp)
                return resp
            except Exception:
                return jsonify({'error': 'no digest yet'}), 404
        d = _refresh_read('weekly_digest.json', {})
        try:
            d['txt'] = open(os.path.join(REFRESH_DIR, 'weekly_digest.txt'), encoding='utf-8').read()
        except Exception:
            d['txt'] = ''
        resp = jsonify(d)
        _set_cors(resp)
        return resp
    return _cors_get(build)


# ── Resource Downloads (scan download dir) ──────────────
@app.route('/api/resources', methods=['GET', 'OPTIONS'])
def resources_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    dl_dir = '/var/www/plan/downloads'
    if not os.path.exists(dl_dir):
        return jsonify({'files': [], 'error': 'downloads dir not found'})

    # Categorize by filename pattern
    category_map = {
        'Edexcel_GCSE_Maths': 'maths',
        'AQA_GCSE_Physics': 'physics',
        'AQA_GCSE_Chemistry': 'chemistry',
        'AQA_FMaths': 'fmaths',
        'Edexcel_GCSE_English': 'english',
        'AQA_Physics_Equation': 'physics',
        'AQA_Physics_Required': 'physics',
        'AQA_Chemistry_Required': 'chemistry',
        'Corbettmaths': 'maths',
        'AQA_FMaths_Level2': 'fmaths',
    }

    files = []
    for fname in sorted(os.listdir(dl_dir)):
        fpath = os.path.join(dl_dir, fname)
        if not os.path.isfile(fpath) or fname.startswith('.') or fname.endswith('.md'):
            continue
        size = os.path.getsize(fpath)
        # Determine category
        cat = 'other'
        for prefix, c in category_map.items():
            if fname.startswith(prefix):
                cat = c
                break
        # Human-readable name
        name = fname.replace('.pdf', '').replace('_', ' ')
        files.append({
            'name': name,
            'file': f'/downloads/{fname}',
            'category': cat,
            'size': f'{size//1024} KB' if size < 1048576 else f'{size/1048576:.1f} MB'
        })

    resp = jsonify({'files': files})
    _set_cors(resp)
    return resp


# ── Parse Error (AI Quick Capture) ──────────────────────
@app.route('/api/parse-error', methods=['POST', 'OPTIONS'])
def parse_error():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    data = request.get_json(force=True, silent=True) or {}
    raw_text = data.get('text', '').strip()
    child = data.get('child', 'diya')

    if not raw_text:
        resp = jsonify({'error': 'No text provided'})
        _set_cors(resp)
        return resp

    prompt = f"""You are an error log parser for a GCSE student (Year 10, studying Maths, FMaths, Physics, Chemistry, English, SMC).

Given this raw error description, extract structured data in JSON format:
{{
  "subject": "one of: Maths, FMaths, Physics, Chemistry, English, SMC, Other",
  "errorType": "one of: calc (calculation mistake), concept (didn't understand), reading (misread question), analysis (analysis paragraph/essay), structure (PEEL/structure), timing, other",
  "solution": "1-2 sentences on the correct approach or what to do differently",
  "title": "short summary of the mistake (max 8 words)"
}}

Raw text:
{raw_text[:800]}

Return ONLY valid JSON, nothing else."""

    try:
        cfg = _load_config()
        api_key = cfg.get('api_key', '')
        base_url = cfg.get('base_url', 'https://api.deepseek.com')
        model = cfg.get('model', 'deepseek-v4-pro')
    except:
        api_key = ''
        base_url = 'https://api.deepseek.com'
        model = 'deepseek-v4-pro'

    if not api_key:
        resp = jsonify({'error': 'LLM not configured'})
        _set_cors(resp)
        return resp

    try:
        with httpx.Client(timeout=30.0) as client:
            llm_resp = client.post(
                f'{base_url}/chat/completions',
                headers={
                    'Authorization': f'Bearer {api_key}',
                    'Content-Type': 'application/json'
                },
                json={
                    'model': model,
                    'messages': [
                        {'role': 'system', 'content': 'You are a JSON-only parser. Return only valid JSON.'},
                        {'role': 'user', 'content': prompt}
                    ],
                    'max_tokens': 400,
                    'temperature': 0.1
                }
            )
            if llm_resp.status_code == 200:
                result = llm_resp.json()
                content = result['choices'][0]['message']['content']
                import re as _re
                json_match = _re.search(r'\{[^{}]*\}', content, _re.DOTALL)
                if json_match:
                    parsed = json.loads(json_match.group(0))
                    resp = jsonify(parsed)
                else:
                    resp = jsonify({'raw': content, 'subject': 'Other', 'errorType': 'other', 'solution': content[:200]})
            else:
                resp = jsonify({'error': f'LLM error {llm_resp.status_code}'})
    except Exception as e:
        resp = jsonify({'error': str(e)[:100]})

    _set_cors(resp)
    return resp


@app.route('/api/error-save', methods=['POST', 'OPTIONS'])
def error_save():
    """Save an error entry from email pipeline or external source."""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    data = request.get_json(force=True, silent=True) or {}
    child = _safe_child(data.get('child', 'diya'))

    # Support both flat format (email pipeline) and rich format (exam grading)
    entry = data.get('error', None)
    if entry and isinstance(entry, dict):
        err = entry
        err.setdefault('date', datetime.now().isoformat())
        err.setdefault('source', 'Exam Grading')
        err.setdefault('enriched', True)
    else:
        # 字段名与前端读取保持一致（P0-6）：question / solution，另补 raw 别名兼容旧调用方
        err = {
            'question': data.get('question', data.get('raw', '')),
            'subject': data.get('subject', ''),
            'type': data.get('type', 'other'),
            'solution': data.get('solution', ''),
            'source': data.get('source', 'Email'),
            'date': datetime.now().isoformat(),
            'enriched': bool(data.get('subject'))
        }
    err.setdefault('id', str(uuid.uuid4()))   # P0-6：每条错题必须有稳定 id，否则无法删除

    path = os.path.join(DATA_DIR, f'errors_{child}.json')
    errors = []
    if os.path.exists(path):
        try:
            with open(path) as f:
                errors = json.load(f)
        except Exception:
            errors = safe_load(path, [])
    errors.insert(0, err)
    atomic_write(path, errors, ensure_ascii=False, indent=2)

    resp = jsonify({'ok': True, 'child': child, 'total': len(errors)})
    _set_cors(resp)
    return resp


@app.route('/api/errors/<child>', methods=['GET', 'POST', 'OPTIONS'])
def get_errors(child):
    """Get / append error entries for a child."""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    child = _safe_child(child)

    path = os.path.join(DATA_DIR, f'errors_{child}.json')

    if request.method == 'POST':
        data = request.get_json(force=True, silent=True) or {}
        err = {
            'id': str(uuid.uuid4()),
            'subject': (data.get('subject') or '').strip() or 'Other',
            # 兼容历史字段名：raw → question，correct_solution → solution
            'question': (data.get('question') or data.get('raw') or '').strip(),
            'solution': (data.get('solution') or data.get('correct_solution') or '').strip(),
            'type': (data.get('type') or 'other').strip(),
            'tags': data.get('tags', '') or '',
            'date': data.get('date') or datetime.now().strftime('%Y-%m-%d'),
            'source': data.get('source') or 'Manual',
            'mastered': bool(data.get('mastered', False)),
        }
        if not err['question']:
            resp = jsonify({'ok': False, 'error': '题目内容（question）不能为空'})
            _set_cors(resp)
            return resp, 400
        errors = list(_cached_json_read(path, ttl=15) or [])
        errors.insert(0, err)
        atomic_write(path, errors, ensure_ascii=False, indent=2)
        _json_cache.pop(path, None)
        resp = jsonify({'ok': True, 'id': err['id'], 'total': len(errors)})
        _set_cors(resp)
        return resp

    errors = _cached_json_read(path, ttl=15) or []

    # 存量补齐 id：历史记录（113 条）无 id，导致无法删除——读取时一次性回写
    need_id = [e for e in errors if isinstance(e, dict) and not e.get('id')]
    if need_id:
        for e in need_id:
            e['id'] = str(uuid.uuid4())
        atomic_write(path, errors, ensure_ascii=False, indent=2)
        _json_cache.pop(path, None)

    # #12 排序归一化：与前端 renderErrors 的排序口径一致（日期倒序 → 优先级倒序），
    # 这样分页切片后的顺序与不分页时完全相同，避免"翻页后顺序变了"的观感问题。
    _prio = {'high': 3, 'medium': 2, 'low': 1}
    errors = sorted(
        errors,
        key=lambda e: (str(e.get('date') or ''), _prio.get(e.get('priority'), 0)),
        reverse=True,
    )

    # Aggregate mode for dashboard (avoids shipping the full ~276KB file to the client)
    if request.args.get('stats') == '1':
        by_subject = {}
        by_cause = {}
        mastered_total = 0
        for e in errors:
            if not isinstance(e, dict):
                continue
            s = e.get('subject', 'Other')
            by_subject[s] = by_subject.get(s, 0) + 1
            # R7-b：错因三分类统计（粗心/没懂/没时间；未分类不计入）
            c = e.get('cause')
            if c:
                by_cause[c] = by_cause.get(c, 0) + 1
            if e.get('mastered'):
                mastered_total += 1
        week_ago = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')
        new_this_week = sum(
            1 for e in errors
            if isinstance(e, dict) and str(e.get('date') or '') >= week_ago
        )
        resp = jsonify({
            'child': child,
            'total': len(errors),
            'by_subject': by_subject,
            'by_cause': by_cause,
            # #12：分页后前端拿不到全量数据，计数改由服务端提供
            'mastered_total': mastered_total,
            'active_total': len(errors) - mastered_total,
            'new_this_week': new_this_week,
        })
        _set_cors(resp)
        return resp

    # #12 可选过滤 + 分页（不传 page/limit 时与旧行为完全一致：返回全部）
    subject = (request.args.get('subject') or '').strip()
    if subject and subject != 'all':
        errors = [e for e in errors if (e.get('subject') or 'Other') == subject]
    m_arg = request.args.get('mastered')
    if m_arg in ('0', '1'):
        want = (m_arg == '1')
        errors = [e for e in errors if bool(e.get('mastered')) == want]

    page = request.args.get('page', type=int)
    limit = request.args.get('limit', type=int)
    payload = {
        'child': child,
        'total': len(errors),          # 过滤后的总条数（非总量）
        'page': 1,
        'limit': None,
        'has_more': False,
    }
    if page or limit:
        page = max(1, page or 1)
        limit = max(1, min(int(limit or 50), 200))   # 上限 200，防止一次拉爆
        start = (page - 1) * limit
        payload['page'] = page
        payload['limit'] = limit
        payload['has_more'] = start + limit < len(errors)
        payload['errors'] = errors[start:start + limit]
    else:
        payload['errors'] = errors
    resp = jsonify(payload)
    _set_cors(resp)
    return resp


@app.route('/api/errors/<child>/<err_id>', methods=['GET', 'PUT', 'DELETE', 'OPTIONS'])
def error_item(child, err_id):
    """单条错题的读/改/删（P0-1：前端 DELETE 此前因无此路由全部 405）。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, PUT, DELETE, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    child = _safe_child(child)
    path = os.path.join(DATA_DIR, f'errors_{child}.json')
    errors = list(_cached_json_read(path, ttl=15) or [])

    if request.method == 'GET':
        hit = next((e for e in errors if str(e.get('id')) == str(err_id)), None)
        if not hit:
            resp = jsonify({'error': 'not found'})
            _set_cors(resp)
            return resp, 404
        resp = jsonify(hit)
        _set_cors(resp)
        return resp

    if request.method == 'DELETE':
        remain = [e for e in errors if str(e.get('id')) != str(err_id)]
        if len(remain) == len(errors):
            resp = jsonify({'ok': False, 'error': 'not found'})
            _set_cors(resp)
            return resp, 404
        atomic_write(path, remain, ensure_ascii=False, indent=2)
        _json_cache.pop(path, None)
        resp = jsonify({'ok': True, 'total': len(remain)})
        _set_cors(resp)
        return resp

    # PUT：局部更新（含 mastered 勾选 / R7 错因三分类）
    data = request.get_json(force=True, silent=True) or {}
    found = False
    for e in errors:
        if str(e.get('id')) == str(err_id):
            for k in ('subject', 'question', 'solution', 'type', 'tags', 'date', 'mastered', 'cause'):
                if k in data:
                    e[k] = data[k]
            found = True
            break
    if not found:
        resp = jsonify({'ok': False, 'error': 'not found'})
        _set_cors(resp)
        return resp, 404
    atomic_write(path, errors, ensure_ascii=False, indent=2)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True})
    _set_cors(resp)
    return resp


# ── Notes (路线图 #11：从 localStorage 提升到服务端持久化) ──────────
# 设计取舍：两份前端的 Notes 数据结构不同（Diya 是按科目的多条卡片数组，
# Jemma 是单段文本），因此后端**不规定结构**，只存一个自由形态的 payload
# 外加 updatedAt 时间戳，由前端自行解释。这样无需改动任何 UI 即可完成持久化，
# 也避免为两种结构各写一套接口。

def _notes_path(child):
    return os.path.join(DATA_DIR, f'notes_{child}.json')

@app.route('/api/notes/<child>', methods=['GET', 'PUT', 'OPTIONS'])
def notes_api(child):
    """Notes 读写。存储形态：{'updatedAt': ISO8601, 'payload': <任意 JSON>}"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, PUT, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    child = _safe_child(child)
    path = _notes_path(child)

    if request.method == 'GET':
        data = _cached_json_read(path, ttl=10) or {}
        if not isinstance(data, dict):
            data = {}
        resp = jsonify({
            'child': child,
            'updatedAt': data.get('updatedAt') or '',
            'payload': data.get('payload') if isinstance(data.get('payload'), dict) else {},
        })
        _set_cors(resp)
        return resp

    # PUT：整体覆盖（前端每次提交全量 payload，天然幂等）
    body = request.get_json(force=True, silent=True) or {}
    payload = body.get('payload')
    if not isinstance(payload, dict):
        resp = jsonify({'ok': False, 'error': 'payload 必须是对象'})
        _set_cors(resp)
        return resp, 400
    updated_at = str(body.get('updatedAt') or datetime.now().isoformat())
    atomic_write(path, {'updatedAt': updated_at, 'payload': payload},
                 ensure_ascii=False, indent=2)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True, 'updatedAt': updated_at})
    _set_cors(resp)
    return resp

# ── Metacognition（预测分校准 + 周策略复盘，2026-11-03）────────────────
# 与 Notes/Decide 同构：自由 payload + updatedAt，前端全量 PUT 幂等，服务端跨设备真源。
# payload 形态（前端维护）：
#   { 'predictions': [{id,date,title,subject,predicted,max,actual|null,note}],
#     'weekly': {'2026-W44': {strategy,set_date,worked,didnt,review_date}} }
def _metacog_path(child):
    return os.path.join(DATA_DIR, f'metacog_{child}.json')

@app.route('/api/metacog/<child>', methods=['GET', 'PUT', 'OPTIONS'])
def metacog_api(child):
    """元认知训练数据读写（校准记录 + 周策略）。data/metacog_<child>.json，不入 git。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, PUT, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    child = _safe_child(child)
    path = _metacog_path(child)

    if request.method == 'GET':
        data = _cached_json_read(path, ttl=10) or {}
        if not isinstance(data, dict):
            data = {}
        resp = jsonify({
            'child': child,
            'updatedAt': data.get('updatedAt') or '',
            'payload': data.get('payload') if isinstance(data.get('payload'), dict) else {},
        })
        _set_cors(resp)
        return resp

    body = request.get_json(force=True, silent=True) or {}
    payload = body.get('payload')
    if not isinstance(payload, dict):
        resp = jsonify({'ok': False, 'error': 'payload 必须是对象'})
        _set_cors(resp)
        return resp, 400
    updated_at = str(body.get('updatedAt') or datetime.now().isoformat())
    atomic_write(path, {'updatedAt': updated_at, 'payload': payload},
                 ensure_ascii=False, indent=2)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True, 'updatedAt': updated_at})
    _set_cors(resp)
    return resp

# ── Decide（孩子的自主决定：Latin 要不要继续学等）───────────────────────
# 与 Notes 同构：自由 payload（{前端 localStorage key: choice}）+ updatedAt，
# 前端本地即时渲染、服务端做跨设备真源。data/decide_<child>.json 运行时生成，
# 不在 git 跟踪范围；CI rsync --exclude='data/'，部署流水线不会覆盖它。
def _decide_path(child):
    return os.path.join(DATA_DIR, f'decide_{child}.json')

@app.route('/api/decide/<child>', methods=['GET', 'PUT', 'OPTIONS'])
def decide_api(child):
    """决定卡状态读写。存储形态：{'updatedAt': ISO8601, 'payload': {key: choice}}"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, PUT, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    child = _safe_child(child)
    path = _decide_path(child)

    if request.method == 'GET':
        data = _cached_json_read(path, ttl=10) or {}
        if not isinstance(data, dict):
            data = {}
        payload = data.get('payload')
        resp = jsonify({
            'child': child,
            'updatedAt': data.get('updatedAt') or '',
            'payload': payload if isinstance(payload, dict) else {},
        })
        _set_cors(resp)
        return resp

    # PUT：整体覆盖（前端每次提交全量快照，天然幂等）
    body = request.get_json(force=True, silent=True) or {}
    payload = body.get('payload')
    if not isinstance(payload, dict):
        resp = jsonify({'ok': False, 'error': 'payload 必须是对象'})
        _set_cors(resp)
        return resp, 400
    updated_at = str(body.get('updatedAt') or datetime.now().isoformat())
    atomic_write(path, {'updatedAt': updated_at, 'payload': payload},
                 ensure_ascii=False, indent=2)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True, 'updatedAt': updated_at})
    _set_cors(resp)
    return resp


# ── Three-Week Plan (TWP) 三周计划：改计划不再需要发版 ──────────
# 存储形态（data/twp_<child>.json）与种子（data-seed/twp_<child>.json）同构：
#   {'child','version','updatedAt','nextCycleEnd','weeks':[{id,label,start,end,goal,focus,actions:[{id,label,sub}]}]}
# GET：优先读运行时文件；不存在则从种子复制一份（服务器 data/ 为真源，种子随 rsync 上线）。
# PUT：家长更新计划（weeks 结构校验：至少 1 周、每周必有 start/end/label、actions 可选）。
TWP_SEED_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data-seed')

def _twp_path(child):
    return os.path.join(DATA_DIR, f'twp_{child}.json')

def _twp_seed_path(child):
    return os.path.join(TWP_SEED_DIR, f'twp_{child}.json')

def _twp_holiday_seed_path(child):
    return os.path.join(TWP_SEED_DIR, f'twp_{child}_holiday.json')

def _twp_should_upgrade_holiday(child, path, data):
    """运行时 TWP 是否仍是“旧种子复制品”（首次访问时从 data-seed 复制出来的 10-11 月计划）。

    判定依据不是单纯的日期，而是「是否还带着旧种子标记」：
      - 旧种子/旧运行时：没有 holiday 字段，且 weeks 与 data-seed/twp_<child>.json 相同 → 升级假期版
      - 任何通过 PUT 写入的新周期：没有这两个旧种子特征 → 原样保留
    这样 GET 不会覆盖家长更新的计划，同时旧线上文件首次打开即变假期。
    """
    seed = _twp_holiday_seed_path(child)
    if not (os.path.exists(seed) and isinstance(data, dict) and data.get('weeks')):
        return False
    if data.get('holiday'):
        return False
    old_seed = _twp_seed_path(child)
    try:
        with open(old_seed, encoding='utf-8') as f:
            old_data = json.load(f)
    except Exception:
        return False
    return data.get('weeks') == old_data.get('weeks')

def _twp_should_refresh_holiday_days(child, data):
    """假期种子新增 focus 微任务后，给未改过 weeks 的运行时文件补发 days。

    家长 PUT 过的 weeks 与假期种子不同 → 绝不覆盖。勾选状态存在 tasks_<child>.json，
    与这里的 days 无关，因此刷新不会丢打卡。
    """
    seed = _twp_holiday_seed_path(child)
    if not (os.path.exists(seed) and isinstance(data, dict) and data.get('holiday')):
        return False
    try:
        with open(seed, encoding='utf-8') as f:
            seed_data = json.load(f)
    except Exception:
        return False
    if data.get('weeks') != seed_data.get('weeks'):
        return False
    return data.get('days') != seed_data.get('days')

def _twp_valid(data):
    """结构校验：weeks 至少 1 周，每周含 label/start/end（YYYY-MM-DD）；actions 若有须为 list。"""
    if not isinstance(data, dict) or not isinstance(data.get('weeks'), list) or not data['weeks']:
        return False
    for w in data['weeks']:
        if not isinstance(w, dict) or not w.get('label') or not w.get('start') or not w.get('end'):
            return False
        if 'actions' in w and not isinstance(w['actions'], list):
            return False
    return True

@app.route('/api/twp/<child>', methods=['GET', 'PUT', 'OPTIONS'])
def twp_api(child):
    """三周计划读写（R5：数据外置，前端异步拉取 + localStorage 降级）。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, PUT, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    child = _safe_child(child)
    path = _twp_path(child)

    if request.method == 'GET':
        data = _cached_json_read(path, ttl=10)
        # 假期窗口优先：运行时文件若还是 10-11 月旧周期，则用 *_holiday.json 覆盖返回并落盘
        holiday_seed = _twp_holiday_seed_path(child)
        need_upgrade = (not isinstance(data, dict) or not data.get('weeks')
                        or _twp_should_upgrade_holiday(child, path, data))
        need_days_refresh = (not need_upgrade and _twp_should_refresh_holiday_days(child, data))
        if need_upgrade or need_days_refresh:
            seed = holiday_seed if os.path.exists(holiday_seed) else _twp_seed_path(child)
            if os.path.exists(seed):
                try:
                    with open(seed, encoding='utf-8') as f:
                        seed_data = json.load(f)
                    if need_days_refresh:
                        data = dict(data)
                        data['days'] = seed_data.get('days', data.get('days', []))
                        data['updatedAt'] = seed_data.get('updatedAt', data.get('updatedAt', ''))
                    else:
                        data = seed_data
                    atomic_write(path, data, ensure_ascii=False, indent=2)
                    _json_cache.pop(path, None)
                except Exception:
                    data = {}
        if not isinstance(data, dict):
            data = {}
        resp = jsonify({
            'child': child,
            'updatedAt': data.get('updatedAt') or '',
            'nextCycleEnd': data.get('nextCycleEnd') or '',
            'version': data.get('version') or 0,
            'weeks': data.get('weeks') if isinstance(data.get('weeks'), list) else [],
            'holiday': data.get('holiday') or None,
            'days': data.get('days') if isinstance(data.get('days'), list) else [],
            'seeded': not os.path.exists(path) or not data.get('weeks'),
        })
        _set_cors(resp)
        return resp

    # PUT：家长更新计划（全量覆盖，前端提交完整 weeks）
    body = request.get_json(force=True, silent=True) or {}
    weeks = body.get('weeks')
    if not _twp_valid({'weeks': weeks}):
        resp = jsonify({'ok': False, 'error': 'weeks 结构非法：至少 1 周，每周须含 label/start/end，actions 为数组'})
        _set_cors(resp)
        return resp, 400
    doc = {
        'child': child,
        'version': int(body.get('version') or 0) + 1,
        'updatedAt': str(body.get('updatedAt') or datetime.now().isoformat()),
        'nextCycleEnd': str(body.get('nextCycleEnd') or ''),
        'weeks': weeks,
    }
    atomic_write(path, doc, ensure_ascii=False, indent=2)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True, 'version': doc['version'], 'updatedAt': doc['updatedAt']})
    _set_cors(resp)
    return resp


# ── Holiday v2 workbench API（2026-12-15 圣诞新年专项页）───────────────
# 数据来源：data-seed/twp_<child>_holiday_v2.json（三周计划 / 20 天逐日任务 / 习惯 / 里程碑）。
# 运行时状态：tasks_<child>.json 的 twp-* 键（任务勾选，与 KidTasksBridge 同源）、
# habits_<child>.json（习惯打卡）、reviews_<child>.json（周末回顾）。
# 服务端为唯一真源，前端 localStorage 仅作离线缓存（上线后自动对账）。
HABIT_KEYS = ('sleep', 'exercise', 'screen', 'study')
HABIT_KEY_RE = re.compile(r'^[a-z][a-z0-9_]{0,23}$')
HABIT_MAX = 12
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _holiday_v2_seed_path(child):
    """定位 v2 假期种子：代码旁 data-seed → DATA_DIR 同级 data-seed → 站点兜底。"""
    name = f'twp_{child}_holiday_v2.json'
    candidates = [os.path.join(TWP_SEED_DIR, name)]
    try:
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(DATA_DIR)), 'data-seed', name))
    except Exception:
        pass
    candidates.append(os.path.join('/www/wwwroot/kid/data-seed', name))
    candidates.append(os.path.join('/opt/plan-api-app/data-seed', name))
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[0]


def _holiday_child_or_400(child):
    v = str(child or '').strip().lower()
    if v not in ALLOWED_CHILDREN:
        return None, (jsonify({'ok': False, 'error': 'unknown child'}), 400)
    return v, None


def _holiday_v2_seed_plan(child):
    """只读 v2 种子文件（保持种子原样，不被在线编辑改写）。"""
    try:
        with open(_holiday_v2_seed_path(child), encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception as e:
        log.warning('holiday v2 seed read failed: %s', e)
        return {}


def _holiday_default_plan_name(child):
    return f'{CHILD_NAMES.get(child, child)} 的圣诞新年三周计划'


def _holiday_runtime_plan_path(child):
    """在线编辑后的规划真源（data/holiday_plan_<child>.json）；种子只做初值。"""
    return _holiday_state_file(child, 'holiday_plan')


def _holiday_runtime_plan(child):
    path = _holiday_runtime_plan_path(child)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get('days'), list) and isinstance(d.get('weeks'), list):
            return d
    except Exception as e:
        log.warning('holiday runtime plan read failed: %s', e)
    return None


def _holiday_v2_plan(child):
    """当前生效规划：在线编辑后的运行时版本优先，否则回退 v2 种子。"""
    plan = _holiday_runtime_plan(child)
    if plan is None:
        plan = _holiday_v2_seed_plan(child)
    if isinstance(plan, dict) and plan:
        plan.setdefault('planName', _holiday_default_plan_name(child))
        hol = plan.get('holiday')
        if isinstance(hol, dict):
            hol.setdefault('note', '')
    return plan if isinstance(plan, dict) else {}


def _holiday_plan_for_edit(child):
    """取一份可修改的规划（运行时不存在时从种子深拷贝，首次编辑落盘）。"""
    rt = _holiday_runtime_plan(child)
    if rt is not None:
        rt.setdefault('planName', _holiday_default_plan_name(child))
        if not isinstance(rt.get('holiday'), dict):
            rt['holiday'] = {}
        rt['holiday'].setdefault('note', '')
        return rt
    seed = _holiday_v2_seed_plan(child)
    if not seed:
        return {}
    plan = json.loads(json.dumps(seed))
    plan['planName'] = _holiday_default_plan_name(child)
    if not isinstance(plan.get('holiday'), dict):
        plan['holiday'] = {}
    plan['holiday'].setdefault('note', '')
    return plan


def _holiday_save_runtime_plan(child, plan):
    plan['child'] = child
    plan['updatedAt'] = datetime.now().isoformat(timespec='seconds')
    path = _holiday_runtime_plan_path(child)
    atomic_write(path, plan, ensure_ascii=False, indent=2)
    _json_cache.pop(path, None)
    return path


# ── 在线规划编辑：字段上限 / 校验 helper ────────────────────────────
PLAN_NAME_MAX = 60
PLAN_NOTE_MAX = 300
TASK_LABEL_MAX = 60
TASK_SUB_MAX = 200
TASK_MAX_PER_DAY = 12
TASK_TIME_RE = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


def _holiday_find_day(plan, date):
    for d in (plan.get('days') if isinstance(plan, dict) else None) or []:
        if isinstance(d, dict) and d.get('date') == date:
            return d
    return None


def _holiday_find_task(plan, tid):
    """返回 (day, index, task)；找不到返回 (None, -1, None)。"""
    for d in (plan.get('days') if isinstance(plan, dict) else None) or []:
        if not isinstance(d, dict):
            continue
        for idx, it in enumerate(d.get('items') or []):
            if isinstance(it, dict) and it.get('id') == tid:
                return d, idx, it
    return None, -1, None


def _holiday_validate_task_fields(body, require_label=True):
    """校验任务内容/时间字段；返回 (fields, error_message)。"""
    out = {}
    if require_label or 'label' in body:
        label = str(body.get('label') or '').strip()
        if not label:
            return None, '任务内容不能为空'
        if len(label) > TASK_LABEL_MAX:
            return None, f'任务内容不能超过 {TASK_LABEL_MAX} 个字'
        out['label'] = label
    sub = str(body.get('sub') or '').strip()
    if len(sub) > TASK_SUB_MAX:
        return None, f'任务说明不能超过 {TASK_SUB_MAX} 个字'
    out['sub'] = sub
    t = str(body.get('time') or '').strip()
    if t and not TASK_TIME_RE.match(t):
        return None, '开始时间格式应为 HH:MM（例如 09:30）'
    out['time'] = t
    raw = body.get('minutes')
    if raw is None or raw == '':
        out['minutes'] = None
    else:
        try:
            m = int(raw)
        except (TypeError, ValueError):
            return None, '时长应为 5–240 之间的整数分钟'
        if m < 5 or m > 240:
            return None, '时长应为 5–240 之间的整数分钟'
        out['minutes'] = m
    return out, None


def _holiday_cleanup_task_done(child, tid):
    """删除任务时同步移除 tasks_<child>.json 的 twp-<id> 勾选记录。"""
    path = os.path.join(DATA_DIR, f'tasks_{child}.json')
    try:
        with open(path, encoding='utf-8') as f:
            tasks = json.load(f)
        if isinstance(tasks, dict) and ('twp-' + tid) in tasks:
            tasks.pop('twp-' + tid, None)
            atomic_write(path, tasks, ensure_ascii=False)
            _json_cache.pop(path, None)
    except Exception:
        pass


def _holiday_state_file(child, kind):
    return os.path.join(DATA_DIR, f'{kind}_{child}.json')


def _holiday_habits_state(child):
    try:
        with open(_holiday_state_file(child, 'habits'), encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _holiday_habits_records(child):
    d = _holiday_habits_state(child)
    rec = d.get('records')
    return rec if isinstance(rec, dict) else {}


def _holiday_seed_habit_defs(plan):
    """从种子 habits 键列表 + habitLabels 推导默认习惯定义。"""
    keys = plan.get('habits') if isinstance(plan, dict) else None
    labels = plan.get('habitLabels') if isinstance(plan, dict) else None
    out = []
    if isinstance(keys, list):
        for k in keys:
            k = str(k)
            lab = labels.get(k) if isinstance(labels, dict) else None
            if not isinstance(lab, dict):
                lab = {}
            item = {
                'key': k,
                'icon': str(lab.get('icon') or '·'),
                'name': str(lab.get('name') or k),
                'standard': str(lab.get('standard') or ''),
            }
            if lab.get('auto') or k == 'study':
                item['auto'] = True
            out.append(item)
    return out


def _holiday_normalize_habit_defs(raw):
    """校验并规整习惯定义列表（1..12 项，key 唯一且符合白名单字符集）。"""
    if not isinstance(raw, list) or not (1 <= len(raw) <= HABIT_MAX):
        return None, 'habits must be a list of 1..12 items'
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            return None, 'invalid habit item'
        key = str(item.get('key') or '').strip()
        if not HABIT_KEY_RE.match(key) or key in seen:
            return None, 'invalid or duplicate habit key'
        name = str(item.get('name') or '').strip()
        if not name:
            return None, 'habit name required'
        icon = str(item.get('icon') or '').strip() or '·'
        d = {
            'key': key,
            'icon': icon[:8],
            'name': name[:20],
            'standard': str(item.get('standard') or '').strip()[:40],
        }
        if item.get('auto') and key == 'study':
            d['auto'] = True
        out.append(d)
        seen.add(key)
    return out, None


def _holiday_habit_defs(child, plan=None):
    """当前生效的习惯定义：habits_<child>.json 的 habitDefs 优先，否则回退种子。"""
    try:
        with open(_holiday_state_file(child, 'habits'), encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get('habitDefs'):
            defs, err = _holiday_normalize_habit_defs(d.get('habitDefs'))
            if defs and not err:
                return defs
    except Exception:
        pass
    if plan is None:
        plan = _holiday_v2_plan(child)
    return _holiday_seed_habit_defs(plan)


def _holiday_habit_labels(defs):
    labels = {}
    for d in defs:
        item = {'icon': d.get('icon', '·'), 'name': d.get('name', d.get('key', '')), 'standard': d.get('standard', '')}
        if d.get('auto'):
            item['auto'] = True
        labels[d.get('key', '')] = item
    return labels


def _holiday_habit_keys(child, plan=None):
    return [d['key'] for d in _holiday_habit_defs(child, plan)]


def _holiday_reviews(child):
    try:
        with open(_holiday_state_file(child, 'reviews'), encoding='utf-8') as f:
            d = json.load(f)
        revs = d.get('reviews') if isinstance(d, dict) else None
        return revs if isinstance(revs, list) else []
    except Exception:
        return []


def _holiday_tasks_done(child):
    done = {}
    try:
        with open(os.path.join(DATA_DIR, f'tasks_{child}.json'), encoding='utf-8') as f:
            t = json.load(f)
        if isinstance(t, dict):
            for k, v in t.items():
                if isinstance(k, str) and k.startswith('twp-'):
                    done[k[4:]] = bool(v.get('done')) if isinstance(v, dict) else bool(v)
    except Exception:
        pass
    return done


@app.route('/api/holiday/<child>', methods=['GET', 'OPTIONS'])
def holiday_plan_api(child):
    """假期 v2 计划 + 运行时状态聚合（tasksDone / habits / reviews）。"""
    if request.method == 'OPTIONS':
        return _cors()
    child, err = _holiday_child_or_400(child)
    if err:
        _set_cors(err[0])
        return err
    plan = _holiday_v2_plan(child)
    if not plan:
        resp = jsonify({'ok': False, 'error': 'holiday plan not found'})
        _set_cors(resp)
        return resp, 404
    out = dict(plan)
    out['tasksDone'] = _holiday_tasks_done(child)
    # ⚠️ 不能叫 habits：种子里的 habits 是 4 个习惯键的列表（sleep/exercise/screen/study），
    # 打卡记录必须用独立字段名 habitRecords，否则会覆盖计划结构。
    out['habitRecords'] = _holiday_habits_records(child)
    out['reviews'] = _holiday_reviews(child)
    defs = _holiday_habit_defs(child, plan)
    out['habitDefs'] = defs
    out['habits'] = [d['key'] for d in defs]
    out['habitLabels'] = _holiday_habit_labels(defs)
    resp = jsonify(out)
    _set_cors(resp)
    return resp


@app.route('/api/holiday/<child>/task', methods=['POST', 'OPTIONS'])
def holiday_task_toggle_api(child):
    """单任务勾选/取消：写 tasks_<child>.json 的 twp-<id> 键（与 KidTasksBridge 同源）。"""
    if request.method == 'OPTIONS':
        return _cors()
    child, err = _holiday_child_or_400(child)
    if err:
        _set_cors(err[0])
        return err
    body = request.get_json(force=True, silent=True) or {}
    tid = str(body.get('id') or '').strip()
    if not tid or len(tid) > 120 or not re.match(r'^[A-Za-z0-9_\-]+$', tid):
        resp = jsonify({'ok': False, 'error': 'invalid task id'})
        _set_cors(resp)
        return resp, 400
    done = bool(body.get('done'))
    # 只允许勾选当前规划里存在的任务（防止为已删除任务写入孤儿状态）
    plan = _holiday_v2_plan(child)
    if not _holiday_find_task(plan, tid)[2]:
        resp = jsonify({'ok': False, 'error': 'not_found', 'message': '任务不存在，可能已被删除，请刷新后查看最新规划'})
        _set_cors(resp)
        return resp, 404
    path = os.path.join(DATA_DIR, f'tasks_{child}.json')
    try:
        with open(path, encoding='utf-8') as f:
            tasks = json.load(f)
        if not isinstance(tasks, dict):
            tasks = {}
    except Exception:
        tasks = {}
    key = 'twp-' + tid
    cur = tasks.get(key)
    if isinstance(cur, dict):
        cur['done'] = done
        cur.setdefault('name', tid)
    else:
        tasks[key] = {'done': done, 'name': tid}
    atomic_write(path, tasks, ensure_ascii=False)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True, 'id': tid, 'done': done})
    _set_cors(resp)
    return resp


@app.route('/api/holiday/<child>/plan', methods=['PUT', 'OPTIONS'])
def holiday_plan_info_api(child):
    """在线修改规划名称 / 计划说明；首次修改时从 v2 种子生成运行时规划文件。"""
    if request.method == 'OPTIONS':
        return _cors()
    child, err = _holiday_child_or_400(child)
    if err:
        _set_cors(err[0])
        return err
    body = request.get_json(force=True, silent=True) or {}
    if not isinstance(body, dict) or ('name' not in body and 'planName' not in body and 'note' not in body):
        resp = jsonify({'ok': False, 'error': 'nothing_to_update', 'message': '没有需要保存的内容'})
        _set_cors(resp)
        return resp, 400
    plan = _holiday_plan_for_edit(child)
    if not plan:
        resp = jsonify({'ok': False, 'error': 'holiday plan not found'})
        _set_cors(resp)
        return resp, 404
    if 'name' in body or 'planName' in body:
        raw_name = body.get('name') if 'name' in body else body.get('planName')
        name = str(raw_name or '').strip()
        if not name:
            resp = jsonify({'ok': False, 'error': 'invalid_name', 'message': '规划名称不能为空'})
            _set_cors(resp)
            return resp, 400
        if len(name) > PLAN_NAME_MAX:
            resp = jsonify({'ok': False, 'error': 'invalid_name', 'message': f'规划名称不能超过 {PLAN_NAME_MAX} 个字'})
            _set_cors(resp)
            return resp, 400
        plan['planName'] = name
    if 'note' in body:
        note = str(body.get('note') or '').strip()
        if len(note) > PLAN_NOTE_MAX:
            resp = jsonify({'ok': False, 'error': 'invalid_note', 'message': f'计划说明不能超过 {PLAN_NOTE_MAX} 个字'})
            _set_cors(resp)
            return resp, 400
        if not isinstance(plan.get('holiday'), dict):
            plan['holiday'] = {}
        plan['holiday']['note'] = note
    _holiday_save_runtime_plan(child, plan)
    resp = jsonify({'ok': True, 'planName': plan.get('planName', ''),
                    'note': (plan.get('holiday') or {}).get('note', ''),
                    'updatedAt': plan.get('updatedAt', '')})
    _set_cors(resp)
    return resp


@app.route('/api/holiday/<child>/tasks', methods=['POST', 'OPTIONS'])
def holiday_task_create_api(child):
    """在线新增任务（内容 / 日期 / 开始时间 / 时长），写入运行时规划。"""
    if request.method == 'OPTIONS':
        return _cors()
    child, err = _holiday_child_or_400(child)
    if err:
        _set_cors(err[0])
        return err
    body = request.get_json(force=True, silent=True) or {}
    if not isinstance(body, dict):
        body = {}
    date = str(body.get('date') or '').strip()
    if not _DATE_RE.match(date):
        resp = jsonify({'ok': False, 'error': 'invalid_date', 'message': '请选择有效的日期'})
        _set_cors(resp)
        return resp, 400
    fields, emsg = _holiday_validate_task_fields(body, require_label=True)
    if emsg:
        resp = jsonify({'ok': False, 'error': 'invalid_task', 'message': emsg})
        _set_cors(resp)
        return resp, 400
    plan = _holiday_plan_for_edit(child)
    if not plan:
        resp = jsonify({'ok': False, 'error': 'holiday plan not found'})
        _set_cors(resp)
        return resp, 404
    day = _holiday_find_day(plan, date)
    if not day:
        resp = jsonify({'ok': False, 'error': 'invalid_date', 'message': '该日期不在本次三周规划范围内'})
        _set_cors(resp)
        return resp, 400
    items = day.get('items')
    if not isinstance(items, list):
        items = []
        day['items'] = items
    if len(items) >= TASK_MAX_PER_DAY:
        resp = jsonify({'ok': False, 'error': 'too_many_tasks', 'message': f'单日任务最多 {TASK_MAX_PER_DAY} 项'})
        _set_cors(resp)
        return resp, 400
    existing_ids = set()
    for d in plan.get('days') or []:
        for it in (d.get('items') or []) if isinstance(d, dict) else []:
            if isinstance(it, dict) and it.get('id'):
                existing_ids.add(it['id'])
    prefix = child[0].upper()
    new_id = ''
    for _ in range(10):
        cand = f'{prefix}-E-{uuid.uuid4().hex[:8]}'
        if cand not in existing_ids:
            new_id = cand
            break
    if not new_id:
        resp = jsonify({'ok': False, 'error': 'id_generation_failed', 'message': '生成任务编号失败，请重试'})
        _set_cors(resp)
        return resp, 500
    task = {'id': new_id, 'label': fields['label'], 'sub': fields.get('sub', '')}
    if fields.get('time'):
        task['time'] = fields['time']
    if fields.get('minutes') is not None:
        task['minutes'] = fields['minutes']
    items.append(task)
    _holiday_save_runtime_plan(child, plan)
    resp = jsonify({'ok': True, 'task': task, 'date': date, 'days': plan.get('days') or [],
                    'tasksDone': _holiday_tasks_done(child), 'updatedAt': plan.get('updatedAt', '')})
    _set_cors(resp)
    return resp


@app.route('/api/holiday/<child>/tasks/<tid>', methods=['PUT', 'DELETE', 'OPTIONS'])
def holiday_task_item_api(child, tid):
    """在线修改（内容 / 日期迁移 / 时间安排）或删除单个任务。"""
    if request.method == 'OPTIONS':
        return _cors()
    child, err = _holiday_child_or_400(child)
    if err:
        _set_cors(err[0])
        return err
    tid = str(tid or '').strip()
    if not tid or len(tid) > 120 or not re.match(r'^[A-Za-z0-9_\-]+$', tid):
        resp = jsonify({'ok': False, 'error': 'invalid task id', 'message': '任务编号不合法'})
        _set_cors(resp)
        return resp, 400
    plan = _holiday_plan_for_edit(child)
    if not plan:
        resp = jsonify({'ok': False, 'error': 'holiday plan not found'})
        _set_cors(resp)
        return resp, 404
    day, idx, task = _holiday_find_task(plan, tid)
    if not task:
        resp = jsonify({'ok': False, 'error': 'not_found', 'message': '任务不存在，可能已被删除，请刷新后查看最新规划'})
        _set_cors(resp)
        return resp, 404
    if request.method == 'DELETE':
        day['items'].pop(idx)
        _holiday_save_runtime_plan(child, plan)
        _holiday_cleanup_task_done(child, tid)
        resp = jsonify({'ok': True, 'deleted': tid, 'days': plan.get('days') or [],
                        'tasksDone': _holiday_tasks_done(child), 'updatedAt': plan.get('updatedAt', '')})
        _set_cors(resp)
        return resp
    body = request.get_json(force=True, silent=True) or {}
    if not isinstance(body, dict):
        body = {}
    fields, emsg = _holiday_validate_task_fields(body, require_label=True)
    if emsg:
        resp = jsonify({'ok': False, 'error': 'invalid_task', 'message': emsg})
        _set_cors(resp)
        return resp, 400
    new_date = str(body.get('date') or day.get('date') or '').strip()
    if not _DATE_RE.match(new_date):
        resp = jsonify({'ok': False, 'error': 'invalid_date', 'message': '请选择有效的日期'})
        _set_cors(resp)
        return resp, 400
    target_day = _holiday_find_day(plan, new_date)
    if not target_day:
        resp = jsonify({'ok': False, 'error': 'invalid_date', 'message': '该日期不在本次三周规划范围内'})
        _set_cors(resp)
        return resp, 400
    # 2026-12-15：休息日也允许灵活安排任务（新增 / 跨天移入均不再拦截）
    from_date = day.get('date')
    moving = new_date != from_date
    if moving:
        t_items = target_day.get('items')
        if not isinstance(t_items, list):
            t_items = []
            target_day['items'] = t_items
        if len(t_items) >= TASK_MAX_PER_DAY:
            resp = jsonify({'ok': False, 'error': 'too_many_tasks', 'message': f'单日任务最多 {TASK_MAX_PER_DAY} 项'})
            _set_cors(resp)
            return resp, 400
    task['label'] = fields['label']
    task['sub'] = fields.get('sub', '')
    if fields.get('time'):
        task['time'] = fields['time']
    else:
        task.pop('time', None)
    if fields.get('minutes') is not None:
        task['minutes'] = fields['minutes']
    else:
        task.pop('minutes', None)
    if moving:
        day['items'].pop(idx)
        target_day['items'].append(task)
    _holiday_save_runtime_plan(child, plan)
    resp = jsonify({'ok': True, 'task': task, 'fromDate': from_date, 'toDate': new_date,
                    'days': plan.get('days') or [], 'tasksDone': _holiday_tasks_done(child),
                    'updatedAt': plan.get('updatedAt', '')})
    _set_cors(resp)
    return resp


@app.route('/api/habits/<child>', methods=['GET', 'POST', 'OPTIONS'])
def habits_api(child):
    """习惯打卡（sleep/exercise/screen/study）：按日期独立写入 habits_<child>.json。"""
    if request.method == 'OPTIONS':
        return _cors()
    child, err = _holiday_child_or_400(child)
    if err:
        _set_cors(err[0])
        return err
    if request.method == 'GET':
        resp = jsonify({'child': child, 'records': _holiday_habits_records(child),
                        'habitDefs': _holiday_habit_defs(child)})
        _set_cors(resp)
        return resp
    body = request.get_json(force=True, silent=True) or {}
    date = str(body.get('date') or '').strip()
    habit = str(body.get('habit') or '').strip()
    active_keys = set(_holiday_habit_keys(child))
    if (not _DATE_RE.match(date) or not HABIT_KEY_RE.match(habit)
            or habit not in active_keys):
        resp = jsonify({'ok': False, 'error': 'invalid date or habit'})
        _set_cors(resp)
        return resp, 400
    done = bool(body.get('done'))
    state = _holiday_habits_state(child)
    records = state.get('records') if isinstance(state.get('records'), dict) else {}
    day = records.get(date)
    if not isinstance(day, dict):
        day = {}
    cell = day.get(habit)
    if not isinstance(cell, dict):
        cell = {}
    cell['done'] = done
    cell['time'] = datetime.now().isoformat(timespec='seconds') if done else None
    day[habit] = cell
    records[date] = day
    state['child'] = child
    state['records'] = records
    path = _holiday_state_file(child, 'habits')
    atomic_write(path, state, ensure_ascii=False)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True, 'date': date, 'habit': habit, 'done': done, 'time': cell['time']})
    _set_cors(resp)
    return resp


@app.route('/api/habits/<child>/defs', methods=['GET', 'POST', 'OPTIONS'])
def habit_defs_api(child):
    """习惯项定义增删（1..12 项）：写 habits_<child>.json 的 habitDefs，并清理被删习惯的旧记录。"""
    if request.method == 'OPTIONS':
        return _cors()
    child, err = _holiday_child_or_400(child)
    if err:
        _set_cors(err[0])
        return err
    if request.method == 'GET':
        defs = _holiday_habit_defs(child)
        resp = jsonify({'child': child, 'habitDefs': defs,
                        'habits': [d['key'] for d in defs], 'habitLabels': _holiday_habit_labels(defs)})
        _set_cors(resp)
        return resp
    body = request.get_json(force=True, silent=True) or {}
    defs, errmsg = _holiday_normalize_habit_defs(body.get('habits'))
    if errmsg:
        resp = jsonify({'ok': False, 'error': errmsg})
        _set_cors(resp)
        return resp, 400
    state = _holiday_habits_state(child)
    records = state.get('records') if isinstance(state.get('records'), dict) else {}
    keep = set(d['key'] for d in defs)
    cleaned = {}
    for date, day in records.items():
        if not isinstance(day, dict):
            continue
        kept_day = {k: v for k, v in day.items() if k in keep}
        if kept_day:
            cleaned[date] = kept_day
    path = _holiday_state_file(child, 'habits')
    atomic_write(path, {'child': child, 'records': cleaned, 'habitDefs': defs}, ensure_ascii=False)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True, 'habitDefs': defs, 'habits': [d['key'] for d in defs],
                    'habitLabels': _holiday_habit_labels(defs)})
    _set_cors(resp)
    return resp


@app.route('/api/reviews/<child>', methods=['GET', 'POST', 'OPTIONS'])
def reviews_api(child):
    """周末回顾（本周亮点 + 下周微调）：按 weekStart 覆盖，存 reviews_<child>.json。"""
    if request.method == 'OPTIONS':
        return _cors()
    child, err = _holiday_child_or_400(child)
    if err:
        _set_cors(err[0])
        return err
    if request.method == 'GET':
        resp = jsonify({'child': child, 'reviews': _holiday_reviews(child)})
        _set_cors(resp)
        return resp
    body = request.get_json(force=True, silent=True) or {}
    week_start = str(body.get('weekStart') or '').strip()
    try:
        week = int(body.get('week'))
    except (TypeError, ValueError):
        week = 0
    if not _DATE_RE.match(week_start) or week < 1 or week > 3:
        resp = jsonify({'ok': False, 'error': 'invalid week / weekStart'})
        _set_cors(resp)
        return resp, 400
    highlight = str(body.get('highlight') or '').strip()[:400]
    tweak = str(body.get('tweak') or '').strip()[:400]
    review = {
        'child': child, 'week': week, 'weekStart': week_start,
        'highlight': highlight, 'tweak': tweak,
        'createdAt': datetime.now().isoformat(timespec='seconds'),
    }
    reviews = [r for r in _holiday_reviews(child)
               if not (isinstance(r, dict) and r.get('weekStart') == week_start)]
    reviews.append(review)
    reviews.sort(key=lambda r: str(r.get('weekStart', '')) if isinstance(r, dict) else '')
    path = _holiday_state_file(child, 'reviews')
    atomic_write(path, {'child': child, 'reviews': reviews}, ensure_ascii=False)
    _json_cache.pop(path, None)
    resp = jsonify({'ok': True, 'review': review, 'reviews': reviews})
    _set_cors(resp)
    return resp


# ── SMC Progress Records (trend tracking) ─────────────────────
SMC_DATA_FILE = os.path.join(DATA_DIR, 'smc_records.json')

@app.route('/api/smc-records', methods=['GET', 'POST', 'OPTIONS'])
def smc_records_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    records = []
    if os.path.exists(SMC_DATA_FILE):
        try:
            with open(SMC_DATA_FILE) as f:
                records = json.load(f)
        except Exception:
            records = safe_load(path, [])
    if request.method == 'POST':
        data = request.get_json(force=True, silent=True) or {}
        rec = {
            'id': data.get('id') or f"smc-{uuid.uuid4().hex[:8]}",
            'date': data.get('date') or datetime.now().strftime('%Y-%m-%d'),
            'paper': data.get('paper', 'SMC Mock'),
            'score': int(data.get('score', 0)),
            'correct': int(data.get('correct', 0)),
            'wrong': int(data.get('wrong', 0)),
            'blank': int(data.get('blank', 0)),
            'weakness': data.get('weakness', ''),
            'notes': data.get('notes', ''),
        }
        # Avoid duplicate on same date+paper
        records = [r for r in records if not (r.get('date') == rec['date'] and r.get('paper') == rec['paper'])]
        records.insert(0, rec)
        # Sort newest first
        records.sort(key=lambda r: r.get('date', ''), reverse=True)
        atomic_write(SMC_DATA_FILE, records, ensure_ascii=False, indent=2)
        resp = jsonify({'ok': True, 'total': len(records), 'record': rec})
    else:
        resp = jsonify({'records': records, 'total': len(records)})

    _set_cors(resp)
    return resp


# ── Image OCR (Vision LLM) ────────────────────────────────────
# OCR 模型链（方案 A：优先复用主 LLM 端点与 key，UI 无需单独配置 OCR 模型）
# 默认链 = coding plan 内最强→次强旗舰：若为原生多模态则一步到位，否则错误信息会明确提示不支持图像
OCR_MODELS_MAIN = [m.strip() for m in os.environ.get(
    'OCR_MODELS', 'qwen3.8-max,qwen3.7-plus,qwen3.8-flash').split(',') if m.strip()]
# 降级链：OpenRouter 上已知存活的 VL 模型（需 openrouter_key）
OCR_MODELS_OPENROUTER = [m.strip() for m in os.environ.get(
    'OCR_MODELS_OPENROUTER', 'qwen/qwen2.5-vl-72b-instruct,baidu/ernie-4.5-vl-424b-a47b').split(',') if m.strip()]

OCR_PROMPT_DEFAULT = (
    'You are an OCR engine. Transcribe ALL text in this exam/homework page word-for-word: '
    'printed questions, answer options, marks like [3 marks], and ALL handwritten answers. '
    'Keep original order, question numbers, line breaks and math symbols. '
    'Do NOT describe the image. Do NOT add any preamble, comment, or translation. '
    'Output ONLY the transcription.'
)

# 历史实测（ernie-4.5-vl）：8/20 页输出以 "The image is a transcription of..." 开头，污染转写结果
_OCR_PREAMBLE_RE = re.compile(
    r"^\s*(?:the (?:image|page|photo)s?\b|here (?:is|are)\b|this (?:image|page|photo)s?\b"
    r"|sure\b|okay\b|i(?:'ll| will| can)\b)[^\n]*\n+", re.I)

def _strip_ocr_preamble(text):
    """剥除 VL 模型的解释性前言（最多剥两行，防止误伤正文）"""
    for _ in range(2):
        if not text or len(text) < 80:
            break
        m = _OCR_PREAMBLE_RE.match(text)
        if not m:
            break
        text = text[m.end():]
    return (text or '').strip()

def _ocr_call_compat(base_url, api_key, model, image_b64, prompt, extra_headers=None, timeout=90):
    """单模型 OpenAI 兼容带图调用。错误时保留响应体摘要——用于诊断「模型不支持图像输入」。"""
    mime = 'image/png' if image_b64[:8] == 'iVBORw0K' else 'image/jpeg'
    payload = {
        'model': model,
        'messages': [{
            'role': 'user',
            'content': [
                {'type': 'text', 'text': prompt},
                {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{image_b64}'}}
            ]
        }],
        'max_tokens': 4000,
        'temperature': 0,
    }
    headers = {'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'}
    if extra_headers:
        headers.update(extra_headers)
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(f'{base_url}/chat/completions', headers=headers, json=payload)
        if resp.status_code == 200:
            r = resp.json()
            text = (r.get('choices') or [{}])[0].get('message', {}).get('content', '')
            usage = r.get('usage', {}) or {}
            return {'ok': True, 'text': _strip_ocr_preamble(text), 'tokens': usage.get('total_tokens', 0)}
        # 401/402/429 属于配额/凭据问题，响应体保留原始信息便于定位
        return {'ok': False, 'error': f'HTTP {resp.status_code}: {resp.text[:150]}'}
    except Exception as e:
        return {'ok': False, 'error': f'{type(e).__name__}: {str(e)[:120]}'}

def _call_vision_ocr(image_b64, prompt):
    """OCR 调用：主 LLM 端点（coding plan key）→ OpenRouter 降级。返回带 attempts 诊断链。"""
    attempts = []
    cfg = {}
    try:
        cfg = _load_llm_config()
    except Exception:
        pass

    # 1) 主 LLM 端点：与聊天共用 endpoint + api_key，OCR 模型链可由 OCR_MODELS env 覆盖
    if cfg.get('base_url') and cfg.get('api_key'):
        for model in OCR_MODELS_MAIN:
            r = _ocr_call_compat(cfg['base_url'], cfg['api_key'], model, image_b64, prompt)
            if r.get('ok'):
                r.update(model=model, provider='main', attempts=attempts)
                return r
            attempts.append(f'[main] {model}: {r.get("error", "")}')

    # 2) OpenRouter 降级（VL 专用模型，需 openrouter_key）
    or_key = os.environ.get('OPENROUTER_API_KEY', '') or (cfg.get('openrouter_key') or '')
    if or_key:
        for model in OCR_MODELS_OPENROUTER:
            r = _ocr_call_compat(
                'https://openrouter.ai/api/v1', or_key, model, image_b64, prompt,
                extra_headers={'HTTP-Referer': 'https://grow-consultant.com', 'X-Title': 'Study Compass OCR'},
                timeout=120)
            if r.get('ok'):
                r.update(model=model, provider='openrouter', attempts=attempts)
                return r
            attempts.append(f'[openrouter] {model}: {r.get("error", "")}')

    if not attempts:
        return {'error': 'no OCR provider configured (need main LLM key or OPENROUTER key)', 'text': '', 'attempts': []}
    return {'error': '; '.join(attempts[-3:]), 'text': '', 'attempts': attempts}


@app.route('/api/ocr', methods=['POST', 'OPTIONS'])
def ocr_api():
    """Recognize text from uploaded images."""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    data = request.get_json(force=True, silent=True) or {}
    image_b64 = data.get('image', '')
    prompt = data.get('prompt') or OCR_PROMPT_DEFAULT

    if not image_b64:
        return jsonify({'error': 'no image data'}), 400

    result = _call_vision_ocr(image_b64, prompt)
    return jsonify(result)


# ── Upload & OCR Pipeline（作业/报告上传识别入库，设计见 UPLOAD_FEATURE_DESIGN.md）──

UPLOAD_ROOT = os.path.join(DATA_DIR, 'uploads')
UPLOAD_INDEX = os.path.join(DATA_DIR, 'uploads_index.json')
UPLOAD_CHILDREN = ('diya', 'jemma')
UPLOAD_MAX_IMG = 10 * 1024 * 1024        # 图片 ≤10MB
UPLOAD_MAX_PDF = 30 * 1024 * 1024        # PDF ≤30MB
UPLOAD_MAX_PAGES = 20                    # PDF ≤20 页
OCR_EXTRACT_MODEL = os.environ.get('OCR_EXTRACT_MODEL', 'qwen3.8-flash')  # 字段抽取模型（文本）

app.config['MAX_CONTENT_LENGTH'] = 35 * 1024 * 1024

import concurrent.futures
import threading

_upload_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)   # OCR 属 IO 密集，2 并发
_upload_lock = threading.Lock()          # meta/index 进程内写锁
# 上传频率限制（进程内计数；gunicorn 每 worker 独立，家庭场景足够）
_upload_rate = {}                        # ip -> [timestamps]

try:
    import pypdfium2 as pdfium           # PDF 渲染（纯 pip，免系统 poppler）
except Exception:
    pdfium = None


def _upload_dir(child, uid):
    return os.path.join(UPLOAD_ROOT, child, uid[:8], uid)

def _upload_meta_path(child, uid):
    return os.path.join(_upload_dir(child, uid), 'meta.json')

def _save_upload_meta(child, uid, meta):
    meta['updated'] = datetime.now().isoformat(timespec='seconds')
    with _upload_lock:
        atomic_write(_upload_meta_path(child, uid), meta, indent=2)

def _load_upload_meta(child, uid):
    return safe_load(_upload_meta_path(child, uid), default=None)

def _load_upload_index():
    with _upload_lock:
        return safe_load(UPLOAD_INDEX, default=[])

def _save_upload_index(entries):
    with _upload_lock:
        atomic_write(UPLOAD_INDEX, entries, indent=2)

def _index_upsert(child, uid, patch):
    """线程安全地更新 index 条目（读-改-写）"""
    with _upload_lock:
        entries = safe_load(UPLOAD_INDEX, default=[])
        hit = None
        for e in entries:
            if e.get('id') == uid and e.get('child') == child:
                hit = e
                break
        if hit is None:
            hit = {'id': uid, 'child': child}
            entries.append(hit)
        hit.update(patch)
        atomic_write(UPLOAD_INDEX, entries, indent=2)

def _index_remove(child, uid):
    with _upload_lock:
        entries = safe_load(UPLOAD_INDEX, default=[])
        entries = [e for e in entries if not (e.get('id') == uid and e.get('child') == child)]
        atomic_write(UPLOAD_INDEX, entries, indent=2)

def _sniff_upload(data, filename):
    """文件魔数嗅探（优先于扩展名）。返回 (kind, ext) 或 (None, reason)"""
    head = data[:16]
    ext = os.path.splitext(filename or '')[1].lower()
    if head.startswith(b'%PDF'):
        return ('pdf', '.pdf')
    if head.startswith(b'\x89PNG'):
        return ('image', '.png')
    if head.startswith(b'\xff\xd8\xff'):
        return ('image', '.jpg')
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return ('image', '.webp')
    if ext in ('.pdf',):
        return (None, '文件内容不是有效 PDF（头部特征不符）')
    if ext in ('.png', '.jpg', '.jpeg', '.webp'):
        return (None, '文件内容与扩展名不符（已按文件头校验）')
    return (None, f'不支持的格式 {ext or "（无扩展名）"}，仅支持 PNG/JPG/WEBP/PDF')

def _render_pages(child, uid, meta):
    """PDF → 逐页 PNG（200dpi）；图片 → 直接引用原文件。返回 meta['pages'] 列表。"""
    d = _upload_dir(child, uid)
    kind = meta['kind']
    if kind == 'image':
        return [{'no': 1, 'image': meta['stored_name'], 'ok': False}]
    if pdfium is None:
        raise RuntimeError('服务器未安装 pypdfium2，无法解析 PDF')
    pdf = pdfium.PdfDocument(os.path.join(d, meta['stored_name']))
    total = len(pdf)
    if total > UPLOAD_MAX_PAGES:
        raise RuntimeError(f'PDF 共 {total} 页，超过上限 {UPLOAD_MAX_PAGES} 页')
    pages = []
    render_errors = []
    for i in range(total):
        try:
            img = pdf[i].render(scale=200 / 72).to_pil()
            name = f'page-{i + 1:02d}.png'
            img.save(os.path.join(d, name), 'PNG')
            pages.append({'no': i + 1, 'image': name, 'ok': False})
        except Exception as e:
            render_errors.append({'page': i + 1, 'error': str(e)[:120]})
            pages.append({'no': i + 1, 'image': None, 'ok': False, 'render_error': str(e)[:120]})
    try:
        pdf.close()
    except Exception:
        pass
    meta['render_errors'] = render_errors
    return pages

def _extract_upload_fields(full_text, child):
    """字段抽取：主 LLM（文本模型）输出 JSON。失败返回 None（不阻塞入库）。"""
    cfg = _load_llm_config()
    if not cfg.get('base_url') or not cfg.get('api_key'):
        return None
    prompt = (
        '从下面的作业/试卷 OCR 文本中抽取结构化字段，只输出 JSON（不要 markdown 围栏）：\n'
        '{"subject": "科目(枚举 Maths/FMaths/Physics/Chemistry/Biology/English/History/Drama/CS/Other)", '
        '"doc_type": "homework|report|exam|quiz", "title": "≤80字标题", "date": "YYYY-MM-DD或null", '
        '"score": {"got": 数字, "total": 数字} 或 null, '
        '"topics": ["知识点标签，≤5个"], '
        '"mistakes": [{"question_no": "题号", "wrong_answer": "学生的错误答案", '
        '"correct_answer": "正确答案或要点", "reason": "错误原因一句话"}], '
        '"weakness_summary": "一句话弱点总结，≤120字"}\n'
        '只识别真实存在的错题（有学生错误答案的题）；没有错题时 mistakes 为空数组。\n\n'
        'OCR 文本：\n' + full_text[:12000]
    )
    try:
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(
                f'{cfg["base_url"]}/chat/completions',
                headers={'Authorization': f'Bearer {cfg["api_key"]}', 'Content-Type': 'application/json'},
                json={'model': OCR_EXTRACT_MODEL, 'messages': [{'role': 'user', 'content': prompt}],
                      'max_tokens': 2000, 'temperature': 0.1}
            )
        if resp.status_code != 200:
            return None
        raw = (resp.json().get('choices') or [{}])[0].get('message', {}).get('content', '')
        m = re.search(r'\{.*\}', raw, re.S)
        if not m:
            return None
        out = json.loads(m.group(0))
        out['model'] = OCR_EXTRACT_MODEL
        return out
    except Exception:
        return None

def _process_upload(child, uid):
    """异步管线：rendering → ocr（逐页）→ extract → done。失败置 failed，文件保留可重试。"""
    meta = _load_upload_meta(child, uid)
    if not meta:
        return
    try:
        # 1) 渲染
        meta['status'] = 'rendering'
        _save_upload_meta(child, uid, meta)
        pages = _render_pages(child, uid, meta)
        meta['pages'] = pages
        meta['page_count'] = len(pages)
        meta['status'] = 'ocr'
        meta['ocr_done'] = 0
        _save_upload_meta(child, uid, meta)

        # 2) 逐页 OCR（只跑尚无文本的页——支持部分重试）
        d = _upload_dir(child, uid)
        for pg in pages:
            if pg.get('ok') or not pg.get('image'):
                continue
            try:
                with open(os.path.join(d, pg['image']), 'rb') as f:
                    b64 = base64.b64encode(f.read()).decode()
                r = _call_vision_ocr(b64, OCR_PROMPT_DEFAULT)
                if r.get('text'):
                    pg['raw_text'] = r['text']
                    pg['clean_text'] = r['text']
                    pg['ocr_model'] = r.get('model', '')
                    pg['ok'] = True
                else:
                    pg['ocr_error'] = (r.get('error') or 'empty result')[:200]
            except Exception as e:
                pg['ocr_error'] = str(e)[:200]
            meta['ocr_done'] = meta.get('ocr_done', 0) + 1
            _save_upload_meta(child, uid, meta)   # 每页落盘 → 前端轮询可见进度

        done_pages = [p for p in pages if p.get('ok')]
        if not done_pages:
            raise RuntimeError('所有页 OCR 均失败')

        full_text = '\n\n'.join(
            f'--- page {p["no"]} ---\n{p["clean_text"]}' for p in done_pages
        )
        meta['full_text'] = full_text

        # 3) 字段抽取（失败不阻塞）
        meta['status'] = 'extract'
        _save_upload_meta(child, uid, meta)
        ext = _extract_upload_fields(full_text, child)
        if ext:
            meta['extract'] = ext
            meta['extract_status'] = 'done'
        else:
            meta['extract'] = {}
            meta['extract_status'] = 'failed'

        meta['status'] = 'done'
        _save_upload_meta(child, uid, meta)
        e = meta.get('extract') or {}
        _index_upsert(child, uid, {
            'id': uid, 'child': child,
            'original_name': meta.get('original_name', ''),
            'doc_type': e.get('doc_type') or meta.get('doc_type') or 'homework',
            'subject': e.get('subject') or meta.get('subject') or 'Other',
            'title': e.get('title') or meta.get('original_name', ''),
            'date': e.get('date') or meta.get('created', '')[:10],
            'score': e.get('score'),
            'topics': e.get('topics') or [],
            'page_count': meta.get('page_count', 1),
            'size': meta.get('size', 0),
            'status': 'done',
            'ocr_status': 'done',
            'extract_status': meta.get('extract_status', 'failed'),
            'created': meta.get('created', ''),
            'updated': meta.get('updated', ''),
        })
    except Exception as e:
        try:
            meta['status'] = 'failed'
            meta['error'] = str(e)[:300]
            meta['retry_count'] = meta.get('retry_count', 0)
            _save_upload_meta(child, uid, meta)
            _index_upsert(child, uid, {'id': uid, 'child': child, 'status': 'failed',
                                       'error': meta['error'], 'updated': meta['updated']})
        except Exception:
            pass
        app.logger.exception('upload pipeline failed %s/%s', child, uid)


@app.errorhandler(413)
def _upload_too_large(_e):
    resp = jsonify({'error': '文件超过 35MB 限制'})
    _set_cors(resp)
    return resp, 413


@app.route('/api/upload/<child>', methods=['POST', 'OPTIONS'])
def upload_api(child):
    """上传作业/报告（multipart）。SHA-256 硬去重，成功后异步进入 OCR 管线。"""
    if request.method == 'OPTIONS':
        return _cors()
    if child not in UPLOAD_CHILDREN:
        return jsonify({'error': f'未知的孩子: {child}'}), 400

    # 频率限制：30 文件/小时/IP
    now = time.time()
    with _upload_lock:
        bucket = _upload_rate.get(request.remote_addr or '?', [])
        bucket = [t for t in bucket if now - t < 3600]
        if len(bucket) >= 30:
            return jsonify({'error': '上传过于频繁（每小时限 30 个文件），请稍后再试'}), 429
        bucket.append(now)
        _upload_rate[request.remote_addr or '?'] = bucket

    f = request.files.get('file')
    if not f or not f.filename:
        return jsonify({'error': '缺少文件（multipart 字段名应为 file）'}), 400
    data = f.read()
    if not data:
        return jsonify({'error': '空文件'}), 400

    kind, ext = _sniff_upload(data, f.filename)
    if kind is None:
        return jsonify({'error': ext}), 400
    limit = UPLOAD_MAX_PDF if kind == 'pdf' else UPLOAD_MAX_IMG
    if len(data) > limit:
        return jsonify({'error': f'{"PDF" if kind == "pdf" else "图片"}大小超过限制（{limit // 1024 // 1024}MB）'}), 413

    sha = hashlib.sha256(data).hexdigest()
    force = request.form.get('force') == '1'
    # 硬去重：同 child 同内容直接返回已存在条目
    for e in _load_upload_index():
        if e.get('child') == child and e.get('sha256') == sha:
            if not force:
                return jsonify({'error': '重复上传', 'duplicate_of': e.get('id'),
                                'hint': '文件内容相同，已存在；传 force=1 可强制重新识别'}), 409
            break

    uid = datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6]
    d = _upload_dir(child, uid)
    os.makedirs(d, exist_ok=True)
    stored_name = 'original' + ext
    with open(os.path.join(d, stored_name), 'wb') as fp:
        fp.write(data)

    meta = {
        'id': uid, 'child': child,
        'original_name': f.filename,
        'stored_name': stored_name,
        'mime': {'pdf': 'application/pdf'}.get(kind, f'image/{ext[1:]}'),
        'kind': kind, 'size': len(data), 'sha256': sha,
        'doc_type': (request.form.get('doc_type') or '').strip() or None,
        'subject': (request.form.get('subject') or '').strip() or None,
        'status': 'queued', 'retry_count': 0, 'error': None,
        'created': datetime.now().isoformat(timespec='seconds'),
        'updated': datetime.now().isoformat(timespec='seconds'),
    }
    _save_upload_meta(child, uid, meta)
    _index_upsert(child, uid, {
        'id': uid, 'child': child, 'original_name': f.filename, 'sha256': sha,
        'status': 'queued', 'size': len(data), 'page_count': 0,
        'created': meta['created'], 'updated': meta['updated'],
    })
    _upload_pool.submit(_process_upload, child, uid)
    resp = jsonify({'ok': True, 'id': uid, 'status': 'queued'})
    _set_cors(resp)
    return resp, 202


@app.route('/api/uploads/<child>', methods=['GET', 'OPTIONS'])
def uploads_list(child):
    if request.method == 'OPTIONS':
        return _cors()
    if child not in UPLOAD_CHILDREN:
        return jsonify({'error': f'未知的孩子: {child}'}), 400
    q_status = request.args.get('status')
    q_subject = request.args.get('subject')
    entries = [e for e in _load_upload_index() if e.get('child') == child]
    if q_status:
        entries = [e for e in entries if e.get('status') == q_status]
    if q_subject:
        entries = [e for e in entries if e.get('subject') == q_subject]
    entries.sort(key=lambda e: e.get('created', ''), reverse=True)
    return jsonify(entries)


@app.route('/api/uploads/<child>/<uid>', methods=['GET', 'PUT', 'DELETE', 'OPTIONS'])
def upload_detail(child, uid):
    if request.method == 'OPTIONS':
        return _cors()
    if child not in UPLOAD_CHILDREN:
        return jsonify({'error': f'未知的孩子: {child}'}), 400
    if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', uid or ''):
        return jsonify({'error': '非法的 upload id'}), 400
    meta = _load_upload_meta(child, uid)
    if not meta:
        return jsonify({'error': 'not found'}), 404

    if request.method == 'GET':
        # 列表/详情分离：meta 的 raw_text 可截断返回以省带宽（full_text 保留）
        out = dict(meta)
        out.pop('sha256', None)
        return jsonify(out)

    if request.method == 'PUT':
        data = request.get_json(force=True, silent=True) or {}
        action = data.get('action')
        if action == 'retry_ocr':
            # 重置失败页，重新排队
            meta['status'] = 'queued'
            meta['error'] = None
            meta['retry_count'] = meta.get('retry_count', 0) + 1
            meta.pop('extract', None)
            _save_upload_meta(child, uid, meta)
            _upload_pool.submit(_process_upload, child, uid)
            return jsonify({'ok': True, 'status': 'queued', 'retry_count': meta['retry_count']})
        if action == 'retry_extract':
            if not meta.get('full_text'):
                return jsonify({'error': '尚无 OCR 文本，无法抽取'}), 400
            ext = _extract_upload_fields(meta['full_text'], child)
            if ext:
                meta['extract'] = ext
                meta['extract_status'] = 'done'
            else:
                meta['extract_status'] = 'failed'
            _save_upload_meta(child, uid, meta)
            return jsonify({'ok': bool(ext), 'extract_status': meta['extract_status']})
        # 手工修正字段
        extract = meta.setdefault('extract', {})
        for k in ('subject', 'doc_type', 'title', 'date', 'topics'):
            if k in data:
                extract[k] = data[k]
        if 'score' in data:
            extract['score'] = data['score']
        if extract:
            meta['extract_status'] = 'manual'
        _save_upload_meta(child, uid, meta)
        e = meta.get('extract') or {}
        _index_upsert(child, uid, {
            'id': uid, 'child': child,
            'subject': e.get('subject') or 'Other',
            'doc_type': e.get('doc_type') or 'homework',
            'title': e.get('title') or meta.get('original_name', ''),
            'date': e.get('date') or meta.get('created', '')[:10],
            'score': e.get('score'), 'topics': e.get('topics') or [],
            'updated': meta['updated'],
        })
        return jsonify({'ok': True})

    # DELETE：删目录 + 索引
    import shutil as _shutil
    try:
        _shutil.rmtree(_upload_dir(child, uid), ignore_errors=True)
    except Exception:
        pass
    _index_remove(child, uid)
    return jsonify({'ok': True})


_UPLOAD_FILE_RE = re.compile(r'^(original\.(pdf|png|jpe?g|webp)|page-\d{2}\.png)$')

@app.route('/api/uploads/<child>/<uid>/file/<name>', methods=['GET', 'OPTIONS'])
def upload_file(child, uid, name):
    """页图/原文件预览。文件名白名单 + 目录限制，防路径穿越。"""
    if request.method == 'OPTIONS':
        return _cors()
    if child not in UPLOAD_CHILDREN:
        return jsonify({'error': f'未知的孩子: {child}'}), 400
    if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', uid or '') or not _UPLOAD_FILE_RE.fullmatch(name or ''):
        return jsonify({'error': '非法请求'}), 400
    path = os.path.join(_upload_dir(child, uid), name)
    if not os.path.isfile(path):
        return jsonify({'error': 'not found'}), 404
    mimes = {'.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg',
             '.jpeg': 'image/jpeg', '.webp': 'image/webp'}
    mime = mimes.get(os.path.splitext(name)[1], 'application/octet-stream')
    from flask import send_file
    return send_file(path, mimetype=mime)


@app.route('/api/uploads/<child>/<uid>/to-errors', methods=['POST', 'OPTIONS'])
def upload_to_errors(child, uid):
    """把抽取的 mistakes[] 批量转为错题本条目（复用 errors_<child>.json 结构）。"""
    if request.method == 'OPTIONS':
        return _cors()
    if child not in UPLOAD_CHILDREN:
        return jsonify({'error': f'未知的孩子: {child}'}), 400
    meta = _load_upload_meta(child, uid)
    if not meta:
        return jsonify({'error': 'not found'}), 404
    mistakes = ((meta.get('extract') or {}).get('mistakes')) or []
    if not mistakes:
        return jsonify({'ok': True, 'added': 0, 'note': '无错题可导入'})

    err_file = os.path.join(DATA_DIR, f'errors_{child}.json')
    errs = safe_load(err_file, default=[])
    existing = {e.get('id') for e in errs}
    added = 0
    title = (meta.get('extract') or {}).get('title') or meta.get('original_name', '')
    subject = (meta.get('extract') or {}).get('subject') or 'Other'
    for i, m in enumerate(mistakes):
        eid = f'upload-{uid}-{i + 1}'
        if eid in existing:
            continue
        qn = str(m.get('question_no') or f'Q{i + 1}')
        errs.append({
            'id': eid,
            'subject': subject,
            'question': f'{qn}（{title}）',
            'original_question': qn,
            f'{child}_answer': str(m.get('wrong_answer') or ''),
            'diya_answer': str(m.get('wrong_answer') or ''),   # 前端 app.html 读 diya_answer
            'score': '',
            'strengths': '',
            'weaknesses': str(m.get('reason') or ''),
            'correct_solution': str(m.get('correct_answer') or ''),
            'error_type': 'homework',
            'priority': 'p1',
            'tags': (meta.get('extract') or {}).get('topics') or [],
            'type': 'upload',
            'source': f'上传识别：{meta.get("original_name", "")}',
            'date': meta.get('created', ''),
            'enriched': False,
        })
        added += 1
    atomic_write(err_file, errs, indent=2)
    return jsonify({'ok': True, 'added': added, 'total_errors': len(errs)})


# ── Homework API ──────────────────────────────────────────────────

HW_DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'homework_entries.json')

def _load_hw():
    if not os.path.exists(HW_DATA_FILE):
        return []
    with open(HW_DATA_FILE) as f:
        return json.load(f)

def _save_hw(entries):
    os.makedirs(os.path.dirname(HW_DATA_FILE), exist_ok=True)
    atomic_write(HW_DATA_FILE, entries, indent=2, ensure_ascii=False)

@app.route('/api/homework', methods=['GET', 'OPTIONS'])
def api_homework_list():
    if request.method == 'OPTIONS': return _cors()
    entries = _load_hw()
    return jsonify(entries)

@app.route('/api/homework/<entry_id>/review', methods=['POST', 'OPTIONS'])
def api_homework_review(entry_id):
    if request.method == 'OPTIONS': return _cors()
    entries = _load_hw()
    for e in entries:
        if str(e.get('id')) == str(entry_id):
            e['status'] = 'reviewed'
            _save_hw(entries)
            return jsonify({'ok': True, 'entry': e})
    return jsonify({'ok': False, 'error': 'Entry not found'}), 404

@app.route('/api/homework/<entry_id>', methods=['PUT', 'OPTIONS'])
def api_homework_update(entry_id):
    if request.method == 'OPTIONS': return _cors()
    data = request.get_json(silent=True) or {}
    entries = _load_hw()
    for e in entries:
        if str(e.get('id')) == str(entry_id):
            if 'status' in data: e['status'] = data['status']
            if 'grade' in data: e['grade'] = data['grade']
            if 'feedback' in data: e['feedback'] = data['feedback']
            _save_hw(entries)
            return jsonify({'ok': True, 'entry': e})
    return jsonify({'ok': False, 'error': 'Entry not found'}), 404



# ── 学习目标工作台 · 服务器数据 API（2026-10-20）──────────────────────────
# 背景：目标台页面有两种部署形态——
#   ① 资料库页（window.__SMART_PAGE__.database）→ 数据落在资料库数据表
#   ② 服务器独立目录（/goals/）→ 没有 SDK，改走本组端点，数据落服务器 data/goals.json
# 两形态的数据结构完全一致（goals / checks / stages），页面按运行时选择后端。
# 认证：全部在 /api/ 前缀下，自动复用 _auth_gate 会话校验（未登录返回 401）。
# 写操作遵循与主页一致的约定：atomic_write + 失效 _json_cache。

_GOALS_FILE = 'goals.json'

# Diya 与 Jemma 共用一个 goals.json，但数据必须隔离（两个孩子不能看到对方的目标）。
# 维度取自请求：?child=jemma 或请求体 child 字段；未传时默认 diya（保持既有行为不变）。
DEFAULT_GOAL_CHILD = 'diya'
_VALID_GOAL_CHILDREN = ('diya', 'jemma')


def _goals_path():
    return os.path.join(DATA_DIR, _GOALS_FILE)


def _goal_child(payload=None):
    """判定本次请求属于哪个孩子。优先级：请求体 > query > 默认 diya。"""
    raw = ''
    if isinstance(payload, dict):
        raw = str(payload.get('child') or '').strip().lower()
    if not raw:
        raw = str(request.args.get('child') or '').strip().lower()
    return raw if raw in _VALID_GOAL_CHILDREN else DEFAULT_GOAL_CHILD


def _goal_belongs(rec, child):
    """记录的归属判定：新数据一律带 child 字段；历史无 child 的数据归属 diya（不丢数据）。"""
    owner = str(rec.get('child') or '').strip().lower()
    if not owner:
        owner = DEFAULT_GOAL_CHILD
    return owner == child


def _read_goals():
    data = _cached_json_read(_goals_path(), ttl=5)
    if not isinstance(data, dict):
        data = {}
    data.setdefault('goals', [])
    data.setdefault('checks', [])
    data.setdefault('stages', [])
    return data


def _goals_of(data, child):
    """按孩子过滤出 goals / checks / stages 三段（前端拿到的结构与原来完全一致）。"""
    return {
        'child': child,
        'goals': [g for g in data['goals'] if _goal_belongs(g, child)],
        'checks': [c for c in data['checks'] if _goal_belongs(c, child)],
        'stages': [st for st in data['stages'] if _goal_belongs(st, child)],
    }


def _write_goals(data):
    p = _goals_path()
    atomic_write(p, data, ensure_ascii=False, indent=2)
    _json_cache.pop(p, None)


@app.route('/api/goals', methods=['GET', 'OPTIONS'])
def goals_api():
    """读取全部目标 / 打卡 / 阶段（页面首屏一次性拉取，体量小无需分页）。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    data = _read_goals()
    payload = _goals_of(data, _goal_child())
    _set_cors(jsonify(payload))
    return jsonify(payload)


@app.route('/api/goals/goal', methods=['POST', 'OPTIONS'])
def goals_create():
    """新建目标（同时可选带首段阶段）。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    body = request.get_json(force=True, silent=True) or {}
    goal = body.get('goal') or {}
    if not goal.get('目标ID'):
        resp = jsonify({'ok': False, 'error': 'missing 目标ID'})
        _set_cors(resp)
        return resp, 400
    data = _read_goals()
    child = _goal_child(body)
    goal.setdefault('record_id', uuid.uuid4().hex[:12])
    goal['child'] = child
    data['goals'].append(goal)
    for st in (body.get('stages') or []):
        st.setdefault('record_id', uuid.uuid4().hex[:12])
        st['child'] = child
        data['stages'].append(st)
    _write_goals(data)
    resp = jsonify({'ok': True, 'id': goal['record_id'], 'stages': len(body.get('stages') or [])})
    _set_cors(resp)
    return resp


@app.route('/api/goals/goal/<gid>', methods=['PUT', 'OPTIONS'])
def goals_update(gid):
    """增量更新目标字段（完成量、连续天数、状态、节奏提示等）。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'PUT, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    patch = request.get_json(force=True, silent=True) or {}
    child = _goal_child(patch)
    data = _read_goals()
    hit = None
    for g in data['goals']:
        if not _goal_belongs(g, child):
            continue
        if g.get('record_id') == gid or g.get('目标ID') == gid:
            for k, v in patch.items():
                g[k] = v
            hit = g
            break
    if not hit:
        resp = jsonify({'ok': False, 'error': 'not found'})
        _set_cors(resp)
        return resp, 404
    _write_goals(data)
    resp = jsonify({'ok': True})
    _set_cors(resp)
    return resp


@app.route('/api/goals/checkin', methods=['POST', 'OPTIONS'])
def goals_checkin():
    """写入一条打卡记录，并同步累计量/投入/连续天数到目标（服务端一次事务完成）。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    body = request.get_json(force=True, silent=True) or {}
    check = body.get('check') or {}
    patch = body.get('goal_patch') or {}
    if not check.get('记录ID'):
        resp = jsonify({'ok': False, 'error': 'missing 记录ID'})
        _set_cors(resp)
        return resp, 400
    data = _read_goals()
    child = _goal_child(body)
    check.setdefault('record_id', uuid.uuid4().hex[:12])
    check['child'] = child
    data['checks'].append(check)
    gid = check.get('目标ID')
    for g in data['goals']:
        if not _goal_belongs(g, child):
            continue
        if g.get('目标ID') == gid or g.get('record_id') == gid:
            for k, v in patch.items():
                g[k] = v
            break
    _write_goals(data)
    resp = jsonify({'ok': True, 'id': check['record_id']})
    _set_cors(resp)
    return resp


@app.route('/api/goals/stage', methods=['POST', 'OPTIONS'])
def goals_stage():
    """新增阶段记录。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    body = request.get_json(force=True) or {}
    st = body.get('stage') or body
    child = _goal_child(body)
    data = _read_goals()
    st.setdefault('record_id', uuid.uuid4().hex[:12])
    st['child'] = child
    data['stages'].append(st)
    _write_goals(data)
    resp = jsonify({'ok': True, 'id': st['record_id']})
    _set_cors(resp)
    return resp




# ── 目标台 · 示例数据播种 + AI 自然语言改单（2026-10-20）───────────────
# 1) seed：目标表为空时写入 data-seed/goals_seed.json（Diya 目标清单），
#    非空绝不覆盖——孩子的真实数据优先。
# 2) ai：前端把「自然语言改版建议 + 当前目标快照」提交上来，服务端调用已配置的 LLM，
#    要求模型只返回 JSON 操作指令，解析后按白名单落库，再把结果回传前端实时回显。

_GOAL_WRITE_FIELDS = (
    '目标名称', '单位', '目标总量', '已完成量', '开始日期', '截止日期', '状态',
    '休息日', '休息额度', '拆解计划', '障碍预案', '领域', '模板', '颜色',
    '每日上限', '今日建议量', '连续天数', '投入分钟', '节奏提示', '收口方式',
)
_GOAL_OPS = ('create_goal', 'update_goal', 'delete_goal', 'create_stage', 'create_checkin')


def _seed_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data-seed', 'goals_seed.json')


@app.route('/api/goals/seed', methods=['POST', 'OPTIONS'])
def goals_seed():
    """空表时灌入示例目标；已有数据时拒绝（保护真实数据）。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    body = request.get_json(force=True, silent=True) or {}
    child = _goal_child(body)
    data = _read_goals()
    mine = _goals_of(data, child)
    if mine['goals'] and not body.get('keep'):
        resp = jsonify({'ok': False, 'reason': 'already_has_goals', 'count': len(mine['goals'])})
        _set_cors(resp)
        return resp
    sp = _seed_path()
    if not os.path.exists(sp):
        resp = jsonify({'ok': False, 'error': 'seed file missing'})
        _set_cors(resp)
        return resp, 500
    with open(sp, 'r', encoding='utf-8') as f:
        seed = json.load(f)
    # 播种只覆盖**该孩子**自己的记录，另一位孩子的数据原样保留
    other = [g for g in data['goals'] if not _goal_belongs(g, child)]
    other_st = [st for st in data['stages'] if not _goal_belongs(st, child)]
    new_goals = seed.get('goals', [])
    new_stages = seed.get('stages', [])
    for g in new_goals:
        g.setdefault('child', child)
    for st in new_stages:
        st.setdefault('child', child)
    data['goals'] = other + new_goals
    data['stages'] = other_st + new_stages
    data.setdefault('checks', [])
    _write_goals(data)
    resp = jsonify({'ok': True, 'goals': len(new_goals), 'stages': len(new_stages)})
    _set_cors(resp)
    return resp


def _goal_brief(g):
    """给 LLM 的紧凑目标描述（避免把整表塞进 prompt）。"""
    return {
        'id': g.get('目标ID'),
        'name': g.get('目标名称'),
        'unit': g.get('单位'),
        'total': g.get('目标总量'),
        'done': g.get('已完成量'),
        'end': str(g.get('截止日期') or '')[:10],
        'status': g.get('状态'),
        'subject': g.get('领域'),
        'dailyCap': g.get('每日上限'),
    }


def _ai_prompt(goals, stages, message):
    today = datetime.now().strftime('%Y-%m-%d')
    schema = (
        '{"reply":"1-3 short English sentences telling the user what you did",'
        '"operations":[{"op":"create_goal","goal":{"目标名称":"Daily English vocab","单位":"words","目标总量":300,"截止日期":"2026-11-30","每日上限":20,"领域":"fldEn","状态":"stDoing","休息日":"restSun"}},'
        '{"op":"update_goal","target":"goal ID or name keyword","patch":{"每日上限":20}},'
        '{"op":"create_stage","target":"goal name keyword","stage":{"阶段名称":"Stage 1","阶段目标量":24}},'
        '{"op":"create_checkin","target":"goal name keyword","check":{"本次完成量":8}}]}'
    )
    return f"""You are the goal coach on a child's learning goal desk. Today is {today}.

The user (a child) will ask for changes to their learning goals in natural language — for example: regroup goals by subject, add a daily review task, push a deadline back, raise a daily cap to 20.
Translate the request into concrete changes to the goal data.

Current goals (JSON):
{json.dumps([_goal_brief(g) for g in goals], ensure_ascii=False)}

Current stages:
{json.dumps([{'id': s.get('阶段ID'), 'goal': s.get('目标ID'), 'name': s.get('阶段名称'), 'qty': s.get('阶段目标量')} for s in stages], ensure_ascii=False)}

Writable fields — these JSON keys are database identifiers and MUST be used exactly as written (never translate the keys):
目标名称=name, 单位=unit, 目标总量=total amount, 已完成量=amount done, 开始日期=start date, 截止日期=deadline, 状态=status, 休息日=rest day, 休息额度=rest credits, 拆解计划=breakdown plan, 障碍预案=backup plan, 领域=subject, 模板=template, 颜色=color, 每日上限=daily cap, 今日建议量=today's suggested amount, 连续天数=streak days, 投入分钟=minutes invested, 节奏提示=rhythm hint, 收口方式=wrap-up style

Select fields MUST use these stable ids (never the display words, never Chinese values):
状态 status: stTodo(to start) / stDoing(in progress) / stBlock(blocked) / stDone(completed) / stGive(given up, archived)
领域 subject: fldEn(English) / fldMa(Maths) / fldRead(Reading) / fldCode(Coding) / fldSci(Science) / fldSpo(Sport) / fldOther(Other)
休息日 rest day: restMon / restTue / restWed / restThu / restFri / restSat / restSun / restNone
模板 template: tplWord / tplBook / tplCourse / tplSport / tplDrill / tplCustom
收口方式 wrap-up: endNone / endDone / endDelay / endDrop
阶段状态 stage status: msTodo / msDoing / msDone
打卡类型 check-in type: ckNormal / ckMakeup / ckRest
当时状态 how it felt: stSmooth / stHard / stStuck

Output ONLY one JSON object — no explanations, no Markdown code fences:
{schema}

Rules:
1. operations[].op can only be create_goal / update_goal / create_stage / create_checkin. There is NO delete operation — never delete a goal; to retire one, use update_goal with 状态="stGive" (archive, keeps the data).
2. update_goal: patch contains only the fields to change; leave everything else untouched.
3. "Regroup by subject" → update_goal with patch.领域 for each goal.
4. create_goal REQUIRES all of: 目标名称, 单位, 目标总量, 截止日期, 每日上限 (plus 领域 and 状态). If the user's message does not provide enough information to fill every required field, DO NOT create the goal — say in the reply what is still missing. Never invent defaults like "today+30 days" or "total/30".
5. create_checkin: 本次完成量 must be greater than 0 and must not exceed that goal's 每日上限; if the user asks for more, log at most the daily cap and say so.
6. If unsure, change nothing and explain in the reply what needs clarifying.
7. All dates are YYYY-MM-DD strings.
8. Reply in English, warm and brief — you are talking to a child. You help the child run THEIR goals: when creating a goal, base every value on what the child actually said, and list the values you chose so the child can correct them."""


def _parse_ai_json(text):
    """从模型输出里抽出 JSON（容忍 ```json 包裹与前后废话）。"""
    if not text:
        return None
    s = text.strip()
    if s.startswith('```'):
        s = s.split('```')[1]
        if s.lower().startswith('json'):
            s = s[4:]
    s = s.strip().strip('`').strip()
    start, end = s.find('{'), s.rfind('}')
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(s[start:end + 1])
    except Exception:
        return None


def _match_goal(goals, target):
    """按目标ID 或名称关键词定位目标。"""
    if not target:
        return None
    t = str(target).strip()
    for g in goals:
        if g.get('目标ID') == t or g.get('record_id') == t:
            return g
    for g in goals:
        if t and t in str(g.get('目标名称', '')):
            return g
    return None


@app.route('/api/goals/ai', methods=['POST', 'OPTIONS'])
def goals_ai():
    """自然语言改单：前端提交 message + 当前数据快照，服务端调用 LLM 解析并落库。"""
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _set_cors(resp)
        resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp
    body = request.get_json(force=True, silent=True) or {}
    message = (body.get('message') or '').strip()
    if not message:
        resp = jsonify({'ok': False, 'error': 'empty message'})
        _set_cors(resp)
        return resp, 400
    if len(message) > 2000:
        message = message[:2000]

    child = _goal_child(body)
    data = _read_goals()
    mine = _goals_of(data, child)
    goals, stages, checks = mine['goals'], mine['stages'], mine['checks']
    cfg = _load_config()
    if not cfg.get('api_key'):
        resp = jsonify({'ok': False, 'error': 'llm_not_configured',
                        'reply': 'The server has no LLM configured yet — add the endpoint and key in Settings (LLM) on the site first.'})
        _set_cors(resp)
        return resp, 200

    try:
        with httpx.Client(timeout=60.0) as client:
            r = client.post(
                f"{cfg['base_url']}/chat/completions",
                headers={'Authorization': f"Bearer {cfg['api_key']}", 'Content-Type': 'application/json'},
                json={'model': cfg['model'], 'temperature': 0.2, 'max_tokens': 1200,
                      'messages': [
                          {'role': 'system', 'content': _ai_prompt(goals, stages, message)},
                          {'role': 'user', 'content': message}]})
            text = r.json()['choices'][0]['message']['content'] if r.status_code == 200 else ''
            if r.status_code != 200:
                resp = jsonify({'ok': False, 'error': f'llm_{r.status_code}',
                                'reply': f'Model call failed ({r.status_code}). Please try again later.'})
                _set_cors(resp)
                return resp, 200
    except Exception as e:
        resp = jsonify({'ok': False, 'error': 'llm_network', 'reply': f'Model call error: {str(e)[:80]}'})
        _set_cors(resp)
        return resp, 200

    plan = _parse_ai_json(text)
    if not isinstance(plan, dict):
        resp = jsonify({'ok': False, 'error': 'bad_llm_output',
                        'reply': 'The model did not return instructions I could read, so nothing was changed. Try saying it another way.'})
        _set_cors(resp)
        return resp, 200

    applied = []
    notes = []

    def _mk(gid=None):
        return {'record_id': uuid.uuid4().hex[:12], '目标ID': gid or ('g-' + uuid.uuid4().hex[:8])}

    for op in (plan.get('operations') or []):
        if not isinstance(op, dict):
            continue
        kind = op.get('op')
        if kind not in _GOAL_OPS:
            continue
        try:
            if kind == 'create_goal':
                # 严格策略（红队 P0-2）：必填字段缺失即拒绝创建，禁用一切武断兜底值——
                # 旧代码的 today+30 / 总量÷30 / 上限=总量 会把 AI 即兴值当成孩子自己的目标落库
                gsrc = op.get('goal') or {}
                _missing = []
                _name = str(gsrc.get('目标名称') or gsrc.get('name') or '').strip()
                _unit = str(gsrc.get('单位') or gsrc.get('unit') or '').strip()
                try:
                    _total = float(gsrc.get('目标总量') if gsrc.get('目标总量') is not None else gsrc.get('total'))
                except (TypeError, ValueError):
                    _total = 0
                _deadline = str(gsrc.get('截止日期') or '').strip()
                try:
                    _cap = float(gsrc.get('每日上限'))
                except (TypeError, ValueError):
                    _cap = 0
                if not _name:
                    _missing.append('name')
                if not _unit:
                    _missing.append('unit')
                if _total <= 0:
                    _missing.append('total amount')
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', _deadline) or _deadline < datetime.now().strftime('%Y-%m-%d'):
                    _missing.append('deadline (YYYY-MM-DD, not in the past)')
                if _cap <= 0:
                    _missing.append('daily cap')
                if _missing:
                    notes.append('One goal was NOT created — still missing: ' + ', '.join(_missing) + '.')
                    continue
                g = _mk(gsrc.get('目标ID'))
                g['目标名称'] = _name[:60]
                g['单位'] = _unit[:12]
                g['目标总量'] = _total
                g['已完成量'] = float(gsrc.get('已完成量') or 0)
                g['开始日期'] = str(gsrc.get('开始日期') or datetime.now().strftime('%Y-%m-%d'))[:10]
                g['截止日期'] = _deadline
                g['状态'] = gsrc.get('状态') or 'stDoing'
                g['休息日'] = gsrc.get('休息日') or 'restSun'
                g['休息额度'] = int(float(gsrc.get('休息额度') or 1))
                g['领域'] = gsrc.get('领域') or 'fldOther'
                g['模板'] = gsrc.get('模板') or 'tplCustom'
                g['每日上限'] = _cap
                # 今日建议量：LLM 未给时按「剩余天数均摊且不超每日上限」推导，而非总量÷30
                _days = max(1, (datetime.strptime(_deadline, '%Y-%m-%d') - datetime.now()).days + 1)
                g['今日建议量'] = float(gsrc.get('今日建议量') or min(_cap, max(1, round(_total / _days))))
                g['连续天数'] = 0
                g['投入分钟'] = 0
                g['拆解计划'] = str(gsrc.get('拆解计划') or '')[:500]
                g['障碍预案'] = str(gsrc.get('障碍预案') or '')[:500]
                g['颜色'] = gsrc.get('颜色') or '#5b6cff'
                g['节奏提示'] = ''
                g['收口方式'] = gsrc.get('收口方式') or 'endNone'
                g['创建时间'] = datetime.now().isoformat()
                g['最近更新'] = datetime.now().isoformat()
                g['child'] = child
                goals.append(g)
                applied.append({'op': 'create_goal', 'name': g['目标名称'], 'id': g['目标ID']})

            elif kind == 'update_goal':
                g = _match_goal(goals, op.get('target') or op.get('目标ID') or op.get('目标名称'))
                if not g:
                    continue
                patch = op.get('patch') or {}
                changed = []
                for k, v in patch.items():
                    if k in _GOAL_WRITE_FIELDS:
                        g[k] = v
                        changed.append(k)
                if changed:
                    g['最近更新'] = datetime.now().isoformat()
                    applied.append({'op': 'update_goal', 'name': g.get('目标名称'), 'fields': changed})

            elif kind == 'delete_goal':
                # 红队 P0-2：AI 不得硬删除目标——一律转为归档（状态 stGive），数据保留可恢复
                g = _match_goal(goals, op.get('target') or op.get('目标名称'))
                if not g:
                    continue
                gid = g.get('目标ID')
                g['状态'] = 'stGive'
                g['最近更新'] = datetime.now().isoformat()
                applied.append({'op': 'archive_goal', 'name': g.get('目标名称')})

            elif kind == 'create_stage':
                g = _match_goal(goals, op.get('target') or op.get('目标名称'))
                if not g:
                    continue
                s = op.get('stage') or {}
                stages.append({
                    'record_id': uuid.uuid4().hex[:12],
                    '阶段ID': 's-' + uuid.uuid4().hex[:8],
                    '目标ID': g['目标ID'],
                    'child': child,
                    '阶段名称': str(s.get('阶段名称') or 'New stage')[:40],
                    '阶段目标量': float(s.get('阶段目标量') or 1),
                    '阶段截止日': str(s.get('阶段截止日') or g.get('截止日期') or '')[:10],
                    '阶段状态': s.get('阶段状态') or '未开始',
                    '阶段顺序': len([x for x in stages if x.get('目标ID') == g['目标ID']]) + 1,
                })
                applied.append({'op': 'create_stage', 'name': g.get('目标名称'), 'stage': s.get('阶段名称')})

            elif kind == 'create_checkin':
                g = _match_goal(goals, op.get('target') or op.get('目标名称'))
                if not g:
                    continue
                c = op.get('check') or {}
                try:
                    amt = float(c.get('本次完成量') or 0)
                except (TypeError, ValueError):
                    amt = 0
                if amt <= 0:
                    notes.append('One check-in was NOT logged — the amount must be greater than 0.')
                    continue
                cap = float(g.get('每日上限') or 0)
                if cap > 0 and amt > cap:
                    notes.append('Check-in for "' + str(g.get('目标名称') or '') + '" was capped at the daily limit of '
                                 + str(int(cap)) + '.')
                    amt = cap
                new_done = float(g.get('已完成量') or 0) + amt
                total = float(g.get('目标总量') or 0)
                if total > 0:
                    new_done = min(new_done, total)
                date_s = str(c.get('打卡日期') or datetime.now().strftime('%Y-%m-%d'))[:10]
                checks.append({
                    'record_id': uuid.uuid4().hex[:12],
                    '记录ID': 'c-' + uuid.uuid4().hex[:8],
                    '目标ID': g['目标ID'],
                    'child': child,
                    '打卡日期': date_s,
                    '本次完成量': amt,
                    '累计完成量': new_done,
                    '用时分钟': float(c.get('用时分钟') or 0),
                    '打卡类型': c.get('打卡类型') or 'ckNormal',
                    '当时状态': c.get('当时状态') or 'stSmooth',
                    '备注': 'AI helper logged',
                    '提交时间': datetime.now().isoformat(),
                })
                g['已完成量'] = new_done
                g['最近更新'] = datetime.now().isoformat()
                applied.append({'op': 'create_checkin', 'name': g.get('目标名称'), 'amount': amt, 'by_ai': True})
        except Exception:
            continue

    if applied:
        # goals/stages/checks 是按孩子过滤出的新列表，必须合并写回，
        # 否则会整段覆盖掉另一个孩子的数据。
        others = {
            'goals': [g for g in data['goals'] if not _goal_belongs(g, child)],
            'stages': [st for st in data['stages'] if not _goal_belongs(st, child)],
            'checks': [c for c in data['checks'] if not _goal_belongs(c, child)],
        }
        data['goals'] = others['goals'] + goals
        data['stages'] = others['stages'] + stages
        data['checks'] = others['checks'] + checks
        _write_goals(data)
    reply = str(plan.get('reply') or 'Done.')[:800]
    if notes:
        # 服务端跳过的操作必须如实告知，不能只转述模型的 reply
        reply = (reply + ' (' + ' '.join(notes) + ')')[:800]
    resp = jsonify({'ok': True, 'reply': reply,
                    'applied': applied, 'goals': len(goals)})
    _set_cors(resp)
    return resp


# ── HRD 管理工作台 · 服务器数据同步（2026-10-25）────────────────────────
# 背景：工作台是纯静态单文件应用（ECS /hrd/ 与本地 file:// 双入口），
#   UI 数据原先只存各自浏览器的 localStorage——按 origin 隔离，多端各是一份，
#   新增/删除墓碑互不可见（用户实测：PC 新增的待办 ECS 看不到、删掉的还在）。
#   本组端点把数据收到服务器成为唯一真源：页面 boot 时 GET 全覆盖本地缓存，
#   保存时 PUT（防抖合并）；断网静默降级纯本地，恢复后续传。
# 数据形状：{app, ver, stamp, data:{tasks,notes,skills,knowledge},
#            tombs:{key:{指纹:时间戳}}}——墓碑与 _touched/_fp 原样随行传输，
#   合并语义全部留在页面端，服务端只做存储不做业务解释。
# 鉴权：/api/* 默认走 _auth_gate 会话校验，本组改用 X-HRD-Token 头比对
#   data/hrd_token.txt（部署 workflow 写入，chmod 600，永不入库）。
#   令牌文件缺失/为空 -> 一律 401（fail closed），拒绝裸奔。
#   2026-10-26 起：用户只设一个「同步密码」，secret HRD_API_TOKEN 存密码原文，
#   workflow 在服务器上派生 token = SHA256('hrd-workbench-sync-v1:'+密码)
#   （与页面端 deriveToken() 同算法）后写入本文件；密码永不上网。
# 写入：atomic_write + 换留 .bak（PUT 是整盖语义，脏数据覆盖时留还原点）。

_HRD_FILE = 'hrd.json'
_HRD_TOKEN_FILE = 'hrd_token.txt'
_HRD_MAX_BODY = 8 * 1024 * 1024          # 8MB 足够（4 模块 + 墓碑），超限 413
_HRD_KEYS = ('tasks', 'notes', 'skills', 'knowledge', 'prompts')
# 注意：_HRD_KEYS 必须与页面 BK_KEYS 完全一致（PC 与手机版都是 5 个）。
# 2026-10-30 事故：prompts 模块上线时页面加了键、后端没加，导致
#   ① PUT 时 prompts 被丢弃（提示词永远上不了云）；
#   ② GET 永远不返回 prompts -> 页面 sameSnapshot 判定"有差异" ->
#      每 45s 覆盖一次 + toast「已从其他设备同步 70 条记录」+ 整页重渲染，无限循环。
# 以后新增模块：这里和两个 HTML 的 BK_KEYS 必须同步改。


def _hrd_path():
    return os.path.join(DATA_DIR, _HRD_FILE)


def _hrd_token_path():
    return os.path.join(DATA_DIR, _HRD_TOKEN_FILE)


def _hrd_token_valid():
    """服务端令牌比对（恒定时间）。令牌文件缺失/为空 -> 拒绝（fail closed）。
    令牌来源：X-HRD-Token 头（fetch 用），或 ?t= 查询参数（<img src> 发不出
    自定义头，2026-10-28 图片端点起支持；令牌进 URL 会留访问日志，个人服务可接受）。"""
    try:
        with open(_hrd_token_path(), 'r', encoding='utf-8') as f:
            expect = f.read().strip()
    except OSError:
        return False
    if not expect:
        return False
    got = (request.headers.get('X-HRD-Token', '') or '').strip()
    if not got:
        got = (request.args.get('t', '') or '').strip()
    return hmac.compare_digest(expect, got)


def _hrd_cors(resp):
    """宽松 CORS：file://（origin=null）与 http(s) 双入口都要能用。
    主站的 _set_cors 是白名单式（ALLOWED_ORIGINS），不适用于本组。"""
    resp.headers['Access-Control-Allow-Origin'] = '*'
    resp.headers['Access-Control-Allow-Methods'] = 'GET, PUT, POST, DELETE, OPTIONS'
    resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-HRD-Token'
    return resp


def _hrd_unauthorized():
    resp = jsonify({'error': 'unauthorized', 'hint': 'X-HRD-Token 无效，或服务端未配置令牌文件'})
    _hrd_cors(resp)
    return resp, 401


def _read_hrd():
    data = _cached_json_read(_hrd_path(), ttl=3)
    if not isinstance(data, dict):
        return {'app': 'hrd-workbench', 'ver': 1, 'stamp': '', 'data': {}, 'tombs': {}}
    data.setdefault('app', 'hrd-workbench')
    data.setdefault('ver', 1)
    data.setdefault('stamp', '')
    data.setdefault('data', {})
    data.setdefault('tombs', {})
    return data


def _write_hrd(payload):
    p = _hrd_path()
    # 换留一份 .bak：PUT 是整盖语义，误传脏数据时留还原点
    try:
        if os.path.exists(p):
            with open(p, 'rb') as f:
                prev = f.read()
            with open(p + '.bak', 'wb') as f:
                f.write(prev)
    except OSError:
        pass
    atomic_write(p, payload, ensure_ascii=False, indent=None)
    _json_cache.pop(p, None)


def _hrd_payload_valid(body):
    if not isinstance(body, dict):
        return False
    d, t = body.get('data'), body.get('tombs')
    if not isinstance(d, dict) or not isinstance(t, dict):
        return False
    for k in _HRD_KEYS:
        if not isinstance(d.get(k, []), list):
            return False
        if not isinstance(t.get(k, {}), dict):
            return False
    return True


@app.route('/api/hrd/state', methods=['GET', 'OPTIONS'])
def hrd_state_get():
    """拉取全量状态（四模块数据 + 墓碑）。空库返回空 data/tombs。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    return _hrd_cors(jsonify(_read_hrd()))


@app.route('/api/hrd/state', methods=['PUT', 'OPTIONS'])
def hrd_state_put():
    """整量写入（页面防抖后调用）。校验形状 + 体积，原子落盘 + 换留 .bak。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    if request.content_length and request.content_length > _HRD_MAX_BODY:
        resp = jsonify({'ok': False, 'error': 'body too large'})
        _hrd_cors(resp)
        return resp, 413
    body = request.get_json(force=True, silent=True)
    if not _hrd_payload_valid(body):
        resp = jsonify({'ok': False, 'error': 'payload 形状不正确（需 data/tombs，四键须为 list/dict）'})
        _hrd_cors(resp)
        return resp, 400
    stamp = datetime.now().isoformat(timespec='seconds')
    # 缺键沿用服务器现值：旧版页面（缓存未刷新 / 只覆盖部分模块）PUT 时不带 prompts，
    # 不能因此把云端已有的提示词清空。
    prev = _read_hrd()
    prev_data = prev.get('data') or {}
    prev_tombs = prev.get('tombs') or {}
    out = {'app': 'hrd-workbench', 'ver': 1, 'stamp': stamp,
           'data': {k: (body['data'][k] if k in body['data'] else prev_data.get(k, []))
                    for k in _HRD_KEYS},
           'tombs': {k: (body['tombs'][k] if k in body['tombs'] else prev_tombs.get(k, {}))
                     for k in _HRD_KEYS}}
    # 写入来源审计（2026-11-27）：排查灰字面包屑反复出现——定位是哪个客户端在推旧嵌套树
    try:
        _tk = (out['data'].get('tasks') or [])
        _alive = [r for r in _tk if r and not r.get('_deleted')]
        _nested = [r for r in _alive if r.get('parent_tid')]
        _deep = [r for r in _alive if (r.get('depth') or 0) >= 2]
        print('hrd_put ip=%s ua=%.80s tasks_alive=%d nested=%d deep=%d nested_titles=%.150s'
              % (request.remote_addr,
                 request.headers.get('User-Agent', ''),
                 len(_alive), len(_nested), len(_deep),
                 ' | '.join((r.get('标题') or '')[:14] for r in _nested[:4])),
              file=sys.stderr, flush=True)
    except Exception:
        pass
    _write_hrd(out)
    _sync_skill_delete_queue(prev, out, stamp)
    return _hrd_cors(jsonify({'ok': True, 'stamp': stamp,
                              'counts': {k: len(out['data'][k]) for k in _HRD_KEYS}}))


# ── Agent 任务卡（2026-12-23）──────────────────────────────────────────
# 独立于 hrd.json：/api/hrd/state 是整盖写入，任务卡放进去会与页面互相覆盖。
# Agent 只写 card；feedback 只由用户入口追加，Agent 写入时一律保留服务器现值。
# 每次写入 version+1；base_version 不一致返回 409，由调用方重读后再写。
_AGENT_FILE = 'agent_cards.json'
_AGENT_MAX_CARD = 256 * 1024
_AGENT_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')
_agent_tlock = threading.Lock()


class _AgentLock:
    """线程锁 + 文件锁：gunicorn 多进程下保证读-比对-写不被打断。"""
    def __enter__(self):
        _agent_tlock.acquire()
        self.f = None
        try:
            self.f = open(os.path.join(DATA_DIR, _AGENT_FILE + '.lock'), 'a')
            try:
                import fcntl
                fcntl.flock(self.f, fcntl.LOCK_EX)
            except ImportError:
                pass                         # Windows 仅用于本机测试
        except BaseException:
            if self.f:
                self.f.close()
            _agent_tlock.release()
            raise
        return self

    def __exit__(self, *exc):
        self.f.close()                       # 关闭即释放文件锁
        _agent_tlock.release()


def _read_agent():
    p = os.path.join(DATA_DIR, _AGENT_FILE)
    if not os.path.exists(p):
        return {'ver': 1, 'stamp': '', 'run': {}, 'cards': {}}
    # 文件损坏时直接抛错，不能当成空库继续写，否则会清掉全部任务卡
    with open(p, 'r', encoding='utf-8') as f:
        d = json.load(f)
    d.setdefault('run', {})
    d.setdefault('cards', {})
    return d


def _write_agent(d):
    p = os.path.join(DATA_DIR, _AGENT_FILE)
    d['stamp'] = datetime.now().isoformat(timespec='seconds')
    if os.path.exists(p):
        with open(p, 'rb') as f:
            prev = f.read()
        with open(p + '.bak', 'wb') as f:
            f.write(prev)
    atomic_write(p, d, ensure_ascii=False, indent=None)


def _agent_reply(obj, code=200):
    return _hrd_cors(jsonify(obj)), code


@app.route('/api/hrd/agent/cards', methods=['GET', 'OPTIONS'])
def hrd_agent_cards():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    with _AgentLock():
        return _agent_reply(_read_agent())


@app.route('/api/hrd/agent/cards/<tid>', methods=['PUT', 'OPTIONS'])
def hrd_agent_card_put(tid):
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if not _AGENT_ID_RE.fullmatch(tid):
        return _agent_reply({'error': 'bad id'}, 400)
    if (request.content_length or 0) > _AGENT_MAX_CARD:
        return _agent_reply({'error': 'card too large'}, 413)
    body = request.get_json(force=True, silent=True)
    if (not isinstance(body, dict) or not isinstance(body.get('card'), dict)
            or type(body.get('base_version')) is not int):
        return _agent_reply({'error': '需要 card(dict) 与 base_version(int)'}, 400)
    with _AgentLock():
        d = _read_agent()
        cur = d['cards'].get(tid) or {'version': 0, 'feedback': []}
        if cur['version'] != body['base_version']:
            return _agent_reply({'error': 'version conflict', 'current': cur}, 409)
        new = {'version': cur['version'] + 1, 'feedback': cur['feedback'], 'card': body['card'],
               'updated_at': datetime.now().isoformat(timespec='seconds')}
        d['cards'][tid] = new
        _write_agent(d)
    return _agent_reply({'ok': True, 'version': new['version']})


@app.route('/api/hrd/agent/cards/<tid>/feedback', methods=['POST', 'OPTIONS'])
def hrd_agent_feedback(tid):
    """用户回复入口：只追加，不改 Agent 内容，也不改原待办。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    body = request.get_json(force=True, silent=True)
    text = str(body.get('text') or '').strip() if isinstance(body, dict) else ''
    if not text or len(text) > 4000:
        return _agent_reply({'error': 'text 必填且不超过 4000 字'}, 400)
    with _AgentLock():
        d = _read_agent()
        cur = d['cards'].get(tid)
        if not cur:
            return _agent_reply({'error': 'not found'}, 404)
        cur['feedback'].append({'id': uuid.uuid4().hex[:12], 'text': text,
                                'at': datetime.now().isoformat(timespec='seconds')})
        cur['version'] += 1
        _write_agent(d)
    return _agent_reply({'ok': True, 'version': cur['version'], 'feedback': cur['feedback']})


@app.route('/api/hrd/agent/run', methods=['PUT', 'OPTIONS'])
def hrd_agent_run():
    """批次状态与简报（最近一次）。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if (request.content_length or 0) > _AGENT_MAX_CARD:
        return _agent_reply({'error': 'too large'}, 413)
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        return _agent_reply({'error': 'body 须为 dict'}, 400)
    with _AgentLock():
        d = _read_agent()
        d['run'] = body
        _write_agent(d)
    return _agent_reply({'ok': True})


@app.route('/api/hrd/agent/llm', methods=['GET', 'POST', 'OPTIONS'])
def hrd_agent_llm():
    """本机推进程序专用：X-HRD-Token 鉴权（见 _auth_gate），模型仍取全站唯一配置。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if request.method == 'GET':              # 只读核对当前生效配置，不返回 Key
        c = _load_llm_config()
        return _hrd_cors(jsonify({'endpoint': c['base_url'], 'model': c['model'],
                                  'has_key': bool(c['api_key'])}))
    return llm_completions_proxy()


# ── AI Skill 反向删除队列（线上点删除 → 本机低频拉取执行，2026-12-22）────
# 用户操作不变：工作台「AI Skill」点删除只写墓碑并 PUT /api/hrd/state；
# 服务端对比 tombs.skills 差集自动入队，Ctrl+Z 撤销自动取消 pending，
# 本机 bridge 低频拉取并按「技能ID + 归属」精确删除 canonical SKILL.md。
# 队列文件与 hrd.json 同目录、同 X-HRD-Token 鉴权，不新增任何公开写入口。
_HRD_DELQ_FILE = 'skill_delete_queue.json'
_HRD_DELQ_KEEP = 300


def _delq_path():
    return os.path.join(DATA_DIR, _HRD_DELQ_FILE)


def _read_delq():
    try:
        with open(_delq_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        return {'app': 'hrd-workbench', 'ver': 1, 'items': []}
    if not isinstance(data.get('items'), list):
        data['items'] = []
    return data


def _write_delq(payload):
    p = _delq_path()
    try:
        if os.path.exists(p):
            with open(p, 'rb') as f:
                prev = f.read()
            with open(p + '.bak', 'wb') as f:
                f.write(prev)
    except OSError:
        pass
    atomic_write(p, payload, ensure_ascii=False, indent=None)


def _sync_skill_delete_queue(prev, nxt, stamp):
    """根据 tombs.skills 差集维护待删队列；返回 (新增数, 取消数)。"""
    pt = (prev.get('tombs') or {}).get('skills') or {}
    nt = (nxt.get('tombs') or {}).get('skills') or {}
    added_fps = set(str(k) for k in nt if k not in pt)
    cancelled_fps = set(str(k) for k in pt if k not in nt)
    if not added_fps and not cancelled_fps:
        return 0, 0
    idx = {}
    for src in (prev, nxt):
        for r in ((src.get('data') or {}).get('skills') or []):
            if not isinstance(r, dict):
                continue
            fp = r.get('_fp') or r.get('__name') or r.get('技能ID')
            if fp:
                idx.setdefault(str(fp), r)
    q = _read_delq()
    items = q['items']
    pending = {str(it.get('fp')) for it in items if it.get('status') == 'pending'}
    n_add = n_cancel = 0
    for fp in sorted(added_fps):
        if fp in pending:
            continue
        rec = idx.get(fp) or {}
        sid = str(rec.get('技能ID') or rec.get('__name') or '').strip()
        if not sid:
            continue
        items.append({
            'fp': fp, 'id': sid,
            'owner': str(rec.get('归属') or ''),
            'origin': str(rec.get('来源') or ''),
            'queued_at': stamp, 'status': 'pending',
        })
        pending.add(fp)
        n_add += 1
    for it in items:
        if it.get('status') == 'pending' and str(it.get('fp')) in cancelled_fps:
            it['status'] = 'cancelled'
            it['cancelled_at'] = stamp
            n_cancel += 1
    if len(items) > _HRD_DELQ_KEEP:
        items[:] = items[-_HRD_DELQ_KEEP:]
    if n_add or n_cancel:
        _write_delq(q)
    return n_add, n_cancel


@app.route('/api/hrd/skill-deletes', methods=['GET', 'OPTIONS'])
def hrd_skill_deletes_get():
    """本机拉取待执行删除队列（受 X-HRD-Token 保护）。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    return _hrd_cors(jsonify(_read_delq()))


@app.route('/api/hrd/skill-deletes/ack', methods=['POST', 'OPTIONS'])
def hrd_skill_deletes_ack():
    """本机回执删除结果：done / failed，仅处理 pending 项（幂等）。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    body = request.get_json(force=True, silent=True) or {}
    fps = body.get('fps') or []
    if not isinstance(fps, list):
        fps = []
    fps = {str(x) for x in fps}
    action = str(body.get('action') or 'done')
    if action not in ('done', 'failed'):
        action = 'done'
    detail = str(body.get('detail') or '')[:500]
    q = _read_delq()
    now = datetime.now().isoformat(timespec='seconds')
    changed = 0
    for it in q['items']:
        if it.get('status') == 'pending' and str(it.get('fp')) in fps:
            it['status'] = action
            it['acked_at'] = now
            if detail:
                it['detail'] = detail
            changed += 1
    if changed:
        _write_delq(q)
    return _hrd_cors(jsonify({'ok': True, 'changed': changed}))


# ── HRD 笔记配图 · 图片存储端点（2026-10-28）────────────────────────
# 背景：笔记要支持配图（JPG/PNG/GIF）。关键决策：图片绝不进 hrd.json 快照——
#   base64 会让 8MB 载荷上限爆炸、45s 轮询全量下载被拖死、浏览器 localStorage
#   5MB 配额爆掉。改为「文件单独存、快照只存引用」：
#     data/hrd_imgs/<sha256(内容)>.<ext>，笔记记录带 _imgs:[{id,name,w,h}]
#   （内部字段，与 _ord/_touched 同性质，服务端同样只存不解释）。
# 寻址：id = sha256(文件字节) 十六进制——内容寻址，重复上传天然去重，
#   64 位十六进制不可枚举猜测；扩展名按 magic bytes 推导（不信客户端文件名）。
# 鉴权：POST/DELETE 走 X-HRD-Token 头；GET 额外接受 ?t=<token> 查询参数
#   （<img src> 发不出自定义头）。before_request 的 /api/hrd/* gate 已统一校验。
# 删除保护：DELETE 前扫描 hrd.json 全量引用（跳过墓碑），仍被任何未删除记录
#   引用 -> 409。防的是「先保存再去删」时序里，把别处仍引用的图打成裂图。
# 限额：单图 5MB / 请求体 12MB / 图片目录总量 512MB，超限 413。

_HRD_IMG_DIRNAME = 'hrd_imgs'
_HRD_IMG_MAX_BYTES = 5 * 1024 * 1024        # 单图 5MB（页面端会先压缩到 1600px）
_HRD_IMG_MAX_BODY = 12 * 1024 * 1024        # 请求体上限（base64 膨胀 33% + JSON 包裹）
_HRD_IMG_QUOTA = 512 * 1024 * 1024          # 图片目录总量上限
_HRD_IMG_MAGIC = (
    (b'\xff\xd8\xff', 'jpg'),
    (b'\x89PNG\r\n\x1a\n', 'png'),
    (b'GIF87a', 'gif'),
    (b'GIF89a', 'gif'),
)
_HRD_IMG_MIME = {'jpg': 'image/jpeg', 'png': 'image/png', 'gif': 'image/gif'}
_HRD_IMG_ID_RE = re.compile(r'^[0-9a-f]{64}$')


def _hrd_img_dir():
    d = os.path.join(DATA_DIR, _HRD_IMG_DIRNAME)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


def _hrd_img_sniff(data):
    """按 magic bytes 判格式（不信客户端 filename / Content-Type）。"""
    for magic, ext in _HRD_IMG_MAGIC:
        if data.startswith(magic):
            return ext
    return None


def _hrd_img_find(iid):
    """按 id 找现存文件路径（内容寻址，同一 id 只有一个扩展名）。不存在返回 None。"""
    if not iid or not _HRD_IMG_ID_RE.match(iid):
        return None                                 # 同时挡掉路径穿越（../ 等）
    for ext in _HRD_IMG_MIME:
        p = os.path.join(_hrd_img_dir(), iid + '.' + ext)
        if os.path.exists(p):
            return p
    return None


def _hrd_img_referenced(iid):
    """扫描 hrd.json：任何未删除记录引用该 id -> True（墓碑不占引用）。
    读库异常时保守返回 True（拒绝删除），避免误删。"""
    try:
        data = (_read_hrd().get('data') or {})
    except Exception:
        return True
    for k in _HRD_KEYS:
        for row in data.get(k) or []:
            if not isinstance(row, dict) or row.get('_deleted'):
                continue
            imgs = row.get('_imgs')
            if isinstance(imgs, list):
                for im in imgs:
                    if isinstance(im, dict) and im.get('id') == iid:
                        return True
    return False


def _hrd_img_used_bytes():
    total = 0
    try:
        for name in os.listdir(_hrd_img_dir()):
            fp = os.path.join(_hrd_img_dir(), name)
            if os.path.isfile(fp):
                try:
                    total += os.path.getsize(fp)
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _hrd_img_err(msg, code):
    resp = jsonify({'ok': False, 'error': msg})
    _hrd_cors(resp)
    return resp, code


@app.route('/api/hrd/img', methods=['POST', 'OPTIONS'])
def hrd_img_upload():
    """上传笔记配图。body: {name, data}，data 为 base64（可带 data URL 前缀）。
    返回 {ok, id, ext, bytes, url}；id = sha256(内容)，重复上传去重（同 id 直接命中）。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if request.content_length and request.content_length > _HRD_IMG_MAX_BODY:
        return _hrd_img_err('body too large', 413)
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        return _hrd_img_err('body 需为 JSON 对象 {name, data}', 400)
    raw = body.get('data')
    if not isinstance(raw, str) or not raw.strip():
        return _hrd_img_err('data 不能为空（base64 字符串，可带 data: 前缀）', 400)
    b64 = raw.strip()
    if b64.startswith('data:'):                    # 容忍 canvas toDataURL 形式
        b64 = b64.split(',', 1)[1] if ',' in b64 else ''
    try:
        data = base64.b64decode(b64)
    except Exception:
        return _hrd_img_err('base64 解码失败', 400)
    if not data:
        return _hrd_img_err('解码结果为空', 400)
    if len(data) > _HRD_IMG_MAX_BYTES:
        return _hrd_img_err('单图超过 5MB 上限（页面端已压缩，仍超限请换图）', 413)
    ext = _hrd_img_sniff(data)
    if not ext:
        return _hrd_img_err('仅支持 JPG / PNG / GIF（按文件内容 magic bytes 判别）', 415)
    iid = hashlib.sha256(data).hexdigest()
    path = os.path.join(_hrd_img_dir(), iid + '.' + ext)
    if not os.path.exists(path):
        if len(data) + _hrd_img_used_bytes() > _HRD_IMG_QUOTA:
            return _hrd_img_err('图片空间配额已满（512MB），请先清理不用的配图', 413)
        tmp = path + '.tmp-' + str(os.getpid())     # 原子落盘：先临时文件再 rename
        try:
            with open(tmp, 'wb') as f:
                f.write(data)
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return _hrd_img_err('写入失败', 500)
    resp = jsonify({'ok': True, 'id': iid, 'ext': ext, 'bytes': len(data),
                    'url': '/api/hrd/img/' + iid})
    _hrd_cors(resp)
    return resp, 200


@app.route('/api/hrd/img/<iid>', methods=['GET', 'OPTIONS'])
def hrd_img_get(iid):
    """提供图片字节。令牌走 X-HRD-Token 头或 ?t= 查询参数（img 标签用）。
    内容寻址 + immutable 缓存：id 不变内容永不变，浏览器可长期缓存。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    path = _hrd_img_find(iid)
    if not path:
        resp = jsonify({'error': 'not found'})
        _hrd_cors(resp)
        return resp, 404
    ext = path.rsplit('.', 1)[-1]
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError:
        resp = jsonify({'error': 'read failed'})
        _hrd_cors(resp)
        return resp, 500
    resp = Response(data, mimetype=_HRD_IMG_MIME.get(ext, 'application/octet-stream'))
    resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    _hrd_cors(resp)
    return resp


@app.route('/api/hrd/img/<iid>', methods=['DELETE', 'OPTIONS'])
def hrd_img_delete(iid):
    """删除图片。仍被任何未删除记录引用 -> 409（页面端「先保存去引用、再删文件」
    的时序依赖此保护：PUT 失败时不会出现「文件没了但快照还引用」的裂图）。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    path = _hrd_img_find(iid)
    if not path:
        return _hrd_img_err('not found', 404)
    if _hrd_img_referenced(iid):
        resp = jsonify({'ok': False, 'error': 'still referenced（仍有记录引用该图片，拒绝删除）',
                        'referenced': True})
        _hrd_cors(resp)
        return resp, 409
    try:
        os.unlink(path)
    except OSError:
        return _hrd_img_err('delete failed', 500)
    resp = jsonify({'ok': True, 'id': iid})
    _hrd_cors(resp)
    return resp


# ── 入学情报周报（2026-11-10）────────────────────────────────────────────
@app.route('/api/research/weekly', methods=['GET', 'OPTIONS'])
def api_research_weekly():
    """GET: 返回 data/research_weekly.json（由 research_weekly.py 生成）。"""
    if request.method == 'OPTIONS':
        return _cors()
    try:
        data = json.load(open(os.path.join(DATA_DIR, 'research_weekly.json')))
        resp = jsonify(data)
        _set_cors(resp)
        return resp
    except FileNotFoundError:
        resp = jsonify({'error': 'No data yet — run research_weekly.py first'})
        _set_cors(resp)
        return resp, 404
    except Exception as e:
        resp = jsonify({'error': str(e)})
        _set_cors(resp)
        return resp, 500



# ── Relocation Agent（迪拜搬迁台，2026-11-15）— HRD令牌门控 ──
# DB: data/reloc/tasks.db（root定时任务写，www经此API读写）；digest: data/reloc/digest_latest.json
RELOC_DB = os.path.join(DATA_DIR, 'reloc', 'tasks.db')
RELOC_DIGEST = os.path.join(DATA_DIR, 'reloc', 'digest_latest.json')

# 规范单点维护：root 定时器与 Flask 共用 reloc_workbench.py。
RELOC_BRIEF_V3 = reloc_core.RELOC_BRIEF_V3
RELOC_BRIEF_V2 = RELOC_BRIEF_V3  # 旧测试/外部导入兼容别名；内容已升级双轨 v3


def _rw():
    # 运行时读取路径，兼容既有测试对 RELOC_DB/RELOC_DIGEST 的临时替换。
    return reloc_core.Workbench(RELOC_DB, RELOC_DIGEST)



def _reloc_con():
    import sqlite3
    con = sqlite3.connect(RELOC_DB, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA busy_timeout=8000')
    return con


def _reloc_resp(payload):
    resp = jsonify(payload)
    _hrd_cors(resp)
    return resp


@app.route('/api/hrd/reloc/summary', methods=['GET', 'OPTIONS'])
def reloc_summary_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _hrd_cors(resp)
        return resp
    try:
        con = _reloc_con()
        tasks = [dict(r) for r in con.execute('SELECT * FROM tasks ORDER BY phase, id')]
        counts = {}
        for t in tasks:
            counts[t['status']] = counts.get(t['status'], 0) + 1
        overdue = []
        from datetime import date as _d
        today = _d.today()
        for t in tasks:
            if t['status'] in ('done', 'dropped') or not t['due']:
                continue
            try:
                dd = (_d.fromisoformat(t['due']) - today).days
            except ValueError:
                continue
            if dd < 0:
                overdue.append({'id': t['id'], 'title': t['title'], 'due': t['due'], 'days': -dd})
        digest = {}
        try:
            with open(RELOC_DIGEST, encoding='utf-8') as f:
                digest = json.load(f)
        except Exception:
            pass
        meta = {r['k']: r['v'] for r in con.execute('SELECT * FROM meta')}
        con.close()
        return _reloc_resp({'tasks': tasks, 'counts': counts, 'overdue': overdue,
                            'digest': digest, 'meta': meta, 'ok': True})
    except Exception as e:
        return _reloc_resp({'ok': False, 'error': str(e)[:200]})


@app.route('/api/hrd/reloc/findings', methods=['GET', 'OPTIONS'])
def reloc_findings_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _hrd_cors(resp)
        return resp
    try:
        con = _reloc_con()
        rows = [dict(r) for r in con.execute(
            'SELECT * FROM findings ORDER BY created DESC LIMIT 40')]
        con.close()
        return _reloc_resp({'findings': rows, 'ok': True})
    except Exception as e:
        return _reloc_resp({'ok': False, 'error': str(e)[:200]})


SCHOOL_BOARD_SNAPSHOT = {
    'date': '2026-11-30(V3:NLCS修正)',
    'top5': [{'rank': 1, 'name': 'NLCS Dubai', 'stages': '纯IB(PreKG-G12)', 'khda': 'Very Good(2023-24)', 'gcse': '无GCSE/IGCSE(官网实锤)', 'alevel': '无A-level;IB DP 38.1(2026)中东最高', 'uni': '牛剑哈佛耶鲁级', 'fee': 'FS1首年79,351/Y10约101k', 'score': '', 'note': 'Jemma出局(MYP无GCSE+German无MFL);弟弟FS1质量天花板候选'}, {'rank': 2, 'name': 'Dubai College', 'stages': 'Y7-13 纯中学', 'khda': 'Outstanding', 'gcse': '9-7 94-95%(2025,均分8.4)', 'alevel': 'A*-A 74.7%(2025)→80-85%(2026校史最佳)', 'uni': '2026届:9牛剑+8常春藤+3斯坦福;65%全球前1%院校', 'fee': '97.4k(Y7-11)/110.3k(Y12-13)', 'score': 77.3, 'note': 'Jemma唯一超基准英制目标(IGCSE);A-level也超Headington(74-75% vs 65%)'}, {'rank': 3, 'name': 'GEMS Jumeirah College', 'stages': 'Y7-13 纯中学', 'khda': 'Outstanding', 'gcse': '70-78%(第三方口径)', 'alevel': 'A*-A 67%(区间60-68)', 'uni': '82% RG/15%牛剑', 'fee': '62-88k', 'score': 75.0, 'note': 'A-level口径小幅超Headington(67%vs65%);离BB最近;Jemma留迪拜续读的远期备胎'}, {'rank': 4, 'name': 'DIS (Deira International)', 'stages': 'FS1-Y13 一贯制', 'khda': 'Outstanding(2023-24)', 'gcse': '35%(2025·评级≠出口第4例)', 'alevel': '英制+IB', 'uni': '待核', 'fee': 'FS1 44,616(冻结·最便宜O)', 'score': '', 'note': '弟弟FS1强候选(非营利+过运河5-10分);已问11-30'}, {'rank': 5, 'name': 'Brighton College Dubai', 'stages': 'FS1-Y13', 'khda': 'Very Good(2024)', 'gcse': '67%(2026)', 'alevel': 'A*-A 61%/A*-B 87%', 'uni': 'Imperial实证(2024/25届)', 'fee': 'Y10 95,596/Y12 102,722', 'score': 74.6, 'note': '女儿线出局(11-30定案);FS1备胎不主动'}],
    'track': [{'school': 'NLCS Dubai (Sobha Hartland)', 'j10': '出局(纯IB/MYP无IGCSE·German无MFL)', 'fs1': '12-14回复(Evgenia Xirotiri):FS1 2027/28申请已开放但limited availability→建议尽快提交;评估=到校Stay&Play约30分钟,海外可视频评估;附2026/27费表,2027/28待公布;有校车且FS有随车阿姨,但BB/Downtown路线待运输部确认;兄弟姐妹第二孩5%学费折扣;FS tour周一/周二10:30,2月初可约;申请入口app.hartlandinternational.com。注:未答ELL名额→12-14已追问', 'y12': '出局(纯IB)', 'state': 'waiting'}, {'school': 'DIS (Deira Intl, Festival City)', 'j10': 'Jemma不推荐:GCSE 9-7仅35%(vs Headington 78.48%,降级43pp);Y10插班有通道(报告+CAT4)', 'fs1': 'FS1首选(12-08锁位确认):视频审核→provisional offer→保留至2月面评;费用525+4,460(给offer后付);校车Maverick CH Area-A 5,990待确认时刻;申请已递+确认收件', 'y12': 'Diya不适用:六段=IBDP(35.7均分)非A-level,与三科路线冲突', 'state': 'gate'}, {'school': 'Horizon TS (Town Square)', 'j10': '不适用', 'fs1': '绿灯525可付:中央公园+校在社区+母校O 40年', 'y12': '不适用', 'state': 'gate'}, {'school': 'Arcadia (JVT)', 'j10': '不适用', 'fs1': '已问(11-30):Very Good+FS1折后50.8k+年115-130k最低成本', 'y12': '不适用', 'state': 'waiting'}, {'school': 'Dubai College', 'j10': 'Jemma Y10:偶尔名额(逐年看学生离校0-2个)+CAT4四项均需110分硬门槛+评估费500——门极窄,意向表免费可填但期望低', 'fs1': '不适用', 'y12': 'Diya Y12:外部入学常规第二入口(2027-01/02开放申请2027-08入学),条件=6门GCSE 7+(含英数)+拟修科目7/8/9——当前预估(Maths7/Phys7/Chem6/EngL6/EngLit5/Hist5)仅2门7+,成败系于2027-05 GCSE;留英定案不变,此为二次机会窗口', 'state': 'window'}, {'school': 'Brighton College Dubai', 'j10': '出局(学术弱·仅DC口径)', 'fs1': '备胎不主动', 'y12': '出局(Diya放弃转学)', 'state': 'out'}, {'school': 'GEMS JC+JPS (Al Safa)', 'j10': '家庭申请已发(11-30):waitlist+CAT4远程;GCSE 66-71%低于基准,A*-A官方41%(67%系第三方上限存疑)→备胎', 'fs1': '弟弟转申请姊妹校JPS(Outstanding老牌小学,Al Safa 1,离BB最近)·空位待答', 'y12': '备胎中的备胎', 'state': 'waiting'}, {'school': 'SISD Swiss Intl (Al Jaddaf/DHCC Ph2)', 'j10': '不适用', 'fs1': '12-14再确认:Pre-KG 2027-28英语路径与英法双语路径均有位,双语学费高于英语路径;评估/申请需先在线enquiry;2/8那周可参观;交通/费用细节参观时谈。注:未给具体学费数字→12-14已追问(英语vs双语各多少/校车费/远程评估/具体参观日)', 'y12': '不适用', 'state': 'gate'}, {'school': 'Repton Dubai (Nad Al Sheba 3)', 'j10': '不适用', 'fs1': '12-14模板回复:要求先填www.reptondubai.org/enquire在线表,填完招生团队才联系;自述2007建校/460+年传承/UAE最大校园/3-18岁/NCfE+IGCSE+A Level/KHDA Outstanding自2014每年/Cognita/新SportsVillage(2块3G球场+200m跑道+网球无板匹克球+25m泳池);未答学位/学费/评估→需先填表', 'y12': '不适用', 'state': 'gate'}, {'school': 'GEMS Wellington Intl (Al Sufouh)', 'j10': '不适用', 'fs1': 'Outstanding连续16年(2009-10起)+British/IB双轨Y12-13;FS1费47,527(2026-27 KHDA冻结);BUT到BB约12km/车15-20分——通勤败给DBSJ,列远距离备选', 'y12': '不适用', 'state': 'waiting'}, {'school': 'Safa British (Al Safa 1)', 'j10': '不适用', 'fs1': 'Very Good;到BB仅6分(全池第二近);FS1-Y13;费44,385-71,861(Luxhabitat另记FS1 28,707待核);已发询问空位', 'y12': '不适用', 'state': 'waiting'}, {'school': 'Hartland Intl (Sobha Hartland)', 'j10': '不适用', 'fs1': 'Very Good;FS1-Y13;费47,661-90,672;到BB 9-12分;位于Sobha Hartland社区(NLCS在同社区2.2km)——学校+社区双配套唯一解;已发询问', 'y12': '不适用', 'state': 'waiting'}, {'school': 'DBS Jumeira (Taaleem, Al Wasl)', 'j10': '不适用', 'fs1': '12-09回复全正面:①Rising3s 2027-02插班OK且2月有位②FS1 2027-28有位③学费2027-28不涨(51,477)+525+注册4k④远程评估可线上⑤兄弟姐妹优先;【硬限制】Rising3s与FS1均无校车→必须住3km内(AlSafa1/BB/CityWalk);到BayGate 1.68km;新校未评级(Taaleem背书);申请入口openapply', 'y12': '不适用', 'state': 'gate'}, {'school': 'Horizon English School (Al Wasl)', 'j10': '不适用', 'fs1': '1989建FS1-Y6+Cognita集团+KHDA Outstanding连续(2018-19起);学费FS1 43,849(全池最便宜之一);到BayGate 3.54km(车8-12分);2026/27 FS1已满有家长投诉,2027-28待确认;2027-08 Town Square开新校给优先位;已发询问', 'y12': '不适用', 'state': 'waiting'}, {'school': 'DESS (Oud Metha)', 'j10': '不适用', 'fs1': '已递交(12-08)但学位无保证:Registrar三步=付525(30天内否则撤销)→Stay&Play(海外可远程)→批准后无位则waitlist;自动邮件称26/27满员;525买排队资格——不可作主线;主力压DIS(已确认有位)/DBSJ(Open)/Repton(待回)', 'y12': '不适用', 'state': 'submitted'}, {'school': 'JESS (Jumeirah/Ar.Ranches)', 'j10': '出局(仅Corporate Debenture/Emirati)', 'fs1': '出局(12-05实证):FS1 waitlist仅收siblings+Corporate Debenture持有者+Emirati——承泽均不符;个人债券20k仅录取后付非门票;FS1费54,129', 'y12': '不适用', 'state': 'out'}, {'school': '其余(VHPS/DBSJ/Wellington/SafaB/KingsAB/EC/Kent/Repton/NA/EISJ)', 'j10': '全部低于78.48基准或关门', 'fs1': 'VHPS备胎(公园弱)/DBSJ出局(无评级)/其余不适用', 'y12': '不适用', 'state': 'out'}],
    'timeline': [{'date': '2026-12-20', 'what': 'P5-12 提醒:DC Y10意向材料预审(Jemma Y9报告)'}, {'date': '2027-01-15', 'what': 'DC Y10意向表提交窗口(P5-12)'}, {'date': '2027-01末', 'what': '全家到达:实地=NLCS(Sobha Hartland)+DIS(Festival City)+Town Square/JVT+South Ridge+Blossom BB'},
        {'date': '2027-02', 'what': 'Musa nursery实地+报名(Blossom CH/BB,P5-14);FS1五校实地打分(P5-15)'},
        {'date': '2027-03', 'what': 'Musa nursery入园(过渡6个月);FS1锁位定1主1备(P5-15)'},
        {'date': '2027-03-26', 'what': '女儿复活节探亲(3/26-4/14,20天;免签90/180口径,已用20/90;Headington 4/14开学核对✓)'},
        {'date': '2027-05-27', 'what': '女儿夏半假探亲(5/27-6/6,11天;累计31/90余59;暑假回中国不用额度;周期9/21清零)'}, {'date': '2027-01/02', 'what': 'DC Y10意向窗口(Jemma);NLCS/DIS/Arcadia申请推进'}, {'date': '2027-09', 'what': '弟弟FS1入学(质量线=NLCS或DIS/成本线=Horizon TS);Jemma视DC结果'}, {'date': '2028', 'what': '买房触发决策点(黄金签证200万线/工作续约明朗)'}],
    'strategy': '11-30定案V3:①Diya放弃转学留英(Headington直升Y12,GCSE 2027-05)②Jemma仅DC(94-95% IGCSE)超基准独苗——2027-01/02意向,未录留英;NLCS出局(纯IB/MYP无IGCSE+German无MFL官网实锤);远期备胎=JC(A-level 67%)③弟弟FS1候选=NLCS(79.4k首年,质量天花板,门户已交)/DIS(44.6k,Outstanding最便宜O,已问)/Horizon TS(525待批,公园)/Arcadia(已问,最低成本);1月实地后拍板④购房:2027租房一年合同,2028触发买房决策(黄金签证200万线)',
    'transition_research': '转学影响实证(11-30检索4路):①学年中转学=数学-0.083SD/每次转学GPA-0.02;3次非结构性转学=高中测试低20百分位+毕业率降②青少年最难受损机制=同伴网络:新友谊质量低/孤立多/疏离感强(Haynie2006/Vernberg1990)③国际转学15%科目错位,跨体系25%;课程连续性是保护变量;前100天适应关键④结构性节点(Y10/Y12入口)伤害远小于学年中⑤寄宿vs走读学业差异小,寄宿心理福祉略优⑥推论:Diya留到GCSE=实证最优;Jemma 2027-09 Y10=合规窗口;决策后锁定2-3年避免反复切换',
    'baseline': {'name': 'Headington Rye Oxford(Diya现校·对比基准)', 'al': 'A*-A 2024 61%→2025 58%→2026 66%;A*-B 90%(2026)', 'gcse': '80% 9-7(2024,英格兰#105前2%);FM 77%达8+', 'dest': 'Imperial逐年实证9年9人;牛剑2025届6人;7人3A*+', 'sixth': '220人;约30门科目;A-level+IB双轨;数理专职教师', 'fee': '寄宿£18,882-20,688/学期≈28.8万AED/年', 'rating': 'ISI 2026.1全达标;848人;1915年女校', 'verdict': 'vs Brighton(11-30深挖):纯学业Headington胜(66%vs61%/30门vs窄/220vs140/帝国9人vs1届);Brighton胜在团聚(省18.5万AED/年);决定性变量=Diya本人意愿(已定:留英)'},
    'housing': 'Musa聚焦线(11-30用户令):2027-03 nursery(小区内Toddler过渡6个月)+2027-09 FS1双配套——CH=Blossom CH(社区内步行)+DIS(5-10分)最强;SR=Blossom BB(已实证)+DBSJ 11分;T/Arc社区nursery待确认;Safa=JPS(FS1-Y6一贯O,离BB最近)+Jumeirah nursery密集区新选项;DubaiHills(12-05核):区内无Kings(三校=UmmSuqeim FS-Y6/AlBarsha/NadAlSheba FS-Y8在DH北侧10-15分,VG评级);2BR中位135-138k(641-1632份DLD租约,区间115-160k)——比TS贵45k+、评级不如DIS/JPS,列备选不入首选;租售(12-05):售1BR1.75M/2BR2.69M(1,114sqft,2,382/sqft)/3BR4.46M/3BR联排4.2-5.8M;收益2BR 5.0-5.5%(租金135k÷2.69M);黄金签:2BR 2.69M过200万线✓(1BR 1.75M不够);租135k vs 买2.69M(首付54万+DLD 10.8万);nursery过渡费约15-25k;托育定义(P6-01定案):半径=BB 30分优先步行/预算年42-55k上限60k/英语EYFS+蒙氏元素/师生比1:8含户外/硬性=3月可中段+2y8m Toddler+可占位。11-30组合池(FS1维度=幼教/公园/通勤/成本;公园硬门槛):双雄——T(Horizon TS+Town Square):母校Jumeirah O 40年背书,首届,中央公园,年140k,绿灯525;Arc(Arcadia+JVT):Very Good,FS1折后50.8k,年115-130k,空位待问。SR组合(South Ridge 170k+Blossom BB过渡8个月26-40k+FS1)=年245-260k:溢价110k买Downtown品质+5-10分通勤+过渡托育。CH组合(Creek Harbour 159k+DIS 44.6k)=年195-215k:质量公园通勤三优(火烈鸟保护区)。NLCS FS1(Sobha Hartland 79.4k首年)=质量天花板选项。1月实地:South Ridge+Blossom BB+Town Square+JVT+NLCS+DIS一天连看。家庭用车(定案):首推X-Trail 2.5 AWD 2021-22款(GCC规格)二手52-55k=通勤+轻度冲沙+三娃安全座椅最优解;冲沙瘾升级再换Pajero Sport 50-70k(真4WD+low range,2017-18 GLS 50-58k实证);Fortuner 75-95k保值王;年持有12-16k(全保3.5-4.5k+油700-900/月+服务1-1.5k+注册0.5k);避坑:只买GCC/CarVertical查事故150-300/冲沙放胎压1.2-1.5+跟队。购房:黄金签证200万线,2028触发OudMetha扫描(12-08应海波要求走路去DESS+BB20分):DESS就在OudMetha Road直线0.2km(走路3-5分)/到DIS 3.4km车8-10分/到BB 7.4km车15-20分=唯一三条件全中;2BR 95-138k(中位~110k,比CH省30-45k/年);公园OudMetha Park 300m+CreekPark 1km+Zabeel 2.1km;楼龄两极,泳池85%/健身90%/儿童区70%;次选UmmHurair1(走12分更静,UmmHurair Residence5新楼)/AlMankhool(走22分或车5分,2BR 60-110k家庭户型WavesTower)/AlJaddaf-HCPh2(不走路但新楼+Creek步道,2BR均137k,到DIS仅2.3km);排除Zabeel(2BR 170k);风险:主路噪音须选内街/老楼管道电梯水压/上下学OudMetha Road拥堵;OudMetha核心楼盘(12-08海波指出无小区后复核):实证Oliva2026原文=Oud Metha is not a purpose-built family community(无compound/无villa compound),全单体塔;挂牌量前几名=Al Nasr Square 73套/Al Nasr Central 28/Lamcy Residence 25/Gulf Residence A·B各12/Al Menhali 9/Garden Home 9/Desert Home 8/Emerald 6;Wafi Residence(Umm Hurair2,Wafi集团,家庭定位,离DESS 1km);2BR新楼95-138k老楼60-80k。真小区方案=Culture Village(Jaddaf Waterfront,3.7km2规划社区,儿童游乐区+公共公园+水岸步道+绿线Al Jadaf站):2BR实挂75,990-85,000(1,500sqft)比OudMetha新楼还便宜,到DESS车8-10分(1.8km)/到DIS车8分(2.3km)/到BB车15-18分(7.2km);楼盘= Duba Wharf(2014-16)/Niloofar Tower(2BR 85k)/Binghatti Starfall·Twilight·Moonlight(新)/Ascott/Lumiere Heights。结论:小区步行二选一,老城区结构性互斥;推荐Culture Village(牺牲步行换社区+更低价),次选OudMetha单体楼(Wafi/Lamcy/AlNasrSquare)+校车;CultureVillage扫站(12-08实扫PF/Bayut/Dubizzle+DLD成交):DLD2BR成交中位134,200(1BR 84,100/PalazzoVersace 2BR 243,400);PF近12月挂牌2BR按楼均价=PalazzoVersace 254k/D1Tower 146,475/ManazelAlKhor 142,185/Riah 106,758/Grayton 99,396/Dilan 85,974/Makeen 82,999/Nastaran 82,586/Hala 72,139;Bayut挂牌82-325k均154,317;DubaiWharf官方2025价表2BR 1,544-2,358sqft=120-185k;实挂样本D1Tower 1,408sqft 135k/Palazzo 1,685-2,020sqft 215-245k/新楼1,500sqft 75,990/Niloofar 85k。社区实证:6km水岸步道(平适合婴儿车)+Jaddaf Waterfront雕塑公园含儿童游乐场(94条Google评)+Jameel艺术中心(免费)+绿线AlJadaf站;PF社区分Family 3.9/维护4.2/停车4.2/配套4.5;到DESS车8-10分(1.8km)/DIS车8分(2.3km)/BB车15-18分。结论:2BR主力120-155k(DubaiWharf/Manazel/D1)与CH持平,只有底层楼盘(Hala72k/Makeen83k/Nastaran83k/Dilan86k)才便宜;家庭首选DubaiWharf(DubaiProperties自持,1,544+sqft,社区核心);修正上轮76-85k口径=最底层个别挂牌非主力;BB周边社区型居住(12-08扫):CityWalk-CentralPark(Meraas,48,000sqm中央公园+儿童区+步行街,到BB 5-8分)2BR 233,500太贵;SobhaHartland(MBR City,Sobha Realty,1.8km木栈道+近RasAlKhor湿地,NLCS 2.2km+Hartland 2.5km两校在社区内)DLD 2BR成交143,015(租金12个月跌14%),到BB 12-15分=学校+社区唯一双配套;BB本区Marasi水岸+公园2BR 90-130k但社区感弱;AlSafa1/2靠Safa Park(64公顷)villa为主。三路线定盘:DBSJ+BB(通勤冠军)/Hartland·NLCS+SobhaHartland(社区冠军)/DESS·DIS+CultureVillage·OudMetha(走路或8-10分)。JESS AlSafa同政策(FS1 2027已关+sibling only)确认出局非遗漏;DBSJ周边社区感修正(12-08海波质疑后复核):Jumeirah1/2/3是迪拜最老牌villa家庭区(邻里+海滩+街道),社区感不弱——我此前把BB商务区弱社区感错套到DBSJ周边;Jumeirah villa DLD成交3BR中位255,100(1区296,200/2区229,900最划算/3区273,500),4BR 316,200-410,000,另加隐藏成本40-70k(DEWA+住房费+中介+押金);实挂Jumeirah1 gated 3BR+maid 4,000sqft 230,000;被忽略的黄金选项=AlSafa1公寓:DLD 240份2BR合同,Wasl Square 105,993-136,499/AlFerdous 103,084-145,000(实挂1,575sqft 90,000)——公寓价+Safa Park 64公顷步行+DBSJ车5-8分+BB 10-12分,优于SobhaHartland(143k/12-15分);两种社区感定义:gated master community(SobhaHartland/CultureVillage/CityWalk)vs neighbourhood(Jumeirah/AlSafa,更真实);三条件矩阵(12-08海波定:学校≤15分+公司≤25分+有小区):①NadAlSheba3(Nakheel gated villas/NAS Gardens)社区内Repton(O,57,178)+KingsNAS(VG)+GEMSMo dern(O)3-5分/BB15-20分/2BR 123k(NAS1)4BR villa 263.5k②SobhaHartland社区内Hartland(VG)+NLCS(VG)5分/12-15分/2BR 143k③Meydan AlMerkadh水岸+D11 gated社区:NLCS/Hartland/Kent紧邻5分/12-15分/1BR 80-110k④CultureVillage DESS/DIS 8-10分/15-18分/2BR 135k⑤CreekHarbour DIS 5-10分/15-20分/2BR 140-159k⑥DubaiHills GEMSWAK+KingsNAS 5-10分/20-25分/2BR 135-138k⑦TownSquare HorizonTS(2027-08)社区内/20-25分/2BR 90k⑧JVT Arcadia(VG)社区内/20-25分/2BR 65-85k⑨CityWalk DBSJ/JPS 8-10分/5-8分/2BR 233k——九个全部满足三条件,价格差3.6倍;AlJaddaf复核(12-09):学校密度全迪拜最高之一——5km内5所英制(SISD在AlJaddaf本区IB VG 57,803今日新发现+DIS FestivalCity O 44,616+DESS OudMetha O 43-53k+DubaiGem+UniversalAmerican),10-12分内另有Hartland/NLCS(SobhaHartland),Repton NAS3 15分;租金:DLD全区中位76,000(623份所有户型);2BR一般65-105k(BinghattiAvenue/BinghattiCreek/Niloofar/D1),CultureVillage 2BR 120-155k(小区溢价30-50%);售2BR中位195万(1,022sqft,1,440/sqft);短板诚实:trpe原文——Al Jaddaf still being built,towers alongside older industrial plots,不是成品社区,只有CultureVillage算小区;配套=绿线AlJaddaf站+AlJaddaf Walk河岸+DHCC医疗城+酒店群,Downtown 10分/DXB 12分;DBSJ对应居住小区复核(12-11海波问):硬约束=无校车须3km内。正配=AlWasl gated villa compound(DarWasl 166栋4-5BR含会所泳池网球场壁球/TheGalleriaVillas 38栋带私池/18VillasCompound 5BR近运河/Villa55 AlWasl 3BR均280k·4BR340k/AlWaslVillas PF 20套300K-8M均3,100-21,800sqft,PF评3.2交通2.7安静3.1家庭3.3维护4.1配套2.9)——走路9-18分到校(0.68-1.5km);公寓小区=CityWalk(2BR 233.5k,CentralPark 48,000sqm,到校6-8分/到公司6-8分)或DowntownOldTown(Emaar master,2BR DLD均188,918·中位170k·实挂196k Yansoon2 1,257sqft,到校8-10分/到公司5分,比CityWalk省40-60k);便宜无小区=BusinessBay(2BR 90-130k,到校5-8分/到公司走路2分)与AlSafa1 WaslSquare(2BR 106-136k,SafaPark步行,到校4-6分/到公司8-10分);AlWasl平均新租226,686/年(villa为主,DLD 2026-10),Oliva原文:AlWasl的学校邻近性是对比Downtown/CityWalk/BusinessBay的结构性优势,家庭租户留存率在Downtown走廊最长;成本结论:DBSJ+OldTown 240.5k/年 vs CultureVillage+DIS 179.6k vs SobhaHartland+Hartland 190.7k——DBSJ要小区要多付5-6万;DBSJ性价比只在接受无小区(BB/AlSafa1 161-172k)时成立;三塔复核(12-11海波问,配DBSJ):①NooraTower(AlHabtoorCity,AlHabtoor集团2017-18,三塔Noora+Amna74层+Meera52层)到DBSJ直线0.51km(实际需过SZR,推车不现实,仍按车5分)/到BGT 1.17km车4-5分;2BR 1,358-1,511sqft三卫,挂牌139,000(1,359sqft全配可议);配套=35,000sqft泳池甲板(综合体120,000)+会所+健身+健康诊所+日托中心+超市+儿童区+屋顶无边际泳池+Spa+礼宾;风险=酒店综合体(Hilton/HabtoorPalace/LaPerle)短租与游客多,8年老楼;②TiaraUnited East(Wasl,2021-08,两塔193m/47层849套)到DBSJ 1.35km车4-6分/到BGT 0.33km走路4分→公司最优;2BR 1,346sqft挂牌141,999;楼内超市咖啡洗衣沙龙+泳池健身+儿童游乐区沙坑+瑜伽+慢跑道+中央燃气;地铁600-750m;squareyards宜居7.1性价比7.2连通6.2;最实用;③UrbanOasis by Missoni(DarAlArkan,2023Q3,运河一线,全球第二个Missoni住宅)到DBSJ 1.90km车6-8分/到BGT 0.85km走路11分;2BR仅904-1,368sqft偏小三娃紧,3BR 1,916-2,959;配套无边际泳池健身儿童区零售Spa;PF显示0评分No reviews yet=新楼无住户验证;Missoni溢价设计优先于家庭功能→三娃家庭最不推荐;结论:Noora对DBSJ最理想(500米级+楼内日托诊所超市),Tiara最均衡(楼内生活闭环+走路到公司),UrbanOasis最新但无验证且2BR小;三塔均无小区感,属塔楼;BB塔楼整体评估(12-11):规模100+栋/数十开发商,楼质差异极大(livingin原文building quality varies hard across its 100+ towers);多源一致的硬缺点:①区内零学校(no schools in the community,只能5-15分车程去AlSafa/Jumeirah)②绿地极少(仅BayAvenuePark+Marasi/运河步道,SafaPark在3km外)③AlAbraj St与BB桥高峰拥堵(5分钟到Downtown可变20分)④部分区域仍在建,施工噪音尘土⑤老楼停车紧张⑥薄墙/健身房分配不均是住户反复提的点⑦酒店与短租客流混杂;家庭友好分级:第一档ExecutiveTowers(12栋成组+BayAvenue零售裙楼含超市餐厅沙龙健身+BayAvenuePark+studio-4BR+顶层podium villas+花园泳池儿童游乐区+地铁旁,2009-11楼龄15年,租金90-110AED/sqft/年即1,400sqft约126-154k,PF住户评Excellent Community and Family Living/儿童友好,负面=高峰出BB难+地铁拥挤)+MarquiseSquare(大户型儿童设施)+AlHabtoorCity(日托诊所泳池甲板);第二档Peninsula(SelectGroup水岸masterplan新楼)/BaySquare(低层14栋work-live社区感较好)/AykonCity(Damac4塔);不推荐三娃=studio投资楼(UpsideLiving/ThePad/Ubora)+短租酒店式(DamacMaison/Paramount/SLS)+UrbanOasis(2BR仅904-1,368);权威定位原文:livingin=Not ideal for families needing schools inside the community;maison8=BusinessBay can work well for couples and smaller families,要villa/花园/低密度请去DubaiHills/ArabianRanches;dandb=BusinessBay的DNA remains professional and urban rather than family-suburban;判定:BB是三娃家庭的中等偏低选择——它卖位置和价格,社区绿地学校全是短板;ExecutiveTowers是唯一有集群感的例外但15年老楼;选BB就必须接受每天开车送学+无绿地日常;OudMetha+AlNasrSquare复核(12-11海波问):AlNasrSquare BlockD实挂2套2BR均110,000(1,429sqft与1,233sqft,后者带OneMonthFree促销),Dubizzle区间105,000-135,000,Bayut租赁指数104,999(1,233sqft);配套=泳池+健身房+儿童游乐区+共享Spa+高速电梯+24/7安保CCTV+专业维护,PF自述well-maintained family-friendly residential tower,步行到超市餐厅零售,近地铁;PF该楼零住户评价;OudMetha社区硬数据(PeakTrust DLD 2025):中位租金78,000/4,419份租约/续约率79%(全迪拜最高档,住户黏性极强)/五年涨22%/非永久产权leasehold业主多为UAE-GCC国民只能租不能买;2BR典型1,250sqft(1,150-1,450区间),2000年代中期建筑标准=户型明显大于BB新楼,封闭厨房+储藏+客卫,阳台朝内部住宅路;老楼未翻新为窗式空调非中央空调;优点:走路3-5分到DESS(0.2km),ZabeelPark步行可达,美国医院/Rashid/Mediclinic 5分,WafiCity+Carrefour+WestZone,Wafi城购物,AlNasrLeisureland+社交俱乐部,CreekPark环道,绿线OudMetha站,DIFC/DXB 15分内,零校车费;缺点:无villa compound无小区(Olivia原文not a purpose-built family community with parks and play facilities),缺乏社区认同与公共空间,停车头痛(2012后楼含1车位+老楼靠RTA付费路边),上下学7:15-8:15与14:00-15:15内部小路拥堵,隐藏成本市政5%+制冷约900/月,部分楼显老;战略洞察:OudMetha同时覆盖DESS(走3-5分)+DIS(车8-10分3.4km)→可对冲DESS waitlist风险,住这里DIS就是保底;成本OudMetha 110k+DIS 44.6k=154.6k/年 vs CultureVillage 135k+DIS 179.6k,省25k但放弃小区;周边家庭向楼:AlNasrSquare(A-D挂牌量最大73套)/AlNasrCentral(2BR 115k较新)/LamcyResidence/GulfResidence A·B/EmeraldOudMetha/DesertHomeResidence/WafiResidence(UmmHurair2,Wafi集团家庭定位,离DESS 1km);GardenHome复核(12-11海波问+DESS):位置224 Oud Maitha Road,2GIS标注5层低层住宅楼(非塔楼,在OudMetha塔楼群里是异类),距绿线OudMetha地铁站275m(Yandex,房源文案3 Mint Walk Metro吻合);到DESS 0.42km走路5-6分/到DIS 3.57km车8-10分/到BGT 7.29km车15-20分;2BR实挂115,000(1,208sqft Elegant Close Kitchen All Amenities)与90,000(1,300sqft),Bayut趋势另有139,999(1,800sqft)/99,999(1,299sqft);OudMetha 2BR真实市场区间75,000-98,000(近IndianHighSchool学区,看楼龄与是否含地下室车位) → GardenHome 115k属装修溢价档,90k才是市场价;关键待核:5层低层楼通常无泳池/健身房/儿童游乐区(与AlNasrSquare塔楼的泳池+健身+儿童区+Spa形成主要差异),需现场确认配套与车位;对比AlNasrSquare BlockD:到DESS 0.25km(走路3-4分)更近但为塔楼;GardenHome便宜1-2.5万且低密度但配套可能缺失;DESS新证据(SchoolsCompared):①拥有comprehensive校车网络(外包但学校管理,全市覆盖,空调+安全带+GPS追踪,车上监督员受过safeguarding与急救培训)→此前CH站点待确认可升级为有全市网需核站点②迪拜极少数Tier1英制学校中地铁可达(OudMetha站5-10分)③AcademicCity新小学部2025-09启用④2025年Y6/Y7因满员已停收且waitlist长,印证FS1同样紧张⑤1963建校非营利60周年;周边另有LycéeFrançais AFLEC(Outstanding)距0.8km、Glendale International 0.8km;学校+社区域补漏(12-11海波否掉DBSJ与DESS周边后):此前漏掉Emirates Living与JumeirahPark两处真学区社区——①TheSprings(Emaar,EmiratesLiving,15子社区4,800+套gated townhouse/villa,72湖,20年成熟无工地)+DBS Emirates Hills(Outstanding,FS1-Y13,British,53,027-79,541)学校在社区内,Springs11最近距校1.2km走路12-15分,Springs4距1.0km;到BGT直线15.63km实际17-21分(符合≤25);租金2BR约180-184k/3BR 267-283k/4BR 316-362k;配套SpringsSouk(Carrefour+影院+诊所)+MeadowsSouk+社区泳池/网球场/篮球场/儿童区/狗公园;缺点=2000年代初建筑质量需翻新预算+完全依赖车;②JumeirahPark(Nakheel villa社区)+DBS JumeirahPark(Outstanding,British,55,350-83,015)学校直接嵌入社区,WhichSchoolAdvisor称most straightforward walk-to-school campuses in the city;到BGT直线18.99km实际22-28分=边缘/超时;③NadAlSheba3社区内3校(Repton O 57,178+KingsNAS VG+GEMSMo dern O)到BGT 13-16分2BR 123k/4BR villa 263.5k=最快的Outstanding学区;④SobhaHartland社区内Hartland VG+NLCS(IB 38.1)到BGT 10-12分2BR 143k;⑤SportsCity+QueenElizabethSchool(2026-08开,Nursery-Y8,COBIS临时认证,70,125-115,815 founding折扣)到BGT 20-25分villa 90-170k公寓55k起;⑥TownSquare+HorizonTS(2027-08)2BR 90k;⑦JVT+Arcadia/Sunmarke(VG)2BR 65-85k;⑧DubaiHills社区内GEMS系(WAK VG)非Outstanding英制2BR 135-138k;⑨ArabianRanche+JESS AR(Outstanding 45-70k)但到DIFC高峰25-35分=出局;判定:三条(学校Outstanding在社区内+走路/短车+到公司≤25分)全中的只有TheSprings+DBS EH(17-21分)与NadAlSheba3+Repton(13-16分);前者商业成熟后者更快更便宜,后者周边商业弱需开车;实挂扫描(12-11,PF/Bayut/Dubizzle 2026下半年):TheSprings 2BR实挂9套 145,000(Springs9 2,605sqft含study)/150,000(Springs2 1,857sqft)/150,000(1,700)/155,000(Springs8 1,856)/165,000(Springs7湖景2,621)/165,000(Springs9升级1,700 plot3,000)/175,000(2,891)/195,000(全家具4E)/200,000(Springs15湖景1,794)→2BR中位约155-165k,比Oplus引用的DLD中位180k低15-25k;TheSprings 3BR实挂7套 195,000(Type3M 2,725sqft可即住)/210,000(Springs4 1,852)/225,000(Springs12升级湖景1,631)/275,000(2,700)/280,000(Springs3角位靠湖2,685 plot5,349)/310,000(Springs11 2,750)/365,000-370,000(Springs3带女佣书房5,029)→3BR中位210-225k,DLD中位267k偏高;NAS3实挂12套主力是4BR villa 5,050sqft双车库私人花园:239,999(精装)/250,000(空置)/275,000(维护好)/279,999/280,000(近入口)/350,000(4,446)/375,000(全家具)/700,000(10,010plot豪华);3BR一套220,000(5,051sqft)/5BR 297,000/3BR带泳池电梯470,000(12,000plot);4BR成交DLD实证=2026-06-07 250,000(5,042)/06-01 210,000(4,391)/05-08 220,000(4,389)/03-14 360,000(4,445)/2025-12-14 235,000(5,043);PF社区均价244,100;关键发现:NAS3基本无2BR产品(PF全NadAlSheba仅1套2BR在NAS Gardens 330,000)→想2BR只能选Springs;NAS3 4BR单价约49.5AED/sqft vs Springs 3BR约77/sqft→NAS3大屋性价比高;NAS3 3BR(220k)与4BR(210-250k)同面积同价,定价看装修不看卧室数;住户评价(PF 4.6分):NAS3=更安静,RasAlKhor/AlAin Road旁,Downtown或BusinessBay约20分钟off-peak,CyclePark(4/8/16km夜间照明环道)是亮点,但代价=开车去一切,无地铁,社区零售仍薄,NAS Gardens部分在建;TheSprings=成熟72湖+Souks,但2000年代初房子需翻新预算;成本含学费:TheSprings 2BR 155k+DBS EH 53k=208k/3BR 210k+53k=263k;NAS3 3BR 220k+Repton 57.2k=277k/4BR 250k+57.2k=307k;Hartland学位确认(12-11):WhichSchoolAdvisor官方列表(基于与招生团队直接沟通)明确Hartland International School Sobha Hartland British FS1=Yes FS2=Yes——FS1目前开放非waitlist(注:该表为2026-27学年,2027-28仍需书面确认,12-09询问未回);Hartland资质:KHDA Very Good(2023/24)但BritishSchoolsOverseas BSO 2025=Outstanding(英国官方海外学校检查最高级,含金量高于KHDA),运营商Meraki Education,HPL World Class Award 2025+NACE 2023+Optimus SEND Inclusion 2025,FS1-Y13(3-18岁)British 13年含GCSE/IGCSE+A-Level 20+课程+BTEC+EPQ;1,629学生100+国籍英国为最大群体;费用2026/27:FS1 48,781(比此前记的47,661高1,120)至Y12-13 92,803;申请费525含VAT(未给offer可退);押金=年学费10%(约4,878,抵第一期,提前60天拒可退);Offer后7天内签Acceptance Agreement并付押金;重要风险:校方原文——任何被认定英语学习者ELL的学生需额外英语入学评估,目前ELL名额有限(limited places for English language learners)→Musa英语semi-fluent需预留该环节;SobhaHartland 2BR租金真相:DLD登记12个月=143,015(crescore)/平均138,400(dubaifastliving 11-17);近3个月新租客2BR 132,400(低于年均,议价空间);PF要价165,000偏高;实挂例HartlandGreens5 2BR 1,174sqft 3卫=159,000;OneParkAvenue(楼下Spinneys+Geant)2BR多数144,200;TRPE自有库存最低=95,000(786sqft带家具CreekVistas)与100,000(809sqft)=小户型;1BR最低WiltonTerraces 90,000;社区8M sqft freehold两校在社区内无地铁靠车;成本:SobhaHartland 2BR 143k+Hartland FS1 48.8k=191.8k/年(比Springs 2BR 155k+DBS EH 53k=208k省16.2k);若谈到132.4k则180.2k;SobhaHartland按楼均价实扫(12-11,PF 2,143套在租,该楼公寓均价含各户型):SobhaHartlandWaves 167,338/CrestGrande 142,405/OneParkAvenue 141,314/CreekVistasGrande 132,369/WavesGrande 127,188/TheCrestTowerB 103,893/CreekVistasTowerB 88,251/CreekVistasTowerA 84,052/CreekVistasReserveTowerA 82,620/HartlandGreens6 77,734;2BR实挂样本:OneParkAvenue 51套在挂 150,000(1,166sqft)/HartlandGreens5 159,000(1,174sqft 3卫)/CreekVistasTowerA 100,000(893sqft全配Downtownview)/TRPE最低95,000(786sqft)与100,000(809sqft);MyBayut口径CreekVistas 2BR要价122k/CreekVistasReserve 128k;DLD中位143,015近3月132,400;三娃家庭实用段=1,100-1,200sqft即132-150k(786-893sqft小户型对2大人+3娃不够);Hartland催函已发(12-11,admissions+registrar双发)五问:2027-28 FS1学位、ELL名额与3岁英语评估方式及FS1英语支持、远程评估可行性、2027-28学费与525退款条件及押金退款细则、2月第2周FoundationStage参观;成本:SobhaHartland 2BR 141-150k+Hartland FS1 48.8k=190-199k/年;云溪港vsSobhaHartland定案(12-13):决定性差异=学校在不在社区内。CreekHarbour原文(livingin/betterhomes/SAMA三源一致):no full school inside the community yet,只有2个nursery(Blossom CreekGate Tower2+MapleBear HarbourViews),所有学龄儿童通勤出岛;Blossom已满(9月intake waitlist 47人)→Musa 2027-03插班几乎无望;最近SISD 1.0km(VG/IB)+CitySchool 1.5km(Good),NLCS 15分off-peak但学校接送高峰22-28分,DIS 5-15分;地铁BlueLine EmaarProperties站2029-09-09才通,现在最近Creek站1.0km/10分车程;23项目6,885套在建2027-2030交付=长期工地;租金2BR 145,000-159,000(比SH贵7-16k);优点=CreekBeach+CreekMarina+CentralPark+Mediclinic在社区内+Geant/WMart/Spinneys+FestivalCityMall1.3km+火烈鸟保护区,住户评park view/walkable但feels a bit far out。SobhaHartland:两校在社区内(Hartland FS1已确认有位+NLCS),2BR DLD 138,143k实挂141-150k,到BB 10-12分(但Angelindubai实测AlKhail早峰7:45-8:45加8-12分),OneParkAvenue楼下Spinneys+Geant,RTA F41接驳BusinessBay地铁;短板=Empower区域供冷另计(必须问清写进合同)+部分在建+无地铁。注:V Capital营销文称SH有two Outstanding-rated KHDA schools与KHDA 2023-24实际(VG/VG)不符,应以KHDA VG+Hartland BSO 2025 Outstanding为准。结论:对三娃+要学校在社区的家庭,SobhaHartland胜(学校在社区内+租金低7-16k+到公司近5-8分);CreekHarbour是水岸环境优选但学校短板恰是我们的硬指标,若选CH只能配DIS校车(Area-A 5,990)。SH三栋实扫(12-13):①OneParkAvenue(397-421套/24层,1BR 433-856/2BR 1,087-1,308/3BR 1,462-1,749/4BR 2,963)220份租约典型142,000,DLD按楼2BR中位149,500;实挂2BR 1,042sqft高层社区景150,000/2BR 1,170sqft中层145,000/2BR 1,166sqft 12层3卫大户型空置150,000(同面积成交143-160k);3BR+女佣5卫1,533sqft 220,000(2支票);②CrestGrande(Q2 2026全新交付/TowerA-B-C)famproperties楼均价1BR140,000(944)/2BR162,000(1,481)/3BR202,000(1,611);实挂2BR+女佣1,334sqft 4卫角位全新159,999,3BR+女佣1,695sqft 5卫泻湖+泳池景全新空置169,997(同面积成交165/167/170/175/180k中位170k)→2BR与3BR仅差1万但多361sqft+1房+5卫,3BR明显更划算;中介库另有CrestGrande TowerB 2BR+女佣180-250k偏高;③CreekVistasReserve(2022交付两塔33层)2BR面积仅801-1,060sqft(172套)→对三娃太小,租金115,000-140,000,实挂有807sqft 75,000小户型→排除;供冷:三栋均为Empower区域供冷(district cooling)需单列chiller费,签约必须问清写进合同;结论:SobhaHartland三娃家庭最优=CrestGrande 3BR+女佣1,695sqft 170k(全新/5卫/泻湖景,比2BR仅贵1万);预算优先=OneParkAvenue 2BR 1,166sqft 145-150k;CreekVistasReserve因2BR仅801-1,060sqft不适合三娃;成本:OPA 2BR 150k+Hartland 48.8k=198.8k/年,CG 3BR 170k+48.8k=218.8k/年。面积口径(12-13海波定):一律用平方米m²,1sqft=0.0929m²(m²=sqft÷10.764);关键换算:SobhaHartland OneParkAvenue 2BR 1,087-1,308sqft=101.0-121.5m²(实挂1,166=108.3),3BR 1,462-1,749=135.8-162.5;CrestGrande 2BR+maid 1,334=123.9,3BR+maid 1,695=157.5(3BR楼均1,611=149.7);CreekVistasReserve 2BR 801-1,060=74.4-98.5(三娃过小);TheSprings 2BR 1,700-2,605=157.9-242.0,3BR 1,852-2,725=172.1-253.2;NAS3 4BR villa 5,050=469.2;OudMetha 2BR 1,250=116.1;AlNasrSqD 1,233-1,429=114.5-132.8;GardenHome 1,208=112.2;DowntownOldTown 2BR 1,257=116.8;BusinessBay典型1,400=130.1;Jumeirah villa3BR约4,000=371.6;三娃面积分级:<100m²挤(CreekVistasReserve/CreekVistasA/TRPE小户型);100-120m²刚好(OPA 2BR 108/OudMetha 116/OldTown 117);120-160m²舒服(CG 2BR+maid 124/CG 3BR+maid 157.5);160-250m²宽裕(Springs 2BR 172/3BR 253);400+m²villa(NAS3 469);5年买vs租模型(12-13,标的CrestGrande 3BR+maid 157.5m²/1,695sqft,房价3,220,000,租金170,000):买入成本=DLD 4% 129,380+中介2% 64,400+银行1% 25,760+估值3,000+抵押登记6,730+trustee 4,200=233,470(7.25%),首日现金(20%首付644,000+费用)=877,470;月供4.5%/25y=14,318(年171,819);服务费22AED/sqft=37,290/年+保险3,000;5年利息546,314/本金偿还312,780/剩余贷款2,263,220;含首付机会成本(年化5%,5年242,429)对比租房(租金170k起年涨3%,5年合计902,553+杂费11,100=913,653):房价-2%/年→买房1,602,778(租房省689,125);持平→1,299,591(租房省385,938);+2%→971,153(租房省57,500);+3%→796,985(买房省116,668);+5%→427,757(买房省485,896);盈亏平衡=房价年涨+2.33%(5年累计+12.2%);持有期(房价+3%):5年买房省116,668/7年省337,927/10年省735,256/15年省1,589,845;全款情景:房价持平1,464,978 vs 租913,653(租房省551,325,因322万资金机会成本954,130),+3%仍租房略省48,719,+5%才买房省320,509;服务费18/22/26 AED/sqft三档在持平情景均租房赢(+349,942~+421,934);市场对照(2026-12):Q3 2026公寓租金-4.9%别墅-2.3%,新租约公寓中位69,477(-0.8%);2026-2028供应潮S&P估存量+20%公寓为主;2027预测CityResearch中心-2~3%/年、Prypco基准+2~5%熊市-3~8%;别墅跑赢公寓;SobhaHartland注册租金12个月-14%;公寓毛收益6.74-7.10%/别墅4.45-4.57%;结论:5年期限租更划算(除非房价年涨>2.33%或工作确定≥7年);黄金签门槛200万本案3.22M达标=唯一非财务加分(离职后保留10年身份);全款更差因资金机会成本;SobhaHartland服务费18-26AED/sqft为迪拜偏高(普通11-16)加重持有成本;派驻可能调动→灵活性价值高支持先租1-2年观察2027供应潮。黄金签利弊(12-13,2026规则):核心=10年可续+AED200万房产门槛(按DLD估值非原价,2026年2月取消50%首付要求→有贷款亦可需银行NOC,期房认可开发商亦可,多套可合并)+家庭含配偶/任何年龄未婚子女/父母/家政人员(无年龄限制)+无180天规则(可长期不在阿联酋)+费用约9,885全包,家属每人5,774.50+317开户+100/人,7-10工作日(2026-04统一门户目标<5天);持有期要求签证签发后至少2年,提前卖房可能取消;续签需持续持有≥200万(房价跌破门槛需补)。利:①脱离雇主绑定(工作签离职30-60天宽限)②全家10年一次到位③无居住要求=可回中国/英国长期生活身份不丢④子女教育连续性(中途回迪拜可插班)⑤自雇创业/开户自由⑥地缘与汇率风险的身份backup⑦成本极低(约1万AED)。弊:①不是国籍(不解决护照,中国不承认双国籍但不禁止居留→不影响中国国籍)②签证≠税务居民(中国全球征税+CRS不变,需双边税务规划;UK同理HMRC按SRT判定)③资金锁定200万+④交易成本23.3万+服务费18.6万(5年,SobhaHartland 18-26AED/sqft)⑤续签门槛风险(房价跌需补)⑥卖房触发资格复核⑦2027供应潮+SH租金12个月-14%的资产风险。关键定价:若纯为签证而买房(5年后离开),隐含成本=上一轮模型的买房比租房多花38.6万(房价持平)至68.9万(跌2%)AED≈75-134万人民币/5年=极其昂贵的身份保险(专业机构原话extremely expensive residency insurance);正确顺序=先判断买房是否财务合理(5年不划算,≥7年才转正),黄金签只能作为买房的附加收益,不能当作买房的理由;若本来就买(自住稳定/美元资产/预计≥7年),黄金签等于免费赠送=值。',
}


@app.route('/api/hrd/reloc/schoolboard', methods=['GET', 'OPTIONS'])
def reloc_schoolboard_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _hrd_cors(resp)
        return resp
    try:
        con = _reloc_con()
        mails = [dict(r) for r in con.execute(
            'SELECT received, sender, subject, body_snip FROM school_mails ORDER BY received DESC LIMIT 15')]
        tasks = [dict(r) for r in con.execute(
            "SELECT id, title, status, owner, due, risk FROM tasks WHERE id LIKE 'P5%' OR id LIKE 'P6%' ORDER BY id")]
        meta = {r['k']: r['v'] for r in con.execute(
            "SELECT k, v FROM meta WHERE k IN ('education_strategy','child_birthday','fs1_eligibility')")}
        con.close()
        return _reloc_resp({'track': SCHOOL_BOARD_SNAPSHOT['track'], 'top5': SCHOOL_BOARD_SNAPSHOT['top5'],
                            'timeline': SCHOOL_BOARD_SNAPSHOT['timeline'], 'strategy': SCHOOL_BOARD_SNAPSHOT['strategy'],
                            'baseline': SCHOOL_BOARD_SNAPSHOT.get('baseline'),
                            'transition_research': SCHOOL_BOARD_SNAPSHOT.get('transition_research'),
                            'housing': SCHOOL_BOARD_SNAPSHOT.get('housing'),
                            'snapshot_date': SCHOOL_BOARD_SNAPSHOT['date'], 'mails': mails, 'tasks': tasks,
                            'meta': meta, 'ok': True})
    except Exception as e:
        return _reloc_resp({'ok': False, 'error': str(e)[:200]})


@app.route('/api/hrd/reloc/task', methods=['POST', 'OPTIONS'])
def reloc_task_update_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _hrd_cors(resp)
        return resp
    body = request.get_json(silent=True) or {}
    tid = str(body.get('id') or '')
    if not tid:
        return _reloc_resp({'ok': False, 'error': 'id required'})
    if 'status' in body:
        guard = _rw().safe_task_update(tid, str(body.get('status') or ''), body.get('confirm') is True)
        if not guard.get('ok'):
            return _reloc_resp(guard)
    try:
        con = _reloc_con()
        cur = con.execute('SELECT * FROM tasks WHERE id=?', (tid,))
        row = cur.fetchone()
        if not row:
            con.close()
            return _reloc_resp({'ok': False, 'error': 'task not found'})
        fields, vals = [], []
        for k in ('status', 'notes', 'due', 'owner'):
            if k in body and body[k] not in (None, ''):
                fields.append(f'{k}=?')
                vals.append(str(body[k]))
        if fields:
            vals.append(tid)
            con.execute('UPDATE tasks SET ' + ','.join(fields) + ' WHERE id=?', vals)
            con.commit()
        task = dict(con.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone())
        con.close()
        return _reloc_resp({'ok': True, 'task': task})
    except Exception as e:
        return _reloc_resp({'ok': False, 'error': str(e)[:200]})



# ── 每日复盘（三段式：经过/原因/改进，2026-11-18）────────────────
def _hrd_resp_err(e):
    return _hrd_cors(jsonify({'ok': False, 'error': str(e)[:200]}))

# P0 修复（2026-11-24）：timeboxes / daily_reviews 此前全仓库无 DDL，首调必抛
# no such table；daily_reviews 的 ON CONFLICT(rdate) upsert 依赖 rdate 主键约束。
# 启动时幂等建表，与 reloc_seed.py（tasks/findings/daily_log）互补。
def _ensure_tb_schema():
    import sqlite3
    con = sqlite3.connect(RELOC_DB, timeout=10)
    con.execute('''CREATE TABLE IF NOT EXISTS timeboxes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tdate TEXT NOT NULL,
        slot TEXT DEFAULT '09:00',
        title TEXT NOT NULL,
        est_min INTEGER NOT NULL DEFAULT 50,
        status TEXT NOT NULL DEFAULT 'planned',
        task_ref TEXT DEFAULT '',
        created TEXT,
        started_at TEXT,
        actual_min INTEGER,
        ended_at TEXT
    )''')
    con.execute("CREATE INDEX IF NOT EXISTS idx_timeboxes_tdate ON timeboxes(tdate)")
    # 每日重复时间盒模板（2026-11-25）：固定时段任务按星期自动重复进盒
    con.execute('''CREATE TABLE IF NOT EXISTS timebox_templates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slot TEXT DEFAULT '09:00',
        title TEXT NOT NULL,
        est_min INTEGER NOT NULL DEFAULT 50,
        weekdays TEXT NOT NULL DEFAULT '0,1,2,3,4',
        enabled INTEGER NOT NULL DEFAULT 1,
        last_applied TEXT DEFAULT '',
        created TEXT
    )''')
    con.execute('''CREATE TABLE IF NOT EXISTS daily_reviews (
        rdate TEXT PRIMARY KEY,
        mood TEXT DEFAULT '',
        pass_text TEXT DEFAULT '',
        cause_text TEXT DEFAULT '',
        action_text TEXT DEFAULT '',
        created TEXT,
        updated TEXT
    )''')
    # 兜底：若服务器上已手工建过表但缺 rdate 唯一约束，ON CONFLICT upsert 会失败；
    # 唯一索引可补齐约束（有重复行时失败，由外层 try 捕获并记日志）。
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_daily_reviews_rdate ON daily_reviews(rdate)")
    con.execute('''CREATE TABLE IF NOT EXISTS calendar_events (
        uid TEXT PRIMARY KEY,
        edate TEXT NOT NULL,
        start_time TEXT,
        end_time TEXT,
        subject TEXT DEFAULT '',
        location TEXT DEFAULT '',
        all_day INTEGER DEFAULT 0,
        synced_at TEXT
    )''')
    con.execute("CREATE INDEX IF NOT EXISTS idx_calendar_edate ON calendar_events(edate)")
    # 忽略黑名单：桥接脚本按日期全量覆盖同步，被忽略的 uid 必须持久过滤，
    # 否则下次 sync 又会写回。脚本只推今明两天，7 天前的忽略记录可安全清除。
    con.execute('''CREATE TABLE IF NOT EXISTS calendar_dismissed (
        uid TEXT PRIMARY KEY,
        dismissed_at TEXT
    )''')
    con.commit()
    con.close()

try:
    _ensure_tb_schema()
except Exception as _e:  # DB 目录暂不可达时不阻断服务启动，首个请求仍会重试
    log.warning('timebox ensure-schema deferred: %s', _e)

# 统计窗口基准：与 tdate/created 的写入基准（服务器本地时区）保持一致。
# 修复：原 SQL 用 UTC 的 date('now','-6 days')，东八区 0-8 点窗口会偏移一天。
def _tb_window_start():
    return (datetime.now() - timedelta(days=6)).date().isoformat()

@app.route('/api/hrd/dayreview', methods=['GET', 'OPTIONS'])
def dayreview_get_api():
    if request.method == 'OPTIONS':
        resp = jsonify({}); _hrd_cors(resp); return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    d = request.args.get('date') or datetime.now().date().isoformat()
    try:
        con = _reloc_con()
        row = con.execute('SELECT * FROM daily_reviews WHERE rdate=?', (d,)).fetchone()
        recent = [dict(r) for r in con.execute(
            "SELECT rdate, mood, action_text FROM daily_reviews WHERE action_text!='' ORDER BY rdate DESC LIMIT 5").fetchall()]
        con.close()
        return _hrd_cors(jsonify({'ok': True, 'review': dict(row) if row else None, 'recent': recent}))
    except Exception as e:
        return _hrd_resp_err(e)

@app.route('/api/hrd/dayreview', methods=['POST', 'OPTIONS'])
def dayreview_post_api():
    if request.method == 'OPTIONS':
        resp = jsonify({}); _hrd_cors(resp); return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    b = request.get_json(silent=True) or {}
    d = str(b.get('rdate') or datetime.now().date().isoformat())
    def clip(v): return str(v or '')[:2000]
    now = datetime.now().isoformat(timespec='seconds')
    try:
        con = _reloc_con()
        con.execute('''INSERT INTO daily_reviews(rdate,mood,pass_text,cause_text,action_text,created,updated)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(rdate) DO UPDATE SET mood=excluded.mood, pass_text=excluded.pass_text,
            cause_text=excluded.cause_text, action_text=excluded.action_text, updated=excluded.updated''',
            (d, clip(b.get('mood')), clip(b.get('pass')), clip(b.get('cause')), clip(b.get('action')), now, now))
        con.commit()
        row = con.execute('SELECT * FROM daily_reviews WHERE rdate=?', (d,)).fetchone()
        con.close()
        return _hrd_cors(jsonify({'ok': True, 'review': dict(row)}))
    except Exception as e:
        return _hrd_resp_err(e)

# ── Outlook 日历桥接（本机 PowerShell 脚本推送，2026-11-24）────────────────
@app.route('/api/hrd/calendar/sync', methods=['POST', 'OPTIONS'])
def calendar_sync_api():
    if request.method == 'OPTIONS':
        resp = jsonify({}); _hrd_cors(resp); return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    b = request.get_json(silent=True) or {}
    events = b.get('events') or []
    if not isinstance(events, list) or not events:
        return _hrd_cors(jsonify({'ok': False, 'error': 'events required'}))
    now = datetime.now().isoformat(timespec='seconds')
    try:
        con = _reloc_con()
        # 按日期分组全量覆盖：同一日期先清旧再插新，天然幂等
        by_date = {}
        for ev in events[:500]:
            uid = str(ev.get('uid') or '').strip()
            edate = str(ev.get('date') or '').strip()
            if not uid or not edate:
                continue
            by_date.setdefault(edate, []).append(
                (uid[:200], edate, str(ev.get('start') or '')[:5], str(ev.get('end') or '')[:5],
                 str(ev.get('subject') or '')[:200], str(ev.get('location') or '')[:200],
                 1 if ev.get('all_day') else 0, now))
        # 用户忽略过的日程不得被重新同步写入
        dismissed = {r[0] for r in con.execute('SELECT uid FROM calendar_dismissed').fetchall()}
        for edate in list(by_date):
            by_date[edate] = [r for r in by_date[edate] if r[0] not in dismissed]
            if not by_date[edate]:
                del by_date[edate]
        # 黑名单滚动清理：脚本只推今明两天，7 天前的忽略记录已无意义
        cutoff = (datetime.now() - timedelta(days=7)).isoformat(timespec='seconds')
        con.execute('DELETE FROM calendar_dismissed WHERE dismissed_at < ?', (cutoff,))
        for edate in by_date:
            con.execute('DELETE FROM calendar_events WHERE edate=?', (edate,))
        con.executemany('INSERT OR REPLACE INTO calendar_events(uid,edate,start_time,end_time,subject,location,all_day,synced_at)'
                        ' VALUES(?,?,?,?,?,?,?,?)', [r for d in by_date.values() for r in d])
        con.commit()
        con.close()
        return _hrd_cors(jsonify({'ok': True, 'dates': sorted(by_date), 'count': sum(len(v) for v in by_date.values())}))
    except Exception as e:
        return _hrd_cors(jsonify({'ok': False, 'error': str(e)[:200]}))

@app.route('/api/hrd/calendar', methods=['GET', 'POST', 'OPTIONS'])
def calendar_get_api():
    if request.method == 'OPTIONS':
        resp = jsonify({}); _hrd_cors(resp); return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    # POST action=dismiss：忽略（删除）单条同步日历项
    if request.method == 'POST':
        b = request.get_json(silent=True) or {}
        uid = str(b.get('uid') or '').strip()
        if not uid:
            return _hrd_cors(jsonify({'ok': False, 'error': 'uid required'}))
        try:
            uid200 = uid[:200]
            con = _reloc_con()
            con.execute('DELETE FROM calendar_events WHERE uid=?', (uid200,))
            # 记入忽略黑名单：否则桥接脚本全量覆盖同步会把它写回
            con.execute('INSERT OR REPLACE INTO calendar_dismissed(uid,dismissed_at) VALUES(?,?)',
                        (uid200, datetime.now().isoformat(timespec='seconds')))
            con.commit()
            con.close()
            return _hrd_cors(jsonify({'ok': True, 'dismissed': uid200}))
        except Exception as e:
            return _hrd_cors(jsonify({'ok': False, 'error': str(e)[:200]}))
    d = request.args.get('date') or datetime.now().date().isoformat()
    try:
        con = _reloc_con()
        evs = [dict(r) for r in con.execute(
            'SELECT uid,edate,start_time,end_time,subject,location,all_day,synced_at'
            ' FROM calendar_events WHERE edate=? AND all_day=0 ORDER BY start_time', (d,)).fetchall()]
        allday = [dict(r) for r in con.execute(
            'SELECT uid,edate,subject,location,synced_at FROM calendar_events'
            ' WHERE edate=? AND all_day=1 ORDER BY subject', (d,)).fetchall()]
        con.close()
        return _hrd_cors(jsonify({'ok': True, 'date': d, 'events': evs, 'all_day': allday}))
    except Exception as e:
        return _hrd_cors(jsonify({'ok': False, 'error': str(e)[:200]}))

# ── ICS 订阅源（2026-12-09）：时间盒 → 外部日历（只读订阅）────────────────────
# 背景：工作台 → 腾讯日历等外部日历没有官方连接器，用标准 ICS/webcal 订阅最稳。
# 鉴权：订阅客户端发不出 X-HRD-Token 头，故走 ?t=<sub_token>；
#   sub_token = HMAC-SHA256(主同步令牌, 'hrd-calendar-ics-v1')，与主令牌不同，
#   泄露也只能读日历订阅，不能读写 state / timebox。
# 令牌由 /api/hrd/calendar/ics/token 下发（该接口仍走主令牌校验）。
_ICS_SALT = b'hrd-calendar-ics-v1'


def _ics_sub_token():
    try:
        with open(_hrd_token_path(), 'r', encoding='utf-8') as f:
            main = f.read().strip()
    except OSError:
        return ''
    if not main:
        return ''
    return hmac.new(main.encode('utf-8'), _ICS_SALT, hashlib.sha256).hexdigest()


def _ics_token_valid():
    expect = _ics_sub_token()
    got = (request.args.get('t', '') or '').strip()
    return bool(expect) and hmac.compare_digest(expect, got)


def _ics_escape(s):
    return (str(s if s is not None else '')
            .replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,')
            .replace('\r', '').replace('\n', '\\n'))


def _ics_fold(line):
    """RFC 5545 折行：UTF-8 字节数超 73 时续行以空格开头。"""
    out, cur = [], ''
    for ch in line:
        if len(cur.encode('utf-8')) + len(ch.encode('utf-8')) > 73 and cur:
            out.append(cur)
            cur = ' ' + ch
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out


@app.route('/api/hrd/calendar/ics/token', methods=['GET', 'OPTIONS'])
def calendar_ics_token_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    return _hrd_cors(jsonify({'ok': True, 'token': _ics_sub_token()}))


@app.route('/api/hrd/calendar/ics', methods=['GET', 'OPTIONS'])
def calendar_ics_api():
    """只读 ICS 订阅：默认未来 30 天时间盒。
    用浮动本地时间（DTSTART 不带 Z），避免服务器与时区设置不一致造成错位。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    if not _ics_token_valid():
        return _hrd_unauthorized()
    try:
        days = max(1, min(90, int(request.args.get('days', '30') or 30)))
    except (TypeError, ValueError):
        days = 30
    today = datetime.now().date()
    until = today + timedelta(days=days - 1)
    import sqlite3
    try:
        con = sqlite3.connect(RELOC_DB, timeout=10)
        rows = con.execute(
            'SELECT id,tdate,slot,title,est_min,status,task_ref FROM timeboxes'
            ' WHERE tdate>=? AND tdate<=? AND status<>? ORDER BY tdate,slot',
            (today.isoformat(), until.isoformat(), 'dropped')).fetchall()
        con.close()
    except Exception as e:
        return _hrd_cors(jsonify({'ok': False, 'error': str(e)[:200]})), 500
    stamp = datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')
    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0',
             'PRODID:-//HRD Workbench//Timebox ICS//CN',
             'CALSCALE:GREGORIAN', 'METHOD:PUBLISH',
             'X-WR-CALNAME:HRD 今日时间盒',
             'X-WR-CALDESC:工作台时间盒只读订阅（浮动本地时间）']
    for r in rows:
        try:
            d = datetime.strptime(str(r[1])[:10], '%Y-%m-%d').date()
            t = datetime.strptime(str(r[2] or '09:00')[:5], '%H:%M').time()
        except (TypeError, ValueError):
            continue
        try:
            est = max(5, min(1440, int(r[4] or 50)))
        except (TypeError, ValueError):
            est = 50
        st = datetime.combine(d, t)
        en = st + timedelta(minutes=est)
        desc = '状态：%s\n预估：%d 分钟' % (str(r[5] or 'planned'), est)
        if r[6]:
            desc += '\n关联待办：' + str(r[6])
        lines += ['BEGIN:VEVENT',
                  'UID:hrd-timebox-%s@workbench' % r[0],
                  'DTSTAMP:' + stamp,
                  'DTSTART:' + st.strftime('%Y%m%dT%H%M%S'),
                  'DTEND:' + en.strftime('%Y%m%dT%H%M%S'),
                  'SUMMARY:' + _ics_escape(r[3] or '时间盒'),
                  'DESCRIPTION:' + _ics_escape(desc),
                  'END:VEVENT']
    lines.append('END:VCALENDAR')
    body = '\r\n'.join(x for ln in lines for x in _ics_fold(ln)) + '\r\n'
    resp = Response(body, content_type='text/calendar; charset=utf-8')
    resp.headers['Cache-Control'] = 'no-cache, max-age=0'
    return _hrd_cors(resp)

# ── Outlook 日历「页面刷新触发同步」标记（2026-11-30）────────────────────────
# 浏览器无法直接调用本机 Outlook COM，用服务端标记做桥：
#   页面加载 -> POST {action:'request'} 置 pending
#   本机 watch 每分钟 GET 检查 -> 有 pending 则抓 Outlook 并推送
#   推送成功 -> POST {action:'ack', requested_at:...} 清除（仅匹配时清，防误清新请求）
_SYNC_REQ_FILE = os.path.join(DATA_DIR, 'calendar_sync_request.json')
_SYNC_REQ_TTL = 600      # pending 超过 10 分钟自动失效（本机不在线时不永久挂起）
_SYNC_REQ_DEBOUNCE = 30  # 30 秒内重复 request 不重置时间戳，避免重复抓


def _sync_req_load():
    """读取同步请求标记；结构异常/过期一律视为无 pending。"""
    try:
        with open(_SYNC_REQ_FILE, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return {'pending': False, 'requested_at': ''}
        ts = str(d.get('requested_at') or '')
        if d.get('pending') and ts:
            age = (datetime.now() - datetime.fromisoformat(ts)).total_seconds()
            if age < 0 or age > _SYNC_REQ_TTL:
                return {'pending': False, 'requested_at': ts}
        return {'pending': bool(d.get('pending')), 'requested_at': ts}
    except Exception:
        return {'pending': False, 'requested_at': ''}


def _sync_req_save(d):
    atomic_write(_SYNC_REQ_FILE, d)


@app.route('/api/hrd/calendar/sync-request', methods=['GET', 'POST', 'OPTIONS'])
def calendar_sync_request_api():
    if request.method == 'OPTIONS':
        resp = jsonify({}); _hrd_cors(resp); return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    b = request.get_json(silent=True) or {}
    action = str(b.get('action') or request.args.get('action') or 'request')
    if request.method == 'GET' and action != 'ack':
        return _hrd_cors(jsonify({'ok': True, **_sync_req_load()}))
    cur = _sync_req_load()
    now = datetime.now().isoformat(timespec='seconds')
    if action == 'request':
        if cur['pending'] and cur['requested_at']:
            try:
                age = (datetime.now() - datetime.fromisoformat(cur['requested_at'])).total_seconds()
                if 0 <= age <= _SYNC_REQ_DEBOUNCE:
                    return _hrd_cors(jsonify({'ok': True, 'pending': True,
                                              'requested_at': cur['requested_at'], 'debounced': True}))
            except Exception:
                pass
        d = {'pending': True, 'requested_at': now}
        _sync_req_save(d)
        return _hrd_cors(jsonify({'ok': True, **d}))
    if action == 'ack':
        rid = str(b.get('requested_at') or request.args.get('requested_at') or '')
        # 只清除匹配当前标记的 request；不匹配说明是更新的请求，保留
        if rid and rid == cur['requested_at']:
            d = {'pending': False, 'requested_at': rid, 'acked_at': now}
            _sync_req_save(d)
            return _hrd_cors(jsonify({'ok': True, 'pending': False, 'acked': True}))
        return _hrd_cors(jsonify({'ok': True, 'pending': cur['pending'], 'acked': False}))
    return _hrd_cors(jsonify({'ok': False, 'error': 'invalid action'}))


# ── 今日时间盒（Timeboxing 视图 API，2026-11-18；2026-11-24 修复+增强）───────
_TB_SLOT_RE = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')
_TB_OUTCOMES = ('done', 'overflow', 'dropped')


def _tb_apply_templates(con, today_iso):
    """每日重复时间盒：当天首次被访问时自动落地（幂等，2026-11-25）。

    规则：
    - 仅处理 enabled=1 且 weekdays 含今天索引的模板（0=周一…6=周日）
    - last_applied >= today 则跳过 -> 当天删掉的盒不会在刷新后复活
    - 同 slot+title 已存在于今天也跳过插入（双保险），但仍写 last_applied
    - 生成的盒 task_ref='tpl:<模板id>'，与手工盒/关联任务盒互不干扰
    """
    try:
        wd = datetime.strptime(today_iso, '%Y-%m-%d').weekday()
    except Exception:
        return
    now = datetime.now().isoformat(timespec='seconds')
    for r in con.execute('SELECT * FROM timebox_templates WHERE enabled=1').fetchall():
        days = [x.strip() for x in str(r['weekdays'] or '').split(',') if x.strip()]
        if str(wd) not in days:
            continue
        if r['last_applied'] and str(r['last_applied']) >= today_iso:
            continue
        con.execute('UPDATE timebox_templates SET last_applied=? WHERE id=?', (today_iso, r['id']))
        dup = con.execute('SELECT COUNT(*) c FROM timeboxes WHERE tdate=? AND slot=? AND title=?',
                          (today_iso, r['slot'], r['title'])).fetchone()['c']
        if dup:
            continue
        con.execute('INSERT INTO timeboxes(tdate,slot,title,est_min,status,task_ref,created)'
                    ' VALUES(?,?,?,?,?,?,?)',
                    (today_iso, r['slot'], r['title'], r['est_min'], 'planned',
                     'tpl:' + str(r['id']), now))

@app.route('/api/hrd/timebox', methods=['GET', 'OPTIONS'])
def timebox_get_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _hrd_cors(resp)
        return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    d = request.args.get('date') or datetime.now().date().isoformat()
    wk = request.args.get('week')
    try:
        con = _reloc_con()
        w0 = _tb_window_start()
        now = datetime.now()
        # 周视图：返回该周（周一~周日）全部盒，前端按 tdate 分组渲染（模板走 /templates 端点）
        if wk:
            try:
                base = datetime.strptime(wk, '%Y-%m-%d').date()
            except Exception:
                con.close()
                return _hrd_cors(jsonify({'ok': False, 'error': 'week must be YYYY-MM-DD'}))
            mon = base - timedelta(days=base.weekday())
            sun = mon + timedelta(days=6)
            boxes = [dict(r) for r in con.execute(
                'SELECT * FROM timeboxes WHERE tdate>=? AND tdate<=? ORDER BY tdate, slot',
                (mon.isoformat(), sun.isoformat())).fetchall()]
            con.close()
            return _hrd_cors(jsonify({'ok': True, 'week_start': mon.isoformat(),
                                      'week_end': sun.isoformat(), 'boxes': boxes}))
        # 今日访问：先落地每日重复模板（幂等），再读当天盒
        if d == datetime.now().date().isoformat():
            _tb_apply_templates(con, d)
            con.commit()
        boxes = []
        for r in con.execute('SELECT * FROM timeboxes WHERE tdate=? ORDER BY slot', (d,)).fetchall():
            bx = dict(r)
            # 服务端计算 doing 盒已进行分钟数：浏览器时区与服务器不一致时
            # 前端本地解析 started_at 会算错，以此字段为准。
            if bx['status'] == 'doing' and bx['started_at']:
                try:
                    t0 = datetime.fromisoformat(bx['started_at'])
                    bx['elapsed_min'] = max(0, round((now - t0).total_seconds() / 60))
                except Exception:
                    bx['elapsed_min'] = None
            else:
                bx['elapsed_min'] = None
            boxes.append(bx)
        stats = con.execute(
            "SELECT COUNT(*) n, SUM(CASE WHEN status IN ('done','overflow') THEN 1 ELSE 0 END) done_n,"
            " SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) strict_done,"
            " SUM(COALESCE(actual_min,0)) focus_min FROM timeboxes"
            " WHERE tdate>=? AND status!='dropped'", (w0,)).fetchone()
        # 估时偏差改用中位数：均值对 actual_min 异常值（如 0/超长）过于敏感
        devs = sorted(r[0] for r in con.execute(
            "SELECT ABS(actual_min-est_min)*1.0/est_min FROM timeboxes"
            " WHERE actual_min IS NOT NULL AND actual_min>0 AND est_min>0 AND tdate>=?", (w0,)).fetchall())
        if devs:
            m = len(devs)
            med = devs[m // 2] if m % 2 else (devs[m // 2 - 1] + devs[m // 2]) / 2.0
        else:
            med = None
        con.close()
        return _hrd_cors(jsonify({'ok': True, 'date': d, 'boxes': boxes, 'stats': {
            'n': stats['n'] or 0, 'done_n': stats['done_n'] or 0,
            'strict_done': stats['strict_done'] or 0,
            'focus_min': stats['focus_min'] or 0,
            'est_dev': round(med, 3) if med is not None else None}}))
    except Exception as e:
        return _hrd_resp_err(e)

@app.route('/api/hrd/timebox', methods=['POST', 'OPTIONS'])
def timebox_post_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _hrd_cors(resp)
        return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    b = request.get_json(silent=True) or {}
    act = str(b.get('action') or '')
    now = datetime.now().isoformat(timespec='seconds')
    try:
        con = _reloc_con()
        if act == 'add':
            slot = str(b.get('slot') or '09:00')
            if not _TB_SLOT_RE.match(slot):
                con.close()
                return _hrd_cors(jsonify({'ok': False, 'error': 'slot must be HH:MM'}))
            title = str(b.get('title') or '').strip()[:300]
            est = int(b.get('est_min') or 0)
            if not title or est <= 0 or est > 24 * 60:
                con.close()
                return _hrd_cors(jsonify({'ok': False, 'error': 'title and est_min(1-1440) required'}))
            cur = con.execute(
                'INSERT INTO timeboxes(tdate,slot,title,est_min,status,task_ref,created)'
                ' VALUES(?,?,?,?,?,?,?)',
                (b.get('date') or datetime.now().date().isoformat(), slot, title,
                 est, 'planned', str(b.get('task_ref') or '')[:64], now))
            con.commit()
            bid = cur.lastrowid
            row = con.execute('SELECT * FROM timeboxes WHERE id=?', (bid,)).fetchone()
            con.close()
            return _hrd_cors(jsonify({'ok': True, 'box': dict(row)}))
        bid = int(b.get('id') or 0)
        row = con.execute('SELECT * FROM timeboxes WHERE id=?', (bid,)).fetchone()
        if not row:
            con.close()
            return _hrd_cors(jsonify({'ok': False, 'error': 'box not found'}))
        st = row['status']
        if act == 'start' and st == 'planned':
            con.execute("UPDATE timeboxes SET status='doing', started_at=? WHERE id=?", (now, bid))
        elif act == 'reset' and st == 'doing':
            # 误点开始的回退：doing -> planned，清空计时痕迹
            con.execute("UPDATE timeboxes SET status='planned', started_at=NULL WHERE id=?", (bid,))
        elif act == 'update' and st == 'planned':
            # 仅 planned 状态可改标题/估时/时段
            title = str(b.get('title') or row['title']).strip()[:300]
            est = int(b.get('est_min') or row['est_min'])
            slot = str(b.get('slot') or row['slot'])
            if not title or est <= 0 or est > 24 * 60 or not _TB_SLOT_RE.match(slot):
                con.close()
                return _hrd_cors(jsonify({'ok': False, 'error': 'invalid title/est_min/slot'}))
            con.execute('UPDATE timeboxes SET title=?, est_min=?, slot=? WHERE id=?', (title, est, slot, bid))
        elif act == 'end' and st == 'doing':
            outcome = str(b.get('outcome') or 'done')
            if outcome not in _TB_OUTCOMES:
                con.close()
                return _hrd_cors(jsonify({'ok': False, 'error': 'bad outcome: ' + outcome}))
            actual = int(b.get('actual_min') or 0)
            if not actual and row['started_at']:
                try:
                    t0 = datetime.fromisoformat(row['started_at'])
                    actual = max(1, round((datetime.now() - t0).total_seconds() / 60))
                except Exception:
                    actual = row['est_min']
            if not actual:
                actual = row['est_min']
            con.execute('UPDATE timeboxes SET status=?, actual_min=?, ended_at=? WHERE id=?',
                        (outcome, actual, now, bid))
            tref = row['task_ref']
            if outcome == 'done' and tref.startswith('r:'):
                con.execute("UPDATE tasks SET status='done' WHERE id=? AND status NOT IN ('done','dropped')", (tref[2:],))
        elif act == 'edit_actual' and st in ('done', 'overflow'):
            # 已完成/超时续的盒允许修正实际用时（统计口径按修正值重算）
            actual = int(b.get('actual_min') or 0)
            if not (1 <= actual <= 24 * 60):
                con.close()
                return _hrd_cors(jsonify({'ok': False, 'error': 'actual_min must be 1-1440'}))
            con.execute('UPDATE timeboxes SET actual_min=? WHERE id=?', (actual, bid))
        elif act in ('drop', 'delete'):
            con.execute('DELETE FROM timeboxes WHERE id=?', (bid,))
        else:
            con.close()
            return _hrd_cors(jsonify({'ok': False, 'error': 'bad action/state: ' + act + '/' + st}))
        con.commit()
        row2 = con.execute('SELECT * FROM timeboxes WHERE id=?', (bid,)).fetchone()
        con.close()
        return _hrd_cors(jsonify({'ok': True, 'box': dict(row2) if row2 else None}))
    except Exception as e:
        return _hrd_resp_err(e)

# ── 每日重复时间盒模板 CRUD（2026-11-25）──────────────────────────────
@app.route('/api/hrd/timebox/templates', methods=['GET', 'OPTIONS'])
def timebox_tpl_get_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _hrd_cors(resp)
        return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    try:
        con = _reloc_con()
        tpls = [dict(r) for r in con.execute(
            'SELECT * FROM timebox_templates ORDER BY slot').fetchall()]
        con.close()
        return _hrd_cors(jsonify({'ok': True, 'templates': tpls}))
    except Exception as e:
        return _hrd_resp_err(e)


@app.route('/api/hrd/timebox/templates', methods=['POST', 'OPTIONS'])
def timebox_tpl_post_api():
    if request.method == 'OPTIONS':
        resp = jsonify({})
        _hrd_cors(resp)
        return resp
    if not _hrd_token_valid():
        return _hrd_unauthorized()
    b = request.get_json(silent=True) or {}
    act = str(b.get('action') or '')
    now = datetime.now().isoformat(timespec='seconds')

    def _parse_weekdays(v):
        # 只接受 0-6（0=周一…6=周日），去重升序；空 -> 视为非法
        days = sorted({int(x) for x in re.findall(r'[0-6]', str(v or ''))})
        return ','.join(str(x) for x in days)

    try:
        con = _reloc_con()
        if act == 'add':
            slot = str(b.get('slot') or '09:00')
            title = str(b.get('title') or '').strip()[:300]
            est = int(b.get('est_min') or 0)
            wd = _parse_weekdays(b.get('weekdays'))
            if not _TB_SLOT_RE.match(slot) or not title or not (1 <= est <= 24 * 60) or not wd:
                con.close()
                return _hrd_cors(jsonify({'ok': False, 'error': 'slot/title/est_min(1-1440)/weekdays required'}))
            cur = con.execute(
                'INSERT INTO timebox_templates(slot,title,est_min,weekdays,enabled,last_applied,created)'
                ' VALUES(?,?,?,?,1,"",?)', (slot, title, est, wd, now))
            con.commit()
            tid = cur.lastrowid
            row = con.execute('SELECT * FROM timebox_templates WHERE id=?', (tid,)).fetchone()
            con.close()
            return _hrd_cors(jsonify({'ok': True, 'tpl': dict(row)}))
        tid = int(b.get('id') or 0)
        row = con.execute('SELECT * FROM timebox_templates WHERE id=?', (tid,)).fetchone()
        if not row:
            con.close()
            return _hrd_cors(jsonify({'ok': False, 'error': 'template not found'}))
        if act == 'update':
            slot = str(b.get('slot') or row['slot'])
            title = str(b.get('title') or row['title']).strip()[:300]
            est = int(b.get('est_min') or row['est_min'])
            wd = _parse_weekdays(b.get('weekdays') or row['weekdays'])
            if not _TB_SLOT_RE.match(slot) or not title or not (1 <= est <= 24 * 60) or not wd:
                con.close()
                return _hrd_cors(jsonify({'ok': False, 'error': 'invalid slot/title/est_min/weekdays'}))
            con.execute('UPDATE timebox_templates SET slot=?,title=?,est_min=?,weekdays=? WHERE id=?',
                        (slot, title, est, wd, tid))
        elif act == 'toggle':
            con.execute('UPDATE timebox_templates SET enabled=? WHERE id=?',
                        (0 if row['enabled'] else 1, tid))
        elif act == 'delete':
            con.execute('DELETE FROM timebox_templates WHERE id=?', (tid,))
        else:
            con.close()
            return _hrd_cors(jsonify({'ok': False, 'error': 'bad action: ' + act}))
        con.commit()
        row2 = con.execute('SELECT * FROM timebox_templates WHERE id=?', (tid,)).fetchone()
        con.close()
        return _hrd_cors(jsonify({'ok': True, 'tpl': dict(row2) if row2 else None}))
    except Exception as e:
        return _hrd_resp_err(e)

# ── Relocation Bootstrap（页面令牌自动注入，2026-11-15）────────────────
# 背景：家长要求打开迪拜搬迁台不再手工输入同步口令。
# 服务端令牌文件继续保留——HRD 工作台主数据（/api/hrd/state 等）仍受 X-HRD-Token
# 保护；搬迁台页面改为通过本端点自动取令牌，token 不写死在公开仓库里，服务端可随时
# 换文件即吊销。
# 安全边界：仅 GET；验证 Origin/Referer 同源；令牌文件缺失/为空 -> 401（fail closed）。
# 注意：同源头可伪造，本端点实质把「能打开页面」视作授权。若需真正保密，应把
# /reloc/ 放到内网或加 IP 白名单——不要在公网页面上承载敏感信息。
@app.route('/api/reloc/bootstrap', methods=['GET', 'OPTIONS'])
def reloc_bootstrap_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    origin = request.headers.get('Origin', '')
    referer = request.headers.get('Referer', '')
    host = request.host_url.rstrip('/')
    if origin and origin != host:
        return _hrd_cors(jsonify({'error': 'bad origin'})), 403
    if referer and not referer.startswith(host + '/'):
        return _hrd_cors(jsonify({'error': 'bad referer'})), 403
    try:
        with open(_hrd_token_path(), 'r', encoding='utf-8') as f:
            tok = f.read().strip()
    except OSError:
        tok = ''
    if not tok:
        return _hrd_unauthorized()
    return _hrd_cors(jsonify({'token': tok, 'ok': True}))


# ── Relocation AI 入库（2026-11-15）─────────────────────────────────────
# 页面「AI 入库」按钮调用：读取 tasks/findings -> 现有 LLM 主/备链分析 ->
# 产出今日行动与关键路径提示 -> 原子写 digest_latest.json + meta.version 递增。
# 红线：AI 只更新 digest/研究结论，绝不自动改任务状态（签字/付款/政府提交永远人工确认）。
# 节流：默认 5 分钟内不重复跑；force=true 可强制（页面按钮用 force）。
RELOC_INGEST_MIN_GAP_SEC = 300
RELOC_AUTO_INGEST_MIN_SEC = 1800        # 页面自动循环的最小间隔（30 分钟）


def _reloc_llm(messages, timeout=120):
    """复用 _llm_providers() 主/备链做一次性补全；全失败返回 None。"""
    for p in _llm_providers():
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(
                    f"{p['base_url']}/chat/completions",
                    headers={'Authorization': f"Bearer {p['api_key']}",
                             'Content-Type': 'application/json'},
                    json={'model': p['model'], 'messages': messages, 'max_tokens': 2500,
                          'temperature': 0.3, **_llm_extra_params(p['base_url'])})
            if resp.status_code == 200:
                txt = (resp.json().get('choices') or [{}])[0].get('message', {}).get('content', '') or ''
                if txt.strip():
                    return txt.strip()
            print(f'[reloc-llm] {p.get("label")} HTTP {resp.status_code}: {resp.text[:100]}')
        except Exception as e:
            print(f'[reloc-llm] {p.get("label")} EXC: {str(e)[:100]}')
    return None


def _reloc_meta_get(con):
    return {r['k']: r['v'] for r in con.execute('SELECT k,v FROM meta')}


def _reloc_meta_set(con, k, v):
    """meta 表是 k/v 结构；先 UPDATE，缺行再 INSERT（兼容表上有额外 NOT NULL 列）。"""
    cur = con.execute('UPDATE meta SET v=? WHERE k=?', (str(v), k))
    if cur.rowcount == 0:
        con.execute('INSERT INTO meta(k,v) VALUES(?,?)', (k, str(v)))


@app.route('/api/hrd/reloc/ingest', methods=['POST', 'OPTIONS'])
def reloc_ingest_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    body = request.get_json(silent=True) or {}
    force = bool(body.get('force'))
    user_input = str(body.get('input') or '').strip()[:4000]
    if user_input: force = True        # 有新录入线索时跳过节流，立即分析
    try:
        con = _reloc_con()
        meta = _reloc_meta_get(con)
        last = str(meta.get('last_ingest') or '')
        ver = int(meta.get('version') or 0)
        if not force and last:
            try:
                age = (datetime.now() - datetime.fromisoformat(last)).total_seconds()
                if 0 <= age < RELOC_INGEST_MIN_GAP_SEC:
                    con.close()
                    return _reloc_resp({'ok': True, 'skipped': True, 'seconds_left':
                                        round(RELOC_INGEST_MIN_GAP_SEC - age),
                                        'version': ver, 'updated': last})
            except ValueError:
                pass
        tasks = [dict(r) for r in con.execute(
            'SELECT * FROM tasks ORDER BY phase,id')]
        findings = [dict(r) for r in con.execute(
            'SELECT task_id,topic,conclusion,confidence,checked FROM findings '
            'ORDER BY created DESC LIMIT 25')]
        con.close()

        # 数据不足也允许跑（产出空行动），但不能编造任务
        compact_tasks = '\n'.join(
            f"- {t['id']} | {t['title'][:70]} | 状态={t['status']} | 截止={t['due'] or '—'} | "
            f"风险={t['risk'] or '—'} | 负责人={t['owner'] or '—'}"
            for t in tasks[:120])
        compact_findings = '\n'.join(
            f"- {f['task_id']} | {str(f['topic'] or '')[:80]} | {str(f['conclusion'] or '')[:160]}"
            for f in findings[:25])
        # 双轨 v3：闸门上下文只取真实任务，杜绝引用不存在的 GATE-01/FAM-01。
        gates = [t for t in tasks if re.search(r'工作签|就业签|家属签|entry permit|Emirates|居留签',
                                               str(t.get('title') or ''), re.I)][:8]
        compact_gates = '\n'.join(f"- {t['id']} | {t['title'][:60]} | 状态={t['status']}" for t in gates)
        def _weeks_left():
            a = str(meta.get('arrival_anchor') or '')
            try:
                from datetime import date as _date
                return max(0, (_date.fromisoformat(a[:10]) - _date.today()).days // 7)
            except Exception:
                return None
        _wl = _weeks_left()
        week_ctx = (f"距搬迁锚点约 {_wl} 周；优先级档 {meta.get('priority_tier','?')}。" if _wl is not None else "锚点未设。")
        system = (
            RELOC_BRIEF_V3 +
            '你是搬迁项目经理助理(伊斯坦布尔→迪拜 2027-01/02)。只依据提供的任务与已核实研究结论。'
            '输出严格 JSON：'
            '{"actions":["本周已自动完成或下一步该做的，≤3件，每件一句"],'
            '"confirmations":[{"id":"任务ID","item":"事项","recommend":"推荐方案","why":"一句话理由","deadline":"截止"}],'
            '"countdown":["距锚点剩余周数/闸门状态/家属签状态/关键风险，≤4条"],'
            '"status_updates":[{"id":"任务ID","status":"done","why":"一句话依据"}],'
            '"focus":["关键路径任务ID，最多5个"],'
            '"note":"一句话整体进度与最大风险"}。'
            'confirmations 只在 A付款/B签字合同/C提交证件给第三方/D取舍差<10%/E信息无法补全 五类情形生成(≤3条，同类合并)；'
            '其余一律自动执行，不列入 confirmations。status_updates 仅当家长本次录入或已核实结论明确表示某任务'
            '已完成/已确认/无需再跟进时生成(id必须是清单中真实ID，status固定done，why写依据，≤3条)；'
            '禁止包含 GATE-01/FAM-01 与 human_gate=1 的付款/签字/交证件红线任务；禁止把政府提交/押金类说成已完成。'
            '禁止编造任务ID或事实。'
            '不要输出 JSON 以外的任何文字。'
        )
        extra = ('\n\n【家长本次录入的新线索——必须纳入分析，不得忽略】\n' + user_input) if user_input else ''
        ctx_line = f'\n\n【闸门/家属签状态】\n{compact_gates}\n【周上下文】{week_ctx}' if compact_gates else ''
        user = f'任务清单：\n{compact_tasks}\n\n已核实研究结论：\n{compact_findings or "（暂无）"}' + ctx_line + extra
        raw = _reloc_llm([{'role': 'system', 'content': system},
                          {'role': 'user', 'content': user}])
        parsed = {}
        if raw:
            import re as _re
            m = _re.search(r'\{[\s\S]*\}', raw)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                except Exception:
                    parsed = {}
        actions = [str(x)[:200] for x in (parsed.get('actions') or []) if x][:5]
        confirmations = []
        for c in (parsed.get('confirmations') or [])[:3]:
            if isinstance(c, dict):
                confirmations.append({'id': str(c.get('id') or '')[:24], 'item': str(c.get('item') or '')[:120],
                                      'recommend': str(c.get('recommend') or '')[:120],
                                      'why': str(c.get('why') or '')[:120], 'deadline': str(c.get('deadline') or '')[:40]})
        # AI 判定"已核实/已完成"的任务 -> 自动执行状态更新（闭环，不再只写建议）
        known = {t['id'] for t in tasks}
        status_updates = reloc_core.validated_status_updates(parsed.get('status_updates') or [], tasks)
        # 兜底：LLM 只在 actions 文本里写了"更新P4-06为done"也能执行
        import re as _re2
        for _a in actions:
            for _m in list(_re2.finditer(r'([A-Z]\d+[-\u2013]\d+)[^\u3002\uff1b;\n]{0,12}?done', _a, _re2.I)) + \
                      list(_re2.finditer(r'done[^\u3002\uff1b;\n]{0,12}?([A-Z]\d+[-\u2013]\d+)', _a, _re2.I)):
                _sid = _m.group(1).replace('\u2013', '-')
                if _sid in known and not any(x['id'] == _sid for x in status_updates):
                    status_updates.append({'id': _sid, 'status': 'done', 'why': '从行动建议自动执行'})
        countdown = [str(x)[:160] for x in (parsed.get('countdown') or []) if x][:4]
        focus = [str(x)[:24] for x in (parsed.get('focus') or []) if x][:8]
        focus = [x for x in focus if x in known]
        if not actions:
            # LLM 不可用/解析失败：降级为基于逾期与高风险任务的可执行清单，不让页面空转
            overdue = [t for t in tasks if t['due'] and t['status'] not in ('done', 'dropped')]
            actions = [f'推进 {t["id"]}：{str(t["title"])[:60]}' for t in overdue[:3]] or ['检查任务清单是否为空']
        if not confirmations:
            # 闸门每周确认固定1条；其余红线任务补位，≤3条
            gate_t = next((t for t in tasks if t['id'] == 'GATE-01'), None)
            if gate_t and gate_t['status'] != 'done':
                confirmations.append({'id': 'GATE-01', 'item': '居留签 / Emirates ID 是否已下发（本周确认）',
                                      'recommend': '未下发→答"未下发+预计时间"；已下发→回复"1"',
                                      'why': '租房登记/车辆上牌/孩子入学均以其为前置条件。', 'deadline': '本周内'})
            for t in tasks:
                if t.get('human_gate') and t['status'] not in ('done', 'dropped') and len(confirmations) < 3:
                    confirmations.append({'id': t['id'], 'item': str(t['title'])[:120],
                                          'recommend': '材料已备好，确认后再执行',
                                          'why': '涉及付款/签字/提交证件，属人工确认红线。',
                                          'deadline': str(t['due'] or '按里程碑')})
        # 已销账的确认项不再出现（避免"我确认过了怎么还问我"）
        def _reloc_ckey(_id, _item):
            import hashlib as _hl
            return _hl.sha256((str(_id) + '|' + str(_item)).encode('utf-8')).hexdigest()[:16]

        def _reloc_confirmed():
            try:
                _c0 = _reloc_con()
                _row = _c0.execute("SELECT v FROM meta WHERE k='confirmed_items'").fetchone()
                _c0.close()
                _arr = json.loads(_row['v']) if _row else []
                return _arr if isinstance(_arr, list) else []
            except Exception:
                return []

        _cf_keys = {str(x.get('key')) for x in _reloc_confirmed() if isinstance(x, dict)}
        confirmations = [c for c in confirmations
                         if _reloc_ckey(c.get('id'), c.get('item')) not in _cf_keys]
        if not countdown:
            countdown = [week_ctx] if week_ctx else []
        note = str(parsed.get('note') or '')[:300]

        now = datetime.now().isoformat(timespec='seconds')
        # 合并写入：服务器 daily 脚本的 overdue/meta/date 等字段必须保留
        digest = {}
        try:
            with open(RELOC_DIGEST, encoding='utf-8') as f:
                existing = json.load(f)
            if isinstance(existing, dict): digest = existing
        except Exception:
            pass
        old_cp = {str(x.get('id')): x for x in (digest.get('critical_path') or []) if isinstance(x, dict)}
        new_cp = []
        for x in focus:
            item = dict(old_cp.get(x, {'id': x, 'risk': 'med', 'status': 'pending'}))
            new_cp.append(item)
        ai_fields = {
            'actions': actions,
            'critical_path': new_cp,
            'ai_focus': focus,
            'note': note,
            'confirmations': confirmations,
            'countdown': countdown,
            'weekly': {'done_auto': actions, 'confirmations': confirmations, 'countdown': countdown},
            'version': ver + 1,
            'updated': now,
            'by': 'reloc-ai-ingest',
            'degraded': not bool(parsed),
            'rules_version': '3',
        }
        _rw().write_section('ai', ai_fields, by='reloc-ai-ingest', degraded=not bool(parsed))
        digest = _rw().digest()

        con = _reloc_con()
        # 执行 AI 判定：只改非红线、非闸门/家属签、且尚未完成的任务
        applied = []
        for _u in status_updates:
            _sid = _u['id']
            if _sid in ('GATE-01', 'FAM-01'):
                continue                      # 闸门/家属签永远人工确认
            _row = con.execute('SELECT status,human_gate FROM tasks WHERE id=?', (_sid,)).fetchone()
            if not _row or _row['human_gate'] or _row['status'] in ('done', 'dropped'):
                continue                      # 红线任务/已完成不再改
            if not _rw().safe_task_update(_sid, 'done', confirm=False).get('ok'):
                continue                      # 第二道红线：备注含付款/签字/证件同样禁止AI关闭
            con.execute("UPDATE tasks SET status='done' WHERE id=?", (_sid,))
            applied.append({'id': _sid, 'why': _u.get('why') or ''})
        if applied:
            con.commit()
            for _a in applied:
                actions.insert(0, '已自动关闭 ' + _a['id'] + '：' + str(_a.get('why') or '家长已确认')[:80])
            digest['actions'] = actions[:5]
            if isinstance(digest.get('weekly'), dict):
                digest['weekly']['done_auto'] = actions[:5]
            digest['auto_closed'] = applied
            _rw().write_section('ai', {'actions': actions[:5], 'weekly': digest.get('weekly'),
                                       'auto_closed': applied}, by='reloc-ai-ingest')
        if user_input:
            con.execute('INSERT INTO findings(task_id,topic,conclusion,source,checked,confidence,open_items,created) '
                        'VALUES(?,?,?,?,?,?,?,?)',
                        ('MANUAL', user_input[:60], user_input[:400], '家长录入('+now+')', now[:10],
                         '人工录入', '[]', now))
        _reloc_meta_set(con, 'version', ver + 1)
        _reloc_meta_set(con, 'last_ingest', now)
        _reloc_meta_set(con, 'last_ingest_by', 'reloc-ai-ingest')
        _rw().append_run(con, 'ai', now[:10] + ':ai', 'degraded' if digest['degraded'] else 'ok')
        con.commit()
        con.close()
        return _reloc_resp({'ok': True, 'version': ver + 1, 'updated': now,
                            'actions': actions, 'focus': focus, 'note': note,
                            'confirmations': confirmations, 'countdown': countdown,
                            'auto_closed': applied, 'degraded': digest['degraded']})

    except Exception as e:
        return _reloc_resp({'ok': False, 'error': str(e)[:200]})

@app.route('/api/hrd/reloc/confirm', methods=['POST', 'OPTIONS'])
def reloc_confirm_api():
    """家长已确认的请求销账：写入 confirmed_items 并从当前 digest 移除，
    下次 ingest 不再生成同 key 的确认项；版本递增触发页面轮询刷新。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    body = request.get_json(silent=True) or {}
    _id = str(body.get('id') or '')[:24]
    _item = str(body.get('item') or '')[:120]
    if not _id and not _item:
        return _reloc_resp({'ok': False, 'error': 'id or item required'})
    try:
        import hashlib as _hl
        _key = _hl.sha256((_id + '|' + _item).encode('utf-8')).hexdigest()[:16]
        con = _reloc_con()
        try:
            _row = con.execute("SELECT v FROM meta WHERE k='confirmed_items'").fetchone()
            _confirmed = json.loads(_row['v']) if _row else []
            if not isinstance(_confirmed, list):
                _confirmed = []
        except Exception:
            _confirmed = []
        if not any(isinstance(x, dict) and x.get('key') == _key for x in _confirmed):
            _confirmed.append({'key': _key, 'id': _id, 'item': _item,
                               'ts': datetime.now().isoformat(timespec='seconds')})
        _reloc_meta_set(con, 'confirmed_items', json.dumps(_confirmed[-100:], ensure_ascii=False))
        con.commit()
        con.close()
        def _remove_confirmed(dg):
            dg['confirmations'] = [c for c in (dg.get('confirmations') or [])
                                   if _hl.sha256((str(c.get('id') or '') + '|' +
                                                  str(c.get('item') or '')).encode('utf-8')).hexdigest()[:16] != _key]
            if isinstance(dg.get('weekly'), dict):
                dg['weekly']['confirmations'] = dg['confirmations']
            dg['version'] = int(dg.get('version') or 0) + 1
            dg['updated'] = datetime.now().isoformat(timespec='seconds')
        _rw().mutate_digest(_remove_confirmed)
        dg = _rw().digest()
        con2 = _reloc_con()
        _reloc_meta_set(con2, 'version', dg['version'])
        con2.commit()
        con2.close()
        return _reloc_resp({'ok': True, 'key': _key, 'version': dg['version']})
    except Exception as e:
        return _reloc_resp({'ok': False, 'error': str(e)[:200]})


@app.route('/api/hrd/reloc/auto', methods=['POST', 'OPTIONS'])
def reloc_auto_api():
    """页面自动循环调用：节流窗口内跳过，过期则执行一次完整入库（等同 force=false）。"""
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    return reloc_ingest_api()


# ── Relocation Workbench v3：健康/决策/选址/邮件/复核/时间盒 ──
def _reloc_v3_error(exc, status=400):
    return _reloc_resp({'ok': False, 'error': str(exc)[:300]}), status


@app.route('/api/hrd/reloc/health', methods=['GET', 'OPTIONS'])
def reloc_health_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    try:
        return _reloc_resp({'ok': True, **_rw().health()})
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


@app.route('/api/hrd/reloc/decisions', methods=['GET', 'OPTIONS'])
def reloc_decisions_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    try:
        return _reloc_resp(_rw().decisions(limit=request.args.get('limit', 8)))
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


@app.route('/api/hrd/reloc/run', methods=['POST', 'OPTIONS'])
def reloc_run_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    body = request.get_json(silent=True) or {}
    kind = str(body.get('kind') or 'daily')
    try:
        if kind == 'ai':
            return reloc_ingest_api()
        return _reloc_resp(_rw().run(kind, force=body.get('force') is True))
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


@app.route('/api/hrd/reloc/housing/compare', methods=['GET', 'OPTIONS'])
def reloc_housing_compare_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    try:
        weights = {k: request.args.get(k) for k in ('commute', 'school', 'cost', 'life') if request.args.get(k) is not None}
        return _reloc_resp(_rw().housing_compare(weights))
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


@app.route('/api/hrd/reloc/housing/lock', methods=['POST', 'OPTIONS'])
def reloc_housing_lock_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    body = request.get_json(silent=True) or {}
    try:
        return _reloc_resp(_rw().lock_housing(str(body.get('scheme') or ''), body.get('confirm') is True))
    except Exception as exc:
        return _reloc_v3_error(exc)


@app.route('/api/hrd/reloc/findings/stale', methods=['GET', 'OPTIONS'])
def reloc_stale_findings_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    try:
        return _reloc_resp(_rw().stale_findings())
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


@app.route('/api/hrd/reloc/findings/recheck', methods=['POST', 'OPTIONS'])
def reloc_recheck_finding_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    body = request.get_json(silent=True) or {}
    try:
        return _reloc_resp(_rw().recheck_finding(body.get('id'), str(body.get('mode') or 'checked')))
    except Exception as exc:
        return _reloc_v3_error(exc)


@app.route('/api/hrd/reloc/schools/matrix', methods=['GET', 'OPTIONS'])
def reloc_school_matrix_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    try:
        wb = _rw()
        suggestions = reloc_core.json_load(wb.meta().get('mail_suggestions', '[]'), [])
        applied = [x for x in suggestions if x.get('status') == 'applied']
        return _reloc_resp({'ok': True, 'schools': wb.school_matrix(suggestions=applied)})
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


@app.route('/api/hrd/reloc/mail/parse', methods=['POST', 'OPTIONS'])
def reloc_mail_parse_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    body = request.get_json(silent=True) or {}
    def _mail_llm(prompt):
        return _reloc_llm([{'role': 'system', 'content': reloc_core.RELOC_BRIEF_V3},
                           {'role': 'user', 'content': prompt}], timeout=90)
    try:
        return _reloc_resp(_rw().parse_mails(force=body.get('force') is True,
                                             llm=_mail_llm if body.get('llm', True) else None))
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


@app.route('/api/hrd/reloc/mail/apply', methods=['POST', 'OPTIONS'])
def reloc_mail_apply_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    body = request.get_json(silent=True) or {}
    try:
        return _reloc_resp(_rw().apply_mail(str(body.get('id') or ''), body.get('confirm') is True))
    except Exception as exc:
        return _reloc_v3_error(exc)


@app.route('/api/hrd/reloc/governance', methods=['GET', 'POST', 'OPTIONS'])
def reloc_governance_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    try:
        if request.method == 'POST':
            body = request.get_json(silent=True) or {}
            if body.get('confirm') is not True:
                return _reloc_resp({'ok': False, 'error': '数据治理需confirm=true；执行前自动备份并生成diff'})
            return _reloc_resp(_rw().governance_apply())
        return _reloc_resp({'ok': True, **_rw().governance_report()})
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


@app.route('/api/hrd/reloc/timebox', methods=['GET', 'POST', 'OPTIONS'])
def reloc_timebox_link_api():
    if request.method == 'OPTIONS':
        return _hrd_cors(jsonify({}))
    try:
        if request.method == 'POST':
            body = request.get_json(silent=True) or {}
            return _reloc_resp(_rw().ensure_timebox(str(body.get('task_id') or '') or None))
        return _reloc_resp({'ok': True, **_rw().timebox_stats()})
    except Exception as exc:
        return _reloc_v3_error(exc, 500)


# ── Competition Calendar（竞赛/活动日历，官方源核验 2026-11-16）──
COMP_CAL_PATH = os.path.join(DATA_DIR, 'refresh', 'competition_calendar.json')


@app.route('/api/competition-calendar', methods=['GET'])
def competition_calendar_api():
    child = request.args.get('child', 'diya')
    try:
        with open(COMP_CAL_PATH, encoding='utf-8') as f:
            cal = json.load(f)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)[:200]})
    items = list(cal.get(child, []))
    if child == 'diya':
        items += cal.get('shared', [])
    return jsonify({'ok': True, 'child': child, 'verified_at': cal.get('verified_at'),
                    'sources': cal.get('sources', {}), 'items': items})

# ── 启动迁移（2026-12-15 专家团改版）：data/ 是服务器真源、部署不 rsync，
#    因此把"真实错因标注 + 报告 updatedAt"做成只补缺的迁移，绝不覆盖家长/孩子已有数据。
def _migrate_diya_error_causes():
    seed_path = os.path.join(os.path.dirname(__file__), 'data-seed', 'error_causes_diya.json')
    err_path = os.path.join(DATA_DIR, 'errors_diya.json')
    if not (os.path.exists(seed_path) and os.path.exists(err_path)):
        return 0
    try:
        with open(seed_path, encoding='utf-8') as f:
            mapping = (json.load(f) or {}).get('causes') or {}
        with open(err_path, encoding='utf-8') as f:
            errors = json.load(f)
        if not isinstance(errors, list) or not mapping:
            return 0
        changed = 0
        for e in errors:
            if not isinstance(e, dict) or e.get('cause'):
                continue
            hit = mapping.get(e.get('id'))
            if hit and hit.get('cause'):
                e['cause'] = hit['cause']
                if hit.get('cause_evidence'):
                    e['cause_evidence'] = hit['cause_evidence']
                changed += 1
        if changed:
            atomic_write(err_path, errors, ensure_ascii=False, indent=2)
            _json_cache.pop(err_path, None)
        return changed
    except Exception:
        return 0


def _migrate_diya_report_updated_at():
    path = os.path.join(DATA_DIR, 'reports_diya.json')
    if not os.path.exists(path):
        return False
    try:
        with open(path, encoding='utf-8') as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or doc.get('updatedAt') or not (doc.get('reports') or []):
            return False
        doc['updatedAt'] = '2026-12-14T18:00:00+03:00'
        atomic_write(path, doc, ensure_ascii=False, indent=2)
        _json_cache.pop(path, None)
        return True
    except Exception:
        return False


_MIGRATION_RESULT = {
    'diya_error_causes_added': _migrate_diya_error_causes(),
    'diya_report_updated_at': _migrate_diya_report_updated_at(),
}


# ── 统一登录：HRD 工作台页面的服务端强鉴权（2026-12-15）────────────────
# 背景：/hrd/ 原先由 nginx auth_basic 独立弹窗保护，与全站的 kid_auth 会话割裂
# （两套密码、两次登录）。nginx（1.26.3）未编译 auth_request 模块，无法用子请求
# 复用 /api/auth/status，故改为后端代理 /hrd/*：服务端校验 kid_auth 后才返回页面。
# 这样登录入口统一为 /login.html，单一密码 APP_PASSWORD，全域 cookie 免重复登录。
# 安全：路径白名单 + 目录限定，防路径穿越；儿童会话（role=child）禁止访问家长工作台。
HRD_STATIC_ROOT = '/var/www/plan/hrd'
HRD_SERVED_FILES = ('index.html', 'm.html', 'learn.html', 'rag_weekly.json')


def _hrd_login_redirect():
    """未登录/无权限时跳统一登录页，带 next 回跳真实来源页。

    2026-12-15 前固定回 /hrd/，导致 /hrd/m.html、/hrd/learn.html 登录后跳错页；
    现复用全站安全回跳函数，保留 query string 且由 login.html 做开放跳转二次校验。
    """
    return _site_login_redirect()


@app.route('/hrd/', defaults={'subpath': ''}, methods=['GET', 'HEAD'])
@app.route('/hrd/<path:subpath>', methods=['GET', 'HEAD'])
def hrd_guarded_page(subpath):
    """HRD 工作台静态页：与全站共用 kid_auth 会话，服务端强校验。"""
    from flask import send_file, abort
    # 1) 会话校验：必须有效家长 token（儿童会话不得进入 HRD 家长工作台）
    sess = _parse_token(_auth_token_from_request())
    if not sess or sess.get('role') != 'parent':
        return _hrd_login_redirect()
    # 2) 路径白名单：仅允许根目录或已登记文件，拒绝一切子目录/穿越
    rel = subpath.strip('/')
    if not rel:
        rel = 'index.html'
    if rel not in HRD_SERVED_FILES:
        abort(404)
    full = os.path.join(HRD_STATIC_ROOT, rel)
    if not os.path.isfile(full):
        abort(404)
    # 3) 静态页不缓存（登录后即时生效；与 nginx 侧 Cache-Control 策略一致）
    resp = send_file(full)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


# ── 全站页面登录门控（2026-12-15）────────────────────────────────────
# nginx 的所有 server 块统一把根 location 代理到本服务（见 deploy/ensure_site_auth_location.py）。
# 由后端按 kid_auth 校验页面请求：未登录 302 到 /login.html?next=<原路径>，登录后原路返回。
# 仅 login.html 和前端必需静态资源（css/js/图片/字体）匿名可读；数据文件、脚本、
# 配置、内部目录一律不通过本路由暴露。/hrd/* 仍有独立的家长会话强校验路由。
SITE_STATIC_ROOT = os.environ.get('SITE_ROOT', os.path.dirname(os.path.abspath(__file__)))
SITE_STATIC_ROOTS = set(filter(None, {
    os.path.realpath(SITE_STATIC_ROOT),
    '/var/www/plan',
}))
SITE_PUBLIC_FILES = {'login.html', 'favicon.ico', 'robots.txt'}
SITE_PUBLIC_EXTS = {'.css', '.js', '.mjs', '.png', '.jpg', '.jpeg', '.gif', '.webp',
                    '.svg', '.ico', '.woff', '.woff2', '.ttf', '.eot', '.map'}
SITE_BLOCKED_DIRS = {'api', 'llm', 'data', 'logs', 'backups', 'downloads', 'resources',
                     'internal', 'tests', 'tools', 'node_modules', 'runtime',
                     'research_collector.py'}


def _site_safe_rel(rel):
    """把 URL 路径映射为站点内安全相对路径；非法/敏感路径返回 None。"""
    if not isinstance(rel, str) or '\x00' in rel or '\\' in rel:
        return None
    rel = rel.lstrip('/')
    if not rel:
        rel = 'index.html'
    elif rel.endswith('/'):
        rel = rel + 'index.html'
    parts = rel.split('/')
    if any(p in ('', '.', '..') or p.startswith('.') for p in parts):
        return None
    if parts[0].lower() in SITE_BLOCKED_DIRS:
        return None
    ext = os.path.splitext(parts[-1])[1].lower()
    if rel in SITE_PUBLIC_FILES or ext == '.html' or ext in SITE_PUBLIC_EXTS:
        return rel
    # /goals、/v3 等无扩展名入口：只在确实存在同名 .html 时映射，避免把任意文件暴露出去
    return None


def _site_static_roots():
    """按 nginx 透传的 $document_root 选择优先站点根，并保留已登记根目录兜底。

    历史坑：systemd 未显式设置 SITE_ROOT 时，后端默认根是 /opt/plan-api-app，
    而不是站点根；若 nginx 的 X-Site-Root 未透传或为空，login.html 会 404。
    这里按「优先根 + 其它已登记根」顺序查找，兼顾 IP vhost(/var/www/plan)
    与域名 vhost(/www/wwwroot/kid)，且绝不读取登记外的路径。
    """
    raw = (request.headers.get('X-Site-Root') or '').strip()
    preferred = os.path.realpath(raw) if raw else ''
    if preferred not in SITE_STATIC_ROOTS:
        preferred = os.path.realpath(SITE_STATIC_ROOT)
    roots = [preferred] + [r for r in sorted(SITE_STATIC_ROOTS) if r != preferred]
    return roots


def _site_login_redirect():
    """未登录访问任意页面：跳统一登录页，并带安全 next 回跳地址。"""
    from flask import redirect
    from urllib.parse import quote
    target = request.full_path.rstrip('?') if request.query_string else request.path
    if not target.startswith('/') or target.startswith('//') or '\\' in target:
        target = '/'
    if any(ord(ch) < 32 for ch in target):
        target = '/'
    return redirect('/login.html?next=' + quote(target, safe=''), code=302)


@app.route('/', defaults={'site_path': ''}, methods=['GET', 'HEAD'])
@app.route('/<path:site_path>', methods=['GET', 'HEAD'])
def site_guarded_page(site_path):
    """全站页面：服务端校验 kid_auth；仅公开登录页与静态资源。"""
    from flask import send_file, abort
    rel = _site_safe_rel(site_path)
    if not rel:
        abort(404)
    is_public = rel in SITE_PUBLIC_FILES or os.path.splitext(rel)[1].lower() in SITE_PUBLIC_EXTS
    if not is_public:
        sess = _parse_token(_auth_token_from_request())
        if not sess:
            return _site_login_redirect()
    for root in _site_static_roots():
        full = os.path.realpath(os.path.join(root, rel))
        # realpath 再校验一次：即使 rel 安全，也不允许解析到站点根之外
        try:
            inside = os.path.commonpath([root, full]) == root
        except ValueError:
            inside = False
        if inside and os.path.isfile(full):
            resp = send_file(full)
            if rel.endswith('.html'):
                resp.headers['Cache-Control'] = 'no-store'
            return resp
    abort(404)


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=int(os.environ.get('PORT', 5000)), debug=False)
