# 半導體廠區跨廠物流排程戰情系統（Fab Fleet Scheduling & Logistics War Room）

本系統採用 **多月份蜂巢式架構（`YYYY-MM` Monthly Cell Contract）** 與 **前後端分離設計**（`backend/` ＋ `frontend/`），整合 SQLite 月度資料庫、雙格式需求匯入、兩階段動態最佳化求解引擎（`Stage 1A / 1B / 2 / 3`）、數位規則稽核引擎與互動式深色戰情室介面。

---

## 一、快速啟動方式

### 1. Windows 一鍵啟動（單埠代管模式）
雙擊根目錄 **`啟動網站.bat`**，系統會自動啟動後端 API（代管 `frontend/` 靜態戰情室）並開啟 `http://localhost:5000`。

### 2. 命令列啟動（開發／分離模式）
* **單埠整合啟動（推薦）**：
  ```powershell
  $env:SERVE_FRONTEND_DIR="..\frontend"
  python backend/server.py
  ```
* **純 REST API 模式**：
  ```powershell
  python backend/server.py
  ```
* **容器化部署（API ＋ Nginx）**：
  ```bash
  docker-compose up --build
  ```

### 3. 離線唯讀快照模式
未啟動後端伺服器時，直接開啟 `frontend/index.html` 即可載入 `frontend/public/snapshot/`（`db_data.js` / `db_export.json`）離線檢視快照資料；資料更新後可執行 `python scripts/sync_snapshot.py` 同步。

---

## 二、專案目錄與核心架構

| 路徑 | 說明 |
| :--- | :--- |
| **`backend/server.py`** | REST API 伺服器（月度 `/api/months/*`、求解參數、逐階段追蹤 `stage_trace`、跨方案對比 `/api/plan_comparison` 等） |
| **`backend/dynamic_scheduler.py`** | 動態排程最佳化引擎：Stage 1A 對稱配額、Stage 1.5 `rt / tri24 / tri_od / tri_od_ext` 統一競標與減容緩衝 `convert_util_ratio`、班別意識班距保護、Stage 2 多起點目標規劃與 `Car U` 錯峰偏置 |
| **`backend/validator.py`** | 數位規則稽核引擎：6 項硬性限制式（48 批容量、2-Hop 保底 24 批、12H 覆蓋、走廊利用率紅線、休息停車區與嘉晶 0 休息、物理時序）＋ 2 項軟性指標 ＋ `CHK-R01～R03` |
| **`backend/actual_operations_engine.py`** | 實際營運推算引擎：支援 28～31 天動態月曆、月度車牌輪調與雙口徑趨勢（區分 `planned_suspend` 計畫暫停運送日） |
| **`backend/demand_importer.py` / `roster_importer.py` / `schedule_importer.py`** | 需求雙格式（7×7 對稱與 6×6 單向委工 `8C+8D ➔ 8CD`）、司機排班（含連七一例一休檢查）與時刻表匯入器 |
| **`backend/tests/`** | `test_m1_migration_and_engines.py`（14 項多月／安全／SQLi 整合測試）與 `benchmark_regression.py`（11 情境雙維度回歸與緩衝閘門） |
| **`backend/data/logistics.db`** | 正規化 SQLite 資料庫（核心表以 `year_month` 隔離：`monthly_plans`、`demand_matrix`、`demand_raw_inputs`、`driver_roster`、`plan_schedules`、`daily_ops_calendar`、`audit_snapshots`） |
| **`frontend/index.html`、`frontend/src/js/`** | 整合式戰情室單頁應用（含 `monthly_hub.js`、`solver_params.js`、`stage_trace.js`、`route_compare.js`、`anomaly_hub.js`、`quick_search.js` 等模組；原 `plans.html` 已整併退場） |
| **`frontend/demand.html`、`frontend/spec.html`** | 運輸需求矩陣編輯專頁與系統規格導覽頁 |
| **`scripts/sync_snapshot.py`** | 同步後端匯出與前端 `frontend/public/snapshot/` 離線快照 |

---

## 三、核心功能與物理規格

* **標準廠區範圍**：內廠 `8AB / 8CD / 8E / 8F / 8S 廠` 與外包廠 `嘉晶（篤行）`、`嘉晶（創新）`。
* **基準與實戰月份**：
  - `2026-11`（30 天）：系統黃金基準月（24H 需求 `5,742` 批，方案三 `100.0` 分）。
  - `2026-12`（31 天）：實戰調度月份（格式 2 單向轉往返＋可編輯嘉晶外廠合計 `6,454` 批，並支援 `planned_suspend` 計畫暫停運送日切換）。
* **可調求解參數（`solver_params.js`）**：
  - 支援負載紅線 `max_util_pct`（`65%～100%`）、需求縮放 `demand_scale_pct`（`60%～100%`）、備援車 `include_car_u`、單班停靠站上限 `max_ops_stops_per_shift`、各廠獨立裝卸時間 `dwell_by_fab`，以及預設啟用的 **午休預載＋交接含卸（`preload_break_mode`，每車每班釋出 `+30m`）**。
* **逐階段透明追蹤（`stage_trace.js`）**：
  - 於「統計對比報表」提供 Stage 0 ➔ 1A ➔ 1B ➔ 2 ➔ 3 逐階段走廊配額、各車工時利用率與時空調校明細。
* **穩定基準定版**：`baseline-20261209`（`2026-11` 維持 `published` 100.0 分 / 236 站；`2026-12` `plan3 --strict-loop` 98.2 分 / 6/6 硬約束 / `s1=0`）。

---

## 四、常用驗證與稽核指令

```powershell
# 1. 執行數位規則稽核引擎（2026-11 基準測試契約 與 2026-12 嚴格實戰）
python backend/validator.py --table schedules_plan3 --html audit_report_202611.html
python backend/validator.py --month 2026-12 --plan plan3 --strict-loop --html audit_report_202612.html

# 2. 執行多月份與核心引擎自動化整合測試（14 項測試）
python backend/tests/test_m1_migration_and_engines.py

# 3. 執行 11 情境雙維度回歸與緩衝閘門（統一 demand_scale_pct 口徑，無快照副作用）
python backend/tests/benchmark_regression.py

# 4. 同步離線快照資料
python scripts/sync_snapshot.py
```

---

## 五、必讀專案規範文件

* 開發規範與強制紅線：`AGENTS.md`
* 系統物理規格書：`STANDARD_SPECIFICATION.md`
* 演算法規格書：`ALGORITHM_SPECIFICATION.md`
* 五階段閉環工作流程：`WORKFLOW.md`
* 開發進度與待辦藍圖：`docs/roadmap_backlog.md`
