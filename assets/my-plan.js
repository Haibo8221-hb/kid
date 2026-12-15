/* my-plan.js — 儿童端「我的规划」在线编辑器
 *
 * 安全模型：
 *   - 登录身份由 /api/auth/status 返回（role=child + child=diya/jemma；家长 role=parent）。
 *   - 孩子只能加载/保存自己的规划：URL 里指定另一个孩子时直接给出「无权限」提示且不发请求；
 *     服务端也会对越权请求返回 403 并附明确中文提示。
 *   - 所有写操作实时调用服务端接口；成功后才更新页面状态；失败保留用户输入并明确提示。
 *   - 完成状态采用乐观更新，失败自动回滚并提示。
 */
var MP = {
  session: null,
  child: '',
  plan: null,
  tasksDone: {},
  week: 'all',
  modal: null,        // 'info' | 'task' | 'delete' | null
  editingId: null,
  saving: false,
  pending: {},
  toastTimer: null
};

/* ── 基础工具 ─────────────────────────────────────────────── */
function mpEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
  });
}
function mpEscJs(s) {
  return String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
}
function mpParam(name) {
  try { return new URLSearchParams(location.search).get(name) || ''; } catch (e) { return ''; }
}
function mpTimeStr() {
  var d = new Date();
  function p(n) { return (n < 10 ? '0' : '') + n; }
  return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}
function mpChildName(c) { return c === 'jemma' ? 'Jemma' : (c === 'diya' ? 'Diya' : String(c || '')); }
function mpFmtDate(date) {
  var p = String(date || '').split('-');
  if (p.length < 3) return String(date || '');
  var dt = new Date(+p[0], (+p[1] || 1) - 1, +p[2] || 1);
  var wd = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][dt.getDay()];
  return (+p[1]) + '/' + (+p[2]) + ' ' + wd;
}
function mpToast(msg) {
  var el = document.getElementById('mp-toast');
  if (!el) return;
  el.textContent = String(msg || '');
  el.classList.add('show');
  if (MP.toastTimer) clearTimeout(MP.toastTimer);
  MP.toastTimer = setTimeout(function () { el.classList.remove('show'); }, 3200);
}
function mpSetBanner(html, cls) {
  var el = document.getElementById('mp-sync');
  if (!el) return;
  if (!html) { el.hidden = true; el.innerHTML = ''; el.className = 'mp-sync'; return; }
  el.hidden = false;
  el.className = 'mp-sync' + (cls ? ' ' + cls : '');
  el.innerHTML = html;
}

/* ── API 请求与错误文案 ───────────────────────────────────── */
function mpApi(method, url, body) {
  var init = { method: method, credentials: 'same-origin', cache: 'no-store', headers: {} };
  if (body !== undefined && body !== null) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  return fetch(url, init).then(function (r) {
    return r.json().catch(function () { return {}; }).then(function (d) {
      return { ok: !!r.ok && !(d && d.ok === false), status: r.status, data: d || {} };
    });
  }, function () {
    return { ok: false, status: 0, data: {} };
  });
}
function mpErrMsg(res, action) {
  var d = (res && res.data) ? res.data : {};
  var act = action || '保存';
  if (!res || !res.status) return act + '失败：网络连接失败，请检查网络后重试。';
  if (res.status === 401) return '登录已过期，请重新登录后再保存。';
  if (res.status === 403) return '无权限：' + (d.message || '你只能查看和编辑自己的规划。');
  if (res.status === 404) return act + '失败：' + (d.message || '内容不存在，可能已被删除，请刷新页面查看最新数据。');
  if (res.status === 400) return act + '失败：' + (d.message || d.error || '提交的内容不符合要求，请检查后再保存。');
  if (res.status >= 500) return act + '失败：服务器暂时不可用（HTTP ' + res.status + '），请稍后重试。';
  return act + '失败：' + (d.message || d.error || ('请求未成功（HTTP ' + res.status + '）'));
}
function mpErrHtml(res, action) {
  var html = mpEsc(mpErrMsg(res, action));
  if (res && res.status === 401) {
    html += ' <a class="mp-link" href="/login.html?next=' + encodeURIComponent(location.pathname + location.search) + '">重新登录</a>';
  }
  return html;
}

