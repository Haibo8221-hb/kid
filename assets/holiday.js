/* assets/holiday.js — 圣诞新年三周专项页（Diya / Jemma 共用）
 *
 * 数据真源：GET /api/holiday/<child>（v2 计划 + tasksDone / habits / reviews 聚合）
 * 写入：POST /api/holiday/<child>/task · /api/habits/<child> · /api/reviews/<child>
 * 服务端为唯一真源；localStorage 仅作离线缓存（键 holiday_<child>_cache），上线后自动对账。
 * 孩子视角不出现警示色 / 负面描述；警示与教师原文只在「家长视角」折叠区。
 */
var HOLIDAY_CHILD = (document.body && document.body.dataset && document.body.dataset.child) || 'diya';
var HOLIDAY_OTHER = HOLIDAY_CHILD === 'diya' ? 'jemma' : 'diya';

var H = {
  plan: null,
  session: null,
  tasksDone: {},
  habits: {},
  reviews: [],
  habitEdit: false,
  todayKey: '',
  weekView: 0,
  selectedHeat: '',
  selectedPlanDay: '',
  parentOpen: false,
  parentLoaded: false,
  report: null,
  errorStats: null,
  otherPlan: null
};

var H_MILESTONE_HABIT_PCT = 80;

var HCHEERS = [
  '今天的努力就是最好的证明。',
  '慢一点没关系，做对一步就算一步。',
  '能坐下来开始，就已经赢了一半。',
  '做不完也没关系，今天做的每一点都算数。',
  '休息也是计划的一部分。',
  '专注一小会儿，比撑着很久更有效。',
  '先做最想做的那个，开始就顺了。'
];

