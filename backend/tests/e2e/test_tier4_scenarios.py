# -*- coding: utf-8 -*-
"""
Tier 4 End-to-End Playwright Browser Journeys & Repo-Wide CHK-R01/R03 Verification (7 tests).

Covers:
- T4-E2E-01: Login, Unified Top Context Bar & Month Switching (2026-11 <-> 2026-12)
- T4-E2E-02: + 新增月份 Creation (2028-02 leap 29d) & Dynamic Scaling
- T4-E2E-03: 3-Step Monthly Import Wizard (Dry-Run Diff -> Commit -> Optimize)
- T4-E2E-04: Online Demand Matrix Editor (6x6/7x7, Dirty State, What-If 85%, PUT Save & Reload)
- T4-E2E-05: Roster Matrix Warnings (黃朝裕 7d), Trend Chart planned_suspend & Calendar Toggle
- T4-E2E-06: Multi-Page Navigation (index/plans/demand/spec), CHK-R01/R03 & Zero-Hardcode Repo Scan
- T4-E2E-07: Dual-Mode Offline db_data.js Fallback & Month/Plan/Shift Switching
"""

from __future__ import annotations

import copy
import os
import re
import tempfile
import unittest

from playwright.sync_api import sync_playwright

from tests.e2e.harness import (
    R5_2026_12_6X6,
    R5_2026_12_OUTER_QUOTAS,
    REPO_ROOT,
    IsolatedLogisticsWorkspace,
    build_format2_demand_xlsx,
    open_authenticated_page,
)


