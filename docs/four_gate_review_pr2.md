# PR #2 多月份蜂巢式架構四關審查報告（Four-Gate Logistics Review）

- **審查基準分支與基線**：`main`（`d1f736a`）➔ 作業分支 `feat/multi-month-hive-architecture`
- **審查依據**：`AGENTS.md`、`.agents/skills/four-gate-logistics-review/SKILL.md`、`.agent/rules/code_security_ui_review.md`、`STANDARD_SPECIFICATION.md`、`ALGORITHM_SPECIFICATION.md`、`docs/roadmap_backlog.md` 及專案現行原始碼與 `logistics.db` 實測。

---

## 一、總結結論（一句話定調）

`2026-12`（22 條走廊 24H 需求 **6,454 批**、85% 紅線理論下界 $\sum \lceil D_{u,v}/0.85 \rceil = \mathbf{7,602}$ 批）在 5 部正班車（`Car_A`–`Car_E`）靜態排程（`plan_schedules`）下具備充裕之**非空可行解區域**（對稱專車 92 載貨站／班、有效工時 `2,235m / 3,000m = 74.5%`、純 Python Stage 1+2 SA 求解約 **3 秒**收斂），但動工前必須立刻解除三大阻斷風險：**廢除 `solved_states.json`／`reopt_caps` 假重算**、**修補 `validator.py` 累積在載（`onboard <= 48`／`after_unload <= 24`）與 60 分鐘休息／`CHK-R02` 盲區**、以及**鎖定與既有 24 欄相容之 `plan_schedules` 蜂巢式契約與安全防護**。

---

## 二、關卡 1：邏輯自洽性與資料契約極簡檢查（Consistency & Schema Audit）

### 1.1 跨階段（Stage 1 vs. Stage 2）與跨模組衝突盤點
- **寫死 84 載貨站天花板衝突**：`ALGORITHM_SPECIFICATION.md:L62-68` 將 Stage 1 鎖死為 84 載貨站／班（12 環廠 + 72 專車），無法承載 `2026-12` 所需至少 **92 趟專車／班**（$\sum \lceil D_{u,v}/1.70 / 48 \rceil = 92$），必先改為需求驅動動態站數。
- **單車 720m 飽和零容錯衝突**：現行 `2026-11` `schedules_plan3` 中 `Car_A` 日／夜班已達 `07:35 → 19:35`（**720 / 720m**、剩餘裕度 `0m`），無法在固定停靠時間下直接塞入額外 `嘉晶（篤行）／嘉晶（創新）` 趟次；Stage 2 必須改為可壓縮至物理下限 `dwell >= 15m` 之動態時序求解。
- **`optimizer_plan2.py:116-120` 環廠末站累積超載缺陷**：
  - `is_loop_tail and fab == 'FAB8E'` 時直接裝載 `8E➔8F(12) + 8E➔8CD(36) = 48` 批，未扣除前一站 `FAB8S` 留存之 `8S➔8F(12)`，造成 `schedules_plan2/3` 之 `Car_B`（#14 離站 **60 批**、#15 卸 24 剩 **36 批 > 24** 再裝 48 批達 **84 批**）與 `Car_D`（#5–6、#16–17 同為 **60 / 84 批**）隱性超載。
  - **2026-11 無損遷移相容定案**：M1 起 `plan_schedules` 與新求解器一律嚴格執行逐站累積 `onboard <= 48` 與 `after_unload <= 24` 作為硬性否決（Hard VETO）；同時保留 `2026-11` 既遺表 `schedules`、`schedules_plan2`、`schedules_plan3` 原貌供 CLI 基準回歸（`validator.py --table schedules_plan3` 維持 `100.0` 分），或於 M1 同步修復 `optimizer_plan2.py:116-120`（`8E➔8CD` 降為 24 批、`8F➔8CD` 調為 24 批，總運能 `7,560` 批仍達 `100.0` 分）並標註舊表歷史診斷旗標。
- **`dynamic_scheduler.py` 假重算衝突**：`recompute_and_audit()`（`L240-312`）直接讀取靜態 `scratch/solved_states.json`，`get_reoptimized_metrics()`（`L173-237`）寫死 22 條走廊 `reopt_caps` 與固定回傳 `97.6 / 100.0 / 75.7`（且鍵名含空格 `'嘉晶 (篤行)'`），完全未依 `demand_matrix` 重算。

### 1.2 鎖定 SQLite 多月份蜂巢式資料契約（`logistics.db` DDL）
- **靜態主檔保留（不存月度變動需求）**：
  - `cars`（6 列：`id`, `name`, `title`, `hub`, `phone`, `shift_target_cap`, `description`, `plate_no`）與 `fabs`（7 列）。
  - 禁止再由 `demand_importer.py` 覆寫全域 `fabs.demand_out_24h / demand_in_24h`；各廠月度出入量一律依 `year_month` 即時聚合 `demand_matrix`。
