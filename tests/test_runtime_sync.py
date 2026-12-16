#!/usr/bin/env python3
"""tools/sync_holiday_runtime.py 回归：旧种子运行时副本迁移（Chemistry 旧版 / 原始版 → 当前版）+ 保留用户编辑 + 幂等。"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'tools', 'sync_holiday_runtime.py')
SEED = os.path.join(ROOT, 'data-seed', 'twp_diya_holiday_v2.json')

FAILS = []


def check(cond, msg):
    if cond:
        print('  PASS  ' + msg)
    else:
        FAILS.append(msg)
        print('  FAIL  ' + msg)


def run(runtime, seed=SEED):
    return subprocess.run([sys.executable, SCRIPT, runtime, seed], capture_output=True, text=True)


# 旧文案（历史版本）
ORIG_NOTE = '每天最多 1 个 60–90 分钟深度块；休息日不打卡、不断签。'
ART_NOTE = ('每天最多 1 个 60–90 分钟深度块；Chemistry equilibria：'
            'booklet（配 Google Classroom 视频/答案）→ GCSE revision guide → PMT 练习；'
            'Art：先补 build-up（trial sketches + alternative compositions）再补全 sketchbook，'
            '1/6 9:00 前交 current + Natural Environment 两本。休息日不打卡、不断签。')
ART_W1_GOAL = ('Art 按清单盘点并补 build-up（trial sketches / alternative compositions）；'
               'Physics 解释题入门；English PETAL 首练。先动笔不求满分。')
ART_W2_GOAL = '圣诞节不排新知识点。≤30 分钟迷你块，错题重做 + Chemistry equilibria 按老师建议路径推进。'
CHEM_W2_GOAL = '圣诞节不排新知识点。≤30 分钟迷你块，错题重做和 Chemistry 待问点整理。'
ART_W3_GOAL = 'Art 清单通检 + 两本交齐（1/6 9:00）· Physics 限时解释练习 · 1 套限时卷 · 假期回看。'
ART_W3_ACT3 = ('综合限时卷 + 三分类归因 + 假期回看', '45 分钟限时卷；1 页回看（学到什么 + 开学行动）')
ART_MS3_2 = '1 套限时卷 + 三分类归因'
CHEM_TASKS = {
    'D-D5-T2': ('Chemistry equilibria 问题 #1', '写「我知道…但不理解为什么…」格式 · 15 min'),
    'D-D11-T2': ('Chemistry equilibria 问题 #2', '「我知道…但不理解为什么…」第 2 个 · 10 min'),
    'D-D13-T2': ('Chemistry equilibria 问题 #3', '完成 3 个待问点里程碑 · 10 min'),
}
ART_OLD_TASKS = {
    'D-D1-T2': ('Art sketchbook 评估', '对照 1/6 提交要求，列出还需补充的页面清单 · 20 min'),
    'D-D3-T1': ('Art sketchbook 补充', '补 1-2 页材料探索/构图试验 · 40 min'),
    'D-D7-T1': ('Art sketchbook 补充', '继续补页面，对照 checklist 标记已完成项 · 40 min'),
    'D-D7-T3': ('W1 里程碑自检', 'Art checklist 列完？Physics 3 题？3 段 PETAL？ · 10 min'),
    'D-D8-T1': ('Art sketchbook 继续', '保持节奏，不加新要求 · 30 min'),
    'D-D11-T3': ('Art sketchbook', '继续补页 · 20 min'),
    'D-D15-T1': ('Art 终检', '对照 1/6 提交要求逐项检查 · 40 min'),
    'D-D18-T2': ('Art 最终补充', '确保 checklist 全绿 · 20 min'),
    'D-D19-T3': ('Art 终检确认', '最终确认 1/6 提交物全部就绪 · 10 min'),
    'D-D20-T2': ('Art 提交准备', '打包整理明天提交的材料 · 15 min'),
    'D-D20-T3': ('W3 里程碑终检', 'Art 全绿？Physics 录音？限时卷归因？ · 10 min'),
}
MATHS_OLD_TASKS = {
    'D-D2-T3': ('Maths 保温', '5 道 surds/algebra 快速练习 · 15 min'),
    'D-D3-T3': ('FMaths 保温', '1 道练习题 · 15 min'),
    'D-D8-T2': ('Maths 保温小卷', '10 道混合快速练习 · 15 min'),
    'D-D15-T3': ('Maths 保温', '混合小卷 10 题 · 15 min'),
    'D-D19-T1': ('综合限时小卷', 'Physics+Chemistry+Maths 混合，严格 45 分钟'),
}


def rollback(plan, keep_chem):
    """把 plan 里的字段回滚到历史版本：keep_chem=True 保留 Chemistry 新版（Art 版，Maths 改版前）、仅回滚 Art 与 Maths。"""
    plan['holiday']['note'] = ART_NOTE if keep_chem else ORIG_NOTE
    if not keep_chem:
        plan['weeks'][1]['goal'] = CHEM_W2_GOAL
        plan['weeks'][1]['actions'][1].update({'label': 'Chemistry equilibria：写 3 个结构化问题',
                                               'sub': '「我知道…但不理解为什么…」格式'})
        plan['milestones'][1]['items'][0] = 'Chemistry equilibria 3 个「待问点」写好'
        for d in plan['days']:
            for it in d.get('items', []):
                if it['id'] in CHEM_TASKS:
                    it['label'], it['sub'] = CHEM_TASKS[it['id']]
    # Maths 改版前基线（两种历史版本均无 a4 行动项与 W1/W2 第 4 条里程碑）
    plan['weeks'][0]['goal'] = ART_W1_GOAL
    plan['weeks'][0]['focus'] = '<b>12/20</b> 休息日 · 每天最多 1 个 60–90 分钟块 · Art 证据和 Physics 解释题是本周主线。'
    plan['weeks'][0]['actions'] = [a for a in plan['weeks'][0]['actions'] if a.get('id') != 'hol-w1-a4']
    plan['weeks'][0]['actions'][0].update({'label': 'Art sketchbook 补齐证据',
                                           'sub': '每天 1-2 页材料探索/构图试验，直接服务 1/6 截止'})
    plan['weeks'][1]['goal'] = ART_W2_GOAL if keep_chem else CHEM_W2_GOAL
    plan['weeks'][1]['actions'] = [a for a in plan['weeks'][1]['actions'] if a.get('id') != 'hol-w2-a4']
    plan['weeks'][2]['goal'] = ART_W3_GOAL
    plan['weeks'][2]['focus'] = '<b>1/1</b> 新年休息 · <b>1/5</b> 只做收口，不开新题 · <b>1/6</b> Art final submission。'
    plan['weeks'][2]['actions'][0].update({'label': 'Art final submission checklist 通检',
                                           'sub': 'Creative statement + outcome + sketchbook 全部就绪'})
    plan['weeks'][2]['actions'][2].update({'label': ART_W3_ACT3[0], 'sub': ART_W3_ACT3[1]})
    plan['milestones'][0]['items'] = plan['milestones'][0]['items'][:3]
    plan['milestones'][1]['items'] = plan['milestones'][1]['items'][:3]
    plan['milestones'][0]['items'][0] = 'Art 证据补齐清单列完'
    plan['milestones'][2]['items'][0] = 'Art submission checklist 全绿（1/6 截止）'
    plan['milestones'][2]['items'][2] = ART_MS3_2
    for d in plan['days']:
        for it in d.get('items', []):
            if it['id'] in ART_OLD_TASKS:
                it['label'], it['sub'] = ART_OLD_TASKS[it['id']]
            if it['id'] in MATHS_OLD_TASKS:
                it['label'], it['sub'] = MATHS_OLD_TASKS[it['id']]
    return plan


def add_user_edits(plan):
    plan['planName'] = 'Diya 自己改的名字'
    d20 = [d for d in plan['days'] if d['date'] == '2026-12-20'][0]
    d20['items'].append({'id': 'D-E-abc12345', 'label': '休息日家庭桌游', 'sub': '一起玩', 'time': '15:00', 'minutes': 60})
    for d in plan['days']:
        for it in d.get('items', []):
            if it['id'] == 'D-D5-T2':
                it['time'] = '10:00'  # 用户自行加的起始时间应保留
    return plan


with tempfile.TemporaryDirectory() as tmp:
    seed = json.load(open(SEED, encoding='utf-8'))
    seed_t = {it['id']: it for d in seed['days'] for it in d.get('items', [])}

    # ── 场景 A：最老运行时副本（原始文案）+ 用户编辑 → 一次同步到当前版 ──
    old = add_user_edits(rollback(json.loads(json.dumps(seed, ensure_ascii=False)), keep_chem=False))
    rt = os.path.join(tmp, 'runtime_orig.json')
    json.dump(old, open(rt, 'w', encoding='utf-8'), ensure_ascii=False)

    r = run(rt)
    check(r.returncode == 0, 'A 迁移脚本退出码 0（stderr=%s）' % r.stderr.strip())
    plan = json.load(open(rt, encoding='utf-8'))
    t = {it['id']: it for d in plan['days'] for it in d.get('items', [])}
    check(plan['holiday']['note'] == seed['holiday']['note'], 'A holiday.note 更新为新版')
    check(plan['weeks'][0]['goal'] == seed['weeks'][0]['goal'], 'A Week 1 goal 更新')
    check(plan['weeks'][0]['focus'] == seed['weeks'][0]['focus'], 'A Week 1 focus 更新')
    check(plan['weeks'][0]['actions'][0]['label'] == seed['weeks'][0]['actions'][0]['label']
          and plan['weeks'][0]['actions'][0]['sub'] == seed['weeks'][0]['actions'][0]['sub'], 'A Week 1 行动项更新')
    check(plan['weeks'][1]['goal'] == seed['weeks'][1]['goal'], 'A Week 2 goal 更新')
    check(plan['weeks'][1]['actions'][1]['label'] == seed['weeks'][1]['actions'][1]['label']
          and plan['weeks'][1]['actions'][1]['sub'] == seed['weeks'][1]['actions'][1]['sub'], 'A Week 2 行动项更新')
    check(plan['weeks'][2]['goal'] == seed['weeks'][2]['goal'], 'A Week 3 goal 更新')
    check(plan['weeks'][2]['focus'] == seed['weeks'][2]['focus'], 'A Week 3 focus 更新')
    check(plan['weeks'][2]['actions'][0]['label'] == seed['weeks'][2]['actions'][0]['label']
          and plan['weeks'][2]['actions'][0]['sub'] == seed['weeks'][2]['actions'][0]['sub'], 'A Week 3 行动项更新')
    for wk in (0, 1, 2):
        check(plan['milestones'][wk]['items'][0] == seed['milestones'][wk]['items'][0],
              'A Week %d 里程碑条目更新' % (wk + 1))
    for tid in list(CHEM_TASKS) + list(ART_OLD_TASKS) + list(MATHS_OLD_TASKS):
        check(t[tid]['label'] == seed_t[tid]['label'] and t[tid]['sub'] == seed_t[tid]['sub'],
              'A %s 标签与说明更新为新版' % tid)
    check(plan['holiday']['note'] == seed['holiday']['note'] and len(plan['holiday']['note']) <= 300,
          'A holiday.note 为当前版且 ≤300 字')
    check([a['id'] for a in plan['weeks'][0]['actions']] == ['hol-w1-a1', 'hol-w1-a2', 'hol-w1-a3', 'hol-w1-a4']
          and plan['weeks'][0]['actions'][3]['label'] == seed['weeks'][0]['actions'][3]['label'],
          'A Week 1 追加 Maths 行动项 hol-w1-a4')
    check([a['id'] for a in plan['weeks'][1]['actions']] == ['hol-w2-a1', 'hol-w2-a2', 'hol-w2-a3', 'hol-w2-a4']
          and plan['weeks'][1]['actions'][3]['label'] == seed['weeks'][1]['actions'][3]['label'],
          'A Week 2 追加 Maths 行动项 hol-w2-a4')
    check(plan['weeks'][2]['actions'][2]['label'] == seed['weeks'][2]['actions'][2]['label']
          and plan['weeks'][2]['actions'][2]['sub'] == seed['weeks'][2]['actions'][2]['sub'],
          'A Week 3 限时行动项更新为 Maths 8/9 past paper')
    check(plan['milestones'][0]['items'][3] == seed['milestones'][0]['items'][3]
          and plan['milestones'][1]['items'][3] == seed['milestones'][1]['items'][3],
          'A Week 1/2 里程碑追加 Maths 条目')
    check(plan['milestones'][2]['items'][2] == seed['milestones'][2]['items'][2]
          and len(plan['milestones'][2]['items']) == 4,
          'A Week 3 里程碑限时卷条目更新为 Maths 8/9 past paper')
    check(t['D-D5-T2'].get('time') == '10:00', 'A 用户自加的起始时间被保留')
    check(plan['planName'] == 'Diya 自己改的名字', 'A 用户修改的规划名称被保留')
    d20 = [d for d in plan['days'] if d['date'] == '2026-12-20'][0]
    check(any(it['id'] == 'D-E-abc12345' for it in d20['items']) and d20.get('rest') is True,
          'A 用户新增的休息日任务与 rest 标记被保留')
    check(plan['updatedAt'] == seed['updatedAt'], 'A updatedAt 跟随种子更新')

    # 幂等：再跑一次应无改动
    before = open(rt, encoding='utf-8').read()
    r2 = run(rt)
    check(r2.returncode == 0 and 'already up to date' in r2.stdout and open(rt, encoding='utf-8').read() == before,
          'A 重复执行幂等（不再改写文件）')

    # ── 场景 B：上次 Chemistry 版运行时副本 + 用户编辑 → 只把 Art 字段升到当前版 ──
    mid = add_user_edits(rollback(json.loads(json.dumps(seed, ensure_ascii=False)), keep_chem=True))
    rt_b = os.path.join(tmp, 'runtime_chem.json')
    json.dump(mid, open(rt_b, 'w', encoding='utf-8'), ensure_ascii=False)
    r3 = run(rt_b)
    check(r3.returncode == 0, 'B 迁移脚本退出码 0')
    pb = json.load(open(rt_b, encoding='utf-8'))
    tb = {it['id']: it for d in pb['days'] for it in d.get('items', [])}
    check(pb['holiday']['note'] == seed['holiday']['note'], 'B Chemistry 版 note 升级为含 Art 的新版')
    check(pb['weeks'][0]['goal'] == seed['weeks'][0]['goal'] and pb['weeks'][2]['focus'] == seed['weeks'][2]['focus'],
          'B Week 1/3 文案升级')
    check(tb['D-D5-T2']['label'] == seed_t['D-D5-T2']['label'], 'B 已是当前版的 Chemistry 任务保持不变')
    check(tb['D-D3-T1']['label'] == seed_t['D-D3-T1']['label'] and tb['D-D20-T2']['sub'] == seed_t['D-D20-T2']['sub'],
          'B Art 旧占位任务升级为 seed 新版')
    check(pb['weeks'][0]['goal'] == seed['weeks'][0]['goal'] and pb['weeks'][1]['goal'] == seed['weeks'][1]['goal']
          and pb['weeks'][2]['goal'] == seed['weeks'][2]['goal'], 'B Week 1/2/3 goal 升级为含 Maths 新版')
    check([a['id'] for a in pb['weeks'][0]['actions']][-1] == 'hol-w1-a4'
          and [a['id'] for a in pb['weeks'][1]['actions']][-1] == 'hol-w2-a4', 'B 追加 Maths 行动项')
    for tid in MATHS_OLD_TASKS:
        check(tb[tid]['label'] == seed_t[tid]['label'] and tb[tid]['sub'] == seed_t[tid]['sub'],
              'B %s 升级为 Maths 8/9 新版' % tid)
    check(pb['planName'] == 'Diya 自己改的名字' and tb['D-D5-T2'].get('time') == '10:00',
          'B 用户编辑被保留')
    r4 = run(rt_b)
    check(r4.returncode == 0 and 'already up to date' in r4.stdout, 'B 重复执行幂等')

    # ── 场景 C：用户已手改过某条 Art 任务 → 不覆盖用户版本，其它旧任务照常更新 ──
    custom = add_user_edits(rollback(json.loads(json.dumps(seed, ensure_ascii=False)), keep_chem=True))
    for d in custom['days']:
        for it in d.get('items', []):
            if it['id'] == 'D-D7-T1':
                it['label'] = '用户手改的 Art 任务'
                it['sub'] = '用户自己的说明'
    rt_c = os.path.join(tmp, 'custom.json')
    json.dump(custom, open(rt_c, 'w', encoding='utf-8'), ensure_ascii=False)
    r5 = run(rt_c)
    pc = json.load(open(rt_c, encoding='utf-8'))
    tc = {it['id']: it for d in pc['days'] for it in d.get('items', [])}
    check(r5.returncode == 0 and tc['D-D7-T1']['label'] == '用户手改的 Art 任务'
          and tc['D-D7-T1']['sub'] == '用户自己的说明'
          and tc['D-D8-T1']['label'] == seed_t['D-D8-T1']['label'],
          'C 用户已手改的 Art 任务不被覆盖，其它旧占位任务仍被更新')

    # ── 场景 D：运行时不存在 → 跳过且退出 0 ──
    r6 = run(os.path.join(tmp, 'missing.json'))
    check(r6.returncode == 0 and 'skip' in r6.stdout, 'D 运行时文件不存在时安全跳过')

print('\n结果: %s' % ('ALL PASS' if not FAILS else '%d FAILED -> %s' % (len(FAILS), ' | '.join(FAILS))))
sys.exit(0 if not FAILS else 1)
