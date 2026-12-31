/**
 * 子女教育工作台 — 前端冒烟回归测试（jsdom，双页：app.html + jemma.html）
 *
 * 用途：无需浏览器即可真实加载页面、执行页面 JS、解析 CSS，
 *   - 验证页面无顶层 JS 错误
 *   - 验证关键函数存在
 *   - 【核心】扫描全页所有 onclick 处理器引用的函数，确认都已定义
 *     （这类"悬空处理器"正是"点击无反应"的根因）
 *   - 模拟点击关键按钮，验证弹窗确实打开且 CSS 可见
 *   - 【决定卡持久化】点击语言/自主决定选项 → localStorage 落键 →
 *    多问卡互不覆盖 → 重新 init（模拟刷新）后已选项全部恢复
 *   - 【回归护栏】弹窗不得嵌套在另一个弹窗内 / 打开时祖先链不得有 display:none
 *     （jsdom 只算元素自身样式，不模拟「祖先不渲染则子树不可见」，
 *      历史上 avatar-modal 少写一个 </div> 曾让 llm-settings-modal 假阳性通过）
 *
 * 运行：node tools/smoke_test.cjs        （需在仓库根目录执行）
 * 退出码：0 = 全部通过；1 = 有失败
 */
const path = require('path');
const fs = require('fs');

const JSDOM_CANDIDATES = [
  process.env.JSDOM_PATH,
  'C:/Users/User/.workbuddy/binaries/node/workspace/node_modules/jsdom',
  'jsdom',
];
const JSDOM_PATH = JSDOM_CANDIDATES.find((p) => {
  if (!p) return false;
  try { require.resolve(p); return true; } catch (e) { return false; }
});
if (!JSDOM_PATH) {
  console.error('找不到 jsdom。请设置 JSDOM_PATH 或执行：cd C:/Users/User/.workbuddy/binaries/node/workspace && npm install jsdom');
  process.exit(2);
}
const { JSDOM, VirtualConsole } = require(JSDOM_PATH);

const PAGES = [
  {
    name: 'app.html (Diya)',
    file: path.resolve(__dirname, '..', 'app.html'),
    url: 'http://localhost:5000/app.html',
    requiredFns: [
      'openLLMSettings', 'llmSaveSettings', 'llmTestSettings', 'llmToggleKey',
      'sendChatMsg', 'loadDashboard', 'loadResources', 'toast',
      'renderTasks', 'markdownToHtml', 'switchTab', 'renderToday3Diya', 'checkReviewDue',
    ],
    modalCases: [
      { name: 'LLM 设置弹窗', btnId: 'llm-settings-btn', modalId: 'llm-settings-modal' },
      { name: '头像选择弹窗', btnId: 'profile-avatar', modalId: 'avatar-modal' },
    ],
    streakGuard: true,
    // url 感知 fetch mock：/api/twp 返回周计划（R5 异步化后三周卡由数据驱动渲染，
    // 不 mock 它则 .kid-task-card 不渲染，R1 的 Streak/Cheer 回归断言会被静默跳过）
    fetchMock: (url) => {
      if (String(url).includes('/api/twp')) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({
            child: 'diya', updatedAt: '2026-10-19T00:00:00+03:00',
            nextCycleEnd: '2026-11-04', version: 1,
            weeks: [
              { id: 'w1', label: 'Week 1 · 启动与摸底', start: '2026-10-15', end: '2026-10-21',
                goal: '节奏立起来', focus: '摸底',
                actions: [{ id: 'w1-d1', label: 'ESAT 摸底', sub: '40 分钟' }] },
              { id: 'w2', label: 'Week 2 · 定向补漏', start: '2026-10-22', end: '2026-10-28',
                goal: '只补没懂的', focus: '补漏',
                actions: [{ id: 'w2-d1', label: '补一类错题', sub: '' }] },
              { id: 'w3', label: 'Week 3 · 收口与锁定', start: '2026-10-29', end: '2026-11-04',
                goal: '固化决定', focus: '锁定',
                actions: [{ id: 'w3-d1', label: '第二次 ESAT', sub: '' }] },
            ],
          }),
        });
      }
      if (String(url).includes('/api/errors/')) {
        if (String(url).includes('stats=1')) {
          return Promise.resolve({
            ok: true,
            json: () => Promise.resolve({
              child: 'diya', total: 2, by_subject: { Maths: 2 }, by_cause: { careless: 1 },
              mastered_total: 0, active_total: 2, new_this_week: 2,
            }),
          });
        }
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve([
            { id: 'e1', subject: 'Maths', question: 'R7 mock Q1', solution: 'S1', date: '2026-10-18', type: 'concept' },
            { id: 'e2', subject: 'Physics', question: 'R7 mock Q2', solution: 'S2', date: '2026-10-19', type: 'careless' },
          ]),
        });
      }
      if (String(url).includes('/api/tasks')) {
        // 返回含 twp- 键的任务集：① 恢复 Task List onclick 护栏（toggleTask 等）
        // ② 验证 R2 过滤——twp 键不得渲染进 Task List（由 TWP 区渲染）
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({
            'general-demo-task': false,
            'english-petal': { done: false, name: 'PETAL' },
            'twp-diya-w1-d1': false,
          }),
        });
      }
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({
          endpoint: 'https://api.openai.com/v1', model: 'gpt-4o',
          temperature: 0.3, has_key: true, key_masked: 'sk-a…z',
        }),
      });
    },
  },
  {
    name: 'jemma.html (Jemma)',
    file: path.resolve(__dirname, '..', 'jemma.html'),
    url: 'http://localhost:5000/jemma.html',
    requiredFns: [
      'loadDashboard', 'switchTab', 'loadNotes', 'loadResources',
      'sendChatMsg', 'markdownToHtml', 'renderTasks', 'loadPlanner',
      'showAvatarPicker', 'openErrorModal',
    ],
    modalCases: [
      { name: '头像选择弹窗', btnId: 'profile-avatar', modalId: 'avatar-modal' },
      { name: '错题弹窗', btnId: 'add-error-btn', modalId: 'error-modal' },
    ],
    streakGuard: true,
    fetchMock: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }),
  },
];

// JS 关键字 / 内置对象，出现在 onclick 里但不是"待校验的全局函数"
const SKIP = new Set([
  'if','for','while','switch','catch','function','return','typeof','new','delete',
  'void','await','async','do','else','case','in','of','this','var','let','const',
  'alert','confirm','prompt','open','close',
  'Number','String','Boolean','Array','Object','JSON','Math','Date','parseInt','parseFloat','isNaN',
]);

// jsdom 默认不加载外部 <script src>，而 loadTasks 等关键函数在 assets/kid-common.js。
// 把本地 assets 脚本内联进 HTML 再执行，行为更接近真实浏览器（外链 http(s) 保留原样）。
// 注意：JS 源码注释里可能含 </script> 字样（kid.js 头部用法示例就有），
// 直接内联会提前闭合标签——必须转义成 <\/script（JS 字符串里等价，HTML 不会误判）。
function inlineScripts(html, baseDir) {
  return html.replace(/<script\s+src="([^"]+)"[^>]*>\s*<\/script>/gi, (m, src) => {
    if (/^https?:\/\//i.test(src)) return m;
    const p = path.join(baseDir, src.split('?')[0].replace(/^\//, ''));
    try {
      const code = fs.readFileSync(p, 'utf-8')
        .replace(/<\/script/gi, '<\\/script')
        .replace(/<!--/g, '<\\!--');
      return '<script>\n' + code + '\n</script>';
    }
    catch (e) { return m; }
  });
}