/* ── 日期 / 数据访问 helper ───────────────────────────────────── */
function hPad2(n) { return (n < 10 ? '0' : '') + n; }
function hDateKey(d) { return d.getFullYear() + '-' + hPad2(d.getMonth() + 1) + '-' + hPad2(d.getDate()); }
function hParseKey(s) { var p = String(s || '').split('-'); return new Date(+p[0], (+p[1] || 1) - 1, +p[2] || 1); }
function hEsc(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function hEscJs(s) { return String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'"); }
function hToday() {
  try {
    var q = new URLSearchParams(location.search).get('date');
    if (q && /^\d{4}-\d{2}-\d{2}$/.test(q)) return q;
  } catch (e) {}
  return hDateKey(new Date());
}
function hMeta() { return (H.plan && H.plan.holiday) || null; }
function hDays() { return (H.plan && H.plan.days) || []; }
function hWeeks() { return (H.plan && H.plan.weeks) || []; }
function hDayByDate(date) {
  var a = hDays();
  for (var i = 0; i < a.length; i++) if (a[i].date === date) return a[i];
  return null;
}
function hDayIndex(date) {
  var a = hDays();
  for (var i = 0; i < a.length; i++) if (a[i].date === date) return i;
  return -1;
}
function hIsRest(date) {
  var h = hMeta();
  return !!(h && Array.isArray(h.restDays) && h.restDays.indexOf(date) >= 0);
}
function hWeekOf(date) {
  var ws = hWeeks();
  for (var i = 0; i < ws.length; i++) if (date >= ws[i].start && date <= ws[i].end) return i + 1;
  var h = hMeta();
  if (h && date < h.start) return 1;
  return ws.length || 1;
}
function hWeekDays(wkN) {
  var ws = hWeeks(); var w = ws[wkN - 1];
  if (!w) return [];
  return hDays().filter(function (d) { return d.date >= w.start && d.date <= w.end; });
}
function hWeekTasks(wkN) {
  var out = [];
  hWeekDays(wkN).forEach(function (d) {
    (d.items || []).forEach(function (it) { out.push(it); });
  });
  return out;
}
function hIsDone(id) { return !!H.tasksDone[id]; }
function hAnyTaskDone(date) {
  var d = hDayByDate(date); if (!d) return false;
  var items = d.items || [];
  for (var i = 0; i < items.length; i++) if (hIsDone(items[i].id)) return true;
  return false;
}
function hHabitRecorded(date, key) {
  var r = H.habits[date];
  return !!(r && r[key] && r[key].done);
}
function hHabitDone(date, key) {
  if (hHabitIsAuto(key) && hAnyTaskDone(date)) return true;
  return hHabitRecorded(date, key);
}
function hHabitDefs() {
  if (H.plan && Array.isArray(H.plan.habitDefs) && H.plan.habitDefs.length) return H.plan.habitDefs;
  var keys = (H.plan && H.plan.habits) || ['sleep', 'exercise', 'screen', 'study'];
  var labels = (H.plan && H.plan.habitLabels) || {
    sleep: { icon: '😴', name: '睡眠', standard: '' },
    exercise: { icon: '🏃', name: '运动', standard: '' },
    screen: { icon: '📱', name: '屏幕', standard: '' },
    study: { icon: '📖', name: '学习块', standard: '', auto: true }
  };
  return keys.map(function (k) {
    var l = labels[k] || {};
    var d = { key: k, icon: l.icon || '·', name: l.name || k, standard: l.standard || '' };
    if (l.auto || k === 'study') d.auto = true;
    return d;
  });
}
function hHabitKeys() { return hHabitDefs().map(function (d) { return d.key; }); }
function hHabitLabels() {
  var m = {};
  hHabitDefs().forEach(function (d) { m[d.key] = d; });
  return m;
}
function hHabitIsAuto(key) {
  var defs = hHabitDefs();
  for (var i = 0; i < defs.length; i++) if (defs[i].key === key) return !!defs[i].auto;
  return false;
}
function hDayActive(date) {
  if (hIsRest(date)) return false;
  if (hAnyTaskDone(date)) return true;
  var keys = hHabitKeys();
  for (var i = 0; i < keys.length; i++) if (hHabitDone(date, keys[i])) return true;
  return false;
}
function hWeekStats(wkN) {
  var items = hWeekTasks(wkN);
  var done = items.filter(function (it) { return hIsDone(it.id); }).length;
  return { total: items.length, done: done, pct: items.length ? Math.round(done * 100 / items.length) : 0 };
}
/* 周习惯达标率：该周已到日期（不含休息日）的习惯完成格数 /（已到学习日 × 当前习惯项数） */
function hWeekHabitStats(wkN) {
  var days = hWeekDays(wkN);
  var keys = hHabitKeys();
  var dayCount = 0, done = 0;
  days.forEach(function (d) {
    if (d.rest || hIsRest(d.date) || d.date > H.todayKey) return;
    dayCount++;
    keys.forEach(function (k) { if (hHabitDone(d.date, k)) done++; });
  });
  var expected = dayCount * keys.length;
  return { days: dayCount, cells: keys.length, done: done, expected: expected, rate: expected ? Math.round(done * 100 / expected) : 0 };
}
/* 里程碑 = 该周任务全部完成 且 习惯达标率 ≥ H_MILESTONE_HABIT_PCT */
function hMilestoneAchieved(wkN) {
  var st = hWeekStats(wkN);
  var hs = hWeekHabitStats(wkN);
  return st.total > 0 && st.done >= st.total && hs.expected > 0 && hs.rate >= H_MILESTONE_HABIT_PCT;
}
/* 连签：假期内连续有活动的学习日数（休息日跳过不中断；今天未完成不打断昨天起算） */
function hStreak() {
  var h = hMeta(); if (!h) return 0;
  var days = hDays(); var today = H.todayKey;
  var idx = hDayIndex(today);
  if (idx < 0) {
    if (today < h.start) return 0;
    idx = days.length - 1;
  }
  var count = 0;
  for (var i = idx; i >= 0; i--) {
    var d = days[i].date;
    if (d > today) continue;
    if (hIsRest(d)) continue;
    if (hDayActive(d)) { count++; continue; }
    if (d === today) continue;
    break;
  }
  return count;
}

/* ── 缓存（离线降级） ─────────────────────────────────────────── */
function hSaveCache() {
  try {
    localStorage.setItem('holiday_' + HOLIDAY_CHILD + '_cache', JSON.stringify({
      plan: H.plan, tasksDone: H.tasksDone, habits: H.habits, reviews: H.reviews, savedAt: Date.now()
    }));
  } catch (e) {}
}
function hLoadCache() {
  try {
    var raw = localStorage.getItem('holiday_' + HOLIDAY_CHILD + '_cache');
    if (!raw) return false;
    var d = JSON.parse(raw);
    if (!d || !d.plan) return false;
    H.plan = d.plan; H.tasksDone = d.tasksDone || {}; H.habits = d.habits || {}; H.reviews = d.reviews || [];
    return true;
  } catch (e) { return false; }
}

/* ── Toast ────────────────────────────────────────────────────── */
var _hToastTimer = null;
function hToast(msg) {
  var t = document.getElementById('h-toast'); if (!t) return;
  t.textContent = msg; t.classList.add('show');
  if (_hToastTimer) clearTimeout(_hToastTimer);
  _hToastTimer = setTimeout(function () { t.classList.remove('show'); }, 2400);
}

/* ── 渲染：假期横幅 ──────────────────────────────────────────── */
function hRenderBanner() {
  var box = document.getElementById('h-banner'); if (!box) return;
  var h = hMeta(); var today = H.todayKey;
  if (!h) { box.innerHTML = ''; return; }
  var total = h.days || hDays().length || 20;
  if (today < h.start) {
    var to = Math.round((hParseKey(h.start) - hParseKey(today)) / 86400000);
    box.className = 'h-banner h-banner-pre';
    box.innerHTML = '<div class="h-banner-main"><div class="h-banner-title">圣诞新年三周计划 · 还没开始</div>' +
      '<div class="h-banner-sub">距离 12/17 还有 ' + to + ' 天 · 可以先翻翻三周计划，提前把节奏定下来。</div></div>' +
      '<div class="h-banner-side"><span class="h-badge">准备中</span><span class="h-banner-left">12/17 – 1/5</span></div>';
    return;
  }
  if (today > h.end) {
    box.className = 'h-banner h-banner-done';
    box.innerHTML = '<div class="h-banner-main"><div class="h-banner-title">假期计划已结束 · 开学顺利</div>' +
      '<div class="h-banner-sub">这份计划和记录留在这里，随时可以回来回顾。</div></div>' +
      '<div class="h-banner-side"><span class="h-badge">已收假</span></div>';
    return;
  }
  var n = Math.max(1, hDayIndex(today) + 1);
  var rest = hIsRest(today);
  var left = Math.max(0, Math.round((hParseKey(h.end) - hParseKey(today)) / 86400000));
  var pct = Math.min(100, Math.round(n * 100 / total));
  box.className = 'h-banner' + (rest ? ' h-banner-rest' : '');
  box.innerHTML =
    '<div class="h-ring" style="background:conic-gradient(#22c55e ' + pct + '%, rgba(255,255,255,.28) 0)">' +
      '<div class="h-ring-in"><b>' + n + '</b><span>/' + total + '</span></div></div>' +
    '<div class="h-banner-main">' +
      '<div class="h-banner-title">' + (rest ? '🌿 休息日 · 不用打卡' : '☀️ 今天可以这样做') + '</div>' +
      '<div class="h-banner-sub">' + (rest ? '休息也是计划的一部分，连签不会中断。' : hEsc(h.note || '')) + '</div>' +
    '</div>' +
    '<div class="h-banner-side"><span class="h-badge">' + (rest ? '休息日' : '学习日') + '</span>' +
      '<span class="h-banner-left">Day ' + n + ' / ' + total + ' · 距 1/5 还有 ' + left + ' 天</span></div>';
}

/* ── 渲染：今日任务 ──────────────────────────────────────────── */
function hSubjectClass(label) {
  var s = String(label || '');
  if (/Physics/i.test(s)) return 'physics';
  if (/Chem/i.test(s)) return 'chem';
  if (/English|PEEZL|PETAL/i.test(s)) return 'english';
  if (/Art|sketchbook|Creative/i.test(s)) return 'art';
  if (/Maths|Sparx|FMaths|IMC|NRICH|UKMT/i.test(s)) return 'maths';
  if (/Piano|钢琴|音乐/i.test(s)) return 'music';
  if (/阅读|读 \d+ 页/i.test(s)) return 'read';
  if (/Python|Tinkercad|Scratch|兴趣|GameMaker/i.test(s)) return 'tech';
  if (/Error Book|错题/i.test(s)) return 'error';
  return 'general';
}
function hTaskHtml(it) {
  var done = hIsDone(it.id);
  var sub = String(it.sub || '');
  var dur = '';
  if (typeof it.minutes === 'number' && it.minutes > 0) dur = it.minutes + ' 分钟';
  var m = /[·•]\s*(\d+(?:\s*[-–~]\s*\d+)?\s*min)\s*$/i.exec(sub);
  if (m) { if (!dur) dur = m[1].replace(/\s+/g, ' '); sub = sub.slice(0, m.index).trim(); }
  var timePill = it.time ? '<span class="h-min">🕐 ' + hEsc(it.time) + '</span>' : '';
  return '<div class="h-task' + (done ? ' done' : '') + ' h-cat-' + hSubjectClass(it.label) + '" data-task-id="' + hEsc(it.id) + '">' +
    '<button type="button" class="h-check' + (done ? ' on' : '') + '" aria-pressed="' + (done ? 'true' : 'false') + '" aria-label="' + hEsc(it.label) + '" onclick="toggleTask(\'' + hEscJs(it.id) + '\')">' + (done ? '✓' : '') + '</button>' +
    '<div class="h-task-body"><div class="h-task-title">' + hEsc(it.label) +
      (dur ? '<span class="h-min">' + hEsc(dur) + '</span>' : '') + timePill + '</div>' +
      (sub ? '<div class="h-task-sub">' + hEsc(sub) + '</div>' : '') + '</div></div>';
}
function hRenderToday() {
  var box = document.getElementById('h-tasks'); if (!box) return;
  var cnt = document.getElementById('h-today-count');
  var day = hDayByDate(H.todayKey);
  if (!day) {
    if (cnt) cnt.textContent = '';
    box.innerHTML = '<div class="h-card h-empty">今天不在三周计划窗口内。可以到「三周计划」查看安排。</div>';
    return;
  }
  var items = day.items || [];
  var rest = day.rest || hIsRest(H.todayKey);
  if (rest && !items.length) {
    if (cnt) cnt.textContent = '休息日';
    box.innerHTML = '<div class="h-card h-restcard"><div style="font-size:15px;font-weight:600;color:var(--text)">🌿 休息日 · 今天不用打卡</div>' +
      '<div class="h-muted" style="margin-top:6px">连签不会中断。想学就选 1 件，不想学就好好休息。</div></div>';
    return;
  }
  var done = items.filter(function (it) { return hIsDone(it.id); }).length;
  if (rest) {
    if (cnt) cnt.textContent = '休息日 · ' + done + ' / ' + items.length + ' 完成';
    box.innerHTML = '<div class="h-card h-restcard" style="margin-bottom:10px"><div style="font-size:15px;font-weight:600;color:var(--text)">🌿 休息日 · 灵活安排</div>' +
      '<div class="h-muted" style="margin-top:6px">休息日也可以做想做的事；完成不打断连签。</div></div>' + items.map(hTaskHtml).join('');
    return;
  }
  if (cnt) cnt.textContent = done + ' / ' + items.length + ' 完成';
  box.innerHTML = items.map(hTaskHtml).join('');
}

/* ── 渲染：习惯打卡 / 连签 / 鼓励语 ───────────────────────────── */
function hHabitEditHtml(defs) {
  var tiles = defs.map(function (d) {
    return '<div class="h-habit h-habit-edit" data-habit="' + hEsc(d.key) + '">' +
      '<span class="h-habit-icon">' + hEsc(d.icon || '·') + '</span>' +
      '<span class="h-habit-name">' + hEsc(d.name || d.key) + '</span>' +
      '<span class="h-habit-std">' + hEsc(d.standard || '') + '</span>' +
      '<button type="button" class="h-habit-del" aria-label="删除 ' + hEsc(d.name || d.key) + '" onclick="deleteHabit(\'' + hEscJs(d.key) + '\')">×</button></div>';
  }).join('');
  return '<div class="h-habit-editbar">管理模式：点 × 删除习惯，或在下方添加新习惯（1–12 项）</div>' + tiles +
    '<div class="h-habit-add">' +
      '<input id="h-new-habit-name" type="text" maxlength="20" placeholder="习惯名称，如 阅读">' +
      '<input id="h-new-habit-icon" type="text" maxlength="8" placeholder="图标，如 📚">' +
      '<input id="h-new-habit-std" type="text" maxlength="40" placeholder="达标标准（可选）">' +
      '<button type="button" class="h-btn h-btn-sm" onclick="addHabit()">＋ 添加习惯</button>' +
    '</div>';
}
function hRenderHabits() {
  var box = document.getElementById('h-habits'); if (!box) return;
  var defs = hHabitDefs();
  var rest = hIsRest(H.todayKey);
  var card = document.getElementById('h-habits-card');
  if (card) card.classList.toggle('h-card-rest', rest);
  if (rest) H.habitEdit = false;
  var title = document.getElementById('h-habits-title');
  if (title) title.textContent = rest ? '🌿 休息日 · 不用打卡' : '今日习惯打卡';
  var manage = document.getElementById('h-habit-manage');
  if (manage) {
    manage.hidden = !!rest;
    manage.textContent = H.habitEdit ? '完成' : '管理';
    manage.setAttribute('aria-pressed', H.habitEdit ? 'true' : 'false');
  }
  if (rest) {
    box.innerHTML = defs.map(function (d) {
      return '<button type="button" class="h-habit rest" data-habit="' + hEsc(d.key) + '"' +
        ' disabled aria-disabled="true" title="休息日不用打卡">' +
        '<span class="h-habit-dot"></span>' +
        '<span class="h-habit-icon">' + hEsc(d.icon || '·') + '</span>' +
        '<span class="h-habit-name">' + hEsc(d.name || d.key) + '</span>' +
        '<span class="h-habit-std">' + hEsc(d.standard || '') + '</span></button>';
    }).join('');
    return;
  }
  if (H.habitEdit) { box.innerHTML = hHabitEditHtml(defs); return; }
  box.innerHTML = defs.map(function (d) {
    var k = d.key;
    var on = hHabitDone(H.todayKey, k);
    return '<button type="button" class="h-habit' + (on ? ' on' : '') + '" data-habit="' + hEsc(k) + '"' +
      ' onclick="toggleHabit(\'' + hEscJs(k) + '\')">' +
      '<span class="h-habit-dot">' + (on ? '✓' : '') + '</span>' +
      '<span class="h-habit-icon">' + hEsc(d.icon || '·') + '</span>' +
      '<span class="h-habit-name">' + hEsc(d.name || k) + '</span>' +
      '<span class="h-habit-std">' + hEsc(d.standard || '') + '</span></button>';
  }).join('');
}
function toggleHabitEdit() {
  if (hIsRest(H.todayKey)) return;
  H.habitEdit = !H.habitEdit;
  hRenderHabits();
}
function hHabitDefsSync(defs) {
  H.plan.habitDefs = defs;
  H.plan.habits = defs.map(function (d) { return d.key; });
  var labels = {};
  defs.forEach(function (d) {
    labels[d.key] = { icon: d.icon, name: d.name, standard: d.standard };
    if (d.auto) labels[d.key].auto = true;
  });
  H.plan.habitLabels = labels;
  var keep = {};
  defs.forEach(function (d) { keep[d.key] = true; });
  Object.keys(H.habits || {}).forEach(function (date) {
    var rec = H.habits[date];
    if (!rec) return;
    Object.keys(rec).forEach(function (k) { if (!keep[k]) delete rec[k]; });
  });
  hSaveCache();
  hRenderHabits(); hRenderStreak(); hRenderWeek();
  if (H.parentOpen) hRenderParent();
}
function hSaveHabitDefs(defs) {
  return fetch('/api/habits/' + HOLIDAY_CHILD + '/defs', {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ habits: defs })
  }).then(function (r) {
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }).then(function (d) {
    if (!d || d.ok === false) throw new Error('save failed');
    hHabitDefsSync(d.habitDefs || defs);
    hToast('习惯项已更新');
    return true;
  }).catch(function () {
    hToast('习惯项保存失败，请稍后再试一次');
    return false;
  });
}
function deleteHabit(key) {
  var defs = hHabitDefs();
  if (defs.length <= 1) { hToast('至少保留 1 个习惯项'); return; }
  var next = defs.filter(function (d) { return d.key !== key; });
  hSaveHabitDefs(next);
}
function addHabit() {
  var nameEl = document.getElementById('h-new-habit-name');
  var iconEl = document.getElementById('h-new-habit-icon');
  var stdEl = document.getElementById('h-new-habit-std');
  var name = String(nameEl && nameEl.value || '').trim();
  if (!name) { hToast('先给新习惯起个名字'); return; }
  var defs = hHabitDefs().slice();
  if (defs.length >= 12) { hToast('最多 12 个习惯项'); return; }
  var dup = defs.some(function (d) { return (d.name || '') === name; });
  if (dup) { hToast('已经有同名习惯了'); return; }
  var key = 'h' + Date.now().toString(36) + Math.floor(Math.random() * 1000).toString(36);
  key = key.toLowerCase().replace(/[^a-z0-9_]/g, '');
  while (defs.some(function (d) { return d.key === key; })) key += 'x';
  var icon = String(iconEl && iconEl.value || '').trim() || '⭐';
  var standard = String(stdEl && stdEl.value || '').trim();
  defs.push({ key: key, icon: icon.slice(0, 8), name: name.slice(0, 20), standard: standard.slice(0, 40), auto: false });
  hSaveHabitDefs(defs);
}
function hRenderStreak() {
  var box = document.getElementById('h-streak'); if (!box) return;
  var st = hWeekStats(hWeekOf(H.todayKey));
  var streak = hStreak();
  box.innerHTML = '<span class="h-streak-fire">🔥 <b>' + streak + '</b> 天连签</span>' +
    '<span class="h-streak-sep">·</span>' +
    '<span>本周完成率 <b>' + st.pct + '%</b></span>' +
    (streak >= 7 ? '<span class="h-streak-milestone">✦ 连签 ' + streak + ' 天</span>' : '');
}
function hRenderCheer() {
  var box = document.getElementById('h-cheer'); if (!box) return;
  var idx = hDayIndex(H.todayKey);
  box.textContent = HCHEERS[Math.abs(idx < 0 ? 0 : idx) % HCHEERS.length];
}

