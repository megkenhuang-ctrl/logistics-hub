/**
 * 全域月份與日期單一狀態來源 (Single Source of Truth)
 * 支援線上 REST API 與離線 EMBEDDED_LOGISTICS_DATA 雙模切換
 */
(function (global) {
  'use strict';

  const WEEKDAY_ZH = ['日', '一', '二', '三', '四', '五', '六'];

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatNum(val) {
    const n = Number(val || 0);
    return Number.isFinite(n) ? n.toLocaleString('en-US') : '0';
  }

  function daysInMonth(ym) {
    if (!ym || !/^\d{4}-\d{2}$/.test(ym)) return 30;
    const [y, m] = ym.split('-').map(Number);
    return new Date(y, m, 0).getDate();
  }

  function getMonthDates(ym) {
    const cnt = daysInMonth(ym);
    const out = [];
    for (let d = 1; d <= cnt; d += 1) {
      out.push(`${ym}-${String(d).padStart(2, '0')}`);
    }
    return out;
  }

  function weekdayZhShort(dateStr) {
    const [y, m, d] = dateStr.split('-').map(Number);
    const dt = new Date(y, m - 1, d);
    return WEEKDAY_ZH[dt.getDay()];
  }

  function isWeekend(dateStr) {
    const [y, m, d] = dateStr.split('-').map(Number);
    const wd = new Date(y, m - 1, d).getDay();
    return wd === 0 || wd === 6;
  }

  const state = {
    activeMonth: '',
    activeDate: '',
    availableMonths: [],
    monthsMeta: {},
    monthDetails: {},
    offlineMode: false,
    initialized: false,
  };

  function _getEmbedded() {
    return typeof EMBEDDED_LOGISTICS_DATA !== 'undefined' ? EMBEDDED_LOGISTICS_DATA : null;
  }

  function _hydrateFromEmbedded() {
    const emb = _getEmbedded();
    if (!emb) return false;
    state.offlineMode = true;
    const monthsObj = emb.months || {};
    const list = Array.isArray(emb.available_months) && emb.available_months.length
      ? emb.available_months
      : Object.keys(monthsObj).sort();

    state.availableMonths = list;
    state.monthsMeta = {};
    for (const ym of list) {
      const mBundle = monthsObj[ym] || {};
      const meta = mBundle.meta || {};
      const snap = (mBundle.audit_snapshots || {})['plan3:static'] || (mBundle.audit_snapshots || {})['plan2:static'] || {};
      state.monthsMeta[ym] = {
        year_month: ym,
        days_in_month: meta.days_in_month || daysInMonth(ym),
        status: meta.status || 'audited',
        active_plan: meta.active_plan || 'plan3',
        lot_size: meta.lot_size || 22,
        plate_map: meta.plate_map || {},
        total_demand_24h: meta.total_demand_24h || 0,
        latest_score: snap.overall_score ?? null,
        hard_pass_count: snap.hard_pass_count ?? null,
        verdict: snap.verdict || null,
        planned_suspend_days: (mBundle.daily_ops_calendar || []).filter(c => c.ops_mode === 'planned_suspend').length,
      };
      state.monthDetails[ym] = mBundle;
    }
    if (!state.activeMonth || !list.includes(state.activeMonth)) {
      state.activeMonth = emb.default_month || list[0] || '';
    }
    const _dNow = new Date();
    const _todayStr = `${_dNow.getFullYear()}-${String(_dNow.getMonth() + 1).padStart(2, '0')}-${String(_dNow.getDate()).padStart(2, '0')}`;
    if (!state.activeDate || !state.activeDate.startsWith(state.activeMonth + '-')) {
      state.activeDate = state.activeMonth ? (_todayStr.startsWith(state.activeMonth + '-') ? _todayStr : `${state.activeMonth}-01`) : '';
    }
    return true;
  }

  async function refreshMonthsList(preferredMonth) {
    try {
      const resp = await apiFetch('/api/months', { cache: 'no-store' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const months = data.months || [];
      state.offlineMode = false;
      state.availableMonths = months.map(m => m.year_month);
      state.monthsMeta = {};
      for (const m of months) {
        state.monthsMeta[m.year_month] = m;
      }
      if (preferredMonth && state.availableMonths.includes(preferredMonth)) {
        state.activeMonth = preferredMonth;
      } else if (!state.activeMonth || !state.availableMonths.includes(state.activeMonth)) {
        state.activeMonth = data.default_month || state.availableMonths[0] || '';
      }
    } catch (_err) {
      _hydrateFromEmbedded();
    }
    const _dNow = new Date();
    const _todayStr = `${_dNow.getFullYear()}-${String(_dNow.getMonth() + 1).padStart(2, '0')}-${String(_dNow.getDate()).padStart(2, '0')}`;
    if (!state.activeDate || !state.activeDate.startsWith(state.activeMonth + '-')) {
      state.activeDate = state.activeMonth ? (_todayStr.startsWith(state.activeMonth + '-') ? _todayStr : `${state.activeMonth}-01`) : '';
    }
    renderTopContextBar();
    return state.activeMonth;
  }

  async function fetchMonthBundle(ym, forceReload = false) {
    if (!ym) return null;
    if (!forceReload && state.monthDetails[ym] && state.offlineMode) {
      return state.monthDetails[ym];
    }
    if (state.offlineMode) {
      const emb = _getEmbedded();
      if (emb && emb.months && emb.months[ym]) {
        state.monthDetails[ym] = emb.months[ym];
        return emb.months[ym];
      }
      return null;
    }

    try {
      const [demRes, rosRes, calRes, p3Res, p2Res, origRes] = await Promise.all([
        apiFetch(`/api/months/${ym}/demand?format=matrix`, { cache: 'no-store' }).then(r => (r.ok ? r.json() : null)),
        apiFetch(`/api/months/${ym}/roster`, { cache: 'no-store' }).then(r => (r.ok ? r.json() : null)),
        apiFetch(`/api/months/${ym}/calendar`, { cache: 'no-store' }).then(r => (r.ok ? r.json() : null)),
        apiFetch(`/api/months/${ym}/schedule?plan=plan3`, { cache: 'no-store' }).then(r => (r.ok ? r.json() : null)),
        apiFetch(`/api/months/${ym}/schedule?plan=plan2`, { cache: 'no-store' }).then(r => (r.ok ? r.json() : null)),
        apiFetch(`/api/months/${ym}/schedule?plan=original`, { cache: 'no-store' }).then(r => (r.ok ? r.json() : null)),
      ]);
      const emb = _getEmbedded();
      const embMonth = (emb && emb.months && emb.months[ym]) || {};
      const embSched = embMonth.schedules_by_plan || {};
      const bundle = {
        meta: state.monthsMeta[ym] || embMonth.meta || { year_month: ym, days_in_month: daysInMonth(ym) },
        demand: demRes,
        demand_raw: demRes ? {
          input_format: demRes.input_format,
          lot_size: demRes.lot_size,
          raw_matrix: demRes.raw_matrix,
          outer_quotas: demRes.outer_quotas,
          total_raw_lots: demRes.total_raw_lots,
          total_24h_batches: demRes.total_24h_batches,
        } : embMonth.demand_raw,
        demand_matrix: (demRes && demRes.corridors) || embMonth.demand_matrix || [],
        roster: rosRes,
        driver_roster: (rosRes && rosRes.rows) || embMonth.driver_roster || [],
        calendar: calRes,
        daily_ops_calendar: (calRes && calRes.days) || embMonth.daily_ops_calendar || [],
        schedules_by_plan: {
          original: (origRes && origRes.rows && origRes.rows.length) ? origRes.rows : (embSched.original || []),
          plan2: (p2Res && p2Res.rows && p2Res.rows.length) ? p2Res.rows : (embSched.plan2 || []),
          plan3: (p3Res && p3Res.rows && p3Res.rows.length) ? p3Res.rows : (embSched.plan3 || []),
        },
      };
      if (demRes && state.monthsMeta[ym]) {
        state.monthsMeta[ym].total_demand_24h = demRes.total_24h_batches;
      }
      state.monthDetails[ym] = bundle;
      return bundle;
    } catch (_e) {
      _hydrateFromEmbedded();
      return state.monthDetails[ym] || null;
    }
  }

  function renderTopContextBar() {
    const monthSel = document.getElementById('globalMonthSelect');
    if (monthSel) {
      const prevVal = monthSel.value;
      monthSel.innerHTML = '';
      for (const ym of state.availableMonths) {
        const meta = state.monthsMeta[ym] || {};
        const opt = document.createElement('option');
        opt.value = ym;
        const daysCnt = meta.days_in_month || daysInMonth(ym);
        opt.textContent = `${ym} (${daysCnt}天)`;
        if (ym === state.activeMonth) opt.selected = true;
        monthSel.appendChild(opt);
      }
      if (state.activeMonth && monthSel.value !== state.activeMonth) {
        monthSel.value = state.activeMonth;
      } else if (!state.activeMonth && prevVal) {
        monthSel.value = prevVal;
      }
    }

    const dateSel = document.getElementById('globalDateSelect');
    const bundle = state.monthDetails[state.activeMonth] || {};
    const suspSet = new Set(
      (bundle.daily_ops_calendar || [])
        .filter(d => d.ops_mode === 'planned_suspend')
        .map(d => d.date)
    );
    if (dateSel && state.activeMonth) {
      const dates = getMonthDates(state.activeMonth);
      dateSel.innerHTML = '';
      for (const dStr of dates) {
        const opt = document.createElement('option');
        opt.value = dStr;
        const w = weekdayZhShort(dStr);
        const tag = suspSet.has(dStr) ? ' ⏸️暫停' : (isWeekend(dStr) ? ' 週末' : '');
        opt.textContent = `${dStr} (週${w})${tag}`;
        if (dStr === state.activeDate) opt.selected = true;
        dateSel.appendChild(opt);
      }
      if (state.activeDate) dateSel.value = state.activeDate;
    }

    const topDateInput = document.getElementById('topOpsDateInput');
    if (topDateInput && state.activeMonth) {
      const dates = getMonthDates(state.activeMonth);
      topDateInput.min = dates[0];
      topDateInput.max = dates[dates.length - 1];
      topDateInput.value = state.activeDate || dates[0];
      topDateInput.title = `自由選擇出勤營運日期 (${dates[0]} ~ ${dates[dates.length - 1]})`;
    }

    const badgeEl = document.getElementById('topAuditBadge');
    if (badgeEl) {
      const meta = state.monthsMeta[state.activeMonth] || {};
      const au = getAuditState(meta);
      if (au.key === 'stale') {
        badgeEl.textContent = '🛡️ 待重新求解';
        badgeEl.title = '需求或班表已變動，請按「執行排程求解」重新稽核';
        badgeEl.className = 'px-2.5 py-1 rounded-lg text-xs font-mono font-bold bg-amber-500/20 text-amber-300 border border-amber-500/40';
      } else if (meta.latest_score !== null && meta.latest_score !== undefined) {
        badgeEl.title = '';
        const passCnt = meta.hard_pass_count ?? '-';
        badgeEl.textContent = `🛡️ ${meta.latest_score}分 (${passCnt}/6)`;
        badgeEl.className = meta.hard_pass_count === 6
          ? 'px-2.5 py-1 rounded-lg text-xs font-mono font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40'
          : 'px-2.5 py-1 rounded-lg text-xs font-mono font-bold bg-amber-500/20 text-amber-300 border border-amber-500/40';
      } else {
        badgeEl.textContent = `🛡️ ${meta.status || 'draft'}`;
        badgeEl.className = 'px-2.5 py-1 rounded-lg text-xs font-mono font-bold bg-slate-800 text-slate-300 border border-slate-600';
      }
    }

    if (state.activeMonth) {
      document.querySelectorAll('a[data-report-kind], a[href*="/api/reports/audit_report"]').forEach(a => {
        if (!a.dataset.reportKind) {
          const rawBase = (a.getAttribute('href') || '').split('?')[0];
          const match = rawBase.match(/\/api\/reports\/(audit_report(?:_plan3)?)$/);
          a.dataset.reportKind = match ? match[1] : 'audit_report';
        }
        const repKind = a.dataset.reportKind;
        if (state.offlineMode) {
          const ymCompact = state.activeMonth.replace('-', '');
          const staticName = repKind === 'audit_report_plan3'
            ? `audit_report_${ymCompact}.html`
            : `audit_report_original_${ymCompact}.html`;
          a.setAttribute('href', `./reports/${staticName}`);
        } else {
          const onlinePath = `/api/reports/${repKind}?month=${encodeURIComponent(state.activeMonth)}`;
          const resolvedHref = typeof global.apiUrl === 'function' ? global.apiUrl(onlinePath) : onlinePath;
          a.setAttribute('href', resolvedHref);
        }
      });
    }
    if (typeof global.syncGlobalDirtyStaleBanner === 'function') {
      global.syncGlobalDirtyStaleBanner();
    }
  }

  /**
   * 稽核狀態單一判定來源：頂部徽章與月度總控台共用，避免「0 分」與「已稽核通過」並存。
   * stale = 已儲存變更但尚未重新求解（latest_score 為 0）；
   * draft = 尚無稽核快照；warn = 硬約束未全過；pass = 已稽核通過；published = 已發布。
   */
  function getAuditState(meta) {
    meta = meta || {};
    const score = meta.latest_score;
    const hard = meta.hard_pass_count;
    if (score === null || score === undefined) return { key: 'draft' };
    if (Number(score) <= 0) return { key: 'stale' };
    if (hard !== null && hard !== undefined && Number(hard) < 6) return { key: 'warn' };
    return { key: meta.status === 'published' ? 'published' : 'pass' };
  }

  async function setMonth(ym, dateOverride) {
    if (!ym || !/^\d{4}-\d{2}$/.test(ym)) return;
    if (state.initialized && state.activeMonth && ym !== state.activeMonth) {
      const dirty = (global.LogisticsDemandEditor && typeof global.LogisticsDemandEditor.getDirtyCount === 'function')
        ? global.LogisticsDemandEditor.getDirtyCount()
        : 0;
      if (dirty > 0) {
        const ok = global.confirm(
          `目前 ${state.activeMonth} 的需求矩陣尚有 ${dirty} 處未儲存修改，切換至 ${ym} 將會遺失這些未儲存內容。\n\n確定要放棄修改並切換月份嗎？`
        );
        if (!ok) {
          const monthSel = document.getElementById('globalMonthSelect');
          if (monthSel) monthSel.value = state.activeMonth;
          return;
        }
      }
    }
    state.activeMonth = ym;
    const dates = getMonthDates(ym);
    if (dateOverride && dates.includes(dateOverride)) {
      state.activeDate = dateOverride;
    } else if (!state.activeDate || !state.activeDate.startsWith(ym + '-')) {
      const _n = new Date();
      const _t = `${_n.getFullYear()}-${String(_n.getMonth() + 1).padStart(2, '0')}-${String(_n.getDate()).padStart(2, '0')}`;
      state.activeDate = dates.includes(_t) ? _t : dates[0];
    }

    await fetchMonthBundle(ym, true);
    renderTopContextBar();

    // 通知全域舊版元件同步更新
    if (typeof global.onLogisticsMonthChanged === 'function') {
      await global.onLogisticsMonthChanged(ym, state.activeDate, state.monthDetails[ym]);
    }
    global.dispatchEvent(new CustomEvent('logistics:month-changed', {
      detail: { yearMonth: ym, date: state.activeDate, bundle: state.monthDetails[ym] },
    }));
  }

  function setDate(dateStr) {
    if (!dateStr || !/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) return;
    const ym = dateStr.slice(0, 7);
    if (ym !== state.activeMonth && state.availableMonths.includes(ym)) {
      return setMonth(ym, dateStr);
    }
    state.activeDate = dateStr;
    renderTopContextBar();
    if (typeof global.changeGlobalOpsDate === 'function') {
      global.changeGlobalOpsDate(dateStr);
    }
    global.dispatchEvent(new CustomEvent('logistics:date-changed', {
      detail: { yearMonth: state.activeMonth, date: dateStr },
    }));
  }

  async function init(preferredMonth) {
    await refreshMonthsList(preferredMonth);
    if (state.activeMonth) {
      await fetchMonthBundle(state.activeMonth, true);
    }
    state.initialized = true;
    renderTopContextBar();
    if (typeof global.onLogisticsMonthChanged === 'function') {
      await global.onLogisticsMonthChanged(state.activeMonth, state.activeDate, state.monthDetails[state.activeMonth]);
    }
    global.dispatchEvent(new CustomEvent('logistics:month-changed', {
      detail: { yearMonth: state.activeMonth, date: state.activeDate, bundle: state.monthDetails[state.activeMonth] },
    }));
  }

  // 新增月份 Modal 控制
  function openAddMonthModal() {
    const modal = document.getElementById('addMonthModal');
    const cloneSel = document.getElementById('cloneFromMonthSelect');
    const inp = document.getElementById('newMonthInput');
    if (cloneSel) {
      cloneSel.innerHTML = '<option value="">空白建檔 (不複製)</option>';
      for (const ym of state.availableMonths) {
        const opt = document.createElement('option');
        opt.value = ym;
        opt.textContent = `${ym} (複製需求與配額)`;
        if (ym === state.activeMonth) opt.selected = true;
        cloneSel.appendChild(opt);
      }
    }
    if (inp && !inp.value) {
      inp.value = '';
    }
    if (modal) modal.classList.remove('hidden');
  }

  function closeAddMonthModal() {
    const modal = document.getElementById('addMonthModal');
    if (modal) modal.classList.add('hidden');
  }

  async function submitAddMonth() {
    const inp = document.getElementById('newMonthInput');
    const cloneSel = document.getElementById('cloneFromMonthSelect');
    const errEl = document.getElementById('addMonthError');
    const ym = (inp ? inp.value : '').trim();
    const cloneFrom = cloneSel && cloneSel.value ? cloneSel.value : null;

    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(ym)) {
      if (errEl) {
        errEl.textContent = '請輸入有效月份格式 YYYY-MM（例如 2028-02）';
        errEl.classList.remove('hidden');
      }
      return;
    }
    if (errEl) errEl.classList.add('hidden');

    try {
      const resp = await apiFetch('/api/months', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ year_month: ym, clone_from: cloneFrom }),
      });
      const res = await resp.json();
      if (!resp.ok) {
        throw new Error(res.error || `建立月份失敗 (${resp.status})`);
      }
      await refreshMonthsList(ym);
      await setMonth(ym);
      closeAddMonthModal();
    } catch (err) {
      if (errEl) {
        errEl.textContent = err.message;
        errEl.classList.remove('hidden');
      }
    }
  }

  global.LogisticsMonthCtx = {
    state,
    escapeHtml,
    formatNum,
    daysInMonth,
    getMonthDates,
    weekdayZhShort,
    isWeekend,
    init,
    refreshMonthsList,
    fetchMonthBundle,
    renderTopContextBar,
    getAuditState,
    setMonth,
    setDate,
    openAddMonthModal,
    closeAddMonthModal,
    submitAddMonth,
  };
})(window);