/* ── 页面状态切换 ─────────────────────────────────────────── */
function mpShowLoading() {
  var l = document.getElementById('mp-loading');
  if (l) { l.hidden = false; l.textContent = '正在从云端读取你的规划…'; }
  var d = document.getElementById('mp-denied'); if (d) { d.hidden = true; d.innerHTML = ''; }
  var e = document.getElementById('mp-error'); if (e) { e.hidden = true; e.innerHTML = ''; }
  var c = document.getElementById('mp-content'); if (c) c.hidden = true;
}
function mpShowDenied(msg, ownChild) {
  var l = document.getElementById('mp-loading'); if (l) l.hidden = true;
  var c = document.getElementById('mp-content'); if (c) c.hidden = true;
  var e = document.getElementById('mp-error'); if (e) { e.hidden = true; e.innerHTML = ''; }
  var box = document.getElementById('mp-denied');
  if (!box) return;
  var btns = '';
  if (ownChild) btns += '<button type="button" class="mp-btn mp-btn-primary" id="mp-go-own" onclick="mpGoOwnPlan()">打开我的规划</button>';
  btns += '<a class="mp-btn" href="/login.html">切换账号登录</a>';
  box.hidden = false;
  box.innerHTML =
    '<div class="mp-panel-icon" aria-hidden="true">🔒</div>' +
    '<h2>无权限操作</h2>' +
    '<p class="mp-denied-msg" id="mp-denied-msg">' + mpEsc(msg) + '</p>' +
    '<p class="mp-hint">每个孩子登录后只能查看和编辑自己的规划。</p>' +
    '<div class="mp-panel-actions">' + btns + '</div>';
  mpSetBanner('');
}
function mpShowError(msg, isAuth) {
  var l = document.getElementById('mp-loading'); if (l) l.hidden = true;
  var c = document.getElementById('mp-content'); if (c) c.hidden = true;
  var d = document.getElementById('mp-denied'); if (d) { d.hidden = true; d.innerHTML = ''; }
  var box = document.getElementById('mp-error');
  if (!box) return;
  var btn = isAuth
    ? '<a class="mp-btn mp-btn-primary" href="/login.html?next=' + encodeURIComponent(location.pathname + location.search) + '">重新登录</a>'
    : '<button type="button" class="mp-btn mp-btn-primary" id="mp-retry" onclick="mpRetry()">重试</button>';
  box.hidden = false;
  box.innerHTML =
    '<div class="mp-panel-icon" aria-hidden="true">⚠️</div>' +
    '<h2>规划读取失败</h2>' +
    '<p id="mp-error-msg">' + mpEsc(msg) + '</p>' +
    '<div class="mp-panel-actions">' + btn + '<a class="mp-btn" href="/index.html">返回首页</a></div>';
  mpSetBanner('');
}
function mpRedirectLogin() {
  try { location.replace('/login.html?next=' + encodeURIComponent(location.pathname + location.search)); } catch (e) {}
}
function mpRetry() { if (MP.child) mpLoadPlan(MP.child); }

/* ── 会话 / 加载 ─────────────────────────────────────────── */
function mpInit() {
  MP.session = null;
  mpShowLoading();
  fetch('/api/auth/status', { cache: 'no-store', credentials: 'same-origin' })
    .then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        return { status: r.status, data: d || {} };
      });
    })
    .then(function (res) {
      if (res.status === 401 || !res.data || res.data.authenticated === false) {
        mpRedirectLogin();
        return;
      }
      var sess = {
        role: res.data.role || 'parent',
        child: res.data.child || null,
        name: res.data.name || ''
      };
      MP.session = sess;
      if (sess.role === 'child') {
        if (!sess.child) { mpShowDenied('登录信息不完整，请重新登录。', null); return; }
        var wanted = mpParam('child');
        if (wanted && wanted !== sess.child) {
          mpShowDenied('你登录的是 ' + (sess.name || mpChildName(sess.child)) + ' 的账号，只能查看和编辑自己的规划，不能打开 ' +
            (wanted === 'diya' || wanted === 'jemma' ? mpChildName(wanted) : wanted) + ' 的规划。', sess.child);
          return;
        }
        mpLoadPlan(sess.child);
      } else {
        var want = mpParam('child');
        var child = (want === 'jemma') ? 'jemma' : 'diya';
        mpLoadPlan(child);
      }
    })
    .catch(function () { mpRedirectLogin(); });
}

