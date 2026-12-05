# -*- coding: utf-8 -*-
"""
半導體廠區物流排程 - 實際營運出勤與動態運能計算引擎 (Actual Operations Engine)
支援多月份蜂巢式架構 (YYYY-MM)、動態 28~31 天、月度車牌綁定、
normal / planned_suspend 雙口徑運能趨勢計算與 ALLOWED_TABLES 安全防護 (CHK-R02)。
"""

import calendar
import json
import os
import re
import sqlite3
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from validator import parse_od_pairs, norm_fab

DB_PATH = os.path.join(BASE_DIR, 'logistics.db')

ALLOWED_TABLES = {'schedules', 'schedules_plan2', 'schedules_plan3'}
ALLOWED_PLANS = {'original', 'plan2', 'plan3'}
TABLE_TO_PLAN = {
    'schedules': 'original',
    'schedules_plan2': 'plan2',
    'schedules_plan3': 'plan3',
}
PLAN_TO_TABLE = {v: k for k, v in TABLE_TO_PLAN.items()}

YM_RE = re.compile(r'^\d{4}-(0[1-9]|1[0-2])$')
DATE_RE = re.compile(r'^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$')

_SAFE_INSPECT_TABLES = ALLOWED_TABLES | {
    'cars', 'fabs', 'demand_matrix', 'driver_roster',
    'monthly_plans', 'demand_raw_inputs', 'plan_schedules',
    'daily_ops_calendar', 'audit_snapshots',
}


def _validate_table(table_name):
    if table_name not in ALLOWED_TABLES:
        raise ValueError(f"Unauthorized schedule table: {table_name!r}")
    return table_name


def _validate_plan(plan_code):
    if plan_code is not None and plan_code not in ALLOWED_PLANS:
        raise ValueError(f"Unauthorized plan_code: {plan_code!r}")
    return plan_code


def _validate_year_month(year_month):
    if not isinstance(year_month, str) or not YM_RE.match(year_month):
        raise ValueError(f"Invalid year_month (expected YYYY-MM): {year_month!r}")
    return year_month


def _validate_date_str(date_str):
    if not isinstance(date_str, str) or not DATE_RE.match(date_str):
        raise ValueError(f"Invalid date_str (expected YYYY-MM-DD): {date_str!r}")
    y, m, d = map(int, date_str.split('-'))
    max_d = calendar.monthrange(y, m)[1]
    if d > max_d:
        raise ValueError(f"Date out of range for month {y:04d}-{m:02d}: {date_str!r}")
    return date_str


def _table_exists(conn, table_name):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_has_column(conn, table_name, col_name):
    if table_name not in _SAFE_INSPECT_TABLES:
        raise ValueError(f"Unauthorized table inspection: {table_name!r}")
    if not _table_exists(conn, table_name):
        return False
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()]
    return col_name in cols


def _resolve_year_month(conn, year_month=None, date_str=None):
    if year_month is not None:
        ym = _validate_year_month(year_month)
        if date_str is not None:
            _validate_date_str(date_str)
            if date_str[:7] != ym:
                raise ValueError(f"date_str {date_str!r} does not match year_month {ym!r}")
        return ym

    if date_str is not None:
        _validate_date_str(date_str)
        return date_str[:7]

    if _table_exists(conn, 'monthly_plans'):
        row = conn.execute("SELECT year_month FROM monthly_plans ORDER BY year_month DESC LIMIT 1").fetchone()
        if row and row[0] and YM_RE.match(row[0]):
            return row[0]

    if _table_exists(conn, 'driver_roster'):
        row = conn.execute("SELECT MAX(substr(date, 1, 7)) FROM driver_roster").fetchone()
        if row and row[0] and YM_RE.match(row[0]):
            return row[0]

    if _table_has_column(conn, 'demand_matrix', 'year_month'):
        row = conn.execute("SELECT MAX(year_month) FROM demand_matrix").fetchone()
        if row and row[0] and YM_RE.match(row[0]):
            return row[0]

    raise ValueError("Unable to resolve year_month from arguments or database")


