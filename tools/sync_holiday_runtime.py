#!/usr/bin/env python3
"""把 Diya 假期规划的种子更新迁移进在线运行时副本。

背景：在线编辑写入 data/holiday_plan_<child>.json，读取时运行时优先于种子。
种子更新（Chemistry equilibria 邮件建议、Art sketchbook 清单与 1/6 截止）后，
若线上已有运行时副本，需要把仍为旧占位文案的字段替换为当前种子里的新版，
同时保留用户自己做的其它编辑（改名、增删任务、改时间、休息日安排等）。

规则（只替换「仍等于旧文案」的字段，幂等，可重复执行；新文案一律取自 seed）：
- holiday.note：历史默认说明或旧老师版说明 → seed 的 note
- weeks：goal / focus 仍为旧文案 → seed 对应字段
- weeks[].actions：label 与 sub 同时仍为旧值 → seed 同 id 行动的 label/sub；
  旧副本缺少 seed 新增的 action（如 Maths 行动项）时按 seed 追加
- milestones：前几条仍为旧文案 → seed 对应条目；旧副本条目少于 seed 时追加缺少的尾部条目
- 任务：label 与 sub 同时仍为旧值 → seed 同 id 任务的 label/sub
  （保留用户额外加的 time 等字段，不覆盖用户已改过的单侧内容）

用法：sync_holiday_runtime.py <runtime.json> <seed.json>
退出码 0 表示成功（包括无需修改），非 0 表示参数/写入错误。
"""
import json
import os
import sys
import tempfile

# ── 历史旧文案（只列「旧值」，新值从 seed 读取）─────────────────────────

ORIG_NOTE = '每天最多 1 个 60–90 分钟深度块；休息日不打卡、不断签。'
CHEM_NOTE = ('每天最多 1 个 60–90 分钟深度块；Chemistry equilibria 按老师建议：'
             'booklet（配 Google Classroom 视频/答案）→ GCSE revision guide → PMT 练习。'
             '休息日不打卡、不断签。')
ART_NOTE = ('每天最多 1 个 60–90 分钟深度块；Chemistry equilibria：'
            'booklet（配 Google Classroom 视频/答案）→ GCSE revision guide → PMT 练习；'
            'Art：先补 build-up（trial sketches + alternative compositions）再补全 sketchbook，'
            '1/6 9:00 前交 current + Natural Environment 两本。休息日不打卡、不断签。')

NOTE_OLD = (ORIG_NOTE, CHEM_NOTE, ART_NOTE)

WEEK_FIELD_OLD = {
    'hol-w1-start': {
        'goal': ('Art 证据补齐；Physics 解释题入门；English PETAL 首练。先动笔不求满分。',
                 'Art 按清单盘点并补 build-up（trial sketches / alternative compositions）；'
                 'Physics 解释题入门；English PETAL 首练。先动笔不求满分。'),
        'focus': ('<b>12/20</b> 休息日 · 每天最多 1 个 60–90 分钟块 · Art 证据和 Physics 解释题是本周主线。',),
    },
    'hol-w2-low': {
        'goal': ('圣诞节不排新知识点。≤30 分钟迷你块，错题重做和 Chemistry 待问点整理。',
                 '圣诞节不排新知识点。≤30 分钟迷你块，错题重做 + Chemistry equilibria 按老师建议路径推进。'),
    },
    'hol-w3-return': {
        'goal': ('Art 终检（1/6 截止）· Physics 限时解释练习 · 1 套限时卷 · 假期回看。',
                 'Art 清单通检 + 两本交齐（1/6 9:00）· Physics 限时解释练习 · 1 套限时卷 · 假期回看。'),
        'focus': ('<b>1/1</b> 新年休息 · <b>1/5</b> 只做收口，不开新题 · <b>1/6</b> Art final submission。',),
    },
}

WEEK_ACTION_OLD = {
    'hol-w1-a1': {
        'label': ('Art sketchbook 补齐证据',),
        'sub': ('每天 1-2 页材料探索/构图试验，直接服务 1/6 截止',),
    },
    'hol-w2-a2': {
        'label': ('Chemistry equilibria：写 3 个结构化问题',),
        'sub': ('「我知道…但不理解为什么…」格式',),
    },
    'hol-w3-a1': {
        'label': ('Art final submission checklist 通检',),
        'sub': ('Creative statement + outcome + sketchbook 全部就绪',),
    },
    'hol-w3-a3': {
        'label': ('综合限时卷 + 三分类归因 + 假期回看',),
        'sub': ('45 分钟限时卷；1 页回看（学到什么 + 开学行动）',),
    },
}

