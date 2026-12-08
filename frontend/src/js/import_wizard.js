/**
 * 三步驟引導式月度匯入精靈 (Monthly Import Wizard)
 * Step 1: 上傳需求 Excel 或司機班表
 * Step 2: Dry-Run 即時預檢與跨月差異比對 (Diff Preview)
 * Step 3: 寫入當月資料庫並引導一鍵重算方案
 */
(function (global) {
  'use strict';

  const wizState = {
    kind: 'demand', // 'demand' | 'roster'
    previewData: null,
    committed: false,
  };

  function open() {
    const modal = document.getElementById('importWizardModal');
    const ymLabel = document.getElementById('wizardTargetMonthBadge');
    const ctx = global.LogisticsMonthCtx;
    if (ymLabel && ctx) {
      ymLabel.textContent = ctx.state.activeMonth || '';
    }
    wizState.previewData = null;
    wizState.committed = false;
    _renderStepUI();
    if (modal) modal.classList.remove('hidden');
  }

  function close() {
    const modal = document.getElementById('importWizardModal');
    if (modal) modal.classList.add('hidden');
  }

  function setKind(kind) {
    wizState.kind = kind === 'roster' ? 'roster' : 'demand';
    wizState.previewData = null;
    wizState.committed = false;
    _renderStepUI();
  }

  function _renderStepUI() {
    const prevBox = document.getElementById('wizardPreviewBox');
    const commitBtn = document.getElementById('wizardCommitBtn');
    const optBtn = document.getElementById('wizardOptimizeBtn');
    const errBox = document.getElementById('wizardErrorBox');
    const btnDem = document.getElementById('wizardTabDemand');
    const btnRos = document.getElementById('wizardTabRoster');

    if (btnDem && btnRos) {
      btnDem.className = wizState.kind === 'demand'
        ? 'px-3 py-1.5 rounded-lg text-xs font-bold bg-cyan-600 text-white'
        : 'px-3 py-1.5 rounded-lg text-xs font-bold bg-slate-800 text-slate-300';
      btnRos.className = wizState.kind === 'roster'
        ? 'px-3 py-1.5 rounded-lg text-xs font-bold bg-amber-500 text-slate-950'
        : 'px-3 py-1.5 rounded-lg text-xs font-bold bg-slate-800 text-slate-300';
    }

    if (errBox) errBox.classList.add('hidden');

    const helpBox = document.getElementById('wizardFormatHelpBox');
    if (helpBox) {
      helpBox.innerHTML = wizState.kind === 'demand'
        ? '<div><b class="text-cyan-300">需求矩陣格式說明：</b>支援「7×7 全廠往返矩陣」或「6×6 單向委工表（系統自動換算對稱往返）」；欄位需包含起訖廠區（8AB / 8CD / 8E / 8F / 8S / 嘉晶篤行 / 嘉晶創新）與正整數批數，支援 <code>.xlsx</code> 或 <code>.csv</code>。</div>'
        : '<div><b class="text-amber-300">司機班表格式說明：</b>支援橫向月曆矩陣或縱向明細表；日期格式須為 <code>YYYY-MM-DD</code>，班別為 <code>day / night</code>（或 <code>日班 / 夜班</code>），車輛代號為 <code>Car_A～Car_E / Car_U</code>，支援 <code>.xlsx</code> 或 <code>.csv</code>。</div>';
    }

    if (!wizState.previewData) {
      if (prevBox) prevBox.classList.add('hidden');
      if (commitBtn) commitBtn.classList.add('hidden');
      if (optBtn) optBtn.classList.add('hidden');
      return;
    }

    const ctx = global.LogisticsMonthCtx;
    const esc = ctx.escapeHtml;
    const fmt = ctx.formatNum;
    const d = wizState.previewData;

    if (prevBox) {
      prevBox.classList.remove('hidden');
      if (wizState.kind === 'demand') {
        const diff = d.diff || {};
        const delta = diff.delta_batches || 0;
        const deltaStr = delta >= 0 ? `+${fmt(delta)}` : fmt(delta);
        const changed = (diff.changed_corridors || []).slice(0, 8);
        prevBox.innerHTML = `
          <div class="p-4 rounded-xl bg-slate-900 border border-cyan-500/40 space-y-2 text-xs">
            <div class="font-bold text-cyan-300 flex items-center justify-between">
              <span>🔍 Step 2：需求預檢差異比對 (${esc(d.input_format || '')})</span>
              <span class="font-mono text-white">新總量：${fmt(d.total_24h_batches)} 批 (${deltaStr})</span>
            </div>
            <div class="text-slate-300">Lot Size：<b>${esc(d.lot_size)}</b> ｜ 原表單向總批數：<b>${fmt(d.total_raw_lots)}</b> ｜ 活躍走廊：<b>${esc(d.active_corridors_count)}</b></div>
            ${changed.length ? `<div class="max-h-32 overflow-y-auto border-t border-slate-700 pt-2 space-y-1 font-mono text-[11px]">
              ${changed.map(c => `<div class="flex justify-between"><span>${esc(c.from_fab)} ➔ ${esc(c.to_fab)}</span><span class="${c.delta > 0 ? 'text-amber-300' : 'text-emerald-300'}">${fmt(c.old_batches)} ➔ ${fmt(c.new_batches)} (${c.delta >= 0 ? '+' : ''}${c.delta})</span></div>`).join('')}
            </div>` : '<div class="text-slate-400">與現有基準無走廊數值差異</div>'}
          </div>
        `;
      } else {
        const warns = d.streak_warnings || [];
        prevBox.innerHTML = `
          <div class="p-4 rounded-xl bg-slate-900 border border-amber-500/40 space-y-2 text-xs">
            <div class="font-bold text-amber-300 flex items-center justify-between">
              <span>🔍 Step 2：司機班表預檢通過 (${esc(d.days_in_month)} 天)</span>
              <span class="font-mono text-emerald-300">撞車 0 ｜ 24H連班 0</span>
            </div>
            <div class="text-slate-300">總筆數：<b>${fmt(d.total_rows)}</b> ｜ 不重複司機：<b>${esc(d.unique_drivers_count)}</b> ｜ Car U 支援：<b>${esc(d.car_u_shifts)}</b> 班</div>
            ${warns.length ? `<div class="text-amber-300 text-[11px]">⚠️ 連續出勤告警：${warns.map(w => esc(w.message)).join('；')}</div>` : ''}
          </div>
        `;
      }
    }

    if (commitBtn) {
      commitBtn.classList.toggle('hidden', wizState.committed);
    }
    if (optBtn) {
      optBtn.classList.toggle('hidden', !wizState.committed);
    }
  }

  function _showError(msg) {
    const errBox = document.getElementById('wizardErrorBox');
    if (errBox) {
      errBox.textContent = msg;
      errBox.classList.remove('hidden');
    }
  }

  async function preview() {
    const ctx = global.LogisticsMonthCtx;
    const inp = document.getElementById('wizardDemandFileInput');
    if (!ctx || !inp || !inp.files || !inp.files[0]) {
      _showError('請先選擇要上傳的檔案 (.xlsx / .csv)');
      return;
    }
    const ym = ctx.state.activeMonth;
    const kindLabel = wizState.kind === 'demand' ? '運輸需求矩陣' : '司機排班表';
    if (!global.confirm(`確定要將「${inp.files[0].name}」寫入 ${ym} 資料庫嗎？\n這將覆寫該月現有${kindLabel}，寫入後請執行重新求解。`)) {
      return;
    }
    const fd = new FormData();
    fd.append('file', inp.files[0]);
    fd.append('dry_run', 'true');

    const endpoint = wizState.kind === 'demand'
      ? `/api/months/${ym}/demand?dry_run=true`
      : `/api/months/${ym}/roster?dry_run=true`;

    try {
      const resp = await apiFetch(endpoint, { method: 'POST', body: fd });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.error || `預檢失敗 (${resp.status})`);
      }
      wizState.previewData = data;
      wizState.committed = false;
      _renderStepUI();
    } catch (err) {
      _showError(err.message);
    }
  }

  async function commit() {
    const ctx = global.LogisticsMonthCtx;
    const inp = document.getElementById('wizardDemandFileInput');
    if (!ctx || !inp || !inp.files || !inp.files[0]) {
      _showError('請先選擇檔案並執行預檢');
      return;
    }
    const ym = ctx.state.activeMonth;
    const kindLabel = wizState.kind === 'demand' ? '運輸需求矩陣' : '司機排班表';
    if (!global.confirm(`確定要將「${inp.files[0].name}」寫入 ${ym} 資料庫嗎？\n這將覆寫該月現有${kindLabel}，寫入後請執行重新求解。`)) {
      return;
    }
    const fd = new FormData();
    fd.append('file', inp.files[0]);
    fd.append('dry_run', 'false');

    const endpoint = wizState.kind === 'demand'
      ? `/api/months/${ym}/demand`
      : `/api/months/${ym}/roster`;

    try {
      const resp = await apiFetch(endpoint, { method: 'POST', body: fd });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.error || `寫入失敗 (${resp.status})`);
      }
      wizState.previewData = data;
      wizState.committed = true;
      _renderStepUI();
      await ctx.refreshMonthsList(ym);
      await ctx.setMonth(ym);
      if (typeof global.refreshAllViewsForMonth === 'function') {
        await global.refreshAllViewsForMonth(ym);
      }
    } catch (err) {
      _showError(err.message);
    }
  }

  async function optimize() {
    const ctx = global.LogisticsMonthCtx;
    if (!ctx) return;
    const ym = ctx.state.activeMonth;
    const optBtn = document.getElementById('wizardOptimizeBtn');
    if (optBtn) optBtn.disabled = true;
    try {
      const resp = await apiFetch(`/api/months/${ym}/optimize`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ plan_code: 'both' }),
      });
      const res = await resp.json();
      if (!resp.ok) {
        throw new Error(res.message || res.error || '最佳化失敗');
      }
      await ctx.refreshMonthsList(ym);
      await ctx.setMonth(ym);
      if (typeof global.refreshAllViewsForMonth === 'function') {
        await global.refreshAllViewsForMonth(ym);
      }
      if (global.LogisticsMonthlyHub && typeof global.LogisticsMonthlyHub.showToast === 'function') {
        const sc = res.score !== undefined ? `${res.score} 分` : '完成';
        global.LogisticsMonthlyHub.showToast(`✅ 匯入並重新求解完成（${ym}）：稽核 ${sc}`, 'success');
      }
      close();
    } catch (err) {
      _showError(err.message);
    } finally {
      if (optBtn) optBtn.disabled = false;
    }
  }

  function downloadTemplate(kind) {
    const isRos = kind === 'roster';
    const filename = isRos ? 'driver_roster_template.csv' : 'demand_matrix_7x7_template.csv';
    const content = isRos
      ? [
          'date,shift,car_id,driver,plate,status',
          '2026-12-01,Day,Car_A,王小明,KPC-6586,執勤',
          '2026-12-01,Night,Car_A,李大華,KPC-6586,執勤',
          '2026-12-01,Day,Car_B,陳志明,KPC-6588,執勤',
        ].join('\n')
      : [
          'From\\To,FAB8AB,FAB8CD,FAB8E,FAB8F,FAB8S,嘉晶篤行,嘉晶創新',
          'FAB8AB,0,48,120,300,96,0,0',
          'FAB8CD,48,0,96,192,48,0,0',
          'FAB8E,120,96,0,48,96,96,48',
          'FAB8F,300,192,48,0,288,0,0',
          'FAB8S,96,48,96,288,0,0,0',
          '嘉晶篤行,0,0,96,0,0,0,0',
          '嘉晶創新,0,0,48,0,0,0,0',
        ].join('\n');
    const blob = new Blob(['\uFEFF' + content], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  global.LogisticsImportWizard = {
    open,
    close,
    setKind,
    preview,
    commit,
    optimize,
    downloadTemplate,
  };
})(window);
