/**
 * 儿童端「我的规划」在线编辑器 — 前端交互测试（jsdom，my-plan.html）
 *
 * 覆盖：
 *  - 儿童登录后加载自己的规划：默认规划名称、20 天 / 5 个休息日 / 43 项任务、身份徽章、周筛选
 *  - 修改规划名称与说明（PUT /api/holiday/<child>/plan）→ DOM 更新 → 重新打开（刷新）仍保留
 *  - 完成状态切换（POST /api/holiday/<child>/task）：乐观更新、刷新保留、失败回滚并提示
 *  - 新增任务（POST /api/holiday/<child>/tasks）：校验（空内容 / 时长范围 / 休息日）、保存、刷新保留
 *  - 修改任务内容 / 时间安排 / 跨天移动（PUT /api/holiday/<child>/tasks/<id>）：失败保留输入、重试成功
 *  - 删除任务（DELETE /api/holiday/<child>/tasks/<id>）：失败保留任务、成功后移除并清理完成状态
 *  - 无权限：孩子打开另一个孩子的规划、切换到另一个孩子、写入被服务端 403 拒绝 → 明确提示
 *  - 读取失败：401 登录过期 / 500 服务端错误（可重试）/ 网络失败 → 明确提示
 *  - 家长会话：可切换查看/编辑两个孩子规划
 *  - 入口与样式：index / app / jemma / 假期页 / 登录身份选择 / 响应式断点 / 链接检查清单
 *
 * 运行：JSDOM_PATH=<jsdom 目录> node tests/test_my_plan.cjs
 */
const path = require('path');
const fs = require('fs');

const ROOT = path.resolve(__dirname, '..');
const JSDOM_CANDIDATES = [
  process.env.JSDOM_PATH,
  path.join(ROOT, 'node_modules', 'jsdom'),
  'C:/Users/h00603061/.workbuddy/binaries/node/workspace/node_modules/jsdom',
  'jsdom',
];
const JSDOM_PATH = JSDOM_CANDIDATES.find((p) => {
  if (!p) return false;
  try { require.resolve(p); return true; } catch (e) { return false; }
});
if (!JSDOM_PATH) {
  console.error('找不到 jsdom。请设置 JSDOM_PATH 或先执行 npm i jsdom --no-save');
  process.exit(2);
}
const { JSDOM, VirtualConsole } = require(JSDOM_PATH);

const FAILS = [];
let PASS = 0;
function check(cond, msg) {
  if (cond) { PASS++; console.log('  PASS  ' + msg); }
  else { FAILS.push(msg); console.log('  FAIL  ' + msg); }
}
function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

/* ── 种子与可变服务端状态 ─────────────────────────────────── */
const SEEDS = {};
function seedOf(child) {
  if (!SEEDS[child]) {
    SEEDS[child] = JSON.parse(fs.readFileSync(path.join(ROOT, 'data-seed', `twp_${child}_holiday_v2.json`), 'utf-8'));
  }
  return JSON.parse(JSON.stringify(SEEDS[child]));
}
function makePlan(child) {
  const seed = seedOf(child);
  return {
    child,
    version: seed.version || 2,
    planName: (child === 'jemma' ? 'Jemma' : 'Diya') + ' 的圣诞新年三周计划',
    updatedAt: '2026-12-15T09:00:00',
    holiday: Object.assign({}, seed.holiday),
    habits: seed.habits,
    habitLabels: seed.habitLabels,
    milestones: seed.milestones,
    nextCycleEnd: seed.nextCycleEnd,
    weeks: seed.weeks,
    days: seed.days,
    tasksDone: {},
  };
}
function freshState() {
  return { diya: makePlan('diya'), jemma: makePlan('jemma'), seq: 0 };
}
function findDay(plan, date) { return (plan.days || []).find((d) => d.date === date) || null; }
function findTask(plan, id) {
  for (const d of plan.days || []) {
    for (const it of d.items || []) {
      if (it.id === id) return { day: d, task: it };
    }
  }
  return null;
}
function taskCount(plan) {
  return (plan.days || []).reduce((n, d) => n + ((d.items || []).length), 0);
}

/* ── 静态脚本内联 ─────────────────────────────────────────── */
function inlineMyPlanScript(html) {
  const code = fs.readFileSync(path.join(ROOT, 'assets', 'my-plan.js'), 'utf-8')
    .replace(/<\/script/gi, '<\\/script')
    .replace(/<!--/g, '<\\!--');
  return html.replace(/<script\s+src="\/assets\/my-plan\.js"\s*><\/script>/i, '<script>\n' + code + '\n</script>');
}

