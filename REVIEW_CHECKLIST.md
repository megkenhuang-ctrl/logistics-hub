# 半導體廠區跨廠物流排程系統 — 驗收與合規審查檢核表 (Project Review Checklist)

> **定版基準**：`baseline-20261209`  
> **核心求解引擎**：[`backend/dynamic_scheduler.py`](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py)  
> **自動化稽核引擎**：[`backend/validator.py`](file:///g:/我的雲端硬碟/AI/Logistics/backend/validator.py)  
> **回歸測試套件**：[`backend/tests/test_m1_migration_and_engines.py`](file:///g:/我的雲端硬碟/AI/Logistics/backend/tests/test_m1_migration_and_engines.py)、[`backend/tests/benchmark_regression.py`](file:///g:/我的雲端硬碟/AI/Logistics/backend/tests/benchmark_regression.py)

---

## 一、 硬性限制條件檢核（Hard Constraints — 100% 剛性必達）

| 檢核編號 | 審查項目 | 規格與量化判定標準 | `2026-11` (`schedules_plan3`) | `2026-12` (`plan3 --strict-loop`) |
| :--- | :--- | :--- | :---: | :---: |
| **CHK-H01** | **車廂物理容量極限** | 4 籠車 × 12 儲位 = **48 批上限**；離站載量 $\le 48$ 批 | ✅ PASS | ✅ PASS |
| **CHK-H02** | **環廠滾動裝載與 2-Hop 保底空間** | 首站允許 48 批；下 1、2 站卸後在途 $\le 24$ 批（保底 $\ge 24$ 批空位）；倒數第 2 站允許 48 批直達淨空 | ✅ PASS | ✅ PASS |
| **CHK-H03** | **OD 走廊每 12H 至少服務 1 趟** | 有需求走廊於日班（12H）與夜班（12H）各自服務 $\ge 1$ 趟，零跨班斷料 | ✅ PASS | ✅ PASS |
| **CHK-H04** | **走廊利用率紅線與低負載緩衝** | 不得超過當月 `max_util_pct`（基準 `≤ 85.0%`）；`60%` 低負載減容另卡控 `convert_util_ratio`（回歸鎖定 `maxU ≤ 78.5%`） | ✅ PASS (`最高 84.7%`) | ✅ PASS (`最高 92.5%` / 100% 設定) |
| **CHK-H05** | **司機休息足額保障與外廠禁休** | 午/晚餐 60 分鐘、跨班交接 60 分鐘；外包 **`嘉晶（創新）`**、**`嘉晶（篤行）`** 嚴禁安排休息 | ✅ PASS | ✅ PASS |
| **CHK-H06** | **休息移至專屬停車區（不佔泊位）** | 所有 `is_break = 1` 站次標註移至本廠專屬停車區／司機休息室旁 | ✅ PASS (`20/20`) | ✅ PASS (`20/20`) |
| **CHK-H07** | **行車與裝卸工時物理剛性** | 鄰近 5m、跨區 10m、嘉晶外廠 15m；裝卸 $\ge 15\text{m}$ 不可壓縮；每車起訖同一母港歐拉閉合 | ✅ PASS (`0` 違規) | ✅ PASS (`0` 違規) |

---

## 二、 軟性指標與時空目標規劃檢核（Soft Constraints & Multi-Start）

| 檢核編號 | 審查項目 | 判定標準與目標權重 | `2026-11` (`schedules_plan3`) | `2026-12` (`plan3`) |
| :--- | :--- | :--- | :---: | :---: |
| **CHK-S01** | **碼頭進站間隔 $\ge 10$ 分鐘** | 同廠區相鄰車進站 $\|t^{\text{arr}}_{c_1} - t^{\text{arr}}_{c_2}\| \ge 10\text{m}$（`Car U` 啟用時首站偏置 `CAR_U_START_OFFSET_MINS = 10`） | ✅ **0 衝突** (100.0) | ✅ **0 衝突** (100.0) |
| **CHK-S02** | **出發目的地連續兩班不重複** | 同廠區先後離站不連續重複前往同目的廠（Stage 2 目標權重 `W_SOFT2_GOAL = 1.0`） | ✅ **0 警告** (100.0) | ⚠️ **3 警告** (88.0 / 總分 **98.2**) |
| **CHK-O01** | **24H 真實總待運與斷料守護** | 目標規劃 `1.0·總待運 + 0.35·加權最長班距 + 0.02·(ΣD·d⁺/ΣD) + 0.35·空窗 + 1.0·s2` ＋ 3 起點多起點搜尋擇優 | 總待運 `111.2 分` | 總待運 `121.4 分`（空窗 `51 分`） |

---

## 三、 每次改版強制三維度強檢門檻（Code / Security / UI & UX + Regression）

| 檢核編號 | 審查維度 | 強制標準 | 驗證方式／門檻 |
| :--- | :--- | :--- | :--- |
| **CHK-R01** | **Code Review** | AST 0 錯誤、0 重複函式、0 偽裝寫死月份、標準廠名 **`8AB / 8CD / 8E / 8F / 8S 廠`**（0 舊版 `晶圓八廠` 殘留） | `validator.py` 自動稽核 PASS |
| **CHK-R02** | **Security Review** | SQL `?` 參數化 100%、`ALLOWED_TABLES` / `commonpath` 防護啟用、0 硬編碼密鑰、Origin 寫入檢查 | `validator.py` ＋ `test_m1` SQLi 測試 PASS |
| **CHK-R03** | **UI & UX Review** | 雙模資料一致（`logistics.db` $\leftrightarrow$ `frontend/public/snapshot/db_data.js` & `db_export.json`）、停車區標示齊全、單一戰情室 `frontend/index.html` | `validator.py` ＋ `scripts/sync_snapshot.py` PASS |
| **CHK-G01** | **跨月與引擎整合測試** | 多月建檔、28/29/30/31 天動態月曆、月度車牌輪調、`2026-11 published` 基準保護 | `test_m1_migration_and_engines.py` **14/14 OK** |
| **CHK-G02** | **11 情境雙維度回歸閘門** | `sync_exports=False` 無副作用、`demand_scale_pct` 統一口徑、全情境 `s1 == 0`、`60%` 維持 `maxU ≤ 78.5%`、總待運與最差班距雙棘輪 | `benchmark_regression.py` **11/11 PASS** |
