# -*- coding: utf-8 -*-
"""
Tier 1 Opaque-Box Feature & Domain Invariant Tests (36 tests).

Covers:
- T1-SCH-01..05: Multi-month SQLite Hive Schema, constraints, indexes, idempotent migration
- T1-MIG-01..05: 2026-11 lossless regression & 2026-12 onboarding oracles
- T1-DEM-01..05: Format 1 (7x7) & Format 2 (6x6 + outer quotas) demand importer invariants
- T1-ROS-01..05: Horizontal & vertical roster importer, 7d streak, collisions, day-count checks
- T1-VAL-01..06: ScheduleValidator 2-hop reserve, dynamic demand, rest/outer ban, physics, Car_U, CHK-R01..R03
- T1-OPS-01..05: actual_operations_engine dual-caliber trends, shortages, dynamic plates, leap year
- T1-SOL-01..05: Real demand-driven dynamic optimizer, sensitivity, infeasibility guard, Car_U, Plan2/3
"""

from __future__ import annotations

import copy
import inspect
import os
import time
import unittest

from tests.e2e.harness import (
    BASELINE_2026_11_22_CORRIDORS,
    EXPECTED_24_SCHEDULE_COLS,
    PLATES_2026_11,
    PLATES_2026_12,
    R5_2026_12_6X6,
    R5_2026_12_22_CORRIDORS,
    R5_2026_12_OUTER_QUOTAS,
    R5_2026_12_ROSTER,
    R5_2026_12_SUSPEND_DATES,
    REPO_ROOT,
    IsolatedLogisticsWorkspace,
    build_format1_demand_xlsx,
    build_format2_demand_xlsx,
    build_horizontal_roster_xlsx,
    build_synthetic_roster,
    build_vertical_roster_csv,
    build_vertical_roster_xlsx,
)