/* ── fetch mock ───────────────────────────────────────────── */
function makeFetch(opts, flags, state, requests) {
  const session = opts.session || { authenticated: true, role: 'child', child: 'diya', name: 'Diya' };
  const reply = (obj, status) => Promise.resolve({
    ok: (status || 200) < 400,
    status: status || 200,
    json: () => Promise.resolve(JSON.parse(JSON.stringify(obj))),
  });
  const stamp = () => {
    state.seq = (state.seq || 0) + 1;
    return '2026-12-15T10:' + String(state.seq).padStart(2, '0') + ':00';
  };
  const deny = (c) => {
    const other = c === 'jemma' ? 'Jemma' : 'Diya';
    return reply({
      ok: false, error: 'forbidden', code: 'cross_child',
      message: '你登录的是 ' + (session.name || '') + ' 的账号，只能查看和编辑自己的规划，不能访问或修改 ' + other + ' 的内容。',
    }, 403);
  };
  const guard = (c) => {
    if (session.role === 'child' && session.child !== c) return deny(c);
    if (flags.forbidWrite) {
      return reply({
        ok: false, error: 'forbidden', code: 'child_scope',
        message: '当前账号只能查看和编辑自己的规划，不能执行这个操作。',
      }, 403);
    }
    return null;
  };

  return function (url, init) {
    url = String(url);
    init = init || {};
    const method = (init.method || 'GET').toUpperCase();
    const body = init.body ? JSON.parse(init.body) : null;
    requests.push({ url, method, body });

    if (url === '/api/auth/status') return reply(session);
    if (url === '/api/auth/logout') return reply({ ok: true });

    let m = /^\/api\/holiday\/(diya|jemma)$/.exec(url);
    if (m && method === 'GET') {
      const c = m[1];
      if (flags.loadFail) return Promise.reject(new Error('network down'));
      if (flags.load500) return reply({ ok: false, error: 'boom' }, 500);
      if (flags.load401) return reply({ ok: false, error: 'unauthorized', hint: '请先登录' }, 401);
      if (session.role === 'child' && session.child !== c) return deny(c);
      return reply(state[c]);
    }

    m = /^\/api\/holiday\/(diya|jemma)\/plan$/.exec(url);
    if (m && method === 'PUT') {
      const c = m[1];
      const blocked = guard(c); if (blocked) return blocked;
      if (flags.failPlanPut) return reply({ ok: false, error: 'save_failed', message: '云端写入失败' }, 500);
      const name = String((body && body.name) || '').trim();
      if (!name) return reply({ ok: false, error: 'invalid_name', message: '规划名称不能为空' }, 400);
      if (name.length > 60) return reply({ ok: false, error: 'invalid_name', message: '规划名称不能超过 60 个字' }, 400);
      const note = String((body && body.note) || '').trim();
      if (note.length > 300) return reply({ ok: false, error: 'invalid_note', message: '计划说明不能超过 300 个字' }, 400);
      state[c].planName = name;
      state[c].holiday.note = note;
      state[c].updatedAt = stamp();
      return reply({ ok: true, planName: name, note, updatedAt: state[c].updatedAt });
    }

    m = /^\/api\/holiday\/(diya|jemma)\/tasks$/.exec(url);
    if (m && method === 'POST') {
      const c = m[1];
      const blocked = guard(c); if (blocked) return blocked;
      if (flags.failTaskCreate) return reply({ ok: false, error: 'save_failed', message: '云端写入失败' }, 500);
      const plan = state[c];
      const date = String((body && body.date) || '');
      const day = findDay(plan, date);
      if (!day) return reply({ ok: false, error: 'invalid_date', message: '该日期不在本次三周规划范围内' }, 400);
      const label = String((body && body.label) || '').trim();
      if (!label) return reply({ ok: false, error: 'invalid_task', message: '任务内容不能为空' }, 400);
      if (label.length > 60) return reply({ ok: false, error: 'invalid_task', message: '任务内容不能超过 60 个字' }, 400);
      const sub = String((body && body.sub) || '').trim();
      if (sub.length > 200) return reply({ ok: false, error: 'invalid_task', message: '任务说明不能超过 200 个字' }, 400);
      const time = String((body && body.time) || '').trim();
      if (time && !/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) return reply({ ok: false, error: 'invalid_task', message: '开始时间格式应为 HH:MM（例如 09:30）' }, 400);
      let minutes = null;
      if (body && body.minutes !== null && body.minutes !== undefined && body.minutes !== '') {
        minutes = Number(body.minutes);
        if (!Number.isInteger(minutes) || minutes < 5 || minutes > 240) {
          return reply({ ok: false, error: 'invalid_task', message: '时长应为 5–240 之间的整数分钟' }, 400);
        }
      }
      const id = (c === 'jemma' ? 'J' : 'D') + '-E-' + String(++state.seq).padStart(8, '0');
      const task = { id, label, sub };
      if (time) task.time = time;
      if (minutes != null) task.minutes = minutes;
      if (!Array.isArray(day.items)) day.items = [];
      day.items.push(task);
      plan.updatedAt = stamp();
      return reply({ ok: true, task, date, days: plan.days, tasksDone: plan.tasksDone, updatedAt: plan.updatedAt });
    }

    m = /^\/api\/holiday\/(diya|jemma)\/tasks\/([^/]+)$/.exec(url);
    if (m && (method === 'PUT' || method === 'DELETE')) {
      const c = m[1];
      const tid = decodeURIComponent(m[2]);
      const blocked = guard(c); if (blocked) return blocked;
      const plan = state[c];
      const found = findTask(plan, tid);
      if (method === 'PUT') {
        if (flags.failTaskUpdate) return reply({ ok: false, error: 'save_failed', message: '云端写入失败' }, 500);
        if (!found) return reply({ ok: false, error: 'not_found', message: '任务不存在，可能已被删除，请刷新后查看最新规划' }, 404);
        const label = String((body && body.label) || '').trim();
        if (!label) return reply({ ok: false, error: 'invalid_task', message: '任务内容不能为空' }, 400);
        const newDate = String((body && body.date) || found.day.date);
        const target = findDay(plan, newDate);
        if (!target) return reply({ ok: false, error: 'invalid_date', message: '该日期不在本次三周规划范围内' }, 400);
        const fromDate = found.day.date;
        found.task.label = label;
        found.task.sub = String((body && body.sub) || '').trim();
        const time = String((body && body.time) || '').trim();
        if (time) found.task.time = time; else delete found.task.time;
        if (body && body.minutes !== null && body.minutes !== undefined && body.minutes !== '') found.task.minutes = Number(body.minutes);
        else delete found.task.minutes;
        if (newDate !== fromDate) {
          found.day.items.splice(found.day.items.indexOf(found.task), 1);
          if (!Array.isArray(target.items)) target.items = [];
          target.items.push(found.task);
        }
        plan.updatedAt = stamp();
        return reply({ ok: true, task: found.task, fromDate, toDate: newDate, days: plan.days, tasksDone: plan.tasksDone, updatedAt: plan.updatedAt });
      }
      if (flags.failTaskDelete) return reply({ ok: false, error: 'save_failed', message: '云端删除失败' }, 500);
      if (!found) return reply({ ok: false, error: 'not_found', message: '任务不存在，可能已被删除，请刷新后查看最新规划' }, 404);
      found.day.items.splice(found.day.items.indexOf(found.task), 1);
      delete plan.tasksDone[tid];
      plan.updatedAt = stamp();
      return reply({ ok: true, deleted: tid, days: plan.days, tasksDone: plan.tasksDone, updatedAt: plan.updatedAt });
    }

    m = /^\/api\/holiday\/(diya|jemma)\/task$/.exec(url);
    if (m && method === 'POST') {
      const c = m[1];
      const blocked = guard(c); if (blocked) return blocked;
      if (flags.failTaskToggle) return reply({ ok: false, error: 'save_failed', message: '云端写入失败' }, 500);
      const plan = state[c];
      if (!findTask(plan, body && body.id)) {
        return reply({ ok: false, error: 'not_found', message: '任务不存在，可能已被删除，请刷新后查看最新规划' }, 404);
      }
      if (body.done) plan.tasksDone[body.id] = true; else delete plan.tasksDone[body.id];
      return reply({ ok: true, id: body.id, done: !!body.done });
    }
    return reply({});
  };
}

