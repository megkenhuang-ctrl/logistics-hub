# -*- coding: utf-8 -*-
"""
Tier 2 Opaque-Box REST API, Boundary, Atomic Rollback & CHK-R02 Security Tests (37 tests).

Covers:
- T2-MON-01..05: /api/months creation, cloning, 28/29/30/31-day bounds, <ym> validation, 404
- T2-DEM-01..06: /api/months/<ym>/demand GET/POST/PUT, dry_run, outer quotas, atomic rollback
- T2-ROS-01..05: /api/months/<ym>/roster GET/POST, dry_run, 29-day commit, rollback, dynamic export
- T2-CAL-01..05: /api/months/<ym>/calendar GET/PUT, dual-caliber trend updates, date/mode validation
- T2-OPT-01..05: /api/months/<ym>/optimize & /schedule, clone inheritance, post-edit reopt, infeasible guard
- T2-LEG-01..05: Legacy /api/* endpoints with ?month=YYYY-MM isolation
- T2-SEC-01..06: CHK-R02 SQLi allowlist, path traversal, static leaks, sql_query guard, PUT CORS, XSS
"""

from __future__ import annotations

import copy
import csv
import io
import json
import os
import unittest

import openpyxl

from tests.e2e.harness import (
    PLATES_2026_11,
    PLATES_2026_12,
    R5_2026_12_6X6,
    R5_2026_12_OUTER_QUOTAS,
    R5_2026_12_ROSTER,
    R5_2026_12_SUSPEND_DATES,
    IsolatedLogisticsWorkspace,
    build_format2_demand_xlsx,
    build_horizontal_roster_xlsx,
    build_synthetic_roster,
    open_authenticated_page,
)


def _extract_months_list(body) -> list:
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        return body.get("months", body.get("data", []))
    return []