function runPage(page) {
  return new Promise((resolve) => {
    const rawHtml = fs.readFileSync(page.file, 'utf-8');
    const html = inlineScripts(rawHtml, path.resolve(__dirname, '..'));
    const errors = [];
    const pass = [];
    const fail = [];
    const vc = new VirtualConsole();
    vc.on('jsdomError', (e) => errors.push('[jsdomError] ' + (e.detail?.stack || e.message)));
    vc.on('error', (...a) => errors.push('[console.error] ' + a.join(' ')));

    const dom = new JSDOM(html, {
      runScripts: 'dangerously',
      url: page.url,
      virtualConsole: vc,
    });
    const { window } = dom;
    window.fetch = page.fetchMock;
    // jsdom 无 canvas 实现（getContext 返回 null），雷达图等绘制会误报 TypeError——
    // 打桩一个啥都干的假 2d context，让绘制链路能跑完（冒烟只关心 JS 无错）。
    const fakeCtx = new Proxy({}, {
      get: (t, k) => {
        if (k === 'measureText') return () => ({ width: 0 });
        if (k === 'createLinearGradient' || k === 'createRadialGradient' || k === 'createPattern') {
          return () => ({ addColorStop: () => {} });
        }
        if (k === 'getImageData') return () => ({ data: [] });
        return () => {};
      },
    });
    window.HTMLCanvasElement.prototype.getContext = () => fakeCtx;
    // async 加载函数（loadDashboard 等）里的 rejection 不能拖垮整个测试进程
    window.addEventListener('unhandledrejection', (e) => {
      errors.push('[unhandledRejection] ' + ((e.reason && e.reason.stack) || e.reason || e));
      if (e.preventDefault) e.preventDefault();
    });

    setTimeout(() => {
      const doc = window.document;

      // 1) 顶层 JS 错误
      if (errors.length === 0) pass.push('页面 JS 无顶层错误');
      else errors.forEach((e) => fail.push(e));

      // 2) 关键函数存在
      page.requiredFns.forEach((fn) => {
        if (typeof window[fn] === 'function') pass.push(`函数存在 ${fn}`);
        else fail.push(`函数缺失 ${fn}`);
      });

      // 3) 【核心】全页 onclick 处理器引用的函数必须都已定义
      //    直接扫描「实时 DOM 中已渲染的 onclick 属性」而非源码：
      //    模板字符串生成的 onclick 在 DOM 里已被插值解析，扫源码会误报。
      const clickEls = [...doc.querySelectorAll('[onclick]')];
      const refs = new Set();
      clickEls.forEach((el) => {
        const attr = el.getAttribute('onclick') || '';
        [...attr.matchAll(/(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(/g)].forEach((m) => refs.add(m[1]));
      });
      let dangling = 0;
      [...refs].sort().forEach((n) => {
        if (SKIP.has(n)) return;
        if (typeof window[n] === 'function') pass.push(`onclick->${n} 已定义`);
        else { dangling++; fail.push(`onclick->${n} 悬空未定义（点击将无反应）`); }
      });
      if (dangling === 0) pass.push(`全页 ${refs.size} 个 onclick 处理器引用函数全部已定义`);

      // 4) 点击 -> 弹窗打开（含 CSS 可见性）
      page.modalCases.forEach((c) => {
        const btn = doc.getElementById(c.btnId);
        const modal = doc.getElementById(c.modalId);
        if (!btn) { fail.push(`${c.name}: 按钮 #${c.btnId} 不存在`); return; }
        if (!modal) { fail.push(`${c.name}: 弹窗 #${c.modalId} 不存在`); return; }
        let thrown = null;
        try { btn.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true })); }
        catch (e) { thrown = e.message; }
        const hasOpen = modal.classList.contains('open');
        const disp = window.getComputedStyle(modal).display;
        if (thrown) fail.push(`${c.name}: 点击抛错 ${thrown}`);
        else if (hasOpen && disp === 'flex') pass.push(`${c.name}: 点击后打开且可见 (display=${disp})`);
        else fail.push(`${c.name}: 点击后未打开 (open=${hasOpen}, display=${disp})`);
      });

      // 5) 【回归护栏】所有弹窗必须是 main 的直接子元素（不得嵌套在别的弹窗内）
      const overlays = [...doc.querySelectorAll('.modal-overlay')];
      let nested = 0;
      overlays.forEach((o) => {
        const p = o.parentElement;
        if (p && p.classList && p.classList.contains('modal-overlay')) {
          nested++;
          fail.push(`弹窗 #${o.id} 被错误嵌套在 #${p.id || '(匿名)'} 内：父级 display:none 会使整棵子树不渲染`);
        }
      });
      if (nested === 0) {
        pass.push(`${overlays.length} 个弹窗均为独立顶层节点，无错误嵌套`);
        overlays.forEach((o) => pass.push(`弹窗 #${o.id} 挂载于 <${o.parentElement.tagName.toLowerCase()}>`));
      }

      // 6) 【回归护栏】弹窗打开时，祖先链上不得有 display:none（否则真实浏览器不可见）
      page.modalCases.forEach((c) => {
        const modal = doc.getElementById(c.modalId);
        if (!modal) return;
        let n = modal.parentElement, hidden = null;
        while (n && n.tagName !== 'BODY') {
          if (window.getComputedStyle(n).display === 'none') { hidden = n.tagName + (n.id ? '#' + n.id : ''); break; }
          n = n.parentElement;
        }
        if (hidden) fail.push(`${c.name}: 祖先 ${hidden} 为 display:none，弹窗在真实浏览器中不可见`);
        else pass.push(`${c.name}: 祖先链无 display:none 阻断`);
      });


      // 7) 【决定卡持久化 · 2026-10-19 回归护栏】Latin/自主决定刷新后不得丢失：
      //    点击 → picked + localStorage 落键；多问卡两组互不覆盖；
      //    重新 init（模拟 F5 / 部署流水线刷新）后已选项全部恢复
      try {
        var decideCards = [...doc.querySelectorAll('.kid-decide-card')];
        if (decideCards.length) {
          var dcard = decideCards[0];
          var dgroups = [...dcard.querySelectorAll('.kid-choices')];
          if (!dgroups.length) {
            fail.push('决定卡缺少 .kid-choices 选项组');
          } else {
            var dopt1 = dgroups[0].querySelector('[data-choice]');
            dopt1.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
            if (dopt1.classList.contains('picked')) pass.push('决定卡：点击后进入 picked 选中态');
            else fail.push('决定卡：点击后未进入 picked 选中态');
            var dkey1 = dgroups[0].dataset.kidStampKey;
            if (dkey1 && window.localStorage.getItem(dkey1) === dopt1.dataset.choice)
              pass.push('决定卡：localStorage 已写入 ' + dkey1 + '=' + dopt1.dataset.choice);
            else fail.push('决定卡：localStorage 未写入选择（key=' + dkey1 + '）');
            if (dgroups.length > 1) {
              var dopt2 = dgroups[1].querySelector('[data-choice]');
              dopt2.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
              if (dopt1.classList.contains('picked') && dopt2.classList.contains('picked'))
                pass.push('决定卡：多问卡两组选择互不覆盖（key 分组修复验证）');
              else fail.push('决定卡：第二问的选择覆盖了第一问（key 互斥 bug 复现）');
            }
            // 模拟刷新：重新 init（幂等）→ 已选项必须全部恢复
            window.KidStamp.init('body');
            var allBack = true, lost = [];
            dgroups.forEach(function (g) {
              var k = g.dataset.kidStampKey;
              var v = k ? window.localStorage.getItem(k) : null;
              var hit = v ? [...g.querySelectorAll('[data-choice]')].filter(function (o) { return o.dataset.choice === v; })[0] : null;
              if (!hit || !hit.classList.contains('picked')) { allBack = false; lost.push(k || '(无 key)'); }
            });
            if (allBack) pass.push('决定卡：重新 init（模拟 F5 刷新）后已选项全部恢复');
            else fail.push('决定卡：重新 init 后已选项丢失（刷新不持久）：' + lost.join('、'));
            var dstamp = dcard.querySelector('.kid-stamp');
            if (dstamp && dstamp.textContent && dstamp.textContent.trim() !== 'Your call')
              pass.push('决定卡：角标显示「' + dstamp.textContent.trim() + '」');
            else fail.push('决定卡：角标未反映已选状态');
            // R14：decide-once 卡已决归档条（全部问题已决 → 折叠 + 点开可改）
            if (dcard.dataset.decideOnce === 'true') {
              var dbar = dcard.querySelector('.kid-decided-bar');
              if (dbar && dbar.textContent.indexOf('Decided') !== -1)
                pass.push('R14：已决归档条（' + dbar.textContent.trim() + '）');
              else fail.push('R14：归档条未出现（decide-once 未生效）');
              if (dbar) {
                dbar.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
                if (dcard.classList.contains('kid-expanded')) pass.push('R14：点归档条可展开改选');
                else fail.push('R14：归档条点击未展开');
              }
            }
          }
        }
      } catch (e) { fail.push('决定卡持久化测试抛错：' + e.message); }

      // R8：KidAsk 周轮换问题池已应用（strong 文案非空且来自池）
      try {
        var pk = doc.querySelector('.kid-ask-card[data-question-pool] strong');
        if (pk && pk.textContent.trim()) pass.push('R8：周轮换问题池已应用（本周问：「' + pk.textContent.trim().slice(0, 18) + '」）');
        else fail.push('R8：问题池未应用（strong 为空或缺失）');
      } catch (e) { fail.push('R8：断言抛错 ' + e.message); }

      // R8 回归（P0-5 修复）：答案 key 必须含 epoch 周序号——问题按周轮换，
      // 修复前旧答案会错位显示在新问题下（V3 计划 M5 既定方案）
      try {
        var askCard = doc.querySelector('.kid-ask-card[data-question-pool]');
        var ta = askCard && askCard.querySelector('.kid-ask-input');
        var saveBtn = askCard && askCard.querySelector('.kid-ask-actions .kid-btn-primary');
        if (askCard && ta && saveBtn) {
          var wi = Math.floor(Date.now() / 604800000);
          var pid = window.KID_CHILD || (doc.body && doc.body.dataset && doc.body.dataset.kidPage) || 'app';
          // docIndex 是 1 基序号（跨页面稳定），key 必须与 kid.js 的算法一致
          var idx = [...doc.querySelectorAll('.kid-ask-card')].indexOf(askCard) + 1;
          var expectKey = 'kid-ask-' + pid + '-' + idx + '-' + wi;
          ta.value = 'week-scoped answer';
          saveBtn.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
          if (window.localStorage.getItem(expectKey) === 'week-scoped answer')
            pass.push('R8 回归：KidAsk 答案按周存取（key=' + expectKey + '）');
          else fail.push('R8 回归：答案未写入含周序号的 key（期望 ' + expectKey + '）');
          // 切到下一周重新 init：问题应轮换，且旧答案不得回填到新问题下
          // （jsdom 窗口有独立的 Date，必须同时覆盖 Node 侧与 window 侧）
          var qOld = askCard.querySelector('strong').textContent;
          var realNow = Date.now.bind(Date);
          var realWNow = window.Date.now.bind(window.Date);
          var shift = function () { return realNow() + 604800000; };
          Date.now = shift;
          window.Date.now = function () { return realWNow() + 604800000; };
          try { window.KidAsk.init('body'); } finally { Date.now = realNow; window.Date.now = realWNow; }
          var qNew = askCard.querySelector('strong').textContent;
          var savedTxt = askCard.querySelector('.kid-ask-saved-text');
          if (qNew !== qOld && savedTxt && savedTxt.textContent === '')
            pass.push('R8 回归：跨周后问题轮换且旧答案不错位（新问题从空白开始）');
          else fail.push('R8 回归：跨周后问题未轮换或旧答案仍回填');
        }
      } catch (e) { fail.push('R8 回归：断言抛错 ' + e.message); }

      // 8) 【R1 回归护栏 · 2026-10-19】连续打卡链路：侧栏徽章由 KidStreak 渲染；
      //    勾选任务卡 → kid-streak key 写入 + 天数 +1（Diya 历史上勾选与 streak 脱钩，此为其回归护栏）
      try {
        if (page.streakGuard && typeof window.KidStreak === 'object') {
          var skey = 'kid-streak-' + (window.KID_CHILD || 'unknown');
          window.localStorage.removeItem(skey);
          window.KidStreak.render('#profile-streak');
          var sBox = doc.getElementById('profile-streak');
          if (sBox && /streak/i.test(sBox.textContent))
            pass.push('Streak：侧栏徽章已由 KidStreak 渲染（' + sBox.textContent.trim() + '）');
          else if (sBox)
            fail.push('Streak：侧栏 #profile-streak 仍是旧文案「' + sBox.textContent.trim() + '」（未接入 KidStreak）');
          // 勾选一张任务卡 → 当天打卡写入
          var tcard = doc.querySelector('.kid-task-card');
          if (tcard) {
            tcard.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
            var sraw = window.localStorage.getItem(skey);
            var st = sraw ? JSON.parse(sraw) : null;
            if (st && st.count === 1 && st.lastDate) pass.push('Streak：勾选任务卡当天打卡已写入（count=1）');
            else fail.push('Streak：勾选任务卡未写入打卡（key=' + skey + '，raw=' + sraw + '）——勾选与打卡脱钩');
          }
          // 全勾 → 停止提示可见（KidCheer.onAllDone 绑定验证）
          var cards = [...doc.querySelectorAll('.kid-task-card')];
          var stopHint = doc.getElementById('today-stop');
          if (cards.length && stopHint) {
            cards.forEach(function (c) { if (!c.classList.contains('checked')) c.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true })); });
            if (!stopHint.hidden) pass.push('Cheer：任务全勾后「今天到此为止」停止提示已显示');
            else fail.push('Cheer：任务全勾后 #today-stop 仍隐藏（KidCheer.onAllDone 未接入）');
          }
          window.localStorage.removeItem(skey);
        }
      } catch (e) { fail.push('Streak/Cheer 回归测试抛错：' + e.message); }

      // R2 server 同步断言：data-sync="server" 的卡勾选 → KidTasksBridge → saveTasks
      // 落盘 tasks_<child>（twp- 前缀键）。saveTasks 在点击的微任务内完成，这里用下一个
      // 宏任务读取后再 resolve，保证断言进入汇总（此前把 setTimeout 嵌在测试体内、
      // 从外层定时器起算必然晚于 resolve，结果被静默吞掉——已修复）。
      setTimeout(function () {
        try {
          var child0 = window.KID_CHILD || 'unknown';
          var raw = window.localStorage.getItem('tasks_' + child0);
          if (raw && raw.indexOf('"twp-') !== -1)
            pass.push('Tasks：勾选已写入服务端任务存储（twp- 前缀键，单源化生效）');
          else
            fail.push('Tasks：勾选未写入 tasks_' + child0 + '（KidTasksBridge 未生效或 saveTasks 未落盘）');
          var taskEl = doc.getElementById(child0 + '-tasks');
          var taskHtml = taskEl ? taskEl.innerHTML : '';
          if (taskHtml.indexOf('twp-') === -1)
            pass.push('Tasks：twp- 键已被 Task List 过滤（不双显示）');
          else
            fail.push('Tasks：twp- 键泄漏进 Task List（过滤失效）');
          // R3：Diya 页「今天三件事」渲染护栏
          if (child0 === 'diya') {
            var t3 = doc.getElementById('diya-today-3');
            var t3n = t3 ? t3.querySelectorAll('.kid-task-card').length : 0;
            if (t3n >= 1) pass.push('R3：今天三件事已渲染（' + t3n + ' 张卡，含 server 同步标记=' + (t3.querySelector('[data-sync="server"]') ? '是' : '否') + '）');
            else fail.push('R3：#diya-today-3 未渲染 Today 卡（数据加载或钩子失效）');
            var tp = doc.getElementById('today-progress');
            if (tp && tp.classList.contains('kid-progress')) pass.push('R3：Today 进度条已渲染（scope=今天三件）');
            else fail.push('R3：#today-progress 未渲染 KidProgress');
          }
        } catch (e) { fail.push('Tasks：同步断言抛错 ' + e.message); }

        // R7：Test me 遮挡自测链路——需先 loadErrorBook 灌入 mock 错题（Error Book tab
        // 在 smoke 里未被打开过，池子为空），加载完成后再启动自测并断言
        if (child0 === 'diya' && typeof window.loadErrorBook === 'function' &&
            typeof window.startQuizMode === 'function') {
          window.loadErrorBook().then(function () {
            try {
              window.startQuizMode();
              var tm = doc.getElementById('test-mode-panel');
              if (tm && !tm.hidden && tm.innerHTML.indexOf('Test me') !== -1)
                pass.push('R7：Test me 自测面板已启动（题面渲染，mock 错题入池）');
              else { fail.push('R7：Test me 未启动（错题数据未加载或空池）'); return; }
              // 只检查题面框：答案在 hidden 的 #quiz-answer-reveal 里，innerHTML 全文匹配会误判
              var qBox = tm.querySelector('div[style*="pre-wrap"]');
              var leak = !!(qBox && qBox.textContent.indexOf('S1') !== -1);
              if (leak) fail.push('R7：题面直接泄漏了答案文本（遮挡失效）');
              else pass.push('R7：题面未泄漏答案文本（遮挡生效）');
              window.quizWrong();
              var crow = doc.getElementById('quiz-cause-row');
              var brow = doc.getElementById('quiz-btn-row');
              if (crow && !crow.hidden && brow && brow.style.display === 'none')
                pass.push('R7：「还是不会」后错因三选一出现且评价按钮收起（必选门槛生效）');
              else fail.push('R7：quizWrong 后错因行/按钮行状态不对');
              window.pickQuizCause('concept');
              window.endQuizMode();
              var tm2 = doc.getElementById('test-mode-panel');
              if (tm2 && tm2.hidden) pass.push('R7：退出自测后列表视图还原');
              else fail.push('R7：endQuizMode 未还原列表视图');
            } catch (e) { fail.push('R7：断言抛错 ' + e.message); }

            // ── R8：目标台内嵌 + 物理奥赛页内化 + Subject Analysis 数据形状兼容 ──
            try {
              // ① 侧栏 v2（导航精简 2026-11-15）：7 项固定顺序 + More 区
              const navLis = [...doc.querySelectorAll('.sidebar-nav li')].map(li => li.textContent.trim());
              const expectNav = ['Home', 'My Week', 'Error Book', 'My Grades', 'Goals & Routes', 'Ask AI', 'My Library'];
              const navOk = navLis.length === expectNav.length && expectNav.every((t, i) => navLis[i].indexOf(t) !== -1);
              if (navOk) pass.push('R8：侧栏 v2 精简为 7 项且顺序正确（Home→My Library）');
              else fail.push('R8：侧栏 v2 顺序不对 → ' + navLis.join(' / '));
              const moreTxt = (doc.querySelector('.sidebar-bottom') || {}).textContent || '';
              if (['Upload Grades', 'Settings', 'Log Out'].every(t => moreTxt.indexOf(t) !== -1))
                pass.push('R8：More 区含 Upload Grades / Settings / Log Out');
              else fail.push('R8：More 区缺项 → ' + moreTxt.replace(/\s+/g, ' ').slice(0, 80));

              // ② Physics Olympiad v2：撤出侧栏，Dashboard 卡片入口 + 页内面板保留
              const bphoInNav = doc.querySelector('.sidebar-nav a[data-tab="bpho"]');
              const bphoCard = [...doc.querySelectorAll('#tab-dashboard button')].find(b => /switchTab\('bpho'\)/.test(b.getAttribute('onclick') || ''));
              const bphoPanel = doc.getElementById('tab-bpho');
              if (!bphoInNav && bphoCard && bphoPanel) pass.push('R8：Physics Olympiad 已撤出侧栏，Dashboard 卡片入口+页内面板在位');
              else fail.push('R8：Physics Olympiad 入口不对 nav=' + !!bphoInNav + ' card=' + !!bphoCard + ' panel=' + !!bphoPanel);

              // ③ 两个嵌入面板存在且 iframe 指向正确地址
              const gf = doc.getElementById('goalsFrame');
              const bf = doc.getElementById('bphoFrame');
              if (gf && /\/goals\.html$/.test(gf.getAttribute('src') || '')) pass.push('R8：目标台 iframe 指向 /goals.html');
              else fail.push('R8：目标台 iframe 缺失或 src 错误：' + (gf && gf.getAttribute('src')));
              if (bf && /\/bpho_resources\.html$/.test(bf.getAttribute('src') || '')) pass.push('R8：物理奥赛 iframe 指向 /bpho_resources.html');
              else fail.push('R8：物理奥赛 iframe 缺失或 src 错误：' + (bf && bf.getAttribute('src')));

              // ④ 切换 tab 能激活对应面板（与其它模块一致）
              window.switchTab('bpho');
              const bp = doc.getElementById('tab-bpho');
              const gp = doc.getElementById('tab-goals');
              if (bp && bp.classList.contains('active') && !(gp && gp.classList.contains('active')))
                pass.push('R8：switchTab("bpho") 正确激活页内面板');
              else fail.push('R8：switchTab("bpho") 未激活 tab-bpho');
              window.switchTab('goals');
              if (gp && gp.classList.contains('active')) pass.push('R8：switchTab("goals") 正确激活目标台面板');
              else fail.push('R8：switchTab("goals") 未激活 tab-goals');
              if (typeof window.reloadEmbed === 'function') pass.push('R8：reloadEmbed 已提供（嵌入页可手动刷新）');
              else fail.push('R8：缺少 reloadEmbed');

              // ④b v2 分组子标签：My Week（Plan/Review）切换与旧名兼容映射
              window.switchTab('myweek');
              const wp = doc.getElementById('tab-planner');
              const wr = doc.getElementById('tab-weekly-review');
              const myWeekNav = doc.querySelector('.sidebar-nav a[data-tab="myweek"]');
              if (wp && wp.classList.contains('active') && myWeekNav && myWeekNav.classList.contains('active'))
                pass.push('R8：switchTab("myweek") 默认打开 Plan 子页并高亮导航');
              else fail.push('R8：myweek 分组默认子页不对');
              window.switchSub('myweek', 'review');
              if (wr && wr.classList.contains('active') && !(wp && wp.classList.contains('active')))
                pass.push('R8：switchSub("myweek","review") 切到 Review 子页（Plan 收起）');
              else fail.push('R8：review 子页切换失败');
              window.switchTab('planner');
              if (wp && wp.classList.contains('active'))
                pass.push('R8：旧名 switchTab("planner") 经兼容映射回到 Plan 子页');
              else fail.push('R8：旧 tab 名兼容映射失败');

              // ⑤ Subject Analysis：真实数据里 tags 是**数组**，旧代码 .split() 会抛错 → "Load failed"
              //    这里用数组 tags + 字符串 tags 两种形状都必须能渲染
              const shapes = [
                { label: '数组 tags', errors: [{ subject: 'Chemistry', type: 'concept', tags: ['chem', 'aqa'], cause: 'concept' }] },
                { label: '字符串 tags', errors: [{ subject: 'Physics', type: 'calc', tags: 'phy, unit', cause: 'careless' }] },
                { label: '缺失字段', errors: [{ subject: 'Maths' }, {}, null] },
              ];
              const wait = ms => new Promise(r => setTimeout(r, ms));
              shapes.reduce((chain, sh) => chain.then(() => {
                window.fetch = () => Promise.resolve({
                  ok: true, status: 200,
                  json: () => Promise.resolve({ child: 'diya', total: sh.errors.length, errors: sh.errors }),
                });
                window.loadSubjectAnalysis();
                return wait(60).then(() => {
                  const txt = doc.getElementById('sa-grid').textContent || '';
                  if (!/加载失败|Load failed/.test(txt)) pass.push('R8：Subject Analysis 兼容' + sh.label + '（正常渲染）');
                  else fail.push('R8：Subject Analysis 在' + sh.label + '下报错：' + txt.replace(/\s+/g, ' ').slice(0, 90));
                });
              }), Promise.resolve())
              .then(() => {
                // ⑥ 真实失败时必须显示原因与重试入口，而不是只写一句 Load failed
                window.fetch = () => Promise.resolve({ ok: false, status: 500, json: () => Promise.reject(new Error('boom')) });
                window.loadSubjectAnalysis();
                return wait(60);
              })
              .then(() => {
                const failTxt = doc.getElementById('sa-grid').textContent || '';
                if (/failed to load/i.test(failTxt) && /Reason:/i.test(failTxt) && doc.querySelector('#sa-grid button'))
                  pass.push('R8：Subject Analysis 失败时给出原因 + 重试按钮（可自助排查）');
                else fail.push('R8：Subject Analysis 失败态信息不足：' + failTxt.replace(/\s+/g, ' ').slice(0, 90));
              })
              .then(() => {
                // ── R13：Diya 专家团改版 — 报告真源 / 动态 Risks / 历史保留 / 真实错因 ──
                try {
                  const raw13 = fs.readFileSync(path.resolve(__dirname, '..', 'app.html'), 'utf-8');
                  if (/function getDiyaReportData/.test(raw13) && /api\/reports\/diya/.test(raw13)) pass.push('R13：Diya 报告单一真源已定义');
                  else fail.push('R13：Diya 报告单一真源缺失');
                  if (!/Oct26 · 7|Maths 75% — Near-perfect/.test(raw13)) pass.push('R13：首页 Oct 硬编码成绩/优势文案已清理');
                  else fail.push('R13：首页仍有 Oct 硬编码成绩或优势文案');
                  if (/id="diya-risk-heatmap"/.test(raw13) && /function renderDiyaHomeSummary/.test(raw13)) pass.push('R13：Risks/Strengths/Upgrade 由报告动态生成');
                  else fail.push('R13：Risks/Strengths/Upgrade 动态容器或渲染函数缺失');
                  if (/October 2026 snapshot — kept for progress comparison/.test(raw13)) pass.push('R13：October 历史快照折叠保留（可查进展）');
                  else fail.push('R13：October 历史快照未保留');
                  if (/id="diya-report-view-summary"/.test(raw13) && /id="diya-report-view-subjects"/.test(raw13) && /Refresh report/.test(raw13)) pass.push('R13：Diya 报告双视角 + Refresh 就位');
                  else fail.push('R13：Diya 报告双视角 / Refresh 缺失');
                  ['getDiyaReportData', 'renderDiyaHomeSummary', 'setDiyaReportView', 'addDiyaReportFocusTasks', 'addErrorCauseDrill'].forEach(fn => {
                    if (typeof window[fn] === 'function') pass.push('R13：' + fn + ' 已定义');
                    else fail.push('R13：' + fn + ' 未定义');
                  });
                  const rep13 = JSON.parse(fs.readFileSync(path.resolve(__dirname, '..', 'data', 'reports_diya.json'), 'utf-8'));
                  if (rep13.updatedAt && rep13.updated === '2026-12-14') pass.push('R13：报告 updatedAt 就位且为 12 月');
                  else fail.push('R13：报告 updatedAt 缺失或不是 12 月');
                  const err13 = JSON.parse(fs.readFileSync(path.resolve(__dirname, '..', 'data', 'errors_diya.json'), 'utf-8'));
                  const causes13 = err13.reduce((m, e) => { if (e.cause) m[e.cause] = (m[e.cause] || 0) + 1; return m; }, {});
                  if ((causes13.concept || 0) > 60 && (causes13.careless || 0) > 10 && err13.length === 113)
                    pass.push('R13：真实错因已补（concept ' + causes13.concept + ' / careless ' + causes13.careless + ' / time ' + (causes13.time || 0) + '，113 条全保留）');
                  else fail.push('R13：错因分布异常 → ' + JSON.stringify(causes13) + ' n=' + err13.length);
                  const seed13 = JSON.parse(fs.readFileSync(path.resolve(__dirname, '..', 'data-seed', 'goals_seed.json'), 'utf-8'));
                  if (seed13.goals.length >= 12 && seed13.goals.some(g => g['目标ID'] === 'diya-dec-art-submit')) pass.push('R13：目标种子保留历史 + 新增 12 月 focus 目标');
                  else fail.push('R13：目标种子未含 12 月 focus 目标');
                } catch (e) { fail.push('R13：断言抛错 ' + e.message); }
                resolve({ pass, fail });
              });
              return;
            } catch (e) { fail.push('R8：断言抛错 ' + e.message); }
            resolve({ pass, fail });
          });
          return;   // resolve 移入上方 then（loadErrorBook 微任务内完成，早于任何宏任务汇总）
        }
                    // ── R10：Jemma 页浅色主题 + 全面英文化 ──────────────────────
            try {
              const raw = fs.readFileSync(page.file, 'utf-8');
              // ① 主题变量必须与 Diya 首页完全一致（浅色系）
              const rootVars = (raw.match(/:root\{[^}]*\}/) || [''])[0];
              const appRaw = fs.readFileSync(path.resolve(__dirname, '..', 'app.html'), 'utf-8');
              const appVars = (appRaw.match(/:root\{[^}]*\}/) || [''])[0];
              if (rootVars && appVars && rootVars === appVars)
                pass.push('R10：Jemma 主题变量与 Diya 首页完全一致（浅色系）');
              else fail.push('R10：Jemma 主题变量与 Diya 首页不一致\n    jemma: ' + rootVars.slice(0, 120) + '\n    app:   ' + appVars.slice(0, 120));
              // ② 背景必须是浅色
              const bg = (rootVars.match(/--bg:(#[0-9a-fA-F]+)/) || [])[1];
              if (bg && ['#f8f9fa', '#ffffff', '#f0f2f5'].includes(bg.toLowerCase()))
                pass.push('R10：Jemma 背景为浅色（--bg:' + bg + '）');
              else fail.push('R10：Jemma 背景不是浅色：--bg:' + bg);
              // ③ 文字必须是深色
              const tx = (rootVars.match(/--text:(#[0-9a-fA-F]+)/) || [])[1];
              if (tx && ['#1a1d28', '#000000'].includes(tx.toLowerCase()))
                pass.push('R10：Jemma 正文为深色（--text:' + tx + '）');
              else fail.push('R10：Jemma 正文色不是深色：--text:' + tx);
              // ④ 不得残留深色系硬编码
              const darkHard = raw.match(/background:#(?:0f1117|1a1d28|1e2232|232736|2a2f42)/gi);
              if (!darkHard) pass.push('R10：无深色系硬编码背景残留');
              else fail.push('R10：仍有深色硬编码：' + darkHard.slice(0, 3).join(', '));
              // ⑤ 半透明白（深色底专用）应已改为半透明黑
              if (!/rgba\(255,\s*255,\s*255,\s*0\.(06|08|1)\)/.test(raw.replace(/\.msg\.user \.bubble[^}]*}/g, '')))
                pass.push('R10：深色底的半透明白已清理（仅保留在深色气泡内）');
              else fail.push('R10：仍有深色底专用的半透明白');
              // ⑥ 可见区与 script 字符串都不得有中文
              const visOnly = raw.replace(/<script[\s\S]*?<\/script>/g, '').replace(/<style[\s\S]*?<\/style>/g, '');
              const visZh = (visOnly.match(/[^\n]*[\u4e00-\u9fff][^\n]*/g) || [])
                .filter(l => !/^\s*<!--/.test(l.trim()));
              if (visZh.length === 0) pass.push('R10：Jemma 可见区零中文残留');
              else fail.push('R10：可见区仍有中文 ' + visZh.length + ' 处：' + (visZh[0] || '').trim().slice(0, 80));
              const scripts = (raw.match(/<script[^>]*>[\s\S]*?<\/script>/g) || []).join('\n');
              const strZh = new Set();
              (scripts.match(/'[^'\n]*[\u4e00-\u9fff][^'\n]*'/g) || []).forEach(x => strZh.add(x));
              (scripts.match(/"[^"\n]*[\u4e00-\u9fff][^"\n]*"/g) || []).forEach(x => strZh.add(x));
              if (strZh.size === 0) pass.push('R10：Jemma script 内字符串零中文残留');
              else fail.push('R10：script 内仍有中文串 ' + strZh.size + ' 处：' + Array.from(strZh)[0].slice(0, 70));
            } catch (e) { fail.push('R10：断言抛错 ' + e.message); }

            // ── R9：Jemma 页的 Goal Desk 入口（复用同一份 goals.html，仅 URL 带 child 参数）──
            try {
              const navJ = [...doc.querySelectorAll('.sidebar-nav li')].map(li => li.textContent.trim());
              const todayIdx = navJ.findIndex(t => /Today/.test(t));
              const goalIdx = navJ.findIndex(t => /Goal Desk/.test(t));
              if (todayIdx >= 0 && goalIdx === todayIdx + 1)
                pass.push('R9：Jemma 侧栏 Goal Desk 紧跟 Today（导航第 ' + (goalIdx + 1) + ' 项）');
              else fail.push('R9：Jemma 侧栏顺序不对 today=' + todayIdx + ' goals=' + goalIdx);

              const jf = doc.getElementById('goalsFrame');
              if (jf && /\/goals\.html\?child=jemma$/.test(jf.getAttribute('src') || ''))
                pass.push('R9：Jemma 的 Goal Desk iframe 带 ?child=jemma（数据隔离）');
              else fail.push('R9：Jemma iframe src 错误：' + (jf && jf.getAttribute('src')));
              if (doc.getElementById('tab-goals')) pass.push('R9：Jemma 存在 tab-goals 面板');
              else fail.push('R9：Jemma 缺少 tab-goals 面板');
              if (typeof window.reloadEmbed === 'function') pass.push('R9：Jemma 提供 reloadEmbed');
              else fail.push('R9：Jemma 缺少 reloadEmbed');
              window.switchTab('goals');
              const jp = doc.getElementById('tab-goals');
              if (jp && jp.classList.contains('active')) pass.push('R9：Jemma switchTab("goals") 正常激活');
              else fail.push('R9：Jemma switchTab("goals") 未激活');
            } catch (e) { fail.push('R9：断言抛错 ' + e.message); }

            // ── R12：专家团改版 — 报告单一真源 / 双视角 / 导航收敛 / 旧倒计时清理 ──
            try {
              const raw12 = fs.readFileSync(page.file, 'utf-8');
              if (!/October report — full version/.test(raw12)) pass.push('R12：已移除 October 报告静态块');
              else fail.push('R12：仍存在 October 报告静态块');
              if (!/Bebras sprint|20 days out/.test(raw12)) pass.push('R12：首页旧 Bebras 倒计时已清理');
              else fail.push('R12：仍存在旧 Bebras 倒计时');
              if (!/July exam %/.test(raw12)) pass.push('R12：雷达注释不再写 July exam %');
              else fail.push('R12：雷达注释仍是 July exam %');
              const mainNav = [...doc.querySelectorAll('.sidebar-nav > li')].map(li => li.textContent.trim());
              const primary = mainNav.filter(t => !/More/.test(t));
              if (primary.length === 6) pass.push('R12：Jemma 主导航收敛为 6 项（Error Book / Predict 收进 More）');
              else fail.push('R12：主导航项数 = ' + primary.length);
              if (doc.getElementById('j-nav-more') && typeof window.toggleJMoreNav === 'function') pass.push('R12：More 折叠入口可用');
              else fail.push('R12：More 折叠入口缺失');
              const hasSummaryBtn = !!doc.getElementById('report-view-summary');
              const hasSubjectsBtn = !!doc.getElementById('report-view-subjects');
              const hasRefresh = /Refresh report/.test(raw12);
              if (hasSummaryBtn && hasSubjectsBtn && hasRefresh) pass.push('R12：报告双视角 + Refresh 按钮就位');
              else fail.push('R12：报告双视角 / Refresh 缺失 → summary=' + hasSummaryBtn + ' subjects=' + hasSubjectsBtn + ' refresh=' + hasRefresh);
              ['getReportData', 'setReportView', 'addReportFocusTasks', 'toggleJMoreNav'].forEach(fn => {
                if (typeof window[fn] === 'function') pass.push('R12：' + fn + ' 已定义');
                else fail.push('R12：' + fn + ' 未定义');
              });
              const seeds = JSON.parse(fs.readFileSync(path.resolve(__dirname, '..', 'data-seed', 'twp_jemma_holiday.json'), 'utf-8'));
              const focusItems = (seeds.days || []).flatMap(d => (d.items || [])).filter(i => /-r\d+$/.test(i.id));
              if (focusItems.length >= 5) pass.push('R12：假期种子已注入 ' + focusItems.length + ' 条 December focus 微任务');
              else fail.push('R12：focus 微任务不足 → ' + focusItems.length);
            } catch (e) { fail.push('R12：断言抛错 ' + e.message); }

            resolve({ pass, fail });
      }, 150);
    }, 700);
  });
}

