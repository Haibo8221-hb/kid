#!/usr/bin/env python3
"""Idempotently install the relocation watchdog into the existing Hermes cron file.

This intentionally reuses a working job's origin/delivery settings. It does not
start, stop, upgrade or repair Hermes, and it never sends a test notification.
"""
import argparse
import contextlib
import copy
import datetime as dt
import json
import os
import stat
import tempfile
import uuid

try:
    import fcntl
except ImportError:  # Windows test runner
    fcntl = None
    import msvcrt

JOBS_PATH = '/root/.hermes/cron/jobs.json'
JOB_NAME = 'reloc-watchdog-wechat'
SCRIPT = 'kid_reloc_watchdog.sh'
CRON = '10 6 * * *'


def next_run(now):
    candidate = now.replace(hour=6, minute=10, second=0, microsecond=0)
    if candidate <= now:
        candidate += dt.timedelta(days=1)
    return candidate.isoformat()


def _new_job(template, jobs, now):
    job = copy.deepcopy(template)
    ids = {str(item.get('id')) for item in jobs}
    job_id = uuid.uuid4().hex[:12]
    while job_id in ids:
        job_id = uuid.uuid4().hex[:12]
    job.update({
        'id': job_id,
        'created_at': now.isoformat(),
        'repeat': {'times': None, 'completed': 0},
        'next_run_at': next_run(now),
        'last_run_at': None,
        'last_status': None,
        'last_error': None,
        'last_delivery_error': None,
        'last_delivery_unverified': None,
        'last_failure': None,
        'failure_streak': 0,
        'last_dispatch': None,
        'fire_claim': None,
    })
    return job


@contextlib.contextmanager
def locked(lock):
    if fcntl:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
    else:
        lock.seek(0, os.SEEK_END)
        if not lock.tell():
            lock.write('\0')
            lock.flush()
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
    try:
        yield
    finally:
        if fcntl:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        else:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def install(jobs_path=JOBS_PATH, now=None):
    now = now or dt.datetime.now().astimezone()
    lock_path = os.path.join(os.path.dirname(jobs_path), '.jobs.lock')
    with open(lock_path, 'a+', encoding='utf-8') as lock, locked(lock):
        with open(jobs_path, encoding='utf-8') as fh:
            data = json.load(fh)
        jobs = data.get('jobs')
        if not isinstance(jobs, list):
            raise ValueError('Hermes jobs.json has no jobs array')
        matches = [job for job in jobs if job.get('name') == JOB_NAME]
        if len(matches) > 1:
            raise ValueError('duplicate relocation watchdog jobs; manual review required')
        existing = matches[0] if matches else None
        template = existing or next(
            (job for job in jobs if job.get('name') == 'reloc-daily-wechat' and job.get('origin')),
            None,
        ) or next((job for job in jobs if job.get('name') == 'kid-watchdog' and job.get('origin')), None)
        if not template:
            raise ValueError('no working Hermes WeChat job available as a template')
        job = existing or _new_job(template, jobs, now)
        job.update({
            'name': JOB_NAME,
            'prompt': '',
            'script': SCRIPT,
            'no_agent': True,
            'attach_to_session': True,
            'schedule': {'kind': 'cron', 'expr': CRON, 'display': CRON},
            'schedule_display': CRON,
            'enabled': True,
            'state': 'scheduled',
            'paused_at': None,
            'paused_reason': None,
            'deliver': 'origin',
            'origin': copy.deepcopy(template.get('origin')),
            'failure_deliver': 'local',
        })
        if existing:
            job['next_run_at'] = next_run(now)
            jobs[jobs.index(existing)] = job
            action = 'updated'
        else:
            jobs.append(job)
            action = 'created'
        source_stat = os.stat(jobs_path)
        fd, tmp = tempfile.mkstemp(prefix='.jobs.', suffix='.tmp', dir=os.path.dirname(jobs_path))
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write('\n')
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, stat.S_IMODE(source_stat.st_mode))
            if hasattr(os, 'chown'):
                os.chown(tmp, source_stat.st_uid, source_stat.st_gid)
            os.replace(tmp, jobs_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return {
            'ok': True,
            'action': action,
            'id': job['id'],
            'name': JOB_NAME,
            'schedule': CRON,
            'script': SCRIPT,
            'platform': (job.get('origin') or {}).get('platform'),
            'jobs_count': len(jobs),
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--jobs', default=JOBS_PATH, help=argparse.SUPPRESS)
    args = parser.parse_args()
    print(json.dumps(install(args.jobs), ensure_ascii=False))


if __name__ == '__main__':
    main()
