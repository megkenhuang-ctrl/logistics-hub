#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多月份純 Python 兩階段作業研究最佳化引擎與匯出同步管線 (Dynamic Scheduler)
--------------------------------------------------------------------------
Stage 1 (Corridor Fleet Allocation + ΔZ₂ Express Fill):
  - 依當月 demand_matrix 各走廊 24H 需求，求取滿足 24H 利用率 <= 85.0% 且
    日/夜每 12H 至少服務 1 趟之最小必要往返次數 K_min(e)。
  - 於 5 部常規車隊 (Car_A..Car_E) 有限有效工時預算內，進行 Min-Max 負載均衡指派；
    若主責母港車輛超出工時預算，自動觸發跨廠轉派或 3 站閉合環路 / 調度支援；
    若常規 5 車總運能仍不足以覆蓋全部需求紅線，直接回傳 INFEASIBLE_NEED_CAR_U（不異動資料庫）。
  - 剩餘預算依邊際等候縮減係數 ΔZ₂ = D_e / [n_e (n_e + 1) · cost_e] 投入加開直達專車，
    最大化安全裕度並極小化總體加權等候時間 (Z₂)。

Stage 2 (Sequencing + Dock Headway SA + Physical Constraint Builder):
  - 依車次目的地交錯排序，確保連兩班不重複 (Soft-2)。
  - 自動插入母港專屬停車區 60 分鐘午/晚餐與跨班交接（Hard-5；嘉晶外廠嚴禁休息）。
  - 單調連續分鐘線性時序（日班 455..1175、夜班 1175..1895）與精確物理行車時間（Slack = 0）。
  - 退火微調各站駐留緩衝（dwell_mins >= 15），消除跨車碼頭進站 < 10 分鐘衝突 (Soft-1 = 100)。
  - 全程保留 Car_U 既有機動支援站點，並寫入 plan_schedules 與 audit_snapshots，
    再由 sync_db_exports() 同步多月份 db_export.json 與 db_data.js。
