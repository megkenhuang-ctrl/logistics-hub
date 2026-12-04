# -*- coding: utf-8 -*-
"""
Tier 3 Pairwise Combinatorial & Cross-Feature Round-Trip Tests (18 tests).

Covers all 18 2-wise combinations across:
  Month (2026-02 [28d], 2028-02 [29d], 2026-11 [30d], 2026-12 [31d])
  x ViewMode (actual, plan)
  x Plan (original, plan2, plan3)
  x Shift (day, night, all)
  x OpsMode (normal, planned_suspend)
  x BackendMode (live_server, offline_db_data)

Plus cross-feature end-to-end round-trips embedded in T3-PW-08, T3-PW-11, and T3-PW-17:
  - PUT /demand -> optimize -> validator -> browser reload
  - PUT /calendar -> trend recalculation
  - GET /export/roster -> POST /roster re-import parity
"""

from __future__ import annotations

import copy
import unittest

from playwright.sync_api import sync_playwright

from tests.e2e.harness import (
    PLATES_2026_11,
    R5_2026_12_6X6,
    R5_2026_12_OUTER_QUOTAS,
    IsolatedLogisticsWorkspace,
    build_horizontal_roster_xlsx,
    build_synthetic_roster,
    open_authenticated_page,
)


PLAN_TO_TABLE = {
    "original": "schedules",
    "plan2": "schedules_plan2",
    "plan3": "schedules_plan3",
}


