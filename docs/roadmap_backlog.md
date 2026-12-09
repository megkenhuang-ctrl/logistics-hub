# 專案開發待辦與里程碑藍圖（Roadmap & Backlog）

本文件為本專案與 AI 協作團隊的單一開發進度基準。凡完成項目並通過驗證後，須於 `commit` 前勾選 `[x]` 並註記對應 commit hash；若於對話完成評估定案，亦同步紀錄於此。

---

## 一、 已完成基準項目（Completed Baseline）

- [x] **廠區時刻表、24H 泳道與 Car A 全廠總覽狀態修復**（commit `91f1f66`）
- [x] **原方案物理運能剛性校準（5,952 批）與 30 天實際動態運能趨勢圖實作**（commit `0f66e34`）
- [x] **五階段閉環工作流程文件 `WORKFLOW.md` 與高階流程簡報生成**（commit `83dd125`、`50ac17c`）
- [x] **高階主管報告與演算法規格更新簡報存檔**（commit `5cd4ad2`）

---

## 二、 PR #1：AI 治理規範與專職 Skills 建置（`chore/agent-skills-governance`）

- [x] 新增專案常駐憲法與導航手冊 `AGENTS.md`
- [x] 新增 Skill 1：`.agents/skills/four-gate-logistics-review/SKILL.md`（跨廠物流四關架構審查）
- [x] 新增 Skill 2：`.agents/skills/logistics-auditor/SKILL.md`（獨立稽核員三道閘門與否決權）
- [x] 新增 Skill 3：`.agents/skills/logistics-ui-ux-designer/SKILL.md`（深色戰情室設計規範與前端模組化）
- [x] 新增待辦藍圖 `docs/roadmap_backlog.md` 並開立/合併 PR #1 至 `main`

---

## 三、 PR #2：多月份蜂巢式架構重構計畫（`feat/multi-month-hive-architecture`）

### M1 — 資料層月度化、基準遷移與實戰月建檔（資料架構師）
- [x] **先跑四關審查**：依 `four-gate-logistics-review` 鎖定多月份 SQLite Schema 與 REST API 契約（審查定案：docs/four_gate_review_pr2.md，commit 8dbf1b4）
- [x] 新增月度控制與擴充資料表：`monthly_plans`、`demand_raw_inputs`、`plan_schedules`、`daily_ops_calendar`、`audit_snapshots`，並為 `demand_matrix` 與 `driver_roster` 加上 `year_month` 索引；清理庫內過時 `schedules_test*` 暫存表 (commit 1373a5e)
- [x] 無損遷移既有 `2026-11` 資料（30 天 / 360 筆班表 / 5,742 批需求 / 原方案 5,952 批 / 方案三 100.0 分）至 `year_month = '2026-11'` (commit 1373a5e)
- [x] 建檔 `2026-12` 實戰月份（31 天）：寫入格式 2 單向委工原表（3,083 批 → 內廠往返 6,166 批＋嘉晶外廠 288 批＝ 6,454 批）、31 天司機班表（18 位司機與月度輪調車牌 `A:KPC-6586` 等），並於 `daily_ops_calendar` 將 `2026-12-07`～`2026-12-10` 標記為 `planned_suspend`（計畫暫停運送） (commit 1373a5e)
- [x] 升級 `actual_operations_engine.py` 支援 `year_month`、動態天數（28～31 天）、月度綁定車牌與正常日／計畫暫停日雙口徑趨勢計算 (commit 1373a5e)

### M2 — 三大月度匯入器、線上需求編輯儲存與求解引擎升級（後端與 OR 工程師）
- [x] 升級 `demand_importer.py`：自動偵測「格式 1（7×7 對稱）」與「格式 2（6×6 單向委工原表，自動合併 `8C+8D ➔ FAB8CD`＋往返對稱換算）」，保留可編輯之嘉晶外廠配額與 `lot size` 紀錄 (commit d64ada4)
- [x] 新增 `roster_importer.py`（支援橫向月曆矩陣與縱向明細表匯入，含撞車、24H 連班、連續出勤 $\ge 7$ 天一例一休檢核）與 `schedule_importer.py`（支援方案繼承複製、Excel 匯入與月度綁定） (commit d64ada4)
- [x] 升級 `server.py` 月度 REST API：`/api/months`、`/api/months/<ym>/demand`（含 `PUT` 線上編輯儲存與預檢試算）、`/roster`、`/schedule`、`/calendar`（切換計畫暫停運送日）、`/optimize`、`/export/roster` 動態 Excel/CSV/JSON 產出，以及既有端點全面支援 `?month=YYYY-MM` (commit d64ada4)
- [x] 升級動態重算管線（`dynamic_scheduler.py` / 求解器）：依當月 `demand_matrix` 真實重配走廊趟次與泊位時序並產生 `2026-12` 優化方案，通過 `validator.py` 與月度雙口徑稽核 (commit d64ada4)

