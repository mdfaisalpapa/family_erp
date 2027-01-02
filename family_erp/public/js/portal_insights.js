/* Insights & Analytics tab (multi-year Net Worth, Income/Expense Growth, Asset Allocation, Runway, Category Movers). */
(function () {
  'use strict';
  const _core = window.portalCore || {};
  const esc = _core.esc || ((s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const _apiUrl = _core.apiUrl || ((p) => (typeof window.portalApiUrl === 'function' ? window.portalApiUrl(p) : p));

  function inrShort(v) {
    const n = Number(v || 0);
    const abs = Math.abs(n);
    const sign = n < 0 ? '-' : '';
    if (abs >= 1e7) return `${sign}₹${(abs / 1e7).toFixed(2)} Cr`;
    if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(2)} L`;
    if (abs >= 1e3) return `${sign}₹${(abs / 1e3).toFixed(1)}k`;
    return `${sign}₹${Math.round(abs).toLocaleString('en-IN')}`;
  }

  function inrFull(v) {
    const n = Math.round(Number(v || 0));
    return (n < 0 ? '-' : '') + '₹' + Math.abs(n).toLocaleString('en-IN');
  }

  const ALLOC_COLORS = ['#2563eb', '#16a34a', '#d97706', '#0891b2', '#7c3aed', '#64748b'];

  function _lineChartSvg(series) {
    if (!series || !series.length) return '<div style="font-size:0.8rem;color:var(--text-muted);">No balance sheet history yet.</div>';
    const W = 680, H = 220, PL = 58, PR = 18, PT = 16, PB = 28;
    const cw = W - PL - PR, ch = H - PT - PB;
    const vals = [];
    series.forEach((p) => { vals.push(p.assets, p.liabilities, p.net_worth); });
    const minV = Math.min(0, ...vals);
    const maxV = Math.max(1, ...vals);
    const span = maxV - minV || 1;
    const xAt = (i) => PL + (series.length === 1 ? cw / 2 : (i / (series.length - 1)) * cw);
    const yAt = (v) => PT + ch - ((v - minV) / span) * ch;
    const pathFor = (key) => series.map((p, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(p[key]).toFixed(1)}`).join(' ');
    const areaNw = `${pathFor('net_worth')} L${xAt(series.length - 1).toFixed(1)},${yAt(0).toFixed(1)} L${xAt(0).toFixed(1)},${yAt(0).toFixed(1)} Z`;

    const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => {
      const v = minV + span * t;
      const y = yAt(v);
      return `<line x1="${PL}" y1="${y.toFixed(1)}" x2="${W - PR}" y2="${y.toFixed(1)}" stroke="var(--border-color)" stroke-dasharray="3,3" stroke-width="1"/>
        <text x="${PL - 6}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${esc(inrShort(v))}</text>`;
    }).join('');
    const xStep = Math.max(1, Math.ceil(series.length / 8));
    const xLabels = series.map((p, i) => (i % xStep === 0 || i === series.length - 1)
      ? `<text x="${xAt(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${esc(p.year)}</text>`
      : '').join('');
    const dots = series.map((p, i) => `<circle cx="${xAt(i).toFixed(1)}" cy="${yAt(p.net_worth).toFixed(1)}" r="3.2" fill="#2563eb"><title>${p.year}: Net Worth ${inrFull(p.net_worth)} · Assets ${inrFull(p.assets)} · Debt ${inrFull(p.liabilities)}</title></circle>`).join('');

    return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;">
      ${ticks}
      <path d="${areaNw}" fill="#2563eb" fill-opacity="0.1"/>
      <path d="${pathFor('assets')}" fill="none" stroke="#16a34a" stroke-width="2" stroke-dasharray="4,3"/>
      <path d="${pathFor('liabilities')}" fill="none" stroke="#dc2626" stroke-width="2" stroke-dasharray="4,3"/>
      <path d="${pathFor('net_worth')}" fill="none" stroke="#2563eb" stroke-width="2.6"/>
      ${dots}${xLabels}
    </svg>
    <div style="display:flex;gap:1rem;font-size:0.72rem;color:var(--text-muted);margin-top:0.35rem;flex-wrap:wrap;">
      <span><span style="display:inline-block;width:10px;height:3px;background:#2563eb;vertical-align:middle;margin-right:4px;"></span>Net Worth</span>
      <span><span style="display:inline-block;width:10px;height:3px;background:#16a34a;vertical-align:middle;margin-right:4px;"></span>Total Assets</span>
      <span><span style="display:inline-block;width:10px;height:3px;background:#dc2626;vertical-align:middle;margin-right:4px;"></span>Liabilities</span>
    </div>`;
  }

  function _barChartSvg(series) {
    if (!series || !series.length) return '<div style="font-size:0.8rem;color:var(--text-muted);">No income/expense history yet.</div>';
    const W = 680, H = 220, PL = 58, PR = 14, PT = 16, PB = 28;
    const cw = W - PL - PR, ch = H - PT - PB;
    const maxV = Math.max(1, ...series.map((s) => Math.max(s.income, s.expense)));
    const slotW = cw / series.length;
    const barW = Math.max(4, Math.min(20, (slotW - 6) / 2));

    const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => {
      const v = maxV * t;
      const y = PT + ch - t * ch;
      return `<line x1="${PL}" y1="${y.toFixed(1)}" x2="${W - PR}" y2="${y.toFixed(1)}" stroke="var(--border-color)" stroke-dasharray="3,3" stroke-width="1"/>
        <text x="${PL - 6}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${esc(inrShort(v))}</text>`;
    }).join('');
    const bars = series.map((s, i) => {
      const cx = PL + i * slotW + slotW / 2;
      const ih = (s.income / maxV) * ch;
      const eh = (s.expense / maxV) * ch;
      const lbl = s.is_ytd ? `${String(s.year).slice(-2)}*` : String(s.year);
      return `<rect x="${(cx - barW - 1).toFixed(1)}" y="${(PT + ch - ih).toFixed(1)}" width="${barW.toFixed(1)}" height="${ih.toFixed(1)}" rx="2" fill="#16a34a" fill-opacity="0.88"><title>${s.year}${s.is_ytd ? ' YTD' : ''} Income: ${inrFull(s.income)} · Savings Rate: ${s.savings_rate_pct}%</title></rect>
        <rect x="${(cx + 1).toFixed(1)}" y="${(PT + ch - eh).toFixed(1)}" width="${barW.toFixed(1)}" height="${eh.toFixed(1)}" rx="2" fill="#ef4444" fill-opacity="0.82"><title>${s.year}${s.is_ytd ? ' YTD' : ''} Expense: ${inrFull(s.expense)}</title></rect>
        <text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="9.5" fill="var(--text-muted)">${esc(lbl)}</text>`;
    }).join('');
    return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;">${ticks}${bars}</svg>
    <div style="display:flex;gap:1rem;font-size:0.72rem;color:var(--text-muted);margin-top:0.35rem;flex-wrap:wrap;">
      <span><span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:#16a34a;vertical-align:middle;margin-right:4px;"></span>Income</span>
      <span><span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:#ef4444;vertical-align:middle;margin-right:4px;"></span>Expenditure</span>
      <span style="opacity:0.8;">* partial year-to-date</span>
    </div>`;
  }

  function _kpiCard(label, val, sub, tone) {
    const color = tone === 'good' ? 'var(--success-text,#166534)' : (tone === 'warn' ? 'var(--warning-text,#92400e)' : (tone === 'bad' ? 'var(--danger-text,#b91c1c)' : 'var(--text-main)'));
    return `<div style="border:1px solid var(--border-color);border-radius:10px;padding:0.7rem 0.85rem;background:var(--card-bg,var(--surface,#fff));">
      <div style="font-size:0.71rem;color:var(--text-muted);margin-bottom:0.2rem;">${esc(label)}</div>
      <div style="font-size:1.18rem;font-weight:700;font-variant-numeric:tabular-nums;color:${color};">${esc(val)}</div>
      <div style="font-size:0.69rem;color:var(--text-muted);margin-top:0.15rem;">${esc(sub)}</div>
    </div>`;
  }

  function _getCsrf() {
    return (window.frappe && frappe.csrf_token) || (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  }

  window._saveInsightPref = async function (action, key, value) {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_insight_preference'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': _getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ action, key: key || '', value: String(value == null ? '' : value) }),
      });
      if (r.ok) {
        if (typeof window.showToast === 'function') window.showToast('Insight preference saved', 'success');
        await window.loadInsightsTab();
        if (document.getElementById('insights-rules-modal')?.classList.contains('open')) {
          window.openInsightRulesModal();
        }
      }
    } catch (_) {}
  };

  let _lastInsightsPrefs = { category_buckets: {}, cycle_years: {}, muted_notes: [] };

  window.openInsightRulesModal = function () {
    const p = _lastInsightsPrefs || { category_buckets: {}, cycle_years: {}, muted_notes: [] };
    const buckets = Object.entries(p.category_buckets || {});
    const cycles = Object.entries(p.cycle_years || {});
    const muted = Array.isArray(p.muted_notes) ? p.muted_notes : [];

    const bucketRows = buckets.length
      ? buckets.map(([cat, b]) => {
          const catJs = esc(cat).replace(/'/g, '&#39;');
          return `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;padding:0.28rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));font-size:0.78rem;">
            <span><strong>${esc(cat)}</strong> &rarr; <span style="text-transform:capitalize;color:var(--primary,#2563eb);font-weight:600;">${esc(b)}</span></span>
            <button type="button" class="btn btn-outline" style="padding:0.1rem 0.42rem;font-size:0.7rem;" onclick="window._saveInsightPref('set_bucket','${catJs}','auto')">Remove</button>
          </div>`;
        }).join('')
      : '<div style="font-size:0.76rem;color:var(--text-muted);">No category overrides yet. Change any dropdown in <em>Where Your Money Goes</em> to add one.</div>';

    const cycleRows = cycles.length
      ? cycles.map(([cat, yrs]) => {
          const catJs = esc(cat).replace(/'/g, '&#39;');
          return `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;padding:0.28rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));font-size:0.78rem;">
            <span><strong>${esc(cat)}</strong> &rarr; smoothed over <strong>${esc(yrs)} year(s)</strong></span>
            <button type="button" class="btn btn-outline" style="padding:0.1rem 0.42rem;font-size:0.7rem;" onclick="window._saveInsightPref('set_cycle','${catJs}','1')">Remove</button>
          </div>`;
        }).join('')
      : '<div style="font-size:0.76rem;color:var(--text-muted);">No cycle smoothing rules yet. Pick <em>2y–5y</em> on any category to spread spikes.</div>';

    const mutedHtml = muted.length
      ? `<div style="display:flex;justify-content:space-between;align-items:center;font-size:0.78rem;">
          <span>${muted.length} muted tip(s): ${esc(muted.join(', '))}</span>
          <button type="button" class="btn btn-outline" style="padding:0.12rem 0.45rem;font-size:0.7rem;" onclick="window._saveInsightPref('unmute_all')">Restore All</button>
        </div>`
      : '<div style="font-size:0.76rem;color:var(--text-muted);">No muted tips.</div>';

    let modal = document.getElementById('insights-rules-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'insights-rules-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    const totalCount = buckets.length + cycles.length;
    modal.innerHTML = `<div class="modal-dialog" style="max-width:480px;width:95%;">
      <div class="modal-header">
        <h3 style="margin:0;">Insight Rules (${totalCount})</h3>
        <button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('insights-rules-modal').classList.remove('open')">&times;</button>
      </div>
      <div style="display:grid;gap:0.7rem;">
        <div>
          <div style="font-size:0.74rem;font-weight:600;color:var(--text-main);margin-bottom:0.25rem;">Category Classifications</div>
          ${bucketRows}
        </div>
        <div>
          <div style="font-size:0.74rem;font-weight:600;color:var(--text-main);margin-bottom:0.25rem;">Multi-Year Cycle Smoothing</div>
          ${cycleRows}
        </div>
        <div>
          <div style="font-size:0.74rem;font-weight:600;color:var(--text-main);margin-bottom:0.25rem;">Muted Tips</div>
          ${mutedHtml}
        </div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:0.45rem;margin-top:0.25rem;">
          ${totalCount > 0 ? `<button type="button" class="btn btn-outline" style="font-size:0.76rem;color:var(--danger-text,#b91c1c);" onclick="if(confirm('Reset all Insight rules and muted tips?')){window._saveInsightPref('reset_all');}">Reset All</button>` : '<span></span>'}
          <button type="button" class="btn btn-primary" style="font-size:0.78rem;" onclick="document.getElementById('insights-rules-modal').classList.remove('open')">Done</button>
        </div>
      </div>
    </div>`;
    modal.classList.add('open');
  };

  function _noteBox(text, key) {
    if (!text) return '';
    const muteBtn = key
      ? `<button type="button" title="Hide this tip" onclick="window._saveInsightPref('mute_note','${esc(key)}','1')" style="border:none;background:transparent;color:var(--text-muted);cursor:pointer;font-size:0.85rem;padding:0 0.15rem;line-height:1;flex-shrink:0;">&times;</button>`
      : '';
    return `<div style="margin-top:0.55rem;padding:0.45rem 0.65rem;border-radius:7px;background:var(--bg-muted,rgba(59,130,246,0.06));border-left:3px solid var(--primary,#2563eb);font-size:0.73rem;line-height:1.42;color:var(--text-main);display:flex;justify-content:space-between;align-items:flex-start;gap:0.4rem;"><span>${esc(text)}</span>${muteBtn}</div>`;
  }

  function _renderMoversList(items, isIncrease) {
    if (!items || !items.length) return '<div style="font-size:0.78rem;color:var(--text-muted);">No major shifts (&gt;₹1,000).</div>';
    return items.map((m) => {
      const sign = m.delta > 0 ? '+' : '';
      const pctTxt = m.pct !== null && m.pct !== undefined ? ` (${sign}${m.pct}%)` : '';
      const color = isIncrease ? 'var(--danger-text,#b91c1c)' : 'var(--success-text,#166534)';
      return `<div style="display:flex;justify-content:space-between;align-items:baseline;gap:0.5rem;padding:0.32rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));font-size:0.79rem;">
        <div>
          <strong>${esc(m.category)}</strong>
          <div style="font-size:0.69rem;color:var(--text-muted);">T12m ${esc(inrShort(m.t12))} vs Prior ${esc(inrShort(m.p12))}</div>
        </div>
        <strong style="color:${color};font-variant-numeric:tabular-nums;white-space:nowrap;">${sign}${esc(inrShort(m.delta))}${esc(pctTxt)}</strong>
      </div>`;
    }).join('');
  }

  window.loadInsightsTab = async function () {
    const root = document.getElementById('insights-page-root');
    if (!root) return;
    root.innerHTML = '<div style="color:var(--text-muted);font-size:0.85rem;padding:1rem;">Analyzing multi-year financial data...</div>';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_financial_insights'), { credentials: 'same-origin' });
      const j = await r.json();
      const d = j.message || {};
      if (!r.ok || !d.ok) {
        root.innerHTML = '<div style="color:var(--danger-text,#b91c1c);font-size:0.85rem;padding:1rem;">Could not load financial insights.</div>';
        return;
      }
      const k = d.kpis || {};
      const n = d.narrative || {};
      const prefs = d.prefs || { category_buckets: {}, cycle_years: {}, muted_notes: [] };
      _lastInsightsPrefs = prefs;
      const customRuleCount = Object.keys(prefs.category_buckets || {}).length + Object.keys(prefs.cycle_years || {}).length;
      const mutedCount = (prefs.muted_notes || []).length;
      const alloc = d.allocation || [];
      const debt = d.debt_breakdown || [];
      const srTone = k.savings_rate_12m_pct >= 25 ? 'good' : (k.savings_rate_12m_pct >= 10 ? 'warn' : 'bad');
      const dtaTone = k.debt_to_asset_pct <= 30 ? 'good' : (k.debt_to_asset_pct <= 50 ? 'warn' : 'bad');
      const rwTone = k.runway_months >= 6 ? 'good' : (k.runway_months >= 3 ? 'warn' : 'bad');
      const cagrTone = (k.income_cagr_pct !== null && k.expense_cagr_pct !== null) ? (k.income_cagr_pct >= k.expense_cagr_pct ? 'good' : 'warn') : '';

      const stackedBar = alloc.map((a, i) => `<div title="${esc(a.label)}: ${esc(inrFull(a.value))} (${a.pct}%)" style="width:${Math.max(1, a.pct)}%;background:${ALLOC_COLORS[i % ALLOC_COLORS.length]};height:14px;"></div>`).join('');
      const allocRows = alloc.map((a, i) => `<div style="display:flex;justify-content:space-between;align-items:center;font-size:0.79rem;padding:0.26rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));">
        <span style="display:flex;align-items:center;gap:0.4rem;"><span style="width:9px;height:9px;border-radius:2px;background:${ALLOC_COLORS[i % ALLOC_COLORS.length]};display:inline-block;"></span>${esc(a.label)}</span>
        <span style="font-variant-numeric:tabular-nums;"><strong>${esc(inrShort(a.value))}</strong> <span style="color:var(--text-muted);font-size:0.72rem;">(${a.pct}%)</span></span>
      </div>`).join('');
      const debtRows = debt.length ? debt.map((b) => `<div style="display:flex;justify-content:space-between;align-items:center;font-size:0.79rem;padding:0.26rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));">
        <span>${esc(b.label)}</span>
        <span style="font-variant-numeric:tabular-nums;"><strong>${esc(inrShort(b.value))}</strong> <span style="color:var(--text-muted);font-size:0.72rem;">(${b.pct}%)</span></span>
      </div>`).join('') : '<div style="font-size:0.79rem;color:var(--success-text,#166534);">Debt-free!</div>';

      const annTableRows = [...(d.annual_series || [])].reverse().slice(0, 12).map((s) => `<tr>
        <td>${s.year}${s.is_ytd ? '*' : ''}</td>
        <td style="text-align:right;font-variant-numeric:tabular-nums;">${esc(inrShort(s.income))}</td>
        <td style="text-align:right;font-variant-numeric:tabular-nums;">${esc(inrShort(s.expense))}</td>
        <td style="text-align:right;font-variant-numeric:tabular-nums;color:${s.savings >= 0 ? 'var(--success-text,#166534)' : 'var(--danger-text,#b91c1c)'};">${esc(inrShort(s.savings))}</td>
        <td style="text-align:right;font-variant-numeric:tabular-nums;">${s.savings_rate_pct}%</td>
        <td style="text-align:right;font-variant-numeric:tabular-nums;">${s.yoy_income_pct !== null ? `${s.yoy_income_pct > 0 ? '+' : ''}${s.yoy_income_pct}%` : '—'}</td>
        <td style="text-align:right;font-variant-numeric:tabular-nums;">${s.yoy_expense_pct !== null ? `${s.yoy_expense_pct > 0 ? '+' : ''}${s.yoy_expense_pct}%` : '—'}</td>
      </tr>`).join('');

      root.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;margin-bottom:0.85rem;flex-wrap:wrap;">
          <div>
            <h2 style="margin:0;font-size:1.05rem;">Financial Insights &amp; Trends</h2>
            <div style="font-size:0.74rem;color:var(--text-muted);">Multi-year health snapshot as of ${esc(d.as_of || '')}</div>
          </div>
          <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;">
            ${mutedCount > 0 ? `<button type="button" class="btn btn-outline" style="padding:0.25rem 0.6rem;font-size:0.72rem;" onclick="window._saveInsightPref('unmute_all')">Restore ${mutedCount} tip(s)</button>` : ''}
            <button type="button" class="btn btn-outline" style="padding:0.25rem 0.65rem;font-size:0.74rem;" onclick="window.openInsightRulesModal()">Rules (${customRuleCount})</button>
            <button type="button" class="btn btn-outline" style="padding:0.28rem 0.7rem;font-size:0.76rem;" onclick="window.loadInsightsTab()">Refresh</button>
          </div>
        </div>

        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:0.65rem;margin-bottom:1rem;">
          ${_kpiCard('Net Worth', inrShort(k.net_worth), `Assets ${inrShort(k.total_assets)} · Debt ${inrShort(k.total_liabilities)}`, '')}
          ${_kpiCard('Savings Rate (T12m)', `${k.savings_rate_12m_pct}%`, `Inc ${inrShort(k.inc_12m)} · Exp ${inrShort(k.exp_12m)}`, srTone)}
          ${_kpiCard('Debt-to-Asset', `${k.debt_to_asset_pct}%`, 'Target < 30%', dtaTone)}
          ${_kpiCard('Emergency Runway', `${k.runway_months} mo`, `T1 ${inrShort(k.liquid_cash)} · T2 ${inrShort(k.tier2_near_liquid)} · T3 ${inrShort(k.tier3_short_term)}`, rwTone)}
          ${_kpiCard(`Income CAGR (${k.cagr_span_years || 0}y)`, k.income_cagr_pct !== null ? `${k.income_cagr_pct}%` : '—', 'Annualized growth', cagrTone)}
          ${_kpiCard(`Expense CAGR (${k.cagr_span_years || 0}y)`, k.expense_cagr_pct !== null ? `${k.expense_cagr_pct}%` : '—', 'Lifestyle inflation', cagrTone)}
        </div>

        <div class="panel-card" style="padding:0.75rem 0.9rem;margin:0 0 0.9rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.4rem;margin-bottom:0.35rem;">
            <h3 style="margin:0;font-size:0.9rem;">Liquidity Ladder (Emergency Reserves)</h3>
            <strong style="font-size:0.84rem;font-variant-numeric:tabular-nums;">${esc(inrShort(k.total_liquidity))} &middot; ${esc(k.runway_months)} months</strong>
          </div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:0.5rem;font-size:0.76rem;">
            <div style="padding:0.45rem 0.6rem;border:1px solid var(--border-color);border-radius:7px;">
              <div style="color:var(--text-muted);font-size:0.69rem;">Tier 1 · Instant (Bank/Cash)</div>
              <strong>${esc(inrShort(k.liquid_cash))}</strong> <span style="color:var(--text-muted);">(${esc(k.instant_runway_months)} mo)</span>
            </div>
            <div style="padding:0.45rem 0.6rem;border:1px solid var(--border-color);border-radius:7px;">
              <div style="color:var(--text-muted);font-size:0.69rem;">Optimum Bank/Cash (1–1.5 mo)</div>
              <strong>${esc(inrShort(k.opt_cash_low))} – ${esc(inrShort(k.opt_cash_high))}</strong>
            </div>
            <div style="padding:0.45rem 0.6rem;border:1px solid var(--border-color);border-radius:7px;">
              <div style="color:var(--text-muted);font-size:0.69rem;">Tier 2 · FDs / Liquid / Arbitrage</div>
              <strong>${esc(inrShort(k.tier2_near_liquid))}</strong>
            </div>
            <div style="padding:0.45rem 0.6rem;border:1px solid var(--border-color);border-radius:7px;">
              <div style="color:var(--text-muted);font-size:0.69rem;">Tier 3 · Short-Term Debt MFs</div>
              <strong>${esc(inrShort(k.tier3_short_term))}</strong>
            </div>
          </div>
          ${_noteBox(n.runway, 'runway')}
        </div>

        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:0.85rem;margin-bottom:0.9rem;">
          <div class="panel-card" style="padding:0.8rem 0.9rem;margin:0;">
            <h3 style="margin:0 0 0.45rem;font-size:0.9rem;">Net Worth Trajectory</h3>
            ${_lineChartSvg(d.net_worth_series || [])}
            ${_noteBox(n.net_worth, 'net_worth')}
          </div>
          <div class="panel-card" style="padding:0.8rem 0.9rem;margin:0;">
            <h3 style="margin:0 0 0.45rem;font-size:0.9rem;">Annual Income vs Expenditure</h3>
            ${_barChartSvg(d.annual_series || [])}
            ${_noteBox(n.income_expense, 'income_expense')}
          </div>
        </div>

        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:0.85rem;margin-bottom:0.9rem;">
          <div class="panel-card" style="padding:0.8rem 0.9rem;margin:0;">
            <h3 style="margin:0 0 0.45rem;font-size:0.9rem;">Asset Allocation</h3>
            <div style="display:flex;border-radius:6px;overflow:hidden;margin-bottom:0.55rem;background:var(--border-color);">${stackedBar}</div>
            ${allocRows}
            ${_noteBox(n.allocation, 'allocation')}
          </div>
          <div class="panel-card" style="padding:0.8rem 0.9rem;margin:0;">
            <h3 style="margin:0 0 0.45rem;font-size:0.9rem;">Debt &amp; Liabilities</h3>
            <div style="font-size:0.74rem;color:var(--text-muted);margin-bottom:0.45rem;">Total: <strong>${esc(inrShort(k.total_liabilities))}</strong></div>
            ${debtRows}
            ${_noteBox(n.debt, 'debt')}
          </div>
        </div>

        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:0.85rem;margin-bottom:0.9rem;">
          <div class="panel-card" style="padding:0.8rem 0.9rem;margin:0;">
            <h3 style="margin:0 0 0.45rem;font-size:0.9rem;">Cash Flow Split (50 / 30 / 20 Framework)</h3>
            <div style="display:flex;border-radius:6px;overflow:hidden;margin-bottom:0.55rem;background:var(--border-color);">${(d.budget_split || []).filter((b) => b.pct > 0).map((b) => `<div title="${esc(b.label)}: ${esc(inrFull(b.value))} (${b.pct}%)" style="width:${Math.max(1, b.pct)}%;background:${b.color};height:14px;"></div>`).join('')}</div>
            ${(d.budget_split || []).map((b) => `<div style="display:flex;justify-content:space-between;align-items:center;font-size:0.78rem;padding:0.28rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));gap:0.4rem;">
              <span style="display:flex;align-items:center;gap:0.4rem;"><span style="width:9px;height:9px;border-radius:2px;background:${b.color};display:inline-block;"></span>${esc(b.label)} <span style="font-size:0.68rem;color:var(--text-muted);">(${esc(b.target)})</span></span>
              <span style="font-variant-numeric:tabular-nums;white-space:nowrap;"><strong>${esc(inrShort(b.monthly))}/mo</strong> <span style="color:var(--text-muted);font-size:0.72rem;">(${b.pct}%)</span></span>
            </div>`).join('')}
            ${_noteBox(n.split, 'split')}
          </div>
          <div class="panel-card" style="padding:0.8rem 0.9rem;margin:0;">
            <h3 style="margin:0 0 0.45rem;font-size:0.9rem;">Where Your Money Goes (T12m Avg / Month)</h3>
            ${(() => {
              const cats = d.top_categories || [];
              if (!cats.length) return '<div style="font-size:0.78rem;color:var(--text-muted);">No discretionary categories in last 12m.</div>';
              const maxM = Math.max(1, ...cats.map((c) => c.monthly_avg));
              return cats.map((c) => {
                const w = Math.max(3, Math.round((c.monthly_avg / maxM) * 100));
                const clr = c.bucket === 'Wants' ? '#d97706' : '#2563eb';
                const catJs = esc(c.category).replace(/'/g, '&#39;');
                const cy = Number(c.cycle_years || 1);
                return `<div style="margin-bottom:0.48rem;">
                  <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.76rem;margin-bottom:0.14rem;gap:0.35rem;flex-wrap:wrap;">
                    <span style="display:flex;align-items:center;gap:0.35rem;">
                      <strong>${esc(c.category)}</strong>
                      <select aria-label="Classify ${esc(c.category)}" style="font-size:0.65rem;padding:0.05rem 0.2rem;border-radius:4px;border:1px solid var(--border-color);background:var(--card-bg,#fff);color:var(--text-muted);cursor:pointer;" onchange="window._saveInsightPref('set_bucket','${catJs}',this.value)">
                        <option value="needs"${c.raw_bucket === 'needs' ? ' selected' : ''}>Needs</option>
                        <option value="wants"${c.raw_bucket === 'wants' ? ' selected' : ''}>Wants</option>
                        <option value="fixed">Fixed</option>
                        <option value="charity">Charity</option>
                        <option value="exclude">Exclude</option>
                      </select>
                      <select aria-label="Cycle years ${esc(c.category)}" title="Spread over N years (e.g. 4y LTC)" style="font-size:0.65rem;padding:0.05rem 0.2rem;border-radius:4px;border:1px solid var(--border-color);background:var(--card-bg,#fff);color:var(--text-muted);cursor:pointer;" onchange="window._saveInsightPref('set_cycle','${catJs}',this.value)">
                        <option value="1"${cy === 1 ? ' selected' : ''}>1y</option>
                        <option value="2"${cy === 2 ? ' selected' : ''}>2y</option>
                        <option value="3"${cy === 3 ? ' selected' : ''}>3y</option>
                        <option value="4"${cy === 4 ? ' selected' : ''}>4y</option>
                        <option value="5"${cy === 5 ? ' selected' : ''}>5y</option>
                      </select>
                    </span>
                    <span style="font-variant-numeric:tabular-nums;"><strong>${esc(inrShort(c.monthly_avg))}/mo</strong> <span style="color:var(--text-muted);font-size:0.7rem;">(${c.pct_of_income}%)</span></span>
                  </div>
                  <div style="height:6px;border-radius:999px;background:var(--border-color);overflow:hidden;"><div style="width:${w}%;height:100%;background:${clr};"></div></div>
                </div>`;
              }).join('');
            })()}
            ${_noteBox(n.top_cats, 'top_cats')}
          </div>
        </div>

        ${(d.non_controllable && d.non_controllable.length) ? `<div class="panel-card" style="padding:0.75rem 0.9rem;margin:0 0 0.9rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.4rem;margin-bottom:0.3rem;">
            <h3 style="margin:0;font-size:0.9rem;">Taxes, Education &amp; Fixed Obligations (Non-Controllable)</h3>
            <span style="font-size:0.76rem;color:var(--text-muted);">Effective Tax Rate: <strong>${esc(k.effective_tax_rate_pct)}%</strong></span>
          </div>
          ${_renderMoversList(d.non_controllable, true)}
        </div>` : ''}

        <div class="panel-card" style="padding:0.8rem 0.9rem;margin:0;overflow-x:auto;">
          <h3 style="margin:0 0 0.45rem;font-size:0.9rem;">Year-over-Year Summary</h3>
          <table class="data-table" style="width:100%;font-size:0.78rem;border-collapse:collapse;">
            <thead>
              <tr>
                <th style="text-align:left;">Year</th>
                <th style="text-align:right;">Income</th>
                <th style="text-align:right;">Expense</th>
                <th style="text-align:right;">Savings</th>
                <th style="text-align:right;">Sav %</th>
                <th style="text-align:right;">Inc YoY</th>
                <th style="text-align:right;">Exp YoY</th>
              </tr>
            </thead>
            <tbody>${annTableRows}</tbody>
          </table>
        </div>
      `;
    } catch (_) {
      root.innerHTML = '<div style="color:var(--danger-text,#b91c1c);font-size:0.85rem;padding:1rem;">Network error loading financial insights.</div>';
    }
  };

  // Lazy-load when the Insights tab is activated
  const _origShowTab = window.showTab;
  if (typeof _origShowTab === 'function') {
    window.showTab = function (tabName, btn) {
      const res = _origShowTab.apply(this, arguments);
      if (tabName === 'insights') setTimeout(() => window.loadInsightsTab(), 30);
      return res;
    };
  }
})();
