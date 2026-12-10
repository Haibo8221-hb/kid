#!/bin/bash
# Hermes daily watchdog relay: only alerts/recovery/escalation failures are delivered.
OUT=$(/opt/plan-api/bin/python /root/reloc/reloc_watchdog.py --repair 2>&1)
RC=$?
if [ "$RC" -ne 0 ] && [ "$RC" -ne 2 ]; then
  printf '%s\n' "$OUT"
  exit 0
fi
printf '%s\n' "$OUT" | grep -E '^(⚠️|✅|\[watchdog\] escalation email FAILED)' || true
exit 0