/* ── 渲染：周概览（热力 / 进度 / 里程碑 / 周末回顾） ───────────── */
function hDayDetailHtml(date) {
  var d = hDayByDate(date);
  if (!d) return '<div class="h-muted">' + hEsc(date) + ' 不在计划内</div>';
  if (d.rest || hIsRest(date)) {
    var ritems = d.items || [];
    if (!ritems.length) return '<div class="h-muted">🌿 休息日 · ' + hEsc(d.label || '') + '</div>';
    var rhtml = '<div class="h-muted" style="margin-bottom:6px">🌿 休息日 · ' + hEsc(d.label || '') + '</div>';
    ritems.forEach(function (it) {
      var rdone = hIsDone(it.id);
      rhtml += '<div class="h-task' + (rdone ? ' done' : '') + ' h-cat-' + hSubjectClass(it.label) + '">' +
        '<span class="h-check' + (rdone ? ' on' : '') + '">' + (rdone ? '✓' : '') + '</span>' +
        '<div class="h-task-body"><div class="h-task-title">' + hEsc(it.label) + '</div>' +
        '<div class="h-task-sub">' + hEsc(it.sub || '') + '</div></div></div>';
    });
    return rhtml;
  }
  var html = '<div class="h-muted" style="margin-bottom:6px">' + hEsc(date) + ' · ' + hEsc(d.label || '') + '</div>';
  (d.items || []).forEach(function (it) {
    var done = hIsDone(it.id);
    html += '<div class="h-task' + (done ? ' done' : '') + ' h-cat-' + hSubjectClass(it.label) + '">' +
      '<span class="h-check' + (done ? ' on' : '') + '">' + (done ? '✓' : '') + '</span>' +
      '<div class="h-task-body"><div class="h-task-title">' + hEsc(it.label) + '</div>' +
      '<div class="h-task-sub">' + hEsc(it.sub || '') + '</div></div></div>';
  });
  return html;
}
function hRenderHeat(wk) {
  var box = document.getElementById('h-week-heat'); if (!box) return;
  var days = hWeekDays(wk);
  var html = '<div class="h-card-title">Week ' + wk + ' · 本周热力（点任意一天看当天任务）</div><div class="h-heat">';
  days.forEach(function (d) {
    var date = d.date;
    var rest = !!d.rest || hIsRest(date);
    var cls = 'h-cell';
    if (rest) cls += ' rest';
    if (date === H.todayKey) cls += ' today';
    if (!rest && date > H.todayKey) cls += ' todo';
    if (!rest && date < H.todayKey) cls += hDayActive(date) ? ' done' : ' miss';
    if (!rest && date === H.todayKey && hDayActive(date)) cls += ' done';
    if (H.selectedHeat === date) cls += ' sel';
    var wd = '日一二三四五六'.charAt(hParseKey(date).getDay());
    html += '<button type="button" class="' + cls + '" data-date="' + date + '" onclick="selectHeatDay(\'' + date + '\')" aria-label="' + date + '">' +
      '<span class="h-cell-d">' + hParseKey(date).getDate() + '</span><span class="h-cell-w">' + wd + '</span></button>';
  });
  html += '</div><div id="h-heat-detail" class="h-heat-detail"' + (H.selectedHeat ? '' : ' hidden') + '>' +
    (H.selectedHeat ? hDayDetailHtml(H.selectedHeat) : '') + '</div>';
  box.innerHTML = html;
}
function hRenderWeekProgress(wk) {
  var box = document.getElementById('h-week-progress'); if (!box) return;
  var st = hWeekStats(wk);
  box.innerHTML = '<div class="h-card-title">Week ' + wk + ' · 完成进度</div>' +
    '<div class="h-bar"><div class="h-bar-fill" style="width:' + st.pct + '%"></div></div>' +
    '<div class="h-muted">' + st.done + ' / ' + st.total + ' 项任务 · ' + st.pct + '%</div>';
}
function hRenderMilestones(wk) {
  var box = document.getElementById('h-milestones'); if (!box) return;
  var ms = ((H.plan && H.plan.milestones) || []).filter(function (m) { return m.week === wk; })[0];
  if (!ms) { box.innerHTML = ''; return; }
  var st = hWeekStats(wk);
  var hs = hWeekHabitStats(wk);
  var achieved = hMilestoneAchieved(wk);
  box.innerHTML = '<div class="h-card h-milestone' + (achieved ? ' achieved' : '') + '">' +
    '<div class="h-card-title">Week ' + wk + ' 阶段目标 <span class="h-tag">' + hEsc(ms.date || '') + '</span></div>' +
    '<ul class="h-ms-list">' + (ms.items || []).map(function (t) { return '<li>' + hEsc(t) + '</li>'; }).join('') + '</ul>' +
    '<div class="h-bar"><div class="h-bar-fill" style="width:' + st.pct + '%"></div></div>' +
    '<div class="h-muted">本周任务 ' + st.done + ' / ' + st.total + ' 项（' + st.pct + '%） · 习惯达标率 ' + hs.rate + '%（目标 ≥' + H_MILESTONE_HABIT_PCT + '%）</div>' +
    '<div class="h-muted">' + (achieved ? '✓ 已达成：本周任务全部完成且习惯达标' : '达成条件：本周任务全部完成 + 习惯达标率 ≥' + H_MILESTONE_HABIT_PCT + '%') + '</div></div>';
}
function hRenderReview(wk) {
  var box = document.getElementById('h-review-card'); if (!box) return;
  var d = hParseKey(H.todayKey);
  var isWeekend = d.getDay() === 0 || d.getDay() === 6;
  var cur = hWeekOf(H.todayKey);
  if (wk !== cur || !isWeekend) { box.innerHTML = ''; return; }
  var days = hWeekDays(wk);
  var weekStart = days.length ? days[0].date : H.todayKey;
  var existing = (H.reviews || []).filter(function (r) {
    return r && (r.weekStart === weekStart || r.week === wk);
  })[0];
  if (existing) {
    box.innerHTML = '<div class="h-card"><div class="h-card-title">本周回顾</div>' +
      '<div class="h-review-ro"><b>本周亮点</b><p>' + hEsc(existing.highlight || '—') + '</p>' +
      '<b>下周微调</b><p>' + hEsc(existing.tweak || '—') + '</p></div></div>';
    return;
  }
  box.innerHTML = '<div class="h-card"><div class="h-card-title">回顾一下这周吧 ✨</div>' +
    '<label class="h-field">本周亮点<input id="h-review-highlight" type="text" maxlength="400" placeholder="这一周哪件事做得不错？"></label>' +
    '<label class="h-field">下周微调<input id="h-review-tweak" type="text" maxlength="400" placeholder="下周想调整的一小步？"></label>' +
    '<button type="button" class="h-btn" onclick="submitReview()">保存回顾</button></div>';
}
function hRenderWeek() {
  if (!H.plan) return;
  var cur = hWeekOf(H.todayKey);
  if (!H.weekView) H.weekView = cur;
  var wk = H.weekView;
  var tabs = document.getElementById('h-week-tabs');
  if (tabs) tabs.innerHTML = hWeeks().map(function (w, i) {
    return '<button type="button" class="h-wtab' + (i + 1 === wk ? ' on' : '') + '" onclick="switchWeek(' + (i + 1) + ')">Week ' + (i + 1) + '</button>';
  }).join('');
  hRenderHeat(wk); hRenderWeekProgress(wk); hRenderMilestones(wk); hRenderReview(wk);
}

