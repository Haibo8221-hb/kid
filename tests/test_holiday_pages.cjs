/**
 * 圣诞新年专项页 — 前端交互测试（jsdom，双页：diya-holiday.html + jemma-holiday.html）
 *
 * 覆盖：
 *  - 页面加载与数据渲染（/api/holiday/<child> → 横幅 / 今日任务 / 4 个习惯 / 连签 / 周概览 / 三周时间轴）
 *  - 视图切换（今日 / 周概览 / 三周计划）、周切换、热力格子与时间轴圆点查看当天任务
 *  - 核心交互：任务勾选（乐观更新 + 学习块自动打勾 + 失败回滚）、习惯打卡、周末回顾提交
 *  - 休息日：横幅休息态、任务区休息卡、习惯按钮禁用且不发起写入
 *  - 家长视角折叠区：报告 / 错题 stats / 习惯 7·14·21 天趋势 / 月度里程碑 / 跨孩子对比 按需加载
 *  - 离线降级：服务端不可达时用 localStorage 缓存渲染；无缓存时错误提示
 *  - 入口链接：侧栏回学习台 + 互跳另一个孩子的假期页
 *
 * 运行：JSDOM_PATH=<jsdom 目录> node tests/test_holiday_pages.cjs
 * 退出码：0 = 全部通过；1 = 有失败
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

/* ── 断言收集 ─────────────────────────────────────────────── */
const FAILS = [];
let PASS = 0;
function check(cond, msg) {
  if (cond) { PASS++; console.log('  PASS  ' + msg); }
  else { FAILS.push(msg); console.log('  FAIL  ' + msg); }
}
function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

/* ── 种子数据 ─────────────────────────────────────────────── */
const SEEDS = {};
function seedOf(child) {
  if (!SEEDS[child]) {
    SEEDS[child] = JSON.parse(fs.readFileSync(path.join(ROOT, 'data-seed', `twp_${child}_holiday_v2.json`), 'utf-8'));
  }
  return SEEDS[child];
}
function dayOf(child, date) {
  return seedOf(child).days.find((d) => d.date === date) || null;
}

/* ── 静态脚本内联（jsdom 默认不加载外部 <script src>）────────── */
function inlineHolidayScript(html) {
  const code = fs.readFileSync(path.join(ROOT, 'assets', 'holiday.js'), 'utf-8')
    .replace(/<\/script/gi, '<\\/script')
    .replace(/<!--/g, '<\\!--');
  return html.replace(/<script\s+src="\/assets\/holiday\.js"\s*><\/script>/i, '<script>\n' + code + '\n</script>');
}

/* ── fetch mock（带请求记录与可注入故障）─────────────────────── */
function makeFetch(child, other, state, requests, opts) {
  const seed = seedOf(child);
  const otherSeed = seedOf(other);
  const reply = (obj, status) => Promise.resolve({
    ok: (status || 200) < 400,
    status: status || 200,
    // 真实 fetch 的 r.json() 返回独立解析的新对象，不与 mock 内部状态共享引用
    json: () => Promise.resolve(JSON.parse(JSON.stringify(obj))),
  });
  return function (url, init) {
    url = String(url);
    init = init || {};
    const method = (init.method || 'GET').toUpperCase();
    const body = init.body ? JSON.parse(init.body) : null;
    requests.push({ url, method, body });

    if (url === '/api/auth/status') return reply((opts && opts.session) || { authenticated: true });
    if (url === '/api/auth/logout') return reply({ ok: true });

    const holidayGet = url === '/api/holiday/' + child;
    if (holidayGet && method === 'GET') {
      if (opts && opts.failHoliday) return Promise.reject(new Error('network down'));
      if (opts && opts.holiday500) return reply({ ok: false, error: 'boom' }, 500);
      const payload = Object.assign({}, seed, {
        tasksDone: state.tasksDone, habitRecords: state.habits, reviews: state.reviews,
      });
      if (state.habitDefs) payload.habitDefs = state.habitDefs;
      if (opts && typeof opts.mutatePlan === 'function') opts.mutatePlan(payload);
      return reply(payload);
    }
    if (url === '/api/habits/' + child + '/defs' && method === 'POST') {
      if (opts && opts.failHabitDefsPost) return reply({ ok: false, error: 'save failed' }, 500);
      const defs = (body && Array.isArray(body.habits) ? body.habits : []).map((d) => {
        const item = { key: d.key, icon: d.icon || '·', name: d.name, standard: d.standard || '' };
        if (d.auto && d.key === 'study') item.auto = true;
        return item;
      });
      state.habitDefs = defs;
      const keys = defs.map((d) => d.key);
      Object.keys(state.habits || {}).forEach((date) => {
        const day = state.habits[date];
        Object.keys(day).forEach((k) => { if (keys.indexOf(k) < 0) delete day[k]; });
      });
      const labels = {};
      defs.forEach((d) => {
        labels[d.key] = { icon: d.icon, name: d.name, standard: d.standard };
        if (d.auto) labels[d.key].auto = true;
      });
      return reply({ ok: true, habitDefs: defs, habits: keys, habitLabels: labels });
    }
    if (url === '/api/holiday/' + child + '/task' && method === 'POST') {
      if (opts && opts.failTaskPost) return reply({ ok: false, error: 'save failed' }, 500);
      if (body.done) state.tasksDone[body.id] = true; else delete state.tasksDone[body.id];
      return reply({ ok: true, id: body.id, done: !!body.done });
    }
    if (url === '/api/habits/' + child && method === 'POST') {
      if (opts && opts.failHabitPost) return reply({ ok: false, error: 'save failed' }, 500);
      if (!state.habits[body.date]) state.habits[body.date] = {};
      state.habits[body.date][body.habit] = { done: !!body.done, time: body.done ? '2026-12-18T10:00:00' : null };
      return reply({ ok: true, date: body.date, habit: body.habit, done: !!body.done });
    }
    if (url === '/api/reviews/' + child && method === 'POST') {
      state.reviews = state.reviews.filter((r) => r.weekStart !== body.weekStart);
      const rev = Object.assign({ child, createdAt: '2026-12-27T20:00:00' }, body);
      state.reviews.push(rev);
      return reply({ ok: true, review: rev });
    }
    if (url === '/api/reports/' + child) {
      return reply({
        child, updated: '2026-12-14',
        reports: [{
          period: 'December 2026', year: '2026', label: 'Term 1',
          highlights: ['Maths 保持稳定', 'English 结构进步'],
          focus: [{ subject: 'English' }, { subject: 'Physics' }],
        }],
      });
    }
    if (url.indexOf('/api/errors/' + child) === 0) {
      return reply({ child, total: 4, by_cause: { concept: 2, careless: 1, time: 1 } });
    }
    if (url === '/api/holiday/' + other && method === 'GET') {
      return reply(Object.assign({}, otherSeed, { tasksDone: {}, habitRecords: {}, reviews: [] }));
    }
    return reply({});
  };
}

