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
    const isFinalized = meta.status === 'audited' || meta.status === 'published';
    const au = ctx.getAuditState(meta);
    const isStale = au.key === 'stale';
    const pill = (cls, txt) => `<span class="px-2 py-0.5 rounded-full text-[11px] ${cls} font-bold">${txt}</span>`;
    const GREEN = 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/40';
    const AMBER = 'bg-amber-500/20 text-amber-300 border border-amber-500/40';
    let statusBadge;
    if (au.key === 'stale') statusBadge = pill(AMBER, '🟡 待重新求解（資料已變動）');
    else if (au.key === 'warn') statusBadge = pill(AMBER, '🟡 硬約束未全數通過');
    else if (au.key === 'published') statusBadge = pill(GREEN, '🟢 已發布簽核');
    else if (au.key === 'pass' && meta.status === 'audited') statusBadge = pill(GREEN, '🟢 已稽核通過');
    else statusBadge = pill(AMBER, '🟡 草稿待最佳化');
    const scoreText = isStale
      ? '待重算'
      : ((score !== null && score !== undefined)
        ? `${score} 分`
        : (isFinalized ? '100.0 分' : '待重算'));
    const hardPassText = isStale
      ? '-/6'
      : ((hardPass !== null && hardPass !== undefined)
        ? `${hardPass}/6`
        : (isFinalized ? '6/6' : '-/6'));

    const plateSample = plateMap.Car_A ? `Car A: ${esc(plateMap.Car_A)}` : '車牌待綁定';
    const warnHtml = streakWarns.length
      ? `<span class="text-amber-300 font-semibold">⚠️ ${streakWarns.map(w => `${esc(w.driver)}連${w.days || w.streak_days}天`).join('、')}</span>`
      : '<span class="text-emerald-400">🟢 零連續超標告警</span>';

    container.innerHTML = `
      <div class="bg-slate-900/90 border border-slate-800 rounded-xl px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs">
        <div class="flex flex-wrap items-center gap-4">
          <div class="flex items-center gap-2">
            <span class="text-slate-400">需求</span>
            <span class="font-bold text-cyan-300 font-mono tabular-nums">${fmt(totDem)} 批/24H</span>
            <span class="text-[11px] text-slate-500 font-mono">(${esc(fmtLabel)}, Lot=${esc(lotSize)})</span>
          </div>
          <span class="text-slate-700">|</span>
          <div class="flex items-center gap-2">
            <span class="text-slate-400">班表</span>
            <span class="font-bold text-white font-mono tabular-nums">${fmt(rosRows.length)} 班次</span>
            <span class="text-[11px] text-slate-400 font-mono">${esc(plateSample)} · 暫停 ${suspDays} 天 · Car U ${carUSummary.active_days || 0} 天</span>
            <span class="text-[11px]">${warnHtml}</span>
          </div>
          <span class="text-slate-700">|</span>
          <div class="flex items-center gap-2">
            <span class="text-slate-400">稽核</span>
            <span class="font-bold ${isStale ? 'text-amber-300' : 'text-emerald-400'} font-mono tabular-nums">${scoreText}</span>
            <span class="text-[11px] text-slate-500 font-mono">(${hardPassText})</span>
            ${statusBadge}
          </div>
        </div>
        <button id="monthlyHubOptimizeBtn" onclick="LogisticsMonthlyHub.runOptimize('${esc(ym)}')" class="px-3 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-xs transition shrink-0 disabled:opacity-50 disabled:cursor-not-allowed">
          <i class="fa-solid fa-wand-magic-sparkles mr-1"></i>執行排程求解
        </button>
      </div>
    `;
  }

  let isSolving = false;

  function showToast(msg, type = 'success') {
    let box = document.getElementById('logisticsToastBox');
    if (!box) {
      box = document.createElement('div');
      box.id = 'logisticsToastBox';
      box.className = 'fixed bottom-5 right-5 z-[100] flex flex-col gap-2 max-w-md pointer-events-none';
      document.body.appendChild(box);
    }
    const clsMap = {
      success: 'bg-emerald-950/95 border-emerald-500 text-emerald-100',
      error: 'bg-rose-950/95 border-rose-500 text-rose-100',
      info: 'bg-slate-900/95 border-cyan-500 text-cyan-100',
    };
    const item = document.createElement('div');
    item.className = `pointer-events-auto px-4 py-3 rounded-xl border shadow-2xl text-xs font-bold flex items-center justify-between gap-3 transition-opacity duration-300 ${clsMap[type] || clsMap.info}`;
    const span = document.createElement('span');
    span.textContent = msg;
    const closeBtn = document.createElement('button');
    closeBtn.className = 'text-slate-400 hover:text-white ml-2';
    closeBtn.textContent = '✕';
    closeBtn.onclick = () => item.remove();
    item.appendChild(span);
    item.appendChild(closeBtn);
    box.appendChild(item);
    setTimeout(() => {
      item.style.opacity = '0';
      setTimeout(() => item.remove(), 300);
    }, 4500);
  }

  async function runOptimize(ym) {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || ctx.state.offlineMode || isSolving) return;
    const targetYm = ym || ctx.state.activeMonth;
    isSolving = true;
    const btn = document.getElementById('monthlyHubOptimizeBtn');
    const origHtml = btn ? btn.innerHTML : '';
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-1"></i>求解中...';
    }
    try {
      const resp = await apiFetch(`/api/months/${targetYm}/optimize`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ plan_code: 'both' }),
      });
      const res = await resp.json();
      if (!resp.ok || res.feasible === false) {
        const reason = res.message || res.error || '無可行解 (INFEASIBLE)';
        showToast(`最佳化未通過（${targetYm}）：${reason}`, 'error');
        await ctx.refreshMonthsList(targetYm);
        await ctx.setMonth(targetYm);
        return false;
      }
      await ctx.refreshMonthsList(targetYm);
      await ctx.setMonth(targetYm);
      if (typeof global.setActualOpsBaseTable === 'function') {
        global.setActualOpsBaseTable('schedules_plan3');
      }
      const sc = res.score !== undefined ? `${res.score} 分` : '完成';
      const hp = res.hard_pass_count !== undefined ? `（${res.hard_pass_count}/6 硬約束通過）` : '';
      showToast(`✅ 排程求解完成（${targetYm}）：稽核 ${sc}${hp}`, 'success');
      return true;
    } catch (err) {
      showToast(`求解失敗：${err.message}`, 'error');
      return false;
    } finally {
      isSolving = false;
      const curBtn = document.getElementById('monthlyHubOptimizeBtn');
      if (curBtn) {
        curBtn.disabled = false;
        if (origHtml) curBtn.innerHTML = origHtml;
      }
    }
  }

  global.addEventListener('logistics:month-changed', (ev) => {
    renderMonthlyHub(ev.detail);
  });

  global.LogisticsMonthlyHub = {
    renderMonthlyHub,
    runOptimize,
    showToast,
  };
})(window);
