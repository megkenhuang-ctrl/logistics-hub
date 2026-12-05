# 四關審查：方案 2｜前後端徹底分離為雙工作區（中長期架構升級）

> 審查日期：2026-12-05｜分支基準：`feat/multi-month-hive-architecture` @ `6bb29c5`
> 狀態：**審查定案、暫緩實作**（待 PR #2 合併 `main` 後開新分支 `refactor/split-frontend-backend`）

---

## 〇、總結結論

- **判定：可行，且具資安正收益。** 本案屬純工程架構重構，不觸及排程演算法、Schema 與物理紅線。
- **最關鍵風險：** 專案位於 Google Drive 同步目錄，若引入 Node/Vite，`node_modules`（數萬檔）會癱瘓雲端同步。
- **最大突破口：** 後端轉為「純 API」後，可一併關閉目前「整個 repo 根目錄被當成靜態網站」的曝露面。

---

## 一、現況耦合事實盤點（以程式為依據）

| 編號 | 耦合點 | 事實位置 | 影響 |
|---|---|---|---|
| F1 | 後端直接把 repo 根目錄當 Web Root | `server.py` L204–206 `SimpleHTTPRequestHandler(directory=BASE_DIR)` | 前後端無邊界 |
| F2 | 靜態白名單含 `.json` | `server.py` L67–70 | 根目錄 `audit_report*.json`、`demand_data.json`、`all_cars_*.json`、`driver_roster_202611.json` 皆可被下載 |
| F3 | 匯出快照寫回根目錄且受 Git 追蹤 | `dynamic_scheduler.py` L901–908 → `db_data.js`（2.7 MB）、`db_export.json`（3.9 MB） | 每次重算即產生 Dirty Tree（目前 `git status` 正是此狀態） |
| F4 | 前端 API 呼叫全為同源絕對路徑 | `index.html`／`plans.html`／`static/js/*` 共 **42 處** `'/api/...'` | 跨源部署須集中 API Base |
| F5 | 前端以相對路徑讀快照 | `index.html` L2934、L3252 `fetch('db_export.json')`；L8 `<script src="db_data.js">` | 快照須隨前端部署 |
| F6 | 前端超連結指向後端產物 | `audit_report.html`、`audit_report_plan2/3.html`（`validator.py` 產生於根目錄） | 分離後連結斷裂 |
| F7 | 測試 Harness 依根目錄副檔名打包 | `tests/e2e/harness.py` L597–609 | 搬遷目錄後須同步改寫 |
| F8 | 認證為 Mock、CORS 為 `*` | `server.py` L213、L1036 `'mock-token'` | 跨源後寫入端點曝露 CSRF 風險 |

---

## 二、關卡 1：邏輯自洽性與資料契約

1. **API 契約維持不變（硬性要求）**
   - 本案嚴禁修改任何端點路徑、Query 參數（含 `?month=YYYY-MM`）與 JSON 欄位。
   - 分離只改「部署邊界」，不改「資料契約」。

2. **月度蜂巢隔離不受影響**
   - 無 Schema 異動；`year_month` 隔離邏輯全數留在後端，無需重審。

3. **前端 API 入口集中化（解 F4）**
   - 新增 `frontend/src/js/api_client.js`：`API_BASE = window.LOGISTICS_API_BASE ?? ''`。
   - 42 處 `fetch('/api/...')` 改為 `apiFetch('/api/...')`；同源部署時 `API_BASE=''`，行為與現況完全一致。

4. **快照產物路徑契約（解 F3、F5）**
   - 後端 `sync_db_exports()` 輸出目錄改為可設定：`EXPORT_DIR`（預設 `backend/exports/`）。
   - 前端快照位置固定為 `frontend/public/snapshot/`，由 `scripts/sync_snapshot.py` 顯式複製。
   - `db_data.js`、`db_export.json` 移出 Git 追蹤（`.gitignore`），僅保留一份凍結黃金快照供離線展示。

