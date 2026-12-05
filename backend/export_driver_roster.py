#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多月份司機排班明細與動態月曆矩陣匯出器 (Export Driver Roster)
支援：
1. 依據 year_month（28 / 29 / 30 / 31 天）自 driver_roster 讀取當月排班
2. 動態綁定當月車牌 (monthly_plans.plate_map_json / driver_roster)
3. 匯出 JSON / CSV / 3-Sheet Excel (.xlsx) 位元組流或實體檔案
"""

import argparse
import calendar
import csv
import datetime as dt
import io
import json
import sqlite3
from typing import Any, Dict, List

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from actual_operations_engine import DB_PATH, YM_RE, _resolve_plate_map

CAR_ORDER: List[str] = ['Car_A', 'Car_B', 'Car_C', 'Car_D', 'Car_E', 'Car_U']
WEEKDAY_ZH = ['週一', '週二', '週三', '週四', '週五', '週六', '週日']
WEEKDAY_ZH_SHORT = ['一', '二', '三', '四', '五', '六', '日']

CAR_META: Dict[str, Dict[str, str]] = {
    'Car_A': {'name': 'Car A', 'hub': 'FAB8E 1F 大廳', 'phone': '8644824（0960-717239）'},
    'Car_B': {'name': 'Car B', 'hub': 'FAB8F 代工出入口', 'phone': '8644828（0960-717178）'},
    'Car_C': {'name': 'Car C', 'hub': 'FAB8AB 1F 大廳', 'phone': '8644830（0960-717258）'},
    'Car_D': {'name': 'Car D', 'hub': 'FAB8CD 裝卸碼頭上 3F', 'phone': '8681029（0965-702916）'},
    'Car_E': {'name': 'Car E', 'hub': 'FAB8S 1F 碼頭/8S5A', 'phone': '8681030（0965-702918）'},
    'Car_U': {'name': 'Car U', 'hub': '彈性機動調度', 'phone': '隨車調度專線'},
}


def _load_month_roster_bundle(db_path: str, year_month: str) -> Dict[str, Any]:
    if not YM_RE.match(year_month or ''):
        raise ValueError(f"無效月份格式: {year_month!r}")

    year, month = map(int, year_month.split('-'))
    days_in_month = calendar.monthrange(year, month)[1]
    dates = [f"{year_month}-{d:02d}" for d in range(1, days_in_month + 1)]

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        plate_map = _resolve_plate_map(conn, year_month)
        has_ym = any(r[1] == 'year_month' for r in conn.execute("PRAGMA table_info(driver_roster)"))
        if has_ym:
            raw_rows = conn.execute(
                "SELECT * FROM driver_roster WHERE year_month = ? ORDER BY date, shift, car_id",
                (year_month,),
            ).fetchall()
        else:
            raw_rows = conn.execute(
                "SELECT * FROM driver_roster WHERE substr(date, 1, 7) = ? ORDER BY date, shift, car_id",
                (year_month,),
            ).fetchall()
    finally:
        conn.close()

    car_rank = {c: i for i, c in enumerate(CAR_ORDER)}
    records: List[Dict[str, Any]] = []
    grid_lookup: Dict[tuple, Dict[str, Any]] = {}
    driver_dates: Dict[str, set] = {}
    driver_agg: Dict[str, Dict[str, Any]] = {}
    car_u_active_days: set = set()
    car_u_day = 0
    car_u_night = 0

    for r in raw_rows:
        rd = dict(r)
        cid = rd['car_id']
        shift_lower = str(rd['shift']).lower()
        shift_zh = rd.get('shift_zh') or ('日班' if shift_lower == 'day' else '夜班')
        status = rd.get('status') or '無班次'
        drv = rd.get('driver') or '無班次'
        plate = rd.get('plate') or (plate_map.get(cid, '') if status == '執勤' else '')
        dtype = rd.get('driver_type') or '無'
        d_iso = rd['date']

        item = {
            'year_month': year_month,
            'date': d_iso,
            'weekday': rd.get('weekday') or '',
            'shift': 'Day' if shift_lower == 'day' else 'Night',
            'shift_zh': shift_zh,
            'car_id': cid,
            'car_name': rd.get('car_name') or CAR_META.get(cid, {}).get('name', cid.replace('_', ' ')),
            'plate': plate,
            'status': status,
            'driver': drv,
            'driver_type': dtype,
            'confidence': rd.get('confidence', 1.0),
        }
        records.append(item)
        grid_lookup[(cid, shift_lower, d_iso)] = item

        if status == '執勤':
            driver_dates.setdefault(drv, set()).add(d_iso)
            meta = driver_agg.setdefault(drv, {
                'driver': drv,
                'driver_type': dtype,
                'day_shifts': 0,
                'night_shifts': 0,
                'total_shifts': 0,
                'cars': set(),
            })
            meta['total_shifts'] += 1
            meta['cars'].add(item['car_name'])
            if shift_lower == 'day':
                meta['day_shifts'] += 1
            else:
                meta['night_shifts'] += 1

            if cid == 'Car_U':
                car_u_active_days.add(d_iso)
                if shift_lower == 'day':
                    car_u_day += 1
                else:
                    car_u_night += 1

    records.sort(key=lambda x: (x['date'], 0 if x['shift'] == 'Day' else 1, car_rank.get(x['car_id'], 99)))

    streak_warnings: List[Dict[str, Any]] = []
    driver_stats: List[Dict[str, Any]] = []
    for drv, d_set in sorted(driver_dates.items()):
        sorted_ds = sorted(d_set)
        runs: List[List[str]] = []
        cur: List[str] = []
        for ds in sorted_ds:
            if not cur:
                cur = [ds]
            elif (dt.date.fromisoformat(ds) - dt.date.fromisoformat(cur[-1])).days == 1:
                cur.append(ds)
            else:
                runs.append(cur)
                cur = [ds]
        if cur:
            runs.append(cur)

        max_streak = max((len(rn) for rn in runs), default=0)
        has_warn = False
        for rn in runs:
            if len(rn) >= 7:
                has_warn = True
                streak_warnings.append({
                    'driver': drv,
                    'streak_days': len(rn),
                    'start_date': rn[0],
                    'end_date': rn[-1],
                    'message': f"{drv} 連續出勤 {len(rn)} 天 ({rn[0]} ～ {rn[-1]})",
                })

        agg = driver_agg[drv]
        driver_stats.append({
            'driver': drv,
            'driver_type': agg['driver_type'],
            'total_shifts': agg['total_shifts'],
            'day_shifts': agg['day_shifts'],
            'night_shifts': agg['night_shifts'],
            'cars_driven': ', '.join(sorted(agg['cars'])),
            'max_streak': max_streak,
            'streak_warning': has_warn,
        })

    driver_stats.sort(key=lambda x: (-x['total_shifts'], x['driver']))

    return {
        'year_month': year_month,
        'days_in_month': days_in_month,
        'dates': dates,
        'total_rows': len(records),
        'plate_map': plate_map,
        'records': records,
        'grid_lookup': grid_lookup,
        'driver_stats': driver_stats,
        'streak_warnings': streak_warnings,
        'car_u_summary': {
            'active_days': len(car_u_active_days),
            'active_shifts': car_u_day + car_u_night,
            'day_shifts': car_u_day,
            'night_shifts': car_u_night,
        },
    }


def _build_roster_xlsx_bytes(bundle: Dict[str, Any]) -> bytes:
    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color='1E3A5F', end_color='1E3A5F', fill_type='solid')
    header_font = Font(name='Microsoft JhengHei', bold=True, color='FFFFFF', size=11)
    cell_font = Font(name='Microsoft JhengHei', size=10)
    bold_font = Font(name='Microsoft JhengHei', bold=True, size=10)
    day_fill = PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid')
    night_fill = PatternFill(start_color='E0E7FF', end_color='E0E7FF', fill_type='solid')
    um_fill = PatternFill(start_color='D1FAE5', end_color='D1FAE5', fill_type='solid')
    noduty_fill = PatternFill(start_color='F3F4F6', end_color='F3F4F6', fill_type='solid')
    warn_fill = PatternFill(start_color='FEE2E2', end_color='FEE2E2', fill_type='solid')
    thin_border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )

    # Sheet 1: 全月排班明細表（第一列標頭 + total_rows 資料列）
    ws1 = wb.active
    ws1.title = '全月排班明細表'
    headers1 = ['日期', '星期', '班別', '車輛代碼', '車輛名稱', '執勤車牌', '排班狀態', '執勤司機', '所屬單位', '母站位置', '專線電話']
    ws1.append(headers1)
    for col_idx in range(1, len(headers1) + 1):
        cell = ws1.cell(1, col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')

    for idx, r in enumerate(bundle['records'], start=2):
        d_obj = dt.date.fromisoformat(r['date'])
        wd_zh = WEEKDAY_ZH[d_obj.weekday()]
        meta = CAR_META.get(r['car_id'], {'hub': '', 'phone': ''})
        row_vals = [
            r['date'],
            wd_zh,
            r['shift_zh'],
            r['car_id'],
            r['car_name'],
            r['plate'] or bundle['plate_map'].get(r['car_id'], ''),
            r['status'],
            r['driver'],
            r['driver_type'],
            meta['hub'],
            meta['phone'],
        ]
        for c_i, val in enumerate(row_vals, start=1):
            c = ws1.cell(idx, c_i, val)
            c.font = bold_font if c_i == 8 and r['status'] == '執勤' else cell_font
            c.border = thin_border
            c.alignment = Alignment(horizontal='center', vertical='center')
            if r['status'] == '無班次':
                c.fill = noduty_fill
            elif r['driver_type'] == 'UM':
                c.fill = um_fill
            elif r['shift_zh'] == '日班':
                c.fill = day_fill
            else:
                c.fill = night_fill

    for i, w in enumerate([13, 8, 8, 10, 10, 12, 10, 12, 10, 22, 22], start=1):
        ws1.column_dimensions[get_column_letter(i)].width = w
    ws1.freeze_panes = 'A2'

    # Sheet 2: 司機出勤統計總表
    ws2 = wb.create_sheet('司機出勤統計總表')
    headers2 = ['執勤司機', '所屬單位', '總出勤班數', '日班班數', '夜班班數', '最長連班天數', '連七告警', '執勤車輛']
    ws2.append(headers2)
    for c_i in range(1, len(headers2) + 1):
        cell = ws2.cell(1, c_i)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')

    for r_i, st in enumerate(bundle['driver_stats'], start=2):
        vals = [
            st['driver'],
            st['driver_type'],
            st['total_shifts'],
            st['day_shifts'],
            st['night_shifts'],
            st['max_streak'],
            '⚠️ 連 >= 7 天' if st['streak_warning'] else '正常',
            st['cars_driven'],
        ]
        for c_i, v in enumerate(vals, start=1):
            c = ws2.cell(r_i, c_i, v)
            c.font = bold_font if c_i == 1 else cell_font
            c.border = thin_border
            c.alignment = Alignment(horizontal='center', vertical='center')
            if st['streak_warning']:
                c.fill = warn_fill

    for i, w in enumerate([14, 12, 14, 12, 12, 14, 16, 26], start=1):
        ws2.column_dimensions[get_column_letter(i)].width = w
    ws2.freeze_panes = 'A2'

    # Sheet 3: 車輛全月排班矩陣（28~31 天動態欄位）
    ws3 = wb.create_sheet('車輛全月排班矩陣')
    dates = bundle['dates']
    date_headers = [
        f"{int(d[5:7]):02d}/{int(d[8:10]):02d} ({WEEKDAY_ZH_SHORT[dt.date.fromisoformat(d).weekday()]})"
        for d in dates
    ]
    headers3 = ['車輛', '車牌', '班別'] + date_headers
    ws3.append(headers3)
    for c_i in range(1, len(headers3) + 1):
        cell = ws3.cell(1, c_i)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')

    r_ptr = 2
    for cid in CAR_ORDER:
        cname = CAR_META.get(cid, {}).get('name', cid.replace('_', ' '))
        plate = bundle['plate_map'].get(cid, '')
        for shift_lower, shift_zh in (('day', '日班'), ('night', '夜班')):
            ws3.cell(r_ptr, 1, cname).font = bold_font
            ws3.cell(r_ptr, 2, plate).font = cell_font
            ws3.cell(r_ptr, 3, shift_zh).font = bold_font
            for col_off, d_iso in enumerate(dates, start=4):
                rec = bundle['grid_lookup'].get((cid, shift_lower, d_iso))
                val = ''
                if rec and rec['status'] == '執勤':
                    val = rec['driver']
                elif rec and rec['driver'] in ('無司機日', '無司機夜'):
                    val = rec['driver']
                c = ws3.cell(r_ptr, col_off, val)
                c.font = cell_font
                c.border = thin_border
                c.alignment = Alignment(horizontal='center', vertical='center')
                if not val or val in ('無司機日', '無司機夜'):
                    c.fill = noduty_fill
                elif rec and rec['driver_type'] == 'UM':
                    c.fill = um_fill
                elif shift_lower == 'day':
                    c.fill = day_fill
                else:
                    c.fill = night_fill
            for ci in range(1, 4):
                ws3.cell(r_ptr, ci).border = thin_border
                ws3.cell(r_ptr, ci).alignment = Alignment(horizontal='center', vertical='center')
            r_ptr += 1

    ws3.column_dimensions['A'].width = 10
    ws3.column_dimensions['B'].width = 12
    ws3.column_dimensions['C'].width = 8
    for col_off in range(4, 4 + len(dates)):
        ws3.column_dimensions[get_column_letter(col_off)].width = 11
    ws3.freeze_panes = 'D2'

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_month_roster_bytes(db_path: str = DB_PATH, year_month: str = '2026-12', fmt: str = 'xlsx') -> bytes:
    """依月份動態產出指定格式 ('json' | 'csv' | 'xlsx') 司機班表位元組內容。"""
    fmt_l = (fmt or 'xlsx').strip().lower()
    bundle = _load_month_roster_bundle(db_path, year_month)

    if fmt_l == 'json':
        out_obj = {
            'year_month': bundle['year_month'],
            'days_in_month': bundle['days_in_month'],
            'total_rows': bundle['total_rows'],
            'plate_map': bundle['plate_map'],
            'car_u_summary': bundle['car_u_summary'],
            'streak_warnings': bundle['streak_warnings'],
            'driver_stats': bundle['driver_stats'],
            'rows': bundle['records'],
            'driver_roster': bundle['records'],
        }
        return json.dumps(out_obj, ensure_ascii=False, indent=2).encode('utf-8')

    if fmt_l == 'csv':
        sio = io.StringIO()
        fields = ['date', 'weekday', 'shift', 'shift_zh', 'car_id', 'car_name', 'plate', 'status', 'driver', 'driver_type', 'confidence']
        writer = csv.DictWriter(sio, fieldnames=fields, extrasaction='ignore', lineterminator='\n')
        writer.writeheader()
        for rec in bundle['records']:
            writer.writerow(rec)
        return sio.getvalue().encode('utf-8-sig')

    if fmt_l == 'xlsx':
        return _build_roster_xlsx_bytes(bundle)

    raise ValueError(f"不支援的匯出格式: {fmt!r}（僅支援 json / csv / xlsx）")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='動態月份司機排班明細與矩陣匯出器')
    parser.add_argument('--db', default=DB_PATH, help='SQLite 資料庫路徑')
    parser.add_argument('--month', required=True, help='目標月份 YYYY-MM')
    parser.add_argument('--format', default='xlsx', choices=['xlsx', 'csv', 'json'], help='匯出格式')
    parser.add_argument('--out', default='', help='輸出檔案路徑')
    args = parser.parse_args()

    payload = export_month_roster_bytes(args.db, args.month, args.format)
    ym_compact = args.month.replace('-', '')
    out_path = args.out or f"driver_roster_{ym_compact}.{args.format}"
    with open(out_path, 'wb') as f:
        f.write(payload)
    print(f"已匯出 {args.month} ({args.format}) 至 {out_path} ({len(payload)} bytes)")