def _resolve_plate_map(conn, year_month):
    """Priority: (1) non-empty driver_roster.plate -> (2) monthly_plans.plate_map_json -> (3) cars.plate_no."""
    plate_map = {}

    if _table_exists(conn, 'cars'):
        has_plate_no = _table_has_column(conn, 'cars', 'plate_no')
        for r in conn.execute("SELECT * FROM cars").fetchall():
            rd = dict(r)
            p = rd.get('plate_no') if has_plate_no else rd.get('plate', '')
            if p:
                plate_map[rd['id']] = p

    if _table_exists(conn, 'monthly_plans'):
        mp_row = conn.execute(
            "SELECT plate_map_json FROM monthly_plans WHERE year_month = ?",
            (year_month,),
        ).fetchone()
        if mp_row and mp_row[0]:
            try:
                parsed = json.loads(mp_row[0])
                if isinstance(parsed, dict):
                    for cid, p in parsed.items():
                        if p:
                            plate_map[cid] = p
            except Exception:
                pass

    if _table_exists(conn, 'driver_roster'):
        if _table_has_column(conn, 'driver_roster', 'year_month'):
            r_rows = conn.execute(
                "SELECT car_id, plate FROM driver_roster WHERE year_month = ? AND plate IS NOT NULL AND trim(plate) != ''",
                (year_month,),
            ).fetchall()
        else:
            r_rows = conn.execute(
                "SELECT car_id, plate FROM driver_roster WHERE substr(date, 1, 7) = ? AND plate IS NOT NULL AND trim(plate) != ''",
                (year_month,),
            ).fetchall()
        for r in r_rows:
            plate_map[r[0]] = r[1]

    return plate_map


def _fetch_schedule_rows(conn, year_month, table_name='schedules', plan_code=None, extra_where='', args=(), order_by=''):
    _validate_table(table_name)
    _validate_plan(plan_code)

    eff_plan = plan_code or TABLE_TO_PLAN[table_name]
    eff_table = PLAN_TO_TABLE[eff_plan] if plan_code else table_name

    use_plan_schedules = False
    if _table_exists(conn, 'plan_schedules'):
        cnt = conn.execute(
            "SELECT COUNT(*) FROM plan_schedules WHERE year_month = ? AND plan_code = ?",
            (year_month, eff_plan),
        ).fetchone()[0]
        if cnt > 0:
            use_plan_schedules = True

    if use_plan_schedules:
        sql = f"SELECT * FROM plan_schedules WHERE year_month = ? AND plan_code = ? {extra_where} {order_by}"
        rows = conn.execute(sql, [year_month, eff_plan] + list(args)).fetchall()
        return [dict(r) for r in rows], 'plan_schedules'

    sql = f"SELECT * FROM {eff_table} WHERE 1=1 {extra_where} {order_by}"
    rows = conn.execute(sql, list(args)).fetchall()
    return [dict(r) for r in rows], 'legacy_fallback'


def _get_day_ops_mode(conn, year_month, date_str):
    if _table_exists(conn, 'daily_ops_calendar'):
        row = conn.execute(
            "SELECT ops_mode, note FROM daily_ops_calendar WHERE year_month = ? AND date = ?",
            (year_month, date_str),
        ).fetchone()
        if row:
            return row['ops_mode'], (row['note'] or '')
    return 'normal', ''