// ── P1-1：练习工具进度持久化回归（刷新不丢）────────────────────────
// flashcards / quiz 均为自包含静态页（无外链脚本），直接建两个 JSDOM 窗口：
// 窗口① 产生进度并落 localStorage；窗口② 预置同一份存档，验证恢复。
async function runPracticePersistence() {
  const pass = [], fail = [];
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const mkDom = (file, seed) => new JSDOM(fs.readFileSync(path.resolve(__dirname, '..', file), 'utf-8'), {
    runScripts: 'dangerously',
    url: 'http://localhost:5000/' + file,
    pretendToBeVisual: true,
    beforeParse(window) {
      if (seed) {
        Object.keys(seed).forEach((k) => {
          try { window.localStorage.setItem(k, seed[k]); } catch (e) { /* ignore */ }
        });
      }
    },
  });

  // ① flashcards：连翻 2 张 → 存档 → 新窗口恢复到第 3 张
  try {
    const d1 = mkDom('cold-war-flashcards.html');
    await wait(150);
    const w1 = d1.window;
    w1.nextCard(); w1.nextCard();
    const nav1 = w1.document.getElementById('nav-info').textContent.trim();
    const saved = w1.localStorage.getItem('cw-fc-progress-v1');
    if (!saved) fail.push('P1-1：flashcards 进度未写入 localStorage');
    else {
      const d = JSON.parse(saved);
      if (d.i === 2 && Array.isArray(d.s)) pass.push('P1-1：flashcards 进度已存档（index=2，seen=' + d.s.length + '）');
      else fail.push('P1-1：flashcards 存档内容异常 ' + saved.slice(0, 80));
      const d2 = mkDom('cold-war-flashcards.html', { 'cw-fc-progress-v1': saved });
      await wait(150);
      const nav2 = d2.window.document.getElementById('nav-info').textContent.trim();
      if (nav2 === nav1) pass.push('P1-1：flashcards 刷新后恢复到原位（' + nav2 + '）');
      else fail.push('P1-1：flashcards 恢复位置不符（期望 ' + nav1 + '，实际 ' + nav2 + '）');
    }
  } catch (e) { fail.push('P1-1：flashcards 断言抛错 ' + e.message); }

  // ② quiz：切到第 2 个 topic → 存档 → 新窗口渲染同一题面
  try {
    const d1 = mkDom('cold-war-quiz.html');
    await wait(150);
    const w1 = d1.window;
    const tabs = w1.document.querySelectorAll('.topic-tab');
    if (tabs.length >= 2) tabs[1].dispatchEvent(new w1.MouseEvent('click', { bubbles: true }));
    await wait(80);
    const saved = w1.localStorage.getItem('cw-quiz-progress-v1');
    const qnum1 = w1.document.querySelector('.question-num');
    const qtext1 = qnum1 ? qnum1.textContent.trim() : '';
    if (!saved) fail.push('P1-1：quiz 进度未写入 localStorage');
    else {
      const d = JSON.parse(saved);
      if (d.currentTopic === 1) pass.push('P1-1：quiz 进度已存档（topic=1）');
      else fail.push('P1-1：quiz 存档内容异常 ' + saved.slice(0, 80));
      const d2 = mkDom('cold-war-quiz.html', { 'cw-quiz-progress-v1': saved });
      await wait(150);
      const qnum2 = d2.window.document.querySelector('.question-num');
      const qtext2 = qnum2 ? qnum2.textContent.trim() : '';
      if (qtext2 && qtext2 === qtext1) pass.push('P1-1：quiz 刷新后恢复同一题（' + qtext2.slice(0, 40) + '）');
      else fail.push('P1-1：quiz 恢复题面不符（期望「' + qtext1.slice(0, 40) + '」，实际「' + qtext2.slice(0, 40) + '」）');
    }
  } catch (e) { fail.push('P1-1：quiz 断言抛错 ' + e.message); }

  return { pass, fail };
}