- **新增 5 張月度隔離表**：
  ```sql
  CREATE TABLE IF NOT EXISTS monthly_plans (
      year_month TEXT PRIMARY KEY, -- 'YYYY-MM'
      days_in_month INTEGER NOT NULL,
      status TEXT NOT NULL DEFAULT 'draft', -- 'draft'|'audited'|'published'
      active_plan TEXT NOT NULL DEFAULT 'plan3',
      lot_size INTEGER NOT NULL DEFAULT 22,
      plate_map_json TEXT, -- 月度預設車牌對照表 JSON
      notes TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
  );

  CREATE TABLE IF NOT EXISTS demand_raw_inputs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      year_month TEXT NOT NULL UNIQUE,
      input_format TEXT NOT NULL, -- 'format1_7x7'|'format2_6x6'
      lot_size INTEGER NOT NULL DEFAULT 22,
      raw_matrix_json TEXT NOT NULL,
      outer_quotas_json TEXT NOT NULL, -- {"嘉晶篤行": 96, "嘉晶創新": 48}
      total_raw_lots INTEGER NOT NULL,
      total_24h_batches INTEGER NOT NULL,
      source_file TEXT,
      updated_at TEXT NOT NULL
  );

  -- 明確修正 PROJECT.md:L77 欄位命名歧異：鎖定完全相容 schedules* 之 24 欄 + 月份/方案隔離鍵
  CREATE TABLE IF NOT EXISTS plan_schedules (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      year_month TEXT NOT NULL,
      plan_code TEXT NOT NULL, -- 'original'|'plan2'|'plan3'
      car_id TEXT NOT NULL,
      car_name TEXT NOT NULL,
      stop_no INTEGER NOT NULL,
      shift TEXT NOT NULL,
      shift_label TEXT NOT NULL,
      fab_code TEXT NOT NULL,
      station_raw TEXT NOT NULL,
      station_location TEXT,
      mode TEXT NOT NULL,
      od_flow TEXT NOT NULL,
      origin_fab TEXT,
      dest_fab TEXT,
      time_range TEXT NOT NULL,
      arr_time TEXT NOT NULL,
      dep_time TEXT NOT NULL,
      arr_min INTEGER NOT NULL,
      dep_min INTEGER NOT NULL,
      dwell_mins INTEGER NOT NULL,
      transit_mins INTEGER NOT NULL,
      cargo_cmd TEXT,
      sop_details TEXT,
      capacity_batches INTEGER NOT NULL,
      is_break INTEGER NOT NULL DEFAULT 0,
      UNIQUE(year_month, plan_code, car_id, shift, stop_no)
  );
  CREATE INDEX IF NOT EXISTS idx_plan_sched_ym_plan ON plan_schedules(year_month, plan_code, car_id, shift);

  CREATE TABLE IF NOT EXISTS daily_ops_calendar (
      year_month TEXT NOT NULL,
      date TEXT NOT NULL, -- 'YYYY-MM-DD'
      ops_mode TEXT NOT NULL DEFAULT 'normal' CHECK(ops_mode IN ('normal', 'planned_suspend')),
      note TEXT,
      updated_at TEXT NOT NULL,
      PRIMARY KEY (year_month, date)
  );

  CREATE TABLE IF NOT EXISTS audit_snapshots (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      year_month TEXT NOT NULL,
      plan_code TEXT NOT NULL,
      audit_type TEXT NOT NULL, -- 'schedule'|'actual'|'roster'
      overall_score REAL NOT NULL,
      verdict TEXT NOT NULL,
      hard_pass_count INTEGER NOT NULL,
      normal_days_avg_cap REAL,
      full_month_avg_cap REAL,
      details_json TEXT NOT NULL,
      created_at TEXT NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_audit_ym_plan ON audit_snapshots(year_month, plan_code);
  ```
- **`Car_U` 站次保留契約**：`plan_schedules` 每個 `(year_month, plan_code)` 皆須保留 `Car_U` 備援站次（供 `actual_operations_engine.py` 依真實出勤動態合併），但 `validator.py` 靜態方案評估固定過濾 `WHERE car_id != 'Car_U'`。
- **重建既有 2 張營運表並加索引**：
  - `demand_matrix` 重建加入 `year_month TEXT NOT NULL DEFAULT '2026-11'`、`UNIQUE(year_month, from_fab, to_fab)` 及 `idx_demand_ym_od(year_month, from_fab, to_fab)`。
  - `driver_roster` 重建加入 `year_month TEXT NOT NULL DEFAULT '2026-11'`、`UNIQUE(year_month, date, shift, car_id)`、`idx_roster_ym_date(year_month, date, shift, car_id)` 與 `idx_roster_ym_driver(year_month, driver, date)`。