/* ── 渲染：三周时间轴 ────────────────────────────────────────── */
function hRenderPlan() {
  if (!H.plan) return;
  var ws = hWeeks(); var days = hDays();
  var tl = document.getElementById('h-timeline');
  if (tl) {
    var dots = days.map(function (d) {
      var rest = !!d.rest || hIsRest(d.date);
      var cls = 'h-dot';
      if (rest) cls += ' rest';
      if (d.date === H.todayKey) cls += ' today';
      else if (d.date < H.todayKey && !rest) cls += ' past';
      if (H.selectedPlanDay === d.date) cls += ' sel';
      return '<button type="button" class="' + cls + '" data-date="' + d.date + '" onclick="selectPlanDay(\'' + d.date + '\')" title="' + hEsc(d.label || d.date) + '">' +
        '<span class="h-dot-i"></span><span class="h-dot-n">' + hParseKey(d.date).getDate() + '</span></button>';
    }).join('');
    tl.innerHTML = '<div class="h-card-title">三周时间轴 · ' + days.length + ' 天（点圆点看当天任务）</div>' +
      '<div class="h-timeline">' + dots + '</div>' +
      '<div id="h-plan-day-detail" class="h-day-detail"' + (H.selectedPlanDay ? '' : ' hidden') + '>' +
      (H.selectedPlanDay ? hDayDetailHtml(H.selectedPlanDay) : '') + '</div>';
  }
  var wbox = document.getElementById('h-plan-weeks');
  if (wbox) {
    wbox.innerHTML = ws.map(function (w, i) {
      var st = hWeekStats(i + 1);
      return '<div class="h-card h-week-card"><div class="h-card-title">' + hEsc(w.label || ('Week ' + (i + 1))) + '</div>' +
        '<div class="h-muted">' + hEsc(w.start) + ' → ' + hEsc(w.end) + '</div>' +
        '<p class="h-goal">' + hEsc(w.goal || '') + '</p>' +
        '<p class="h-focus">' + (w.focus || '') + '</p>' +
        '<div class="h-bar"><div class="h-bar-fill" style="width:' + st.pct + '%"></div></div>' +
        '<div class="h-muted">' + st.done + ' / ' + st.total + ' 项完成</div></div>';
    }).join('');
  }
}

