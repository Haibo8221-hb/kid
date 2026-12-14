#!/usr/bin/env python3
"""One-shot, backup-first data governance for relocation tasks.db."""
import argparse
import json
import os
from reloc_workbench import Workbench

DB = os.environ.get('RELOC_DB', '/www/wwwroot/kid/data/reloc/tasks.db')
DIGEST = os.environ.get('RELOC_DIGEST', '/www/wwwroot/kid/data/reloc/digest_latest.json')

parser = argparse.ArgumentParser()
parser.add_argument('--apply', action='store_true', help='backup then apply approved phase/duplicate fixes')
args = parser.parse_args()
wb = Workbench(DB, DIGEST)
result = wb.governance_apply() if args.apply else {'ok': True, 'readonly': True, **wb.governance_report()}
print(json.dumps(result, ensure_ascii=False, indent=2))