def evaluate_actual_operations(db_path=DB_PATH, date_str=None, shift='all', table_name='schedules', year_month=None, plan_code=None):
    """
    動態營運模式評估核心
    :param db_path: SQLite 資料庫路徑
    :param date_str: 營運日期 (YYYY-MM-DD)
    :param shift: 班別 ('all', 'day', 'night')
    :param table_name: 基準排程表 ('schedules_plan3', 'schedules_plan2', 'schedules')
    :param year_month: 指定月份 ('YYYY-MM')
    :param plan_code: 指定方案代碼 ('original', 'plan2', 'plan3')
    """
    _validate_table(table_name)
    _validate_plan(plan_code)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        ym = _resolve_year_month(conn, year_month=year_month, date_str=date_str)
        if date_str is None:
            date_str = f"{ym}-01"

        ops_mode, ops_note = _get_day_ops_mode(conn, ym, date_str)
        is_planned_suspend = (ops_mode == 'planned_suspend')
        plate_map = _resolve_plate_map(conn, ym)

        # 1. 查詢司機排班出勤狀態
        roster_query = "SELECT * FROM driver_roster WHERE date = ?"
        roster_args = [date_str]
        if _table_has_column(conn, 'driver_roster', 'year_month'):
            roster_query += " AND year_month = ?"
            roster_args.append(ym)
        if shift in ['day', 'night']:
            roster_query += " AND lower(shift) = ?"
            roster_args.append(shift)

        roster_rows = conn.execute(roster_query, roster_args).fetchall()

        active_cars = set()
        car_roster_map = {}

        for r in roster_rows:
            cid = r['car_id']
            resolved_plate = r['plate'] or plate_map.get(cid, '—')
            if cid not in car_roster_map:
                car_roster_map[cid] = {
                    'car_id': cid,
                    'car_name': r['car_name'],
                    'driver': r['driver'],
                    'plate': resolved_plate,
                    'plate_no': resolved_plate,
                    'status': r['status'],
                    'shift': r['shift'],
                    'shift_zh': r['shift_zh'],
                }
            else:
                if r['status'] == '執勤':
                    car_roster_map[cid]['status'] = '執勤'
                    car_roster_map[cid]['driver'] = r['driver']
                    car_roster_map[cid]['plate'] = resolved_plate
                    car_roster_map[cid]['plate_no'] = resolved_plate

            if r['status'] == '執勤':
                active_cars.add(cid)

        # 2. 查詢排程站點 (依據 active_cars 與 shift，優先路由 plan_schedules)
        extra_where = ""
        sched_args = []
        if shift in ['day', 'night']:
            extra_where = " AND shift = ?"
            sched_args.append(shift)

        sched_rows, schedule_source = _fetch_schedule_rows(
            conn, ym, table_name=table_name, plan_code=plan_code,
            extra_where=extra_where, args=sched_args,
        )

        corridor_cap_total = {}
        corridor_cap_no_u = {}
        u_boost_batches = 0

        for row in sched_rows:
            cid = row['car_id']
            if shift == 'all':
                row_shift = row['shift'].lower()
                is_active_for_shift = any(
                    r['car_id'] == cid and r['shift'].lower() == row_shift and r['status'] == '執勤'
                    for r in roster_rows
                )
                if not is_active_for_shift:
                    continue
            else:
                if cid not in active_cars:
                    continue

            flows = parse_od_pairs(row)
            for (orig, dest, batches) in flows:
                k = f"{orig} ➔ {dest}"
                corridor_cap_total[k] = corridor_cap_total.get(k, 0) + batches
                if cid == 'Car_U':
                    u_boost_batches += batches
                else:
                    corridor_cap_no_u[k] = corridor_cap_no_u.get(k, 0) + batches

        # 3. 查詢走廊基準需求 (依 year_month 隔離)
        if _table_has_column(conn, 'demand_matrix', 'year_month'):
            demands = conn.execute(
                "SELECT from_fab, to_fab, demand_batches FROM demand_matrix WHERE year_month = ? AND demand_batches > 0",
                (ym,),
            ).fetchall()
        else:
            demands = conn.execute(
                "SELECT from_fab, to_fab, demand_batches FROM demand_matrix WHERE demand_batches > 0"
            ).fetchall()
    finally:
        conn.close()

    corridor_results = []
    overloaded_count = 0
    tight_count = 0
    normal_count = 0
    total_demand = 0
    nominal_total_demand = 0
    total_capacity = sum(corridor_cap_total.values())

    for d in demands:
        orig = norm_fab(d['from_fab'])
        dest = norm_fab(d['to_fab'])
        k = f"{orig} ➔ {dest}"

        daily_d = d['demand_batches']
        nominal_shift_d = daily_d if shift == 'all' else round(daily_d * 0.5)
        nominal_total_demand += nominal_shift_d
        shift_d = 0 if is_planned_suspend else nominal_shift_d
        total_demand += shift_d

        cap = corridor_cap_total.get(k, 0)
        cap_no_u = corridor_cap_no_u.get(k, 0)
        u_contrib = cap - cap_no_u

        if is_planned_suspend:
            util = 0.0
            is_over = False
            is_tight = False
            normal_count += 1
            status = 'PLANNED_SUSPEND'
        else:
            if cap > 0:
                util = round(shift_d / cap * 100, 1)
            else:
                util = 999.9 if shift_d > 0 else 0.0

            is_over = (util > 100.0) or (shift_d > 0 and cap == 0)
            is_tight = (not is_over) and (util > 85.0)

            if is_over:
                overloaded_count += 1
                status = 'OVERLOADED'
            elif is_tight:
                tight_count += 1
                status = 'TIGHT'
            else:
                normal_count += 1
                status = 'NORMAL'

        corridor_results.append({
            'corridor': k,
            'from_fab': d['from_fab'],
            'to_fab': d['to_fab'],
            'demand': shift_d,
            'nominal_demand': nominal_shift_d,
            'capacity': cap,
            'u_contrib': u_contrib,
            'utilization': util,
            'is_overloaded': is_over,
            'shortfall': max(0, shift_d - cap),
            'status': status,
        })

    corridor_results.sort(key=lambda x: x['utilization'], reverse=True)

    valid_utils = [c['utilization'] for c in corridor_results if c['utilization'] < 900]
    max_util = max(valid_utils) if valid_utils else 0.0
    avg_util = round(sum(valid_utils) / len(valid_utils), 1) if valid_utils else 0.0

    return {
        'status': 'success',
        'year_month': ym,
        'date': date_str,
        'shift': shift,
        'table': table_name,
        'plan_code': plan_code or TABLE_TO_PLAN[table_name],
        'schedule_source': schedule_source,
        'ops_mode': ops_mode,
        'ops_note': ops_note,
        'is_planned_suspend': is_planned_suspend,
        'active_cars': sorted(list(active_cars)),
        'total_active_cars': len(active_cars),
        'u_car_active': ('Car_U' in active_cars),
        'u_boost_batches': u_boost_batches,
        'car_roster': car_roster_map,
        'total_demand': total_demand,
        'nominal_demand': nominal_total_demand,
        'total_capacity': total_capacity,
        'overloaded_count': overloaded_count,
        'tight_count': tight_count,
        'normal_count': normal_count,
        'max_utilization': max_util,
        'avg_utilization': avg_util,
        'corridors': corridor_results,
    }


