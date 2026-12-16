#!/usr/bin/env python3
"""tools/sync_holiday_runtime.py 回归：旧种子运行时副本迁移 + 保留用户编辑 + 幂等。"""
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


with tempfile.TemporaryDirectory() as tmp:
    seed = json.load(open(SEED, encoding='utf-8'))

    # 构造旧版运行时副本（旧文案）+ 用户自己的编辑
    old = json.loads(json.dumps(seed, ensure_ascii=False))
    old['holiday']['note'] = '每天最多 1 个 60–90 分钟深度块；休息日不打卡、不断签。'
    old['weeks'][1]['goal'] = '圣诞节不排新知识点。≤30 分钟迷你块，错题重做和 Chemistry 待问点整理。'
    old['weeks'][1]['actions'][1]['label'] = 'Chemistry equilibria：写 3 个结构化问题'
    old['weeks'][1]['actions'][1]['sub'] = '「我知道…但不理解为什么…」格式'
    old['milestones'][1]['items'][0] = 'Chemistry equilibria 3 个「待问点」写好'
    by_id = {t['id']: t for d in old['days'] for t in d.get('items', [])}
    by_id['D-D5-T2'].update({'label': 'Chemistry equilibria 问题 #1', 'sub': '写「我知道…但不理解为什么…」格式 · 15 min'})
    by_id['D-D11-T2'].update({'label': 'Chemistry equilibria 问题 #2', 'sub': '「我知道…但不理解为什么…」第 2 个 · 10 min'})
    by_id['D-D13-T2'].update({'label': 'Chemistry equilibria 问题 #3', 'sub': '完成 3 个待问点里程碑 · 10 min'})
    old['planName'] = 'Diya 自己改的名字'
    old['days'][3]['items'].append({'id': 'D-E-abc12345', 'label': '休息日家庭桌游', 'sub': '一起玩', 'time': '15:00', 'minutes': 60})
    by_id['D-D5-T2']['time'] = '10:00'  # 用户自行加的起始时间应保留

    rt = os.path.join(tmp, 'holiday_plan_diya.json')
    json.dump(old, open(rt, 'w', encoding='utf-8'), ensure_ascii=False)

    r = run(rt)
    check(r.returncode == 0, '迁移脚本退出码 0（stderr=%s）' % r.stderr.strip())
    plan = json.load(open(rt, encoding='utf-8'))
    t = {it['id']: it for d in plan['days'] for it in d.get('items', [])}
    check(plan['holiday']['note'] == seed['holiday']['note'], 'holiday.note 更新为新版')
    check(plan['weeks'][1]['goal'] == seed['weeks'][1]['goal'], 'Week 2 goal 更新')
    check(plan['weeks'][1]['actions'][1]['label'] == seed['weeks'][1]['actions'][1]['label']
          and plan['weeks'][1]['actions'][1]['sub'] == seed['weeks'][1]['actions'][1]['sub'], 'Week 2 行动项更新')
    check(plan['milestones'][1]['items'][0] == seed['milestones'][1]['items'][0], 'Week 2 里程碑条目更新')
    seed_t = {it['id']: it for d in seed['days'] for it in d.get('items', [])}
    for tid in ('D-D5-T2', 'D-D11-T2', 'D-D13-T2'):
        check(t[tid]['label'] == seed_t[tid]['label'] and t[tid]['sub'] == seed_t[tid]['sub'], '%s 标签与说明更新为新版' % tid)
    check(t['D-D5-T2'].get('time') == '10:00', '用户自加的起始时间被保留')
    check(plan['planName'] == 'Diya 自己改的名字', '用户修改的规划名称被保留')
    d20 = [d for d in plan['days'] if d['date'] == '2026-12-20'][0]
    check(any(it['id'] == 'D-E-abc12345' for it in d20['items']) and d20.get('rest') is True,
          '用户新增的休息日任务与 rest 标记被保留')
    check(plan['updatedAt'] == seed['updatedAt'], 'updatedAt 跟随种子更新')

    # 幂等：再跑一次应无改动
    before = open(rt, encoding='utf-8').read()
    r2 = run(rt)
    check(r2.returncode == 0 and 'already up to date' in r2.stdout and open(rt, encoding='utf-8').read() == before,
          '重复执行幂等（不再改写文件）')

    # 用户已改过某条 equil 任务文案 → 不覆盖用户版本
    custom = json.loads(json.dumps(old, ensure_ascii=False))
    for d in custom['days']:
        for it in d.get('items', []):
            if it['id'] == 'D-D5-T2':
                it['label'] = '用户手改的化学任务'
                it['sub'] = '用户自己的说明'
    rt2 = os.path.join(tmp, 'custom.json')
    json.dump(custom, open(rt2, 'w', encoding='utf-8'), ensure_ascii=False)
    r3 = run(rt2)
    p2 = json.load(open(rt2, encoding='utf-8'))
    t2 = {it['id']: it for d in p2['days'] for it in d.get('items', [])}
    check(r3.returncode == 0 and t2['D-D5-T2']['label'] == '用户手改的化学任务'
          and t2['D-D11-T2']['label'] == seed_t['D-D11-T2']['label'],
          '用户已手改的任务不被覆盖，其它旧占位任务仍被更新')

    # 运行时不存在：跳过且退出 0
    r4 = run(os.path.join(tmp, 'missing.json'))
    check(r4.returncode == 0 and 'skip' in r4.stdout, '运行时文件不存在时安全跳过')

print('\n结果: %s' % ('ALL PASS' if not FAILS else '%d FAILED -> %s' % (len(FAILS), ' | '.join(FAILS))))
sys.exit(0 if not FAILS else 1)
