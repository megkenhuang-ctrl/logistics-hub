/**
 * 營運白話摘要與稽核異常清單模組 (Batch 3)
 * - 首頁（tab-roster）白話摘要：今日車數、暫停與否、最嚴重超載路線＋一鍵跳轉
 * - 統計報表（tab-summary）異常清單：整合超載路線、缺車日、碼頭衝突與規則式建議處置
 */
(function (global) {
  'use strict';

  const NORMAL_CARS = ['Car_A', 'Car_B', 'Car_C', 'Car_D', 'Car_E'];

  function _getCtx() {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || !ctx.state.activeMonth) return null;
    const ym = ctx.state.activeMonth;
    return {
      ctx,
      ym,
      date: ctx.state.activeDate || `${ym}-01`,
      bundle: ctx.state.monthDetails[ym] || {},
      esc: ctx.escapeHtml,
    };
  }

  function _isSuspendDate(bundle, dateStr) {
    const cal = bundle.daily_ops_calendar || (bundle.calendar && bundle.calendar.days) || [];
    return cal.some(c => c.date === dateStr && c.ops_mode === 'planned_suspend');
  }

  async function renderHomeSummary(actualData) {
    const el = document.getElementById('homePlainSummaryStrip');
    if (!el) return;
    const info = _getCtx();
    if (!info) return;
    const { ym, date, bundle, esc } = info;
    const mmdd = date.slice(5).replace('-', '/');

    if (_isSuspendDate(bundle, date)) {
      el.innerHTML = `
        <div class="px-4 py-2.5 rounded-xl bg-slate-800/90 border border-slate-600/70 text-xs flex flex-wrap items-center justify-between gap-2">
          <span class="text-slate-200 font-semibold">⏸️ <b>${esc(mmdd)}</b> 為「計畫暫停運送日」：今日全廠不排車，需求計為 0 批，不影響正常日達標率。</span>
          <span class="text-[11px] font-mono text-slate-400">${esc(ym)}</span>
        </div>`;
      return;
    }

    let data = actualData;
    if (!data && !info.ctx.state.offlineMode) {
      try {
        const tbls = (typeof global.getLogisticsActiveTables === 'function')
          ? global.getLogisticsActiveTables()
          : { base: 'schedules' };
        const baseTbl = tbls.base || 'schedules';
        const resp = await apiFetch(`/api/actual_operations?date=${encodeURIComponent(date)}&shift=all&table=${encodeURIComponent(baseTbl)}&month=${encodeURIComponent(ym)}`);
        if (resp.ok) data = await resp.json();
      } catch (_e) { /* ignore */ }
    }

    if (!data) {
      el.innerHTML = '';
      return;
    }

    const activeCars = data.total_active_cars ?? 0;
    const overCnt = data.overloaded_count ?? 0;
    const corridors = Array.isArray(data.corridors) ? data.corridors : [];
    const worst = corridors.filter(c => c.is_overloaded).sort((a, b) => (b.shortfall || 0) - (a.shortfall || 0))[0];

    if (overCnt === 0) {
      el.innerHTML = `
        <div class="px-4 py-2.5 rounded-xl bg-emerald-950/40 border border-emerald-500/40 text-xs flex flex-wrap items-center justify-between gap-2">
          <span class="text-emerald-200 font-semibold">🟢 <b>${esc(mmdd)}</b> 營運正常：今日在勤 <b>${activeCars} / 6</b> 車，全網 22 條路線皆維持於 85.0% 安全紅線內。</span>
          <span class="text-[11px] font-mono text-emerald-300">運能 ${Number(data.total_capacity || 0).toLocaleString()} 批</span>
        </div>`;
      return;
    }

    const worstText = worst ? `（最嚴重：${esc(worst.corridor)} 缺 ${esc(worst.shortfall)} 批）` : '';
    el.innerHTML = `
      <div class="px-4 py-2.5 rounded-xl bg-rose-950/50 border border-rose-500/50 text-xs flex flex-wrap items-center justify-between gap-3">
        <span class="text-rose-100 font-semibold">🔴 <b>${esc(mmdd)}</b> 今日在勤 <b>${activeCars} / 6</b> 車，實際出勤有 <b>${overCnt} 條路線</b>超過 85% 警戒${worstText}。</span>
        <button onclick="LogisticsAnomalyHub.goToAnomalyList()" class="px-3 py-1 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-bold shrink-0">前往異常清單 ➔</button>
      </div>`;
  }

  function _collectShortageDays(info) {
    const { ctx, ym, bundle } = info;
    const rosObj = bundle.roster || {};
    const rows = rosObj.rows || bundle.driver_roster || [];
    const dates = ctx.getMonthDates(ym);
    const items = [];

    for (const dStr of dates) {
      if (_isSuspendDate(bundle, dStr)) continue;
      for (const [sKey, sZh] of [['day', '日班'], ['night', '夜班']]) {
        const missing = [];
        let hasU = false;
        for (const r of rows) {
          if (r.date !== dStr || String(r.shift || '').toLowerCase() !== sKey) continue;
          if (r.car_id === 'Car_U' && r.status === '執勤') hasU = true;
        }
        for (const cid of NORMAL_CARS) {
          const rec = rows.find(r => r.date === dStr && String(r.shift || '').toLowerCase() === sKey && r.car_id === cid);
          if (!rec || rec.status !== '執勤') {
            missing.push(cid.replace('_', ' '));
          }
        }
        if (missing.length > 0) {
          items.push({
            severity: 'warn',
            date: dStr,
            target: `${dStr.slice(5)} ${sZh}`,
            routeOrFab: missing.join('、'),
            issue: `正班車缺車 ${missing.length} 台${hasU ? '（Car U 已支援）' : '（無 U 車支援）'}`,
            advice: hasU ? '已派 Car U 支援，請確認受影響路線是否仍超過 85%' : '建議加派 Car U 支援或補齊司機班表',
            actionType: 'date',
            actionValue: dStr,
          });
        }
      }
    }
    return items;
  }

  async function renderAnomalyCenter() {
    const container = document.getElementById('anomalyCenterPanel');
    if (!container) return;
    const info = _getCtx();
    if (!info) return;
    const { ym, date, esc } = info;

    const tbls = (typeof global.getLogisticsActiveTables === 'function')
      ? global.getLogisticsActiveTables()
      : { plan: 'actual', base: 'schedules' };
    const plan = tbls.plan || 'actual';
    const baseTbl = tbls.base || 'schedules';
    const auditTbl = plan === 'actual' ? baseTbl : plan;
    const anomalies = [];

    // 1. 缺車日檢查（全月）
    anomalies.push(..._collectShortageDays(info));

    // 2. 路線超載與碼頭衝突（從 API 取得）
    if (!info.ctx.state.offlineMode) {
      try {
        const [opsRes, audRes] = await Promise.all([
          apiFetch(`/api/actual_operations?date=${encodeURIComponent(date)}&shift=all&table=${encodeURIComponent(baseTbl)}&month=${encodeURIComponent(ym)}`).then(r => (r.ok ? r.json() : null)),
          apiFetch(`/api/audit?table=${encodeURIComponent(auditTbl)}&month=${encodeURIComponent(ym)}`).then(r => (r.ok ? r.json() : null)),
        ]);

        if (plan === 'actual' && opsRes && Array.isArray(opsRes.corridors)) {
          for (const c of opsRes.corridors.filter(x => x.is_overloaded)) {
            anomalies.push({
              severity: 'high',
              date,
              target: `${date.slice(5)} 當日`,
              routeOrFab: c.corridor,
              issue: `實際出勤利用率 ${c.utilization}%（缺 ${c.shortfall} 批）`,
              advice: baseTbl === 'schedules'
                ? '建議切換至「最佳化基底 (To-Be)」或加派 Car U 支援該走廊'
                : '建議加派 Car U 專車分流或調整當日班表',
              actionType: 'date',
              actionValue: date,
            });
          }
        }

        const soft1 = audRes && audRes.rules && audRes.rules.soft_1_dock_headway;
        if (soft1 && Array.isArray(soft1.warnings)) {
          for (const w of soft1.warnings) {
            anomalies.push({
              severity: 'soft',
              date: '',
              target: '全月正常日',
              routeOrFab: `${w.fab} (${w.shift === 'day' ? '日班' : '夜班'})`,
              issue: w.msg || `${w.car_a} (${w.arr_a}) 與 ${w.car_b} (${w.arr_b}) 進站僅隔 ${w.diff_mins} 分`,
              advice: `將 ${w.car_b} 進站時間微調 ≥ ${Math.max(1, 10 - Number(w.diff_mins || 0))} 分鐘以拉開 10 分鐘碼頭安全間隔`,
              actionType: 'fab',
              actionValue: w.fab,
            });
          }
        }

        const hard4 = audRes && audRes.rules && audRes.rules.hard_4_od_utilization;
        if (hard4 && Array.isArray(hard4.od_table)) {
          for (const r of hard4.od_table.filter(x => Number(x.utilization_pct || 0) > 85)) {
            anomalies.push({
              severity: 'high',
              date: '',
              target: `整月方案 (${auditTbl === 'schedules' ? '原基準' : '最佳化'})`,
              routeOrFab: `${r.from_fab} ➔ ${r.to_fab}`,
              issue: `方案利用率 ${r.utilization_pct}%（需求 ${r.demand_24h} / 運能 ${r.cap_24h} 批）`,
              advice: '超過 85% 紅線，建議執行「最佳化求解」增加該走廊趟次',
              actionType: 'demand',
              actionValue: '',
            });
          }
        }
      } catch (_e) { /* ignore */ }
    }

    const sevOrder = { high: 0, warn: 1, soft: 2 };
    anomalies.sort((a, b) => (sevOrder[a.severity] ?? 9) - (sevOrder[b.severity] ?? 9));

    const highCnt = anomalies.filter(a => a.severity === 'high').length;
    const warnCnt = anomalies.filter(a => a.severity === 'warn').length;
    const softCnt = anomalies.filter(a => a.severity === 'soft').length;

    const rowsHtml = anomalies.length
      ? anomalies.slice(0, 30).map(a => {
          const badge = a.severity === 'high'
            ? '<span class="px-2 py-0.5 rounded bg-rose-500/20 text-rose-300 border border-rose-500/40 font-bold whitespace-nowrap">🔴 超載</span>'
            : (a.severity === 'warn'
              ? '<span class="px-2 py-0.5 rounded bg-amber-500/20 text-amber-300 border border-amber-500/40 font-bold whitespace-nowrap">🟡 缺車</span>'
              : '<span class="px-2 py-0.5 rounded bg-cyan-500/20 text-cyan-300 border border-cyan-500/40 font-bold whitespace-nowrap">🔵 碼頭間隔</span>');
          return `<tr onclick="LogisticsAnomalyHub.handleRowClick('${esc(a.actionType)}','${esc(a.actionValue)}')" class="cursor-pointer border-b border-slate-800/70 hover:bg-slate-800/60 transition-colors">
            <td class="py-2 px-3">${badge}</td>
            <td class="py-2 px-3 font-mono whitespace-nowrap text-slate-200">${esc(a.target)}</td>
            <td class="py-2 px-3 font-bold text-white whitespace-nowrap">${esc(a.routeOrFab)}</td>
            <td class="py-2 px-3 text-slate-200">${esc(a.issue)}</td>
            <td class="py-2 px-3 text-emerald-300">${esc(a.advice)}</td>
          </tr>`;
        }).join('')
      : `<tr><td colspan="5" class="py-6 text-center text-emerald-300 font-bold">🟢 ${esc(ym)} 目前無超載、缺車或碼頭衝突異常</td></tr>`;

    container.innerHTML = `
      <div class="bg-slate-800 border border-slate-700 rounded-2xl overflow-hidden shadow-xl">
        <div class="px-5 py-3.5 border-b border-slate-700 bg-slate-900/70 flex flex-wrap items-center justify-between gap-2">
          <h3 class="font-bold text-sm text-white flex items-center gap-2">
            <i class="fa-solid fa-triangle-exclamation text-amber-400"></i>
            <span>異常指引清單（點擊列可跳轉處理）</span>
          </h3>
          <div class="flex flex-wrap items-center gap-2 text-[11px] font-mono">
            <span class="px-2 py-0.5 rounded bg-rose-500/20 text-rose-300 border border-rose-500/30">超載 ${highCnt}</span>
            <span class="px-2 py-0.5 rounded bg-amber-500/20 text-amber-300 border border-amber-500/30">缺車班次 ${warnCnt}</span>
            <span class="px-2 py-0.5 rounded bg-cyan-500/20 text-cyan-300 border border-cyan-500/30">碼頭間隔 ${softCnt}</span>
          </div>
        </div>
        <div class="overflow-x-auto max-h-80">
          <table class="w-full text-left text-xs text-slate-300">
            <thead class="bg-slate-950 text-slate-400 text-[11px] border-b border-slate-700 sticky top-0">
              <tr>
                <th class="py-2 px-3">類型</th>
                <th class="py-2 px-3">日期／範圍</th>
                <th class="py-2 px-3">路線／廠區／車輛</th>
                <th class="py-2 px-3">問題說明</th>
                <th class="py-2 px-3">建議處置</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function handleRowClick(type, val) {
    if (type === 'date' && val) {
      if (global.LogisticsMonthCtx) global.LogisticsMonthCtx.setDate(val);
      if (typeof global.switchTab === 'function') global.switchTab('tab-roster');
      global.scrollTo({ top: 0, behavior: 'smooth' });
    } else if (type === 'fab' && val) {
      if (typeof global.selectFab === 'function') global.selectFab(val);
      if (typeof global.switchTab === 'function') global.switchTab('tab-fabs');
    } else if (type === 'demand') {
      if (typeof global.switchTab === 'function') global.switchTab('tab-demand');
      global.scrollTo({ top: 0, behavior: 'smooth' });
    }
  }

  function goToAnomalyList() {
    if (typeof global.switchTab === 'function') {
      global.switchTab('tab-summary');
    }
    setTimeout(() => {
      const el = document.getElementById('anomalyCenterPanel');
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 150);
  }

  global.addEventListener('logistics:month-changed', () => {
    renderHomeSummary();
    renderAnomalyCenter();
  });
  global.addEventListener('logistics:date-changed', () => {
    renderHomeSummary();
    renderAnomalyCenter();
  });

  global.LogisticsAnomalyHub = {
    renderHomeSummary,
    renderAnomalyCenter,
    handleRowClick,
    goToAnomalyList,
  };
})(window);
