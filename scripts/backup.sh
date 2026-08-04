#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/backups
stamp=$(date +%Y%m%d-%H%M%S)
python3 -c 'from app import app; c=app.test_client(); open("data/backups/core-'"$stamp"'.zip","wb").write(c.get("/api/export/zip").data)'
echo "Backup created: data/backups/core-$stamp.zip"
