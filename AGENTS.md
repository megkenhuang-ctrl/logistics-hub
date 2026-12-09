# AGENTS.md — 半導體廠區跨廠物流排程系統開發規範與 AI 導航手冊

本文件適用於所有在本專案協助開發的 AI Coding Agent（預設單一代理依職能規範執行；僅在大型跨層重構時按需啟用子代理或 `/teamwork`）。

## 一、核心強制規範

* **四關架構與模型審查閘門**：
  **凡涉及新增排程規則、演算法改版、資料表 Schema 變更或跨月架構重構，寫程式前必先依 `.agents/skills/four-gate-logistics-review/SKILL.md` 執行四關審查並確認。**
* **多月份蜂巢式資料契約（`YYYY-MM` Monthly Cell Contract）**：
  - 核心資料表以 `year_month` 隔離（`monthly_plans`、`demand_matrix`、`demand_raw_inputs`、`driver_roster`、`plan_schedules`、`daily_ops_calendar`、`audit_snapshots`），搭配靜態主檔 `cars` 與 `fabs`。
  - 黃金基準月為 `2026-11`（30 天，24H 需求 5,742 批）；新月實戰為 `2026-12`（31 天，格式 2 單向委工 3,083 批 → 內廠往返 6,166 批＋可編輯嘉晶外廠 288 批＝ 6,454 批，`12/07～12/10` 為 `planned_suspend` 計畫暫停運送）。
  - 嚴禁寫死單月日期（如 `2026-11`）或固定 `30 天` 迴圈；車牌須隨月份班表動態綁定。
* **不可妥協之物理與營運紅線**：
  - 車廂裝載上限為 4 籠車 × 12 儲位 = **48 批**；環廠巡迴下游 2-Hop 到站卸貨後在途留存量須 $\le 24$ 批（保底保留 24 批淨空間）。
  - 22 條需求走廊 24H 利用率須 $\le 85.0\%$（低負載 60% 下減容操作須預留緩衝 `convert_util_ratio`，回歸測試鎖定 `maxU ≤ 78.5%`），且每 12H 班別至少服務 1 趟；物理行車時間（5/10/15 分鐘）與裝卸作業時間（$\ge 15$ 分鐘）嚴禁壓縮。
  - 司機午/晚餐與跨班交接各固定 60 分鐘，休息時車輛移置「專屬停車區／司機休息室旁（不佔碼頭泊位）」；嘉晶外廠嚴禁安排休息。
  - 支援車 `Car U` 常態不納入 5 車規劃；若依現場高停靠參數啟用 `include_car_u`，首站以 `CAR_U_START_OFFSET_MINS = 10` 錯開同母港 `8E` 首班進站。
  - 稽核引擎須明確區分「計畫暫停運送（`planned_suspend`）」與「非計畫缺車」。
* **單代理優先與獨立稽核閘門（預設單代理／按需委派）**：
  - 常駐多代理蜂巢已退場：日常維護、UI 調整、API 修復與待調因子開發，預設由**單一代理**直接實作並執行端到端驗證；僅在跨 3 層以上且契約已鎖定之大型重構時，才按需啟用子代理或 `/teamwork`。
  - 改動仍須依職能套用對應規範：前端介面依 `.agents/skills/logistics-ui-ux-designer/SKILL.md`；完稿前須依 `.agents/skills/logistics-auditor/SKILL.md` 與 `.agent/rules/code_security_ui_review.md`（`CHK-R01`～`CHK-R03`）執行 `validator.py` 與測試門檻，未通過硬性限制式或回歸數值者**禁止合併上線**。
* **待辦同步規範（`docs/roadmap_backlog.md`）**：
  1. 凡完成 `docs/roadmap_backlog.md` 中任一項目並通過驗證，`commit` 前須同步勾選 `[x]` 並註記 commit hash。
  2. 對話中完成新方案評估或四關審查定案（暫緩實作）時，須主動補錄至 `docs/roadmap_backlog.md`。
  3. 收尾或切換分支前，確認待辦文件同步更新。