MILESTONE_OLD = {
    (1, 0): ('Art 证据补齐清单列完',),
    (2, 0): ('Chemistry equilibria 3 个「待问点」写好',),
    (3, 0): ('Art submission checklist 全绿（1/6 截止）',),
    (3, 2): ('1 套限时卷 + 三分类归因',),
}

# 任务 id -> [(旧 label, 旧 sub), ...]；新值取自 seed 同 id 任务
TASK_OLD = {
    # Chemistry equilibria（2026-12-16 第一轮老师建议）
    'D-D5-T2': [('Chemistry equilibria 问题 #1', '写「我知道…但不理解为什么…」格式 · 15 min')],
    'D-D11-T2': [('Chemistry equilibria 问题 #2', '「我知道…但不理解为什么…」第 2 个 · 10 min')],
    'D-D13-T2': [('Chemistry equilibria 问题 #3', '完成 3 个待问点里程碑 · 10 min')],
    # Art sketchbook（2026-12-16 Mrs Dalgleish 邮件 + 附件 checklist）
    'D-D1-T2': [('Art sketchbook 评估', '对照 1/6 提交要求，列出还需补充的页面清单 · 20 min')],
    'D-D3-T1': [('Art sketchbook 补充', '补 1-2 页材料探索/构图试验 · 40 min')],
    'D-D7-T1': [('Art sketchbook 补充', '继续补页面，对照 checklist 标记已完成项 · 40 min')],
    'D-D7-T3': [('W1 里程碑自检', 'Art checklist 列完？Physics 3 题？3 段 PETAL？ · 10 min')],
    'D-D8-T1': [('Art sketchbook 继续', '保持节奏，不加新要求 · 30 min')],
    'D-D11-T3': [('Art sketchbook', '继续补页 · 20 min')],
    'D-D15-T1': [('Art 终检', '对照 1/6 提交要求逐项检查 · 40 min')],
    'D-D18-T2': [('Art 最终补充', '确保 checklist 全绿 · 20 min')],
    'D-D19-T3': [('Art 终检确认', '最终确认 1/6 提交物全部就绪 · 10 min')],
    'D-D20-T2': [('Art 提交准备', '打包整理明天提交的材料 · 15 min')],
    'D-D20-T3': [('W3 里程碑终检', 'Art 全绿？Physics 录音？限时卷归因？ · 10 min')],
    # Maths 8/9（2026-12-16 Mrs O'Flaherty 邮件）
    'D-D2-T3': [('Maths 保温', '5 道 surds/algebra 快速练习 · 15 min')],
    'D-D3-T3': [('FMaths 保温', '1 道练习题 · 15 min')],
    'D-D8-T2': [('Maths 保温小卷', '10 道混合快速练习 · 15 min')],
    'D-D15-T3': [('Maths 保温', '混合小卷 10 题 · 15 min')],
    'D-D19-T1': [('综合限时小卷', 'Physics+Chemistry+Maths 混合，严格 45 分钟')],
}


def _seed_indexes(seed):
    weeks = {w.get('id'): w for w in (seed.get('weeks') or []) if isinstance(w, dict)}
    actions = {}
    for wk in weeks.values():
        for act in wk.get('actions') or []:
            if isinstance(act, dict) and act.get('id'):
                actions[act['id']] = act
    milestones = {m.get('week'): m for m in (seed.get('milestones') or []) if isinstance(m, dict)}
    tasks = {}
    for day in seed.get('days') or []:
        for it in day.get('items') or []:
            if isinstance(it, dict) and it.get('id'):
                tasks[it['id']] = it
    return weeks, actions, milestones, tasks


