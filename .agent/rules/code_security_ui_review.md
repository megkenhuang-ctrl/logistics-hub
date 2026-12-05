# 每次 Code 更動強制審查程序 (Mandatory Code / Security / UI & UX Review SOP)

針對本專案之任何程式碼、資料庫、排程演算法或前端網頁更動，Agent 必須於每次修改後強制執行以下三維度審查與自動化驗證程序：

## 1. Code Review（程式碼品質、命名規範與資料同步審查 — `CHK-R01`）
- **廠區與車輛標準命名規範**：內廠一律採用 **`8AB / 8CD / 8E / 8F / 8S 廠`**（嚴禁出現 `晶圓八廠 X 區`）；車輛標籤僅保留客觀母港（如 `Car A (8E)`、`Car B (8F)`、`Car C (8AB)`、`Car D (8CD)`、`Car E (8S)`），不得使用主觀形容詞；使用者介面將 `OD` 統一稱為「路線」。
- **排程與法規一致性**：修改 `dynamic_scheduler.py`、`optimizer_plan2.py`、`optimizer_plan3.py` 或 `validator.py` 後，必須同步執行稽核並匯出快照：
  1. `python validator.py --table schedules_plan3 --report audit_report_plan3.html`
  2. `python -c "from dynamic_scheduler import sync_db_exports; sync_db_exports()"`
- **跨檔零誤差與 API 契約同步**：確保 `logistics.db`、`db_export.json`、`db_data.js`、`plans.html`（`CAR_COMPARE_DATA`）與 `audit_report*.html` 數據 100% 同步，且前後端 API JSON 鍵名完全一致。

## 2. 安全性審查（Security Review — `CHK-R02`）
- **SQL Injection 防護**：`server.py` 與所有資料庫腳本必須 100% 使用 `?` 參數化查詢（Parameterized Queries），且動態資料表名稱必須通過 `ALLOWED_TABLES` 白名單驗證。
- **路徑遍歷與寫入防護**：API 端點與靜態檔案服務嚴格限制於專案根目錄與授權資料表內，防止 Path Traversal 與未授權寫入。
- **敏感資訊與 XSS 防護**：嚴禁於前端或後端硬編碼外部私鑰/API Key，且確保動態渲染欄位無惡意腳本注入風險。

## 3. UI & UX 審查（介面視覺、響應式與防呆體驗審查 — `CHK-R03`）
- **語意化清晰標示**：站點副標題清楚呈現 `8AB/8CD/8E/8F/8S 廠碼頭/主樞紐`，休息與交接站點明確標示 `專屬停車區／司機休息室旁（不佔據碼頭裝卸作業泊位）`，且外包廠區（嘉晶創新、嘉晶篤行）維持 0 休息。
- **雙模無縫載入與全分頁負向驗證**：確保 `index.html`、`plans.html`、`spec.html`、`audit_report*.html` 在離線快取 (`db_data.js`) 與本地伺服器 (`http://localhost:5000`) 下皆能即時切換「原基準班表 / 兩階段最佳化方案 / 實際營運出勤」與「日班 / 夜班 / 24H」，且所有分頁 DOM 嚴禁出現 `NaN`、`undefined` 或未帶 `month=` 之多月份 API 呼叫。