### M3 — UX/UI 模組化改版與互動編輯體驗（UX/UI 設計師）
- [x] 拆分 `static/js/` 與 `static/css/` 模組，消除 `index.html` 與 `plans.html` 所有 `2026-11` / `30天` / `202611` 硬編碼殘留（`204fd33`）
- [x] 實作頂部全域月份上下文切換列（`YYYY-MM`＋`+ 新增月份`）與「月度總控台（Monthly Hub）」狀態看板（`204fd33`）
- [x] 實作「三步驟月度匯入精靈（Monthly Import Wizard）」與單日營運日曆狀態切換（正常／計畫暫停運送）（`204fd33`）
- [x] 實作「需求矩陣線上直接編輯與儲存 UI」（6×6 單向委工原表＋可編輯嘉晶外廠配額 / 7×7 對稱矩陣＋對稱連動鎖＋Dirty State 差額預標＋What-If 85% 紅線衝擊側欄＋儲存按鈕）（`204fd33`）
- [x] 升級動態運能趨勢圖與排班矩陣支援 28～31 天自動縮放、真實週末標示，並以灰藍半透明區塊＋「⏸️ 計畫暫停運送」呈現 `12/07～12/10`（`204fd33`）

### M4 — 獨立稽核員驗收與發行簽核（稽核員）
- [x] 執行 `2026-11` 基準回歸測試（確認 `schedules_plan3` 100.0 分 / 6/6 硬約束通過 / 實際營運日均 5,883.2 批 100% 吻合）（`204fd33`）
- [x] 執行 `2026-12` 端到端實測（確認 6,454 批、黃朝裕連七黃燈告警、`12/07～12/10` 計畫暫停區分與正常營運 27 天達標口徑）（`204fd33`）
- [x] 完成需求線上編輯 `PUT` 儲存重載實測、全專案零 `2026-11` 硬編碼掃描、`CHK-R01`～`CHK-R03` 安全檢查與瀏覽器 UI 實測（Tier 2 37/37、Tier 3 18/18、Tier 4 7/7）（`204fd33`）
- [x] 完成多月份前端連動修復、`/api/car_od_summary` 結構對齊、方案二/三收斂為「兩階段最佳化方案」、車輛客觀母港標示、`OD ➔ 路線` 文案統一、`plans.html` 休息列比對修正，以及 Agent 規範與 Skills 同步優化
- [x] 同步勾選本文件並準備合併 PR #2 至 `main`（已完成 `2026-11` / `2026-12` 稽核與回歸測試驗證，含方案 2 四關審查定案紀錄）

---

## 四、 未來待調因子與擴充 Backlog（Tunable Factors）

- [ ] **多月跨月 KPI 對比看板**：並排比較 3 個月以上之總需求趨勢、月均達標率、Car U 支援頻率與司機工時負荷均衡度
- [ ] **單日減量營運模式（`planned_reduced`）**：支援歲修半日或部分停線時按折數（如 50%）調整單日基準需求線
- [ ] **圖片版班表 OCR 輔助匯入**：針對截圖版排班表（如內含圖片之 `.xlsx`）提供結構化解析預檢與人工確認校對流程
- [ ] **指定月份離線單頁快照匯出**：一鍵打包單一 `YYYY-MM` 完整資料為可攜式離線檢視檔

---

## 五、 方案 2｜前後端徹底分離為雙工作區（`refactor/split-frontend-backend`，四關審查定案、暫緩實作）

> 審查文件：`docs/four_gate_review_split_workspace.md`（2026-12-05）。前置條件：PR #2 合併 `main`、打 tag `pre-split-baseline`。

- [x] P1：新增 `api_client.js` 集中化 42 處 `/api/` 呼叫（同源行為不變）
- [x] P2：`git mv` 搬遷至 `backend/`／`frontend/`；`sync_db_exports()` 改用 `EXPORT_DIR`；新增 `GET /api/reports/<name>`；快照移出 Git 追蹤
- [x] P3：後端改純 API（移除根目錄靜態代管）＋ `ALLOWED_ORIGINS` CORS 白名單＋寫入端點 Origin 檢查；保留 `SERVE_FRONTEND_DIR` 單埠相容模式
- [x] P4：E2E Harness 改雙程序；更新 `Dockerfile`／`docker-compose.yml`（api＋nginx web）／`啟動網站.bat`
- [x] P5：稽核閘門（`2026-11` 5,952 批／100.0 分／5,883.2 批、`2026-12` 6,454 批、Tier 1～4、跨源瀏覽器實測）
- [ ] 待調因子：遷出 Google Drive 後導入 Vite／TypeScript；以真實認證取代 `mock-token`；後端套件化與 Router 拆分