* **Skill 瘦身與實測遷移原則**：
  - 重大架構改版或規則累計增修達 3 次以上時，主動檢視 `.agents/skills/`（維持單檔 `SKILL.md` $\le 100$ 行、與 `AGENTS.md` 去重）。
  - UI 或排程引擎改版後，必須執行 API 端到端驗證、物理不變量檢驗與瀏覽器實測，嚴禁僅靠靜態字串檢查通關。

---

## 二、專案架構與必讀文件索引

* **專案總覽與快速啟動**：`README.md`
* **系統物理規格與限制條件**：`STANDARD_SPECIFICATION.md`
* **演算法規格書**：`ALGORITHM_SPECIFICATION.md`
* **五階段閉環工作流程**：`WORKFLOW.md`
* **待辦清單與多月份重構藍圖**：`docs/roadmap_backlog.md`
* **Code / Security / UI 三維度強檢規範**：`.agent/rules/code_security_ui_review.md`

---

## 三、常用執行與驗證指令

* **啟動本地 REST API（純 API 模式）**：`python backend/server.py`（預設 Port `5000`；單埠代管前端請設定 `SERVE_FRONTEND_DIR=..\frontend` 或執行 `啟動網站.bat`）
* **執行數位規則稽核引擎**：
  - `2026-11` 基準契約：`python backend/validator.py --table schedules_plan3 --html audit_report_202611.html`
  - `2026-12` 嚴格實戰：`python backend/validator.py --month 2026-12 --plan plan3 --strict-loop --html audit_report_202612.html`
* **執行自動化測試與回歸閘門**：
  - 多月與引擎整合測試：`python backend/tests/test_m1_migration_and_engines.py`（14 項測試）
  - 11 情境雙維度回歸閘門：`python backend/tests/benchmark_regression.py`（含 `maxU ≤ 78.5%`、單走廊最差班距與 `soft_1 == 0`）
* **同步靜態匯出與離線快照**：`python scripts/sync_snapshot.py`

---

## 四、文件與溝通表達規範

* **廠區標準命名**：內廠統一稱 **`8AB / 8CD / 8E / 8F / 8S 廠`**（嚴禁出現 `晶圓八廠 X 區`）；外包廠統一稱 **`嘉晶（篤行）`**、**`嘉晶（創新）`**。
* **半導體物流 IE / OR 標準語境**：
  - 統一使用台灣作業研究（OR）教科書標準名詞：**決策變數、目標函數、目標函數係數、硬性限制式、軟性限制式、目標規劃、偏差變數、可行解區域、無可行解、敏感度分析、大 M 法、影子價格**。
  - 說明排程系統時優先採用精準工程語彙：**容錯彈性、資源預配置、計畫暫停運送、滾動重算、軸輻直達分工（Hub-and-Spoke）、泊位班距防衝突（Headway）、下游 2-Hop 保底空間**，避免過度口語化或擬人比喻。
* **OR / LP 模型三段式標準表達順序**：向工程師或管理層說明最佳化模型時，依序呈現：
  1. **線性規劃標準型 4 要素數學式**：目標函數 $\min / \max z$、限制條件（含鬆弛／剩餘／偏差變數）、非負右端常數項與決策變數定義域。
  2. **硬性限制式 vs. 目標函數／軟性限制式架構表**：明確區分 Feasible Region 剛性邊界與懲罰係數。
  3. **權重比值與目標優先序（Trade-off Hierarchy）**：量化衝突時的取捨優先順序（例如：48 批容量與 85% 紅線 > 10 分鐘泊位間隔 > 等待時間與空駛極小化）。
* **段落排版可讀性**：論述、評估報告與回覆一律採用「條列小標＋短句分段」，每段控制為 1～2 句並適當留白，避免超過 3 行的連續長段落。