/* ── 打开页面 ─────────────────────────────────────────────── */
function openPage(opts) {
  opts = opts || {};
  return new Promise((resolve) => {
    const raw = fs.readFileSync(path.join(ROOT, 'my-plan.html'), 'utf-8');
    const html = inlineMyPlanScript(raw);
    const errors = [];
    const state = opts.state || freshState();
    const flags = opts.flags || {};
    const requests = [];
    const vc = new VirtualConsole();
    vc.on('jsdomError', (e) => errors.push('[jsdomError] ' + ((e.detail && e.detail.stack) || e.message)));
    vc.on('error', (...a) => errors.push('[console.error] ' + a.join(' ')));
    const dom = new JSDOM(html, {
      runScripts: 'dangerously',
      url: 'http://localhost:5000/my-plan.html' + (opts.query || ''),
      virtualConsole: vc,
      beforeParse(window) {
        if (window.Element && window.Element.prototype) window.Element.prototype.scrollIntoView = function () {};
        if (window.HTMLElement && window.HTMLElement.prototype) window.HTMLElement.prototype.scrollIntoView = function () {};
        window.fetch = makeFetch(opts, flags, state, requests);
        window.addEventListener('error', (ev) => {
          errors.push('[window.error] ' + ((ev.error && ev.error.stack) || ev.message));
        });
        window.addEventListener('unhandledrejection', (ev) => {
          errors.push('[unhandledRejection] ' + ((ev.reason && ev.reason.stack) || ev.reason));
          if (ev.preventDefault) ev.preventDefault();
        });
      },
    });
    const window = dom.window;
    const doc = window.document;
    const ready = () => {
      const denied = doc.getElementById('mp-denied');
      const err = doc.getElementById('mp-error');
      const content = doc.getElementById('mp-content');
      return !!(window.MP && (window.MP.plan || (denied && !denied.hidden) || (err && !err.hidden) || (content && !content.hidden)));
    };
    const start = Date.now();
    const timer = setInterval(() => {
      if (ready() || Date.now() - start > 900) {
        clearInterval(timer);
        setTimeout(() => resolve({
          window, doc, errors, requests, state, flags,
          loaded: !!(window.MP && window.MP.plan),
        }), 30);
      }
    }, 10);
  });
}

function click(el) {
  if (!el) throw new Error('click: element missing');
  el.dispatchEvent(new el.ownerDocument.defaultView.MouseEvent('click', { bubbles: true, cancelable: true }));
}
function deniedVisible(doc) {
  const el = doc.getElementById('mp-denied');
  return !!el && !el.hidden;
}
function errorVisible(doc) {
  const el = doc.getElementById('mp-error');
  return !!el && !el.hidden;
}
function setVal(doc, id, val) {
  const el = doc.getElementById(id);
  if (!el) throw new Error('missing element #' + id);
  el.value = val;
}
function taskRow(doc, id) {
  return doc.querySelector('.mp-task[data-task-id="' + id + '"]');
}

/* ── 场景 1：Diya 儿童登录加载自己的规划 ──────────────────── */
async function scenarioDiyaLoad() {
  console.log('\n== 场景 1：Diya 儿童登录加载自己的规划 ==');
  const state = freshState();
  const p = await openPage({ state });
  const { window, doc, errors, requests } = p;
  check(p.loaded, '页面加载完成：MP.plan 就绪');
  check(errors.length === 0, '页面 JS 无错误' + (errors.length ? ' -> ' + errors.join(' | ') : ''));
  check(requests[0] && requests[0].url === '/api/auth/status', '启动先检查登录身份 /api/auth/status');
  check(requests.some((r) => r.url === '/api/holiday/diya' && r.method === 'GET'), '读取自己的规划 GET /api/holiday/diya');
  check(!requests.some((r) => r.url.indexOf('/api/holiday/jemma') === 0), '儿童账号不会请求另一个孩子的数据');
  check(doc.querySelectorAll('.mp-day').length === 20, '渲染 20 天规划卡片');
  check(doc.querySelectorAll('.mp-day.rest').length === 5, '标记 5 个休息日');
  check(doc.querySelectorAll('.mp-task').length === 43, '渲染 Diya 的 43 项任务');
  const restCard = doc.querySelector('.mp-day[data-date="2026-12-20"]');
  check(!!restCard && restCard.classList.contains('rest') && !!restCard.querySelector('.mp-rest')
    && !!restCard.querySelector('.mp-add-day') && restCard.querySelectorAll('.mp-task').length === 0,
    '休息日显示休息提示且也提供「在这天新增任务」按钮');
  const first = taskRow(doc, 'D-D1-T1');
  check(!!first && first.textContent.indexOf('Physics 解释题入门') >= 0 && !first.classList.contains('done'),
    '任务列表展示种子任务内容与完成状态');
  check(!!first && first.textContent.indexOf('25 分钟') >= 0, '任务展示解析出的时长（25 分钟）');
  const badge = doc.getElementById('mp-role-badge');
  check(!!badge && badge.textContent.indexOf('Diya 的账号') >= 0 && badge.textContent.indexOf('仅可查看和编辑自己的规划') >= 0,
    '身份徽章说明当前为 Diya 账号、只能编辑自己的规划');
  check(doc.getElementById('mp-switcher').hidden === true, '儿童账号隐藏孩子切换器');
  check(doc.getElementById('mp-title').textContent === 'Diya 的圣诞新年三周计划', '标题显示默认规划名称');
  check(doc.getElementById('mp-meta').textContent.indexOf('任务 0/43 已完成') >= 0, '统计显示任务完成 0/43');
  check(doc.querySelectorAll('#mp-week-tabs .mp-tab').length === 4, '周筛选含「全部」+ 3 周共 4 个页签');
  check(doc.getElementById('mp-back').getAttribute('href') === '/diya-holiday.html', '返回链接指向 Diya 假期页');
  const sync = doc.getElementById('mp-sync');
  check(!sync.hidden && sync.textContent.indexOf('已从云端加载最新规划') >= 0, '加载成功显示云端同步状态');
}

