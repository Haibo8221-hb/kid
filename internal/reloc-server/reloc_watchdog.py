#!/usr/bin/env python3
"""Relocation watchdog: detect stale sections, optionally repair, deduplicate alerts."""
import argparse
import datetime as dt
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from reloc_workbench import Workbench, load_env_file

DB = os.environ.get('RELOC_DB', '/www/wwwroot/kid/data/reloc/tasks.db')
DIGEST = os.environ.get('RELOC_DIGEST', '/www/wwwroot/kid/data/reloc/digest_latest.json')


def email_alert(subject, text):
    user = os.environ.get('SMTP_USER', '')
    password = os.environ.get('SMTP_PASS', '')
    target = os.environ.get('RELOC_ALERT_EMAIL', user)
    if not (user and password and target):
        raise RuntimeError('SMTP/RELOC_ALERT_EMAIL not configured')
    msg = EmailMessage()
    msg['From'] = user
    msg['To'] = target
    msg['Subject'] = subject
    msg.set_content(text)
    with smtplib.SMTP_SSL('smtp.qq.com', 465, timeout=30, context=ssl.create_default_context()) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--repair', action='store_true')
    parser.add_argument('--force-alert', action='store_true')
    args = parser.parse_args()
    load_env_file()
    wb = Workbench(DB, DIGEST)
    result = wb.watchdog(repair=args.repair)
    health = result['health']
    con = wb.con()
    try:
        meta = wb.meta(con)
        state = wb.meta(con).get('alert_state', '{}')
        try:
            state = json.loads(state)
        except Exception:
            state = {}
        today = wb.today().isoformat()
        last_date = str(state.get('last_alert_date') or '')
        consecutive = int(state.get('consecutive_days') or 0)
        if result['alert']:
            if last_date != today:
                consecutive = consecutive + 1 if last_date else 1
                text = '⚠️ 迪拜搬迁工作台告警\n状态：%s\n%s\n repaired=%s\n查看：/reloc/' % (
                    health['status'].upper(), '\n'.join(health['reasons'][:5]), result['repaired'])
                # stdout is consumed by Hermes relay or the independent Actions health job.
                if args.force_alert or last_date != today:
                    print(text)
                state['last_alert_date'] = today
                state['consecutive_days'] = consecutive
                state['last_status'] = health['status']
                if consecutive >= 3 and state.get('last_email_date') != today:
                    try:
                        email_alert('迪拜搬迁工作台连续%d天异常' % consecutive, text)
                        state['last_email_date'] = today
                        print('[watchdog] escalation email sent')
                    except Exception as exc:
                        print('[watchdog] escalation email FAILED:', str(exc)[:160])
            else:
                print('[watchdog] alert already sent today; suppressed')
        else:
            if last_date and state.get('last_status') != 'green':
                print('✅ 迪拜搬迁工作台已恢复健康，分段生成正常。')
            state.update({'last_status': 'green', 'consecutive_days': 0})
        wb.meta_set(con, 'alert_state', state)
        con.commit()
    finally:
        con.close()
    print('[watchdog]', json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