class TestTier1Schema(unittest.TestCase):
    """T1-SCH-01..05: Multi-month Hive Schema & Migration Idempotency."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=False).stage()

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t1_sch_01_schema_tables_and_cleanup(self) -> None:
        """T1-SCH-01: Required 5 new tables exist; obsolete schedules_test* tables are dropped."""
        rows = self.ws.query_db("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r["name"] for r in rows}

        required = {
            "monthly_plans",
            "demand_raw_inputs",
            "plan_schedules",
            "daily_ops_calendar",
            "audit_snapshots",
            "demand_matrix",
            "driver_roster",
            "cars",
            "fabs",
        }
        missing = required - tables
        self.assertEqual(missing, set(), f"Missing Hive schema tables: {missing}")

        obsolete = {"schedules_test", "schedules_test2", "schedules_test3"} & tables
        self.assertEqual(obsolete, set(), f"Obsolete test tables must be dropped: {obsolete}")

    def test_t1_sch_02_plan_schedules_24_plus_2_cols_and_car_u(self) -> None:
        """T1-SCH-02: plan_schedules has 24 schedules cols + year_month + plan_code, UNIQUE constraint, and Car_U rows."""
        cols_info = self.ws.query_db("PRAGMA table_info(plan_schedules)")
        col_names = [c["name"] for c in cols_info]
        self.assertTrue(col_names, "plan_schedules table does not exist")

        for expected_col in EXPECTED_24_SCHEDULE_COLS + ["year_month", "plan_code"]:
            self.assertIn(expected_col, col_names, f"Missing column {expected_col} in plan_schedules")

        car_u_rows = self.ws.query_db(
            "SELECT count(*) AS cnt FROM plan_schedules WHERE year_month='2026-11' AND plan_code='plan3' AND car_id='Car_U'"
        )
        self.assertGreater(car_u_rows[0]["cnt"], 0, "Car_U rows must be preserved in plan_schedules")

        # Duplicate (year_month, plan_code, car_id, shift, stop_no) must raise IntegrityError
        sample = self.ws.query_db(
            "SELECT * FROM plan_schedules WHERE year_month='2026-11' AND plan_code='plan3' LIMIT 1"
        )
        self.assertTrue(sample, "Expected seeded 2026-11 plan3 rows in plan_schedules")
        row = sample[0]
        import sqlite3

        with self.ws.connect_db() as conn:
            insert_cols = [c for c in col_names if c != "id"]
            placeholders = ", ".join(["?"] * len(insert_cols))
            vals = [row[c] for c in insert_cols]
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    f"INSERT INTO plan_schedules ({', '.join(insert_cols)}) VALUES ({placeholders})",
                    vals,
                )

    def test_t1_sch_03_demand_matrix_month_isolation_and_unique(self) -> None:
        """T1-SCH-03: demand_matrix isolates rows by year_month and enforces UNIQUE(year_month, from_fab, to_fab)."""
        cols = [c["name"] for c in self.ws.query_db("PRAGMA table_info(demand_matrix)")]
        self.assertIn("year_month", cols, "demand_matrix missing year_month column")

        import sqlite3

        with self.ws.connect_db() as conn:
            # Verify 2026-11 sum stays 5,742 even after mutating a 2098-01 row
            conn.execute(
                "INSERT INTO demand_matrix (year_month, from_fab, to_fab, demand_batches, demand_shift_batches) "
                "VALUES ('2098-01', 'FAB8AB', 'FAB8E', 702, 351)"
            )
            conn.commit()

            sum_11 = conn.execute(
                "SELECT sum(demand_batches) FROM demand_matrix WHERE year_month='2026-11'"
            ).fetchone()[0]
            self.assertEqual(sum_11, 5742)

            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO demand_matrix (year_month, from_fab, to_fab, demand_batches, demand_shift_batches) "
                    "VALUES ('2098-01', 'FAB8AB', 'FAB8E', 100, 50)"
                )

    def test_t1_sch_04_driver_roster_isolation_and_indexes(self) -> None:
        """T1-SCH-04: driver_roster has year_month isolation (2026-11=360, 2026-12=372) and required indexes."""
        cols = [c["name"] for c in self.ws.query_db("PRAGMA table_info(driver_roster)")]
        self.assertIn("year_month", cols, "driver_roster missing year_month column")

        idx_rows = self.ws.query_db("PRAGMA index_list(driver_roster)")
        idx_names = {r["name"] for r in idx_rows}
        self.assertIn("idx_roster_ym_date", idx_names)
        self.assertIn("idx_roster_ym_driver", idx_names)

        c11 = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-11'")[0]["cnt"]
        c12 = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-12'")[0]["cnt"]
        self.assertEqual(c11, 360)
        self.assertEqual(c12, 372)

    def test_t1_sch_05_idempotent_migration(self) -> None:
        """T1-SCH-05: Running migrate_multi_month.py twice produces identical row counts with no duplicates."""
        script_path = os.path.join(self.ws.staging_dir, "migrate_multi_month.py")
        self.assertTrue(os.path.isfile(script_path), "migrate_multi_month.py not implemented yet")

        for run_idx in range(2):
            proc = self.ws.run_staged_script("migrate_multi_month.py", [self.ws.db_path])
            self.assertEqual(
                proc.returncode,
                0,
                f"migrate_multi_month.py failed on run {run_idx + 1}:\n{proc.stdout}\n{proc.stderr}",
            )

        mp_cnt = self.ws.query_db("SELECT count(*) AS cnt FROM monthly_plans WHERE year_month IN ('2026-11','2026-12')")[0]["cnt"]
        r11 = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-11'")[0]["cnt"]
        r12 = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-12'")[0]["cnt"]
        d11 = self.ws.query_db("SELECT sum(demand_batches) AS tot FROM demand_matrix WHERE year_month='2026-11'")[0]["tot"]
        d12 = self.ws.query_db("SELECT sum(demand_batches) AS tot FROM demand_matrix WHERE year_month='2026-12'")[0]["tot"]

        self.assertEqual(mp_cnt, 2)
        self.assertEqual(r11, 360)
        self.assertEqual(r12, 372)
        self.assertEqual(d11, 5742)
        self.assertEqual(d12, 6454)


class TestTier1Migration(unittest.TestCase):
    """T1-MIG-01..05: 2026-11 Lossless Migration & 2026-12 Onboarding Oracles."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=False).stage()

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t1_mig_01_2026_11_lossless_regression(self) -> None:
        """T1-MIG-01: 2026-11 retains 30d, 360 roster, 22 corridors=5,742, original=5,952 (avg 5,883.2), plan3=7,776 (score 100.0)."""
        mp = self.ws.query_db("SELECT * FROM monthly_plans WHERE year_month='2026-11'")
        self.assertEqual(len(mp), 1, "monthly_plans missing 2026-11")
        self.assertEqual(mp[0]["days_in_month"], 30)

        r_cnt = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-11'")[0]["cnt"]
        self.assertEqual(r_cnt, 360)

        d_rows = self.ws.query_db("SELECT from_fab, to_fab, demand_batches FROM demand_matrix WHERE year_month='2026-11' AND demand_batches > 0")
        self.assertEqual(len(d_rows), 22)
        self.assertEqual(sum(r["demand_batches"] for r in d_rows), 5742)

        rc1, _, _, rep_orig = self.ws.run_validator_cli(table="schedules")
        self.assertEqual(rc1, 0)
        self.assertEqual(rep_orig["summary"]["verdict"], "FAILED")
        self.assertEqual(rep_orig["stats"]["total_fleet_cap_24h"], 5952)

        rc3, _, _, rep_p3 = self.ws.run_validator_cli(table="schedules_plan3")
        self.assertEqual(rc3, 0)
        self.assertEqual(rep_p3["summary"]["verdict"], "PASSED")
        self.assertEqual(rep_p3["summary"]["overall_score"], 100.0)
        self.assertEqual(rep_p3["stats"]["total_fleet_cap_24h"], 7776)

        ops_mod = self.ws.import_staged_module("actual_operations_engine")
        sig = inspect.signature(ops_mod.get_monthly_capacity_trend)
        kwargs = {"year_month": "2026-11"} if "year_month" in sig.parameters else {}
        trend = ops_mod.get_monthly_capacity_trend(self.ws.db_path, "schedules", **kwargs)
        self.assertEqual(len(trend["dates"]), 30)
        self.assertEqual(trend["monthly_stats"]["avg_daily_cap"], 5883.2)

    def test_t1_mig_02_2026_12_demand_seed_oracles(self) -> None:
        """T1-MIG-02: 2026-12 demand_raw_inputs=format2_6x6 (3,083 lots -> 6,454 batches) and 22 corridors match R5."""
        raw = self.ws.query_db("SELECT * FROM demand_raw_inputs WHERE year_month='2026-12'")
        self.assertEqual(len(raw), 1, "demand_raw_inputs missing 2026-12")
        self.assertEqual(raw[0]["input_format"], "format2_6x6")
        self.assertEqual(raw[0]["lot_size"], 22)
        self.assertEqual(raw[0]["total_raw_lots"], 3083)
        self.assertEqual(raw[0]["total_24h_batches"], 6454)

        rows = self.ws.query_db(
            "SELECT from_fab, to_fab, demand_batches FROM demand_matrix WHERE year_month='2026-12' AND demand_batches > 0"
        )
        self.assertEqual(len(rows), 22)
        actual_map = {(r["from_fab"], r["to_fab"]): r["demand_batches"] for r in rows}
        self.assertEqual(actual_map, R5_2026_12_22_CORRIDORS)
        self.assertEqual(sum(actual_map.values()), 6454)

    def test_t1_mig_03_2026_12_roster_seed_and_plates(self) -> None:
        """T1-MIG-03: 2026-12 roster has 372 rows, rotated plates, and 3 無司機 cells marked 無班次."""
        rows = self.ws.query_db("SELECT * FROM driver_roster WHERE year_month='2026-12'")
        self.assertEqual(len(rows), 372)

        for cid, expected_plate in PLATES_2026_12.items():
            active_plates = {r["plate"] for r in rows if r["car_id"] == cid and r["status"] == "執勤"}
            self.assertEqual(active_plates, {expected_plate}, f"Plate mismatch for {cid} in 2026-12")

        no_drv = [r for r in rows if "無司機" in (r["driver"] or "")]
        self.assertEqual(len(no_drv), 3)
        for r in no_drv:
            self.assertEqual(r["status"], "無班次", f"無司機 cell must have status='無班次': {r}")

    def test_t1_mig_04_2026_12_calendar_seed(self) -> None:
        """T1-MIG-04: daily_ops_calendar for 2026-12 has 31 rows with 12/07..12/10 planned_suspend and 27 normal."""
        cal = self.ws.query_db("SELECT * FROM daily_ops_calendar WHERE year_month='2026-12' ORDER BY date")
        self.assertEqual(len(cal), 31)
        suspended = [r["date"] for r in cal if r["ops_mode"] == "planned_suspend"]
        normal = [r["date"] for r in cal if r["ops_mode"] == "normal"]
        self.assertEqual(suspended, R5_2026_12_SUSPEND_DATES)
        self.assertEqual(len(normal), 27)

    def test_t1_mig_05_static_fabs_purity(self) -> None:
        """T1-MIG-05: Static fabs metadata is NOT overwritten by 2026-12 demand import."""
        before = self.ws.query_db("SELECT code, demand_out_24h, demand_in_24h, demand_excel_sum FROM fabs ORDER BY code")
        self.assertEqual(len(before), 7)
        tot_out = sum(r["demand_out_24h"] for r in before)
        self.assertNotEqual(tot_out, 6454, "Static fabs table must NOT be mutated to 2026-12 totals")