function mpLoadPlan(child) {
  MP.child = child;
  MP.week = 'all';
  mpShowLoading();
  return mpApi('GET', '/api/holiday/' + child).then(function (res) {
    if (!res.ok) {
      if (res.status === 401) { mpShowError('登录已过期，请重新登录后查看规划。', true); return; }
      if (res.status === 403) {
        var own = (MP.session && MP.session.role === 'child') ? MP.session.child : null;
        mpShowDenied((res.data && res.data.message) || '你只能查看和编辑自己的规划。', own);
        return;
      }
      mpShowError(mpErrMsg(res, '读取规划'), false);
      return;
    }
    var d = res.data || {};
    if (!Array.isArray(d.days)) { mpShowError('服务端返回的规划数据格式不正确，请稍后重试。', false); return; }
    MP.plan = d;
    MP.tasksDone = d.tasksDone || {};
    MP.saving = false;
    MP.pending = {};
    document.getElementById('mp-loading').hidden = true;
    document.getElementById('mp-denied').hidden = true;
    document.getElementById('mp-error').hidden = true;
    document.getElementById('mp-content').hidden = false;
    mpRenderAll();
    mpSetBanner('已从云端加载最新规划' + (d.updatedAt ? ' · 最近保存 ' + d.updatedAt : ''), 'ok');
  });
}

function mpEnableAccessDeniedIfNeeded(c) {
  if (MP.session && MP.session.role === 'child' && c !== MP.session.child) {
    mpShowDenied('你登录的是 ' + (MP.session.name || mpChildName(MP.session.child)) + ' 的账号，只能查看和编辑自己的规划，不能切换到 ' +
      mpChildName(c) + '。', MP.session.child);
    return true;
  }
  return false;
}

function mpSwitchChild(c) {
  if (!MP.session) return;
  if (mpEnableAccessDeniedIfNeeded(c)) return;
  try {
    var url = location.pathname + (c === 'diya' ? '?child=diya' : '?child=jemma');
    history.replaceState(null, '', url);
  } catch (e) {}
  mpLoadPlan(c);
}
function mpGoOwnPlan() {
  if (!MP.session || !MP.session.child) return;
  try { history.replaceState(null, '', location.pathname); } catch (e) {}
  mpLoadPlan(MP.session.child);
}
function mpLogout() {
  fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' })
    .then(function () { location.href = '/login.html'; })
    .catch(function () { location.href = '/login.html'; });
}

/* ── 渲染 ─────────────────────────────────────────────────── */
function mpWeeks() { return (MP.plan && MP.plan.weeks) || []; }
function mpDayByDate(date) {
  var days = (MP.plan && MP.plan.days) || [];
  for (var i = 0; i < days.length; i++) if (days[i].date === date) return days[i];
  return null;
}
function mpWeekOfDate(date) {
  var ws = mpWeeks();
  for (var i = 0; i < ws.length; i++) {
    if (date >= ws[i].start && date <= ws[i].end) return i + 1;
  }
  return 0;
}
function mpFindTask(id) {
  var days = (MP.plan && MP.plan.days) || [];
  for (var i = 0; i < days.length; i++) {
    var items = days[i].items || [];
    for (var j = 0; j < items.length; j++) {
      if (items[j].id === id) return { day: days[i], task: items[j] };
    }
  }
  return null;
}
function mpSplitTask(it) {
  var sub = String(it && it.sub != null ? it.sub : '');
  var parsed = null;
  var m = /[·•]\s*(\d+)\s*min\s*$/i.exec(sub);
  if (m) { parsed = parseInt(m[1], 10); sub = sub.slice(0, m.index).trim(); }
  var minutes = (it && typeof it.minutes === 'number' && it.minutes > 0) ? it.minutes : parsed;
  return { sub: sub, minutes: minutes, time: (it && it.time) ? String(it.time) : '' };
}