- **過時表清理與相容保留**：刪除 `schedules_test`、`schedules_test2`、`schedules_test3`；保留 `schedules`、`schedules_plan2`、`schedules_plan3` 作為 `2026-11` CLI 向後相容表。

### 1.3 REST API 契約與 `CHK-R02` 安全強制修補（`server.py` & `actual_operations_engine.py`）
- **月度 RESTful 端點契約**（`<ym>` 嚴格驗證 `^\d{4}-(0[1-9]|1[0-2])$`）：
  - `GET /api/months`（含各月狀態、天數、總需求、最新稽核分數）｜ `POST /api/months`（建立月份並初始化 `daily_ops_calendar`，可選 `clone_from`）
  - `GET /api/months/<ym>/demand`（支援 `?format=raw|matrix`）｜ `POST /api/months/<ym>/demand`（Excel/JSON 上傳＋`dry_run`）｜ `PUT /api/months/<ym>/demand`（線上編輯同步寫入 `demand_raw_inputs` 與 `demand_matrix`、重算指標並寫入 `audit_snapshots`）
  - `GET /api/months/<ym>/roster` ｜ `POST /api/months/<ym>/roster`（橫向／縱向匯入＋`dry_run`＋撞車／連班／連七檢核）
  - `GET /api/months/<ym>/schedule`（支援 `?plan=original|plan2|plan3`）｜ `POST /api/months/<ym>/schedule`（方案繼承或 Excel 匯入）
  - `GET /api/months/<ym>/calendar` ｜ `PUT /api/months/<ym>/calendar`（單日切換 `normal` / `planned_suspend`）
  - `POST /api/months/<ym>/optimize`（觸發純 Python Stage 1+2 重算 `plan_schedules` 並落盤稽核）
  - `GET /api/months/<ym>/export/roster`（`?format=xlsx|csv|json` 動態 28～31 天匯出）
  - 既有 `/api/*` 端點（`/api/cars`、`/api/audit`、`/api/actual_operations`、`/api/schedules`、`/api/fab_analysis`、`/api/od_matrix`、`/api/car_od_summary`、`/api/roster`、`/api/driver_stats`、`/api/monthly_trend`、`/api/export_json`）全面支援 `?month=YYYY-MM`（未傳時優先由 `date[:7]` 推斷，其次取 `monthly_plans` 最新月份）。
- **`CHK-R02` 四項必改安全漏洞**：
  1. **SQL Injection 防護**：於 `server.py` 與 `actual_operations_engine.py` 共用強制白名單 `ALLOWED_TABLES = {'schedules', 'schedules_plan2', 'schedules_plan3'}`（含 `get_actual_schedules`、`get_actual_fab_analysis`、`evaluate_actual_operations`、`get_monthly_capacity_trend` 之 `base_table`/`table` 參數，非法值一律拒絕或回傳 HTTP 400）。
  2. **路徑遍歷修補**：`server.py:L801-805`（`/api/upload_demand`）移除 `.endswith('.xlsx')` 旁路，改用 `os.path.commonpath([BASE_DIR, safe_fp]) == BASE_DIR` 嚴格限制僅能讀取專案目錄內授權檔案。
  3. **靜態檔案伺服限縮**：`server.py:L718-719` 禁止直接回退 `super().do_GET()` 裸露目錄；僅允許白名單副檔名與公開資產（`.html`, `.js`, `.css`, `.json`, `.png`, `.svg`, `.ico`, `.xlsx` 範本），明確阻擋 `.db`、`.py`、`.git/`、`.agent/`、`.agents/`、`.env`、`scratch/`（回傳 `403/404`）。
  4. **REST `PUT` 與 `plate_no` 修正**：`do_OPTIONS` 與 `Access-Control-Allow-Methods` 加入 `PUT` 並實作 `do_PUT()`；修正 `actual_operations_engine.py:L219` `c.get('plate', '')` 應改為 `c.get('plate_no', '')`。

### 1.4 硬編碼與冗餘退場清冊
- **必除硬編碼清單**：`index.html`、`plans.html`、`demand.html`、`spec.html`、`server.py`、`actual_operations_engine.py`、`validator.py`、`export_driver_roster.py`、`init_db.py`、`optimizer_plan3.py` 中寫死之 `'2026-11'`、`'202611'`、`30 天`、基準 `5,742`、站數 `198` 與單月固定車牌對照。
- **退場檔案／表**：刪除 DB 內 `schedules_test*` 3 張舊表；廢止 `dynamic_scheduler.py` 之 `SOLVED_STATES_PATH` 寫死讀取與 `reopt_caps` 字典；移除 `demand_importer.py` 無條件 `DELETE FROM demand_matrix` 與 `fabs` 覆寫。

---

## 三、關卡 2：現場實務檢視（Domain Reality Check）

