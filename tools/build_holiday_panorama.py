#!/usr/bin/env python3
"""Build holiday-panorama.html from the two holiday v2 seed JSON files.

- Current plan panorama is rendered *verbatim* from data-seed/twp_<child>_holiday_v2.json
  (no plan content is added, removed or rewritten).
- Parent / child co-created plans live in tools/holiday_panorama_template.html.
- Output is a single self-contained HTML file (no external JS/CSS).

Usage:
  python tools/build_holiday_panorama.py          # write holiday-panorama.html
  python tools/build_holiday_panorama.py --check  # exit 1 if output is stale
"""
import html
import json
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED_DIR = os.path.join(ROOT, 'data-seed')
TEMPLATE_PATH = os.path.join(ROOT, 'tools', 'holiday_panorama_template.html')
OUT_PATH = os.path.join(ROOT, 'holiday-panorama.html')
PLACEHOLDER = '<!--CURRENT_PANORAMA-->'

CHILDREN = [
    ('diya', 'Diya', 'Year 11', 'D'),
    ('jemma', 'Jemma', 'Year 9', 'J'),
]
WEEKDAYS = '一二三四五六日'


def esc(text):
    return html.escape(str(text), quote=False)


def esc_attr(text):
    return html.escape(str(text), quote=True)


def md(ds):
    _, m, d = [int(x) for x in ds.split('-')]
    return f'{m}/{d}'


def weekday(ds):
    y, m, d = [int(x) for x in ds.split('-')]
    return '周' + WEEKDAYS[date(y, m, d).weekday()]


def task_count(days):
    return sum(len(d.get('items') or []) for d in days)


def render_week(plan, week, days):
    wk_days = [d for d in days if week['start'] <= d['date'] <= week['end']]
    wk_tasks = task_count(wk_days)
    active = sum(1 for d in wk_days if not d.get('rest'))
    rest = sum(1 for d in wk_days if d.get('rest'))
    label = week.get('label', '')
    full_label = label
    if ' · ' in label:
        tag = label.split(' · ', 1)[0].replace('Holiday ', '')
    else:
        tag = label

    parts = []
    parts.append('<article class="cur-week">')
    parts.append('<header class="cur-week-head">')
    parts.append(f'<span class="cur-week-tag">{esc(tag)}</span>')
    parts.append(f'<span class="cur-week-range">{md(week["start"])} – {md(week["end"])}</span>')
    parts.append(f'<h3>{esc(full_label)}</h3>')
    parts.append('</header>')

    parts.append(f'<div class="cur-goal"><b>周目标</b><p>{esc(week.get("goal", ""))}</p></div>')
    if week.get('focus'):
        # focus may contain <b> date highlights from the seed; keep as-is (trusted data)
        parts.append(f'<div class="cur-focus">{week["focus"]}</div>')

    actions = week.get('actions') or []
    if actions:
        parts.append('<div class="cur-actions">')
        for a in actions:
            parts.append(
                '<div class="cur-act"><b>' + esc(a.get('label', '')) + '</b>'
                + ('<span>' + esc(a.get('sub', '')) + '</span>' if a.get('sub') else '')
                + '</div>'
            )
        parts.append('</div>')

    summary = f'{wk_tasks} 项任务 · {active} 个学习日' + (f' · {rest} 个休息日' if rest else '')
    parts.append(f'<div class="cur-week-range" style="margin:0 0 7px">{summary}</div>')

    parts.append('<div class="cur-days">')
    for d in wk_days:
        rest_day = bool(d.get('rest'))
        day_label = d.get('label', '')
        if day_label.startswith('REST '):
            day_label = day_label[5:]
        parts.append(f'<div class="cur-day{" rest" if rest_day else ""}">')
        parts.append('<div class="cur-day-top">')
        parts.append(f'<span class="cur-date">{md(d["date"])} {weekday(d["date"])}</span>')
        parts.append(f'<span class="cur-day-label">{esc(day_label)}</span>')
        if rest_day:
            parts.append('<span class="cur-rest-tag">休息</span>')
        parts.append('</div>')
        items = d.get('items') or []
        if rest_day or not items:
            parts.append('<div class="cur-rest-line">休息日 · 不打卡、不断签</div>')
        else:
            parts.append('<ul class="cur-tasks">')
            for it in items:
                parts.append(
                    '<li class="cur-task"><span class="cur-task-dot"></span><div>'
                    + f'<div class="cur-t-label">{esc(it.get("label", ""))}</div>'
                    + (f'<div class="cur-t-sub">{esc(it.get("sub", ""))}</div>' if it.get('sub') else '')
                    + '</div></li>'
                )
            parts.append('</ul>')
        parts.append('</div>')
    parts.append('</div></article>')
    return ''.join(parts)


def render_habits(plan):
    labels = plan.get('habitLabels') or {}
    out = []
    for key in plan.get('habits') or []:
        lab = labels.get(key) or {}
        out.append(
            '<div class="cur-habit">'
            f'<span class="cur-habit-ico">{esc(lab.get("icon", "·"))}</span>'
            '<div>'
            f'<b>{esc(lab.get("name", key))}</b>'
            f'<span>{esc(lab.get("standard", ""))}</span>'
            + ('<span class="cur-auto">完成任务自动打勾</span>' if lab.get('auto') else '')
            + '</div></div>'
        )
    return ''.join(out)


def render_milestones(plan):
    out = []
    for m in plan.get('milestones') or []:
        items = ''.join(f'<li>{esc(t)}</li>' for t in (m.get('items') or []))
        out.append(
            '<div class="cur-ms-card">'
            f'<div class="cur-ms-head">Week {esc(m.get("week", ""))}<span>{esc(m.get("date", ""))}</span></div>'
            f'<ul>{items}</ul>'
            '</div>'
        )
    return ''.join(out)