class TestTier1DemandImporter(unittest.TestCase):
    """T1-DEM-01..05: Format 1 & Format 2 Demand Importer Contract."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=False).stage()
        self.dem_mod = self.ws.import_staged_module("demand_importer")

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t1_dem_01_format2_parsing(self) -> None:
        """T1-DEM-01: Format 2 6x6 (3,083 lots) + outer (96, 48) -> 6,454 batches and exact 22 corridors."""
        xlsx_bytes = build_format2_demand_xlsx(R5_2026_12_6X6, R5_2026_12_OUTER_QUOTAS, lot_size=22)
        res = self.dem_mod.parse_demand_excel(xlsx_bytes)
        self.assertEqual(res.get("input_format"), "format2_6x6")
        self.assertEqual(res.get("lot_size", 22), 22)
        self.assertEqual(res["total_demand_24h"], 6454)
        self.assertEqual(res["active_corridors_count"], 22)
        self.assertEqual(res["matrix"], R5_2026_12_22_CORRIDORS)

    def test_t1_dem_02_format1_parsing(self) -> None:
        """T1-DEM-02: Format 1 7x7 symmetric Excel (5,742) parses cell-for-cell."""
        xlsx_bytes = build_format1_demand_xlsx(BASELINE_2026_11_22_CORRIDORS)
        res = self.dem_mod.parse_demand_excel(xlsx_bytes)
        self.assertEqual(res.get("input_format"), "format1_7x7")
        self.assertEqual(res["total_demand_24h"], 5742)
        self.assertEqual(res["active_corridors_count"], 22)
        self.assertEqual(res["matrix"], BASELINE_2026_11_22_CORRIDORS)

    def test_t1_dem_03_outer_quota_independence(self) -> None:
        """T1-DEM-03: Modifying outer quotas to (120, 60) yields inner 6,166 + outer 360 = 6,526."""
        xlsx_bytes = build_format2_demand_xlsx(
            R5_2026_12_6X6,
            outer_quotas={"嘉晶篤行": 120, "嘉晶創新": 60},
            lot_size=22,
        )
        res = self.dem_mod.parse_demand_excel(xlsx_bytes)
        self.assertEqual(res.get("input_format"), "format2_6x6")
        self.assertEqual(res["total_demand_24h"], 6526)
        self.assertEqual(res["matrix"][("FAB8E", "嘉晶篤行")], 120)
        self.assertEqual(res["matrix"][("嘉晶篤行", "FAB8E")], 120)
        self.assertEqual(res["matrix"][("FAB8E", "嘉晶創新")], 60)
        self.assertEqual(res["matrix"][("嘉晶創新", "FAB8E")], 60)

    def test_t1_dem_04_negative_zero_and_diagonal_rejection(self) -> None:
        """T1-DEM-04: Negative values, all-zero matrix, and non-zero diagonal are all rejected with ValueError."""
        bad_neg = copy.deepcopy(BASELINE_2026_11_22_CORRIDORS)
        bad_neg[("FAB8AB", "FAB8E")] = -10
        with self.assertRaises(ValueError):
            self.dem_mod.parse_demand_excel(build_format1_demand_xlsx(bad_neg))

        with self.assertRaises(ValueError):
            self.dem_mod.parse_demand_excel(build_format1_demand_xlsx({}))

        diag_xlsx = build_format1_demand_xlsx(BASELINE_2026_11_22_CORRIDORS, include_diagonal_val=15)
        with self.assertRaises(ValueError):
            self.dem_mod.parse_demand_excel(diag_xlsx)

    def test_t1_dem_05_alias_and_whitespace_normalization(self) -> None:
        """T1-DEM-05: Header aliases with spaces/newlines normalize cleanly with sum preserved."""
        headers = [
            "8AB 廠大廳",
            "8CD 廠碼頭\n",
            " 8E 廠 ",
            "8F 廠代工碼頭",
            "8S 廠大廳",
            "嘉晶 (篤行)",
            "創新\n",
        ]
        xlsx_bytes = build_format1_demand_xlsx(BASELINE_2026_11_22_CORRIDORS, fab_headers=headers)
        res = self.dem_mod.parse_demand_excel(xlsx_bytes)
        self.assertEqual(res["total_demand_24h"], 5742)
        self.assertEqual(res["matrix"], BASELINE_2026_11_22_CORRIDORS)


class TestTier1RosterImporter(unittest.TestCase):
    """T1-ROS-01..05: Horizontal/Vertical Roster Importer & Audits."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        cls.ws.start_server()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.ws.cleanup()

    def _assert_roster_module_exists(self) -> None:
        mod_path = os.path.join(self.ws.staging_dir, "roster_importer.py")
        self.assertTrue(os.path.isfile(mod_path), "roster_importer.py not implemented yet (M2)")

    def test_t1_ros_01_horizontal_matrix_import(self) -> None:
        """T1-ROS-01: Import 2026-12 horizontal 31-day roster -> 372 slots, 18 drivers, Tuesday 12/01, rotated plates."""
        self._assert_roster_module_exists()
        xlsx_bytes = build_horizontal_roster_xlsx("2026-12", R5_2026_12_ROSTER, PLATES_2026_12)
        status, _, body = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "roster_202612_horiz.xlsx",
            xlsx_bytes,
            extra_fields={"dry_run": "true"},
        )
        self.assertEqual(status, 200, f"Horizontal roster import failed: {body}")
        self.assertEqual(body.get("total_rows", body.get("count")), 372)
        self.assertEqual(body.get("collisions", -1), 0)
        self.assertEqual(body.get("double_shifts", -1), 0)
        self.assertEqual(body.get("unique_drivers_count"), 18)

    def test_t1_ros_02_vertical_detail_import_parity(self) -> None:
        """T1-ROS-02: Vertical CSV/XLSX roster produces exact parity with horizontal parser."""
        self._assert_roster_module_exists()
        csv_bytes = build_vertical_roster_csv("2026-12", R5_2026_12_ROSTER, PLATES_2026_12)
        st_csv, _, body_csv = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "roster_202612_vert.csv",
            csv_bytes,
            extra_fields={"dry_run": "true"},
        )
        self.assertEqual(st_csv, 200, f"Vertical CSV roster failed: {body_csv}")
        self.assertEqual(body_csv.get("total_rows", body_csv.get("count")), 372)
        self.assertEqual(body_csv.get("car_u_shifts"), 29)

        xlsx_bytes = build_vertical_roster_xlsx("2026-12", R5_2026_12_ROSTER, PLATES_2026_12)
        st_xl, _, body_xl = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "roster_202612_vert.xlsx",
            xlsx_bytes,
            extra_fields={"dry_run": "true"},
        )
        self.assertEqual(st_xl, 200, f"Vertical XLSX roster failed: {body_xl}")
        self.assertEqual(body_xl.get("total_rows", body_xl.get("count")), 372)

    def test_t1_ros_03_streak_and_no_driver_detection(self) -> None:
        """T1-ROS-03: Detects 0 collisions, 0 double-shifts, 3 無司機 cells, and 黃朝裕 12/11-12/17 7-day warning."""
        self._assert_roster_module_exists()
        xlsx_bytes = build_horizontal_roster_xlsx("2026-12", R5_2026_12_ROSTER, PLATES_2026_12)
        status, _, body = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "roster_202612.xlsx",
            xlsx_bytes,
            extra_fields={"dry_run": "true"},
        )
        self.assertEqual(status, 200, f"Roster audit failed: {body}")
        self.assertEqual(body.get("no_driver_count"), 3)
        warnings = body.get("streak_warnings", [])
        self.assertEqual(len(warnings), 1, f"Expected exactly 1 >=7d streak warning, got {warnings}")
        w = warnings[0]
        self.assertEqual(w.get("driver"), "黃朝裕")
        self.assertEqual(w.get("days"), 7)
        self.assertEqual(w.get("start_date"), "2026-12-11")
        self.assertEqual(w.get("end_date"), "2026-12-17")

    def test_t1_ros_04_collision_and_24h_double_shift_rejection(self) -> None:
        """T1-ROS-04: Same-shift collision and same-day 24H double-shift raise Hard VETO with 0 DB changes."""
        self._assert_roster_module_exists()
        before_cnt = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-12'")[0]["cnt"]

        coll_roster = build_synthetic_roster("2026-12", inject_collision=True)
        st1, _, b1 = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "collision.xlsx",
            build_horizontal_roster_xlsx("2026-12", coll_roster, PLATES_2026_12),
        )
        self.assertIn(st1, (400, 422), f"Collision must be rejected, got {st1}: {b1}")

        dbl_roster = build_synthetic_roster("2026-12", inject_double_shift=True)
        st2, _, b2 = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "double24h.xlsx",
            build_horizontal_roster_xlsx("2026-12", dbl_roster, PLATES_2026_12),
        )
        self.assertIn(st2, (400, 422), f"24H double-shift must be rejected, got {st2}: {b2}")

        after_cnt = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-12'")[0]["cnt"]
        self.assertEqual(after_cnt, before_cnt)

    def test_t1_ros_05_calendar_day_count_mismatch_rejection(self) -> None:
        """T1-ROS-05: 30-day roster into 2026-12 (31d) and 29-day roster into 2026-02 (28d) rejected with 0 DB write."""
        self._assert_roster_module_exists()
        wrong_30d = build_synthetic_roster("2026-12", num_days=30)
        st1, _, b1 = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "wrong30.xlsx",
            build_horizontal_roster_xlsx("2026-12", wrong_30d, PLATES_2026_12),
        )
        self.assertIn(st1, (400, 422), f"30-day roster for 31-day month must fail, got {st1}: {b1}")

        self.ws.request_json("POST", "/api/months", {"year_month": "2026-02"})
        wrong_29d = build_synthetic_roster("2026-02", num_days=29)
        st2, _, b2 = self.ws.multipart_upload(
            "/api/months/2026-02/roster",
            "file",
            "wrong29.xlsx",
            build_horizontal_roster_xlsx("2026-02", wrong_29d, PLATES_2026_11),
        )
        self.assertIn(st2, (400, 422), f"29-day roster for 28-day Feb must fail, got {st2}: {b2}")