function mpRenderHeader() {
  var d = MP.plan || {};
  var child = MP.child;
  var name = d.planName || (mpChildName(child) + ' 的圣诞新年三周计划');
  document.title = name + ' · 我的规划';
  var topName = document.getElementById('mp-plan-name');
  if (topName) topName.textContent = name;
  var title = document.getElementById('mp-title');
  if (title) title.textContent = name;
  var av = document.getElementById('mp-avatar');
  if (av) av.textContent = child === 'jemma' ? 'J' : 'D';
  var noteEl = document.getElementById('mp-note');
  if (noteEl) {
    var note = (d.holiday && d.holiday.note) ? String(d.holiday.note) : '';
    noteEl.textContent = note || '还没有计划说明，可以点右侧「编辑规划名称 / 说明」补充。';
  }
  var days = d.days || [];
  var total = 0, done = 0, rest = 0;
  days.forEach(function (day) {
    if (day.rest) rest++;
    (day.items || []).forEach(function (it) {
      total++;
      if (MP.tasksDone[it.id]) done++;
    });
  });
  var hol = d.holiday || {};
  var meta = document.getElementById('mp-meta');
  if (meta) {
    meta.textContent = (hol.start || '') + (hol.end ? ' → ' + hol.end : '') +
      ' · 共 ' + days.length + ' 天（' + rest + ' 个休息日）· 任务 ' + done + '/' + total + ' 已完成' +
      (d.updatedAt ? ' · 最近保存 ' + d.updatedAt : '');
  }
  var badge = document.getElementById('mp-role-badge');
  var isChild = MP.session && MP.session.role === 'child';
  if (badge) {
    badge.textContent = isChild
      ? ('🔒 ' + mpChildName(child) + ' 的账号 · 仅可查看和编辑自己的规划')
      : ('家长账号 · 正在编辑 ' + mpChildName(child) + ' 的规划');
    badge.className = 'mp-badge ' + (isChild ? 'child' : 'parent');
  }
  var sw = document.getElementById('mp-switcher');
  if (sw) {
    sw.hidden = !!isChild;
    var chips = sw.querySelectorAll('.mp-chip');
    for (var i = 0; i < chips.length; i++) {
      chips[i].classList.toggle('active', chips[i].getAttribute('data-child') === child);
    }
  }
  var back = document.getElementById('mp-back');
  if (back) back.href = '/' + (child === 'jemma' ? 'jemma-holiday.html' : 'diya-holiday.html');
}

function mpRenderTabs() {
  var box = document.getElementById('mp-week-tabs');
  if (!box) return;
  var total = ((MP.plan && MP.plan.days) || []).length;
  var html = '<button type="button" class="mp-tab' + (MP.week === 'all' ? ' active' : '') +
    '" data-week="all" onclick="mpSetWeek(\'all\')">全部 ' + total + ' 天</button>';
  mpWeeks().forEach(function (w, i) {
    var idx = String(i + 1);
    var theme = String(w.label || '').split(' · ').slice(1).join(' · ');
    var text = '第 ' + (i + 1) + ' 周' + (theme ? ' · ' + theme : '');
    html += '<button type="button" class="mp-tab' + (MP.week === idx ? ' active' : '') +
      '" data-week="' + idx + '" title="' + mpEsc((w.start || '') + ' → ' + (w.end || '') + (w.goal ? ' · ' + w.goal : '')) +
      '" onclick="mpSetWeek(\'' + idx + '\')">' + mpEsc(text) + '</button>';
  });
  box.innerHTML = html;
}
function mpSetWeek(w) {
  MP.week = String(w || 'all');
  mpRenderTabs();
  mpRenderDays();
}
function mpFilteredDays() {
  var days = (MP.plan && MP.plan.days) || [];
  if (MP.week === 'all') return days;
  var wk = mpWeeks()[parseInt(MP.week, 10) - 1];
  if (!wk) return days;
  return days.filter(function (d) { return d.date >= wk.start && d.date <= wk.end; });
}