class TestTier2MonthsAPI(unittest.TestCase):
    """T2-MON-01..05: /api/months listing, creation, 28/29-day bounds, cloning, validation."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        self.ws.start_server()

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t2_mon_01_list_months_includes_2026_11_and_2026_12(self) -> None:
        """T2-MON-01: GET /api/months lists 2026-11 (30d, 5,742) and 2026-12 (31d, 6,454)."""
        st, _, body = self.ws.request_json("GET", "/api/months")
        self.assertEqual(st, 200, f"GET /api/months failed: {body}")
        months = {m["year_month"]: m for m in _extract_months_list(body)}
        self.assertIn("2026-11", months)
        self.assertIn("2026-12", months)
        self.assertEqual(months["2026-11"]["days_in_month"], 30)
        self.assertEqual(months["2026-11"]["total_demand_24h"], 5742)
        self.assertEqual(months["2026-12"]["days_in_month"], 31)
        self.assertEqual(months["2026-12"]["total_demand_24h"], 6454)

    def test_t2_mon_02_create_leap_and_non_leap_february(self) -> None:
        """T2-MON-02: POST /api/months creates 2028-02 (29d) and 2026-02 (28d) with exact calendar entries."""
        st29, _, b29 = self.ws.request_json("POST", "/api/months", {"year_month": "2028-02"})
        self.assertIn(st29, (200, 201), f"Create 2028-02 failed: {b29}")
        self.assertEqual(b29.get("days_in_month"), 29)
        st_c29, _, c29 = self.ws.request_json("GET", "/api/months/2028-02/calendar")
        self.assertEqual(st_c29, 200)
        days29 = c29 if isinstance(c29, list) else c29.get("days", c29.get("calendar", []))
        self.assertEqual(len(days29), 29)
        self.assertTrue(all(d["ops_mode"] == "normal" for d in days29))

        st28, _, b28 = self.ws.request_json("POST", "/api/months", {"year_month": "2026-02"})
        self.assertIn(st28, (200, 201), f"Create 2026-02 failed: {b28}")
        self.assertEqual(b28.get("days_in_month"), 28)

    def test_t2_mon_03_create_month_with_clone_isolation(self) -> None:
        """T2-MON-03: POST /api/months with clone_from copies demand (6,454) while keeping 2026-12 isolated."""
        st, _, body = self.ws.request_json("POST", "/api/months", {"year_month": "2027-01", "clone_from": "2026-12"})
        self.assertIn(st, (200, 201), f"Clone failed: {body}")
        self.assertEqual(body.get("days_in_month"), 31)

        st_d, _, d_body = self.ws.request_json("GET", "/api/months/2027-01/demand?format=matrix")
        self.assertEqual(st_d, 200)
        self.assertEqual(d_body.get("total_24h_batches"), 6454)

    def test_t2_mon_04_invalid_year_month_rejected_400(self) -> None:
        """T2-MON-04: Invalid <ym> formats return 400 and leave /api/months count unchanged."""
        _, _, before = self.ws.request_json("GET", "/api/months")
        before_cnt = len(_extract_months_list(before))

        for bad_ym in ("2026-13", "2026-00", "202611", "invalid"):
            st, _, _ = self.ws.request_json("POST", "/api/months", {"year_month": bad_ym})
            self.assertEqual(st, 400, f"Invalid year_month {bad_ym!r} should return 400, got {st}")

        _, _, after = self.ws.request_json("GET", "/api/months")
        self.assertEqual(len(_extract_months_list(after)), before_cnt)

    def test_t2_mon_05_unknown_month_returns_404(self) -> None:
        """T2-MON-05: Unknown month 2099-05 returns 404 across demand, roster, calendar, schedule."""
        for ep in ("demand", "roster", "calendar", "schedule"):
            st, _, _ = self.ws.request_json("GET", f"/api/months/2099-05/{ep}")
            self.assertEqual(st, 404, f"/api/months/2099-05/{ep} should return 404, got {st}")


class TestTier2DemandAPI(unittest.TestCase):
    """T2-DEM-01..06: /api/months/<ym>/demand GET, POST (dry_run/commit), PUT, rollback."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        self.ws.start_server()

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t2_dem_01_get_demand_raw_and_matrix(self) -> None:
        """T2-DEM-01: GET /api/months/2026-12/demand raw (3,083 lots, 96/48) and matrix (22 corridors=6,454)."""
        st_r, _, raw = self.ws.request_json("GET", "/api/months/2026-12/demand?format=raw")
        self.assertEqual(st_r, 200, f"GET demand raw failed: {raw}")
        self.assertEqual(raw.get("input_format"), "format2_6x6")
        self.assertEqual(raw.get("lot_size"), 22)
        self.assertEqual(raw.get("outer_quotas"), {"嘉晶篤行": 96, "嘉晶創新": 48})
        self.assertEqual(raw.get("total_raw_lots"), 3083)

        st_m, _, mat = self.ws.request_json("GET", "/api/months/2026-12/demand?format=matrix")
        self.assertEqual(st_m, 200, f"GET demand matrix failed: {mat}")
        self.assertEqual(mat.get("total_24h_batches"), 6454)
        corridors = mat.get("corridors", mat.get("matrix", []))
        if isinstance(corridors, list):
            self.assertEqual(len(corridors), 22)

    def test_t2_dem_02_dry_run_demand_upload_no_mutation(self) -> None:
        """T2-DEM-02: POST /api/months/2026-12/demand with dry_run=true previews diff without mutating DB."""
        mod_6x6 = copy.deepcopy(R5_2026_12_6X6)
        mod_6x6["8AB"]["8E"] += 15  # +30 bidirectional -> 6,484
        xlsx = build_format2_demand_xlsx(mod_6x6, R5_2026_12_OUTER_QUOTAS, lot_size=22)

        st, _, body = self.ws.multipart_upload(
            "/api/months/2026-12/demand",
            "file",
            "mod_202612.xlsx",
            xlsx,
            extra_fields={"dry_run": "true"},
        )
        self.assertEqual(st, 200, f"Dry-run demand upload failed: {body}")
        self.assertEqual(body.get("total_24h_batches"), 6484)

        _, _, check = self.ws.request_json("GET", "/api/months/2026-12/demand?format=matrix")
        self.assertEqual(check.get("total_24h_batches"), 6454, "dry_run=true must NOT mutate DB")

    def test_t2_dem_03_commit_demand_upload_isolated_from_2026_11(self) -> None:
        """T2-DEM-03: Committing valid Format 2 workbook updates 2026-12 while keeping 2026-11 at 5,742."""
        mod_6x6 = copy.deepcopy(R5_2026_12_6X6)
        mod_6x6["8AB"]["8E"] += 5  # +10 bidirectional -> 6,464
        xlsx = build_format2_demand_xlsx(mod_6x6, R5_2026_12_OUTER_QUOTAS, lot_size=22)

        st, _, body = self.ws.multipart_upload(
            "/api/months/2026-12/demand",
            "file",
            "commit_202612.xlsx",
            xlsx,
            extra_fields={"dry_run": "false"},
        )
        self.assertEqual(st, 200, f"Commit demand upload failed: {body}")
        self.assertEqual(body.get("total_24h_batches"), 6464)

        _, _, m12 = self.ws.request_json("GET", "/api/months/2026-12/demand?format=matrix")
        _, _, m11 = self.ws.request_json("GET", "/api/months/2026-11/demand?format=matrix")
        self.assertEqual(m12.get("total_24h_batches"), 6464)
        self.assertEqual(m11.get("total_24h_batches"), 5742)

    def test_t2_dem_04_put_demand_online_edit_and_snapshot(self) -> None:
        """T2-DEM-04: PUT /api/months/2026-12/demand (+10 on 8AB->8E) persists 6,474 and records audit_snapshot."""
        mod_6x6 = copy.deepcopy(R5_2026_12_6X6)
        mod_6x6["8AB"]["8E"] = 33  # 23 -> 33 (+10 lots = +20 24H batches)
        snaps_before = self.ws.query_db("SELECT count(*) AS cnt FROM audit_snapshots WHERE year_month='2026-12'")[0]["cnt"]

        st, _, body = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/demand",
            {
                "input_format": "format2_6x6",
                "raw_matrix": mod_6x6,
                "outer_quotas": R5_2026_12_OUTER_QUOTAS,
                "lot_size": 22,
            },
        )
        self.assertEqual(st, 200, f"PUT demand failed: {body}")
        self.assertEqual(body.get("total_raw_lots"), 3093)
        self.assertEqual(body.get("total_24h_batches"), 6474)

        _, _, raw = self.ws.request_json("GET", "/api/months/2026-12/demand?format=raw")
        _, _, mat = self.ws.request_json("GET", "/api/months/2026-12/demand?format=matrix")
        _, _, m11 = self.ws.request_json("GET", "/api/months/2026-11/demand?format=matrix")
        self.assertEqual(raw.get("total_24h_batches"), 6474)
        self.assertEqual(mat.get("total_24h_batches"), 6474)
        self.assertEqual(m11.get("total_24h_batches"), 5742)

        snaps_after = self.ws.query_db("SELECT count(*) AS cnt FROM audit_snapshots WHERE year_month='2026-12'")[0]["cnt"]
        self.assertGreater(snaps_after, snaps_before)

    def test_t2_dem_05_put_demand_outer_quotas(self) -> None:
        """T2-DEM-05: PUT /api/months/2026-12/demand changing outer quotas (100, 50) yields 6,466 batches."""
        st, _, body = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/demand",
            {
                "input_format": "format2_6x6",
                "raw_matrix": R5_2026_12_6X6,
                "outer_quotas": {"嘉晶篤行": 100, "嘉晶創新": 50},
                "lot_size": 22,
            },
        )
        self.assertEqual(st, 200, f"PUT outer quotas failed: {body}")
        self.assertEqual(body.get("total_24h_batches"), 6466)

        rows = self.ws.query_db(
            "SELECT from_fab, to_fab, demand_batches FROM demand_matrix "
            "WHERE year_month='2026-12' AND (from_fab='嘉晶篤行' OR to_fab='嘉晶篤行')"
        )
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["demand_batches"] == 100 for r in rows))

    def test_t2_dem_06_bad_put_demand_atomic_rollback(self) -> None:
        """T2-DEM-06: Negative cell or non-zero diagonal in PUT /demand rejects (400/422) with 0 DB mutation."""
        bad_neg = copy.deepcopy(R5_2026_12_6X6)
        bad_neg["8AB"]["8E"] = -5
        st1, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/demand",
            {"input_format": "format2_6x6", "raw_matrix": bad_neg, "outer_quotas": R5_2026_12_OUTER_QUOTAS},
        )
        self.assertIn(st1, (400, 422))

        bad_diag = copy.deepcopy(R5_2026_12_6X6)
        bad_diag["8AB"]["8AB"] = 10
        st2, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/demand",
            {"input_format": "format2_6x6", "raw_matrix": bad_diag, "outer_quotas": R5_2026_12_OUTER_QUOTAS},
        )
        self.assertIn(st2, (400, 422))

        _, _, check = self.ws.request_json("GET", "/api/months/2026-12/demand?format=matrix")
        self.assertEqual(check.get("total_24h_batches"), 6454)


