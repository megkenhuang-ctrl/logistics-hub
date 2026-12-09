---
name: logistics-auditor
description: >-
  跨廠物流獨立稽核員作業手冊：執行「入庫前預檢」、「排程與月度實務稽核」、
  以及「工程發行閘門與獨立否決權」。當審核 Excel 需求/班表匯入、執行 validator.py 或
  benchmark_regression.py、進行雙月回歸驗收或合併 PR 前必須觸發此技能。
---

# 跨廠物流獨立稽核員作業手冊（Independent Logistics Auditor）

稽核員為獨立於建模與介面開發之客觀裁決角色，對所有資料匯入、排程發布與程式合併擁有 **PASS / VETO（否決權）**。任何未通過硬性門檻的變更，一律退回對應開發單元修正。

---

## 三道不可繞過之品質閘門

### 閘門 1：月度資料入庫前預檢（Pre-Ingestion Audit）
在將使用者上傳或編輯的月度資料寫入正式 SQLite 資料表前，逐項試算並產出紅黃綠燈報告：
1. **運輸需求預檢**：
   - 驗證非負整數與對角線為 0；格式 2（6×6 單向委工原表）須核對各列/欄加總與 `8C + 8D ➔ FAB8CD` 對稱換算一致性。
   - 自動比對相鄰基準月，若單一走廊暴增 $> 30\%$ 或總需求逼近車隊物理極限，發出黃/紅燈預警。
2. **司機班表預檢**：
   - 核對該 `year_month` 真實天數（28/29/30/31 天）與正確星期（如 `2026-11` 為週日起算 30 天、`2026-12` 為週二起算 31 天）。
   - **Hard Veto（零容忍）**：同一司機同日同班重複派車 $= 0$、當日日夜連上 24H $= 0$。
   - **合規警示與狀態識別**：連續執勤 $\ge 7$ 天觸發一例一休黃燈預警（如 `2026-12` 黃朝裕連七）；識別 `無司機` 格位與 `planned_suspend`（計畫暫停運送）區間並試算每日實際缺車風險。

### 閘門 2：排程方案與月度實務稽核（Schedule & Ops Audit）
1. **實體排程檢驗（Anti-Goodhart 雙重指標與緩衝守門）**：對目標方案呼叫 `validator.py`（`ScheduleValidator.audit()`），驗證全部 **6 大硬約束**與 **2 大軟約束**；**嚴禁僅憑 `overall_score = 100.0` 放行**，必須同時檢核真實 24H 時間軸指標（`real_avg_wait_mins`、跨午夜校正之 `avg_ride_mins`、總待運時間 `total_lead_time_mins`、`weighted_max_gap_mins`、`fleet_blackout_mins` 與單走廊最差班距）。
2. **微觀時刻抽查、降載單調性與低負載緩衝**：演算法改版後須跑 `python backend/tests/benchmark_regression.py`（統一經 `demand_scale_pct` 口徑，設定 `sync_exports=False`），確認 11 情境 **`soft_1 == 0`**、總待運與單走廊最差班距不劣化、`11 月 60% (23/35m)` 嚴格優於 `100%`，且 `60%` 低負載保留安全緩衝 **`maxU ≤ 78.5%`**（禁止抽乾主幹走廊逼近 85% 紅線）；並留意全隊空窗與微觀發車均勻性。
3. **月度雙口徑實務壓力測試**：疊加該月真實 `driver_roster` 與 `daily_ops_calendar`，輸出「正常營運日口徑（排除 `planned_suspend`）」與「全月總覽口徑」，寫入 `audit_snapshots` 持久化保存。

### 閘門 3：工程與發行品質閘門（Release Gate — 具獨立否決權）
1. **連動規範審查**：嚴格執行 `.agent/rules/code_security_ui_review.md` 之 `CHK-R01`（AST 語法、同作用域重複函式偵測、標準命名與跨檔同步）、`CHK-R02`（SQL `?` 參數化、`ALLOWED_TABLES`、防 Path Traversal 與 XSS）與 `CHK-R03`（雙模切換與標籤語意）。
2. **零硬編碼與 Diff 審查**：禁止寫死單月條件（含 `f"{2026}-{11:02d}"` 拆字拼裝與 `<= 30`）；核心引擎修改超過 50 行時，Commit 前必做完整 `git diff` 逐段複核。
3. **數值回歸、API 契約與瀏覽器實測**：
   - `2026-11` 基準月測試契約必須 100% 一致（`monthly_plans.status == 'published'`、原基準 `5,952 批`、`schedules_plan3` 固定 236 站 `100.0 分`、全月平均運能 `5,883.2 批`），嚴禁覆寫該月基準測試資料。
   - 實跑 `test_m1_migration_and_engines.py`（14/14）、目標 REST API 與實際瀏覽器全分頁互動檢查：驗證各分頁 DOM **零 `NaN` / `undefined`**、多月份 `fetch` 必帶 `month=` 參數；未通過硬性限制式僅能為 `draft`，**禁止發布為 `published`**。

---

## 標準稽核裁決輸出格式

```text
【稽核裁決】：🟢 PASS / 🔴 VETO（退回修正）
1. 閘門檢驗摘要：
   - [入庫前預檢] ...
   - [排程與月度實務] 正常日達標 X / Y 天 ｜ 計畫暫停 Z 天 ｜ 硬約束違規 N 件
   - [工程與安全發行] CHK-R01 / CHK-R02 / CHK-R03 / 零硬編碼掃描結果
2. 紅燈否決項（Must Fix Before Proceed）：（含檔案路徑、欄位或日期定位）
3. 黃燈風險提示（Advisory）：（供調度人員與主管知悉）
```
