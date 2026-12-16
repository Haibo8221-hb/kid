#!/usr/bin/env python3
"""把 Diya 假期规划的「Chemistry equilibria」种子更新迁移进在线运行时副本。

背景：在线编辑写入 data/holiday_plan_<child>.json，读取时运行时优先于种子。
种子里更新了 equilibria 三条任务与 W2 文案后，若线上已有运行时副本，需要把
仍为旧占位文案的字段替换为新版，同时保留用户自己做的其它编辑（改名、增删任务、
改时间、休息日安排等）。

规则（只替换「仍等于旧文案」的字段，幂等，可重复执行）：
- holiday.note：旧默认说明 → 新说明
- weeks[hol-w2-low].goal：旧 W2 目标 → 新目标
- weeks[hol-w2-low].actions[hol-w2-a2]：旧标签/说明 → 新标签/说明
- milestones[week=2].items：旧化学条目 → 新条目
- 任务 D-D5-T2 / D-D11-T2 / D-D13-T2：旧 label → 新 label，旧 sub → 新 sub
  （保留用户额外加的 time 等字段，不覆盖用户已改过的内容）

用法：sync_holiday_runtime.py <runtime.json> <seed.json>
退出码 0 表示成功（包括无需修改），非 0 表示参数/写入错误。
"""
import json
import os
import sys
import tempfile

OLD_NOTE = '每天最多 1 个 60–90 分钟深度块；休息日不打卡、不断签。'
NEW_NOTE = ('每天最多 1 个 60–90 分钟深度块；Chemistry equilibria 按老师建议：'
            'booklet（配 Google Classroom 视频/答案）→ GCSE revision guide → PMT 练习。'
            '休息日不打卡、不断签。')

OLD_W2_GOAL = '圣诞节不排新知识点。≤30 分钟迷你块，错题重做和 Chemistry 待问点整理。'
NEW_W2_GOAL = '圣诞节不排新知识点。≤30 分钟迷你块，错题重做 + Chemistry equilibria 按老师建议路径推进。'

OLD_W2_A2 = (
    'Chemistry equilibria：写 3 个结构化问题',
    '「我知道…但不理解为什么…」格式',
)
NEW_W2_A2 = (
    'Chemistry equilibria：booklet + Classroom 视频',
    '先看 Google Classroom 视频再做 booklet，对照答案订正；用 GCSE revision guide 整理 1 页总结',
)

OLD_MS_ITEM = 'Chemistry equilibria 3 个「待问点」写好'
NEW_MS_ITEM = 'Chemistry equilibria：booklet 2 段 + revision guide 总结 + 3 个待问点'

# 任务 id -> (旧 label, 新 label, 旧 sub, 新 sub)
TASK_UPDATES = {
    'D-D5-T2': (
        'Chemistry equilibria 问题 #1',
        'Chemistry equilibria · booklet 第 1 段',
        '写「我知道…但不理解为什么…」格式 · 15 min',
        '先看 Google Classroom 对应视频 → 做 booklet 这一节 → 对照 Classroom 答案订正 · 25 min',
    ),
    'D-D11-T2': (
        'Chemistry equilibria 问题 #2',
        'Chemistry equilibria · booklet 第 2 段',
        '「我知道…但不理解为什么…」第 2 个 · 10 min',
        '继续 booklet + 对照 GCSE revision guide 整理 1 页关键定义/条件 · 25 min',
    ),
    'D-D13-T2': (
        'Chemistry equilibria 问题 #3',
        'Chemistry equilibria · PMT 练习 + 待问点',
        '完成 3 个待问点里程碑 · 10 min',
        'physicsandmathstutor.com 做题并对答案，列出 3 个待问老师的问题 · 25 min',
    ),
}


def apply_seed_update(plan, seed):
    """就地把仍为旧文案的字段替换为新版；返回改动过的字段路径列表。"""
    changed = []
    if not isinstance(plan, dict) or not isinstance(seed, dict):
        return changed

    hol = plan.get('holiday')
    if isinstance(hol, dict) and hol.get('note') == OLD_NOTE:
        hol['note'] = NEW_NOTE
        changed.append('holiday.note')

    for wk in plan.get('weeks') or []:
        if not isinstance(wk, dict) or wk.get('id') != 'hol-w2-low':
            continue
        if wk.get('goal') == OLD_W2_GOAL:
            wk['goal'] = NEW_W2_GOAL
            changed.append('weeks.hol-w2-low.goal')
        for act in wk.get('actions') or []:
            if (isinstance(act, dict) and act.get('id') == 'hol-w2-a2'
                    and act.get('label') == OLD_W2_A2[0] and act.get('sub') == OLD_W2_A2[1]):
                act['label'], act['sub'] = NEW_W2_A2
                changed.append('weeks.hol-w2-low.actions.hol-w2-a2')

    for ms in plan.get('milestones') or []:
        if not isinstance(ms, dict) or ms.get('week') != 2:
            continue
        items = ms.get('items')
        if isinstance(items, list):
            for i, item in enumerate(items):
                if item == OLD_MS_ITEM:
                    items[i] = NEW_MS_ITEM
                    changed.append('milestones.week2.items')

    for day in plan.get('days') or []:
        if not isinstance(day, dict):
            continue
        for task in day.get('items') or []:
            if not isinstance(task, dict):
                continue
            upd = TASK_UPDATES.get(task.get('id'))
            if not upd:
                continue
            old_label, new_label, old_sub, new_sub = upd
            if task.get('label') == old_label:
                task['label'] = new_label
                changed.append('task.%s.label' % task['id'])
            if task.get('sub') == old_sub:
                task['sub'] = new_sub
                changed.append('task.%s.sub' % task['id'])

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
