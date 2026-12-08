#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
半導體廠區跨廠物流戰情室 — HTTP API Server (Multi-Month Hive Edition)
- 支援多月份 REST API (/api/months, demand, roster, calendar, schedule, optimize, export/roster)
- 所有既有 /api/* 端點全面相容 ?month=YYYY-MM 與動態月份推導
- CHK-R02 資安強化：ALLOWED_TABLES 白名單 (400)、commonpath 路徑穿越與敏感資產阻擋 (403)、
  /api/sql_query 唯讀 SELECT 保護 (403)、PUT CORS 支援
"""

import calendar
import datetime as dt
import http.server
import io
import json
import os
import re
import socket
import socketserver
import sqlite3
import threading
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from actual_operations_engine import (
    ALLOWED_PLANS,
    ALLOWED_TABLES,
    DATE_RE,
    PLAN_TO_TABLE,
    TABLE_TO_PLAN,
    YM_RE,
    evaluate_actual_operations,
    get_actual_cars,
    get_actual_fab_analysis,
    get_actual_schedules,
    get_monthly_capacity_trend,
    parse_od_pairs,
)
from demand_importer import (
    DEFAULT_OUTER_QUOTAS,
    STANDARD_FABS,
    import_demand_to_db,
    parse_demand_excel,
    parse_demand_payload,
)
from dynamic_scheduler import (
    CAR_META_BY_ID,
    MAX_CYCLE_BUDGET_HARD,
    SOFT_CYCLE_BUDGET_PLAN3,
    _corridor_rt_cost,
    _fab_base_dwell,
    optimize_month,
    recompute_and_audit,
    sync_db_exports,
)
from export_driver_roster import export_month_roster_bytes
from roster_importer import RosterValidationError, import_roster_to_db, parse_roster_file
from schedule_importer import import_schedule_excel, inherit_month_schedule
from validator import ScheduleValidator, load_month_solver_params, normalize_solver_params

from paths import DB_PATH, EXPORT_DIR, get_serve_frontend_dir, resolve_data_file

PORT = int(os.environ.get('PORT', '5000'))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_SYNC_LOCK = threading.Lock()
_ALLOWED_REPORT_NAMES = {'audit_report', 'audit_report_plan2', 'audit_report_plan3'}
_DEFAULT_ALLOWED_ORIGINS = (
    'http://localhost:5000,http://127.0.0.1:5000,'
    'http://localhost:8080,http://127.0.0.1:8080,'
    'http://localhost:5173,http://127.0.0.1:5173'
)


def _get_allowed_origins() -> List[str]:
    raw = os.environ.get('ALLOWED_ORIGINS', _DEFAULT_ALLOWED_ORIGINS)
    return [o.strip().rstrip('/') for o in raw.split(',') if o.strip()]


def _is_origin_allowed(origin: str) -> bool:
    if not origin:
        return True
    allowed = _get_allowed_origins()
    if '*' in allowed:
        return True
    return origin.strip().rstrip('/') in allowed


def _sync_db_exports_locked() -> None:
    with _SYNC_LOCK:
        sync_db_exports(DB_PATH)


def _async_sync_db_exports() -> None:
    threading.Thread(target=_sync_db_exports_locked, daemon=True).start()

# 靜態檔案資安白名單 (CHK-R02)
_ALLOWED_STATIC_EXTS = {
    '.html', '.js', '.css', '.png', '.jpg', '.jpeg', '.svg',
    '.ico', '.json', '.woff2', '.webp', '.gif', '.map',
}
_BLOCKED_TOP_SEGMENTS = {
    '.git', '.agent', '.agents', '.gemini', 'scratch', 'tests',
    'docs', '__pycache__', '.pytest_cache', '.venv', 'venv',
}
_SQL_WRITE_KEYWORDS_RE = re.compile(
    r'\b(INSERT|UPDATE|DELETE|DROP|ALTER|ATTACH|DETACH|PRAGMA|REPLACE|CREATE|VACUUM|REINDEX|TRUNCATE|GRANT|REVOKE)\b',
    re.IGNORECASE,
)


class BadRequestError(ValueError):
    """HTTP 400 Bad Request 專用例外。"""


def _validate_ym_str(ym: str) -> str:
    if not isinstance(ym, str) or not YM_RE.match(ym):
        raise BadRequestError(f"無效月份格式 (預期 YYYY-MM): {ym!r}")
    return ym


def _validate_table_param(table_name: str, allow_actual: bool = False) -> str:
    if allow_actual and table_name == 'actual':
        return 'actual'
    if table_name not in ALLOWED_TABLES:
        raise BadRequestError(f"不合法的排程資料表名稱: {table_name!r}")
    return table_name


def _validate_plan_param(plan_code: str) -> str:
    if plan_code not in ALLOWED_PLANS:
        raise BadRequestError(f"不合法的方案代碼: {plan_code!r}")
    return plan_code


def _month_exists(conn: sqlite3.Connection, ym: str) -> bool:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monthly_plans'").fetchone():
        return bool(conn.execute("SELECT 1 FROM demand_matrix LIMIT 1").fetchone())
    row = conn.execute("SELECT 1 FROM monthly_plans WHERE year_month = ?", (ym,)).fetchone()
    return row is not None


def _get_baseline_month(conn: sqlite3.Connection) -> str:
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monthly_plans'").fetchone():
        first = conn.execute("SELECT year_month FROM monthly_plans ORDER BY year_month ASC LIMIT 1").fetchone()
        if first:
            return first[0]
    return dt.date.today().strftime('%Y-%m')


def _get_default_month(conn: sqlite3.Connection) -> str:
    cur_ym = dt.date.today().strftime('%Y-%m')
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monthly_plans'").fetchone():
        cur_row = conn.execute("SELECT year_month FROM monthly_plans WHERE year_month=?", (cur_ym,)).fetchone()
        if cur_row:
            return cur_row[0]
        latest = conn.execute("SELECT year_month FROM monthly_plans ORDER BY year_month DESC LIMIT 1").fetchone()
        if latest:
            return latest[0]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='demand_matrix'").fetchone():
        cols = [r[1] for r in conn.execute("PRAGMA table_info(demand_matrix)").fetchall()]
        if 'year_month' in cols:
            row = conn.execute("SELECT MAX(year_month) FROM demand_matrix").fetchone()
            if row and row[0]:
                return row[0]
    return cur_ym


def _resolve_legacy_month(qs: Dict[str, List[str]]) -> Tuple[str, str]:
    """解析既有 /api/* 的 ?month=YYYY-MM 或由 ?date=YYYY-MM-DD 推導，回傳 (ym, date_str)。"""
    raw_month = qs.get('month', [None])[0]
    raw_date = qs.get('date', [None])[0]

    if raw_month:
        ym = _validate_ym_str(raw_month)
    elif raw_date:
        if not DATE_RE.match(raw_date):
            raise BadRequestError(f"無效日期格式 (預期 YYYY-MM-DD): {raw_date!r}")
        ym = raw_date[:7]
    else:
        conn = sqlite3.connect(DB_PATH)
        try:
            ym = _get_default_month(conn)
        finally:
            conn.close()

    if raw_date:
        if not DATE_RE.match(raw_date):
            raise BadRequestError(f"無效日期格式 (預期 YYYY-MM-DD): {raw_date!r}")
        date_str = raw_date
    else:
        date_str = f"{ym}-01"
    return ym, date_str


def _parse_multipart_form_data(content_type: str, body: bytes) -> Tuple[Dict[str, bytes], Dict[str, str], Dict[str, str]]:
    """純標準庫 multipart/form-data 解析器（相容 Python 3.12 ~ 3.14+）。"""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type or '', re.IGNORECASE)
    if not m:
        raise BadRequestError("缺少 multipart boundary")
    boundary = (m.group(1) or m.group(2)).encode('utf-8')
    delim = b'--' + boundary
    parts = body.split(delim)

    files: Dict[str, bytes] = {}
    filenames: Dict[str, str] = {}
    fields: Dict[str, str] = {}

    for part in parts[1:]:
        if part.startswith(b'--'):
            break
        part = part.lstrip(b'\r\n')
        if part.endswith(b'\r\n'):
            part = part[:-2]
        sep_idx = part.find(b'\r\n\r\n')
        if sep_idx == -1:
            continue
        header_bytes = part[:sep_idx]
        payload = part[sep_idx + 4:]
        headers_txt = header_bytes.decode('utf-8', errors='replace')
        nm_m = re.search(r'name="([^"]+)"', headers_txt)
        if not nm_m:
            continue
        field_name = nm_m.group(1)
        fn_m = re.search(r'filename="([^"]*)"', headers_txt)
        if fn_m:
            files[field_name] = payload
            filenames[field_name] = fn_m.group(1)
        else:
            fields[field_name] = payload.decode('utf-8', errors='replace')

    return files, filenames, fields


class LogisticsAPIHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        serve_dir = get_serve_frontend_dir()
        super().__init__(*args, directory=(serve_dir or BASE_DIR), **kwargs)

    def log_message(self, format, *args):
        # 避免高頻測試造成大量終端雜訊，維持精簡輸出
        return

    def end_headers(self):
        origin = (self.headers.get('Origin') or '').strip().rstrip('/')
        allowed = _get_allowed_origins()
        if '*' in allowed and not origin:
            self.send_header('Access-Control-Allow-Origin', '*')
        elif origin and _is_origin_allowed(origin):
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        super().end_headers()

    def _reject_disallowed_origin(self) -> bool:
        origin = (self.headers.get('Origin') or '').strip()
        if origin and not _is_origin_allowed(origin):
            self.send_json({'error': 'Forbidden: origin not allowed'}, status=403)
            return True
        return False

    def do_OPTIONS(self):
        path = urllib.parse.urlparse(self.path).path
        if not path.startswith('/api/'):
            return self.send_json({'error': 'Not found'}, status=404)
        if self._reject_disallowed_origin():
            return
        self.send_response(200)
        self.end_headers()

    def send_json(self, data: Any, status: int = 200):
        raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_bytes(self, raw: bytes, content_type: str, filename: Optional[str] = None, status: int = 200):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        if filename:
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> bytes:
        length = int(self.headers.get('Content-Length', 0))
        if length <= 0:
            return b''
        return self.rfile.read(length)

    def _read_json_body(self) -> Dict[str, Any]:
        raw = self._read_body()
        if not raw:
            return {}
        try:
            obj = json.loads(raw.decode('utf-8'))
            if not isinstance(obj, dict):
                raise BadRequestError("JSON 酬載必須為物件格式")
            return obj
        except json.JSONDecodeError as exc:
            raise BadRequestError(f"無效 JSON 格式: {exc}")

    # ------------------------------------------------------------------
    # Static Asset Security Guard (CHK-R02)
    # ------------------------------------------------------------------
    def _guard_and_serve_static(self, raw_path: str, serve_dir: str):
        decoded = urllib.parse.unquote(raw_path).split('?')[0]
        if '\x00' in decoded or '..' in decoded or '\\' in decoded:
            return self.send_json({'error': 'Forbidden: path traversal blocked'}, status=403)

        rel = decoded.lstrip('/')
        if rel == '':
            rel = 'index.html'

        parts = [p for p in rel.split('/') if p]
        if not parts:
            rel = 'index.html'
            parts = ['index.html']

        # 封鎖隱藏檔與內部目錄
        for seg in parts:
            if seg.startswith('.') or seg.lower() in _BLOCKED_TOP_SEGMENTS:
                return self.send_json({'error': 'Forbidden: protected directory or dotfile'}, status=403)

        base_real = os.path.realpath(serve_dir)
        target_real = os.path.realpath(os.path.join(base_real, *parts))
        try:
            if os.path.commonpath([base_real, target_real]) != base_real:
                return self.send_json({'error': 'Forbidden: path escapes web root'}, status=403)
        except ValueError:
            return self.send_json({'error': 'Forbidden: invalid path'}, status=403)

        _, ext = os.path.splitext(target_real)
        if ext.lower() not in _ALLOWED_STATIC_EXTS:
            return self.send_json({'error': f'Forbidden: file type {ext!r} is not exposed'}, status=403)

        if not os.path.isfile(target_real):
            return self.send_json({'error': 'File not found'}, status=404)

        self.path = '/' + '/'.join(parts)
        return super().do_GET()

    # ------------------------------------------------------------------
    # GET Router
    # ------------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if not path.startswith('/api/'):
            serve_dir = get_serve_frontend_dir()
            if serve_dir is None:
                return self.send_json({'error': 'Not found: API server only serves /api/* endpoints'}, status=404)
            return self._guard_and_serve_static(self.path, serve_dir)

        try:
            # ==== Multi-Month Endpoints ====
            if path == '/api/months':
                return self._handle_get_months()

            m_rep = re.match(r'^/api/reports/([^/]+)$', path)
            if m_rep:
                rep_name = urllib.parse.unquote(m_rep.group(1)).removesuffix('.html')
                if rep_name not in _ALLOWED_REPORT_NAMES:
                    return self.send_json({'error': 'Forbidden: report name not in whitelist'}, status=403)
                raw_ym = (qs.get('month') or qs.get('ym') or [None])[0]
                if raw_ym:
                    ym = _validate_ym_str(raw_ym)
                    rep_map = {
                        'audit_report': ('schedules', 'original'),
                        'audit_report_plan2': ('schedules_plan2', 'plan2'),
                        'audit_report_plan3': ('schedules_plan3', 'plan3'),
                    }
                    tbl, pcode = rep_map[rep_name]
                    with sqlite3.connect(DB_PATH) as _c_def:
                        base_ym = _get_baseline_month(_c_def)
                    strict = (ym != base_ym)
                    val = ScheduleValidator(DB_PATH, table_name=tbl, year_month=ym, plan_code=pcode, strict_loop=strict)
                    try:
                        rep = val.audit()
                        html = val.generate_html_report(rep, output_path=None)
                    finally:
                        val.close()
                    return self.send_bytes(html.encode('utf-8'), 'text/html; charset=utf-8')
                for base_dir in (EXPORT_DIR, BASE_DIR):
                    rep_path = os.path.join(base_dir, f'{rep_name}.html')
                    if os.path.isfile(rep_path):
                        with open(rep_path, 'rb') as rf:
                            return self.send_bytes(rf.read(), 'text/html; charset=utf-8')
                return self.send_json({'error': f'Report not found: {rep_name}'}, status=404)

            if path == '/api/plan_comparison':
                ym, _ = _resolve_legacy_month(qs)
                with sqlite3.connect(DB_PATH) as _c_def:
                    base_ym = _get_baseline_month(_c_def)
                strict = (ym != base_ym)
                out = {'year_month': ym}
                for key, tbl, pcode in (('original', 'schedules', 'original'), ('plan3', 'schedules_plan3', 'plan3')):
                    val = ScheduleValidator(DB_PATH, table_name=tbl, year_month=ym, plan_code=pcode, strict_loop=strict)
                    try:
                        rep = val.audit()
                    finally:
                        val.close()
                    sm = rep.get('summary', {})
                    rules = rep.get('rules', {})
                    over85_cnt = len((rules.get('hard_4_od_utilization') or {}).get('violations', []))
                    conflicts_cnt = len((rules.get('soft_1_dock_headway') or {}).get('warnings', [])) + len((rules.get('soft_1_dock_headway') or {}).get('violations', []))
                    same_dir_cnt = len((rules.get('soft_2_dest_diversity') or {}).get('warnings', [])) + len((rules.get('soft_2_dest_diversity') or {}).get('violations', []))
                    out[key] = {
                        'score': sm.get('overall_score', 0),
                        'verdict_badge': sm.get('verdict_badge', ''),
                        'active_od_cap_24h': sm.get('active_od_cap_24h', 0),
                        'total_demand_24h': sm.get('total_demand_24h', 0),
                        'max_utilization': sm.get('max_utilization', 0),
                        'avg_utilization': sm.get('avg_utilization', 0),
                        'over85_count': over85_cnt,
                        'hard_compliance_rate': sm.get('hard_compliance_rate', 0),
                        'hard_pass_count': sm.get('hard_pass_count', 0),
                        'hard_total_count': sm.get('hard_total_count', 6),
                        'berth_conflicts': conflicts_cnt,
                        'consecutive_same_dir': same_dir_cnt,
                        'total_slack_mins': sm.get('total_slack_mins', 0),
                        'weighted_avg_wait_mins': sm.get('weighted_avg_wait_mins', 0),
                    }
                return self.send_json(out)

            m_route = re.match(r'^/api/months/([^/]+)/(demand|roster|calendar|schedule|stage_trace|export/roster)$', path)
            if m_route:
                ym = _validate_ym_str(urllib.parse.unquote(m_route.group(1)))
                sub = m_route.group(2)
                if sub == 'demand':
                    return self._handle_get_month_demand(ym, qs)
                if sub == 'roster':
                    return self._handle_get_month_roster(ym, qs)
                if sub == 'calendar':
                    return self._handle_get_month_calendar(ym)
                if sub == 'schedule':
                    return self._handle_get_month_schedule(ym, qs)
                if sub == 'stage_trace':
                    return self._handle_get_month_stage_trace(ym)
                if sub == 'export/roster':
                    return self._handle_export_month_roster(ym, qs)

            # ==== Legacy & Month-Aware Endpoints ====
            if path == '/api/cars':
                table = qs.get('table', ['schedules'])[0]
                _validate_table_param(table, allow_actual=True)
                ym, date_str = _resolve_legacy_month(qs)
                if table == 'actual':
                    shift = qs.get('shift', ['all'])[0]
                    return self.send_json(get_actual_cars(DB_PATH, date_str=date_str, shift=shift, year_month=ym))
                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    plate_map = {}
                    mp_r = conn.execute("SELECT plate_map_json FROM monthly_plans WHERE year_month=?", (ym,)).fetchone()
                    if mp_r and mp_r[0]:
                        try:
                            plate_map = json.loads(mp_r[0])
                        except Exception:
                            plate_map = {}
                    rows = []
                    for r in conn.execute("SELECT * FROM cars ORDER BY id").fetchall():
                        d = dict(r)
                        if d['id'] in plate_map:
                            d['plate_no'] = plate_map[d['id']]
                            d['plate'] = plate_map[d['id']]
                        rows.append(d)
                finally:
                    conn.close()
                return self.send_json(rows)

            if path == '/api/fabs':
                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    rows = [dict(r) for r in conn.execute("SELECT * FROM fabs ORDER BY code").fetchall()]
                finally:
                    conn.close()
                return self.send_json(rows)

            if path == '/api/audit':
                table = qs.get('table', ['schedules_plan3'])[0]
                _validate_table_param(table)
                ym, _ = _resolve_legacy_month(qs)
                with sqlite3.connect(DB_PATH) as _c_def:
                    base_ym = _get_baseline_month(_c_def)
                strict = (ym != base_ym)
                val = ScheduleValidator(DB_PATH, table_name=table, year_month=ym, strict_loop=strict)
                try:
                    rep = val.audit()
                finally:
                    val.close()
                return self.send_json(rep)

            if path == '/api/actual_operations':
                base_table = qs.get('base_table', [qs.get('table', ['schedules_plan3'])[0]])[0]
                _validate_table_param(base_table)
                shift = qs.get('shift', ['all'])[0]
                ym, date_str = _resolve_legacy_month(qs)
                return self.send_json(
                    evaluate_actual_operations(DB_PATH, date_str=date_str, shift=shift, table_name=base_table, year_month=ym)
                )

            if path == '/api/schedules':
                table = qs.get('table', ['schedules'])[0]
                _validate_table_param(table, allow_actual=True)
                ym, date_str = _resolve_legacy_month(qs)
                car_id = qs.get('car_id', [None])[0]
                shift = qs.get('shift', [None])[0]
                fab = qs.get('fab', [None])[0]
                mode = qs.get('mode', [None])[0]
                search = qs.get('search', [None])[0]

                if table == 'actual':
                    base_table = qs.get('base_table', ['schedules_plan3'])[0]
                    _validate_table_param(base_table)
                    return self.send_json(
                        get_actual_schedules(
                            DB_PATH, date_str=date_str, shift=shift, car_id=car_id,
                            fab=fab, mode=mode, search=search, base_table=base_table, year_month=ym,
                        )
                    )

                plan_code = TABLE_TO_PLAN[table]
                extra_where = []
                params: List[Any] = []
                if not car_id or car_id == 'ALL':
                    extra_where.append("car_id != 'Car_U'")
                if car_id and car_id != 'ALL':
                    extra_where.append("car_id = ?")
                    params.append(car_id)
                if shift and shift != 'all':
                    extra_where.append("shift = ?")
                    params.append(shift)
                if fab and fab != 'ALL':
                    extra_where.append("fab_code = ?")
                    params.append(fab)
                if mode and mode != 'ALL':
                    extra_where.append("mode LIKE ?")
                    params.append(f"%{mode}%")
                if search:
                    extra_where.append("(cargo_cmd LIKE ? OR sop_details LIKE ? OR station_location LIKE ? OR od_flow LIKE ?)")
                    t_term = f"%{search}%"
                    params.extend([t_term, t_term, t_term, t_term])

                if car_id and car_id != 'ALL':
                    order_by = 'ORDER BY CASE WHEN shift="day" THEN 0 ELSE 1 END, stop_no ASC'
                elif shift == 'night':
                    order_by = 'ORDER BY (arr_min - 1175 + 1440) % 1440 ASC'
                elif shift == 'day':
                    order_by = 'ORDER BY arr_min ASC'
                else:
                    order_by = 'ORDER BY (CASE WHEN shift="day" THEN arr_min WHEN shift="night" AND arr_min >= 455 THEN arr_min ELSE arr_min + 1440 END) ASC'

                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    cnt = conn.execute(
                        "SELECT COUNT(*) FROM plan_schedules WHERE year_month=? AND plan_code=?", (ym, plan_code)
                    ).fetchone()[0]
                    if cnt > 0:
                        w_sql = (" AND " + " AND ".join(extra_where)) if extra_where else ""
                        rows = conn.execute(
                            f"SELECT * FROM plan_schedules WHERE year_month=? AND plan_code=? {w_sql} {order_by}",
                            [ym, plan_code] + params,
                        ).fetchall()
                    else:
                        w_sql = (" WHERE " + " AND ".join(extra_where)) if extra_where else ""
                        rows = conn.execute(
                            f"SELECT * FROM {table} {w_sql} {order_by}", params
                        ).fetchall()
                    return self.send_json([dict(r) for r in rows])
                finally:
                    conn.close()

            if path == '/api/fab_analysis':
                table = qs.get('table', ['schedules'])[0]
                _validate_table_param(table, allow_actual=True)
                ym, date_str = _resolve_legacy_month(qs)
                fab_code = qs.get('fab', ['ALL'])[0]
                shift = qs.get('shift', ['all'])[0]
                if table == 'actual':
                    base_table = qs.get('base_table', ['schedules_plan3'])[0]
                    _validate_table_param(base_table)
                    return self.send_json(
                        get_actual_fab_analysis(
                            DB_PATH, date_str=date_str, fab_code=fab_code, shift=shift,
                            base_table=base_table, year_month=ym,
                        )
                    )
                plan_code = TABLE_TO_PLAN[table]
                extra = ["is_break = 0"]
                params = []
                if fab_code != 'ALL':
                    extra.append("fab_code = ?")
                    params.append(fab_code)
                if shift != 'all':
                    extra.append("shift = ?")
                    params.append(shift)
                if shift == 'day':
                    order_by = 'ORDER BY arr_min ASC'
                elif shift == 'night':
                    order_by = 'ORDER BY (arr_min - 1175 + 1440) % 1440 ASC'
                else:
                    order_by = 'ORDER BY (CASE WHEN shift="day" THEN arr_min WHEN shift="night" AND arr_min >= 455 THEN arr_min ELSE arr_min + 1440 END) ASC'

                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    cnt = conn.execute(
                        "SELECT COUNT(*) FROM plan_schedules WHERE year_month=? AND plan_code=?", (ym, plan_code)
                    ).fetchone()[0]
                    if cnt > 0:
                        rows = conn.execute(
                            f"SELECT * FROM plan_schedules WHERE year_month=? AND plan_code=? AND {' AND '.join(extra)} {order_by}",
                            [ym, plan_code] + params,
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            f"SELECT * FROM {table} WHERE {' AND '.join(extra)} {order_by}", params
                        ).fetchall()
                    visits = [dict(r) for r in rows]
                finally:
                    conn.close()

                last_dep_by_fab: Dict[str, int] = {}
                for v in visits:
                    fc = v['fab_code']
                    if fc in last_dep_by_fab:
                        gap = v['arr_min'] - last_dep_by_fab[fc]
                        if gap < 0:
                            gap += 1440
                        v['headway_mins'] = gap
                    else:
                        v['headway_mins'] = None
                    last_dep_by_fab[fc] = v['arr_min']
                return self.send_json(visits)

            if path == '/api/summary':
                table = qs.get('table', ['schedules'])[0]
                _validate_table_param(table, allow_actual=True)
                ym, date_str = _resolve_legacy_month(qs)
                if table == 'actual':
                    base_table = qs.get('base_table', ['schedules_plan3'])[0]
                    _validate_table_param(base_table)
                    shift = qs.get('shift', ['all'])[0]
                    act_rows = get_actual_schedules(
                        DB_PATH, date_str=date_str, shift=shift, base_table=base_table, year_month=ym
                    )
                    by_car_s: Dict[str, Any] = {}
                    for ar in act_rows:
                        cid = ar['car_id']
                        entry = by_car_s.setdefault(cid, {
                            'car_id': cid, 'car_name': ar['car_name'],
                            'day_cap': 0, 'night_cap': 0, 'total_cap': 0,
                            'active_stops': 0, 'break_stops': 0,
                        })
                        if ar.get('is_break') == 1:
                            entry['break_stops'] += 1
                        else:
                            entry['active_stops'] += 1
                            cap = int(ar.get('capacity_batches') or 0)
                            if str(ar.get('shift', '')).lower() == 'day':
                                entry['day_cap'] += cap
                            else:
                                entry['night_cap'] += cap
                            entry['total_cap'] += cap
                    return self.send_json(sorted(by_car_s.values(), key=lambda x: x['car_id']))
                plan_code = TABLE_TO_PLAN[table]
                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    cnt = conn.execute(
                        "SELECT COUNT(*) FROM plan_schedules WHERE year_month=? AND plan_code=?", (ym, plan_code)
                    ).fetchone()[0]
                    if cnt > 0:
                        rows = conn.execute(
                            """
                            SELECT car_id, car_name,
                                   SUM(CASE WHEN shift='day' AND is_break=0 THEN capacity_batches ELSE 0 END) as day_cap,
                                   SUM(CASE WHEN shift='night' AND is_break=0 THEN capacity_batches ELSE 0 END) as night_cap,
                                   SUM(CASE WHEN is_break=0 THEN capacity_batches ELSE 0 END) as total_cap,
                                   SUM(CASE WHEN is_break=0 THEN 1 ELSE 0 END) as active_stops,
                                   SUM(is_break) as break_stops
                            FROM plan_schedules WHERE year_month=? AND plan_code=? AND car_id != 'Car_U' GROUP BY car_id ORDER BY car_id
                            """,
                            (ym, plan_code),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            f"""
                            SELECT car_id, car_name,
                                   SUM(CASE WHEN shift='day' AND is_break=0 THEN capacity_batches ELSE 0 END) as day_cap,
                                   SUM(CASE WHEN shift='night' AND is_break=0 THEN capacity_batches ELSE 0 END) as night_cap,
                                   SUM(CASE WHEN is_break=0 THEN capacity_batches ELSE 0 END) as total_cap,
                                   SUM(CASE WHEN is_break=0 THEN 1 ELSE 0 END) as active_stops,
                                   SUM(is_break) as break_stops
                            FROM {table} WHERE car_id != 'Car_U' GROUP BY car_id ORDER BY car_id
                            """
                        ).fetchall()
                    return self.send_json([dict(r) for r in rows])
                finally:
                    conn.close()

            if path == '/api/od_matrix':
                table = qs.get('table', ['schedules'])[0]
                _validate_table_param(table, allow_actual=True)
                shift = qs.get('shift', ['all'])[0].lower()
                ym, date_str = _resolve_legacy_month(qs)
                if table == 'actual':
                    base_table = qs.get('base_table', ['schedules_plan3'])[0]
                    _validate_table_param(base_table)
                    eval_res = evaluate_actual_operations(
                        DB_PATH, date_str=date_str, shift=shift, table_name=base_table, year_month=ym
                    )
                    corridors = eval_res.get('corridors', eval_res.get('corridor_results', []))
                    dem_rows = [
                        {
                            'from_fab': c.get('from_fab', ''),
                            'to_fab': c.get('to_fab', ''),
                            'demand_batches': c.get('nominal_demand', c.get('demand', 0)),
                            'capacity': c.get('capacity', 0),
                            'utilization': c.get('utilization', 0.0),
                        }
                        for c in corridors
                    ]
                    return self.send_json({'year_month': ym, 'shift': shift, 'demands': dem_rows, 'matrix': {}})
                plan_code = TABLE_TO_PLAN[table]
                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    cnt = conn.execute(
                        "SELECT COUNT(*) FROM plan_schedules WHERE year_month=? AND plan_code=?", (ym, plan_code)
                    ).fetchone()[0]
                    shift_clause = " AND shift=?" if shift in ('day', 'night') else ""
                    shift_args = [shift] if shift in ('day', 'night') else []
                    src_rows = (
                        conn.execute(
                            f"SELECT * FROM plan_schedules WHERE year_month=? AND plan_code=? AND is_break=0 AND car_id != 'Car_U'{shift_clause}",
                            [ym, plan_code] + shift_args,
                        ).fetchall()
                        if cnt > 0
                        else conn.execute(
                            f"SELECT * FROM {table} WHERE is_break=0 AND car_id != 'Car_U'{shift_clause}",
                            shift_args,
                        ).fetchall()
                    )
                    dem_rows = [
                        dict(r) for r in conn.execute(
                            "SELECT * FROM demand_matrix WHERE year_month=?", (ym,)
                        ).fetchall()
                    ]
                    fabs_meta = {r['code']: dict(r) for r in conn.execute("SELECT * FROM fabs").fetchall()}
                finally:
                    conn.close()

                key_fabs = ['FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S', '嘉晶篤行', '嘉晶創新']
                mat_acc: Dict[str, Dict[str, Any]] = {
                    f1: {f2: {'trips': 0, 'capacity': 0, 'cars': set(), 'dep_events': []} for f2 in key_fabs}
                    for f1 in key_fabs
                }
                cap_map: Dict[Tuple[str, str], int] = {}
                for sr in src_rows:
                    rd = dict(sr)
                    r_shift = rd['shift']
                    dep_min = int(rd['dep_min'])
                    t_tl = dep_min + (1440 if r_shift == 'night' and dep_min < 720 else 0)
                    for orig, dest, b in parse_od_pairs(rd):
                        cap_map[(orig, dest)] = cap_map.get((orig, dest), 0) + b
                        if orig in mat_acc and dest in mat_acc[orig] and orig != dest:
                            mat_acc[orig][dest]['trips'] += 1
                            mat_acc[orig][dest]['capacity'] += b
                            mat_acc[orig][dest]['cars'].add(rd['car_name'])
                            mat_acc[orig][dest]['dep_events'].append({
                                't': t_tl, 'dep_time': rd['dep_time'],
                                'car': rd['car_name'], 'cap': b, 'shift': r_shift,
                            })

                dem_lookup = {(d['from_fab'], d['to_fab']): d for d in dem_rows}
                period_mins = 1440 if shift == 'all' else 720
                res_matrix: Dict[str, Dict[str, Any]] = {}
                for f1 in key_fabs:
                    res_matrix[f1] = {}
                    for f2 in key_fabs:
                        d_info = dem_lookup.get((f1, f2), {})
                        d_24h = d_info.get('demand_batches', 0)
                        d_sh = d_info.get('demand_shift_batches', d_24h // 2)
                        bench = d_24h if shift == 'all' else d_sh
                        cell = mat_acc[f1][f2]
                        events = sorted(cell['dep_events'], key=lambda x: x['t'])
                        t_list = [e['t'] for e in events]
                        hws = [t_list[i] - t_list[i - 1] for i in range(1, len(t_list))]
                        if len(t_list) >= 2 and (t_list[0] + period_mins - t_list[-1]) >= 0:
                            hws.append(t_list[0] + period_mins - t_list[-1])
                        elif len(t_list) == 1:
                            hws = [period_mins]
                        cap_v = cell['capacity']
                        res_matrix[f1][f2] = {
                            'trips': cell['trips'],
                            'capacity': cap_v,
                            'cars': sorted(cell['cars']),
                            'demand': bench,
                            'demand_24h': d_24h,
                            'utilization': round(bench / cap_v * 100, 1) if cap_v > 0 else (0.0 if bench == 0 else 999.0),
                            'avg_headway_mins': round(sum(hws) / len(hws), 1) if hws else 0.0,
                            'avg_wait_mins': round(sum(hws) / len(hws) / 2.0, 1) if hws else 0.0,
                        }
                return self.send_json({
                    'year_month': ym,
                    'shift': shift,
                    'matrix': res_matrix,
                    'demands': dem_rows,
                    'fabs': fabs_meta,
                })

            if path == '/api/car_od_summary':
                car_id = qs.get('car_id', ['ALL'])[0]
                shift = qs.get('shift', ['all'])[0].lower()
                table = qs.get('table', ['schedules'])[0]
                _validate_table_param(table, allow_actual=True)
                ym, date_str = _resolve_legacy_month(qs)

                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    dem_rows = conn.execute(
                        "SELECT from_fab, to_fab, demand_batches, demand_shift_batches FROM demand_matrix WHERE year_month = ?",
                        (ym,),
                    ).fetchall()
                    demand_lookup = {
                        (r['from_fab'], r['to_fab']): {
                            'demand_batches': int(r['demand_batches'] or 0),
                            'demand_shift_batches': int(r['demand_shift_batches'] or (int(r['demand_batches'] or 0) // 2)),
                        }
                        for r in dem_rows
                    }

                    if table == 'actual':
                        base_table = qs.get('base_table', ['schedules_plan3'])[0]
                        _validate_table_param(base_table)
                        rows = get_actual_schedules(
                            DB_PATH, date_str=date_str, shift=shift, base_table=base_table, year_month=ym
                        )
                    else:
                        plan_code = TABLE_TO_PLAN[table]
                        cnt = conn.execute(
                            "SELECT COUNT(*) FROM plan_schedules WHERE year_month=? AND plan_code=?", (ym, plan_code)
                        ).fetchone()[0]
                        if cnt > 0:
                            raw_rows = conn.execute(
                                "SELECT * FROM plan_schedules WHERE year_month=? AND plan_code=? ORDER BY car_id, shift, stop_no",
                                (ym, plan_code),
                            ).fetchall()
                        else:
                            raw_rows = conn.execute(
                                f"SELECT * FROM {table} ORDER BY car_id, shift, stop_no"
                            ).fetchall()
                        rows = [dict(r) for r in raw_rows]
                finally:
                    conn.close()

                rows = [
                    r for r in rows
                    if (car_id == 'ALL' or r.get('car_id') == car_id)
                    and (shift == 'all' or str(r.get('shift', '')).lower() == shift)
                ]
                rows.sort(key=lambda r: (
                    str(r.get('car_id', '')),
                    0 if str(r.get('shift', '')).lower() == 'day' else 1,
                    int(r.get('stop_no') or 0),
                ))

                break_rows = [r for r in rows if int(r.get('is_break') or 0) == 1]
                op_rows = [r for r in rows if int(r.get('is_break') or 0) == 0]
                dep_rows = [r for r in op_rows if int(r.get('capacity_batches') or 0) > 0]
                unload_rows = [r for r in op_rows if int(r.get('capacity_batches') or 0) == 0]

                direct_all = [r for r in op_rows if '專車' in str(r.get('mode') or '')]
                direct_dep = [r for r in dep_rows if '專車' in str(r.get('mode') or '')]
                loop_all = [r for r in op_rows if '專車' not in str(r.get('mode') or '')]
                loop_dep = [r for r in dep_rows if '專車' not in str(r.get('mode') or '')]

                eff_direct_dep = [
                    r for r in dep_rows
                    if ('專車' in str(r.get('mode') or ''))
                    or ('專車' in str(r.get('od_flow') or ''))
                    or ('專車' in str(r.get('cargo_cmd') or ''))
                ]
                eff_direct_ids = {id(r) for r in eff_direct_dep}
                eff_loop_dep = [r for r in dep_rows if id(r) not in eff_direct_ids]

                meal_rows = [
                    r for r in break_rows
                    if r.get('fab_code') == '休息用餐' or ('休息' in str(r.get('mode') or ''))
                ]
                handover_rows = [
                    r for r in break_rows
                    if r.get('fab_code') == '交接整備' or ('交接' in str(r.get('mode') or ''))
                ]

                meal_mins = sum(int(r.get('dwell_mins') or 0) for r in meal_rows)
                handover_mins = sum(int(r.get('dwell_mins') or 0) for r in handover_rows)
                op_dwell_mins = sum(int(r.get('dwell_mins') or 0) for r in op_rows)
                transit_mins = sum(int(r.get('transit_mins') or 0) for r in op_rows)

                direct_cap = sum(int(r.get('capacity_batches') or 0) for r in direct_dep)
                loop_cap = sum(int(r.get('capacity_batches') or 0) for r in loop_dep)
                total_cap = direct_cap + loop_cap

                od_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
                od_flow_records = 0
                for r in dep_rows:
                    pairs = parse_od_pairs(r)
                    for orig, target, cap_each in pairs:
                        od_flow_records += 1
                        key = (orig, target)
                        if key not in od_map:
                            od_map[key] = {
                                'from_fab': orig,
                                'to_fab': target,
                                'trips': 0,
                                'capacity': 0,
                                'modes': set(),
                                'stops_day': [],
                            }
                        od_map[key]['trips'] += 1
                        od_map[key]['capacity'] += int(cap_each)
                        od_map[key]['modes'].add(str(r.get('mode') or ''))
                        if str(r.get('shift', '')).lower() == 'day' or shift != 'all':
                            cname = str(r.get('car_name') or r.get('car_id') or '').replace('Car ', '')
                            tag = (
                                f"{cname}#{r.get('stop_no')} {r.get('dep_time')}({cap_each}批)"
                                if car_id == 'ALL'
                                else f"#{r.get('stop_no')} {r.get('dep_time')}({r.get('mode')}:{cap_each}批)"
                            )
                            od_map[key]['stops_day'].append(tag)

                scale_to_24h = 2 if shift != 'all' else 1
                corridors = []
                for v in sorted(od_map.values(), key=lambda x: (-x['capacity'], x['from_fab'], x['to_fab'])):
                    d_info = demand_lookup.get((v['from_fab'], v['to_fab']), {})
                    d24 = int(d_info.get('demand_batches', 0))
                    d_shift = int(d_info.get('demand_shift_batches', d24 // 2))
                    d_bench = d24 if shift == 'all' else d_shift
                    cap_v = v['capacity']
                    corridors.append({
                        'from_fab': v['from_fab'],
                        'to_fab': v['to_fab'],
                        'modes': sorted(v['modes']),
                        'trips': v['trips'],
                        'capacity': cap_v,
                        'trips_12h': v['trips'] if shift != 'all' else (v['trips'] // 2),
                        'cap_12h': cap_v if shift != 'all' else (cap_v // 2),
                        'trips_24h': v['trips'] * scale_to_24h,
                        'cap_24h': cap_v * scale_to_24h,
                        'car_share_pct': round((cap_v / total_cap) * 1000) / 10 if total_cap > 0 else 0,
                        'demand_bench': d_bench,
                        'demand_24h': d24,
                        'demand_contribution_pct': round((cap_v / d_bench) * 1000) / 10 if d_bench > 0 else 0,
                        'stops_detail': v['stops_day'],
                    })

                return self.send_json({
                    'car_id': car_id,
                    'shift': shift,
                    'year_month': ym,
                    'total_stops': len(rows),
                    'operating_stops': len(op_rows),
                    'departing_stops': len(dep_rows),
                    'unload_only_stops': len(unload_rows),
                    'unload_stops_detail': [
                        f"#{r.get('stop_no')} {r.get('fab_code')} ({r.get('time_range')})"
                        for r in unload_rows
                        if shift != 'all' or str(r.get('shift', '')).lower() == 'day'
                    ],
                    'break_stops': len(break_rows),
                    'direct_mode_stops': len(direct_all),
                    'direct_departing_trips': len(direct_dep),
                    'direct_capacity': direct_cap,
                    'eff_direct_trips': len(eff_direct_dep),
                    'eff_direct_capacity': sum(int(r.get('capacity_batches') or 0) for r in eff_direct_dep),
                    'loop_mode_stops': len(loop_all),
                    'loop_departing_trips': len(loop_dep),
                    'loop_capacity': loop_cap,
                    'eff_loop_trips': len(eff_loop_dep),
                    'eff_loop_capacity': sum(int(r.get('capacity_batches') or 0) for r in eff_loop_dep),
                    'total_capacity': total_cap,
                    'od_flow_records': od_flow_records,
                    'meal_break_stops': len(meal_rows),
                    'meal_break_mins': meal_mins,
                    'meal_break_detail': [
                        f"#{r.get('stop_no')} {r.get('time_range')} ({r.get('dwell_mins')}m)"
                        for r in meal_rows
                        if shift != 'all' or str(r.get('shift', '')).lower() == 'day'
                    ],
                    'handover_stops': len(handover_rows),
                    'handover_mins': handover_mins,
                    'handover_detail': [
                        f"#{r.get('stop_no')} {r.get('time_range')} ({r.get('dwell_mins')}m)"
                        for r in handover_rows
                        if shift != 'all' or str(r.get('shift', '')).lower() == 'day'
                    ],
                    'total_break_mins': meal_mins + handover_mins,
                    'operating_dwell_mins': op_dwell_mins,
                    'transit_mins': transit_mins,
                    'corridors': corridors,
                })

            if path == '/api/export_json':
                table = qs.get('table', ['schedules'])[0]
                _validate_table_param(table)
                ym, _ = _resolve_legacy_month(qs)
                plan_code = TABLE_TO_PLAN[table]
                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    cnt = conn.execute(
                        "SELECT COUNT(*) FROM plan_schedules WHERE year_month=? AND plan_code=?", (ym, plan_code)
                    ).fetchone()[0]
                    rows = (
                        conn.execute(
                            "SELECT * FROM plan_schedules WHERE year_month=? AND plan_code=? ORDER BY car_id, shift, stop_no",
                            (ym, plan_code),
                        ).fetchall()
                        if cnt > 0
                        else conn.execute(f"SELECT * FROM {table} ORDER BY car_id, shift, stop_no").fetchall()
                    )
                    return self.send_json([dict(r) for r in rows])
                finally:
                    conn.close()

            if path == '/api/roster':
                ym, _ = _resolve_legacy_month(qs)
                raw_date = qs.get('date', [None])[0]
                car_id = qs.get('car_id', [None])[0]
                shift = qs.get('shift', [None])[0]
                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    query = "SELECT * FROM driver_roster WHERE year_month = ?"
                    params = [ym]
                    if raw_date:
                        if not DATE_RE.match(raw_date):
                            raise BadRequestError(f"無效日期格式: {raw_date!r}")
                        query += " AND date = ?"
                        params.append(raw_date)
                    if car_id and car_id != 'ALL':
                        query += " AND car_id = ?"
                        params.append(car_id)
                    if shift and shift != 'all':
                        query += " AND lower(shift) = ?"
                        params.append(shift.lower())
                    query += " ORDER BY date, shift, car_id"
                    return self.send_json([dict(r) for r in conn.execute(query, params).fetchall()])
                finally:
                    conn.close()

            if path == '/api/driver_stats':
                ym, _ = _resolve_legacy_month(qs)
                conn = sqlite3.connect(DB_PATH)
                conn.row_factory = sqlite3.Row
                try:
                    rows = conn.execute(
                        """
                        SELECT driver, driver_type, COUNT(*) as total_shifts,
                               SUM(CASE WHEN lower(shift)='day' THEN 1 ELSE 0 END) as day_shifts,
                               SUM(CASE WHEN lower(shift)='night' THEN 1 ELSE 0 END) as night_shifts
                        FROM driver_roster
                        WHERE year_month = ? AND status = '執勤' AND driver IS NOT NULL
                        GROUP BY driver ORDER BY total_shifts DESC
                        """,
                        (ym,),
                    ).fetchall()
                    return self.send_json([dict(r) for r in rows])
                finally:
                    conn.close()

            if path == '/api/monthly_trend':
                base_table = qs.get('base_table', [qs.get('table', ['schedules_plan3'])[0]])[0]
                _validate_table_param(base_table)
                ym, _ = _resolve_legacy_month(qs)
                return self.send_json(get_monthly_capacity_trend(DB_PATH, table_name=base_table, year_month=ym))

            if path == '/api/download_demand_template':
                return self._handle_download_template()

            return self.send_json({'error': 'API route not found'}, status=404)

        except BadRequestError as e:
            return self.send_json({'error': str(e)}, status=400)
        except Exception as e:
            return self.send_json({'error': str(e)}, status=500)

    # ------------------------------------------------------------------
    # PUT Router
    # ------------------------------------------------------------------
    def do_PUT(self):
        if self._reject_disallowed_origin():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            m_route = re.match(r'^/api/months/([^/]+)/(demand|calendar|params)$', path)
            if m_route:
                ym = _validate_ym_str(urllib.parse.unquote(m_route.group(1)))
                sub = m_route.group(2)
                if sub == 'demand':
                    return self._handle_put_month_demand(ym, qs)
                if sub == 'calendar':
                    return self._handle_put_month_calendar(ym)
                if sub == 'params':
                    return self._handle_put_month_params(ym)
            return self.send_json({'error': 'PUT route not found'}, status=404)
        except BadRequestError as e:
            return self.send_json({'error': str(e)}, status=400)
        except RosterValidationError as e:
            return self.send_json({'error': e.message, **e.details}, status=422)
        except ValueError as e:
            return self.send_json({'error': str(e)}, status=422)
        except Exception as e:
            return self.send_json({'error': str(e)}, status=500)

    # ------------------------------------------------------------------
    # POST Router
    # ------------------------------------------------------------------
    def do_POST(self):
        if self._reject_disallowed_origin():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == '/api/months':
                return self._handle_post_months()

            m_route = re.match(r'^/api/months/([^/]+)/(demand|roster|schedule|optimize)$', path)
            if m_route:
                ym = _validate_ym_str(urllib.parse.unquote(m_route.group(1)))
                sub = m_route.group(2)
                if sub == 'demand':
                    return self._handle_post_month_demand(ym, qs)
                if sub == 'roster':
                    return self._handle_post_month_roster(ym, qs)
                if sub == 'schedule':
                    return self._handle_post_month_schedule(ym)
                if sub == 'optimize':
                    return self._handle_post_month_optimize(ym)

            if path == '/api/sql_query':
                return self._handle_sql_query()

            if path == '/api/login':
                body = self._read_json_body()
                return self.send_json({'status': 'success', 'token': 'mock-token', 'user': body.get('username', 'admin')})

            if path == '/api/reload_db':
                sync_db_exports(DB_PATH)
                return self.send_json({'status': 'success', 'message': '已重新同步多月份 JSON / JS 快照'})

            if path == '/api/upload_demand':
                ym, _ = _resolve_legacy_month(qs)
                return self._handle_post_month_demand(ym, qs)

            if path == '/api/reoptimize':
                ym, _ = _resolve_legacy_month(qs)
                body = self._read_json_body()
                table = body.get('table', 'schedules_plan3')
                _validate_table_param(table)
                p_code = TABLE_TO_PLAN[table]
                if p_code == 'original':
                    p_code = 'plan3'
                if body.get('matrix'):
                    raw_dict = {(k.split('->')[0], k.split('->')[1]): int(v) for k, v in body['matrix'].items() if '->' in k}
                    import_demand_to_db(raw_dict, DB_PATH, year_month=ym, source_file='api_reoptimize')
                res = optimize_month(DB_PATH, ym, plan_code=p_code)
                if not res.get('feasible'):
                    return self.send_json(res, status=422)
                return self.send_json(res)

            if path == '/api/reset_demand':
                ym, _ = _resolve_legacy_month(qs)
                xlsx_path = resolve_data_file('Demand_from_to.xlsx')
                parsed_res = parse_demand_excel(xlsx_path)
                import_demand_to_db(parsed_res, DB_PATH, year_month=ym, source_file='Demand_from_to.xlsx')
                res = optimize_month(DB_PATH, ym, plan_code='both')
                return self.send_json(res)

            return self.send_json({'error': 'POST route not found'}, status=404)

        except BadRequestError as e:
            return self.send_json({'error': str(e)}, status=400)
        except RosterValidationError as e:
            return self.send_json({'error': e.message, **e.details}, status=422)
        except ValueError as e:
            return self.send_json({'error': str(e)}, status=400)
        except Exception as e:
            return self.send_json({'error': str(e)}, status=500)

    # ------------------------------------------------------------------
    # Multi-Month Endpoint Handlers
    # ------------------------------------------------------------------
    def _handle_get_months(self):
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            mp_rows = conn.execute("SELECT * FROM monthly_plans ORDER BY year_month").fetchall()
            out = []
            for r in mp_rows:
                ym = r['year_month']
                tot_dem = conn.execute(
                    "SELECT COALESCE(SUM(demand_batches), 0) FROM demand_matrix WHERE year_month=?", (ym,)
                ).fetchone()[0]
                susp_cnt = conn.execute(
                    "SELECT COUNT(*) FROM daily_ops_calendar WHERE year_month=? AND ops_mode='planned_suspend'", (ym,)
                ).fetchone()[0]
                snap = conn.execute(
                    "SELECT overall_score, verdict, hard_pass_count FROM audit_snapshots WHERE year_month=? AND plan_code=? ORDER BY id DESC LIMIT 1",
                    (ym, r['active_plan'] or 'plan3'),
                ).fetchone()
                try:
                    pmap = json.loads(r['plate_map_json'] or '{}')
                except Exception:
                    pmap = {}
                out.append({
                    'year_month': ym,
                    'days_in_month': r['days_in_month'],
                    'status': r['status'],
                    'active_plan': r['active_plan'],
                    'lot_size': r['lot_size'],
                    'plate_map': pmap,
                    'total_demand_24h': int(tot_dem),
                    'planned_suspend_days': int(susp_cnt),
                    'latest_score': snap['overall_score'] if snap else None,
                    'hard_pass_count': snap['hard_pass_count'] if snap else None,
                    'verdict': snap['verdict'] if snap else None,
                    'notes': r['notes'] or '',
                    'solver_params': load_month_solver_params(conn, ym),
                })
            return self.send_json({'months': out, 'default_month': _get_default_month(conn)})
        finally:
            conn.close()

    def _handle_post_months(self):
        body = self._read_json_body()
        ym = _validate_ym_str(str(body.get('year_month', '')).strip())
        clone_from = body.get('clone_from')
        if clone_from is not None:
            clone_from = _validate_ym_str(str(clone_from).strip())
        notes = str(body.get('notes', '') or '')

        year, month = map(int, ym.split('-'))
        days_in_month = calendar.monthrange(year, month)[1]
        dates = [f"{ym}-{d:02d}" for d in range(1, days_in_month + 1)]

        conn = sqlite3.connect(DB_PATH, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            if _month_exists(conn, ym):
                raise BadRequestError(f"月份 {ym} 已存在，不可重複建檔")

            plate_map_json = json.dumps({
                'Car_A': 'KPC-6593', 'Car_B': 'KPC-6586', 'Car_C': 'KPC-6588',
                'Car_D': 'KPA-7309', 'Car_E': 'KPC-6131', 'Car_U': 'RGE-2107',
            }, ensure_ascii=False)
            lot_size = int(body.get('lot_size', 22))
            src_dem = []
            src_raw = None

            if clone_from:
                src_mp = conn.execute("SELECT * FROM monthly_plans WHERE year_month=?", (clone_from,)).fetchone()
                if src_mp is None:
                    return self.send_json({'error': f'來源月份 {clone_from} 不存在'}, status=404)
                plate_map_json = src_mp['plate_map_json'] or plate_map_json
                lot_size = src_mp['lot_size'] or lot_size
                src_dem = conn.execute(
                    "SELECT from_fab, to_fab, demand_batches, demand_shift_batches FROM demand_matrix WHERE year_month=?",
                    (clone_from,),
                ).fetchall()
                src_raw = conn.execute(
                    "SELECT * FROM demand_raw_inputs WHERE year_month=?", (clone_from,)
                ).fetchone()

            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO monthly_plans
                    (year_month, days_in_month, status, active_plan, lot_size, plate_map_json, notes, created_at, updated_at)
                    VALUES (?, ?, 'draft', 'plan3', ?, ?, ?, datetime('now'), datetime('now'))
                    """,
                    (ym, days_in_month, lot_size, plate_map_json, notes),
                )
                conn.executemany(
                    "INSERT INTO daily_ops_calendar (year_month, date, ops_mode, note, updated_at) VALUES (?, ?, 'normal', '', datetime('now'))",
                    [(ym, d) for d in dates],
                )
                if src_dem:
                    conn.executemany(
                        "INSERT INTO demand_matrix (year_month, from_fab, to_fab, demand_batches, demand_shift_batches) VALUES (?, ?, ?, ?, ?)",
                        [(ym, r['from_fab'], r['to_fab'], r['demand_batches'], r['demand_shift_batches']) for r in src_dem],
                    )
                if src_raw:
                    conn.execute(
                        """
                        INSERT INTO demand_raw_inputs
                        (year_month, input_format, lot_size, raw_matrix_json, outer_quotas_json, total_raw_lots, total_24h_batches, source_file, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                        """,
                        (
                            ym, src_raw['input_format'], src_raw['lot_size'],
                            src_raw['raw_matrix_json'], src_raw['outer_quotas_json'],
                            src_raw['total_raw_lots'], src_raw['total_24h_batches'],
                            f"cloned_from_{clone_from}",
                        ),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

        _async_sync_db_exports()
        return self.send_json(
            {
                'status': 'created',
                'year_month': ym,
                'days_in_month': days_in_month,
                'cloned_from': clone_from,
                'total_demand_24h': sum(r['demand_batches'] for r in src_dem) if src_dem else 0,
            },
            status=201,
        )

    def _handle_get_month_demand(self, ym: str, qs: Dict[str, List[str]]):
        fmt = qs.get('format', ['matrix'])[0].lower()
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
            dem_rows = [
                dict(r) for r in conn.execute(
                    "SELECT from_fab, to_fab, demand_batches, demand_shift_batches FROM demand_matrix WHERE year_month=? ORDER BY demand_batches DESC",
                    (ym,),
                ).fetchall()
            ]
            raw_row = conn.execute("SELECT * FROM demand_raw_inputs WHERE year_month=?", (ym,)).fetchone()
            fabs = [dict(r) for r in conn.execute("SELECT * FROM fabs ORDER BY code").fetchall()]
        finally:
            conn.close()

        total_24h = sum(r['demand_batches'] for r in dem_rows)
        matrix_nested: Dict[str, Dict[str, int]] = {f: {t: 0 for t in STANDARD_FABS} for f in STANDARD_FABS}
        for r in dem_rows:
            if r['from_fab'] in matrix_nested and r['to_fab'] in matrix_nested[r['from_fab']]:
                matrix_nested[r['from_fab']][r['to_fab']] = int(r['demand_batches'])

        if raw_row:
            input_format = raw_row['input_format']
            lot_size = raw_row['lot_size']
            raw_matrix = json.loads(raw_row['raw_matrix_json'] or '{}')
            outer_quotas = json.loads(raw_row['outer_quotas_json'] or '{}')
            total_raw_lots = raw_row['total_raw_lots']
        else:
            input_format = 'format1_7x7'
            lot_size = 22
            raw_matrix = {'fabs': list(STANDARD_FABS), 'matrix': matrix_nested}
            outer_quotas = {
                '嘉晶篤行': matrix_nested.get('FAB8E', {}).get('嘉晶篤行', 0),
                '嘉晶創新': matrix_nested.get('FAB8E', {}).get('嘉晶創新', 0),
            }
            total_raw_lots = total_24h

        payload: Dict[str, Any] = {
            'year_month': ym,
            'input_format': input_format,
            'lot_size': lot_size,
            'raw_matrix': raw_matrix,
            'outer_quotas': outer_quotas,
            'total_raw_lots': total_raw_lots,
            'total_24h_batches': total_24h,
            'total_demand_24h': total_24h,
        }
        if fmt != 'raw':
            payload['corridors'] = dem_rows
            payload['matrix'] = matrix_nested
            payload['fabs'] = fabs
        return self.send_json(payload)

    def _handle_post_month_demand(self, ym: str, qs: Dict[str, List[str]]):
        conn = sqlite3.connect(DB_PATH)
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
        finally:
            conn.close()

        ctype = self.headers.get('Content-Type', '')
        raw_body = self._read_body()
        dry_run = qs.get('dry_run', ['false'])[0].lower() in ('1', 'true', 'yes')
        src_name = 'api_upload'

        if 'multipart/form-data' in ctype.lower():
            files, filenames, fields = _parse_multipart_form_data(ctype, raw_body)
            if 'dry_run' in fields:
                dry_run = fields['dry_run'].lower() in ('1', 'true', 'yes')
            fbytes = files.get('file') or (next(iter(files.values()), None))
            if not fbytes:
                raise BadRequestError("未上傳需求 Excel 檔案 (file 欄位為空)")
            src_name = filenames.get('file') or 'uploaded_demand.xlsx'
            parsed = parse_demand_excel(fbytes)
        else:
            obj = json.loads(raw_body.decode('utf-8')) if raw_body else {}
            if 'dry_run' in obj:
                dry_run = bool(obj['dry_run'])
            parsed = parse_demand_payload(obj)

        res = import_demand_to_db(parsed, DB_PATH, year_month=ym, source_file=src_name, dry_run=dry_run)
        if not dry_run:
            sync_db_exports(DB_PATH)
        return self.send_json(res)

    def _handle_put_month_demand(self, ym: str, qs: Dict[str, List[str]]):
        conn = sqlite3.connect(DB_PATH)
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
        finally:
            conn.close()

        body = self._read_json_body()
        dry_run = bool(body.get('dry_run', False)) or (qs.get('dry_run', ['false'])[0].lower() in ('1', 'true', 'yes'))
        parsed = parse_demand_payload(body)
        res = import_demand_to_db(parsed, DB_PATH, year_month=ym, source_file='ui_inline_edit', dry_run=dry_run)

        if not dry_run:
            wconn = sqlite3.connect(DB_PATH, isolation_level=None)
            try:
                wconn.execute("BEGIN IMMEDIATE")
                wconn.execute(
                    """
                    INSERT INTO audit_snapshots (year_month, plan_code, audit_type, overall_score, verdict, hard_pass_count, details_json, created_at)
                    VALUES (?, 'plan3', 'demand_edit', 0.0, 'PENDING_REOPTIMIZE', 0, ?, datetime('now'))
                    """,
                    (ym, json.dumps({'total_24h_batches': res['total_24h_batches'], 'diff': res['diff']}, ensure_ascii=False)),
                )
                wconn.execute("COMMIT")
            finally:
                wconn.close()
            sync_db_exports(DB_PATH)

        return self.send_json(res)

    def _handle_get_month_roster(self, ym: str, qs: Dict[str, List[str]]):
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
            all_rows = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM driver_roster WHERE year_month=? ORDER BY date, shift, car_id", (ym,)
                ).fetchall()
            ]
        finally:
            conn.close()

        from actual_operations_engine import _resolve_plate_map
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            plate_map = _resolve_plate_map(conn, ym)
        finally:
            conn.close()

        # 使用 roster_importer 同一統計邏輯（不阻斷，僅統計）
        from roster_importer import EXPLICIT_NO_DRIVER
        driver_dates: Dict[str, set] = {}
        driver_agg: Dict[str, Dict[str, Any]] = {}
        car_u_days: set = set()
        car_u_day = 0
        car_u_night = 0
        no_drv_cnt = 0

        for r in all_rows:
            if r.get('driver') in EXPLICIT_NO_DRIVER:
                no_drv_cnt += 1
            if r.get('status') == '執勤' and r.get('driver'):
                drv = r['driver']
                driver_dates.setdefault(drv, set()).add(r['date'])
                m = driver_agg.setdefault(drv, {'driver': drv, 'driver_type': r.get('driver_type', '聯倉'), 'total_shifts': 0, 'day_shifts': 0, 'night_shifts': 0})
                m['total_shifts'] += 1
                if str(r['shift']).lower() == 'day':
                    m['day_shifts'] += 1
                else:
                    m['night_shifts'] += 1
                if r['car_id'] == 'Car_U':
                    car_u_days.add(r['date'])
                    if str(r['shift']).lower() == 'day':
                        car_u_day += 1
                    else:
                        car_u_night += 1

        streak_warnings = []
        driver_stats = []
        for drv, ds_set in sorted(driver_dates.items()):
            sorted_ds = sorted(ds_set)
            runs: List[List[str]] = []
            cur: List[str] = []
            for ds in sorted_ds:
                if not cur or (dt.date.fromisoformat(ds) - dt.date.fromisoformat(cur[-1])).days == 1:
                    cur.append(ds)
                else:
                    runs.append(cur)
                    cur = [ds]
            if cur:
                runs.append(cur)
            max_st = max((len(rn) for rn in runs), default=0)
            has_w = False
            for rn in runs:
                if len(rn) >= 7:
                    has_w = True
                    streak_warnings.append({
                        'driver': drv, 'days': len(rn), 'streak_days': len(rn),
                        'start_date': rn[0], 'end_date': rn[-1],
                        'severity': 'warning',
                        'message': f"{drv} 連續出勤 {len(rn)} 天 ({rn[0]} ～ {rn[-1]})",
                    })
            st_item = dict(driver_agg[drv])
            st_item['max_streak'] = max_st
            st_item['streak_warning'] = has_w
            driver_stats.append(st_item)

        driver_stats.sort(key=lambda x: (-x['total_shifts'], x['driver']))

        filter_date = qs.get('date', [None])[0]
        rows_out = all_rows
        if filter_date:
            if not DATE_RE.match(filter_date):
                raise BadRequestError(f"無效日期格式: {filter_date!r}")
            rows_out = [r for r in all_rows if r['date'] == filter_date]

        return self.send_json({
            'year_month': ym,
            'total_rows': len(all_rows),
            'rows': rows_out,
            'plate_map': plate_map,
            'streak_warnings': streak_warnings,
            'warnings': streak_warnings,
            'no_driver_count': no_drv_cnt,
            'car_u_shifts': car_u_day + car_u_night,
            'car_u_summary': {
                'active_days': len(car_u_days),
                'active_shifts': car_u_day + car_u_night,
                'day_shifts': car_u_day,
                'night_shifts': car_u_night,
            },
            'driver_stats': driver_stats,
        })

    def _handle_post_month_roster(self, ym: str, qs: Dict[str, List[str]]):
        conn = sqlite3.connect(DB_PATH)
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
        finally:
            conn.close()

        ctype = self.headers.get('Content-Type', '')
        if 'multipart/form-data' not in ctype.lower():
            raise BadRequestError("請使用 multipart/form-data 上傳班表 Excel / CSV 檔案")

        raw_body = self._read_body()
        files, filenames, fields = _parse_multipart_form_data(ctype, raw_body)
        fbytes = files.get('file') or (next(iter(files.values()), None))
        if not fbytes:
            raise BadRequestError("未提供班表檔案 (file 欄位為空)")
        fname = filenames.get('file') or 'roster.xlsx'
        dry_run = (
            fields.get('dry_run', '').lower() in ('1', 'true', 'yes')
            or qs.get('dry_run', ['false'])[0].lower() in ('1', 'true', 'yes')
        )

        parsed = parse_roster_file(fbytes, ym, filename=fname)
        res = import_roster_to_db(parsed, DB_PATH, dry_run=dry_run)
        if not dry_run:
            sync_db_exports(DB_PATH)
        return self.send_json(res)

    def _handle_get_month_calendar(self, ym: str):
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
            rows = [
                dict(r) for r in conn.execute(
                    "SELECT date, ops_mode, note, updated_at FROM daily_ops_calendar WHERE year_month=? ORDER BY date",
                    (ym,),
                ).fetchall()
            ]
        finally:
            conn.close()

        return self.send_json({
            'year_month': ym,
            'days': rows,
            'planned_suspend_dates': [r['date'] for r in rows if r['ops_mode'] == 'planned_suspend'],
            'normal_dates': [r['date'] for r in rows if r['ops_mode'] != 'planned_suspend'],
        })

    def _handle_put_month_calendar(self, ym: str):
        conn = sqlite3.connect(DB_PATH, isolation_level=None)
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)

            body = self._read_json_body()
            date_str = str(body.get('date', '') or '').strip()
            ops_mode = str(body.get('ops_mode', '') or '').strip()
            note = str(body.get('note', '') or '')

            if not DATE_RE.match(date_str) or not date_str.startswith(f"{ym}-"):
                raise BadRequestError(f"日期 {date_str!r} 不屬於目標月份 {ym}")
            try:
                dt.date.fromisoformat(date_str)
            except ValueError as exc:
                raise BadRequestError(f"日期 {date_str!r} 無效: {exc}")
            if ops_mode not in ('normal', 'planned_suspend'):
                raise BadRequestError(f"無效 ops_mode: {ops_mode!r}（僅允許 normal 或 planned_suspend）")

            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO daily_ops_calendar (year_month, date, ops_mode, note, updated_at)
                    VALUES (?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(year_month, date) DO UPDATE SET
                        ops_mode = excluded.ops_mode,
                        note = excluded.note,
                        updated_at = excluded.updated_at
                    """,
                    (ym, date_str, ops_mode, note),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

        import threading
        _async_sync_db_exports()
        return self.send_json({
            'status': 'success',
            'year_month': ym,
            'date': date_str,
            'ops_mode': ops_mode,
            'note': note,
        })

    def _handle_get_month_schedule(self, ym: str, qs: Dict[str, List[str]]):
        plan_code = _validate_plan_param(qs.get('plan', ['plan3'])[0])
        car_id = qs.get('car_id', [None])[0]
        shift = qs.get('shift', [None])[0]

        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)

            sql = "SELECT * FROM plan_schedules WHERE year_month=? AND plan_code=?"
            args: List[Any] = [ym, plan_code]
            if car_id and car_id != 'ALL':
                sql += " AND car_id=?"
                args.append(car_id)
            if shift and shift != 'all':
                sql += " AND shift=?"
                args.append(shift.lower())
            sql += " ORDER BY car_id, shift, stop_no"
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
            if not rows and plan_code == 'original':
                fb_sql = "SELECT * FROM schedules WHERE 1=1"
                fb_args: List[Any] = []
                if car_id and car_id != 'ALL':
                    fb_sql += " AND car_id=?"
                    fb_args.append(car_id)
                if shift and shift != 'all':
                    fb_sql += " AND shift=?"
                    fb_args.append(shift.lower())
                fb_sql += " ORDER BY car_id, shift, stop_no"
                rows = [dict(r) for r in conn.execute(fb_sql, fb_args).fetchall()]
        finally:
            conn.close()

        return self.send_json({
            'year_month': ym,
            'plan_code': plan_code,
            'count': len(rows),
            'rows': rows,
        })

    def _handle_get_month_stage_trace(self, ym: str):
        import math
        from validator import norm_fab
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
            params = load_month_solver_params(conn, ym)
            dem_rows = conn.execute(
                "SELECT from_fab, to_fab, demand_batches FROM demand_matrix WHERE year_month=? AND demand_batches > 0",
                (ym,),
            ).fetchall()
            sched_rows = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM plan_schedules WHERE year_month=? AND plan_code='plan3' ORDER BY shift, car_id, stop_no",
                    (ym,),
                ).fetchall()
            ]
        finally:
            conn.close()

        preload = bool(params.get('preload_break_mode', False))
        hard_budget = MAX_CYCLE_BUDGET_HARD + (30 if preload else 0)
        has_custom = (
            params.get('inner_dwell_mode') == 'comfort_25'
            or any(int(v) >= 20 for v in (params.get('dwell_by_fab') or {}).values())
        )
        soft_budget = (hard_budget - 25) if has_custom else (SOFT_CYCLE_BUDGET_PLAN3 + (30 if preload else 0))

        corridors = {}
        raw_total = 0
        for r in dem_rows:
            raw_total += int(r['demand_batches'])
            u, v = norm_fab(r['from_fab']), norm_fab(r['to_fab'])
            if u and v and u != v:
                k = tuple(sorted((u, v)))
                corridors[k] = max(corridors.get(k, 0), int(r['demand_batches']))

        scale_ratio = params['demand_scale_pct'] / 100.0
        util_ratio = params['max_util_pct'] / 100.0
        dwell_map = params.get('dwell_by_fab') or {}
        inner_mode = params.get('inner_dwell_mode', 'compact_15')

        stage1a = []
        tot_k_day = tot_k_night = 0
        for (u, v), raw_d in sorted(corridors.items(), key=lambda kv: (-kv[1], kv[0])):
            eff_d = max(1, math.ceil(raw_d * scale_ratio)) if params['demand_scale_pct'] < 100.0 else raw_d
            k_tot = max(2, math.ceil(eff_d / (util_ratio * 48.0)))
            if k_tot % 2 == 1:
                k_tot += 1
            k_d = k_tot // 2
            tot_k_day += k_d
            tot_k_night += k_d
            rt_cost = _corridor_rt_cost(u, v, inner_mode, dwell_map)
            stage1a.append({
                'from_fab': u, 'to_fab': v,
                'raw_demand': raw_d, 'scaled_demand': eff_d,
                'rt_cost': rt_cost, 'k_day': k_d, 'k_night': k_d, 'k_total': k_tot,
            })

        fleet_ids = ['Car_A', 'Car_B', 'Car_C', 'Car_D', 'Car_E'] + (['Car_U'] if params.get('include_car_u') else [])
        stage1b = []
        stage2 = []
        for shift in ('day', 'night'):
            for cid in fleet_ids:
                c_rows = [r for r in sched_rows if r['shift'] == shift and r['car_id'] == cid]
                if not c_rows:
                    continue
                ops = [r for r in c_rows if r['is_break'] == 0]
                cargo = [r for r in ops if r['capacity_batches'] > 0]
                terms = [r for r in ops if r['mode'] == '終點站']
                brks = [r for r in c_rows if r['is_break'] == 1]
                cap = sum(int(r['capacity_batches']) for r in cargo)
                base_dwell_sum = sum(
                    _fab_base_dwell(r['fab_code'], inner_mode, dwell_map) if r['mode'] != '終點站' else 15
                    for r in ops
                )
                transit_sum = sum(int(r['transit_mins'] or 0) for r in c_rows)
                term_deduct = 0 if preload else (15 * len(terms))
                s1_used = max(0, base_dwell_sum + transit_sum - term_deduct)
                stage1b.append({
                    'shift': shift, 'car_id': cid,
                    'ops_stops': len(ops), 'cargo_stops': len(cargo), 'capacity_24h_part': cap,
                    'base_mins': s1_used, 'hard_budget': hard_budget,
                    'util_pct': round(s1_used / hard_budget * 100.0, 1) if hard_budget else 0,
                })
                actual_cargo_dwell = sum(int(r['dwell_mins']) for r in cargo)
                base_cargo_dwell = sum(_fab_base_dwell(r['fab_code'], inner_mode, dwell_map) for r in cargo)
                stage2.append({
                    'shift': shift, 'car_id': cid,
                    'window': f"{c_rows[0]['arr_time']}~{c_rows[-1]['dep_time']}",
                    'total_stops': len(c_rows),
                    'bump_mins': max(0, actual_cargo_dwell - base_cargo_dwell),
                    'terminal_dwells': [int(r['dwell_mins']) for r in terms],
                    'break_windows': [f"{r['arr_time']}~{r['dep_time']}" for r in brks],
                })

        with sqlite3.connect(DB_PATH) as _c_def:
            base_ym = _get_baseline_month(_c_def)
        val = ScheduleValidator(DB_PATH, table_name='schedules_plan3', year_month=ym, plan_code='plan3', strict_loop=(ym != base_ym))
        try:
            rep = val.audit()
        finally:
            val.close()
        sm = rep.get('summary', {})
        r_s1 = (rep.get('rules') or {}).get('soft_1_dock_headway') or {}
        r_s2 = (rep.get('rules') or {}).get('soft_2_dest_diversity') or {}

        return self.send_json({
            'year_month': ym,
            'stage0': {
                'raw_demand_24h': raw_total,
                'hard_budget': hard_budget,
                'soft_budget': soft_budget,
                'solver_params': params,
            },
            'stage1a': {
                'corridors': stage1a,
                'total_k_day': tot_k_day,
                'total_k_night': tot_k_night,
                'total_k_24h': tot_k_day + tot_k_night,
            },
            'stage1b': stage1b,
            'stage2': stage2,
            'stage3': {
                'overall_score': sm.get('overall_score', 0),
                'verdict_badge': sm.get('verdict_badge', ''),
                'hard_pass_count': sm.get('hard_pass_count', 0),
                'hard_total_count': sm.get('hard_total_count', 6),
                'soft_1_conflicts': r_s1.get('warnings_count', 0),
                'soft_2_warnings': r_s2.get('warnings_count', 0),
                'active_od_cap_24h': sm.get('active_od_cap_24h', 0),
                'max_utilization': sm.get('max_utilization', 0),
                'avg_utilization': sm.get('avg_utilization', 0),
                'total_slack_mins': sm.get('total_slack_mins', 0),
                'weighted_avg_wait_mins': sm.get('weighted_avg_wait_mins', 0),
            },
        })

    def _handle_post_month_schedule(self, ym: str):
        conn = sqlite3.connect(DB_PATH)
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
        finally:
            conn.close()

        ctype = self.headers.get('Content-Type', '')
        if 'multipart/form-data' in ctype.lower():
            files, _, fields = _parse_multipart_form_data(ctype, self._read_body())
            fbytes = files.get('file') or (next(iter(files.values()), None))
            if not fbytes:
                raise BadRequestError("未提供排程 Excel 檔案")
            plan_code = _validate_plan_param(fields.get('plan_code', 'plan3'))
            res = import_schedule_excel(fbytes, DB_PATH, ym, plan_code=plan_code)
        else:
            body = self._read_json_body()
            plan_code = _validate_plan_param(str(body.get('plan_code', 'plan3')))
            with sqlite3.connect(DB_PATH) as _c_def:
                fallback_ym = _get_default_month(_c_def)
            inherit_from = _validate_ym_str(str(body.get('inherit_from') or fallback_ym))
            res = inherit_month_schedule(DB_PATH, ym, source_month=inherit_from, plan_code=plan_code)

        sync_db_exports(DB_PATH)
        return self.send_json(res)

    def _ensure_solver_params_column(self, conn: sqlite3.Connection) -> None:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(monthly_plans)").fetchall()]
        if 'solver_params_json' not in cols:
            conn.execute("ALTER TABLE monthly_plans ADD COLUMN solver_params_json TEXT")

    def _handle_put_month_params(self, ym: str):
        body = self._read_json_body()
        params = normalize_solver_params(body.get('solver_params', body))
        conn = sqlite3.connect(DB_PATH, isolation_level=None)
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
            self._ensure_solver_params_column(conn)
            conn.execute(
                "UPDATE monthly_plans SET solver_params_json = ?, updated_at = datetime('now') WHERE year_month = ?",
                (json.dumps(params, ensure_ascii=False), ym),
            )
        finally:
            conn.close()
        return self.send_json({'status': 'success', 'year_month': ym, 'solver_params': params})

    def _handle_post_month_optimize(self, ym: str):
        body = self._read_json_body()
        plan_code = str(body.get('plan_code', 'both')).strip()
        if plan_code not in ('plan2', 'plan3', 'both'):
            raise BadRequestError(f"不合法的求解方案參數: {plan_code!r}")

        raw_params = body.get('solver_params')
        conn = sqlite3.connect(DB_PATH, isolation_level=None)
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
            self._ensure_solver_params_column(conn)
            if raw_params is not None:
                eff_params = normalize_solver_params(raw_params)
                conn.execute(
                    "UPDATE monthly_plans SET solver_params_json = ?, updated_at = datetime('now') WHERE year_month = ?",
                    (json.dumps(eff_params, ensure_ascii=False), ym),
                )
            else:
                eff_params = load_month_solver_params(conn, ym)
        finally:
            conn.close()

        res = optimize_month(DB_PATH, year_month=ym, plan_code=plan_code, solver_params=eff_params)
        if not res.get('feasible'):
            return self.send_json(res, status=422)
        return self.send_json(res)

    def _handle_export_month_roster(self, ym: str, qs: Dict[str, List[str]]):
        conn = sqlite3.connect(DB_PATH)
        try:
            if not _month_exists(conn, ym):
                return self.send_json({'error': f'月份 {ym} 不存在'}, status=404)
        finally:
            conn.close()

        fmt = qs.get('format', ['xlsx'])[0].strip().lower()
        if fmt not in ('json', 'csv', 'xlsx'):
            raise BadRequestError(f"不支援的匯出格式: {fmt!r}")

        data = export_month_roster_bytes(DB_PATH, ym, fmt=fmt)
        ct_map = {
            'json': 'application/json; charset=utf-8',
            'csv': 'text/csv; charset=utf-8',
            'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        }
        return self.send_bytes(data, ct_map[fmt], filename=f"driver_roster_{ym.replace('-', '')}.{fmt}")

    def _handle_sql_query(self):
        body = self._read_json_body()
        query = str(body.get('query') or body.get('sql') or '').strip()
        if not query:
            raise BadRequestError("SQL 查詢字串不可為空")

        q_no_trail = query.rstrip(';').strip()
        if ';' in q_no_trail:
            return self.send_json({'error': 'Forbidden: stacked SQL statements are blocked'}, status=403)
        if _SQL_WRITE_KEYWORDS_RE.search(q_no_trail):
            return self.send_json({'error': 'Forbidden: write or DDL SQL statements are blocked'}, status=403)
        if not re.match(r'^(SELECT|WITH)\b', q_no_trail, re.IGNORECASE):
            return self.send_json({'error': 'Forbidden: only read-only SELECT queries are permitted'}, status=403)

        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in conn.execute(q_no_trail).fetchall()]
            return self.send_json({'status': 'success', 'count': len(rows), 'rows': rows})
        finally:
            conn.close()

    def _handle_download_template(self):
        xlsx_path = resolve_data_file('Demand_from_to.xlsx')
        if os.path.isfile(xlsx_path):
            with open(xlsx_path, 'rb') as f:
                data = f.read()
            return self.send_bytes(
                data,
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                filename='Demand_from_to_template.xlsx',
            )
        return self.send_json({'error': 'Template file not found'}, status=404)


if hasattr(http.server, 'ThreadingHTTPServer'):
    _BaseServer = http.server.ThreadingHTTPServer
else:
    class _BaseServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True


class DualStackServer(_BaseServer):
    address_family = getattr(socket, 'AF_INET6', socket.AF_INET)

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except Exception:
            pass
        return super().server_bind()


def run_server():
    server_address = ('', PORT)
    DualStackServer.allow_reuse_address = True
    try:
        httpd = DualStackServer(server_address, LogisticsAPIHandler)
    except Exception as e:
        print(f"DualStack fallback ({e}), binding IPv4...")
        _BaseServer.allow_reuse_address = True
        httpd = _BaseServer(('0.0.0.0', PORT), LogisticsAPIHandler)

    with httpd:
        print(f"=== Logistics DB Web System running at: http://localhost:{PORT} (http://127.0.0.1:{PORT}) ===")
        print("Press Ctrl+C to stop.")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down server...")


if __name__ == '__main__':
    run_server()