"""

import calendar
import datetime as dt
import json
import math
import os
import random
import shutil
import sqlite3
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from actual_operations_engine import ALLOWED_PLANS, DB_PATH, PLAN_TO_TABLE, TABLE_TO_PLAN, YM_RE
from paths import EXPORT_DIR, ensure_export_dir
from validator import (
    DEFAULT_SOLVER_PARAMS,
    ScheduleValidator,
    load_month_solver_params,
    norm_fab,
    normalize_solver_params,
    parse_od_pairs,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

REGULAR_FLEET: List[Dict[str, str]] = [
    {'car_id': 'Car_A', 'car_name': 'Car A', 'hub': 'FAB8E', 'short': '8E', 'hub_loc': '8E 廠大廳'},
    {'car_id': 'Car_B', 'car_name': 'Car B', 'hub': 'FAB8F', 'short': '8F', 'hub_loc': '8F 廠代工出入口'},
    {'car_id': 'Car_C', 'car_name': 'Car C', 'hub': 'FAB8AB', 'short': '8AB', 'hub_loc': '8AB 廠大廳'},
    {'car_id': 'Car_D', 'car_name': 'Car D', 'hub': 'FAB8CD', 'short': '8CD', 'hub_loc': '8CD 廠碼頭'},
    {'car_id': 'Car_E', 'car_name': 'Car E', 'hub': 'FAB8S', 'short': '8S', 'hub_loc': '8S 廠大廳'},
]
CAR_U_META: Dict[str, str] = {
    'car_id': 'Car_U', 'car_name': 'Car U', 'hub': 'FAB8E', 'short': '8E', 'hub_loc': '8E 廠大廳',
}
HUB_TO_CAR: Dict[str, Dict[str, str]] = {c['hub']: c for c in REGULAR_FLEET}
CAR_META_BY_ID: Dict[str, Dict[str, str]] = {c['car_id']: c for c in REGULAR_FLEET}
ALL_FLEET_BY_ID: Dict[str, Dict[str, str]] = {**CAR_META_BY_ID, 'Car_U': CAR_U_META}
INNER_FABS = {'FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S'}

FAB_SHORT_MAP: Dict[str, str] = {
    'FAB8AB': '8AB',
    'FAB8CD': '8CD',
    'FAB8E': '8E',
    'FAB8F': '8F',
    'FAB8S': '8S',
    '嘉晶篤行': '嘉晶篤行',
    '嘉晶創新': '嘉晶創新',
}

FAB_DOCK_LOC: Dict[str, str] = {
    'FAB8AB': '8AB 廠大廳',
    'FAB8CD': '8CD 廠碼頭',
    'FAB8E': '8E 廠大廳',
    'FAB8F': '8F 廠代工出入口',
    'FAB8S': '8S 廠大廳',
    '嘉晶篤行': '嘉晶電子篤行廠區碼頭',
    '嘉晶創新': '嘉晶電子創新廠區碼頭',
}

BASE_DWELL_MINS = 15
COMFORT_INNER_DWELL_MINS = 24
BREAK_MINS = 60
SHIFT_TOTAL_MINS = 720
# 目標規劃最長班距安全軟上限（計入雙 60 分停休造成之 1.35 倍峰值係數；超過部分以 d_od^+ 計罰）
GAP_SOFT_CEILING_MINS = 480.0
GAP_PEAK_FACTOR = 1.35
W_GAP_EXCESS = 0.015
W_SOFT2_GOAL = 1.0
# Stage 2 多起點搜尋：各起點於局部搜尋目標額外加入「各走廊等權」最長班距超標項（0 = 原目標），
# 再以同一選解準則（原目標 + 斷料懲罰）擇優；原目標起點恆為候選之一，故選解準則不會劣於單起點。
STAGE2_GAP_PROFILES = (0.0, 0.25, 0.5)
STAGE2_STARVE_CEILING_MINS = 600.0
W_STAGE2_STARVE_SELECT = 0.25
CAR_U_START_OFFSET_MINS = 10
# 固定工時開銷：午/晚餐前卸貨 15m + 用餐 60m + 終點回廠 15m + 跨班交接 60m = 150m
# 保留 25m 餘裕供跨車碼頭錯峰微調 -> 可排班往返預算 545m (上限 570m)
MAX_CYCLE_BUDGET_HARD = 570
SOFT_CYCLE_BUDGET_PLAN3 = 485
SOFT_CYCLE_BUDGET_PLAN2 = 448


def _transit_mins(f1: str, f2: str) -> int:
    if f1 == f2:
        return 0
    return ScheduleValidator.MIN_TRANSIT_MINS.get((f1, f2), 10)


def _fmt_time(abs_mins: int) -> str:
    m = abs_mins % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def _fab_base_dwell(
    fab: str,
    inner_dwell_mode: str = 'compact_15',
    dwell_by_fab: Optional[Dict[str, int]] = None,
) -> int:
    if isinstance(dwell_by_fab, dict) and fab in dwell_by_fab:
        return max(BASE_DWELL_MINS, int(dwell_by_fab[fab]))
    if inner_dwell_mode == 'comfort_25' and fab in INNER_FABS:
        return COMFORT_INNER_DWELL_MINS
    return BASE_DWELL_MINS


def _corridor_rt_cost(
    u: str,
    v: str,
    inner_dwell_mode: str = 'compact_15',
    dwell_by_fab: Optional[Dict[str, int]] = None,
) -> int:
    return (
        _fab_base_dwell(u, inner_dwell_mode, dwell_by_fab)
        + _fab_base_dwell(v, inner_dwell_mode, dwell_by_fab)
        + 2 * _transit_mins(u, v)
    )


def _excursion_cost(
    hub: str,
    u: str,
    v: str,
    inner_dwell_mode: str = 'compact_15',
    dwell_by_fab: Optional[Dict[str, int]] = None,
) -> int:
    if hub == u or hub == v:
        other = v if hub == u else u
        return _corridor_rt_cost(hub, other, inner_dwell_mode, dwell_by_fab)
    # 雙向對稱 4 站外派支援：hub -> u -> v -> u -> hub（兼顧雙向 u<->v 各 48 批）
    near = u if _transit_mins(hub, u) <= _transit_mins(hub, v) else v
    far = v if near == u else u
    return (
        _fab_base_dwell(hub, inner_dwell_mode, dwell_by_fab)
        + 2 * _fab_base_dwell(near, inner_dwell_mode, dwell_by_fab)
        + _fab_base_dwell(far, inner_dwell_mode, dwell_by_fab)
        + 2 * _transit_mins(hub, near)
        + 2 * _transit_mins(u, v)
    )


def _tri_cost(
    hub: str,
    u: str,
    v: str,
    inner_dwell_mode: str = 'compact_15',
    dwell_by_fab: Optional[Dict[str, int]] = None,
) -> int:
    """內廠 3 站三角小環車單趟工時：hub -> u -> v -> hub。"""
    return (
        _fab_base_dwell(hub, inner_dwell_mode, dwell_by_fab)
        + _fab_base_dwell(u, inner_dwell_mode, dwell_by_fab)
        + _fab_base_dwell(v, inner_dwell_mode, dwell_by_fab)
        + _transit_mins(hub, u)
        + _transit_mins(u, v)
        + _transit_mins(v, hub)
    )


def _tri_graph_allowed(hub: str, u: str, v: str) -> bool:
    """動態檢查三站小環車拓樸是否具備完整路網距離且母港可停靠休息（禁止於外廠停休）。"""
    if hub not in INNER_FABS or u == v or hub in (u, v):
        return False
    return (
        (hub, u) in ScheduleValidator.MIN_TRANSIT_MINS
        and (u, v) in ScheduleValidator.MIN_TRANSIT_MINS
        and (v, hub) in ScheduleValidator.MIN_TRANSIT_MINS
    )


def _trip_stops(tr: Tuple[str, ...]) -> int:
    if tr[0] == 'rt':
        return 2
    if tr[0] in ('tri', 'tri24', 'tri_od'):
        return 3
    return 4


def _trip_cost(
    hub: str,
    tr: Tuple[str, ...],
    inner_dwell_mode: str = 'compact_15',
    dwell_by_fab: Optional[Dict[str, int]] = None,
) -> int:
    if tr[0] == 'rt':
        return _corridor_rt_cost(hub, tr[1], inner_dwell_mode, dwell_by_fab)
    if tr[0] in ('tri', 'tri24', 'tri_od'):
        return _tri_cost(hub, tr[1], tr[2], inner_dwell_mode, dwell_by_fab)
    return _excursion_cost(hub, tr[1], tr[2], inner_dwell_mode, dwell_by_fab)


def _order_trips_for_diversity(
    trips: List[Tuple[str, ...]],
    reverse_phase: bool = False,
) -> List[Tuple[str, ...]]:
    """按比例相位均勻分散各走廊班次，避免低頻目標廠全部擠在班末。"""
    n = len(trips)
    if n <= 2:
        return list(trips)
    groups: Dict[Tuple[str, ...], List[Tuple[str, ...]]] = {}
    for t in trips:
        groups.setdefault(t, []).append(t)
    # 依出現次數多寡決定微小相位偏移，將低頻趟次置於中段而非末尾
    sig_keys = sorted(groups.keys(), key=lambda k: (-len(groups[k]), k))
    placed: List[Tuple[float, int, Tuple[str, ...]]] = []
    singleton_keys = sorted(
        (sig for sig in sig_keys if len(groups[sig]) == 1 and sig[0] in ('tri_od', 'tri')),
        key=lambda k: (0 if k[0] == 'tri_od' else 1, k),
    )
    multi_keys = [sig for sig in sig_keys if not (len(groups[sig]) == 1 and sig[0] in ('tri_od', 'tri'))]
    num_sigs = max(1, len(multi_keys))
    for s_idx, sig in enumerate(multi_keys):
        lst = groups[sig]
        m = len(lst)
        jitter = (s_idx / num_sigs) * 0.15
        for j, tr in enumerate(lst):
            phase = (j + 0.5 + jitter) / m
            if reverse_phase:
                phase = 1.0 - phase
            placed.append((phase, s_idx, tr))
    n_single = len(singleton_keys)
    for k_s, sig in enumerate(singleton_keys):
        phase = (k_s + 0.5) / n_single
        if reverse_phase:
            phase = 1.0 - phase
        placed.append((phase, len(multi_keys) + k_s, groups[sig][0]))
    placed.sort(key=lambda x: (x[0], x[1]))
    return [x[2] for x in placed]


def _build_car_shift_timeline(
    car_meta: Dict[str, str],
    shift: str,
    ordered_trips: List[Tuple[str, ...]],
    dem24_map: Dict[Tuple[str, str], int],
    dwell_extras: List[int],
    inner_dwell_mode: str = 'compact_15',
    dwell_by_fab: Optional[Dict[str, int]] = None,
    preload_break_mode: bool = False,
    late_break2_tail: bool = False,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    由有序任務清單建構單車單班停靠站序列 (dict 清單)。
    ordered_trips 元素格式:
      ('rt', target_fab, out_cap, ret_cap)
      ('tri', u_fab, v_fab, leg1_cap, leg2_cap, leg3_cap)
      ('tri24', u_fab, v_fab, c_hu, c_hv, c_uh, c_vh) -- 24 批跨站滾動併載小環車
    """
    hub = car_meta['hub']
    hub_short = car_meta['short']
    shift_label = '日班' if shift == 'day' else '夜班'
    shift_start = 455 if shift == 'day' else 1175
    shift_end = shift_start + SHIFT_TOTAL_MINS

    # 若無任務，仍產生合法雙休息停靠以合規
    if not ordered_trips:
        t0 = shift_start
        s1 = {
            'car_id': car_meta['car_id'], 'car_name': car_meta['car_name'], 'stop_no': 1,
            'shift': shift, 'shift_label': shift_label, 'fab_code': hub,
            'station_raw': hub_short, 'station_location': car_meta['hub_loc'],
            'mode': '終點站', 'od_flow': '待命未發車', 'origin_fab': hub, 'dest_fab': '',
            'time_range': f"{_fmt_time(t0)}~{_fmt_time(t0 + 15)}",
            'arr_time': _fmt_time(t0), 'dep_time': _fmt_time(t0 + 15),
            'arr_min': t0, 'dep_min': t0 + 15, 'dwell_mins': 15, 'transit_mins': 0,
            'cargo_cmd': '待命預檢', 'sop_details': '母港待命', 'capacity_batches': 0, 'is_break': 0,
        }
        b1 = {
            'car_id': car_meta['car_id'], 'car_name': car_meta['car_name'], 'stop_no': 2,
            'shift': shift, 'shift_label': shift_label, 'fab_code': hub,
            'station_raw': f"{hub_short} (專屬停車區/休息室)", 'station_location': f"{hub_short} 停車區",
            'mode': '休息', 'od_flow': '休息交接', 'origin_fab': hub, 'dest_fab': '',
            'time_range': f"{_fmt_time(t0 + 300)}~{_fmt_time(t0 + 360)}",
            'arr_time': _fmt_time(t0 + 300), 'dep_time': _fmt_time(t0 + 360),
            'arr_min': t0 + 300, 'dep_min': t0 + 360, 'dwell_mins': 60, 'transit_mins': 0,
            'cargo_cmd': '司機午餐與法定休息 (60分鐘足額保障｜移至專屬停車區，不佔碼頭泊位)',
            'sop_details': '專屬停車區休息', 'capacity_batches': 0, 'is_break': 1,
        }
        s2 = dict(s1)
        s2.update({
            'stop_no': 3,
            'arr_min': shift_end - 75, 'dep_min': shift_end - 60,
            'arr_time': _fmt_time(shift_end - 75), 'dep_time': _fmt_time(shift_end - 60),
            'time_range': f"{_fmt_time(shift_end - 75)}~{_fmt_time(shift_end - 60)}",
        })
        b2 = {
            'car_id': car_meta['car_id'], 'car_name': car_meta['car_name'], 'stop_no': 4,
            'shift': shift, 'shift_label': shift_label, 'fab_code': hub,
            'station_raw': f"{hub_short} (母港專屬停車區)", 'station_location': f"{hub_short} 停車區",
            'mode': '休息', 'od_flow': '休息交接', 'origin_fab': hub, 'dest_fab': '',
            'time_range': f"{_fmt_time(shift_end - 60)}~{_fmt_time(shift_end)}",
            'arr_time': _fmt_time(shift_end - 60), 'dep_time': _fmt_time(shift_end),
            'arr_min': shift_end - 60, 'dep_min': shift_end, 'dwell_mins': 60, 'transit_mins': 0,
            'cargo_cmd': '跨班交接、車輛充電與休息 (60分鐘｜移至母港專屬停車區，不佔碼頭泊位)',
            'sop_details': '跨班交接休息', 'capacity_batches': 0, 'is_break': 1,
        }
        return [s1, b1, s2, b2], shift_end

    # 分半切出午/晚餐休息點（確保前後至少各有一半任務若總數>=2）
    if len(ordered_trips) >= 2:
        split_idx = max(1, len(ordered_trips) // 2)
    else:
        split_idx = 1

    part1 = ordered_trips[:split_idx]
    part2 = ordered_trips[split_idx:]

    stops: List[Dict[str, Any]] = []
    cur_t = shift_start + (CAR_U_START_OFFSET_MINS if car_meta['car_id'] == 'Car_U' else 0)
    stop_no = 0
    extra_ptr = 0

    def _next_dwell(fab: str) -> int:
        nonlocal extra_ptr
        ex = dwell_extras[extra_ptr] if extra_ptr < len(dwell_extras) else 0
        extra_ptr += 1
        return _fab_base_dwell(fab, inner_dwell_mode, dwell_by_fab) + max(0, ex)

    def _append_leg_stop(
        f_cur: str,
        f_next: str,
        cap: int,
        next_transit: int,
        is_terminal: bool = False,
        trip_mode: str = '專車',
        multi_legs: Optional[List[Tuple[str, int]]] = None,
        cargo_dest: Optional[str] = None,
    ):
        nonlocal cur_t, stop_no
        stop_no += 1
        dwell = BASE_DWELL_MINS if is_terminal else _next_dwell(f_cur)
        arr_m = cur_t
        dep_m = arr_m + dwell
        f_short = FAB_SHORT_MAP.get(f_cur, f_cur)
        t_short = FAB_SHORT_MAP.get(f_next, f_next) if f_next else ''

        if is_terminal:
            mode = '終點站'
            od_flow = '終點回廠 (卸貨淨空)'
            cargo_cmd = f"卸下前站載運貨物 ｜ 全車籠車淨空返回 {hub_short} 母港待命"
            sop_det = '終點淨空回廠'
            dest_f = ''
            cap_val = 0
        elif multi_legs:
            mode = trip_mode
            od_parts = [f"{f_short} ➔ {FAB_SHORT_MAP.get(d, d)} ({c}批)" for d, c in multi_legs if c > 0]
            od_flow = "<br>".join(od_parts)
            tot_b = sum(c for _, c in multi_legs if c > 0)
            cargo_cmd = f"滾動併載 {' ＋ '.join(od_parts)}（總計 {tot_b} 批，確保下站卸後留存 ≤ 24 批）"
            sop_det = f"{trip_mode}併載發車"
            dest_f = f_next
            cap_val = tot_b
        elif cap > 0:
            mode = trip_mode
            c_target = FAB_SHORT_MAP.get(cargo_dest, cargo_dest) if cargo_dest else t_short
            od_flow = f"{f_short} ➔ {c_target} ({cap}批)"
            cargo_cmd = f"上貨 {cap} 批運往 {c_target}（{trip_mode}｜嚴守 ≤48 批與 2-Hop 空間）"
            sop_det = f"{trip_mode}前往 {t_short}" if trip_mode != '專車' else f"專車直達 {t_short}"
            dest_f = f_next
            cap_val = cap
        else:
            mode = trip_mode
            od_flow = '終點回廠 (空車調度)'
            cargo_cmd = f"空車調度移往 {t_short}"
            sop_det = f"空車移防 {t_short}"
            dest_f = f_next
            cap_val = 0

        stops.append({
            'car_id': car_meta['car_id'],
            'car_name': car_meta['car_name'],
            'stop_no': stop_no,
            'shift': shift,
            'shift_label': shift_label,
            'fab_code': f_cur,
            'station_raw': f_short,
            'station_location': FAB_DOCK_LOC.get(f_cur, f_short),
            'mode': mode,
            'od_flow': od_flow,
            'origin_fab': f_cur,
            'dest_fab': dest_f,
            'time_range': f"{_fmt_time(arr_m)}~{_fmt_time(dep_m)}",
            'arr_time': _fmt_time(arr_m),
            'dep_time': _fmt_time(dep_m),
            'arr_min': arr_m,
            'dep_min': dep_m,
            'dwell_mins': dwell,
            'transit_mins': next_transit,
            'cargo_cmd': cargo_cmd,
            'sop_details': sop_det,
            'capacity_batches': cap_val,
            'is_break': 0,
        })
        cur_t = dep_m + next_transit

    def _emit_segment(segment_trips):
        for tr in segment_trips:
            if tr[0] == 'rt':
                _, tgt, out_cap, ret_cap = tr
                t_go = _transit_mins(hub, tgt)
                t_back = _transit_mins(tgt, hub)
                _append_leg_stop(hub, tgt, out_cap, t_go)
                _append_leg_stop(tgt, hub, ret_cap, t_back)
            elif tr[0] == 'tri':
                _, u, v, c_hu, c_uv, c_vh = tr
                t1 = _transit_mins(hub, u)
                t2 = _transit_mins(u, v)
                t3 = _transit_mins(v, hub)
                _append_leg_stop(hub, u, c_hu, t1, trip_mode='小環')
                _append_leg_stop(u, v, c_uv, t2, trip_mode='小環')
                _append_leg_stop(v, hub, c_vh, t3, trip_mode='小環')
            elif tr[0] == 'tri24':
                _, u, v, c_hu, c_hv, c_uh, c_vh = tr
                t1 = _transit_mins(hub, u)
                t2 = _transit_mins(u, v)
                t3 = _transit_mins(v, hub)
                _append_leg_stop(hub, u, c_hu + c_hv, t1, trip_mode='小環', multi_legs=[(u, c_hu), (v, c_hv)])
                _append_leg_stop(u, v, c_uh, t2, trip_mode='小環', cargo_dest=hub)
                _append_leg_stop(v, hub, c_vh, t3, trip_mode='小環', cargo_dest=hub)
            elif tr[0] == 'tri_od':
                _, u, v, c_hu, c_hv, c_uv, c_vh = tr
                t1 = _transit_mins(hub, u)
                t2 = _transit_mins(u, v)
                t3 = _transit_mins(v, hub)
                _append_leg_stop(hub, u, c_hu + c_hv, t1, trip_mode='環廠', multi_legs=[(u, c_hu), (v, c_hv)])
                _append_leg_stop(u, v, c_uv, t2, trip_mode='環廠', cargo_dest=v)
                _append_leg_stop(v, hub, c_vh, t3, trip_mode='環廠', cargo_dest=hub)
            else:
                _, u, v, c_hu, c_uv, c_vu, c_uh = tr
                t1 = _transit_mins(hub, u)
                t2 = _transit_mins(u, v)
                t3 = _transit_mins(v, u)
                t4 = _transit_mins(u, hub)
                _append_leg_stop(hub, u, c_hu, t1, trip_mode='環廠')
                _append_leg_stop(u, v, c_uv, t2, trip_mode='環廠')
                _append_leg_stop(v, u, c_vu, t3, trip_mode='環廠')
                _append_leg_stop(u, hub, c_uh, t4, trip_mode='環廠')

    _emit_segment(part1)

    if not preload_break_mode:
        # 午/晚餐前在母港淨空卸貨（15m），保證車廂 onboard == 0 再進入停車區休息
        _append_leg_stop(hub, '', 0, 0, is_terminal=True)

    # 午/晚餐法定休息 60 分鐘 (移置專屬停車區，不佔碼頭泊位)
    stop_no += 1
    b1_arr = cur_t
    b1_dep = b1_arr + BREAK_MINS
    meal_label = '午餐' if shift == 'day' else '晚餐'
    stops.append({
        'car_id': car_meta['car_id'],
        'car_name': car_meta['car_name'],
        'stop_no': stop_no,
        'shift': shift,
        'shift_label': shift_label,
        'fab_code': hub,
        'station_raw': f"{hub_short} (專屬停車區/休息室)",
        'station_location': f"{hub_short} 停車區",
        'mode': '休息',
        'od_flow': '休息交接',
        'origin_fab': hub,
        'dest_fab': '',
        'time_range': f"{_fmt_time(b1_arr)}~{_fmt_time(b1_dep)}",
        'arr_time': _fmt_time(b1_arr),
        'dep_time': _fmt_time(b1_dep),
        'arr_min': b1_arr,
        'dep_min': b1_dep,
        'dwell_mins': BREAK_MINS,
        'transit_mins': 0,
        'cargo_cmd': (
            f"司機{meal_label}與法定休息 (60分鐘｜午休預載不另設淨空站，車輛移至專屬停車區，不佔泊位)"
            if preload_break_mode
            else f"司機{meal_label}與法定休息 (60分鐘足額保障｜車輛移至專屬停車區，不佔據碼頭裝卸泊位)"
        ),
        'sop_details': f"{meal_label}休息 ({'午休預載｜' if preload_break_mode else ''}不佔泊位)",
        'capacity_batches': 0,
        'is_break': 1,
    })
    cur_t = b1_dep

    if part2:
        if late_break2_tail and len(part2) >= 2:
            _emit_segment(part2[:-1])
            if not preload_break_mode:
                _append_leg_stop(hub, '', 0, 0, is_terminal=True)
            stop_no += 1
            h_arr = cur_t
            h_dep = h_arr + BREAK_MINS
            stops.append({
                'car_id': car_meta['car_id'],
                'car_name': car_meta['car_name'],
                'stop_no': stop_no,
                'shift': shift,
                'shift_label': shift_label,
                'fab_code': hub,
                'station_raw': f"{hub_short} (母港專屬停車區)",
                'station_location': f"{hub_short} 停車區",
                'mode': '休息',
                'od_flow': '休息交接',
                'origin_fab': hub,
                'dest_fab': '',
                'time_range': f"{_fmt_time(h_arr)}~{_fmt_time(h_dep)}",
                'arr_time': _fmt_time(h_arr),
                'dep_time': _fmt_time(h_dep),
                'arr_min': h_arr,
                'dep_min': h_dep,
                'dwell_mins': BREAK_MINS,
                'transit_mins': 0,
                'cargo_cmd': '交接前法定休息與充電檢修 (60分鐘｜錯峰移至母港專屬停車區，不佔泊位)',
                'sop_details': '跨班交接休息 (錯峰)',
                'capacity_batches': 0,
                'is_break': 1,
            })
            cur_t = h_dep
            _emit_segment([part2[-1]])
            _append_leg_stop(hub, '', 0, 0, is_terminal=True)
            return stops, cur_t
        _emit_segment(part2)
        if not preload_break_mode:
            # 末站淨空回廠 (dwell >= 15)
            _append_leg_stop(hub, '', 0, 0, is_terminal=True)

    # 跨班交接 60 分鐘：貼齊 shift_end - 60 ~ shift_end（若前置提早結束，最後非休息站補延，確保單調不逆轉且 slack = 0）
    end_of_ops = cur_t
    if end_of_ops < shift_end - BREAK_MINS:
        gap = (shift_end - BREAK_MINS) - end_of_ops
        stops[-1]['dep_min'] += gap
        stops[-1]['dwell_mins'] += gap
        stops[-1]['dep_time'] = _fmt_time(stops[-1]['dep_min'])
        stops[-1]['time_range'] = f"{stops[-1]['arr_time']}~{stops[-1]['dep_time']}"
        cur_t = stops[-1]['dep_min'] + int(stops[-1].get('transit_mins') or 0)

    stop_no += 1
    h_arr = cur_t
    h_dep = h_arr + BREAK_MINS
    stops.append({
        'car_id': car_meta['car_id'],
        'car_name': car_meta['car_name'],
        'stop_no': stop_no,
        'shift': shift,
        'shift_label': shift_label,
        'fab_code': hub,
        'station_raw': f"{hub_short} (母港專屬停車區)",
        'station_location': f"{hub_short} 停車區",
        'mode': '休息',
        'od_flow': '休息交接',
        'origin_fab': hub,
        'dest_fab': '',
        'time_range': f"{_fmt_time(h_arr)}~{_fmt_time(h_dep)}",
        'arr_time': _fmt_time(h_arr),
        'dep_time': _fmt_time(h_dep),
        'arr_min': h_arr,
        'dep_min': h_dep,
        'dwell_mins': BREAK_MINS,
        'transit_mins': 0,
        'cargo_cmd': '跨班交接、車輛充電檢修與休息 (60分鐘｜移至母港專屬停車區，不佔據碼頭裝卸泊位)',
        'sop_details': '跨班交接休息',
        'capacity_batches': 0,
        'is_break': 1,
    })
    return stops, h_dep


def _find_dock_conflicts(stops_by_car: Dict[str, List[Dict[str, Any]]]) -> List[Tuple[int, str, int, str, str, int]]:
    """回傳 [(arr_b, car_b, arr_a, car_a, fab, needed_delta), ...] 跨車進站間隔 < 10m 之衝突清單。"""
    by_fab: Dict[str, List[Dict[str, Any]]] = {}
    for stops in stops_by_car.values():
        for s in stops:
            if s['is_break'] == 0:
                by_fab.setdefault(s['fab_code'], []).append(s)
    conflicts: List[Tuple[int, str, int, str, str, int]] = []
    for fab, fstops in by_fab.items():
        fstops.sort(key=lambda x: (x['arr_min'], x['car_id']))
        for i in range(len(fstops) - 1):
            s1, s2 = fstops[i], fstops[i + 1]
            if s1['car_id'] != s2['car_id']:
                diff = s2['arr_min'] - s1['arr_min']
                if diff < 10:
                    conflicts.append((s2['arr_min'], s2['car_id'], s1['arr_min'], s1['car_id'], fab, 10 - diff))
    conflicts.sort()
    return conflicts


def _optimize_shift_headways(
    car_trips: Dict[str, List[Tuple[str, ...]]],
    shift: str,
    dem24_map: Dict[Tuple[str, str], int],
    seed: int = 42,
    fleet: Optional[List[Dict[str, str]]] = None,
    inner_dwell_mode: str = 'compact_15',
    dwell_by_fab: Optional[Dict[str, int]] = None,
    preload_break_mode: bool = False,
    stagger_flags: Optional[Dict[str, bool]] = None,
    allow_multi_reserve: bool = False,
    quick_borrow_fwd: bool = False,
) -> List[Dict[str, Any]]:
    """
    對單一班別車隊執行「全班距均勻 spread ＋ 泊位班距預約 ＋ 交接錯峰」：
    先將車隊剩餘安全工時均勻分散至各趟發車點消除班末停擺，再對 <10 分鐘泊位衝突進行時間軸微調。
    """
    active_fleet = fleet if fleet is not None else REGULAR_FLEET
    shift_limit = (455 if shift == 'day' else 1175) + SHIFT_TOTAL_MINS
    hard_budget = (MAX_CYCLE_BUDGET_HARD + 30) if preload_break_mode else MAX_CYCLE_BUDGET_HARD
    def _solve_with_reserve(reserve_cap: int, borrow_fwd: bool = False) -> Tuple[int, Dict[str, List[Dict[str, Any]]]]:
        ex_map: Dict[str, List[int]] = {}
        st_map: Dict[str, int] = {}
        stg_map: Dict[str, bool] = {}
        for idx_c, c_meta in enumerate(active_fleet):
            cid = c_meta['car_id']
            trips = car_trips[cid]
            trip_stops_count = sum(_trip_stops(t) for t in trips)
            used = sum(
                _trip_cost(c_meta['hub'], t, inner_dwell_mode, dwell_by_fab)
                for t in trips
            )
            start_offset = CAR_U_START_OFFSET_MINS if cid == 'Car_U' else 0
            slack = max(0, hard_budget - start_offset - used)
            st_map[cid] = slack
            arr_ex = [0] * max(1, trip_stops_count)
            req_stagger = (
                stagger_flags[cid]
                if (stagger_flags is not None and cid in stagger_flags)
                else ((idx_c % 2 == 1) and len(trips) >= 4)
            )
            stagger_term_cost = BASE_DWELL_MINS if preload_break_mode else (2 * BASE_DWELL_MINS)
            use_stagger = bool(req_stagger and len(trips) >= 4 and slack >= stagger_term_cost + 25)
            stg_map[cid] = use_stagger

            eff_slack = max(0, slack - (stagger_term_cost if use_stagger else 0))
            reserve = min(eff_slack, reserve_cap)
            spread_pool = max(0, eff_slack - reserve)
            if spread_pool > 0 and len(trips) >= 2:
                hub_start_indices = []
                cursor = 0
                for t in trips:
                    hub_start_indices.append(cursor)
                    cursor += _trip_stops(t)
                base_add = spread_pool // len(hub_start_indices)
                rem_add = spread_pool % len(hub_start_indices)
                for k_i, h_pos in enumerate(hub_start_indices):
                    arr_ex[h_pos] = base_add + (1 if k_i < rem_add else 0)
            elif arr_ex and eff_slack >= 12:
                arr_ex[0] = min(eff_slack, idx_c * 3)
            ex_map[cid] = arr_ex

        chain_steps = 0
        built: Dict[str, List[Dict[str, Any]]] = {}
        confs: List[Tuple[int, str, int, str, str, int]] = []
        for _step in range(150):
            built = {}
            for c_meta in active_fleet:
                cid = c_meta['car_id']
                st, _ = _build_car_shift_timeline(
                    c_meta, shift, car_trips[cid], dem24_map, ex_map[cid],
                    inner_dwell_mode=inner_dwell_mode, dwell_by_fab=dwell_by_fab,
                    preload_break_mode=preload_break_mode, late_break2_tail=stg_map[cid],
                )
                built[cid] = st

            confs = _find_dock_conflicts(built)
            if not confs:
                break

            resolved_any = False
            borrow_modes = (False, True) if len(confs) <= 4 else (False,)
            for allow_borrow in borrow_modes:
                for arr_b, car_b, arr_a, car_a, fab, need in confs:
                    for target_cid, target_arr, min_bump in (
                        (car_b, arr_b, need),
                        (car_a, arr_a, (arr_b - arr_a) + 10),
                    ):
                        term_cost = (BASE_DWELL_MINS if preload_break_mode else 2 * BASE_DWELL_MINS) if stg_map[target_cid] else 0
                        spare = max(0, st_map[target_cid] - term_cost - sum(ex_map[target_cid]))
                        prec_count = sum(
                            1 for s in built[target_cid]
                            if s['is_break'] == 0 and s['mode'] != '終點站' and s['arr_min'] < target_arr
                        )
                        if prec_count <= 0:
                            continue
                        pos = min(prec_count - 1, len(ex_map[target_cid]) - 1)
                        budget_pool = (spare + sum(ex_map[target_cid][pos + 1:])) if allow_borrow else spare
                        other_arrs = sorted(
                            s['arr_min'] for c2, lst in built.items() if c2 != target_cid
                            for s in lst if s['is_break'] == 0 and s['fab_code'] == fab
                        )
                        chosen_bump = None
                        if budget_pool >= min_bump:
                            max_try = min_bump + (45 if allow_borrow else 30)
                            for cand_b in range(min_bump, min(budget_pool, max_try) + 1):
                                new_arr = target_arr + cand_b
                                if all(abs(new_arr - oa) >= 10 for oa in other_arrs):
                                    chosen_bump = cand_b
                                    break
                        is_chain_nudge = False
                        allow_pull_any = allow_multi_reserve or quick_borrow_fwd
                        pull_min = (need if target_cid == car_a else ((arr_b - arr_a) + 10)) if allow_pull_any else min_bump
                        if chosen_bump is None and allow_borrow and (allow_pull_any or target_cid == car_a) and ex_map[target_cid][pos] >= pull_min:
                            for cand_pull in range(pull_min, min(ex_map[target_cid][pos], pull_min + 30) + 1):
                                new_arr = target_arr - cand_pull
                                if all(abs(new_arr - oa) >= 10 for oa in other_arrs):
                                    chosen_bump = -cand_pull
                                    break
                        max_chain = 12 if allow_pull_any else 6
                        if chosen_bump is None and allow_borrow and chain_steps < max_chain and (target_cid == car_b or allow_pull_any) and min_bump <= budget_pool:
                            chosen_bump = min_bump
                            is_chain_nudge = True
                        if chosen_bump is None or chosen_bump > budget_pool:
                            continue
                        cand_extras = list(ex_map[target_cid])
                        cand_extras[pos] += chosen_bump
                        deficit = (chosen_bump - spare) if chosen_bump > 0 else 0
                        if deficit > 0:
                            k_range = range(pos + 1, len(cand_extras)) if borrow_fwd else range(len(cand_extras) - 1, pos, -1)
                            for k_take in k_range:
                                if deficit <= 0:
                                    break
                                take = min(cand_extras[k_take], deficit)
                                if take > 0:
                                    cand_extras[k_take] -= take
                                    deficit -= take
                        c_meta = ALL_FLEET_BY_ID[target_cid]
                        cand_st, end_t = _build_car_shift_timeline(
                            c_meta, shift, car_trips[target_cid], dem24_map, cand_extras,
                            inner_dwell_mode=inner_dwell_mode, dwell_by_fab=dwell_by_fab,
                            preload_break_mode=preload_break_mode, late_break2_tail=stg_map[target_cid],
                        )
                        if end_t <= shift_limit:
                            if is_chain_nudge:
                                cand_built = dict(built)
                                cand_built[target_cid] = cand_st
                                new_confs = _find_dock_conflicts(cand_built)
                                max_allowed_confs = len(confs) + (1 if allow_pull_any else 0)
                                if len(new_confs) > max_allowed_confs or (new_confs and (new_confs[0][0], new_confs[0][2]) <= (confs[0][0], confs[0][2])):
                                    continue
                                chain_steps += 1
                            ex_map[target_cid] = cand_extras
                            resolved_any = True
                            break
                    if resolved_any:
                        break
                if resolved_any:
                    break
            if not resolved_any:
                break
        return len(confs), built

    best_nc, best_built = _solve_with_reserve(28, borrow_fwd=quick_borrow_fwd)
    if allow_multi_reserve and best_nc > 0:
        for b_fwd in (True, False):
            for r_cap in (28, 16, 22, 34, 42, 52, 64):
                if r_cap == 28 and not b_fwd:
                    continue
                if best_nc == 0:
                    break
                cand_nc, cand_built = _solve_with_reserve(r_cap, borrow_fwd=b_fwd)
                if cand_nc < best_nc:
                    best_nc = cand_nc
                    best_built = cand_built
            if best_nc == 0:
                break

    all_stops: List[Dict[str, Any]] = []
    for c_meta in active_fleet:
        all_stops.extend(best_built[c_meta['car_id']])
    return all_stops


def solve_month_schedules(
    dem24_map: Dict[Tuple[str, str], int],
    plan_code: str = 'plan3',
    seed: int = 42,
    solver_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    純 Python 兩階段最佳化求解器：
    給定 dem24_map {(from_fab, to_fab): int}，輸出合規之 Plan 2 / Plan 3 排程或 INFEASIBLE_NEED_CAR_U。
    """
    if not dem24_map or sum(dem24_map.values()) <= 0:
        return {
            'feasible': False,
            'error_code': 'EMPTY_DEMAND',
            'message': '當月需求為 0，無法建立有效排程',
        }

    # 1. 建立無向走廊需求與最低 24H 趟數需求 K_min(e)
    corridors: Dict[Tuple[str, str], int] = {}
    for (u_raw, v_raw), val in dem24_map.items():
        if val <= 0:
            continue
        u = norm_fab(u_raw)
        v = norm_fab(v_raw)
        if not u or not v or u == v:
            continue
        key = tuple(sorted((u, v)))
        corridors[key] = max(corridors.get(key, 0), int(val))

    if not corridors:
        return {'feasible': False, 'error_code': 'EMPTY_DEMAND', 'message': '無有效廠際走廊需求'}

    params = normalize_solver_params(solver_params)
    util_ratio = params['max_util_pct'] / 100.0
    # 減容保留安全緩衝天花板（85% 紅線時預留至少 8% 波動餘裕至 77.0%，兼顧低負載成環空間與避免主幹抽乾）
    convert_util_ratio = min(util_ratio, max(0.70, util_ratio - 0.08))
    scale_ratio = params['demand_scale_pct'] / 100.0
    if params['demand_scale_pct'] < 100.0:
        corridors = {k: max(1, math.ceil(v * scale_ratio)) for k, v in corridors.items()}
        dem24_map = {k: (max(1, math.ceil(v * scale_ratio)) if v > 0 else 0) for k, v in dem24_map.items()}
    inner_dwell_mode = params['inner_dwell_mode']
    dwell_by_fab = params.get('dwell_by_fab')
    include_car_u = bool(params['include_car_u'])
    max_ops = int(params['max_ops_stops_per_shift'])
    preload_break_mode = bool(params.get('preload_break_mode', False))
    hard_budget = (MAX_CYCLE_BUDGET_HARD + 30) if preload_break_mode else MAX_CYCLE_BUDGET_HARD
    active_fleet = REGULAR_FLEET + ([CAR_U_META] if include_car_u else [])

    req_shift_counts: Dict[str, Dict[Tuple[str, str], int]] = {'day': {}, 'night': {}}
    for key, max_dir_dem in corridors.items():
        # 每趟往返提供 48 批雙向運能；日夜對稱且每 12H 至少各 1 趟 -> K_min 為 >= 2 之偶數
        k_total = max(2, math.ceil(max_dir_dem / (util_ratio * 48.0)))
        if k_total % 2 == 1:
            k_total += 1
        k_day = k_total // 2
        k_night = k_total // 2
        req_shift_counts['day'][key] = k_day
        req_shift_counts['night'][key] = k_night

    # 2. 按班別指派必要往返至車隊：plan3 保留 30m 供 Stage 2 碼頭錯峰與終點淨空，其餘全力加密班次
    shift_budget = (hard_budget - 30) if plan_code == 'plan3' else SOFT_CYCLE_BUDGET_PLAN2
    assigned_by_shift: Dict[str, Dict[str, List[Tuple[str, ...]]]] = {'day': {}, 'night': {}}

    def _ops_stops_count(trips_list: List[Tuple[str, ...]]) -> int:
        base_term = 0 if preload_break_mode else 1
        return base_term + sum(_trip_stops(t) for t in trips_list)

    # 跨日夜有向 OD 24H 與分班服務趟次計數器（依有向需求精確追蹤）與日班最終有向運能
    dem_od_map: Dict[Tuple[str, str], int] = {}
    for (o_raw, d_raw), val in dem24_map.items():
        if val <= 0:
            continue
        o, d = norm_fab(o_raw), norm_fab(d_raw)
        if o and d and o != d:
            dem_od_map[(o, d)] = dem_od_map.get((o, d), 0) + int(val)

    dir_24h_count: Dict[Tuple[str, str], int] = {}
    shift_dir_counts: Dict[str, Dict[Tuple[str, str], int]] = {'day': {}, 'night': {}}
    for (o, d), _dval in dem_od_map.items():
        k_corr = tuple(sorted((o, d)))
        c_d = req_shift_counts['day'].get(k_corr, 1)
        c_n = req_shift_counts['night'].get(k_corr, 1)
        dir_24h_count[(o, d)] = c_d + c_n
        shift_dir_counts['day'][(o, d)] = c_d
        shift_dir_counts['night'][(o, d)] = c_n
    day_final_dir_caps: Dict[Tuple[str, str], int] = {}
    day_tri_od_cnt = 0

    for shift in ('day', 'night'):
        car_used = {c['car_id']: (CAR_U_START_OFFSET_MINS if c['car_id'] == 'Car_U' else 0) for c in active_fleet}
        car_trips: Dict[str, List[Tuple[str, ...]]] = {c['car_id']: [] for c in active_fleet}

        # 先讓單一母港（如 Car A <-> 嘉晶外廠）落袋，再按高需求量優先配置給直屬母港車，避免 60m 直達變 130m 外派
        reqs_sorted = sorted(
            req_shift_counts[shift].items(),
            key=lambda kv: (
                0 if (kv[0][0] not in HUB_TO_CAR or kv[0][1] not in HUB_TO_CAR) else 1,
                -corridors[kv[0]],
                _corridor_rt_cost(kv[0][0], kv[0][1], inner_dwell_mode, dwell_by_fab),
                kv[0],
            ),
        )

        # 建立單向拆解清單（方便逐趟 Min-Max 平衡）
        for (u, v), k_cnt in reqs_sorted:
            owners = []
            if u in HUB_TO_CAR:
                owners.append(HUB_TO_CAR[u])
            if v in HUB_TO_CAR and v != u:
                owners.append(HUB_TO_CAR[v])

            for _ in range(k_cnt):
                rt_cost = _corridor_rt_cost(u, v, inner_dwell_mode, dwell_by_fab)
                placed = False
                for cap_limit in (shift_budget, hard_budget):
                    eligible = [
                        c for c in owners
                        if car_used[c['car_id']] + rt_cost <= cap_limit
                        and (max_ops <= 0 or _ops_stops_count(car_trips[c['car_id']]) + 2 <= max_ops)
                    ]
                    if eligible:
                        pick = min(eligible, key=lambda c: car_used[c['car_id']])
                        other = v if pick['hub'] == u else u
                        car_trips[pick['car_id']].append(('rt', other, 48, 48))
                        car_used[pick['car_id']] += rt_cost
                        placed = True
                        break
                if placed:
                    continue

                # 2) 優先檢查內廠 3 站三角小環車升級（零空駛：將既有 rt(u)+rt(v) 升級為成對 tri(u,v)+tri(v,u)）
                if u in INNER_FABS and v in INNER_FABS:
                    rt_cost_uv = _corridor_rt_cost(u, v, inner_dwell_mode, dwell_by_fab)
                    tri_helpers = []
                    for c in active_fleet:
                        if c in owners or c['hub'] not in INNER_FABS or c['hub'] in (u, v):
                            continue
                        cid_h = c['car_id']
                        has_u = any(t[0] == 'rt' and t[1] == u for t in car_trips[cid_h])
                        has_v = any(t[0] == 'rt' and t[1] == v for t in car_trips[cid_h])
                        if has_u and has_v:
                            if (
                                car_used[cid_h] + rt_cost_uv <= hard_budget
                                and (max_ops <= 0 or _ops_stops_count(car_trips[cid_h]) + 2 <= max_ops)
                            ):
                                tri_helpers.append(c)
                    if tri_helpers:
                        pick = min(tri_helpers, key=lambda c: car_used[c['car_id']])
                        cid_h = pick['car_id']
                        idx_u = next(i for i, t in enumerate(car_trips[cid_h]) if t[0] == 'rt' and t[1] == u)
                        car_trips[cid_h].pop(idx_u)
                        idx_v = next(i for i, t in enumerate(car_trips[cid_h]) if t[0] == 'rt' and t[1] == v)
                        car_trips[cid_h].pop(idx_v)
                        car_trips[cid_h].append(('tri', u, v, 48, 48, 48))
                        car_trips[cid_h].append(('tri', v, u, 48, 48, 48))
                        car_used[cid_h] += rt_cost_uv
                        continue

                # 3) 若雙母港車皆滿載且無三角小環車可升級，尋求其他車輛以雙向 4 站外派支援
                helper_candidates = [
                    c for c in active_fleet
                    if c not in owners
                    and car_used[c['car_id']] + _excursion_cost(c['hub'], u, v, inner_dwell_mode, dwell_by_fab) <= hard_budget
                    and (max_ops <= 0 or _ops_stops_count(car_trips[c['car_id']]) + (2 if c['hub'] in (u, v) else 4) <= max_ops)
                ]
                if helper_candidates:
                    pick = min(helper_candidates, key=lambda c: car_used[c['car_id']] + _excursion_cost(c['hub'], u, v, inner_dwell_mode, dwell_by_fab))
                    h = pick['hub']
                    if h in (u, v):
                        other = v if h == u else u
                        car_trips[pick['car_id']].append(('rt', other, 48, 48))
                    else:
                        near, far = (u, v) if _transit_mins(h, u) <= _transit_mins(h, v) else (v, u)
                        c_hu = 48 if (dem24_map.get((h, near), 0) > 0) else 0
                        c_uh = 48 if (dem24_map.get((near, h), 0) > 0) else 0
                        car_trips[pick['car_id']].append(('exc', near, far, c_hu, 48, 48, c_uh))
                    car_used[pick['car_id']] += _excursion_cost(h, u, v, inner_dwell_mode, dwell_by_fab)
                    continue

                # 3) 車隊總工時或站數上限不敷需求紅線 -> 回傳明確瓶頸訊息
                fleet_label = "6 車 (含 Car_U)" if include_car_u else "常規 5 車"
                return {
                    'feasible': False,
                    'error_code': 'INFEASIBLE_NEED_CAR_U',
                    'message': (
                        f"{shift}班{fleet_label}物理工時已達上限（紅線 {params['max_util_pct']:.0f}%、"
                        f"作業 {'25±2m' if inner_dwell_mode == 'comfort_25' else '15m'}"
                        f"{f'、站限 {max_ops}' if max_ops > 0 else ''}），"
                        f"無法吸收走廊 {u}<->{v} 之必要趟次。"
                        + ("請放寬負載紅線或站數上限。" if include_car_u else "建議放寬負載紅線或啟用備援車輛 Car_U 支援。")
                    ),
                }

        # Stage 1.5：統一競標階段（依真實目標函數微分解：直達 'rt' vs. 雙段小環 'tri24' vs. 跨走廊多站環廠 'tri_od'）
        total_dem_all = max(1.0, float(sum(v for v in dem24_map.values() if v > 0)))

        def _dir_shift_cap(f_from: str, f_to: str) -> int:
            """精確統計單向 (f_from -> f_to) 在目前班別實際發車可載運能（杜絕單向環廠虛計雙向運能）。"""
            tot_c = 0
            for c_m in active_fleet:
                cid_m = c_m['car_id']
                hm = c_m['hub']
                for t in car_trips[cid_m]:
                    if t[0] == 'rt':
                        if f_from == hm and f_to == t[1]:
                            tot_c += t[2]
                        elif f_from == t[1] and f_to == hm:
                            tot_c += t[3]
                    elif t[0] == 'tri':
                        if (f_from, f_to) == (hm, t[1]):
                            tot_c += t[3]
                        elif (f_from, f_to) == (t[1], t[2]):
                            tot_c += t[4]
                        elif (f_from, f_to) == (t[2], hm):
                            tot_c += t[5]
                    elif t[0] == 'tri24':
                        if (f_from, f_to) == (hm, t[1]):
                            tot_c += t[3]
                        elif (f_from, f_to) == (hm, t[2]):
                            tot_c += t[4]
                        elif (f_from, f_to) == (t[1], hm):
                            tot_c += t[5]
                        elif (f_from, f_to) == (t[2], hm):
                            tot_c += t[6]
                    elif t[0] == 'tri_od':
                        if (f_from, f_to) == (hm, t[1]):
                            tot_c += t[3]
                        elif (f_from, f_to) == (hm, t[2]):
                            tot_c += t[4]
                        elif (f_from, f_to) == (t[1], t[2]):
                            tot_c += t[5]
                        elif (f_from, f_to) == (t[2], hm):
                            tot_c += t[6]
                    elif t[0] == 'exc':
                        if (f_from, f_to) == (hm, t[1]):
                            tot_c += t[3]
                        elif (f_from, f_to) == (t[1], t[2]):
                            tot_c += t[4]
                        elif (f_from, f_to) == (t[2], t[1]):
                            tot_c += t[5]
                        elif (f_from, f_to) == (t[1], hm):
                            tot_c += t[6]
            return tot_c

        def _od_marginal_benefit(
            o_fab: str,
            d_fab: str,
            n_dir: int,
            d_dir: int,
            n_sh_override: Optional[int] = None,
        ) -> float:
            """嚴格對齊 Stage 2 目標規劃導數：需求加權 1440*D/(n(n+1)) + 班別意識最長班距超標偏差 d_od^+ 減少量。"""
            if d_dir <= 0:
                return 0.0
            n_eff = max(1, n_dir)
            n_sh = max(
                1,
                shift_dir_counts[shift].get((o_fab, d_fab), 0) if n_sh_override is None else n_sh_override,
            )
            base = 1440.0 * float(d_dir) / (n_eff * (n_eff + 1))
            gap_before = max(GAP_PEAK_FACTOR * 1440.0 / n_eff, 720.0 / n_sh)
            gap_after = max(GAP_PEAK_FACTOR * 1440.0 / (n_eff + 1), 720.0 / (n_sh + 1))
            delta_d_plus = max(0.0, gap_before - GAP_SOFT_CEILING_MINS) - max(0.0, gap_after - GAP_SOFT_CEILING_MINS)
            if delta_d_plus > 0.0:
                base += W_GAP_EXCESS * delta_d_plus * total_dem_all
            return base

        def _dir_gap_and_wait_gain(o_fab: str, d_fab: str) -> float:
            d_dir = dem_od_map.get((o_fab, d_fab), 0)
            if d_dir <= 0:
                return 0.0
            return _od_marginal_benefit(o_fab, d_fab, dir_24h_count.get((o_fab, d_fab), 2), d_dir)

        def _dir_drop_loss(o_fab: str, d_fab: str) -> float:
            """計算抽離 1 趟 (o_fab -> d_fab) 時，24H 與當班班距覆蓋損耗（與 _od_marginal_benefit 同口徑）。"""
            d_dir = dem_od_map.get((o_fab, d_fab), 0)
            if d_dir <= 0:
                return 0.0
            n_cur = max(2, dir_24h_count.get((o_fab, d_fab), 2))
            n_sh_cur = max(2, shift_dir_counts[shift].get((o_fab, d_fab), 2))
            return _od_marginal_benefit(o_fab, d_fab, n_cur - 1, d_dir, n_sh_override=n_sh_cur - 1)

        def _fill_delta_z2() -> int:
            added = 0
            while True:
                best_gain = 0.0
                best_action = None  # ('rt',...) | ('tri24',...) | ('tri_od',...) | ('tri_od_ext',...)
                for c in active_fleet:
                    cid = c['car_id']
                    h = c['hub']
                    spare = shift_budget - car_used[cid]
                    if spare < 25:
                        continue
                    cur_stops = _ops_stops_count(car_trips[cid])
                    if max_ops > 0 and cur_stops + 2 > max_ops:
                        continue

                    # 選項 1：加開 48 批直達專車 ('rt')，雙邊有向加總
                    for (u, v), _max_dem in corridors.items():
                        if h not in (u, v):
                            continue
                        cost = _corridor_rt_cost(u, v, inner_dwell_mode, dwell_by_fab)
                        if cost > spare:
                            continue
                        b_rt = _dir_gap_and_wait_gain(u, v) + _dir_gap_and_wait_gain(v, u)
                        gain_rt = b_rt / cost
                        if gain_rt > best_gain:
                            best_gain = gain_rt
                            best_action = ('rt', cid, (u, v), v if h == u else u, cost)

                    # 選項 2 & 3：需要剩餘站限 >= 2 (tri24) 或 >= 3 (tri_od)
                    if h in INNER_FABS:
                        rt_indices: Dict[str, List[int]] = {}
                        for idx_t, t in enumerate(car_trips[cid]):
                            if t[0] == 'rt' and t[1] != h:
                                rt_indices.setdefault(t[1], []).append(idx_t)
                        targets = list(rt_indices.keys())
                        for i_u in range(len(targets)):
                            for i_v in range(i_u + 1, len(targets)):
                                u, v = targets[i_u], targets[i_v]
                                if not _tri_graph_allowed(h, u, v):
                                    continue
                                ku = tuple(sorted((h, u)))
                                kv = tuple(sorted((h, v)))
                                dem_hu = dem_od_map.get((h, u), 0)
                                dem_uh = dem_od_map.get((u, h), 0)
                                dem_hv = dem_od_map.get((h, v), 0)
                                dem_vh = dem_od_map.get((v, h), 0)
                                # 逐有向 OD 扣除既有趟次運能，減容轉換卡控安全緩衝天花板 convert_util_ratio（避免將主幹道抽乾至紅線）
                                other_hu = _dir_shift_cap(h, u) - 48
                                other_uh = _dir_shift_cap(u, h) - 48
                                other_hv = _dir_shift_cap(h, v) - 48
                                other_vh = _dir_shift_cap(v, h) - 48
                                if shift == 'day':
                                    n_base_u = req_shift_counts['night'].get(ku, 0) * 48
                                    n_base_v = req_shift_counts['night'].get(kv, 0) * 48
                                    req_hu = max(dem_hu / (2.0 * convert_util_ratio), float(math.ceil(dem_hu / convert_util_ratio) - n_base_u))
                                    req_uh = max(dem_uh / (2.0 * convert_util_ratio), float(math.ceil(dem_uh / convert_util_ratio) - n_base_u))
                                    req_hv = max(dem_hv / (2.0 * convert_util_ratio), float(math.ceil(dem_hv / convert_util_ratio) - n_base_v))
                                    req_vh = max(dem_vh / (2.0 * convert_util_ratio), float(math.ceil(dem_vh / convert_util_ratio) - n_base_v))
                                else:
                                    req_hu = float(math.ceil(dem_hu / convert_util_ratio) - day_final_dir_caps.get((h, u), 0))
                                    req_uh = float(math.ceil(dem_uh / convert_util_ratio) - day_final_dir_caps.get((u, h), 0))
                                    req_hv = float(math.ceil(dem_hv / convert_util_ratio) - day_final_dir_caps.get((h, v), 0))
                                    req_vh = float(math.ceil(dem_vh / convert_util_ratio) - day_final_dir_caps.get((v, h), 0))
                                need_u = max(0.0, req_hu - other_hu, req_uh - other_uh)
                                need_v = max(0.0, req_hv - other_hv, req_vh - other_vh)
                                if need_u > 48.0 or need_v > 48.0:
                                    continue
                                c_u = max(12, min(24, int(math.ceil(need_u / 2.0))))
                                c_v = max(12, min(24, int(math.ceil(need_v / 2.0))))
                                c_hu = _corridor_rt_cost(h, u, inner_dwell_mode, dwell_by_fab)
                                c_hv = _corridor_rt_cost(h, v, inner_dwell_mode, dwell_by_fab)
                                c_tri = _tri_cost(h, u, v, inner_dwell_mode, dwell_by_fab)
                                delta_cost = 2 * c_tri - c_hu - c_hv
                                if delta_cost > spare:
                                    continue
                                gain_tri24 = (
                                    _dir_gap_and_wait_gain(h, u)
                                    + _dir_gap_and_wait_gain(u, h)
                                    + _dir_gap_and_wait_gain(h, v)
                                    + _dir_gap_and_wait_gain(v, h)
                                )
                                # 真實物理繞路在車延遲（四方向各載 1 趟繞行）
                                d_uv = _fab_base_dwell(u, inner_dwell_mode, dwell_by_fab)
                                d_vv = _fab_base_dwell(v, inner_dwell_mode, dwell_by_fab)
                                det_hvu = max(0, _transit_mins(h, v) + d_vv + _transit_mins(v, u) - _transit_mins(h, u))
                                det_uvh = max(0, _transit_mins(u, v) + d_vv + _transit_mins(v, h) - _transit_mins(u, h))
                                det_huv = max(0, _transit_mins(h, u) + d_uv + _transit_mins(u, v) - _transit_mins(h, v))
                                det_vuh = max(0, _transit_mins(v, u) + d_uv + _transit_mins(u, h) - _transit_mins(v, h))
                                ride_penalty = 1.2 * (
                                    dem_hu * det_hvu / (dir_24h_count.get((h, u), 2) + 1)
                                    + dem_uh * det_uvh / (dir_24h_count.get((u, h), 2) + 1)
                                    + dem_hv * det_huv / (dir_24h_count.get((h, v), 2) + 1)
                                    + dem_vh * det_vuh / (dir_24h_count.get((v, h), 2) + 1)
                                )
                                net_gain = (gain_tri24 - ride_penalty) / max(15, delta_cost)
                                if net_gain > best_gain:
                                    best_gain = net_gain
                                    best_action = ('tri24', cid, rt_indices[u][0], rt_indices[v][0], u, v, c_u, c_v, delta_cost)

                        shift_tri_od_cnt = sum(1 for c_m in active_fleet for tr_m in car_trips[c_m['car_id']] if tr_m[0] == 'tri_od')
                        car_tri_od_cnt = sum(1 for tr_m in car_trips[cid] if tr_m[0] == 'tri_od')
                        loop_bal_w = (0.75 ** car_tri_od_cnt) * (0.70 if (shift == 'night' and shift_tri_od_cnt >= max(1, day_tri_od_cnt)) else 1.0)

                        # 選項 3A：新建整趟跨走廊多站環廠 ('tri_od'：H->u->v->H)
                        if max_ops <= 0 or cur_stops + 3 <= max_ops:
                            for (u_raw, v_raw), _dem_uv in corridors.items():
                                if h in (u_raw, v_raw):
                                    continue
                                for u, v in ((u_raw, v_raw), (v_raw, u_raw)):
                                    if dem_od_map.get((u, v), 0) <= 0:
                                        continue
                                    if not _tri_graph_allowed(h, u, v):
                                        continue
                                    c_tri = _tri_cost(h, u, v, inner_dwell_mode, dwell_by_fab)
                                    if c_tri > spare:
                                        continue
                                    detour_hv = max(0, _transit_mins(h, u) + _fab_base_dwell(u, inner_dwell_mode, dwell_by_fab) + _transit_mins(u, v) - _transit_mins(h, v))
                                    d_hv = dem_od_map.get((h, v), 0)
                                    n_hv = dir_24h_count.get((h, v), 2)
                                    gain_hv_bypass = 0.5 * _dir_gap_and_wait_gain(h, v) if d_hv > 0 else 0.0
                                    r_pen_hv = (d_hv * detour_hv / (n_hv + 1)) if d_hv > 0 else 0.0
                                    use_bypass = (gain_hv_bypass > r_pen_hv)
                                    c_hu_l = (24 if use_bypass else 48) if dem_od_map.get((h, u), 0) > 0 else 0
                                    c_hv_l = 24 if use_bypass else 0
                                    c_vh_l = 48 if dem_od_map.get((v, h), 0) > 0 else 0
                                    c_uv_l = 24 if use_bypass else 48
                                    b_total = _dir_gap_and_wait_gain(u, v)
                                    if c_hu_l > 0:
                                        b_total += _dir_gap_and_wait_gain(h, u)
                                    if c_vh_l > 0:
                                        b_total += _dir_gap_and_wait_gain(v, h)
                                    if c_hv_l > 0:
                                        b_total += gain_hv_bypass
                                    r_pen = r_pen_hv if use_bypass else 0.0
                                    empty_mins = 0
                                    if c_hu_l == 0 and c_hv_l == 0:
                                        empty_mins += _fab_base_dwell(h, inner_dwell_mode, dwell_by_fab) + _transit_mins(h, u)
                                    if c_vh_l == 0:
                                        empty_mins += _fab_base_dwell(v, inner_dwell_mode, dwell_by_fab) + _transit_mins(v, h)
                                    eff_cost = c_tri + 0.5 * empty_mins
                                    net_tri_od = loop_bal_w * (b_total - r_pen) / max(15.0, eff_cost)
                                    if net_tri_od > best_gain:
                                        best_gain = net_tri_od
                                        best_action = ('tri_od', cid, u, v, c_hu_l, c_hv_l, c_uv_l, c_vh_l, c_tri)

                        # 選項 3B：既有 rt(u) 增量改道併載環廠 ('tri_od_ext'：把 1 趟 rt(u) 延伸為 H->u->v->H，只增 1 站耗時)
                        if max_ops <= 0 or cur_stops + 1 <= max_ops:
                            for u, idx_list in rt_indices.items():
                                ku = tuple(sorted((h, u)))
                                dem_hu = dem_od_map.get((h, u), 0)
                                dem_uh = dem_od_map.get((u, h), 0)
                                if dem_uh > 0 and shift_dir_counts[shift].get((u, h), 0) < 2:
                                    continue
                                other_uh = _dir_shift_cap(u, h) - 48
                                if shift == 'day':
                                    req_uh = max(dem_uh / (2.0 * convert_util_ratio), float(math.ceil(dem_uh / convert_util_ratio) - req_shift_counts['night'].get(ku, 0) * 48))
                                else:
                                    req_uh = float(math.ceil(dem_uh / convert_util_ratio) - day_final_dir_caps.get((u, h), 0))
                                if other_uh < req_uh:
                                    continue
                                other_hu = _dir_shift_cap(h, u) - 48
                                if shift == 'day':
                                    req_hu = max(dem_hu / (2.0 * convert_util_ratio), float(math.ceil(dem_hu / convert_util_ratio) - req_shift_counts['night'].get(ku, 0) * 48))
                                else:
                                    req_hu = float(math.ceil(dem_hu / convert_util_ratio) - day_final_dir_caps.get((h, u), 0))
                                need_hu = max(0.0, req_hu - other_hu)
                                if need_hu > 48.0:
                                    continue
                                c_hu_cost = _corridor_rt_cost(h, u, inner_dwell_mode, dwell_by_fab)
                                for v in FAB_SHORT_MAP:
                                    if v in (h, u) or not _tri_graph_allowed(h, u, v):
                                        continue
                                    if dem_od_map.get((u, v), 0) <= 0:
                                        continue
                                    c_tri = _tri_cost(h, u, v, inner_dwell_mode, dwell_by_fab)
                                    delta_ext = c_tri - c_hu_cost
                                    if delta_ext > spare:
                                        continue
                                    detour_hv = max(0, _transit_mins(h, u) + _fab_base_dwell(u, inner_dwell_mode, dwell_by_fab) + _transit_mins(u, v) - _transit_mins(h, v))
                                    d_hv = dem_od_map.get((h, v), 0)
                                    n_hv = dir_24h_count.get((h, v), 2)
                                    gain_hv_bypass = 0.5 * _dir_gap_and_wait_gain(h, v) if d_hv > 0 else 0.0
                                    r_pen_hv = (d_hv * detour_hv / (n_hv + 1)) if d_hv > 0 else 0.0
                                    use_bypass = (gain_hv_bypass > r_pen_hv)
                                    if dem_hu > 0:
                                        c_hu_l = (min(48, max(24, int(math.ceil(need_hu)))) if use_bypass else 48)
                                    else:
                                        c_hu_l = 0
                                    if dem_hu > 0 and c_hu_l == 0 and shift_dir_counts[shift].get((h, u), 0) < 2:
                                        continue
                                    rem_leave_h = 48 - c_hu_l
                                    c_hv_l = min(24, rem_leave_h) if use_bypass else 0
                                    c_uv_l = 48 - c_hv_l
                                    if c_uv_l < 12:
                                        continue
                                    c_vh_l = 48 if dem_od_map.get((v, h), 0) > 0 else 0
                                    b_ext = _dir_gap_and_wait_gain(u, v) - _dir_drop_loss(u, h)
                                    if dem_hu > 0:
                                        if c_hu_l == 0:
                                            b_ext -= _dir_drop_loss(h, u)
                                        elif c_hu_l < 48:
                                            b_ext -= ((48 - c_hu_l) / 48.0) * 0.35 * _dir_gap_and_wait_gain(h, u)
                                    if c_vh_l > 0:
                                        b_ext += _dir_gap_and_wait_gain(v, h)
                                    if c_hv_l > 0:
                                        b_ext += (c_hv_l / 24.0) * gain_hv_bypass
                                    r_pen = ((c_hv_l / 24.0) * r_pen_hv) if (c_hv_l > 0 and d_hv > 0) else 0.0
                                    empty_mins = 0
                                    if c_hu_l == 0 and c_hv_l == 0:
                                        empty_mins += _fab_base_dwell(h, inner_dwell_mode, dwell_by_fab) + _transit_mins(h, u)
                                    if c_vh_l == 0:
                                        empty_mins += _fab_base_dwell(v, inner_dwell_mode, dwell_by_fab) + _transit_mins(v, h)
                                    eff_ext = max(15.0, float(delta_ext) + 0.5 * empty_mins)
                                    net_ext = loop_bal_w * (b_ext - r_pen) / eff_ext
                                    if net_ext > best_gain:
                                        best_gain = net_ext
                                        best_action = ('tri_od_ext', cid, idx_list[0], u, v, c_hu_l, c_hv_l, c_uv_l, c_vh_l, delta_ext)

                if best_action is None:
                    break
                if best_action[0] == 'rt':
                    _, cid, key, other, cost = best_action
                    hub_f = ALL_FLEET_BY_ID[cid]['hub']
                    car_trips[cid].append(('rt', other, 48, 48))
                    car_used[cid] += cost
                    for ka, kb in ((hub_f, other), (other, hub_f)):
                        if (ka, kb) in dir_24h_count:
                            dir_24h_count[(ka, kb)] += 1
                            shift_dir_counts[shift][(ka, kb)] += 1
                elif best_action[0] == 'tri24':
                    _, cid, iu, iv, u, v, c_u, c_v, delta_cost = best_action
                    hub_f = ALL_FLEET_BY_ID[cid]['hub']
                    for pop_i in sorted((iu, iv), reverse=True):
                        car_trips[cid].pop(pop_i)
                    car_trips[cid].append(('tri24', u, v, c_u, c_v, c_u, c_v))
                    car_trips[cid].append(('tri24', v, u, c_v, c_u, c_v, c_u))
                    car_used[cid] += delta_cost
                    for ka, kb in ((hub_f, u), (u, hub_f), (hub_f, v), (v, hub_f)):
                        if (ka, kb) in dir_24h_count:
                            dir_24h_count[(ka, kb)] += 1
                            shift_dir_counts[shift][(ka, kb)] += 1
                elif best_action[0] == 'tri_od_ext':
                    _, cid, idx_rt, u, v, c_hu_l, c_hv_l, c_uv_l, c_vh_l, delta_ext = best_action
                    hub_f = ALL_FLEET_BY_ID[cid]['hub']
                    car_trips[cid].pop(idx_rt)
                    car_trips[cid].append(('tri_od', u, v, c_hu_l, c_hv_l, c_uv_l, c_vh_l))
                    car_used[cid] += delta_ext
                    if (u, hub_f) in dir_24h_count:
                        dir_24h_count[(u, hub_f)] = max(0, dir_24h_count[(u, hub_f)] - 1)
                        shift_dir_counts[shift][(u, hub_f)] = max(0, shift_dir_counts[shift][(u, hub_f)] - 1)
                    if c_hu_l == 0 and (hub_f, u) in dir_24h_count:
                        dir_24h_count[(hub_f, u)] = max(0, dir_24h_count[(hub_f, u)] - 1)
                        shift_dir_counts[shift][(hub_f, u)] = max(0, shift_dir_counts[shift][(hub_f, u)] - 1)
                    for ka, kb, w_inc in (
                        (hub_f, v, c_hv_l),
                        (u, v, c_uv_l),
                        (v, hub_f, c_vh_l),
                    ):
                        if w_inc > 0 and (ka, kb) in dir_24h_count:
                            dir_24h_count[(ka, kb)] += 1
                            shift_dir_counts[shift][(ka, kb)] += 1
                else:
                    _, cid, u, v, c_hu_l, c_hv_l, c_uv_l, c_vh_l, cost_od = best_action
                    hub_f = ALL_FLEET_BY_ID[cid]['hub']
                    car_trips[cid].append(('tri_od', u, v, c_hu_l, c_hv_l, c_uv_l, c_vh_l))
                    car_used[cid] += cost_od
                    for ka, kb, w_inc in (
                        (hub_f, u, c_hu_l),
                        (hub_f, v, c_hv_l),
                        (u, v, c_uv_l),
                        (v, hub_f, c_vh_l),
                    ):
                        if w_inc > 0 and (ka, kb) in dir_24h_count:
                            dir_24h_count[(ka, kb)] += 1
                            shift_dir_counts[shift][(ka, kb)] += 1
                added += 1
            return added

        def _try_triangular_merge_step() -> bool:
            """條件 B：跨車 3 站三角小環車常態合併 (只要 Y 未超 soft_budget、未超站限且兩車落差 <= 75m，將 rt(u)+rt(v)+rt(u,v) 合併為 tri(u,v)+tri(v,u))。"""
            best_tri = None
            best_tri_score = None
            for cx in active_fleet:
                xid, u_fab = cx['car_id'], cx['hub']
                if u_fab not in INNER_FABS:
                    continue
                for ix, tx in enumerate(car_trips[xid]):
                    if tx[0] != 'rt' or tx[1] not in INNER_FABS or tx[1] == u_fab:
                        continue
                    v_fab = tx[1]
                    cost_uv = _corridor_rt_cost(u_fab, v_fab, inner_dwell_mode, dwell_by_fab)
                    for cy in active_fleet:
                        yid, hy = cy['car_id'], cy['hub']
                        if yid == xid or hy not in INNER_FABS or hy in (u_fab, v_fab):
                            continue
                        new_y = car_used[yid] + cost_uv
                        new_x = car_used[xid] - cost_uv
                        if new_y > shift_budget or new_y - new_x > 75:
                            continue
                        if max_ops > 0 and _ops_stops_count(car_trips[yid]) + 2 > max_ops:
                            continue
                        iu_y = next((i for i, t in enumerate(car_trips[yid]) if t[0] == 'rt' and t[1] == u_fab), None)
                        iv_y = next((i for i, t in enumerate(car_trips[yid]) if t[0] == 'rt' and t[1] == v_fab), None)
                        if iu_y is None or iv_y is None:
                            continue
                        old_sq = car_used[xid] ** 2 + car_used[yid] ** 2
                        new_sq = new_x ** 2 + new_y ** 2
                        score = (old_sq - new_sq, -abs(new_y - new_x))
                        if best_tri_score is None or score > best_tri_score:
                            best_tri_score = score
                            best_tri = (xid, ix, yid, iu_y, iv_y, u_fab, v_fab, cost_uv)
            if best_tri is None:
                return False
            xid, ix, yid, iu_y, iv_y, u_fab, v_fab, cost_uv = best_tri
            car_trips[xid].pop(ix)
            for pop_i in sorted((iu_y, iv_y), reverse=True):
                car_trips[yid].pop(pop_i)
            car_trips[yid].append(('tri', u_fab, v_fab, 48, 48, 48))
            car_trips[yid].append(('tri', v_fab, u_fab, 48, 48, 48))
            car_used[xid] -= cost_uv
            car_used[yid] += cost_uv
            return True

        # Stage 1.5A：在 ΔZ₂ 填滿前先進行條件 B 三角小環車合併，趁各車尚有餘裕時主動成環
        for _ in range(12):
            if not _try_triangular_merge_step():
                break

        _fill_delta_z2()

        # Stage 1.5B：跨車長短程均衡對調 (Cross-Car Trip Swap)
        # 1) 直接共端點移轉：將高負載車之 ('rt', h_Y) 移轉給尚有站限與工時餘裕之低負載車 Y，降低工時變異
        # 2) 三車環狀長短程對調 (A->B->C->A)：在各車總站數不變下，讓撞到站限的低工時車換入長程趟次、釋出短程趟次
        for _ in range(24):
            improved = False
            # (a) 直接共端點移轉
            best_transfer = None
            best_var_gain = 1
            for cx in active_fleet:
                xid, hx = cx['car_id'], cx['hub']
                for idx_t, t in enumerate(car_trips[xid]):
                    if t[0] != 'rt':
                        continue
                    hy = t[1]
                    if hy == hx:
                        continue
                    cost = _corridor_rt_cost(hx, hy, inner_dwell_mode, dwell_by_fab)
                    for cy in active_fleet:
                        yid = cy['car_id']
                        if yid == xid or cy['hub'] != hy:
                            continue
                        if car_used[yid] + cost > shift_budget:
                            continue
                        if max_ops > 0 and _ops_stops_count(car_trips[yid]) + 2 > max_ops:
                            continue
                        old_sq = car_used[xid] ** 2 + car_used[yid] ** 2
                        new_sq = (car_used[xid] - cost) ** 2 + (car_used[yid] + cost) ** 2
                        gain = old_sq - new_sq
                        if gain > best_var_gain:
                            best_var_gain = gain
                            best_transfer = (xid, idx_t, yid, hx, cost)
            if best_transfer is not None:
                xid, idx_t, yid, hx, cost = best_transfer
                car_trips[xid].pop(idx_t)
                car_trips[yid].append(('rt', hx, 48, 48))
                car_used[xid] -= cost
                car_used[yid] += cost
                improved = True
                continue

            # (b) 三車環狀長短程對調 (站數不變)
            best_cycle = None
            best_cycle_gain = 1
            for ca in active_fleet:
                aid, ha = ca['car_id'], ca['hub']
                for ia, ta in enumerate(car_trips[aid]):
                    if ta[0] != 'rt' or ta[1] == ha:
                        continue
                    hb = ta[1]
                    cab = _corridor_rt_cost(ha, hb, inner_dwell_mode, dwell_by_fab)
                    for cb in active_fleet:
                        bid = cb['car_id']
                        if bid == aid or cb['hub'] != hb:
                            continue
                        for ib, tb in enumerate(car_trips[bid]):
                            if tb[0] != 'rt' or tb[1] in (ha, hb):
                                continue
                            hc = tb[1]
                            cbc = _corridor_rt_cost(hb, hc, inner_dwell_mode, dwell_by_fab)
                            for cc in active_fleet:
                                cid_c = cc['car_id']
                                if cid_c in (aid, bid) or cc['hub'] != hc:
                                    continue
                                for ic, tc in enumerate(car_trips[cid_c]):
                                    if tc[0] != 'rt' or tc[1] != ha:
                                        continue
                                    cca = _corridor_rt_cost(hc, ha, inner_dwell_mode, dwell_by_fab)
                                    na = car_used[aid] - cab + cca
                                    nb = car_used[bid] - cbc + cab
                                    nc = car_used[cid_c] - cca + cbc
                                    if (na > car_used[aid] and na > shift_budget) or (nb > car_used[bid] and nb > shift_budget) or (nc > car_used[cid_c] and nc > shift_budget):
                                        continue
                                    old_sq = car_used[aid] ** 2 + car_used[bid] ** 2 + car_used[cid_c] ** 2
                                    new_sq = na ** 2 + nb ** 2 + nc ** 2
                                    gain = old_sq - new_sq
                                    if gain > best_cycle_gain:
                                        best_cycle_gain = gain
                                        best_cycle = (aid, ia, bid, ib, cid_c, ic, ha, hb, hc, cab, cbc, cca)
            if best_cycle is not None:
                aid, ia, bid, ib, cid_c, ic, ha, hb, hc, cab, cbc, cca = best_cycle
                car_trips[aid][ia] = ('rt', hc, 48, 48)
                car_trips[bid][ib] = ('rt', ha, 48, 48)
                car_trips[cid_c][ic] = ('rt', hb, 48, 48)
                car_used[aid] = car_used[aid] - cab + cca
                car_used[bid] = car_used[bid] - cbc + cab
                car_used[cid_c] = car_used[cid_c] - cca + cbc
                improved = True
                continue

            # (c) 條件 B：跨車 3 站三角小環車常態合併
            if _try_triangular_merge_step():
                improved = True

            if not improved:
                break

        # 對調後若有釋出工時餘裕，再執行一次統一競標補滿
        _fill_delta_z2()

        # 依日/夜相位錯開順序排列（夜間採反向相位以打散單班低頻走廊對稱撞時）
        for cid in car_trips:
            car_trips[cid] = _order_trips_for_diversity(car_trips[cid], reverse_phase=(shift == 'night'))

        if shift == 'day':
            for ka, kb in list(corridors.keys()):
                day_final_dir_caps[(ka, kb)] = _dir_shift_cap(ka, kb)
                day_final_dir_caps[(kb, ka)] = _dir_shift_cap(kb, ka)
            day_tri_od_cnt = sum(1 for cid_m in car_trips for tr_m in car_trips[cid_m] if tr_m[0] == 'tri_od')

        assigned_by_shift[shift] = car_trips

    # Stage 2：建立日夜時間軸，嚴格依「泊位衝突 > (最長班距 + 總待運 + 全隊空窗) > 連續同目的地」搜尋最佳相位
    def _can_stagger(sh_key: str, car_id: str) -> bool:
        tr_list = assigned_by_shift[sh_key][car_id]
        if len(tr_list) < 4:
            return False
        c_hub = ALL_FLEET_BY_ID[car_id]['hub']
        c_used = sum(_trip_cost(c_hub, tr, inner_dwell_mode, dwell_by_fab) for tr in tr_list)
        term_cost = BASE_DWELL_MINS if preload_break_mode else (2 * BASE_DWELL_MINS)
        extra_ops = 1 if preload_break_mode else 2
        if hard_budget - c_used < term_cost + 25:
            return False
        if max_ops > 0 and _ops_stops_count(tr_list) + extra_ops > max_ops:
            return False
        return True

    stagger_by_shift = {
        sh: {c['car_id']: ((i % 2 == 1) and _can_stagger(sh, c['car_id']))
             for i, c in enumerate(active_fleet)}
        for sh in ('day', 'night')
    }

    outbound_degrees: Dict[str, set] = {}
    for (fo, fd), dval in dem24_map.items():
        if dval > 0:
            outbound_degrees.setdefault(norm_fab(fo), set()).add(norm_fab(fd))

    stage2_cfg: Dict[str, float] = {'w_gap_unw': 0.0}

    def _starving_ods(rows_all: List[Dict[str, Any]]) -> set:
        """回傳 24H 最長班距 > STAGE2_STARVE_CEILING_MINS 之有向需求走廊集合（供 Stage 2 單趟搬移鄰域聚焦）。"""
        phs_map: Dict[Tuple[str, str], List[int]] = {}
        for r in rows_all:
            if r['is_break'] == 0 and r['capacity_batches'] > 0:
                ph = (r['dep_min'] - 455) % 1440
                for fc, tc, _b in parse_od_pairs(r):
                    phs_map.setdefault((fc, tc), []).append(ph)
        out = set()
        for (o, d), dem_val in dem24_map.items():
            if dem_val <= 0:
                continue
            phs = sorted(phs_map.get((o, d), []))
            if not phs:
                out.add((o, d))
                continue
            gmax = max([phs[k + 1] - phs[k] for k in range(len(phs) - 1)] + [1440 - phs[-1] + phs[0]])
            if gmax > STAGE2_STARVE_CEILING_MINS:
                out.add((o, d))
        return out

    def _eval_24h_goal_cost(
        rows_day: List[Dict[str, Any]],
        rows_night: List[Dict[str, Any]],
        with_starve: bool = False,
    ) -> Tuple[Any, ...]:
        combined = rows_day + rows_night
        od_phases: Dict[Tuple[str, str], List[int]] = {}
        all_phases: List[int] = []
        od_ride_sum: Dict[Tuple[str, str], float] = {}
        od_ride_cnt: Dict[Tuple[str, str], int] = {}
        by_cs: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        by_fs: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for r in combined:
            by_cs.setdefault((r['car_id'], r['shift']), []).append(r)
            if r['is_break'] == 0:
                by_fs.setdefault((r['shift'], r['fab_code']), []).append(r)
        dock_confs = len(_find_dock_conflicts({c: [r for r in rows_day if r['car_id'] == c] for c in assigned_by_shift['day']})) + \
                     len(_find_dock_conflicts({c: [r for r in rows_night if r['car_id'] == c] for c in assigned_by_shift['night']}))
        soft2_confs = 0
        for (_sf, fab_c), flist in by_fs.items():
            nf = norm_fab(fab_c)
            if nf in ('嘉晶篤行', '嘉晶創新') or (outbound_degrees and len(outbound_degrees.get(nf, set())) <= 1):
                continue
            flist.sort(key=lambda x: x['dep_min'])
            for ii in range(len(flist) - 1):
                s1, s2 = flist[ii], flist[ii + 1]
                d1, d2 = norm_fab(s1.get('dest_fab')), norm_fab(s2.get('dest_fab'))
                if d1 and d2 and d1 == d2 and ('專車' not in s1['mode'] or '專車' not in s2['mode']):
                    soft2_confs += 1
        for (_cid, _sh), seq in by_cs.items():
            seq.sort(key=lambda x: x['stop_no'])
            active_cargo = []
            for s in seq:
                if s['is_break'] == 0 and s['capacity_batches'] > 0:
                    ph = (s['dep_min'] - 455) % 1440
                    all_phases.append(ph)
                    for fc, tc, b in parse_od_pairs(s):
                        od_phases.setdefault((fc, tc), []).append(ph)
                        active_cargo.append((fc, tc, b, s['dep_min']))
                if s['is_break'] == 0 and s['fab_code']:
                    cf = norm_fab(s['fab_code'])
                    kept = []
                    for co, cd, cb, cdep in active_cargo:
                        if cd == cf:
                            od_ride_sum[(co, cd)] = od_ride_sum.get((co, cd), 0.0) + cb * max(0, s['arr_min'] - cdep)
                            od_ride_cnt[(co, cd)] = od_ride_cnt.get((co, cd), 0) + cb
                        else:
                            kept.append((co, cd, cb, cdep))
                    active_cargo = kept
        tot_gap_weighted = 0.0
        tot_lead_weighted = 0.0
        sum_dem = 0.0
        excess_gap_sum = 0.0
        excess_unw_sum = 0.0
        starve_unw_sum = 0.0
        n_od_active = 0
        for (o, d), dem_val in dem24_map.items():
            if dem_val <= 0:
                continue
            sum_dem += dem_val
            phs = sorted(od_phases.get((o, d), []))
            if not phs:
                gmax, rwait = 1440.0, 720.0
            else:
                gs = [phs[k + 1] - phs[k] for k in range(len(phs) - 1)] + [1440 - phs[-1] + phs[0]]
                gmax = float(max(gs))
                rwait = sum(g * g for g in gs) / 2880.0
            if gmax > GAP_SOFT_CEILING_MINS:
                excess_gap_sum += dem_val * (gmax - GAP_SOFT_CEILING_MINS)
                excess_unw_sum += (gmax - GAP_SOFT_CEILING_MINS)
            if gmax > STAGE2_STARVE_CEILING_MINS:
                starve_unw_sum += (gmax - STAGE2_STARVE_CEILING_MINS)
            n_od_active += 1
            rcnt = od_ride_cnt.get((o, d), 0)
            rride = (od_ride_sum.get((o, d), 0.0) / rcnt) if rcnt > 0 else 0.0
            tot_gap_weighted += dem_val * gmax
            tot_lead_weighted += dem_val * (rwait + rride)
        sum_dem = max(1.0, sum_dem)
        avg_gap = tot_gap_weighted / sum_dem
        avg_lead = tot_lead_weighted / sum_dem
        all_s = sorted(all_phases)
        blackout = max([all_s[k + 1] - all_s[k] for k in range(len(all_s) - 1)] + [1440 - all_s[-1] + all_s[0]]) if all_s else 1440
        # 標準量綱目標函數（單位：分鐘）：總待運(1.0)為主軸 + 最長班距(0.35) + 需求加權偏差 d_od^+(0.02) + 全隊空窗(0.35) + soft2(1.0)
        obj = 1.0 * avg_lead + 0.35 * avg_gap + 0.02 * (excess_gap_sum / sum_dem) + 0.35 * blackout + W_SOFT2_GOAL * soft2_confs
        n_od_active = max(1, n_od_active)
        # 多起點搜尋用：各走廊等權（不依需求量加權）之最長班距超標均值，避免低需求冷門走廊於需求加權中被稀釋
        obj += stage2_cfg['w_gap_unw'] * (excess_unw_sum / n_od_active)
        if with_starve:
            return (dock_confs, obj, soft2_confs, starve_unw_sum / n_od_active)
        return (dock_confs, obj, soft2_confs)

    init_assigned = {
        sh: {cid: list(seq) for cid, seq in assigned_by_shift[sh].items()}
        for sh in ('day', 'night')
    }
    init_stagger = {sh: dict(stagger_by_shift[sh]) for sh in ('day', 'night')}

    def _stage2_search() -> Tuple[Tuple[Any, ...], Dict[str, List[Dict[str, Any]]]]:
        # 每個起點皆自 Stage 1.5 原始趟次序與錯峰旗標重新出發，互不污染
        for sh0 in ('day', 'night'):
            for cid0, seq0 in init_assigned[sh0].items():
                assigned_by_shift[sh0][cid0] = list(seq0)
            stagger_by_shift[sh0].clear()
            stagger_by_shift[sh0].update(init_stagger[sh0])
        built_shifts = {
            sh: _optimize_shift_headways(
                assigned_by_shift[sh], sh, dem24_map, seed=seed, fleet=active_fleet,
                inner_dwell_mode=inner_dwell_mode, dwell_by_fab=dwell_by_fab,
                preload_break_mode=preload_break_mode, stagger_flags=stagger_by_shift[sh],
            )
            for sh in ('day', 'night')
        }
        best_eval = _eval_24h_goal_cost(built_shifts['day'], built_shifts['night'])

        def _run_stage2_rounds(max_rounds: int, rescue_fwd: bool = False) -> None:
            nonlocal best_eval
            for _rnd in range(max_rounds):
                improved_rot = False
                sweep_fleet = active_fleet if (_rnd % 2 == 0) else list(reversed(active_fleet))
                for sh in ('day', 'night'):
                    if rescue_fwd and best_eval[0] == 0:
                        return
                    for c_meta in sweep_fleet:
                        cid = c_meta['car_id']
                        orig_seq = list(assigned_by_shift[sh][cid])
                        n_tr = len(orig_seq)
                        if n_tr <= 1:
                            continue
                        orig_stag = stagger_by_shift[sh][cid]
                        best_local_seq = orig_seq
                        best_local_stag = orig_stag
                        best_local_rows = built_shifts[sh]
                        stag_opts = (False, True) if _can_stagger(sh, cid) else (False,)
                        cand_sequences = [(orig_seq[rot:] + orig_seq[:rot]) for rot in range(n_tr)]
                        if best_eval[0] > 0 or best_eval[2] > 0 or n_tr <= 10:
                            max_span = 5 if rescue_fwd else (n_tr if (best_eval[0] > 0 or n_tr <= 10) else 5)
                            for ii in range(n_tr):
                                for jj in range(ii + 1, min(n_tr, ii + max_span)):
                                    if orig_seq[ii] != orig_seq[jj]:
                                        sw = list(orig_seq)
                                        sw[ii], sw[jj] = sw[jj], sw[ii]
                                        cand_sequences.append(sw)
                        # 斷料走廊（最長班距 > 600 分）單趟搬移鄰域：每班僅 1 趟之冷門走廊無法靠旋轉／鄰近互換
                        # 移到對向班次的相對位置（如 17:08 與 23:47 → 班距 1041 分），故將該趟逐一插入其餘序位
                        starving_ods = _starving_ods(built_shifts['day'] + built_shifts['night']) if stage2_cfg['w_gap_unw'] > 0.0 else set()
                        if starving_ods and not rescue_fwd and stage2_cfg['w_gap_unw'] > 0.0:
                            hub_c = ALL_FLEET_BY_ID[cid]['hub']
                            for ii, tr_i in enumerate(orig_seq):
                                touch = {hub_c} | {x for x in tr_i[1:3] if isinstance(x, str)}
                                if not any(o_s in touch and d_s in touch for (o_s, d_s) in starving_ods):
                                    continue
                                rest = orig_seq[:ii] + orig_seq[ii + 1:]
                                for jj in range(n_tr):
                                    if jj == ii:
                                        continue
                                    mv = list(rest)
                                    mv.insert(jj, tr_i)
                                    if mv != orig_seq:
                                        cand_sequences.append(mv)
                        for c_idx_s, cand_seq in enumerate(cand_sequences):
                            for cand_stag in (stag_opts if c_idx_s < n_tr else (best_local_stag,)):
                                if not rescue_fwd and c_idx_s == 0 and cand_stag == orig_stag:
                                    continue
                                assigned_by_shift[sh][cid] = cand_seq
                                stagger_by_shift[sh][cid] = cand_stag
                                cand_sh_rows = _optimize_shift_headways(
                                    assigned_by_shift[sh], sh, dem24_map, seed=seed, fleet=active_fleet,
                                    inner_dwell_mode=inner_dwell_mode, dwell_by_fab=dwell_by_fab,
                                    preload_break_mode=preload_break_mode, stagger_flags=stagger_by_shift[sh],
                                    allow_multi_reserve=False, quick_borrow_fwd=rescue_fwd,
                                )
                                cand_eval = _eval_24h_goal_cost(
                                    cand_sh_rows if sh == 'day' else built_shifts['day'],
                                    cand_sh_rows if sh == 'night' else built_shifts['night'],
                                )
                                if cand_eval < best_eval:
                                    best_eval = cand_eval
                                    best_local_seq = cand_seq
                                    best_local_stag = cand_stag
                                    best_local_rows = cand_sh_rows
                                    improved_rot = True
                                    if rescue_fwd and best_eval[0] == 0:
                                        break
                            if rescue_fwd and best_eval[0] == 0:
                                break
                        assigned_by_shift[sh][cid] = best_local_seq
                        stagger_by_shift[sh][cid] = best_local_stag
                        built_shifts[sh] = best_local_rows
                        if rescue_fwd and best_eval[0] == 0:
                            return
                if not improved_rot:
                    break

        def _apply_multi_reserve_rescue() -> None:
            nonlocal best_eval
            for sh in ('day', 'night'):
                rescued_rows = _optimize_shift_headways(
                    assigned_by_shift[sh], sh, dem24_map, seed=seed, fleet=active_fleet,
                    inner_dwell_mode=inner_dwell_mode, dwell_by_fab=dwell_by_fab,
                    preload_break_mode=preload_break_mode, stagger_flags=stagger_by_shift[sh],
                    allow_multi_reserve=True,
                )
                rescued_eval = _eval_24h_goal_cost(
                    rescued_rows if sh == 'day' else built_shifts['day'],
                    rescued_rows if sh == 'night' else built_shifts['night'],
                )
                if rescued_eval < best_eval:
                    best_eval = rescued_eval
                    built_shifts[sh] = rescued_rows
                    if best_eval[0] == 0:
                        return

        _run_stage2_rounds(max_rounds=3, rescue_fwd=False)

        # 若主搜尋後仍殘餘泊位衝突，依序以多階梯 reserve 與從初始序重啟 quick_borrow_fwd 座標搜尋補救（不拖慢主迴圈）
        if best_eval[0] > 0:
            _apply_multi_reserve_rescue()
            if best_eval[0] > 0:
                saved_eval = best_eval
                saved_shifts = {sh: list(rows) for sh, rows in built_shifts.items()}
                for sh in ('day', 'night'):
                    for cid, seq in init_assigned[sh].items():
                        assigned_by_shift[sh][cid] = list(seq)
                    stagger_by_shift[sh].update(init_stagger[sh])
                    built_shifts[sh] = _optimize_shift_headways(
                        assigned_by_shift[sh], sh, dem24_map, seed=seed, fleet=active_fleet,
                        inner_dwell_mode=inner_dwell_mode, dwell_by_fab=dwell_by_fab,
                        preload_break_mode=preload_break_mode, stagger_flags=stagger_by_shift[sh],
                        allow_multi_reserve=False, quick_borrow_fwd=True,
                    )
                best_eval = _eval_24h_goal_cost(built_shifts['day'], built_shifts['night'])
                if best_eval[0] > 0:
                    _run_stage2_rounds(max_rounds=2, rescue_fwd=True)
                if best_eval[0] > 0:
                    _apply_multi_reserve_rescue()
                if best_eval[0] > 0:
                    for sh_r in ('day', 'night'):
                        sh_confs = _find_dock_conflicts({
                            c_meta['car_id']: [r for r in built_shifts[sh_r] if r['car_id'] == c_meta['car_id']]
                            for c_meta in active_fleet
                        })
                        if not sh_confs:
                            continue
                        conf_cids = {c for _, cb, _, ca, _, _ in sh_confs for c in (cb, ca)}
                        for c_meta in active_fleet:
                            cid_r = c_meta['car_id']
                            if cid_r not in conf_cids:
                                continue
                            orig_sq = list(assigned_by_shift[sh_r][cid_r])
                            for rot_r in range(1, len(orig_sq)):
                                assigned_by_shift[sh_r][cid_r] = orig_sq[rot_r:] + orig_sq[:rot_r]
                                mr_rows = _optimize_shift_headways(
                                    assigned_by_shift[sh_r], sh_r, dem24_map, seed=seed, fleet=active_fleet,
                                    inner_dwell_mode=inner_dwell_mode, dwell_by_fab=dwell_by_fab,
                                    preload_break_mode=preload_break_mode, stagger_flags=stagger_by_shift[sh_r],
                                    allow_multi_reserve=True, quick_borrow_fwd=True,
                                )
                                mr_eval = _eval_24h_goal_cost(
                                    mr_rows if sh_r == 'day' else built_shifts['day'],
                                    mr_rows if sh_r == 'night' else built_shifts['night'],
                                )
                                if mr_eval < best_eval:
                                    best_eval = mr_eval
                                    built_shifts[sh_r] = mr_rows
                                    if best_eval[0] == 0:
                                        break
                            if best_eval[0] == 0:
                                break
                            assigned_by_shift[sh_r][cid_r] = orig_sq
                if saved_eval < best_eval:
                    built_shifts = saved_shifts
                    best_eval = saved_eval

        return best_eval, built_shifts

    stage2_candidates = []
    for w_prof in STAGE2_GAP_PROFILES:
        stage2_cfg['w_gap_unw'] = w_prof
        _ev_search, cand_shifts = _stage2_search()
        stage2_cfg['w_gap_unw'] = 0.0
        sel = _eval_24h_goal_cost(cand_shifts['day'], cand_shifts['night'], with_starve=True)
        # 選解準則：泊位衝突數優先，其次為原目標函數 + 斷料（最長班距 > 600 分）等權均值懲罰
        sel_key = (sel[0], sel[1] + W_STAGE2_STARVE_SELECT * sel[3])
        stage2_candidates.append((sel_key, len(stage2_candidates), cand_shifts))
    built_shifts = min(stage2_candidates, key=lambda x: (x[0], x[1]))[2]

    all_rows: List[Dict[str, Any]] = built_shifts['day'] + built_shifts['night']

    return {
        'feasible': True,
        'plan_code': plan_code,
        'rows': all_rows,
        'stops_count': len(all_rows),
        'total_fleet_cap_24h': sum(r['capacity_batches'] for r in all_rows if r['is_break'] == 0),
    }


def _load_car_u_rows(conn: sqlite3.Connection, year_month: str, plan_code: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT car_id, car_name, stop_no, shift, shift_label, fab_code, station_raw,
               station_location, mode, od_flow, origin_fab, dest_fab, time_range,
               arr_time, dep_time, arr_min, dep_min, dwell_mins, transit_mins,
               cargo_cmd, sop_details, capacity_batches, is_break
        FROM plan_schedules
        WHERE year_month = ? AND plan_code = ? AND car_id = 'Car_U'
        ORDER BY shift, stop_no
        """,
        (year_month, plan_code),
    ).fetchall()

    if not rows:
        rows = conn.execute(
            """
            SELECT car_id, car_name, stop_no, shift, shift_label, fab_code, station_raw,
                   station_location, mode, od_flow, origin_fab, dest_fab, time_range,
                   arr_time, dep_time, arr_min, dep_min, dwell_mins, transit_mins,
                   cargo_cmd, sop_details, capacity_batches, is_break
            FROM plan_schedules
            WHERE year_month = '2026-11' AND plan_code = 'plan3' AND car_id = 'Car_U'
            ORDER BY shift, stop_no
            """
        ).fetchall()

    return [dict(r) for r in rows]


def _persist_solution_to_temp_and_validate(
    db_path: str,
    year_month: str,
    plan_code: str,
    regular_rows: List[Dict[str, Any]],
    car_u_rows: List[Dict[str, Any]],
    solver_params: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Dict[str, Any], List[Dict[str, Any]]]:
    """先於暫存複本寫入並執行嚴格模式 ScheduleValidator (strict_loop=True)，通過後方可落地正式庫。"""
    combined = regular_rows + car_u_rows
    tmp_fd, tmp_path = tempfile.mkstemp(suffix='.db')
    os.close(tmp_fd)
    try:
        shutil.copy2(db_path, tmp_path)
        tconn = sqlite3.connect(tmp_path, isolation_level=None)
        try:
            tconn.execute("BEGIN IMMEDIATE")
            tconn.execute(
                "DELETE FROM plan_schedules WHERE year_month = ? AND plan_code = ?",
                (year_month, plan_code),
            )
            tconn.executemany(
                """
                INSERT INTO plan_schedules (
                    year_month, plan_code, car_id, car_name, stop_no, shift, shift_label,
                    fab_code, station_raw, station_location, mode, od_flow, origin_fab,
                    dest_fab, time_range, arr_time, dep_time, arr_min, dep_min,
                    dwell_mins, transit_mins, cargo_cmd, sop_details, capacity_batches, is_break
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        year_month, plan_code,
                        r['car_id'], r['car_name'], r['stop_no'], r['shift'], r['shift_label'],
                        r['fab_code'], r['station_raw'], r['station_location'], r['mode'],
                        r['od_flow'], r['origin_fab'], r['dest_fab'], r['time_range'],
                        r['arr_time'], r['dep_time'], r['arr_min'], r['dep_min'],
                        r['dwell_mins'], r['transit_mins'], r['cargo_cmd'], r['sop_details'],
                        r['capacity_batches'], r['is_break'],
                    )
                    for r in combined
                ],
            )
            tconn.execute("COMMIT")
        finally:
            tconn.close()

        sv = ScheduleValidator(
            tmp_path,
            table_name=PLAN_TO_TABLE[plan_code],
            year_month=year_month,
            plan_code=plan_code,
            strict_loop=True,
            solver_params=solver_params,
        )
        try:
            audit_rep = sv.audit()
        finally:
            sv.close()

        passed = (audit_rep['summary']['hard_pass_count'] == 6)
        return passed, audit_rep, combined
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def optimize_month(
    db_path: str = DB_PATH,
    year_month: str = '2026-12',
    plan_code: str = 'both',
    solver_params: Optional[Dict[str, Any]] = None,
    sync_exports: bool = True,
) -> Dict[str, Any]:
    """
    針對指定月份執行真實純 Python OR 求解、嚴格 6 大硬性限制式稽核、
    原子寫入 plan_schedules 與 audit_snapshots，並同步多月份前端快照。
    """
    if not YM_RE.match(year_month or ''):
        raise ValueError(f"無效月份格式: {year_month!r}")

    plans = ['plan2', 'plan3'] if plan_code == 'both' else [plan_code]
    for p in plans:
        if p not in ('plan2', 'plan3'):
            raise ValueError(f"不支援求解之方案代碼: {p!r}")

    t0 = time.perf_counter()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        mp = conn.execute("SELECT * FROM monthly_plans WHERE year_month = ?", (year_month,)).fetchone()
        if mp is None:
            raise ValueError(f"查無目標月份 {year_month} 建檔資料")

        eff_params = (
            normalize_solver_params(solver_params)
            if solver_params is not None
            else load_month_solver_params(conn, year_month)
        )
        dem_rows = conn.execute(
            "SELECT from_fab, to_fab, demand_batches FROM demand_matrix WHERE year_month = ? AND demand_batches > 0",
            (year_month,),
        ).fetchall()
        dem24_map = {(r['from_fab'], r['to_fab']): int(r['demand_batches']) for r in dem_rows}
        car_u_by_plan = {
            p: ([] if eff_params['include_car_u'] else _load_car_u_rows(conn, year_month, p))
            for p in plans
        }
    finally:
        conn.close()

    results_by_plan: Dict[str, Any] = {}
    validated_commits: List[Tuple[str, List[Dict[str, Any]], Dict[str, Any]]] = []

    for p in plans:
        sol = solve_month_schedules(dem24_map, plan_code=p, seed=42 if p == 'plan3' else 77, solver_params=eff_params)
        if not sol.get('feasible'):
            return {
                'status': 'infeasible',
                'feasible': False,
                'year_month': year_month,
                'plan_code': p,
                'solver_params': eff_params,
                'error_code': sol.get('error_code', 'INFEASIBLE_NEED_CAR_U'),
                'message': sol.get('message', '常規車隊運能不足'),
                'elapsed_secs': round(time.perf_counter() - t0, 3),
            }

        ok, audit_rep, combined_rows = _persist_solution_to_temp_and_validate(
            db_path, year_month, p, sol['rows'], car_u_by_plan[p], solver_params=eff_params
        )
        if not ok:
            return {
                'status': 'infeasible',
                'feasible': False,
                'year_month': year_month,
                'plan_code': p,
                'error_code': 'INFEASIBLE_NEED_CAR_U',
                'message': f"{p} 未通過 6 項硬性物理約束 ({audit_rep['summary']['hard_pass_count']}/6)",
                'audit_summary': audit_rep['summary'],
                'elapsed_secs': round(time.perf_counter() - t0, 3),
            }

        validated_commits.append((p, combined_rows, audit_rep))
        results_by_plan[p] = {
            'feasible': True,
            'stops_count': len(sol['rows']),
            'total_fleet_cap_24h': sol['total_fleet_cap_24h'],
            'score': audit_rep['summary']['overall_score'],
            'verdict': audit_rep['summary']['verdict'],
            'hard_pass_count': audit_rep['summary']['hard_pass_count'],
            'max_utilization': audit_rep['summary']['max_utilization'],
            'avg_utilization': audit_rep['summary']['avg_utilization'],
            'total_slack_mins': audit_rep['summary']['total_slack_mins'],
            'weighted_avg_wait_mins': audit_rep['summary']['weighted_avg_wait_mins'],
            'audit': audit_rep,
        }

    # 全部通過嚴格稽核後，原子寫入正式庫
    wconn = sqlite3.connect(db_path, isolation_level=None)
    try:
        wconn.execute("BEGIN IMMEDIATE")
        try:
            for p, combined_rows, audit_rep in validated_commits:
                wconn.execute(
                    "DELETE FROM plan_schedules WHERE year_month = ? AND plan_code = ?",
                    (year_month, p),
                )
                wconn.executemany(
                    """
                    INSERT INTO plan_schedules (
                        year_month, plan_code, car_id, car_name, stop_no, shift, shift_label,
                        fab_code, station_raw, station_location, mode, od_flow, origin_fab,
                        dest_fab, time_range, arr_time, dep_time, arr_min, dep_min,
                        dwell_mins, transit_mins, cargo_cmd, sop_details, capacity_batches, is_break
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            year_month, p,
                            r['car_id'], r['car_name'], r['stop_no'], r['shift'], r['shift_label'],
                            r['fab_code'], r['station_raw'], r['station_location'], r['mode'],
                            r['od_flow'], r['origin_fab'], r['dest_fab'], r['time_range'],
                            r['arr_time'], r['dep_time'], r['arr_min'], r['dep_min'],
                            r['dwell_mins'], r['transit_mins'], r['cargo_cmd'], r['sop_details'],
                            r['capacity_batches'], r['is_break'],
                        )
                        for r in combined_rows
                    ],
                )
                summ = audit_rep['summary']
                wconn.execute(
                    "DELETE FROM audit_snapshots WHERE year_month = ? AND plan_code = ? AND audit_type = 'static'",
                    (year_month, p),
                )
                wconn.execute(
                    """
                    INSERT INTO audit_snapshots (
                        year_month, plan_code, audit_type, overall_score, verdict,
                        hard_pass_count, details_json, created_at
                    ) VALUES (?, ?, 'static', ?, ?, ?, ?, datetime('now'))
                    """,
                    (
                        year_month,
                        p,
                        summ['overall_score'],
                        summ['verdict'],
                        summ['hard_pass_count'],
                        json.dumps(audit_rep, ensure_ascii=False),
                    ),
                )

            primary_plan = 'plan3' if 'plan3' in plans else plans[-1]
            wconn.execute(
                """
                UPDATE monthly_plans
                SET status = 'audited', active_plan = ?, updated_at = datetime('now')
                WHERE year_month = ?
                """,
                (primary_plan, year_month),
            )
            wconn.execute("COMMIT")
        except Exception:
            wconn.execute("ROLLBACK")
            raise
    finally:
        wconn.close()

    if sync_exports:
        sync_db_exports(db_path=db_path)

    primary_res = results_by_plan['plan3'] if 'plan3' in results_by_plan else results_by_plan[plans[-1]]
    out = {
        'status': 'success',
        'feasible': True,
        'year_month': year_month,
        'plan_code': plan_code,
        'score': primary_res['score'],
        'hard_pass_count': primary_res['hard_pass_count'],
        'max_utilization': primary_res['max_utilization'],
        'avg_utilization': primary_res['avg_utilization'],
        'total_slack_mins': primary_res['total_slack_mins'],
        'total_fleet_cap_24h': primary_res['total_fleet_cap_24h'],
        'elapsed_secs': round(time.perf_counter() - t0, 3),
    }
    for p, pres in results_by_plan.items():
        out[p] = pres
    return out