// ── M1：手机适配回归（2026-10-22 off-canvas 侧栏 + P1 窄屏降级）─────────
// 源码级断言：jsdom 无布局引擎，媒体查询本身不可执行，
// 但「基础设施是否在位」必须防回归——侧栏曾长期无任何窄屏适配（390px 下内容仅 ~98px）。
function runMobileAdaptation() {
  const pass = [], fail = [];
  const pages = ['app.html', 'jemma.html'];
  for (const f of pages) {
    const src = fs.readFileSync(path.resolve(__dirname, '..', f), 'utf8');
    const label = f === 'app.html' ? 'Diya' : 'Jemma';
    if (src.includes('class="hamburger"')) pass.push(`M1：${label} 页有汉堡按钮`);
    else fail.push(`M1：${label} 页缺汉堡按钮`);
    if (src.includes('id="sidebar-backdrop"')) pass.push(`M1：${label} 页有侧栏遮罩`);
    else fail.push(`M1：${label} 页缺侧栏遮罩`);
    if (src.includes('function toggleSidebar')) pass.push(`M1：${label} 页定义 toggleSidebar`);
    else fail.push(`M1：${label} 页未定义 toggleSidebar`);
    if (src.includes('.sidebar{transform:translateX(-100%)')) pass.push(`M1：${label} 窄屏侧栏 off-canvas 规则在位`);
    else fail.push(`M1：${label} 缺 off-canvas 规则（手机侧栏将常驻占屏）`);
    if (src.includes('.main{margin-left:0')) pass.push(`M1：${label} 窄屏主区零左边距`);
    else fail.push(`M1：${label} 窄屏主区仍带 220px 左边距`);
    if (src.includes('#routes-list{overflow-x:auto')) pass.push(`M1：${label} 路线对比表有横向滚动包裹`);
    else fail.push(`M1：${label} 路线对比表缺横向滚动包裹`);
  }
  const login = fs.readFileSync(path.resolve(__dirname, '..', 'login.html'), 'utf8');
  if (/input\{[^}]*font-size:16px/.test(login)) pass.push('M1：登录页输入框 16px（防 iOS focus 自动缩放）');
  else fail.push('M1：登录页输入框仍 <16px（iOS 会自动放大页面）');
  return { pass, fail };
}