def get_actual_cars(db_path=DB_PATH, date_str=None, shift='all', year_month=None):
    """回傳指定日期與班別下的車輛出勤名單 (包含月度車牌綁定與 Car U 動態支援狀態)"""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        ym = _resolve_year_month(conn, year_month=year_month, date_str=date_str)
        if date_str is None:
            date_str = f"{ym}-01"

        plate_map = _resolve_plate_map(conn, ym)
        cars = [dict(r) for r in conn.execute("SELECT * FROM cars ORDER BY id").fetchall()]

        roster_query = "SELECT * FROM driver_roster WHERE date = ?"
        args = [date_str]
        if _table_has_column(conn, 'driver_roster', 'year_month'):
            roster_query += " AND year_month = ?"
            args.append(ym)
        if shift in ['day', 'night']:
            roster_query += " AND lower(shift) = ?"
            args.append(shift)

        roster_rows = conn.execute(roster_query, args).fetchall()
    finally:
        conn.close()

    roster_by_car = {}
    active_shifts_by_car = {}
    for r in roster_rows:
        cid = r['car_id']
        if r['status'] == '執勤':
            active_shifts_by_car.setdefault(cid, set()).add(r['shift'].lower())
        if cid not in roster_by_car or r['status'] == '執勤':
            roster_by_car[cid] = r

    res_cars = []
    for c in cars:
        cid = c['id']
        r_info = roster_by_car.get(cid)
        fallback_plate = plate_map.get(cid) or c.get('plate_no', '')
        if r_info:
            c['driver'] = r_info['driver']
            resolved_plate = r_info['plate'] or fallback_plate
            c['plate'] = resolved_plate
            c['plate_no'] = resolved_plate
            c['status'] = r_info['status']
            c['is_active'] = 1 if r_info['status'] == '執勤' else 0
        else:
            c['driver'] = '未排班'
            c['plate'] = fallback_plate
            c['plate_no'] = fallback_plate
            c['is_active'] = 0
            c['status'] = '無班次'

        if cid == 'Car_U':
            act_shifts = active_shifts_by_car.get('Car_U', set())
            if 'day' in act_shifts and 'night' in act_shifts:
                c['badge'] = '★ 日夜班投入支援'
            elif 'day' in act_shifts:
                c['badge'] = '★ 日班投入支援'
            elif 'night' in act_shifts:
                c['badge'] = '★ 夜班投入支援'
            else:
                c['badge'] = '待命備援'
        res_cars.append(c)

    return res_cars