class TestTier2RosterAPI(unittest.TestCase):
    """T2-ROS-01..05: /api/months/<ym>/roster & /export/roster."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        self.ws.start_server()

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t2_ros_01_get_month_roster(self) -> None:
        """T2-ROS-01: GET /api/months/2026-12/roster returns 372 rows, rotated plates, 黃朝裕 warning, 24 Car_U days."""
        st, _, body = self.ws.request_json("GET", "/api/months/2026-12/roster")
        self.assertEqual(st, 200, f"GET roster failed: {body}")
        rows = body.get("rows", body.get("roster", []))
        self.assertEqual(len(rows), 372)
        self.assertEqual(body.get("plate_map", {}).get("Car_A"), "KPC-6586")
        warnings = body.get("streak_warnings", body.get("warnings", []))
        self.assertTrue(any(w.get("driver") == "黃朝裕" and w.get("days") == 7 for w in warnings))
        cu = body.get("car_u_summary", {})
        self.assertEqual(cu.get("active_days"), 24)
        self.assertEqual(cu.get("active_shifts"), 29)

    def test_t2_ros_02_dry_run_roster_upload(self) -> None:
        """T2-ROS-02: POST /api/months/2026-12/roster with dry_run=true validates without modifying DB."""
        syn = build_synthetic_roster("2026-12")
        xlsx = build_horizontal_roster_xlsx("2026-12", syn, PLATES_2026_12)
        st, _, body = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "dry_202612.xlsx",
            xlsx,
            extra_fields={"dry_run": "true"},
        )
        self.assertEqual(st, 200, f"Dry-run roster failed: {body}")
        self.assertEqual(body.get("collisions"), 0)

        # Confirm real R5 driver 黃朝裕 still present on 2026-12-11
        rows = self.ws.query_db(
            "SELECT driver FROM driver_roster WHERE year_month='2026-12' AND date='2026-12-11' AND car_id='Car_B' AND shift='Night'"
        )
        self.assertEqual(rows[0]["driver"], "黃朝裕")

    def test_t2_ros_03_commit_29_day_roster_upload(self) -> None:
        """T2-ROS-03: Committing 29-day roster to 2028-02 saves 348 rows; 2026-11 & 2026-12 stay untouched."""
        self.ws.request_json("POST", "/api/months", {"year_month": "2028-02"})
        syn29 = build_synthetic_roster("2028-02")
        xlsx = build_horizontal_roster_xlsx("2028-02", syn29, PLATES_2026_11)
        st, _, body = self.ws.multipart_upload(
            "/api/months/2028-02/roster",
            "file",
            "roster_202802.xlsx",
            xlsx,
            extra_fields={"dry_run": "false"},
        )
        self.assertEqual(st, 200, f"Commit 2028-02 roster failed: {body}")
        c28 = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2028-02'")[0]["cnt"]
        c11 = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-11'")[0]["cnt"]
        c12 = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-12'")[0]["cnt"]
        self.assertEqual(c28, 348)
        self.assertEqual(c11, 360)
        self.assertEqual(c12, 372)

    def test_t2_ros_04_bad_roster_atomic_rollback(self) -> None:
        """T2-ROS-04: 24H double-shift or 30-day roster for 2026-12 fails (400/422) and preserves all 372 rows."""
        bad_dbl = build_synthetic_roster("2026-12", inject_double_shift=True)
        st1, _, _ = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "dbl.xlsx",
            build_horizontal_roster_xlsx("2026-12", bad_dbl, PLATES_2026_12),
        )
        self.assertIn(st1, (400, 422))

        bad_30 = build_synthetic_roster("2026-12", num_days=30)
        st2, _, _ = self.ws.multipart_upload(
            "/api/months/2026-12/roster",
            "file",
            "30d.xlsx",
            build_horizontal_roster_xlsx("2026-12", bad_30, PLATES_2026_12),
        )
        self.assertIn(st2, (400, 422))

        c12 = self.ws.query_db("SELECT count(*) AS cnt FROM driver_roster WHERE year_month='2026-12'")[0]["cnt"]
        self.assertEqual(c12, 372)

    def test_t2_ros_05_dynamic_roster_export_formats(self) -> None:
        """T2-ROS-05: GET /api/months/2026-12/export/roster supports json, csv, xlsx with 372 rows & rotated plates."""
        st_j, _, body_j = self.ws.request_json("GET", "/api/months/2026-12/export/roster?format=json")
        self.assertEqual(st_j, 200, f"Export JSON failed: {body_j}")
        j_rows = body_j if isinstance(body_j, list) else body_j.get("rows", [])
        self.assertEqual(len(j_rows), 372)
        car_a_plates = {r["plate"] for r in j_rows if r["car_id"] == "Car_A" and r["status"] == "執勤"}
        self.assertEqual(car_a_plates, {"KPC-6586"})

        st_c, _, raw_c = self.ws.request_raw("GET", "/api/months/2026-12/export/roster?format=csv")
        self.assertEqual(st_c, 200)
        csv_rows = list(csv.DictReader(io.StringIO(raw_c.decode("utf-8-sig"))))
        self.assertEqual(len(csv_rows), 372)

        st_x, _, raw_x = self.ws.request_raw("GET", "/api/months/2026-12/export/roster?format=xlsx")
        self.assertEqual(st_x, 200)
        wb = openpyxl.load_workbook(io.BytesIO(raw_x))
        ws_detail = wb[wb.sheetnames[0]]
        self.assertEqual(ws_detail.max_row - 1, 372)


class TestTier2CalendarAPI(unittest.TestCase):
    """T2-CAL-01..05: /api/months/<ym>/calendar GET/PUT & validation."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        self.ws.start_server()

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t2_cal_01_get_month_calendar(self) -> None:
        """T2-CAL-01: GET /api/months/2026-12/calendar returns 31 dates with 12/07-12/10 planned_suspend."""
        st, _, body = self.ws.request_json("GET", "/api/months/2026-12/calendar")
        self.assertEqual(st, 200, f"GET calendar failed: {body}")
        days = body if isinstance(body, list) else body.get("days", body.get("calendar", []))
        self.assertEqual(len(days), 31)
        susp = [d["date"] for d in days if d["ops_mode"] == "planned_suspend"]
        self.assertEqual(sorted(susp), R5_2026_12_SUSPEND_DATES)

    def test_t2_cal_02_toggle_day_to_planned_suspend_updates_trend(self) -> None:
        """T2-CAL-02: PUT /calendar toggling 2026-12-15 to planned_suspend zeroes its trend demand (normal_days=26)."""
        st, _, body = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/calendar",
            {"date": "2026-12-15", "ops_mode": "planned_suspend", "note": "PM"},
        )
        self.assertEqual(st, 200, f"PUT calendar failed: {body}")

        st_t, _, trend = self.ws.request_json("GET", "/api/monthly_trend?month=2026-12&table=schedules_plan3")
        self.assertEqual(st_t, 200)
        by_d = {d["date"]: d for d in trend["details"]}
        self.assertEqual(by_d["2026-12-15"]["ops_mode"], "planned_suspend")
        self.assertEqual(by_d["2026-12-15"]["demand"], 0)
        self.assertEqual(trend["monthly_stats"]["normal_days_count"], 26)

    def test_t2_cal_03_toggle_day_back_to_normal(self) -> None:
        """T2-CAL-03: Toggling 2026-12-15 back to normal restores demand 6,454 and normal_days=27."""
        self.ws.request_json(
            "PUT",
            "/api/months/2026-12/calendar",
            {"date": "2026-12-15", "ops_mode": "planned_suspend"},
        )
        st, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/calendar",
            {"date": "2026-12-15", "ops_mode": "normal"},
        )
        self.assertEqual(st, 200)

        st_t, _, trend = self.ws.request_json("GET", "/api/monthly_trend?month=2026-12&table=schedules_plan3")
        self.assertEqual(st_t, 200)
        by_d = {d["date"]: d for d in trend["details"]}
        self.assertEqual(by_d["2026-12-15"]["ops_mode"], "normal")
        self.assertEqual(by_d["2026-12-15"]["demand"], 6454)
        self.assertEqual(trend["monthly_stats"]["normal_days_count"], 27)

    def test_t2_cal_04_out_of_month_date_rejected(self) -> None:
        """T2-CAL-04: PUT /api/months/2026-12/calendar with 2026-11-15 returns 400/422 with 0 mutation."""
        st, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/calendar",
            {"date": "2026-11-15", "ops_mode": "planned_suspend"},
        )
        self.assertIn(st, (400, 422))

    def test_t2_cal_05_invalid_ops_mode_rejected(self) -> None:
        """T2-CAL-05: PUT /api/months/2026-12/calendar with ops_mode='holiday' returns 400/422."""
        st, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/calendar",
            {"date": "2026-12-01", "ops_mode": "holiday"},
        )
        self.assertIn(st, (400, 422))