---

## 六、 營運現場 UI/UX 盲測與改版紀錄（`fix/ux-state-consistency`，2026-12-05～12-06）

- 依據：[盲測報告](ux_blind_test_report_2026-12.md)、[四關審查](four_gate_review_ux_overhaul.md)
- [x] **第一批（A1～A5、B5）**：統一稽核狀態（`待重新求解` 防矛盾）、日期預設與超載標籤來源標示、暫停日按鈕改唯讀切換＋確認防呆＋司機欄位隱藏、儲存自動求解與 Toast 回饋、第 2/5 頁同步與 `/api/fab_analysis` 陣列正規化、稽核報告連結動態帶入 `?month=YYYY-MM`（commits `feafc24`, `47fb740`, `c49202f`）
- [x] **第二批（B1～B4）**：左側導覽分「日常查詢／排程維護」並預設落地「今日與每日車班」、新增 `quick_search.js`（依司機／車牌／廠區時段查詢）、頂端未儲存／過期提示條與寫入確認防呆、匯入精靈中文化與 `.csv` 範本下載（commit `6f1567f`）
- [x] **第三批（異常指引與 P2 視覺修正）**：新增 `anomaly_hub.js`（首頁白話營運摘要＋稽核中心集中異常清單與點擊跳轉）、修復第 5 頁 KaTeX 公式渲染、移除 `**` Markdown 符號、1440px 表格寬度與膠囊標籤防折行
- [ ] **待決策／後續調優**：是否新增「維護模式」開關；真實登入權限驗證（目前 `/api/login` 仍為 `mock-token`）；異常清單超過 30 筆時的分類篩選或優先排序

---

## 七、 營運現場實機驗收與 `plans.html` 退場收斂計畫（2026-12-06 四關審查定案）

> 審查結論：`plans.html` 採**選項 A（退場整併進主戰情室）**，同步統一原基準跨頁口徑並修復 P0/P1/P2 實機盲測問題。

- [x] **P0｜統一 `2026-12` 原基準單一口徑**：對齊 `/api/reports/audit_report?month=2026-12` 與主戰情室「統計對比報表」的基準運能、超載數與評分（新增 `/api/plan_comparison` 與 `validator.py` `'original'` 回退）
- [x] **P0｜切月未存檔防呆**：全局切換月份前檢查需求矩陣 Dirty State，跳出確認視窗防止靜默清空修改（含 `beforeunload`）
- [x] **P0｜修復側欄擠壓破版**：修復視窗或分頁切換時 `<aside>` 撐滿寬度導致 `<main>` 被壓縮至 `32px` 的 CSS 版面缺陷
- [x] **P1｜`plans.html` 退場整併**：移除 `index.html`、`demand.html` 舊連結，統一導向主戰情室「統計對比報表／稽核報告」並移除 `frontend/plans.html`
- [x] **P1｜操作動線與視覺修正**：異常中心 `🔴 超載` 置頂與跳轉焦點、甘特圖凍結欄 `z-index` 修正（`20` vs `<header>` `40`）、匯入精靈補欄位說明與 `.csv`/`.xlsx` 標籤對齊
- [x] **P2｜術語清洗與資訊精簡**：替換 `driver_roster`、`Slack`、`Stage 1/2`、`Overloading`、`會診/互聯次數` 等非營運詞彙
- [x] **驗收門檻**：已完成 `validator.py`（`2026-11`／`2026-12`）、14/14 單元回歸、`/api/plan_comparison` 實測與 `1440px` 瀏覽器目視確認結案（commit `0dcaa8e`）

---

## 八、 參數化評估與動態 OR 演算法定版履歷（2026-12-06～12-09，定版 `baseline-20261209`）

> 評估結論：**兩者存在強互斥權衡（Trade-off）**——在 `2026-12`（6,454 批）與 5 部正班車（6,000 分鐘/24H）限制下，若將 `8AB～8S` 平均作業時間調升至 `25±2 分`，`U_max = 85%` 將超出工時天花板（`107.3%`，無可行解），必須同步放寬 `U_max` 至 `95%～100%` 或納入 `Car U` 支援。