// ── H1：HRD 工作台模块点击回归（2026-11-28）─────────────────────────────
// 背景：viewModule 里 tExp[r.tid] 无空安全，notes/prompts 等非 tasks 模块渲染时
// tExp 为 null -> TypeError -> 页面卡在总览（笔记/提示词打不开）。此类「点击切页崩溃」
// 只有运行时冒烟能抓到，源码级扫描无效。本段真实点击侧边栏各模块按钮并断言：
//   ① 无未捕获 JS 错误  ② #content 内容随模块切换变化（真的渲染出了新页面）
function runHrdWorkbench() {
  const pass = [], fail = [];
  const file = path.resolve(__dirname, '..', 'internal', 'hrd-workbench', 'index.html');
  if (!fs.existsSync(file)) {
    return { pass, fail: ['H1：找不到 internal/hrd-workbench/index.html（真源文件缺失）'] };
  }
  const vc = new VirtualConsole();
  const errors = [];
  vc.on('jsdomError', (e) => errors.push('[jsdomError] ' + (e.detail?.stack || e.message)));
  vc.on('error', (...a) => errors.push('[console.error] ' + a.join(' ')));
  const dom = new JSDOM(fs.readFileSync(file, 'utf8'), {
    runScripts: 'dangerously',
    url: 'https://xgrow.me/hrd/',
    pretendToBeVisual: true,
    virtualConsole: vc,
  });
  const { window } = dom;
  // fetch 打桩：在线版启动会拉 /api/hrd/state 与 RAG 统计，jsdom 环境不可达；
  // 时间盒异步回调在 window.close() 后可能访问已销毁的 #tbStats，测试内挂起即可
  window.fetch = (u) => String(u).includes('/api/hrd/timebox')
    ? new Promise(() => {})
    : Promise.resolve({ ok: false, status: 503, json: () => Promise.resolve({}) });

  return new Promise((resolve) => {
    setTimeout(() => {
      const doc = window.document;
      const content = doc.querySelector('#content');
      if (!content) { fail.push('H1：#content 容器不存在'); window.close(); resolve({ pass, fail }); return; }
      const overviewLen = content.innerHTML.length;
      if (overviewLen > 500) pass.push('H1：总览页正常渲染（' + overviewLen + ' 字符）');
      else fail.push('H1：总览页疑似空白（' + overviewLen + ' 字符）');

      // 依次点击全部侧边栏模块：断言无 JS 错误 + 内容确实切换
      const btns = [...doc.querySelectorAll('#sbNav .sb-item')];
      if (btns.length >= 5) pass.push('H1：侧边栏模块按钮齐全（' + btns.length + ' 个）');
      else fail.push('H1：侧边栏模块按钮过少（' + btns.length + ' 个，导航渲染可能已崩）');

      const visited = [];
      for (const btn of btns) {
        const key = btn.getAttribute('data-page') || '(none)';
        // 总览是初始页：点击它内容本就不变，跳过「内容必须切换」断言（只查 JS 错误）
        const isInitial = btn.classList.contains('active');
        errors.length = 0;
        const before = content.innerHTML;
        btn.click();
        const after = content.innerHTML;
        const label = (btn.textContent || '').trim().slice(0, 12);
        visited.push(key);
        if (errors.length) fail.push('H1：点击「' + label + '」抛 JS 错误 ' + errors[0].slice(0, 160));
        else if (!isInitial && after === before) fail.push('H1：点击「' + label + '」内容未切换（渲染中断？）');
        else pass.push('H1：模块「' + label + '」点击渲染正常');
      }

      // 关键回归点：曾崩溃的 notes / prompts 必须在 visited 里且当前渲染含模块标题
      for (const must of ['notes', 'prompts']) {
        if (visited.includes(must)) pass.push('H1：回归模块 ' + must + ' 已覆盖');
        else fail.push('H1：回归模块 ' + must + ' 未被遍历（侧边栏缺该按钮）');
      }

      window.close();
      resolve({ pass, fail });
    }, 1200);
  });
}

