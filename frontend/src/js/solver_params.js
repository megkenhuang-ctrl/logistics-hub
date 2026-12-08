/**
 * 運輸需求與求解 — 月度求解參數設定模組 (Solver Params Card)
 * - 走廊負載紅線 U_max (65% ~ 100%，預設 85%)
 * - 7 大廠區獨立裝卸時間 dwell_by_fab (≥15m) + 快速範本
 * - 支援車 Car U 參與最佳化：預設僅 Car A~E (5車) / 啟用 Car U (6車)
 * - 單班營運站數上限（不含休息）：不限 / 18~25 站 (預設 23)
 * - 需求預估校正係數 (60% ~ 100%，預設 100%)
 * - 1 秒工時天花板即時預檢 + 套用並重新求解
 */
(function (global) {
  'use strict';

  const FAB_LIST = [
    { key: 'FAB8AB', label: '8AB 廠' },
    { key: 'FAB8CD', label: '8CD 廠' },
    { key: 'FAB8E', label: '8E 廠' },
    { key: 'FAB8F', label: '8F 廠' },
    { key: 'FAB8S', label: '8S 廠' },
    { key: '嘉晶創新', label: '嘉晶(創新)' },
    { key: '嘉晶篤行', label: '嘉晶(篤行)' },
  ];

  const DEFAULT_DWELL_BY_FAB = {
    FAB8AB: 15,
    FAB8CD: 15,
    FAB8E: 15,
    FAB8F: 15,
    FAB8S: 15,
    '嘉晶創新': 15,
    '嘉晶篤行': 15,
  };

  const DEFAULT_PARAMS = {
    max_util_pct: 85,
    inner_dwell_mode: 'compact_15',
    include_car_u: false,
    max_ops_stops_per_shift: 0,
    demand_scale_pct: 100,
    preload_break_mode: true,
    dwell_by_fab: { ...DEFAULT_DWELL_BY_FAB },
  };

  let pState = {
    yearMonth: '',
    expanded: false,
    isSolving: false,
    saved: { ...DEFAULT_PARAMS, dwell_by_fab: { ...DEFAULT_DWELL_BY_FAB } },
    curr: { ...DEFAULT_PARAMS, dwell_by_fab: { ...DEFAULT_DWELL_BY_FAB } },
  };

  function _esc(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function _norm(raw) {
    const s = raw || {};
    let util = Number(s.max_util_pct);
    if (!Number.isFinite(util)) util = 85;
    util = Math.round(Math.max(65, Math.min(100, util)) * 10) / 10;
    const dwellMode = s.inner_dwell_mode === 'comfort_25' ? 'comfort_25' : 'compact_15';
    const incU = Boolean(s.include_car_u);

    let maxOps = parseInt(s.max_ops_stops_per_shift, 10);
    if (!Number.isFinite(maxOps) || maxOps <= 0) {
      maxOps = 0;
    } else {
      maxOps = Math.max(18, Math.min(25, maxOps));
    }

    let dscale = Number(s.demand_scale_pct);
    if (!Number.isFinite(dscale)) dscale = 100;
    dscale = Math.round(Math.max(60, Math.min(100, dscale)) * 10) / 10;

    const rawD = s.dwell_by_fab || {};
    const dMap = {};
    for (const f of FAB_LIST) {
      let dv = parseInt(rawD[f.key], 10);
      if (!Number.isFinite(dv)) {
        dv = (dwellMode === 'comfort_25' && f.key.startsWith('FAB8')) ? 25 : 15;
      }
      dMap[f.key] = Math.max(15, Math.min(60, dv));
    }

    return {
      max_util_pct: util,
      inner_dwell_mode: dwellMode,
      include_car_u: incU,
      max_ops_stops_per_shift: maxOps,
      demand_scale_pct: dscale,
      preload_break_mode: Boolean(s.preload_break_mode),
      dwell_by_fab: dMap,
    };
  }

  function _transitEst(u, v) {
    const near5 = new Set(['FAB8AB|FAB8CD', 'FAB8AB|FAB8F', 'FAB8CD|FAB8F']);
    const pair = [u, v].sort().join('|');
    if (near5.has(pair)) return 5;
    if (u.startsWith('嘉晶') || v.startsWith('嘉晶')) return 15;
    return 10;
  }

  function _estimateWorkload(ym, params) {
    const ctx = global.LogisticsMonthCtx;
    const bundle = ctx && ctx.state.monthDetails && ctx.state.monthDetails[ym];
    const dm = (bundle && bundle.demand_matrix) || [];
    const corridors = {};
    for (const r of dm) {
      const d = Number(r.demand_batches || 0);
      if (d <= 0 || !r.from_fab || !r.to_fab || r.from_fab === r.to_fab) continue;
      const k = [r.from_fab, r.to_fab].sort().join('|');
      corridors[k] = Math.max(corridors[k] || 0, d);
    }
    const uRatio = params.max_util_pct / 100.0;
    const sRatio = params.demand_scale_pct / 100.0;
    const dMap = params.dwell_by_fab || DEFAULT_DWELL_BY_FAB;
    let estMins = 0;
    let minTrips24h = 0;
    for (const [k, d] of Object.entries(corridors)) {
      const [u, v] = k.split('|');
      const effD = params.demand_scale_pct < 100 ? Math.max(1, Math.ceil(d * sRatio)) : d;
      let t24 = Math.max(2, Math.ceil(effD / (uRatio * 48.0)));
      if (t24 % 2 === 1) t24 += 1;
      const kDay = t24 / 2;
      const rtCost = (dMap[u] || 15) + (dMap[v] || 15) + 2 * _transitEst(u, v);
      estMins += kDay * rtCost * 2;
      minTrips24h += t24;
    }
    const ceilingMins = (params.include_car_u ? 6 : 5) * (params.preload_break_mode ? 600 : 570) * 2;
    const pct = ceilingMins > 0 ? Math.round((estMins / ceilingMins) * 1000) / 10 : 0;
    return { minTrips24h, estMins, ceilingMins, pct };
  }

  function _isDirty() {
    if (
      pState.curr.max_util_pct !== pState.saved.max_util_pct
      || pState.curr.inner_dwell_mode !== pState.saved.inner_dwell_mode
      || pState.curr.include_car_u !== pState.saved.include_car_u
      || pState.curr.max_ops_stops_per_shift !== pState.saved.max_ops_stops_per_shift
      || pState.curr.demand_scale_pct !== pState.saved.demand_scale_pct
      || pState.curr.preload_break_mode !== pState.saved.preload_break_mode
    ) return true;
    for (const f of FAB_LIST) {
      if ((pState.curr.dwell_by_fab || {})[f.key] !== (pState.saved.dwell_by_fab || {})[f.key]) return true;
    }
    return false;
  }

  function loadForMonth(ym) {
    const ctx = global.LogisticsMonthCtx;
    const meta = (ctx && ctx.state.monthsMeta && ctx.state.monthsMeta[ym]) || {};
    const p = _norm(meta.solver_params);
    pState.yearMonth = ym;
    pState.saved = { ...p, dwell_by_fab: { ...p.dwell_by_fab } };
    pState.curr = { ...p, dwell_by_fab: { ...p.dwell_by_fab } };
    render();
  }

  function toggleExpand() {
    pState.expanded = !pState.expanded;
    render();
  }

  function setUtil(val) {
    const num = Number(val);
    if (!Number.isFinite(num)) return;
    pState.curr.max_util_pct = Math.round(Math.max(65, Math.min(100, num)) * 10) / 10;
    render();
  }

  function setIncludeCarU(flag) {
    pState.curr.include_car_u = !!flag;
    render();
  }

  function setMaxOps(val) {
    let n = parseInt(val, 10);
    if (!Number.isFinite(n) || n <= 0) {
      pState.curr.max_ops_stops_per_shift = 0;
    } else {
      pState.curr.max_ops_stops_per_shift = Math.max(18, Math.min(25, n));
    }
    render();
  }

  function setDemandScale(val) {
    const num = Number(val);
    if (!Number.isFinite(num)) return;
    pState.curr.demand_scale_pct = Math.round(Math.max(60, Math.min(100, num)) * 10) / 10;
    render();
  }

  function setPreloadBreak(flag) {
    pState.curr.preload_break_mode = !!flag;
    render();
  }

  function setFabDwell(fabKey, val) {
    let n = parseInt(val, 10);
    if (!Number.isFinite(n)) n = 15;
    n = Math.max(15, Math.min(60, n));
    if (!pState.curr.dwell_by_fab) pState.curr.dwell_by_fab = { ...DEFAULT_DWELL_BY_FAB };
    pState.curr.dwell_by_fab[fabKey] = n;
    const allInner25Plus = ['FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S'].every(k => pState.curr.dwell_by_fab[k] >= 23);
    pState.curr.inner_dwell_mode = allInner25Plus ? 'comfort_25' : 'compact_15';
    render();
  }

  function applyDwellPreset(preset) {
    if (preset === '8s_45_inner_25') {
      pState.curr.inner_dwell_mode = 'comfort_25';
      pState.curr.dwell_by_fab = {
        FAB8AB: 25, FAB8CD: 25, FAB8E: 25, FAB8F: 25, FAB8S: 45,
        '嘉晶創新': 15, '嘉晶篤行': 15,
      };
    } else {
      pState.curr.inner_dwell_mode = 'compact_15';
      pState.curr.dwell_by_fab = { ...DEFAULT_DWELL_BY_FAB };
    }
    render();
  }

  function resetDefaults() {
    pState.curr = { ...DEFAULT_PARAMS, dwell_by_fab: { ...DEFAULT_DWELL_BY_FAB } };
    render();
  }

  async function applyAndSolve() {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || ctx.state.offlineMode || pState.isSolving) return;
    const ym = pState.yearMonth || ctx.state.activeMonth;
    if (!ym) return;

    const params = _norm(pState.curr);
    pState.isSolving = true;
    render();

    try {
      const resp = await apiFetch(`/api/months/${encodeURIComponent(ym)}/optimize`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ plan_code: 'both', solver_params: params }),
      });
      const res = await resp.json();
      if (!resp.ok || res.feasible === false) {
        const msg = res.message || res.error || '目前參數組合無可行解，請放寬負載紅線、調降需求校正或啟用 Car U';
        if (global.LogisticsMonthlyHub && global.LogisticsMonthlyHub.showToast) {
          global.LogisticsMonthlyHub.showToast(`求解未通過（${ym}）：${msg}`, 'error');
        } else {
          global.alert(msg);
        }
        return;
      }
      pState.saved = { ...params, dwell_by_fab: { ...params.dwell_by_fab } };
      pState.curr = { ...params, dwell_by_fab: { ...params.dwell_by_fab } };
      await ctx.refreshMonthsList(ym);
      await ctx.setMonth(ym);
      if (typeof global.setActualOpsBaseTable === 'function') {
        global.setActualOpsBaseTable('schedules_plan3');
      }
      const p3 = res.plan3 || res;
      const sc = p3.score !== undefined ? `${p3.score} 分` : '完成';
      const hp = p3.hard_pass_count !== undefined ? `（${p3.hard_pass_count}/6 硬約束通過）` : '';
      if (global.LogisticsMonthlyHub && global.LogisticsMonthlyHub.showToast) {
        global.LogisticsMonthlyHub.showToast(`✅ 已套用參數並完成求解（${ym}）：稽核 ${sc}${hp}`, 'success');
      }
    } catch (err) {
      if (global.LogisticsMonthlyHub && global.LogisticsMonthlyHub.showToast) {
        global.LogisticsMonthlyHub.showToast(`套用參數求解失敗：${err.message}`, 'error');
      }
    } finally {
      pState.isSolving = false;
      render();
    }
  }

  function render() {
    const mount = document.getElementById('solverParamsMount');
    if (!mount) return;
    const ym = pState.yearMonth || (global.LogisticsMonthCtx && global.LogisticsMonthCtx.state.activeMonth) || '';
    if (!ym) return;

    const p = pState.curr;
    const dMap = p.dwell_by_fab || DEFAULT_DWELL_BY_FAB;
    const dirty = _isDirty();
    const est = _estimateWorkload(ym, p);
    const estCls = est.pct > 100
      ? 'bg-rose-950/60 border-rose-500/50 text-rose-200'
      : (est.pct > 90 ? 'bg-amber-950/50 border-amber-500/40 text-amber-200' : 'bg-emerald-950/40 border-emerald-500/40 text-emerald-200');
    const estWarn = est.pct > 100
      ? '⚠️ 預估工時已超出車隊上限，建議放寬負載紅線、調降需求校正或啟用 Car U。'
      : (p.demand_scale_pct < 80
        ? '🟡 已套用低於 80% 之需求校正，請確認現場實際貨量符合折減水位。'
        : (est.pct > 90 ? '🟡 預估工時接近飽和邊界，求解將自動優化車次配置。' : '🟢 預估工時充裕，具備完整可行解空間。'));

    const dwellSummary = dMap.FAB8S >= 40
      ? `8S ${dMap.FAB8S}m / 8AB~8F ${dMap.FAB8AB}m`
      : (p.inner_dwell_mode === 'comfort_25' ? '寬裕 25±2m' : '緊湊 15m');
    const fleetTxt = p.include_car_u ? 'Car A～E + Car U (6車)' : '僅 Car A～E (5車)';
    const opsTxt = p.max_ops_stops_per_shift > 0 ? `上限 ${p.max_ops_stops_per_shift} 站` : '不限';

    const fabInputsHtml = FAB_LIST.map(f => `
      <div class="p-2.5 rounded-lg bg-slate-950/80 border border-slate-800 flex flex-col gap-1">
        <label class="text-[11px] font-semibold text-slate-300">${_esc(f.label)}</label>
        <div class="flex items-center gap-1">
          <input type="number" min="15" max="60" step="1" value="${dMap[f.key] ?? 15}" onchange="LogisticsSolverParams.setFabDwell('${_esc(f.key)}', this.value)" class="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-xs font-mono font-bold text-emerald-300 text-center outline-none focus:border-cyan-400">
          <span class="text-[10px] text-slate-500">分</span>
        </div>
      </div>
    `).join('');

    mount.innerHTML = `
      <div class="bg-slate-800/95 border ${dirty ? 'border-amber-500/60' : 'border-slate-700'} rounded-2xl overflow-hidden shadow-lg">
        <div class="px-5 py-3 bg-slate-900/80 flex flex-wrap items-center justify-between gap-3">
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <span class="font-bold text-white flex items-center gap-1.5">
              <i class="fa-solid fa-sliders text-cyan-400"></i>
              <span>求解參數設定 (${_esc(ym)})</span>
            </span>
            <span class="px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-cyan-300 font-mono">紅線 ${p.max_util_pct}%</span>
            <span class="px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-emerald-300 font-mono">作業 ${dwellSummary}</span>
            <span class="px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-purple-300 font-mono">${fleetTxt}</span>
            <span class="px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-amber-300 font-mono">單班站限 ${opsTxt}</span>
            <span class="px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-sky-300 font-mono">需求校正 ${p.demand_scale_pct}%</span>
            ${p.preload_break_mode ? '<span class="px-2 py-0.5 rounded bg-emerald-950/70 border border-emerald-500/40 text-emerald-300 font-mono">午休預載+交接含卸(+30m)</span>' : ''}
            ${dirty ? '<span class="px-2 py-0.5 rounded bg-amber-500/20 text-amber-300 border border-amber-500/40 font-bold">尚未套用</span>' : ''}
          </div>
          <div class="flex items-center gap-2 text-xs">
            <button type="button" onclick="LogisticsSolverParams.toggleExpand()" class="px-3 py-1 rounded-lg bg-slate-700 hover:bg-slate-600 text-slate-200 font-semibold border border-slate-600 transition">
              ${pState.expanded ? '收合設定 ▲' : '調整參數 ▾'}
            </button>
            <button type="button" onclick="LogisticsSolverParams.applyAndSolve()" ${pState.isSolving ? 'disabled' : ''} class="px-3.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-bold transition disabled:opacity-50">
              ${pState.isSolving ? '<i class="fa-solid fa-spinner fa-spin mr-1"></i>求解中...' : (dirty ? '⚡ 套用參數並重新求解' : '⚡ 重新求解')}
            </button>
          </div>
        </div>

        ${pState.expanded ? `
        <div class="p-5 border-t border-slate-700/80 space-y-4 text-xs">
          <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
            <!-- 1. U_max -->
            <div class="p-3.5 rounded-xl bg-slate-900/90 border border-slate-700/80 space-y-2">
              <div class="flex items-center justify-between">
                <span class="font-bold text-slate-200">1. 走廊負載紅線</span>
                <span class="font-mono font-bold text-cyan-300">${p.max_util_pct}%</span>
              </div>
              <input type="range" min="65" max="100" step="1" value="${p.max_util_pct}" oninput="LogisticsSolverParams.setUtil(this.value)" class="w-full accent-cyan-400 cursor-pointer">
              <div class="flex items-center justify-between text-[11px] text-slate-400">
                <span>65% (高緩衝)</span>
                <span class="text-slate-300">安全緩衝 <b>${(100 - p.max_util_pct).toFixed(0)}%</b></span>
                <span>100%</span>
              </div>
            </div>

            <!-- 2. Demand Scale -->
            <div class="p-3.5 rounded-xl bg-slate-900/90 border border-slate-700/80 space-y-2">
              <div class="flex items-center justify-between">
                <span class="font-bold text-slate-200">2. 需求預估校正係數</span>
                <span class="font-mono font-bold text-sky-300">${p.demand_scale_pct}%</span>
              </div>
              <input type="range" min="60" max="100" step="1" value="${p.demand_scale_pct}" oninput="LogisticsSolverParams.setDemandScale(this.value)" class="w-full accent-sky-400 cursor-pointer">
              <div class="flex items-center justify-between text-[11px] text-slate-400">
                <span>60% (防高估)</span>
                <span>100% (原表)</span>
              </div>
            </div>

            <!-- 3. Car U Option -->
            <div class="p-3.5 rounded-xl bg-slate-900/90 border border-slate-700/80 space-y-2">
              <div class="font-bold text-slate-200">3. 支援車 Car U 參與求解</div>
              <div class="grid grid-cols-2 gap-1.5">
                <button type="button" onclick="LogisticsSolverParams.setIncludeCarU(false)" class="py-2 px-2 rounded-lg font-bold border transition ${!p.include_car_u ? 'bg-indigo-600 border-indigo-400 text-white' : 'bg-slate-800 border-slate-700 text-slate-400 hover:text-white'}">僅 A～E (5車)</button>
                <button type="button" onclick="LogisticsSolverParams.setIncludeCarU(true)" class="py-2 px-2 rounded-lg font-bold border transition ${p.include_car_u ? 'bg-purple-600 border-purple-400 text-white' : 'bg-slate-800 border-slate-700 text-slate-400 hover:text-white'}">啟用 Car U (6車)</button>
              </div>
              <div class="text-[11px] text-slate-400">預設僅算正班 5 車；啟用後為 6 車編制。</div>
            </div>

            <!-- 4. Max Operational Stops per Shift -->
            <div class="p-3.5 rounded-xl bg-slate-900/90 border border-slate-700/80 space-y-2">
              <div class="flex items-center justify-between">
                <span class="font-bold text-slate-200">4. 單班營運站上限</span>
                <span class="font-mono font-bold text-amber-300">${opsTxt}</span>
              </div>
              <div class="flex items-center gap-2">
                <button type="button" onclick="LogisticsSolverParams.setMaxOps(0)" class="px-2.5 py-1.5 rounded-lg font-bold border text-[11px] shrink-0 ${p.max_ops_stops_per_shift === 0 ? 'bg-slate-600 border-slate-400 text-white' : 'bg-slate-800 border-slate-700 text-slate-400'}">不限</button>
                <button type="button" onclick="LogisticsSolverParams.setMaxOps(23)" class="px-2.5 py-1.5 rounded-lg font-bold border text-[11px] shrink-0 ${p.max_ops_stops_per_shift > 0 ? 'bg-amber-600 border-amber-400 text-white' : 'bg-slate-800 border-slate-700 text-slate-400'}">啟用上限</button>
                <input type="range" min="18" max="25" step="1" value="${p.max_ops_stops_per_shift > 0 ? p.max_ops_stops_per_shift : 23}" oninput="LogisticsSolverParams.setMaxOps(this.value)" class="w-full accent-amber-400 cursor-pointer">
              </div>
              <div class="text-[11px] text-slate-400">範圍 18～25 站（預設 23 站，不含休息）。</div>
            </div>
          </div>

          <!-- 5. Per-Fab Dwell Times & Preload Break Mode -->
          <div class="p-3.5 rounded-xl bg-slate-900/90 border border-slate-700/80 space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="font-bold text-slate-200">5. 各廠區站內裝卸作業時間（分鐘，下限 ≥ 15m）</span>
              <div class="flex flex-wrap items-center gap-2 text-[11px]">
                <label class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-slate-800 border border-slate-700 text-emerald-300 font-semibold cursor-pointer select-none" title="取消午/晚餐前母港淨空15m(改採午休預載)，並將班末15m併入60m交接，每車每班釋出+30分鐘">
                  <input type="checkbox" ${p.preload_break_mode ? 'checked' : ''} onchange="LogisticsSolverParams.setPreloadBreak(this.checked)" class="accent-emerald-400">
                  <span>午休預載＋交接含卸 (+30m/班)</span>
                </label>
                <button type="button" onclick="LogisticsSolverParams.applyDwellPreset('compact_15')" class="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-cyan-300 border border-slate-700 font-semibold">全廠 15m 緊湊</button>
                <button type="button" onclick="LogisticsSolverParams.applyDwellPreset('8s_45_inner_25')" class="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-emerald-300 border border-slate-700 font-semibold">套用 8S=45m / 8AB~8F=25m</button>
              </div>
            </div>
            <div class="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2.5">
              ${fabInputsHtml}
            </div>
          </div>

          <div class="px-4 py-2.5 rounded-xl border ${estCls} flex flex-wrap items-center justify-between gap-2">
            <span>${estWarn}</span>
            <div class="flex items-center gap-3 font-mono text-[11px]">
              <span>預估工時：<b>${est.estMins.toLocaleString()}</b> / ${est.ceilingMins.toLocaleString()} 分 (${est.pct}%)</span>
              <button type="button" onclick="LogisticsSolverParams.resetDefaults()" class="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-600 font-sans font-semibold">恢復預設</button>
            </div>
          </div>
        </div>
        ` : ''}
      </div>
    `;
  }

  global.addEventListener('logistics:month-changed', (ev) => {
    if (ev.detail && ev.detail.yearMonth) {
      loadForMonth(ev.detail.yearMonth);
    }
  });

  function getCurrentParams() {
    return _norm(pState.curr);
  }

  global.LogisticsSolverParams = {
    loadForMonth,
    getCurrentParams,
    toggleExpand,
    setUtil,
    setIncludeCarU,
    setMaxOps,
    setDemandScale,
    setPreloadBreak,
    setFabDwell,
    applyDwellPreset,
    resetDefaults,
    applyAndSolve,
    render,
  };
})(window);
