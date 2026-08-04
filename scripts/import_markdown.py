#!/usr/bin/env python3
"""Import every Markdown file in a folder tree without deleting existing data."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import app

if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
    raise SystemExit("Usage: python scripts/import_markdown.py /path/to/folder")

folder = Path(sys.argv[1])
files = list(folder.rglob("*.md"))
if not files:
    raise SystemExit("No Markdown files found.")
with app.test_client() as client:
    payload = {"files": [(open(path, "rb"), path.name) for path in files]}
    response = client.post("/api/import/markdown", data=payload, content_type="multipart/form-data")
    print(response.get_json())
    if response.status_code >= 400:
        raise SystemExit(1)
