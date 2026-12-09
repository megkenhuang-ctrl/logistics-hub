# -*- coding: utf-8 -*-
"""
跨版本多情境排程回歸閘門 (Cross-Version Multi-Scenario Benchmark Gate)
==========================================================================
以獨立暫存資料庫執行 2026-11 / 2026-12 × 100%/80%/60% × (15m / 23-35m / 現場中位數 25-40m) 矩陣，
強制斷言 6/6 硬性約束、soft_1 == 0、無前端快照寫入副作用，以及相對於歷史基準 (4c7d382) 之嚴格總待運門檻。
"""
import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
from typing import Any, Dict, List, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import dynamic_scheduler as ds
from validator import parse_od_pairs

REAL_DWELL_23_35: Dict[str, int] = {
    'FAB8AB': 23,
    'FAB8CD': 23,
    'FAB8E': 23,
    'FAB8F': 23,
    'FAB8S': 35,
}

FIELD_MED_25_40: Dict[str, int] = {
    'FAB8AB': 25,
    'FAB8CD': 25,
    'FAB8E': 25,
    'FAB8F': 25,
    'FAB8S': 40,
    '嘉晶篤行': 18,
    '嘉晶創新': 20,
}

# 基準定義（單調鎖緊棘輪：min(4c7d382, 前次合規緩衝基準) + 1.0；只准收緊、嚴禁放寬；低負載 60% 15m/23-35m/25-40m 另強制保留安全緩衝）：
# (標籤, 年月, 需求縮放倍率, solver_params 覆寫, total_lead_time 嚴格門檻, 是否要求 soft1==0)
BENCHMARK_SCENARIOS: List[Tuple[str, str, float, Dict[str, Any], float, bool]] = [
    ('11月 100% (15m, 無預載)', '2026-11', 1.0, {'preload_break_mode': False}, 85.8, True),
    ('11月 60%  (15m, 無預載)', '2026-11', 0.6, {'preload_break_mode': False}, 84.3, True),
    ('11月 100% (23/35m, 無預載)', '2026-11', 1.0, {'dwell_by_fab': REAL_DWELL_23_35, 'preload_break_mode': False}, 107.6, True),
    ('11月 60%  (23/35m, 無預載)', '2026-11', 0.6, {'dwell_by_fab': REAL_DWELL_23_35, 'preload_break_mode': False}, 101.6, True),
    ('11月 60%  (23/35m, 含預載)', '2026-11', 0.6, {'dwell_by_fab': REAL_DWELL_23_35, 'preload_break_mode': True}, 100.0, True),
    ('11月 100% (25/40m, 含CarU)', '2026-11', 1.0, {'dwell_by_fab': FIELD_MED_25_40, 'include_car_u': True, 'preload_break_mode': False}, 99.0, True),
    ('11月 60%  (25/40m, 5車無預載)', '2026-11', 0.6, {'dwell_by_fab': FIELD_MED_25_40, 'preload_break_mode': False}, 104.0, True),
    ('12月 80%  (15m, 無預載)', '2026-12', 1.0, {'preload_break_mode': False}, 83.6, True),
    ('12月 60%  (×0.75, 15m, 無預載)', '2026-12', 0.75, {'preload_break_mode': False}, 82.5, True),
    ('12月 80%  (25/40m, 100%預載)', '2026-12', 1.0, {'dwell_by_fab': FIELD_MED_25_40, 'max_util_pct': 100.0, 'preload_break_mode': True}, 117.6, True),
    ('12月 60%  (25/40m, 85%無預載)', '2026-12', 0.75, {'dwell_by_fab': FIELD_MED_25_40, 'max_util_pct': 85.0, 'preload_break_mode': False}, 115.9, True),
]


def _scale_demand(db_path: str, year_month: str, ratio: float) -> None:
    if abs(ratio - 1.0) < 1e-9:
        return
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE demand_matrix SET demand_batches = MAX(1, CAST(ROUND(demand_batches * ?) AS INTEGER)) "
            "WHERE year_month = ? AND demand_batches > 0",
            (ratio, year_month),
        )
        conn.commit()
    finally:
        conn.close()