/* ── 场景 2：修改规划名称 / 说明 + 刷新保留 ───────────────── */
async function scenarioRenamePlan() {
  console.log('\n== 场景 2：修改规划名称与说明（刷新保留）==');
  const state = freshState();
  const p = await openPage({ state });
  const { window, doc, requests } = p;
  click(doc.getElementById('mp-edit-info'));
  check(!doc.getElementById('mp-modal').hidden && doc.getElementById('mp-modal-title').textContent.indexOf('编辑规划名称') >= 0,
    '点击「编辑规划名称/说明」打开弹窗');
  check(doc.getElementById('mp-info-name').value === 'Diya 的圣诞新年三周计划', '弹窗预填当前规划名称');
  check(doc.getElementById('mp-info-note').value.length > 0, '弹窗预填当前计划说明');
  // 空名称校验
  setVal(doc, 'mp-info-name', '   ');
  click(doc.getElementById('mp-info-save'));
  await sleep(30);
  const errEl = doc.getElementById('mp-modal-err');
  check(!errEl.hidden && errEl.textContent.indexOf('规划名称不能为空') >= 0, '空规划名称被拦截并提示');
  check(!requests.some((r) => r.method === 'PUT' && r.url.indexOf('/plan') > 0), '空名称不发起保存请求');
  check(!doc.getElementById('mp-modal').hidden, '校验失败时弹窗保持打开');
  // 正常保存
  setVal(doc, 'mp-info-name', 'Diya 的圣诞冲刺计划');
  setVal(doc, 'mp-info-note', '每天先做最小的一步');
  click(doc.getElementById('mp-info-save'));
  await sleep(60);
  const put = requests.find((r) => r.method === 'PUT' && r.url === '/api/holiday/diya/plan');
  check(!!put && put.body && put.body.name === 'Diya 的圣诞冲刺计划' && put.body.note === '每天先做最小的一步',
    'PUT /api/holiday/diya/plan 提交规划名称与说明');
  check(state.diya.planName === 'Diya 的圣诞冲刺计划' && state.diya.holiday.note === '每天先做最小的一步',
    '服务端状态已更新规划名称与说明');
  check(doc.getElementById('mp-modal').hidden, '保存成功后弹窗关闭');
  check(doc.getElementById('mp-title').textContent === 'Diya 的圣诞冲刺计划', '页面标题即时更新为新规划名称');
  check(doc.getElementById('mp-plan-name').textContent === 'Diya 的圣诞冲刺计划' && doc.title.indexOf('Diya 的圣诞冲刺计划') === 0,
    '顶栏与浏览器标题同步更新');
  check(doc.getElementById('mp-note').textContent === '每天先做最小的一步', '规划说明即时更新');
  const sync = doc.getElementById('mp-sync');
  check(sync.className.indexOf('ok') >= 0 && sync.textContent.indexOf('已保存到云端') >= 0, '保存成功状态条提示已同步到云端');
  check(doc.getElementById('mp-toast').textContent.indexOf('规划名称已保存到云端') >= 0, '保存成功 Toast 提示');
  // 重新打开（模拟刷新）
  const p2 = await openPage({ state });
  check(p2.doc.getElementById('mp-title').textContent === 'Diya 的圣诞冲刺计划'
    && p2.doc.getElementById('mp-note').textContent === '每天先做最小的一步',
    '刷新页面后仍显示最新规划名称与说明');
  check(p2.requests.some((r) => r.url === '/api/holiday/diya' && r.method === 'GET'), '刷新后重新从云端读取');
}

/* ── 场景 3：完成状态切换 + 刷新 + 失败回滚 ───────────────── */
async function scenarioToggleDone() {
  console.log('\n== 场景 3：完成状态切换（乐观更新 / 刷新保留 / 失败回滚）==');
  const state = freshState();
  const flags = {};
  const p = await openPage({ state, flags });
  const { doc, requests } = p;
  click(taskRow(doc, 'D-D1-T1').querySelector('.mp-check'));
  await sleep(60);
  const post = requests.find((r) => r.method === 'POST' && r.url === '/api/holiday/diya/task');
  check(!!post && post.body.id === 'D-D1-T1' && post.body.done === true, '点击完成 → POST /api/holiday/diya/task {id, done:true}');
  check(state.diya.tasksDone['D-D1-T1'] === true, '服务端 tasksDone 记录完成');
  check(taskRow(doc, 'D-D1-T1').classList.contains('done'), '任务行立即显示已完成样式');
  check(doc.getElementById('mp-meta').textContent.indexOf('任务 1/43 已完成') >= 0, '顶部统计即时更新为 1/43');
  check(doc.getElementById('mp-sync').textContent.indexOf('完成状态已保存到云端') >= 0, '完成状态保存成功提示');
  // 刷新保留
  const p2 = await openPage({ state, flags });
  check(taskRow(p2.doc, 'D-D1-T1').classList.contains('done')
    && p2.doc.getElementById('mp-meta').textContent.indexOf('任务 1/43 已完成') >= 0,
    '刷新后完成状态与统计保留');
  // 失败回滚
  flags.failTaskToggle = true;
  const before = p2.requests.length;
  click(taskRow(p2.doc, 'D-D1-T2').querySelector('.mp-check'));
  await sleep(80);
  check(p2.requests.slice(before).some((r) => r.method === 'POST' && r.url === '/api/holiday/diya/task' && r.body.id === 'D-D1-T2'),
    '失败场景确实发起了保存请求');
  check(!taskRow(p2.doc, 'D-D1-T2').classList.contains('done'), '保存失败后任务完成状态回滚');
  check(!state.diya.tasksDone['D-D1-T2'], '保存失败后服务端未记录该任务完成');
  const sync = p2.doc.getElementById('mp-sync');
  check(sync.className.indexOf('err') >= 0 && sync.textContent.indexOf('保存完成状态失败') >= 0
    && sync.textContent.indexOf('已恢复到修改前状态') >= 0, '保存失败状态条明确提示并说明已回滚');
  check(p2.doc.getElementById('mp-toast').textContent.indexOf('保存完成状态失败') >= 0, '保存失败 Toast 明确提示');
  // 重试成功
  flags.failTaskToggle = false;
  click(taskRow(p2.doc, 'D-D1-T2').querySelector('.mp-check'));
  await sleep(80);
  check(taskRow(p2.doc, 'D-D1-T2').classList.contains('done') && state.diya.tasksDone['D-D1-T2'] === true,
    '网络恢复后重试成功并保存');
}