/* ── 整体渲染 ────────────────────────────────────────────────── */
function hRender() {
  if (!H.plan) return;
  var pname = H.plan.planName || ((HOLIDAY_CHILD === 'jemma' ? 'Jemma' : 'Diya') + ' 的圣诞新年');
  var titleEl = document.getElementById('h-plan-title');
  if (titleEl) titleEl.textContent = pname;
  try { document.title = pname + ' · 圣诞新年三周计划'; } catch (e) {}
  hRenderBanner();
  hRenderToday();
  hRenderHabits();
  hRenderStreak();
  hRenderCheer();
  hRenderWeek();
  hRenderPlan();
  if (H.parentOpen) hRenderParent();
}

/* ── 交互：视图 / 侧栏 / 子周切换 ─────────────────────────────── */
function switchView(view) {
  ['today', 'week', 'plan'].forEach(function (v) {
    var el = document.getElementById('view-' + v);
    if (el) el.classList.toggle('active', v === view);
  });
  document.querySelectorAll('.h-nav-item').forEach(function (b) {
    b.classList.toggle('active', b.dataset.view === view);
  });
  var t = document.getElementById('h-topbar-title');
  if (t) t.textContent = view === 'today' ? '今日' : (view === 'week' ? '周概览' : '三周计划');
  toggleSidebar(false);
  if (view === 'week') hRenderWeek();
  if (view === 'plan') hRenderPlan();
}
function toggleSidebar(open) {
  var sb = document.getElementById('h-sidebar');
  var bd = document.getElementById('h-backdrop');
  if (!sb) return;
  if (open === undefined) open = !sb.classList.contains('open');
  sb.classList.toggle('open', !!open);
  if (bd) bd.classList.toggle('open', !!open);
}
function switchWeek(n) {
  H.weekView = n; H.selectedHeat = '';
  hRenderWeek();
}
function selectHeatDay(date) {
  H.selectedHeat = (H.selectedHeat === date) ? '' : date;
  hRenderHeat(H.weekView || hWeekOf(H.todayKey));
}
function selectPlanDay(date) {
  H.selectedPlanDay = (H.selectedPlanDay === date) ? '' : date;
  hRenderPlan();
}