function mpTaskRowHtml(it) {
  var done = !!MP.tasksDone[it.id];
  var parts = mpSplitTask(it);
  var meta = [];
  if (parts.time) meta.push('🕐 ' + mpEsc(parts.time) + ' 开始');
  if (parts.minutes) meta.push('⏱ ' + parts.minutes + ' 分钟');
  return '<div class="mp-task' + (done ? ' done' : '') + '" data-task-id="' + mpEsc(it.id) + '">' +
    '<button type="button" class="mp-check' + (done ? ' on' : '') + '" role="checkbox" aria-checked="' + (done ? 'true' : 'false') +
      '" aria-label="完成状态：' + mpEsc(it.label) + '" onclick="mpToggleTask(\'' + mpEscJs(it.id) + '\')">' + (done ? '✓' : '') + '</button>' +
    '<div class="mp-task-body">' +
      '<div class="mp-task-title">' + mpEsc(it.label) + '</div>' +
      (parts.sub ? '<div class="mp-task-sub">' + mpEsc(parts.sub) + '</div>' : '') +
      (meta.length ? '<div class="mp-task-meta">' + meta.join(' · ') + '</div>' : '') +
    '</div>' +
    '<div class="mp-task-actions">' +
      '<button type="button" class="mp-mini" onclick="mpOpenTask(\'' + mpEscJs(it.id) + '\')">编辑</button>' +
      '<button type="button" class="mp-mini mp-mini-danger" onclick="mpOpenDelete(\'' + mpEscJs(it.id) + '\')">删除</button>' +
    '</div></div>';
}
function mpRenderDays() {
  var box = document.getElementById('mp-days');
  if (!box) return;
  var days = mpFilteredDays();
  if (!days.length) {
    box.innerHTML = '<div class="mp-state">这一周还没有安排。</div>';
    return;
  }
  box.innerHTML = days.map(function (day) {
    var items = day.items || [];
    var done = items.filter(function (it) { return !!MP.tasksDone[it.id]; }).length;
    var rest = !!day.rest;
    var head = '<header class="mp-day-head">' +
      '<div class="mp-day-title"><b>' + mpEsc(mpFmtDate(day.date)) + '</b>' +
        (day.label ? '<span class="mp-day-label">' + mpEsc(day.label) + '</span>' : '') + '</div>' +
      '<span class="mp-pill' + (rest ? ' rest' : '') + '">' + (rest ? '休息日' : ('完成 ' + done + '/' + items.length)) + '</span>' +
      '</header>';
    var body;
    if (rest) {
      body = '<div class="mp-rest">🌿 休息日不安排任务，也不用打卡。想调整的话，可以把任务加到其他学习日。</div>';
    } else {
      body = '<div class="mp-tasks">' +
        (items.length ? items.map(function (it) { return mpTaskRowHtml(it); }).join('') : '<div class="mp-empty">这一天还没有任务，点下方按钮添加。</div>') +
        '</div>' +
        '<button type="button" class="mp-add-day" onclick="mpOpenTask(null,\'' + mpEscJs(day.date) + '\')">＋ 在这天新增任务</button>';
    }
    return '<section class="mp-day' + (rest ? ' rest' : '') + '" data-date="' + mpEsc(day.date) + '">' + head + body + '</section>';
  }).join('');
}
function mpRenderAll() {
  mpRenderHeader();
  mpRenderTabs();
  mpRenderDays();
}
function mpFlashTask(id) {
  if (!id) return;
  try {
    var rows = document.querySelectorAll('.mp-task');
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].getAttribute('data-task-id') === id) {
        rows[i].classList.add('mp-flash');
        if (rows[i].scrollIntoView) rows[i].scrollIntoView({ block: 'nearest' });
        break;
      }
    }
  } catch (e) {}
}

/* ── 弹窗基础 ─────────────────────────────────────────────── */
function mpShowModal() {
  var m = document.getElementById('mp-modal');
  if (m) m.hidden = false;
}
function mpCloseModal() {
  if (MP.saving) return;
  var m = document.getElementById('mp-modal');
  if (m) m.hidden = true;
  var body = document.getElementById('mp-modal-body');
  if (body) body.innerHTML = '';
  MP.modal = null;
  MP.editingId = null;
}
function mpModalError(html) {
  var el = document.getElementById('mp-modal-err');
  if (!el) return;
  el.hidden = false;
  el.innerHTML = html;
}

/* ── 编辑规划名称 / 说明 ──────────────────────────────────── */
function mpOpenInfo() {
  if (!MP.plan) return;
  MP.modal = 'info';
  MP.editingId = null;
  var name = MP.plan.planName || '';
  var note = (MP.plan.holiday && MP.plan.holiday.note) || '';
  document.getElementById('mp-modal-title').textContent = '编辑规划名称 / 说明';
  document.getElementById('mp-modal-body').innerHTML =
    '<div class="mp-form">' +
      '<label class="mp-field">规划名称 <span class="mp-req">*</span>' +
        '<span class="mp-field-hint">最多 60 个字，会显示在假期页标题上</span>' +
        '<input type="text" id="mp-info-name" maxlength="60" placeholder="例如：我的圣诞新年三周计划" value="' + mpEsc(name) + '"></label>' +
      '<label class="mp-field">计划说明（可选，最多 300 字）' +
        '<textarea id="mp-info-note" rows="3" maxlength="300" placeholder="写给自己的一句提醒">' + mpEsc(note) + '</textarea></label>' +
      '<div class="mp-form-err" id="mp-modal-err" role="alert" hidden></div>' +
      '<div class="mp-modal-actions">' +
        '<button type="button" class="mp-btn" onclick="mpCloseModal()">取消</button>' +
        '<button type="button" class="mp-btn mp-btn-primary" id="mp-info-save" onclick="mpSaveInfo()">保存到云端</button>' +
      '</div></div>';
  mpShowModal();
  var inp = document.getElementById('mp-info-name');
  if (inp) { try { inp.focus(); } catch (e) {} }
}
function mpSaveInfo() {
  if (MP.saving) return;
  var nameEl = document.getElementById('mp-info-name');
  var noteEl = document.getElementById('mp-info-note');
  var errEl = document.getElementById('mp-modal-err');
  var btn = document.getElementById('mp-info-save');
  if (!nameEl || !noteEl || !btn) return;
  var name = String(nameEl.value || '').trim();
  var note = String(noteEl.value || '').trim();
  if (errEl) errEl.hidden = true;
  if (!name) { mpModalError(mpEsc('规划名称不能为空')); return; }
  if (name.length > 60) { mpModalError(mpEsc('规划名称不能超过 60 个字')); return; }
  if (note.length > 300) { mpModalError(mpEsc('计划说明不能超过 300 个字')); return; }
  MP.saving = true;
  btn.disabled = true;
  btn.textContent = '保存中…';
  mpSetBanner('正在保存规划信息到云端…', 'busy');
  mpApi('PUT', '/api/holiday/' + MP.child + '/plan', { name: name, note: note }).then(function (res) {
    MP.saving = false;
    btn.disabled = false;
    btn.textContent = '保存到云端';
    if (!res.ok) {
      var html = mpErrHtml(res, '保存规划信息');
      mpModalError(html);
      mpSetBanner(html, 'err');
      mpToast(mpErrMsg(res, '保存规划信息'));
      return;
    }
    var d = res.data || {};
    MP.plan.planName = d.planName || name;
    if (!MP.plan.holiday || typeof MP.plan.holiday !== 'object') MP.plan.holiday = {};
    MP.plan.holiday.note = (typeof d.note === 'string') ? d.note : note;
    MP.plan.updatedAt = d.updatedAt || MP.plan.updatedAt;
    mpCloseModal();
    mpRenderAll();
    mpSetBanner('✓ 规划名称与说明已保存到云端 · ' + mpTimeStr(), 'ok');
    mpToast('规划名称已保存到云端');
  });
}