/* ── 场景 4：新增任务 ─────────────────────────────────────── */
async function scenarioAddTask() {
  console.log('\n== 场景 4：新增任务（校验 / 保存 / 刷新保留）==');
  const state = freshState();
  const p = await openPage({ state });
  const { window, doc, requests } = p;
  click(doc.querySelector('.mp-day[data-date="2026-12-18"] .mp-add-day'));
  check(!doc.getElementById('mp-modal').hidden && doc.getElementById('mp-modal-title').textContent === '新增任务',
    '点击当天「新增任务」打开新增弹窗');
  check(doc.getElementById('mp-task-date').value === '2026-12-18', '日期默认选中打开时所在的那一天');
  const restOpt = doc.querySelector('#mp-task-date option[value="2026-12-20"]');
  check(!!restOpt && restOpt.disabled === false && restOpt.textContent.indexOf('休息日') >= 0,
    '日期下拉中休息日可选并标注「休息日」');
  // 空内容
  click(doc.getElementById('mp-task-save'));
  await sleep(20);
  check(doc.getElementById('mp-modal-err').textContent.indexOf('任务内容不能为空') >= 0, '空任务内容被拦截并提示');
  check(!requests.some((r) => r.method === 'POST' && /\/tasks$/.test(r.url)), '校验失败不发起新增请求');
  // 时长超范围
  setVal(doc, 'mp-task-label', '临时任务');
  setVal(doc, 'mp-task-min', '3');
  click(doc.getElementById('mp-task-save'));
  await sleep(20);
  check(doc.getElementById('mp-modal-err').textContent.indexOf('时长应为 5–240 之间的整数分钟') >= 0, '时长小于 5 被拦截并提示');
  // 正常保存
  setVal(doc, 'mp-task-label', 'Physics 错题重做 2 道');
  setVal(doc, 'mp-task-sub', '遮住答案写完整过程');
  setVal(doc, 'mp-task-time', '09:30');
  setVal(doc, 'mp-task-min', '30');
  click(doc.getElementById('mp-task-save'));
  await sleep(80);
  const post = requests.find((r) => r.method === 'POST' && r.url === '/api/holiday/diya/tasks');
  check(!!post && post.body.label === 'Physics 错题重做 2 道' && post.body.sub === '遮住答案写完整过程'
    && post.body.date === '2026-12-18' && post.body.time === '09:30' && post.body.minutes === 30,
    'POST /api/holiday/diya/tasks 提交完整字段（内容/说明/日期/时间/时长）');
  const day18 = findDay(state.diya, '2026-12-18');
  const added = day18.items[day18.items.length - 1];
  check(added.label === 'Physics 错题重做 2 道' && added.time === '09:30' && added.minutes === 30 && /^D-E-/.test(added.id),
    '服务端生成新任务 id 并写入 2026-12-18');
  check(doc.getElementById('mp-modal').hidden, '新增成功后弹窗关闭');
  const row = taskRow(doc, added.id);
  check(!!row && row.textContent.indexOf('Physics 错题重做 2 道') >= 0
    && row.textContent.indexOf('09:30 开始') >= 0 && row.textContent.indexOf('30 分钟') >= 0,
    '新任务立即出现在当天列表并展示时间安排');
  check(doc.querySelectorAll('.mp-task').length === 44 && doc.getElementById('mp-meta').textContent.indexOf('任务 0/44') >= 0,
    '任务总数与统计即时更新为 44');
  check(doc.getElementById('mp-sync').textContent.indexOf('新任务已保存到云端') >= 0, '新增成功提示已保存到云端');
  check(doc.getElementById('mp-toast').textContent.indexOf('新任务已保存到云端') >= 0, '新增成功 Toast 提示');
  // 休息日也可以灵活安排：直接点休息日卡片里的「新增任务」+ 保存
  click(doc.querySelector('.mp-day[data-date="2026-12-20"] .mp-add-day'));
  check(doc.getElementById('mp-task-date').value === '2026-12-20', '休息日卡片新增时日期默认选中该休息日');
  setVal(doc, 'mp-task-label', '休息日家庭桌游');
  setVal(doc, 'mp-task-time', '15:00');
  setVal(doc, 'mp-task-min', '45');
  click(doc.getElementById('mp-task-save'));
  await sleep(80);
  const restPost = requests.filter((r) => r.method === 'POST' && r.url === '/api/holiday/diya/tasks')[1];
  check(!!restPost && restPost.body.date === '2026-12-20' && restPost.body.label === '休息日家庭桌游'
    && restPost.body.time === '15:00' && restPost.body.minutes === 45,
    '休息日新增任务成功提交 POST（日期 2026-12-20 / 时间 / 时长）');
  const day20 = findDay(state.diya, '2026-12-20');
  const restTask = day20.items[day20.items.length - 1];
  check(state.diya.days.filter((d) => d.rest).length === 5 && day20.rest === true && restTask.label === '休息日家庭桌游',
    '休息日仍保持 rest 标记且任务写入当天');
  const restRow = taskRow(doc, restTask.id);
  check(!!restRow && restRow.textContent.indexOf('休息日家庭桌游') >= 0
    && doc.querySelector('.mp-day[data-date="2026-12-20"]').textContent.indexOf('休息日 · 完成 0/1') >= 0,
    '新任务立即出现在休息日卡片内，计数显示「休息日 · 完成 0/1」');
  check(doc.getElementById('mp-meta').textContent.indexOf('任务 0/45 已完成') >= 0
    && doc.querySelectorAll('.mp-day.rest').length === 5, '休息日任务计入总任务数（45），休息日天数仍为 5');
  check(doc.getElementById('mp-sync').textContent.indexOf('新任务已保存到云端') >= 0, '休息日新增成功提示已保存到云端');
  // 刷新保留（含休息日任务）
  const p2 = await openPage({ state });
  check(!!taskRow(p2.doc, added.id) && taskRow(p2.doc, added.id).textContent.indexOf('Physics 错题重做 2 道') >= 0,
    '刷新后新增任务仍然存在');
  const restRow2 = taskRow(p2.doc, restTask.id);
  check(!!restRow2 && restRow2.textContent.indexOf('休息日家庭桌游') >= 0
    && p2.doc.querySelector('.mp-day[data-date="2026-12-20"]').classList.contains('rest'),
    '刷新后休息日任务仍然保留在 2026-12-20');
}