def sync_db_exports(db_path: str = DB_PATH, export_dir: Optional[str] = None) -> None:
    """
    將多月份完整資料（months[YYYY-MM]）與向前相容之頂層預設欄位（2026-11）
    匯出至 export_dir（預設為 backend/exports/）的 db_export.json 與 db_data.js。
    """
    target_dir = export_dir or ensure_export_dir()
    os.makedirs(target_dir, exist_ok=True)
    export_json_path = os.path.join(target_dir, 'db_export.json')
    export_js_path = os.path.join(target_dir, 'db_data.js')

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cars = [dict(r) for r in conn.execute("SELECT * FROM cars ORDER BY id").fetchall()]
        fabs = [dict(r) for r in conn.execute("SELECT * FROM fabs").fetchall()]

        # 載入全月份清單
        mp_rows = []
        if conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='monthly_plans'").fetchone()[0]:
            mp_rows = [dict(r) for r in conn.execute("SELECT * FROM monthly_plans ORDER BY year_month").fetchall()]

        months_bundle: Dict[str, Any] = {}
        available_months: List[str] = [m['year_month'] for m in mp_rows]

        for m_row in mp_rows:
            ym = m_row['year_month']
            plate_map = {}
            if m_row.get('plate_map_json'):
                try:
                    plate_map = json.loads(m_row['plate_map_json'])
                except Exception:
                    plate_map = {}

            d_matrix = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM demand_matrix WHERE year_month = ? ORDER BY demand_batches DESC", (ym,)
                ).fetchall()
            ]
            raw_row = conn.execute("SELECT * FROM demand_raw_inputs WHERE year_month = ?", (ym,)).fetchone()
            raw_obj = dict(raw_row) if raw_row else None
            if raw_obj:
                try:
                    raw_obj['raw_matrix'] = json.loads(raw_obj.pop('raw_matrix_json') or '{}')
                except Exception:
                    raw_obj['raw_matrix'] = {}
                try:
                    raw_obj['outer_quotas'] = json.loads(raw_obj.pop('outer_quotas_json') or '{}')
                except Exception:
                    raw_obj['outer_quotas'] = {}

            d_roster = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM driver_roster WHERE year_month = ? ORDER BY date, shift, car_id", (ym,)
                ).fetchall()
            ]
            d_cal = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM daily_ops_calendar WHERE year_month = ? ORDER BY date", (ym,)
                ).fetchall()
            ]
            scheds_by_plan = {}
            for p_code in ('original', 'plan2', 'plan3'):
                scheds_by_plan[p_code] = [
                    dict(r) for r in conn.execute(
                        "SELECT * FROM plan_schedules WHERE year_month = ? AND plan_code = ? ORDER BY car_id, shift, stop_no",
                        (ym, p_code),
                    ).fetchall()
                ]
            # 向下相容 fallback：當最早基準月 plan_schedules 尚未寫入時回退舊表
            earliest_ym = min(available_months) if available_months else None
            p2_compat = scheds_by_plan['plan2'] or (
                [dict(r) for r in conn.execute("SELECT * FROM schedules_plan2 ORDER BY car_id, shift, stop_no").fetchall()]
                if ym == earliest_ym else []
            )
            p3_compat = scheds_by_plan['plan3'] or (
                [dict(r) for r in conn.execute("SELECT * FROM schedules_plan3 ORDER BY car_id, shift, stop_no").fetchall()]
                if ym == earliest_ym else []
            )
            orig_compat = scheds_by_plan['original'] or (
                [dict(r) for r in conn.execute("SELECT * FROM schedules ORDER BY car_id, shift, stop_no").fetchall()]
                if ym == earliest_ym else []
            )
            scheds_by_plan['plan2'] = p2_compat
            scheds_by_plan['plan3'] = p3_compat
            scheds_by_plan['original'] = orig_compat

            month_audits_compat = {}
            for tbl_k, p_k in (('schedules', 'original'), ('schedules_plan2', 'plan2'), ('schedules_plan3', 'plan3')):
                try:
                    sv_m = ScheduleValidator(db_path, tbl_k, year_month=ym, plan_code=p_k, strict_loop=None)
                    try:
                        month_audits_compat[tbl_k] = sv_m.audit()
                    finally:
                        sv_m.close()
                except Exception:
                    pass
            audits_by_key = {}
            for ar in conn.execute(
                "SELECT plan_code, audit_type, overall_score, verdict, hard_pass_count, created_at FROM audit_snapshots WHERE year_month = ? ORDER BY id DESC",
                (ym,),
            ).fetchall():
                k = f"{ar['plan_code']}:{ar['audit_type']}"
                if k not in audits_by_key:
                    audits_by_key[k] = dict(ar)

            tot_24h = sum(r['demand_batches'] for r in d_matrix)
            months_bundle[ym] = {
                'meta': {
                    'year_month': ym,
                    'days_in_month': m_row['days_in_month'],
                    'status': m_row['status'],
                    'active_plan': m_row['active_plan'],
                    'lot_size': m_row.get('lot_size', 22),
                    'plate_map': plate_map,
                    'total_demand_24h': tot_24h,
                },
                'demand_raw': raw_obj,
                'demand_matrix': d_matrix,
                'driver_roster': d_roster,
                'daily_ops_calendar': d_cal,
                'schedules_by_plan': scheds_by_plan,
                'schedules': orig_compat,
                'schedules_plan2': p2_compat,
                'schedules_plan3': p3_compat,
                'audit_reports': month_audits_compat,
                'audit_snapshots': audits_by_key,
            }

        # 優先取系統當月，若無則取最新月份
        cur_ym = dt.date.today().strftime('%Y-%m')
        default_ym = cur_ym if cur_ym in months_bundle else (available_months[-1] if available_months else cur_ym)
        def_bundle = months_bundle.get(default_ym, {})

        schedules = [dict(r) for r in conn.execute("SELECT * FROM schedules ORDER BY car_id, shift, stop_no").fetchall()]
        schedules_p2 = [dict(r) for r in conn.execute("SELECT * FROM schedules_plan2 ORDER BY car_id, shift, stop_no").fetchall()]
        schedules_p3 = [dict(r) for r in conn.execute("SELECT * FROM schedules_plan3 ORDER BY car_id, shift, stop_no").fetchall()]
        top_demand = def_bundle.get('demand_matrix', [])
        top_roster = def_bundle.get('driver_roster', [])

        driver_counts: Dict[Tuple[str, str], int] = {}
        for rr in top_roster:
            if rr.get('status') == '執勤' and rr.get('driver'):
                key = (rr['driver'], rr.get('driver_type', '聯倉'))
                driver_counts[key] = driver_counts.get(key, 0) + 1
        driver_stats = [
            {'driver': drv, 'driver_type': dt_type, 'shifts': cnt}
            for (drv, dt_type), cnt in sorted(driver_counts.items(), key=lambda x: (-x[1], x[0][0]))
        ]
    finally:
        conn.close()

    audit_reports: Dict[str, Any] = {}
    for key, tbl in (('original', 'schedules'), ('plan2', 'schedules_plan2'), ('plan3', 'schedules_plan3')):
        try:
            sv = ScheduleValidator(db_path, tbl, year_month=default_ym, plan_code=key, strict_loop=(default_ym != '2026-11'))
            try:
                audit_reports[key] = sv.audit()
            finally:
                sv.close()
        except Exception as exc:
            audit_reports[key] = {'error': str(exc)}

    data = {
        'cars': cars,
        'fabs': fabs,
        'schedules': schedules,
        'schedules_plan2': schedules_p2,
        'schedules_plan3': schedules_p3,
        'demand_matrix': top_demand,
        'driver_roster': top_roster,
        'driver_stats': driver_stats,
        'audit_reports': audit_reports,
        'available_months': available_months,
        'default_month': default_ym,
        'months': months_bundle,
        'exported_at': dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }

    import threading as _threading
    _suffix = f".tmp.{os.getpid()}.{_threading.get_ident()}"
    tmp_json_path = export_json_path + _suffix
    with open(tmp_json_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_json_path, export_json_path)

    tmp_js_path = export_js_path + _suffix
    with open(tmp_js_path, 'w', encoding='utf-8') as f:
        f.write('const EMBEDDED_LOGISTICS_DATA = ')
        json.dump(data, f, ensure_ascii=False)
        f.write(';\nif (typeof window !== "undefined") window.EMBEDDED_LOGISTICS_DATA = EMBEDDED_LOGISTICS_DATA;\n')
    os.replace(tmp_js_path, export_js_path)