def get_actual_schedules(db_path=DB_PATH, date_str=None, shift=None, car_id=None, fab=None, mode=None, search=None, base_table='schedules', year_month=None, plan_code=None):
    """依據司機真實出勤動態生成站點排程 (包含 Car U 站點，過濾停駛車輛)"""
    _validate_table(base_table)
    _validate_plan(plan_code)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        ym = _resolve_year_month(conn, year_month=year_month, date_str=date_str)
        if date_str is None:
            date_str = f"{ym}-01"

        plate_map = _resolve_plate_map(conn, ym)

        roster_query = "SELECT * FROM driver_roster WHERE date = ?"
        roster_args = [date_str]
        if _table_has_column(conn, 'driver_roster', 'year_month'):
            roster_query += " AND year_month = ?"
            roster_args.append(ym)
        roster_rows = conn.execute(roster_query, roster_args).fetchall()

        active_keys = set()
        roster_map = {}
        for r in roster_rows:
            key = (r['car_id'], r['shift'].lower())
            roster_map[key] = r
            if r['status'] == '執勤':
                active_keys.add(key)

        extra_where = ""
        args = []

        if car_id and car_id != 'ALL':
            extra_where += " AND car_id = ?"
            args.append(car_id)

        if shift and shift != 'all':
            extra_where += " AND shift = ?"
            args.append(shift)

        if fab and fab != 'ALL':
            extra_where += " AND fab_code = ?"
            args.append(fab)

        if mode and mode != 'ALL':
            extra_where += " AND mode LIKE ?"
            args.append(f"%{mode}%")

        if search:
            extra_where += " AND (cargo_cmd LIKE ? OR sop_details LIKE ? OR station_location LIKE ? OR od_flow LIKE ?)"
            term = f"%{search}%"
            args.extend([term, term, term, term])

        if car_id and car_id != 'ALL':
            order_by = 'ORDER BY CASE WHEN shift="day" THEN 0 ELSE 1 END, stop_no ASC'
        else:
            if shift == 'night':
                order_by = 'ORDER BY (arr_min - 1175 + 1440) % 1440 ASC'
            elif shift == 'day':
                order_by = 'ORDER BY arr_min ASC'
            else:
                order_by = 'ORDER BY (CASE WHEN shift="day" THEN arr_min WHEN shift="night" AND arr_min >= 455 THEN arr_min ELSE arr_min + 1440 END) ASC'

        raw_rows, _ = _fetch_schedule_rows(
            conn, ym, table_name=base_table, plan_code=plan_code,
            extra_where=extra_where, args=args, order_by=order_by,
        )
    finally:
        conn.close()

    filtered_rows = []
    for d in raw_rows:
        cid = d['car_id']
        s_lower = d['shift'].lower()
        key = (cid, s_lower)

        r_info = roster_map.get(key)
        is_active = (key in active_keys)

        if r_info:
            resolved_plate = r_info['plate'] or plate_map.get(cid, '—')
            d['driver_name'] = r_info['driver']
            d['plate_no'] = resolved_plate
            d['plate'] = resolved_plate
            d['driver_status'] = r_info['status']
            d['is_active_trip'] = 1 if is_active else 0
        else:
            fallback_plate = plate_map.get(cid, '—')
            d['driver_name'] = '未排班'
            d['plate_no'] = fallback_plate
            d['plate'] = fallback_plate
            d['driver_status'] = '無班次'
            d['is_active_trip'] = 0

        if (car_id and car_id != 'ALL') or is_active:
            filtered_rows.append(d)

    return filtered_rows