/* ── 场景 5：编辑任务 / 改期 / 失败保留输入 ───────────────── */
async function scenarioEditTask() {
  console.log('\n== 场景 5：编辑任务内容与时间安排（改期 / 失败保留输入 / 刷新保留）==');
  const state = freshState();
  const flags = {};
  const p = await openPage({ state, flags });
  const { doc, requests } = p;
  click(taskRow(doc, 'D-D1-T1').querySelectorAll('.mp-mini')[0]);
  check(!doc.getElementById('mp-modal').hidden && doc.getElementById('mp-modal-title').textContent === '编辑任务',
    '点击「编辑」打开编辑弹窗');
  check(doc.getElementById('mp-task-label').value === 'Physics 解释题入门', '编辑弹窗预填任务内容');
  check(doc.getElementById('mp-task-sub').value.indexOf('选 1 道电学解释题') >= 0
    && doc.getElementById('mp-task-sub').value.indexOf('min') < 0, '编辑弹窗预填说明并剥离尾部时长文本');
  check(doc.getElementById('mp-task-min').value === '25', '编辑弹窗预填解析出的时长 25 分钟');
  check(doc.getElementById('mp-task-date').value === '2026-12-17', '编辑弹窗预填当前日期');
  // 先制造保存失败：弹窗保留输入、不丢内容
  flags.failTaskUpdate = true;
  setVal(doc, 'mp-task-label', '改：Physics 解释题 2 道');
  setVal(doc, 'mp-task-sub', '写完整四步法');
  setVal(doc, 'mp-task-date', '2026-12-19');
  setVal(doc, 'mp-task-time', '10:15');
  setVal(doc, 'mp-task-min', '45');
  click(doc.getElementById('mp-task-save'));
  await sleep(80);
  check(!doc.getElementById('mp-modal').hidden && !doc.getElementById('mp-modal-err').hidden
    && doc.getElementById('mp-modal-err').textContent.indexOf('保存任务修改失败') >= 0,
    '保存失败时弹窗保持打开并明确提示失败');
  check(doc.getElementById('mp-task-label').value === '改：Physics 解释题 2 道'
    && doc.getElementById('mp-task-time').value === '10:15' && doc.getElementById('mp-task-min').value === '45'
    && doc.getElementById('mp-task-date').value === '2026-12-19',
    '保存失败后用户填写的内容与时间安排完整保留');
  check(doc.getElementById('mp-task-save').disabled === false && doc.getElementById('mp-task-save').textContent === '保存修改',
    '保存失败后按钮恢复可用');
  const orig = findTask(state.diya, 'D-D1-T1');
  check(orig.day.date === '2026-12-17' && orig.task.label === 'Physics 解释题入门',
    '保存失败后服务端任务未被修改');
  // 恢复后重试成功
  flags.failTaskUpdate = false;
  click(doc.getElementById('mp-task-save'));
  await sleep(80);
  const put = requests.find((r) => r.method === 'PUT' && r.url === '/api/holiday/diya/tasks/D-D1-T1');
  check(!!put && put.body.label === '改：Physics 解释题 2 道' && put.body.sub === '写完整四步法'
    && put.body.date === '2026-12-19' && put.body.time === '10:15' && put.body.minutes === 45,
    'PUT /api/holiday/diya/tasks/D-D1-T1 提交修改后的内容与时间安排');
  const moved = findTask(state.diya, 'D-D1-T1');
  check(moved && moved.day.date === '2026-12-19' && moved.task.label === '改：Physics 解释题 2 道'
    && moved.task.time === '10:15' && moved.task.minutes === 45,
    '服务端任务内容/时间更新并移动到 2026-12-19');
  check(doc.getElementById('mp-modal').hidden, '保存成功后弹窗关闭');
  const oldDayRow = doc.querySelector('.mp-day[data-date="2026-12-17"] .mp-task[data-task-id="D-D1-T1"]');
  const newDayRow = doc.querySelector('.mp-day[data-date="2026-12-19"] .mp-task[data-task-id="D-D1-T1"]');
  check(!oldDayRow && !!newDayRow, '任务从原日期卡片移动到新日期卡片');
  check(!!newDayRow && newDayRow.textContent.indexOf('改：Physics 解释题 2 道') >= 0
    && newDayRow.textContent.indexOf('10:15 开始') >= 0 && newDayRow.textContent.indexOf('45 分钟') >= 0,
    '新日期卡片展示更新后的任务内容与时间');
  check(doc.getElementById('mp-sync').textContent.indexOf('任务修改已保存到云端') >= 0, '修改成功提示已同步到云端');
  // 刷新保留
  const p2 = await openPage({ state });
  const oldRow2 = p2.doc.querySelector('.mp-day[data-date="2026-12-17"] .mp-task[data-task-id="D-D1-T1"]');
  const newRow2 = p2.doc.querySelector('.mp-day[data-date="2026-12-19"] .mp-task[data-task-id="D-D1-T1"]');
  check(!oldRow2 && !!newRow2 && newRow2.textContent.indexOf('改：Physics 解释题 2 道') >= 0
    && newRow2.textContent.indexOf('45 分钟') >= 0, '刷新后修改与改期结果仍然保留');
  // 改期到休息日（12-20）：休息日也可灵活移入
  click(newRow2.querySelectorAll('.mp-mini')[0]);
  await sleep(20);
  const dp = p2.doc.getElementById('mp-task-date');
  const opt20 = dp.querySelector('option[value="2026-12-20"]');
  check(!!opt20 && opt20.disabled === false && opt20.textContent.indexOf('休息日') >= 0, '编辑弹窗中休息日日期可选');
  dp.value = '2026-12-20';
  click(p2.doc.getElementById('mp-task-save'));
  await sleep(80);
  const movedRest = findTask(state.diya, 'D-D1-T1');
  check(movedRest && movedRest.day.date === '2026-12-20' && movedRest.day.rest === true
    && movedRest.day.items.some((it) => it.id === 'D-D1-T1'),
    '任务成功跨天移入休息日 2026-12-20');
  const restTarget = p2.doc.querySelector('.mp-day[data-date="2026-12-20"] .mp-task[data-task-id="D-D1-T1"]');
  check(!!restTarget && p2.doc.querySelector('.mp-day[data-date="2026-12-20"]').classList.contains('rest')
    && p2.doc.querySelector('.mp-day[data-date="2026-12-20"]').textContent.indexOf('休息日 · 完成 0/1') >= 0,
    '任务显示在休息日卡片内且保留休息日标记');
  const p3 = await openPage({ state });
  check(!!p3.doc.querySelector('.mp-day[data-date="2026-12-20"] .mp-task[data-task-id="D-D1-T1"]')
    && !p3.doc.querySelector('.mp-day[data-date="2026-12-19"] .mp-task[data-task-id="D-D1-T1"]'),
    '刷新后任务仍留在休息日 2026-12-20');
}