def apply_seed_update(plan, seed):
    """就地把仍为旧文案的字段替换为 seed 的新版；返回改动过的字段路径列表。"""
    changed = []
    if not isinstance(plan, dict) or not isinstance(seed, dict):
        return changed
    seed_weeks, seed_actions, seed_milestones, seed_tasks = _seed_indexes(seed)

    hol = plan.get('holiday')
    seed_note = (seed.get('holiday') or {}).get('note')
    if isinstance(hol, dict) and seed_note and hol.get('note') in NOTE_OLD and hol.get('note') != seed_note:
        hol['note'] = seed_note
        changed.append('holiday.note')

    for wk in plan.get('weeks') or []:
        if not isinstance(wk, dict):
            continue
        wid = wk.get('id')
        swk = seed_weeks.get(wid)
        if not swk:
            continue
        for field, olds in (WEEK_FIELD_OLD.get(wid) or {}).items():
            if wk.get(field) in olds and swk.get(field) and wk.get(field) != swk.get(field):
                wk[field] = swk[field]
                changed.append('weeks.%s.%s' % (wid, field))
        for act in wk.get('actions') or []:
            if not isinstance(act, dict):
                continue
            aid = act.get('id')
            olds = WEEK_ACTION_OLD.get(aid)
            sact = seed_actions.get(aid)
            if not olds or not sact:
                continue
            if act.get('label') in olds['label'] and act.get('sub') in olds['sub']:
                if act.get('label') != sact.get('label') or act.get('sub') != sact.get('sub'):
                    act['label'] = sact.get('label')
                    act['sub'] = sact.get('sub')
                    changed.append('weeks.%s.actions.%s' % (wid, aid))
        # 旧副本缺少 seed 新增的行动项时按 seed 追加（行动项无用户编辑入口）
        acts = wk.get('actions')
        if isinstance(acts, list):
            have_ids = {a.get('id') for a in acts if isinstance(a, dict)}
            for sact in swk.get('actions') or []:
                if isinstance(sact, dict) and sact.get('id') and sact['id'] not in have_ids:
                    acts.append(json.loads(json.dumps(sact, ensure_ascii=False)))
                    changed.append('weeks.%s.actions.%s' % (wid, sact['id']))

    for ms in plan.get('milestones') or []:
        if not isinstance(ms, dict):
            continue
        week = ms.get('week')
        sms = seed_milestones.get(week)
        items = ms.get('items')
        if not isinstance(items, list) or not isinstance((sms or {}).get('items'), list):
            continue
        for (w, idx), olds in MILESTONE_OLD.items():
            if w != week or idx >= len(items) or idx >= len(sms['items']):
                continue
            if items[idx] in olds and items[idx] != sms['items'][idx]:
                items[idx] = sms['items'][idx]
                changed.append('milestones.week%s.items[%d]' % (week, idx))
        # 旧副本里程碑条目少于 seed 时追加缺少的尾部条目
        for idx in range(len(items), len(sms['items'])):
            items.append(sms['items'][idx])
            changed.append('milestones.week%s.items[%d]' % (week, idx))

    for day in plan.get('days') or []:
        if not isinstance(day, dict):
            continue
        for task in day.get('items') or []:
            if not isinstance(task, dict):
                continue
            olds = TASK_OLD.get(task.get('id'))
            stask = seed_tasks.get(task.get('id'))
            if not olds or not stask:
                continue
            if (task.get('label'), task.get('sub')) in olds:
                if task.get('label') != stask.get('label') or task.get('sub') != stask.get('sub'):
                    task['label'] = stask.get('label')
                    task['sub'] = stask.get('sub')
                    changed.append('task.%s' % task['id'])

    if changed and seed.get('updatedAt'):
        plan['updatedAt'] = seed['updatedAt']
    return changed


def main(argv):
    if len(argv) != 3:
        print('usage: sync_holiday_runtime.py <runtime.json> <seed.json>', file=sys.stderr)
        return 2
    runtime_path, seed_path = argv[1], argv[2]
    if not os.path.exists(runtime_path):
        print('runtime absent, skip: %s' % runtime_path)
        return 0
    try:
        with open(runtime_path, encoding='utf-8') as f:
            plan = json.load(f)
        with open(seed_path, encoding='utf-8') as f:
            seed = json.load(f)
    except Exception as e:
        print('read failed: %s' % e, file=sys.stderr)
        return 1
    changed = apply_seed_update(plan, seed)
    if not changed:
        print('runtime already up to date: %s' % runtime_path)
        return 0
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(runtime_path), prefix='.holiday-sync-', suffix='.json')
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(plan, f, ensure_ascii=False, indent=2)
        os.replace(tmp, runtime_path)
    except Exception as e:
        print('write failed: %s' % e, file=sys.stderr)
        return 1
    print('runtime updated (%d fields): %s' % (len(changed), ', '.join(changed)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
