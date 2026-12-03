#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多月份車輛班表排程匯入與方案繼承器 (Schedule Importer)
支援：
1. inherit_month_schedule: 從既有月份（含 Car_U 機動支援站點）無損繼承複製至新月份 plan_schedules
2. import_schedule_excel: 自 Excel 匯入站點排程至指定 (year_month, plan_code)
"""

import io
import os
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple, Union

import openpyxl

from actual_operations_engine import ALLOWED_PLANS, PLAN_TO_TABLE, YM_RE

SCHEDULE_DATA_COLS: List[str] = [
    'car_id',
    'car_name',
    'stop_no',
    'shift',
    'shift_label',
    'fab_code',
    'station_raw',
    'station_location',
    'mode',
    'od_flow',
    'origin_fab',
    'dest_fab',
    'time_range',
    'arr_time',
    'dep_time',
    'arr_min',
    'dep_min',
    'dwell_mins',
    'transit_mins',
    'cargo_cmd',
    'sop_details',
    'capacity_batches',
    'is_break',
]


def _hhmm_to_mins(t_str: Any) -> int:
    s = str(t_str or '').strip()
    m = re.match(r'^(\d{1,2}):(\d{2})$', s)
    if not m:
        return 0
    return int(m.group(1)) * 60 + int(m.group(2))


def inherit_month_schedule(
    db_path: str,
    target_month: str,
    source_month: str = '2026-11',
    plan_code: str = 'plan3',
) -> Dict[str, Any]:
    """
    將 source_month + plan_code 的所有班表站點（包含 Car_U 備援站點）
    原子複製至 target_month + plan_code 之 plan_schedules。
    """
    if not YM_RE.match(target_month or ''):
        raise ValueError(f"無效目標月份: {target_month!r}")
    if not YM_RE.match(source_month or ''):
        raise ValueError(f"無效來源月份: {source_month!r}")
    if plan_code not in ALLOWED_PLANS:
        raise ValueError(f"無效方案代碼: {plan_code!r}")

    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        cols_str = ', '.join(SCHEDULE_DATA_COLS)
        src_rows = conn.execute(
            f"SELECT {cols_str} FROM plan_schedules WHERE year_month = ? AND plan_code = ? ORDER BY car_id, shift, stop_no",
            (source_month, plan_code),
        ).fetchall()

        if not src_rows and source_month == '2026-11':
            legacy_tbl = PLAN_TO_TABLE[plan_code]
            src_rows = conn.execute(
                f"SELECT {cols_str} FROM {legacy_tbl} ORDER BY car_id, shift, stop_no"
            ).fetchall()

        if not src_rows:
            raise ValueError(f"來源月份 {source_month} ({plan_code}) 查無可繼承排程資料")

        insert_cols = 'year_month, plan_code, ' + cols_str
        placeholders = ', '.join(['?'] * (2 + len(SCHEDULE_DATA_COLS)))

        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "DELETE FROM plan_schedules WHERE year_month = ? AND plan_code = ?",
                (target_month, plan_code),
            )
            payloads = [
                (target_month, plan_code) + tuple(r[c] for c in SCHEDULE_DATA_COLS)
                for r in src_rows
            ]
            conn.executemany(
                f"INSERT INTO plan_schedules ({insert_cols}) VALUES ({placeholders})",
                payloads,
            )
            conn.execute(
                "UPDATE monthly_plans SET active_plan = ?, updated_at = datetime('now') WHERE year_month = ?",
                (plan_code, target_month),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        car_u_rows = sum(1 for r in src_rows if r['car_id'] == 'Car_U')
        return {
            'status': 'success',
            'year_month': target_month,
            'inherit_from': source_month,
            'plan_code': plan_code,
            'rows_copied': len(src_rows),
            'car_u_rows': car_u_rows,
        }
    finally:
        conn.close()


def import_schedule_excel(
    file_source: Union[str, os.PathLike, bytes, bytearray, io.IOBase],
    db_path: str,
    year_month: str,
    plan_code: str = 'plan3',
) -> Dict[str, Any]:
    """自 Excel 工作表匯入站點排程至 plan_schedules (year_month, plan_code)。"""
    if not YM_RE.match(year_month or ''):
        raise ValueError(f"無效月份格式: {year_month!r}")
    if plan_code not in ALLOWED_PLANS:
        raise ValueError(f"無效方案代碼: {plan_code!r}")

    if isinstance(file_source, (bytes, bytearray)):
        wb = openpyxl.load_workbook(io.BytesIO(file_source), data_only=True)
    elif isinstance(file_source, (str, os.PathLike)):
        wb = openpyxl.load_workbook(str(file_source), data_only=True)
    elif hasattr(file_source, 'read'):
        wb = openpyxl.load_workbook(io.BytesIO(file_source.read()), data_only=True)
    else:
        raise ValueError("無法讀取 Excel 排程檔案")

    ws = wb.active
    rows_raw = list(ws.iter_rows(values_only=True))
    if len(rows_raw) < 2:
        raise ValueError("Excel 排程工作表缺少資料列")

    headers = [str(c or '').strip() for c in rows_raw[0]]
    col_idx = {h: i for i, h in enumerate(headers)}

    def _pick(row_t, col_name, default=None):
        idx = col_idx.get(col_name)
        if idx is not None and idx < len(row_t) and row_t[idx] is not None:
            return row_t[idx]
        return default

    parsed_rows: List[Tuple[Any, ...]] = []
    seq_counter: Dict[Tuple[str, str], int] = {}

    for r in rows_raw[1:]:
        car_id = str(_pick(r, 'car_id', '') or '').strip()
        if not car_id:
            continue
        shift = str(_pick(r, 'shift', 'day') or 'day').strip().lower()
        key = (car_id, shift)
        seq_counter[key] = seq_counter.get(key, 0) + 1
        stop_no = int(_pick(r, 'stop_no', seq_counter[key]))

        arr_time = str(_pick(r, 'arr_time', '07:35') or '07:35').strip()
        dep_time = str(_pick(r, 'dep_time', '07:50') or '07:50').strip()
        arr_min = int(_pick(r, 'arr_min', _hhmm_to_mins(arr_time)))
        dep_min = int(_pick(r, 'dep_min', _hhmm_to_mins(dep_time)))
        dwell_mins = int(_pick(r, 'dwell_mins', max(0, dep_min - arr_min)))

        row_dict = {
            'car_id': car_id,
            'car_name': str(_pick(r, 'car_name', car_id.replace('_', ' '))).strip(),
            'stop_no': stop_no,
            'shift': shift,
            'shift_label': str(_pick(r, 'shift_label', '日班' if shift == 'day' else '夜班')).strip(),
            'fab_code': str(_pick(r, 'fab_code', '')).strip(),
            'station_raw': str(_pick(r, 'station_raw', _pick(r, 'fab_code', ''))).strip(),
            'station_location': str(_pick(r, 'station_location', '')).strip(),
            'mode': str(_pick(r, 'mode', '專車')).strip(),
            'od_flow': str(_pick(r, 'od_flow', '')).strip(),
            'origin_fab': str(_pick(r, 'origin_fab', _pick(r, 'fab_code', ''))).strip(),
            'dest_fab': str(_pick(r, 'dest_fab', '')).strip(),
            'time_range': str(_pick(r, 'time_range', f"{arr_time}~{dep_time}")).strip(),
            'arr_time': arr_time,
            'dep_time': dep_time,
            'arr_min': arr_min,
            'dep_min': dep_min,
            'dwell_mins': dwell_mins,
            'transit_mins': int(_pick(r, 'transit_mins', 0)),
            'cargo_cmd': str(_pick(r, 'cargo_cmd', '')).strip(),
            'sop_details': str(_pick(r, 'sop_details', '')).strip(),
            'capacity_batches': int(_pick(r, 'capacity_batches', 0)),
            'is_break': int(_pick(r, 'is_break', 0)),
        }
        parsed_rows.append(
            (year_month, plan_code) + tuple(row_dict[c] for c in SCHEDULE_DATA_COLS)
        )

    if not parsed_rows:
        raise ValueError("Excel 檔案內無有效排程站點")

    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        cols_str = ', '.join(SCHEDULE_DATA_COLS)
        insert_cols = 'year_month, plan_code, ' + cols_str
        placeholders = ', '.join(['?'] * (2 + len(SCHEDULE_DATA_COLS)))
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "DELETE FROM plan_schedules WHERE year_month = ? AND plan_code = ?",
                (year_month, plan_code),
            )
            conn.executemany(
                f"INSERT INTO plan_schedules ({insert_cols}) VALUES ({placeholders})",
                parsed_rows,
            )
            conn.execute(
                "UPDATE monthly_plans SET active_plan = ?, updated_at = datetime('now') WHERE year_month = ?",
                (plan_code, year_month),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    return {
        'status': 'success',
        'year_month': year_month,
        'plan_code': plan_code,
        'rows_imported': len(parsed_rows),
    }
