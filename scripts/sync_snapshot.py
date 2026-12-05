#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
離線快照同步腳本：
從後端資料庫產出最新 db_export.json 與 db_data.js 至 backend/exports/，
並複製至 frontend/public/snapshot/ 供離線展示與靜態打包使用。
"""
import os
import shutil
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(REPO_ROOT, 'backend')
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from dynamic_scheduler import sync_db_exports  # noqa: E402
from paths import DB_PATH, EXPORT_DIR, FRONTEND_DIR  # noqa: E402


def main() -> None:
    sync_db_exports(DB_PATH, export_dir=EXPORT_DIR)
    snapshot_dir = os.path.join(FRONTEND_DIR, 'public', 'snapshot')
    os.makedirs(snapshot_dir, exist_ok=True)
    for fn in ('db_export.json', 'db_data.js'):
        src = os.path.join(EXPORT_DIR, fn)
        dst = os.path.join(snapshot_dir, fn)
        if os.path.isfile(src):
            shutil.copy2(src, dst)
            print(f'Synced {src} -> {dst}')


if __name__ == '__main__':
    main()