// ── H2：Agent 任务卡展示与回复 ─────────────────────────────
async function runAgentCards() {
  const pass = [], fail = [], errors = [], calls = [];
  const ok = (n, c) => (c ? pass : fail).push('H2：' + n);
  const vc = new VirtualConsole();
  vc.on('jsdomError', (e) => errors.push(e.detail?.stack || e.message));
  const tasks = [{ _id: 't1', 标题: '测试事项', 截止: '2020-01-01' }, { _id: 't2', 标题: '敏感事项' }];
  const evil = '<img src=x onerror="window.__xss=1">';
  const cards = {
    t1: { version: 1, feedback: [], card: { status: 'analyzed', due_state: { kind: 'overdue', text: '已逾期 9 天' }, analysis: {
      level: 'L2', goal: evil, next_step: '确认范围', decisions_needed: [{ question: '选哪个', options: [{ name: 'A', pros: evil }] }],
      facts: [{ text: '事实甲', source: '来源乙', quote: '原文丙', needs_check: true }], subtasks: ['仅字符串'],
      artifacts: [{ title: '草稿丁', type: '草稿', content: '# 标题\n' + evil }], assumptions: [{ text: '对象假设' }], gaps: null } } },
    t2: { version: 1, feedback: [], card: { status: 'redline', note: '敏感事项：只提醒期限，内容不送模型' } },
  };
  let postOk = false, runObj = { batch: 'b1', status: 'done', total: 2, counts: { analyzed: 1, error: 1 }, errors: [{ title: '异常项', error: '超时' }] };
  const dom = new JSDOM(fs.readFileSync(path.resolve(__dirname, '..', 'internal', 'hrd-workbench', 'index.html'), 'utf8'), {
    runScripts: 'dangerously', url: 'https://xgrow.me/hrd/', pretendToBeVisual: true, virtualConsole: vc,
    beforeParse(w) {
      w.localStorage.setItem('wb_hrd_remote_token', 'test');
      w.fetch = (u, o) => {
        o = o || {}; calls.push([o.method || 'GET', String(u), o.body]);
        const r = (b, good = true) => Promise.resolve({ ok: good, status: good ? 200 : 500, json: () => Promise.resolve(b) });
        if (/\/agent\/cards\/t1\/feedback$/.test(u)) return r({}, postOk);
        if (/\/agent\/cards$/.test(u)) return r({ stamp: 's' + calls.length, cards, run: runObj });
        if (/\/api\/hrd\/state$/.test(u) && !o.method) return r({ data: { tasks } });
        return r({}, false);
      };
    },
  });
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  await wait(1200);
  const doc = dom.window.document, $ = (q) => doc.querySelector(q);
  const box = $('#agentCards');
  ok('任务卡与批次异常已展示', !!box && /测试事项/.test(box.textContent) && /异常项/.test(box.textContent));
  ok('敏感事项只提示期限', !!box && /内容不送模型/.test(box.textContent));
  const open = $('[data-agent-open="t1"]');
  if (open) {
    open.click();
    const m = $('#modalBox');
    ok('详情含来源、待核实标记和字符串/对象容错', ['来源乙', '需核实是否现行', '仅字符串', '对象假设', '草稿丁'].every((x) => m.textContent.includes(x)));
    ok('模型内容不会作为 HTML 执行', !m.querySelector('img') && !dom.window.__xss);
    const puts = () => calls.filter((c) => c[0] === 'PUT').length, before = puts();
    $('#agText').value = '1 选 A'; $('#agSend').click(); await wait(50);
    ok('提交失败时保留输入', !!$('#agText') && $('#agText').value === '1 选 A' && !$('#agSend').disabled);
    postOk = true; $('#agSend').click(); await wait(50);
    const p = calls.filter((c) => c[0] === 'POST').pop();
    ok('回复写入专属接口且不改原待办', !$('#agText') && JSON.parse(p[2]).text === '1 选 A' && puts() === before);
  } else fail.push('H2：缺少查看任务卡按钮');
  runObj = { batch: 'b2', status: 'processing', total: 2, done_tids: ['t1'], counts: { analyzed: 1 } };
  const rf = doc.querySelector('[data-push-refresh]');
  if (rf) { rf.click(); await wait(200); }
  const itemTxt = Array.from(doc.querySelectorAll('.pd-follow-item')).map((x) => x.textContent);
  ok('处理中批次只把未完成任务标为本批处理中', !!rf && itemTxt.some((s) => s.includes('敏感事项') && s.includes('本批处理中')) && itemTxt.some((s) => s.includes('测试事项') && !s.includes('本批处理中')));
  ok('无 JS 错误' + (errors[0] ? ' ' + errors[0].slice(0, 160) : ''), !errors.length);
  dom.window.close();
  return { pass, fail };
}

// ── H3：待办任务树新增子任务层级（2026-12-23）───────────────────────────
// 回归点：＋/≡＋ 曾因 !isPar 在「已有子任务」的父行上被隐藏，导致一级任务
// 无法再直接新增二级子任务，只能误挂到下级生成三级任务。
async function runHrdSubtaskHierarchy() {
  const pass = [], fail = [], errors = [];
  const ok = (n, c) => (c ? pass : fail).push('H3：' + n);
  const vc = new VirtualConsole();
  vc.on('jsdomError', (e) => errors.push(e.detail?.stack || e.message));
  const L1 = 'T-mwx8937o-pqle', L2 = 'T-mwyuzy56-yxbm', L3 = 'T-mxztjllz-mtgh';
  const base = [
    { _id: 'r1', tid: L1, depth: 0, root_tid: L1, _auto: true, 标题: '代表处AT改组', 分类: '上级沟通', 负责人: '马雄峰', 优先级: 'P0', 状态: '进行中', 进度: 0 },
    { _id: 'r2', tid: L2, parent_tid: L1, root_tid: L1, depth: 1, order: 10, weight: 1, 标题: 'AT改组方案（12月业务管理小组会议）', 分类: '上级沟通', 负责人: '', 优先级: 'P0', 状态: '进行中', 进度: 0 },
    { _id: 'r3', tid: L3, parent_tid: L2, root_tid: L1, depth: 2, order: 10, weight: 1, 标题: 'AT改组宣传', 分类: '上级沟通', 负责人: '马雄峰', 优先级: 'P0', 状态: '进行中', 进度: 0 },
  ];
  const dom = new JSDOM(fs.readFileSync(path.resolve(__dirname, '..', 'internal', 'hrd-workbench', 'index.html'), 'utf8'), {
    runScripts: 'dangerously', url: 'https://xgrow.me/hrd/', pretendToBeVisual: true, virtualConsole: vc,
    beforeParse(w) {
      w.localStorage.setItem('wb_hrd_tasks', JSON.stringify(base));
      w.localStorage.setItem('wb_hrd_tree_expand', JSON.stringify({ [L1]: 1, [L2]: 1 }));
      w.fetch = () => Promise.resolve({ ok: false, status: 503, json: () => Promise.resolve({}) });
    },
  });
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  await wait(300);
  const doc = dom.window.document, $ = (q) => doc.querySelector(q);
  const tasksNav = $('#sbNav .sb-item[data-page="tasks"]');
  if (tasksNav) tasksNav.click();
  else fail.push('H3：找不到待办任务导航');

  const rows = () => JSON.parse(dom.window.localStorage.getItem('wb_hrd_tasks'));
  const byTitle = (t) => rows().find((r) => r['标题'] === t);
  const submit = (parentTid, title) => {
    const btn = $('[data-tadd="' + parentTid + '"]');
    if (!btn) return false;
    btn.click();
    const form = $('#mForm');
    if (!form) return false;
    form.querySelector('[name="标题"]').value = title;
    $('#mSubmit').click();
    return true;
  };

  ok('一级父任务行显示 ＋ 按钮', !!$('[data-tadd="' + L1 + '"]'));
  ok('二级子任务行显示 ＋ 按钮', !!$('[data-tadd="' + L2 + '"]'));
  ok('最深层级（depth=2）不显示 ＋ 按钮', !$('[data-tadd="' + L3 + '"]'));
  ok('一级父任务行显示 ≡＋ 批量按钮', !!$('[data-tbatch="' + L1 + '"]'));

  // 场景 A：在一级任务下直接新增二级子任务（追加为 1.2）
  ok('场景A：点击一级任务 ＋ 并打开表单', submit(L1, 'AT改组干部任免沟通'));
  const a = byTitle('AT改组干部任免沟通');
  ok('场景A：parent_tid 指向一级任务且 depth=1', !!a && a.parent_tid === L1 && a.depth === 1 && a.root_tid === L1);
  ok('场景A：order 追加在既有子任务之后', !!a && a.order === 20);
  ok('场景A：继承父任务分类/负责人/优先级', !!a && a['分类'] === '上级沟通' && a['负责人'] === '马雄峰' && a['优先级'] === 'P0');
  ok('场景A：一级任务保持父任务自动汇总', !!byTitle('代表处AT改组')?._auto);
  ok('场景A：既有 1.1 / 1.1.1 结构不变',
    byTitle('AT改组方案（12月业务管理小组会议）')?.parent_tid === L1 &&
    byTitle('AT改组宣传')?.parent_tid === L2 && byTitle('AT改组宣传')?.depth === 2);

  // 场景 B：在二级子任务下新增三级子任务（追加为 1.1.2）
  ok('场景B：点击二级子任务 ＋ 并打开表单', submit(L2, 'AT改组宣传稿评审'));
  const b = byTitle('AT改组宣传稿评审');
  ok('场景B：parent_tid 指向二级子任务且 depth=2', !!b && b.parent_tid === L2 && b.depth === 2 && b.root_tid === L1);
  ok('场景B：order 追加在既有下级之后', !!b && b.order === 20);
  ok('场景B：场景A 新增结果与原有任务保持不变',
    !!byTitle('AT改组干部任免沟通') && byTitle('AT改组干部任免沟通').parent_tid === L1 &&
    !!byTitle('AT改组宣传') && byTitle('AT改组宣传').parent_tid === L2);
  ok('无 JS 错误' + (errors[0] ? ' ' + errors[0].slice(0, 160) : ''), !errors.length);
  await wait(80);   // 等待 refreshAll 触发的异步 fetch 回调落定，避免关窗后访问已销毁 DOM
  dom.window.close();
  return { pass, fail };
}