def get_actual_fab_analysis(db_path=DB_PATH, date_str=None, fab_code='ALL', shift='all', base_table='schedules', year_month=None, plan_code=None):
    """依據指定日期的真實出勤，動態計算特定廠區或全網各廠區之班次進站與時序間隔 (包含 Car U，剔除停駛車次)"""
    _validate_table(base_table)
    _validate_plan(plan_code)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        ym = _resolve_year_month(conn, year_month=year_month, date_str=date_str)
        if date_str is None:
            date_str = f"{ym}-01"

        plate_map = _resolve_plate_map(conn, ym)

        roster_query = "SELECT * FROM driver_roster WHERE date = ?"
        roster_args = [date_str]
        if _table_has_column(conn, 'driver_roster', 'year_month'):
            roster_query += " AND year_month = ?"
            roster_args.append(ym)

        roster_rows = conn.execute(roster_query, roster_args).fetchall()
        active_shift_cars = {(r['car_id'], r['shift'].lower()) for r in roster_rows if r['status'] == '執勤'}
        roster_info = {(r['car_id'], r['shift'].lower()): r for r in roster_rows}

        extra_where = " AND is_break = 0"
        args = []
        if fab_code != 'ALL':
            extra_where += " AND fab_code = ?"
            args.append(fab_code)
        if shift != 'all':
            extra_where += " AND shift = ?"
            args.append(shift)

        if shift == 'day':
            order_by = 'ORDER BY arr_min ASC'
        elif shift == 'night':
            order_by = 'ORDER BY (arr_min - 1175 + 1440) % 1440 ASC'
        else:
            order_by = 'ORDER BY (CASE WHEN shift="day" THEN arr_min WHEN shift="night" AND arr_min >= 455 THEN arr_min ELSE arr_min + 1440 END) ASC'

        raw_visits, _ = _fetch_schedule_rows(
            conn, ym, table_name=base_table, plan_code=plan_code,
            extra_where=extra_where, args=args, order_by=order_by,
        )
    finally:
        conn.close()

    visits = []
    for v in raw_visits:
        key = (v['car_id'], v['shift'].lower())
        if key in active_shift_cars:
            r = roster_info.get(key)
            if r:
                resolved_plate = r['plate'] or plate_map.get(v['car_id'], '')
                v['driver_name'] = r['driver']
                v['plate_no'] = resolved_plate
                v['plate'] = resolved_plate
            visits.append(v)

    def get_timeline_pos(v):
        if v['shift'] == 'day':
            return v['arr_min']
        return v['arr_min'] if v['arr_min'] >= 455 else v['arr_min'] + 1440

    headways = []
    for i in range(1, len(visits)):
        curr_t = get_timeline_pos(visits[i])
        prev_t = get_timeline_pos(visits[i - 1])
        diff = curr_t - prev_t
        if diff >= 0:
            headways.append({
                'from_car': visits[i - 1]['car_name'],
                'to_car': visits[i]['car_name'],
                'headway_min': diff,
                'time': visits[i]['arr_time'],
            })
            visits[i]['headway_from_prev'] = diff
        else:
            visits[i]['headway_from_prev'] = 0

    if visits:
        visits[0]['headway_from_prev'] = 0

    avg_hw = round(sum(h['headway_min'] for h in headways) / len(headways), 1) if headways else 0
    min_hw = min((h['headway_min'] for h in headways), default=0)
    max_hw = max((h['headway_min'] for h in headways), default=0)

    cars_count = {}
    for v in visits:
        cars_count[v['car_name']] = cars_count.get(v['car_name'], 0) + 1

    mode_count = {}
    for v in visits:
        m = '專車' if '專車' in v['mode'] else ('環廠' if '環廠' in v['mode'] or '小環' in v['mode'] else '外廠/其他')
        mode_count[m] = mode_count.get(m, 0) + 1

    total_cap = sum(v['capacity_batches'] for v in visits)
    destinations = list(set(v['dest_fab'] for v in visits if v['dest_fab']))

    fleet_status = {}
    for cid in ['Car_A', 'Car_B', 'Car_C', 'Car_D', 'Car_E', 'Car_U']:
        cname = cid.replace('_', ' ')
        day_act = (cid, 'day') in active_shift_cars
        night_act = (cid, 'night') in active_shift_cars
        if shift == 'all':
            is_act = day_act or night_act
        else:
            is_act = (cid, shift.lower()) in active_shift_cars
        fleet_status[cname] = {
            'is_active': is_act,
            'day_active': day_act,
            'night_active': night_act,
            'visits_here': cars_count.get(cname, 0),
        }

    return {
        'year_month': ym,
        'fab_code': fab_code,
        'shift': shift,
        'date': date_str,
        'total_visits': len(visits),
        'visits': visits,
        'headways': headways,
        'avg_headway_min': avg_hw,
        'expected_wait_min': round(avg_hw / 2, 1) if avg_hw > 0 else 0,
        'min_headway_min': min_hw,
        'max_headway_min': max_hw,
        'total_capacity': total_cap,
        'cars_count': cars_count,
        'mode_count': mode_count,
        'destinations': destinations,
        'fleet_status': fleet_status,
    }