5. **稽核報表路由（解 F6）**
   - 新增唯讀端點 `GET /api/reports/<name>`，白名單僅限 `audit_report`、`audit_report_plan2`、`audit_report_plan3`。
   - 前端連結改指向該端點。

6. **冗餘退場**
   - 後端移除 `_guard_and_serve_static`；非 `/api/` 路徑一律 404（解 F1、F2）。

---

## 三、關卡 2：現場實務檢視

1. **Google Drive 同步目錄限制（最高風險）**
   - Vite/React 需 `node_modules`，數萬小檔會拖垮雲端同步並引發檔案鎖衝突。
   - **決策：Phase 1 前端維持「零建置鏈」**（原生 ES Modules＋現有 CDN 之 Tailwind／Chart.js／KaTeX）。
   - 僅在 repo 遷出雲端硬碟後，才評估導入 Vite（列為待調因子）。

2. **現場一鍵啟動不可退化**
   - 現場人員依賴 `啟動網站.bat` 單擊啟動、單一 Port `5000`。
   - 保留「單埠相容模式」：環境變數 `SERVE_FRONTEND_DIR=../frontend` 時，後端以獨立、白名單化的靜態模組代管前端。
   - 正式部署走 `docker-compose`：`api`（Python）＋`web`（nginx，反向代理 `/api`）。

3. **離線快照（file://）情境保留**
   - 高階主管以雙擊 `index.html` 離線檢視之情境須維持；快照隨前端資料夾攜帶即可。

4. **物理紅線與營運口徑**
   - 48 批容量、2-Hop 24 批保底、85% 走廊紅線、`planned_suspend` 區分等邏輯全在後端引擎，本案零改動。

---

## 四、關卡 3：OR 建模與規模效能評估

1. **求解器影響：無。**
   - `optimizer_plan2.py`、`optimizer_plan3.py`、`dynamic_scheduler.py` 僅搬移位置，不改演算法；目標函數、硬性／軟性限制式與懲罰係數皆不變。

2. **API 規模效能**
   - `/api/export_json` 回傳約 3.9 MB；跨源後建議開啟 gzip（nginx 層），預估傳輸降至約 0.5 MB。
   - `/api/months/<ym>/optimize` 屬長請求；nginx `proxy_read_timeout` 須 $\ge 300$ 秒，避免求解中途被代理切斷。

3. **限制式階層定位（本案版）**

| 類別 | 項目 |
|---|---|
| 硬性限制式（不可退讓） | API 契約零變動；基準回歸數值零偏差；`CHK-R01`～`CHK-R03` 通過；月度隔離不破壞 |
| 軟性限制式（偏好） | 目錄命名風格、是否導入建置工具、Python 套件化程度 |

4. **優先序（Trade-off Hierarchy）**
   - 回歸數值與 API 契約 > 資安邊界收斂 > 現場一鍵啟動體驗 > 目錄美觀與工具現代化。

---

## 五、關卡 4：邊界補漏、物理不變量與評分卡

1. **CSRF 與 CORS（解 F8，動工前必修）**
   - `Access-Control-Allow-Origin: *` 改為環境變數 `ALLOWED_ORIGINS` 白名單。
   - `PUT`／`POST` 若 `Origin` 不在白名單即回 403；`OPTIONS` 僅對 `/api/*` 回應。

2. **後端離線時的降級**
   - `apiFetch` 失敗時，沿用現行 fallback 順序：`snapshot/db_export.json` → `EMBEDDED_LOGISTICS_DATA`。

3. **Python 模組搬遷風險**
   - Phase 1 採「扁平搬遷」：模組原名搬入 `backend/`，不改成套件，避免數十處 import 連鎖修改。
   - 以 `git mv` 保留歷史；動工前打 tag `pre-split-baseline`，可一鍵回退。

4. **實質品質門檻（禁止僅驗 HTTP 200）**
   - `2026-11`：原方案 **5,952 批**、`schedules_plan3` **100.0 分**、6/6 硬約束、實際營運日均 **5,883.2 批**。
   - `2026-12`：總需求 **6,454 批**、`12/07～12/10` 計畫暫停運送區分、正常營運 27 天口徑。
   - Tier 1～4 E2E 全綠；雙程序（API＋Web）跨源瀏覽器實測。