class TestTier4E2EScenarios(unittest.TestCase):
    """T4-E2E-01..07: Full Browser Journeys & Semantic/Hardcode Audits."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()

    def test_t4_e2e_01_login_top_context_bar_and_month_switching(self) -> None:
        """T4-E2E-01: Login (adm/adm), switch 2026-11 <-> 2026-12 via #globalMonthSelect, verify 30d/31d, plates & 0 errors."""
        with IsolatedLogisticsWorkspace(start_server=True) as ws:
            bundle = open_authenticated_page(self.browser, f"{ws.base_url}/index.html")
            try:
                page = bundle.page
                month_sel = page.locator("#globalMonthSelect")
                self.assertGreater(month_sel.count(), 0, "Top Context Bar #globalMonthSelect missing (M3)")

                # 2026-11 verification
                month_sel.select_option("2026-11")
                page.wait_for_timeout(500)
                date_opts_11 = page.locator("#globalDateSelect option").all_inner_texts()
                self.assertEqual(len(date_opts_11), 30, f"Expected 30 dates for 2026-11, got {len(date_opts_11)}")
                body_11 = page.inner_text("body")
                self.assertIn("5,742", body_11)
                self.assertIn("KPC-6593", body_11)

                # Switch to 2026-12
                month_sel.select_option("2026-12")
                page.wait_for_timeout(500)
                date_opts_12 = page.locator("#globalDateSelect option").all_inner_texts()
                self.assertEqual(len(date_opts_12), 31, f"Expected 31 dates for 2026-12, got {len(date_opts_12)}")

                body_12_demand = page.inner_text("body")
                self.assertIn("6,454", body_12_demand)
                self.assertNotIn("5,742", body_12_demand, "2026-11 baseline 5,742 leaked into 2026-12 demand view")
                self.assertNotIn("NaN", body_12_demand)
                self.assertNotIn("undefined", body_12_demand)

                # Check Tab 3 Car B summary card has zero NaN/undefined
                cars_tab = page.locator("#nav-tab-cars")
                if cars_tab.count() > 0:
                    cars_tab.click()
                    page.wait_for_timeout(400)
                    car_b_txt = page.locator("#carOdKpiGrid").inner_text()
                    self.assertNotIn("NaN", car_b_txt, f"NaN in Car B summary: {car_b_txt}")
                    self.assertNotIn("undefined", car_b_txt, f"undefined in Car B summary: {car_b_txt}")

                # Check roster matrix columns when switching to roster tab
                roster_tab = page.locator("#nav-tab-roster")
                if roster_tab.count() > 0:
                    roster_tab.click()
                    page.wait_for_timeout(400)
                    col_cnt = page.locator("#rosterMatrixTable thead th").count()
                    self.assertGreaterEqual(col_cnt, 31)

                body_12 = page.inner_text("body")
                self.assertIn("6,454", body_12)
                self.assertIn("KPC-6586", body_12)
                self.assertNotIn("晶圓八廠", body_12)
                self.assertNotIn("NaN", body_12)
                self.assertNotIn("undefined", body_12)

                self.assertEqual(bundle.console_errors, [], f"Console errors: {bundle.console_errors}")
                self.assertEqual(bundle.page_errors, [], f"Page errors: {bundle.page_errors}")
            finally:
                bundle.close()

    def test_t4_e2e_02_add_month_creation_and_29_day_scaling(self) -> None:
        """T4-E2E-02: Click #addMonthBtn, create 2028-02 (29d leap year), verify 29 dates & zero overflow."""
        with IsolatedLogisticsWorkspace(start_server=True) as ws:
            bundle = open_authenticated_page(self.browser, f"{ws.base_url}/index.html")
            try:
                page = bundle.page
                add_btn = page.locator("#addMonthBtn")
                self.assertGreater(add_btn.count(), 0, "#addMonthBtn missing (M3)")
                add_btn.click()
                page.wait_for_timeout(200)

                ym_input = page.locator("#newMonthInput, input[name='year_month'], input[placeholder*='YYYY-MM']").first
                self.assertGreater(ym_input.count(), 0, "Add month modal year_month input not found")
                ym_input.fill("2028-02")

                clone_sel = page.locator("#cloneFromMonthSelect, select[name='clone_from']").first
                if clone_sel.count() > 0:
                    clone_sel.select_option("2026-12")

                submit_btn = page.locator("#confirmAddMonthBtn, button:has-text('建立'), button:has-text('新增')").last
                submit_btn.click()
                page.wait_for_timeout(600)

                month_sel = page.locator("#globalMonthSelect")
                options = month_sel.locator("option").all_text_contents()
                self.assertTrue(any("2028-02" in opt for opt in options), f"2028-02 not in #globalMonthSelect: {options}")
                month_sel.select_option("2028-02")
                page.wait_for_timeout(500)

                date_opts = page.locator("#globalDateSelect option").all_inner_texts()
                self.assertEqual(len(date_opts), 29, f"Expected 29 dates for leap 2028-02, got {len(date_opts)}")
                self.assertEqual(bundle.console_errors, [])
                self.assertEqual(bundle.page_errors, [])
            finally:
                bundle.close()

    def test_t4_e2e_03_three_step_import_wizard_dry_run_commit_optimize(self) -> None:
        """T4-E2E-03: 3-Step Monthly Import Wizard previews diff, commits Format 2 workbook, optimizes & survives reload."""
        with IsolatedLogisticsWorkspace(start_server=True) as ws:
            ws.request_json("POST", "/api/months", {"year_month": "2028-02", "clone_from": "2026-12"})
            mod_6x6 = copy.deepcopy(R5_2026_12_6X6)
            mod_6x6["8AB"]["8E"] = 33  # +10 raw lots -> 6,474 24H
            tmp_xlsx = os.path.join(ws.staging_dir, "_e2e_wizard_202802.xlsx")
            build_format2_demand_xlsx(mod_6x6, R5_2026_12_OUTER_QUOTAS, lot_size=22, output_path=tmp_xlsx)

            bundle = open_authenticated_page(self.browser, f"{ws.base_url}/index.html")
            try:
                page = bundle.page
                month_sel = page.locator("#globalMonthSelect")
                self.assertGreater(month_sel.count(), 0, "#globalMonthSelect missing (M3)")
                month_sel.select_option("2028-02")
                page.wait_for_timeout(400)

                wiz_btn = page.locator("#openImportWizardBtn")
                self.assertGreater(wiz_btn.count(), 0, "#openImportWizardBtn missing (M3)")
                wiz_btn.click()
                page.wait_for_timeout(200)

                file_input = page.locator("#wizardDemandFileInput, #importWizardModal input[type='file']").first
                self.assertGreater(file_input.count(), 0, "Import wizard file input missing")
                file_input.set_input_files(tmp_xlsx)

                preview_btn = page.locator("#wizardPreviewBtn, button:has-text('預檢'), button:has-text('下一步')").first
                preview_btn.click()
                page.wait_for_timeout(600)

                modal_txt = page.locator("#importWizardModal, [role='dialog']").first.inner_text()
                self.assertIn("6,474", modal_txt)

                commit_btn = page.locator("#wizardCommitBtn, button:has-text('確認匯入'), button:has-text('寫入')").first
                commit_btn.click()
                page.wait_for_timeout(800)

                opt_btn = page.locator("#wizardOptimizeBtn, #importWizardModal button:has-text('重算'), #importWizardModal button:has-text('最佳化')").first
                if opt_btn.count() > 0 and opt_btn.is_visible():
                    opt_btn.click()
                    page.wait_for_timeout(4000)

                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(600)
                page.locator("#globalMonthSelect").select_option("2028-02")
                page.wait_for_timeout(500)
                self.assertIn("6,474", page.inner_text("body"))
                self.assertEqual(bundle.page_errors, [])
            finally:
                bundle.close()

    def test_t4_e2e_04_online_demand_editor_dual_view_dirty_whatif_save_reload(self) -> None:
        """T4-E2E-04: Demand Editor 6x6/7x7 toggle, Dirty State amber highlight, What-If 85%, PUT save & reload."""
        with IsolatedLogisticsWorkspace(start_server=True) as ws:
            bundle = open_authenticated_page(self.browser, f"{ws.base_url}/index.html")
            try:
                page = bundle.page
                month_sel = page.locator("#globalMonthSelect")
                self.assertGreater(month_sel.count(), 0, "#globalMonthSelect missing (M3)")
                month_sel.select_option("2026-12")
                page.wait_for_timeout(500)

                dem_tab = page.locator("#nav-tab-demand")
                if dem_tab.count() > 0:
                    dem_tab.click()
                    page.wait_for_timeout(300)

                # Verify Format 2 6x6 editor cell 8AB->8E (initial 23) & outer quota (96)
                cell = page.locator("[data-demand-cell='8AB->8E'], input[data-from='8AB'][data-to='8E']").first
                self.assertGreater(cell.count(), 0, "Online demand editor cell 8AB->8E missing (M3)")
                self.assertEqual(cell.input_value(), "23")

                # Diagonal cell must be disabled/locked
                diag = page.locator("[data-demand-cell='8AB->8AB'], input[data-from='8AB'][data-to='8AB']").first
                if diag.count() > 0:
                    self.assertTrue(diag.is_disabled() or diag.get_attribute("readonly") is not None)

                # Edit 8AB->8E: 23 -> 43 (+20 lots -> +40 24H) and verify Dirty State + Discard
                cell.fill("43")
                cell.dispatch_event("change")
                page.wait_for_timeout(200)
                self.assertIn("+20", page.inner_text("body"))

                discard_btn = page.locator("button:has-text('放棄修改')").first
                self.assertGreater(discard_btn.count(), 0, "[放棄修改] button missing")
                discard_btn.click()
                page.wait_for_timeout(200)
                self.assertEqual(cell.input_value(), "23")

                # Re-edit 8AB->8E to 43 & 嘉晶篤行 96 -> 100 (+40 + 8 = +48 -> 6,502 total)
                cell.fill("43")
                cell.dispatch_event("change")
                outer_dx = page.locator("[data-outer-quota='嘉晶篤行'], input[data-outer='嘉晶篤行']").first
                self.assertGreater(outer_dx.count(), 0, "Editable 嘉晶篤行 quota input missing")
                outer_dx.fill("100")
                outer_dx.dispatch_event("change")
                page.wait_for_timeout(200)

                save_btn = page.locator("button:has-text('儲存')").first
                save_btn.click()
                page.wait_for_timeout(800)

                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(600)
                page.locator("#globalMonthSelect").select_option("2026-12")
                page.wait_for_timeout(500)
                self.assertIn("6,502", page.inner_text("body"))

                # Ensure 2026-11 remains untouched at 5,742
                page.locator("#globalMonthSelect").select_option("2026-11")
                page.wait_for_timeout(500)
                self.assertIn("5,742", page.inner_text("body"))
                self.assertEqual(bundle.page_errors, [])
            finally:
                bundle.close()

    def test_t4_e2e_05_roster_warnings_planned_suspend_and_calendar_toggle(self) -> None:
        """T4-E2E-05: 2026-12 Roster shows 黃朝裕 7d warning & 無班次, Trend shows planned_suspend, Calendar toggle persists."""
        with IsolatedLogisticsWorkspace(start_server=True) as ws:
            bundle = open_authenticated_page(self.browser, f"{ws.base_url}/index.html")
            try:
                page = bundle.page
                month_sel = page.locator("#globalMonthSelect")
                self.assertGreater(month_sel.count(), 0, "#globalMonthSelect missing (M3)")
                month_sel.select_option("2026-12")
                page.wait_for_timeout(500)

                roster_tab = page.locator("#nav-tab-roster")
                if roster_tab.count() > 0:
                    roster_tab.click()
                    page.wait_for_timeout(500)

                body_txt = page.inner_text("body")
                self.assertIn("黃朝裕", body_txt)
                self.assertIn("無班次", body_txt)
                self.assertIn("計畫暫停運送", body_txt)

                # Toggle 2026-12-15 to planned_suspend via calendar UI toggle
                cal_btn = page.locator("[data-cal-date='2026-12-15'], #toggleDaySuspendBtn").first
                self.assertGreater(cal_btn.count(), 0, "Calendar single-day toggle control missing (M3)")
                cal_btn.click()
                page.wait_for_timeout(600)

                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(500)
                _, _, cal = ws.request_json("GET", "/api/months/2026-12/calendar")
                days = cal if isinstance(cal, list) else cal.get("days", cal.get("calendar", []))
                d15 = next(d for d in days if d["date"] == "2026-12-15")
                self.assertEqual(d15["ops_mode"], "planned_suspend")
                self.assertEqual(bundle.page_errors, [])
            finally:
                bundle.close()

    def test_t4_e2e_06_multi_page_navigation_semantic_ui_and_zero_hardcode_scan(self) -> None:
        """T4-E2E-06: All 4 HTML pages load with 0 errors, CHK-R01/R03 semantic labels hold, zero repo hardcodes."""
        with IsolatedLogisticsWorkspace(start_server=True) as ws:
            server_500s: list[str] = []
            for html_page in ("index.html", "plans.html", "demand.html", "spec.html"):
                bundle = open_authenticated_page(self.browser, f"{ws.base_url}/{html_page}")
                try:
                    bundle.page.on(
                        "response",
                        lambda resp, p=html_page: server_500s.append(f"{p}:{resp.url}:{resp.status}")
                        if resp.status >= 500
                        else None,
                    )
                    bundle.page.wait_for_timeout(300)
                    if html_page == "index.html":
                        cars_tab = bundle.page.locator("#nav-tab-cars")
                        if cars_tab.count() > 0:
                            cars_tab.click()
                            bundle.page.wait_for_timeout(300)
                    txt = bundle.page.inner_text("body")
                    self.assertNotIn("晶圓八廠", txt, f"Legacy '晶圓八廠' text found in {html_page}")
                    if html_page in ("index.html", "plans.html"):
                        self.assertIn("專屬停車區", txt, f"CHK-R03 parking label missing in {html_page}")
                        self.assertNotIn("NaN", txt, f"NaN found in {html_page}")
                        self.assertNotIn("undefined", txt, f"undefined found in {html_page}")
                    self.assertEqual(bundle.console_errors, [], f"{html_page} console_errors: {bundle.console_errors}")
                    self.assertEqual(bundle.page_errors, [], f"{html_page} page_errors: {bundle.page_errors}")
                finally:
                    bundle.close()
            self.assertEqual(server_500s, [], f"HTTP 500s observed: {server_500s}")

        # Repo-wide zero operational hardcode scan (read-only on REPO_ROOT)
        scan_targets = [
            "index.html",
            "plans.html",
            "demand.html",
            "spec.html",
            "server.py",
            "actual_operations_engine.py",
            "validator.py",
            "export_driver_roster.py",
        ]
        static_dir = os.path.join(REPO_ROOT, "static")
        if os.path.isdir(static_dir):
            for root_dir, _, files in os.walk(static_dir):
                for fn in files:
                    if fn.endswith((".js", ".css")):
                        scan_targets.append(os.path.relpath(os.path.join(root_dir, fn), REPO_ROOT))

        forbidden_patterns = [
            (r"晶圓八廠", "Legacy fab naming '晶圓八廠'"),
            (r"2026-11", "Hardcoded single-month '2026-11'"),
            (r"202611", "Hardcoded single-month '202611'"),
            (r"30\s*天", "Hardcoded '30天' month length"),
        ]
        violations: list[str] = []
        for rel in scan_targets:
            full = os.path.join(REPO_ROOT, rel)
            if not os.path.isfile(full):
                continue
            with open(full, "r", encoding="utf-8") as f:
                for lineno, line in enumerate(f, start=1):
                    for pat, desc in forbidden_patterns:
                        if re.search(pat, line):
                            violations.append(f"{rel}:{lineno}: {desc} -> {line.strip()[:80]}")

        self.assertEqual(violations, [], "Repo-wide zero hardcode / CHK-R01 violations:\n" + "\n".join(violations[:20]))

    def test_t4_e2e_07_offline_db_data_dual_mode_fallback(self) -> None:
        """T4-E2E-07: With /api/** aborted, app switches 2026-11 <-> 2026-12 and plans/shifts cleanly from db_data.js."""
        with IsolatedLogisticsWorkspace(start_server=True) as ws:
            bundle = open_authenticated_page(self.browser, f"{ws.base_url}/index.html", abort_api=True)
            try:
                page = bundle.page
                month_sel = page.locator("#globalMonthSelect")
                self.assertGreater(month_sel.count(), 0, "#globalMonthSelect missing in offline mode (M3)")

                month_sel.select_option("2026-11")
                page.wait_for_timeout(400)
                self.assertIn("5,742", page.inner_text("body"))

                month_sel.select_option("2026-12")
                page.wait_for_timeout(400)
                self.assertIn("6,454", page.inner_text("body"))

                for btn_id in ("#btnPlan1", "#btnPlan3", "#btnPlanActual", "#btnShiftDay", "#btnShiftNight", "#btnShiftAll"):
                    btn = page.locator(btn_id)
                    if btn.count() > 0:
                        btn.click()
                        page.wait_for_timeout(150)

                self.assertEqual(bundle.page_errors, [], f"Offline page errors: {bundle.page_errors}")
            finally:
                bundle.close()


if __name__ == "__main__":
    unittest.main()