/* ── 场景 6：删除任务 ─────────────────────────────────────── */
async function scenarioDeleteTask() {
  console.log('\n== 场景 6：删除任务（失败保留 / 成功后清理完成状态 / 刷新保留）==');
  const state = freshState();
  const flags = {};
  const p = await openPage({ state, flags });
  const { doc, requests } = p;
  // 先勾选完成，验证删除同步清理完成状态
  click(taskRow(doc, 'D-D1-T1').querySelector('.mp-check'));
  await sleep(60);
  check(state.diya.tasksDone['D-D1-T1'] === true, '删除前任务已完成');
  click(taskRow(doc, 'D-D1-T1').querySelector('.mp-mini-danger'));
  check(!doc.getElementById('mp-modal').hidden && doc.getElementById('mp-modal-title').textContent === '删除任务',
    '点击「删除」打开确认弹窗');
  check(doc.getElementById('mp-modal-body').textContent.indexOf('Physics 解释题入门') >= 0, '确认弹窗展示待删除任务内容');
  flags.failTaskDelete = true;
  click(doc.getElementById('mp-del-save'));
  await sleep(80);
  check(doc.getElementById('mp-modal-err').textContent.indexOf('删除任务失败') >= 0, '删除失败在弹窗内明确提示');
  check(!doc.getElementById('mp-modal').hidden && !!taskRow(doc, 'D-D1-T1'), '删除失败后弹窗保持打开且任务仍在');
  check(!!findTask(state.diya, 'D-D1-T1'), '删除失败后服务端任务仍在');
  check(doc.getElementById('mp-del-save').disabled === false && doc.getElementById('mp-del-save').textContent === '确认删除',
    '删除失败后按钮恢复可用');
  flags.failTaskDelete = false;
  click(doc.getElementById('mp-del-save'));
  await sleep(80);
  const del = requests.find((r) => r.method === 'DELETE' && r.url === '/api/holiday/diya/tasks/D-D1-T1');
  check(!!del, 'DELETE /api/holiday/diya/tasks/D-D1-T1 已发起');
  check(!findTask(state.diya, 'D-D1-T1') && state.diya.tasksDone['D-D1-T1'] === undefined,
    '服务端任务已删除且完成状态同步清理');
  check(doc.getElementById('mp-modal').hidden && !taskRow(doc, 'D-D1-T1'), '删除成功后弹窗关闭且任务行移除');
  check(doc.getElementById('mp-meta').textContent.indexOf('任务 0/42') >= 0, '删除后任务统计即时更新为 42');
  check(doc.getElementById('mp-sync').textContent.indexOf('任务已删除并同步到云端') >= 0, '删除成功提示已同步');
  const p2 = await openPage({ state });
  check(!taskRow(p2.doc, 'D-D1-T1') && p2.doc.querySelectorAll('.mp-task').length === 42,
    '刷新后删除结果仍然保留（42 项任务）');
}

/* ── 场景 7：无权限与读取失败提示 ─────────────────────────── */
async function scenarioPermissions() {
  console.log('\n== 场景 7：无权限 / 读取失败提示 ==');
  const state = freshState();
  // 7a：孩子打开另一个孩子的规划 URL
  const p = await openPage({ state, query: '?child=jemma' });
  check(deniedVisible(p.doc), 'Diya 账号打开 ?child=jemma 显示无权限面板');
  const msg = p.doc.getElementById('mp-denied-msg').textContent;
  check(msg.indexOf('Diya 的账号') >= 0 && msg.indexOf('只能查看和编辑自己的规划') >= 0 && msg.indexOf('Jemma') >= 0,
    '无权限文案明确说明当前账号与不可访问对象');
  check(p.doc.getElementById('mp-content').hidden === true, '无权限时不展示任何规划内容');
  check(!p.requests.some((r) => r.url.indexOf('/api/holiday/jemma') === 0), '无权限时不会请求 Jemma 的规划接口');
  check(!!p.doc.getElementById('mp-go-own'), '提供「打开我的规划」按钮');
  click(p.doc.getElementById('mp-go-own'));
  await sleep(80);
  check(p.doc.getElementById('mp-content').hidden === false && !deniedVisible(p.doc)
    && p.doc.getElementById('mp-title').textContent.indexOf('Diya') === 0,
    '点击「打开我的规划」后正常加载自己的规划');
  // 7b：孩子试图切换到另一个孩子
  p.window.mpSwitchChild('jemma');
  await sleep(30);
  check(deniedVisible(p.doc) && p.doc.getElementById('mp-denied-msg').textContent.indexOf('不能切换到 Jemma') >= 0,
    '孩子调用切换孩子被拒绝并明确提示');
  check(!p.requests.some((r) => r.url.indexOf('/api/holiday/jemma') === 0), '切换被拒后仍不请求另一个孩子数据');
  // 7c：服务端 403（写入越权）
  const state2 = freshState();
  const flags2 = { forbidWrite: true };
  const p2 = await openPage({ state: state2, flags: flags2 });
  click(p2.doc.getElementById('mp-edit-info'));
  setVal(p2.doc, 'mp-info-name', '越权改名');
  click(p2.doc.getElementById('mp-info-save'));
  await sleep(80);
  const err2 = p2.doc.getElementById('mp-modal-err').textContent;
  check(!p2.doc.getElementById('mp-modal-err').hidden && err2.indexOf('无权限') >= 0
    && err2.indexOf('只能查看和编辑自己的规划') >= 0, '写入被 403 拒绝时弹窗明确提示无权限');
  check(state2.diya.planName !== '越权改名' && p2.doc.getElementById('mp-title').textContent !== '越权改名',
    '403 后本地与服务端规划名称均未改变');
  check(!p2.doc.getElementById('mp-modal').hidden && p2.doc.getElementById('mp-info-save').disabled === false,
    '403 后保留输入并允许稍后重试');
  p2.window.mpCloseModal();
  click(taskRow(p2.doc, 'D-D1-T1').querySelector('.mp-check'));
  await sleep(80);
  const sync2 = p2.doc.getElementById('mp-sync');
  check(!taskRow(p2.doc, 'D-D1-T1').classList.contains('done') && sync2.textContent.indexOf('无权限') >= 0,
    '完成状态写入被 403 拒绝时回滚并提示无权限');
  // 7d：登录过期（读取 401）
  const p3 = await openPage({ state: freshState(), flags: { load401: true } });
  check(errorVisible(p3.doc) && p3.doc.getElementById('mp-error').textContent.indexOf('登录已过期') >= 0,
    '读取遇到 401 显示登录过期提示');
  check(!!p3.doc.querySelector('#mp-error a[href^="/login.html"]'), '登录过期面板提供重新登录入口');
  // 7e：服务端 500 与网络失败
  const p4 = await openPage({ state: freshState(), flags: { load500: true } });
  check(errorVisible(p4.doc) && p4.doc.getElementById('mp-error').textContent.indexOf('读取规划失败') >= 0
    && p4.doc.getElementById('mp-error').textContent.indexOf('服务器暂时不可用') >= 0,
    '读取遇到 500 显示明确错误');
  check(!!p4.doc.getElementById('mp-retry'), '读取失败提供重试按钮');
  p4.flags.load500 = false;
  click(p4.doc.getElementById('mp-retry'));
  await sleep(80);
  check(!!p4.window.MP.plan && p4.doc.getElementById('mp-content').hidden === false && !errorVisible(p4.doc),
    '点击重试后成功加载规划');
  const p5 = await openPage({ state: freshState(), flags: { loadFail: true } });
  check(errorVisible(p5.doc) && p5.doc.getElementById('mp-error').textContent.indexOf('网络连接失败') >= 0,
    '网络不可达时提示网络连接失败');
}