### 評分卡

| 關卡 | 評分 | 結論 |
|---|---|---|
| 1 邏輯自洽 | ✅ 通過 | 契約不變，需新增 `api_client.js` 與報表端點 |
| 2 現場實務 | ⚠️ 有條件通過 | 須維持零建置鏈與單埠相容模式 |
| 3 規模效能 | ✅ 通過 | 求解器零影響；需 gzip 與長請求逾時設定 |
| 4 邊界補漏 | ⚠️ 有條件通過 | CORS 白名單與寫入端點 Origin 檢查為動工前必修 |

---

## 六、目標目錄結構（單倉雙目錄 Monorepo）

```text
Logistics/
├─ backend/                  # 後端工作區（純 API）
│  ├─ server.py              # 移除靜態代管，僅 /api/*
│  ├─ actual_operations_engine.py, dynamic_scheduler.py, validator.py
│  ├─ optimizer_plan2.py, optimizer_plan3.py
│  ├─ demand_importer.py, roster_importer.py, schedule_importer.py
│  ├─ init_db.py, migrate_multi_month.py, export_driver_roster.py
│  ├─ data/logistics.db
│  ├─ exports/               # db_export.json、db_data.js、audit_report*.html（不入 Git）
│  ├─ tests/
│  ├─ requirements.txt
│  └─ Dockerfile
├─ frontend/                 # 前端工作區（零建置鏈）
│  ├─ index.html, plans.html, demand.html, spec.html
│  ├─ src/js/api_client.js + 既有 5 支模組
│  ├─ src/css/warroom.css
│  ├─ public/snapshot/       # 離線快照
│  ├─ nginx.conf
│  └─ Dockerfile
├─ scripts/sync_snapshot.py
├─ docs/  .agents/  AGENTS.md  README.md
├─ docker-compose.yml        # api + web
└─ 啟動網站.bat              # 單埠相容模式
```

> 簡報、PPTX 產生腳本與歷史分析檔（`make_*.py`、`*.pptx`、`line*.md`）移至 `archive/` 或 `tools/`，不屬任一工作區。

---

## 七、行動清單（Action Items）

### A. 動工前立刻納入修正
1. 合併 PR #2 至 `main`，處理目前 `db_data.js`／`db_export.json`／`logistics.db` 未提交異動。
2. 打 tag `pre-split-baseline`，並錄下基準回歸數值作為比對基準。
3. 確認雙工作區組織方式與前端技術棧（見第八節待確認事項）。

### B. 分階段實作計畫

| 階段 | 內容 | 預估工作量 |
|---|---|---|
| P1 | `api_client.js` 集中化 42 處呼叫；同源下驗證行為不變 | 0.5 天 |
| P2 | `git mv` 搬遷至 `backend/`、`frontend/`；修正路徑、`EXPORT_DIR`、報表端點 | 1 天 |
| P3 | 後端改純 API＋CORS 白名單＋Origin 檢查；單埠相容模式 | 0.5 天 |
| P4 | 改寫 E2E Harness 為雙程序；Dockerfile／compose／bat 更新 | 1 天 |
| P5 | 稽核閘門：`validator.py`、Tier 1～4、跨源瀏覽器實測、文件同步 | 0.5 天 |

### C. 列為未來待調因子
- 遷出 Google Drive 後導入 Vite＋ES Module 打包與 TypeScript。
- 以真實帳密／Session 取代 `mock-token`。
- Python 後端套件化（`backend/app/`、`backend/engines/`）與 Router 拆分。

---

## 八、待使用者確認事項

1. **工作區組織**：本審查預設「單倉雙目錄 Monorepo」；若需完全獨立雙 Repo，P2/P4 工作量約增加 1 天。
2. **前端技術棧**：本審查預設「零建置鏈」；若堅持 Vite/React，需先將 repo 遷出 Google Drive。