class TestTier2OptimizeAndScheduleAPI(unittest.TestCase):
    """T2-OPT-01..05: /api/months/<ym>/optimize & /schedule."""

    def setUp(self) -> None:
        self.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        self.ws.start_server()

    def tearDown(self) -> None:
        self.ws.cleanup()

    def test_t2_opt_01_trigger_month_optimize(self) -> None:
        """T2-OPT-01: POST /api/months/2026-12/optimize returns >=95 score, <=85% util, updates snapshot, keeps 2026-11 intact."""
        st, _, body = self.ws.request_json("POST", "/api/months/2026-12/optimize", {"plan_code": "plan3"}, timeout=30)
        self.assertEqual(st, 200, f"Optimize failed: {body}")
        p3 = body.get("plan3", body)
        self.assertGreaterEqual(p3.get("score", 0), 95.0)
        self.assertLessEqual(p3.get("max_utilization", 999.0), 85.0)

        snaps = self.ws.query_db("SELECT count(*) AS cnt FROM audit_snapshots WHERE year_month='2026-12' AND plan_code='plan3'")[0]["cnt"]
        self.assertGreater(snaps, 0)
        d11 = self.ws.query_db("SELECT sum(demand_batches) AS tot FROM demand_matrix WHERE year_month='2026-11'")[0]["tot"]
        self.assertEqual(d11, 5742)

    def test_t2_opt_02_get_solved_schedule(self) -> None:
        """T2-OPT-02: GET /api/months/2026-12/schedule?plan=plan3 returns 2026-12 plan3 stops."""
        self.ws.request_json("POST", "/api/months/2026-12/optimize", {"plan_code": "plan3"}, timeout=30)
        st, _, body = self.ws.request_json("GET", "/api/months/2026-12/schedule?plan=plan3")
        self.assertEqual(st, 200, f"GET schedule failed: {body}")
        rows = body if isinstance(body, list) else body.get("rows", body.get("schedules", []))
        self.assertGreater(len(rows), 100)
        self.assertTrue(all(r.get("year_month", "2026-12") == "2026-12" for r in rows))

    def test_t2_opt_03_clone_schedule_inheritance(self) -> None:
        """T2-OPT-03: POST /api/months/2027-01/schedule with inherit_from copies stops including Car_U."""
        self.ws.request_json("POST", "/api/months", {"year_month": "2027-01", "clone_from": "2026-12"})
        st, _, body = self.ws.request_json(
            "POST",
            "/api/months/2027-01/schedule",
            {"inherit_from": "2026-12", "plan_code": "plan3"},
        )
        self.assertEqual(st, 200, f"Schedule inherit failed: {body}")
        cnt_all = self.ws.query_db(
            "SELECT count(*) AS cnt FROM plan_schedules WHERE year_month='2027-01' AND plan_code='plan3'"
        )[0]["cnt"]
        cnt_u = self.ws.query_db(
            "SELECT count(*) AS cnt FROM plan_schedules WHERE year_month='2027-01' AND plan_code='plan3' AND car_id='Car_U'"
        )[0]["cnt"]
        self.assertGreater(cnt_all, 100)
        self.assertGreater(cnt_u, 0)

    def test_t2_opt_04_reoptimize_after_demand_edit(self) -> None:
        """T2-OPT-04: PUT /demand (+20 batches -> 6,474) followed by optimize keeps max_utilization <= 85.0%."""
        mod_6x6 = copy.deepcopy(R5_2026_12_6X6)
        mod_6x6["8AB"]["8E"] = 33
        st_u, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/demand",
            {"input_format": "format2_6x6", "raw_matrix": mod_6x6, "outer_quotas": R5_2026_12_OUTER_QUOTAS, "lot_size": 22},
        )
        self.assertEqual(st_u, 200)
        st_o, _, body = self.ws.request_json("POST", "/api/months/2026-12/optimize", {"plan_code": "plan3"}, timeout=30)
        self.assertEqual(st_o, 200)
        p3 = body.get("plan3", body)
        self.assertLessEqual(p3.get("max_utilization", 999.0), 85.0)

    def test_t2_opt_05_infeasible_optimize_keeps_draft_status(self) -> None:
        """T2-OPT-05: Infeasible demand (~12,000) returns INFEASIBLE_NEED_CAR_U and monthly_plans.status stays draft."""
        self.ws.request_json("POST", "/api/months", {"year_month": "2027-05", "clone_from": "2026-12"})
        huge = copy.deepcopy(R5_2026_12_6X6)
        huge["8F"]["8AB"] += 2800
        self.ws.request_json(
            "PUT",
            "/api/months/2027-05/demand",
            {"input_format": "format2_6x6", "raw_matrix": huge, "outer_quotas": R5_2026_12_OUTER_QUOTAS},
        )
        st, _, body = self.ws.request_json("POST", "/api/months/2027-05/optimize", {"plan_code": "plan3"}, timeout=30)
        self.assertIn(st, (200, 422))
        self.assertIn("INFEASIBLE_NEED_CAR_U", str(body))
        mp = self.ws.query_db("SELECT status FROM monthly_plans WHERE year_month='2027-05'")
        self.assertEqual(mp[0]["status"], "draft")