/* ── 场景 8：家长会话可切换两个孩子 ──────────────────────── */
async function scenarioParent() {
  console.log('\n== 场景 8：家长会话（可切换查看/编辑两个孩子）==');
  const state = freshState();
  const session = { authenticated: true, role: 'parent', child: null, name: '家长' };
  const p = await openPage({ state, query: '?child=jemma', session });
  const { doc, requests } = p;
  check(p.loaded && doc.getElementById('mp-title').textContent.indexOf('Jemma') === 0, '家长通过 ?child=jemma 加载 Jemma 的规划');
  const badge = doc.getElementById('mp-role-badge');
  check(badge.textContent.indexOf('家长账号') >= 0 && badge.textContent.indexOf('正在编辑 Jemma 的规划') >= 0,
    '身份徽章显示家长账号与当前编辑对象');
  check(doc.getElementById('mp-switcher').hidden === false, '家长可见孩子切换器');
  const jemmaChip = doc.querySelector('#mp-switcher .mp-chip[data-child="jemma"]');
  check(!!jemmaChip && jemmaChip.classList.contains('active'), '当前孩子页签高亮为 Jemma');
  click(doc.querySelector('#mp-switcher .mp-chip[data-child="diya"]'));
  await sleep(100);
  check(requests.some((r) => r.url === '/api/holiday/diya' && r.method === 'GET'), '切换后请求 Diya 的规划');
  check(doc.getElementById('mp-title').textContent.indexOf('Diya') === 0
    && doc.getElementById('mp-role-badge').textContent.indexOf('正在编辑 Diya 的规划') >= 0,
    '切换后页面展示 Diya 的规划');
  // 家长编辑 Jemma 的规划名称
  click(doc.querySelector('#mp-switcher .mp-chip[data-child="jemma"]'));
  await sleep(100);
  click(doc.getElementById('mp-edit-info'));
  setVal(doc, 'mp-info-name', 'Jemma 的轻松假期计划');
  click(doc.getElementById('mp-info-save'));
  await sleep(80);
  check(state.jemma.planName === 'Jemma 的轻松假期计划' && doc.getElementById('mp-title').textContent === 'Jemma 的轻松假期计划',
    '家长可修改 Jemma 的规划名称并即时更新');
  check(state.diya.planName === 'Diya 的圣诞新年三周计划', '修改 Jemma 不影响 Diya 的规划');
}

/* ── 场景 9：入口配置 / 登录页 / 样式 ─────────────────────── */
function scenarioStatic() {
  console.log('\n== 场景 9：入口配置、登录身份选择与响应式样式 ==');
  const index = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf-8');
  check(index.indexOf('href="/my-plan.html"') >= 0, 'index.html 含在线编辑规划入口');
  const app = fs.readFileSync(path.join(ROOT, 'app.html'), 'utf-8');
  check(app.indexOf('href="/my-plan.html?child=diya"') >= 0, 'app.html 侧栏含 Diya 在线编辑入口');
  const jemma = fs.readFileSync(path.join(ROOT, 'jemma.html'), 'utf-8');
  check(jemma.indexOf('href="/my-plan.html?child=jemma"') >= 0, 'jemma.html 侧栏含 Jemma 在线编辑入口');
  const dh = fs.readFileSync(path.join(ROOT, 'diya-holiday.html'), 'utf-8');
  const jh = fs.readFileSync(path.join(ROOT, 'jemma-holiday.html'), 'utf-8');
  check(dh.indexOf('href="/my-plan.html"') >= 0 && dh.indexOf('id="h-edit-plan-link"') >= 0, 'Diya 假期页含「编辑我的规划」入口');
  check(jh.indexOf('href="/my-plan.html"') >= 0 && jh.indexOf('id="h-edit-plan-link"') >= 0, 'Jemma 假期页含「编辑我的规划」入口');
  const login = fs.readFileSync(path.join(ROOT, 'login.html'), 'utf-8');
  check(login.indexOf('data-role="diya"') >= 0 && login.indexOf('data-role="jemma"') >= 0 && login.indexOf('data-role="parent"') >= 0,
    '登录页提供 家长 / Diya / Jemma 身份选择');
  check(login.indexOf('user: selectedRole') >= 0 && login.indexOf('/my-plan.html') >= 0,
    '登录请求携带身份并在孩子登录后默认进入我的规划');
  const css = fs.readFileSync(path.join(ROOT, 'assets', 'my-plan.css'), 'utf-8');
  check(/@media\s*\(max-width:768px\)/.test(css) && /\.mp-form-row\{flex-direction:column\}/.test(css)
    && /overflow-x:auto/.test(css), '样式包含 ≤768px 响应式布局（表单单列 / 周页签横向滚动）');
  const links = fs.readFileSync(path.join(ROOT, 'tests', 'check_links.py'), 'utf-8');
  check(links.indexOf("'my-plan.html'") >= 0, '链接检查清单包含 my-plan.html');
}

(async function main() {
  try {
    await scenarioDiyaLoad();
    await scenarioRenamePlan();
    await scenarioToggleDone();
    await scenarioAddTask();
    await scenarioEditTask();
    await scenarioDeleteTask();
    await scenarioPermissions();
    await scenarioParent();
    scenarioStatic();
  } catch (e) {
    FAILS.push('测试执行异常：' + (e && e.stack || e));
    console.error(e);
  }
  console.log(`\n结果: ${PASS} PASS / ${FAILS.length} FAIL`);
  if (FAILS.length) {
    console.log('FAILED_ITEMS=' + FAILS.join(' | '));
    process.exit(1);
  }
  process.exit(0);
})();