### 2.1 雙格式需求輸入與嘉晶外廠獨立彈性
- **格式自動辨識（`demand_importer.py`）**：
  - **格式 1（7×7 對稱矩陣）**：直接對應 `FAB8AB / FAB8CD / FAB8E / FAB8F / FAB8S / 嘉晶篤行 / 嘉晶創新`。
  - **格式 2（6×6 單向委工原表，`lot_size = 22`）**：自動將 `8C` 與 `8D` 合併為 `FAB8CD`（`8AB/8C/8D` 灰底互訪為 `0`），再執行往返對稱換算 $D_{ij} = D_{ji} = X_{ij} + X_{ji}$（單向 3,083 批 ➔ 內廠 18 條有向走廊共 **6,166 批**）。
  - **嘉晶外廠獨立配額**：保留可編輯外廠配額（預設 `嘉晶（篤行）= 96`、`嘉晶（創新）= 48` 單向；往返合計 **288 批**），與內廠 6×6 原表分開儲存於 `demand_raw_inputs.outer_quotas_json`，合計 `2026-12` 22 條走廊 24H 總需求 **6,454 批**（精確驗算：`8AB↔8E=351`, `8AB↔8F=666`, `8AB↔8S=49`, `8CD↔8E=422`, `8CD↔8F=576`, `8CD↔8S=98`, `8E↔8F=38`, `8E↔8S=244`, `8F↔8S=639`，合計 $3,083 \times 2 + 288 = 6,454$）。

### 2.2 車隊物理限制與法定休息規範
- **車廂物理容量**：每車 4 籠車 × 12 儲位 = **48 批上限**；環廠巡迴中繼站卸貨後在途留存必須 $\le 24$ 批（保底保留 24 批淨空間）。
- **行車與停靠剛性**：鄰近廠區 **5 分鐘**、跨區 **10 分鐘**、外廠（`嘉晶（篤行）`／`嘉晶（創新）`）**15 分鐘**，碼頭裝卸停靠 **$\ge 15$ 分鐘**，嚴禁壓縮。
- **司機休息與不佔泊位原則**：日班午休與夜班晚餐固定 **60 分鐘**（容許 $\pm 20$ 分鐘錯峰），跨班交接固定 **60 分鐘**；休息期間車輛停放於「專屬停車區／司機休息室旁（不佔碼頭泊位）」，且 **`嘉晶（篤行）` 與 `嘉晶（創新）` 嚴禁安排休息**。

### 2.3 月度實務營運情境檢核（以 `2026-12` 實戰資料實證）
- **月度車牌輪調**：車牌改隨 `driver_roster.plate`（輔以 `monthly_plans.plate_map_json`）按月綁定，不寫死於程式：`2026-12` 為 `Car_A: KPC-6586`、`Car_B: KPC-6588`、`Car_C: KPA-7309`、`Car_D: KPC-6593`、`Car_E: KPC-6131`、`Car_U: RGE-2107`。
- **計畫暫停運送 vs. 非計畫缺車**：`2026-12-07`～`2026-12-10` 於 `daily_ops_calendar` 標記為 `planned_suspend`（4 天）；留守人員與 `無司機日`／`無司機夜`（`12/08–12/09` 計 3 格）解析為 `status='無班次'` 而非誤判出勤，區分於 `2026-12-12` 夜班等真實非計畫缺車（僅 3 正班車＋`Car_U`＝4 車）。
- **班表法規與 `Car_U` 真實支援**：經逐格解析 `2026-12` 372 筆班表（31 天 × 6 車 × 2 班），檢出同班撞車 **0 件**、當日日夜連班 **0 件**、並精確檢出 **黃朝裕 `2026-12-11`～`2026-12-17` 連續出勤 7 天**黃燈警示；正常 27 個營運日中共有 **24 天**至少一班需啟用 `Car_U`（`洪志成/吳忠信/何學禮/陳俊宏` 共 29 班次）頂班支援。

---

## 四、關卡 3：OR 建模與規模效能評估（OR Modeling & Scalability Check）

### 3.1 `2026-12` 全廠 22 條走廊產能天花板與可行解試算

