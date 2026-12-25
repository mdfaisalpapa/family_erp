/* Medium-batch Planning, Reconciliation & Insights UI: BRS, Credit Card Cycles, Cash Flow Forecast, Merchants & Price-Hike Detector */
(function () {
  const _core = window.FamilyPortalCore || {};
  const esc = _core.esc || ((s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const escJs = _core.escJs || ((s) => esc(String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r/g, '\\r').replace(/\n/g, '\\n')));
  const inr = _core.inr || ((n) => { const v = Number(n || 0); return (v < 0 ? '-₹' : '₹') + Math.abs(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); });
  const getCsrf = _core.getCsrf || (() => (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || '')));
  const toast = _core.toast || ((msg, type) => { if (typeof window.showToast === 'function') window.showToast(msg, type || 'info'); });

  // ---------- 1. Bank Reconciliation (BRS) ----------
  let _brsInitialized = false;
  window.initBrsTab = async function () {
    const sel = document.getElementById('brs-account-select');
    if (!sel) return;
    if (!_brsInitialized || !sel.options.length) {
      let bankList = [];
      try {
        if (typeof ensureFormOptions === 'function') {
          const opts = await ensureFormOptions();
          bankList = (opts.bank_cash || []).concat((opts.other_assets_liabilities || []).filter((a) => /card|bank/i.test(a.account_name || a.name)));
        }
      } catch (_) {}
      const seen = new Set();
      const uniq = bankList.filter((a) => { if (!a || !a.name || seen.has(a.name)) return false; seen.add(a.name); return true; });
      sel.innerHTML = uniq.map((a) => `<option value="${esc(a.name)}">${esc(a.account_name || a.name)}</option>`).join('');
      if (typeof enhanceSelectToSearchable === 'function') enhanceSelectToSearchable(sel);
      const todayIso = new Date().toISOString().slice(0, 10);
      const fromDt = new Date(Date.now() - 90 * 86400000).toISOString().slice(0, 10);
      const fEl = document.getElementById('brs-from-date');
      const tEl = document.getElementById('brs-to-date');
      if (fEl && !fEl.value) fEl.value = fromDt;
      if (tEl && !tEl.value) tEl.value = todayIso;
      _brsInitialized = true;
    }
    if (sel.value) loadBrsEntries();
  };

  window.loadBrsEntries = async function () {
    const acct = (document.getElementById('brs-account-select') || {}).value;
    const fromDt = (document.getElementById('brs-from-date') || {}).value || '';
    const toDt = (document.getElementById('brs-to-date') || {}).value || '';
    const st = (document.getElementById('brs-status-filter') || {}).value || 'all';
    const wrap = document.getElementById('brs-entries-wrap');
    const strip = document.getElementById('brs-summary-strip');
    if (!acct || !wrap) return;
    wrap.innerHTML = 'Loading entries...';
    try {
      const qs = new URLSearchParams({ account: acct, from_date: fromDt, to_date: toDt, status: st }).toString();
      const r = await fetch(`/api/method/family_erp.api.portal.get_brs_entries?${qs}`, { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) {
        wrap.innerHTML = 'Failed to load BRS entries.';
        return;
      }
      if (strip) {
        const diffCls = Math.abs(m.diff || 0) < 0.01 ? '' : ' is-warn';
        strip.innerHTML = `
          <div class="aging-tile"><span>Book Balance</span><strong>${esc(inr(m.book_balance))}</strong></div>
          <div class="aging-tile"><span>Cleared (Bank) Bal</span><strong>${esc(inr(m.bank_balance))}</strong></div>
          <div class="aging-tile${diffCls}"><span>Uncleared Diff</span><strong>${esc(inr(m.diff))}</strong></div>
          <div class="aging-tile"><span>Uncleared In (+)</span><strong>${esc(inr(m.uncleared_in))}</strong></div>
          <div class="aging-tile"><span>Uncleared Out (−)</span><strong>${esc(inr(m.uncleared_out))}</strong></div>`;
      }
      const rows = m.rows || [];
      if (!rows.length) {
        wrap.innerHTML = '<div style="color:var(--text-muted);padding:0.5rem 0;">No entries found for this period/filter.</div>';
        return;
      }
      const canW = Boolean(m.can_write);
      wrap.innerHTML = `<div class="stmt-rows-table-wrap"><table style="width:100%;font-size:0.77rem;border-collapse:collapse;">
        <thead><tr style="border-bottom:1px solid var(--border-color);">
          <th align="left" style="padding:0.35rem;">Posting Date</th>
          <th align="left" style="padding:0.35rem;">Voucher</th>
          <th align="left" style="padding:0.35rem;">Description</th>
          <th align="right" style="padding:0.35rem;">Amount</th>
          <th align="left" style="padding:0.35rem;">Bank Date (Clearance)</th>
          ${canW ? '<th align="right" style="padding:0.35rem;">Action</th>' : ''}
        </tr></thead>
        <tbody>${rows.map((row) => {
          const amtColor = row.net >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
          const clrCell = canW
            ? `<input type="date" value="${esc(row.clearance_date)}" data-jv="${esc(row.voucher_no)}" class="date-input" style="padding:0.18rem 0.35rem;font-size:0.74rem;" onchange="saveBrsClearance('${esc(row.voucher_no)}', this.value)">`
            : (row.clearance_date ? esc(row.clearance_date) : '<span style="color:var(--text-muted);">Uncleared</span>');
          const actBtn = canW
            ? (row.is_cleared
              ? `<button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="saveBrsClearance('${escJs(row.voucher_no)}', '')">Unmark</button>`
              : `<button type="button" class="btn btn-primary" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="saveBrsClearance('${escJs(row.voucher_no)}', '${escJs(row.posting_date)}')">Clear</button>`)
            : '';
          return `<tr style="border-bottom:1px solid var(--border-color);">
            <td style="padding:0.32rem;white-space:nowrap;">${esc(row.posting_date)}</td>
            <td style="padding:0.32rem;white-space:nowrap;"><button type="button" class="acct-link-btn" onclick="openRefOrDesk('${escJs(row.voucher_no)}')">${esc(row.voucher_no)}</button>${row.cheque_no ? `<div style="font-size:0.67rem;color:var(--text-muted);">Ref: ${esc(row.cheque_no)}</div>` : ''}</td>
            <td style="padding:0.32rem;max-width:260px;overflow-wrap:anywhere;">${esc(row.description || '-')}</td>
            <td align="right" style="padding:0.32rem;font-weight:600;color:${amtColor};font-variant-numeric:tabular-nums;white-space:nowrap;">${esc(inr(row.net))}</td>
            <td style="padding:0.32rem;">${clrCell}</td>
            ${canW ? `<td align="right" style="padding:0.32rem;white-space:nowrap;">${actBtn}</td>` : ''}
          </tr>`;
        }).join('')}</tbody></table></div>
        <div class="stmt-rows-mobile-cards">${rows.map((row) => `<div style="border:1px solid var(--border-color);border-radius:8px;padding:0.55rem 0.65rem;display:grid;gap:0.25rem;font-size:0.77rem;">
          <div style="display:flex;justify-content:space-between;gap:0.4rem;"><strong>${esc(row.posting_date)}</strong><strong style="color:${row.net >= 0 ? 'var(--success-text)' : 'var(--danger-text)'};">${esc(inr(row.net))}</strong></div>
          <div style="color:var(--text-muted);">${esc(row.voucher_no)} · ${esc(row.description || '-')}</div>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:0.4rem;">
            <span>Bank Date: ${row.clearance_date ? `<strong>${esc(row.clearance_date)}</strong>` : '<em>Uncleared</em>'}</span>
            ${canW ? (row.is_cleared
              ? `<button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="saveBrsClearance('${escJs(row.voucher_no)}', '')">Unmark</button>`
              : `<button type="button" class="btn btn-primary" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="saveBrsClearance('${escJs(row.voucher_no)}', '${escJs(row.posting_date)}')">Clear</button>`) : ''}
          </div>
        </div>`).join('')}</div>`;
    } catch (_) {
      wrap.innerHTML = 'Error loading BRS entries.';
    }
  };

  window.saveBrsClearance = async function (voucherNo, clearanceDate) {
    try {
      const r = await fetch('/api/method/family_erp.api.portal.set_je_clearance_date', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ voucher_no: voucherNo, clearance_date: clearanceDate || '' }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to update clearance date', 'error'); return; }
      toast(clearanceDate ? `Cleared (${clearanceDate})` : 'Clearance date removed', 'success');
      loadBrsEntries();
    } catch (_) {
      toast('Network error updating clearance date', 'error');
    }
  };

  // ---------- 2. Credit Card Statement Cycles ----------
  const CC_LIMIT_KEY = 'family_erp_cc_limits';
  function _getCcLimits() { try { return JSON.parse(localStorage.getItem(CC_LIMIT_KEY) || '{}'); } catch (_) { return {}; } }
  window.setCcLimitPrompt = async function (acct) {
    const limits = _getCcLimits();
    const cur = limits[acct] || '';
    const v = await portalPrompt(`Enter credit limit (₹) for ${acct} (stored in your browser):`, cur);
    if (v === null) return;
    const num = Number(v);
    if (v === '' || Number.isNaN(num) || num <= 0) delete limits[acct];
    else limits[acct] = num;
    try { localStorage.setItem(CC_LIMIT_KEY, JSON.stringify(limits)); } catch (_) {}
    loadCreditCardCycles();
  };

  window.loadCreditCardCycles = async function () {
    const grid = document.getElementById('cc-cycles-grid');
    const badge = document.getElementById('cc-total-owed-badge');
    if (!grid) return;
    grid.innerHTML = '<div>Loading credit cards...</div>';
    try {
      const r = await fetch('/api/method/family_erp.api.portal.get_credit_card_cycles', { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      const cards = m.cards || [];
      if (badge) badge.textContent = `Total Owed: ${inr(m.total_owed || 0)}`;
      if (!cards.length) {
        grid.innerHTML = '<div style="color:var(--text-muted);">No Credit Card liability accounts found.</div>';
        return;
      }
      const limits = _getCcLimits();
      grid.innerHTML = cards.map((c) => {
        const lim = Number(limits[c.account] || 0);
        const owed = Math.max(0, Number(c.current_owed || 0));
        const utilPct = lim > 0 ? Math.min(100, Math.round((owed / lim) * 100)) : null;
        const utilCls = utilPct !== null ? (utilPct >= 75 ? 'over' : (utilPct >= 40 ? 'warning' : 'ok')) : '';
        return `<div class="acct-row acct-row-clickable" role="button" tabindex="0" onclick="openBankAccount('${escJs(c.account)}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openBankAccount('${escJs(c.account)}');}" style="flex-direction:column;align-items:stretch;gap:0.45rem;padding:0.85rem;">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;">
            <div>
              <strong>${esc(c.account_name)}</strong>
              <div style="font-size:0.72rem;color:var(--text-muted);">${c.last_stmt_date ? `Last stmt: ${esc(c.last_stmt_date)}` : 'No statement log yet'}</div>
            </div>
            <button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.69rem;" onclick="event.stopPropagation(); setCcLimitPrompt('${escJs(c.account)}')">${lim > 0 ? 'Limit' : '+ Limit'}</button>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:baseline;">
            <span style="font-size:0.74rem;color:var(--text-muted);">Current Balance Owed</span>
            <strong style="font-size:1.1rem;font-variant-numeric:tabular-nums;color:${owed > 0 ? 'var(--danger-text)' : 'var(--success-text)'};">${esc(inr(c.current_owed))}</strong>
          </div>
          ${utilPct !== null ? `<div>
            <div style="display:flex;justify-content:space-between;font-size:0.72rem;color:var(--text-muted);margin-bottom:0.2rem;"><span>Utilization: ${utilPct}%</span><span>Limit: ${esc(inr(lim))}</span></div>
            <div class="cat-track"><div class="cat-fill ${utilCls}" style="width:${utilPct}%;"></div></div>
          </div>` : ''}
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.35rem;font-size:0.74rem;padding-top:0.3rem;border-top:1px solid var(--border-color);">
            <div><span style="color:var(--text-muted);">Unbilled Spend:</span> <strong>${esc(inr(c.unbilled_spend))}</strong></div>
            <div><span style="color:var(--text-muted);">Paid (Cycle):</span> <strong>${esc(inr(c.payments_since))}</strong></div>
            <div><span style="color:var(--text-muted);">Spend (30d):</span> <strong>${esc(inr(c.spend_30d))}</strong></div>
            <div><span style="color:var(--text-muted);">Paid (30d):</span> <strong>${esc(inr(c.paid_30d))}</strong></div>
          </div>
        </div>`;
      }).join('');
    } catch (_) {
      grid.innerHTML = '<div>Error loading credit card cycles.</div>';
    }
  };

  // ---------- 3. 30 / 60 / 90-day Cash Flow Forecast & Calendar ----------
  let _cfDays = 60;
  let _cfAutoPredicted = false;
  let _lastPrediction = null;
  let _predictCtx = { targetInputId: '', reloadFnName: '' };
  let _openPredictCats = new Set();

  function _expStorageKey(inputId) {
    const comp = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? PORTAL_COMPANY : 'default';
    return `family_erp_manual_exp::${comp}::${inputId}`;
  }
  window.saveManualMonthlyExpense = function (inputId, val) {
    const inp = document.getElementById(inputId);
    if (inp) inp.dataset.manual = '1';
    try { localStorage.setItem(_expStorageKey(inputId), String(val ?? '0')); } catch (_) {}
  };
  window.clearManualMonthlyExpense = function (inputId) {
    const inp = document.getElementById(inputId);
    if (inp) delete inp.dataset.manual;
    try { localStorage.removeItem(_expStorageKey(inputId)); } catch (_) {}
  };
  window.getManualMonthlyExpense = function (inputId) {
    try { return localStorage.getItem(_expStorageKey(inputId)); } catch (_) { return null; }
  };

  function _renderPredictLogicBody(d) {
    const body = document.getElementById('cf-predict-logic-body');
    if (!body) return;
    if (!d || !d.ok || !d.months_analyzed) {
      body.innerHTML = 'Not enough completed expense months yet to compute a prediction.';
      return;
    }
    const canW = Boolean(d.can_write);
    const hasExcl = (d.excluded_accounts_count || 0) > 0 || (d.excluded_vouchers_count || 0) > 0;
    const rowsHtml = (d.monthly_series || []).map((x) => {
      const changed = x.raw_total !== undefined && Math.abs(x.raw_total - x.total) > 0.01;
      return `<tr style="border-bottom:1px solid var(--border-color);">
        <td style="padding:0.26rem;">${esc(x.month)}</td>
        <td align="right" style="padding:0.26rem;font-variant-numeric:tabular-nums;font-weight:600;">${esc(inr(x.total))}${changed ? ` <span style="font-size:0.68rem;color:var(--text-muted);text-decoration:line-through;">${esc(inr(x.raw_total))}</span>` : ''}</td>
      </tr>`;
    }).join('');

    const catsHtml = (d.categories || []).map((c) => {
      const isOpen = _openPredictCats.has(c.account);
      const txsHtml = (c.txs || []).map((tx) => {
        const disabled = !canW || tx.account_excluded;
        const checked = !(tx.excluded || tx.account_excluded);
        const rowStyle = (tx.excluded || tx.account_excluded) ? 'opacity:0.5;text-decoration:line-through;' : '';
        return `<div style="display:flex;align-items:center;gap:0.45rem;padding:0.22rem 0.3rem;border-bottom:1px solid var(--border-subtle);font-size:0.73rem;${rowStyle}">
          <input type="checkbox" ${checked ? 'checked' : ''} ${disabled ? 'disabled' : ''} title="Include in Auto-Predict" onchange="togglePredictExclusionUI('voucher', '${esc(tx.voucher)}', !this.checked)">
          <span style="white-space:nowrap;color:var(--text-muted);">${esc(tx.date.slice(5))}</span>
          <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(tx.remark)}">
            <button type="button" class="acct-link-btn" style="font-size:0.72rem;" onclick="openRefOrDesk('${escJs(tx.voucher)}')">${esc(tx.voucher)}</button>
            ${tx.remark ? ` &middot; ${esc(tx.remark)}` : ''}
          </span>
          <strong style="white-space:nowrap;font-variant-numeric:tabular-nums;">${esc(inr(tx.amount))}</strong>
        </div>`;
      }).join('');

      const catStyle = c.excluded ? 'opacity:0.55;' : '';
      return `<details ${isOpen ? 'open' : ''} ontoggle="if(this.open){_openPredictCats.add('${esc(c.account)}')}else{_openPredictCats.delete('${esc(c.account)}')}" style="border:1px solid var(--border-color);border-radius:7px;padding:0.32rem 0.5rem;background:var(--bg-soft);${catStyle}">
        <summary style="cursor:pointer;display:flex;align-items:center;gap:0.45rem;list-style:none;font-size:0.77rem;">
          <input type="checkbox" ${c.excluded ? '' : 'checked'} ${canW ? '' : 'disabled'} title="Include entire category in Auto-Predict" onclick="event.stopPropagation();togglePredictExclusionUI('account', '${escJs(c.account)}', !this.checked)">
          <span style="flex:1;min-width:0;font-weight:600;${c.excluded ? 'text-decoration:line-through;' : ''}">${esc(c.account_name)} <span style="font-weight:400;color:var(--text-muted);font-size:0.7rem;">(${c.count} tx)</span></span>
          <strong style="font-variant-numeric:tabular-nums;white-space:nowrap;">${esc(inr(c.included_total))}</strong>
          ${c.included_total !== c.total ? `<span style="font-size:0.68rem;color:var(--text-muted);text-decoration:line-through;white-space:nowrap;">${esc(inr(c.total))}</span>` : ''}
        </summary>
        <div style="margin-top:0.35rem;padding-top:0.25rem;border-top:1px dashed var(--border-color);max-height:175px;overflow-y:auto;">${txsHtml}</div>
      </details>`;
    }).join('');

    const exclBanner = hasExcl
      ? `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.4rem;flex-wrap:wrap;padding:0.38rem 0.6rem;margin-bottom:0.65rem;border:1px solid rgba(245,158,11,0.4);background:var(--warning-bg);color:var(--warning-text);border-radius:7px;font-size:0.74rem;">
          <span>Excluded <strong>${esc(inr(d.excluded_total))}</strong> (${d.excluded_accounts_count} cat, ${d.excluded_vouchers_count} tx, ${d.excluded_rules_count || 0} rules) &middot; Unfiltered median: ${esc(inr(d.unfiltered_median))}</span>
          ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.12rem 0.45rem;font-size:0.7rem;" onclick="resetPredictExclusionsUI()">Reset All</button>` : ''}
        </div>`
      : '';

    const recRulesHtml = (d.recurring_rules || []).length
      ? `<details style="margin-bottom:0.65rem;">
          <summary style="cursor:pointer;font-size:0.75rem;color:var(--primary);font-weight:600;">Active Recurring Expense Rules Subtracted (${esc(inr(d.recurring_monthly_exp))}/mo)</summary>
          <div style="display:grid;gap:0.22rem;margin-top:0.3rem;padding:0.35rem 0.45rem;border:1px solid var(--border-color);border-radius:7px;background:var(--bg-soft);">
            ${d.recurring_rules.map((rr) => {
              const autoSkipped = Boolean(rr.account_excluded || rr.non_liquid);
              const disabled = !canW || autoSkipped;
              const reason = rr.skip_reason ? ` &middot; <em>${esc(rr.skip_reason)}</em>` : '';
              return `<label style="display:flex;align-items:center;gap:0.45rem;font-size:0.74rem;cursor:${disabled ? 'default' : 'pointer'};${rr.excluded ? 'opacity:0.5;text-decoration:line-through;' : ''}">
              <input type="checkbox" ${rr.excluded ? '' : 'checked'} ${disabled ? 'disabled' : ''} onchange="togglePredictExclusionUI('rule', '${esc(rr.name)}', !this.checked)">
              <span style="flex:1;min-width:0;">${esc(rr.rule_name)} <span style="color:var(--text-muted);font-size:0.69rem;">(${esc(rr.frequency)} ${esc(inr(rr.amount))}${reason})</span></span>
              <strong style="font-variant-numeric:tabular-nums;">${esc(inr(rr.monthly_equiv))}/mo</strong>
            </label>`;
            }).join('')}
          </div>
        </details>`
      : '';

    const applyBtn = _predictCtx.targetInputId
      ? `<button type="button" class="btn btn-primary" style="padding:0.28rem 0.65rem;font-size:0.76rem;" onclick="applyPredictedExpenseFromModal('${escJs(_predictCtx.targetInputId)}', '${escJs(_predictCtx.reloadFnName || '')}', ${Number(d.recommended || 0)})">Apply ${esc(inr(d.recommended))}/mo</button>`
      : '';

    body.innerHTML = `
      <div style="padding:0.5rem 0.65rem;border:1px solid var(--border-color);border-radius:8px;background:var(--bg-soft);margin-bottom:0.65rem;color:var(--text-main);font-size:0.76rem;">
        <strong>Formula:</strong> <code>max(0, 6-Mo Median &minus; Recurring Expense Rules/mo)</code>
        <span style="color:var(--text-muted);display:block;margin-top:0.2rem;">Last ${d.months_analyzed} completed months (excludes current partial month). Uncheck any one-off category or transaction below.</span>
      </div>
      ${exclBanner}
      <div class="aging-strip" style="margin-bottom:0.65rem;">
        <div class="aging-tile"><span>6-Mo Median</span><strong>${esc(inr(d.median_monthly))}</strong></div>
        <div class="aging-tile"><span>Less Recurring</span><strong>&minus;${esc(inr(d.recurring_monthly_exp))}</strong></div>
        <div class="aging-tile"><span>Recommended</span><strong style="color:var(--primary);">${esc(inr(d.recommended))}</strong></div>
      </div>
      <div style="font-size:0.72rem;color:var(--text-muted);margin-bottom:0.45rem;">
        Avg: <strong>${esc(inr(d.avg_monthly))}</strong> &middot; Weighted Recent: <strong>${esc(inr(d.weighted_recent))}</strong>
      </div>
      <details style="margin-bottom:0.65rem;">
        <summary style="cursor:pointer;font-size:0.75rem;color:var(--primary);font-weight:600;">Monthly Totals (${d.months_analyzed} mo)</summary>
        <table style="width:100%;font-size:0.75rem;border-collapse:collapse;margin-top:0.3rem;">
          <thead><tr style="border-bottom:1px solid var(--border-color);"><th align="left" style="padding:0.24rem;">Month</th><th align="right" style="padding:0.24rem;">Included Expense</th></tr></thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </details>
      ${recRulesHtml}
      <div style="font-size:0.78rem;font-weight:700;color:var(--text-main);margin-bottom:0.35rem;">Categories Included (click to drill down &amp; exclude one-offs)</div>
      <div style="display:grid;gap:0.35rem;max-height:290px;overflow-y:auto;padding-right:2px;margin-bottom:0.75rem;">${catsHtml}</div>
      <div style="display:flex;justify-content:flex-end;gap:0.45rem;">
        <button type="button" class="btn btn-outline" style="padding:0.28rem 0.65rem;font-size:0.76rem;" onclick="document.getElementById('cf-predict-logic-modal').classList.remove('open')">Close</button>
        ${applyBtn}
      </div>`;
  }

  window.openPredictLogicModal = async function (targetInputId, reloadFnName) {
    _predictCtx = { targetInputId: targetInputId || '', reloadFnName: reloadFnName || '' };
    let m = document.getElementById('cf-predict-logic-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'cf-predict-logic-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:620px;width:96%;">
      <div class="modal-header">
        <h3 style="margin:0;font-size:1rem;">How Auto-Predict Works</h3>
        <button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('cf-predict-logic-modal').classList.remove('open')">&times;</button>
      </div>
      <div id="cf-predict-logic-body" style="font-size:0.81rem;color:var(--text-muted);max-height:76vh;overflow-y:auto;">Loading live breakdown...</div>
    </div>`;
    m.classList.add('open');

    try {
      const r = await fetch('/api/method/family_erp.api.portal.predict_monthly_expense?months=6', { credentials: 'same-origin' });
      const j = await r.json();
      _lastPrediction = j.message || null;
      _renderPredictLogicBody(_lastPrediction);
    } catch (_) {
      const body = document.getElementById('cf-predict-logic-body');
      if (body) body.innerHTML = 'Failed to load breakdown.';
    }
  };

  window.togglePredictExclusionUI = async function (kind, refId, excluded) {
    try {
      const r = await fetch('/api/method/family_erp.api.portal.toggle_predict_exclusion', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ kind, ref_id: refId, excluded: excluded ? 1 : 0 }),
      });
      const j = await r.json();
      if (!r.ok || j.exc || !j.message) { toast('Failed to update exclusion', 'error'); return; }
      _lastPrediction = j.message;
      _renderPredictLogicBody(_lastPrediction);
    } catch (_) {
      toast('Network error updating exclusion', 'error');
    }
  };

  window.resetPredictExclusionsUI = async function () {
    try {
      const r = await fetch('/api/method/family_erp.api.portal.toggle_predict_exclusion', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ kind: 'account', ref_id: '', reset: 1 }),
      });
      const j = await r.json();
      if (r.ok && j.message) {
        _lastPrediction = j.message;
        _renderPredictLogicBody(_lastPrediction);
        toast('All exclusions reset', 'info');
      }
    } catch (_) {}
  };

  // Expose _openPredictCats on window for inline ontoggle handlers
  window._openPredictCats = _openPredictCats;

  window.applyPredictedExpenseFromModal = function (targetInputId, reloadFnName, val) {
    if (window.clearManualMonthlyExpense) window.clearManualMonthlyExpense(targetInputId);
    const inp = document.getElementById(targetInputId);
    if (inp) inp.value = String(Math.round(Number(val || 0)));
    const m = document.getElementById('cf-predict-logic-modal');
    if (m) m.classList.remove('open');
    toast(`Applied monthly expense: ${inr(val)}`, 'success');
    if (reloadFnName && typeof window[reloadFnName] === 'function') window[reloadFnName]();
  };

  window.autoPredictMonthlyExpense = async function (targetInputId, hintElId, reloadFnName) {
    const inp = document.getElementById(targetInputId);
    const hint = document.getElementById(hintElId);
    if (hint) hint.textContent = 'Analyzing past completed months...';
    try {
      const r = await fetch('/api/method/family_erp.api.portal.predict_monthly_expense?months=6', { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok || !m.months_analyzed) {
        if (hint) hint.textContent = 'Not enough completed expense months yet to predict.';
        return;
      }
      _lastPrediction = m;
      window._lastPrediction = m;
      if (window.clearManualMonthlyExpense) window.clearManualMonthlyExpense(targetInputId);
      if (inp) inp.value = String(Math.round(m.recommended || 0));
      if (hint) {
        hint.innerHTML = `Predicted <strong>${esc(inr(m.recommended))}/mo</strong> &middot; <button type="button" class="acct-link-btn" style="font-size:0.72rem;" onclick="openPredictLogicModal('${escJs(targetInputId)}','${escJs(reloadFnName || '')}')">How it&rsquo;s calculated</button>`;
      }
      toast(`Predicted monthly expense: ${inr(m.recommended)}`, 'success');
      if (reloadFnName && typeof window[reloadFnName] === 'function') window[reloadFnName]();
    } catch (_) {
      if (hint) hint.textContent = 'Failed to predict monthly expense.';
    }
  };

  window.loadCashflowForecast = async function (days, btn) {
    if (days) _cfDays = days;
    if (btn) {
      document.querySelectorAll('#cf-horizon-pills .pill-btn').forEach((b) => b.classList.toggle('active', b === btn));
    }
    const strip = document.getElementById('cf-summary-strip');
    const chartWrap = document.getElementById('cf-chart-wrap');
    const evWrap = document.getElementById('cf-events-wrap');
    const mExpInp = document.getElementById('cf-monthly-expense');
    let mExp = Number((mExpInp || {}).value || 0);
    if (!evWrap) return;
    evWrap.innerHTML = 'Loading forecast...';
    if (!_cfAutoPredicted && mExpInp) {
      const savedManual = window.getManualMonthlyExpense ? window.getManualMonthlyExpense('cf-monthly-expense') : null;
      if (savedManual !== null) {
        _cfAutoPredicted = true;
        mExpInp.dataset.manual = '1';
        mExpInp.value = savedManual;
        mExp = Number(savedManual || 0);
      } else if (!mExpInp.dataset.manual && mExp === 0) {
        _cfAutoPredicted = true;
        try {
          let pm = window._lastPrediction;
          if (!pm || !pm.ok) {
            const pr = await fetch('/api/method/family_erp.api.portal.predict_monthly_expense?months=6', { credentials: 'same-origin' });
            const pj = await pr.json();
            pm = pj.message || {};
          }
          if (pm.ok && pm.months_analyzed && Number(pm.recommended || 0) > 0) {
            _lastPrediction = pm;
            window._lastPrediction = pm;
            mExp = Math.round(Number(pm.recommended));
            mExpInp.value = String(mExp);
            const hint = document.getElementById('cf-predict-hint');
            if (hint) {
              hint.innerHTML = `Auto-predicted <strong>${esc(inr(mExp))}/mo</strong> &middot; <button type="button" class="acct-link-btn" style="font-size:0.72rem;" onclick="openPredictLogicModal('cf-monthly-expense','loadCashflowForecast')">How it&rsquo;s calculated</button>`;
            }
          }
        } catch (_) {}
      }
    }
    try {
      const r = await fetch(`/api/method/family_erp.api.portal.get_cashflow_forecast?days=${_cfDays}&monthly_expense=${encodeURIComponent(mExp)}`, { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) { evWrap.innerHTML = 'Could not load forecast.'; return; }
      const minCls = m.min_balance < 0 ? ' is-danger' : '';
      if (strip) {
        strip.innerHTML = `
          <div class="aging-tile"><span>Liquid Cash Today</span><strong>${esc(inr(m.starting_balance))}</strong></div>
          <div class="aging-tile"><span>Projected In (${_cfDays}d)</span><strong style="color:var(--success-text);">+${esc(inr(m.total_inflows))}</strong></div>
          <div class="aging-tile"><span>Projected Out (${_cfDays}d)</span><strong style="color:var(--danger-text);">−${esc(inr(m.total_outflows))}</strong></div>
          <div class="aging-tile${minCls}"><span>Lowest (${esc(m.min_balance_date)})</span><strong>${esc(inr(m.min_balance))}</strong></div>
          <div class="aging-tile"><span>Ending (${_cfDays}d)</span><strong>${esc(inr(m.ending_balance))}</strong></div>`;
      }
      // Shared formatting helpers matching Long-Term Fund Flow timeline
      const fmtD = (iso) => {
        if (typeof window.fmtDate === 'function') return window.fmtDate(iso);
        const p = String(iso || '').slice(0, 10).split('-');
        return p.length === 3 ? `${p[2]} ${p[1]} ${p[0]}` : String(iso || '');
      };
      const srcBadge = (s) => {
        if (s === 'Opening') return '<span class="tx-badge">Opening</span>';
        if (s === 'Scheduled' || s === 'Planned') return `<span class="tx-badge status-pill-warning">${esc(s)}</span>`;
        if (s === 'Recurring') return '<span class="tx-badge status-pill-ok">Recurring</span>';
        if (s === 'Lease') return '<span class="tx-badge badge-prop-type">Lease</span>';
        return `<span class="tx-badge status-pill-over">${esc(s || 'Budget')}</span>`;
      };

      // SVG projected balance curve (matching Long-Term style)
      const series = m.series || [];
      if (chartWrap && series.length > 1) {
        const W = 760, H = 220, padL = 68, padR = 16, padT = 16, padB = 34;
        const plotW = W - padL - padR, plotH = H - padT - padB;
        const vals = series.map((s) => Number(s.balance || 0));
        let minV = Math.min(...vals, 0), maxV = Math.max(...vals, 1);
        if (maxV - minV < 1) { maxV += 1000; }
        const xOf = (i) => padL + (i / (series.length - 1)) * plotW;
        const yOf = (v) => padT + plotH - ((v - minV) / (maxV - minV)) * plotH;
        const pts = series.map((s, i) => `${xOf(i).toFixed(1)},${yOf(s.balance).toFixed(1)}`).join(' ');
        const areaPts = `${padL},${(padT + plotH).toFixed(1)} ${pts} ${(padL + plotW).toFixed(1)},${(padT + plotH).toFixed(1)}`;
        let grid = '';
        for (let g = 0; g <= 4; g++) {
          const gv = minV + ((maxV - minV) * g) / 4;
          const gy = yOf(gv);
          grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W - padR}" y2="${gy.toFixed(1)}" stroke="var(--border-color)" stroke-dasharray="3,3"/>
            <text x="${padL - 8}" y="${(gy + 3).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">₹${(Math.abs(gv) >= 100000 ? (gv / 100000).toFixed(1) + 'L' : (gv / 1000).toFixed(0) + 'k')}</text>`;
        }
        const zeroLine = minV < 0 && maxV > 0 ? `<line x1="${padL}" y1="${yOf(0).toFixed(1)}" x2="${W - padR}" y2="${yOf(0).toFixed(1)}" stroke="#dc2626" stroke-width="1" stroke-dasharray="4,2"/>` : '';
        const xTicks = [0, Math.floor((series.length - 1) / 3), Math.floor(((series.length - 1) * 2) / 3), series.length - 1];
        const xLabels = xTicks.map((idx) => `<text x="${xOf(idx).toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${esc(fmtD(series[idx].date))}</text>`).join('');
        const openDot = `<circle cx="${xOf(0).toFixed(1)}" cy="${yOf(series[0].balance).toFixed(1)}" r="4" fill="#d97706" stroke="#fff" stroke-width="1.2"/>`;
        chartWrap.innerHTML = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;max-height:240px;height:auto;display:block;">
          ${grid}${zeroLine}
          <polygon points="${areaPts}" fill="var(--primary)" opacity="0.1"/>
          <polyline fill="none" stroke="var(--primary)" stroke-width="2.2" points="${pts}"/>
          ${openDot}
          ${xLabels}
        </svg>`;
      }

      const events = m.events || [];
      if (typeof window.renderCashflowCalendarGrid === 'function') {
        window.renderCashflowCalendarGrid(events);
      }

      const badgeEl = document.getElementById('cf-horizon-badge');
      const startIso = series.length ? series[0].date : '';
      const endIso = series.length ? series[series.length - 1].date : '';
      if (badgeEl && startIso && endIso) badgeEl.textContent = `${fmtD(startIso)} – ${fmtD(endIso)}`;

      // Build unified timeline rows with Opening Balance + running Balance
      const timeline = [
        { date: startIso, description: 'Current Liquid Balance (Bank & Cash)', source: 'Opening', net_impact: Number(m.starting_balance || 0), balance: Number(m.starting_balance || 0) },
      ];
      let running = Number(m.starting_balance || 0);
      events.forEach((e) => {
        const imp = Number(e.amount || 0);
        running = Math.round((running + imp) * 100) / 100;
        timeline.push({ date: e.date, description: e.title, source: e.source, net_impact: imp, balance: running });
      });

      const tableHtml = `<div class="acct-stmt-table-wrap"><table class="statement-table">
        <thead><tr><th>Date</th><th>Description</th><th>Source</th><th class="num">Impact</th><th class="num">Balance</th></tr></thead>
        <tbody>${timeline.map((row) => {
          const imp = Number(row.net_impact || 0);
          const bal = Number(row.balance || 0);
          const impColor = imp >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
          const balColor = bal < 0 ? 'var(--danger-text)' : 'var(--text-main)';
          return `<tr>
            <td style="white-space:nowrap;">${esc(fmtD(row.date))}</td>
            <td>${esc(row.description)}</td>
            <td>${srcBadge(row.source)}</td>
            <td class="num" style="color:${impColor};font-weight:600;">${imp >= 0 ? '+' : '−'}${esc(inr(Math.abs(imp)))}</td>
            <td class="num" style="color:${balColor};font-weight:700;">${esc(inr(bal))}</td>
          </tr>`;
        }).join('')}</tbody></table></div>`;

      const cardsHtml = `<div class="acct-stmt-mobile-cards">${timeline.map((row) => {
        const imp = Number(row.net_impact || 0);
        const bal = Number(row.balance || 0);
        return `<div class="acct-row" style="flex-direction:column;align-items:stretch;gap:0.22rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:0.4rem;">
            <span style="font-size:0.74rem;color:var(--text-muted);">${esc(fmtD(row.date))}</span>
            ${srcBadge(row.source)}
          </div>
          <div style="font-weight:600;font-size:0.82rem;">${esc(row.description)}</div>
          <div style="display:flex;justify-content:space-between;font-size:0.78rem;font-variant-numeric:tabular-nums;">
            <span style="color:${imp >= 0 ? 'var(--success-text)' : 'var(--danger-text)'};font-weight:600;">${imp >= 0 ? '+' : '−'}${esc(inr(Math.abs(imp)))}</span>
            <strong style="color:${bal < 0 ? 'var(--danger-text)' : 'var(--text-main)'};">Bal: ${esc(inr(bal))}</strong>
          </div>
        </div>`;
      }).join('')}</div>`;

      evWrap.innerHTML = tableHtml + cardsHtml;
    } catch (_) {
      evWrap.innerHTML = 'Error loading cash flow forecast.';
    }
  };

  // ---------- 4. Normalized Merchants & Recurring Price-Hike Detector ----------
  let _merchantCache = [];
  window.loadMerchantInsights = async function (months, btn) {
    if (btn) {
      document.querySelectorAll('#merchant-months-pills .pill-btn').forEach((b) => b.classList.toggle('active', b === btn));
    }
    const mCount = months || 6;
    const hikesEl = document.getElementById('merchant-hikes-list');
    const tblEl = document.getElementById('merchant-table-wrap');
    if (hikesEl) hikesEl.innerHTML = 'Scanning for price hikes...';
    if (tblEl) tblEl.innerHTML = 'Aggregating merchants...';
    try {
      const r = await fetch(`/api/method/family_erp.api.portal.get_merchant_insights?months=${mCount}`, { credentials: 'same-origin' });
      const j = await r.json();
      const msg = j.message || {};
      _merchantCache = msg.top_merchants || [];
      const hikes = msg.price_hikes || [];
      if (hikesEl) {
        hikesEl.innerHTML = hikes.length
          ? `<div style="display:grid;gap:0.4rem;">${hikes.map((h) => `<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.4rem;padding:0.45rem 0.65rem;border:1px solid rgba(245,158,11,0.4);background:var(--warning-bg);color:var(--warning-text);border-radius:8px;font-size:0.78rem;">
              <div><strong>${esc(h.merchant)}</strong> <span style="opacity:0.85;">(${h.count} bills · last ${esc(h.latest_date)})</span></div>
              <div>${esc(inr(h.prev_avg))} avg &rarr; <strong>${esc(inr(h.latest_amount))}</strong> <strong>(+${h.pct_change}%)</strong></div>
            </div>`).join('')}</div>`
          : '<div style="color:var(--text-muted);">No recurring price hikes (&ge;10% and &ge;&#8377;50) detected in this window.</div>';
      }
      renderMerchantTable();
    } catch (_) {
      if (tblEl) tblEl.innerHTML = 'Error loading merchant insights.';
    }
  };

  window.renderMerchantTable = function () {
    const tblEl = document.getElementById('merchant-table-wrap');
    if (!tblEl) return;
    const q = ((document.getElementById('merchant-filter-input') || {}).value || '').trim().toLowerCase();
    const list = q ? _merchantCache.filter((m) => m.merchant.toLowerCase().includes(q) || (m.last_account || '').toLowerCase().includes(q)) : _merchantCache;
    if (!list.length) {
      tblEl.innerHTML = '<div style="color:var(--text-muted);">No matching merchants.</div>';
      return;
    }
    const maxTot = Math.max(...list.map((m) => Number(m.total || 0)), 1);
    tblEl.innerHTML = `<div class="stmt-rows-table-wrap"><table style="width:100%;font-size:0.78rem;border-collapse:collapse;">
      <thead><tr style="border-bottom:1px solid var(--border-color);"><th align="left" style="padding:0.32rem;">Merchant</th><th align="left" style="padding:0.32rem;">Last Account</th><th align="right" style="padding:0.32rem;">Txns</th><th align="right" style="padding:0.32rem;">Avg</th><th align="right" style="padding:0.32rem;">Total</th></tr></thead>
      <tbody>${list.map((m) => {
        const w = Math.max(4, Math.round((m.total / maxTot) * 100));
        return `<tr style="border-bottom:1px solid var(--border-color);">
          <td style="padding:0.34rem;min-width:170px;"><strong>${esc(m.merchant)}</strong><div class="cat-track" style="height:4px;margin-top:0.2rem;"><div class="cat-fill" style="width:${w}%;"></div></div></td>
          <td style="padding:0.34rem;color:var(--text-muted);">${esc(m.last_account || '-')}</td>
          <td align="right" style="padding:0.34rem;">${m.count}</td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;">${esc(inr(m.avg_amount))}</td>
          <td align="right" style="padding:0.34rem;font-weight:700;font-variant-numeric:tabular-nums;">${esc(inr(m.total))}</td>
        </tr>`;
      }).join('')}</tbody></table></div>
      <div class="stmt-rows-mobile-cards">${list.map((m) => `<div style="border:1px solid var(--border-color);border-radius:8px;padding:0.5rem 0.65rem;display:flex;justify-content:space-between;align-items:center;gap:0.4rem;font-size:0.77rem;">
        <div><strong>${esc(m.merchant)}</strong><div style="font-size:0.7rem;color:var(--text-muted);">${m.count} tx · avg ${esc(inr(m.avg_amount))}</div></div>
        <strong>${esc(inr(m.total))}</strong>
      </div>`).join('')}</div>`;
  };
})();
