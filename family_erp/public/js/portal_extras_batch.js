/* Optional Extras UI: Ratio & Liquidity Strip, Portfolio CSV Importer, Inline FX in New Transaction, SMTP Status Check, GyFTR Account Mapping & Preview */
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

  // ---------- 1. Ratio & Liquidity Strip ----------
  window.loadFinancialRatios = async function () {
    const el = document.getElementById('financial-ratios-strip');
    if (!el) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_financial_ratios'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) return;
      const efCls = m.emergency_fund_months >= 6 ? 'var(--success-text)' : (m.emergency_fund_months >= 3 ? 'var(--warning-text)' : 'var(--danger-text)');
      const srCls = m.fy_savings_rate_pct >= 20 ? 'var(--success-text)' : (m.fy_savings_rate_pct >= 0 ? 'var(--text-main)' : 'var(--danger-text)');
      el.innerHTML = `
        <div class="aging-tile" title="Liquid Cash / 6-Mo Median Monthly Burn (${esc(inr(m.monthly_burn_basis))})"><span>Emergency Fund</span><strong style="color:${efCls};">${m.emergency_fund_months} mo</strong></div>
        <div class="aging-tile"><span>Debt-to-Asset</span><strong>${m.debt_to_asset_pct}%</strong></div>
        <div class="aging-tile"><span>FY Savings Rate</span><strong style="color:${srCls};">${m.fy_savings_rate_pct}%</strong></div>
        <div class="aging-tile"><span>Rent Collection</span><strong>${m.rent_collection_pct}%</strong></div>
        <div class="aging-tile"><span>Monthly Rent Run-Rate</span><strong>${esc(inr(m.monthly_rent_run_rate))}</strong></div>`;
      el.style.display = 'grid';
    } catch (_) {}
  };

  // ---------- 2. Zerodha / CAMS / KFintech CSV Portfolio Importer ----------
  window.openHoldingsCsvModal = function () {
    let m = document.getElementById('holdings-csv-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'holdings-csv-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:96%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Import Holdings CSV (Zerodha / CAMS / KFintech)</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('holdings-csv-modal').classList.remove('open')">&times;</button></div>
      <div style="font-size:0.76rem;color:var(--text-muted);margin-bottom:0.55rem;">Upload a holdings CSV export or paste CSV rows below. Columns auto-detected: <code>Instrument/Scheme</code>, <code>Qty/Units</code>, <code>Avg. cost</code>, <code>Cur. val/Market Value</code>, <code>LTP/NAV</code>.</div>
      <div style="display:flex;gap:0.45rem;align-items:center;margin-bottom:0.5rem;flex-wrap:wrap;">
        <input type="file" id="hcsv-file" accept=".csv,text/csv" class="form-control" style="flex:1;" onchange="readHoldingsCsvFile(this)">
        <select id="hcsv-class" class="company-select"><option value="Stocks">Stocks</option><option value="Mutual Fund">Mutual Fund</option><option value="Gold / SGB">Gold / SGB</option><option value="Other">Other</option></select>
      </div>
      <textarea id="hcsv-text" class="form-control" rows="6" placeholder="Instrument,Qty.,Avg. cost,LTP,Cur. val&#10;INFY,10,1450,1800,18000" style="font-family:monospace;font-size:0.74rem;"></textarea>
      <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.75rem;">
        <button type="button" class="btn btn-outline" onclick="document.getElementById('holdings-csv-modal').classList.remove('open')">Cancel</button>
        <button type="button" class="btn btn-primary" onclick="submitHoldingsCsvUI()">Import CSV</button>
      </div>
    </div>`;
    m.classList.add('open');
  };

  window.readHoldingsCsvFile = function (inp) {
    const f = inp && inp.files && inp.files[0];
    if (!f) return;
    const reader = new FileReader();
    reader.onload = () => {
      const ta = document.getElementById('hcsv-text');
      if (ta) ta.value = String(reader.result || '');
    };
    reader.readAsText(f);
  };

  window.submitHoldingsCsvUI = async function () {
    const txt = (document.getElementById('hcsv-text') || {}).value || '';
    const cls = (document.getElementById('hcsv-class') || {}).value || 'Stocks';
    if (!txt.trim()) { toast('Paste or upload CSV data first.', 'warning'); return; }
    const submitBtn = document.querySelector('#holdings-csv-modal button.btn-primary');
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.import_holdings_csv'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ csv_text: txt, asset_class_hint: cls }),
      });
      const j = await r.json();
      const m = j.message || {};
      if (!r.ok || j.exc || !m.ok) { toast('CSV import failed — check headers.', 'error'); return; }
      document.getElementById('holdings-csv-modal').classList.remove('open');
      toast(`Imported ${m.added} new, updated ${m.updated} holding(s)`, 'success');
      if (typeof window.loadManualHoldings === 'function') window.loadManualHoldings();
    } catch (_) {
      toast('Network error importing CSV', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  // ---------- 3. Inline FX Converter inside New Transaction Modal ----------
  window.applyInlineTxFxUI = async function () {
    const amt = Number((document.getElementById('tx-fx-amt') || {}).value || 0);
    const cur = (document.getElementById('tx-fx-cur') || {}).value || 'USD';
    if (amt <= 0) { toast('Enter a foreign amount > 0', 'warning'); return; }
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_fx_rates?refresh=0'), { credentials: 'same-origin' });
      const j = await r.json();
      const rateRaw = ((j.message && j.message.rates) || {})[cur];
      const rate = Number(rateRaw);
      if (!r.ok || j.exc || !Number.isFinite(rate) || rate <= 0) {
        toast(`FX rate for ${cur} is unavailable right now`, 'warning');
        return;
      }
      const inrVal = Math.round(amt * rate * 100) / 100;
      const amtEl = document.getElementById('tx-amount-expr');
      if (amtEl) {
        amtEl.value = String(inrVal);
        if (typeof updateAmountPreview === 'function') updateAmountPreview();
      }
      const descEl = document.getElementById('tx-description');
      const note = `(FX: ${amt} ${cur} @ ₹${rate.toFixed(2)})`;
      if (descEl && !descEl.value.includes('(FX:')) {
        descEl.value = (descEl.value.trim() ? descEl.value.trim() + ' ' : '') + note;
      }
      toast(`Converted ${amt} ${cur} → ${inr(inrVal)}`, 'success');
    } catch (_) {
      toast('Could not fetch FX rates', 'error');
    }
  };

  // ---------- 4. SMTP / Email Digest Readiness Banner ----------
  window.checkEmailDigestStatusInto = async function (targetElId) {
    const el = document.getElementById(targetElId);
    if (!el) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_email_digest_status'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (m.configured) {
        el.innerHTML = `<span style="color:var(--success-text);font-size:0.75rem;">&#10003; Outgoing email ready (${esc(m.default_account.email_id || m.default_account.name)})</span>`;
      } else {
        const safeSetupUrl = (typeof _core.safeUrl === 'function') ? _core.safeUrl(m.setup_url) : '';
        const linkHtml = safeSetupUrl
          ? ` <a href="${esc(safeSetupUrl)}" target="_blank" rel="noopener" style="color:var(--primary);text-decoration:underline;">Configure SMTP &rarr;</a>`
          : '';
        el.innerHTML = `<span style="color:var(--warning-text);font-size:0.75rem;">&#9888; No default outgoing Email Account configured yet.${linkHtml}</span>`;
      }
    } catch (_) {}
  };

  // ---------- 5. GyFTR Voucher Account Mapping & Preview Modal ----------
  window.openGyftrConfigModal = async function () {
    let m = document.getElementById('gyftr-config-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'gyftr-config-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:96%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">GyFTR Voucher Account Mapping &amp; Tester</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('gyftr-config-modal').classList.remove('open')">&times;</button></div>
      <div id="gyftr-config-body" style="font-size:0.8rem;color:var(--text-muted);">Loading accounts...</div>
    </div>`;
    m.classList.add('open');

    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_gyftr_config'), { credentials: 'same-origin' });
      const j = await r.json();
      const cfg = j.message || {};
      const body = document.getElementById('gyftr-config-body');
      if (!r.ok || j.exc || !cfg.ok) {
        if (body) body.textContent = 'Failed to load GyFTR config.';
        return;
      }
      if (!body) return;

      const vOpts = (cfg.asset_accounts || []).map((a) => `<option value="${esc(a.name)}"${a.name === cfg.voucher_account ? ' selected' : ''}>${esc(a.account_name || a.name)}</option>`).join('');
      const dOpts = (cfg.income_accounts || []).map((a) => `<option value="${esc(a.name)}"${a.name === cfg.discount_account ? ' selected' : ''}>${esc(a.account_name || a.name)}</option>`).join('');

      body.innerHTML = `
      <div style="font-size:0.75rem;margin-bottom:0.65rem;">Maps GyFTR gift card purchases from <code>gifts@gyftr.com</code> to your voucher asset &amp; instant discount/cashback income accounts.</div>
      <div class="form-field"><label>Voucher Asset Account</label><select id="gyftr-v-acct" class="form-control">${vOpts}</select></div>
      <div class="form-field"><label>Discount / Cashback Income Account</label><select id="gyftr-d-acct" class="form-control">${dOpts}</select></div>
      ${cfg.can_write ? `<div style="display:flex;justify-content:flex-end;margin-bottom:0.85rem;"><button type="button" class="btn btn-primary" onclick="saveGyftrConfigUI()">Save Mapping</button></div>` : ''}
      <div style="border-top:1px solid var(--border-color);padding-top:0.7rem;">
        <div style="font-weight:700;color:var(--text-main);margin-bottom:0.35rem;">Test Parser with Sample Email</div>
        <input id="gyftr-test-subj" class="form-control" placeholder="Subject (e.g. Your GyFTR Order Confirmation - Amazon)" style="margin-bottom:0.4rem;">
        <textarea id="gyftr-test-body" class="form-control" rows="3" placeholder="Paste email text (Order ID, Face Value ₹1000, Discount ₹50, Amount Paid ₹950)..." style="margin-bottom:0.4rem;"></textarea>
        <button type="button" class="btn btn-outline" style="padding:0.25rem 0.6rem;font-size:0.76rem;" onclick="testGyftrParserUI()">Preview Parse</button>
        <div id="gyftr-test-out" style="margin-top:0.5rem;font-size:0.76rem;"></div>
      </div>`;
    } catch (_) {
      const body = document.getElementById('gyftr-config-body');
      if (body) body.textContent = 'Network error loading GyFTR config.';
    }
  };

  window.saveGyftrConfigUI = async function () {
    const v = (document.getElementById('gyftr-v-acct') || {}).value || '';
    const d = (document.getElementById('gyftr-d-acct') || {}).value || '';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_gyftr_config'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ voucher_account: v, discount_account: d }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) toast('GyFTR mapping saved!', 'success');
      else toast('Failed to save GyFTR mapping', 'error');
    } catch (_) {
      toast('Network error saving GyFTR mapping', 'error');
    }
  };

  window.testGyftrParserUI = async function () {
    const subj = (document.getElementById('gyftr-test-subj') || {}).value || '';
    const body = (document.getElementById('gyftr-test-body') || {}).value || '';
    const out = document.getElementById('gyftr-test-out');
    if (!out) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.preview_gyftr_email_parse'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ subject: subj, body }),
      });
      const j = await r.json();
      const m = j.message || {};
      if (!r.ok || j.exc || !m.ok) { out.innerHTML = `<span style="color:var(--warning-text);">${esc(m.message || 'Parse failed.')}</span>`; return; }
      const p = m.parsed || {};
      out.innerHTML = `<div style="padding:0.45rem 0.6rem;border:1px solid var(--border-color);border-radius:7px;background:var(--bg-soft);color:var(--text-main);">
      <strong>${esc(p.brand || 'Voucher')}</strong>${p.order_id ? ` · Order ${esc(p.order_id)}` : ''}<br>
      Dr <strong>${esc(m.voucher_account)}</strong>: ${esc(inr(p.face_value))}<br>
      Cr <strong>Bank/Card</strong>: ${esc(inr(p.amount_paid))}${p.discount > 0 ? `<br>Cr <strong>${esc(m.discount_account)}</strong>: ${esc(inr(p.discount))}` : ''}
    </div>`;
    } catch (_) {
      out.innerHTML = '<span style="color:var(--danger-text);">Network error testing parser.</span>';
    }
  };

  // ---------- 6. 1-Click Budget Seeder, Noise Log Cleaner & Forecast-Only Recurring Manager ----------
  window.seedBudgetsFromMedianUI = async function () {
    if (!(await portalConfirm('Create starter Monthly Budgets from your top 10 expense categories (using 6-month history, skipping excluded categories)?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.seed_budgets_from_median'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ top_n: 10 }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to seed budgets', 'error'); return; }
      const cnt = (j.message && j.message.created_count) || 0;
      toast(`Created ${cnt} starter monthly budget(s)`, cnt > 0 ? 'success' : 'info');
      if (typeof window.loadBudgets === 'function') window.loadBudgets();
    } catch (_) {
      toast('Error seeding budgets', 'error');
    }
  };

  window.clearNoiseLogsUI = async function () {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.clear_noise_unmatched_logs'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to clear noise logs', 'error'); return; }
      const cnt = (j.message && j.message.deleted) || 0;
      toast(`Cleared ${cnt} Google/forwarding noise log(s)`, cnt > 0 ? 'success' : 'info');
      if (typeof window.loadStatementData === 'function') window.loadStatementData();
    } catch (_) {
      toast('Error clearing noise logs', 'error');
    }
  };

  window.openForecastOnlyModal = async function () {
    let m = document.getElementById('forecast-only-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'forecast-only-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:96%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Forecast-Only Recurring Rules</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('forecast-only-modal').classList.remove('open')">&times;</button></div>
      <div style="font-size:0.75rem;color:var(--text-muted);margin-bottom:0.65rem;">Checked rules are used <strong>only for Cash Flow / Fund Flow</strong> and will NOT auto-post duplicate Journal Entries (best for items arriving in auto-imported bank statements).</div>
      <div id="forecast-only-list" style="display:grid;gap:0.3rem;max-height:55vh;overflow-y:auto;font-size:0.78rem;">Loading rules...</div>
    </div>`;
    m.classList.add('open');

    const body = document.getElementById('forecast-only-list');
    try {
      const [rr, fr] = await Promise.all([
        fetch(_apiUrl('/api/method/family_erp.api.portal.list_recurring_rules'), { credentials: 'same-origin' }),
        fetch(_apiUrl('/api/method/family_erp.api.portal.get_forecast_only_rules'), { credentials: 'same-origin' }),
      ]);
      const rj = await rr.json();
      const fj = await fr.json();
      if (!body) return;
      if (!rr.ok || rj.exc || !fr.ok || fj.exc) {
        body.innerHTML = '<div style="color:var(--danger-text);">Failed to load recurring rules.</div>';
        return;
      }
      const rules = (rj.message && (rj.message.rules || rj.message.items)) || [];
      const foSet = new Set((fj.message && fj.message.rules) || []);
      const canW = Boolean(fj.message && fj.message.can_write);
      if (!rules.length) {
        body.innerHTML = '<div style="color:var(--text-muted);">No recurring rules configured.</div>';
        return;
      }
      body.innerHTML = rules.map((r) => {
        const checked = foSet.has(r.name);
        return `<label style="display:flex;align-items:center;gap:0.5rem;padding:0.38rem 0.55rem;border:1px solid var(--border-color);border-radius:7px;background:var(--bg-soft);cursor:pointer;">
        <input type="checkbox" ${checked ? 'checked' : ''} ${canW ? '' : 'disabled'} onchange="toggleForecastOnlyRuleUI('${escJs(r.name)}', this.checked, this)">
        <span style="flex:1;min-width:0;"><strong>${esc(r.rule_name || r.name)}</strong><div style="font-size:0.7rem;color:var(--text-muted);">${esc(r.tx_type)} · ${esc(r.frequency)} · ${esc(inr(r.amount))}</div></span>
        <span class="acct-group-badge">${checked ? 'Forecast Only' : 'Auto-Post'}</span>
      </label>`;
      }).join('');
    } catch (_) {
      if (body) body.innerHTML = '<div style="color:var(--danger-text);">Network error loading rules.</div>';
    }
  };

  window.toggleForecastOnlyRuleUI = async function (ruleName, isFo, chkEl) {
    const labelEl = chkEl && chkEl.closest ? chkEl.closest('label') : null;
    const badgeEl = labelEl ? labelEl.querySelector('.acct-group-badge') : null;
    if (chkEl) chkEl.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.toggle_forecast_only_rule'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ rule_name: ruleName, forecast_only: isFo ? 1 : 0 }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) {
        if (badgeEl) badgeEl.textContent = isFo ? 'Forecast Only' : 'Auto-Post';
        toast(isFo ? 'Marked Forecast-Only (no auto-post)' : 'Re-enabled Auto-Post', 'success');
        if (typeof window.loadRecurringRules === 'function') window.loadRecurringRules();
      } else {
        if (chkEl) chkEl.checked = !isFo;
        toast('Failed to update rule mode', 'error');
      }
    } catch (_) {
      if (chkEl) chkEl.checked = !isFo;
      toast('Network error updating rule mode', 'error');
    } finally {
      if (chkEl) chkEl.disabled = false;
    }
  };

  // ---------- 7. Property Yield & Per-Property Annual Expense Summary (24a) ----------
  window.loadPropertyYieldSummary = async function (fy) {
    const wrap = document.getElementById('property-yield-body');
    const badge = document.getElementById('property-yield-fy-badge');
    if (!wrap) return;
    wrap.innerHTML = '<div style="color:var(--text-muted);font-size:0.8rem;">Computing property yield &amp; annual expenses...</div>';
    try {
      const qs = fy ? `?fy=${encodeURIComponent(fy)}` : '';
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_property_yield_summary${qs}`), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) { wrap.innerHTML = 'Could not load property yield.'; return; }
      if (badge) badge.textContent = m.fy || '';
      const t = m.totals || {};
      const rows = (m.properties || []).filter((p) => p.annual_rent > 0 || p.tax_and_maint > 0 || p.tneb_amount > 0);
      const ownersHtml = (m.owners || []).length > 1
        ? `<div style="display:flex;gap:0.4rem;flex-wrap:wrap;margin-bottom:0.6rem;">${m.owners.map((o) => `<span class="acct-group-badge">${esc(o.owner_company)} (${o.property_count}): Rent <strong>${esc(inr(o.annual_rent))}</strong> · EB ${esc(inr(o.tneb_amount))}</span>`).join('')}</div>`
        : '';
      wrap.innerHTML = `
        <div class="aging-strip" style="margin-bottom:0.6rem;">
          <div class="aging-tile"><span>Annual Rent (${esc(m.fy)})</span><strong style="color:var(--success-text);">${esc(inr(t.annual_rent))}</strong></div>
          <div class="aging-tile"><span>Tax &amp; Maint (GL)</span><strong style="color:var(--danger-text);">${esc(inr(t.tax_and_maint))}</strong></div>
          <div class="aging-tile"><span>TNEB Total (All Meters)</span><strong>${esc(inr(t.tneb_amount))}</strong></div>
          <div class="aging-tile"><span>Net Rental Income</span><strong>${esc(inr(t.net_income))}</strong></div>
        </div>
        ${ownersHtml}
        <div class="stmt-rows-table-wrap"><table class="statement-table">
          <thead><tr><th>Property</th><th>Owner</th><th class="num">Annual Rent</th><th class="num">Tax / Maint</th><th class="num">TNEB (FY)</th><th class="num">Net Inc</th><th class="num">Yield</th><th class="num">Due</th></tr></thead>
          <tbody>${rows.map((p) => `<tr>
            <td><strong>${esc(p.property)}</strong></td>
            <td style="font-size:0.74rem;color:var(--text-muted);">${esc(p.owner_company)}</td>
            <td class="num" style="color:var(--success-text);">${esc(inr(p.annual_rent))}${p.rent_source === 'Recurring' ? ' <small style="color:var(--text-muted);">(est)</small>' : ''}</td>
            <td class="num">${esc(inr(p.tax_and_maint))}</td>
            <td class="num">${esc(inr(p.tneb_amount))}<div style="font-size:0.68rem;color:var(--text-muted);">${p.tneb_units}u</div></td>
            <td class="num" style="font-weight:700;">${esc(inr(p.net_income))}</td>
            <td class="num">${p.yield_pct != null ? `<strong>${esc(p.yield_pct)}%</strong>` : '<span style="color:var(--text-muted);font-size:0.72rem;">Add in Holdings</span>'}</td>
            <td class="num"><button type="button" class="btn btn-outline" style="padding:0.12rem 0.4rem;font-size:0.68rem;white-space:nowrap;" data-owner="${esc(p.owner_company || '')}" data-desc="${esc('Maintenance - ' + (p.property || ''))}" onclick="typeof openOnBehalfDueModal==='function' && openOnBehalfDueModal(this.dataset.owner, 0, this.dataset.desc)">On Behalf</button></td>
          </tr>`).join('')}</tbody>
        </table></div>
        <div class="stmt-rows-mobile-cards">${rows.map((p) => `<div class="acct-row" style="justify-content:space-between;gap:0.4rem;">
          <div><strong>${esc(p.property)}</strong><div style="font-size:0.7rem;color:var(--text-muted);">${esc(p.owner_company)} · EB ${esc(inr(p.tneb_amount))}</div></div>
          <div style="text-align:right;"><strong style="color:var(--success-text);">${esc(inr(p.annual_rent))}</strong><div style="font-size:0.7rem;">Net ${esc(inr(p.net_income))}</div></div>
        </div>`).join('')}</div>`;
    } catch (_) {
      wrap.innerHTML = 'Error loading property yield.';
    }
  };
})();