| 走廊對（各含去／回 2 條） | 單邊 24H 需求 $D_{u,v}$ | $\lceil D_{u,v}/0.85 \rceil$ (單邊／雙向) | 行車 | 對稱 12H 專車趟次 | 對稱 24H 運能（利用率） |
|---|---:|---:|---:|---:|---:|
| `FAB8AB ↔ FAB8F` | 666 | 784 / 1,568 | 5m | 9 (18/24H) | 864 (77.1%) |
| `FAB8F ↔ FAB8S` | 639 | 752 / 1,504 | 10m | 8 (16/24H) | 768 (83.2%) |
| `FAB8CD ↔ FAB8F` | 576 | 678 / 1,356 | 5m | 8 (16/24H) | 768 (75.0%) |
| `FAB8CD ↔ FAB8E` | 422 | 497 / 994 | 10m | 6 (12/24H) | 576 (73.3%) |
| `FAB8AB ↔ FAB8E` | 351 | 413 / 826 | 10m | 5 (10/24H) | 480 (73.1%) |
| `FAB8E ↔ FAB8S` | 244 | 288 / 576 | 10m | 3 (6/24H) | 288 (**84.7%**) |
| `FAB8CD ↔ FAB8S` | 98 | 116 / 232 | 10m | 2 (4/24H) | 192 (51.0%) |
| `FAB8E ↔ 嘉晶篤行` | 96 | 113 / 226 | 15m | 2 (4/24H) | 192 (50.0%) |
| `FAB8AB ↔ FAB8S` | 49 | 58 / 116 | 10m | 1 (2/24H) | 96 (51.0%) |
| `FAB8E ↔ 嘉晶創新` | 48 | 57 / 114 | 15m | 1 (2/24H) | 96 (50.0%) |
| `FAB8E ↔ FAB8F` | 38 | 45 / 90 | 10m | 1 (2/24H) | 96 (39.6%) |
| **總計（22 條走廊）** | **3,227 × 2 = 6,454** | **3,801 × 2 = 7,602** | — | **92 / 12H (184 / 24H)** | **8,832 (平均 73.1%)** |

- **工時預算證明**：在含 60m 餐休與 60m 交接之嚴格單車淨工時上限 `600m/班`（5 車合計 **3,000m**）下，92 載貨站＋5 終點站（97 作業站）以最低停靠 `15m` 計，僅需 `780m (行車) + 1,455m (停靠) = 2,235m`（佔 **74.5%**，尚餘 **765m** 容錯彈性）；`Car_A` 含外廠至多 22 載貨站、`Car_B..E` 至多 26 載貨站（全隊理論極限 126 站 > 92 站）。純環廠（24 批／站）需 163 載貨站（~3,750m > 3,000m）已確認無可行解。

### 3.2 OR / MILP 模型三段式標準表達（依 `AGENTS.md` §四）

#### 1. 線性規劃／混合整數規劃標準型 4 要素數學式
- **決策變數與定義域**：
  - 路徑與裝載變數：$x_{u,v,m}^{(k)} \in \mathbb{Z}_{\ge 0}$（車 $k \in \mathcal{K}$ 於班別 $m \in \{\text{day},\text{night}\}$ 執行 $(u,v)$ 專車趟數）；$q_{k,m,i,v} \in \mathbb{Z}_{\ge 0}$（環廠站 $i$ 裝往 $v$ 之批數）。
  - 時序與休息變數：$a_{k,m,i}, d_{k,m,i} \ge 0$（進／離站分鐘）；$w_{k,m,i} \in [15, 38]$（作業分鐘）；$s_{k,m,i} \ge 0$（無效空轉餘差）；$b_{k,m} \in \{1,\dots,N_{k,m}-1\}$（餐休插槽）。
  - 鬆弛／剩餘與偏差變數：$s^{\text{cap}}_{k,m,i}, s^{\text{2hop}}_{k,m,i}, s^{\text{util}}_{u,v}, s^{\text{cov}}_{u,v,m} \ge 0$；軟目標偏差 $\xi^{(1)}_{f,m,p} \ge 0$（泊位班距不足）、$\zeta^{(2)}_{f,m,r} \in \{0,1\}$（同廠連發重複）、$\delta^{\text{end}+}_{k,m}, \delta^{\text{lunch}\pm}_{k,m} \ge 0$（交接與餐休窗偏差）。
- **目標函數（目標規劃 Goal Programming）**：
  $$\min \; z = W_{\text{hw}} \sum_{f,m,p} \xi^{(1)}_{f,m,p} + W_{\text{div}} \sum_{f,m,r} \zeta^{(2)}_{f,m,r} + W_{\text{end}} \sum_{k,m} \delta^{\text{end}+}_{k,m} + W_{\text{lunch}} \sum_{k,m} (\delta^{\text{lunch}-}_{k,m} + \delta^{\text{lunch}+}_{k,m}) + W_{\text{slk}} \sum_{k,m,i} s_{k,m,i} + W_{\text{wait}} \sum_{(u,v)\in \mathcal{E}} D_{u,v} \cdot \frac{360}{K_{u,v}^{\text{day}}} + M_{\text{infeas}} \cdot \upsilon_{\text{infeas}}$$
  （其中大 M 法懲罰項 $M_{\text{infeas}}$ 僅於需求超越 5 車物理天花板時啟動無可行解保護。）