/* ── 打开页面并等待初始化完成 ────────────────────────────────── */
function openPage(opts) {
  const child = opts.child;
  const other = child === 'diya' ? 'jemma' : 'diya';
  const date = opts.date;
  return new Promise((resolve) => {
    const raw = fs.readFileSync(path.join(ROOT, `${child}-holiday.html`), 'utf-8');
    const html = inlineHolidayScript(raw);
    const errors = [];
    const state = opts.state || { tasksDone: {}, habits: {}, reviews: [] };
    const requests = [];
    const vc = new VirtualConsole();
    vc.on('jsdomError', (e) => errors.push('[jsdomError] ' + ((e.detail && e.detail.stack) || e.message)));
    vc.on('error', (...a) => errors.push('[console.error] ' + a.join(' ')));
    const dom = new JSDOM(html, {
      runScripts: 'dangerously',
      url: `http://localhost:5000/${child}-holiday.html?date=${date}`,
      virtualConsole: vc,
      beforeParse(window) {
        // jsdom 未实现 scrollIntoView（会打 jsdomError），打桩避免误报
        if (window.Element && window.Element.prototype) window.Element.prototype.scrollIntoView = function () {};
        if (window.HTMLElement && window.HTMLElement.prototype) window.HTMLElement.prototype.scrollIntoView = function () {};
        try {
          if (opts.preCache) {
            window.localStorage.setItem('holiday_' + child + '_cache', JSON.stringify(opts.preCache));
          }
        } catch (e) {}
        window.fetch = makeFetch(child, other, state, requests, opts);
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
    const finish = () => resolve({
      window, doc, errors, requests, state,
      loaded: !!(window.H && window.H.plan),
    });
    if (opts.settleMs != null) {
      setTimeout(finish, opts.settleMs);
      return;
    }
    let waited = 0;
    const timer = setInterval(() => {
      waited += 10;
      if (window.H && window.H.plan) {
        clearInterval(timer);
        setTimeout(finish, 20);
      } else if (waited >= 600) {
        clearInterval(timer);
        setTimeout(finish, 20);
      }
    }, 10);
  });
}

function click(el) {
  if (!el) throw new Error('click: element missing');
  el.dispatchEvent(new el.ownerDocument.defaultView.MouseEvent('click', { bubbles: true, cancelable: true }));
}

/* ── 场景 1：Diya 学习日（2026-12-18，Week 1 Day 2）─────────── */
async function scenarioDiyaActive() {
  console.log('\n== 场景 1：Diya 学习日（2026-12-18）==');
  const p = await openPage({ child: 'diya', date: '2026-12-18' });
  const { window, doc, errors, requests, state } = p;
  const day = dayOf('diya', '2026-12-18');
  const n = day.items.length;

  check(p.loaded, '页面加载：/api/holiday/diya 返回后 H.plan 就绪');
  check(errors.length === 0, '页面 JS 无错误' + (errors.length ? ' -> ' + errors.join(' | ') : ''));
  check(requests.some((r) => r.url === '/api/holiday/diya' && r.method === 'GET'), '初始化请求 GET /api/holiday/diya');

  // 横幅
  const banner = doc.getElementById('h-banner');
  check(/Day 2 \/ 20/.test(banner.textContent), '横幅显示 Day 2 / 20');
  check(banner.className.indexOf('h-banner-rest') < 0 && !!banner.querySelector('.h-ring'), '学习日横幅为渐变态且含进度环');
  check(banner.textContent.indexOf('距 1/5 还有') >= 0, '横幅显示距 1/5 剩余天数');

  // 今日任务
  const taskEls = [...doc.querySelectorAll('#h-tasks .h-task')];
  check(taskEls.length === n, `今日任务渲染 ${n} 项（实际 ${taskEls.length}）`);
  check(doc.getElementById('h-today-count').textContent === `0 / ${n} 完成`, '今日任务计数初始为 0 / N 完成');
  check(taskEls[0].dataset.taskId === day.items[0].id, '首项任务 data-task-id 与种子一致');
  check(taskEls[0].textContent.indexOf(day.items[0].label) >= 0, '任务标题正确渲染');
  const errorTask = taskEls.find((el) => el.dataset.taskId === 'D-D2-T2');
  check(!!errorTask && errorTask.className.indexOf('h-cat-error') >= 0, 'Error Book 任务套用 error 分类色');
  check(!!taskEls[0].querySelector('.h-min'), '任务时长（· NN min）被拆出渲染为 .h-min');

  // 习惯 / 连签 / 鼓励
  const habitEls = [...doc.querySelectorAll('#h-habits .h-habit')];
  check(habitEls.length === 4, '习惯打卡 4 项（sleep/exercise/screen/study）');
  check(habitEls.every((b) => !b.disabled), '学习日习惯按钮均可点击');
  check(habitEls.every((b) => b.className.indexOf(' on') < 0), '初始无习惯处于已打卡态');
  check(doc.getElementById('h-streak').textContent.indexOf('天连签') >= 0, '连签胶囊已渲染');
  check(doc.getElementById('h-streak').textContent.indexOf('本周完成率') >= 0, '连签胶囊含本周完成率');
  check(doc.getElementById('h-cheer').textContent.trim().length > 0, '鼓励语非空');

  // 视图：周概览
  window.switchView('week');
  check(doc.getElementById('view-week').classList.contains('active') && !doc.getElementById('view-today').classList.contains('active'),
    'switchView(week) 切换激活视图');
  check(doc.getElementById('h-topbar-title').textContent === '周概览', '顶栏标题切换为周概览');
  const tabs = [...doc.querySelectorAll('#h-week-tabs .h-wtab')];
  check(tabs.length === 3 && tabs[0].classList.contains('on'), '周切换 3 个页签且默认当前周（Week 1）');
  const cells = [...doc.querySelectorAll('#h-week-heat .h-cell')];
  check(cells.length === 7, '周热力渲染 7 个日期格');
  check(cells.some((c) => c.dataset.date === '2026-12-18' && c.classList.contains('today')), '今天格子带 today 态');
  check(cells.some((c) => c.dataset.date === '2026-12-20' && c.classList.contains('rest')), '12-20 休息日格子为 rest 态');
  check(cells.some((c) => c.dataset.date === '2026-12-19' && c.classList.contains('todo')), '未来学习日格子为 todo 态');
  check(cells.some((c) => c.dataset.date === '2026-12-17' && c.classList.contains('miss')), '过去未打卡学习日为 miss 态');
  check(doc.getElementById('h-week-progress').textContent.indexOf('Week 1') >= 0, '周进度卡显示 Week 1');
  check(!!doc.querySelector('#h-milestones .h-milestone'), 'Week 1 里程碑卡已渲染');
  check(doc.querySelector('#h-milestones .h-milestone').className.indexOf('achieved') < 0, '未完成时里程碑不显示已达成');
  check(doc.getElementById('h-review-card').innerHTML.trim() === '', '非周末不显示周末回顾卡');

  // 热力格子查看当天任务
  const cell19 = doc.querySelector('.h-cell[data-date="2026-12-19"]');
  click(cell19);
  const detail = doc.getElementById('h-heat-detail');
  check(!detail.hidden && detail.textContent.indexOf('Art build-up · trial sketches') >= 0, '点击热力格子展开当天任务详情');
  click(doc.querySelector('.h-cell[data-date="2026-12-19"]'));
  check(doc.getElementById('h-heat-detail').hidden, '再次点击同一格子收起详情');

  // 切换周
  window.switchWeek(2);
  check(doc.querySelectorAll('#h-week-tabs .h-wtab')[1].classList.contains('on'), 'switchWeek(2) 激活 Week 2 页签');
  check(doc.getElementById('h-week-progress').textContent.indexOf('Week 2') >= 0, '周进度卡跟随切到 Week 2');
  check(doc.getElementById('h-milestones').textContent.indexOf('2026-12-30') >= 0, 'Week 2 里程碑日期为 2026-12-30');
  window.switchWeek(1);

  // 视图：三周计划
  window.switchView('plan');
  check(doc.getElementById('view-plan').classList.contains('active'), 'switchView(plan) 激活三周计划视图');
  const dots = [...doc.querySelectorAll('#h-timeline .h-dot')];
  check(dots.length === 20, `时间轴渲染 20 个日期圆点（实际 ${dots.length}）`);
  check(dots.filter((d) => d.classList.contains('rest')).length === 5, '时间轴 5 个休息日圆点');
  check(dots.some((d) => d.dataset.date === '2026-12-18' && d.classList.contains('today')), '时间轴今天圆点为 today 态');
  const wcards = [...doc.querySelectorAll('#h-plan-weeks .h-week-card')];
  check(wcards.length === 3, '三周计划渲染 3 张周卡');
  check(wcards[0].textContent.indexOf('收口与最小步启动') >= 0 && wcards[1].textContent.indexOf('极简保持') >= 0
    && wcards[2].textContent.indexOf('返校前整合') >= 0, '三周标题与设计文档一致');
  check(wcards[0].textContent.indexOf('2026-12-17') >= 0 && wcards[0].textContent.indexOf('2026-12-23') >= 0, '周卡显示起止日期');
  click(doc.querySelector('.h-dot[data-date="2026-12-19"]'));
  const planDetail = doc.getElementById('h-plan-day-detail');
  check(!planDetail.hidden && planDetail.textContent.indexOf('Creative statement 草稿') >= 0, '点击时间轴圆点展开当天任务');
  click(doc.querySelector('.h-dot[data-date="2026-12-19"]'));
  check(doc.getElementById('h-plan-day-detail').hidden, '再次点击圆点收起当天任务');

  // 任务勾选（乐观更新 + 学习块自动打勾）
  window.switchView('today');
  const firstTask = () => doc.querySelector(`.h-task[data-task-id="${day.items[0].id}"]`);
  click(firstTask().querySelector('.h-check'));
  await sleep(60);
  check(firstTask().classList.contains('done'), '勾选任务后卡片立即变为 done 态');
  check(doc.getElementById('h-today-count').textContent === `1 / ${n} 完成`, '勾选后计数更新为 1 / N 完成');
  const taskPost = requests.find((r) => r.url === '/api/holiday/diya/task' && r.method === 'POST');
  check(!!taskPost && taskPost.body.id === day.items[0].id && taskPost.body.done === true,
    'POST /api/holiday/diya/task 请求体 {id, done:true} 正确');
  check(state.tasksDone[day.items[0].id] === true, '服务端状态收到任务勾选');
  const studyHabitEl = doc.querySelector('.h-habit[data-habit="study"]');
  check(studyHabitEl.classList.contains('on'), '完成任务后「学习块」习惯自动打勾');
  const studyPost = requests.find((r) => r.url === '/api/habits/diya' && r.body && r.body.habit === 'study' && r.body.done === true);
  check(!!studyPost && studyPost.body.date === '2026-12-18', '学习块自动打卡同步 POST /api/habits/diya');
  check(state.habits['2026-12-18'] && state.habits['2026-12-18'].study.done === true, '服务端状态记录学习块已打卡');
  check(doc.getElementById('h-streak').textContent.indexOf('1 天连签') >= 0, '当天有活动后连签变为 1 天');

  // 习惯打卡手动切换
  click(doc.querySelector('.h-habit[data-habit="sleep"]'));
  await sleep(40);
  check(doc.querySelector('.h-habit[data-habit="sleep"]').classList.contains('on'), '点击睡眠习惯后按钮变为已打卡');
  const sleepPost = requests.find((r) => r.url === '/api/habits/diya' && r.body && r.body.habit === 'sleep' && r.body.done === true);
  check(!!sleepPost && sleepPost.body.date === '2026-12-18', 'POST /api/habits/diya {date, habit:sleep, done:true}');
  check(state.habits['2026-12-18'].sleep.done === true, '服务端状态记录睡眠打卡');
  click(doc.querySelector('.h-habit[data-habit="sleep"]'));
  await sleep(40);
  check(!doc.querySelector('.h-habit[data-habit="sleep"]').classList.contains('on') && state.habits['2026-12-18'].sleep.done === false,
    '再次点击取消睡眠打卡并同步');

  // 学习块已由任务自动完成时，手动点击被拦截
  const habitReqBefore = requests.filter((r) => r.url === '/api/habits/diya').length;
  window.toggleHabit('study');
  await sleep(20);
  check(requests.filter((r) => r.url === '/api/habits/diya').length === habitReqBefore, '自动完成的学习块不会被手动点击重复提交');
  check(doc.getElementById('h-toast').textContent.indexOf('自动打勾') >= 0, '提示学习块由任务自动打勾');

  // 取消任务勾选
  click(firstTask().querySelector('.h-check'));
  await sleep(60);
  check(!firstTask().classList.contains('done') && state.tasksDone[day.items[0].id] === undefined, '取消勾选任务并同步 done:false');
  check(doc.getElementById('h-today-count').textContent === `0 / ${n} 完成`, '取消勾选后计数恢复 0 / N 完成');

  // 家长视角折叠区
  const parent = doc.getElementById('h-parent');
  check(parent.hidden, '家长视角默认折叠隐藏');
  window.toggleParent();
  check(!parent.hidden, 'toggleParent 展开家长视角');
  await sleep(80);
  const pbody = doc.getElementById('h-parent-body');
  check(requests.some((r) => r.url === '/api/reports/diya'), '家长视角按需请求 /api/reports/diya');
  check(requests.some((r) => r.url === '/api/errors/diya?stats=1'), '家长视角按需请求 /api/errors/diya?stats=1');
  check(requests.some((r) => r.url === '/api/holiday/jemma'), '家长视角按需请求另一孩子 /api/holiday/jemma');
  check(pbody.textContent.indexOf('学校报告（家长视角）') >= 0 && pbody.textContent.indexOf('December 2026') >= 0,
    '家长视角渲染学校报告');
  check(pbody.textContent.indexOf('Maths 保持稳定') >= 0, '家长视角展示报告 highlights');
  check(pbody.textContent.indexOf('错题库 · 错因分布') >= 0 && pbody.textContent.indexOf('概念没懂') >= 0,
    '家长视角渲染错因分布');
  check(pbody.textContent.indexOf('习惯打卡趋势（7 / 14 / 21 天窗口）') >= 0 && pbody.textContent.indexOf('近 7 天') >= 0
    && pbody.textContent.indexOf('近 14 天') >= 0 && pbody.textContent.indexOf('近 21 天') >= 0, '家长视角渲染 7/14/21 天习惯趋势');
  check(pbody.textContent.indexOf('阶段目标达成率') >= 0, '家长视角渲染周里程碑达成率');
  check(pbody.textContent.indexOf('跨孩子对比（任务完成率）') >= 0 && pbody.textContent.indexOf('Diya') >= 0
    && pbody.textContent.indexOf('Jemma') >= 0, '家长视角渲染跨孩子对比');
  check(doc.querySelectorAll('#h-parent-body .h-card').length >= 5, '家长视角包含 5 张以上数据卡');
  check(doc.getElementById('h-error').hidden, '正常加载时错误条保持隐藏');

  // 入口链接
  check(!!doc.querySelector('.h-sidebar-bottom a[href="/app.html"]'), '侧栏含回 Diya 学习台入口');
  check(!!doc.querySelector('.h-sidebar-bottom a[href="/jemma-holiday.html"]'), '侧栏含 Jemma 假期页互跳入口');
  window.toggleParent();
  check(parent.hidden, '再次 toggleParent 收起家长视角');
}

/* ── 场景 2：Diya 休息日（2026-12-20）────────────────────────── */
async function scenarioDiyaRest() {
  console.log('\n== 场景 2：Diya 休息日（2026-12-20）==');
  const p = await openPage({ child: 'diya', date: '2026-12-20' });
  const { window, doc, errors, requests, state } = p;
  check(p.loaded, '休息日页面正常加载');
  check(errors.length === 0, '休息日页面 JS 无错误' + (errors.length ? ' -> ' + errors.join(' | ') : ''));
  const banner = doc.getElementById('h-banner');
  check(banner.className.indexOf('h-banner-rest') >= 0, '休息日横幅切换为灰色休息态');
  check(banner.textContent.indexOf('休息日') >= 0 && banner.textContent.indexOf('不用打卡') >= 0, '休息日横幅文案提示不用打卡');
  check(!!doc.querySelector('#h-tasks .h-restcard'), '今日任务区显示休息卡');
  check(doc.getElementById('h-today-count').textContent === '休息日', '今日任务计数显示「休息日」');
  check(doc.getElementById('h-habits-title').textContent.indexOf('休息日') >= 0, '习惯卡标题切换为休息日');
  const habits = [...doc.querySelectorAll('#h-habits .h-habit')];
  check(habits.length === 4 && habits.every((b) => b.disabled && b.classList.contains('rest')),
    '休息日 4 个习惯按钮全部禁用并带 rest 样式');
  window.toggleHabit('sleep');
  window.toggleHabit('study');
  await sleep(30);
  check(!requests.some((r) => r.method === 'POST'), '休息日调用打卡逻辑不会发起任何写入请求');
  check(Object.keys(state.habits).length === 0, '休息日不产生习惯记录');
}

/* ── 场景 2b：休息日添加任务后（灵活安排）────────────────────── */
async function scenarioDiyaRestWithTask() {
  console.log('\n== 场景 2b：Diya 休息日已安排任务（2026-12-20）==');
  const mutatePlan = (payload) => {
    payload.days = JSON.parse(JSON.stringify(payload.days));
    const d20 = payload.days.find((d) => d.date === '2026-12-20');
    d20.items = [{ id: 'D-E-rest001', label: '休息日家庭桌游', sub: '一起玩 1 小时', time: '15:00', minutes: 60 }];
  };
  const p = await openPage({ child: 'diya', date: '2026-12-20', mutatePlan });
  const { window, doc, errors, requests, state } = p;
  check(p.loaded && errors.length === 0, '休息日含任务页面正常加载且 JS 无错误' + (errors.length ? ' -> ' + errors.join(' | ') : ''));
  check(doc.getElementById('h-today-count').textContent === '休息日 · 0 / 1 完成', '今日计数显示「休息日 · 0 / 1 完成」');
  const restCard = doc.querySelector('#h-tasks .h-restcard');
  check(!!restCard && restCard.textContent.indexOf('灵活安排') >= 0, '今日任务区仍显示休息日提示卡（灵活安排）');
  const taskEl = doc.querySelector('#h-tasks .h-task[data-task-id="D-E-rest001"]');
  check(!!taskEl && taskEl.textContent.indexOf('休息日家庭桌游') >= 0 && taskEl.textContent.indexOf('60 分钟') >= 0
    && taskEl.textContent.indexOf('15:00') >= 0, '休息日任务正常渲染内容/时长/开始时间');
  // 勾选完成（任务可打卡，不触发学习块自动打卡）
  click(taskEl.querySelector('.h-check'));
  await sleep(60);
  check(requests.some((r) => r.url === '/api/holiday/diya/task' && r.method === 'POST' && r.body.id === 'D-E-rest001' && r.body.done === true),
    '休息日任务勾选发起 POST /api/holiday/diya/task');
  check(state.tasksDone['D-E-rest001'] === true, '休息日任务完成状态写入');
  check(!requests.some((r) => r.url === '/api/habits/diya' && r.method === 'POST'), '休息日完成任务不触发习惯自动打卡');
  check(doc.getElementById('h-today-count').textContent === '休息日 · 1 / 1 完成', '勾选后计数更新为「休息日 · 1 / 1 完成」');
  // 周概览热力仍为 rest，日详情展示休息日任务
  window.switchView('week');
  window.selectHeatDay('2026-12-20');
  const detail = doc.getElementById('h-heat-detail');
  check(!!detail && detail.textContent.indexOf('休息日') >= 0 && detail.textContent.indexOf('休息日家庭桌游') >= 0,
    '周概览点击休息日显示当天已安排的任务');
  check(window.document.querySelector('#h-week-heat .h-cell.rest[data-date="2026-12-20"]') !== null,
    '含任务的休息日在热力图中仍标记为 rest');
  // 无任务休息日仍保持原休息卡（不受影响）
  const p0 = await openPage({ child: 'diya', date: '2026-12-20' });
  check(p0.doc.getElementById('h-today-count').textContent === '休息日' && !!p0.doc.querySelector('#h-tasks .h-restcard'),
    '未安排任务的休息日仍显示原休息卡与「休息日」计数');
}

/* ── 场景 3：Diya 周日回顾（2026-12-27，Week 2 周日）─────────── */
async function scenarioDiyaReview() {
  console.log('\n== 场景 3：Diya 周日周末回顾（2026-12-27）==');
  const p = await openPage({ child: 'diya', date: '2026-12-27' });
  const { window, doc, errors, requests, state } = p;
  check(p.loaded, '周日页面正常加载');
  check(errors.length === 0, '周日页面 JS 无错误' + (errors.length ? ' -> ' + errors.join(' | ') : ''));
  window.switchView('week');
  const tabs = [...doc.querySelectorAll('#h-week-tabs .h-wtab')];
  check(tabs[1].classList.contains('on'), '周日默认选中当前周 Week 2');
  const card = doc.getElementById('h-review-card');
  const hi = doc.getElementById('h-review-highlight');
  const tw = doc.getElementById('h-review-tweak');
  check(!!hi && !!tw && !!card.querySelector('.h-btn'), '周末回顾卡出现输入框与保存按钮');
  hi.value = '本周亮点：English 结构更清楚';
  tw.value = '下周微调：数学放到上午';
  click(card.querySelector('.h-btn'));
  await sleep(60);
  const post = requests.find((r) => r.url === '/api/reviews/diya' && r.method === 'POST');
  check(!!post && post.body.week === 2 && post.body.weekStart === '2026-12-24'
    && post.body.highlight === '本周亮点：English 结构更清楚' && post.body.tweak === '下周微调：数学放到上午',
    'POST /api/reviews/diya 请求体含 week / weekStart(2026-12-24) / highlight / tweak');
  check(state.reviews.length === 1 && state.reviews[0].weekStart === '2026-12-24', '服务端状态保存回顾');
  check(!!card.querySelector('.h-review-ro') && card.textContent.indexOf('本周亮点：English 结构更清楚') >= 0,
    '保存后回顾卡切换为只读展示');
  check(!doc.getElementById('h-review-highlight'), '保存后输入框收起');
  check(doc.getElementById('h-toast').textContent.indexOf('已保存') >= 0, '提示本周回顾已保存');

  // 空回顾不提交
  const before = requests.filter((r) => r.url === '/api/reviews/diya').length;
  window.H.reviews = [];
  window.hRenderWeek();
  click(card.querySelector('.h-btn'));
  await sleep(30);
  check(requests.filter((r) => r.url === '/api/reviews/diya').length === before && doc.getElementById('h-toast').textContent.indexOf('写一点点') >= 0,
    '空回顾不提交并提示写一点点');
}

/* ── 场景 4：Jemma 学习日（2026-12-18）───────────────────────── */
async function scenarioJemmaActive() {
  console.log('\n== 场景 4：Jemma 学习日（2026-12-18）==');
  const p = await openPage({ child: 'jemma', date: '2026-12-18' });
  const { window, doc, errors, requests, state } = p;
  const day = dayOf('jemma', '2026-12-18');
  const n = day.items.length;
  check(p.loaded, 'Jemma 页面加载：/api/holiday/jemma 返回后渲染');
  check(errors.length === 0, 'Jemma 页面 JS 无错误' + (errors.length ? ' -> ' + errors.join(' | ') : ''));
  check(requests.some((r) => r.url === '/api/holiday/jemma'), '初始化请求 GET /api/holiday/jemma');
  check(/Day 2 \/ 20/.test(doc.getElementById('h-banner').textContent), 'Jemma 横幅显示 Day 2 / 20');
  const taskEls = [...doc.querySelectorAll('#h-tasks .h-task')];
  check(taskEls.length === n, `Jemma 今日任务渲染 ${n} 项（实际 ${taskEls.length}）`);
  check(doc.getElementById('h-today-count').textContent === `0 / ${n} 完成`, 'Jemma 今日任务计数 0 / N 完成');
  check(doc.querySelectorAll('#h-habits .h-habit').length === 4, 'Jemma 习惯打卡 4 项');
  check(!!doc.querySelector('.h-sidebar-bottom a[href="/jemma.html"]'), 'Jemma 侧栏含回学习台入口');
  check(!!doc.querySelector('.h-sidebar-bottom a[href="/diya-holiday.html"]'), 'Jemma 侧栏含 Diya 假期页互跳入口');

  window.switchView('week');
  check(doc.querySelectorAll('#h-week-heat .h-cell').length === 7, 'Jemma 周热力 7 个日期格');
  window.switchView('plan');
  check(doc.querySelectorAll('#h-timeline .h-dot').length === 20, 'Jemma 时间轴 20 个圆点');
  const wcards = [...doc.querySelectorAll('#h-plan-weeks .h-week-card')];
  check(wcards.length === 3 && wcards[0].textContent.indexOf('轻量热身') >= 0
    && wcards[1].textContent.indexOf('家庭低负荷') >= 0 && wcards[2].textContent.indexOf('返校前校准') >= 0,
    'Jemma 三周标题与种子一致');

  window.switchView('today');
  click(doc.querySelector('.h-check'));
  await sleep(60);
  const taskPost = requests.find((r) => r.url === '/api/holiday/jemma/task' && r.method === 'POST');
  check(!!taskPost && taskPost.body.id === day.items[0].id && taskPost.body.done === true,
    'Jemma 任务勾选 POST /api/holiday/jemma/task 正确');
  check(state.tasksDone[day.items[0].id] === true, 'Jemma 服务端状态记录任务勾选');
  check(doc.querySelector('.h-task[data-task-id="' + day.items[0].id + '"]').classList.contains('done'), 'Jemma 任务卡变为 done 态');
  check(doc.querySelector('.h-habit[data-habit="study"]').classList.contains('on'), 'Jemma 完成任务后学习块自动打勾');
  check(requests.some((r) => r.url === '/api/habits/jemma' && r.body && r.body.habit === 'study'),
    'Jemma 学习块自动打卡写入 /api/habits/jemma');

  window.toggleParent();
  await sleep(80);
  const pbody = doc.getElementById('h-parent-body');
  check(requests.some((r) => r.url === '/api/holiday/diya'), 'Jemma 家长视角请求另一孩子 /api/holiday/diya');
  check(pbody.textContent.indexOf('跨孩子对比（任务完成率）') >= 0 && pbody.textContent.indexOf('Jemma') >= 0
    && pbody.textContent.indexOf('Diya') >= 0, 'Jemma 家长视角渲染跨孩子对比');
  check(pbody.textContent.indexOf('错题库 · 错因分布') >= 0, 'Jemma 家长视角渲染错因分布');
}

/* ── 场景 5：保存失败回滚（任务勾选）──────────────────────────── */
async function scenarioRollback() {
  console.log('\n== 场景 5：任务保存失败回滚（Diya 2026-12-18）==');
  const p = await openPage({ child: 'diya', date: '2026-12-18', failTaskPost: true });
  const { window, doc, errors, requests, state } = p;
  const day = dayOf('diya', '2026-12-18');
  check(p.loaded && errors.length === 0, '失败注入页面加载无 JS 错误');
  const firstTask = doc.querySelector(`.h-task[data-task-id="${day.items[0].id}"]`);
  click(firstTask.querySelector('.h-check'));
  await sleep(120);
  check(requests.some((r) => r.url === '/api/holiday/diya/task' && r.method === 'POST'), '已发起任务保存请求');
  check(state.tasksDone[day.items[0].id] === undefined, '保存失败后服务端状态未被修改');
  check(!doc.querySelector(`.h-task[data-task-id="${day.items[0].id}"]`).classList.contains('done'), '保存失败后任务卡回滚为非完成态');
  check(doc.getElementById('h-today-count').textContent === `0 / ${day.items.length} 完成`, '保存失败后今日计数回滚');
  check(!doc.querySelector('.h-habit[data-habit="study"]').classList.contains('on')
    && !(state.habits['2026-12-18'] && state.habits['2026-12-18'].study.done), '保存失败后随任务自动打勾的学习块一并回滚');
  check(doc.getElementById('h-toast').textContent.indexOf('已恢复到刚才的状态') >= 0, '失败后 Toast 提示已回滚');

  // 习惯保存失败回滚
  const p2 = await openPage({ child: 'jemma', date: '2026-12-18', failHabitPost: true });
  const { doc: doc2, state: state2, errors: errors2, requests: req2 } = p2;
  check(p2.loaded && errors2.length === 0, '习惯失败注入页面加载无 JS 错误');
  const ex = doc2.querySelector('.h-habit[data-habit="exercise"]');
  click(ex);
  await sleep(120);
  check(req2.some((r) => r.url === '/api/habits/jemma' && r.method === 'POST' && r.body.habit === 'exercise'), '已发起习惯保存请求');
  const exFresh = doc2.querySelector('.h-habit[data-habit="exercise"]');
  check(!exFresh.classList.contains('on') && !(state2.habits['2026-12-18'] && state2.habits['2026-12-18'].exercise), '习惯保存失败后本地与服务端均未记录');
  check(doc2.getElementById('h-toast').textContent.indexOf('已恢复到刚才的状态') >= 0, '习惯保存失败后 Toast 提示已回滚');
}

/* ── 场景 6：离线缓存降级 / 无缓存错误提示 ───────────────────── */
async function scenarioOffline() {
  console.log('\n== 场景 6：离线降级 ==');
  const seed = seedOf('diya');
  const cache = {
    plan: seed,
    tasksDone: { 'D-D2-T1': true },
    habits: {},
    reviews: [],
    savedAt: 1766000000000,
  };
  const p = await openPage({ child: 'diya', date: '2026-12-18', preCache: cache, failHoliday: true, settleMs: 260 });
  const { doc, errors } = p;
  check(p.loaded, '服务端不可达时从 localStorage 缓存恢复计划');
  check(errors.length === 0, '离线降级路径无 JS 错误' + (errors.length ? ' -> ' + errors.join(' | ') : ''));
  check(doc.querySelectorAll('#h-tasks .h-task').length === 3, '离线缓存渲染今日 3 项任务');
  check(!!doc.querySelector('.h-task[data-task-id="D-D2-T1"].done'), '离线缓存恢复已勾选任务态');
  check(doc.getElementById('h-banner').textContent.indexOf('Day 2 / 20') >= 0, '离线缓存渲染横幅');
  check(doc.getElementById('h-toast').textContent.indexOf('离线缓存') >= 0, '离线降级 Toast 提示');

  const p2 = await openPage({ child: 'jemma', date: '2026-12-18', holiday500: true, settleMs: 220 });
  check(!p2.loaded, '无缓存且服务端 500 时不渲染计划');
  check(!p2.doc.getElementById('h-error').hidden, '无缓存时显示错误提示条');
  check(p2.doc.getElementById('h-error').textContent.indexOf('数据读取失败') >= 0, '错误提示条文案包含「数据读取失败」');
  check(p2.errors.length === 0, '错误态无未捕获 JS 异常' + (p2.errors.length ? ' -> ' + p2.errors.join(' | ') : ''));
}

/* ── 场景 7：入口配置静态检查 ────────────────────────────────── */
function scenarioEntries() {
  console.log('\n== 场景 7：入口配置 ==');
  const index = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf-8');
  check(index.includes('href="/diya-holiday.html"') && index.includes('href="/jemma-holiday.html"'), '首页含两个孩子假期页入口链接');
  const app = fs.readFileSync(path.join(ROOT, 'app.html'), 'utf-8');
  check(app.includes('href="/diya-holiday.html"'), 'app.html 侧栏含 Diya 假期页入口');
  const jemma = fs.readFileSync(path.join(ROOT, 'jemma.html'), 'utf-8');
  check(jemma.includes('href="/jemma-holiday.html"'), 'jemma.html 侧栏含 Jemma 假期页入口');
  const css = fs.readFileSync(path.join(ROOT, 'assets', 'holiday.css'), 'utf-8');
  check(/@media\s*\(max-width:768px\)/.test(css) && /\.h-sidebar\{transform:translateX\(-100%\)/.test(css)
    && /grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/.test(css), '响应式：≤768px 抽屉侧栏 + 习惯 2 列');
  check(css.includes('conic-gradient') || fs.readFileSync(path.join(ROOT, 'assets', 'holiday.js'), 'utf-8').includes('conic-gradient'),
    '进度环使用 conic-gradient');
}

/* ── 场景 9：儿童账号只能查看自己的规划 ───────────────────── */
async function scenarioChildSession() {
  console.log('\n== 场景 9：儿童账号只能查看自己的规划 ==');
  const childSession = { authenticated: true, role: 'child', child: 'diya', name: 'Diya' };
  // 9a：Diya 账号打开自己的假期页
  const p = await openPage({ child: 'diya', date: '2026-12-18', session: childSession });
  check(p.loaded && p.errors.length === 0, 'Diya 儿童会话加载自己的假期页成功');
  check(p.doc.getElementById('h-other-child-link').hidden === true, '儿童会话隐藏「看另一个孩子假期页」链接');
  check(p.doc.getElementById('h-parent-btn').hidden === true, '儿童会话隐藏家长视角按钮');
  const note = p.doc.getElementById('h-session-note');
  check(!!note && note.textContent.indexOf('Diya 的账号') >= 0 && note.textContent.indexOf('只能查看和编辑自己的规划') >= 0,
    '侧栏显示儿童账号身份提示');
  const editLink = p.doc.getElementById('h-edit-plan-link');
  check(!!editLink && editLink.getAttribute('href') === '/my-plan.html', '儿童会话的编辑入口指向自己的规划页');
  p.window.toggleParent();
  check(p.doc.getElementById('h-parent').hidden === true, '儿童会话调用家长视角不展开');
  check(p.doc.getElementById('h-toast').textContent.indexOf('家长视角仅家长账号可用') >= 0, '儿童点击家长视角有明确提示');
  check(!p.requests.some((r) => r.url === '/api/holiday/jemma'), '儿童会话不会请求另一个孩子的规划');
  // 9b：Diya 账号打开 Jemma 的假期页 → 明确无权限，不请求数据
  const p2 = await openPage({ child: 'jemma', date: '2026-12-18', session: childSession, settleMs: 180 });
  check(!p2.loaded && p2.errors.length === 0, '跨孩子打开假期页不加载对方规划');
  const errBox = p2.doc.getElementById('h-error');
  check(!errBox.hidden && errBox.textContent.indexOf('Diya 的账号') >= 0
    && errBox.textContent.indexOf('只能查看和编辑自己的规划') >= 0,
    '跨孩子打开假期页显示明确无权限提示');
  check(!!errBox.querySelector('a[href="/my-plan.html"]'), '无权限提示提供「打开我的规划」入口');
  check(!p2.requests.some((r) => r.url === '/api/holiday/jemma'), '跨孩子打开假期页不请求对方规划接口');
  check(!p2.doc.getElementById('view-today').classList.contains('active'), '无权限时不展示今日任务视图');
  // 9c：家长会话仍可互跳 / 展开家长视角
  const p3 = await openPage({ child: 'diya', date: '2026-12-18', session: { authenticated: true, role: 'parent', child: null, name: '家长' } });
  check(p3.loaded && p3.doc.getElementById('h-other-child-link').hidden === false
    && p3.doc.getElementById('h-parent-btn').hidden === false, '家长会话保留互跳与家长视角入口');
  const editLink3 = p3.doc.getElementById('h-edit-plan-link');
  check(editLink3.getAttribute('href') === '/my-plan.html?child=diya', '家长会话的编辑入口带上 child 参数');
}

/* ── 场景 8：习惯项增删（可配置）────────────────────────────── */
async function scenarioHabitsManage() {
  console.log('\n== 场景 8：习惯项增删（Diya 2026-12-18）==');
  const p = await openPage({ child: 'diya', date: '2026-12-18' });
  const { window, doc, errors, requests, state } = p;
  check(p.loaded && errors.length === 0, '习惯管理页加载无 JS 错误' + (errors.length ? ' -> ' + errors.join(' | ') : ''));
  const manageBtn = doc.getElementById('h-habit-manage');
  check(!!manageBtn && !manageBtn.hidden && manageBtn.textContent === '管理', '习惯卡含管理按钮');
  click(manageBtn);
  check(window.H.habitEdit === true && manageBtn.textContent === '完成', '点击管理进入编辑模式');
  check(doc.querySelectorAll('#h-habits .h-habit-edit').length === 4 && !!doc.getElementById('h-new-habit-name'),
    '编辑模式展示 4 个习惯项与添加表单');
  const beforeHabitReq = requests.filter((r) => r.url === '/api/habits/diya').length;
  click(doc.querySelector('#h-habits .h-habit-edit[data-habit="sleep"]'));
  await sleep(30);
  check(requests.filter((r) => r.url === '/api/habits/diya').length === beforeHabitReq, '编辑模式点卡片不触发打卡写入');

  // 删除 screen
  click(doc.querySelector('.h-habit-edit[data-habit="screen"] .h-habit-del'));
  await sleep(60);
  const defsReq = requests.find((r) => r.url === '/api/habits/diya/defs' && r.method === 'POST');
  check(!!defsReq && defsReq.body.habits.length === 3 && !defsReq.body.habits.some((d) => d.key === 'screen'),
    '删除 screen → POST /api/habits/diya/defs 提交 3 项');
  check(Array.isArray(state.habitDefs) && state.habitDefs.length === 3 && !state.habitDefs.some((d) => d.key === 'screen'),
    '服务端状态已保存 3 项习惯定义');
  check(doc.querySelectorAll('#h-habits .h-habit-edit').length === 3 && window.H.habitEdit === true,
    '删除后编辑态剩 3 项并保持管理模式');
  check(doc.getElementById('h-toast').textContent.indexOf('习惯项已更新') >= 0, '删除成功 Toast 提示');

  // 添加 reading
  doc.getElementById('h-new-habit-name').value = '阅读';
  doc.getElementById('h-new-habit-icon').value = '📚';
  doc.getElementById('h-new-habit-std').value = '20 页';
  click(doc.querySelector('#h-habits .h-habit-add .h-btn'));
  await sleep(60);
  const addReq = requests.filter((r) => r.url === '/api/habits/diya/defs' && r.method === 'POST').slice(-1)[0];
  const added = state.habitDefs && state.habitDefs[3];
  check(!!addReq && addReq.body.habits.length === 4 && added && added.name === '阅读' && added.icon === '📚'
    && added.standard === '20 页' && /^[a-z][a-z0-9_]{0,23}$/.test(added.key),
    '添加阅读 → POST 4 项且新 key 符合白名单字符集');
  check(doc.querySelectorAll('#h-habits .h-habit-edit').length === 4 &&
    doc.querySelector('.h-habit-edit[data-habit="' + added.key + '"]').textContent.indexOf('阅读') >= 0,
    '添加后编辑态展示新习惯');

  // 退出管理并打卡新习惯
  click(doc.getElementById('h-habit-manage'));
  check(window.H.habitEdit === false && manageBtn.textContent === '管理', '再次点击完成退出编辑模式');
  const newTile = doc.querySelector('.h-habit[data-habit="' + added.key + '"]');
  check(!!newTile && newTile.textContent.indexOf('阅读') >= 0, '退出管理后打卡面板展示新增习惯');
  click(newTile);
  await sleep(50);
  const newPost = requests.find((r) => r.url === '/api/habits/diya' && r.body && r.body.habit === added.key && r.body.done === true);
  check(!!newPost && state.habits['2026-12-18'][added.key].done === true, '新增习惯可正常打卡并写入 /api/habits/diya');

  // 同名 / 空名拦截
  window.toggleHabitEdit();
  doc.getElementById('h-new-habit-name').value = '阅读';
  click(doc.querySelector('#h-habits .h-habit-add .h-btn'));
  await sleep(30);
  check(doc.getElementById('h-toast').textContent.indexOf('同名') >= 0, '同名习惯被拦截并提示');
  doc.getElementById('h-new-habit-name').value = '   ';
  click(doc.querySelector('#h-habits .h-habit-add .h-btn'));
  await sleep(30);
  check(doc.getElementById('h-toast').textContent.indexOf('起个名字') >= 0, '空名称被拦截并提示');

  // 至少保留 1 项
  window.deleteHabit(window.H.plan.habitDefs[0].key);
  await sleep(50);
  window.deleteHabit(window.H.plan.habitDefs[0].key);
  await sleep(50);
  window.deleteHabit(window.H.plan.habitDefs[0].key);
  await sleep(50);
  check(window.H.plan.habitDefs.length === 1, '连续删除后至少保留 1 项习惯');
  const countBefore = requests.filter((r) => r.url === '/api/habits/diya/defs').length;
  window.deleteHabit(window.H.plan.habitDefs[0].key);
  await sleep(30);
  check(window.H.plan.habitDefs.length === 1 && requests.filter((r) => r.url === '/api/habits/diya/defs').length === countBefore
    && doc.getElementById('h-toast').textContent.indexOf('至少保留 1 个') >= 0, '仅剩 1 项时阻止删除并提示');
}

/* ── 场景 9：习惯定义保存失败回滚 ─────────────────────────────── */
async function scenarioHabitDefsFail() {
  console.log('\n== 场景 9：习惯定义保存失败（Jemma 2026-12-18）==');
  const p = await openPage({ child: 'jemma', date: '2026-12-18', failHabitDefsPost: true });
  const { window, doc, errors, requests, state } = p;
  check(p.loaded && errors.length === 0, '失败注入页面加载无 JS 错误');
  window.toggleHabitEdit();
  click(doc.querySelector('.h-habit-edit[data-habit="screen"] .h-habit-del'));
  await sleep(80);
  check(requests.some((r) => r.url === '/api/habits/jemma/defs' && r.method === 'POST'), '已发起习惯定义保存请求');
  check(!state.habitDefs && window.hHabitDefs().length === 4 && doc.querySelectorAll('#h-habits .h-habit-edit').length === 4,
    '保存失败后保留原 4 项习惯定义');
  check(doc.getElementById('h-toast').textContent.indexOf('保存失败') >= 0, '习惯定义保存失败 Toast 提示');
}

/* ── 场景 10：里程碑 = 周任务全部完成 + 习惯达标率 ≥80% ──────── */
async function scenarioMilestoneRule() {
  console.log('\n== 场景 10：里程碑达成规则（Diya 2026-12-27 查看 Week 1）==');
  const seed = seedOf('diya');
  const w1days = seed.days.filter((d) => d.date >= '2026-12-17' && d.date <= '2026-12-23');
  const active = w1days.filter((d) => !d.rest && seed.holiday.restDays.indexOf(d.date) < 0);
  const tasksDone = {};
  w1days.forEach((d) => (d.items || []).forEach((it) => { tasksDone[it.id] = true; }));
  check(active.length === 6, 'Week 1 共 6 个学习日（12-20 休息）');

  // A：全部任务完成 + 习惯全部打卡 → 达成
  const habitsAll = {};
  active.forEach((d) => { habitsAll[d.date] = { sleep: { done: true }, exercise: { done: true }, screen: { done: true }, study: { done: true } }; });
  const pa = await openPage({ child: 'diya', date: '2026-12-27', state: { tasksDone: Object.assign({}, tasksDone), habits: habitsAll, reviews: [] } });
  check(pa.loaded && pa.errors.length === 0, '里程碑场景 A 加载无 JS 错误');
  pa.window.switchView('week');
  pa.window.switchWeek(1);
  const ma = pa.doc.querySelector('#h-milestones .h-milestone');
  check(!!ma && ma.classList.contains('achieved'), '任务全完成 + 习惯 100% → 里程碑带 achieved');
  check(ma.textContent.indexOf('习惯达标率 100%') >= 0 && ma.textContent.indexOf('已达成') >= 0,
    '里程碑文案显示习惯达标率 100% 与已达成');
  check(pa.window.hMilestoneAchieved(1) === true, 'hMilestoneAchieved(1) 为 true');

  // B：全部任务完成，但习惯 0 打卡（仅学习块随任务自动达成 6/24=25%）→ 不达成
  const pb = await openPage({ child: 'diya', date: '2026-12-27', state: { tasksDone: Object.assign({}, tasksDone), habits: {}, reviews: [] } });
  pb.window.switchView('week');
  pb.window.switchWeek(1);
  const mb = pb.doc.querySelector('#h-milestones .h-milestone');
  const hsb = pb.window.hWeekHabitStats(1);
  check(hsb.done === 6 && hsb.expected === 24 && hsb.rate === 25, '任务全完成仅自动学习块 → 习惯达标率 25%（6/24）');
  check(!!mb && !mb.classList.contains('achieved'), '仅任务完成但习惯未达标 → 里程碑不标记已达成');
  check(mb.textContent.indexOf('习惯达标率 25%') >= 0 && mb.textContent.indexOf('达成条件') >= 0,
    '里程碑展示习惯达标率与达成条件');
  check(mb.textContent.indexOf('未达成') < 0, '孩子视角里程碑卡不出现「未达成」负面字样');

  // C：习惯 100% 但任务未全部完成 → 不达成
  const pc = await openPage({ child: 'diya', date: '2026-12-27', state: { tasksDone: {}, habits: habitsAll, reviews: [] } });
  pc.window.switchView('week');
  pc.window.switchWeek(1);
  const mc = pc.doc.querySelector('#h-milestones .h-milestone');
  check(!!mc && !mc.classList.contains('achieved') && pc.window.hMilestoneAchieved(1) === false,
    '习惯达标但任务未全部完成 → 里程碑不达成');

  // D：阈值边界 79% 不达成，83% 达成
  const habits79 = {};
  active.slice(0, 4).forEach((d) => { habits79[d.date] = { sleep: { done: true }, exercise: { done: true }, screen: { done: true } }; });
  habits79[active[4].date] = { sleep: { done: true } };
  const pd = await openPage({ child: 'diya', date: '2026-12-27', state: { tasksDone: Object.assign({}, tasksDone), habits: habits79, reviews: [] } });
  pd.window.switchView('week');
  pd.window.switchWeek(1);
  check(pd.window.hWeekHabitStats(1).rate === 79 && pd.window.hMilestoneAchieved(1) === false,
    '习惯达标率 79% < 80% → 里程碑不达成');
  pd.window.H.habits[active[4].date].exercise = { done: true };
  pd.window.hRenderWeek();
  check(pd.window.hWeekHabitStats(1).rate === 83 && pd.window.hMilestoneAchieved(1) === true,
    '习惯达标率 83% ≥ 80% 且任务全完成 → 里程碑达成');
  check(pd.doc.querySelector('#h-milestones .h-milestone').classList.contains('achieved'), '阈值达标后里程碑卡切换 achieved');
}

(async function main() {
  try {
    await scenarioDiyaActive();
    await scenarioDiyaRest();
    await scenarioDiyaRestWithTask();
    await scenarioDiyaReview();
    await scenarioJemmaActive();
    await scenarioRollback();
    await scenarioOffline();
    scenarioEntries();
    await scenarioChildSession();
    await scenarioHabitsManage();
    await scenarioHabitDefsFail();
    await scenarioMilestoneRule();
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