// ── H4：待办「工作空间」列与本机文件夹协议（2026-12-25）────────────────────
// 回归点：操作列后新增「工作空间」列；优先字段「工作空间」，兼容备注中的 Windows 绝对路径；
// 点击生成 hrdopen://open?path=<encoded> 交给本机 open_workspace.py 打开资源管理器。
async function runHrdWorkspace() {
  const pass = [], fail = [], errors = [];
  const ok = (n, c) => (c ? pass : fail).push('H4：' + n);
  const vc = new VirtualConsole();
  vc.on('jsdomError', (e) => errors.push(e.detail?.stack || e.message));
  const ws = 'C:\\Users\\h00603061\\Desktop\\人才差异化';
  const wsExplicit = 'C:\\Users\\h00603061\\Desktop\\显式目录';
  const base = [
    { _id: 'w1', tid: 'T-w1', depth: 0, root_tid: 'T-w1', 标题: '差异化2.0推行', 状态: '进行中', 进度: 40, 备注: ws },
    { _id: 'w2', tid: 'T-w2', depth: 0, root_tid: 'T-w2', 标题: '显式工作空间', 状态: '进行中', 进度: 0, 工作空间: wsExplicit, 备注: '无路径说明' },
    { _id: 'w3', tid: 'T-w3', depth: 0, root_tid: 'T-w3', 标题: '无工作空间', 状态: '进行中', 进度: 0 },
  ];
  const html = fs.readFileSync(path.resolve(__dirname, '..', 'internal', 'hrd-workbench', 'index.html'), 'utf8');
  const dom = new JSDOM(html, {
    runScripts: 'dangerously', url: 'https://xgrow.me/hrd/', pretendToBeVisual: true, virtualConsole: vc,
    beforeParse(w) {
      w.localStorage.setItem('wb_hrd_tasks', JSON.stringify(base));
      w.fetch = () => Promise.resolve({ ok: false, status: 503, json: () => Promise.resolve({}) });
    },
  });
  await new Promise((r) => setTimeout(r, 300));
  const doc = dom.window.document, $ = (q) => doc.querySelector(q);
  const nav = $('#sbNav .sb-item[data-page="tasks"]');
  if (nav) nav.click();
  else fail.push('H4：找不到待办任务导航');

  const ths = [...doc.querySelectorAll('.tbl-wrap thead th')].map((x) => x.textContent.trim());
  ok('操作列后新增「工作空间」列', ths[ths.length - 2] === '操作' && ths[ths.length - 1] === '工作空间');
  const rowCount = doc.querySelectorAll('.tbl-wrap tbody tr').length;
  ok('工作空间按钮覆盖全部待办行', rowCount >= 3 && doc.querySelectorAll('[data-openws]').length === rowCount);
  const b1 = $('[data-openws="w1"]'), b2 = $('[data-openws="w2"]'), b3 = $('[data-openws="w3"]');
  ok('备注中的 Windows 绝对路径被识别', !!b1 && b1.getAttribute('title').includes(ws));
  ok('独立「工作空间」字段优先于备注', !!b2 && b2.getAttribute('title').includes(wsExplicit) && !b2.classList.contains('off'));
  ok('无路径任务按钮置灰但可点击', !!b3 && b3.classList.contains('off'));
  // 页面主脚本在 IIFE 内，函数不挂 window；直接提取真源中的 helper 源码做单测
  const fnSrc = [
    html.match(/function taskWorkspacePath\(r\)\{[\s\S]*?\n\}/)?.[0],
    html.match(/function taskWorkspaceUrl\(r\)\{[\s\S]*?\n\}/)?.[0],
  ].filter(Boolean).join('\n');
  const helpers = new Function(fnSrc + '\nreturn { taskWorkspacePath, taskWorkspaceUrl };')();
  const urlOf = (id) => helpers.taskWorkspaceUrl(base.find((r) => r._id === id));
  ok('协议链接正确编码中文路径', urlOf('w1') === 'hrdopen://open?path=' + encodeURIComponent(ws));
  ok('显式字段协议链接正确', urlOf('w2') === 'hrdopen://open?path=' + encodeURIComponent(wsExplicit));
  ok('无路径任务不生成协议链接', urlOf('w3') === '');
  ok('点击处理器确实唤起协议', /\[data-openws\]/.test(html) && /location\.href=url/.test(html));

  // 无路径点击应引导填写表单（而非无反应）
  if (b3) {
    b3.click();
    ok('无路径点击打开编辑表单且含「工作空间」字段', !!$('#mForm [name="工作空间"]'));
    const close = $('#mClose'); if (close) close.click();
  }
  // 有路径点击应尝试唤起 hrdopen:// 协议（jsdom 不实现自定义协议导航，捕获该信号 + toast）
  errors.length = 0;
  if (b1) {
    b1.click();
    const toastTxt = ($('#toast') || {}).textContent || '';
    ok('点击唤起本机协议并提示路径', toastTxt.includes('已唤起本机打开') && toastTxt.includes(ws));
  }
  const jsErrors = errors.filter((e) => !/Not implemented: navigation/.test(e));
  ok('无 JS 错误' + (jsErrors[0] ? ' ' + jsErrors[0].slice(0, 160) : ''), !jsErrors.length);
  await new Promise((r) => setTimeout(r, 80));
  dom.window.close();
  return { pass, fail };
}

