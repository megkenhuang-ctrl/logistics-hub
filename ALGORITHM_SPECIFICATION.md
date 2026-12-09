# 半導體廠區物流排程：動態兩階段最佳化演算法規格書 (Algorithm Specification)

> **定版基準**：`baseline-20261209`（對應核心引擎 [`backend/dynamic_scheduler.py`](file:///g:/我的雲端硬碟/AI/Logistics/backend/dynamic_scheduler.py)）  
> **架構定位**：支援任意 `YYYY-MM` 多月份蜂巢（`monthly_plans` / `demand_matrix` / `plan_schedules`）、動態可調求解參數（`solver_params.js`）與 `strict_loop=True` 物理不變量檢驗。

---

## 壹、 系統演進與基準資料契約

為釐清靜態基準與動態求解的關係，專案內嚴格區分兩類資料契約：

- **`2026-11` 黃金基準契約（`monthly_plans.status = 'published'`）**：
  - 保留 `plan_schedules`（`original / plan2 / plan3` 各 `236` 站）與 `schedules_plan3`（`236` 站）作為自動化單元測試固定基準（`100.0` 分、24H 需求 `5,742` 批、實際營運原基準 `5,952` 批／日均 `5,883.2` 批），嚴禁覆寫。
- **`2026-12` 實戰調度與多月份動態重算（`solve_month_schedules` / `optimize_month`）**：
  - 依據該月 `demand_matrix`（`2026-12` 為格式 2 單向委工轉往返＋嘉晶外廠 `6,454` 批）與使用者設定的 `solver_params`（`max_util_pct`、`demand_scale_pct`、`include_car_u`、`max_ops_stops_per_shift`、`dwell_by_fab`、`preload_break_mode`）即時重算 `plan2` 與 `plan3`（210 站、`98.2` 分、`6/6` 硬約束、`s1 = 0`）。
  - 測試驗證預設傳入 `sync_exports=False`，並於寫入正式庫前先經 `_persist_solution_to_temp_and_validate(..., strict_loop=True)` 在暫存副本完成全項稽核。

---

## 貳、 OR／LP 兩階段混合動態最佳化架構

針對多廠區（`8AB / 8CD / 8E / 8F / 8S 廠` 及外包 `嘉晶（篤行）`、`嘉晶（創新）`）、`5` 部正班車（可選含備援車 `Car U`）與 `22` 條有向走廊，將問題解耦為兩大階段：

### 1. Stage 1：歐拉閉迴路拓撲配比與統一邊際競標

- **Stage 1A｜對稱下界強制配額**：
  - 對每條無向需求走廊依 `max_util_pct` 核算 24H 最低往返趟數（日／夜對稱且每班 $\ge 1$ 趟），優先派給直屬母港專車（`rt`，48 批），不足時採內廠 3 站三角小環車（`tri`）或 4 站跨區外派（`exc`）；若超出車隊物理工時天花板則回傳 `INFEASIBLE_NEED_CAR_U`。
- **Stage 1.5A / 1.5B｜跨車均衡與統一邊際競標（`_fill_delta_z2`）**：
  - 將**新開專車（`rt`）**、**雙走廊併載小環車（`tri24`，依需求配 `12～24` 批）**、**新建跨走廊環廠（`tri_od`：`H➔u➔v➔H`）**與**既有專車增量改道環廠（`tri_od_ext`）**置於同一邊際效益尺度比較，並穿插跨車共端點移轉與三車環狀長短程對調。
  - **減容安全緩衝（`convert_util_ratio`）**：對會削減現有運能的 `tri24` 與 `tri_od_ext`，強制對應有向走廊不得超出 $U_{\text{buf}} = \min(U_{\max}, \max(0.70, U_{\max} - 0.08))$（`85%` 紅線時上限 `77.0%`），避免在低負載將高頻主幹走廊抽乾至紅線邊緣；同時計入半減容損耗與 `max(0, ...)` 有向計數。
  - **班別意識班距與日夜環廠均衡**：`_od_marginal_benefit` 以 $\max(1.35 \cdot \frac{1440}{n_{24h}},\; \frac{720}{n_{\text{shift}}})$ 估算最長班距與超標偏差 $d_{od}^+$（軟上限 $G = 480.0$ 分、權重 `0.015`），並搭配單車連環遞減（`0.75**k`）與日夜環廠均衡係數（`0.70`），防止夜間與單車過度集中。

### 2. Stage 2：班序相位、多起點目標規劃搜尋與泊位微調

1. **線性／目標規劃數學表達（單位：分鐘）**：
   - **時間軸目標函數**：
     $$\min\; \text{obj} = 1.0\,\bar{L}_{total} + 0.35\,\bar{G}_{max} + 0.02\,\frac{\sum D_{od}\,d_{od}^+}{\sum D_{od}} + 0.35\,B_{fleet} + 1.0\,s_2$$
     其中 $\bar{L}_{total}$ 為需求加權真實總待運（等車平方期望＋在車時間）、$\bar{G}_{max}$ 為需求加權最長班距、$d_{od}^+ = \max(0, G_{od} - 480)$、$B_{fleet}$ 為全隊最大無車空窗、$s_2$ 為連續同向發車警告數。
2. **Hard vs. Soft 階層與 Trade-off 優先序**：
   - **硬性限制式（Feasible Region，`6/6` 必達）**：車載 `≤ 48` 批、環廠下游 2-Hop 卸後在途 `≤ 24` 批、12H 覆蓋 $\ge 1$、走廊利用率 `U ≤ max_util_pct`、雙 `60m` 專屬停車區休息（嘉晶 `0` 休息）、物理工時剛性與母港閉合。
   - **排序優先序**：`6/6 硬約束` ＞ `泊位衝突 s_1 == 0`（含 `Car U` 首站 `CAR_U_START_OFFSET_MINS = 10` 錯峰）＞ `目標規劃綜合指標` ＞ `soft_2` 連班警告。
3. **多起點搜尋與冷門走廊搬移**：
   - 以 `STAGE2_GAP_PROFILES = (0.0, 0.25, 0.5)` 自 Stage 1.5 初始序重啟 3 次正反交錯座標搜尋；非零起點於搜尋期間加入等權最長班距偏差與斷料走廊（$> 600$ 分）單趟抽插鄰域（`_starving_ods`）。
   - 最終以統一準則 `(dock_confs, obj + 0.25 * mean_starve_excess)` 擇優；若主搜尋後仍殘餘 `s_1 > 0`，才觸發 `allow_multi_reserve / quick_borrow_fwd` 衝突補救通道。

---

## 參、 `baseline-20261209` 實測基準表現

- **`11/11` 雙維度回歸閘門（[benchmark_regression.py](file:///g:/我的雲端硬碟/AI/Logistics/backend/tests/benchmark_regression.py)，統一經 `demand_scale_pct` 口徑）全過**：
  - `11月 100% / 60% (15m)`：`78.6 / 77.0` 分（`maxU = 76.7% / 67.1%`、`s1 = 0`）
  - `11月 100% / 60% (23/35m 實測停靠)`：`106.7 / 98.3` 分（`60%` 較 `100%` 單調降載、環 `6` / 小 `42`、`maxU = 76.9%`、`8AB→8F` 最長班距 `170 分`）
  - `11月 100% (25/40m 現場中位數, 含 Car U)`：**`96.2` 分、`s1 = 0`**；`60% (5 車)`：**`100.6` 分、`maxU = 76.9%`**
  - `12月 80% / 60% (15m)`：`79.1 / 81.4` 分；`12月 80% (25/40m, 100%預載)` / `60% (85%無預載)`：`113.4 / 111.1` 分（全數 `s1 = 0`）
- **正式庫雙月驗收**：`2026-11`（`schedules_plan3`）`100.0 分 / 6/6`；`2026-12`（`plan3 --strict-loop`）`98.2 分 / 6/6 / s1=0 / maxU=92.5%`。