class TestTier1Validator(unittest.TestCase):
    """T1-VAL-01..06: ScheduleValidator Physical Invariants, Multi-Month & Real CHK-R01..R03."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=False).stage()
        self.val_mod = self.ws.import_staged_module("validator")

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t1_val_01_cumulative_2hop_and_48_load_check(self) -> None:
        """T1-VAL-01: Cumulative onboard > 48 or after_unload > 24 at loop stop fails RULE-LOOP-RESERVE / RULE-CAP-48."""
        db_copy = self.ws.clone_db_copy("val01.db")
        import sqlite3

        conn = sqlite3.connect(db_copy)
        # Pick a loop stop in schedules_plan3 where capacity_batches <= 48 per stop,
        # and inject cumulative 2-hop overload: stop 1 loads 36 (12 to F + 24 to S) -> ok,
        # OR stop 1 loads 30 to S + 12 to F = 42, stop 2 at F unloads 12 (leaving 30 > 24) and loads 24 to E -> onboard 54!
        row = conn.execute(
            "SELECT id FROM schedules_plan3 WHERE car_id='Car_D' AND shift='day' AND is_break=0 ORDER BY stop_no LIMIT 1"
        ).fetchone()
        self.assertIsNotNone(row)
        # Replace Car_D day stops with a deliberate 2-hop violation keeping each stop's capacity_batches <= 48
        conn.execute("DELETE FROM schedules_plan3 WHERE car_id='Car_D' AND shift='day'")
        stops = [
            ("Car_D", "Car D", 1, "day", "☀️ 日班", "FAB8CD", "FAB8CD", "8CD 廠碼頭", "環廠", "FAB8CD➔FAB8F(12), FAB8CD➔FAB8S(30)", "FAB8CD", "FAB8F", "07:35-07:50", "07:35", "07:50", 455, 470, 15, 5, "", "", 42, 0),
            ("Car_D", "Car D", 2, "day", "☀️ 日班", "FAB8F", "FAB8F", "8F 廠代工碼頭", "環廠", "FAB8F➔FAB8S(12)", "FAB8F", "FAB8S", "07:55-08:10", "07:55", "08:10", 475, 490, 15, 10, "", "", 12, 0),
            ("Car_D", "Car D", 3, "day", "☀️ 日班", "FAB8S", "FAB8S", "8S 廠大廳", "環廠", "FAB8S➔FAB8CD(24)", "FAB8S", "FAB8CD", "08:20-08:35", "08:20", "08:35", 500, 515, 15, 10, "", "", 24, 0),
            ("Car_D", "Car D", 4, "day", "☀️ 日班", "休息用餐", "休息用餐", "專屬停車區／司機休息室旁", "休息", "休息", "", "", "11:30-12:30", "11:30", "12:30", 690, 750, 60, 0, "", "", 0, 1),
            ("Car_D", "Car D", 5, "day", "☀️ 日班", "交接整備", "交接整備", "專屬停車區／司機休息室旁", "交接", "交接", "", "", "18:35-19:35", "18:35", "19:35", 1115, 1175, 60, 0, "", "", 0, 1),
            ("Car_D", "Car D", 6, "day", "☀️ 日班", "FAB8CD", "FAB8CD", "8CD 廠碼頭", "環廠", "終點回廠", "FAB8CD", "FAB8CD", "18:35-18:35", "18:35", "18:35", 1115, 1115, 0, 0, "", "", 0, 0),
        ]
        conn.executemany(
            "INSERT INTO schedules_plan3 (car_id,car_name,stop_no,shift,shift_label,fab_code,station_raw,station_location,mode,od_flow,origin_fab,dest_fab,time_range,arr_time,dep_time,arr_min,dep_min,dwell_mins,transit_mins,cargo_cmd,sop_details,capacity_batches,is_break) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            stops,
        )
        conn.commit()
        conn.close()

        sig = inspect.signature(self.val_mod.ScheduleValidator.__init__)
        kwargs = {"strict_loop": True} if "strict_loop" in sig.parameters else {}
        val = self.val_mod.ScheduleValidator(db_copy, "schedules_plan3", **kwargs)
        try:
            rep = val.audit()
        finally:
            val.close()
        self.assertEqual(rep["summary"]["verdict"], "FAILED")
        loop_rule = rep["rules"]["loop_loading_protocol"]
        cap_rule = rep["rules"]["cap_48_standard"]
        self.assertTrue(
            loop_rule["status"] == "FAIL" or cap_rule["status"] == "FAIL",
            "Cumulative 2-hop overload (after_unload=30 > 24) must FAIL",
        )

    def test_t1_val_02_dynamic_demand_parameterization(self) -> None:
        """T1-VAL-02: Validating 2026-12 dynamically reads demand_matrix('2026-12') = 6,454 (not 5,742)."""
        rc, _, stderr, rep = self.ws.run_validator_cli(table="schedules_plan3", month="2026-12")
        self.assertEqual(rc, 0, f"validator.py --month 2026-12 failed: {stderr}")
        self.assertIsNotNone(rep)
        self.assertEqual(rep["stats"]["total_demand_24h"], 6454)
        self.assertEqual(rep["stats"]["active_corridors_count"], 22)

    def test_t1_val_03_rest_60m_and_outer_fab_ban(self) -> None:
        """T1-VAL-03: 55m meal break or rest stop at 嘉晶篤行 must FAIL RULE-HARD-REST."""
        db_copy = self.ws.clone_db_copy("val03.db")
        import sqlite3

        conn = sqlite3.connect(db_copy)
        # Shrink Car_A day break from 60m to 55m AND set fab_code to 嘉晶篤行
        conn.execute(
            "UPDATE schedules_plan3 SET dwell_mins=55, fab_code='嘉晶篤行', station_raw='嘉晶篤行' "
            "WHERE id=(SELECT id FROM schedules_plan3 WHERE car_id='Car_A' AND shift='day' AND is_break=1 LIMIT 1)"
        )
        conn.commit()
        conn.close()

        val = self.val_mod.ScheduleValidator(db_copy, "schedules_plan3")
        try:
            rep = val.audit()
        finally:
            val.close()
        rest_rule = rep["rules"]["hard_5_driver_rest"]
        self.assertEqual(rest_rule["status"], "FAIL", "55m rest & outer-fab rest must FAIL RULE-HARD-REST")
        self.assertGreaterEqual(rest_rule["violations_count"], 2)

    def test_t1_val_04_negative_time_and_hub_closure(self) -> None:
        """T1-VAL-04: Negative transit gap (arr_min < prev dep_min) and broken hub closure fail RULE-HARD-PHYSICS."""
        db_copy = self.ws.clone_db_copy("val04.db")
        import sqlite3

        conn = sqlite3.connect(db_copy)
        # Set Car_A day stop 2 arr_min < stop 1 dep_min even at same fab, and change final stop fab away from FAB8E
        s1 = conn.execute(
            "SELECT id, fab_code, dep_min FROM schedules_plan3 WHERE car_id='Car_A' AND shift='day' AND stop_no=1"
        ).fetchone()
        s2 = conn.execute(
            "SELECT id FROM schedules_plan3 WHERE car_id='Car_A' AND shift='day' AND stop_no=2"
        ).fetchone()
        last_s = conn.execute(
            "SELECT id FROM schedules_plan3 WHERE car_id='Car_A' AND shift='day' AND is_break=0 ORDER BY stop_no DESC LIMIT 1"
        ).fetchone()
        conn.execute("UPDATE schedules_plan3 SET fab_code=?, arr_min=? WHERE id=?", (s1[1], s1[2] - 10, s2[0]))
        conn.execute("UPDATE schedules_plan3 SET fab_code='FAB8S' WHERE id=?", (last_s[0],))
        conn.commit()
        conn.close()

        val = self.val_mod.ScheduleValidator(db_copy, "schedules_plan3")
        try:
            rep = val.audit()
        finally:
            val.close()
        phys_rule = rep["rules"]["hard_6_physics_transit"]
        self.assertEqual(phys_rule["status"], "FAIL", "Negative time jump & unclosed hub must FAIL RULE-HARD-PHYSICS")

    def test_t1_val_05_car_u_static_exclusion(self) -> None:
        """T1-VAL-05: Car_U rows in plan_schedules are excluded from static 5-car validation."""
        sig = inspect.signature(self.val_mod.ScheduleValidator.__init__)
        self.assertIn("year_month", sig.parameters, "ScheduleValidator must accept year_month parameter")
        val = self.val_mod.ScheduleValidator(self.ws.db_path, "schedules_plan3", year_month="2026-11")
        try:
            scheds = val.get_schedules()
            self.assertTrue(all(r["car_id"] != "Car_U" for r in scheds))
            rep = val.audit()
        finally:
            val.close()
        self.assertEqual(rep["stats"]["total_fleet_cap_24h"], 7776)

    def test_t1_val_06_real_chk_r01_r03_audit(self) -> None:
        """T1-VAL-06: validator.py performs real CHK-R01..R03 checks (fails when legacy naming injected)."""
        db_copy = self.ws.clone_db_copy("val06.db")
        import sqlite3

        conn = sqlite3.connect(db_copy)
        conn.execute("UPDATE fabs SET display_name='晶圓八廠 AB 區' WHERE code='FAB8AB'")
        conn.commit()
        conn.close()

        rc, _, stderr, rep = self.ws.run_validator_cli(table="schedules_plan3", db_override=db_copy)
        self.assertEqual(rc, 0, stderr)
        eng = rep["engineering_review"]
        self.assertNotEqual(
            eng["code_review"]["status"],
            "PASS",
            "CHK-R01 must NOT stay PASS when legacy '晶圓八廠' string exists in fabs",
        )


class TestTier1OpsEngine(unittest.TestCase):
    """T1-OPS-01..05: actual_operations_engine Multi-Month & Dual-Caliber Tests."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=False).stage()
        self.ops = self.ws.import_staged_module("actual_operations_engine")

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t1_ops_01_2026_11_baseline_trend(self) -> None:
        """T1-OPS-01: 2026-11 original trend = 30 dates, avg_daily_cap=5,883.2, baseline=5,952, demand=5,742."""
        sig = inspect.signature(self.ops.get_monthly_capacity_trend)
        kwargs = {"year_month": "2026-11"} if "year_month" in sig.parameters else {}
        trend = self.ops.get_monthly_capacity_trend(self.ws.db_path, "schedules", **kwargs)
        self.assertEqual(len(trend["dates"]), 30)
        self.assertEqual(trend["total_demand_24h"], 5742)
        self.assertEqual(trend["baseline_cap_24h"], 5952)
        self.assertEqual(trend["monthly_stats"]["avg_daily_cap"], 5883.2)

    def test_t1_ops_02_2026_12_dual_caliber_trend(self) -> None:
        """T1-OPS-02: 2026-12 trend has 31 dates, 12/07-12/10 planned_suspend demand=0, normal_days=27, Car_U=24d."""
        sig = inspect.signature(self.ops.get_monthly_capacity_trend)
        self.assertIn("year_month", sig.parameters, "get_monthly_capacity_trend must accept year_month")
        trend = self.ops.get_monthly_capacity_trend(self.ws.db_path, "schedules_plan3", year_month="2026-12")
        self.assertEqual(len(trend["dates"]), 31)
        self.assertEqual(trend["total_demand_24h"], 6454)

        by_date = {d["date"]: d for d in trend["details"]}
        for sd in R5_2026_12_SUSPEND_DATES:
            self.assertEqual(by_date[sd]["ops_mode"], "planned_suspend")
            self.assertEqual(by_date[sd]["demand"], 0)
        self.assertEqual(trend["monthly_stats"]["normal_days_count"], 27)
        self.assertEqual(trend["monthly_stats"]["planned_suspend_days_count"], 4)
        self.assertEqual(trend["monthly_stats"]["u_car_support_days_count"], 24)

    def test_t1_ops_03_unplanned_shortage_detection(self) -> None:
        """T1-OPS-03: 2026-12-12 Night detects 3 regular + 1 Car_U = 4 active cars (distinct from planned_suspend)."""
        res = self.ops.evaluate_actual_operations(
            self.ws.db_path, date_str="2026-12-12", shift="night", table_name="schedules_plan3"
        )
        self.assertEqual(res.get("ops_mode"), "normal")
        roster_map = res.get("car_roster", res.get("fleet_roster", {}))
        active = [cid for cid, info in roster_map.items() if info.get("status") == "執勤"]
        self.assertEqual(len(active), 4, f"Expected 4 active cars on 2026-12-12 night, got {active}")
        self.assertIn("Car_U", active)
        self.assertNotIn("Car_D", active)
        self.assertNotIn("Car_E", active)

    def test_t1_ops_04_dynamic_monthly_plate_binding(self) -> None:
        """T1-OPS-04: get_actual_cars returns month-rotated plate_no (2026-12 Car_A=KPC-6586 vs 2026-11 KPC-6593)."""
        cars_11 = {c["id"]: c for c in self.ops.get_actual_cars(self.ws.db_path, date_str="2026-11-01", shift="all")}
        cars_12 = {c["id"]: c for c in self.ops.get_actual_cars(self.ws.db_path, date_str="2026-12-01", shift="all")}
        self.assertEqual(cars_11["Car_A"]["plate"], "KPC-6593")
        self.assertEqual(cars_12["Car_A"]["plate"], "KPC-6586")
        self.assertEqual(cars_12["Car_B"]["plate"], "KPC-6588")
        self.assertEqual(cars_12["Car_D"]["plate"], "KPC-6593")

    def test_t1_ops_05_leap_year_29_day_trend(self) -> None:
        """T1-OPS-05: 2028-02 (leap year) yields exact 29 dates ending 2028-02-29."""
        # Seed minimal 2028-02 hive cell in staged DB
        with IsolatedLogisticsWorkspace(start_server=True) as ws_srv:
            st, _, body = ws_srv.request_json("POST", "/api/months", {"year_month": "2028-02", "clone_from": "2026-11"})
            self.assertIn(st, (200, 201), f"Failed creating 2028-02: {body}")
            roster_29 = build_synthetic_roster("2028-02")
            st_r, _, body_r = ws_srv.multipart_upload(
                "/api/months/2028-02/roster",
                "file",
                "roster_202802.xlsx",
                build_horizontal_roster_xlsx("2028-02", roster_29, PLATES_2026_11),
            )
            self.assertEqual(st_r, 200, f"Roster upload 2028-02 failed: {body_r}")
            ops_srv = ws_srv.import_staged_module("actual_operations_engine")
            trend = ops_srv.get_monthly_capacity_trend(ws_srv.db_path, "schedules_plan3", year_month="2028-02")
            self.assertEqual(len(trend["dates"]), 29)
            self.assertEqual(trend["dates"][0], "2028-02-01")
            self.assertEqual(trend["dates"][-1], "2028-02-29")


