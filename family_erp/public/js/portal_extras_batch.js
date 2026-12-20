/* Optional Extras UI: Ratio & Liquidity Strip, Portfolio CSV Importer, Inline FX in New Transaction, SMTP Status Check, GyFTR Account Mapping & Preview */
(function () {
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function inr(n) {
    const v = Number(n || 0);
    return (v < 0 ? '-₹' : '₹') + Math.abs(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function getCsrf() {
    return (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || ''));
  }
  function toast(msg, type) {
    if (typeof window.showToast === 'function') window.showToast(msg, type || 'info');
  }

  // ---------- 1. Ratio & Liquidity Strip ----------
  window.loadFinancialRatios = async function () {
    const el = document.getElementById('financial-ratios-strip');
    if (!el) return;
    try {
      const r = await fetch('/api/method/family_erp.api.portal.get_financial_ratios', { credentials: 'same-origin' });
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
    try {
      const r = await fetch('/api/method/family_erp.api.portal.import_holdings_csv', {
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
    }
  };

  // ---------- 3. Inline FX Converter inside New Transaction Modal ----------
  window.applyInlineTxFxUI = async function () {
    const amt = Number((document.getElementById('tx-fx-amt') || {}).value || 0);
    const cur = (document.getElementById('tx-fx-cur') || {}).value || 'USD';
    if (amt <= 0) { toast('Enter a foreign amount > 0', 'warning'); return; }
    try {
      const r = await fetch('/api/method/family_erp.api.portal.get_fx_rates?refresh=0', { credentials: 'same-origin' });
      const j = await r.json();
      const rate = Number(((j.message && j.message.rates) || {})[cur] || 1);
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
      const r = await fetch('/api/method/family_erp.api.portal.get_email_digest_status', { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (m.configured) {
        el.innerHTML = `<span style="color:var(--success-text);font-size:0.75rem;">&#10003; Outgoing email ready (${esc(m.default_account.email_id || m.default_account.name)})</span>`;
      } else {
        el.innerHTML = `<span style="color:var(--warning-text);font-size:0.75rem;">&#9888; No default outgoing Email Account configured yet. <a href="${esc(m.setup_url)}" target="_blank" rel="noopener" style="color:var(--primary);text-decoration:underline;">Configure SMTP &rarr;</a></span>`;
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

    const r = await fetch('/api/method/family_erp.api.portal.get_gyftr_config', { credentials: 'same-origin' });
    const j = await r.json();
    const cfg = j.message || {};
    const body = document.getElementById('gyftr-config-body');
    if (!body || !cfg.ok) return;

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
  };

  window.saveGyftrConfigUI = async function () {
    const v = (document.getElementById('gyftr-v-acct') || {}).value || '';
    const d = (document.getElementById('gyftr-d-acct') || {}).value || '';
    const r = await fetch('/api/method/family_erp.api.portal.save_gyftr_config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
      credentials: 'same-origin',
      body: JSON.stringify({ voucher_account: v, discount_account: d }),
    });
    if (r.ok) toast('GyFTR mapping saved!', 'success');
    else toast('Failed to save GyFTR mapping', 'error');
  };

  window.testGyftrParserUI = async function () {
    const subj = (document.getElementById('gyftr-test-subj') || {}).value || '';
    const body = (document.getElementById('gyftr-test-body') || {}).value || '';
    const out = document.getElementById('gyftr-test-out');
    if (!out) return;
    const r = await fetch(`/api/method/family_erp.api.portal.preview_gyftr_email_parse?subject=${encodeURIComponent(subj)}&body=${encodeURIComponent(body)}`, { credentials: 'same-origin' });
    const j = await r.json();
    const m = j.message || {};
    if (!m.ok) { out.innerHTML = `<span style="color:var(--warning-text);">${esc(m.message || 'Parse failed.')}</span>`; return; }
    const p = m.parsed || {};
    out.innerHTML = `<div style="padding:0.45rem 0.6rem;border:1px solid var(--border-color);border-radius:7px;background:var(--bg-soft);color:var(--text-main);">
      <strong>${esc(p.brand || 'Voucher')}</strong>${p.order_id ? ` · Order ${esc(p.order_id)}` : ''}<br>
      Dr <strong>${esc(m.voucher_account)}</strong>: ${esc(inr(p.face_value))}<br>
      Cr <strong>Bank/Card</strong>: ${esc(inr(p.amount_paid))}${p.discount > 0 ? `<br>Cr <strong>${esc(m.discount_account)}</strong>: ${esc(inr(p.discount))}` : ''}
    </div>`;
  };
})();
