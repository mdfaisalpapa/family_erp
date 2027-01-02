/* Household & Property Operations UI: Compliance, TNEB Paid/Auto-Match, Tenant Statement & Deposit Settle, Document Vault & Nominee Binder, Income Stability, FIRE Planner, Health Check, Quick Rule Learn & Deep Search */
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

  // ---------- 1. Property Compliance & Renewal Tracker ----------
  let _compCache = [];
  window.loadComplianceItems = async function () {
    const wrap = document.getElementById('compliance-body');
    const badge = document.getElementById('compliance-badge');
    if (!wrap) return;
    wrap.innerHTML = 'Loading compliance items...';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_compliance_items'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      _compCache = m.items || [];
      if (badge) {
        badge.textContent = m.overdue_count > 0 ? `${m.overdue_count} overdue` : (m.due_soon_count > 0 ? `${m.due_soon_count} due soon` : `${_compCache.length} tracked`);
      }
      const canW = Boolean(m.can_write);
      if (!_compCache.length) {
        wrap.innerHTML = '<div style="color:var(--text-muted);font-size:0.8rem;">No renewals tracked yet. Add GCC Property Tax, CMWSSB Water Tax, Insurance, AMC, or Lease renewals.</div>';
        return;
      }
      wrap.innerHTML = `<div class="stmt-rows-table-wrap"><table class="statement-table">
        <thead><tr><th>Item</th><th>Property</th><th>Due Date</th><th>Status</th><th class="num">Amount</th>${canW ? '<th class="num">Actions</th>' : ''}</tr></thead>
        <tbody>${_compCache.map((c) => {
          const stCls = c.urgency === 'overdue' ? 'status-pill-over' : (c.urgency === 'due_soon' ? 'status-pill-warning' : 'status-pill-ok');
          const stTxt = c.days_left === null ? '-' : (c.days_left < 0 ? `${Math.abs(c.days_left)}d overdue` : `in ${c.days_left}d`);
          return `<tr>
            <td><strong>${esc(c.title)}</strong><div style="font-size:0.7rem;color:var(--text-muted);">${esc(c.category)} · ${esc(c.frequency)}</div></td>
            <td>${esc(c.property || 'All / Household')}</td>
            <td style="white-space:nowrap;">${esc(c.due_date)}</td>
            <td><span class="tx-badge ${stCls}">${esc(stTxt)}</span></td>
            <td class="num">${esc(inr(c.amount))}</td>
            ${canW ? `<td class="num" style="white-space:nowrap;"><button type="button" class="btn btn-primary" style="padding:0.12rem 0.42rem;font-size:0.69rem;" onclick="advanceComplianceUI('${escJs(c.id)}')">Paid &rarr;</button> <button type="button" class="btn btn-outline" style="padding:0.12rem 0.4rem;font-size:0.69rem;" title="Book Family Due on behalf of property owner" onclick="typeof openOnBehalfDueModal==='function' && openOnBehalfDueModal('', ${Number(c.amount || 0)}, '${escJs((c.title || '') + (c.property ? ' - ' + c.property : ''))}')">On Behalf</button> <button type="button" class="btn btn-outline" style="padding:0.12rem 0.4rem;font-size:0.69rem;" onclick="openComplianceModal('${escJs(c.id)}')">Edit</button> <button type="button" class="btn btn-danger-outline" style="padding:0.12rem 0.4rem;font-size:0.69rem;" onclick="deleteComplianceUI('${escJs(c.id)}')">Del</button></td>` : ''}
          </tr>`;
        }).join('')}</tbody></table></div>
        <div class="stmt-rows-mobile-cards">${_compCache.map((c) => {
          const stCls = c.urgency === 'overdue' ? 'status-pill-over' : (c.urgency === 'due_soon' ? 'status-pill-warning' : 'status-pill-ok');
          const stTxt = c.days_left === null ? '-' : (c.days_left < 0 ? `${Math.abs(c.days_left)}d overdue` : `in ${c.days_left}d`);
          return `<div class="stmt-mobile-card">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;">
              <div><strong>${esc(c.title)}</strong><div style="font-size:0.72rem;color:var(--text-muted);">${esc(c.category)} · ${esc(c.frequency)} · ${esc(c.property || 'All / Household')}</div></div>
              <span class="tx-badge ${stCls}">${esc(stTxt)}</span>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-top:0.35rem;font-size:0.78rem;">
              <span>Due: ${esc(c.due_date)}</span><strong>${esc(inr(c.amount))}</strong>
            </div>
            ${canW ? `<div style="display:flex;gap:0.35rem;flex-wrap:wrap;margin-top:0.4rem;"><button type="button" class="btn btn-primary" style="padding:0.15rem 0.45rem;font-size:0.7rem;" onclick="advanceComplianceUI('${escJs(c.id)}')">Paid &rarr;</button><button type="button" class="btn btn-outline" style="padding:0.15rem 0.42rem;font-size:0.7rem;" onclick="openComplianceModal('${escJs(c.id)}')">Edit</button><button type="button" class="btn btn-danger-outline" style="padding:0.15rem 0.42rem;font-size:0.7rem;" onclick="deleteComplianceUI('${escJs(c.id)}')">Del</button></div>` : ''}
          </div>`;
        }).join('')}</div>`;
    } catch (_) {
      wrap.innerHTML = 'Error loading compliance items.';
    }
  };

  window.openComplianceModal = function (cid) {
    const ex = cid ? _compCache.find((x) => x.id === cid) : null;
    let m = document.getElementById('compliance-modal');
    if (!m) {
      m = document.createElement('div'); m.id = 'compliance-modal'; m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    const cats = ['Property Tax (GCC)', 'Water Tax (CMWSSB)', 'Insurance', 'Elevator / DG AMC', 'Lease Renewal', 'Vehicle / RC', 'Other'];
    const freqs = ['Half-Yearly', 'Yearly', 'Quarterly', 'Monthly'];
    m.innerHTML = `<div class="modal-dialog" style="max-width:440px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">${ex ? 'Edit Renewal' : 'Add Compliance / Renewal'}</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('compliance-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="submitComplianceForm(event, '${escJs(ex ? ex.id : '')}')">
        <div class="form-field"><label>Title</label><input id="cm-title" class="form-control" required value="${esc(ex ? ex.title : '')}" placeholder="e.g. GCC Property Tax - ASK ST"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Category</label><select id="cm-cat" class="form-control">${cats.map((c) => `<option${ex && ex.category === c ? ' selected' : ''}>${c}</option>`).join('')}</select></div>
          <div class="form-field"><label>Property</label><input id="cm-prop" class="form-control" value="${esc(ex ? ex.property : '')}" placeholder="Optional"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Due Date</label><input id="cm-due" type="date" class="form-control" required value="${esc(ex ? ex.due_date : localIsoDate())}"></div>
          <div class="form-field"><label>Amount (&#8377;)</label><input id="cm-amt" type="number" step="0.01" class="form-control" value="${ex ? ex.amount : 0}"></div>
          <div class="form-field"><label>Cycle</label><select id="cm-freq" class="form-control">${freqs.map((f) => `<option${ex && ex.frequency === f ? ' selected' : ''}>${f}</option>`).join('')}</select></div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.8rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('compliance-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save</button>
        </div>
      </form>
    </div>`;
    m.classList.add('open');
  };

  window.submitComplianceForm = async function (ev, id) {
    ev.preventDefault();
    const submitBtn = ev.target && ev.target.querySelector ? ev.target.querySelector('button[type="submit"]') : null;
    const payload = {
      id, title: document.getElementById('cm-title').value, category: document.getElementById('cm-cat').value,
      property: document.getElementById('cm-prop').value, due_date: document.getElementById('cm-due').value,
      amount: document.getElementById('cm-amt').value || 0, frequency: document.getElementById('cm-freq').value,
    };
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_compliance_item'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ item_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { document.getElementById('compliance-modal').classList.remove('open'); toast('Renewal saved', 'success'); loadComplianceItems(); }
      else toast('Failed to save renewal', 'error');
    } catch (_) {
      toast('Network error saving renewal', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  window.advanceComplianceUI = async function (cid) {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.advance_compliance_item'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ item_id: cid }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Marked paid & rolled forward to next due date', 'success'); loadComplianceItems(); }
      else toast('Failed to advance renewal', 'error');
    } catch (_) {
      toast('Network error advancing renewal', 'error');
    }
  };

  window.deleteComplianceUI = async function (cid) {
    if (!(await portalConfirm('Delete this renewal item?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.delete_compliance_item'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ item_id: cid }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Deleted', 'info'); loadComplianceItems(); }
      else toast('Failed to delete renewal', 'error');
    } catch (_) {
      toast('Network error deleting renewal', 'error');
    }
  };

  // ---------- 2. TNEB Auto-Match Paid Status & Row Badges ----------
  let _tnebPaidMap = {};
  window.loadTnebPaidMap = async function () {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_tneb_paid_status'), { credentials: 'same-origin' });
      const j = await r.json();
      _tnebPaidMap = (j.message && j.message.paid_map) || {};
    } catch (_) {}
  };
  window.tnebPaidBadgeHtml = function (rec) {
    if (!rec || !rec.name || Number(rec.amount_to_be_paid || 0) <= 0) return '';
    const info = _tnebPaidMap[rec.name];
    if (info) {
      const tip = `Paid ${info.paid_on || ''}${info.voucher ? ' (' + info.voucher + ')' : ''} — click to mark unpaid`;
      return ` <button type="button" title="${esc(tip)}" onclick="event.stopPropagation();toggleTnebPaidUI('${escJs(rec.name)}', 0)" style="border:none;background:none;padding:0;cursor:pointer;color:var(--success-text);font-weight:700;font-size:0.72rem;">&#10003;</button>`;
    }
    return ` <button type="button" title="Unpaid — click to mark paid" onclick="event.stopPropagation();toggleTnebPaidUI('${escJs(rec.name)}', 1)" style="border:none;background:none;padding:0;cursor:pointer;color:var(--text-muted);opacity:0.45;font-size:0.68rem;">&#9675;</button>`;
  };
  window.toggleTnebPaidUI = async function (readingName, paid) {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.toggle_tneb_paid'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ reading_name: readingName, paid: paid ? 1 : 0 }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) {
        if (paid) _tnebPaidMap[readingName] = { paid_on: localIsoDate(), voucher: '' };
        else delete _tnebPaidMap[readingName];
        if (typeof window.renderTnebTable === 'function') window.renderTnebTable();
        if (typeof window.notifyLedgerChanged === 'function') window.notifyLedgerChanged('tneb-paid');
        toast(paid ? 'Marked TNEB bill Paid ✓' : 'Marked TNEB bill Unpaid', 'success');
      } else {
        toast('Failed to update TNEB paid status', 'error');
      }
    } catch (_) {
      toast('Network error updating TNEB paid status', 'error');
    }
  };
  window.autoMatchTnebPaymentsUI = async function () {
    toast('Matching TNEB bills against Journal Entries...', 'info');
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.auto_match_tneb_payments'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to auto-match TNEB payments', 'error'); return; }
      const m = j.message || {};
      await window.loadTnebPaidMap();
      if (typeof window.renderTnebTable === 'function') window.renderTnebTable();
      toast(`Auto-matched ${m.matched || 0} TNEB bill(s) (${m.total_paid_tracked || 0} total paid tracked)`, (m.matched || 0) > 0 ? 'success' : 'info');
    } catch (_) {
      toast('Network error auto-matching TNEB payments', 'error');
    }
  };

  // ---------- 3. Tenant Statement & Deposit Settlement Calculator ----------
  window.openTenantStatementModal = async function (leaseName) {
    let m = document.getElementById('tenant-stmt-modal');
    if (!m) {
      m = document.createElement('div'); m.id = 'tenant-stmt-modal'; m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:600px;width:96%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Tenant Statement &amp; Deposit Settlement</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('tenant-stmt-modal').classList.remove('open')">&times;</button></div>
      <div id="tenant-stmt-body" style="font-size:0.8rem;color:var(--text-muted);">Loading tenant statement...</div>
    </div>`;
    m.classList.add('open');
    const body = document.getElementById('tenant-stmt-body');
    try {
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_tenant_statement?lease_name=${encodeURIComponent(leaseName)}`), { credentials: 'same-origin' });
      const j = await r.json();
      const d = j.message || {};
      if (!body || !r.ok || j.exc || !d.ok) { if (body) body.textContent = 'Could not load statement.'; return; }
      const l = d.lease || {};
      const rowsHtml = (d.rows || []).map((x) => `<tr><td>${esc(x.month)}</td><td>${esc(x.bill)}</td><td class="num">${esc(inr(x.billed))}</td><td class="num">${esc(inr(x.paid))}</td><td class="num">${esc(inr(x.outstanding))}</td></tr>`).join('') || '<tr><td colspan="5" style="color:var(--text-muted);">No submitted bills yet.</td></tr>';
      body.innerHTML = `
      <div style="margin-bottom:0.65rem;color:var(--text-main);"><strong>${esc(l.tenant)}</strong> &middot; ${esc(l.property)}${l.portion_label ? ` (${esc(l.portion_label)})` : ''} · Deposit: <strong>${esc(inr(l.security_deposit))}</strong></div>
      <div class="aging-strip" style="margin-bottom:0.65rem;">
        <div class="aging-tile"><span>Total Billed</span><strong>${esc(inr(d.total_billed))}</strong></div>
        <div class="aging-tile"><span>Total Paid</span><strong style="color:var(--success-text);">${esc(inr(d.total_paid))}</strong></div>
        <div class="aging-tile"><span>Outstanding</span><strong style="color:var(--danger-text);">${esc(inr(d.total_outstanding))}</strong></div>
        <div class="aging-tile"><span>Est. Deposit Refund</span><strong>${esc(inr(d.deposit_refund_est))}</strong></div>
      </div>
      <table class="statement-table" style="margin-bottom:0.75rem;"><thead><tr><th>Month</th><th>Bill</th><th class="num">Billed</th><th class="num">Paid</th><th class="num">Due</th></tr></thead><tbody>${rowsHtml}</tbody></table>
      <div style="padding:0.55rem;border:1px solid var(--border-color);border-radius:8px;background:var(--bg-soft);">
        <strong style="font-size:0.78rem;color:var(--text-main);">Move-Out Deposit Settlement Calculator</strong>
        <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:0.4rem;margin:0.4rem 0;">
          <input id="ds-eb" type="number" class="form-control" placeholder="Final EB ₹" value="0" oninput="calcDepositSettle(${Number(l.security_deposit || 0)}, ${Number(d.total_outstanding || 0)})">
          <input id="ds-water" type="number" class="form-control" placeholder="Water/Other ₹" value="0" oninput="calcDepositSettle(${Number(l.security_deposit || 0)}, ${Number(d.total_outstanding || 0)})">
          <input id="ds-dmg" type="number" class="form-control" placeholder="Painting/Dmg ₹" value="0" oninput="calcDepositSettle(${Number(l.security_deposit || 0)}, ${Number(d.total_outstanding || 0)})">
        </div>
        <div id="ds-result" style="font-size:0.84rem;color:var(--text-main);">Net Refund: <strong>${esc(inr(d.deposit_refund_est))}</strong></div>
      </div>
      <div style="display:flex;justify-content:flex-end;gap:0.4rem;margin-top:0.65rem;"><button type="button" class="btn btn-outline" onclick="window.print()">Print</button></div>`;
    } catch (_) {
      if (body) body.textContent = 'Network error loading statement.';
    }
  };

  window.calcDepositSettle = function (deposit, pendingRent) {
    const eb = Number((document.getElementById('ds-eb') || {}).value || 0);
    const w = Number((document.getElementById('ds-water') || {}).value || 0);
    const dmg = Number((document.getElementById('ds-dmg') || {}).value || 0);
    const net = deposit - pendingRent - eb - w - dmg;
    const out = document.getElementById('ds-result');
    if (out) out.innerHTML = net >= 0 ? `Net Refund to Tenant: <strong style="color:var(--success-text);">${esc(inr(net))}</strong>` : `Balance Payable by Tenant: <strong style="color:var(--danger-text);">${esc(inr(Math.abs(net)))}</strong>`;
  };

  // ---------- 4. Estate & Health Tab (Income Stability, FIRE, Vault & Binder, Health Check) ----------
  window.loadEstateAndHealthTab = function () {
    loadIncomeStabilityUI();
    loadFireProjectionUI();
    loadVaultItemsUI();
    runHealthCheckUI();
  };

  window.loadIncomeStabilityUI = async function () {
    const el = document.getElementById('eh-income-body');
    if (!el) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_income_stability_report?vacant_months=3'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!r.ok || j.exc || !m.ok) { el.innerHTML = 'Could not load income stability report.'; return; }
      el.innerHTML = `<div class="aging-strip" style="margin-bottom:0.5rem;">${(m.streams || []).map((s) => `<div class="aging-tile"><span>${esc(s.stream)} (${s.pct}%)</span><strong>${esc(inr(s.amount))}</strong></div>`).join('')}</div>
      <div style="font-size:0.75rem;color:var(--text-muted);">Vacancy stress test: if 1 of ${Number(m.active_unit_count || 1)} rented unit${Number(m.active_unit_count || 1) === 1 ? '' : 's'} stays vacant for ${m.vacancy_months} mo &rarr; est. impact <strong style="color:var(--warning-text);">&minus;${esc(inr(m.vacancy_hit_one_unit))}</strong></div>`;
    } catch (_) {
      el.innerHTML = 'Error loading income stability report.';
    }
  };

  window.loadFireProjectionUI = async function () {
    const el = document.getElementById('eh-fire-body');
    if (!el) return;
    const swr = Number((document.getElementById('fire-swr') || {}).value || 4);
    const lookback = Number((document.getElementById('fire-months') || {}).value || 12);
    try {
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_fire_projection?swr_pct=${swr}&lookback_months=${lookback}`), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!r.ok || j.exc || !m.ok) { el.innerHTML = 'Could not load FIRE projection.'; return; }
      const yrsLabel = m.est_years_to_fire === 0 ? 'Achieved!' : (m.est_years_to_fire == null ? '—' : m.est_years_to_fire + ' yrs');
      el.innerHTML = `<div class="aging-strip" style="margin-bottom:0.45rem;">
      <div class="aging-tile"><span>Combined NW</span><strong>${esc(inr(m.combined_net_worth))}</strong></div>
      <div class="aging-tile"><span>Passive Rent Covers</span><strong style="color:var(--success-text);">${m.rent_covers_pct}%</strong></div>
      <div class="aging-tile"><span>FIRE Target (with Rent)</span><strong>${esc(inr(m.fire_target_with_rent))}</strong></div>
      <div class="aging-tile"><span>Progress</span><strong style="color:var(--primary);">${m.pct_reached}%</strong></div>
      <div class="aging-tile"><span>Est. Years to FIRE</span><strong>${yrsLabel}</strong></div>
    </div>
    <div class="cat-track"><div class="cat-fill ok" style="width:${Math.min(100, m.pct_reached)}%;"></div></div>
    <div style="font-size:0.71rem;color:var(--text-muted);margin-top:0.25rem;">Burn basis (${esc(m.expense_basis_label || '12m avg')}): ${esc(inr(m.monthly_expense_basis))}/mo · Passive rent: ${esc(inr(m.monthly_passive_rent))}/mo · Full FIRE (no rent): ${esc(inr(m.full_fire_target))}</div>`;
    } catch (_) {
      el.innerHTML = 'Error loading FIRE projection.';
    }
  };

  let _vaultCache = [];
  window.loadVaultItemsUI = async function () {
    const el = document.getElementById('eh-vault-body');
    if (!el) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_vault_items'), { credentials: 'same-origin' });
      const j = await r.json();
      if (!r.ok || j.exc) { el.innerHTML = 'Could not load vault records.'; return; }
      const m = j.message || {};
      _vaultCache = m.items || [];
      const canW = Boolean(m.can_write);
      if (!_vaultCache.length) {
        el.innerHTML = '<div style="color:var(--text-muted);font-size:0.8rem;">No records yet. Store Patta/EC, Insurance policies, Bank/FD/MF nominees, RC, Passports &amp; emergency contacts.</div>';
        return;
      }
      el.innerHTML = `<div class="stmt-rows-table-wrap"><table class="statement-table">
      <thead><tr><th>Document / Account</th><th>Category</th><th>Ref Hint</th><th>Nominee</th><th>Contact</th><th>Expiry</th>${canW ? '<th class="num">Action</th>' : ''}</tr></thead>
      <tbody>${_vaultCache.map((v) => `<tr>
        <td><strong>${esc(v.title)}</strong>${v.doc_url && typeof _core.safeUrl === 'function' && _core.safeUrl(v.doc_url) ? ` <a href="${esc(_core.safeUrl(v.doc_url))}" target="_blank" rel="noopener" style="font-size:0.7rem;color:var(--primary);">Open</a>` : ''}</td>
        <td><span class="acct-group-badge">${esc(v.category)}</span></td>
        <td>${esc(v.ref_hint || '-')}</td>
        <td>${esc(v.nominee || '-')}</td>
        <td>${esc(v.contact || '-')}</td>
        <td>${v.expiry_date ? `${esc(v.expiry_date)}${v.days_left !== null && v.days_left <= 60 ? ` <span class="tx-badge status-pill-warning">${v.days_left}d</span>` : ''}` : '-'}</td>
        ${canW ? `<td class="num"><button type="button" class="btn btn-outline" style="padding:0.1rem 0.38rem;font-size:0.68rem;" onclick="openVaultModal('${escJs(v.id)}')">Edit</button> <button type="button" class="btn btn-danger-outline" style="padding:0.1rem 0.38rem;font-size:0.68rem;" onclick="deleteVaultUI('${escJs(v.id)}')">Del</button></td>` : ''}
      </tr>`).join('')}</tbody></table></div>
      <div class="stmt-rows-mobile-cards">${_vaultCache.map((v) => `<div class="stmt-mobile-card">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;">
          <div><strong>${esc(v.title)}</strong>${v.doc_url && typeof _core.safeUrl === 'function' && _core.safeUrl(v.doc_url) ? ` <a href="${esc(_core.safeUrl(v.doc_url))}" target="_blank" rel="noopener" style="font-size:0.72rem;color:var(--primary);">Open</a>` : ''}</div>
          <span class="acct-group-badge">${esc(v.category)}</span>
        </div>
        <div style="font-size:0.74rem;color:var(--text-muted);margin-top:0.25rem;">Ref: ${esc(v.ref_hint || '-')} · Nominee: ${esc(v.nominee || '-')}</div>
        <div style="font-size:0.74rem;color:var(--text-muted);">Contact: ${esc(v.contact || '-')}${v.expiry_date ? ` · Exp: ${esc(v.expiry_date)}` : ''}</div>
        ${canW ? `<div style="display:flex;gap:0.35rem;margin-top:0.4rem;"><button type="button" class="btn btn-outline" style="padding:0.15rem 0.42rem;font-size:0.7rem;" onclick="openVaultModal('${escJs(v.id)}')">Edit</button><button type="button" class="btn btn-danger-outline" style="padding:0.15rem 0.42rem;font-size:0.7rem;" onclick="deleteVaultUI('${escJs(v.id)}')">Del</button></div>` : ''}
      </div>`).join('')}</div>`;
    } catch (_) {
      el.innerHTML = 'Error loading vault records.';
    }
  };

  window.openVaultModal = function (vid) {
    const ex = vid ? _vaultCache.find((x) => x.id === vid) : null;
    let m = document.getElementById('vault-modal');
    if (!m) {
      m = document.createElement('div'); m.id = 'vault-modal'; m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    const cats = ['Patta / Sale Deed', 'Insurance Policy', 'Bank / FD Nominee', 'MF / Demat Folio', 'Loan Sanction', 'Passport / ID', 'Vehicle RC', 'Health Card', 'Other'];
    m.innerHTML = `<div class="modal-dialog" style="max-width:460px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">${ex ? 'Edit Vault Item' : 'Add Vault / Nominee Record'}</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('vault-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="submitVaultForm(event, '${escJs(ex ? ex.id : '')}')">
        <div class="form-field"><label>Title</label><input id="vt-title" class="form-control" required value="${esc(ex ? ex.title : '')}" placeholder="e.g. HDFC Term Policy"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Category</label><select id="vt-cat" class="form-control">${cats.map((c) => `<option${ex && ex.category === c ? ' selected' : ''}>${c}</option>`).join('')}</select></div>
          <div class="form-field"><label>Ref / Folio Hint</label><input id="vt-ref" class="form-control" value="${esc(ex ? ex.ref_hint : '')}" placeholder="Last 4 digits / doc #"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Nominee</label><input id="vt-nom" class="form-control" value="${esc(ex ? ex.nominee : '')}"></div>
          <div class="form-field"><label>Contact</label><input id="vt-con" class="form-control" value="${esc(ex ? ex.contact : '')}"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Expiry Date (opt)</label><input id="vt-exp" type="date" class="form-control" value="${esc(ex ? ex.expiry_date : '')}"></div>
          <div class="form-field"><label>Private File URL (opt)</label><input id="vt-url" class="form-control" value="${esc(ex ? ex.doc_url : '')}" placeholder="/private/files/..."></div>
        </div>
        <div class="form-field" style="display:flex;align-items:center;gap:0.45rem;">
          <input id="vt-file-inp" type="file" class="form-control" accept="image/*,.pdf,.doc,.docx" onchange="uploadVaultFileUI(this)" style="flex:1;">
          <span id="vt-upload-status" style="font-size:0.72rem;color:var(--text-muted);white-space:nowrap;"></span>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.8rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('vault-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save</button>
        </div>
      </form>
    </div>`;
    m.classList.add('open');
  };

  window.submitVaultForm = async function (ev, id) {
    ev.preventDefault();
    const submitBtn = ev.target && ev.target.querySelector ? ev.target.querySelector('button[type="submit"]') : null;
    const payload = {
      id, title: document.getElementById('vt-title').value, category: document.getElementById('vt-cat').value,
      ref_hint: document.getElementById('vt-ref').value, nominee: document.getElementById('vt-nom').value,
      contact: document.getElementById('vt-con').value, expiry_date: document.getElementById('vt-exp').value,
      doc_url: document.getElementById('vt-url').value,
    };
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_vault_item'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ item_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { document.getElementById('vault-modal').classList.remove('open'); toast('Vault record saved', 'success'); loadVaultItemsUI(); }
      else toast('Failed to save vault record', 'error');
    } catch (_) {
      toast('Network error saving vault record', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  window.deleteVaultUI = async function (vid) {
    if (!(await portalConfirm('Delete this vault record?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.delete_vault_item'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ item_id: vid }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Deleted', 'info'); loadVaultItemsUI(); }
      else toast('Failed to delete vault record', 'error');
    } catch (_) {
      toast('Network error deleting vault record', 'error');
    }
  };

  window.clearPropertyHealthFilter = function () {
    document.querySelectorAll('#properties-grid .property-card').forEach((card) => { card.style.display = ''; });
    const ban = document.getElementById('prop-health-filter-banner');
    if (ban) ban.style.display = 'none';
  };

  window.openHealthCheckItem = function (key) {
    if (!key) return;
    if (key === 'draft_jes') {
      const co = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? `&company=${encodeURIComponent(PORTAL_COMPANY)}` : '';
      window.open(`/app/journal-entry?docstatus=0${co}`, '_blank', 'noopener');
      return;
    }
    if (key === 'error_logs') {
      window.open('/app/error-log', '_blank', 'noopener');
      return;
    }
    if (key === 'future_jes') {
      const d = new Date();
      d.setDate(d.getDate() + 1);
      const pad = (n) => String(n).padStart(2, '0');
      const tomorrow = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
      if (typeof window.applyHomeDrilldownFilters === 'function') {
        window.applyHomeDrilldownFilters({ fromDate: tomorrow, toDate: '' });
      } else {
        if (typeof showTab === 'function') showTab('transactions');
        setTimeout(() => {
          const f = document.getElementById('tx-from-date');
          const t = document.getElementById('tx-to-date');
          if (f) f.value = tomorrow;
          if (t) t.value = '';
          if (typeof loadTransactions === 'function') loadTransactions(false);
        }, 60);
      }
      return;
    }
    if (key === 'prop_missing_cc' || key === 'prop_missing_tax') {
      if (typeof showTab === 'function') showTab('properties');
      const attr = key === 'prop_missing_cc' ? 'data-has-cc' : 'data-has-tax';
      const label = key === 'prop_missing_cc' ? 'Properties missing Cost Center' : 'Properties missing Property Tax No';
      let shown = 0;
      document.querySelectorAll('#properties-grid .property-card').forEach((card) => {
        const match = card.getAttribute(attr) === '0';
        card.style.display = match ? '' : 'none';
        if (match) shown++;
      });
      const ban = document.getElementById('prop-health-filter-banner');
      const txt = document.getElementById('prop-health-filter-text');
      if (txt) txt.textContent = `Filtered: ${label} (${shown})`;
      if (ban) ban.style.display = 'flex';
      const grid = document.getElementById('properties-grid');
      if (grid) grid.scrollIntoView({ behavior: 'smooth', block: 'start' });
      return;
    }
    if (key === 'unmatched_emails') {
      if (typeof showTab === 'function') showTab('automation');
      setTimeout(() => {
        if (typeof switchAutomationTab === 'function') switchAutomationTab('statement-logs');
        const su = document.getElementById('stmt-show-unmatched');
        const si = document.getElementById('stmt-show-imported');
        const sq = document.getElementById('stmt-subject-filter');
        if (su) su.checked = true;
        if (si) si.checked = false;
        if (sq) sq.value = '';
        window._stmtOnlyUnmatched = true;
        if (typeof loadStatementData === 'function') {
          Promise.resolve(loadStatementData()).then(() => {
            if (typeof renderStatementLogs === 'function') renderStatementLogs();
          });
        } else if (typeof renderStatementLogs === 'function') {
          renderStatementLogs();
        }
      }, 60);
      return;
    }
    if (key === 'neg_bank_companies') {
      if (typeof showTab === 'function') showTab('reports');
      setTimeout(() => {
        const pill = document.querySelector('.sub-pill[data-subtab="family-consolidated"]');
        if (typeof showSubTab === 'function') showSubTab('reports', 'family-consolidated', pill);
      }, 60);
    }
  };

  window.runHealthCheckUI = async function () {
    const el = document.getElementById('eh-health-body');
    if (!el) return;
    el.innerHTML = 'Running integrity scan...';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.run_health_check'), { credentials: 'same-origin' });
      const j = await r.json();
      if (!r.ok || j.exc) { el.innerHTML = 'Failed to run integrity scan.'; return; }
      const checks = (j.message && j.message.checks) || [];
      el.innerHTML = `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:0.45rem;">${checks.map((c) => {
        const cls = c.status === 'ok' ? 'status-pill-ok' : (c.status === 'warn' ? 'status-pill-warning' : 'badge-prop-type');
        const clickable = Boolean(c.key);
        const clickAttrs = clickable
          ? `role="button" tabindex="0" onclick="openHealthCheckItem('${escJs(c.key)}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openHealthCheckItem('${escJs(c.key)}');}" style="cursor:pointer;border:1px solid var(--border-color);border-radius:8px;padding:0.5rem 0.65rem;background:var(--bg-soft);font-size:0.77rem;transition:border-color 0.15s;"`
          : `style="border:1px solid var(--border-color);border-radius:8px;padding:0.5rem 0.65rem;background:var(--bg-soft);font-size:0.77rem;"`;
        const arrow = clickable ? ` <span style="color:var(--text-muted);font-size:0.72rem;" aria-hidden="true">&rarr;</span>` : '';
        return `<div ${clickAttrs}>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:0.35rem;"><strong>${esc(c.label)}${arrow}</strong><span class="tx-badge ${cls}">${esc(String(c.value))}</span></div>
        <div style="font-size:0.7rem;color:var(--text-muted);margin-top:0.15rem;">${esc(c.hint)}</div>
      </div>`;
      }).join('')}</div>`;
    } catch (_) {
      el.innerHTML = 'Error running integrity scan.';
    }
  };

  window.uploadVaultFileUI = function (inp) {
    const f = inp && inp.files && inp.files[0];
    const st = document.getElementById('vt-upload-status');
    if (!f) return;
    if (st) st.textContent = 'Uploading...';
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.upload_vault_file'), {
          method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
          credentials: 'same-origin', body: JSON.stringify({ filename: f.name, content_base64: reader.result }),
        });
        const j = await r.json();
        const m = j.message || {};
        if (m.ok && m.file_url) {
          const uEl = document.getElementById('vt-url');
          if (uEl) uEl.value = m.file_url;
          if (st) st.innerHTML = '<span style="color:var(--success-text);">Uploaded &#10003;</span>';
        } else if (st) {
          st.textContent = 'Upload failed';
        }
      } catch (_) { if (st) st.textContent = 'Error'; }
    };
    reader.readAsDataURL(f);
  };

  // ---------- 5. 1-Click Rule Learning Helper + Inline Prompt Bar ----------
  window.offerQuickLearnRule = function (narration, account, txType) {
    const narr = String(narration || '').trim();
    const acct = String(account || '').trim();
    if (!narr || !acct || narr.length < 3) return;
    let bar = document.getElementById('quick-learn-rule-bar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'quick-learn-rule-bar';
      bar.style.cssText = 'position:fixed;bottom:calc(5.2rem + env(safe-area-inset-bottom, 0px));right:16px;left:16px;margin-left:auto;z-index:9998;max-width:420px;padding:0.6rem 0.85rem;border:1px solid var(--primary);border-radius:10px;background:var(--card-bg);color:var(--text-main);box-shadow:0 10px 26px rgba(0,0,0,0.28);display:flex;align-items:center;gap:0.55rem;font-size:0.78rem;';
      document.body.appendChild(bar);
    }
    const shortNarr = narr.slice(0, 28);
    const shortAcct = acct.split(' - ')[0];
    bar.innerHTML = `<span style="flex:1;min-width:0;">Always map <strong>"${esc(shortNarr)}"</strong> &rarr; <strong>${esc(shortAcct)}</strong>?</span>
      <button type="button" class="btn btn-primary" style="padding:0.2rem 0.55rem;font-size:0.72rem;white-space:nowrap;" onclick="quickLearnRuleUI('${escJs(narr)}','${escJs(acct)}','${escJs(txType || 'Expense')}');document.getElementById('quick-learn-rule-bar').style.display='none';">Create Rule</button>
      <button type="button" class="btn btn-outline" style="padding:0.15rem 0.4rem;font-size:0.72rem;" onclick="document.getElementById('quick-learn-rule-bar').style.display='none';">&times;</button>`;
    bar.style.display = 'flex';
  };

  window.quickLearnRuleUI = async function (narration, account, txType) {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.quick_learn_rule'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ narration, account, tx_type: txType || 'Expense' }),
      });
      const j = await r.json();
      const m = j.message || {};
      if (r.ok && !j.exc && m.ok) toast(m.existing ? `Rule already exists for "${m.keyword}"` : `Learned rule: ${m.title}`, 'success');
      else toast('Could not learn rule from narration', 'warning');
    } catch (_) {
      toast('Network error learning rule', 'error');
    }
  };

  // ---------- 6. Command Palette (⌘K) Deep Search ----------
  window.openDeepSearchModal = function () {
    let m = document.getElementById('deep-search-modal');
    if (!m) {
      m = document.createElement('div'); m.id = 'deep-search-modal'; m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:96%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Deep Search (Transactions, TNEB, Tenants)</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('deep-search-modal').classList.remove('open')">&times;</button></div>
      <input id="deep-search-input" class="form-control" placeholder="Search remark, JV #, TNEB service no, or tenant..." oninput="debouncedDeepSearch(this.value)" style="margin-bottom:0.6rem;">
      <div id="deep-search-results" style="max-height:55vh;overflow-y:auto;font-size:0.78rem;color:var(--text-muted);">Type at least 2 characters...</div>
    </div>`;
    m.classList.add('open');
    setTimeout(() => { const i = document.getElementById('deep-search-input'); if (i) i.focus(); }, 60);
  };

  let _dsTimer = null;
  window.debouncedDeepSearch = function (val) {
    clearTimeout(_dsTimer);
    const out = document.getElementById('deep-search-results');
    if (!out) return;
    if (String(val || '').trim().length < 2) { out.textContent = 'Type at least 2 characters...'; return; }
    _dsTimer = setTimeout(async () => {
      try {
        const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.global_deep_search?query=${encodeURIComponent(val)}`), { credentials: 'same-origin' });
        const j = await r.json();
        if (!r.ok || j.exc) { out.textContent = 'Search failed.'; return; }
        const d = j.message || {};
        const parts = [];
        if ((d.transactions || []).length) {
          parts.push('<div style="font-weight:700;margin:0.3rem 0;">Transactions</div>' + d.transactions.map((t) => `<div class="acct-row" style="cursor:pointer;" onclick="document.getElementById('deep-search-modal').classList.remove('open');if(typeof openRefOrDesk==='function') openRefOrDesk('${escJs(t.name)}');"><div><strong>${esc(t.name)}</strong> · ${esc(t.posting_date)}<div style="font-size:0.7rem;color:var(--text-muted);">${esc(t.remark)}</div></div><strong>${esc(inr(t.amount))}</strong></div>`).join(''));
        }
        if ((d.meters || []).length) {
          parts.push('<div style="font-weight:700;margin:0.45rem 0 0.25rem;">TNEB Meters</div>' + d.meters.map((mt) => `<div class="acct-row" style="cursor:pointer;" onclick="document.getElementById('deep-search-modal').classList.remove('open');showTab('tneb');"><strong>${esc(mt.service_no)}</strong><span>${esc(mt.property)} (${esc(mt.owner_company)})</span></div>`).join(''));
        }
        if ((d.tenants || []).length) {
          parts.push('<div style="font-weight:700;margin:0.45rem 0 0.25rem;">Tenants</div>' + d.tenants.map((tn) => `<div class="acct-row" style="cursor:pointer;" onclick="document.getElementById('deep-search-modal').classList.remove('open');openTenantStatementModal('${escJs(tn.name)}');"><strong>${esc(tn.tenant)}</strong><span>${esc(tn.property)} (${esc(inr(tn.monthly_rent))}/mo)</span></div>`).join(''));
        }
        out.innerHTML = parts.length ? parts.join('') : 'No matches found.';
      } catch (_) {
        out.textContent = 'Network error during search.';
      }
    }, 260);
  };
})();