def recompute_and_audit(
    matrix_dict: Optional[Dict[Tuple[str, str], int]] = None,
    table_name: str = 'schedules_plan3',
    db_path: str = DB_PATH,
    year_month: str = '2026-12',
) -> Dict[str, Any]:
    """向下相容包裝器：直接呼叫真實兩階段純 Python OR 求解器與稽核管線。"""
    if matrix_dict is not None:
        from demand_importer import import_demand_to_db
        import_demand_to_db(matrix_dict, db_path=db_path, year_month=year_month)
    p_code = TABLE_TO_PLAN.get(table_name, 'plan3')
    if p_code == 'original':
        p_code = 'plan3'
    return optimize_month(db_path=db_path, year_month=year_month, plan_code=p_code)


if __name__ == '__main__':
    print("執行 2026-12 兩階段純 Python OR 求解器實測...")
    res = optimize_month(DB_PATH, '2026-12', plan_code='both')
    print(json.dumps({k: v for k, v in res.items() if k not in ('plan2', 'plan3')}, ensure_ascii=False, indent=2))
    for p in ('plan2', 'plan3'):
        if p in res:
            pr = res[p]
            print(
                f"  [{p}] feasible={pr['feasible']} score={pr['score']} "
                f"hard={pr['hard_pass_count']}/6 cap={pr['total_fleet_cap_24h']} "
                f"max_util={pr['max_utilization']}% slack={pr['total_slack_mins']}"
            )
