/**
 * 統計對比報表 — 最佳化求解逐階段明細與關鍵指標追蹤 (Stage 0 -> 1A -> 1B -> 2 -> 3)
 */
(function (global) {
  'use strict';

  function _esc(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  async function render(ymOverride) {
    const mount = document.getElementById('stageTracePanel');
    if (!mount) return;
    const ctx = global.LogisticsMonthCtx;
    const ym = ymOverride || (ctx && ctx.state.activeMonth) || '';
    if (!ym || (ctx && ctx.state.offlineMode)) {
      mount.innerHTML = '';
      return;
    }

    let data = null;
    try {
      const resp = await apiFetch(`/api/months/${encodeURIComponent(ym)}/stage_trace`, { cache: 'no-store' });
      if (resp.ok) data = await resp.json();
    } catch (_e) { /* ignore */ }

    if (!data) {
      mount.innerHTML = '';
      return;
    }

    const s0 = data.stage0 || {};
    const prm = s0.solver_params || {};
    const s1a = data.stage1a || {};
    const s1b = data.stage1b || [];
    const s2 = data.stage2 || [];
    const s3 = data.stage3 || {};

    const s1aRows = (s1a.corridors || []).map(c => `
      <tr class="border-b border-slate-800/60">
        <td class="py-1.5 px-3 font-semibold text-white">${_esc(c.from_fab)} ↔ ${_esc(c.to_fab)}</td>
        <td class="py-1.5 px-3 text-right font-mono text-slate-300">${c.raw_demand}</td>
        <td class="py-1.5 px-3 text-right font-mono text-sky-300">${c.scaled_demand}</td>
        <td class="py-1.5 px-3 text-center font-mono text-slate-400">${c.rt_cost}m</td>
        <td class="py-1.5 px-3 text-center font-mono font-bold text-emerald-300">${c.k_total} 趟 (日${c.k_day}/夜${c.k_night})</td>
      </tr>
    `).join('');

    const s1bRows = s1b.map(r => `
      <tr class="border-b border-slate-800/60">
        <td class="py-1.5 px-3 font-mono text-slate-200">${_esc(r.car_id)} (${r.shift === 'day' ? '日' : '夜'})</td>
        <td class="py-1.5 px-3 text-center font-mono">${r.ops_stops} / ${r.cargo_stops} 站</td>
        <td class="py-1.5 px-3 text-right font-mono text-cyan-300">${Number(r.capacity_24h_part).toLocaleString()} 批</td>
        <td class="py-1.5 px-3 text-right font-mono">${r.base_mins} / ${r.hard_budget}m</td>
        <td class="py-1.5 px-3 text-right font-mono font-bold ${r.util_pct > 95 ? 'text-amber-300' : 'text-emerald-300'}">${r.util_pct}%</td>
      </tr>
    `).join('');

    const s2Rows = s2.map(r => `
      <tr class="border-b border-slate-800/60">
        <td class="py-1.5 px-3 font-mono text-slate-200">${_esc(r.car_id)} (${r.shift === 'day' ? '日' : '夜'})</td>
        <td class="py-1.5 px-3 text-center font-mono text-slate-300">${_esc(r.window)}</td>
        <td class="py-1.5 px-3 text-center font-mono">${r.total_stops} 站</td>
        <td class="py-1.5 px-3 text-center font-mono text-cyan-300">+${r.bump_mins}m</td>
        <td class="py-1.5 px-3 text-center font-mono text-slate-400">${(r.terminal_dwells || []).map(x => `${x}m`).join(' / ') || '併入交接'}</td>
        <td class="py-1.5 px-3 font-mono text-slate-300">${_esc((r.break_windows || []).join(' ｜ '))}</td>
      </tr>
    `).join('');

    mount.innerHTML = `
      <details class="bg-slate-800 border border-cyan-500/30 rounded-2xl overflow-hidden shadow-xl">
        <summary class="cursor-pointer px-5 py-3.5 bg-slate-900/75 hover:bg-slate-900 flex flex-wrap items-center justify-between gap-2 select-none">
          <div class="flex items-center gap-2 text-sm font-bold text-white">
            <i class="fa-solid fa-layer-group text-cyan-400"></i>
            <span>最佳化求解逐階段明細（Stage 0 ➔ 1A ➔ 1B ➔ 2 ➔ 3）與關鍵指標追蹤 (${_esc(ym)})</span>
          </div>
          <div class="flex flex-wrap items-center gap-2 text-[11px] font-mono">
            <span class="px-2 py-0.5 rounded bg-slate-800 text-cyan-300 border border-slate-700">S1A ${s1a.total_k_24h || 0} 趟</span>
            <span class="px-2 py-0.5 rounded bg-slate-800 text-emerald-300 border border-slate-700">S3 ${s3.overall_score ?? '--'} 分 (${s3.hard_pass_count ?? 0}/${s3.hard_total_count ?? 6})</span>
            <span class="text-slate-400">點擊展開 ▾</span>
          </div>
        </summary>

        <div class="p-5 space-y-5 border-t border-slate-700/80 text-xs">
          <!-- Stage 0 + Stage 3 KPIs -->
          <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div class="p-3.5 rounded-xl bg-slate-900/90 border border-slate-700/80 space-y-1.5">
              <div class="font-bold text-cyan-300">Stage 0｜生效參數與工時預算</div>
              <div class="text-slate-300 font-mono leading-relaxed">
                原始 24H 需求：<b>${Number(s0.raw_demand_24h || 0).toLocaleString()} 批</b> ｜ 校正係數：<b>${prm.demand_scale_pct ?? 100}%</b> ｜ 紅線上限：<b>${prm.max_util_pct ?? 85}%</b><br>
                單班硬上限：<b>${s0.hard_budget || 570}m</b> ｜ Stage 1B 預算：<b>${s0.soft_budget || 545}m</b> ｜ 午休預載＋交接含卸：<b>${prm.preload_break_mode ? '啟用 (+30m)' : '標準'}</b>
              </div>
            </div>
            <div class="p-3.5 rounded-xl bg-slate-900/90 border border-slate-700/80 space-y-1.5">
              <div class="font-bold text-emerald-300">Stage 3｜獨立稽核關鍵指標</div>
              <div class="text-slate-300 font-mono leading-relaxed">
                評分：<b>${s3.overall_score ?? '--'} / 100</b> ｜ 硬約束：<b>${s3.hard_pass_count ?? 0}/${s3.hard_total_count ?? 6}</b> ｜ 軟約束衝突：<b>${s3.soft_1_conflicts ?? 0} 碼頭 / ${s3.soft_2_warnings ?? 0} 同向</b><br>
                有效運能：<b>${Number(s3.active_od_cap_24h || 0).toLocaleString()} 批</b> ｜ 利用率：<b>最高 ${s3.max_utilization ?? '--'}% / 平均 ${s3.avg_utilization ?? '--'}%</b> ｜ 加權等候：<b>${s3.weighted_avg_wait_mins ?? '--'} 分</b>
              </div>
            </div>
          </div>

          <!-- Stage 1A -->
          <div class="rounded-xl bg-slate-900/90 border border-slate-700/80 overflow-hidden">
            <div class="px-4 py-2 bg-slate-950/70 border-b border-slate-800 flex items-center justify-between">
              <span class="font-bold text-slate-200">Stage 1A｜11 條走廊最低必要往返趟次（日夜對稱）</span>
              <span class="font-mono text-emerald-300">合計：${s1a.total_k_24h || 0} 趟（日 ${s1a.total_k_day || 0} / 夜 ${s1a.total_k_night || 0}）</span>
            </div>
            <div class="overflow-x-auto">
              <table class="w-full text-left text-xs text-slate-300">
                <thead class="bg-slate-950/40 text-slate-400 text-[11px] border-b border-slate-800">
                  <tr>
                    <th class="py-1.5 px-3">雙向走廊</th>
                    <th class="py-1.5 px-3 text-right">原需求</th>
                    <th class="py-1.5 px-3 text-right">校正需求</th>
                    <th class="py-1.5 px-3 text-center">單趟耗時</th>
                    <th class="py-1.5 px-3 text-center">最低趟次 (24H)</th>
                  </tr>
                </thead>
                <tbody>${s1aRows}</tbody>
              </table>
            </div>
          </div>

          <!-- Stage 1B & Stage 2 -->
          <div class="grid grid-cols-1 xl:grid-cols-2 gap-4">
            <div class="rounded-xl bg-slate-900/90 border border-slate-700/80 overflow-hidden">
              <div class="px-4 py-2 bg-slate-950/70 border-b border-slate-800 font-bold text-slate-200">Stage 1B｜各車指派與預算耗用</div>
              <div class="overflow-x-auto">
                <table class="w-full text-left text-xs text-slate-300">
                  <thead class="bg-slate-950/40 text-slate-400 text-[11px] border-b border-slate-800">
                    <tr>
                      <th class="py-1.5 px-3">車次/班別</th>
                      <th class="py-1.5 px-3 text-center">營運/載貨</th>
                      <th class="py-1.5 px-3 text-right">單班運能</th>
                      <th class="py-1.5 px-3 text-right">基礎耗時/上限</th>
                      <th class="py-1.5 px-3 text-right">工時占比</th>
                    </tr>
                  </thead>
                  <tbody>${s1bRows}</tbody>
                </table>
              </div>
            </div>

            <div class="rounded-xl bg-slate-900/90 border border-slate-700/80 overflow-hidden">
              <div class="px-4 py-2 bg-slate-950/70 border-b border-slate-800 font-bold text-slate-200">Stage 2｜時序軸與泊位防撞微調</div>
              <div class="overflow-x-auto">
                <table class="w-full text-left text-xs text-slate-300">
                  <thead class="bg-slate-950/40 text-slate-400 text-[11px] border-b border-slate-800">
                    <tr>
                      <th class="py-1.5 px-3">車次/班別</th>
                      <th class="py-1.5 px-3 text-center">班表起迄</th>
                      <th class="py-1.5 px-3 text-center">總站</th>
                      <th class="py-1.5 px-3 text-center">防撞微調</th>
                      <th class="py-1.5 px-3 text-center">終點淨空</th>
                      <th class="py-1.5 px-3">餐休 / 交接時段</th>
                    </tr>
                  </thead>
                  <tbody>${s2Rows}</tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      </details>
    `;
  }

  global.addEventListener('logistics:month-changed', (ev) => {
    render(ev.detail && ev.detail.yearMonth);
  });

  global.LogisticsStageTrace = { render };
})(window);