/* ── 新增 / 编辑任务 ─────────────────────────────────────── */
function mpOpenTask(id, date) {
  if (!MP.plan) return;
  id = id || null;
  var editing = null, current = '';
  if (id) {
    var found = mpFindTask(id);
    if (!found) { mpToast('任务不存在，可能已被删除，请刷新页面'); return; }
    editing = found.task;
    current = found.day.date;
  }
  MP.modal = 'task';
  MP.editingId = id;
  MP.saving = false;
  var days = MP.plan.days || [];
  var selected = current || date || '';
  if (!selected) {
    var firstLearn = null;
    for (var i = 0; i < days.length; i++) { if (!days[i].rest) { firstLearn = days[i]; break; } }
    selected = firstLearn ? firstLearn.date : (days[0] ? days[0].date : '');
  }
  var parts = editing ? mpSplitTask(editing) : { sub: '', minutes: null, time: '' };
  var opts = days.map(function (d) {
    var sel = d.date === selected ? ' selected' : '';
    var label = mpFmtDate(d.date) + (d.rest ? ' · 休息日（不可安排）' : (d.label ? ' · ' + d.label : ''));
    return '<option value="' + mpEsc(d.date) + '"' + sel + (d.rest ? ' disabled' : '') + '>' + mpEsc(label) + '</option>';
  }).join('');
  document.getElementById('mp-modal-title').textContent = id ? '编辑任务' : '新增任务';
  document.getElementById('mp-modal-body').innerHTML =
    '<div class="mp-form">' +
      '<label class="mp-field">任务内容 <span class="mp-req">*</span>' +
        '<input type="text" id="mp-task-label" maxlength="60" placeholder="例如：Physics 解释题 1 道" value="' + mpEsc(editing ? editing.label : '') + '"></label>' +
      '<label class="mp-field">说明（可选，最多 200 字）' +
        '<textarea id="mp-task-sub" rows="2" maxlength="200" placeholder="写清楚做什么、做到什么程度">' + mpEsc(parts.sub || '') + '</textarea></label>' +
      '<div class="mp-form-row">' +
        '<label class="mp-field mp-field-grow">日期 <span class="mp-req">*</span>' +
          '<select id="mp-task-date">' + opts + '</select></label>' +
        '<label class="mp-field">开始时间（可选）' +
          '<input type="time" id="mp-task-time" value="' + mpEsc(parts.time || '') + '"></label>' +
        '<label class="mp-field">时长（分钟，5–240）' +
          '<input type="number" id="mp-task-min" min="5" max="240" step="5" value="' + (parts.minutes ? parts.minutes : '') + '"></label>' +
      '</div>' +
      '<div class="mp-form-err" id="mp-modal-err" role="alert" hidden></div>' +
      '<div class="mp-modal-actions">' +
        '<button type="button" class="mp-btn" onclick="mpCloseModal()">取消</button>' +
        '<button type="button" class="mp-btn mp-btn-primary" id="mp-task-save" onclick="mpSaveTask()">' + (id ? '保存修改' : '保存到云端') + '</button>' +
      '</div></div>';
  mpShowModal();
  var inp = document.getElementById('mp-task-label');
  if (inp) { try { inp.focus(); } catch (e) {} }
}
function mpReadTaskForm() {
  var labelEl = document.getElementById('mp-task-label');
  var subEl = document.getElementById('mp-task-sub');
  var dateEl = document.getElementById('mp-task-date');
  var timeEl = document.getElementById('mp-task-time');
  var minEl = document.getElementById('mp-task-min');
  if (!labelEl || !subEl || !dateEl) return { error: '表单加载异常，请关闭后重试' };
  var label = String(labelEl.value || '').trim();
  var sub = String(subEl.value || '').trim();
  var date = String(dateEl.value || '').trim();
  var time = String((timeEl && timeEl.value) || '').trim();
  var minRaw = String((minEl && minEl.value) || '').trim();
  if (!label) return { error: '任务内容不能为空' };
  if (label.length > 60) return { error: '任务内容不能超过 60 个字' };
  if (sub.length > 200) return { error: '任务说明不能超过 200 个字' };
  if (!date) return { error: '请选择日期' };
  var day = mpDayByDate(date);
  if (!day) return { error: '该日期不在本次三周规划范围内' };
  if (day.rest) return { error: '休息日不安排任务，请选择学习日' };
  if (time && !/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) return { error: '开始时间格式应为 HH:MM（例如 09:30）' };
  var minutes = null;
  if (minRaw !== '') {
    if (!/^\d+$/.test(minRaw)) return { error: '时长应为 5–240 之间的整数分钟' };
    var mn = parseInt(minRaw, 10);
    if (mn < 5 || mn > 240) return { error: '时长应为 5–240 之间的整数分钟' };
    minutes = mn;
  }
  return { payload: { label: label, sub: sub, date: date, time: time, minutes: minutes } };
}
function mpRevealDate(date) {
  if (!date || MP.week === 'all') return;
  var wk = mpWeekOfDate(date);
  MP.week = wk ? String(wk) : 'all';
}
function mpSaveTask() {
  if (MP.saving) return;
  var v = mpReadTaskForm();
  var errEl = document.getElementById('mp-modal-err');
  if (errEl) errEl.hidden = true;
  if (v.error) { mpModalError(mpEsc(v.error)); return; }
  var btn = document.getElementById('mp-task-save');
  var isEdit = !!MP.editingId;
  var editId = MP.editingId;
  MP.saving = true;
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  mpSetBanner('正在保存到云端…', 'busy');
  var url = '/api/holiday/' + MP.child + '/tasks' + (isEdit ? '/' + encodeURIComponent(editId) : '');
  var method = isEdit ? 'PUT' : 'POST';
  var action = isEdit ? '保存任务修改' : '新增任务';
  mpApi(method, url, v.payload).then(function (res) {
    MP.saving = false;
    if (btn) { btn.disabled = false; btn.textContent = isEdit ? '保存修改' : '保存到云端'; }
    if (!res.ok) {
      var html = mpErrHtml(res, action);
      mpModalError(html);
      mpSetBanner(html, 'err');
      mpToast(mpErrMsg(res, action));
      return;
    }
    var d = res.data || {};
    if (Array.isArray(d.days)) MP.plan.days = d.days;
    if (d.tasksDone && typeof d.tasksDone === 'object') MP.tasksDone = d.tasksDone;
    MP.plan.updatedAt = d.updatedAt || MP.plan.updatedAt;
    var targetId = (d.task && d.task.id) || editId;
    mpRevealDate(v.payload.date);
    mpCloseModal();
    mpRenderAll();
    mpSetBanner((isEdit ? '✓ 任务修改已保存到云端' : '✓ 新任务已保存到云端') + ' · ' + mpTimeStr(), 'ok');
    mpToast(isEdit ? '任务已更新并同步到云端' : '新任务已保存到云端');
    mpFlashTask(targetId);
  });
}