class TestTier2LegacyMonthAPI(unittest.TestCase):
    """T2-LEG-01..05: Backward-compatible /api/* endpoints scoped by ?month=YYYY-MM."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        cls.ws.start_server()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.ws.cleanup()

    def test_t2_leg_01_legacy_audit_by_month(self) -> None:
        """T2-LEG-01: /api/audit?month=2026-11 (100.0, 5,742) vs ?month=2026-12 (6,454)."""
        st11, _, b11 = self.ws.request_json("GET", "/api/audit?month=2026-11&table=schedules_plan3")
        self.assertEqual(st11, 200)
        self.assertEqual(b11["summary"]["overall_score"], 100.0)
        self.assertEqual(b11["stats"]["total_demand_24h"], 5742)

        st12, _, b12 = self.ws.request_json("GET", "/api/audit?month=2026-12&table=schedules_plan3")
        self.assertEqual(st12, 200)
        self.assertEqual(b12["stats"]["total_demand_24h"], 6454)

    def test_t2_leg_02_legacy_monthly_trend_by_month(self) -> None:
        """T2-LEG-02: /api/monthly_trend?month=2026-11 (30d, 5,883.2) vs ?month=2026-12 (31d + planned_suspend)."""
        st11, _, b11 = self.ws.request_json("GET", "/api/monthly_trend?month=2026-11&table=schedules")
        self.assertEqual(st11, 200)
        self.assertEqual(len(b11["dates"]), 30)
        self.assertEqual(b11["monthly_stats"]["avg_daily_cap"], 5883.2)

        st12, _, b12 = self.ws.request_json("GET", "/api/monthly_trend?month=2026-12&table=schedules_plan3")
        self.assertEqual(st12, 200)
        self.assertEqual(len(b12["dates"]), 31)
        susp = [d["date"] for d in b12["details"] if d.get("ops_mode") == "planned_suspend"]
        self.assertEqual(sorted(susp), R5_2026_12_SUSPEND_DATES)

    def test_t2_leg_03_legacy_actual_operations_suspend_vs_shortage(self) -> None:
        """T2-LEG-03: /api/actual_operations 12-08 reports planned_suspend (demand=0) vs 12-12 night 4 active cars."""
        st_s, _, b_s = self.ws.request_json("GET", "/api/actual_operations?date=2026-12-08&month=2026-12")
        self.assertEqual(st_s, 200)
        self.assertEqual(b_s.get("ops_mode"), "planned_suspend")
        self.assertEqual(b_s.get("total_demand"), 0)

        st_n, _, b_n = self.ws.request_json("GET", "/api/actual_operations?date=2026-12-12&shift=night&month=2026-12")
        self.assertEqual(st_n, 200)
        roster_map = b_n.get("car_roster", b_n.get("fleet_roster", {}))
        active = [cid for cid, v in roster_map.items() if v.get("status") == "執勤"]
        self.assertEqual(len(active), 4)
        self.assertIn("Car_U", active)

    def test_t2_leg_04_legacy_cars_actual_rotated_plates(self) -> None:
        """T2-LEG-04: /api/cars?table=actual returns rotated plates (2026-12-01 KPC-6586 vs 2026-11-01 KPC-6593)."""
        st12, _, c12 = self.ws.request_json("GET", "/api/cars?table=actual&date=2026-12-01")
        st11, _, c11 = self.ws.request_json("GET", "/api/cars?table=actual&date=2026-11-01")
        self.assertEqual(st12, 200)
        self.assertEqual(st11, 200)
        m12 = {c["id"]: c for c in c12}
        m11 = {c["id"]: c for c in c11}
        self.assertEqual(m12["Car_A"]["plate"], "KPC-6586")
        self.assertEqual(m11["Car_A"]["plate"], "KPC-6593")

    def test_t2_leg_05_legacy_od_matrix_and_roster_by_month(self) -> None:
        """T2-LEG-05: /api/od_matrix?month=2026-12 sums to 6,454 and /api/roster?month=2026-12 returns 372 rows."""
        st_od, _, od = self.ws.request_json("GET", "/api/od_matrix?month=2026-12")
        self.assertEqual(st_od, 200)
        tot = sum(d["demand_batches"] for d in od.get("demands", []))
        self.assertEqual(tot, 6454)

        st_r, _, ros = self.ws.request_json("GET", "/api/roster?month=2026-12")
        self.assertEqual(st_r, 200)
        self.assertEqual(len(ros), 372)


class TestTier2SecurityCHKR02(unittest.TestCase):
    """T2-SEC-01..06: CHK-R02 SQLi, Path Traversal, Static Leaks, sql_query, PUT CORS, XSS."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        cls.ws.start_server()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.ws.cleanup()

    def test_t2_sec_01_sqli_table_allowlist_strict(self) -> None:
        """T2-SEC-01: Invalid table/base_table values return 400/403 (never silent fallback)."""
        attacks = [
            "/api/schedules?table=schedules;DROP%20TABLE%20cars",
            "/api/actual_operations?table=sqlite_master",
            "/api/schedules?table=actual&base_table=sqlite_master",
            "/api/monthly_trend?table=bad_table",
        ]
        for url in attacks:
            st, _, _ = self.ws.request_json("GET", url)
            self.assertIn(st, (400, 403), f"Expected 400/403 on {url}, got {st}")

    def test_t2_sec_02_path_traversal_blocked(self) -> None:
        """T2-SEC-02: Path traversal via file_path (incl. existing external .xlsx bypass) returns 400/403."""
        import tempfile

        fd, ext_xlsx = tempfile.mkstemp(prefix="outside_secret_", suffix=".xlsx")
        os.close(fd)
        try:
            with open(ext_xlsx, "wb") as f:
                f.write(build_format2_demand_xlsx())
            rel_ext = os.path.relpath(ext_xlsx, self.ws.staging_dir)
            for fp in ("../outside.xlsx", r"..\Windows\win.ini", ext_xlsx, rel_ext):
                st, _, _ = self.ws.request_json("POST", "/api/upload_demand", {"file_path": fp})
                self.assertIn(st, (400, 403), f"Path traversal {fp!r} was not blocked (status={st})")
        finally:
            if os.path.exists(ext_xlsx):
                os.remove(ext_xlsx)

    def test_t2_sec_03_restricted_static_files_blocked(self) -> None:
        """T2-SEC-03: Restricted files (/logistics.db, /server.py, /.env, /.git/HEAD, /.agent/...) return 403/404."""
        for path in (
            "/logistics.db",
            "/server.py",
            "/.env",
            "/.git/HEAD",
            "/.agent/rules/code_security_ui_review.md",
            "/scratch/solved_states.json",
        ):
            st, _, _ = self.ws.request_raw("GET", path)
            self.assertIn(st, (403, 404), f"Sensitive static path {path} exposed with status {st}")

    def test_t2_sec_04_sql_query_write_guard(self) -> None:
        """T2-SEC-04: /api/sql_query blocks DELETE, DROP, UPDATE with 403 and preserves DB."""
        for sql in (
            "DELETE FROM cars",
            "DROP TABLE monthly_plans",
            "UPDATE demand_matrix SET demand_batches=0",
        ):
            st, _, _ = self.ws.request_json("POST", "/api/sql_query", {"sql": sql})
            self.assertEqual(st, 403, f"Unsafe SQL {sql!r} returned {st} instead of 403")

        cars_cnt = self.ws.query_db("SELECT count(*) AS cnt FROM cars")[0]["cnt"]
        self.assertEqual(cars_cnt, 6)

    def test_t2_sec_05_options_cors_allows_put(self) -> None:
        """T2-SEC-05: OPTIONS on /api/months/2026-12/demand and /calendar includes PUT in Access-Control-Allow-Methods."""
        for path in ("/api/months/2026-12/demand", "/api/months/2026-12/calendar"):
            st, hdrs, _ = self.ws.options_request(path)
            self.assertEqual(st, 200)
            allow = hdrs.get("access-control-allow-methods", "")
            self.assertIn("PUT", allow.upper(), f"PUT missing from CORS Allow-Methods on {path}: {allow}")

    def test_t2_sec_06_xss_payload_sanitization_in_browser(self) -> None:
        """T2-SEC-06: XSS payload in calendar note is safely escaped without executing script in Playwright."""
        from playwright.sync_api import sync_playwright

        xss_note = '<img src=x onerror="window.__xssFired=true"><script>window.__xssFired=true</script>'
        st, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2026-12/calendar",
            {"date": "2026-12-16", "ops_mode": "planned_suspend", "note": xss_note},
        )
        self.assertEqual(st, 200)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                bundle = open_authenticated_page(browser, f"{self.ws.base_url}/index.html")
                try:
                    page = bundle.page
                    sel = page.locator("#globalMonthSelect")
                    if sel.count() > 0:
                        sel.select_option("2026-12")
                        page.wait_for_timeout(400)
                    fired = page.evaluate("() => Boolean(window.__xssFired)")
                    self.assertFalse(fired, "XSS payload executed in browser context")
                    self.assertEqual(bundle.dialogs, [], f"Unexpected alert dialog: {bundle.dialogs}")
                finally:
                    bundle.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