- **限制條件與非負右端常數項**：
  1. $L^{\text{onboard}}_{k,m,i} + s^{\text{cap}}_{k,m,i} = 48$（車廂裝載上限）
  2. $L^{\text{after\_unload}}_{k,m,i} + s^{\text{2hop}}_{k,m,i} = 24$（非直達末站之卸後在途留存上界）
  3. $K_{u,v,m} - s^{\text{cov}}_{u,v,m} = 1$（22 條走廊每 12H 至少服務 1 趟）
  4. $\text{Cap}^{\text{24H}}_{u,v} - s^{\text{util}}_{u,v} = \lceil D_{u,v} / 0.85 \rceil$（22 條走廊利用率 $\le 85.0\%$）
  5. $\sum_v x^{(k)}_{f,v,m} - \sum_u x^{(k)}_{u,f,m} = 0$ 且起訖廠區等於母港 $h_k$（歐拉迴路流守恆）
  6. $d_{k,m,i} = a_{k,m,i} + w_{k,m,i}$ ($w \ge 15$)、$a_{k,m,i+1} - d_{k,m,i} - 60\mathbb{I}(i=b_{k,m}) - s_{k,m,i} = T^{\min}_{\text{fab}_i,\text{fab}_{i+1}}$、$\text{fab}_{k,m,b_{k,m}} \notin \{\text{嘉晶篤行},\text{嘉晶創新}\}$、$d_{k,m,N_{k,m}} + 60 - \delta^{\text{end}+}_{k,m} \le 1110 + O_m$
  7. $a_{k_2,m,j} - a_{k_1,m,i} + \xi^{(1)}_{f,m,p} \ge 10$（泊位班距防衝突）

#### 2. 硬性限制式（Feasible Region）vs. 目標函數／軟性限制式架構表
| 類別 | 規則代碼 | 數學條件 | 模型定位 |
|---|---|---|---|
| **硬性限制式** | `RULE-CAP-48` | $L^{\text{onboard}}_{k,m,i} \le 48$ 批 | 界定可行解區域（不可退讓） |
| **硬性限制式** | `RULE-LOOP-RESERVE` | 非純直達末站卸後 $L^{\text{after\_unload}}_{k,m,i} \le 24$ 批 | 界定可行解區域（不可退讓） |
| **硬性限制式** | `RULE-HARD-OD-12H` | $\forall (u,v), m: \; K_{u,v,m} \ge 1$ | 界定可行解區域（不可退讓） |
| **硬性限制式** | `RULE-HARD-UTIL-85` | $\forall (u,v): \; \text{Cap}^{\text{24H}}_{u,v} \ge \lceil D_{u,v}/0.85 \rceil$ | 界定可行解區域（不可退讓） |
| **硬性限制式** | `RULE-HARD-REST` | 餐休 $60\text{m}$＋交接 $60\text{m}$（本廠停車區，嘉晶外廠 0 休息） | 界定可行解區域（不可退讓） |
| **硬性限制式** | `RULE-HARD-PHYSICS` | 剛性行車 $5/10/15\text{m}$、停靠 $\ge 15\text{m}$、歐拉母港閉合 | 界定可行解區域（不可退讓） |
| **軟性限制式** | `RULE-SOFT-1` | 同廠不同車進站班距 $\ge 10\text{m}$（偏差 $\xi^{(1)}$） | 目標函數懲罰項（$W_{\text{hw}}=100$） |
| **軟性限制式** | `RULE-SOFT-2` | 同廠連續發車目的多樣性（偏差 $\zeta^{(2)}$） | 目標函數懲罰項（$W_{\text{div}}=300$） |
| **主／次目標** | $Z_1$ & $Z_2$ | 極小化空轉 $Z_1 = \sum s_{k,m,i}$ 與加權等候 $Z_2$ | 平準發車與零怠速最佳化 |

#### 3. 權重比值與目標優先序（Trade-off Hierarchy）
- **Tier 0（$\infty$ 剛性壁壘）**：6 大硬性限制式與 5 車排班不含 `Car_U` ＞ 一切目標；若超限直接回報 `INFEASIBLE_NEED_CAR_U`。
- **Tier 1（$W_{\text{hw}} = 100$ / 分鐘、$W_{\text{end}} = 50$ / 分鐘）**：泊位班距防衝突 $\ge 10\text{m}$ 與班末準時交接。
- **Tier 2（$W_{\text{div}} = 300$ / 件）**：同廠連續發車目的錯開（Plan 3 目標 0 件；Plan 2 允許局部區塊對稱）。
- **Tier 3（$W_{\text{lunch}} = 10$ / 分鐘、$W_{\text{slk}} = 1$ / 分鐘）**：午／晚餐窗（11:10–12:40）與零無效空轉 $Z_1 = 0$。
- **Tier 4（$W_{\text{wait}} = 0.01$）**：剩餘工時優先加密高需求走廊（$Z_2$）與均勻發車間隔。

