#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Multi-Month Hive Architecture Migration & 2026-12 Onboarding Script (M1: F3, F4, F5)
Idempotent, single-transaction SQLite schema upgrade:
  - Creates monthly_plans, demand_raw_inputs, plan_schedules, daily_ops_calendar, audit_snapshots
  - Rebuilds demand_matrix and driver_roster with year_month + composite UNIQUE + indexes
  - Drops obsolete schedules_test* tables
  - Losslessly migrates 2026-11 data (preserving schedules, schedules_plan2, schedules_plan3)
  - Onboards 2026-12 (Format 2 demand = 6,454 batches, 31-day roster = 372 rows, planned_suspend 12/07-12/10)
"""

import calendar
import datetime
import json
import math
import os
import sqlite3
import sys

from paths import DB_PATH as DEFAULT_DB_PATH, resolve_data_file

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

PLATE_MAP_202611 = {
    'Car_A': 'KPC-6593',
    'Car_B': 'KPC-6586',
    'Car_C': 'KPC-6588',
    'Car_D': 'KPA-7309',
    'Car_E': 'KPC-6131',
    'Car_U': 'RGE-2107',
}

PLATE_MAP_202612 = {
    'Car_A': 'KPC-6586',
    'Car_B': 'KPC-6588',
    'Car_C': 'KPA-7309',
    'Car_D': 'KPC-6593',
    'Car_E': 'KPC-6131',
    'Car_U': 'RGE-2107',
}

# 2026-12 Format 2 (6x6 uni-directional outsourcing raw matrix, lot_size=22, grand total=3,083)
RAW_202612_FORMAT2 = {
    'fabs': ['8AB', '8C', '8D', '8E', '8F', '8S'],
    'matrix': {
        '8AB': {'8AB': 0, '8C': 0, '8D': 0, '8E': 23, '8F': 33, '8S': 9},
        '8C':  {'8AB': 0, '8C': 0, '8D': 0, '8E': 5,  '8F': 10, '8S': 78},
        '8D':  {'8AB': 0, '8C': 0, '8D': 0, '8E': 3,  '8F': 5,  '8S': 12},
        '8E':  {'8AB': 328, '8C': 50, '8D': 364, '8E': 0, '8F': 7, '8S': 234},
        '8F':  {'8AB': 633, '8C': 161, '8D': 400, '8E': 31, '8F': 0, '8S': 621},
        '8S':  {'8AB': 40, '8C': 4, '8D': 4, '8E': 10, '8F': 18, '8S': 0},
    },
}

OUTER_QUOTAS_202612 = {
    '嘉晶篤行': 96,
    '嘉晶創新': 48,
}

UM_DRIVERS = {'洪志成', '吳忠信', '何學禮', '陳俊宏'}

# 2026-12 31-day Driver Roster (Day, Night) per Car_A..Car_U
ROSTER_202612_RAW = {
    '2026-12-01': {'Car_A': ('陳紹群', '黃煜程'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('李煒', '陳紹豐'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('張立辰', '黃浩銓'), 'Car_U': (None, None)},
    '2026-12-02': {'Car_A': ('謝芳羽', '黃煜程'), 'Car_B': ('李本彬', '陳紹豐'), 'Car_C': ('李煒', '葉天誠'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('張立辰', None), 'Car_U': (None, '洪志成')},
    '2026-12-03': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '黃朝裕'), 'Car_C': ('李煒', '陳紹豐'), 'Car_D': ('張立辰', '黃煜程'), 'Car_E': (None, None), 'Car_U': ('吳忠信', '洪志成')},
    '2026-12-04': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('李煒', '黃浩銓'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('謝芳羽', None), 'Car_U': (None, '何學禮')},
    '2026-12-05': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('李本彬', '陳紹豐'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': (None, '葉天誠'), 'Car_U': ('吳忠信', None)},
    '2026-12-06': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '陳紹豐'), 'Car_C': ('謝芳羽', '葉天誠'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('張立辰', None), 'Car_U': (None, '洪志成')},
    '2026-12-07': {'Car_A': ('李本彬', '黃浩銓'), 'Car_B': ('詹桂榮', '陳紹豐'), 'Car_C': (None, None), 'Car_D': (None, None), 'Car_E': (None, None), 'Car_U': (None, None)},
    '2026-12-08': {'Car_A': ('無司機日', '無司機夜'), 'Car_B': (None, None), 'Car_C': (None, None), 'Car_D': (None, None), 'Car_E': (None, None), 'Car_U': (None, None)},
    '2026-12-09': {'Car_A': ('無司機日', '黃煜程'), 'Car_B': (None, None), 'Car_C': (None, None), 'Car_D': (None, None), 'Car_E': (None, None), 'Car_U': (None, None)},
    '2026-12-10': {'Car_A': ('陳紹群', '陳紹豐'), 'Car_B': ('李煒', '葉天誠'), 'Car_C': (None, None), 'Car_D': (None, None), 'Car_E': (None, None), 'Car_U': (None, None)},
    '2026-12-11': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '黃朝裕'), 'Car_C': ('李煒', '葉天誠'), 'Car_D': ('詹桂榮', '黃煜程'), 'Car_E': ('謝芳羽', None), 'Car_U': (None, '洪志成')},
    '2026-12-12': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('謝芳羽', '黃煜程'), 'Car_D': ('詹桂榮', None), 'Car_E': (None, None), 'Car_U': ('吳忠信', '陳俊宏')},
    '2026-12-13': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('李煒', '黃浩銓'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('謝芳羽', None), 'Car_U': (None, '陳俊宏')},
    '2026-12-14': {'Car_A': ('陳紹群', '陳紹豐'), 'Car_B': ('何峻哲', '黃煜程'), 'Car_C': ('李煒', '黃朝裕'), 'Car_D': ('李本彬', '王顥鈞'), 'Car_E': ('謝芳羽', None), 'Car_U': (None, '洪志成')},
    '2026-12-15': {'Car_A': ('謝芳羽', '陳紹豐'), 'Car_B': ('李本彬', '黃朝裕'), 'Car_C': ('李煒', '黃煜程'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('張立辰', None), 'Car_U': (None, '洪志成')},
    '2026-12-16': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('謝芳羽', '黃朝裕'), 'Car_C': ('李煒', '陳紹豐'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('張立辰', '黃浩銓'), 'Car_U': (None, None)},
    '2026-12-17': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('李煒', '陳紹豐'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': (None, '黃浩銓'), 'Car_U': ('吳忠信', None)},
    '2026-12-18': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '黃浩銓'), 'Car_C': ('謝芳羽', '葉天誠'), 'Car_D': ('詹桂榮', '黃煜程'), 'Car_E': ('張立辰', None), 'Car_U': (None, '洪志成')},
    '2026-12-19': {'Car_A': ('謝芳羽', '陳盈忠'), 'Car_B': ('李本彬', '陳紹豐'), 'Car_C': ('李煒', '葉天誠'), 'Car_D': ('張立辰', '黃煜程'), 'Car_E': (None, None), 'Car_U': ('吳忠信', '洪志成')},
    '2026-12-20': {'Car_A': ('陳紹群', '黃煜程'), 'Car_B': ('何峻哲', '陳紹豐'), 'Car_C': ('謝芳羽', '葉天誠'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': (None, None), 'Car_U': ('吳忠信', '洪志成')},
    '2026-12-21': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('何峻哲', '陳紹豐'), 'Car_C': ('謝芳羽', '黃煜程'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('張立辰', None), 'Car_U': (None, '何學禮')},
    '2026-12-22': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '陳紹豐'), 'Car_C': ('李煒', '黃浩銓'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('謝芳羽', None), 'Car_U': (None, '洪志成')},
    '2026-12-23': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '陳紹豐'), 'Car_C': ('李煒', '葉天誠'), 'Car_D': ('謝芳羽', '黃煜程'), 'Car_E': ('張立辰', None), 'Car_U': (None, '洪志成')},
    '2026-12-24': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '黃朝裕'), 'Car_C': ('李煒', '葉天誠'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('張立辰', '黃浩銓'), 'Car_U': (None, None)},
    '2026-12-25': {'Car_A': ('張立辰', '陳盈忠'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('謝芳羽', '葉天誠'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': (None, '黃浩銓'), 'Car_U': ('吳忠信', None)},
    '2026-12-26': {'Car_A': ('陳紹群', '黃煜程'), 'Car_B': ('何峻哲', '陳紹豐'), 'Car_C': ('李煒', '葉天誠'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('謝芳羽', None), 'Car_U': (None, '洪志成')},
    '2026-12-27': {'Car_A': ('陳紹群', '黃煜程'), 'Car_B': ('李本彬', '黃朝裕'), 'Car_C': ('李煒', '陳紹豐'), 'Car_D': ('謝芳羽', '王顥鈞'), 'Car_E': ('張立辰', None), 'Car_U': (None, '洪志成')},
    '2026-12-28': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('謝芳羽', '陳紹豐'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': ('張立辰', None), 'Car_U': (None, '洪志成')},
    '2026-12-29': {'Car_A': ('張立辰', '陳盈忠'), 'Car_B': ('何峻哲', '黃朝裕'), 'Car_C': ('謝芳羽', '陳紹豐'), 'Car_D': ('詹桂榮', '王顥鈞'), 'Car_E': (None, '黃浩銓'), 'Car_U': ('吳忠信', None)},
    '2026-12-30': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '陳紹豐'), 'Car_C': ('李煒', '葉天誠'), 'Car_D': ('謝芳羽', '黃煜程'), 'Car_E': ('張立辰', None), 'Car_U': (None, '洪志成')},
    '2026-12-31': {'Car_A': ('陳紹群', '陳盈忠'), 'Car_B': ('李本彬', '黃朝裕'), 'Car_C': ('李煒', '葉天誠'), 'Car_D': ('詹桂榮', '黃煜程'), 'Car_E': (None, None), 'Car_U': ('吳忠信', '洪志成')},
}

PLANNED_SUSPEND_202612 = {'2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10'}

PLAN_SCHEDULES_COLS = [
    'car_id', 'car_name', 'stop_no', 'shift', 'shift_label', 'fab_code',
    'station_raw', 'station_location', 'mode', 'od_flow', 'origin_fab',
    'dest_fab', 'time_range', 'arr_time', 'dep_time', 'arr_min', 'dep_min',
    'dwell_mins', 'transit_mins', 'cargo_cmd', 'sop_details',
    'capacity_batches', 'is_break',
]


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _table_exists(conn, table_name):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn, table_name):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()]


def _has_unique_index_on(conn, table_name, expected_cols):
    idxs = conn.execute(f"PRAGMA index_list({table_name})").fetchall()
    for idx in idxs:
        if idx['unique']:
            cols = [c['name'] for c in conn.execute(f"PRAGMA index_info({idx['name']})").fetchall()]
            if cols == list(expected_cols):
                return True
    return False


def compute_202612_demand_corridors():
    """Compute the 22 symmetric 24H corridors from Format 2 6x6 + outer quotas."""
    fabs_6 = RAW_202612_FORMAT2['fabs']
    mat = RAW_202612_FORMAT2['matrix']
    raw_total = sum(mat[r][c] for r in fabs_6 for c in fabs_6)
    if raw_total != 3083:
        raise ValueError(f"Expected 2026-12 raw uni-directional total 3083, got {raw_total}")

    merge_map = {
        '8AB': 'FAB8AB',
        '8C': 'FAB8CD',
        '8D': 'FAB8CD',
        '8E': 'FAB8E',
        '8F': 'FAB8F',
        '8S': 'FAB8S',
    }
    merged = {}
    for rf in fabs_6:
        mf = merge_map[rf]
        for cf in fabs_6:
            mt = merge_map[cf]
            if mf == mt:
                continue
            merged[(mf, mt)] = merged.get((mf, mt), 0) + int(mat[rf][cf])

    internal_fabs = ['FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S']
    rows = []
    for i, f1 in enumerate(internal_fabs):
        for f2 in internal_fabs[i + 1:]:
            d24 = merged.get((f1, f2), 0) + merged.get((f2, f1), 0)
            if d24 > 0:
                sh = int(math.ceil(d24 / 2.0))
                rows.append((f1, f2, d24, sh))
                rows.append((f2, f1, d24, sh))

    for outer_fab, quota in OUTER_QUOTAS_202612.items():
        d24 = int(quota)
        sh = int(math.ceil(d24 / 2.0))
        rows.append(('FAB8E', outer_fab, d24, sh))
        rows.append((outer_fab, 'FAB8E', d24, sh))

    rows.sort(key=lambda x: (x[0], x[1]))
    total_24h = sum(r[2] for r in rows)
    if len(rows) != 22 or total_24h != 6454:
        raise ValueError(f"2026-12 corridor validation failed: count={len(rows)}, sum={total_24h}")
    return rows


def build_202612_roster_rows():
    """Build 31 * 6 * 2 = 372 driver_roster rows for 2026-12."""
    rows = []
    cars = ['Car_A', 'Car_B', 'Car_C', 'Car_D', 'Car_E', 'Car_U']
    for day in range(1, 32):
        date_str = f"2026-12-{day:02d}"
        weekday = datetime.datetime.strptime(date_str, '%Y-%m-%d').strftime('%A')
        day_map = ROSTER_202612_RAW[date_str]
        for cid in cars:
            cname = cid.replace('_', ' ')
            d_drv, n_drv = day_map[cid]
            for shift, shift_zh, raw_drv in (('Day', '日班', d_drv), ('Night', '夜班', n_drv)):
                if raw_drv is None:
                    status = '無班次'
                    driver = '無班次'
                    driver_type = '無'
                    plate = ''
                elif raw_drv in ('無司機日', '無司機夜'):
                    status = '無班次'
                    driver = raw_drv
                    driver_type = '無'
                    plate = ''
                else:
                    status = '執勤'
                    driver = raw_drv
                    driver_type = 'UM' if raw_drv in UM_DRIVERS else '聯倉'
                    plate = PLATE_MAP_202612[cid]
                rows.append((
                    '2026-12', date_str, weekday, shift, shift_zh,
                    cid, cname, plate, status, driver, driver_type, 1.0,
                ))
    if len(rows) != 372:
        raise ValueError(f"Expected 372 roster rows for 2026-12, got {len(rows)}")
    return rows


def _ensure_new_tables(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS monthly_plans (
            year_month TEXT PRIMARY KEY,
            days_in_month INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            active_plan TEXT NOT NULL DEFAULT 'plan3',
            lot_size INTEGER NOT NULL DEFAULT 22,
            plate_map_json TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS demand_raw_inputs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year_month TEXT NOT NULL UNIQUE,
            input_format TEXT NOT NULL,
            lot_size INTEGER NOT NULL DEFAULT 22,
            raw_matrix_json TEXT NOT NULL,
            outer_quotas_json TEXT NOT NULL,
            total_raw_lots INTEGER NOT NULL,
            total_24h_batches INTEGER NOT NULL,
            source_file TEXT,
            updated_at TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS plan_schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year_month TEXT NOT NULL,
            plan_code TEXT NOT NULL,
            car_id TEXT NOT NULL,
            car_name TEXT NOT NULL,
            stop_no INTEGER NOT NULL,
            shift TEXT NOT NULL,
            shift_label TEXT NOT NULL,
            fab_code TEXT NOT NULL,
            station_raw TEXT NOT NULL,
            station_location TEXT,
            mode TEXT NOT NULL,
            od_flow TEXT NOT NULL,
            origin_fab TEXT,
            dest_fab TEXT,
            time_range TEXT NOT NULL,
            arr_time TEXT NOT NULL,
            dep_time TEXT NOT NULL,
            arr_min INTEGER NOT NULL,
            dep_min INTEGER NOT NULL,
            dwell_mins INTEGER NOT NULL,
            transit_mins INTEGER NOT NULL,
            cargo_cmd TEXT,
            sop_details TEXT,
            capacity_batches INTEGER NOT NULL,
            is_break INTEGER NOT NULL DEFAULT 0,
            UNIQUE(year_month, plan_code, car_id, shift, stop_no)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_plan_sched_ym_plan ON plan_schedules(year_month, plan_code, car_id, shift)"
    )

    conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_ops_calendar (
            year_month TEXT NOT NULL,
            date TEXT NOT NULL,
            ops_mode TEXT NOT NULL DEFAULT 'normal' CHECK(ops_mode IN ('normal', 'planned_suspend')),
            note TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (year_month, date)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year_month TEXT NOT NULL,
            plan_code TEXT NOT NULL,
            audit_type TEXT NOT NULL,
            overall_score REAL NOT NULL,
            verdict TEXT NOT NULL,
            hard_pass_count INTEGER NOT NULL,
            normal_days_avg_cap REAL,
            full_month_avg_cap REAL,
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_ym_plan ON audit_snapshots(year_month, plan_code)"
    )


def _rebuild_demand_matrix_if_needed(conn):
    if not _table_exists(conn, 'demand_matrix'):
        conn.execute("""
            CREATE TABLE demand_matrix (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                year_month TEXT NOT NULL DEFAULT '2026-11',
                from_fab TEXT NOT NULL,
                to_fab TEXT NOT NULL,
                demand_batches INTEGER NOT NULL,
                demand_shift_batches INTEGER NOT NULL,
                UNIQUE(year_month, from_fab, to_fab)
            )
        """)
    else:
        cols = _table_columns(conn, 'demand_matrix')
        has_ym = 'year_month' in cols
        has_uniq = _has_unique_index_on(conn, 'demand_matrix', ['year_month', 'from_fab', 'to_fab'])
        if not has_ym or not has_uniq:
            conn.execute("DROP TABLE IF EXISTS demand_matrix_new")
            conn.execute("""
                CREATE TABLE demand_matrix_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    year_month TEXT NOT NULL DEFAULT '2026-11',
                    from_fab TEXT NOT NULL,
                    to_fab TEXT NOT NULL,
                    demand_batches INTEGER NOT NULL,
                    demand_shift_batches INTEGER NOT NULL,
                    UNIQUE(year_month, from_fab, to_fab)
                )
            """)
            if has_ym:
                conn.execute("""
                    INSERT OR IGNORE INTO demand_matrix_new (year_month, from_fab, to_fab, demand_batches, demand_shift_batches)
                    SELECT COALESCE(NULLIF(year_month, ''), '2026-11'), from_fab, to_fab, demand_batches, demand_shift_batches
                    FROM demand_matrix
                """)
            else:
                conn.execute("""
                    INSERT OR IGNORE INTO demand_matrix_new (year_month, from_fab, to_fab, demand_batches, demand_shift_batches)
                    SELECT '2026-11', from_fab, to_fab, demand_batches, demand_shift_batches
                    FROM demand_matrix
                """)
            conn.execute("DROP TABLE demand_matrix")
            conn.execute("ALTER TABLE demand_matrix_new RENAME TO demand_matrix")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_demand_ym_od ON demand_matrix(year_month, from_fab, to_fab)"
    )


def _rebuild_driver_roster_if_needed(conn):
    if not _table_exists(conn, 'driver_roster'):
        conn.execute("""
            CREATE TABLE driver_roster (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                year_month TEXT NOT NULL DEFAULT '2026-11',
                date TEXT NOT NULL,
                weekday TEXT NOT NULL,
                shift TEXT NOT NULL,
                shift_zh TEXT NOT NULL,
                car_id TEXT NOT NULL,
                car_name TEXT NOT NULL,
                plate TEXT,
                status TEXT NOT NULL,
                driver TEXT,
                driver_type TEXT,
                confidence REAL,
                UNIQUE(year_month, date, shift, car_id),
                FOREIGN KEY(car_id) REFERENCES cars(id)
            )
        """)
    else:
        cols = _table_columns(conn, 'driver_roster')
        has_ym = 'year_month' in cols
        has_uniq = _has_unique_index_on(conn, 'driver_roster', ['year_month', 'date', 'shift', 'car_id'])
        if not has_ym or not has_uniq:
            conn.execute("DROP TABLE IF EXISTS driver_roster_new")
            conn.execute("""
                CREATE TABLE driver_roster_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    year_month TEXT NOT NULL DEFAULT '2026-11',
                    date TEXT NOT NULL,
                    weekday TEXT NOT NULL,
                    shift TEXT NOT NULL,
                    shift_zh TEXT NOT NULL,
                    car_id TEXT NOT NULL,
                    car_name TEXT NOT NULL,
                    plate TEXT,
                    status TEXT NOT NULL,
                    driver TEXT,
                    driver_type TEXT,
                    confidence REAL,
                    UNIQUE(year_month, date, shift, car_id),
                    FOREIGN KEY(car_id) REFERENCES cars(id)
                )
            """)
            if has_ym:
                conn.execute("""
                    INSERT OR IGNORE INTO driver_roster_new (
                        year_month, date, weekday, shift, shift_zh,
                        car_id, car_name, plate, status, driver, driver_type, confidence
                    )
                    SELECT
                        COALESCE(NULLIF(year_month, ''), COALESCE(NULLIF(substr(date, 1, 7), ''), '2026-11')),
                        date, weekday, shift, shift_zh,
                        car_id, car_name, plate, status, driver, driver_type, confidence
                    FROM driver_roster
                """)
            else:
                conn.execute("""
                    INSERT OR IGNORE INTO driver_roster_new (
                        year_month, date, weekday, shift, shift_zh,
                        car_id, car_name, plate, status, driver, driver_type, confidence
                    )
                    SELECT
                        COALESCE(NULLIF(substr(date, 1, 7), ''), '2026-11'),
                        date, weekday, shift, shift_zh,
                        car_id, car_name, plate, status, driver, driver_type, confidence
                    FROM driver_roster
                """)
            conn.execute("DROP TABLE driver_roster")
            conn.execute("ALTER TABLE driver_roster_new RENAME TO driver_roster")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_roster_ym_date ON driver_roster(year_month, date, shift, car_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_roster_ym_driver ON driver_roster(year_month, driver, date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_roster_date ON driver_roster(date, shift)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_roster_driver ON driver_roster(driver)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_roster_car ON driver_roster(car_id)")


def _migrate_202611(conn, now_ts):
    # Preserve schedules, schedules_plan2, schedules_plan3 and copy losslessly (including Car_U)
    for src_tbl, plan_code in (
        ('schedules', 'original'),
        ('schedules_plan2', 'plan2'),
        ('schedules_plan3', 'plan3'),
    ):
        if _table_exists(conn, src_tbl):
            col_list = ', '.join(PLAN_SCHEDULES_COLS)
            conn.execute(
                f"""
                INSERT OR IGNORE INTO plan_schedules (year_month, plan_code, {col_list})
                SELECT '2026-11', ?, {col_list}
                FROM {src_tbl}
                """,
                (plan_code,),
            )

    conn.execute(
        """
        INSERT OR IGNORE INTO monthly_plans (
            year_month, days_in_month, status, active_plan, lot_size,
            plate_map_json, notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            '2026-11',
            30,
            'published',
            'plan3',
            22,
            json.dumps(PLATE_MAP_202611, ensure_ascii=False),
            '2026-11 黃金基準月 (無損遷移自原方案/方案二/方案三)',
            now_ts,
            now_ts,
        ),
    )

    dem_rows = conn.execute(
        "SELECT from_fab, to_fab, demand_batches FROM demand_matrix WHERE year_month = '2026-11' ORDER BY from_fab, to_fab"
    ).fetchall()
    fabs_7 = ['FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S', '嘉晶篤行', '嘉晶創新']
    mat_7x7 = {f: {t: 0 for t in fabs_7} for f in fabs_7}
    tot_202611 = 0
    for r in dem_rows:
        ff = r['from_fab']
        tf = r['to_fab']
        val = int(r['demand_batches'])
        tot_202611 += val
        if ff in mat_7x7 and tf in mat_7x7[ff]:
            mat_7x7[ff][tf] = val

    raw_7x7_payload = {'fabs': fabs_7, 'matrix': mat_7x7}
    conn.execute(
        """
        INSERT OR IGNORE INTO demand_raw_inputs (
            year_month, input_format, lot_size, raw_matrix_json,
            outer_quotas_json, total_raw_lots, total_24h_batches, source_file, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            '2026-11',
            'format1_7x7',
            22,
            json.dumps(raw_7x7_payload, ensure_ascii=False),
            json.dumps(OUTER_QUOTAS_202612, ensure_ascii=False),
            tot_202611,
            tot_202611,
            resolve_data_file('Demand_from_to_Ori.xlsx'),
            now_ts,
        ),
    )

    cal_rows = [
        ('2026-11', f"2026-11-{d:02d}", 'normal', '', now_ts)
        for d in range(1, calendar.monthrange(2026, 11)[1] + 1)
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO daily_ops_calendar (year_month, date, ops_mode, note, updated_at) VALUES (?,?,?,?,?)",
        cal_rows,
    )


def _onboard_202612(conn, now_ts):
    conn.execute(
        """
        INSERT OR IGNORE INTO monthly_plans (
            year_month, days_in_month, status, active_plan, lot_size,
            plate_map_json, notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            '2026-12',
            31,
            'draft',
            'plan3',
            22,
            json.dumps(PLATE_MAP_202612, ensure_ascii=False),
            '2026-12 實戰月 (格式2單向委工 3,083➔6,166+嘉晶288=6,454批；12/07-12/10 計畫暫停運送)',
            now_ts,
            now_ts,
        ),
    )

    corridors_12 = compute_202612_demand_corridors()
    conn.execute(
        """
        INSERT OR IGNORE INTO demand_raw_inputs (
            year_month, input_format, lot_size, raw_matrix_json,
            outer_quotas_json, total_raw_lots, total_24h_batches, source_file, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            '2026-12',
            'format2_6x6',
            22,
            json.dumps(RAW_202612_FORMAT2, ensure_ascii=False),
            json.dumps(OUTER_QUOTAS_202612, ensure_ascii=False),
            3083,
            6454,
            '2026-12_format2_spec',
            now_ts,
        ),
    )

    conn.executemany(
        """
        INSERT OR IGNORE INTO demand_matrix (
            year_month, from_fab, to_fab, demand_batches, demand_shift_batches
        ) VALUES (?, ?, ?, ?, ?)
        """,
        [('2026-12', f, t, d24, sh) for (f, t, d24, sh) in corridors_12],
    )

    roster_12 = build_202612_roster_rows()
    conn.executemany(
        """
        INSERT OR IGNORE INTO driver_roster (
            year_month, date, weekday, shift, shift_zh,
            car_id, car_name, plate, status, driver, driver_type, confidence
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        roster_12,
    )

    cal_12 = []
    for d in range(1, calendar.monthrange(2026, 12)[1] + 1):
        ds = f"2026-12-{d:02d}"
        if ds in PLANNED_SUSPEND_202612:
            cal_12.append(('2026-12', ds, 'planned_suspend', '計畫暫停運送', now_ts))
        else:
            cal_12.append(('2026-12', ds, 'normal', '', now_ts))
    conn.executemany(
        "INSERT OR IGNORE INTO daily_ops_calendar (year_month, date, ops_mode, note, updated_at) VALUES (?,?,?,?,?)",
        cal_12,
    )


def migrate(db_path=DEFAULT_DB_PATH):
    """Run idempotent multi-month Hive schema migration and 2026-11/2026-12 setup."""
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"Database not found: {db_path}")

    now_ts = _utc_now()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN IMMEDIATE")

        _ensure_new_tables(conn)
        _rebuild_demand_matrix_if_needed(conn)
        _rebuild_driver_roster_if_needed(conn)

        for legacy_tmp in ('schedules_test', 'schedules_test2', 'schedules_test3'):
            conn.execute(f"DROP TABLE IF EXISTS {legacy_tmp}")

        _migrate_202611(conn, now_ts)
        _onboard_202612(conn, now_ts)

        conn.execute("COMMIT")
        conn.execute("PRAGMA foreign_keys = ON")

        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"Foreign key integrity violations after migration: {[tuple(r) for r in fk_errors]}")

        summary = {
            'status': 'success',
            'db_path': db_path,
            'monthly_plans': conn.execute("SELECT COUNT(*) FROM monthly_plans").fetchone()[0],
            'demand_raw_inputs': conn.execute("SELECT COUNT(*) FROM demand_raw_inputs").fetchone()[0],
            'plan_schedules_2026_11': conn.execute("SELECT COUNT(*) FROM plan_schedules WHERE year_month='2026-11'").fetchone()[0],
            'demand_2026_11_sum': conn.execute("SELECT COALESCE(SUM(demand_batches), 0) FROM demand_matrix WHERE year_month='2026-11'").fetchone()[0],
            'demand_2026_12_sum': conn.execute("SELECT COALESCE(SUM(demand_batches), 0) FROM demand_matrix WHERE year_month='2026-12'").fetchone()[0],
            'roster_2026_11': conn.execute("SELECT COUNT(*) FROM driver_roster WHERE year_month='2026-11'").fetchone()[0],
            'roster_2026_12': conn.execute("SELECT COUNT(*) FROM driver_roster WHERE year_month='2026-12'").fetchone()[0],
            'calendar_2026_11': conn.execute("SELECT COUNT(*) FROM daily_ops_calendar WHERE year_month='2026-11'").fetchone()[0],
            'calendar_2026_12': conn.execute("SELECT COUNT(*) FROM daily_ops_calendar WHERE year_month='2026-12'").fetchone()[0],
            'calendar_2026_12_suspend': conn.execute("SELECT COUNT(*) FROM daily_ops_calendar WHERE year_month='2026-12' AND ops_mode='planned_suspend'").fetchone()[0],
        }
        return summary
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


if __name__ == '__main__':
    target_db = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DB_PATH
    res = migrate(target_db)
    print(json.dumps(res, ensure_ascii=False, indent=2))
