/**
 * 新舊車班路線橫向比對模組 (原基準 vs. 兩階段最佳化)
 * - 支援多月份 (YYYY-MM) 動態載入，依車次與班別並排比對逐站路線、模式、載運量與時刻
 * - 嚴禁以 old.is_break || new.is_break 遮蔽正常載貨站與休息站之間的差異
 */
(function (global) {
  'use strict';

  const CAR_LABELS = {
    Car_A: 'Car A (8E)',
    Car_B: 'Car B (8F)',
    Car_C: 'Car C (8AB)',
    Car_D: 'Car D (8CD)',
    Car_E: 'Car E (8S)',
  };

  let cmpState = {
    carId: 'Car_B',
    shift: 'day',
    diffOnly: false,
  };

  function _esc(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function _normRoute(r) {
    if (!r) return '—';
    if (Number(r.is_break) === 1) return '司機休息（專屬停車區）';
    if (r.od_flow) return String(r.od_flow).replace(/->/g, ' ➔ ');
    if (r.origin_fab && r.dest_fab) return `${r.origin_fab} ➔ ${r.dest_fab}`;
    return r.fab_code || '—';
  }

  function _normTime(r) {
    if (!r) return '—';
    if (r.arr_time && r.dep_time) return `${r.arr_time} - ${r.dep_time}`;
    return r.time_range || '—';
  }

  function _rowSignature(r) {
    if (!r) return 'MISSING';
    return [
      Number(r.is_break) === 1 ? 'BREAK' : 'OPS',
      r.fab_code || '',
      r.mode || '',
      _normRoute(r),
      Number(r.capacity_batches || 0),
    ].join('|');
  }

  function _classifyDiff(oldR, newR) {
    if (!oldR && newR) return { changed: true, label: '🟢 新增站次', cls: 'bg-emerald-950/30' };
    if (oldR && !newR) return { changed: true, label: '🔴 刪除站次', cls: 'bg-rose-950/30' };
    if (_rowSignature(oldR) !== _rowSignature(newR)) {
      return { changed: true, label: '🟡 路線/配額異動', cls: 'bg-amber-950/25' };
    }
    if (_normTime(oldR) !== _normTime(newR)) {
      return { changed: true, label: '🔵 時刻微調', cls: 'bg-cyan-950/25' };
    }
    return { changed: false, label: '— 一致', cls: '' };
  }

  async function _getPlanRows(ym, planKey) {
    const ctx = global.LogisticsMonthCtx;
    const bundle = ctx && ctx.state.monthDetails && ctx.state.monthDetails[ym];
    const cached = bundle && bundle.schedules_by_plan && bundle.schedules_by_plan[planKey];
    if (Array.isArray(cached) && cached.length > 0) return cached;
    if (ctx && !ctx.state.offlineMode) {
      try {
        const resp = await apiFetch(`/api/months/${encodeURIComponent(ym)}/schedule?plan=${encodeURIComponent(planKey)}`, { cache: 'no-store' });
        if (resp.ok) {
          const d = await resp.json();
          if (Array.isArray(d.rows)) return d.rows;
        }
      } catch (_e) { /* fallback */ }
    }
    return [];
  }

  function setCar(carId) {
    if (CAR_LABELS[carId]) cmpState.carId = carId;
    render();
  }

  function setShift(shift) {
    cmpState.shift = shift === 'night' ? 'night' : 'day';
    render();
  }

  function toggleDiffOnly(checked) {
    cmpState.diffOnly = !!checked;
    render();
  }

  async function render() {
    const container = document.getElementById('routeComparePanel');
    if (!container) return;

    const ctx = global.LogisticsMonthCtx;
    const ym = (ctx && ctx.state.activeMonth) || '';
    if (!ym) return;

    const [origAll, p3All] = await Promise.all([
      _getPlanRows(ym, 'original'),
      _getPlanRows(ym, 'plan3'),
    ]);

    const filterFn = (r) => r.car_id === cmpState.carId && String(r.shift || '').toLowerCase() === cmpState.shift;
    const oldRows = origAll.filter(filterFn).sort((a, b) => Number(a.stop_no) - Number(b.stop_no));
    const newRows = p3All.filter(filterFn).sort((a, b) => Number(a.stop_no) - Number(b.stop_no));

    const oldMap = {};
    const newMap = {};
    let maxStop = 0;
    for (const r of oldRows) {
      const sn = Number(r.stop_no);
      oldMap[sn] = r;
      if (sn > maxStop) maxStop = sn;
    }
    for (const r of newRows) {
      const sn = Number(r.stop_no);
      newMap[sn] = r;
      if (sn > maxStop) maxStop = sn;
    }

    const oldCap = oldRows.filter(r => Number(r.is_break) === 0).reduce((s, r) => s + Number(r.capacity_batches || 0), 0);
    const newCap = newRows.filter(r => Number(r.is_break) === 0).reduce((s, r) => s + Number(r.capacity_batches || 0), 0);

    const pairs = [];
    let diffCnt = 0;
    for (let sn = 1; sn <= maxStop; sn++) {
      const o = oldMap[sn] || null;
      const n = newMap[sn] || null;
      const diff = _classifyDiff(o, n);
      if (diff.changed) diffCnt++;
      if (!cmpState.diffOnly || diff.changed) {
        pairs.push({ sn, o, n, diff });
      }
    }

    const carOpts = Object.entries(CAR_LABELS).map(([cid, label]) =>
      `<option value="${cid}" ${cid === cmpState.carId ? 'selected' : ''}>${_esc(label)}</option>`
    ).join('');

    const rowsHtml = pairs.length > 0
      ? pairs.map(({ sn, o, n, diff }) => {
          const oCell = o
            ? `<div class="font-bold text-slate-200">${_esc(o.fab_code)} <span class="text-[10px] font-normal text-slate-400">(${_esc(o.mode || '—')})</span></div>
               <div class="text-[11px] text-rose-300/90">${_esc(_normRoute(o))}</div>
               <div class="text-[10px] font-mono text-slate-400">${_esc(_normTime(o))} · <b class="text-slate-200">${Number(o.is_break) === 1 ? '0' : Number(o.capacity_batches || 0)} 批</b></div>`
            : '<span class="text-slate-600 italic">— 無此站 —</span>';
          const nCell = n
            ? `<div class="font-bold text-white">${_esc(n.fab_code)} <span class="text-[10px] font-normal text-slate-400">(${_esc(n.mode || '—')})</span></div>
               <div class="text-[11px] text-emerald-300">${_esc(_normRoute(n))}</div>
               <div class="text-[10px] font-mono text-slate-400">${_esc(_normTime(n))} · <b class="text-emerald-300">${Number(n.is_break) === 1 ? '0' : Number(n.capacity_batches || 0)} 批</b></div>`
            : '<span class="text-slate-600 italic">— 無此站 —</span>';

          return `<tr class="border-b border-slate-800/70 ${diff.cls}">
            <td class="py-2.5 px-3 text-center font-mono font-bold text-slate-300">#${sn}</td>
            <td class="py-2.5 px-4">${oCell}</td>
            <td class="py-2.5 px-4">${nCell}</td>
            <td class="py-2.5 px-3 text-center text-[11px] font-semibold whitespace-nowrap">${diff.label}</td>
          </tr>`;
        }).join('')
      : `<tr><td colspan="4" class="py-6 text-center text-slate-400">目前篩選條件下無差異站次</td></tr>`;

    container.innerHTML = `
      <div class="bg-slate-800 border border-cyan-500/40 rounded-2xl overflow-hidden shadow-xl">
        <div class="px-6 py-4 border-b border-slate-700 bg-slate-900/70 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 class="font-bold text-base text-white flex items-center gap-2">
              <i class="fa-solid fa-code-compare text-cyan-400"></i>
              <span>新舊車班路線橫向比對（${_esc(ym)} · 原基準 vs. 兩階段最佳化）</span>
            </h2>
            <p class="text-xs text-slate-400 mt-0.5">並排對照同一車輛在原基準與最佳化後之逐站路線、載運批數與時刻異動</p>
          </div>
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <select onchange="LogisticsRouteCompare.setCar(this.value)" aria-label="比對車輛" class="bg-slate-900 border border-slate-600 rounded-lg px-2.5 py-1.5 text-white font-semibold">${carOpts}</select>
            <div class="inline-flex rounded-lg bg-slate-900 p-0.5 border border-slate-700">
              <button onclick="LogisticsRouteCompare.setShift('day')" class="px-2.5 py-1 rounded-md font-bold ${cmpState.shift === 'day' ? 'bg-amber-500 text-slate-950' : 'text-slate-400 hover:text-white'}">☀️ 日班</button>
              <button onclick="LogisticsRouteCompare.setShift('night')" class="px-2.5 py-1 rounded-md font-bold ${cmpState.shift === 'night' ? 'bg-indigo-500 text-white' : 'text-slate-400 hover:text-white'}">🌙 夜班</button>
            </div>
            <label class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-slate-300 cursor-pointer select-none">
              <input type="checkbox" ${cmpState.diffOnly ? 'checked' : ''} onchange="LogisticsRouteCompare.toggleDiffOnly(this.checked)" class="accent-cyan-400">
              <span>僅看有差異 (${diffCnt})</span>
            </label>
          </div>
        </div>
        <div class="px-6 py-2.5 bg-slate-900/40 border-b border-slate-800 flex flex-wrap items-center gap-4 text-xs font-mono">
          <span class="text-rose-300">舊車班（原基準）：<b>${oldRows.length}</b> 站 · <b>${oldCap.toLocaleString()}</b> 批</span>
          <span class="text-slate-500">➔</span>
          <span class="text-emerald-300">新車班（最佳化）：<b>${newRows.length}</b> 站 · <b>${newCap.toLocaleString()}</b> 批</span>
          <span class="text-amber-300 ml-auto">異動站次：<b>${diffCnt}</b> / ${maxStop} 站</span>
        </div>
        <div class="overflow-x-auto max-h-[520px]">
          <table class="w-full text-left text-xs text-slate-300">
            <thead class="bg-slate-950 text-slate-400 text-[11px] border-b border-slate-700 sticky top-0">
              <tr>
                <th class="py-2.5 px-3 text-center w-16">站次</th>
                <th class="py-2.5 px-4 text-rose-300">舊車班（原基準）</th>
                <th class="py-2.5 px-4 text-emerald-300">新車班（兩階段最佳化）</th>
                <th class="py-2.5 px-3 text-center w-36">比對結果</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  global.addEventListener('logistics:month-changed', () => { render(); });

  global.LogisticsRouteCompare = {
    render,
    setCar,
    setShift,
    toggleDiffOnly,
  };
})(window);