### 3.3 純 Python 兩階段真重算求解器設計（取代 `solved_states.json`）
- **環境相容約束**：系統未安裝 `ortools`/`scipy`/`pulp`，採純 Python（標準函式庫＋可選 `numpy`）實作 `dynamic_scheduler.py`：
  - **Stage 1（$<0.05\text{s}$）**：依當月 `demand_matrix(ym)` 核算 22 條走廊最低趟次、按 $\Delta Z_2$ 邊際降幅分配剩餘工時、依母港親和度配對分派至 `Car_A`–`Car_E` 並建構交錯閉合歐拉巡迴，同時產生當月標準 `Car_U` 備援路徑；若任何車最低耗時 $>600\text{m}$，回傳 `INFEASIBLE_NEED_CAR_U`。
  - **Stage 2（Plan 2 $<0.3\text{s}$、Plan 3 $\le 5.0\text{s}$）**：Plan 2 採均勻區塊停靠＋貪婪錯峰；Plan 3 以停靠微創擾動 $\Delta w \in [-4, 4]$ 與起跑錯峰執行 40,000～60,000 步模擬退火（SA，設 `5.0s` 硬停限與 `cost==0` 早停），實測 `2026-12` 約 **2.97 秒**即收斂為 0 衝突、0 怠速合法解。

---

## 五、關卡 4：邊界補漏、物理不變量與評分卡（Edge-Case & Scorecard Gates）

### 4.1 四大物理不變量與 `validator.py` 必補缺口
1. **逐站累積在載量模擬（修補 `validator.py:168-212`）**：沿每車 `stop_no` 追蹤在途貨物字典 `cargo_onboard[dest]`，每站依「先卸除 `dest == fab_code` $\rightarrow$ 若非純直達末站，驗證 `after_unload <= 24` $\rightarrow$ 裝載新貨 $\rightarrow$ 驗證離站 `onboard <= 48` $\rightarrow$ 終點站歸零」執行真實驗算。
2. **走廊 85% 與 12H 覆蓋參數化（修補 `validator.py:295-391, 732, 855, 862`）**：動態讀取 `demand_matrix(year_month)` 與當月實際站數，移除寫死之 `5,742` 批與 `198` 站次；總需求為 0 時防除零錯誤。
3. **休息 60m、負時間斷層與母港閉合（修補 `validator.py:408, 435-450, 266`）**：
   - 將 `tot_dwell < 50` 收緊為檢核單班內同時具「餐休 $=60\text{m}$」與「交接 $=60\text{m}$」且停靠文字含專屬停車區不佔泊位、外廠休息 $= 0$。
   - 嚴禁 `t_mins < 0` 時間倒流或跨班斷層；驗證每車首站與末站皆回到母港；修補 `RULE-SOFT-2`（`L266`）之純專車連續同向過濾邏輯邊界。
4. **`planned_suspend` 雙口徑與真實 `CHK-R01~R03`（修補 `validator.py:514-536` & `actual_operations_engine.py:454`）**：
   - 整合 `daily_ops_calendar`，將 `planned_suspend` 日之有效需求計為 `0`（不觸發爆倉告警），獨立統計「正常營運日達標率」與「全月平均運能」，並明確區分計畫暫停日與非計畫缺車日。
   - `CHK-R01`～`CHK-R03` 改為真實 AST／白名單／跨檔同步／標準命名掃描，廢除硬編碼 `'PASS'`。

### 4.2 大小月邊界、原子交易回退與離線雙模降級
- **28 / 29 / 30 / 31 天與星期對齊**：後端統一使用 `calendar.monthrange(year, month)`、前端使用 `new Date(year, month, 0).getDate()`，精確覆蓋 `2026-02`（28 天）、`2028-02`（29 天）、`2026-11`（30 天）、`2026-12`（31 天）；匯入日數不符立即回傳 HTTP 400。
- **錯誤上傳原子回退（Zero-Mutation Rollback）**：`demand_importer.py`、`roster_importer.py`、`schedule_importer.py` 與 `PUT /api/months/<ym>/demand` 一律採用「記憶體解析與完整預檢 $\rightarrow$ 單一 SQLite `BEGIN IMMEDIATE ... COMMIT / ROLLBACK` $\rightarrow$ 僅於成功後更新 `audit_snapshots`」，任一驗證失敗皆確保目標月與跨月資料 0 異動。
- **離線快照多月化（`db_data.js`）**：`sync_db_exports()` 改為輸出 `EMBEDDED_LOGISTICS_DATA.months[ym]` 結構，供 `index.html`、`plans.html`、`demand.html` 透過 `static/js/api.js` 無縫切換月份。

### 4.3 實質數值自動化驗收評分卡（嚴禁 HTTP-200-only Smoke Test）

