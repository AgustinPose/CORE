#!/usr/bin/env bash
set -euo pipefail
replace=false
if [ "${1:-}" = "--replace" ]; then replace=true; shift; fi
if [ $# -ne 1 ]; then echo "Usage: ./scripts/restore.sh [--replace] core-backup.json|core-export.zip"; exit 1; fi
file=$1
if [ ! -f "$file" ]; then echo "Backup not found: $file"; exit 1; fi
cd "$(dirname "$0")/.."
if [ "$replace" = true ]; then action="REPLACE the current database"; else action="IMPORT notes into the current database (it will not delete it)"; fi
read -r "answer?This will $action. Continue? [y/N] "
if [ "$answer" != "y" ] && [ "$answer" != "Y" ]; then echo "Cancelled."; exit 0; fi
python_bin="${PYTHON_BIN:-python3}"
if [ -x .venv/bin/python ]; then python_bin=.venv/bin/python; fi
"$python_bin" -c 'import json,sys,zipfile; from app import app; p=sys.argv[1]; replace=sys.argv[2]=="true"; raw=zipfile.ZipFile(p).read("core-backup.json") if zipfile.is_zipfile(p) else open(p,"rb").read(); data=json.loads(raw); data["confirm_replace"]=True; c=app.test_client(); r=c.post("/api/restore/json" if replace else "/api/import/json",json=data); print(r.get_json()); raise SystemExit(0 if r.status_code==200 else 1)' "$file" "$replace"
