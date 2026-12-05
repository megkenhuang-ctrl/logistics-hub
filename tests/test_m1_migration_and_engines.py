#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Comprehensive M1 Unit & Integration Test Suite (Features F3-F7)
Covers:
  - F3/F4: Multi-month SQLite schema, 2026-11 lossless migration, idempotency, rollback, init_db bootstrap
  - F5: 2026-12 onboarding (Format 2 -> 6,454, 31d/372 roster, rotated plates, 無司機日/夜, planned_suspend)
  - F6: actual_operations_engine.py multi-month, 28/29/30/31d, plate binding, dual-caliber, SQLi ValueError
  - F7: validator.py regression (100.0), strict 2-hop Hard VETO, 60m rest, physics/Euler closure, CHK-R01~R03
"""

import json
import math
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import actual_operations_engine as aoe
import init_db
import migrate_multi_month as mm
from validator import ScheduleValidator

LIVE_DB = os.path.join(BASE_DIR, 'logistics.db')


class TestSchemaAndMigration(unittest.TestCase):
    def test_live_db_schema_indexes_and_2026_11_counts(self):
        conn = sqlite3.connect(f"file:{LIVE_DB}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            for required in (
                'monthly_plans', 'demand_raw_inputs', 'plan_schedules',
                'daily_ops_calendar', 'audit_snapshots',
                'demand_matrix', 'driver_roster', 'cars', 'fabs',
                'schedules', 'schedules_plan2', 'schedules_plan3',
            ):
                self.assertIn(required, tables)

            for dropped in ('schedules_test', 'schedules_test2', 'schedules_test3'):
                self.assertNotIn(dropped, tables)

            dm_cols = [r[1] for r in conn.execute("PRAGMA table_info(demand_matrix)").fetchall()]
            dr_cols = [r[1] for r in conn.execute("PRAGMA table_info(driver_roster)").fetchall()]
            self.assertIn('year_month', dm_cols)
            self.assertIn('year_month', dr_cols)

            dm_idxs = {r[1] for r in conn.execute("PRAGMA index_list(demand_matrix)").fetchall()}
            dr_idxs = {r[1] for r in conn.execute("PRAGMA index_list(driver_roster)").fetchall()}
            ps_idxs = {r[1] for r in conn.execute("PRAGMA index_list(plan_schedules)").fetchall()}
            au_idxs = {r[1] for r in conn.execute("PRAGMA index_list(audit_snapshots)").fetchall()}
            self.assertIn('idx_demand_ym_od', dm_idxs)
            self.assertIn('idx_roster_ym_date', dr_idxs)
            self.assertIn('idx_roster_ym_driver', dr_idxs)
            self.assertIn('idx_plan_sched_ym_plan', ps_idxs)
            self.assertIn('idx_audit_ym_plan', au_idxs)

            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

            # 2026-11 lossless counts
            mp11 = conn.execute("SELECT * FROM monthly_plans WHERE year_month='2026-11'").fetchone()
            self.assertIsNotNone(mp11)
            self.assertEqual(mp11['days_in_month'], 30)
            self.assertEqual(mp11['status'], 'published')

            self.assertEqual(conn.execute("SELECT COUNT(*) FROM driver_roster WHERE year_month='2026-11'").fetchone()[0], 360)
            dm11 = conn.execute("SELECT COUNT(*), SUM(demand_batches) FROM demand_matrix WHERE year_month='2026-11'").fetchone()
            self.assertEqual((dm11[0], dm11[1]), (22, 5742))

            for tbl in ('schedules', 'schedules_plan2', 'schedules_plan3'):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0], 236)

            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM plan_schedules WHERE year_month='2026-11'").fetchone()[0],
                708,
            )
            for pcode in ('original', 'plan2', 'plan3'):
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM plan_schedules WHERE year_month='2026-11' AND plan_code=? AND car_id='Car_U'",
                        (pcode,),
                    ).fetchone()[0],
                    38,
                )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM daily_ops_calendar WHERE year_month='2026-11'").fetchone()[0], 30)
        finally:
            conn.close()

    def test_migration_idempotency_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            copy_db = os.path.join(tmpdir, 'test_copy.db')
            shutil.copy2(LIVE_DB, copy_db)

            res1 = mm.migrate(copy_db)
            res2 = mm.migrate(copy_db)
            self.assertEqual(res1, res2)

            # Verify rollback on mid-migration failure
            bad_db = os.path.join(tmpdir, 'bad.db')
            conn = sqlite3.connect(bad_db)
            conn.execute("CREATE TABLE demand_matrix (id INTEGER PRIMARY KEY, from_fab TEXT, to_fab TEXT, demand_batches INTEGER, demand_shift_batches INTEGER)")
            conn.execute("INSERT INTO demand_matrix VALUES (1, 'FAB8AB', 'FAB8E', 100, 50)")
            # Missing driver_roster schema causes an error unless handled — corrupt demand_matrix_new trigger to force error
            conn.commit()
            conn.close()

            orig_fn = mm._onboard_202612
            try:
                def _boom(c, ts):
                    raise RuntimeError("Simulated mid-transaction failure")
                mm._onboard_202612 = _boom
                with self.assertRaises(RuntimeError):
                    mm.migrate(bad_db)
            finally:
                mm._onboard_202612 = orig_fn

            conn = sqlite3.connect(bad_db)
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertNotIn('monthly_plans', tables)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM demand_matrix").fetchone()[0], 1)
            conn.close()

    def test_init_database_temp_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = os.path.join(tmpdir, 'fresh.db')
            init_db.init_database(tmp_db)
            conn = sqlite3.connect(tmp_db)
            try:
                self.assertEqual(
                    conn.execute("SELECT COUNT(*), SUM(demand_batches) FROM demand_matrix WHERE year_month='2026-11'").fetchone()[:],
                    (22, 5742),
                )
                self.assertEqual(
                    conn.execute("SELECT COUNT(*), SUM(demand_batches) FROM demand_matrix WHERE year_month='2026-12'").fetchone()[:],
                    (22, 6454),
                )
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM driver_roster WHERE year_month='2026-11'").fetchone()[0], 360)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM driver_roster WHERE year_month='2026-12'").fetchone()[0], 372)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM plan_schedules WHERE year_month='2026-11'").fetchone()[0], 236)
                cars_cols = [r[1] for r in conn.execute("PRAGMA table_info(cars)").fetchall()]
                self.assertIn('plate_no', cars_cols)
            finally:
                conn.close()


class TestMonth202612Onboarding(unittest.TestCase):
    def test_2026_12_demand_roster_plates_and_calendar(self):
        conn = sqlite3.connect(f"file:{LIVE_DB}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            mp12 = conn.execute("SELECT * FROM monthly_plans WHERE year_month='2026-12'").fetchone()
            self.assertIsNotNone(mp12)
            self.assertEqual(mp12['days_in_month'], 31)
            self.assertIn(mp12['status'], ('draft', 'audited'))
            self.assertEqual(mp12['lot_size'], 22)
            plates = json.loads(mp12['plate_map_json'])
            self.assertEqual(plates['Car_A'], 'KPC-6586')
            self.assertEqual(plates['Car_B'], 'KPC-6588')
            self.assertEqual(plates['Car_C'], 'KPA-7309')
            self.assertEqual(plates['Car_D'], 'KPC-6593')
            self.assertEqual(plates['Car_E'], 'KPC-6131')
            self.assertEqual(plates['Car_U'], 'RGE-2107')

            raw12 = conn.execute("SELECT * FROM demand_raw_inputs WHERE year_month='2026-12'").fetchone()
            self.assertEqual(raw12['input_format'], 'format2_6x6')
            self.assertEqual(raw12['total_raw_lots'], 3083)
            self.assertEqual(raw12['total_24h_batches'], 6454)
            outer = json.loads(raw12['outer_quotas_json'])
            self.assertEqual(outer['嘉晶篤行'], 96)
            self.assertEqual(outer['嘉晶創新'], 48)

            dm12 = conn.execute("SELECT * FROM demand_matrix WHERE year_month='2026-12'").fetchall()
            self.assertEqual(len(dm12), 22)
            self.assertEqual(sum(r['demand_batches'] for r in dm12), 6454)
            by_od = {(r['from_fab'], r['to_fab']): r for r in dm12}
            self.assertEqual(by_od[('FAB8AB', 'FAB8F')]['demand_batches'], 666)
            self.assertEqual(by_od[('FAB8CD', 'FAB8E')]['demand_batches'], 422)
            self.assertEqual(by_od[('FAB8E', '嘉晶篤行')]['demand_batches'], 96)
            self.assertEqual(by_od[('FAB8E', '嘉晶創新')]['demand_batches'], 48)
            for r in dm12:
                self.assertEqual(r['demand_shift_batches'], math.ceil(r['demand_batches'] / 2.0))

            self.assertEqual(conn.execute("SELECT COUNT(*) FROM driver_roster WHERE year_month='2026-12'").fetchone()[0], 372)
            for dt_s, sh_s, exp_drv in (('2026-12-08', 'Day', '無司機日'), ('2026-12-08', 'Night', '無司機夜'), ('2026-12-09', 'Day', '無司機日')):
                row = conn.execute(
                    "SELECT status, driver, driver_type, plate FROM driver_roster WHERE year_month='2026-12' AND date=? AND shift=? AND car_id='Car_A'",
                    (dt_s, sh_s),
                ).fetchone()
                self.assertEqual(row['status'], '無班次')
                self.assertEqual(row['driver'], exp_drv)
                self.assertEqual(row['driver_type'], '無')
                self.assertEqual(row['plate'], '')

            cal12 = conn.execute("SELECT * FROM daily_ops_calendar WHERE year_month='2026-12' ORDER BY date").fetchall()
            self.assertEqual(len(cal12), 31)
            susp = [r['date'] for r in cal12 if r['ops_mode'] == 'planned_suspend']
            self.assertEqual(susp, ['2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10'])
        finally:
            conn.close()


class TestActualOperationsEngine(unittest.TestCase):
    def test_2026_11_exact_regression(self):
        r11 = aoe.get_monthly_capacity_trend(LIVE_DB, 'schedules', year_month='2026-11')
        self.assertEqual(r11['days_in_month'], 30)
        self.assertEqual(r11['total_demand_24h'], 5742)
        self.assertEqual(r11['baseline_cap_24h'], 5952)
        ms = r11['monthly_stats']
        self.assertEqual(ms['avg_daily_cap'], 5883.2)
        self.assertEqual(ms['days_above_demand'], 25)
        self.assertEqual(ms['days_below_demand'], 5)
        self.assertEqual(ms['planned_suspend_days_count'], 0)

    def test_2026_12_dual_caliber_and_planned_suspend(self):
        r12 = aoe.get_monthly_capacity_trend(LIVE_DB, 'schedules', year_month='2026-12')
        self.assertEqual(r12['days_in_month'], 31)
        self.assertEqual(r12['total_demand_24h'], 6454)
        ms = r12['monthly_stats']
        self.assertEqual(ms['normal_days_count'], 27)
        self.assertEqual(ms['planned_suspend_days_count'], 4)
        self.assertEqual(ms['u_car_support_days_count'], 24)
        self.assertIn('2026-12-12', ms['unplanned_shortage_dates'])
        for sd in ('2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10'):
            self.assertIn(sd, ms['planned_suspend_dates'])
            self.assertNotIn(sd, ms['unplanned_shortage_dates'])

        ev_susp = aoe.evaluate_actual_operations(LIVE_DB, date_str='2026-12-08', shift='all', table_name='schedules')
        self.assertTrue(ev_susp['is_planned_suspend'])
        self.assertEqual(ev_susp['ops_mode'], 'planned_suspend')
        self.assertEqual(ev_susp['total_demand'], 0)
        self.assertEqual(ev_susp['nominal_demand'], 6454)
        self.assertEqual(ev_susp['overloaded_count'], 0)

    def test_dynamic_28_and_29_day_february(self):
        for ym, exp_days in (('2026-02', 28), ('2028-02', 29)):
            res = aoe.get_monthly_capacity_trend(LIVE_DB, 'schedules', year_month=ym)
            self.assertEqual(res['days_in_month'], exp_days)
            self.assertEqual(len(res['dates']), exp_days)

    def test_monthly_plate_binding_and_plate_no_fallback(self):
        cars11 = aoe.get_actual_cars(LIVE_DB, date_str='2026-11-01')
        cars12 = aoe.get_actual_cars(LIVE_DB, date_str='2026-12-01')
        self.assertEqual(cars11[0]['plate'], 'KPC-6593')
        self.assertEqual(cars12[0]['plate'], 'KPC-6586')

        # 2026-12-08 Car_A has empty plate in driver_roster -> must fallback to monthly_plans.plate_map_json ('KPC-6586')
        cars_off = aoe.get_actual_cars(LIVE_DB, date_str='2026-12-08')
        car_a_off = next(c for c in cars_off if c['id'] == 'Car_A')
        self.assertEqual(car_a_off['plate'], 'KPC-6586')
        self.assertEqual(car_a_off['plate_no'], 'KPC-6586')

    def test_sqli_and_invalid_input_rejection(self):
        with self.assertRaises(ValueError):
            aoe.evaluate_actual_operations(LIVE_DB, date_str='2026-11-01', table_name='schedules; DROP TABLE cars')
        with self.assertRaises(ValueError):
            aoe.get_actual_schedules(LIVE_DB, date_str='2026-11-01', base_table='schedules_plan3 UNION SELECT 1')
        with self.assertRaises(ValueError):
            aoe.get_actual_fab_analysis(LIVE_DB, date_str='2026-11-01', base_table='bad_table')
        with self.assertRaises(ValueError):
            aoe.get_monthly_capacity_trend(LIVE_DB, table_name='bad_table')
        with self.assertRaises(ValueError):
            aoe.get_actual_cars(LIVE_DB, year_month='2026-13')

    def test_server_compatibility_calls(self):
        scheds = aoe.get_actual_schedules(LIVE_DB, date_str='2026-11-01', shift='day', base_table='schedules_plan3')
        self.assertGreater(len(scheds), 0)
        fab = aoe.get_actual_fab_analysis(LIVE_DB, date_str='2026-11-08', fab_code='FAB8F', shift='all', base_table='schedules_plan3')
        self.assertEqual(fab['year_month'], '2026-11')
        self.assertGreater(fab['total_visits'], 0)


class TestValidatorMultiMonthAndInvariants(unittest.TestCase):
    def test_2026_11_legacy_regression_and_diagnostics(self):
        v = ScheduleValidator(LIVE_DB, table_name='schedules_plan3')
        try:
            rep = v.audit()
        finally:
            v.close()
        self.assertEqual(rep['summary']['verdict'], 'PASSED')
        self.assertEqual(rep['summary']['overall_score'], 100.0)
        self.assertEqual(rep['summary']['hard_pass_count'], 6)
        self.assertEqual(rep['summary']['total_demand_24h'], 5742)
        diag = rep['historical_diagnostics']['cumulative_loop_anomalies']
        self.assertEqual(diag['cap_over_48_count'], 12)
        self.assertEqual(diag['after_unload_over_24_count'], 6)

    def test_strict_loop_catches_2hop_and_48_overload(self):
        v = ScheduleValidator(LIVE_DB, year_month='2026-11', plan_code='plan3', strict_loop=True)
        try:
            rep = v.audit()
        finally:
            v.close()
        self.assertEqual(rep['summary']['verdict'], 'FAILED')
        self.assertEqual(rep['rules']['cap_48_standard']['status'], 'FAIL')
        self.assertEqual(rep['rules']['loop_loading_protocol']['status'], 'FAIL')
        self.assertEqual(rep['rules']['cap_48_standard']['violations_count'], 12)
        self.assertEqual(rep['rules']['loop_loading_protocol']['violations_count'], 6)

    def test_synthetic_hard_invariant_violations_and_dynamic_html(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = os.path.join(tmpdir, 'synth.db')
            shutil.copy2(LIVE_DB, tmp_db)
            conn = sqlite3.connect(tmp_db)
            try:
                # Inject synthetic violations into 2026-12 plan3 from 2026-11 plan3
                conn.execute("DELETE FROM plan_schedules WHERE year_month='2026-12' AND plan_code='plan3'")
                conn.execute("""
                    INSERT INTO plan_schedules (
                        year_month, plan_code, car_id, car_name, stop_no, shift, shift_label,
                        fab_code, station_raw, station_location, mode, od_flow, origin_fab, dest_fab,
                        time_range, arr_time, dep_time, arr_min, dep_min, dwell_mins, transit_mins,
                        cargo_cmd, sop_details, capacity_batches, is_break
                    )
                    SELECT '2026-12', 'plan3', car_id, car_name, stop_no, shift, shift_label,
                        fab_code, station_raw, station_location, mode, od_flow, origin_fab, dest_fab,
                        time_range, arr_time, dep_time, arr_min, dep_min, dwell_mins, transit_mins,
                        cargo_cmd, sop_details, capacity_batches, is_break
                    FROM plan_schedules WHERE year_month='2026-11' AND plan_code='plan3'
                """)
                # 1) < 60m break + 嘉晶 outer-fab break
                conn.execute("""
                    UPDATE plan_schedules
                    SET dwell_mins = 45, fab_code = '嘉晶篤行', station_raw = '嘉晶篤行', station_location = '嘉晶篤行'
                    WHERE year_month='2026-12' AND plan_code='plan3' AND car_id='Car_A' AND shift='day' AND is_break=1 AND stop_no=10
                """)
                # 2) Negative time jump on same fab (f1 == f2) + dwell < 15 + dep_min < arr_min
                conn.execute("""
                    UPDATE plan_schedules
                    SET dep_min = arr_min - 5, dwell_mins = 10
                    WHERE year_month='2026-12' AND plan_code='plan3' AND car_id='Car_A' AND shift='day' AND stop_no=1
                """)
                conn.execute("""
                    UPDATE plan_schedules
                    SET fab_code = 'FAB8E', arr_min = 400
                    WHERE year_month='2026-12' AND plan_code='plan3' AND car_id='Car_A' AND shift='day' AND stop_no=2
                """)
                # 3) Unclosed home fab on Car_C day (last non-break stop is #18)
                conn.execute("""
                    UPDATE plan_schedules
                    SET fab_code = 'FAB8F'
                    WHERE year_month='2026-12' AND plan_code='plan3' AND car_id='Car_C' AND shift='day' AND stop_no=18
                """)
                # 4) Legacy naming injection in fabs for CHK-R01
                conn.execute("UPDATE fabs SET display_name = '晶圓八廠 AB 區' WHERE code = 'FAB8AB'")
                conn.commit()
            finally:
                conn.close()

            v = ScheduleValidator(tmp_db, year_month='2026-12', plan_code='plan3', strict_loop=True)
            try:
                rep = v.audit()
                self.assertEqual(rep['rules']['hard_5_driver_rest']['status'], 'FAIL')
                rest_msgs = ' '.join(x['msg'] for x in rep['rules']['hard_5_driver_rest']['violations'])
                self.assertIn('45 分鐘', rest_msgs)
                self.assertIn('嘉晶篤行', rest_msgs)

                self.assertEqual(rep['rules']['hard_6_physics_transit']['status'], 'FAIL')
                phys_msgs = ' '.join(x['msg'] for x in rep['rules']['hard_6_physics_transit']['violations'])
                self.assertIn('早於進站時間', phys_msgs)
                self.assertIn('10 分鐘', phys_msgs)
                self.assertIn('負時間斷層', phys_msgs)
                self.assertIn('歐拉迴路未閉合母港', phys_msgs)

                self.assertEqual(rep['engineering_review']['code_review']['status'], 'FAIL')
                self.assertEqual(rep['stats']['calendar_context']['planned_suspend_days'], 4)

                html_out = os.path.join(tmpdir, 'rep12.html')
                v.generate_html_report(rep, html_out)
                with open(html_out, 'r', encoding='utf-8') as f:
                    html_txt = f.read()
                self.assertIn('6,454', html_txt)
                self.assertIn('2026-12', html_txt)
                self.assertNotIn('5,742 批', html_txt)
            finally:
                v.close()

    def test_validator_input_validation_raises_value_error(self):
        with self.assertRaises(ValueError):
            ScheduleValidator(LIVE_DB, table_name='schedules; DROP TABLE cars')
        with self.assertRaises(ValueError):
            ScheduleValidator(LIVE_DB, year_month='2026-99')
        with self.assertRaises(ValueError):
            ScheduleValidator(LIVE_DB, plan_code='invalid_plan')


if __name__ == '__main__':
    unittest.main(verbosity=2)