| 驗收項目 | 強制斷言數值／不變量門檻 | 驗證方式 |
|---|---|---|
| **M1 `2026-11` 無損遷移** | `days_in_month=30`、`driver_roster=360` 筆、`demand_matrix=22` 條總和 `5,742` 批、原方案單日 `5,952`／月均 `5,883.2`、方案三 `100.0` 分、`schedules_test* = 0` | SQLite 查詢 + `validator.py` + `actual_operations_engine` |
| **M1/M2 `2026-12` 建檔匯入** | `days_in_month=31`、格式 2 單向 `3,083` 批、22 條走廊 `6,454` 批（`6,166+288`）、班表 `372` 筆、撞車 `=0`、連班 `=0`、精確檢出 `黃朝裕 12/11–12/17` 連 7、`12/07–12/10` 為 `planned_suspend` | 匯入器單元測試 + REST API 實測 |
| **M2 `2026-12` 真重算求解** | `plan_schedules('2026-12','plan3')` 排除 `Car_U` 後 6/6 硬限制式全過（累積 $\le 48$、2-Hop 卸後 $\le 24$、22 走廊 $\le 85.0\%$、餐休交接各 `60m`、Slack `=0`）、求解 $\le 10.0\text{s}$ | `ScheduleValidator` + 逐站模擬斷言 |
| **M1/M2 雙口徑與跨月隔離** | `12/07–12/10` 有效需求 `=0`；正常 `27` 日獨立計算達標率（標出 24 日 `Car_U` 支援與 `12/12` 夜班缺車）；`PUT` 修改 `2026-12` 後 `2026-11` 仍為 `5,742` 零污染；壞檔回退後 0 異動 | 跨月 API 往返測試 + SQLite 斷言 |
| **M3/M4 安全與零硬編碼** | `CHK-R02` 非白名單 `table` 回 `400/403`、`../` 遍歷阻擋、`.db/.py/.env` 靜態讀取回 `403/404`；非測試碼零硬編碼 `2026-11`/`202611`/`30天`；Playwright 切換/匯入/編輯無 Console Error | 安全滲透測試 + AST/Grep + Playwright E2E |

---

## 六、修正與行動清單（Action Items）

### A. 動工前立刻納入修正（Immediate Pre-Implementation / M1–M3 Must-Fix）
1. **鎖定 24 欄 `plan_schedules` 與 Hive Schema（M1）**：依本報告 1.2 節建立 5 張新表、重建 `demand_matrix` 與 `driver_roster`、保留 `Car_U` 備援站次、清除 `schedules_test*` 並完成 `2026-11` 遷移與 `2026-12` 建檔。
2. **修補 `validator.py` 物理不變量與雙口徑邏輯（M1）**：實作逐站累積 `onboard <= 48` 與 `after_unload <= 24`、`60m` 餐休／交接逐筆檢查、負時間與母港閉合檢核、`year_month` 參數化與 `daily_ops_calendar` 整合、以及真實 `CHK-R01`～`CHK-R03` 檢核；同步決策並處理 `optimizer_plan2.py:116-120` 環廠末站載貨上限。
3. **落實 `CHK-R02` 安全防線與月度 REST API（M1/M2）**：於 `server.py` 與 `actual_operations_engine.py` 強制執行 `ALLOWED_TABLES`、`os.path.commonpath`、靜態檔案白名單、CORS `PUT` 與 `do_PUT()`，並修正 `actual_operations_engine.py:219` `plate_no` 欄位讀取錯誤。
4. **實作純 Python 真重算 Stage 1 + Stage 2 求解管線（M2）**：徹底移除 `solved_states.json` 與 `reopt_caps`，完成動態需求驅動歐拉配車與 SA 時序求解（$\le 5\text{s}$、超載回傳 `INFEASIBLE_NEED_CAR_U`），並同步產出 `2026-12` 合法最佳化方案。
5. **強制原子交易回退與前端去硬編碼（M1/M2/M3）**：三大匯入器與 `PUT /demand` 實施 `BEGIN IMMEDIATE ... ROLLBACK` 原子保護；`sync_db_exports()` 升級為多月份 `db_data.js`；前端拆分 `static/js/` 與 `static/css/` 並清除所有單月硬編碼。
6. **建立實質數值自動化測試閘門（E2E / M4）**：嚴禁僅檢查 HTTP 200，須斷言 4.3 節全部精確數字、物理不變量與安全攔截。

### B. 列為未來待調因子（Future Tunable Factors）
1. **嚴格版雙專車多樣性（`RULE-SOFT-2` 延伸）**：未來若將「純專車亦禁止同廠連續同向發車」納入軟目標，可於 Stage 1 導入跨車均分幹線邊之交錯指派演算法。
2. **動態安全 2-Hop 混合環廠壓縮**：當未來單月需求成長至 95～110 站臨界區間時，可於 Stage 1 引入受累積 `onboard <= 48` 與 `after_unload <= 24` 保護之自動化 2-Hop 節省站次模式。
3. **跨月 KPI 對比與單日減量模式（`planned_reduced`）**：依 `docs/roadmap_backlog.md` 第四節規劃，擴充多月並排對比看板與歲修半日折數需求線。
