/**
 * 需求矩陣線上直接編輯與儲存模組 (Online Demand Matrix Editor)
 * 支援：
 * 1. 格式 2 (6x6 單向委工原表 + 可編輯嘉晶外廠配額) 與 格式 1 (7x7 對稱矩陣 + 對稱鎖)
 * 2. Dirty State 琥珀色外框與差額微標 (+Δ / -Δ)
 * 3. What-If 85% 紅線衝擊側欄試算
 * 4. 放棄修改 / 還原基準 / PUT /api/months/<ym>/demand 儲存並刷新
 */
(function (global) {
  'use strict';

  const FABS_6X6 = ['8AB', '8C', '8D', '8E', '8F', '8S'];
  const FABS_7X7 = ['FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S', '嘉晶篤行', '嘉晶創新'];
  const INNER_6TO5 = { '8AB': 'FAB8AB', '8C': 'FAB8CD', '8D': 'FAB8CD', '8E': 'FAB8E', '8F': 'FAB8F', '8S': 'FAB8S' };
  const OUTER_FABS = ['嘉晶篤行', '嘉晶創新'];

  const edState = {
    yearMonth: '',
    viewFormat: 'format2_6x6', // 'format2_6x6' | 'format1_7x7'
    symmetricLock: true,
    lotSize: 22,
    orig6x6: {},
    curr6x6: {},
    origOuter: { '嘉晶篤行': 96, '嘉晶創新': 48 },
    currOuter: { '嘉晶篤行': 96, '嘉晶創新': 48 },
    orig7x7: {},
    curr7x7: {},
    corridorCaps: {}, // 現行方案各走廊供給運能
  };

  function _cloneMat(fabs, src) {
    const out = {};
    for (const f of fabs) {
      out[f] = {};
      for (const t of fabs) {
        out[f][t] = Number((src && src[f] && src[f][t]) || 0);
      }
    }
    return out;
  }

  function _symmetrize6to7(mat6, outer) {
    const merged = {};
    for (const f of FABS_6X6) {
      for (const t of FABS_6X6) {
        const fs = INNER_6TO5[f];
        const ts = INNER_6TO5[t];
        if (fs === ts) continue;
        const k = `${fs}->${ts}`;
        merged[k] = (merged[k] || 0) + Number((mat6[f] && mat6[f][t]) || 0);
      }
    }
    const mat7 = _cloneMat(FABS_7X7, {});
    const innerStd = ['FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S'];
    for (let i = 0; i < innerStd.length; i += 1) {
      for (let j = i + 1; j < innerStd.length; j += 1) {
        const u = innerStd[i];
        const v = innerStd[j];
        const bidir = (merged[`${u}->${v}`] || 0) + (merged[`${v}->${u}`] || 0);
        mat7[u][v] = bidir;
        mat7[v][u] = bidir;
      }
    }
    for (const ofab of OUTER_FABS) {
      const q = Number(outer[ofab] || 0);
      mat7.FAB8E[ofab] = q;
      mat7[ofab].FAB8E = q;
    }
    return mat7;
  }

  function _computeSummary() {
    let dirtyCount = 0;
    let totalRaw = 0;
    let total24h = 0;
    let mat7;

    if (edState.viewFormat === 'format2_6x6') {
      for (const f of FABS_6X6) {
        for (const t of FABS_6X6) {
          const cv = Number((edState.curr6x6[f] && edState.curr6x6[f][t]) || 0);
          const ov = Number((edState.orig6x6[f] && edState.orig6x6[f][t]) || 0);
          totalRaw += cv;
          if (cv !== ov) dirtyCount += 1;
        }
      }
      for (const ofab of OUTER_FABS) {
        if (Number(edState.currOuter[ofab] || 0) !== Number(edState.origOuter[ofab] || 0)) {
          dirtyCount += 1;
        }
      }
      mat7 = _symmetrize6to7(edState.curr6x6, edState.currOuter);
    } else {
      for (const f of FABS_7X7) {
        for (const t of FABS_7X7) {
          const cv = Number(edState.curr7x7[f][t] || 0);
          const ov = Number(edState.orig7x7[f][t] || 0);
          if (cv !== ov) dirtyCount += 1;
        }
      }
      mat7 = edState.curr7x7;
    }

    for (const f of FABS_7X7) {
      for (const t of FABS_7X7) {
        if (f !== t) total24h += Number(mat7[f][t] || 0);
      }
    }
    if (edState.viewFormat === 'format1_7x7') totalRaw = total24h;

    return { dirtyCount, totalRaw, total24h, mat7 };
  }

  function loadFromBundle(ym, bundle) {
    if (!ym || !bundle) return;
    edState.yearMonth = ym;
    const raw = bundle.demand_raw || {};
    const fmt = raw.input_format === 'format2_6x6' ? 'format2_6x6' : 'format1_7x7';
    edState.viewFormat = fmt;
    edState.lotSize = Number(raw.lot_size || 22);

    const outer = raw.outer_quotas || { '嘉晶篤行': 96, '嘉晶創新': 48 };
    edState.origOuter = { '嘉晶篤行': Number(outer['嘉晶篤行'] || 0), '嘉晶創新': Number(outer['嘉晶創新'] || 0) };
    edState.currOuter = { ...edState.origOuter };

    if (fmt === 'format2_6x6' && raw.raw_matrix && raw.raw_matrix.matrix) {
      edState.orig6x6 = _cloneMat(FABS_6X6, raw.raw_matrix.matrix);
      edState.curr6x6 = _cloneMat(FABS_6X6, raw.raw_matrix.matrix);
      edState.orig7x7 = _symmetrize6to7(edState.orig6x6, edState.origOuter);
      edState.curr7x7 = _symmetrize6to7(edState.curr6x6, edState.currOuter);
    } else {
      const m7 = _cloneMat(FABS_7X7, {});
      for (const row of (bundle.demand_matrix || [])) {
        if (m7[row.from_fab] && row.to_fab in m7[row.from_fab]) {
          m7[row.from_fab][row.to_fab] = Number(row.demand_batches || 0);
        }
      }
      edState.orig7x7 = m7;
      edState.curr7x7 = _cloneMat(FABS_7X7, m7);
      edState.orig6x6 = _cloneMat(FABS_6X6, {});
      edState.curr6x6 = _cloneMat(FABS_6X6, {});
    }

    // 計算現行排程供給作為 What-If 側欄參考
    edState.corridorCaps = {};
    const scheds = (bundle.schedules_by_plan && (bundle.schedules_by_plan.plan3 || bundle.schedules_by_plan.plan2))
      || (typeof fallbackData !== 'undefined' && fallbackData.schedules_plan3) || [];
    for (const s of scheds) {
      if (s.car_id === 'Car_U' || s.is_break === 1 || !s.capacity_batches) continue;
      if (s.origin_fab && s.dest_fab) {
        const k = `${s.origin_fab}->${s.dest_fab}`;
        edState.corridorCaps[k] = (edState.corridorCaps[k] || 0) + Number(s.capacity_batches || 0);
      }
    }

    render();
    _syncDemandKpis();
  }

  function _syncDemandKpis() {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx) return;
    const fmt = ctx.formatNum;
    const { total24h, mat7 } = _computeSummary();

    const kpiTot = document.getElementById('kpi-demand-total');
    if (kpiTot) {
      kpiTot.innerHTML = `${fmt(total24h)} <span class="text-xs font-normal text-slate-400">批/天</span>`;
    }
    const kpiSub = document.getElementById('kpi-demand-sub');
    if (kpiSub) {
      const shiftAvg = Math.ceil(total24h / 2);
      const hrAvg = Math.round(total24h / 24);
      kpiSub.innerHTML = `單班平均：<b>${fmt(shiftAvg)} 批/班</b> ｜ 每小時約 ${fmt(hrAvg)} 批`;
    }
    const hdrSub = document.getElementById('demandHeaderSubtitle');
    if (hdrSub) {
      hdrSub.innerHTML = `依據 <b>${ctx.escapeHtml(edState.yearMonth)}</b> 月度需求建置，展示全廠 <b>7 大廠區節點</b>、<b>22 條跨廠活躍走廊</b> 之整日搬運需求（總計 <b>${fmt(total24h)} 批/天</b>）。`;
    }
    // 找出最大動脈
    let topPair = '';
    let topVal = 0;
    for (let i = 0; i < FABS_7X7.length; i += 1) {
      for (let j = i + 1; j < FABS_7X7.length; j += 1) {
        const u = FABS_7X7[i];
        const v = FABS_7X7[j];
        const bidir = (mat7[u][v] || 0) + (mat7[v][u] || 0);
        if (bidir > topVal) {
          topVal = bidir;
          topPair = `${u} ⇄ ${v}`;
        }
      }
    }
    const topEl = document.getElementById('kpi-demand-top-val');
    const topSubEl = document.getElementById('kpi-demand-top-sub');
    if (topEl && topVal > 0) {
      topEl.innerHTML = `${fmt(topVal)} <span class="text-xs font-normal text-slate-400">批 (雙向)</span>`;
    }
    if (topSubEl && topPair && total24h > 0) {
      const pct = ((topVal / total24h) * 100).toFixed(1);
      topSubEl.innerHTML = `<b>${ctx.escapeHtml(topPair)}</b> ｜ 佔全廠總需求 <b>${pct}%</b>`;
    }
  }

  function switchView(fmt) {
    if (fmt === 'format2_6x6' || fmt === 'format1_7x7') {
      edState.viewFormat = fmt;
      render();
    }
  }

  function toggleSymmetricLock(checked) {
    edState.symmetricLock = Boolean(checked);
  }

  function onCellChange(fromFab, toFab, rawVal) {
    const val = Math.max(0, parseInt(rawVal || '0', 10) || 0);
    if (edState.viewFormat === 'format2_6x6') {
      if (fromFab === toFab) return;
      edState.curr6x6[fromFab][toFab] = val;
    } else {
      if (fromFab === toFab) return;
      edState.curr7x7[fromFab][toFab] = val;
      if (edState.symmetricLock) {
        edState.curr7x7[toFab][fromFab] = val;
      }
    }
    render();
    _syncDemandKpis();
  }

  function onOuterQuotaChange(outerFab, rawVal) {
    const val = Math.max(0, parseInt(rawVal || '0', 10) || 0);
    edState.currOuter[outerFab] = val;
    render();
    _syncDemandKpis();
  }

  function discardChanges() {
    edState.curr6x6 = _cloneMat(FABS_6X6, edState.orig6x6);
    edState.currOuter = { ...edState.origOuter };
    edState.curr7x7 = _cloneMat(FABS_7X7, edState.orig7x7);
    render();
    _syncDemandKpis();
  }

  async function saveChanges() {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx || !edState.yearMonth) return;
    if (ctx.state.offlineMode) {
      alert('目前為離線快照模式，無法寫入資料庫。');
      return;
    }
    const { dirtyCount, total24h } = _computeSummary();
    const msg = dirtyCount > 0
      ? `確定要將 ${dirtyCount} 處需求修改（預估 24H 總量 ${ctx.formatNum(total24h)} 批）寫入 ${edState.yearMonth} 並自動重新求解嗎？`
      : `確定要儲存目前 ${edState.yearMonth} 需求矩陣（24H 總量 ${ctx.formatNum(total24h)} 批）並自動重新求解嗎？`;
    if (!global.confirm(msg)) return;
    const payload = edState.viewFormat === 'format2_6x6'
      ? {
          input_format: 'format2_6x6',
          lot_size: edState.lotSize,
          raw_matrix: edState.curr6x6,
          outer_quotas: edState.currOuter,
        }
      : {
          input_format: 'format1_7x7',
          lot_size: edState.lotSize,
          raw_matrix: edState.curr7x7,
        };

    const statusEl = document.getElementById('demandEditorStatusMsg');
    const saveBtn = document.getElementById('demandSaveBtn') || document.getElementById('demandSaveSyncBtn');
    const origSaveText = saveBtn ? saveBtn.textContent : '';
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = '儲存並求解中...';
    }
    try {
      const resp = await apiFetch(`/api/months/${edState.yearMonth}/demand`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const res = await resp.json();
      if (!resp.ok) {
        throw new Error(res.error || `儲存失敗 (${resp.status})`);
      }
      if (statusEl) {
        statusEl.textContent = `✅ 已儲存至 ${edState.yearMonth}（24H 總量 ${ctx.formatNum(res.total_24h_batches)} 批），正在重新求解排程...`;
        statusEl.className = 'text-xs text-cyan-300 font-bold';
      }
      if (global.LogisticsMonthlyHub && typeof global.LogisticsMonthlyHub.runOptimize === 'function') {
        await global.LogisticsMonthlyHub.runOptimize(edState.yearMonth);
      } else {
        await ctx.refreshMonthsList(edState.yearMonth);
        await ctx.setMonth(edState.yearMonth);
      }
    } catch (err) {
      if (statusEl) {
        statusEl.textContent = `❌ ${err.message}`;
        statusEl.className = 'text-xs text-rose-400 font-bold';
      }
      if (global.LogisticsMonthlyHub && typeof global.LogisticsMonthlyHub.showToast === 'function') {
        global.LogisticsMonthlyHub.showToast(`儲存失敗：${err.message}`, 'error');
      }
    } finally {
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = origSaveText;
      }
    }
  }

  function render() {
    const container = document.getElementById('onlineDemandEditorContainer');
    const ctx = global.LogisticsMonthCtx;
    if (!container || !ctx) return;
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatNum;
    const { dirtyCount, totalRaw, total24h, mat7 } = _computeSummary();

    const isF2 = edState.viewFormat === 'format2_6x6';
    const fabs = isF2 ? FABS_6X6 : FABS_7X7;
    const currMat = isF2 ? edState.curr6x6 : edState.curr7x7;
    const origMat = isF2 ? edState.orig6x6 : edState.orig7x7;

    // 浮動變更欄
    const dirtyBanner = dirtyCount > 0
      ? `<div class="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded-xl bg-amber-950/60 border border-amber-500/60 text-xs">
           <span class="text-amber-200 font-bold">⚠️ 尚有 ${dirtyCount} 處未儲存修改 ｜ 預估 24H 總需求：${fmt(total24h)} 批</span>
           <div class="flex items-center gap-2">
             <button onclick="LogisticsDemandEditor.discardChanges()" class="px-3 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-600 font-bold">放棄修改</button>
             <button onclick="LogisticsDemandEditor.discardChanges()" class="px-3 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-amber-300 border border-amber-500/40 font-bold">還原基準</button>
             <button id="demandSaveBtn" onclick="LogisticsDemandEditor.saveChanges()" class="px-3.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-400 text-slate-950 font-black shadow disabled:opacity-50 disabled:cursor-not-allowed">儲存至 ${esc(edState.yearMonth)} 並重新求解</button>
           </div>
         </div>`
      : `<div class="flex items-center justify-between text-xs text-slate-400 px-1">
           <span id="demandEditorStatusMsg">🟢 資料與 ${esc(edState.yearMonth)} 資料庫同步（24H 總量 ${fmt(total24h)} 批）</span>
           <button id="demandSaveSyncBtn" onclick="LogisticsDemandEditor.saveChanges()" class="px-3 py-1 rounded-lg bg-cyan-600/30 hover:bg-cyan-600 text-cyan-200 hover:text-white border border-cyan-500/40 font-bold transition disabled:opacity-50 disabled:cursor-not-allowed">儲存並重新求解</button>
         </div>`;

    // 主表格 HTML
    let tableHtml = `<table class="w-full text-xs border-collapse font-mono tabular-nums"><thead><tr class="bg-slate-900 text-slate-300"><th class="p-2 border border-slate-700 text-left">From \\ To</th>`;
    for (const t of fabs) {
      tableHtml += `<th class="p-2 border border-slate-700 text-center">${esc(t.replace('FAB', ''))}</th>`;
    }
    tableHtml += `<th class="p-2 border border-slate-700 text-right text-cyan-300">Sum</th></tr></thead><tbody>`;

    for (const f of fabs) {
      let rowSum = 0;
      tableHtml += `<tr class="hover:bg-slate-800/60"><td class="p-2 border border-slate-700 font-bold text-slate-200 bg-slate-900/70">${esc(f.replace('FAB', ''))}</td>`;
      for (const t of fabs) {
        const isDiag = (f === t);
        const cv = Number((currMat[f] && currMat[f][t]) || 0);
        const ov = Number((origMat[f] && origMat[f][t]) || 0);
        rowSum += cv;
        const delta = cv - ov;
        const dirtyCls = (!isDiag && delta !== 0) ? ' demand-cell-dirty' : '';
        const lockCls = isDiag ? ' demand-cell-locked' : '';
        const deltaBadge = (!isDiag && delta !== 0)
          ? `<span class="block text-[10px] font-bold ${delta > 0 ? 'text-amber-300' : 'text-emerald-300'}">${delta > 0 ? '+' : ''}${delta}</span>`
          : '';

        tableHtml += `<td class="p-1.5 border border-slate-700/80 text-center">
          <input type="number" min="0" value="${cv}" ${isDiag ? 'disabled' : ''}
            data-demand-cell="${esc(f)}->${esc(t)}" data-from="${esc(f)}" data-to="${esc(t)}"
            onchange="LogisticsDemandEditor.onCellChange('${esc(f)}','${esc(t)}',this.value)"
            class="demand-cell-input${dirtyCls}${lockCls}" />
          ${deltaBadge}
        </td>`;
      }
      tableHtml += `<td class="p-2 border border-slate-700 text-right font-bold text-cyan-300">${fmt(rowSum)}</td></tr>`;
    }
    tableHtml += `</tbody></table>`;

    // 外廠配額卡 (Format 2)
    let outerHtml = '';
    if (isF2) {
      outerHtml = `
        <div class="mt-4 p-4 rounded-xl bg-slate-900/80 border border-slate-700 flex flex-wrap items-center justify-between gap-4">
          <div class="text-xs">
            <div class="font-bold text-emerald-300">🏭 嘉晶外廠單向配額設定（自動對等換算往返 24H 運量）</div>
            <div class="text-slate-400 mt-0.5">原表內廠單向加總：<b>${fmt(totalRaw)} 批</b> ｜ 換算後全網 24H 總計：<b>${fmt(total24h)} 批</b></div>
          </div>
          <div class="flex flex-wrap items-center gap-4 text-xs">
            ${OUTER_FABS.map(ofab => {
              const q = Number(edState.currOuter[ofab] || 0);
              const oq = Number(edState.origOuter[ofab] || 0);
              const d = q - oq;
              return `<label class="flex items-center gap-2 bg-slate-800 px-3 py-1.5 rounded-lg border ${d !== 0 ? 'border-amber-500' : 'border-slate-700'}">
                <span class="font-bold text-slate-200">${esc(ofab)}</span>
                <input type="number" min="0" value="${q}" data-outer-quota="${esc(ofab)}" data-outer="${esc(ofab)}"
                  onchange="LogisticsDemandEditor.onOuterQuotaChange('${esc(ofab)}',this.value)"
                  class="demand-cell-input${d !== 0 ? ' demand-cell-dirty' : ''}" />
                ${d !== 0 ? `<span class="text-amber-300 font-mono font-bold">${d > 0 ? '+' : ''}${d}</span>` : ''}
              </label>`;
            }).join('')}
          </div>
        </div>
      `;
    }

    // What-If 85% 紅線衝擊試算側欄
    const alerts = [];
    for (const f of FABS_7X7) {
      for (const t of FABS_7X7) {
        if (f === t) continue;
        const d = mat7[f][t] || 0;
        if (d <= 0) continue;
        const cap = edState.corridorCaps[`${f}->${t}`] || 0;
        const util = cap > 0 ? (d / cap) * 100 : 999;
        if (util > 85.0) {
          alerts.push({ f, t, d, cap, util });
        }
      }
    }
    alerts.sort((a, b) => b.util - a.util);

    const whatIfHtml = alerts.length
      ? alerts.slice(0, 6).map(a => `<div class="flex items-center justify-between text-[11px] py-1 border-b border-slate-700/60">
          <span class="text-slate-200">${esc(a.f.replace('FAB',''))}➔${esc(a.t.replace('FAB',''))}</span>
          <span class="font-mono font-bold text-rose-400">${a.cap > 0 ? `${a.util.toFixed(1)}%` : '待重算'} (${fmt(a.d)}/${fmt(a.cap)})</span>
        </div>`).join('')
      : '<div class="text-xs text-emerald-300">🟢 依目前供給檢視，全走廊維持於 85.0% 安全紅線內。</div>';

    container.innerHTML = `
      <div class="bg-slate-800 border border-slate-700 rounded-2xl p-5 shadow-xl space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 class="text-base font-bold text-white flex items-center gap-2">
              <i class="fa-solid fa-pen-to-square text-cyan-400"></i>
              需求矩陣線上編輯器 (${esc(edState.yearMonth)})
            </h3>
            <p class="text-xs text-slate-400 mt-0.5">支援直接修改並即時預估 85% 紅線衝擊，儲存後將原子寫入該月蜂巢。</p>
          </div>
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <button onclick="LogisticsDemandEditor.switchView('format2_6x6')" class="px-3 py-1.5 rounded-lg font-bold ${isF2 ? 'bg-cyan-600 text-white' : 'bg-slate-900 text-slate-300 border border-slate-700'}">格式 2 (6×6 委工)</button>
            <button onclick="LogisticsDemandEditor.switchView('format1_7x7')" class="px-3 py-1.5 rounded-lg font-bold ${!isF2 ? 'bg-cyan-600 text-white' : 'bg-slate-900 text-slate-300 border border-slate-700'}">格式 1 (7×7 對稱)</button>
            ${!isF2 ? `<label class="flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-900 border border-slate-700 text-slate-300 cursor-pointer">
              <input type="checkbox" ${edState.symmetricLock ? 'checked' : ''} onchange="LogisticsDemandEditor.toggleSymmetricLock(this.checked)"> 對稱連動鎖
            </label>` : ''}
          </div>
        </div>

        ${dirtyBanner}

        <div class="grid grid-cols-1 xl:grid-cols-4 gap-4">
          <div class="xl:col-span-3 overflow-x-auto">
            ${tableHtml}
            ${outerHtml}
          </div>
          <div class="bg-slate-900/90 border border-slate-700 rounded-xl p-4 space-y-2">
            <div class="text-xs font-bold text-amber-300 flex items-center gap-1.5">
              <i class="fa-solid fa-triangle-exclamation"></i> What-If 85% 紅線試算
            </div>
            <p class="text-[11px] text-slate-400">若新增批數導致既有班表超過 85%，儲存時將自動執行排程求解並更新稽核結果。</p>
            <div class="pt-1 space-y-1">${whatIfHtml}</div>
          </div>
        </div>
      </div>
    `;
    if (typeof global.syncGlobalDirtyStaleBanner === 'function') {
      global.syncGlobalDirtyStaleBanner();
    }
  }

  function getDirtyCount() {
    if (!edState.yearMonth || !edState.curr6x6 || !edState.curr6x6['8AB']) return 0;
    return _computeSummary().dirtyCount;
  }

  global.addEventListener('logistics:month-changed', (ev) => {
    if (ev.detail && ev.detail.yearMonth && ev.detail.bundle) {
      loadFromBundle(ev.detail.yearMonth, ev.detail.bundle);
    }
  });

  global.LogisticsDemandEditor = {
    loadFromBundle,
    switchView,
    toggleSymmetricLock,
    onCellChange,
    onOuterQuotaChange,
    discardChanges,
    saveChanges,
    getDirtyCount,
    render,
  };
})(window);
