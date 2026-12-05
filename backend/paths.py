"""後端工作區統一路徑解析模組。"""
import os

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(BACKEND_DIR)

DATA_DIR = os.environ.get('LOGISTICS_DATA_DIR') or os.path.join(BACKEND_DIR, 'data')
DB_PATH = os.environ.get('LOGISTICS_DB_PATH') or os.path.join(DATA_DIR, 'logistics.db')
EXPORT_DIR = os.environ.get('LOGISTICS_EXPORT_DIR') or os.path.join(BACKEND_DIR, 'exports')
FRONTEND_DIR = os.environ.get('SERVE_FRONTEND_DIR') or os.path.join(REPO_ROOT, 'frontend')
ARCHIVE_DIR = os.path.join(REPO_ROOT, 'archive')


def ensure_export_dir() -> str:
    """確保匯出目錄存在並回傳其絕對路徑。"""
    os.makedirs(EXPORT_DIR, exist_ok=True)
    return EXPORT_DIR


def resolve_data_file(filename: str) -> str:
    """優先自 DATA_DIR 尋找資料檔，其次回退至 BACKEND_DIR / ARCHIVE_DIR。"""
    for base in (DATA_DIR, BACKEND_DIR, ARCHIVE_DIR, REPO_ROOT):
        cand = os.path.join(base, filename)
        if os.path.isfile(cand):
            return cand
    return os.path.join(DATA_DIR, filename)