- [x] **已實作**：於 `tab-demand`（運輸需求與求解）建立「⚙️ 求解參數設定」可收合設定卡（[solver_params.js](file:///g:/我的雲端硬碟/AI/Logistics/frontend/src/js/solver_params.js)），支援 `max_util_pct` (`65%～100%`)、`demand_scale_pct` (`60%～100%`)、`include_car_u`、`max_ops_stops_per_shift` (`18～25` 站，預設 `23`) 與 **7 大廠區獨立裝卸時間 (`dwell_by_fab`)**；`2026-12` 實測 `8S=45m / 8AB~8F=25m / 需求校正 90% / 紅線 100% / 僅 A～E / 站限 23` 通過 6/6 硬約束（`99.2 分`、8S 均停 `47.4m`、8AB~8F 均停 `26.3m`），`2026-11` 維持 `100.0 分` 無損回歸（commit `0dcaa8e`）
- [x] **已實作**：`[午休預載]` 與班末 `15m` 併入 `60m` 交接（`preload_break_mode`，每車每班釋出 `+30m`，硬上限 `570m ➔ 600m`、Stage 1B `575m`）；`2026-12` 實測 `100.0 分`（`6/6` 硬約束、24H 運能提升至 `7,104 批`、最高利用率降至 `92.5%`、平均等候降至 `92.1 分`）（commit `0dcaa8e`）
- [x] **已實作**：於「統計對比報表」新增可折疊之「🔎 最佳化求解逐階段明細（Stage 0 ➔ 1A ➔ 1B ➔ 2 ➔ 3）與關鍵指標追蹤」區塊（[stage_trace.js](file:///g:/我的雲端硬碟/AI/Logistics/frontend/src/js/stage_trace.js)、`GET /api/months/<ym>/stage_trace`）（commit `0dcaa8e`）
- [x] **已實作**：Stage 1B 跨車長短程均衡對調機制（Cross-Car Trip Swap）——於 [dynamic_scheduler.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py) Stage 1.5 後加入共端點移轉與三車環狀長短程對調 (`A->B->C->A`) 並補跑 `ΔZ₂` 填滿餘裕；`2026-11` 維持 `100.0 分`（`6/6` 硬約束、`9,792 批`），`2026-12` 維持 `100.0 分`（`6/6` 硬約束、`7,104 批`、`14/14` 整合測試通過）（commit `0dcaa8e`）
- [x] **已實作**：內廠 3 站三角小環車閉迴路（3-Stop Triangular Subtour `('tri', u, v, 48, 48, 48)`）——依四關審查定案實作於 [dynamic_scheduler.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py)，於 Stage 1A 跨區外派、Stage 1.5A（條件 B：`ΔZ₂` 填滿前常態等價合併）與 Stage 1.5B 優先將成對往返升級為 0 空駛三角小環車（僅限內廠 5 廠，嘉晶外廠維持直達、確保每站全卸滿足 2-Hop 紅線）；`2026-11`（`strict_loop=True`）重排產生日班 **4 趟** 3 站小環車並維持 `100.0 分`（`6/6`、`9,792 批`），`2026-12` 維持 `100.0 分`（`6/6`、`7,104 批`，`scale=60%` 低負載產生 **2 趟** 3 站小環車且平均等候降至 `88.9 分`）及 `14/14` 整合測試通過（commit `0dcaa8e`）
- [x] **已實作（2026-12-08）**：**檢核員（[validator.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/validator.py)）與 Skill／審查規則（[logistics-auditor](file:///g:/我的雲端硬碟/AI/Logistics/.agents/skills/logistics-auditor/SKILL.md)、[code_security_ui_review.md](file:///g:/我的雲端硬碟/AI/Logistics/.agent/rules/code_security_ui_review.md)）雙升級 ＋ [dynamic_scheduler.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py) 程式債清理**：新增 24H 真實待運指標（`real_avg_wait_mins`、跨午夜安全 `avg_ride_mins`、`total_lead_time_mins`、`weighted_max_gap_mins`、`fleet_blackout_mins`）、`CHK-R01` 同作用域重複函式與規避式年份寫法偵測；同步清除重複 `_try_triangular_merge_step`、跨班共用 `corridor_24h_count`、移除 `f"{2026}-{11:02d}"` 並修正 `小環 / 環廠` 模式標籤（commit `df0fab4`）
- [x] **已實作（2026-12-09）**：**Phase A＋B（24H 班距均勻分散＋交接錯峰 ＋ 低負載動態選廠 `24 批` 跨站滾動併載小環車 `tri24`）**——於 [dynamic_scheduler.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py) 實作比例相位分散、交接前錯峰、Stage 2 目標規劃旋轉互換搜尋、`_tri_graph_allowed` 動態路網檢核與 `tri24` `24 批` 雙段併載；實測（含 `strict_loop=True` 與 `6/6` 硬約束全過）：`2026-11 (100%)` 總分 `100.0`、真實總待運降至 `85.6 分`（`小環: 34 站`、`blackout=62m`），`2026-11 (60%)` 降至 `83.3 分`（`blackout=52m`、`8E→嘉晶創新` 最長班距降至 `391m`）；`2026-12 (80%)` 維持 `100.0 分`、總待運降至 `121.6 分`（`blackout=52m`），`2026-12 (60%)` 降至 `116.4 分`（`100.0 分`、`小環: 22 站`）；`14/14` 整合測試與 `CHK-R01/R02/R03` 全數通過（commit `2643a96`）
- [x] **已實作（2026-12-09）**：**Stage 1.5 專車 vs. 併載小環車統一競標與 Stage 2 量綱權重校正**——修正 `tri24` 原置於 `ΔZ₂` 之後遭工時上限擋住之缺陷，改於 Stage 1.5 同場競標並以真實需求比例動態配載（`12～24 批`，納入繞路在車懲罰與夜班對日班 `10x` 配對補強）；移除無預載時交接錯峰限制，並將 Stage 2 目標改為同量綱（`1.0*總待運 + 0.5*最長班距 + 0.5*全隊空窗 + 4.0*soft2`）；實測 `tri24` 雙段併載首站實際觸發 `2～12 站`（`環廠站 16～70`），`11 月 60%＋實測停靠 (23m/8S=35m)` 總待運降至 **`101.6 分`**（優於未改前 `110.2 分` 與原基準 `117.0 分`、`6/6` 硬約束）、`12 月 80%/60%` 維持 **`100.0 分`**（`120.4m` 降至 `112.9m`、`blackout 48m`）及 `14/14` 整合測試通過（commit `4c7d382`）
- [x] **已實作（2026-12-09）**：**跨走廊 `tri_od` 閉環、有向 OD 運能不變量與小走廊極端班距防護**——將 `_corridor_shift_cap` 升級為嚴格有向單邊運能統計 `_dir_shift_cap(f_from, f_to)` 並追蹤 `day_final_dir_caps`，杜絕單向 `tri_od` 虛計雙向運能導致的 `U > 85%` 超載；支援跨走廊 `tri_od` (`H->u->v->H`)、去除 `(c_u/24)` 低估並納入碎化成本對齊 Stage 2 量綱，於 Stage 2 加入 `0.15*worst_od_gap` 與 `soft_2` 快速鄰近交換搜尋；7 組情境（`11 月 100%/60%` 含 `15m`/`23-35m` 實測停靠與 `preload=True/False`、`12 月 80%/60%`）全數通過 `6/6` 硬性約束與單調降載（`11 月 15m`: `92.0 -> 87.1m`、`11 月實測停靠`: `108.8 -> 107.0m`、`8E→嘉晶創新` 最長班距 `787 -> 435m`、`8E→8F` `891 -> 479m`、`8CD→8S` `905 -> 412m`；`12 月`: `87.3 -> 86.4m`）；正式庫 `2026-12` 達 `99.4 分 / 6/6`（`2026-11` 基準 `100.0 分 / 6/6`）、`14/14` 測試與 `CHK-R01/R02/R03` 全過（commit `a0aef31`）
- [x] **已實作（2026-12-09）**：**有向 OD 目標規劃班距保護、真實碎化／空駛成本與跨版本回歸閘門（第一階段）**——依四關審查定案重構 [dynamic_scheduler.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py)：將 `corridor_24h_count` 全面替換為有向 `dir_24h_count[(o, d)]` 與 `shift_dir_counts`；移除全域 `n_e <= 3` 重複極端獎金與 `0.5/0.35*total_dem_all` 常數扣分，改於 Stage 1.5 以目標規劃軟上限 $G=480.0$ 分之正偏差變數 $d_{od}^+$ 減少量（權重 `0.025`）搭配四方向物理繞行延遲、`soft_2` 連班撞向風險與空駛段 (`dem==0`) 加權懲罰，解除 `tri_od_cnt < 2` 等寫死門檻，並於 `_optimize_shift_headways` 加入二階段下游餘裕回借與連續車隊連鎖遞推（chain nudge）消除全情境 `soft_1` 衝突；同步建立 [benchmark_regression.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/tests/benchmark_regression.py) 鎖定 7 組跨版本回歸否決線。實測 7/7 全過（`6/6` 硬約束、`soft_1 == 0`）：`11 月 100%/60% (15m)` 降至 `87.9 / 83.5 分`、`11 月 100%＋實測停靠` 降至 **`106.6 分`**（`100.0 分`）、`11 月 60%＋實測停靠` 從 `107.0` 回復至 **`101.6 分`**（`98.8 分`、全隊空窗 `64 分`、`8AB ➔ 8F` `61.5 分`、`8F ➔ 8CD` `67.1 分`）、`12 月 80%/60%` 達 `86.2 / 83.7 分`；正式庫 `2026-12` `plan2` `100.0 分`／`plan3` `97.0 分`（`6/6`、`117.4 分`）、`2026-11` 基準 `100.0 分`及 `14/14` 測試全過（commit `28a6aa8`）
- [x] **已實作（2026-12-09）**：**`soft_2 = 1.0` 定調＋移除 `_dir_soft2_friction`＋`rt ➔ tri_od` 增量改道＋`1.35 * 1440/n` 班距校正＋11 情境無副作用回歸閘門**——於 [dynamic_scheduler.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py) 移除 `_dir_soft2_friction` 固定摩擦常數與 `tri24` 對未服務 `u↔v` 路段之虛計登記，將 Stage 2 權重定調為 `W_SOFT2_GOAL = 1.0` 並納入 `0.004 * excess_gap_sum`；於 Stage 1.5 `_fill_delta_z2` 加入 `tri_od_ext` 增量改道機制與 `tri24` 淨效益閘門（僅於順帶去程獲益大於 `1.2x` 繞行罰則時併載），搭配 `GAP_PEAK_FACTOR = 1.35`（`G = 480.0`, `W_GAP_EXCESS = 0.015`）強化冷門走廊最長班距保護；於 `_optimize_shift_headways` 加入 `allow_multi_reserve / quick_borrow_fwd` 衝突補救通道而不擾動常規基準；同時為 `optimize_month()` 增設 `sync_exports=False` 避免測試污染快照並將 [benchmark_regression.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/tests/benchmark_regression.py) 擴充至含現場中位數（`25/40m`）之 11 情境嚴格回歸門檻。實測 **11/11 全數通過（`6/6` 硬約束、全常規情境 `soft_1 == 0`）**：`11 月 100%/60% (15m)` 達 `84.8 / 83.3 分`（`環廠 12 / 48 站`）、`11 月 60% (23/35m)` 降至 **`100.8 分`**（優於 `4c7d382` `101.6 分`，`環廠 15 / 小環 64 站`）、`11 月 60% (25/40m, 5 車)` 降至 **`103.0 分`**（超越 `4c7d382` `108.2 分` 與上版 `109.7 分`，`環廠 18 / 小環 58 站`）、`12 月 80%/60% (25/40m)` 達 `116.6 / 114.9 分`（`6/6`）；正式庫 `2026-12` `plan2` `100.0 分`／`plan3` `96.4 分`（`6/6`、`119.2 分`、`blackout 51m`）、`2026-11` 基準 `100.0 分`、`14/14` 整合測試與 `CHK-R01/R02/R03` 全數通過（commit `d256a20`）
- [x] **已實作（2026-12-09）**：**四關定案｜低負載減容安全緩衝（`convert_util_ratio`）、班別意識班距與日夜環廠均衡、單調鎖緊棘輪閘門及全 11 情境 `soft_1 == 0`**——依四關審查重構 [dynamic_scheduler.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py)：(1) 對 `tri24 / tri_od_ext` 減容轉換導入安全緩衝天花板 `convert_util_ratio = min(util_ratio, max(0.70, util_ratio - 0.08))`（`85%` 紅線時上限 `77.0%`）並補充 `c_hu_l < 48` 減半損耗懲罰與 `max(0, ...)` 計數修正，徹底解決 `60%` 低負載抽乾主幹走廊（`84.7%～85.0%`）問題；(2) `_od_marginal_benefit` 改採真實班別下界 `max(1.35*1440/n_24h, 720/n_shift)` 取代夜班 `1.5x` 經驗加乘，搭配跨班與單車環廠均衡係數（`0.75**k * 0.70`）及 `_order_trips_for_diversity` 孤立環廠均值展開；(3) Stage 2 採用正反交錯車隊座標搜尋＋需求加權超標偏差 `0.02 * (∑D·d^+/∑D)`，並設定 `CAR_U_START_OFFSET_MINS = 10` 消除 `FAB8E 07:35/19:35` `Car A vs Car U` 首站撞車；(4) [benchmark_regression.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/tests/benchmark_regression.py) 全面套用單調鎖緊棘輪門檻、`maxU <= 78.5%` 低負載緩衝不變量與全 11 情境 `soft_1 == 0`。實測 **11/11 全數通過（`6/6`、`soft_1 == 0` 全制霸）**：`11 月 100%/60% (15m)` 達 `79.4 / 77.4 分`（`maxU 76.7% / 67.2%`）、`11 月 100% (23/35m)` 重返歷史最佳 **`106.7 分`**（≤ `107.6`、`max_gap 251.3`）、`11 月 60% (23/35m)` 降至 **`99.1 分`**（`maxU 76.7%`、`8AB→8F 81.1 分 / 13 趟`、`8E→8F 512m`、`8E→嘉晶創新 421m`、`8S→8CD 380m`）、`11 月 100% (25/40m, 含 Car U)` 達 **`98.0 分 / s1=0`**（`日7/夜7` 環廠）、`11 月 60% (25/40m, 5 車)` 降至 **`100.5 分`**（`maxU 76.7%`）、`12 月 80%/60% (15m)` 達 `81.1 / 81.4 分`（`maxU 78.3% / 76.9%`）；正式庫 `2026-12` `plan2` `100.0 分`／`plan3` **`99.4 分`**（`6/6`、`soft_1 = 0`、`soft_2 = 1`、`121.7 分`、`maxU 92.5%`）、`2026-11` 基準 `100.0 分`、`14/14` 整合測試與 `CHK-R01/R02/R03` 全過（commit `42cabe2`）
- [x] **已實作（2026-12-09，Claude 接手）**：**Stage 2 多起點搜尋＋斷料走廊單趟搬移鄰域＋回歸閘門統一量測口徑**——四關審查結論：(1) 自洽性：`benchmark_regression.py` 以 `ROUND` 改寫暫存庫需求，正式求解／API 走 `demand_scale_pct`（`ceil`），兩口徑於 `11 月 60%` 相差達 `2.6 分`，且 `4c7d382` 基準值取自另一口徑，`1 分` 退步門檻失去鑑別力；(2) 現場：冷門走廊每班僅 1 趟時（如 `12 月 8E➔8F` `17:08／23:47`、`11 月 8S➔8CD` `10:47／21:51`），最長班距由趟次相位決定，`42cabe2` 之 Stage 2 需求加權超標項 `0.02*(ΣD·d⁺/ΣD)` 僅約 `0.1 分`，等同失效；(3) OR：Stage 2 為旋轉／互換局部搜尋，對目標權重高度敏感（單純調權重總待運 `±3 分` 漂移），故改採多起點（`STAGE2_GAP_PROFILES = (0.0, 0.25, 0.5)`，各起點於搜尋目標加入各走廊等權最長班距超標均值），並以同一選解準則（原目標＋`0.25×`最長班距 `>600 分` 等權均值）擇優，原目標起點恆為候選；非零權重起點另加「斷料走廊（`>600 分`）單趟搬移」鄰域；減容緩衝 `convert_util_ratio` 經查僅約束主幹走廊需求趟次，維持不變；(4) 閘門：[benchmark_regression.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/tests/benchmark_regression.py) 改經 `demand_scale_pct` 量測，總待運門檻改為 `min(4c7d382, 42cabe2, 本版)` 同口徑重測值 `+1.0 分`，並新增單一走廊最長班距門檻（本版 `+30 分`）。同口徑實測（`42cabe2 ➔ 本版`，11 情境皆不劣化）：`11 月 60% (23/35m)` `101.7 ➔ 98.3 分`（最長班距 `>480 分` 走廊 `8 ➔ 2` 條、最差 `582 ➔ 519 分`）、`11 月 100% (25/40m, Car U)` `98.0 ➔ 96.2 分`（最差 `933 ➔ 719 分`）、`12 月 80% (15m)` `81.1 ➔ 79.1 分`（最差 `793 ➔ 626 分`）、`11 月 100% (15m)` `79.4 ➔ 78.6 分`，其餘 7 情境持平；`11/11` 閘門、`14/14` 整合測試、`CHK-R01/R02/R03` 全過。代價：單方案求解時間約 `6 ➔ 24 秒`。殘留：`12 月 80% (25/40m)` `8E➔8F` 最長班距 `1041 分`、`11 月 100% (23/35m)` `8S➔8CD` `776 分` 仍待 Stage 1.5 相位感知改善（commits `ab6d63a`、`df5979b`；正式庫 `2026-12` 重算暨離線快照同步 `d0ec854`：`plan3` `98.2 分 / 6/6`、`s1=0 / s2=3`、`121.4 分`、`maxU 92.5%`，`2026-11` `published` `236` 站基準完整保留；已鎖定為定版基準 tag `baseline-20261209`）
- [ ] **待辦（第二階段四關審查完成、待確認動工）｜4 站以上長環廠路線擴充（`quad_od`）**：已完成 2026-12-09 四關審查——限內廠 $K_5$ 與 `8S↔嘉晶創新↔8E` 連通路網，採「`tri_od` 單站貪婪延伸（不窮舉 $O(N^4)$）」＋靜態 2-Hop $\le 24$ 批檢核（首站 $c_{hv}+c_{hw}\le 24$、中繼站留存 $\le 24$、總在載 $\le 48$），目標函數沿用 `eff_cost = c_quad + 0.5*empty_mins` 與 `soft_2` 撞向風險，確保不搶佔大走廊 `15～17` 趟次規模
- [x] **已校準（庫內歷史實證完成，若取碼頭刷卡明細可再微調）｜現場裝卸停靠時間統計校準**：已自 `schedules`（原方案 178 站，排除 `Car_U`）與 `2026-12` `monthly_plans` 取得各廠真實停靠分布——原方案中位數為 **`8AB～8F 廠 25 分`、`8S 廠 40 分`（專車 `50m`/環廠 `35～40m`）、`嘉晶（創新）20 分`、`嘉晶（篤行）17.5 分`**；確認 `2026-11 100%` 在 `85%` 紅線＋`25/40` 下已逾 5 車工時上限（須開 `Car U`：`98.8 分`、`6/6`），而 `11 月 60%`（`109.6 分`、`6/6`）及 `12 月 80%/60%`（`119.3 / 115.6 分`、`6/6`）皆可由常規 5 車收斂；留存 `23/35` 作為跨版本歷史比對線，並補入真實現場中位數 `25/40` 與實戰設定 `25/45` 作為驗證口徑
- [x] **已實作（2026-12-09）｜全專案規範、Skills 與核心規格書對齊清整（方案二）**：依 `AGENTS.md` 累計改版檢視原則，同步更新 `AGENTS.md`、`README.md`、[logistics-auditor](file:///g:/我的雲端硬碟/AI/Logistics/.agents/skills/logistics-auditor/SKILL.md)、[logistics-ui-ux-designer](file:///g:/我的雲端硬碟/AI/Logistics/.agents/skills/logistics-ui-ux-designer/SKILL.md)，重寫 [ALGORITHM_SPECIFICATION.md](file:///g:/我的雲端硬碟/AI/Logistics/ALGORITHM_SPECIFICATION.md)、[WORKFLOW.md](file:///g:/我的雲端硬碟/AI/Logistics/WORKFLOW.md)、[DEPLOYMENT_GUIDE.md](file:///g:/我的雲端硬碟/AI/Logistics/DEPLOYMENT_GUIDE.md)、[REVIEW_CHECKLIST.md](file:///g:/我的雲端硬碟/AI/Logistics/REVIEW_CHECKLIST.md) 對齊 `baseline-20261209` 多月份蜂巢與雙維度閘門現況，並修正本藍圖重複章節編號（commit `2c0a735`）
- [x] **已實作（2026-12-09）｜GitHub Pages CI 部署與離線靜態稽核報告雙模路由**：新增 [pages.yml](file:///g:/我的雲端硬碟/AI/Logistics/.github/workflows/pages.yml) 於推送 `main` 時執行 `14/14` M1 整合測試與 `2026-11 / 2026-12`（`plan3`、`original`）四份靜態稽核報告產製，並組裝 `./frontend`＋`./reports/*.html`＋`.nojekyll` 自動部署至 GitHub Pages；同步於 [month_context.js](file:///g:/我的雲端硬碟/AI/Logistics/frontend/src/js/month_context.js) 加入 `data-report-kind` 與 `state.offlineMode` 動態分流（離線轉向 `./reports/audit_report_<YYYYMM>.html` 與 `audit_report_original_<YYYYMM>.html`，連線保留 `/api/reports/*`），實測 `14/14` 整合測試、`2026-11`（`100.0 分 / 6/6`）與 `2026-12 --strict-loop`（`98.2 分 / 6/6`）及 `node --check` 全數通過（commit `385f1b3`）
