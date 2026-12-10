#!/bin/bash
# Hermes daily watchdog relay: stdout is an alert only; healthy runs stay in service logs.
/opt/plan-api/bin/python /root/reloc/reloc_watchdog.py --repair