// ── H5：待办任务列表纵向拖拽排序（2026-12-30）────────────────────────────
// 回归点：同父级列表内上下拖拽重排 order（即优先级），位置反馈清晰、跨列表禁止、
// 不改内容/状态/层级，刷新与重进页签保持保存顺序。
async function runHrdDragSort() {
  const pass = [], fail = [], errors = [];
  const ok = (n, c) => (c ? pass : fail).push('H5：' + n);
  const vc = new VirtualConsole();
  vc.on('jsdomError', (e) => errors.push(e.detail?.stack || e.message));
  const html = fs.readFileSync(path.resolve(__dirname, '..', 'internal', 'hrd-workbench', 'index.html'), 'utf8');
  const base = [
    { _id: 'd1', tid: 'T-d1', depth: 0, root_tid: 'T-d1', order: 10, 标题: '排序A', 分类: '日常工作', 状态: '进行中', 进度: 20 },
    { _id: 'd2', tid: 'T-d2', depth: 0, root_tid: 'T-d2', order: 20, 标题: '排序B', 分类: '日常工作', 状态: '进行中', 进度: 30 },
    { _id: 'd3', tid: 'T-d3', depth: 0, root_tid: 'T-d3', order: 30, 标题: '排序C', 分类: '日常工作', 状态: '进行中', 进度: 40 },
    { _id: 'd4', tid: 'T-d4', parent_tid: 'T-d1', root_tid: 'T-d1', depth: 1, order: 10, weight: 1, 标题: 'A的子任务', 分类: '日常工作', 状态: '进行中', 进度: 0 },
  ];
  const makeDom = (tasks, colsort) => new JSDOM(html, {
    runScripts: 'dangerously', url: 'https://xgrow.me/hrd/', pretendToBeVisual: true, virtualConsole: vc,
    beforeParse(w) {
      w.localStorage.setItem('wb_hrd_tasks', JSON.stringify(tasks));
      w.localStorage.setItem('wb_hrd_tree_expand', JSON.stringify({ 'T-d1': 1 }));
      if (colsort) w.localStorage.setItem('wb_hrd_colsort', JSON.stringify(colsort));
      w.fetch = () => Promise.resolve({ ok: false, status: 503, json: () => Promise.resolve({}) });
    },
  });
  const dom = makeDom(base);
  await new Promise((r) => setTimeout(r, 300));
  const doc = dom.window.document, $ = (q) => doc.querySelector(q);
  $('#sbNav .sb-item[data-page="tasks"]').click();

  const tbody = () => doc.querySelector('.tbl-wrap tbody');
  const rowEls = () => [...tbody().querySelectorAll('[data-task-row]')];
  const rowIds = () => rowEls().map((tr) => tr.getAttribute('data-task-row'));
  const mineIds = () => rowIds().filter((id) => id && id.startsWith('T-d'));
  const rowOf = (tid) => rowEls().find((tr) => tr.getAttribute('data-task-row') === tid);
  const mockRects = () => rowEls().forEach((tr, i) => {
    tr.getBoundingClientRect = () => ({ top: i * 40, height: 40, bottom: i * 40 + 40, left: 0, right: 100, width: 100 });
  });
  const yOf = (tid, after) => rowEls().indexOf(rowOf(tid)) * 40 + (after ? 35 : 5);
  const fire = (el, type, clientY) => {
    const ev = new dom.window.Event(type, { bubbles: true, cancelable: true });
    Object.defineProperty(ev, 'clientY', { value: clientY });
    Object.defineProperty(ev, 'dataTransfer', { value: { effectAllowed: '', dropEffect: '', setData() {}, getData() { return ''; } } });
    el.dispatchEvent(ev);
    return ev;
  };
  mockRects();
  ok('任务行可拖拽且初始渲染顺序正确', rowEls().every((tr) => tr.getAttribute('draggable') === 'true') && mineIds().join(',') === 'T-d1,T-d4,T-d2,T-d3');

  // 位置反馈：上半区 before / 下半区 after / 跨列表 forbid
  fire(rowOf('T-d1'), 'dragstart', 5);
  fire(rowOf('T-d3'), 'dragover', yOf('T-d3', true));
  ok('下半区显示「插入到目标之后」反馈', rowOf('T-d3').classList.contains('drop-after'));
  fire(rowOf('T-d3'), 'dragover', yOf('T-d3', false));
  ok('上半区反馈切换为「插入到目标之前」', rowOf('T-d3').classList.contains('drop-before') && !rowOf('T-d3').classList.contains('drop-after'));
  const forbidEv = fire(rowOf('T-d4'), 'dragover', yOf('T-d4', false));
  ok('跨列表目标显示禁止反馈且不接受 drop', rowOf('T-d4').classList.contains('drop-forbid') && forbidEv.dataTransfer.dropEffect === 'none' && !forbidEv.defaultPrevented);

  // 释放：把 T-d1 拖到 T-d3 之后
  fire(rowOf('T-d3'), 'dragover', yOf('T-d3', true));
  fire(rowOf('T-d3'), 'drop', yOf('T-d3', true));
  // 关闭 jsdom 后其 window.localStorage 在 Linux CI 上不可再读取，先缓存快照
  let persistedSnapshot = null;
  const saved = () => JSON.parse(persistedSnapshot || dom.window.localStorage.getItem('wb_hrd_tasks'));
  const byTid = (t) => saved().find((r) => r.tid === t);
  const rootOrders = saved().filter((r) => !r._deleted && !r.parent_tid).map((r) => r.order);
  ok('释放后同级 order 立即重排（代表优先级）', byTid('T-d2').order < byTid('T-d3').order && byTid('T-d3').order < byTid('T-d1').order && new Set(rootOrders).size === rootOrders.length);
  ok('任务内容/状态/层级完全不变', ['T-d1', 'T-d2', 'T-d3', 'T-d4'].every((t) => {
    const a = base.find((r) => r.tid === t), b = byTid(t);
    return ['标题', '状态', '分类', 'parent_tid', 'depth', 'root_tid', '_id'].every((k) => String(a[k] == null ? '' : a[k]) === String(b[k] == null ? '' : b[k]));
  }) && byTid('T-d4').order === 10);
  mockRects();
  ok('释放后页面顺序立即生效', mineIds().join(',') === 'T-d2,T-d3,T-d1,T-d4');

  // 重进页签
  $('#sbNav .sb-item[data-page="notes"]').click();
  $('#sbNav .sb-item[data-page="tasks"]').click();
  ok('重新进入待办页签仍按保存顺序展示', mineIds().join(',') === 'T-d2,T-d3,T-d1,T-d4');
  await new Promise((r) => setTimeout(r, 80));
  persistedSnapshot = dom.window.localStorage.getItem('wb_hrd_tasks');
  dom.window.close();

  // 模拟刷新：新页面读取已保存数据
  const dom2 = makeDom(saved());
  await new Promise((r) => setTimeout(r, 300));
  const doc2 = dom2.window.document, $2 = (q) => doc2.querySelector(q);
  $2('#sbNav .sb-item[data-page="tasks"]').click();
  const ids2 = () => [...doc2.querySelectorAll('.tbl-wrap tbody [data-task-row]')].map((tr) => tr.getAttribute('data-task-row')).filter((id) => id && id.startsWith('T-d'));
  ok('刷新页面后仍按保存顺序展示', ids2().join(',') === 'T-d2,T-d3,T-d1,T-d4');

  // 跨列表 drop 被拒绝（即使强行派发 drop 事件也不改数据）
  const tbody2 = doc2.querySelector('.tbl-wrap tbody');
  const rows2 = [...tbody2.querySelectorAll('[data-task-row]')];
  rows2.forEach((tr, i) => { tr.getBoundingClientRect = () => ({ top: i * 40, height: 40 }); });
  const fire2 = (el, type, clientY) => {
    const ev = new dom2.window.Event(type, { bubbles: true, cancelable: true });
    Object.defineProperty(ev, 'clientY', { value: clientY });
    Object.defineProperty(ev, 'dataTransfer', { value: { effectAllowed: '', dropEffect: '', setData() {}, getData() { return ''; } } });
    el.dispatchEvent(ev);
  };
  const r4 = rows2.find((tr) => tr.getAttribute('data-task-row') === 'T-d4');
  const r2 = rows2.find((tr) => tr.getAttribute('data-task-row') === 'T-d2');
  const beforeCross = JSON.parse(dom2.window.localStorage.getItem('wb_hrd_tasks'));
  fire2(r4, 'dragstart', 45);
  fire2(r2, 'drop', 15);
  const afterCross = JSON.parse(dom2.window.localStorage.getItem('wb_hrd_tasks'));
  ok('强行跨列表 drop 不改变顺序与层级', afterCross.every((r) => {
    const s = beforeCross.find((x) => x._id === r._id);
    return s && r.order === s.order && r.parent_tid === s.parent_tid;
  }));
  await new Promise((r) => setTimeout(r, 80));
  dom2.window.close();

  // 列排序激活时拖拽：退出列排序使新顺序立即可见
  const dom3 = makeDom(base, { tasks: { k: '标题', desc: false } });
  await new Promise((r) => setTimeout(r, 300));
  const doc3 = dom3.window.document, $3 = (q) => doc3.querySelector(q);
  $3('#sbNav .sb-item[data-page="tasks"]').click();
  const rows3 = [...doc3.querySelectorAll('.tbl-wrap tbody [data-task-row]')];
  rows3.forEach((tr, i) => { tr.getBoundingClientRect = () => ({ top: i * 40, height: 40 }); });
  const fire3 = (el, type, clientY) => {
    const ev = new dom3.window.Event(type, { bubbles: true, cancelable: true });
    Object.defineProperty(ev, 'clientY', { value: clientY });
    Object.defineProperty(ev, 'dataTransfer', { value: { effectAllowed: '', dropEffect: '', setData() {}, getData() { return ''; } } });
    el.dispatchEvent(ev);
  };
  const rA = rows3.find((tr) => tr.getAttribute('data-task-row') === 'T-d1');
  const rC3 = rows3.find((tr) => tr.getAttribute('data-task-row') === 'T-d3');
  const y3 = rows3.indexOf(rC3) * 40 + 35;
  fire3(rA, 'dragstart', 5);
  fire3(rC3, 'dragover', y3);
  fire3(rC3, 'drop', y3);
  const cs3 = JSON.parse(dom3.window.localStorage.getItem('wb_hrd_colsort') || '{}');
  const ids3 = [...doc3.querySelectorAll('.tbl-wrap tbody [data-task-row]')].map((tr) => tr.getAttribute('data-task-row')).filter((id) => id && id.startsWith('T-d'));
  ok('拖拽后退出列排序，保证新顺序立即生效', !cs3.tasks && ids3.join(',') === 'T-d2,T-d3,T-d1,T-d4');
  await new Promise((r) => setTimeout(r, 80));
  dom3.window.close();

  const jsErrors = errors.filter((e) => !/Not implemented: navigation/.test(e));
  ok('无 JS 错误' + (jsErrors[0] ? ' ' + jsErrors[0].slice(0, 160) : ''), !jsErrors.length);
  return { pass, fail };
}

(async () => {
  console.log('\n===== 子女教育工作台 冒烟测试（双页回归）=====\n');
  let totalPass = 0, totalFail = 0;
  for (const page of PAGES) {
    const { pass, fail } = await runPage(page);
    totalPass += pass.length;
    totalFail += fail.length;
    console.log(`---- ${page.name} ----`);
    console.log(`通过 ${pass.length} 项：`);
    pass.forEach((p) => console.log('  ✅ ' + p));
    if (fail.length) {
      console.log(`失败 ${fail.length} 项：`);
      fail.forEach((f) => console.log('  ❌ ' + f));
    }
  }
  const pp = await runPracticePersistence();
  totalPass += pp.pass.length;
  totalFail += pp.fail.length;
  console.log('---- 练习工具进度持久化（P1-1）----');
  console.log(`通过 ${pp.pass.length} 项：`);
  pp.pass.forEach((p) => console.log('  ✅ ' + p));
  if (pp.fail.length) {
    console.log(`失败 ${pp.fail.length} 项：`);
    pp.fail.forEach((f) => console.log('  ❌ ' + f));
  }
  const m1 = runMobileAdaptation();
  totalPass += m1.pass.length;
  totalFail += m1.fail.length;
  console.log('---- 手机适配回归（M1）----');
  console.log(`通过 ${m1.pass.length} 项：`);
  m1.pass.forEach((p) => console.log('  ✅ ' + p));
  if (m1.fail.length) {
    console.log(`失败 ${m1.fail.length} 项：`);
    m1.fail.forEach((f) => console.log('  ❌ ' + f));
  }
  const h2 = await runAgentCards();
  totalPass += h2.pass.length;
  totalFail += h2.fail.length;
  console.log('---- Agent 任务卡（H2）----');
  h2.pass.forEach((p) => console.log('  ✅ ' + p));
  h2.fail.forEach((f) => console.log('  ❌ ' + f));
  const h1 = await runHrdWorkbench();
  totalPass += h1.pass.length;
  totalFail += h1.fail.length;
  console.log('---- HRD 工作台模块点击回归（H1）----');
  console.log(`通过 ${h1.pass.length} 项：`);
  h1.pass.forEach((p) => console.log('  ✅ ' + p));
  if (h1.fail.length) {
    console.log(`失败 ${h1.fail.length} 项：`);
    h1.fail.forEach((f) => console.log('  ❌ ' + f));
  }
  const h3 = await runHrdSubtaskHierarchy();
  totalPass += h3.pass.length;
  totalFail += h3.fail.length;
  console.log('---- 待办新增子任务层级（H3）----');
  h3.pass.forEach((p) => console.log('  ✅ ' + p));
  if (h3.fail.length) {
    console.log(`失败 ${h3.fail.length} 项：`);
    h3.fail.forEach((f) => console.log('  ❌ ' + f));
  }
  const h4 = await runHrdWorkspace();
  totalPass += h4.pass.length;
  totalFail += h4.fail.length;
  console.log('---- 待办工作空间列与本机协议（H4）----');
  h4.pass.forEach((p) => console.log('  ✅ ' + p));
  if (h4.fail.length) {
    console.log(`失败 ${h4.fail.length} 项：`);
    h4.fail.forEach((f) => console.log('  ❌ ' + f));
  }
  const h5 = await runHrdDragSort();
  totalPass += h5.pass.length;
  totalFail += h5.fail.length;
  console.log('---- 待办列表拖拽排序（H5）----');
  h5.pass.forEach((p) => console.log('  ✅ ' + p));
  if (h5.fail.length) {
    console.log(`失败 ${h5.fail.length} 项：`);
    h5.fail.forEach((f) => console.log('  ❌ ' + f));
  }
  console.log('\n-----------------------------------');
  console.log(totalFail === 0 ? `RESULT: ALL PASS ✅ (${totalPass} 项)` : `RESULT: FAILED ❌ (${totalFail} 项失败)`);
  process.exit(totalFail === 0 ? 0 : 1);
})();