class TestTier1DynamicSolver(unittest.TestCase):
    """T1-SOL-01..05: Demand-Driven Pure-Python Dynamic Re-Optimizer."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        cls.ws.start_server()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.ws.cleanup()

    def test_t1_sol_01_2026_12_real_optimization_under_10s(self) -> None:
        """T1-SOL-01: 2026-12 optimization finishes <=10s and passes 6/6 hard rules (<=48, <=24, <=85%, 60m rest, Slack=0)."""
        t0 = time.monotonic()
        st, _, body = self.ws.request_json("POST", "/api/months/2026-12/optimize", {"plan_code": "plan3"}, timeout=30)
        elapsed = time.monotonic() - t0
        self.assertEqual(st, 200, f"Optimize 2026-12 failed: {body}")
        self.assertLessEqual(elapsed, 10.0, f"Solver exceeded 10s SLA: {elapsed:.2f}s")

        val_mod = self.ws.import_staged_module("validator")
        val = val_mod.ScheduleValidator(self.ws.db_path, "schedules_plan3", year_month="2026-12", plan_code="plan3")
        try:
            rep = val.audit()
        finally:
            val.close()
        self.assertEqual(rep["summary"]["hard_pass_count"], 6)
        self.assertIn(rep["summary"]["verdict"], ("PASSED", "WARNING"))
        self.assertLessEqual(rep["stats"]["max_utilization"], 85.0)
        self.assertEqual(rep["stats"]["total_slack_mins"], 0)

    def test_t1_sol_02_sensitivity_to_demand_shift(self) -> None:
        """T1-SOL-02: Increasing FAB8AB<->FAB8CD by +400 in cloned month shifts solved trip counts & capacities."""
        st_c, _, _ = self.ws.request_json("POST", "/api/months", {"year_month": "2027-03", "clone_from": "2026-12"})
        self.assertIn(st_c, (200, 201))

        st_o1, _, base_opt = self.ws.request_json("POST", "/api/months/2027-03/optimize", {"plan_code": "plan3"}, timeout=30)
        self.assertEqual(st_o1, 200, f"Base optimize failed: {base_opt}")

        mod_mat = copy.deepcopy(R5_2026_12_6X6)
        mod_mat["8AB"]["8C"] += 400
        st_u, _, u_body = self.ws.request_json(
            "PUT",
            "/api/months/2027-03/demand",
            {"input_format": "format2_6x6", "raw_matrix": mod_mat, "outer_quotas": R5_2026_12_OUTER_QUOTAS, "lot_size": 22},
        )
        self.assertEqual(st_u, 200, f"PUT demand failed: {u_body}")

        st_o2, _, new_opt = self.ws.request_json("POST", "/api/months/2027-03/optimize", {"plan_code": "plan3"}, timeout=30)
        self.assertEqual(st_o2, 200, f"Re-optimize failed: {new_opt}")

        val_mod = self.ws.import_staged_module("validator")
        val = val_mod.ScheduleValidator(self.ws.db_path, "schedules_plan3", year_month="2027-03", plan_code="plan3")
        try:
            rep = val.audit()
        finally:
            val.close()
        self.assertEqual(rep["stats"]["total_demand_24h"], 6454 + 800)
        self.assertLessEqual(rep["stats"]["max_utilization"], 85.0)
        od_row = next(r for r in rep["rules"]["hard_4_od_utilization"]["od_table"] if r["from"] == "FAB8AB" and r["to"] == "FAB8CD")
        self.assertGreaterEqual(od_row["capacity"], 960, "Capacity on FAB8AB->FAB8CD must increase dynamically to keep util <= 85%")

    def test_t1_sol_03_infeasible_overload_guard(self) -> None:
        """T1-SOL-03: Demand exceeding 5-car 600m ceiling (~12,000 batches) returns INFEASIBLE_NEED_CAR_U."""
        self.ws.request_json("POST", "/api/months", {"year_month": "2027-04", "clone_from": "2026-12"})
        huge_mat = copy.deepcopy(R5_2026_12_6X6)
        huge_mat["8F"]["8AB"] += 2800  # +5,600 bidirectional -> > 12,000 total
        st_u, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2027-04/demand",
            {"input_format": "format2_6x6", "raw_matrix": huge_mat, "outer_quotas": R5_2026_12_OUTER_QUOTAS, "lot_size": 22},
        )
        self.assertEqual(st_u, 200)

        st_o, _, opt_body = self.ws.request_json("POST", "/api/months/2027-04/optimize", {"plan_code": "plan3"}, timeout=30)
        self.assertIn(st_o, (200, 422))
        serialized = str(opt_body)
        self.assertIn("INFEASIBLE_NEED_CAR_U", serialized, f"Expected explicit infeasibility flag, got: {opt_body}")

    def test_t1_sol_04_car_u_backup_preservation(self) -> None:
        """T1-SOL-04: Car_U backup schedule rows are preserved in plan_schedules after 2026-12 optimize."""
        st, _, _ = self.ws.request_json("POST", "/api/months/2026-12/optimize", {"plan_code": "plan3"}, timeout=30)
        self.assertEqual(st, 200)
        rows = self.ws.query_db(
            "SELECT count(*) AS cnt FROM plan_schedules WHERE year_month='2026-12' AND plan_code='plan3' AND car_id='Car_U'"
        )
        self.assertGreater(rows[0]["cnt"], 0, "Car_U backup rows must exist in 2026-12 plan3")

    def test_t1_sol_05_plan2_vs_plan3_hierarchy(self) -> None:
        """T1-SOL-05: Plan 2 and Plan 3 for 2026-12 both pass 6/6 hard rules, with plan3 score >= plan2."""
        st, _, _ = self.ws.request_json("POST", "/api/months/2026-12/optimize", {"plan_code": "both"}, timeout=30)
        self.assertEqual(st, 200)

        val_mod = self.ws.import_staged_module("validator")
        val2 = val_mod.ScheduleValidator(self.ws.db_path, "schedules_plan2", year_month="2026-12", plan_code="plan2")
        val3 = val_mod.ScheduleValidator(self.ws.db_path, "schedules_plan3", year_month="2026-12", plan_code="plan3")
        try:
            rep2 = val2.audit()
            rep3 = val3.audit()
        finally:
            val2.close()
            val3.close()

        self.assertEqual(rep2["summary"]["hard_pass_count"], 6)
        self.assertEqual(rep3["summary"]["hard_pass_count"], 6)
        self.assertGreaterEqual(rep3["summary"]["overall_score"], rep2["summary"]["overall_score"])
        self.assertLessEqual(
            rep3["rules"]["soft_2_dest_diversity"]["warnings_count"],
            rep2["rules"]["soft_2_dest_diversity"]["warnings_count"],
        )


if __name__ == "__main__":
    unittest.main()