/* ── 交互：任务勾选 / 习惯打卡（乐观更新 + 失败回滚） ─────────── */
function hSetHabitLocal(date, key, done) {
  var rec = H.habits[date];
  if (!rec) rec = H.habits[date] = {};
  rec[key] = { done: !!done, time: done ? new Date().toISOString() : null };
}
function hSyncHabit(date, key, done, prev) {
  return fetch('/api/habits/' + HOLIDAY_CHILD, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ date: date, habit: key, done: done })
  }).then(function (r) {
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }).then(function (d) {
    if (!d || d.ok === false) throw new Error('save failed');
  }).catch(function () {
    hSetHabitLocal(date, key, prev);
    hSaveCache();
    hRenderHabits(); hRenderStreak(); hRenderWeek();
    hToast('网络不太稳，已恢复到刚才的状态，稍后再试一次');
  });
}
function toggleHabit(key) {
  if (hIsRest(H.todayKey)) return;
  if (hHabitKeys().indexOf(key) < 0) return;
  if (hHabitIsAuto(key) && hAnyTaskDone(H.todayKey)) {
    hToast('今天的任务完成时，学习块会自动打勾');
    return;
  }
  var prev = hHabitDone(H.todayKey, key);
  var next = !prev;
  hSetHabitLocal(H.todayKey, key, next);
  hSaveCache();
  hRenderHabits(); hRenderStreak(); hRenderWeek();
  hSyncHabit(H.todayKey, key, next, prev);
}
function toggleTask(id) {
  var prev = !!H.tasksDone[id];
  var next = !prev;
  if (next) H.tasksDone[id] = true; else delete H.tasksDone[id];
  hSaveCache();
  hRenderToday(); hRenderHabits(); hRenderStreak(); hRenderWeek(); hRenderPlan();
  /* 学习块自动打勾：当天首个任务完成 → 记录 study done（只做一次） */
  var autoStudy = false;
  if (next && !hIsRest(H.todayKey) && hHabitKeys().indexOf('study') >= 0 && hHabitIsAuto('study') && !hHabitRecorded(H.todayKey, 'study')) {
    autoStudy = true;
    hSetHabitLocal(H.todayKey, 'study', true);
    hSaveCache();
    hRenderHabits(); hRenderStreak();
    hSyncHabit(H.todayKey, 'study', true, false);
  }
  fetch('/api/holiday/' + HOLIDAY_CHILD + '/task', {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: id, done: next })
  }).then(function (r) {
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }).then(function (d) {
    if (!d || d.ok === false) throw new Error('save failed');
  }).catch(function () {
    if (prev) H.tasksDone[id] = true; else delete H.tasksDone[id];
    /* 任务保存失败 → 一并撤销随任务自动记的学习块，避免“任务没成但学习块已打勾” */
    if (autoStudy) {
      hSetHabitLocal(H.todayKey, 'study', false);
      fetch('/api/habits/' + HOLIDAY_CHILD, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ date: H.todayKey, habit: 'study', done: false })
      }).catch(function () {});
    }
    hSaveCache();
    hRenderToday(); hRenderHabits(); hRenderStreak(); hRenderWeek(); hRenderPlan();
    hToast('网络不太稳，已恢复到刚才的状态，稍后再试一次');
  });
}