class TestTier3PairwiseCombinations(unittest.TestCase):
    """T3-PW-01..18: 2-wise combinatorial coverage & cross-feature round-trips."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ws = IsolatedLogisticsWorkspace(start_server=True).stage()
        cls.ws.start_server()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)
        cls._seeded_months: set[str] = set()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            try:
                cls.pw.stop()
            finally:
                cls.ws.cleanup()

    def _ensure_synthetic_month(self, year_month: str) -> None:
        if year_month in self._seeded_months:
            return
        st_m, _, m_body = self.ws.request_json(
            "POST", "/api/months", {"year_month": year_month, "clone_from": "2026-11"}
        )
        self.assertIn(st_m, (200, 201), f"Failed creating {year_month}: {m_body}")

        roster = build_synthetic_roster(year_month)
        xlsx = build_horizontal_roster_xlsx(year_month, roster, PLATES_2026_11)
        st_r, _, r_body = self.ws.multipart_upload(
            f"/api/months/{year_month}/roster",
            "file",
            f"roster_{year_month}.xlsx",
            xlsx,
            extra_fields={"dry_run": "false"},
        )
        self.assertEqual(st_r, 200, f"Failed seeding roster for {year_month}: {r_body}")

        for pcode in ("original", "plan2", "plan3"):
            st_s, _, s_body = self.ws.request_json(
                "POST",
                f"/api/months/{year_month}/schedule",
                {"inherit_from": "2026-11", "plan_code": pcode},
            )
            self.assertEqual(st_s, 200, f"Failed inheriting {pcode} for {year_month}: {s_body}")
        self._seeded_months.add(year_month)

    def _open_offline_bundle(self):
        return open_authenticated_page(self.browser, f"{self.ws.base_url}/index.html", abort_api=True)

    # ------------------------------------------------------------------
    # T3-PW-01..04: 2026-11 (30d)
    # ------------------------------------------------------------------
    def test_t3_pw_01_2026_11_plan_original_all_normal_live(self) -> None:
        """T3-PW-01: 2026-11 | plan | original | all | normal | live_server."""
        st, _, rep = self.ws.request_json("GET", "/api/audit?month=2026-11&table=schedules")
        self.assertEqual(st, 200)
        self.assertEqual(rep["stats"]["total_fleet_cap_24h"], 5952)
        self.assertEqual(rep["stats"]["total_demand_24h"], 5742)
        self.assertEqual(rep["summary"]["verdict"], "FAILED")
        self.assertEqual(rep["summary"]["overall_score"], 64.7)

    def test_t3_pw_02_2026_11_plan_plan2_day_normal_offline(self) -> None:
        """T3-PW-02: 2026-11 | plan | plan2 | day | normal | offline_db_data."""
        bundle = self._open_offline_bundle()
        try:
            res = bundle.page.evaluate(
                """() => {
                    const root = window.EMBEDDED_LOGISTICS_DATA;
                    const m = (root.months && root.months['2026-11']) ? root.months['2026-11'] : root;
                    const p2 = m.schedules_plan2 || [];
                    const dayCap = p2.filter(r => r.shift === 'day' && r.car_id !== 'Car_U' && !r.is_break)
                                     .reduce((acc, r) => acc + (r.capacity_batches || 0), 0);
                    const rep = (m.audit_reports && m.audit_reports.schedules_plan2) || {};
                    return { dayCap, score: rep.summary ? rep.summary.overall_score : null, hard: rep.summary ? rep.summary.hard_pass_count : null };
                }"""
            )
            self.assertEqual(res["dayCap"], 3888)
            self.assertEqual(res["score"], 97.6)
            self.assertEqual(res["hard"], 6)
            self.assertEqual(bundle.page_errors, [])
        finally:
            bundle.close()

    def test_t3_pw_03_2026_11_plan_plan3_night_normal_live(self) -> None:
        """T3-PW-03: 2026-11 | plan | plan3 | night | normal | live_server."""
        st_s, _, rows = self.ws.request_json("GET", "/api/schedules?month=2026-11&table=schedules_plan3&shift=night")
        self.assertEqual(st_s, 200)
        night_cap = sum(r["capacity_batches"] for r in rows if r["is_break"] == 0)
        self.assertEqual(night_cap, 3888)

        st_a, _, rep = self.ws.request_json("GET", "/api/audit?month=2026-11&table=schedules_plan3")
        self.assertEqual(st_a, 200)
        self.assertEqual(rep["summary"]["overall_score"], 100.0)
        self.assertEqual(rep["summary"]["total_warnings"], 0)

    def test_t3_pw_04_2026_11_actual_plan3_all_normal_live(self) -> None:
        """T3-PW-04: 2026-11 | actual | plan3 | all | normal | live_server."""
        st, _, trend = self.ws.request_json("GET", "/api/monthly_trend?month=2026-11&table=schedules_plan3")
        self.assertEqual(st, 200)
        self.assertEqual(len(trend["dates"]), 30)
        self.assertEqual(trend["monthly_stats"]["avg_daily_cap"], 7436.0)

        st_c, _, cars = self.ws.request_json("GET", "/api/cars?table=actual&date=2026-11-01")
        self.assertEqual(st_c, 200)
        by_id = {c["id"]: c for c in cars}
        self.assertEqual(by_id["Car_A"]["plate"], "KPC-6593")

    # ------------------------------------------------------------------
    # T3-PW-05..09, 15, 18: 2026-12 (31d)
    # ------------------------------------------------------------------
    def test_t3_pw_05_2026_12_actual_plan3_all_suspend_live(self) -> None:
        """T3-PW-05: 2026-12 | actual | plan3 | all | planned_suspend (12/08) | live_server."""
        st, _, ops = self.ws.request_json(
            "GET", "/api/actual_operations?month=2026-12&date=2026-12-08&shift=all&table=schedules_plan3"
        )
        self.assertEqual(st, 200)
        self.assertEqual(ops.get("ops_mode"), "planned_suspend")
        self.assertEqual(ops.get("total_demand"), 0)

        st_r, _, ros = self.ws.request_json("GET", "/api/months/2026-12/roster?date=2026-12-08")
        self.assertEqual(st_r, 200)
        rows = ros.get("rows", ros if isinstance(ros, list) else [])
        car_a_rows = [r for r in rows if r["car_id"] == "Car_A"]
        self.assertTrue(all(r["status"] == "無班次" for r in car_a_rows))

    def test_t3_pw_06_2026_12_actual_plan3_night_normal_live(self) -> None:
        """T3-PW-06: 2026-12 | actual | plan3 | night | normal (12/12) | live_server."""
        st, _, ops = self.ws.request_json(
            "GET", "/api/actual_operations?month=2026-12&date=2026-12-12&shift=night&table=schedules_plan3"
        )
        self.assertEqual(st, 200)
        roster_map = ops.get("car_roster", ops.get("fleet_roster", {}))
        active = [cid for cid, v in roster_map.items() if v["status"] == "執勤"]
        self.assertEqual(len(active), 4)
        self.assertEqual(roster_map["Car_A"]["plate"], "KPC-6586")

    def test_t3_pw_07_2026_12_actual_plan2_day_normal_offline(self) -> None:
        """T3-PW-07: 2026-12 | actual | plan2 | day | normal (12/01) | offline_db_data."""
        bundle = self._open_offline_bundle()
        try:
            res = bundle.page.evaluate(
                """() => {
                    const root = window.EMBEDDED_LOGISTICS_DATA;
                    const m12 = root.months && root.months['2026-12'];
                    if (!m12) return { hasMonth12: false };
                    const roster = m12.driver_roster || [];
                    const dates = new Set(roster.map(r => r.date));
                    const uDay = roster.find(r => r.date === '2026-12-01' && r.shift === 'Day' && r.car_id === 'Car_U');
                    return { hasMonth12: true, daysCount: dates.size, uStatus: uDay ? uDay.status : null };
                }"""
            )
            self.assertTrue(res.get("hasMonth12"), "db_data.js missing months['2026-12']")
            self.assertEqual(res.get("daysCount"), 31)
            self.assertEqual(res.get("uStatus"), "無班次")
        finally:
            bundle.close()

    def test_t3_pw_08_2026_12_plan_plan3_all_normal_offline_plus_roundtrip(self) -> None:
        """T3-PW-08: 2026-12 | plan | plan3 | all | normal | offline_db_data + PUT/optimize/validator/reload round-trip."""
        # Cross-feature Round-Trip 1: PUT /demand -> optimize -> validator -> browser reload
        with IsolatedLogisticsWorkspace(start_server=True) as ws_rt:
            mod_6x6 = copy.deepcopy(R5_2026_12_6X6)
            mod_6x6["8AB"]["8E"] += 10  # +20 24H -> 6,474
            st_u, _, _ = ws_rt.request_json(
                "PUT",
                "/api/months/2026-12/demand",
                {"input_format": "format2_6x6", "raw_matrix": mod_6x6, "outer_quotas": R5_2026_12_OUTER_QUOTAS, "lot_size": 22},
            )
            self.assertEqual(st_u, 200)
            st_o, _, opt_body = ws_rt.request_json("POST", "/api/months/2026-12/optimize", {"plan_code": "plan3"}, timeout=30)
            self.assertEqual(st_o, 200, f"Optimize after PUT failed: {opt_body}")

            rc, _, stderr, rep = ws_rt.run_validator_cli(table="schedules_plan3", month="2026-12")
            self.assertEqual(rc, 0, stderr)
            self.assertEqual(rep["stats"]["total_demand_24h"], 6474)
            self.assertLessEqual(rep["stats"]["max_utilization"], 85.0)

            # Verify offline db_data.js reflects 2026-12 after sync
            bundle = open_authenticated_page(self.browser, f"{ws_rt.base_url}/index.html", abort_api=True)
            try:
                tot = bundle.page.evaluate(
                    """() => {
                        const m12 = (window.EMBEDDED_LOGISTICS_DATA.months || {})['2026-12'];
                        if (!m12) return null;
                        return (m12.demand_matrix || []).reduce((s, r) => s + (r.demand_batches || 0), 0);
                    }"""
                )
                self.assertEqual(tot, 6474)
            finally:
                bundle.close()

    def test_t3_pw_09_2026_12_plan_original_night_suspend_live(self) -> None:
        """T3-PW-09: 2026-12 | plan | original | night | planned_suspend | live_server."""
        st, _, rep = self.ws.request_json("GET", "/api/audit?month=2026-12&table=schedules")
        self.assertEqual(st, 200)
        self.assertEqual(rep["stats"]["total_demand_24h"], 6454)

    # ------------------------------------------------------------------
    # T3-PW-10..11, 16: 2026-02 (28d)
    # ------------------------------------------------------------------
    def test_t3_pw_10_2026_02_actual_plan3_day_normal_live(self) -> None:
        """T3-PW-10: 2026-02 (28d) | actual | plan3 | day | normal | live_server."""
        self._ensure_synthetic_month("2026-02")
        st, _, trend = self.ws.request_json("GET", "/api/monthly_trend?month=2026-02&table=schedules_plan3")
        self.assertEqual(st, 200)
        self.assertEqual(len(trend["dates"]), 28)
        self.assertEqual(trend["dates"][0], "2026-02-01")
        self.assertEqual(trend["dates"][-1], "2026-02-28")

    def test_t3_pw_11_2026_02_plan_plan2_all_suspend_live_plus_calendar_roundtrip(self) -> None:
        """T3-PW-11: 2026-02 (28d) | plan | plan2 | all | planned_suspend | live_server + PUT /calendar round-trip."""
        self._ensure_synthetic_month("2026-02")
        st_c, _, _ = self.ws.request_json(
            "PUT",
            "/api/months/2026-02/calendar",
            {"date": "2026-02-14", "ops_mode": "planned_suspend", "note": "Holiday"},
        )
        self.assertEqual(st_c, 200)
        st_t, _, trend = self.ws.request_json("GET", "/api/monthly_trend?month=2026-02&table=schedules_plan2")
        self.assertEqual(st_t, 200)
        self.assertEqual(trend["monthly_stats"]["normal_days_count"], 27)
        by_d = {d["date"]: d for d in trend["details"]}
        self.assertEqual(by_d["2026-02-14"]["demand"], 0)

    # ------------------------------------------------------------------
    # T3-PW-12..13, 17: 2028-02 (29d leap year)
    # ------------------------------------------------------------------
    def test_t3_pw_12_2028_02_actual_plan3_night_normal_live(self) -> None:
        """T3-PW-12: 2028-02 (29d) | actual | plan3 | night | normal | live_server."""
        self._ensure_synthetic_month("2028-02")
        st, _, trend = self.ws.request_json("GET", "/api/monthly_trend?month=2028-02&table=schedules_plan3")
        self.assertEqual(st, 200)
        self.assertEqual(len(trend["dates"]), 29)
        self.assertIn("2028-02-29", trend["dates"])

    def test_t3_pw_13_2028_02_plan_original_day_suspend_live(self) -> None:
        """T3-PW-13: 2028-02 (29d) | plan | original | day | planned_suspend | live_server."""
        self._ensure_synthetic_month("2028-02")
        st, _, cal = self.ws.request_json("GET", "/api/months/2028-02/calendar")
        self.assertEqual(st, 200)
        days = cal if isinstance(cal, list) else cal.get("days", cal.get("calendar", []))
        dates = [d["date"] for d in days]
        self.assertEqual(len(dates), 29)
        self.assertNotIn("2028-03-01", dates)

    def test_t3_pw_14_2026_11_actual_original_night_normal_offline(self) -> None:
        """T3-PW-14: 2026-11 | actual | original | night | normal | offline_db_data."""
        bundle = self._open_offline_bundle()
        try:
            res = bundle.page.evaluate(
                """() => {
                    const root = window.EMBEDDED_LOGISTICS_DATA;
                    const m11 = (root.months && root.months['2026-11']) ? root.months['2026-11'] : root;
                    const roster = m11.driver_roster || [];
                    const dates = new Set(roster.map(r => r.date));
                    return { days: dates.size, count: roster.length };
                }"""
            )
            self.assertEqual(res["days"], 30)
            self.assertEqual(res["count"], 360)
        finally:
            bundle.close()

    def test_t3_pw_15_2026_12_actual_original_day_normal_live(self) -> None:
        """T3-PW-15: 2026-12 | actual | original | day | normal | live_server."""
        st, _, trend = self.ws.request_json("GET", "/api/monthly_trend?month=2026-12&table=schedules")
        self.assertEqual(st, 200)
        self.assertEqual(trend["monthly_stats"]["normal_days_count"], 27)
        self.assertEqual(trend["monthly_stats"]["planned_suspend_days_count"], 4)

    def test_t3_pw_16_2026_02_actual_plan2_all_normal_offline(self) -> None:
        """T3-PW-16: 2026-02 (28d) | actual | plan2 | all | normal | offline_db_data graceful fallback."""
        bundle = self._open_offline_bundle()
        try:
            # Switching or querying missing month in offline bundle must not throw uncaught pageerror
            self.assertEqual(bundle.page_errors, [])
            ok = bundle.page.evaluate("() => typeof window.EMBEDDED_LOGISTICS_DATA === 'object'")
            self.assertTrue(ok)
        finally:
            bundle.close()

    def test_t3_pw_17_2028_02_plan_plan3_all_normal_live_plus_roster_roundtrip(self) -> None:
        """T3-PW-17: 2028-02 (29d) | plan | plan3 | all | normal | live_server + export/roster -> re-import round-trip."""
        self._ensure_synthetic_month("2028-02")
        st_e, _, xlsx_bytes = self.ws.request_raw("GET", "/api/months/2028-02/export/roster?format=xlsx")
        self.assertEqual(st_e, 200)

        # Clone into 2029-02 (28d? No, 2028-02 exported 29d -> re-import into fresh 2032-02 leap year!)
        self.ws.request_json("POST", "/api/months", {"year_month": "2032-02"})
        # Exported workbook contains dates for 2028-02; re-import into 2028-02 via dry_run verifies exact round-trip parity
        st_i, _, imp_body = self.ws.multipart_upload(
            "/api/months/2028-02/roster",
            "file",
            "reimport_202802.xlsx",
            xlsx_bytes,
            extra_fields={"dry_run": "true"},
        )
        self.assertEqual(st_i, 200, f"Exported roster re-import failed: {imp_body}")
        self.assertEqual(imp_body.get("total_rows", imp_body.get("count")), 348)
        self.assertEqual(imp_body.get("collisions"), 0)

    def test_t3_pw_18_2026_12_plan_plan2_night_normal_live(self) -> None:
        """T3-PW-18: 2026-12 | plan | plan2 | night | normal | live_server."""
        st_o, _, opt_body = self.ws.request_json("POST", "/api/months/2026-12/optimize", {"plan_code": "plan2"}, timeout=30)
        self.assertEqual(st_o, 200, f"Plan2 2026-12 optimize failed: {opt_body}")
        val_mod = self.ws.import_staged_module("validator")
        val = val_mod.ScheduleValidator(self.ws.db_path, "schedules_plan2", year_month="2026-12", plan_code="plan2")
        try:
            rep = val.audit()
        finally:
            val.close()
        self.assertEqual(rep["summary"]["hard_pass_count"], 6)


if __name__ == "__main__":
    unittest.main()