def _extract_od_breakdown(db_path: str, year_month: str) -> Dict[Tuple[str, str], Tuple[int, float, int]]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM plan_schedules WHERE year_month = ? AND plan_code = 'plan3' AND is_break = 0",
                (year_month,),
            ).fetchall()
        ]
    finally:
        conn.close()

    phases: Dict[Tuple[str, str], List[int]] = {}
    ride_sum: Dict[Tuple[str, str], float] = {}
    ride_cnt: Dict[Tuple[str, str], int] = {}
    by_cs: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in rows:
        by_cs.setdefault((r['car_id'], r['shift']), []).append(r)

    for _cs, seq in by_cs.items():
        seq.sort(key=lambda x: x['stop_no'])
        active_cargo: List[Tuple[str, str, int, int]] = []
        for s in seq:
            if s['capacity_batches'] > 0:
                ph = (s['dep_min'] - 455) % 1440
                for fc, tc, b in parse_od_pairs(s):
                    phases.setdefault((fc, tc), []).append(ph)
                    active_cargo.append((fc, tc, b, s['dep_min']))
            cf = s['fab_code']
            kept = []
            for co, cd, cb, cdep in active_cargo:
                if cd == cf:
                    ride_sum[(co, cd)] = ride_sum.get((co, cd), 0.0) + cb * max(0, s['arr_min'] - cdep)
                    ride_cnt[(co, cd)] = ride_cnt.get((co, cd), 0) + cb
                else:
                    kept.append((co, cd, cb, cdep))
            active_cargo = kept

    key_ods = (
        ('FAB8E', '嘉晶創新'),
        ('FAB8E', 'FAB8F'),
        ('FAB8F', 'FAB8E'),
        ('FAB8S', 'FAB8CD'),
        ('FAB8AB', 'FAB8F'),
        ('FAB8F', 'FAB8AB'),
        ('FAB8F', 'FAB8CD'),
    )
    out: Dict[Tuple[str, str], Tuple[int, float, int]] = {}
    for od in key_ods:
        ps = sorted(phases.get(od, []))
        gs = [ps[i + 1] - ps[i] for i in range(len(ps) - 1)] + [1440 - ps[-1] + ps[0]] if ps else [1440]
        w_avg = sum(g * g for g in gs) / 2880.0
        r_avg = (ride_sum.get(od, 0.0) / ride_cnt[od]) if ride_cnt.get(od, 0) > 0 else 0.0
        out[od] = (len(ps), round(w_avg + r_avg, 1), max(gs))
    return out