/* ── 交互：周末回顾 ──────────────────────────────────────────── */
function submitReview() {
  var hi = document.getElementById('h-review-highlight');
  var tw = document.getElementById('h-review-tweak');
  if (!hi || !tw) return;
  var wk = H.weekView || hWeekOf(H.todayKey);
  var days = hWeekDays(wk);
  var weekStart = days.length ? days[0].date : H.todayKey;
  var payload = { week: wk, weekStart: weekStart, highlight: hi.value.trim(), tweak: tw.value.trim() };
  if (!payload.highlight && !payload.tweak) { hToast('写一点点就可以保存'); return; }
  fetch('/api/reviews/' + HOLIDAY_CHILD, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  }).then(function (r) {
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }).then(function (d) {
    if (!d || d.ok === false) throw new Error('save failed');
    var rev = d.review || payload;
    H.reviews = (H.reviews || []).filter(function (r) { return r.weekStart !== weekStart; });
    H.reviews.push(rev);
    hSaveCache();
    hRenderWeek();
    hToast('本周回顾已保存');
  }).catch(function () { hToast('保存失败，请稍后再试一次'); });
}

/* ── 家长视角（折叠区：报告 / 错题 / 习惯趋势 / 里程碑 / 跨孩子） ── */
function toggleParent() {
  var p = document.getElementById('h-parent'); if (!p) return;
  if (H.session && H.session.role === 'child') {
    hToast('家长视角仅家长账号可用；你当前是孩子账号，只能查看和编辑自己的规划。');
    return;
  }
  H.parentOpen = !H.parentOpen;
  p.hidden = !H.parentOpen;
  if (H.parentOpen) {
    if (!H.parentLoaded) hLoadParent();
    else hRenderParent();
    try { p.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) {}
  }
}
function hLoadParent() {
  var body = document.getElementById('h-parent-body');
  if (body) body.innerHTML = '<div class="h-muted">正在读取家长视角数据…</div>';
  var get = function (url) {
    return fetch(url, { cache: 'no-store', credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .catch(function () { return null; });
  };
  Promise.all([
    get('/api/reports/' + HOLIDAY_CHILD),
    get('/api/errors/' + HOLIDAY_CHILD + '?stats=1'),
    get('/api/holiday/' + HOLIDAY_OTHER)
  ]).then(function (res) {
    H.report = res[0]; H.errorStats = res[1]; H.otherPlan = res[2];
    H.parentLoaded = true;
    hRenderParent();
  });
}
function hHabitWindowStats(win) {
  var h = hMeta(); if (!h) return { days: 0, counts: {} };
  var keys = hHabitKeys();
  var counts = {}; keys.forEach(function (k) { counts[k] = 0; });
  var dayCount = 0;
  var cur = hParseKey(H.todayKey);
  for (var i = 0; i < win; i++) {
    var dk = hDateKey(cur);
    if (dk >= h.start && dk <= h.end && !hIsRest(dk)) {
      dayCount++;
      keys.forEach(function (k) { if (hHabitDone(dk, k)) counts[k]++; });
    }
    cur.setDate(cur.getDate() - 1);
  }
  return { days: dayCount, counts: counts };
}
function hOverallPct(plan, done) {
  if (!plan || !plan.days) return null;
  var total = 0, ok = 0;
  plan.days.forEach(function (d) {
    (d.items || []).forEach(function (it) { total++; if (done && done[it.id]) ok++; });
  });
  return total ? Math.round(ok * 100 / total) : 0;
}
function hRenderParent() {
  var box = document.getElementById('h-parent-body'); if (!box) return;
  var html = '';
  var rep = H.report && (H.report.reports || [])[0];
  if (rep) {
    html += '<div class="h-card"><div class="h-card-title">学校报告（家长视角）</div>' +
      '<div class="h-muted">' + hEsc(rep.period || '') + ' · ' + hEsc(rep.year || '') + ' · ' + hEsc(rep.label || '') +
      ' · 更新 ' + hEsc(H.report.updated || '') + '</div>' +
      '<ul class="h-ms-list">' + (rep.highlights || []).map(function (t) { return '<li>' + hEsc(t) + '</li>'; }).join('') + '</ul>' +
      '<div class="h-muted">报告 focus：' + ((rep.focus || []).map(function (f) { return hEsc(f.subject); }).join(' · ') || '—') + '</div></div>';
  } else {
    html += '<div class="h-card"><div class="h-muted">报告暂未读取到</div></div>';
  }
  if (H.errorStats) {
    var byCause = H.errorStats.by_cause || {};
    var totalErr = 0; Object.keys(byCause).forEach(function (k) { totalErr += byCause[k] || 0; });
    var names = { concept: '概念没懂', careless: '粗心', time: '没时间' };
    html += '<div class="h-card"><div class="h-card-title">错题库 · 错因分布</div>';
    ['concept', 'careless', 'time'].forEach(function (k) {
      var n = byCause[k] || 0; var pct = totalErr ? Math.round(n * 100 / totalErr) : 0;
      html += '<div class="h-cause-row"><span>' + names[k] + '</span><div class="h-bar"><div class="h-bar-fill" style="width:' + pct + '%"></div></div><span class="h-muted">' + n + '</span></div>';
    });
    html += '<div class="h-muted">共 ' + (H.errorStats.total != null ? H.errorStats.total : totalErr) + ' 条错题</div></div>';
  }
  var keys = hHabitKeys(); var labels = hHabitLabels();
  html += '<div class="h-card"><div class="h-card-title">习惯打卡趋势（7 / 14 / 21 天窗口）</div>';
  [7, 14, 21].forEach(function (w) {
    var st = hHabitWindowStats(w);
    html += '<div class="h-trend-row" style="margin-bottom:6px"><b class="h-muted">近 ' + w + ' 天（' + st.days + ' 个学习日）</b>' +
      keys.map(function (k) { return '<span>' + hEsc((labels[k] || {}).name || k) + ' ' + st.counts[k] + '/' + st.days + '</span>'; }).join('') +
      '</div>';
  });
  html += '</div>';
  html += '<div class="h-card"><div class="h-card-title">阶段目标达成率</div>';
  hWeeks().forEach(function (w, i) {
    var st = hWeekStats(i + 1);
    var hs = hWeekHabitStats(i + 1);
    var ach = hMilestoneAchieved(i + 1);
    html += '<div class="h-cause-row"><span>Week ' + (i + 1) + '</span><div class="h-bar"><div class="h-bar-fill" style="width:' + st.pct + '%"></div></div>' +
      '<span class="h-muted">任务 ' + st.pct + '% · 习惯 ' + hs.rate + '%' + (ach ? ' ✓' : '') + '</span></div>';
  });
  html += '</div>';
  if (H.otherPlan) {
    var mine = hOverallPct(H.plan, H.tasksDone);
    var other = hOverallPct(H.otherPlan, H.otherPlan.tasksDone || {});
    if (mine != null && other != null) {
      html += '<div class="h-card"><div class="h-card-title">跨孩子对比（任务完成率）</div><div class="h-trend-row">' +
        '<span>' + (HOLIDAY_CHILD === 'diya' ? 'Diya' : 'Jemma') + ' ' + mine + '%</span>' +
        '<span>' + (HOLIDAY_OTHER === 'diya' ? 'Diya' : 'Jemma') + ' ' + other + '%</span></div></div>';
    }
  }
  box.innerHTML = html;
}

/* ── 数据加载 / 刷新 / 登录 ─────────────────────────────────── */
function hShowAccessDenied(msg) {
  ['today', 'week', 'plan'].forEach(function (v) {
    var el = document.getElementById('view-' + v);
    if (el) el.classList.remove('active');
  });
  var box = document.getElementById('h-error');
  if (box) {
    box.hidden = false;
    box.innerHTML = hEsc(msg) + ' <a href="/my-plan.html">打开我的规划</a> · <a href="/login.html">切换账号登录</a>';
  }
}
function hApplySessionUi() {
  var s = H.session || {};
  var isChild = s.role === 'child';
  var note = document.getElementById('h-session-note');
  if (note) note.textContent = isChild ? ('🔒 ' + (s.name || (HOLIDAY_CHILD === 'jemma' ? 'Jemma' : 'Diya')) + ' 的账号 · 只能查看和编辑自己的规划') : '';
  var other = document.getElementById('h-other-child-link');
  if (other) other.hidden = isChild;
  var parentBtn = document.getElementById('h-parent-btn');
  if (parentBtn) parentBtn.hidden = isChild;
  var editLink = document.getElementById('h-edit-plan-link');
  if (editLink) editLink.href = isChild ? '/my-plan.html' : ('/my-plan.html?child=' + HOLIDAY_CHILD);
}
function hLoadState() {
  var box = document.getElementById('h-error');
  return fetch('/api/holiday/' + HOLIDAY_CHILD, { cache: 'no-store', credentials: 'same-origin' })
    .then(function (r) {
      if (r.status === 401) throw new Error('unauthorized');
      if (r.status === 403) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          var err = new Error('forbidden');
          err.data = d || {};
          throw err;
        });
      }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    })
    .then(function (d) {
      if (!d || !d.days) throw new Error('bad payload');
      H.plan = d;
      H.tasksDone = d.tasksDone || {};
      H.habits = d.habitRecords || {};
      H.reviews = d.reviews || [];
      H.habitEdit = false;
      if (box) { box.hidden = true; box.textContent = ''; }
      hSaveCache();
      hRender();
    })
    .catch(function (e) {
      if (e && e.message === 'unauthorized') {
        try { location.replace('/login.html?next=' + encodeURIComponent(location.pathname + location.search)); } catch (err) {}
        return;
      }
      if (e && e.message === 'forbidden') {
        hShowAccessDenied((e.data && e.data.message) || '无权限：你只能查看和编辑自己的规划。');
        return;
      }
      if (hLoadCache()) {
        hRender();
        hToast('当前使用离线缓存显示，联网后会自动同步');
      } else if (box) {
        box.hidden = false;
        box.textContent = '数据读取失败：' + (e && e.message ? e.message : e) + '。请点右上角「刷新」重试。';
      }
    });
}
function refreshHoliday() {
  hToast('正在刷新…');
  hLoadState();
}
function holidayLogout() {
  fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' })
    .then(function () { location.href = '/login.html'; })
    .catch(function () { location.href = '/login.html'; });
}
function hCheckAuth() {
  return fetch('/api/auth/status', { cache: 'no-store', credentials: 'same-origin' })
    .then(function (r) { return r.json().catch(function () { return {}; }); })
    .then(function (d) {
      if (d && d.authenticated === false) {
        try { location.replace('/login.html?next=' + encodeURIComponent(location.pathname + location.search)); } catch (e) {}
        return false;
      }
      H.session = {
        role: (d && d.role) || 'parent',
        child: (d && d.child) || null,
        name: (d && d.name) || ''
      };
      if (H.session.role === 'child' && H.session.child && H.session.child !== HOLIDAY_CHILD) {
        hShowAccessDenied('你登录的是 ' + (H.session.name || (H.session.child === 'jemma' ? 'Jemma' : 'Diya')) +
          ' 的账号，只能查看和编辑自己的规划，不能查看 ' + (HOLIDAY_CHILD === 'jemma' ? 'Jemma' : 'Diya') + ' 的假期页。');
        hApplySessionUi();
        return false;
      }
      hApplySessionUi();
      return true;
    })
    .catch(function () { return true; });
}

function initHoliday() {
  H.todayKey = hToday();
  hCheckAuth().then(function (ok) { if (ok) hLoadState(); });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initHoliday);
} else {
  setTimeout(initHoliday, 0);
}
