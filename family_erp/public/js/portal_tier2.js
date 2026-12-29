/* Tier-2 bundle UI: All-Family Consolidated View, FX Converter, Loan/EMI Amortization & Prepay Simulator, Live MF NAVs, Cash Flow Calendar Grid */
(function () {
  const _core = window.FamilyPortalCore || {};
  const esc = _core.esc || ((s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const escJs = _core.escJs || ((s) => esc(String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r/g, '\\r').replace(/\n/g, '\\n')));
  const inr = _core.inr || ((n) => { const v = Number(n || 0); return (v < 0 ? '-₹' : '₹') + Math.abs(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); });
  const getCsrf = _core.getCsrf || (() => (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || '')));
  const toast = _core.toast || ((msg, type) => { if (typeof window.showToast === 'function') window.showToast(msg, type || 'info'); });
  const _apiUrl = _core.apiUrl || ((u) => {
    if (typeof window.apiUrl === 'function') return window.apiUrl(u);
    const isP = (typeof IS_ADMIN_PREVIEW !== 'undefined' && IS_ADMIN_PREVIEW) || Boolean(window.IS_ADMIN_PREVIEW);
    const c = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? PORTAL_COMPANY : (window.PORTAL_COMPANY || '');
    if (!isP || !c || /[?&]company=/.test(u)) return u;
    return u + (u.includes('?') ? '&' : '?') + 'company=' + encodeURIComponent(c);
  });
  const localIsoDate = (d) => {
    const dt = d || new Date();
    return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
  };

  // ---------- 1. All-Family Consolidated View + FX Rate Converter ----------
  let _fxRates = { USD: 84.5, AED: 23.0, EUR: 91.0, GBP: 107.0, SGD: 63.0, INR: 1.0 };
  let _famConsCache = null;

  window.loadConsolidatedFamily = async function () {
    const strip = document.getElementById('fam-cons-strip');
    const wrap = document.getElementById('fam-cons-table-wrap');
    if (!wrap) return;
    wrap.innerHTML = 'Loading family overview...';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_consolidated_family_overview'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) { wrap.innerHTML = 'Could not load consolidated view.'; return; }
      _famConsCache = m;
      window.renderConsolidatedFamily();
      loadFxRates(0);
    } catch (_) {
      wrap.innerHTML = 'Error loading consolidated family overview.';
    }
  };

  window.renderConsolidatedFamily = function () {
    const strip = document.getElementById('fam-cons-strip');
    const wrap = document.getElementById('fam-cons-table-wrap');
    if (!wrap || !_famConsCache) return;
    const m = _famConsCache;
    const hideNeg = Boolean((document.getElementById('fam-cons-hide-neg') || {}).checked);
    const rows = (m.companies || []).filter((c) => !hideNeg || Number(c.liquid_cash || 0) >= 0);
    const t = { liquid_cash: 0, cc_owed: 0, ledger_nw: 0, holdings_val: 0, combined_nw: 0, fy_rent: 0 };
    rows.forEach((r) => {
      Object.keys(t).forEach((k) => { t[k] += Number(r[k] || 0); });
    });
    if (strip) {
      strip.innerHTML = `
        <div class="aging-tile"><span>Total Liquid Cash</span><strong>${esc(inr(t.liquid_cash))}</strong></div>
        <div class="aging-tile"><span>Total CC Dues</span><strong style="color:${t.cc_owed > 0 ? 'var(--danger-text)' : 'var(--success-text)'};">${esc(inr(t.cc_owed))}</strong></div>
        <div class="aging-tile"><span>Ledger Net Worth</span><strong>${esc(inr(t.ledger_nw))}</strong></div>
        <div class="aging-tile"><span>Manual Holdings</span><strong>${esc(inr(t.holdings_val))}</strong></div>
        <div class="aging-tile"><span>Combined Family NW</span><strong style="color:var(--primary);">${esc(inr(t.combined_nw))}</strong></div>
        <div class="aging-tile"><span>FY Rent Billed</span><strong>${esc(inr(t.fy_rent))}</strong></div>`;
    }
    if (!rows.length) {
      wrap.innerHTML = '<div style="color:var(--text-muted);padding:0.4rem 0;">No companies match the current filter.</div>';
      return;
    }
    wrap.innerHTML = `<div class="stmt-rows-table-wrap"><table style="width:100%;font-size:0.78rem;border-collapse:collapse;">
      <thead><tr style="border-bottom:1px solid var(--border-color);">
        <th align="left" style="padding:0.34rem;">Family Member / Company</th>
        <th align="right" style="padding:0.34rem;">Liquid Cash</th>
        <th align="right" style="padding:0.34rem;">CC Dues</th>
        <th align="right" style="padding:0.34rem;">Combined NW</th>
        <th align="right" style="padding:0.34rem;">Income (${esc(m.month)})</th>
        <th align="right" style="padding:0.34rem;">Expense</th>
        <th align="right" style="padding:0.34rem;">FY Rent</th>
      </tr></thead>
      <tbody>${rows.map((c) => `<tr style="border-bottom:1px solid var(--border-color);">
        <td style="padding:0.34rem;"><strong>${esc(c.company)}</strong>${c.is_primary ? ' <span class="acct-group-badge">Primary</span>' : ''}</td>
        <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;">${esc(inr(c.liquid_cash))}</td>
        <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;color:${c.cc_owed > 0 ? 'var(--danger-text)' : 'var(--text-muted)'};">${esc(inr(c.cc_owed))}</td>
        <td align="right" style="padding:0.34rem;font-weight:700;font-variant-numeric:tabular-nums;">${esc(inr(c.combined_nw))}</td>
        <td align="right" style="padding:0.34rem;color:var(--success-text);font-variant-numeric:tabular-nums;">${esc(inr(c.month_income))}</td>
        <td align="right" style="padding:0.34rem;color:var(--danger-text);font-variant-numeric:tabular-nums;">${esc(inr(c.month_expense))}</td>
        <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;">${esc(inr(c.fy_rent))}</td>
      </tr>`).join('')}</tbody></table></div>
      <div class="stmt-rows-mobile-cards">${rows.map((c) => `<div style="border:1px solid var(--border-color);border-radius:8px;padding:0.55rem 0.65rem;font-size:0.77rem;display:grid;gap:0.2rem;">
        <div style="display:flex;justify-content:space-between;"><strong>${esc(c.company)}</strong><strong>${esc(inr(c.combined_nw))}</strong></div>
        <div style="font-size:0.71rem;color:var(--text-muted);">Cash ${esc(inr(c.liquid_cash))} · CC ${esc(inr(c.cc_owed))} · Rent ${esc(inr(c.fy_rent))}</div>
      </div>`).join('')}</div>`;
  };

  window.exportConsolidatedFamilyCsv = function () {
    if (!_famConsCache || !(_famConsCache.companies || []).length) { toast('Load All Family data first.', 'warning'); return; }
    const hideNeg = Boolean((document.getElementById('fam-cons-hide-neg') || {}).checked);
    const rows = (_famConsCache.companies || []).filter((c) => !hideNeg || Number(c.liquid_cash || 0) >= 0);
    const neutralize = (typeof _core.neutralizeCsvCell === 'function')
      ? _core.neutralizeCsvCell
      : (v) => { const s = v == null ? '' : String(v); return /^[=+\-@\t\r]/.test(s) ? "'" + s : s; };
    const csvCell = (v) => `"${neutralize(v).replace(/"/g, '""')}"`;
    const headers = ['Company', 'Liquid Cash', 'CC Dues', 'Ledger NW', 'Holdings', 'Combined NW', 'Month Income', 'Month Expense', 'FY Rent'];
    const numCell = (v) => {
      const n = Number(v || 0);
      return Number.isFinite(n) ? String(n) : '0';
    };
    const lines = [headers.join(',')].concat(rows.map((c) => [
      csvCell(c.company || ''),
      numCell(c.liquid_cash), numCell(c.cc_owed), numCell(c.ledger_nw), numCell(c.holdings_val),
      numCell(c.combined_nw), numCell(c.month_income), numCell(c.month_expense), numCell(c.fy_rent),
    ].join(',')));
    const blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `all_family_consolidated_${localIsoDate()}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  };

  window.loadFxRates = async function (refresh) {
    const out = document.getElementById('fx-rates-strip');
    try {
      const r = refresh
        ? await fetch(_apiUrl('/api/method/family_erp.api.portal.refresh_fx_rates'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
          credentials: 'same-origin',
        })
        : await fetch(_apiUrl('/api/method/family_erp.api.portal.get_fx_rates'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (m.rates) _fxRates = m.rates;
      if (out) {
        out.innerHTML = ['USD', 'AED', 'EUR', 'GBP', 'SGD'].map((c) => `<span class="acct-group-badge">${c}: <strong>&#8377;${Number(_fxRates[c] || 0).toFixed(2)}</strong></span>`).join(' ') +
          (m.live_error ? ` <span style="color:var(--warning-text);font-size:0.7rem;">(cached)</span>` : '');
      }
      convertFxUI();
    } catch (_) {}
  };

  window.convertFxUI = function () {
    const amt = Number((document.getElementById('fx-amount-input') || {}).value || 0);
    const cur = (document.getElementById('fx-cur-select') || {}).value || 'USD';
    const res = document.getElementById('fx-result-val');
    if (res) res.textContent = inr(amt * Number(_fxRates[cur] || 1));
    const ov = document.getElementById('fx-override-input');
    if (ov && document.activeElement !== ov) ov.placeholder = String(_fxRates[cur] || '');
  };

  window.saveFxOverrideUI = async function () {
    const cur = (document.getElementById('fx-cur-select') || {}).value || 'USD';
    const val = Number((document.getElementById('fx-override-input') || {}).value || 0);
    if (val <= 0) { toast('Enter a valid exchange rate > 0', 'warning'); return; }
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_fx_rate'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ currency: cur, rate: val }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to save rate override', 'error'); return; }
      _fxRates[cur] = val;
      const ov = document.getElementById('fx-override-input');
      if (ov) ov.value = '';
      toast(`Saved ${cur} = ₹${val.toFixed(2)}`, 'success');
      loadFxRates(0);
    } catch (_) {
      toast('Network error saving FX override', 'error');
    }
  };

  // ---------- 1b. Cash Flow Mode Switcher (Short-Term vs Long-Term Runway) ----------
  window.switchCashflowMode = function (mode, btn) {
    const isLong = mode === 'long';
    const sPanel = document.getElementById('cf-short-panel');
    const lPanel = document.getElementById('cf-long-panel');
    if (sPanel) sPanel.style.display = isLong ? 'none' : 'block';
    if (lPanel) lPanel.style.display = isLong ? 'block' : 'none';
    document.querySelectorAll('#cf-mode-pills .pill-btn').forEach((b) => {
      b.classList.toggle('active', b === btn || (!btn && b.dataset.mode === mode));
    });
    if (isLong) {
      if (typeof loadFundFlow === 'function' && (typeof fundFlowLoadedOnce === 'undefined' || !fundFlowLoadedOnce)) {
        loadFundFlow();
      }
    } else if (typeof window.loadCashflowForecast === 'function') {
      window.loadCashflowForecast();
    }
  };

  // ---------- 1c. Live AMFI Mutual Fund Scheme Search Picker ----------
  let _mfSearchTimer = null;
  window.debouncedMfSchemeSearch = function (val) {
    clearTimeout(_mfSearchTimer);
    const box = document.getElementById('hd-mf-results');
    if (!box) return;
    const q = String(val || '').trim();
    if (q.length < 3) { box.style.display = 'none'; box.innerHTML = ''; return; }
    _mfSearchTimer = setTimeout(async () => {
      box.style.display = 'block';
      box.innerHTML = '<div style="padding:0.35rem 0.5rem;font-size:0.74rem;color:var(--text-muted);">Searching AMFI...</div>';
      try {
        const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.search_mf_schemes?query=${encodeURIComponent(q)}`), { credentials: 'same-origin' });
        const j = await r.json();
        const msg = j.message || {};
        const items = msg.results || [];
        if (!items.length) {
          box.innerHTML = `<div style="padding:0.35rem 0.5rem;font-size:0.74rem;color:var(--text-muted);">${esc(msg.message || 'No matching schemes')}</div>`;
          return;
        }
        box.innerHTML = items.map((it) => `<div class="stmt-acct-combo-item" style="cursor:pointer;" onmousedown="pickMfScheme('${escJs(it.scheme_code)}', '${escJs(it.scheme_name || '')}')"><strong>${esc(it.scheme_code)}</strong> — ${esc(it.scheme_name)}</div>`).join('');
      } catch (_) {
        box.innerHTML = '<div style="padding:0.35rem 0.5rem;font-size:0.74rem;color:var(--danger-text);">Search failed.</div>';
      }
    }, 320);
  };

  window.pickMfScheme = function (code, name) {
    const codeEl = document.getElementById('hd-scheme');
    const nameEl = document.getElementById('hd-name');
    const box = document.getElementById('hd-mf-results');
    const sEl = document.getElementById('hd-mf-search');
    if (codeEl) codeEl.value = code;
    if (nameEl && !nameEl.value.trim()) nameEl.value = name.slice(0, 80);
    if (sEl) sEl.value = `${code} — ${name}`;
    if (box) box.style.display = 'none';
  };

  // ---------- 2. Loan / EMI Amortization & Prepayment Tracker ----------
  let _loansCache = [];
  let _loanLiabAcctsCache = [];
  let _loanRecurringRulesCache = [];
  window.loadLoansTab = async function () {
    const strip = document.getElementById('loans-summary-strip');
    const wrap = document.getElementById('loans-list-wrap');
    if (!wrap) return;
    wrap.innerHTML = 'Loading loans...';
    try {
      const url = typeof window.apiUrl === 'function' ? window.apiUrl('get_loans') : '/api/method/family_erp.api.portal.get_loans';
      const r = await fetch(url, { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      _loansCache = m.loans || [];
      _loanLiabAcctsCache = m.liability_accounts || [];
      _loanRecurringRulesCache = m.recurring_rules || [];
      if (strip) {
        strip.innerHTML = `
          <div class="aging-tile"><span>Total Outstanding</span><strong>${esc(inr(m.total_balance))}</strong></div>
          <div class="aging-tile"><span>Total Monthly EMI</span><strong>${esc(inr(m.total_monthly_emi))}</strong></div>
          <div class="aging-tile"><span>Est. Annual 24(b) Interest</span><strong>${esc(inr(m.est_annual_24b_interest))}</strong></div>`;
      }
      const canW = Boolean(m.can_write);
      if (!_loansCache.length) {
        wrap.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">No loans tracked yet. Click <strong>+ Add Loan</strong> to track EMIs, Principal vs Interest split, and prepayment savings.</div>';
        return;
      }
      wrap.innerHTML = `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:0.75rem;">${_loansCache.map((l) => {
        const tot = l.next_principal + l.next_interest;
        const pPct = tot > 0 ? Math.round((l.next_principal / tot) * 100) : 50;
        const hasAcct = Boolean(l.liability_account);
        const liveBadge = l.has_live_balance ? '<span class="status-pill-ok" style="font-size:0.65rem;padding:0.08rem 0.35rem;border-radius:999px;font-weight:700;">Live</span>' : '';
        const autoBadge = l.is_auto ? '<span class="badge-prop-type" style="font-size:0.64rem;padding:0.08rem 0.35rem;border-radius:999px;">Auto</span>' : '';
        const rateSuffix = l.rate_source === 'stmt_official' ? ' (SBI stmt)' : (l.rate_from_stmt ? ' (stmt)' : '');
        const rateTxt = l.annual_rate > 0 ? `${l.annual_rate}% p.a.${rateSuffix}` : 'Rate not set';
        const moTxt = l.months_left > 0 ? ` · ${l.months_left} mo left` : '';
        const emiSub = l.next_emi_date ? ` · Next EMI: ${esc(l.next_emi_date)}` : '';
        const intLine = (l.last_interest_amount > 0 || l.fy_interest_paid > 0)
          ? `<div style="display:flex;justify-content:space-between;font-size:0.72rem;color:var(--text-muted);">
              <span>${l.last_interest_amount > 0 ? `Last Int: <strong style="color:var(--warning-text);">${esc(inr(l.last_interest_amount))}</strong> (${esc(l.last_interest_date)})` : ''}</span>
              <span>${l.fy_interest_paid > 0 ? `FY Int: <strong>${esc(inr(l.fy_interest_paid))}</strong>` : ''}</span>
            </div>`
          : '';
        const rcLatest = Array.isArray(l.stmt_rate_changes) && l.stmt_rate_changes.length ? l.stmt_rate_changes[0] : null;
        const stmtLine = l.stmt_as_on_date
          ? `<div style="font-size:0.7rem;color:var(--text-muted);background:var(--bg-hover);border-radius:6px;padding:0.35rem 0.5rem;display:grid;gap:0.15rem;">
              <div style="display:flex;justify-content:space-between;gap:0.4rem;flex-wrap:wrap;">
                <span>Bank Bal (${esc(l.stmt_as_on_date)}): <strong>${esc(inr(l.stmt_outstanding))}</strong></span>
                <span style="color:${Math.abs(Number(l.stmt_gl_diff || 0)) > 1 ? 'var(--warning-text)' : 'var(--success-text)'};">Diff: ${esc(inr(l.stmt_gl_diff))}</span>
              </div>
              <div style="display:flex;justify-content:space-between;gap:0.4rem;flex-wrap:wrap;">
                <span>Bank EMI: <strong>${esc(inr(l.stmt_bank_emi))}</strong> · Sanctioned: ${esc(inr(l.stmt_sanctioned_amount))}</span>
                <span>Tenure: ${esc(l.stmt_remaining_tenure)}/${esc(l.stmt_loan_term_months)} mo</span>
              </div>
              ${rcLatest ? `<div>Latest rate change: ${esc(rcLatest.from_rate)}% → <strong>${esc(rcLatest.to_rate)}%</strong> (${esc(rcLatest.date)})</div>` : ''}
            </div>`
          : '';
        const cardClick = hasAcct ? `role="button" tabindex="0" onclick="openBankAccount('${escJs(l.liability_account)}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openBankAccount('${escJs(l.liability_account)}');}"` : '';
        const actionId = l.is_auto ? (l.auto_key || l.liability_account) : l.id;
        return `<div class="acct-row${hasAcct ? ' acct-row-clickable' : ''}" ${cardClick} style="flex-direction:column;align-items:stretch;gap:0.45rem;padding:0.85rem;">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.4rem;">
            <div>
              <strong>${esc(l.name)}</strong> <span class="acct-group-badge">${esc(l.loan_type)}</span> ${liveBadge} ${autoBadge}
              <div style="font-size:0.72rem;color:var(--text-muted);">${esc(l.lender || 'Ledger Loan')} · ${rateTxt}${moTxt}${emiSub}</div>
            </div>
            <strong style="font-variant-numeric:tabular-nums;">${esc(inr(l.principal))}</strong>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:0.75rem;">
            <span>EMI: <strong>${l.emi > 0 ? `${esc(inr(l.emi))}/mo` : 'Not linked'}</strong></span>
            <span style="color:var(--text-muted);">${l.total_interest_left > 0 ? `Total Int Left: ${esc(inr(l.total_interest_left))}` : (l.recurring_rule_name ? esc(l.recurring_rule_name) : '')}</span>
          </div>
          ${intLine}
          ${stmtLine}
          ${tot > 0 ? `<div>
            <div style="display:flex;justify-content:space-between;font-size:0.69rem;color:var(--text-muted);margin-bottom:0.15rem;">
              <span>Next Principal: ${esc(inr(l.next_principal))} (${pPct}%)</span>
              <span>Interest: ${esc(inr(l.next_interest))} (${100 - pPct}%)</span>
            </div>
            <div style="display:flex;height:7px;border-radius:999px;overflow:hidden;background:var(--bg-hover);">
              <div style="width:${pPct}%;background:#10b981;"></div>
              <div style="width:${100 - pPct}%;background:#f59e0b;"></div>
            </div>
          </div>` : ''}
          <div style="display:flex;gap:0.35rem;flex-wrap:wrap;justify-content:flex-end;margin-top:0.15rem;">
            ${l.recurring_rule ? `<button type="button" class="btn btn-outline" style="padding:0.16rem 0.5rem;font-size:0.72rem;" onclick="event.stopPropagation(); showTab('automation'); if(typeof switchAutomationTab==='function') switchAutomationTab('recurring');">EMI Rule</button>` : ''}
            ${!l.is_auto ? `<button type="button" class="btn btn-primary" style="padding:0.16rem 0.5rem;font-size:0.72rem;" onclick="event.stopPropagation(); openLoanPrepayModal('${escJs(l.id)}')">What-if Prepay</button>` : ''}
            ${canW ? `<button type="button" class="btn ${l.is_auto ? 'btn-primary' : 'btn-outline'}" style="padding:0.16rem 0.5rem;font-size:0.72rem;" onclick="event.stopPropagation(); openLoanModal('${escJs(actionId)}')">${l.is_auto ? 'Configure' : 'Edit'}</button>
            ${!l.is_auto ? `<button type="button" class="btn btn-danger-outline" style="padding:0.16rem 0.45rem;font-size:0.72rem;" onclick="event.stopPropagation(); deleteLoanUI('${escJs(l.id)}')">Del</button>` : ''}` : ''}
          </div>
        </div>`;
      }).join('')}</div>`;
    } catch (_) {
      wrap.innerHTML = 'Error loading loans.';
    }
  };

  window.openLoanModal = function (lid) {
    const ex = lid ? _loansCache.find((x) => x.id === lid || x.auto_key === lid) : null;
    let m = document.getElementById('loan-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'loan-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    const types = ['Home Loan', 'Car Loan', 'Personal Loan', 'Education Loan', 'Gold Loan', 'Other'];
    m.innerHTML = `<div class="modal-dialog" style="max-width:440px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">${ex ? 'Edit Loan' : 'Add Loan'}</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('loan-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="submitLoanForm(event, '${escJs(ex ? ex.id : '')}')">
        <div class="form-field"><label>Loan Name</label><input id="ln-name" class="form-control" required value="${esc(ex ? ex.name : '')}" placeholder="e.g. HDFC Home Loan"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Type</label><select id="ln-type" class="form-control">${types.map((t) => `<option value="${t}"${ex && ex.loan_type === t ? ' selected' : ''}>${t}</option>`).join('')}</select></div>
          <div class="form-field"><label>Lender</label><input id="ln-lender" class="form-control" value="${esc(ex ? ex.lender : '')}" placeholder="e.g. HDFC Bank"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Outstanding Principal (&#8377;)</label><input id="ln-prin" type="number" step="0.01" min="1" class="form-control" required value="${ex ? ex.principal : ''}"></div>
          <div class="form-field"><label>Annual Rate (%)</label><input id="ln-rate" type="number" step="0.01" min="0" class="form-control" required value="${ex ? ex.annual_rate : '8.5'}"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Remaining Months</label><input id="ln-months" type="number" min="1" max="480" class="form-control" required value="${ex ? ex.remaining_months : '120'}"></div>
          <div class="form-field"><label>EMI Override (optional &#8377;)</label><input id="ln-emi" type="number" step="0.01" min="0" class="form-control" value="${ex && ex.emi ? ex.emi : ''}" placeholder="Auto-calc"></div>
        </div>
        <div class="form-field"><label>Linked Loan Account (optional — live balance)</label><select id="ln-acct" class="form-control"><option value="">None (manual principal)</option>${_loanLiabAcctsCache.map((a) => `<option value="${esc(a.name)}"${ex && ex.liability_account === a.name ? ' selected' : ''}>${esc(a.account_name)}</option>`).join('')}</select></div>
        <div class="form-field"><label>Linked EMI Recurring Rule (optional)</label><select id="ln-rec" class="form-control"><option value="">None</option>${_loanRecurringRulesCache.map((rr) => `<option value="${esc(rr.name)}"${ex && ex.recurring_rule === rr.name ? ' selected' : ''}>${esc(rr.rule_name)} (${esc(inr(rr.amount))})</option>`).join('')}</select></div>
        <div style="display:flex;justify-content:flex-end;gap:0.5rem;margin-top:0.85rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('loan-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save</button>
        </div>
      </form>
    </div>`;
    m.classList.add('open');
  };

  window.submitLoanForm = async function (ev, id) {
    ev.preventDefault();
    const submitBtn = ev.target && ev.target.querySelector ? ev.target.querySelector('button[type="submit"]') : null;
    const payload = {
      id: id || '',
      name: document.getElementById('ln-name').value,
      loan_type: document.getElementById('ln-type').value,
      lender: document.getElementById('ln-lender').value,
      principal: document.getElementById('ln-prin').value,
      annual_rate: document.getElementById('ln-rate').value,
      remaining_months: document.getElementById('ln-months').value,
      emi: document.getElementById('ln-emi').value || 0,
      liability_account: (document.getElementById('ln-acct') || {}).value || '',
      recurring_rule: (document.getElementById('ln-rec') || {}).value || '',
    };
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_loan'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ loan_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) {
        document.getElementById('loan-modal').classList.remove('open');
        toast('Loan saved', 'success');
        loadLoansTab();
      } else {
        toast('Failed to save loan', 'error');
      }
    } catch (_) {
      toast('Network error saving loan', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  window.deleteLoanUI = async function (lid) {
    if (!(await portalConfirm('Delete this loan?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.delete_loan'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ loan_id: lid }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Loan deleted', 'success'); loadLoansTab(); }
      else toast('Failed to delete loan', 'error');
    } catch (_) {
      toast('Network error deleting loan', 'error');
    }
  };

  window.openLoanPrepayModal = function (lid) {
    const ln = _loansCache.find((x) => x.id === lid);
    if (!ln) return;
    let m = document.getElementById('loan-prepay-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'loan-prepay-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:420px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Prepayment Simulator</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('loan-prepay-modal').classList.remove('open')">&times;</button></div>
      <div style="font-size:0.8rem;color:var(--text-muted);margin-bottom:0.6rem;"><strong>${esc(ln.name)}</strong> · Bal ${esc(inr(ln.principal))} @ ${ln.annual_rate}%</div>
      <div style="display:flex;gap:0.45rem;align-items:center;">
        <input type="number" id="prepay-amt-input" class="form-control" step="1000" min="1000" value="100000">
        <button type="button" class="btn btn-primary" style="white-space:nowrap;" onclick="runPrepaySim('${escJs(lid)}')">Simulate</button>
      </div>
      <div id="prepay-sim-result" style="margin-top:0.8rem;font-size:0.82rem;color:var(--text-muted);">Click Simulate to see interest saved &amp; tenure cut.</div>
    </div>`;
    m.classList.add('open');
    window.runPrepaySim(lid);
  };

  window.runPrepaySim = async function (lid) {
    const amt = Number((document.getElementById('prepay-amt-input') || {}).value || 0);
    const out = document.getElementById('prepay-sim-result');
    if (!out || !(amt > 0)) return;
    try {
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.simulate_loan_prepayment?loan_id=${encodeURIComponent(lid)}&prepay_amount=${amt}`), { credentials: 'same-origin' });
      const j = await r.json();
      const s = j.message || {};
      if (!r.ok || j.exc || !s.ok) { out.textContent = 'Could not simulate prepayment.'; return; }
      out.innerHTML = `<div class="aging-strip" style="margin-bottom:0;">
        <div class="aging-tile"><span>Interest Saved</span><strong style="color:var(--success-text);">${esc(inr(s.interest_saved))}</strong></div>
        <div class="aging-tile"><span>Months Cut</span><strong style="color:var(--primary);">${s.months_saved} mo</strong></div>
        <div class="aging-tile"><span>New Tenure</span><strong>${s.new_months} mo (was ${s.base_months})</strong></div>
      </div>`;
    } catch (_) {
      out.textContent = 'Network error simulating prepayment.';
    }
  };

  // ---------- 3. Live Mutual Fund NAV Refresh ----------
  window.refreshMfNavsUI = async function () {
    toast('Fetching live NAVs from AMFI...', 'info');
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.refresh_mf_navs'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
      });
      const j = await r.json();
      const m = j.message || {};
      if (m.ok) {
        toast(`Updated ${m.updated} Mutual Fund holding(s)` + ((m.errors || []).length ? ` (${m.errors.length} failed)` : ''), m.updated > 0 ? 'success' : 'info');
        if (typeof window.loadManualHoldings === 'function') window.loadManualHoldings();
      } else {
        toast('Failed to refresh NAVs', 'error');
      }
    } catch (_) {
      toast('Network error contacting AMFI', 'error');
    }
  };

  // ---------- 4. Cash Flow Monthly Calendar Grid ----------
  let _cfCalEvents = [];
  let _cfCalCursor = new Date();
  _cfCalCursor.setDate(1);

  window.renderCashflowCalendarGrid = function (events, shiftMonth) {
    const wrap = document.getElementById('cf-calendar-wrap');
    if (!wrap) return;
    if (Array.isArray(events)) _cfCalEvents = events;
    if (shiftMonth) {
      _cfCalCursor = new Date(_cfCalCursor.getFullYear(), _cfCalCursor.getMonth() + shiftMonth, 1);
    }
    const yr = _cfCalCursor.getFullYear();
    const mo = _cfCalCursor.getMonth();
    const monthLabel = _cfCalCursor.toLocaleString('en-IN', { month: 'long', year: 'numeric' });
    const firstDow = new Date(yr, mo, 1).getDay();
    const daysInMo = new Date(yr, mo + 1, 0).getDate();
    const byDay = {};
    _cfCalEvents.forEach((ev) => {
      if (!ev.date) return;
      const prefix = `${yr}-${String(mo + 1).padStart(2, '0')}-`;
      if (ev.date.startsWith(prefix)) {
        const d = parseInt(ev.date.slice(8, 10), 10);
        (byDay[d] = byDay[d] || []).push(ev);
      }
    });

    const dows = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].map((d) => `<div style="font-size:0.68rem;font-weight:700;color:var(--text-muted);text-align:center;padding:0.2rem 0;">${d}</div>`).join('');
    let cells = '';
    for (let i = 0; i < firstDow; i++) cells += `<div style="min-height:58px;border:1px solid var(--border-subtle);border-radius:6px;opacity:0.35;"></div>`;
    for (let d = 1; d <= daysInMo; d++) {
      const evs = byDay[d] || [];
      const pills = evs.slice(0, 3).map((e) => {
        const isIn = e.amount >= 0;
        const bg = isIn ? 'var(--success-bg)' : 'var(--danger-bg)';
        const col = isIn ? 'var(--success-text)' : 'var(--danger-text)';
        return `<div title="${esc(e.title)} (${esc(e.source)})" style="font-size:0.62rem;padding:0.08rem 0.25rem;border-radius:4px;background:${bg};color:${col};white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px;">${isIn ? '+' : '−'}₹${Math.round(Math.abs(e.amount)).toLocaleString('en-IN')}</div>`;
      }).join('');
      const more = evs.length > 3 ? `<div style="font-size:0.6rem;color:var(--text-muted);">+${evs.length - 3} more</div>` : '';
      cells += `<div style="min-height:58px;border:1px solid var(--border-color);border-radius:6px;padding:0.22rem 0.28rem;background:var(--bg-soft);">
        <div style="font-size:0.7rem;font-weight:600;color:var(--text-muted);">${d}</div>${pills}${more}
      </div>`;
    }

    wrap.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;margin:0.85rem 0 0.45rem;">
      <strong style="font-size:0.88rem;">Cash Flow Calendar — ${esc(monthLabel)}</strong>
      <div style="display:flex;gap:0.3rem;">
        <button type="button" class="btn btn-outline" style="padding:0.15rem 0.5rem;font-size:0.74rem;" onclick="renderCashflowCalendarGrid(null, -1)">&lsaquo;</button>
        <button type="button" class="btn btn-outline" style="padding:0.15rem 0.5rem;font-size:0.74rem;" onclick="renderCashflowCalendarGrid(null, 1)">&rsaquo;</button>
      </div>
    </div>
    <div style="display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:0.28rem;">${dows}${cells}</div>`;
  };
})();
