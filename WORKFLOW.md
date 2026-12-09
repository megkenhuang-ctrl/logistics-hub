# 半導體廠區跨廠物流排程優化系統：端到端工作流手冊 (Project Workflow)

> **定版基準**：`baseline-20261209`（多月份蜂巢架構：`backend/` ＋ `frontend/`）  
> **適用角色**：運籌工程師、生管調度員、現場車隊管理員、AI Coding Agent

---

## 壹、 五階段閉環工作流總覽

```mermaid
flowchart TD
    subgraph P1["階段一：月度資料匯入與預檢 (Monthly Cell & Importers)"]
        F1["格式 1 (7×7) / 格式 2 (6×6 委工原表) 需求矩陣"]
        F2["月度司機班表（動態 28～31 天 ＋ 連七預警）"]
        F3["營運日曆切換（正常日 / planned_suspend 計畫暫停日）"]
        F1 & F2 & F3 --> IMP["demand/roster/schedule_importer.py 入庫預檢"]
    end

    subgraph P2["階段二：動態兩階段 OR 求解 (dynamic_scheduler.py)"]
        S1["Stage 1 / 1.5：歐拉閉迴路 ＋ rt/tri/tri24/tri_od/tri_od_ext 統一競標 ＋ 減容緩衝"]
        S2["Stage 2：多起點目標規劃（0/0.25/0.5）＋ 斷料單趟搬移 ＋ 泊位錯峰 ≥10m"]
        IMP --> S1 --> S2 --> TMP["寫入暫存副本並執行 strict_loop=True 預驗"]
    end

    subgraph P3["階段三：獨立數位稽核與回歸閘門 (validator.py & tests)"]
        VAL["validator.py：6 大硬約束 ＋ 2 大軟約束 ＋ CHK-R01～R03"]
        REG["benchmark_regression.py (11 情境) ＋ test_m1 (14/14)"]
        TMP --> VAL --> REG --> DB["原子寫入 logistics.db 與 audit_snapshots"]
    end

    subgraph P4["階段四：戰情室視覺化與現場調度 (Web Ops Hub)"]
        SRV["backend/server.py（純 API 或 SERVE_FRONTEND_DIR 單埠代管）"]
        UI["frontend/index.html ＋ src/js/（總控台 / 車班 / 泳道 / 趨勢 / 需求線上編輯）"]
        SNAP["scripts/sync_snapshot.py ➔ frontend/public/snapshot/ 離線快照"]
        DB --> SRV --> UI
        DB --> SNAP
    end
```

---

## 貳、 標準作業步驟（SOP）

### 步驟 1：啟動戰情室與本地服務

* **Windows 一鍵啟動（單埠代管）**：雙擊根目錄 `啟動網站.bat`（開啟 `http://localhost:5000`）。
* **命令列啟動**：
  ```powershell
  # 單埠整併模式（代管 frontend/）
  $env:SERVE_FRONTEND_DIR="..\frontend"
  python backend/server.py

  # 純 REST API 模式（預設 Port 5000）
  python backend/server.py
  ```
* **離線唯讀模式**：直接以瀏覽器開啟 `frontend/index.html`，將自動載入 `frontend/public/snapshot/db_data.js`。

---

### 步驟 2：月度資料契約（`backend/data/logistics.db`）

所有核心營運資料表均以 `year_month` 欄位隔離，搭配靜態主檔 `cars` 與 `fabs`：
* **`monthly_plans`**：各月參數、狀態（`published` / `audited` / `draft`）與 `solver_params`。
* **`demand_matrix` / `demand_raw_inputs`**：各月 22 條有向走廊 24H 需求及原始雙格式來源。
* **`driver_roster` / `daily_ops_calendar`**：28～31 天司機排班、月度車牌綁定與 `planned_suspend` 暫停日設定。
* **`plan_schedules` / `audit_snapshots`**：各月 `original`、`plan2`、`plan3` 時刻表與雙口徑稽核快照（其中 `2026-11` 為固定 `published` 基準測試契約，`236` 站不可覆寫）。

---

### 步驟 3：動態求解、獨立稽核與雙維度回歸

* **透過戰情室／API 重算**：於 `frontend/index.html`（或 `frontend/demand.html`）調整需求與 `solver_params.js` 參數後呼叫 `POST /api/months/<YYYY-MM>/optimize`，後端自動在暫存副本通過 `strict_loop=True` 方寫入正式庫。
* **命令列獨立稽核與測試**：
  ```powershell
  python backend/validator.py --table schedules_plan3 --html audit_report_202611.html
  python backend/validator.py --month 2026-12 --plan plan3 --strict-loop --html audit_report_202612.html
  python backend/tests/test_m1_migration_and_engines.py
  python backend/tests/benchmark_regression.py
  python scripts/sync_snapshot.py
  ```

---

### 步驟 4：實務營運雙口徑驗證（`actual_operations_engine.py`）

* 疊加真實 `driver_roster` 與 `daily_ops_calendar` 時，系統嚴格區分「`planned_suspend` 計畫暫停運送日（有效需求計為 `0`，如 `2026-12-07～12-10`）」與「非計畫缺車／無司機格位」，並計算正常營運日達標率與全月概覽。

---

## 參、 常見問題排查

1. **Port 5000 被佔用**：
   ```powershell
   Get-Process -Id (Get-NetTCPConnection -LocalPort 5000).OwningProcess | Stop-Process -Force
   ```
2. **本機直連 `/api/` 出現 `Direct IP access is not allowed` (HTTP 400)**：
   * 若系統設有 HTTP Proxy 環境變數，測試腳本須繞過代理（如在 Python `urllib.request.ProxyHandler({})` 直連 `127.0.0.1:5000`）。
3. **驗證失敗禁止發布**：
   * 任一方案未通過 6 大硬約束或回歸閘門時僅允許保留 `draft` 狀態，不得設為 `published`。
