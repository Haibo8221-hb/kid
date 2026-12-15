/**
 * 假期规划全景图（holiday-panorama.html）静态与交互测试（jsdom，零外部依赖）
 *
 * 覆盖：
 *  - 当前规划全景：原文 81 项任务 / 6 个周卡 / 10 个休息日 / 2×4 习惯 / 2×3 里程碑全部渲染，内容与 seed 一致
 *  - 三视图切换：当前规划全景 / 家长共创版 / 小孩共创版，tabs aria 状态与 hash 深链
 *  - 两套独立规划：均含 学习目标 / 日常作息 / 活动安排 / 亲子协作 / 注意事项 五大板块，内容彼此独立不混用
 *  - 全景导览按钮（glance jump）目标存在、点击无脚本错误；打印按钮调用 window.print
 *  - 响应式与打印样式存在；无外部 JS/CSS 引用（自包含）
 *
 * 运行：JSDOM_PATH=<jsdom 目录> node tests/test_holiday_panorama.cjs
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

const HTML_PATH = path.join(ROOT, 'holiday-panorama.html');
const html = fs.readFileSync(HTML_PATH, 'utf8');

function loadPage(url) {
  const errors = [];
  const vc = new VirtualConsole();
  vc.on('jsdomError', (e) => errors.push('jsdomError: ' + e.message));
  vc.on('error', (m) => errors.push('console.error: ' + m));
  const dom = new JSDOM(html, {
    url: url || 'http://localhost/holiday-panorama.html',
    runScripts: 'dangerously',
    pretendToBeVisual: true,
    virtualConsole: vc,
  });
  return { dom, win: dom.window, doc: dom.window.document, errors };
}

function click(el) {
  el.dispatchEvent(new el.ownerDocument.defaultView.MouseEvent('click', { bubbles: true, cancelable: true }));
}

(async function main() {
  try {
    /* ── 0. 静态自包含检查 ─────────────────────────────── */
    console.log('\n[0] 自包含与资源');
    check(!/<script[^>]+src=/i.test(html), '页面无外部 <script src>（自包含）');
    check(!/<link[^>]+rel=["']stylesheet["']/i.test(html), '页面无外部样式表引用（自包含）');
    check(/<meta name="viewport"/.test(html), '包含 viewport 响应式声明');
    check(/@media \(max-width:760px\)/.test(html), '包含移动端响应式断点');
    check(/@media print/.test(html), '包含打印样式（只打印当前版）');

    /* ── 1. 当前规划全景：数据原样渲染 ─────────────────── */
    console.log('\n[1] 当前规划全景（原文未改动）');
    const { win, doc, errors } = loadPage();
    check(errors.length === 0, '页面加载无 JS 报错' + (errors.length ? ' -> ' + errors.join('; ') : ''));

    const seeds = {};
    for (const child of ['diya', 'jemma']) {
      seeds[child] = JSON.parse(fs.readFileSync(path.join(ROOT, 'data-seed', `twp_${child}_holiday_v2.json`), 'utf8'));
    }
    const allTasks = ['diya', 'jemma'].reduce((n, c) => n + seeds[c].days.reduce((s, d) => s + (d.items || []).length, 0), 0);
    const allRest = ['diya', 'jemma'].reduce((n, c) => n + seeds[c].days.filter((d) => d.rest).length, 0);
    const allWeeks = ['diya', 'jemma'].reduce((n, c) => n + seeds[c].weeks.length, 0);
    const allHabits = ['diya', 'jemma'].reduce((n, c) => n + seeds[c].habits.length, 0);
    const allMs = ['diya', 'jemma'].reduce((n, c) => n + seeds[c].milestones.reduce((s, m) => s + m.items.length, 0), 0);

    check(doc.querySelectorAll('.cur-task').length === allTasks && allTasks === 81, `任务条目 ${allTasks} 条全部渲染`);
    check(doc.querySelectorAll('.cur-day.rest').length === allRest && allRest === 10, `休息日 ${allRest} 个全部标记`);
    check(doc.querySelectorAll('.cur-week').length === allWeeks && allWeeks === 6, `周卡 ${allWeeks} 张全部渲染`);
    check(doc.querySelectorAll('.cur-habit').length === allHabits && allHabits === 8, `习惯项 ${allHabits} 个（2 人 × 4 项）`);
    check(doc.querySelectorAll('.cur-ms-card li').length === allMs, `里程碑条目 ${allMs} 条全部渲染`);
    check(!!doc.querySelector('#cur-diya') && !!doc.querySelector('#cur-jemma'), 'Diya / Jemma 两个全景分区存在');

    const bodyText = doc.body.textContent;
    let missing = [];
    for (const child of ['diya', 'jemma']) {
      const s = seeds[child];
      for (const d of s.days) {
        for (const it of d.items || []) {
          if (!bodyText.includes(it.label)) missing.push(child + '/' + it.id + '/label');
          if (it.sub && !bodyText.includes(it.sub)) missing.push(child + '/' + it.id + '/sub');
        }
      }
      for (const w of s.weeks) {
        if (!bodyText.includes(w.goal)) missing.push(child + '/week-goal');
        if (!bodyText.includes(w.label)) missing.push(child + '/week-label');
        for (const a of w.actions || []) {
          if (!bodyText.includes(a.label)) missing.push(child + '/action/' + a.id);
          if (a.sub && !bodyText.includes(a.sub)) missing.push(child + '/action-sub/' + a.id);
        }
      }
      for (const m of s.milestones) {
        for (const t of m.items) if (!bodyText.includes(t)) missing.push(child + '/milestone');
      }
      if (!bodyText.includes(s.holiday.note)) missing.push(child + '/holiday-note');
      for (const k of s.habits) {
        const lab = s.habitLabels[k];
        if (lab && !bodyText.includes(lab.standard)) missing.push(child + '/habit/' + k);
      }
    }
    check(missing.length === 0, '种子任务 / 周目标 / 周行动 / 里程碑 / 习惯 / 假期说明全部可见' + (missing.length ? ' 缺: ' + missing.slice(0, 6).join(', ') : ''));

    /* ── 2. 三视图切换与深链 ───────────────────────────── */
    console.log('\n[2] 三视图切换');
    const btnCur = doc.getElementById('tabbtn-current');
    const btnPar = doc.getElementById('tabbtn-parent');
    const btnChi = doc.getElementById('tabbtn-child');
    check(!!btnCur && !!btnPar && !!btnChi, '顶部三个切换按钮存在');
    check(doc.getElementById('tab-current').classList.contains('active'), '默认显示「当前规划全景」');
    check(btnCur.getAttribute('aria-selected') === 'true' && btnPar.getAttribute('aria-selected') === 'false', '初始 aria-selected 正确');

    click(btnPar);
    check(doc.getElementById('tab-parent').classList.contains('active') && !doc.getElementById('tab-current').classList.contains('active'), '点击「家长共创版」切换成功');
    check(doc.body.getAttribute('data-tab') === 'parent' && btnPar.getAttribute('aria-selected') === 'true', '家长版激活状态与 aria 同步');
    check(win.location.hash === '#parent', '切换后 URL hash 更新为 #parent');

    click(btnChi);
    check(doc.getElementById('tab-child').classList.contains('active') && !doc.getElementById('tab-parent').classList.contains('active'), '点击「小孩共创版」切换成功');
    check(doc.body.getAttribute('data-tab') === 'child', '小孩版激活状态同步');

    const deep = loadPage('http://localhost/holiday-panorama.html?tab=parent');
    check(deep.doc.getElementById('tab-parent').classList.contains('active') && deep.errors.length === 0, '?tab=parent 深链直接打开家长版且无报错');

    /* ── 3. 两套独立规划：五大板块齐备且互不混用 ─────────── */
    console.log('\n[3] 两套独立规划与五大板块');
    const lanes = ['学习目标', '日常作息', '活动安排', '亲子协作', '注意事项'];
    function checkPlan(panelId, prefix, otherPhrases, ownMarker) {
      const panel = doc.getElementById(panelId);
      check(!!panel, panelId + ' 面板存在');
      const heads = Array.from(panel.querySelectorAll('.lane-head h3')).map((h) => h.textContent.trim());
      check(heads.length === 5 && lanes.every((t, i) => heads[i] === t), panelId + ' 五大板块顺序为：' + lanes.join(' / '));
      check(lanes.every((_, i) => !!panel.querySelector('#' + prefix + '-' + ['goals', 'routine', 'activities', 'collab', 'cautions'][i])), panelId + ' 五个板块锚点 id 齐备');
      const jumps = Array.from(panel.querySelectorAll('.jump'));
      check(jumps.length === 5 && jumps.every((b) => !!panel.querySelector('#' + b.getAttribute('data-target'))), panelId + ' 全景导览 5 个按钮均指向本版板块');
      const txt = panel.textContent;
      check(txt.includes(ownMarker), panelId + ' 含本版专属定位文案');
      check(otherPhrases.every((p) => !txt.includes(p)), panelId + ' 未混入另一版的专属内容');
    }
    checkPlan('tab-parent', 'p', ['求助口令', '我也会为家人', 'Diya 想带走的 5 个成果'], '把节奏和边界搭好');
    checkPlan('tab-child', 'c', ['家长不做', 'P0', '家庭总目标'], '我的假期，我来选');

    /* ── 4. 导览按钮与打印 ─────────────────────────────── */
    console.log('\n[4] 导览与打印');
    const jump = doc.querySelector('#tab-parent .jump');
    click(jump);
    check(errors.length === 0, '点击全景导览按钮无脚本错误');
    let printed = 0;
    win.print = function () { printed++; };
    click(doc.getElementById('print-btn'));
    check(printed === 1, '点击「打印当前版」调用 window.print()');

    /* ── 5. 跳出率 / 完整体验：三个 tab 都可渲染且无报错 ── */
    console.log('\n[5] 稳定性');
    for (const name of ['current', 'parent', 'child', 'current']) {
      win.switchTab(name);
      check(doc.getElementById('tab-' + name).classList.contains('active'), 'switchTab("' + name + '") 正常');
    }
    check(errors.length === 0, '全程无 JS 报错' + (errors.length ? ' -> ' + errors.join('; ') : ''));

    console.log('\n' + '='.repeat(56));
    console.log(`结果: ${PASS} PASS / ${FAILS.length} FAIL`);
    if (FAILS.length) { console.log('FAILED:'); FAILS.forEach((f) => console.log('  - ' + f)); }
    process.exit(FAILS.length ? 1 : 0);
  } catch (e) {
    console.error('测试异常:', e);
    process.exit(1);
  }
})();
