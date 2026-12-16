#!/usr/bin/env node
/* 假期清单页 jsdom 回归：Diya Chemistry equilibria 清单 & Art sketchbook 清单
 * 覆盖：渲染 16 项、勾选进度、localStorage 持久化、刷新保留、重置（取消/确认）、打印函数存在
 * 运行：JSDOM_PATH=<jsdom路径> node tests/test_holiday_checklists.cjs
 */
const fs = require('fs');
const path = require('path');
const { JSDOM, VirtualConsole } = require(process.env.JSDOM_PATH);

const ROOT = path.resolve(__dirname, '..');
const PAGES = [
  { file: 'diya-chemistry-equilibria.html', key: 'diya_chem_equilibria_v1', total: 16 },
  { file: 'diya-art-sketchbook.html', key: 'diya_art_sketchbook_v1', total: 16 },
  { file: 'diya-maths-grade9.html', key: 'diya_maths_grade9_v1', total: 14 },
];

let pass = 0;
const fails = [];
function check(cond, msg) {
  if (cond) { pass++; console.log('  PASS  ' + msg); }
  else { fails.push(msg); console.log('  FAIL  ' + msg); }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function openPage(file, store, confirmAnswer) {
  return new Promise((resolve) => {
    const errs = [];
    const vc = new VirtualConsole();
    vc.on('jsdomError', (e) => errs.push(e.message));
    const html = fs.readFileSync(path.join(ROOT, file), 'utf8');
    const dom = new JSDOM(html, {
      runScripts: 'dangerously',
      url: 'http://localhost:5000/' + file,
      virtualConsole: vc,
      beforeParse(w) {
        w.confirm = () => confirmAnswer !== false;
        if (store) Object.keys(store).forEach((k) => w.localStorage.setItem(k, store[k]));
      },
    });
    setTimeout(() => resolve({ dom, w: dom.window, doc: dom.window.document, errs }), 80);
  });
}

(async () => {
  for (const cfg of PAGES) {
    console.log('\n── ' + cfg.file + ' ──');
    const p = await openPage(cfg.file, null, true);
    const { doc, w } = p;
    const boxes = [...doc.querySelectorAll('input[type="checkbox"]')];
    check(p.errs.length === 0, '加载无脚本错误' + (p.errs.length ? ' (' + p.errs.join(' | ') + ')' : ''));
    check(boxes.length === cfg.total, '渲染 ' + cfg.total + ' 项清单（实际 ' + boxes.length + '）');
    check(doc.getElementById('pgText').textContent === '已完成 0 / ' + cfg.total, '初始进度文案正确');
    check(doc.getElementById('pgBar').style.width === '0%', '初始进度条 0%');
    check(typeof w.resetChecks === 'function' && typeof w.printChecklist === 'function', '重置/打印函数已挂载');

    // 勾选 2 项
    boxes[0].click();
    boxes[1].click();
    const w2 = (doc.getElementById('pgBar').style.width);
    check(doc.getElementById('pgText').textContent === '已完成 2 / ' + cfg.total, '勾选 2 项后进度文案更新');
    check(w2 === Math.round(2 * 100 / cfg.total) + '%', '勾选 2 项后进度条宽度正确（' + w2 + '）');
    const raw = w.localStorage.getItem(cfg.key);
    let saved = null;
    try { saved = JSON.parse(raw || '{}'); } catch (e) {}
    check(!!saved && Object.keys(saved).length === 2, '进度写入 localStorage（键 ' + cfg.key + '）');

    // 刷新保留
    const store = { [cfg.key]: raw };
    const p2 = await openPage(cfg.file, store, true);
    const boxes2 = [...p2.doc.querySelectorAll('input[type="checkbox"]')];
    check(p2.errs.length === 0, '刷新后无脚本错误');
    check(boxes2.filter((b) => b.checked).length === 2
      && p2.doc.getElementById('pgText').textContent === '已完成 2 / ' + cfg.total, '刷新后保留已勾选的 2 项');

    // 取消重置 → 不变
    p2.w.confirm = () => false;
    p2.w.resetChecks();
    check(boxes2.filter((b) => b.checked).length === 2, '取消重置时勾选保持不变');
    // 确认重置 → 清空并写回
    p2.w.confirm = () => true;
    p2.w.resetChecks();
    check(boxes2.every((b) => !b.checked)
      && p2.doc.getElementById('pgText').textContent === '已完成 0 / ' + cfg.total, '确认重置后清空全部勾选');
    check(p2.w.localStorage.getItem(cfg.key) === '{}', '重置结果写回 localStorage');
    p.dom.window.close();
    p2.dom.window.close();
  }

  // Maths 8/9 清单页：老师给的 3 个链接、past papers 提示与 Diya 假期页侧栏入口
  {
    console.log('\n── maths links ──');
    const p = await openPage('diya-maths-grade9.html', null, true);
    const doc = p.doc;
    const hrefs = [...doc.querySelectorAll('a[href^="https://"]')].map((a) => a.getAttribute('href'));
    check(hrefs.includes('https://www.1stclassmaths.com/spicy-questions'), 'Maths 清单含 Spicy questions 链接');
    check(hrefs.includes('https://www.1stclassmaths.com/edexcelrevision'), 'Maths 清单含 8/9 筛选复习页链接');
    check(hrefs.includes('https://www.mathslinks.co.uk/worksheets/grade-9-questions'), 'Maths 清单含 Grade 9 题库链接');
    check(hrefs.includes('https://www.1stclassmaths.com/gcse-exam-papers'), 'Maths 清单含 Past papers 链接');
    check(doc.body.textContent.indexOf('链接待补') < 0 && doc.body.textContent.indexOf('4 个链接') >= 0,
      'Maths 清单显示 4 个资源链接且无待补占位');
    check(doc.body.textContent.indexOf('Past papers') >= 0 && doc.body.textContent.indexOf('Mrs O\'Flaherty') >= 0,
      'Maths 清单含老师姓名与 past paper 限时提示');
    const side = fs.readFileSync(path.join(ROOT, 'diya-holiday.html'), 'utf8');
    check(side.includes('href="/diya-maths-grade9.html"'), 'Diya 假期页侧栏含 Maths 清单入口');
    p.dom.window.close();
  }

  console.log('\n结果: ' + pass + ' PASS / ' + fails.length + ' FAIL');
  if (fails.length) {
    console.log('FAILED_ITEMS=' + fails.join(' | '));
    process.exit(1);
  }
})();