def get_monthly_capacity_trend(db_path=DB_PATH, table_name='schedules', year_month=None, plan_code=None):
    """
    計算動態全月 (28~31天) 實際動態運能趨勢與雙口徑統計（正常營運日 vs 計畫暫停運送日 vs 全月總覽）。
    明確區分 planned_suspend 與非計畫性缺車。
    """
    _validate_table(table_name)
    _validate_plan(plan_code)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        ym = _resolve_year_month(conn, year_month=year_month)
        y, m = map(int, ym.split('-'))
        days_in_month = calendar.monthrange(y, m)[1]
        dates = [f"{ym}-{d:02d}" for d in range(1, days_in_month + 1)]

        # 1. 取得各車日/夜班額定運能 (優先 plan_schedules)
        sched_rows, schedule_source = _fetch_schedule_rows(
            conn, ym, table_name=table_name, plan_code=plan_code,
            extra_where=" AND is_break = 0",
        )
        car_shift_cap = {'day': {}, 'night': {}}
        for r in sched_rows:
            s = r['shift'].lower()
            if s in car_shift_cap:
                cid = r['car_id']
                car_shift_cap[s][cid] = car_shift_cap[s].get(cid, 0) + int(r['capacity_batches'] or 0)

        # 2. 需求基準 (依 year_month 隔離，零 5742 硬編碼)
        if _table_has_column(conn, 'demand_matrix', 'year_month'):
            demand_row = conn.execute(
                "SELECT COALESCE(SUM(demand_batches), 0) AS tot FROM demand_matrix WHERE year_month = ?",
                (ym,),
            ).fetchone()
        else:
            demand_row = conn.execute("SELECT COALESCE(SUM(demand_batches), 0) AS tot FROM demand_matrix").fetchone()
        tot_demand_24h = int(demand_row['tot']) if (demand_row and demand_row['tot']) else 0
        day_demand = round(tot_demand_24h * 0.5)
        night_demand = round(tot_demand_24h * 0.5)

        # 3. 讀取 daily_ops_calendar (normal / planned_suspend)
        ops_mode_by_date = {}
        if _table_exists(conn, 'daily_ops_calendar'):
            cal_rows = conn.execute(
                "SELECT date, ops_mode FROM daily_ops_calendar WHERE year_month = ?",
                (ym,),
            ).fetchall()
            for cr in cal_rows:
                ops_mode_by_date[cr['date']] = cr['ops_mode']

        # 4. 依真實月份日期遍歷 driver_roster
        roster_by_date = {d: [] for d in dates}
        if _table_has_column(conn, 'driver_roster', 'year_month'):
            r_rows = conn.execute(
                "SELECT date, car_id, shift, status FROM driver_roster WHERE year_month = ?",
                (ym,),
            ).fetchall()
        else:
            r_rows = conn.execute(
                "SELECT date, car_id, shift, status FROM driver_roster WHERE substr(date, 1, 7) = ?",
                (ym,),
            ).fetchall()
        for rr in r_rows:
            if rr['date'] in roster_by_date:
                roster_by_date[rr['date']].append(rr)
    finally:
        conn.close()

    trend_details = []
    day_caps = []
    night_caps = []
    total_caps = []
    demands = []
    fulfillment_rates = []

    normal_dates = []
    planned_suspend_dates = []
    unplanned_shortage_dates = []
    u_car_support_dates = []

    for d in dates:
        roster_rows = roster_by_date.get(d, [])
        ops_mode = ops_mode_by_date.get(d, 'normal')
        is_suspended = (ops_mode == 'planned_suspend')

        day_active = [r['car_id'] for r in roster_rows if r['shift'].lower() == 'day' and r['status'] == '執勤']
        night_active = [r['car_id'] for r in roster_rows if r['shift'].lower() == 'night' and r['status'] == '執勤']

        d_cap = sum(car_shift_cap['day'].get(cid, 0) for cid in day_active)
        n_cap = sum(car_shift_cap['night'].get(cid, 0) for cid in night_active)
        t_cap = d_cap + n_cap

        effective_demand = 0 if is_suspended else tot_demand_24h
        effective_day_demand = 0 if is_suspended else day_demand
        effective_night_demand = 0 if is_suspended else night_demand

        if is_suspended:
            rate = 100.0
        elif effective_demand > 0:
            rate = round(t_cap / effective_demand * 100, 1)
        else:
            rate = 0.0

        u_car_active = ('Car_U' in day_active) or ('Car_U' in night_active)
        reg_day_cnt = sum(1 for c in day_active if c != 'Car_U')
        reg_night_cnt = sum(1 for c in night_active if c != 'Car_U')
        is_unplanned_shortage = (not is_suspended) and (
            reg_day_cnt < 5 or reg_night_cnt < 5 or (tot_demand_24h > 0 and t_cap < tot_demand_24h)
        )

        if is_suspended:
            planned_suspend_dates.append(d)
        else:
            normal_dates.append(d)
        if is_unplanned_shortage:
            unplanned_shortage_dates.append(d)
        if u_car_active:
            u_car_support_dates.append(d)

        day_caps.append(d_cap)
        night_caps.append(n_cap)
        total_caps.append(t_cap)
        demands.append(effective_demand)
        fulfillment_rates.append(rate)

        trend_details.append({
            'date': d,
            'day_cap': d_cap,
            'night_cap': n_cap,
            'total_cap': t_cap,
            'demand': effective_demand,
            'nominal_demand': tot_demand_24h,
            'day_demand': effective_day_demand,
            'night_demand': effective_night_demand,
            'day_gap': d_cap - effective_day_demand,
            'night_gap': n_cap - effective_night_demand,
            'total_gap': t_cap - effective_demand,
            'fulfillment_rate': rate,
            'day_active_count': len(day_active),
            'night_active_count': len(night_active),
            'day_active_cars': day_active,
            'night_active_cars': night_active,
            'ops_mode': ops_mode,
            'is_planned_suspend': is_suspended,
            'is_unplanned_shortage': is_unplanned_shortage,
            'u_car_active': u_car_active,
        })

    avg_daily_cap = round(sum(total_caps) / len(total_caps), 1) if total_caps else 0.0
    max_daily_cap = max(total_caps) if total_caps else 0
    min_daily_cap = min(total_caps) if total_caps else 0
    avg_rate = round(sum(fulfillment_rates) / len(fulfillment_rates), 1) if fulfillment_rates else 0.0

    normal_details = [dt for dt in trend_details if not dt['is_planned_suspend']]
    normal_caps = [dt['total_cap'] for dt in normal_details]
    normal_rates = [dt['fulfillment_rate'] for dt in normal_details]

    days_above = sum(1 for dt in normal_details if dt['total_cap'] >= tot_demand_24h)
    days_below = sum(1 for dt in normal_details if dt['total_cap'] < tot_demand_24h)

    normal_days_count = len(normal_details)
    planned_suspend_days_count = len(trend_details) - normal_days_count
    normal_avg_cap = round(sum(normal_caps) / normal_days_count, 1) if normal_days_count else 0.0
    normal_min_cap = min(normal_caps) if normal_caps else 0
    normal_max_cap = max(normal_caps) if normal_caps else 0
    normal_avg_rate = round(sum(normal_rates) / normal_days_count, 1) if normal_days_count else 0.0
    normal_compliance_rate = round(days_above / normal_days_count * 100, 1) if normal_days_count else 0.0

    base_caps_day = sum(car_shift_cap['day'].get(f"Car_{c}", 0) for c in ['A', 'B', 'C', 'D', 'E'])
    base_caps_night = sum(car_shift_cap['night'].get(f"Car_{c}", 0) for c in ['A', 'B', 'C', 'D', 'E'])
    baseline_cap_24h = base_caps_day + base_caps_night

    return {
        'status': 'success',
        'year_month': ym,
        'days_in_month': days_in_month,
        'table': table_name,
        'plan_code': plan_code or TABLE_TO_PLAN[table_name],
        'schedule_source': schedule_source,
        'total_demand_24h': tot_demand_24h,
        'nominal_demand_24h': tot_demand_24h,
        'day_demand': day_demand,
        'night_demand': night_demand,
        'baseline_cap_24h': baseline_cap_24h,
        'dates': dates,
        'day_caps': day_caps,
        'night_caps': night_caps,
        'total_caps': total_caps,
        'demands': demands,
        'fulfillment_rates': fulfillment_rates,
        'details': trend_details,
        'monthly_stats': {
            'avg_daily_cap': avg_daily_cap,
            'full_month_avg_cap': avg_daily_cap,
            'max_daily_cap': max_daily_cap,
            'min_daily_cap': min_daily_cap,
            'avg_fulfillment_rate': avg_rate,
            'days_above_demand': days_above,
            'days_below_demand': days_below,
            'normal_days_count': normal_days_count,
            'planned_suspend_days_count': planned_suspend_days_count,
            'normal_days_avg_cap': normal_avg_cap,
            'normal_days_min_cap': normal_min_cap,
            'normal_days_max_cap': normal_max_cap,
            'normal_days_avg_fulfillment_rate': normal_avg_rate,
            'normal_days_above_demand': days_above,
            'normal_days_below_demand': days_below,
            'normal_days_compliance_rate': normal_compliance_rate,
            'unplanned_shortage_days_count': len(unplanned_shortage_dates),
            'u_car_support_days_count': len(u_car_support_dates),
            'normal_dates': normal_dates,
            'planned_suspend_dates': planned_suspend_dates,
            'unplanned_shortage_dates': unplanned_shortage_dates,
            'u_car_support_dates': u_car_support_dates,
        },
    }
