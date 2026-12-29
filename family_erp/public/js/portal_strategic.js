/* Strategic-batch UI: Indian Tax Readiness Pack + CA Export ZIP, Manual Holdings & Combined Net Worth, Drill-down Breadcrumb Stack & Keyboard Nav */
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

  // ---------- 1. Section-wise Indian Tax Readiness Pack + CA Export ZIP ----------
  window.loadTaxPack = async function (fy) {
    const sel = document.getElementById('tax-pack-fy-select');
    const chosenFy = fy || (sel ? sel.value : '');
    const wrap = document.getElementById('tax-pack-body');
    if (!wrap) return;
    wrap.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">Computing FY tax schedule...</div>';
    try {
      const qs = chosenFy ? `?fy=${encodeURIComponent(chosenFy)}` : '';
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_indian_tax_pack${qs}`), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) { wrap.innerHTML = 'Could not load tax pack.'; return; }
      if (sel && (!sel.options.length || chosenFy === '')) {
        sel.innerHTML = (m.fy_options || []).map((f) => `<option value="${esc(f)}"${f === m.fy ? ' selected' : ''}>${esc(f)}</option>`).join('');
      }
      const r24 = m.rental_24a || {};
      const sectionsHtml = (m.sections || []).map((s) => {
        const capTxt = s.cap > 0 ? `Cap ${inr(s.cap)}` : 'No statutory cap';
        const pct = s.cap > 0 ? Math.min(100, Math.round((s.amount / s.cap) * 100)) : 0;
        const fillCls = s.cap > 0 && s.amount >= s.cap ? 'ok' : (pct >= 60 ? 'warning' : '');
        const itemsHtml = (s.items || []).length
          ? `<details style="margin-top:0.35rem;"><summary style="cursor:pointer;font-size:0.73rem;color:var(--primary);">View ${s.count} matching entr${s.count === 1 ? 'y' : 'ies'}</summary><div style="margin-top:0.3rem;display:grid;gap:0.2rem;font-size:0.73rem;">${s.items.map((it) => `<div style="display:flex;justify-content:space-between;gap:0.4rem;border-bottom:1px solid var(--border-subtle);padding:0.15rem 0;"><span>${esc(it.date)} · <button type="button" class="acct-link-btn" onclick="openRefOrDesk('${escJs(it.voucher)}')">${esc(it.voucher)}</button> · ${esc(it.remark || it.account)}</span><strong>${esc(inr(it.amount))}</strong></div>`).join('')}</div></details>`
          : '<div style="font-size:0.72rem;color:var(--text-muted);margin-top:0.2rem;">No matching entries detected for this FY.</div>';
        return `<div class="acct-row" style="flex-direction:column;align-items:stretch;gap:0.35rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;">
            <div><strong>${esc(s.label)}</strong> <span class="acct-group-badge">${esc(capTxt)}</span></div>
            <div style="font-variant-numeric:tabular-nums;"><strong>${esc(inr(s.amount))}</strong>${s.cap > 0 ? ` <span style="font-size:0.73rem;color:var(--text-muted);">(${esc(inr(s.headroom))} left)</span>` : ''}</div>
          </div>
          ${s.cap > 0 ? `<div class="cat-track"><div class="cat-fill ${fillCls}" style="width:${pct}%;"></div></div>` : ''}
          ${itemsHtml}
        </div>`;
      }).join('');

      wrap.innerHTML = `
        <div class="aging-strip">
          <div class="aging-tile"><span>Total Income (${esc(m.fy)})</span><strong style="color:var(--success-text);">${esc(inr(m.total_income))}</strong></div>
          <div class="aging-tile"><span>Total Expense</span><strong style="color:var(--danger-text);">${esc(inr(m.total_expense))}</strong></div>
          <div class="aging-tile"><span>Net Surplus</span><strong>${esc(inr(m.net_surplus))}</strong></div>
          <div class="aging-tile"><span>Eligible Deductions</span><strong>${esc(inr(m.total_deductions_eligible))}</strong></div>
          <div class="aging-tile"><span>Interest (80TTA)</span><strong>${esc(inr(m.interest_income_80tta))}</strong></div>
        </div>
        <div class="panel-card" style="margin-bottom:0.85rem;padding:0.85rem;">
          <h4 style="margin:0 0 0.5rem;font-size:0.9rem;">House Property / Rental Income u/s 24(a)</h4>
          <div class="aging-strip" style="margin-bottom:0;">
            <div class="aging-tile"><span>Gross Rent</span><strong>${esc(inr(r24.gross_rent))}</strong></div>
            <div class="aging-tile"><span>Less: Municipal Tax</span><strong>${esc(inr(r24.municipal_tax))}</strong></div>
            <div class="aging-tile"><span>NAV</span><strong>${esc(inr(r24.nav))}</strong></div>
            <div class="aging-tile"><span>30% Std Ded (24a)</span><strong>${esc(inr(r24.std_deduction_30pct))}</strong></div>
            <div class="aging-tile"><span>Home Loan Int (24b)</span><strong>${esc(inr(r24.home_loan_interest_24b))}</strong>${r24.est_annual_24b_from_loans > 0 ? `<div style="font-size:0.67rem;color:var(--text-muted);">Loans est: ${esc(inr(r24.est_annual_24b_from_loans))}/yr</div>` : ''}</div>
            <div class="aging-tile"><span>Net Taxable Rent</span><strong>${esc(inr(r24.net_taxable_rent))}</strong></div>
          </div>
        </div>
        <div style="display:grid;gap:0.55rem;">${sectionsHtml}</div>`;
    } catch (_) {
      wrap.innerHTML = 'Error loading tax pack.';
    }
  };

  window.downloadCaExportZipUI = function () {
    const fy = (document.getElementById('tax-pack-fy-select') || {}).value || '';
    const sp = new URLSearchParams();
    if (fy) sp.set('fy', fy);
    const comp = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? PORTAL_COMPANY : (window.PORTAL_COMPANY || '');
    if (comp) sp.set('company', comp);
    const qs = sp.toString();
    window.open(_apiUrl(`/api/method/family_erp.api.portal.download_ca_export_zip${qs ? `?${qs}` : ''}`), '_blank');
  };

  // ---------- 2. Manual Asset / Investment Holdings & Combined Net Worth ----------
  const ASSET_CLASSES = ['Mutual Fund', 'Stocks', 'Fixed Deposit (FD)', 'Gold / SGB', 'PPF / EPF', 'NPS', 'Real Estate', 'Vehicle', 'Other'];
  let _holdingsCache = [];
  let _holdingsMeta = {};
  let _holdingsInstFilter = '';

  function _renderHoldingsView() {
    const strip = document.getElementById('holdings-summary-strip');
    const allocEl = document.getElementById('holdings-alloc-wrap');
    const listEl = document.getElementById('holdings-list-wrap');
    if (!listEl) return;

    const m = _holdingsMeta || {};
    const canW = Boolean(m.can_write);
    const institutions = Array.from(new Set(_holdingsCache.map((h) => String(h.institution || '').trim()).filter(Boolean))).sort();
    if (_holdingsInstFilter && !institutions.includes(_holdingsInstFilter)) _holdingsInstFilter = '';
    const rows = _holdingsInstFilter
      ? _holdingsCache.filter((h) => String(h.institution || '').trim() === _holdingsInstFilter)
      : _holdingsCache;

    const totVal = rows.reduce((s, h) => s + Number(h.current_value || 0), 0);
    let costKnownSum = 0;
    let valKnownSum = 0;
    let costKnownCnt = 0;
    const byClass = {};
    rows.forEach((h) => {
      const v = Number(h.current_value || 0);
      const c = Number(h.cost_basis || 0);
      const cls = h.asset_class || 'Other';
      byClass[cls] = (byClass[cls] || 0) + v;
      if (c > 0) {
        costKnownSum += c;
        valKnownSum += v;
        costKnownCnt += 1;
      }
    });
    const hasGain = costKnownCnt > 0;
    const gainVal = hasGain ? (valKnownSum - costKnownSum) : 0;
    const gainCls = gainVal >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
    const gainText = hasGain ? `${gainVal >= 0 ? '+' : ''}${esc(inr(gainVal))}` : '—';
    const gainHint = !hasGain
      ? '<div style="font-size:0.65rem;color:var(--text-muted);">Cost basis not set yet</div>'
      : (costKnownCnt < rows.length ? `<div style="font-size:0.65rem;color:var(--text-muted);">${costKnownCnt}/${rows.length} with cost</div>` : '');

    if (strip) {
      strip.innerHTML = `
        <div class="aging-tile"><span>Ledger Net Worth</span><strong>${esc(inr(m.ledger_net_worth))}</strong></div>
        <div class="aging-tile"><span>${_holdingsInstFilter ? esc(_holdingsInstFilter) : 'Tracked Holdings'}</span><strong>${esc(inr(totVal))}</strong><div style="font-size:0.65rem;color:var(--text-muted);">${rows.length} holding${rows.length === 1 ? '' : 's'}</div></div>
        <div class="aging-tile"><span>Unrealized Gain</span><strong style="color:${hasGain ? gainCls : 'var(--text-muted)'};">${gainText}</strong>${gainHint}</div>
        <div class="aging-tile"><span>Combined Net Worth</span><strong style="color:var(--primary);">${esc(inr(m.combined_net_worth))}</strong></div>`;
    }

    const alloc = Object.entries(byClass).map(([asset_class, value]) => ({ asset_class, value })).sort((a, b) => b.value - a.value);
    if (allocEl) {
      const pillsHtml = institutions.length > 1
        ? `<div class="pill-group" style="margin-bottom:0.6rem;flex-wrap:wrap;">
            <button type="button" class="pill-btn${!_holdingsInstFilter ? ' active' : ''}" onclick="setHoldingsFilter('')">All (${_holdingsCache.length})</button>
            ${institutions.map((inst) => {
              const cnt = _holdingsCache.filter((h) => String(h.institution || '').trim() === inst).length;
              return `<button type="button" class="pill-btn${_holdingsInstFilter === inst ? ' active' : ''}" onclick="setHoldingsFilter('${escJs(inst)}')">${esc(inst)} (${cnt})</button>`;
            }).join('')}
          </div>`
        : '';
      if (alloc.length && totVal > 0) {
        const colors = ['#2563eb', '#059669', '#d97706', '#7c3aed', '#0891b2', '#db2777', '#65a30d', '#64748b'];
        const bar = alloc.map((a, i) => `<div title="${esc(a.asset_class)}: ${esc(inr(a.value))}" style="width:${((a.value / totVal) * 100).toFixed(1)}%;background:${colors[i % colors.length]};height:100%;"></div>`).join('');
        const leg = alloc.map((a, i) => `<span style="display:inline-flex;align-items:center;gap:0.25rem;font-size:0.72rem;"><i style="width:9px;height:9px;border-radius:2px;background:${colors[i % colors.length]};display:inline-block;"></i>${esc(a.asset_class)} <strong>${Math.round((a.value / totVal) * 100)}%</strong></span>`).join('');
        allocEl.innerHTML = `${pillsHtml}<div style="display:flex;height:12px;border-radius:999px;overflow:hidden;margin-bottom:0.4rem;">${bar}</div><div style="display:flex;gap:0.75rem;flex-wrap:wrap;margin-bottom:0.75rem;">${leg}</div>`;
      } else {
        allocEl.innerHTML = pillsHtml;
      }
    }

    if (!rows.length) {
      listEl.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">No holdings match this filter.</div>';
      return;
    }

    const fmtCost = (h) => Number(h.cost_basis || 0) > 0 ? esc(inr(h.cost_basis)) : '<span style="color:var(--text-muted);">—</span>';
    const fmtGain = (h) => {
      const c = Number(h.cost_basis || 0);
      if (c <= 0) return '<span style="color:var(--text-muted);">—</span>';
      const g = Number(h.current_value || 0) - c;
      return `<span style="color:${g >= 0 ? 'var(--success-text)' : 'var(--danger-text)'};">${g >= 0 ? '+' : ''}${esc(inr(g))}</span>`;
    };
    listEl.innerHTML = `<div class="stmt-rows-table-wrap"><table style="width:100%;font-size:0.78rem;border-collapse:collapse;">
      <thead><tr style="border-bottom:1px solid var(--border-color);"><th align="left" style="padding:0.32rem;">Holding</th><th align="left" style="padding:0.32rem;">Class</th><th align="right" style="padding:0.32rem;">Cost Basis</th><th align="right" style="padding:0.32rem;">Current Value</th><th align="right" style="padding:0.32rem;">Gain / Loss</th>${canW ? '<th align="right" style="padding:0.32rem;">Action</th>' : ''}</tr></thead>
      <tbody>${rows.map((h) => `<tr style="border-bottom:1px solid var(--border-color);">
          <td style="padding:0.34rem;"><strong>${esc(h.name)}</strong><div style="font-size:0.7rem;color:var(--text-muted);">${esc(h.institution || '')}${h.updated_on ? ` · Updated ${esc(h.updated_on)}` : ''}${h.last_nav ? ` · ${h.asset_class === 'Stocks' ? 'LTP' : 'NAV'} ₹${Number(h.last_nav).toFixed(2)}` : ''}</div></td>
          <td style="padding:0.34rem;"><span class="acct-group-badge">${esc(h.asset_class)}</span></td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;">${fmtCost(h)}</td>
          <td align="right" style="padding:0.34rem;font-weight:700;font-variant-numeric:tabular-nums;">${esc(inr(h.current_value))}</td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;">${fmtGain(h)}</td>
          ${canW ? `<td align="right" style="padding:0.34rem;white-space:nowrap;"><button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="openHoldingModal('${escJs(h.id)}')">Edit</button> <button type="button" class="btn btn-danger-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="deleteHoldingUI('${escJs(h.id)}')">Delete</button></td>` : ''}
        </tr>`).join('')}</tbody></table></div>
      <div class="stmt-rows-mobile-cards">${rows.map((h) => `<div style="border:1px solid var(--border-color);border-radius:8px;padding:0.55rem 0.65rem;font-size:0.77rem;display:grid;gap:0.2rem;">
        <div style="display:flex;justify-content:space-between;"><strong>${esc(h.name)}</strong><span class="acct-group-badge">${esc(h.asset_class)}</span></div>
        <div style="font-size:0.7rem;color:var(--text-muted);">${esc(h.institution || '')}${h.updated_on ? ` · ${esc(h.updated_on)}` : ''}${Number(h.cost_basis || 0) > 0 ? ` · Cost ${esc(inr(h.cost_basis))}` : ''}</div>
        <div style="display:flex;justify-content:space-between;align-items:center;"><strong>${esc(inr(h.current_value))}</strong>${canW ? `<div style="display:flex;gap:0.3rem;"><button type="button" class="btn btn-outline" style="padding:0.12rem 0.42rem;font-size:0.7rem;" onclick="openHoldingModal('${escJs(h.id)}')">Edit</button><button type="button" class="btn btn-danger-outline" style="padding:0.12rem 0.42rem;font-size:0.7rem;" onclick="deleteHoldingUI('${escJs(h.id)}')">Del</button></div>` : ''}</div>
      </div>`).join('')}</div>`;
  }

  window.setHoldingsFilter = function (inst) {
    _holdingsInstFilter = String(inst || '');
    _renderHoldingsView();
  };

  window.loadManualHoldings = async function () {
    const listEl = document.getElementById('holdings-list-wrap');
    if (!listEl) return;
    listEl.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">Loading holdings...</div>';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_manual_holdings'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) { listEl.innerHTML = 'Could not load holdings.'; return; }
      _holdingsCache = m.holdings || [];
      _holdingsMeta = m;
      _renderHoldingsView();
    } catch (_) {
      listEl.innerHTML = 'Error loading holdings.';
    }
  };

  window.openHoldingModal = function (hid) {
    const existing = hid ? _holdingsCache.find((x) => x.id === hid) : null;
    let modal = document.getElementById('holding-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'holding-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    const clsOpts = ASSET_CLASSES.map((c) => `<option value="${esc(c)}"${existing && existing.asset_class === c ? ' selected' : ''}>${esc(c)}</option>`).join('');
    modal.innerHTML = `<div class="modal-dialog" style="max-width:440px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">${existing ? 'Edit Holding' : 'Add Holding'}</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.55rem;" onclick="document.getElementById('holding-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="submitHoldingForm(event, '${escJs(existing ? existing.id : '')}')">
        <div class="form-field"><label>Name</label><input id="hd-name" class="form-control" required value="${esc(existing ? existing.name : '')}" placeholder="e.g. Parag Parikh Flexi Cap"></div>
        <div class="form-field"><label>Asset Class</label><select id="hd-class" class="form-control">${clsOpts}</select></div>
        <div class="form-field"><label>Institution / Folio (optional)</label><input id="hd-inst" class="form-control" value="${esc(existing ? existing.institution : '')}" placeholder="e.g. Zerodha Coin, SBI"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Cost Basis (&#8377;)</label><input id="hd-cost" type="number" step="0.01" min="0" class="form-control" value="${existing ? existing.cost_basis : 0}"></div>
          <div class="form-field"><label>Current Value (&#8377;)</label><input id="hd-val" type="number" step="0.01" min="0" class="form-control" required value="${existing ? existing.current_value : ''}"></div>
        </div>
        <div class="form-field">
          <label>AMFI Scheme Search (Mutual Fund)</label>
          <div style="display:flex;gap:0.35rem;">
            <input id="hd-mf-search" class="form-control" placeholder="Type scheme name (e.g. Parag Parikh)" oninput="if(window.debouncedMfSchemeSearch) debouncedMfSchemeSearch(this.value)">
          </div>
          <div id="hd-mf-results" style="display:none;max-height:135px;overflow-y:auto;border:1px solid var(--border-color);border-radius:6px;margin-top:0.25rem;background:var(--card-bg);"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>AMFI Scheme Code (MF)</label><input id="hd-scheme" class="form-control" value="${esc(existing && existing.scheme_code ? existing.scheme_code : '')}" placeholder="e.g. 122639"></div>
          <div class="form-field"><label>Units (for live NAV)</label><input id="hd-units" type="number" step="0.0001" min="0" class="form-control" value="${existing && existing.units ? existing.units : ''}" placeholder="e.g. 120.5"></div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:0.5rem;margin-top:0.85rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('holding-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save</button>
        </div>
      </form>
    </div>`;
    modal.classList.add('open');
  };

  window.submitHoldingForm = async function (ev, id) {
    ev.preventDefault();
    const submitBtn = ev.target && ev.target.querySelector ? ev.target.querySelector('button[type="submit"]') : null;
    const existing = id ? (_holdingsCache.find((h) => h.id === id) || {}) : {};
    const payload = {
      id: id || '',
      name: document.getElementById('hd-name').value,
      asset_class: document.getElementById('hd-class').value,
      institution: document.getElementById('hd-inst').value,
      cost_basis: document.getElementById('hd-cost').value || 0,
      current_value: document.getElementById('hd-val').value || 0,
      scheme_code: (document.getElementById('hd-scheme') || {}).value || '',
      units: (document.getElementById('hd-units') || {}).value || 0,
      linked_account: existing.linked_account || '',
      isin: existing.isin || '',
      ticker: existing.ticker || '',
      last_nav: existing.last_nav || 0,
      notes: existing.notes || '',
    };
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_manual_holding'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ holding_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to save holding', 'error'); return; }
      document.getElementById('holding-modal').classList.remove('open');
      toast('Holding saved', 'success');
      loadManualHoldings();
    } catch (_) {
      toast('Network error saving holding', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  window.deleteHoldingUI = async function (hid) {
    if (!(await portalConfirm('Delete this holding?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.delete_manual_holding'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ holding_id: hid }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Holding deleted', 'success'); loadManualHoldings(); }
      else toast('Failed to delete holding', 'error');
    } catch (_) {
      toast('Network error deleting holding', 'error');
    }
  };

  // ---------- 3. Drill-Down History Stack (Back + Forward in Top Bar) + Breadcrumb ----------
  const _navStack = [];
  let _navIndex = -1;
  let _suppressPush = false;
  const TAB_LABELS = {
    dashboard: 'Home', transactions: 'Transactions', accounts: 'Accounts',
    budget: 'Budget', reports: 'Reports', 'fund-flow': 'Cash Flow Runway',
    properties: 'Properties', tneb: 'TNEB', automation: 'Automation',
    settings: 'Settings',
    'balance-sheet': 'Balance Sheet', 'income-expense': 'I & E',
    'cashflow-forecast': 'Cash Flow', 'merchants-bills': 'Merchants',
    'tax-pack': 'Tax Pack', 'accounts-all': 'All Accounts',
    'accounts-cards': 'Credit Cards', 'accounts-brs': 'BRS',
    'accounts-holdings': 'Holdings', 'bank-account': 'Account Statement',
    'account-statement': 'Account Statement',
  };

  function _updateTopNavButtons() {
    const backBtn = document.getElementById('top-nav-back-btn');
    const fwdBtn = document.getElementById('top-nav-fwd-btn');
    const canBack = _navIndex > 0;
    const canFwd = _navIndex >= 0 && _navIndex < _navStack.length - 1;
    if (backBtn) {
      backBtn.disabled = !canBack;
      const prevLabel = canBack ? _navStack[_navIndex - 1].label : '';
      backBtn.title = prevLabel ? `Back to ${prevLabel} (Alt+←)` : 'Back';
      backBtn.setAttribute('aria-label', backBtn.title);
    }
    if (fwdBtn) {
      fwdBtn.disabled = !canFwd;
      const nextLabel = canFwd ? _navStack[_navIndex + 1].label : '';
      fwdBtn.title = nextLabel ? `Forward to ${nextLabel} (Alt+→)` : 'Forward';
      fwdBtn.setAttribute('aria-label', fwdBtn.title);
    }
  }

  function _renderBreadcrumb() {
    _updateTopNavButtons();
    let bar = document.getElementById('drilldown-breadcrumb-bar');
    if (!bar) {
      const nav = document.querySelector('.tabs-nav');
      if (!nav || !nav.parentNode) return;
      bar = document.createElement('div');
      bar.id = 'drilldown-breadcrumb-bar';
      bar.className = 'drilldown-breadcrumb-bar';
      nav.parentNode.insertBefore(bar, nav.nextSibling);
    }
    const visibleStack = _navStack.slice(0, _navIndex + 1);
    if (visibleStack.length < 2) {
      bar.style.display = 'none';
      return;
    }
    const tail = visibleStack.slice(-5);
    const offset = visibleStack.length - tail.length;
    bar.innerHTML = tail.map((it, i) => {
      const realIdx = offset + i;
      const isLast = i === tail.length - 1;
      return isLast
        ? `<strong>${esc(it.label)}</strong>`
        : `<button type="button" class="acct-link-btn" style="font-size:0.74rem;" onclick="drilldownJumpTo(${realIdx})">${esc(it.label)}</button> <span style="opacity:0.45;">&rsaquo;</span>`;
    }).join(' ');
    bar.style.display = 'flex';
  }

  function _pushCrumb(tabId, label, accountName) {
    if (_suppressPush || window._suppressBreadcrumbPush) return;
    const cur = _navIndex >= 0 ? _navStack[_navIndex] : null;
    if (cur && cur.tabId === tabId && cur.label === label && (cur.accountName || '') === (accountName || '')) return;
    // Visiting a new view truncates any forward history (standard browser Back/Forward behavior)
    if (_navIndex < _navStack.length - 1) {
      _navStack.length = _navIndex + 1;
    }
    _navStack.push({ tabId, label, accountName: accountName || '' });
    if (_navStack.length > 20) {
      _navStack.shift();
    }
    _navIndex = _navStack.length - 1;
    _renderBreadcrumb();
  }

  window.drilldownJumpTo = function (idx) {
    const target = _navStack[idx];
    if (!target) return;
    _navIndex = idx;
    _suppressPush = true;
    try {
      if ((target.tabId === 'account-statement' || target.tabId === 'bank-account') && target.accountName && typeof window.openBankAccount === 'function') {
        window.openBankAccount(target.accountName);
      } else if (typeof window.showTab === 'function') {
        window.showTab(target.tabId);
      }
    } finally {
      _suppressPush = false;
      _renderBreadcrumb();
    }
  };
  window.drilldownGoBack = function () {
    if (_navIndex <= 0) return;
    drilldownJumpTo(_navIndex - 1);
  };
  window.drilldownGoForward = function () {
    if (_navIndex < 0 || _navIndex >= _navStack.length - 1) return;
    drilldownJumpTo(_navIndex + 1);
  };

  // Keyboard navigation index (reset on showTab)
  let _kbRowIdx = -1;

  // Wrap showTab & openBankAccount lightly to populate the Back/Forward stack
  const _origShowTab = window.showTab;
  if (typeof _origShowTab === 'function') {
    window.showTab = function (tabId, btn) {
      _kbRowIdx = -1;
      document.querySelectorAll('.kb-row-focus').forEach((r) => r.classList.remove('kb-row-focus'));
      _origShowTab.call(this, tabId, btn);
      // openBankAccount pushes the rich account-name crumb itself; skip raw 'account-statement'
      if (tabId !== 'account-statement') {
        _pushCrumb(tabId, TAB_LABELS[tabId] || tabId);
      }
    };
  }
  const _origOpenBankAccount = window.openBankAccount;
  if (typeof _origOpenBankAccount === 'function') {
    window.openBankAccount = function (acct) {
      _origOpenBankAccount.call(this, acct);
      const shortLbl = (typeof window.shortAccountName === 'function' ? window.shortAccountName(acct) : '') || String(acct || 'Statement');
      _pushCrumb('account-statement', String(shortLbl).slice(0, 28), String(acct || ''));
    };
  }
  _pushCrumb('dashboard', 'Home');

  // Keyboard navigation & Tally-style single-key shortcuts
  function _getVisibleRows() {
    const active = document.querySelector('.tab-content.active');
    if (!active) return [];
    const sub = active.querySelector('.sub-panel.active') || active;
    return Array.from(sub.querySelectorAll('.clickable-tx-row, .acct-row')).filter((el) => el.offsetParent !== null);
  }
  function _showShortcutsHelp() {
    let m = document.getElementById('kb-shortcuts-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'kb-shortcuts-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      m.innerHTML = `<div class="modal-dialog" style="max-width:380px;width:94%;">
        <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Keyboard Shortcuts</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('kb-shortcuts-modal').classList.remove('open')">&times;</button></div>
        <div style="display:grid;gap:0.4rem;font-size:0.8rem;">
          <div style="display:flex;justify-content:space-between;"><span>Command Palette</span><kbd>Ctrl+K</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>Focus Search</span><kbd>/</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>Next / Prev Row</span><span><kbd>j</kbd> / <kbd>k</kbd></span></div>
          <div style="display:flex;justify-content:space-between;"><span>Open Highlighted Row</span><kbd>Enter</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>New Transaction</span><kbd>n</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>Go Back / Forward</span><span><kbd>Alt+&larr;</kbd> / <kbd>Alt+&rarr;</kbd></span></div>
          <div style="display:flex;justify-content:space-between;"><span>Close Modal / Menu</span><kbd>Esc</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>Toggle This Help</span><kbd>?</kbd></div>
        </div>
      </div>`;
      document.body.appendChild(m);
    }
    m.classList.toggle('open');
  }

  document.addEventListener('keydown', (ev) => {
    const tag = (document.activeElement && document.activeElement.tagName) || '';
    const typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (document.activeElement && document.activeElement.isContentEditable);
    if (ev.altKey && ev.key === 'ArrowLeft') {
      ev.preventDefault();
      window.drilldownGoBack();
      return;
    }
    if (ev.altKey && ev.key === 'ArrowRight') {
      ev.preventDefault();
      window.drilldownGoForward();
      return;
    }
    if (typing || ev.ctrlKey || ev.metaKey) return;
    if (document.querySelector('.modal-backdrop.open')) return;

    if (ev.key === '?') {
      ev.preventDefault();
      _showShortcutsHelp();
    } else if (ev.key === '/') {
      const active = document.querySelector('.tab-content.active');
      const s = active && active.querySelector('input[type="search"]');
      if (s && s.offsetParent !== null) {
        ev.preventDefault();
        s.focus();
        s.select();
      }
    } else if (ev.key === 'n' && typeof window.openTxModal === 'function') {
      ev.preventDefault();
      window.openTxModal();
    } else if (ev.key === 'j' || ev.key === 'k') {
      const rows = _getVisibleRows();
      if (!rows.length) return;
      ev.preventDefault();
      rows.forEach((r) => r.classList.remove('kb-row-focus'));
      _kbRowIdx = ev.key === 'j'
        ? (_kbRowIdx + 1) % rows.length
        : (_kbRowIdx <= 0 ? rows.length - 1 : _kbRowIdx - 1);
      rows[_kbRowIdx].classList.add('kb-row-focus');
      rows[_kbRowIdx].scrollIntoView({ block: 'nearest' });
    } else if (ev.key === 'Enter' && _kbRowIdx >= 0) {
      const rows = _getVisibleRows();
      if (rows[_kbRowIdx]) {
        ev.preventDefault();
        rows[_kbRowIdx].click();
      }
    }
  });
})();