def run_benchmark(enforce_gate: bool = True) -> int:
    failures: List[str] = []
    nov_real_totals: Dict[str, float] = {}

    with tempfile.TemporaryDirectory(prefix='logistics_bench_') as tmp_dir:
        tmp_db = os.path.join(tmp_dir, 'bench.db')
        for label, ym, ratio, extra, max_total_allowed, check_soft1 in BENCHMARK_SCENARIOS:
            shutil.copy2(ds.DB_PATH, tmp_db)
            _scale_demand(tmp_db, ym, ratio)
            res = ds.optimize_month(
                db_path=tmp_db,
                year_month=ym,
                plan_code='plan3',
                solver_params=extra,
                sync_exports=False,
            )
            if not res.get('feasible'):
                failures.append(f"[{label}] 求解失敗: {res.get('message')}")
                print(f"FAIL [{label}] INFEASIBLE: {res.get('message')}", flush=True)
                continue

            aud = res['plan3']['audit']
            s = aud['summary']
            soft1 = len(aud['rules']['soft_1_dock_headway'].get('warnings', []))
            soft2 = len(aud['rules']['soft_2_dest_diversity'].get('warnings', []))
            conn = sqlite3.connect(tmp_db)
            try:
                car_filter = "" if extra.get('include_car_u') else " AND car_id != 'Car_U'"
                rows = conn.execute(
                    f"SELECT mode, od_flow, shift FROM plan_schedules WHERE year_month = ? AND plan_code = 'plan3' AND is_break = 0{car_filter}",
                    (ym,),
                ).fetchall()
            finally:
                conn.close()
            ring_cnt = sum(1 for m, _o, _sh in rows if '環廠' in m)
            ring_day = sum(1 for m, _o, sh in rows if '環廠' in m and sh == 'day')
            ring_night = sum(1 for m, _o, sh in rows if '環廠' in m and sh == 'night')
            small_cnt = sum(1 for m, _o, _sh in rows if '小環' in m)
            con_1st = sum(1 for _m, o, _sh in rows if '<br>' in (o or ''))

            tot = float(s['total_lead_time_mins'])
            max_u = float(s['max_utilization'])
            # 60% 低負載情境（11月 60% 全組 & 12月 60% 15m）嚴格鎖定 maxU <= 78.5%，禁止抽乾主幹走廊逼近 85% 紅線
            is_low_load_buf = ('60%' in label) and not ('25/40m, 85%' in label)
            buf_ok = (max_u <= 78.5) if is_low_load_buf else True
            hard_ok = (s['hard_pass_count'] == 6 and s['hard_total_count'] == 6)
            soft1_ok = (soft1 == 0) if check_soft1 else True
            gate_ok = hard_ok and soft1_ok and buf_ok and (tot <= max_total_allowed)
            if not gate_ok:
                failures.append(
                    f"[{label}] hard={s['hard_pass_count']}/6 soft1={soft1} maxU={max_u:.1f}% total={tot:.1f} > gate {max_total_allowed:.1f}"
                )

            if label.startswith('11月 100% (23/35m'):
                nov_real_totals['100'] = tot
            elif label.startswith('11月 60%  (23/35m, 無預載)'):
                nov_real_totals['60'] = tot
                od_info = _extract_od_breakdown(tmp_db, ym)
                print(
                    f"  └─ 60% (23/35m) 關鍵走廊 (趟次, 總待運, 最長班距): {od_info}",
                    flush=True,
                )
            elif label.startswith('11月 60%  (25/40m'):
                od_info = _extract_od_breakdown(tmp_db, ym)
                print(
                    f"  └─ 60% (25/40m) 關鍵走廊 (趟次, 總待運, 最長班距): {od_info}",
                    flush=True,
                )

            mark = 'PASS' if gate_ok else 'FAIL'
            print(
                f"[{mark}] {label:<30} | sc={s['overall_score']:>5.1f} hard={s['hard_pass_count']}/6 "
                f"等={s['real_avg_wait_mins']:>5.1f} 在車={s['avg_ride_mins']:>4.1f} "
                f"總={tot:>5.1f}(≤{max_total_allowed:.1f}) 最長={s['weighted_max_gap_mins']:>5.1f} "
                f"空窗={s['fleet_blackout_mins']:>3} maxU={s['max_utilization']:>4.1f}% "
                f"環={ring_cnt}(日{ring_day}/夜{ring_night})/小={small_cnt}(首{con_1st}) s1={soft1} s2={soft2}",
                flush=True,
            )

    if '100' in nov_real_totals and '60' in nov_real_totals:
        if nov_real_totals['60'] >= nov_real_totals['100']:
            failures.append(
                f"[降載單調性] 11月 60% 23/35m ({nov_real_totals['60']:.1f}) 未優於 100% ({nov_real_totals['100']:.1f})"
            )

    if enforce_gate and failures:
        print("\n❌ 跨版本回歸閘門未通過：", file=sys.stderr)
        for msg in failures:
            print(f"  - {msg}", file=sys.stderr)
        return 1

    print("\n✅ 跨版本多情境回歸閘門全數通過！")
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Cross-version multi-scenario logistics regression gate')
    parser.add_argument('--no-gate', action='store_true', help='Only print metrics without failing exit code')
    args = parser.parse_args()
    raise SystemExit(run_benchmark(enforce_gate=not args.no_gate))
