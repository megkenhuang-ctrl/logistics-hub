/**
 * 動態月份司機排班矩陣 (28~31 欄) + 一例一休黃燈告警 + 日曆計畫暫停切換 + 動態運能趨勢圖
 */
(function (global) {
  'use strict';

  const CAR_ORDER = ['Car_A', 'Car_B', 'Car_C', 'Car_D', 'Car_E', 'Car_U'];
  let dynamicTrendChart = null;

  function renderRosterAndCalendar(yearMonth, bundle) {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || !yearMonth || !bundle) return;
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatNum;
    const dates = ctx.getMonthDates(yearMonth);
    const daysCnt = dates.length;

    // 動態更新匯出下載連結
    const xlBtn = document.getElementById('btnRosterExportXlsx');
    const csvBtn = document.getElementById('btnRosterExportCsv');
    const jsonBtn = document.getElementById('btnRosterExportJson');
    if (xlBtn) xlBtn.href = apiUrl(`/api/months/${yearMonth}/export/roster?format=xlsx`);
    if (csvBtn) csvBtn.href = apiUrl(`/api/months/${yearMonth}/export/roster?format=csv`);
    if (jsonBtn) jsonBtn.href = apiUrl(`/api/months/${yearMonth}/export/roster?format=json`);

    const hdrTitle = document.getElementById('rosterHubTitle');
    if (hdrTitle) {
      hdrTitle.innerHTML = `<i class="fa-solid fa-id-card-clip text-amber-400"></i> ${esc(yearMonth)} (${daysCnt} 天) 司機與車輛排班管理看板 (Driver & Fleet Roster Hub)`;
    }
    const hdrSub = document.getElementById('rosterHubSub');
    if (hdrSub) {
      hdrSub.textContent = `完整數位化 ${yearMonth} 全月 (${daysCnt} 天) 車輛調度、執勤司機排班、日夜班輪替及出勤工時統計分析。`;
    }
    const statsSub = document.getElementById('rosterDriverStatsSub');
    if (statsSub) {
      statsSub.textContent = `統計 ${yearMonth} 月份各司機總執勤班次、日夜班輪值分佈、主責車輛與累計工時估算。`;
    }
    const matSub = document.getElementById('rosterMatrixSub');
    if (matSub && dates.length > 0) {
      matSub.textContent = `展示 ${dates[0].replace(/-/g, '/')}～${dates[dates.length - 1].slice(5).replace(/-/g, '/')} 全月 (${daysCnt} 天) 每日、日夜雙班 6 輛車之執勤司機全景排程。`;
    }
    const trendHdr = document.getElementById('trendChartTitle');
    if (trendHdr) {
      trendHdr.textContent = `${yearMonth} 全月 ${daysCnt} 天實際動態運能趨勢 (${daysCnt}-Day Actual Fleet Capacity vs. Demand)`;
    }

    const rosObj = bundle.roster || {};
    const rows = rosObj.rows || bundle.driver_roster || [];
    const plateMap = rosObj.plate_map || (bundle.meta && bundle.meta.plate_map) || {};
    const streakWarnings = rosObj.streak_warnings || [];
    const calRows = bundle.daily_ops_calendar || (bundle.calendar && bundle.calendar.days) || [];
    const calMap = {};
    for (const c of calRows) calMap[c.date] = c;

    // 渲染一例一休告警橫幅與當日計畫暫停切換列
    const warnBanner = document.getElementById('rosterAuditAlertsStrip');
    if (warnBanner) {
      const suspDates = calRows.filter(c => c.ops_mode === 'planned_suspend').map(c => c.date);
      const activeD = ctx.state.activeDate || dates[0];
      const activeCal = calMap[activeD] || { ops_mode: 'normal', note: '' };
      const isActiveSusp = activeCal.ops_mode === 'planned_suspend';

      const warnHtml = streakWarnings.length
        ? streakWarnings.map(w => `<span class="px-2.5 py-1 rounded-lg bg-amber-500/20 border border-amber-500/50 text-amber-200 font-bold">⚠️ ${esc(w.driver)} 連續出勤 ${esc(w.days || w.streak_days)} 天 (${esc(w.start_date)}～${esc(w.end_date)})</span>`).join('')
        : '<span class="px-2.5 py-1 rounded-lg bg-emerald-500/15 border border-emerald-500/40 text-emerald-300 font-bold">🟢 連七天一例一休告警：0 件</span>';

      const suspHtml = suspDates.length
        ? `<span class="px-2.5 py-1 rounded-lg bg-slate-700/60 border border-slate-500/50 text-slate-200 font-mono">⏸️ 計畫暫停運送 (${suspDates.length}天)：${suspDates.map(d => esc(d.slice(5))).join(', ')}</span>`
        : '<span class="px-2.5 py-1 rounded-lg bg-slate-800 text-slate-400">⏸️ 無計畫暫停運送日</span>';

      const noteSafe = activeCal.note ? `（備註：${esc(activeCal.note)}）` : '';

      const calButtonsHtml = dates.map(dStr => {
        const isSusp = calMap[dStr] && calMap[dStr].ops_mode === 'planned_suspend';
        const dayNum = dStr.slice(8, 10);
        return `<button data-cal-date="${esc(dStr)}" onclick="LogisticsRosterTrend.viewDate('${esc(dStr)}')"
          class="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold border transition ${dStr === activeD ? 'ring-2 ring-cyan-400 ' : ''}${isSusp ? 'bg-slate-600 text-white border-slate-400' : 'bg-slate-800 hover:bg-slate-700 text-slate-300 border-slate-700'}"
          title="僅切換檢視到 ${esc(dStr)}，不會修改資料${isSusp ? '（此日為計畫暫停運送）' : ''}">${esc(dayNum)}${isSusp ? '⏸️' : ''}</button>`;
      }).join('');

      warnBanner.innerHTML = `
        <div class="p-4 rounded-2xl bg-slate-900/90 border border-slate-700 text-xs space-y-3">
          <div class="flex flex-wrap items-center gap-1 pb-2 border-b border-slate-800">
            <span class="text-[11px] text-slate-400 mr-1">📅 選擇日期（只切換檢視，不會改資料）：</span>
            ${calButtonsHtml}
          </div>
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div class="flex flex-wrap items-center gap-2">
              ${warnHtml}
              ${suspHtml}
            </div>
            <div class="flex items-center gap-2">
              <span class="text-slate-400 font-mono">${esc(activeD)}${noteSafe}</span>
              <button id="toggleDaySuspendBtn"
                onclick="LogisticsRosterTrend.toggleDaySuspend('${esc(activeD)}')"
                class="px-3 py-1.5 rounded-lg font-bold transition border ${isActiveSusp ? 'bg-emerald-600 hover:bg-emerald-500 text-white border-emerald-400' : 'bg-slate-700 hover:bg-slate-600 text-slate-100 border-slate-500'}">
                ${isActiveSusp ? `▶️ 將 ${esc(activeD.slice(5))} 恢復正常營運（會修改資料）` : `⏸️ 將 ${esc(activeD.slice(5))} 設為計畫暫停運送（會修改資料）`}
              </button>
            </div>
          </div>
        </div>
      `;
    }

    // 渲染動態 28~31 欄 #rosterMatrixTable
    const ganttTitle = document.getElementById('ganttMatrixTitle');
    if (ganttTitle) {
      ganttTitle.textContent = `全月車輛排班總覽甘特矩陣 (${yearMonth} · ${dates.length} 天)`;
    }
    const matrixTable = document.getElementById('rosterMatrixTable');
    if (matrixTable) {
      const lookup = {};
      for (const r of rows) {
        lookup[`${r.car_id}|${String(r.shift || '').toLowerCase()}|${r.date}`] = r;
      }

      let thead = `<thead><tr class="text-[11px] font-mono text-slate-300 border-b border-slate-700">
        <th class="sticky-left-col py-2.5 px-3 border-r border-slate-700 text-left min-w-[130px]">車輛 / 班別</th>`;
      for (const dStr of dates) {
        const w = ctx.weekdayZhShort(dStr);
        const wk = ctx.isWeekend(dStr);
        const isSusp = calMap[dStr] && calMap[dStr].ops_mode === 'planned_suspend';
        const thCls = isSusp
          ? 'suspend-day-col text-slate-300'
          : (wk ? 'bg-indigo-950/50 text-indigo-300' : 'text-slate-300');
        thead += `<th class="py-2 px-1.5 border-r border-slate-800 text-center min-w-[66px] ${thCls}">
          <div>${esc(dStr.slice(5).replace('-', '/'))}</div>
          <div class="text-[10px]">(${esc(w)})${isSusp ? ' ⏸️' : ''}</div>
        </th>`;
      }
      thead += `</tr></thead>`;

      let tbody = `<tbody class="text-[11px] divide-y divide-slate-800">`;
      for (const cid of CAR_ORDER) {
        const cname = cid.replace('_', ' ');
        const plate = plateMap[cid] || '';
        for (const [sLower, sZh] of [['day', '☀️日班'], ['night', '🌙夜班']]) {
          tbody += `<tr class="hover:bg-slate-800/40">
            <td class="sticky-left-col py-2 px-3 border-r border-slate-700 font-bold text-slate-200 whitespace-nowrap">
              <div>${esc(cname)} <span class="text-[10px] font-mono text-cyan-300">${esc(plate)}</span></div>
              <div class="text-[10px] text-slate-400">${esc(sZh)}</div>
            </td>`;
          for (const dStr of dates) {
            const rec = lookup[`${cid}|${sLower}|${dStr}`];
            const isSusp = calMap[dStr] && calMap[dStr].ops_mode === 'planned_suspend';
            const wk = ctx.isWeekend(dStr);
            const drv = isSusp ? '計畫暫停' : (rec ? (rec.driver || '無班次') : '無班次');
            const st = rec ? rec.status : '無班次';
            const isWarnDrv = !isSusp && streakWarnings.some(w => w.driver === drv && dStr >= w.start_date && dStr <= w.end_date);

            let cellCls = 'text-slate-500';
            if (isSusp) cellCls = 'suspend-day-col text-slate-400';
            else if (st === '執勤') cellCls = isWarnDrv ? 'bg-amber-500/20 text-amber-200 font-bold' : 'text-slate-100 font-semibold';
            else if (wk) cellCls = 'bg-indigo-950/20 text-slate-500';

            tbody += `<td class="py-1.5 px-1 border-r border-slate-800/80 text-center whitespace-nowrap ${cellCls}">${esc(drv)}</td>`;
          }
          tbody += `</tr>`;
        }
      }
      tbody += `</tbody>`;
      matrixTable.innerHTML = thead + tbody;
    }

    // 同步動態 28~31 天趨勢圖 (Online API 或 Offline 計算)
    renderMonthlyTrendChart(yearMonth, bundle);
  }

  async function renderMonthlyTrendChart(yearMonth, bundle) {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || !yearMonth) return;

    const baseTbl = (typeof global.actualOpsBaseTable === 'string' && global.actualOpsBaseTable)
      ? global.actualOpsBaseTable
      : 'schedules_plan3';

    let trendData = null;
    if (!ctx.state.offlineMode) {
      try {
        const resp = await apiFetch(`/api/monthly_trend?month=${encodeURIComponent(yearMonth)}&table=${encodeURIComponent(baseTbl)}`, { cache: 'no-store' });
        if (resp.ok) trendData = await resp.json();
      } catch (_e) { /* fallback */ }
    }

    if (!trendData) {
      // 離線由 bundle 估算 28~31 天趨勢
      const dates = ctx.getMonthDates(yearMonth);
      const totDem = (bundle.meta && bundle.meta.total_demand_24h) || 0;
      const calMap = {};
      for (const c of (bundle.daily_ops_calendar || [])) calMap[c.date] = c.ops_mode;
      const scheds = (bundle.schedules_by_plan && (bundle.schedules_by_plan.plan3 || bundle.schedules_by_plan.plan2 || bundle.schedules_by_plan.original)) || [];
      const carCap = { day: {}, night: {} };
      for (const s of scheds) {
        if (s.is_break === 1) continue;
        const sh = String(s.shift || '').toLowerCase();
        if (carCap[sh]) carCap[sh][s.car_id] = (carCap[sh][s.car_id] || 0) + Number(s.capacity_batches || 0);
      }
      const ros = bundle.driver_roster || [];
      const details = dates.map(d => {
        const isSusp = calMap[d] === 'planned_suspend';
        const dAct = ros.filter(r => r.date === d && String(r.shift).toLowerCase() === 'day' && r.status === '執勤');
        const nAct = ros.filter(r => r.date === d && String(r.shift).toLowerCase() === 'night' && r.status === '執勤');
        const tCap = dAct.reduce((a, r) => a + (carCap.day[r.car_id] || 0), 0) + nAct.reduce((a, r) => a + (carCap.night[r.car_id] || 0), 0);
        return { date: d, total_cap: tCap, demand: isSusp ? 0 : totDem, ops_mode: isSusp ? 'planned_suspend' : 'normal', is_planned_suspend: isSusp };
      });
      const normD = details.filter(x => !x.is_planned_suspend);
      const avgNormCap = normD.length ? (normD.reduce((a, b) => a + b.total_cap, 0) / normD.length) : 0;
      const avgAll = details.length ? (details.reduce((a, b) => a + b.total_cap, 0) / details.length).toFixed(1) : 0;
      const avgRate = (normD.length && totDem > 0) ? Number(((avgNormCap / totDem) * 100).toFixed(1)) : 0;
      trendData = {
        total_demand_24h: totDem,
        dates,
        total_caps: details.map(x => x.total_cap),
        demands: details.map(x => x.demand),
        details,
        monthly_stats: {
          avg_daily_cap: Number(avgAll),
          avg_fulfillment_rate: avgRate,
          normal_days_count: normD.length,
          planned_suspend_days_count: details.length - normD.length,
          days_above_demand: normD.filter(x => x.total_cap >= totDem).length,
        },
      };
    }

    const st = trendData.monthly_stats || {};
    const kpiDem = document.getElementById('trendKpiDemand');
    if (kpiDem) {
      const demVal = trendData.total_demand_24h ?? (bundle && bundle.meta && bundle.meta.total_demand_24h) ?? 0;
      kpiDem.textContent = `${ctx.formatNum(demVal)} 批`;
    }
    const kpiAvg = document.getElementById('trendKpiAvgCap');
    if (kpiAvg) kpiAvg.textContent = `${ctx.formatNum(Math.round(st.avg_daily_cap || 0))} 批`;
    const kpiRate = document.getElementById('trendKpiAvgRate');
    if (kpiRate) {
      const rate = st.avg_fulfillment_rate;
      if (rate !== undefined && rate !== null) {
        kpiRate.textContent = `${rate}%`;
        kpiRate.className = `text-sm font-bold font-mono ${rate >= 100 ? 'text-emerald-400' : 'text-amber-400'}`;
      } else {
        kpiRate.textContent = '--%';
      }
    }
    const kpiPass = document.getElementById('trendKpiPassDays');
    if (kpiPass) {
      const normCnt = st.normal_days_count ?? (trendData.dates || []).length;
      const suspCnt = st.planned_suspend_days_count ?? 0;
      const passCnt = st.days_above_demand ?? 0;
      kpiPass.textContent = `${passCnt}天 / ${normCnt}正常日 (暫停${suspCnt}天)`;
    }

    const canvas = document.getElementById('monthlyDynamicTrendChart');
    if (!canvas || typeof Chart === 'undefined') return;
    if (dynamicTrendChart) {
      dynamicTrendChart.destroy();
      dynamicTrendChart = null;
    }

    const labels = (trendData.dates || []).map(d => d.slice(5));
    const caps = trendData.total_caps || [];
    const dems = trendData.demands || [];
    const pointColors = (trendData.details || []).map(dt => (dt.is_planned_suspend ? '#94a3b8' : '#38bdf8'));

    dynamicTrendChart = new Chart(canvas.getContext('2d'), {
      type: 'line',
      data: {
        labels,
        datasets: [
          {
            label: '實際總運能 (批)',
            data: caps,
            borderColor: '#38bdf8',
            backgroundColor: 'rgba(56, 189, 248, 0.14)',
            pointBackgroundColor: pointColors,
            tension: 0.25,
            fill: true,
          },
          {
            label: '基準需求線 (計畫暫停日歸零)',
            data: dems,
            borderColor: '#f43f5e',
            borderDash: [6, 4],
            pointRadius: 2,
            tension: 0,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        onClick: (_ev, elems) => {
          if (elems && elems.length > 0) {
            const idx = elems[0].index;
            const dStr = (trendData.dates || [])[idx];
            if (dStr) ctx.setDate(dStr);
          }
        },
        plugins: {
          legend: { labels: { color: '#cbd5e1', font: { size: 11 } } },
        },
        scales: {
          x: { ticks: { color: '#94a3b8', font: { size: 10 } }, grid: { color: 'rgba(51,65,85,0.4)' } },
          y: { ticks: { color: '#94a3b8', font: { size: 10 } }, grid: { color: 'rgba(51,65,85,0.4)' } },
        },
      },
    });
  }

  async function toggleDaySuspend(dateStr) {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || !dateStr || ctx.state.offlineMode) return;
    const ym = dateStr.slice(0, 7);
    const bundle = ctx.state.monthDetails[ym] || {};
    const calRows = bundle.daily_ops_calendar || [];
    const curRow = calRows.find(c => c.date === dateStr);
    const nextMode = curRow && curRow.ops_mode === 'planned_suspend' ? 'normal' : 'planned_suspend';
    const mmdd = dateStr.slice(5).replace('-', '/');
    const msg = nextMode === 'planned_suspend'
      ? `確定要把 ${mmdd} 設為「計畫暫停運送」嗎？\n該日將不排車，需求計為 0，儲存後須重新求解排程。`
      : `確定要把 ${mmdd} 恢復為「正常營運」嗎？\n該日將重新納入排程與需求，儲存後須重新求解排程。`;
    if (!global.confirm(msg)) return;

    try {
      const resp = await apiFetch(`/api/months/${ym}/calendar`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ date: dateStr, ops_mode: nextMode, note: curRow ? (curRow.note || '') : '' }),
      });
      if (!resp.ok) {
        const e = await resp.json();
        throw new Error(e.error || '日曆更新失敗');
      }
      await ctx.refreshMonthsList(ym);
      await ctx.setMonth(ym, dateStr);
    } catch (err) {
      alert(err.message);
    }
  }

  global.addEventListener('logistics:month-changed', (ev) => {
    if (ev.detail && ev.detail.yearMonth && ev.detail.bundle) {
      renderRosterAndCalendar(ev.detail.yearMonth, ev.detail.bundle);
    }
  });
  global.addEventListener('logistics:date-changed', (ev) => {
    const ctx = global.LogisticsMonthCtx;
    if (ctx && ev.detail && ev.detail.yearMonth) {
      renderRosterAndCalendar(ev.detail.yearMonth, ctx.state.monthDetails[ev.detail.yearMonth]);
    }
  });

  function viewDate(dateStr) {
    const ctx = global.LogisticsMonthCtx;
    if (ctx && typeof ctx.setDate === 'function') ctx.setDate(dateStr);
  }

  global.LogisticsRosterTrend = {
    viewDate,
    renderRosterAndCalendar,
    renderMonthlyTrendChart,
    toggleDaySuspend,
  };
})(window);
