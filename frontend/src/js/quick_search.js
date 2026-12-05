/**
 * 快速查詢模組 (Quick Search) — 依司機、依車牌、依廠區與時段查詢
 */
(function (global) {
  'use strict';

  const qsState = {
    mode: 'driver', // 'driver' | 'plate' | 'fab_time'
    driverName: '',
    carId: 'Car_A',
    fab: 'FAB8F',
    startTime: '07:30',
    endTime: '19:30',
    fabResult: null,
    openResult: false,
  };

  const FABS = ['FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S', '嘉晶篤行', '嘉晶創新'];
  const CAR_ORDER = ['Car_A', 'Car_B', 'Car_C', 'Car_D', 'Car_E', 'Car_U'];

  function _toMinutes(hhmm) {
    if (!hhmm || !/^\d{1,2}:\d{2}$/.test(hhmm)) return null;
    const [h, m] = hhmm.split(':').map(Number);
    return h * 60 + m;
  }

  function _getActiveCtx() {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || !ctx.state.activeMonth) return null;
    const ym = ctx.state.activeMonth;
    return {
      ctx,
      ym,
      date: ctx.state.activeDate || `${ym}-01`,
      bundle: ctx.state.monthDetails[ym] || {},
      meta: ctx.state.monthsMeta[ym] || {},
      esc: ctx.escapeHtml,
    };
  }

  function _getRosterAndCal(bundle) {
    const rosObj = bundle.roster || {};
    const rows = rosObj.rows || bundle.driver_roster || [];
    const plateMap = rosObj.plate_map || (bundle.meta && bundle.meta.plate_map) || {};
    const calRows = bundle.daily_ops_calendar || (bundle.calendar && bundle.calendar.days) || [];
    const suspSet = new Set(calRows.filter(c => c.ops_mode === 'planned_suspend').map(c => c.date));
    return { rows, plateMap, suspSet };
  }

  function setMode(mode) {
    qsState.mode = ['driver', 'plate', 'fab_time'].includes(mode) ? mode : 'driver';
    qsState.openResult = false;
    qsState.fabResult = null;
    render();
  }

  function closeResult() {
    qsState.openResult = false;
    render();
  }

  function runDriverOrPlate(val) {
    if (qsState.mode === 'driver') {
      qsState.driverName = val;
    } else if (qsState.mode === 'plate') {
      qsState.carId = val;
    }
    qsState.openResult = Boolean(val);
    render();
  }

  async function runFabTimeQuery() {
    const fabEl = document.getElementById('qsFabSelect');
    const stEl = document.getElementById('qsStartTime');
    const enEl = document.getElementById('qsEndTime');
    if (fabEl) qsState.fab = fabEl.value;
    if (stEl) qsState.startTime = stEl.value || '00:00';
    if (enEl) qsState.endTime = enEl.value || '23:59';

    qsState.openResult = true;
    qsState.fabResult = { loading: true, visits: [] };
    render();

    try {
      let data = null;
      if (typeof global.fetchFabAnalysis === 'function') {
        data = await global.fetchFabAnalysis(qsState.fab, 'all');
      }
      const visits = (data && Array.isArray(data.visits)) ? data.visits : [];
      const sMin = _toMinutes(qsState.startTime);
      const eMin = _toMinutes(qsState.endTime);
      const filtered = visits.filter(v => {
        const vm = _toMinutes(v.arr_time);
        if (vm === null || sMin === null || eMin === null) return true;
        if (sMin <= eMin) return vm >= sMin && vm <= eMin;
        return vm >= sMin || vm <= eMin; // 跨夜時段如 19:30 ~ 07:30
      });
      qsState.fabResult = { loading: false, visits: filtered, totalAll: visits.length };
    } catch (err) {
      qsState.fabResult = { loading: false, error: err.message, visits: [] };
    }
    render();
  }

  function jumpToFabTab(fab) {
    if (typeof global.selectFab === 'function') {
      global.selectFab(fab);
    }
    if (typeof global.switchTab === 'function') {
      global.switchTab('tab-fabs');
    }
  }

  function _renderResultHtml(info) {
    if (!qsState.openResult) return '';
    const { ctx, ym, bundle, esc } = info;
    const { rows, plateMap, suspSet } = _getRosterAndCal(bundle);

    if (qsState.mode === 'driver') {
      const name = qsState.driverName;
      if (!name) return '';
      const matched = rows
        .filter(r => r.driver === name && !suspSet.has(r.date))
        .sort((a, b) => (a.date + a.shift).localeCompare(b.date + b.shift));
      const suspCount = suspSet.size;
      const bodyRows = matched.length
        ? matched.map(r => {
            const w = ctx.weekdayZhShort(r.date);
            const sZh = String(r.shift || '').toLowerCase() === 'day' ? '☀️ 日班' : '🌙 夜班';
            const cid = (r.car_id || '').replace('_', ' ');
            const plate = plateMap[r.car_id] || r.plate || '—';
            const stCls = r.status === '執勤' ? 'text-emerald-300' : 'text-amber-300';
            return `<tr class="border-b border-slate-800/70 hover:bg-slate-800/40">
              <td class="py-1.5 px-3 font-mono">${esc(r.date)} (週${esc(w)})</td>
              <td class="py-1.5 px-3">${sZh}</td>
              <td class="py-1.5 px-3 font-bold text-white">${esc(cid)}</td>
              <td class="py-1.5 px-3 font-mono text-cyan-300">${esc(plate)}</td>
              <td class="py-1.5 px-3 font-bold ${stCls}">${esc(r.status || '執勤')}</td>
            </tr>`;
          }).join('')
        : `<tr><td colspan="5" class="py-4 text-center text-slate-400">${esc(ym)} 查無司機「${esc(name)}」的排班紀錄</td></tr>`;

      return `<div class="mt-3 rounded-xl bg-slate-950/80 border border-slate-700 overflow-hidden">
        <div class="px-3 py-2 bg-slate-900 border-b border-slate-800 flex items-center justify-between text-xs">
          <span class="font-bold text-cyan-300">🧑‍✈️ ${esc(name)} — ${esc(ym)} 班表（共 ${matched.length} 班，另有 ${suspCount} 天計畫暫停）</span>
          <button onclick="LogisticsQuickSearch.closeResult()" class="text-slate-400 hover:text-white">收合 ✕</button>
        </div>
        <div class="max-h-60 overflow-y-auto">
          <table class="w-full text-left text-xs text-slate-300 font-mono tabular-nums">
            <thead class="bg-slate-900/60 text-slate-400 text-[11px] sticky top-0">
              <tr><th class="py-1.5 px-3">日期</th><th class="py-1.5 px-3">班別</th><th class="py-1.5 px-3">車輛</th><th class="py-1.5 px-3">車牌</th><th class="py-1.5 px-3">狀態</th></tr>
            </thead>
            <tbody>${bodyRows}</tbody>
          </table>
        </div>
      </div>`;
    }

    if (qsState.mode === 'plate') {
      const cid = qsState.carId;
      const plate = plateMap[cid] || '—';
      const dates = ctx.getMonthDates(ym);
      const lookup = {};
      for (const r of rows) {
        lookup[`${r.car_id}|${String(r.shift || '').toLowerCase()}|${r.date}`] = r;
      }
      const bodyRows = dates.map(dStr => {
        const w = ctx.weekdayZhShort(dStr);
        const isSusp = suspSet.has(dStr);
        const dRec = lookup[`${cid}|day|${dStr}`];
        const nRec = lookup[`${cid}|night|${dStr}`];
        const dTxt = isSusp ? '⏸️ 計畫暫停' : (dRec ? (dRec.driver || '無班次') : '無班次');
        const nTxt = isSusp ? '⏸️ 計畫暫停' : (nRec ? (nRec.driver || '無班次') : '無班次');
        return `<tr class="border-b border-slate-800/70 ${isSusp ? 'bg-slate-800/40 text-slate-400' : 'hover:bg-slate-800/40'}">
          <td class="py-1.5 px-3 font-mono">${esc(dStr)} (週${esc(w)})</td>
          <td class="py-1.5 px-3 ${dRec && dRec.driver && !isSusp ? 'text-white font-semibold' : 'text-slate-500'}">${esc(dTxt)}</td>
          <td class="py-1.5 px-3 ${nRec && nRec.driver && !isSusp ? 'text-white font-semibold' : 'text-slate-500'}">${esc(nTxt)}</td>
        </tr>`;
      }).join('');

      return `<div class="mt-3 rounded-xl bg-slate-950/80 border border-slate-700 overflow-hidden">
        <div class="px-3 py-2 bg-slate-900 border-b border-slate-800 flex items-center justify-between text-xs">
          <span class="font-bold text-cyan-300">🚚 ${esc(cid.replace('_', ' '))} (${esc(plate)}) — ${esc(ym)} 全月司機指派</span>
          <button onclick="LogisticsQuickSearch.closeResult()" class="text-slate-400 hover:text-white">收合 ✕</button>
        </div>
        <div class="max-h-60 overflow-y-auto">
          <table class="w-full text-left text-xs text-slate-300 font-mono tabular-nums">
            <thead class="bg-slate-900/60 text-slate-400 text-[11px] sticky top-0">
              <tr><th class="py-1.5 px-3">日期</th><th class="py-1.5 px-3">☀️ 日班司機</th><th class="py-1.5 px-3">🌙 夜班司機</th></tr>
            </thead>
            <tbody>${bodyRows}</tbody>
          </table>
        </div>
      </div>`;
    }

    // fab_time
    const fr = qsState.fabResult || { visits: [] };
    if (fr.loading) {
      return `<div class="mt-3 p-4 rounded-xl bg-slate-950/80 border border-slate-700 text-xs text-cyan-300">正在查詢 ${esc(qsState.fab)} 班次...</div>`;
    }
    if (fr.error) {
      return `<div class="mt-3 p-4 rounded-xl bg-rose-950/60 border border-rose-500/40 text-xs text-rose-300">查詢失敗：${esc(fr.error)}</div>`;
    }
    const visits = fr.visits || [];
    const bodyRows = visits.length
      ? visits.map(v => `<tr class="border-b border-slate-800/70 hover:bg-slate-800/40">
          <td class="py-1.5 px-3 font-mono font-bold text-emerald-300">${esc(v.arr_time || '--')}</td>
          <td class="py-1.5 px-3 font-mono text-blue-300">${esc(v.dep_time || '--')}</td>
          <td class="py-1.5 px-3 font-bold text-white">${esc(v.car_name || v.car_id || '')}</td>
          <td class="py-1.5 px-3">${v.shift === 'day' ? '☀️ 日班' : '🌙 夜班'}</td>
          <td class="py-1.5 px-3 text-slate-300">${esc(v.mode || '')}</td>
          <td class="py-1.5 px-3 text-cyan-300">${esc(v.dest_fab || '—')}</td>
          <td class="py-1.5 px-3 font-mono text-right">${esc(v.capacity_batches ?? 0)} 批</td>
        </tr>`).join('')
      : `<tr><td colspan="7" class="py-4 text-center text-slate-400">${esc(qsState.fab)} 在 ${esc(qsState.startTime)}～${esc(qsState.endTime)} 查無班車抵達</td></tr>`;

    return `<div class="mt-3 rounded-xl bg-slate-950/80 border border-slate-700 overflow-hidden">
      <div class="px-3 py-2 bg-slate-900 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2 text-xs">
        <span class="font-bold text-cyan-300">🏭 ${esc(qsState.fab)} (${esc(qsState.startTime)}～${esc(qsState.endTime)}) — 共 ${visits.length} 班抵達（全日 ${fr.totalAll ?? visits.length} 班）</span>
        <div class="flex items-center gap-3">
          <button onclick="LogisticsQuickSearch.jumpToFabTab('${esc(qsState.fab)}')" class="text-emerald-300 hover:underline font-bold">在「廠區到站時刻」完整檢視 ➔</button>
          <button onclick="LogisticsQuickSearch.closeResult()" class="text-slate-400 hover:text-white">收合 ✕</button>
        </div>
      </div>
      <div class="max-h-60 overflow-y-auto">
        <table class="w-full text-left text-xs text-slate-300 font-mono tabular-nums">
          <thead class="bg-slate-900/60 text-slate-400 text-[11px] sticky top-0">
            <tr><th class="py-1.5 px-3">到站</th><th class="py-1.5 px-3">離站</th><th class="py-1.5 px-3">車輛</th><th class="py-1.5 px-3">班別</th><th class="py-1.5 px-3">模式</th><th class="py-1.5 px-3">去向</th><th class="py-1.5 px-3 text-right">載量</th></tr>
          </thead>
          <tbody>${bodyRows}</tbody>
        </table>
      </div>
    </div>`;
  }

  function render() {
    const container = document.getElementById('quickSearchPanel');
    if (!container) return;
    const info = _getActiveCtx();
    if (!info) return;
    const { bundle, esc } = info;
    const { rows, plateMap } = _getRosterAndCal(bundle);

    const drivers = [...new Set(
      rows
        .map(r => r.driver)
        .filter(d => d && !['無班次', '無司機日', '無司機夜', '計畫暫停'].includes(d))
    )].sort((a, b) => a.localeCompare(b, 'zh-Hant'));

    if (qsState.mode === 'driver' && !qsState.driverName && drivers.length) {
      qsState.driverName = drivers[0];
    }

    const tabCls = (m) => qsState.mode === m
      ? 'px-2.5 py-1 rounded-lg text-xs font-bold bg-cyan-600 text-white'
      : 'px-2.5 py-1 rounded-lg text-xs font-semibold bg-slate-800 text-slate-300 hover:bg-slate-700';

    let inputHtml = '';
    if (qsState.mode === 'driver') {
      const opts = drivers.map(d => `<option value="${esc(d)}" ${d === qsState.driverName ? 'selected' : ''}>${esc(d)}</option>`).join('');
      inputHtml = `
        <select id="qsDriverSelect" onchange="LogisticsQuickSearch.runDriverOrPlate(this.value)" class="bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1 text-xs text-white">
          <option value="">-- 選擇司機 --</option>
          ${opts}
        </select>
        <button onclick="LogisticsQuickSearch.runDriverOrPlate(document.getElementById('qsDriverSelect').value)" class="px-3 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold">查全月班表</button>`;
    } else if (qsState.mode === 'plate') {
      const opts = CAR_ORDER.map(cid => {
        const pl = plateMap[cid] || '待綁定';
        return `<option value="${esc(cid)}" ${cid === qsState.carId ? 'selected' : ''}>${esc(cid.replace('_', ' '))} (${esc(pl)})</option>`;
      }).join('');
      inputHtml = `
        <select id="qsPlateSelect" onchange="LogisticsQuickSearch.runDriverOrPlate(this.value)" class="bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1 text-xs text-white font-mono">
          ${opts}
        </select>
        <button onclick="LogisticsQuickSearch.runDriverOrPlate(document.getElementById('qsPlateSelect').value)" class="px-3 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold">查全月司機</button>`;
    } else {
      const fabOpts = FABS.map(f => `<option value="${esc(f)}" ${f === qsState.fab ? 'selected' : ''}>${esc(f)}</option>`).join('');
      inputHtml = `
        <select id="qsFabSelect" class="bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1 text-xs text-white">${fabOpts}</select>
        <input id="qsStartTime" type="time" value="${esc(qsState.startTime)}" class="bg-slate-950 border border-slate-700 rounded-lg px-2 py-1 text-xs text-white font-mono">
        <span class="text-slate-400 text-xs">～</span>
        <input id="qsEndTime" type="time" value="${esc(qsState.endTime)}" class="bg-slate-950 border border-slate-700 rounded-lg px-2 py-1 text-xs text-white font-mono">
        <button onclick="LogisticsQuickSearch.runFabTimeQuery()" class="px-3 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold">查到站班次</button>`;
    }

    container.innerHTML = `
      <div class="bg-slate-900/90 border border-slate-800 rounded-xl px-4 py-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2">
            <span class="text-xs font-bold text-cyan-300 mr-1"><i class="fa-solid fa-magnifying-glass mr-1"></i>快速查詢：</span>
            <button onclick="LogisticsQuickSearch.setMode('driver')" class="${tabCls('driver')}">依司機查</button>
            <button onclick="LogisticsQuickSearch.setMode('plate')" class="${tabCls('plate')}">依車牌查</button>
            <button onclick="LogisticsQuickSearch.setMode('fab_time')" class="${tabCls('fab_time')}">依廠區時段查</button>
          </div>
          <div class="flex flex-wrap items-center gap-2">${inputHtml}</div>
        </div>
        ${_renderResultHtml(info)}
      </div>
    `;
  }

  global.addEventListener('logistics:month-changed', () => render());
  global.addEventListener('logistics:date-changed', () => {
    if (qsState.openResult && qsState.mode === 'fab_time') runFabTimeQuery();
  });

  global.LogisticsQuickSearch = {
    setMode,
    closeResult,
    runDriverOrPlate,
    runFabTimeQuery,
    jumpToFabTab,
    render,
  };
})(window);