/* ── 删除任务 ─────────────────────────────────────────────── */
function mpOpenDelete(id) {
  var found = mpFindTask(id);
  if (!found) { mpToast('任务不存在，可能已被删除，请刷新页面'); return; }
  MP.modal = 'delete';
  MP.editingId = id;
  MP.saving = false;
  document.getElementById('mp-modal-title').textContent = '删除任务';
  document.getElementById('mp-modal-body').innerHTML =
    '<div class="mp-confirm">' +
      '<p>确定要删除下面这项任务吗？删除后会立即从云端移除，无法恢复。</p>' +
      '<div class="mp-confirm-task"><b>' + mpEsc(found.task.label) + '</b>' +
        '<span>' + mpEsc(mpFmtDate(found.day.date)) + (found.day.label ? ' · ' + mpEsc(found.day.label) : '') + '</span></div>' +
      '<div class="mp-form-err" id="mp-modal-err" role="alert" hidden></div>' +
      '<div class="mp-modal-actions">' +
        '<button type="button" class="mp-btn" onclick="mpCloseModal()">取消</button>' +
        '<button type="button" class="mp-btn mp-btn-danger" id="mp-del-save" onclick="mpConfirmDelete()">确认删除</button>' +
      '</div></div>';
  mpShowModal();
}
function mpConfirmDelete() {
  if (MP.saving) return;
  var id = MP.editingId;
  if (!id) return;
  var btn = document.getElementById('mp-del-save');
  var errEl = document.getElementById('mp-modal-err');
  if (errEl) errEl.hidden = true;
  MP.saving = true;
  if (btn) { btn.disabled = true; btn.textContent = '删除中…'; }
  mpSetBanner('正在从云端删除任务…', 'busy');
  mpApi('DELETE', '/api/holiday/' + MP.child + '/tasks/' + encodeURIComponent(id)).then(function (res) {
    MP.saving = false;
    if (btn) { btn.disabled = false; btn.textContent = '确认删除'; }
    if (!res.ok) {
      var html = mpErrHtml(res, '删除任务');
      mpModalError(html);
      mpSetBanner(html, 'err');
      mpToast(mpErrMsg(res, '删除任务'));
      return;
    }
    var d = res.data || {};
    if (Array.isArray(d.days)) MP.plan.days = d.days;
    if (d.tasksDone && typeof d.tasksDone === 'object') MP.tasksDone = d.tasksDone;
    else delete MP.tasksDone[id];
    MP.plan.updatedAt = d.updatedAt || MP.plan.updatedAt;
    mpCloseModal();
    mpRenderAll();
    mpSetBanner('✓ 任务已删除并同步到云端 · ' + mpTimeStr(), 'ok');
    mpToast('任务已删除');
  });
}