def render_child(slug, name, grade, avatar, plan):
    holiday = plan.get('holiday') or {}
    weeks = plan.get('weeks') or []
    days = plan.get('days') or []
    total = task_count(days)
    active_days = sum(1 for d in days if not d.get('rest'))
    rest_days = sum(1 for d in days if d.get('rest'))

    parts = [f'<section class="cur-child {slug}" id="cur-{slug}">']
    parts.append('<div class="cur-child-head">')
    parts.append(f'<div class="cur-avatar" aria-hidden="true">{esc(avatar)}</div>')
    parts.append('<div>')
    parts.append(f'<h2>{esc(name)} · {esc(grade)}</h2>')
    parts.append(f'<p class="cur-note">{esc(holiday.get("note", ""))}</p>')
    parts.append('</div>')
    parts.append(
        f'<div class="cur-count"><b>{total}</b><span>项任务 · {active_days} 个学习日 · {rest_days} 个休息日</span></div>'
    )
    parts.append('</div>')

    parts.append('<div class="cur-weeks">')
    for w in weeks:
        parts.append(render_week(plan, w, days))
    parts.append('</div>')

    parts.append('<div class="cur-meta-grid">')
    parts.append('<div class="cur-block"><h3>习惯打卡 · ' + str(len(plan.get('habits') or [])) + ' 项</h3>'
                 f'<div class="cur-habits">{render_habits(plan)}</div></div>')
    parts.append('<div class="cur-block"><h3>阶段里程碑 · ' + str(len(plan.get('milestones') or [])) + ' 个</h3>'
                 f'<div class="cur-ms">{render_milestones(plan)}</div></div>')
    parts.append('</div></section>')
    return ''.join(parts)


def build():
    plans = {}
    for slug, _, _, _ in CHILDREN:
        path = os.path.join(SEED_DIR, f'twp_{slug}_holiday_v2.json')
        with open(path, encoding='utf-8') as f:
            plans[slug] = json.load(f)

    all_days = sum(len(p.get('days') or []) for p in plans.values())
    total_tasks = sum(task_count(p.get('days') or []) for p in plans.values())
    week_count = max(len(p.get('weeks') or []) for p in plans.values())
    rest_days = plans[CHILDREN[0][0]]['holiday'].get('restDays') or []
    rest_text = ' '.join(md(x) for x in rest_days)
    per_child = ' · '.join(
        f'{name} {task_count(plans[slug].get("days") or [])} 项' for slug, name, _, _ in CHILDREN
    )

    hero = [
        '<div class="cur-hero">',
        '<div class="cur-hero-main">',
        '<span class="cur-eyebrow">当前规划 · 原文全景（未改动）</span>',
        '<h2>两个孩子 · 三周 · 20 天的完整安排</h2>',
        '<p>以下内容直接取自现有计划数据 twp_diya_holiday_v2.json 与 twp_jemma_holiday_v2.json，只做全景排布，不增删、不改写任何任务、目标、习惯或里程碑。</p>',
        '</div>',
        '<div class="cur-kpis">',
        f'<div class="cur-kpi"><b>{week_count} 周 · {all_days // max(1, len(CHILDREN))} 天</b><span>2026-12-17 → 2027-01-05</span></div>',
        f'<div class="cur-kpi"><b>{total_tasks} 项任务</b><span>{esc(per_child)}</span></div>',
        f'<div class="cur-kpi"><b>{len(rest_days)} 个休息日</b><span>{esc(rest_text)}</span></div>',
        '<div class="cur-kpi"><b>8 项习惯</b><span>每人 4 项 · 3 个阶段里程碑</span></div>',
        '</div>',
        '</div>',
        '<div class="cur-toolbar">',
        '<span class="cur-jump">跳到：</span>',
        '<a class="cur-chip" href="#cur-diya">Diya 全景</a>',
        '<a class="cur-chip" href="#cur-jemma">Jemma 全景</a>',
        '</div>',
        '<div class="cur-legend">',
        '<span><i class="lg-dot lg-active"></i>学习日任务</span>',
        '<span><i class="lg-dot lg-rest"></i>休息日（不打卡、不断签）</span>',
        '<span><i class="lg-dot lg-goal"></i>周目标 / 里程碑</span>',
        '</div>',
    ]

    body = []
    for slug, name, grade, avatar in CHILDREN:
        body.append(render_child(slug, name, grade, avatar, plans[slug]))

    panorama = ''.join(hero) + ''.join(body)
    with open(TEMPLATE_PATH, encoding='utf-8') as f:
        template = f.read()
    if template.count(PLACEHOLDER) != 1:
        raise SystemExit('template placeholder missing or duplicated: ' + PLACEHOLDER)
    return template.replace(PLACEHOLDER, panorama)


def main():
    out = build()
    check = '--check' in sys.argv
    if check:
        old = ''
        if os.path.exists(OUT_PATH):
            with open(OUT_PATH, encoding='utf-8') as f:
                old = f.read()
        if old != out:
            print('holiday-panorama.html is stale; run: python tools/build_holiday_panorama.py')
            sys.exit(1)
        print('holiday-panorama.html is up to date')
        return
    with open(OUT_PATH, 'w', encoding='utf-8') as f:
        f.write(out)
    print(f'wrote {OUT_PATH} ({len(out.encode("utf-8"))} bytes)')


if __name__ == '__main__':
    main()
