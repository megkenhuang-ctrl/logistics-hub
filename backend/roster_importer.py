#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多月份司機排班匯入器 (Roster Importer)
支援格式：
1. 橫向月曆矩陣 Excel（車輛 / 車牌 / 班別 × YYYY-MM 各日）
2. 縱向排班明細表 Excel（全月排班明細表）或 CSV
驗證規則：
- 月份天數與日期完整性檢核（28 / 29 / 30 / 31 天）
- 同日同班撞車衝突（Hard VETO -> 422）
- 24H 連班衝突：同日日+夜或夜接隔日日（Hard VETO -> 422）
- 連續出勤 >= 7 天「一例一休」黃燈告警（Warn，不阻斷）
"""

import calendar
import csv
import datetime as dt
import io
import json
import os
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple, Union

import openpyxl

from actual_operations_engine import YM_RE

UM_DRIVERS = {'吳忠信', '洪志成', '陳俊宏', '何學禮'}

CAR_ORDER: List[str] = ['Car_A', 'Car_B', 'Car_C', 'Car_D', 'Car_E', 'Car_U']
DEFAULT_PLATES: Dict[str, str] = {
    'Car_A': 'KPC-6593',
    'Car_B': 'KPC-6586',
    'Car_C': 'KPC-6588',
    'Car_D': 'KPA-7309',
    'Car_E': 'KPC-6131',
    'Car_U': 'RGE-2107',
}

NO_DUTY_EXACT = {'', 'none', 'nan', 'null', '無', '無班次', '無司機', '休', '休假', '未排班', '-'}
EXPLICIT_NO_DRIVER = {'無司機日', '無司機夜'}
WEEKDAY_EN = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


class RosterValidationError(ValueError):
    """司機班表硬性衝突或天數不符錯誤（對應 HTTP 422）。"""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


def _norm_car_id(raw: Any) -> str:
    if raw is None:
        return ''
    s = str(raw).strip().upper().replace(' ', '_').replace('-', '_')
    for cid in CAR_ORDER:
        if s == cid.upper() or s == cid.replace('_', '').upper():
            return cid
    if s in ('A', 'B', 'C', 'D', 'E', 'U'):
        return f"Car_{s}"
    return str(raw).strip()


def _norm_shift(raw: Any) -> Tuple[str, str]:
    s = str(raw or '').strip()
    sl = s.lower()
    if sl in ('day', 'd', '日', '日班'):
        return 'Day', '日班'
    if sl in ('night', 'n', '夜', '夜班'):
        return 'Night', '夜班'
    raise RosterValidationError(f"無法識別的班別欄位: {raw!r}")


def _parse_header_date(val: Any, year_month: str) -> Optional[str]:
    if val is None:
        return None
    y_exp, m_exp = map(int, year_month.split('-'))
    days_in_month = calendar.monthrange(y_exp, m_exp)[1]

    if isinstance(val, dt.datetime):
        d_obj = val.date()
        return d_obj.strftime('%Y-%m-%d')
    if isinstance(val, dt.date):
        return val.strftime('%Y-%m-%d')

    s = str(val).strip()
    m_iso = re.match(r'^(\d{4})[-/](\d{1,2})[-/](\d{1,2})', s)
    if m_iso:
        yy, mm, dd = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if not (1 <= mm <= 12 and 1 <= dd <= 31):
            raise RosterValidationError(f"日期格式不合法: {s!r}")
        return f"{yy:04d}-{mm:02d}-{dd:02d}"

    m_md = re.match(r'^(\d{1,2})[-/](\d{1,2})(?:\s*\(.*\))?$', s)
    if m_md:
        mm, dd = int(m_md.group(1)), int(m_md.group(2))
        if mm != m_exp or not (1 <= dd <= days_in_month):
            raise RosterValidationError(
                f"班表日期 {s!r} 與目標月份 {year_month}（共 {days_in_month} 天）不符"
            )
        return f"{y_exp:04d}-{mm:02d}-{dd:02d}"

    m_day_only = re.match(r'^(\d{1,2})日?$', s)
    if m_day_only:
        dd = int(m_day_only.group(1))
        if not (1 <= dd <= days_in_month):
            raise RosterValidationError(
                f"班表日號 {dd} 超出 {year_month} 天數上限 ({days_in_month})"
            )
        return f"{y_exp:04d}-{m_exp:02d}-{dd:02d}"

    return None


def _weekday_en_from_iso(date_str: str) -> str:
    yy, mm, dd = map(int, date_str.split('-'))
    return WEEKDAY_EN[dt.date(yy, mm, dd).weekday()]


def _normalize_driver_cell(
    raw_driver: Any,
    raw_status: Optional[Any],
    raw_dtype: Optional[Any],
    raw_plate: Optional[Any],
    car_plate_fallback: str,
) -> Tuple[str, str, str, str]:
    """回傳 (status, driver, driver_type, plate)。"""
    drv = '' if raw_driver is None else str(raw_driver).strip()
    st_hint = '' if raw_status is None else str(raw_status).strip()
    plate = '' if raw_plate is None else str(raw_plate).strip()

    if drv in EXPLICIT_NO_DRIVER:
        return '無班次', drv, '無', ''
    if drv.lower() in NO_DUTY_EXACT or st_hint in ('無班次', '休假', '未排班'):
        return '無班次', (drv if drv in EXPLICIT_NO_DRIVER else '無班次'), '無', ''

    dtype_raw = '' if raw_dtype is None else str(raw_dtype).strip()
    if dtype_raw in ('UM', '聯倉'):
        dtype = dtype_raw
    else:
        dtype = 'UM' if drv in UM_DRIVERS else '聯倉'

    eff_plate = plate or car_plate_fallback
    return '執勤', drv, dtype, eff_plate


def _summarize_and_validate(
    records: List[Dict[str, Any]],
    year_month: str,
    plate_map: Dict[str, str],
) -> Dict[str, Any]:
    if not YM_RE.match(year_month):
        raise RosterValidationError(f"無效月份格式: {year_month!r}")

    year, month = map(int, year_month.split('-'))
    days_in_month = calendar.monthrange(year, month)[1]
    expected_dates = [f"{year_month}-{d:02d}" for d in range(1, days_in_month + 1)]
    expected_set = set(expected_dates)

    found_dates = {r['date'] for r in records}
    out_of_month = sorted(d for d in found_dates if not d.startswith(f"{year_month}-"))
    if out_of_month:
        raise RosterValidationError(
            f"班表包含非目標月份 {year_month} 之日期: {out_of_month[:5]}",
            {'out_of_month_dates': out_of_month},
        )
    if found_dates != expected_set:
        missing = sorted(expected_set - found_dates)
        extra = sorted(found_dates - expected_set)
        raise RosterValidationError(
            f"班表天數不符：{year_month} 應有 {days_in_month} 天，實際解析 {len(found_dates)} 天",
            {
                'expected_days': days_in_month,
                'actual_days': len(found_dates),
                'missing_dates': missing[:10],
                'extra_dates': extra[:10],
            },
        )

    # 規則 A：同日同班撞車（同一司機於同一日班/夜班被指派給多輛車）
    by_day_shift: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}
    for r in records:
        if r['status'] != '執勤':
            continue
        by_day_shift.setdefault((r['date'], r['shift']), []).append((r['car_id'], r['driver']))

    collision_details: List[Dict[str, Any]] = []
    for (d, s), items in sorted(by_day_shift.items()):
        drv_to_cars: Dict[str, List[str]] = {}
        for cid, drv in items:
            drv_to_cars.setdefault(drv, []).append(cid)
        for drv, cids in drv_to_cars.items():
            if len(cids) > 1:
                collision_details.append({
                    'date': d,
                    'shift': s,
                    'driver': drv,
                    'cars': cids,
                    'message': f"{d} {s} 撞車：{drv} 同時駕駛 {', '.join(cids)}",
                })

    # 規則 B：24H 連班（同日日班＋夜班，或前日夜班＋隔日日班）
    double_shift_details: List[Dict[str, Any]] = []
    for idx, d in enumerate(expected_dates):
        day_map: Dict[str, List[str]] = {}
        night_map: Dict[str, List[str]] = {}
        for cid, drv in by_day_shift.get((d, 'Day'), []):
            day_map.setdefault(drv, []).append(cid)
        for cid, drv in by_day_shift.get((d, 'Night'), []):
            night_map.setdefault(drv, []).append(cid)

        for drv in sorted(set(day_map.keys()) & set(night_map.keys())):
            double_shift_details.append({
                'date': d,
                'type': 'same_day_day_night',
                'driver': drv,
                'day_cars': day_map[drv],
                'night_cars': night_map[drv],
                'message': f"{d} 24H 連班：{drv} 同時排定日班與夜班",
            })

        if idx + 1 < len(expected_dates):
            next_d = expected_dates[idx + 1]
            next_day_map: Dict[str, List[str]] = {}
            for cid, drv in by_day_shift.get((next_d, 'Day'), []):
                next_day_map.setdefault(drv, []).append(cid)
            for drv in sorted(set(night_map.keys()) & set(next_day_map.keys())):
                double_shift_details.append({
                    'date': f"{d}->{next_d}",
                    'type': 'night_to_next_day',
                    'driver': drv,
                    'night_cars': night_map[drv],
                    'next_day_cars': next_day_map[drv],
                    'message': f"{d} 夜班接 {next_d} 日班 24H 連班：{drv}",
                })

    if collision_details or double_shift_details:
        msgs = [c['message'] for c in collision_details] + [ds['message'] for ds in double_shift_details]
        raise RosterValidationError(
            "班表違反硬性排班紅線（撞車或 24H 連班）：" + "；".join(msgs[:3]),
            {
                'collisions': len(collision_details),
                'collision_details': collision_details,
                'double_shifts': len(double_shift_details),
                'double_shift_details': double_shift_details,
            },
        )

    # 規則 C：連續出勤 >= 7 天黃燈告警（Warn 不阻斷）
    driver_dates: Dict[str, set] = {}
    driver_meta: Dict[str, Dict[str, Any]] = {}
    car_u_active_dates: set = set()
    car_u_day = 0
    car_u_night = 0
    no_driver_count = 0

    for r in records:
        if r['driver'] in EXPLICIT_NO_DRIVER:
            no_driver_count += 1
        if r['status'] == '執勤':
            drv = r['driver']
            driver_dates.setdefault(drv, set()).add(r['date'])
            meta = driver_meta.setdefault(drv, {
                'driver': drv,
                'driver_type': r['driver_type'],
                'day_shifts': 0,
                'night_shifts': 0,
                'total_shifts': 0,
            })
            meta['total_shifts'] += 1
            if r['shift'].lower() == 'day':
                meta['day_shifts'] += 1
            else:
                meta['night_shifts'] += 1

            if r['car_id'] == 'Car_U':
                car_u_active_dates.add(r['date'])
                if r['shift'].lower() == 'day':
                    car_u_day += 1
                else:
                    car_u_night += 1

    streak_warnings: List[Dict[str, Any]] = []
    driver_stats: List[Dict[str, Any]] = []

    for drv, d_set in sorted(driver_dates.items()):
        sorted_ds = sorted(d_set)
        runs: List[List[str]] = []
        cur_run: List[str] = []
        for ds in sorted_ds:
            if not cur_run:
                cur_run = [ds]
            else:
                prev_dt = dt.date.fromisoformat(cur_run[-1])
                curr_dt = dt.date.fromisoformat(ds)
                if (curr_dt - prev_dt).days == 1:
                    cur_run.append(ds)
                else:
                    runs.append(cur_run)
                    cur_run = [ds]
        if cur_run:
            runs.append(cur_run)

        max_streak = max((len(rn) for rn in runs), default=0)
        has_warn = False
        for rn in runs:
            if len(rn) >= 7:
                has_warn = True
                streak_warnings.append({
                    'driver': drv,
                    'days': len(rn),
                    'streak_days': len(rn),
                    'start_date': rn[0],
                    'end_date': rn[-1],
                    'severity': 'warning',
                    'message': f"{drv} 連續出勤 {len(rn)} 天 ({rn[0]} ～ {rn[-1]})",
                })

        st_obj = dict(driver_meta[drv])
        st_obj['max_streak'] = max_streak
        st_obj['streak_warning'] = has_warn
        driver_stats.append(st_obj)

    driver_stats.sort(key=lambda x: (-x['total_shifts'], x['driver']))

    # 確保排序一致
    car_rank = {c: i for i, c in enumerate(CAR_ORDER)}
    records.sort(key=lambda r: (r['date'], 0 if r['shift'].lower() == 'day' else 1, car_rank.get(r['car_id'], 99)))

    car_u_shifts = car_u_day + car_u_night
    return {
        'status': 'success',
        'year_month': year_month,
        'days_in_month': days_in_month,
        'total_rows': len(records),
        'count': len(records),
        'collisions': 0,
        'collision_details': [],
        'double_shifts': 0,
        'double_shift_details': [],
        'streak_warnings': streak_warnings,
        'warnings': streak_warnings,
        'unique_drivers_count': len(driver_dates),
        'no_driver_count': no_driver_count,
        'car_u_shifts': car_u_shifts,
        'car_u_summary': {
            'active_days': len(car_u_active_dates),
            'active_shifts': car_u_shifts,
            'day_shifts': car_u_day,
            'night_shifts': car_u_night,
        },
        'plate_map': plate_map,
        'driver_stats': driver_stats,
        'records': records,
    }


def _parse_csv_bytes(raw_bytes: bytes, year_month: str) -> Dict[str, Any]:
    text = None
    for enc in ('utf-8-sig', 'utf-8', 'cp950'):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise RosterValidationError("CSV 檔案編碼不支援，請使用 UTF-8 編碼")

    reader = csv.DictReader(io.StringIO(text))
    records: List[Dict[str, Any]] = []
    plate_map: Dict[str, str] = {}

    for row in reader:
        norm_row = {str(k or '').strip(): ('' if v is None else str(v).strip()) for k, v in row.items()}
        date_raw = norm_row.get('date') or norm_row.get('日期')
        if not date_raw:
            continue
        date_iso = _parse_header_date(date_raw, year_month)
        if not date_iso:
            raise RosterValidationError(f"CSV 日期欄位無法解析: {date_raw!r}")

        shift_en, shift_zh = _norm_shift(norm_row.get('shift') or norm_row.get('班別') or norm_row.get('shift_zh'))
        car_id = _norm_car_id(norm_row.get('car_id') or norm_row.get('車輛代碼') or norm_row.get('car_name') or norm_row.get('車輛名稱'))
        car_name = norm_row.get('car_name') or norm_row.get('車輛名稱') or car_id.replace('_', ' ')
        plate_cell = norm_row.get('plate') or norm_row.get('執勤車牌') or norm_row.get('車牌') or ''
        if plate_cell:
            plate_map[car_id] = plate_cell

        status, driver, dtype, eff_plate = _normalize_driver_cell(
            norm_row.get('driver') or norm_row.get('執勤司機'),
            norm_row.get('status') or norm_row.get('排班狀態'),
            norm_row.get('driver_type') or norm_row.get('所屬單位'),
            plate_cell,
            plate_map.get(car_id, DEFAULT_PLATES.get(car_id, '')),
        )
        weekday = norm_row.get('weekday') or _weekday_en_from_iso(date_iso)
        conf_raw = norm_row.get('confidence', '1.0')
        try:
            conf = float(conf_raw) if conf_raw != '' else 1.0
        except ValueError:
            conf = 1.0

        records.append({
            'year_month': year_month,
            'date': date_iso,
            'weekday': weekday,
            'shift': shift_en,
            'shift_zh': shift_zh,
            'car_id': car_id,
            'car_name': car_name,
            'plate': eff_plate,
            'status': status,
            'driver': driver,
            'driver_type': dtype,
            'confidence': conf,
        })

    for cid in CAR_ORDER:
        plate_map.setdefault(cid, DEFAULT_PLATES.get(cid, ''))
    return _summarize_and_validate(records, year_month, plate_map)


def _parse_vertical_sheet(ws, year_month: str) -> Dict[str, Any]:
    rows_iter = list(ws.iter_rows(values_only=True))
    if not rows_iter:
        raise RosterValidationError("縱向明細工作表為空")
    headers = [str(c or '').strip() for c in rows_iter[0]]
    col_idx = {h: i for i, h in enumerate(headers)}

    def _get(r_tuple, *names):
        for nm in names:
            idx = col_idx.get(nm)
            if idx is not None and idx < len(r_tuple):
                return r_tuple[idx]
        return None

    records: List[Dict[str, Any]] = []
    plate_map: Dict[str, str] = {}

    for r_tuple in rows_iter[1:]:
        date_raw = _get(r_tuple, '日期', 'date')
        if date_raw is None or str(date_raw).strip() == '':
            continue
        date_iso = _parse_header_date(date_raw, year_month)
        if not date_iso:
            raise RosterValidationError(f"日期欄位格式不正確: {date_raw!r}")

        shift_en, shift_zh = _norm_shift(_get(r_tuple, '班別', 'shift', 'shift_zh'))
        car_id = _norm_car_id(_get(r_tuple, '車輛代碼', 'car_id', '車輛名稱', 'car_name'))
        car_name = str(_get(r_tuple, '車輛名稱', 'car_name') or car_id.replace('_', ' ')).strip()
        plate_cell = str(_get(r_tuple, '執勤車牌', 'plate', '車牌') or '').strip()
        if plate_cell:
            plate_map[car_id] = plate_cell

        status, driver, dtype, eff_plate = _normalize_driver_cell(
            _get(r_tuple, '執勤司機', 'driver'),
            _get(r_tuple, '排班狀態', 'status'),
            _get(r_tuple, '所屬單位', 'driver_type'),
            plate_cell,
            plate_map.get(car_id, DEFAULT_PLATES.get(car_id, '')),
        )
        records.append({
            'year_month': year_month,
            'date': date_iso,
            'weekday': _weekday_en_from_iso(date_iso),
            'shift': shift_en,
            'shift_zh': shift_zh,
            'car_id': car_id,
            'car_name': car_name,
            'plate': eff_plate,
            'status': status,
            'driver': driver,
            'driver_type': dtype,
            'confidence': 1.0,
        })

    for cid in CAR_ORDER:
        plate_map.setdefault(cid, DEFAULT_PLATES.get(cid, ''))
    return _summarize_and_validate(records, year_month, plate_map)


def _parse_horizontal_sheet(ws, year_month: str) -> Dict[str, Any]:
    rows_list = list(ws.iter_rows(values_only=True))
    if not rows_list:
        raise RosterValidationError("橫向矩陣工作表為空")

    header_row_idx: Optional[int] = None
    date_cols: List[Tuple[int, str]] = []
    car_col = 0
    plate_col = 1
    shift_col = 2

    for r_idx, row in enumerate(rows_list[:10]):
        found_dates: List[Tuple[int, str]] = []
        for c_idx, cell_v in enumerate(row):
            if cell_v is None:
                continue
            cs = str(cell_v).strip()
            if cs in ('車輛', '車別', 'car_id', '車輛代碼'):
                car_col = c_idx
            elif cs in ('車牌', '執勤車牌', 'plate'):
                plate_col = c_idx
            elif cs in ('班別', 'shift', 'shift_zh'):
                shift_col = c_idx
            else:
                parsed_d = _parse_header_date(cell_v, year_month)
                if parsed_d:
                    found_dates.append((c_idx, parsed_d))
        if len(found_dates) >= 20:
            header_row_idx = r_idx
            date_cols = found_dates
            break

    if header_row_idx is None:
        raise RosterValidationError("無法在橫向班表定位日期標題列")

    records: List[Dict[str, Any]] = []
    plate_map: Dict[str, str] = {}

    for row in rows_list[header_row_idx + 1:]:
        if car_col >= len(row) or shift_col >= len(row):
            continue
        car_raw = row[car_col]
        shift_raw = row[shift_col]
        if not car_raw or not shift_raw:
            continue
        car_id = _norm_car_id(car_raw)
        if car_id not in CAR_ORDER:
            continue
        car_name = car_id.replace('_', ' ')
        plate_val = str(row[plate_col] or '').strip() if plate_col < len(row) else ''
        if plate_val:
            plate_map[car_id] = plate_val
        shift_en, shift_zh = _norm_shift(shift_raw)

        for c_idx, date_iso in date_cols:
            drv_cell = row[c_idx] if c_idx < len(row) else None
            status, driver, dtype, eff_plate = _normalize_driver_cell(
                drv_cell,
                None,
                None,
                plate_val,
                plate_map.get(car_id, DEFAULT_PLATES.get(car_id, '')),
            )
            records.append({
                'year_month': year_month,
                'date': date_iso,
                'weekday': _weekday_en_from_iso(date_iso),
                'shift': shift_en,
                'shift_zh': shift_zh,
                'car_id': car_id,
                'car_name': car_name,
                'plate': eff_plate,
                'status': status,
                'driver': driver,
                'driver_type': dtype,
                'confidence': 1.0,
            })

    for cid in CAR_ORDER:
        plate_map.setdefault(cid, DEFAULT_PLATES.get(cid, ''))
    return _summarize_and_validate(records, year_month, plate_map)


def parse_roster_file(
    file_source: Union[str, os.PathLike, bytes, bytearray, io.IOBase],
    year_month: str,
    filename: Optional[str] = None,
) -> Dict[str, Any]:
    """自動偵測 CSV / 橫向月曆矩陣 .xlsx / 縱向明細 .xlsx 並驗證。"""
    if not YM_RE.match(year_month or ''):
        raise RosterValidationError(f"無效月份格式: {year_month!r}")

    raw_bytes: bytes
    name_hint = filename or ''
    if isinstance(file_source, (str, os.PathLike)):
        path_str = str(file_source)
        name_hint = name_hint or path_str
        with open(path_str, 'rb') as f:
            raw_bytes = f.read()
    elif isinstance(file_source, (bytes, bytearray)):
        raw_bytes = bytes(file_source)
    elif hasattr(file_source, 'read'):
        raw_bytes = file_source.read()
    else:
        raise RosterValidationError("無法識別的班表檔案來源")

    if name_hint.lower().endswith('.csv') or (not raw_bytes.startswith(b'PK') and b',' in raw_bytes[:500]):
        return _parse_csv_bytes(raw_bytes, year_month)

    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
    except Exception as exc:
        raise RosterValidationError(f"Excel 檔案無法解析: {exc}")

    # 偵測工作表類型
    if '車輛全月排班矩陣' in wb.sheetnames and '全月排班明細表' not in wb.sheetnames:
        return _parse_horizontal_sheet(wb['車輛全月排班矩陣'], year_month)

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        first_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        first_strs = [str(c or '').strip() for c in first_row]
        if '車輛' in first_strs and '班別' in first_strs:
            return _parse_horizontal_sheet(ws, year_month)
        if any(h in first_strs for h in ('日期', 'date')) and any(h in first_strs for h in ('執勤司機', 'driver')):
            return _parse_vertical_sheet(ws, year_month)

    # 第二輪掃描前幾列找橫向矩陣標題列
    return _parse_horizontal_sheet(wb.active, year_month)


def import_roster_to_db(
    parsed_result: Dict[str, Any],
    db_path: str = 'logistics.db',
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    將已通過驗證的班表原子寫入 driver_roster (year_month 隔離) 並更新 monthly_plans.plate_map_json。
    """
    year_month = parsed_result['year_month']
    records = parsed_result['records']
    plate_map = parsed_result['plate_map']

    if dry_run:
        res = {k: v for k, v in parsed_result.items() if k != 'records'}
        res['dry_run'] = True
        res['rows_written'] = 0
        return res

    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        has_ym_col = any(
            r[1] == 'year_month' for r in conn.execute("PRAGMA table_info(driver_roster)")
        )
        conn.execute("BEGIN IMMEDIATE")
        try:
            if has_ym_col:
                conn.execute("DELETE FROM driver_roster WHERE year_month = ?", (year_month,))
                conn.executemany(
                    """
                    INSERT INTO driver_roster
                    (year_month, date, weekday, shift, shift_zh, car_id, car_name,
                     plate, status, driver, driver_type, confidence)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            year_month,
                            r['date'],
                            r['weekday'],
                            r['shift'],
                            r['shift_zh'],
                            r['car_id'],
                            r['car_name'],
                            r['plate'],
                            r['status'],
                            r['driver'],
                            r['driver_type'],
                            r['confidence'],
                        )
                        for r in records
                    ],
                )
            else:
                conn.execute("DELETE FROM driver_roster WHERE substr(date, 1, 7) = ?", (year_month,))
                conn.executemany(
                    """
                    INSERT INTO driver_roster
                    (date, weekday, shift, shift_zh, car_id, car_name,
                     plate, status, driver, driver_type, confidence)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            r['date'],
                            r['weekday'],
                            r['shift'],
                            r['shift_zh'],
                            r['car_id'],
                            r['car_name'],
                            r['plate'],
                            r['status'],
                            r['driver'],
                            r['driver_type'],
                            r['confidence'],
                        )
                        for r in records
                    ],
                )

            has_mp = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='monthly_plans'"
            ).fetchone()[0] > 0
            if has_mp:
                conn.execute(
                    """
                    UPDATE monthly_plans
                    SET plate_map_json = ?, updated_at = datetime('now')
                    WHERE year_month = ?
                    """,
                    (json.dumps(plate_map, ensure_ascii=False), year_month),
                )

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    res = {k: v for k, v in parsed_result.items() if k != 'records'}
    res['dry_run'] = False
    res['rows_written'] = len(records)
    return res