/* ── 完成状态切换（乐观更新 + 失败回滚）──────────────────── */
function mpToggleTask(id) {
  if (!MP.tasksDone) MP.tasksDone = {};
  if (MP.pending[id]) { mpToast('正在保存，请稍候…'); return; }
  var prev = !!MP.tasksDone[id];
  var next = !prev;
  if (next) MP.tasksDone[id] = true; else delete MP.tasksDone[id];
  mpRenderAll();
  MP.pending[id] = true;
  mpSetBanner('正在保存完成状态到云端…', 'busy');
  mpApi('POST', '/api/holiday/' + MP.child + '/task', { id: id, done: next }).then(function (res) {
    delete MP.pending[id];
    if (!res.ok) {
      if (prev) MP.tasksDone[id] = true; else delete MP.tasksDone[id];
      mpRenderAll();
      var msg = mpErrHtml(res, '保存完成状态');
      mpSetBanner(msg + '（已恢复到修改前状态）', 'err');
      mpToast(mpErrMsg(res, '保存完成状态'));
      return;
    }
    if (res.data && typeof res.data.done === 'boolean') {
      if (res.data.done) MP.tasksDone[id] = true; else delete MP.tasksDone[id];
    }
    mpRenderAll();
    mpSetBanner('✓ 完成状态已保存到云端 · ' + mpTimeStr(), 'ok');
    mpToast(next ? '已完成，已同步到云端' : '已取消完成，已同步到云端');
  });
}

/* ── 启动 ─────────────────────────────────────────────────── */
function mpModalBackdropClose(ev) {
  var m = document.getElementById('mp-modal');
  if (m && ev && ev.target === m) mpCloseModal();
}
if (typeof document !== 'undefined') {
  var _mpModal = document.getElementById('mp-modal');
  if (_mpModal) _mpModal.addEventListener('click', mpModalBackdropClose);
  document.addEventListener('keydown', function (ev) {
    if (ev && ev.key === 'Escape') mpCloseModal();
  });
}
function initMyPlan() { mpInit(); }
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initMyPlan);
} else {
  setTimeout(initMyPlan, 0);
}
