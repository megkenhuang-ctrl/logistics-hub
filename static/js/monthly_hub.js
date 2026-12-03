/**
 * 月度總控台 (Monthly Hub) - 呈現運輸需求 / 司機班表 / 排程稽核三大就緒卡
 */
(function (global) {
  'use strict';

  function renderMonthlyHub(detail) {
    const container = document.getElementById('monthlyHubStrip');
    if (!container || !global.LogisticsMonthCtx) return;

    const ctx = global.LogisticsMonthCtx;
    const ym = (detail && detail.yearMonth) || ctx.state.activeMonth;
    if (!ym) return;

    const meta = ctx.state.monthsMeta[ym] || {};
    const bundle = (detail && detail.bundle) || ctx.state.monthDetails[ym] || {};
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatNum;

    const daysCnt = meta.days_in_month || ctx.daysInMonth(ym);
    const demRaw = bundle.demand_raw || {};
    const totDem = demRaw.total_24h_batches ?? meta.total_demand_24h ?? 0;
    const fmtLabel = demRaw.input_format === 'format2_6x6' ? '格式 2 (6×6 委工)' : '格式 1 (7×7 對稱)';
    const lotSize = demRaw.lot_size || meta.lot_size || 22;

    const rosObj = bundle.roster || {};
    const rosRows = rosObj.rows || bundle.driver_roster || [];
    const plateMap = rosObj.plate_map || meta.plate_map || {};
    const streakWarns = rosObj.streak_warnings || [];
    const carUSummary = rosObj.car_u_summary || {};
    const suspDays = (bundle.daily_ops_calendar || []).filter(d => d.ops_mode === 'planned_suspend').length;

    const score = meta.latest_score;
    const hardPass = meta.hard_pass_count;
    const statusBadge = meta.status === 'audited'
      ? '<span class="px-2 py-0.5 rounded-full text-[11px] bg-emerald-500/20 text-emerald-300 border border-emerald-500/40 font-bold">🟢 已稽核通過</span>'
      : '<span class="px-2 py-0.5 rounded-full text-[11px] bg-amber-500/20 text-amber-300 border border-amber-500/40 font-bold">🟡 草稿待最佳化</span>';

    const plateSample = plateMap.Car_A ? `Car A: ${esc(plateMap.Car_A)}` : '車牌待綁定';
    const warnHtml = streakWarns.length
      ? `<span class="text-amber-300 font-semibold">⚠️ ${streakWarns.map(w => `${esc(w.driver)}連${w.days || w.streak_days}天`).join('、')}</span>`
      : '<span class="text-emerald-400">🟢 零連續超標告警</span>';

    container.innerHTML = `
      <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div class="bg-slate-800/90 border border-cyan-500/30 rounded-2xl p-4 shadow-lg flex flex-col justify-between">
          <div class="flex items-center justify-between">
            <span class="text-xs font-bold text-cyan-300 flex items-center gap-1.5">
              <i class="fa-solid fa-boxes-stacked"></i> 1. 運輸需求就緒狀態 (${esc(ym)})
            </span>
            <span class="text-[11px] px-2 py-0.5 rounded bg-cyan-500/15 text-cyan-200 border border-cyan-500/30 font-mono">${esc(fmtLabel)}</span>
          </div>
          <div class="mt-2 flex items-baseline gap-2">
            <span class="text-2xl font-black text-white font-mono tabular-nums">${fmt(totDem)}</span>
            <span class="text-xs text-slate-400">批/24H (Lot Size=${esc(lotSize)})</span>
          </div>
          <div class="mt-2 text-[11px] text-slate-400 flex items-center justify-between">
            <span>來源格式：${esc(fmtLabel)}</span>
            <button onclick="switchTab('tab-demand')" class="text-cyan-400 hover:text-cyan-300 font-bold">線上編輯 ➔</button>
          </div>
        </div>

        <div class="bg-slate-800/90 border border-amber-500/30 rounded-2xl p-4 shadow-lg flex flex-col justify-between">
          <div class="flex items-center justify-between">
            <span class="text-xs font-bold text-amber-300 flex items-center gap-1.5">
              <i class="fa-solid fa-id-card-clip"></i> 2. 司機班表與日曆 (${daysCnt} 天)
            </span>
            <span class="text-[11px] px-2 py-0.5 rounded bg-slate-900 text-slate-300 border border-slate-700 font-mono">${esc(plateSample)}</span>
          </div>
          <div class="mt-2 flex items-baseline gap-2">
            <span class="text-2xl font-black text-white font-mono tabular-nums">${fmt(rosRows.length)}</span>
            <span class="text-xs text-slate-400">筆班次 ｜ ⏸️ 計畫暫停 ${suspDays} 天 ｜ Car U ${carUSummary.active_days || 0} 天</span>
          </div>
          <div class="mt-2 text-[11px] flex items-center justify-between">
            <span>${warnHtml}</span>
            <button onclick="switchTab('tab-roster')" class="text-amber-400 hover:text-amber-300 font-bold shrink-0">檢視班表 ➔</button>
          </div>
        </div>

        <div class="bg-slate-800/90 border border-emerald-500/30 rounded-2xl p-4 shadow-lg flex flex-col justify-between">
          <div class="flex items-center justify-between">
            <span class="text-xs font-bold text-emerald-300 flex items-center gap-1.5">
              <i class="fa-solid fa-shield-check"></i> 3. 排程求解與稽核簽核
            </span>
            ${statusBadge}
          </div>
          <div class="mt-2 flex items-baseline gap-2">
            <span class="text-2xl font-black text-emerald-400 font-mono tabular-nums">${score !== null && score !== undefined ? `${score} 分` : '待重算'}</span>
            <span class="text-xs text-slate-400">硬約束 ${hardPass !== null && hardPass !== undefined ? `${hardPass}/6` : '-/6'} ｜ 主方案 ${esc(meta.active_plan || 'plan3')}</span>
          </div>
          <div class="mt-2 flex items-center justify-between text-[11px]">
            <span class="text-slate-400">${ctx.state.offlineMode ? '離線快照模式' : '即時 SQLite 連線'}</span>
            <button onclick="LogisticsMonthlyHub.runOptimize('${esc(ym)}')" class="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-bold transition shadow">
              <i class="fa-solid fa-wand-magic-sparkles mr-1"></i>執行排程求解
            </button>
          </div>
        </div>
      </div>
    `;
  }

  async function runOptimize(ym) {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || ctx.state.offlineMode) return;
    const targetYm = ym || ctx.state.activeMonth;
    try {
      const resp = await fetch(`/api/months/${targetYm}/optimize`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ plan_code: 'both' }),
      });
      const res = await resp.json();
      if (!resp.ok) {
        alert(`最佳化未通過：${res.message || res.error || 'INFEASIBLE_NEED_CAR_U'}`);
        return;
      }
      await ctx.refreshMonthsList(targetYm);
      await ctx.setMonth(targetYm);
      if (typeof global.refreshAllViewsForMonth === 'function') {
        await global.refreshAllViewsForMonth(targetYm);
      }
    } catch (err) {
      alert(`求解失敗：${err.message}`);
    }
  }

  global.addEventListener('logistics:month-changed', (ev) => {
    renderMonthlyHub(ev.detail);
  });

  global.LogisticsMonthlyHub = {
    renderMonthlyHub,
    runOptimize,
  };
})(window);
