/* Family ERP Portal Extras — modular UI features loaded from /assets/family_erp/js/portal_extras.js */
(function () {
  const _core = window.FamilyPortalCore || {};
  const esc = _core.esc || ((s) => (typeof escHtml === 'function' ? escHtml(s) : String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))));
  const escJs = _core.escJs || ((s) => (typeof escJsAttr === 'function' ? escJsAttr(s) : esc(String(s ?? '').replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r/g, '\\r').replace(/\n/g, '\\n'))));
  const inr = _core.inr || ((n) => (typeof fmtInr === 'function' ? fmtInr(n) : '₹' + Number(n || 0).toFixed(2)));
  const getCsrf = _core.getCsrf || (() => (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || '')));
  const toast = _core.toast || ((m, t) => (typeof showToast === 'function' ? showToast(m, t) : console.log(t, m)));
  const localIsoDate = _core.localIsoDate || ((d) => (typeof window.localIsoDate === 'function' ? window.localIsoDate(d) : (() => { const dt = d instanceof Date ? d : new Date(); return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`; })()));
  const localIsoMonth = _core.localIsoMonth || ((d) => (typeof window.localIsoMonth === 'function' ? window.localIsoMonth(d) : (() => { const dt = d instanceof Date ? d : new Date(); return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}`; })()));

  // ---------- 1. Pending Inbox: Re-run Rules & Quick +Rule & JE Transfer Matches ----------
  window.rerunRulesOnPendingUI = async function () {
    try {
      const res = await _stmtPost('rerun_rules_on_pending', {});
      toast(`Scanned ${res.scanned || 0} pending rows · updated ${res.updated || 0} (${res.skipped || 0} skipped)`, 'success');
      if (typeof loadStatementData === 'function') await loadStatementData();
    } catch (e) {
      toast(e.message || 'Failed to re-run rules', 'error');
    }
  };

  window.openRuleFromPendingRow = function (rowName) {
    const r = (typeof pendingRowsCache !== 'undefined' ? pendingRowsCache : []).find((x) => x.name === rowName);
    if (!r || typeof openRuleEditorModal !== 'function') return;
    const words = String(r.narration || '').replace(/[^a-zA-Z0-9\s]/g, ' ').trim().split(/\s+/).slice(0, 3).join(' ');
    openRuleEditorModal(null, {
      title: words || 'New Statement Rule',
      match_all: 1,
      triggers: [
        { trigger_type: 'description_contains', trigger_value: words || String(r.narration || '').slice(0, 30), invert: 0 },
      ],
      actions: [
        {
          action_type: r.tx_type === 'Income' ? 'set_source_account' : 'set_destination_account',
          action_value: r.suggested_account || '',
        },
      ],
      log_name: r.log_name || '',
    });
  };

  window.loadExistingJeMatchesIntoPanel = async function () {
    const panel = document.getElementById('pending-transfer-pairs-panel');
    if (!panel) return;
    try {
      const data = await _stmtGet('find_transfer_je_matches', { days_window: 3 });
      const hits = data.matches || [];
      const existing = document.getElementById('pending-je-matches-box');
      if (existing) existing.remove();
      const box = document.createElement('div');
      box.id = 'pending-je-matches-box';
      box.style.cssText = 'margin-top:0.55rem;padding-top:0.5rem;border-top:1px dashed #93c5fd;';
      if (!hits.length) {
        box.innerHTML = '<div style="font-size:0.72rem;color:var(--text-muted);">No pending rows match existing submitted Journal Entries (±3 days).</div>';
      } else {
        box.innerHTML = `<div style="font-size:0.75rem;font-weight:700;margin-bottom:0.25rem;">${hits.length} Match${hits.length === 1 ? '' : 'es'} vs Existing Submitted JEs</div>` +
          hits.slice(0, 15).map((m) => `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;padding:0.28rem 0;border-top:1px solid #dbeafe;flex-wrap:wrap;font-size:0.72rem;">
            <div style="min-width:0;"><strong>${esc(inr(m.amount))}</strong> · ${(typeof _acctLinkHtml === 'function') ? _acctLinkHtml(m.target_account, m.target_account, true) : esc(m.target_account)} (${esc(m.tx_date)}) ↔ <button type="button" class="acct-link-btn" onclick="openRefOrDesk('${escJs(m.je_name)}')"><strong>${esc(m.je_name)}</strong></button> (${(typeof _acctLinkHtml === 'function') ? _acctLinkHtml(m.je_account, m.je_account, true) : esc(m.je_account)}, ${esc(m.je_date)})<div style="color:var(--text-muted);font-size:0.68rem;">${esc(m.narration)}</div></div>
            ${data.can_write ? `<button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;color:#b45309;" onclick="bulkSkipSelectedPendingRows(['${escJs(m.row_name)}'])">Skip Duplicate</button>` : ''}
          </div>`).join('');
      }
      panel.appendChild(box);
    } catch (_) {}
  };

  // ---------- 2. Shared TNEB Meter helper & Mark Rent Paid ----------
  window.populateLeaseMeterOptions = function (propName, selectedServiceNo) {
    const sel = document.getElementById('lease-eb-service-no');
    if (!sel) return;
    const map = (typeof leaseCache !== 'undefined' && leaseCache.eb_services_by_property) || {};
    const list = map[propName] || [];
    const opts = ['<option value="">(None / Primary property meter)</option>'].concat(
      list.map((s) => `<option value="${esc(s.service_no)}">${esc(s.service_no)}${s.meter_label ? ' · ' + esc(s.meter_label) : ''}${s.consumer_name ? ' (' + esc(s.consumer_name) + ')' : ''}</option>`)
    );
    if (selectedServiceNo && !list.some((s) => s.service_no === selectedServiceNo)) {
      opts.push(`<option value="${esc(selectedServiceNo)}">${esc(selectedServiceNo)}</option>`);
    }
    sel.innerHTML = opts.join('');
    sel.value = selectedServiceNo || '';

    // Also populate portion datalist for this property
    const pdl = document.getElementById('lease-portion-datalist');
    if (pdl) {
      const pmap = (typeof leaseCache !== 'undefined' && leaseCache.portions_by_property) || {};
      pdl.innerHTML = (pmap[propName] || []).map((p) => `<option value="${esc(p.portion_label)}"></option>`).join('');
    }
  };

  window.applySelectedPortionDefaults = function (portionLabel) {
    const propName = document.getElementById('lease-property')?.value || '';
    const pmap = (typeof leaseCache !== 'undefined' && leaseCache.portions_by_property) || {};
    const pt = (pmap[propName] || []).find((p) => String(p.portion_label || '').trim() === String(portionLabel || '').trim());
    if (!pt) return;
    if (pt.eb_service_no) {
      const snEl = document.getElementById('lease-eb-service-no');
      if (snEl) snEl.value = pt.eb_service_no;
    }
    if (pt.eb_split_mode) {
      const mEl = document.getElementById('lease-eb-split-mode');
      if (mEl) mEl.value = pt.eb_split_mode;
    }
    const pctEl = document.getElementById('lease-eb-share-pct');
    if (pctEl) pctEl.value = pt.eb_share_pct || 0;
  };

  // ---------- 6. Edit Property & Portions Modal ----------
  function _ensurePropertyEditModal() {
    let modal = document.getElementById('property-edit-modal');
    if (modal) return modal;
    modal = document.createElement('div');
    modal.id = 'property-edit-modal';
    modal.className = 'modal-backdrop';
    modal.onclick = (e) => { if (e.target === modal) closePropertyEditModal(); };
    modal.innerHTML = `<div class="modal-dialog" style="max-width:700px;width:96%;">
      <div class="modal-header">
        <h3 id="prop-edit-title" style="margin:0;font-size:1.05rem;font-weight:700;">Edit Property</h3>
        <button type="button" class="btn btn-outline" style="padding:0.25rem 0.6rem;" onclick="closePropertyEditModal()">&times;</button>
      </div>
      <form id="prop-edit-form" onsubmit="submitPropertyEditForm(event)" style="max-height:78vh;overflow-y:auto;display:grid;gap:0.75rem;padding-right:0.2rem;">
        <input type="hidden" id="pe-name">
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:0.55rem;">
          <div class="form-field" style="margin:0;">
            <label for="pe-owner">Owner Company</label>
            <input type="text" id="pe-owner" class="form-control" disabled>
          </div>
          <div class="form-field" style="margin:0;">
            <label for="pe-managed-by">Managed By Company</label>
            <input type="text" id="pe-managed-by" class="form-control" placeholder="(defaults to Owner)">
          </div>
          <div class="form-field" style="margin:0;">
            <label for="pe-tneb-payer">TNEB Payer Company</label>
            <input type="text" id="pe-tneb-payer" class="form-control" placeholder="(defaults to Managed By)">
          </div>
          <div class="form-field" style="margin:0;">
            <label for="pe-type">Property Type</label>
            <select id="pe-type" class="form-control">
              <option value="Independent House">Independent House</option>
              <option value="Flat">Flat</option>
              <option value="Commercial">Commercial</option>
              <option value="Plot">Plot</option>
            </select>
          </div>
          <div class="form-field" style="margin:0;">
            <label for="pe-prop-tax">Property Tax No</label>
            <input type="text" id="pe-prop-tax" class="form-control">
          </div>
          <div class="form-field" style="margin:0;">
            <label for="pe-water-tax">Water Tax No</label>
            <input type="text" id="pe-water-tax" class="form-control">
          </div>
          <div class="form-field" style="margin:0;">
            <label for="pe-water-no">Water Consumer No</label>
            <input type="text" id="pe-water-no" class="form-control">
          </div>
          <label style="display:flex;align-items:center;gap:0.4rem;font-size:0.82rem;padding-top:1.3rem;">
            <input type="checkbox" id="pe-active" checked> Active
          </label>
        </div>
        <div class="form-field" style="margin:0;">
          <label for="pe-address">Address</label>
          <textarea id="pe-address" class="form-control" rows="2"></textarea>
        </div>

        <div style="border:1px solid var(--border-color);border-radius:8px;padding:0.65rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.45rem;">
            <strong style="font-size:0.83rem;">TNEB Meters</strong>
            <button type="button" class="btn btn-outline" style="padding:0.18rem 0.5rem;font-size:0.74rem;" onclick="addPropMeterRow()">+ Add Meter</button>
          </div>
          <div id="pe-meters-rows" style="display:grid;gap:0.4rem;"></div>
        </div>

        <div style="border:1px solid var(--border-color);border-radius:8px;padding:0.65rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.45rem;">
            <strong style="font-size:0.83rem;">Portions / Units</strong>
            <button type="button" class="btn btn-outline" style="padding:0.18rem 0.5rem;font-size:0.74rem;" onclick="addPropPortionRow()">+ Add Portion</button>
          </div>
          <div id="pe-portions-rows" style="display:grid;gap:0.4rem;"></div>
        </div>

        <div style="display:flex;justify-content:flex-end;gap:0.5rem;padding-top:0.4rem;border-top:1px solid var(--border-color);">
          <button type="button" class="btn btn-outline" onclick="closePropertyEditModal()">Cancel</button>
          <button type="submit" id="pe-save-btn" class="btn btn-primary">Save Property</button>
        </div>
      </form>
    </div>`;
    document.body.appendChild(modal);
    return modal;
  }

  function _collectCurrentMeterNumbers() {
    return Array.from(document.querySelectorAll('#pe-meters-rows .pe-meter-sn'))
      .map((el) => el.value.trim())
      .filter(Boolean);
  }

  window.addPropMeterRow = function (row) {
    const r = row || { service_no: '', consumer_name: '', meter_label: '', is_active: 1 };
    const wrap = document.getElementById('pe-meters-rows');
    if (!wrap) return;
    const div = document.createElement('div');
    div.className = 'pe-meter-row';
    div.style.cssText = 'display:grid;grid-template-columns:1.2fr 1.2fr 1fr auto auto;gap:0.35rem;align-items:center;';
    div.innerHTML = `<input type="text" class="form-control pe-meter-sn" placeholder="Service No *" value="${esc(r.service_no)}" style="font-size:0.76rem;padding:0.25rem 0.4rem;" oninput="refreshPortionMeterSelects()">
      <input type="text" class="form-control pe-meter-consumer" placeholder="Consumer Name" value="${esc(r.consumer_name)}" style="font-size:0.76rem;padding:0.25rem 0.4rem;">
      <input type="text" class="form-control pe-meter-label" placeholder="Floor / Label" value="${esc(r.meter_label)}" style="font-size:0.76rem;padding:0.25rem 0.4rem;">
      <label style="font-size:0.72rem;white-space:nowrap;"><input type="checkbox" class="pe-meter-active"${r.is_active ? ' checked' : ''}> On</label>
      <button type="button" class="btn btn-outline" style="padding:0.15rem 0.4rem;font-size:0.72rem;color:#dc2626;" onclick="this.parentElement.remove();refreshPortionMeterSelects()">&times;</button>`;
    wrap.appendChild(div);
    refreshPortionMeterSelects();
  };

  window.refreshPortionMeterSelects = function () {
    const sns = Array.from(new Set(_collectCurrentMeterNumbers()));
    document.querySelectorAll('#pe-portions-rows .pe-portion-sn').forEach((sel) => {
      const prev = sel.value || sel.dataset.initVal || '';
      const opts = ['<option value="">(No meter)</option>'].concat(
        sns.map((sn) => `<option value="${esc(sn)}">${esc(sn)}</option>`)
      );
      if (prev && !sns.includes(prev)) opts.push(`<option value="${esc(prev)}">${esc(prev)}</option>`);
      sel.innerHTML = opts.join('');
      sel.value = prev;
      delete sel.dataset.initVal;
    });
  };

  window.addPropPortionRow = function (row) {
    const p = row || { portion_label: '', portion_type: 'Residential', eb_service_no: '', eb_split_mode: 'Individual', eb_share_pct: 0, is_active: 1 };
    const wrap = document.getElementById('pe-portions-rows');
    if (!wrap) return;
    const div = document.createElement('div');
    div.className = 'pe-portion-row';
    div.style.cssText = 'display:grid;grid-template-columns:1.2fr 0.9fr 1fr 0.95fr 0.6fr auto auto;gap:0.3rem;align-items:center;';
    div.innerHTML = `<input type="text" class="form-control pe-portion-label" placeholder="Portion (e.g. Ground Floor)" value="${esc(p.portion_label)}" style="font-size:0.75rem;padding:0.25rem 0.4rem;">
      <select class="form-control pe-portion-type" style="font-size:0.74rem;padding:0.24rem 0.3rem;">
        <option value="Residential"${p.portion_type === 'Residential' ? ' selected' : ''}>Residential</option>
        <option value="Commercial"${p.portion_type === 'Commercial' ? ' selected' : ''}>Commercial</option>
        <option value="Parking"${p.portion_type === 'Parking' ? ' selected' : ''}>Parking</option>
        <option value="Other"${p.portion_type === 'Other' ? ' selected' : ''}>Other</option>
      </select>
      <select class="form-control pe-portion-sn" data-init-val="${esc(p.eb_service_no || '')}" style="font-size:0.74rem;padding:0.24rem 0.3rem;"></select>
      <select class="form-control pe-portion-mode" style="font-size:0.74rem;padding:0.24rem 0.3rem;">
        <option value="Individual"${p.eb_split_mode === 'Individual' ? ' selected' : ''}>Individual</option>
        <option value="Sub-meter"${p.eb_split_mode === 'Sub-meter' ? ' selected' : ''}>Sub-meter</option>
        <option value="Equal Split"${p.eb_split_mode === 'Equal Split' ? ' selected' : ''}>Equal Split</option>
        <option value="Percentage"${p.eb_split_mode === 'Percentage' ? ' selected' : ''}>Percentage</option>
      </select>
      <input type="number" step="0.1" min="0" max="100" class="form-control pe-portion-pct" placeholder="%" value="${p.eb_share_pct || 0}" style="font-size:0.74rem;padding:0.24rem 0.3rem;">
      <label style="font-size:0.72rem;white-space:nowrap;"><input type="checkbox" class="pe-portion-active"${p.is_active ? ' checked' : ''}> On</label>
      <button type="button" class="btn btn-outline" style="padding:0.15rem 0.4rem;font-size:0.72rem;color:#dc2626;" onclick="this.parentElement.remove()">&times;</button>`;
    wrap.appendChild(div);
    refreshPortionMeterSelects();
  };

  window.openPropertyEditModal = async function (propName) {
    const modal = _ensurePropertyEditModal();
    document.getElementById('prop-edit-title').textContent = `Edit Property: ${propName}`;
    document.getElementById('pe-meters-rows').innerHTML = '';
    document.getElementById('pe-portions-rows').innerHTML = '';
    const nw = document.getElementById('pe-prop-name-wrap');
    if (nw) nw.style.display = 'none';
    const ni = document.getElementById('pe-prop-name-input');
    if (ni) ni.required = false;
    const oe = document.getElementById('pe-owner');
    if (oe && oe.tagName === 'SELECT') {
      const inp = document.createElement('input');
      inp.type = 'text'; inp.id = 'pe-owner'; inp.className = 'form-control'; inp.disabled = true;
      oe.replaceWith(inp);
    }
    modal.classList.add('open');
    try {
      const res = await _stmtGet('get_property_details', { property_name: propName });
      const p = res.property || {};
      document.getElementById('pe-name').value = p.name || '';
      document.getElementById('pe-owner').value = p.owner_company || '';
      const mbEl = document.getElementById('pe-managed-by');
      if (mbEl) mbEl.value = p.managed_by_company || '';
      const tpEl = document.getElementById('pe-tneb-payer');
      if (tpEl) tpEl.value = p.tneb_payer_company || '';
      document.getElementById('pe-type').value = p.property_type || 'Independent House';
      document.getElementById('pe-prop-tax').value = p.property_tax_assessment_no || '';
      document.getElementById('pe-water-tax').value = p.water_tax_assessment_no || '';
      document.getElementById('pe-water-no').value = p.water_consumer_no || '';
      document.getElementById('pe-active').checked = Boolean(p.is_active);
      document.getElementById('pe-address').value = p.address || '';
      (p.eb_services || []).forEach((m) => addPropMeterRow(m));
      (p.portions || []).forEach((pt) => addPropPortionRow(pt));
      if (!(p.portions || []).length) addPropPortionRow();
    } catch (e) {
      toast(e.message || 'Failed to load property details', 'error');
      closePropertyEditModal();
    }
  };

  window.closePropertyEditModal = function () {
    const m = document.getElementById('property-edit-modal');
    if (m) m.classList.remove('open');
  };

  window.submitPropertyEditForm = async function (e) {
    e.preventDefault();
    const btn = document.getElementById('pe-save-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Saving...'; }
    try {
      const meters = Array.from(document.querySelectorAll('#pe-meters-rows .pe-meter-row')).map((r) => ({
        service_no: r.querySelector('.pe-meter-sn')?.value.trim() || '',
        consumer_name: r.querySelector('.pe-meter-consumer')?.value.trim() || '',
        meter_label: r.querySelector('.pe-meter-label')?.value.trim() || '',
        is_active: r.querySelector('.pe-meter-active')?.checked ? 1 : 0,
      })).filter((m) => m.service_no);
      const portions = Array.from(document.querySelectorAll('#pe-portions-rows .pe-portion-row')).map((r) => ({
        portion_label: r.querySelector('.pe-portion-label')?.value.trim() || '',
        portion_type: r.querySelector('.pe-portion-type')?.value || 'Residential',
        eb_service_no: r.querySelector('.pe-portion-sn')?.value || '',
        eb_split_mode: r.querySelector('.pe-portion-mode')?.value || 'Individual',
        eb_share_pct: Number(r.querySelector('.pe-portion-pct')?.value || 0),
        is_active: r.querySelector('.pe-portion-active')?.checked ? 1 : 0,
      })).filter((p) => p.portion_label);

      const ownerVal = document.getElementById('pe-owner')?.value || '';
      const propNameInput = document.getElementById('pe-prop-name-input');
      await _stmtPost('save_property_details', {
        property_data: JSON.stringify({
          name: document.getElementById('pe-name').value,
          property_name: propNameInput ? propNameInput.value : '',
          owner_company: ownerVal,
          managed_by_company: (document.getElementById('pe-managed-by')?.value || '').trim(),
          tneb_payer_company: (document.getElementById('pe-tneb-payer')?.value || '').trim(),
          property_type: document.getElementById('pe-type').value,
          is_active: document.getElementById('pe-active').checked ? 1 : 0,
          property_tax_assessment_no: document.getElementById('pe-prop-tax').value,
          water_tax_assessment_no: document.getElementById('pe-water-tax').value,
          water_consumer_no: document.getElementById('pe-water-no').value,
          address: document.getElementById('pe-address').value,
          eb_services: meters,
          portions,
        }),
      });
      closePropertyEditModal();
      toast('Property saved — refreshing...', 'success');
      setTimeout(() => window.location.reload(), 450);
    } catch (err) {
      toast(err.message || 'Failed to save property', 'error');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Save Property'; }
    }
  };

  // ---------- 7. Cross-Entity Links, Quick-Add Property/Account, Draft Bill Edit, Renew Lease ----------
  window.openRefOrDesk = function (ref) {
    const clean = String(ref || '').trim();
    if (!clean) return;
    if (typeof openTxDetailModal === 'function' && (typeof txCacheByVoucher !== 'undefined') && txCacheByVoucher[clean]) {
      openTxDetailModal(clean);
      return;
    }
    if (clean.startsWith('Journal Entry: ')) {
      window.open('/app/journal-entry/' + encodeURIComponent(clean.slice(15).trim()), '_blank', 'noopener');
    } else if (clean.startsWith('Quick Expense: ')) {
      window.open('/app/quick-expense/' + encodeURIComponent(clean.slice(15).trim()), '_blank', 'noopener');
    } else if (clean.startsWith('Family Transaction: ')) {
      window.open('/app/family-transaction/' + encodeURIComponent(clean.slice(20).trim()), '_blank', 'noopener');
    } else {
      window.open('/app/journal-entry/' + encodeURIComponent(clean), '_blank', 'noopener');
    }
  };

  window.jumpToTnebService = function (_serviceNo, propName) {
    showTab('tneb');
    setTimeout(() => {
      const sel = document.getElementById('tneb-property-select');
      if (sel && propName) {
        const match = Array.from(sel.options).find((o) => o.value === propName || o.text.includes(propName));
        if (match) {
          sel.value = match.value;
          if (typeof renderTnebTable === 'function') renderTnebTable();
        }
      }
    }, 350);
  };

  window.jumpToStatementLog = function (logName) {
    showTab('automation');
    if (typeof switchAutomationTab === 'function') switchAutomationTab('statement-logs');
    setTimeout(() => {
      const logs = (typeof stmtLogsCache !== 'undefined' ? stmtLogsCache : []);
      const idx = logs.findIndex((l) => l.name === logName);
      if (idx >= 0) {
        const el = document.getElementById('stmt-log-rows-' + idx);
        if (el) {
          el.style.display = 'block';
          el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
      } else {
        const filter = document.getElementById('stmt-subject-filter');
        if (filter) { filter.value = logName; if (typeof renderStatementLogs === 'function') renderStatementLogs(); }
      }
    }, 250);
  };

  window.filterTransactionsByTag = function (tagName) {
    if (typeof window.applyHomeDrilldownFilters === 'function' && typeof window._getDashMonthRange === 'function') {
      const range = window._getDashMonthRange();
      window.applyHomeDrilldownFilters({
        tags: [tagName],
        fromDate: range.fromDate,
        toDate: range.toDate
      });
      toast(`Filtered transactions by tag "${tagName}" (${range.month})`, 'info');
      return;
    }
    showTab('transactions');
    const search = document.getElementById('tx-search');
    if (search) {
      search.value = tagName;
      if (typeof debouncedLoadTransactions === 'function') debouncedLoadTransactions();
      else if (typeof loadTransactions === 'function') loadTransactions(false);
    }
    toast(`Filtered transactions by "${tagName}"`, 'info');
  };

  window.filterHomeTxByType = function (txType) {
    if (typeof window.applyHomeDrilldownFilters === 'function' && typeof window._getDashMonthRange === 'function') {
      const range = window._getDashMonthRange();
      window.applyHomeDrilldownFilters({
        types: txType ? [txType] : [],
        fromDate: range.fromDate,
        toDate: range.toDate
      });
      return;
    }
    showTab('transactions');
    const pill = document.querySelector(`#tx-type-pills .pill-btn[data-type="${txType}"]`);
    if (typeof setTxTypeFilter === 'function') setTxTypeFilter(txType, pill);
  };

  window.applyTxDatePreset = function (preset) {
    const fromEl = document.getElementById('tx-from-date');
    const toEl = document.getElementById('tx-to-date');
    if (!fromEl || !toEl) return;
    const now = new Date();
    const fmt = (d) => localIsoDate(d);
    if (preset === 'this-month') {
      fromEl.value = fmt(new Date(now.getFullYear(), now.getMonth(), 1));
      toEl.value = fmt(new Date(now.getFullYear(), now.getMonth() + 1, 0));
    } else if (preset === 'last-month') {
      fromEl.value = fmt(new Date(now.getFullYear(), now.getMonth() - 1, 1));
      toEl.value = fmt(new Date(now.getFullYear(), now.getMonth(), 0));
    } else if (preset === 'fy') {
      const fyYear = now.getMonth() >= 3 ? now.getFullYear() : now.getFullYear() - 1;
      fromEl.value = `${fyYear}-04-01`;
      toEl.value = `${fyYear + 1}-03-31`;
    } else {
      fromEl.value = '';
      toEl.value = '';
    }
    if (typeof loadTransactions === 'function') loadTransactions(false);
  };

  window.syncHeroPeriodLabel = function () {
    const picker = document.getElementById('dash-month-picker');
    const lbl = document.getElementById('hero-period-label');
    if (!lbl) return;
    const val = (picker && picker.value) || localIsoMonth();
    if (picker && !picker.value) picker.value = val;
    const [y, m] = val.split('-').map(Number);
    if (!y || !m) { lbl.textContent = val; return; }
    lbl.textContent = new Date(y, m - 1, 1).toLocaleDateString('en-US', { month: 'short', year: 'numeric' });
  };

  window.shiftDashMonth = function (delta) {
    const picker = document.getElementById('dash-month-picker');
    if (!picker) return;
    const cur = picker.value || localIsoMonth();
    const [y, m] = cur.split('-').map(Number);
    const d = new Date(y, (m - 1) + delta, 1);
    picker.value = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
    syncHeroPeriodLabel();
    if (typeof loadDashboard === 'function') loadDashboard();
  };

  window.openSuggestedBudgetsShortcut = function () {
    showTab('budget');
    setTimeout(() => {
      const panel = document.getElementById('budget-suggestions-panel');
      if (panel && panel.style.display !== 'block' && typeof toggleBudgetSuggestionsUI === 'function') {
        toggleBudgetSuggestionsUI();
      }
    }, 180);
  };

  async function refreshNavPendingBadge() {
    const navBadge = document.getElementById('nav-pending-badge');
    const tabBadge = document.getElementById('stmt-pending-tab-badge');
    const mobileMoreBadge = document.getElementById('mobile-more-badge');
    const mobileSheetBadge = document.getElementById('mobile-more-sheet-badge');
    const switcherBadge = document.getElementById('switcher-badge-automation');
    if (!navBadge && !tabBadge && !mobileMoreBadge && !mobileSheetBadge && !switcherBadge) return;
    try {
      const data = await _stmtGet('get_pending_staged_rows', { limit: 1 });
      const total = Number((data && data.summary && data.summary.total) || 0);
      [navBadge, tabBadge, mobileMoreBadge, mobileSheetBadge, switcherBadge].forEach((b) => {
        if (!b) return;
        b.textContent = String(total);
        b.style.display = total > 0 ? 'inline-block' : 'none';
      });
    } catch (_) {}
  }

  document.addEventListener('keydown', (e) => {
    const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : '';
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select' || (e.target && e.target.isContentEditable);
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      openCommandPalette();
      return;
    }
    if (e.key === 'Escape') {
      const openModals = Array.from(document.querySelectorAll('.modal-backdrop.open'));
      if (openModals.length) {
        openModals.sort((a, b) => (parseInt(getComputedStyle(a).zIndex, 10) || 0) - (parseInt(getComputedStyle(b).zIndex, 10) || 0));
        const topModal = openModals[openModals.length - 1];
        if (topModal.id === 'portal-dialog-modal') {
          topModal.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        } else {
          topModal.classList.remove('open');
        }
      } else {
        const em = document.getElementById('stmt-email-modal');
        const lm = document.getElementById('stmt-link-accounts-modal');
        if (em && em.style.display === 'flex') em.style.display = 'none';
        else if (lm && lm.style.display === 'flex') lm.style.display = 'none';
        else closeCommandPalette();
      }
      return;
    }
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
  });

  window.openTxModalForAccount = async function (acctName) {
    if (acctName && typeof window.refreshJewelleryAccountSet === 'function' && (!window._jewelleryAccountSet || !window._jewelleryAccountSet.size)) {
      await window.refreshJewelleryAccountSet();
    }
    if (acctName && window._jewelleryAccountSet && window._jewelleryAccountSet.has(acctName) && typeof window.openJewelleryTxModal === 'function') {
      window.openJewelleryTxModal(acctName, 'buy');
      return;
    }
    if (typeof openTxModal !== 'function') return;
    await openTxModal();
    if (typeof setModalAccountValue === 'function') {
      setModalAccountValue('tx-from-account', acctName, false);
    } else {
      const el = document.getElementById('tx-from-account');
      if (el) el.value = acctName;
    }
  };

  window.openLeaseForPortion = async function (propName, portionLabel, serviceNo, mode, pct) {
    if (typeof loadLeasesAndBills === 'function' && (!(leaseCache.properties || []).length)) {
      await loadLeasesAndBills();
    }
    if (typeof openLeaseModal !== 'function') return;
    openLeaseModal();
    document.getElementById('lease-property').value = propName;
    if (window.populateLeaseMeterOptions) populateLeaseMeterOptions(propName, serviceNo || '');
    document.getElementById('lease-portion-label').value = portionLabel || '';
    document.getElementById('lease-eb-split-mode').value = mode || 'Individual';
    document.getElementById('lease-eb-share-pct').value = Number(pct || 0);
  };

  window.cloneLeaseModal = function (leaseName) {
    const existing = (leaseCache.leases || []).find((l) => l.name === leaseName);
    if (!existing || typeof openLeaseModal !== 'function') return;
    openLeaseModal(leaseName);
    document.getElementById('lease-modal-title').textContent = 'Renew / Clone Lease';
    document.getElementById('lease-name').value = '';
    document.getElementById('lease-status').value = 'Active';
    document.getElementById('lease-start-date').value = localIsoDate();
    document.getElementById('lease-end-date').value = '';
  };

  window.editDraftTenantBill = function (billName) {
    const b = (leaseCache.bills || []).find((x) => x.name === billName);
    if (!b || b.docstatus !== 0 || typeof openTenantBillModal !== 'function') return;
    openTenantBillModal(b.lease_agreement);
    const idEl = document.getElementById('tbill-name');
    if (idEl) idEl.value = b.name;
    document.getElementById('tbill-month').value = b.billing_month || '';
    document.getElementById('tbill-posting-date').value = b.posting_date || '';
    document.getElementById('tbill-rent').value = b.rent_amount || 0;
    document.getElementById('tbill-water').value = b.water_amount || 0;
    document.getElementById('tbill-eb-prev').value = b.eb_prev_reading || 0;
    document.getElementById('tbill-eb-curr').value = b.eb_curr_reading || 0;
    document.getElementById('tbill-eb-rate').value = b.eb_rate || 0;
    document.getElementById('tbill-other').value = b.other_charges || 0;
    document.getElementById('tbill-other-note').value = b.other_charges_note || '';
    document.getElementById('tbill-submit-now').checked = false;
    if (typeof recalcTenantBillPreview === 'function') recalcTenantBillPreview();
  };

  window.openNewPropertyModal = async function () {
    const modal = _ensurePropertyEditModal();
    document.getElementById('prop-edit-title').textContent = 'New Property';
    document.getElementById('pe-name').value = '';
    const ownerEl = document.getElementById('pe-owner');
    const compList = (leaseCache.companies && leaseCache.companies.length) ? leaseCache.companies : [PORTAL_COMPANY || 'Faisal Household'];
    if (ownerEl && ownerEl.tagName === 'INPUT') {
      const sel = document.createElement('select');
      sel.id = 'pe-owner';
      sel.className = 'form-control';
      ownerEl.replaceWith(sel);
    }
    const ownerSel = document.getElementById('pe-owner');
    if (ownerSel && ownerSel.tagName === 'SELECT') {
      ownerSel.disabled = false;
      ownerSel.innerHTML = compList.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join('');
    }
    if (!document.getElementById('pe-prop-name-input')) {
      const nameWrap = document.createElement('div');
      nameWrap.id = 'pe-prop-name-wrap';
      nameWrap.className = 'form-field';
      nameWrap.style.margin = '0';
      nameWrap.innerHTML = '<label for="pe-prop-name-input">Property Name *</label><input type="text" id="pe-prop-name-input" class="form-control" placeholder="e.g. Anna Nagar Flat" required>';
      document.getElementById('prop-edit-form').insertBefore(nameWrap, document.getElementById('pe-name').nextSibling);
    } else {
      document.getElementById('pe-prop-name-wrap').style.display = '';
      document.getElementById('pe-prop-name-input').value = '';
      document.getElementById('pe-prop-name-input').required = true;
    }
    const mbEl = document.getElementById('pe-managed-by');
    if (mbEl) mbEl.value = '';
    const tpEl = document.getElementById('pe-tneb-payer');
    if (tpEl) tpEl.value = '';
    document.getElementById('pe-type').value = 'Independent House';
    document.getElementById('pe-prop-tax').value = '';
    document.getElementById('pe-water-tax').value = '';
    document.getElementById('pe-water-no').value = '';
    document.getElementById('pe-active').checked = true;
    document.getElementById('pe-address').value = '';
    document.getElementById('pe-meters-rows').innerHTML = '';
    document.getElementById('pe-portions-rows').innerHTML = '';
    addPropMeterRow();
    addPropPortionRow();
    modal.classList.add('open');
  };

  window.openNewAccountModal = async function () {
    let modal = document.getElementById('new-account-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'new-account-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      modal.innerHTML = `<div class="modal-dialog" style="max-width:440px;width:95%;">
        <div class="modal-header">
          <h3 style="margin:0;font-size:1.05rem;font-weight:700;">New Account</h3>
          <button type="button" class="btn btn-outline" style="padding:0.25rem 0.6rem;" onclick="document.getElementById('new-account-modal').classList.remove('open')">&times;</button>
        </div>
        <form id="new-account-form" onsubmit="submitNewAccountForm(event)" style="display:grid;gap:0.65rem;">
          <div class="form-field" style="margin:0;">
            <label for="na-name">Account Name *</label>
            <input type="text" id="na-name" class="form-control" placeholder="e.g. ICICI Savings, Petrol, Dividends" required>
          </div>
          <div class="form-field" style="margin:0;">
            <label for="na-parent">Parent Group *</label>
            <select id="na-parent" class="form-control" required></select>
          </div>
          <div class="form-field" style="margin:0;">
            <label for="na-type">Account Type (optional)</label>
            <select id="na-type" class="form-control">
              <option value="">Default</option>
              <option value="Bank">Bank</option>
              <option value="Cash">Cash</option>
              <option value="Expense Account">Expense Account</option>
              <option value="Income Account">Income Account</option>
            </select>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:0.5rem;">
            <button type="button" class="btn btn-outline" onclick="document.getElementById('new-account-modal').classList.remove('open')">Cancel</button>
            <button type="submit" id="na-save-btn" class="btn btn-primary">Create Account</button>
          </div>
        </form>
      </div>`;
      document.body.appendChild(modal);
    }
    modal.classList.add('open');
    try {
      const data = await _stmtGet('get_account_groups_for_create');
      document.getElementById('na-parent').innerHTML = (data.groups || []).map((g) => `<option value="${esc(g.name)}">${esc(g.account_name)} (${esc(g.root_type)})</option>`).join('');
      document.getElementById('na-name').value = '';
    } catch (e) {
      toast(e.message || 'Failed to load account groups', 'error');
    }
  };

  window.submitNewAccountForm = async function (e) {
    e.preventDefault();
    const btn = document.getElementById('na-save-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Creating...'; }
    try {
      const res = await _stmtPost('create_portal_account', {
        account_data: JSON.stringify({
          account_name: document.getElementById('na-name').value,
          parent_account: document.getElementById('na-parent').value,
          account_type: document.getElementById('na-type').value,
        }),
      });
      document.getElementById('new-account-modal').classList.remove('open');
      toast(`Created account: ${res.name}`, 'success');
      if (typeof loadAccountsOverview === 'function') loadAccountsOverview();
    } catch (err) {
      toast(err.message || 'Failed to create account', 'error');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Create Account'; }
    }
  };

  window.loadTnebShareForBillModal = async function (leaseName) {
    const box = document.getElementById('tbill-tneb-share-info');
    if (!box || !leaseName) return;
    box.style.display = 'none';
    box.innerHTML = '';
    try {
      const d = await _stmtGet('get_tneb_share_for_lease', { lease_name: leaseName });
      if (!d || !d.has_reading) return;
      const warn = d.warning ? `<div style="color:#b45309;font-weight:600;margin-top:0.2rem;">⚠ ${esc(d.warning)}</div>` : '';
      let actionBtn = '';
      if (d.split_mode !== 'Sub-meter' && d.share_amount > 0) {
        actionBtn = ` <button type="button" class="btn btn-outline" style="padding:0.12rem 0.45rem;font-size:0.7rem;" onclick="applyTnebShareToBill(${Number(d.share_amount)}, '${escJs(d.service_no)}', '${escJs(d.split_mode)}')">Apply Share (${esc(inr(d.share_amount))})</button>`;
      }
      box.style.display = 'block';
      box.innerHTML = `<div><strong>TNEB ${esc(d.service_no)}</strong> (${esc(d.assessment_date)}) · Main: ${d.main_units}u / <strong>${esc(inr(d.main_amount))}</strong> · Mode: <strong>${esc(d.split_mode)}</strong>${d.shared_count > 1 ? ` (${d.shared_count} portions)` : ''}${actionBtn}</div>${d.split_mode === 'Sub-meter' ? `<div style="color:var(--text-muted);font-size:0.7rem;margin-top:0.15rem;">Enter tenant sub-meter prev/curr readings below. Main bill is shown for reconciliation.</div>` : ''}${warn}`;
    } catch (_) {}
  };

  window.applyTnebShareToBill = function (amount, serviceNo, mode) {
    const other = document.getElementById('tbill-other');
    const note = document.getElementById('tbill-other-note');
    if (other) other.value = Number(amount || 0).toFixed(2);
    if (note) note.value = `TNEB ${serviceNo} (${mode} share)`;
    if (typeof recalcTenantBillPreview === 'function') recalcTenantBillPreview();
  };

  window.markTenantBillPaidUI = async function (billName) {
    if (!(await portalConfirm(`Mark bill ${billName} as PAID and create an ERPNext Payment Entry?`))) return;
    try {
      const res = await _stmtPost('mark_tenant_bill_paid', { bill_name: billName });
      toast(res.already_paid ? 'Bill is already paid.' : `Payment recorded: ${res.payment_entry} (${inr(res.paid_amount)})`, 'success');
      if (typeof loadLeasesAndBills === 'function') await loadLeasesAndBills();
    } catch (e) {
      toast(e.message || 'Failed to record payment', 'error');
    }
  };

  // ---------- 3. Home Dashboard: Upcoming Due & 12-Month Net Worth / Savings Rate ----------
  window.loadDashboardExtras = async function () {
    loadUpcomingDueWidget();
    loadNetWorthTrendWidget();
  };

  async function loadUpcomingDueWidget() {
    const el = document.getElementById('upcoming-due-list');
    const badge = document.getElementById('upcoming-due-badge');
    if (!el) return;
    try {
      const data = await _stmtGet('get_upcoming_due', { days_ahead: 30 });
      const items = data.items || [];
      const s = data.summary || {};
      if (badge) {
        badge.textContent = s.overdue ? `${s.total} due (${s.overdue} overdue)` : `${s.total || 0} upcoming`;
        badge.style.background = s.overdue ? '#fef2f2' : '';
        badge.style.color = s.overdue ? '#dc2626' : '';
      }
      if (!items.length) {
        el.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">Nothing due in the next 30 days.</div>';
        return;
      }
      el.innerHTML = items.slice(0, 20).map((it) => {
        const chipBg = it.overdue ? 'background:#fef2f2;color:#dc2626;' : (it.kind === 'TNEB' ? 'background:#fef3c7;color:#92400e;' : (it.kind === 'Rent Due' ? 'background:#dcfce7;color:#166534;' : (it.kind === 'Credit Card' ? 'background:#f3e8ff;color:#6b21a8;' : 'background:#eff6ff;color:#1d4ed8;')));
        const clickAction = it.kind === 'Rent Due'
          ? `showTab('properties');setTimeout(()=>{if(typeof openTenantBillModal==='function')openTenantBillModal('${escJs(it.ref)}')},200);`
          : (it.kind === 'TNEB' ? `jumpToTnebService('','${escJs(String(it.title || '').split(' · ')[0])}')` : (it.kind === 'Credit Card' ? `showTab('accounts');setTimeout(()=>{const p=document.querySelector('.sub-pill[data-subtab=accounts-cards]');if(typeof showSubTab==='function')showSubTab('accounts','accounts-cards',p);},80);` : `showTab('${escJs(it.tab)}')`));
        return `<div onclick="${clickAction}" style="cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:0.5rem;padding:0.38rem 0;border-bottom:1px solid var(--border-color);font-size:0.79rem;">
          <div style="min-width:0;">
            <span class="pie-period-badge" style="${chipBg}font-size:0.66rem;padding:0.06rem 0.4rem;">${esc(it.kind)}</span>
            <strong style="margin-left:0.25rem;">${esc(it.title)}</strong>
            <div style="font-size:0.7rem;color:var(--text-muted);">${esc(it.due_date)} · ${esc(it.subtitle)}</div>
          </div>
          <strong style="white-space:nowrap;font-variant-numeric:tabular-nums;">${esc(inr(it.amount))}</strong>
        </div>`;
      }).join('');
    } catch (e) {
      el.innerHTML = `<div style="color:#dc2626;font-size:0.78rem;">${esc(e.message || 'Error loading upcoming dues.')}</div>`;
    }
  }

  async function loadNetWorthTrendWidget() {
    const el = document.getElementById('net-worth-trend-chart');
    const badge = document.getElementById('net-worth-trend-badge');
    if (!el) return;
    try {
      const data = await _stmtGet('get_net_worth_and_savings_trend', { months: 12 });
      const series = data.series || [];
      if (!series.length) {
        el.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">No ledger data yet.</div>';
        return;
      }
      const last = series[series.length - 1];
      if (badge) badge.textContent = `NW: ${inr(last.net_worth)} · Savings Rate: ${last.savings_rate}%`;

      const w = 640, h = 165, pad = 26;
      const vals = series.map((s) => s.net_worth);
      const minV = Math.min(...vals);
      const maxV = Math.max(...vals);
      const span = Math.max(1, maxV - minV);
      const xOf = (i) => pad + (series.length > 1 ? (i / (series.length - 1)) * (w - pad * 2) : (w - pad * 2) / 2);
      const yOf = (v) => h - pad - ((v - minV) / span) * (h - pad * 2);
      const poly = series.map((s, i) => `${xOf(i).toFixed(1)},${yOf(s.net_worth).toFixed(1)}`).join(' ');
      const dots = series.map((s, i) => `<circle cx="${xOf(i).toFixed(1)}" cy="${yOf(s.net_worth).toFixed(1)}" r="3.2" fill="#1e3a8a"><title>${esc(s.label)}: NW ${esc(inr(s.net_worth))} | Inc ${esc(inr(s.income))} | Exp ${esc(inr(s.expense))} (${s.savings_rate}%)</title></circle>`).join('');
      const labels = series.map((s, i) => (i % 2 === 0 || i === series.length - 1) ? `<text x="${xOf(i).toFixed(1)}" y="${h - 6}" text-anchor="middle" font-size="9.5" fill="#64748b">${esc(s.label)}</text>` : '').join('');

      el.innerHTML = `<svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
        <polyline fill="none" stroke="#1e3a8a" stroke-width="2.4" points="${poly}"/>
        ${dots}${labels}
      </svg>
      <div style="display:flex;justify-content:space-between;font-size:0.72rem;color:var(--text-muted);margin-top:0.25rem;flex-wrap:wrap;gap:0.4rem;">
        <span>Assets: <strong>${esc(inr(last.assets))}</strong> · Liabilities: <strong>${esc(inr(last.liabilities))}</strong></span>
        <span>This month: Inc <strong>${esc(inr(last.income))}</strong> · Exp <strong>${esc(inr(last.expense))}</strong></span>
      </div>`;
    } catch (e) {
      el.innerHTML = `<div style="color:#dc2626;font-size:0.78rem;">${esc(e.message || 'Error loading trend.')}</div>`;
    }
  }

  // ---------- 4. Smart Budget Suggestions ----------
  window.toggleBudgetSuggestionsUI = async function () {
    const panel = document.getElementById('budget-suggestions-panel');
    if (!panel) return;
    if (panel.style.display === 'block') {
      panel.style.display = 'none';
      return;
    }
    panel.style.display = 'block';
    panel.innerHTML = '<span style="color:var(--text-muted);font-size:0.8rem;">Analyzing trailing 3 months of expenses...</span>';
    try {
      const data = await _stmtGet('suggest_budget_limits', { months: 3 });
      const items = (data.suggestions || []).filter((s) => !s.has_budget).slice(0, 12);
      if (!items.length) {
        panel.innerHTML = '<div style="font-size:0.8rem;color:var(--text-muted);">All top expense accounts already have active budgets (or no expense history yet).</div>';
        return;
      }
      panel.innerHTML = `<div style="font-size:0.78rem;font-weight:700;margin-bottom:0.4rem;">Suggested Monthly Budgets (3-mo avg)</div>` +
        items.map((s) => `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;padding:0.28rem 0;border-top:1px solid var(--border-color);font-size:0.77rem;">
          <div><strong>${esc(s.account_name)}</strong><div style="font-size:0.7rem;color:var(--text-muted);">3-mo avg: ${esc(inr(s.avg_monthly))}</div></div>
          ${data.can_write ? `<button type="button" class="btn btn-primary" style="padding:0.16rem 0.5rem;font-size:0.72rem;" onclick="applySuggestedBudget('${escJs(s.account)}','${escJs(s.account_name)}',${s.suggested_limit})">Set ${esc(inr(s.suggested_limit))}</button>` : `<strong>${esc(inr(s.suggested_limit))}</strong>`}
        </div>`).join('');
    } catch (e) {
      panel.innerHTML = `<span style="color:#dc2626;font-size:0.8rem;">${esc(e.message || 'Failed to compute suggestions.')}</span>`;
    }
  };

  window.applySuggestedBudget = async function (account, name, limitAmt) {
    try {
      await _stmtPost('save_budget', {
        budget_name: name,
        expense_account: account,
        period_type: 'Monthly',
        limit_amount: limitAmt,
        alert_pct: 80,
        rollover_enabled: 0,
        is_active: 1,
      });
      toast(`Budget created for ${name}: ${inr(limitAmt)}/mo`, 'success');
      if (typeof window.notifyLedgerChanged === 'function') window.notifyLedgerChanged('budget-create');
      else {
        if (typeof loadBudgets === 'function') loadBudgets();
        if (typeof loadDashboard === 'function') loadDashboard();
      }
      const panel = document.getElementById('budget-suggestions-panel');
      if (panel) panel.style.display = 'none';
    } catch (e) {
      toast(e.message || 'Failed to create budget', 'error');
    }
  };

  window.clearAllTxFiltersUI = function () {
    const f = document.getElementById('tx-from-date');
    const t = document.getElementById('tx-to-date');
    const s = document.getElementById('tx-search');
    if (f) f.value = '';
    if (t) t.value = '';
    if (s) s.value = '';
    if (typeof txAccountFilter !== 'undefined') txAccountFilter = '';
    if (typeof txAccountsFilter !== 'undefined') txAccountsFilter = [];
    if (typeof txAccountLabel !== 'undefined') txAccountLabel = '';
    if (typeof txTypeFilters !== 'undefined') txTypeFilters = [];
    if (typeof _syncTxAcctFilterUI === 'function') _syncTxAcctFilterUI();
    if (typeof clearTxTagsFilter === 'function') clearTxTagsFilter();
    const allPill = document.querySelector('#tx-type-pills .pill-btn[data-type=""]');
    if (typeof setTxTypeFilter === 'function') setTxTypeFilter('', allPill);
    else if (typeof loadTransactions === 'function') loadTransactions(false);
  };

  window.toggleSavingsQuickAdjust = function (goalId, sign) {
    const box = document.getElementById('sg-quick-' + goalId);
    if (!box) return;
    if (box.style.display === 'flex' && Number(box.dataset.sign) === sign) {
      box.style.display = 'none';
      return;
    }
    box.dataset.sign = String(sign);
    box.style.display = 'flex';
    const prefix = sign > 0 ? '+' : '−';
    const presets = [500, 1000, 5000];
    box.innerHTML = presets.map((amt) =>
      `<button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.71rem;" onclick="applySavingsQuickAdjust('${escJs(goalId)}', ${sign * amt})">${prefix}₹${amt.toLocaleString('en-IN')}</button>`
    ).join('') +
      `<input type="number" min="1" step="1" id="sg-custom-${esc(goalId)}" class="form-control" placeholder="Custom ₹" style="width:88px;padding:0.14rem 0.35rem;font-size:0.72rem;height:auto;">` +
      `<button type="button" class="btn btn-primary" style="padding:0.14rem 0.48rem;font-size:0.71rem;" onclick="const v=Number(document.getElementById('sg-custom-${escJs(goalId)}').value||0);if(v>0)applySavingsQuickAdjust('${escJs(goalId)}',${sign}*v);">Go</button>`;
  };

  window.applySavingsQuickAdjust = async function (goalId, delta) {
    try {
      await _stmtPost('adjust_savings_goal', { name: goalId, delta });
      toast(delta > 0 ? `Added ${inr(delta)}` : `Withdrew ${inr(Math.abs(delta))}`, 'success');
      if (typeof loadSavingsGoals === 'function') await loadSavingsGoals();
    } catch (err) {
      toast(err.message || 'Failed to adjust goal', 'error');
    }
  };

  // ---------- 5. Global Command Palette (Ctrl+K / Cmd+K) ----------
  let _cpIndex = null;
  window.openCommandPalette = async function () {
    let modal = document.getElementById('cmd-palette-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'cmd-palette-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) closeCommandPalette(); };
      modal.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:95%;padding:0.85rem;">
        <div style="display:flex;gap:0.5rem;align-items:center;margin-bottom:0.55rem;">
          <input type="search" id="cmd-palette-input" class="form-control" placeholder="Jump to tab, account, property, or rule..." style="flex:1;" oninput="renderCommandPaletteResults()">
          <button type="button" class="btn btn-outline" style="padding:0.25rem 0.55rem;" onclick="closeCommandPalette()">Esc</button>
        </div>
        <div id="cmd-palette-results" style="max-height:320px;overflow-y:auto;display:grid;gap:0.2rem;"></div>
      </div>`;
      document.body.appendChild(modal);
    }
    modal.classList.add('open');
    const inp = document.getElementById('cmd-palette-input');
    inp.value = '';
    inp.focus();
    if (!_cpIndex) {
      try { _cpIndex = await _stmtGet('get_command_palette_index'); } catch (_) { _cpIndex = { accounts: [], properties: [], rules: [] }; }
    }
    renderCommandPaletteResults();
  };

  window.closeCommandPalette = function () {
    const m = document.getElementById('cmd-palette-modal');
    if (m) m.classList.remove('open');
  };

  window.renderCommandPaletteResults = function () {
    const el = document.getElementById('cmd-palette-results');
    const q = (document.getElementById('cmd-palette-input')?.value || '').trim().toLowerCase();
    if (!el) return;
    const baseItems = [
      { label: 'New Transaction', sub: 'Action', run: () => { if (typeof openTxModal === 'function') openTxModal(); } },
      { label: 'Home Dashboard', sub: 'Tab', run: () => showTab('dashboard') },
      { label: 'Transactions', sub: 'Tab', run: () => showTab('transactions') },
      { label: 'Accounts', sub: 'Tab', run: () => showTab('accounts') },
      { label: 'Budgets & Savings Goals', sub: 'Tab', run: () => showTab('budget') },
      { label: 'Reports (Balance Sheet & I&E)', sub: 'Tab', run: () => showTab('reports') },
      { label: 'Cash Flow (Short & Long-Term)', sub: 'Reports', run: () => showTab('fund-flow') },
      { label: 'Deep Search (Tx, TNEB, Tenants)', sub: 'Action', run: () => { if (window.openDeepSearchModal) window.openDeepSearchModal(); } },
      { label: 'Quick Mobile Expense (/family/quick)', sub: 'Shortcut', run: () => { window.location.href = '/family/quick'; } },
      { label: 'Properties & Leases', sub: 'Tab', run: () => showTab('properties') },
      { label: 'TNEB Readings', sub: 'Tab', run: () => showTab('tneb') },
      { label: 'Automation & Statements Inbox', sub: 'Tab', run: () => showTab('automation') },
      { label: 'FY Tax Summary', sub: 'Tool', run: () => openFinanceToolsModal('tax') },
      { label: 'Family Dues Settlement', sub: 'Tool', run: () => openFinanceToolsModal('dues') },
      { label: 'Scan Duplicate Journal Entries', sub: 'Tool', run: () => openFinanceToolsModal('dups') },
      { label: 'Toggle Dark Mode', sub: 'Theme', run: () => togglePortalTheme() },
    ];
    const idx = _cpIndex || {};
    const acctItems = (idx.accounts || []).map((a) => ({
      label: a.account_name || a.name,
      sub: `Account · ${a.root_type || ''}`,
      run: () => { if (typeof openBankAccount === 'function') openBankAccount(a.name); else showTab('accounts'); },
    }));
    const propItems = (idx.properties || []).map((p) => ({
      label: p.property_name || p.name,
      sub: `Property · ${p.owner_company || ''}`,
      run: () => { showTab('properties'); },
    }));
    const ruleItems = (idx.rules || []).map((r) => ({
      label: r.title || r.name,
      sub: 'Automation Rule',
      run: () => { showTab('automation'); if (typeof openRuleEditorModal === 'function') openRuleEditorModal(r.name); },
    }));

    const all = [...baseItems, ...propItems, ...ruleItems, ...acctItems];
    const hits = q ? all.filter((x) => x.label.toLowerCase().includes(q) || x.sub.toLowerCase().includes(q)) : all.slice(0, 12);
    window._cpHits = hits.slice(0, 20);
    el.innerHTML = window._cpHits.length
      ? window._cpHits.map((it, i) => `<button type="button" class="btn btn-outline" style="justify-content:space-between;display:flex;padding:0.42rem 0.65rem;font-size:0.8rem;text-align:left;" onclick="closeCommandPalette();window._cpHits[${i}].run()"><span>${esc(it.label)}</span><span style="font-size:0.7rem;color:var(--text-muted);">${esc(it.sub)}</span></button>`).join('')
      : '<div style="font-size:0.8rem;color:var(--text-muted);padding:0.5rem;">No matches.</div>';
  };

  const MOON_ICON_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
  const SUN_ICON_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>';

  function _syncThemeMeta(isDark) {
    const tb = document.getElementById('theme-toggle-btn');
    if (tb) tb.innerHTML = isDark ? SUN_ICON_SVG : MOON_ICON_SVG;
    const tc = document.querySelector('meta[name="theme-color"]');
    if (tc) tc.setAttribute('content', isDark ? '#141922' : '#1e3a8a');
    const sb = document.querySelector('meta[name="apple-mobile-web-app-status-bar-style"]');
    if (sb) sb.setAttribute('content', isDark ? 'black-translucent' : 'default');
  }

  document.addEventListener('DOMContentLoaded', () => {
    try {
      const savedTheme = localStorage.getItem('family_portal_theme');
      const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
      const isDark = savedTheme === 'dark' || (!savedTheme && prefersDark);
      if (isDark) document.documentElement.setAttribute('data-theme', 'dark');
      else document.documentElement.removeAttribute('data-theme');
      _syncThemeMeta(isDark);
    } catch (_) {}
    setTimeout(() => {
      if (typeof syncHeroPeriodLabel === 'function') syncHeroPeriodLabel();
      if (typeof loadDashboardExtras === 'function') loadDashboardExtras();
      refreshNavPendingBadge();
    }, 250);
  });

  // ---------- 8. Dark Mode, CSV Exports, Manual Upload, Bulk Rent, Receipts, Tax/Dues/Dup Tools, TNEB Anomalies ----------
  window.togglePortalTheme = function () {
    const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    const next = isDark ? 'light' : 'dark';
    if (next === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
    else document.documentElement.removeAttribute('data-theme');
    try { localStorage.setItem('family_portal_theme', next); } catch (_) {}
    _syncThemeMeta(next === 'dark');
  };

  window.downloadPortalCsv = function (method, params) {
    const qs = new URLSearchParams(params || {});
    if (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY && !qs.has('company')) {
      qs.set('company', PORTAL_COMPANY);
    }
    window.location.href = `/api/method/family_erp.api.portal.${method}?${qs.toString()}`;
  };

  window.exportTransactionsCsvUI = function () {
    const activeTxType = (typeof txTypeFilters !== 'undefined' && Array.isArray(txTypeFilters) && txTypeFilters.length === 1)
      ? txTypeFilters[0]
      : (typeof txTypeFilter !== 'undefined' ? txTypeFilter : '');
    // Note: export_transactions_csv supports from_date, to_date, tx_type, search, search_mode
    // (account/tag filters are not supported server-side).
    downloadPortalCsv('export_transactions_csv', {
      from_date: document.getElementById('tx-from-date')?.value || '',
      to_date: document.getElementById('tx-to-date')?.value || '',
      tx_type: activeTxType || '',
      search: document.getElementById('tx-search')?.value || '',
      search_mode: typeof txSearchMode !== 'undefined' ? txSearchMode : 'or',
    });
  };

  window.exportCurrentAccountCsvUI = function () {
    const acct = (window._acctStmtState && window._acctStmtState.accountName) || '';
    if (!acct) { toast('Open an account statement first.', 'info'); return; }
    downloadPortalCsv('export_account_statement_csv', {
      account: acct,
      from_date: document.getElementById('aqd-from-date')?.value || '',
      to_date: document.getElementById('aqd-to-date')?.value || '',
    });
  };

  window.exportCurrentAccountPdfUI = function () {
    const acct = (window._acctStmtState && window._acctStmtState.accountName) || '';
    if (!acct) { toast('Open an account statement first.', 'info'); return; }
    downloadPortalCsv('export_account_statement_pdf', {
      account: acct,
      from_date: document.getElementById('aqd-from-date')?.value || '',
      to_date: document.getElementById('aqd-to-date')?.value || '',
    });
  };

  window.openUploadStatementModal = function () {
    let modal = document.getElementById('upload-stmt-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'upload-stmt-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      modal.innerHTML = `<div class="modal-dialog" style="max-width:460px;width:95%;">
        <div class="modal-header">
          <h3 style="margin:0;font-size:1.05rem;font-weight:700;">Upload Bank Statement</h3>
          <button type="button" class="btn btn-outline" style="padding:0.25rem 0.6rem;" onclick="document.getElementById('upload-stmt-modal').classList.remove('open')">&times;</button>
        </div>
        <form id="upload-stmt-form" onsubmit="submitUploadStatementForm(event)" style="display:grid;gap:0.65rem;">
          <div class="form-field" style="margin:0;">
            <label for="us-rule">Statement Email Rule *</label>
            <select id="us-rule" class="form-control" required></select>
          </div>
          <div class="form-field" style="margin:0;">
            <label for="us-file">Statement File (PDF / CSV / XLSX) *</label>
            <div id="us-dropzone" style="border:2px dashed var(--border-color);border-radius:10px;padding:1.1rem;text-align:center;cursor:pointer;background:var(--bg-soft);transition:border-color 0.15s,background 0.15s;" onclick="document.getElementById('us-file').click()" ondragover="event.preventDefault();this.style.borderColor='var(--primary)';this.style.background='rgba(59,130,246,0.06)';" ondragleave="this.style.borderColor='var(--border-color)';this.style.background='var(--bg-soft)';" ondrop="handleStatementDrop(event)">
              <div id="us-drop-label" style="font-size:0.82rem;color:var(--text-muted);">Drag &amp; drop PDF / CSV / XLSX here, or <strong>click to browse</strong></div>
              <input type="file" id="us-file" class="form-control" accept=".pdf,.csv,.xlsx,.xls" style="display:none;" onchange="updateStatementDropLabel(this)">
            </div>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:0.5rem;">
            <button type="button" class="btn btn-outline" onclick="document.getElementById('upload-stmt-modal').classList.remove('open')">Cancel</button>
            <button type="submit" id="us-submit-btn" class="btn btn-primary">Upload &amp; Parse</button>
          </div>
        </form>
      </div>`;
      document.body.appendChild(modal);
    }
    const selEl = document.getElementById('us-rule');
    const renderRulesOpts = (list) => {
      if (!selEl) return;
      selEl.innerHTML = list.length
        ? list.map((r) => `<option value="${esc(r.name)}">${esc(r.rule_name)} (${esc(r.target_account)})</option>`).join('')
        : '<option value="">No statement rules found</option>';
    };
    const rules = (typeof stmtRulesCache !== 'undefined' && Array.isArray(stmtRulesCache) ? stmtRulesCache : []);
    if (rules.length) {
      renderRulesOpts(rules);
    } else if (selEl) {
      selEl.innerHTML = '<option value="">Loading rules...</option>';
      const rulesUrl = (typeof apiUrl === 'function')
        ? apiUrl('get_statement_rules')
        : (window.FamilyPortalCore ? window.FamilyPortalCore.apiUrl('get_statement_rules') : '/api/method/family_erp.api.portal.get_statement_rules');
      fetch(rulesUrl, { credentials: 'same-origin' })
        .then((r) => r.json())
        .then((j) => {
          const fetched = (j && j.message && Array.isArray(j.message.rules)) ? j.message.rules : [];
          if (typeof stmtRulesCache !== 'undefined') stmtRulesCache = fetched;
          renderRulesOpts(fetched);
        })
        .catch(() => renderRulesOpts([]));
    }
    document.getElementById('us-file').value = '';
    const dl = document.getElementById('us-drop-label');
    if (dl) dl.innerHTML = 'Drag &amp; drop PDF / CSV / XLSX here, or <strong>click to browse</strong>';
    modal.classList.add('open');
  };

  window.updateStatementDropLabel = function (input) {
    const dl = document.getElementById('us-drop-label');
    const file = input && input.files && input.files[0];
    if (dl) dl.innerHTML = file ? `Selected: <strong>${esc(file.name)}</strong> (${(file.size / 1024).toFixed(1)} KB)` : 'Drag &amp; drop PDF / CSV / XLSX here, or <strong>click to browse</strong>';
  };

  window.handleStatementDrop = function (e) {
    e.preventDefault();
    const dz = document.getElementById('us-dropzone');
    if (dz) { dz.style.borderColor = 'var(--border-color)'; dz.style.background = 'var(--bg-soft)'; }
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    const inp = document.getElementById('us-file');
    if (!file || !inp) return;
    const dt = new DataTransfer();
    dt.items.add(file);
    inp.files = dt.files;
    updateStatementDropLabel(inp);
  };

  window.submitUploadStatementForm = async function (e) {
    e.preventDefault();
    const fileInput = document.getElementById('us-file');
    const rule = document.getElementById('us-rule').value;
    const file = fileInput && fileInput.files && fileInput.files[0];
    if (!file || !rule) return;
    const btn = document.getElementById('us-submit-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Parsing...'; }
    try {
      const b64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
      const res = await _stmtPost('upload_statement_file', { filename: file.name, content_b64: b64, statement_rule: rule });
      document.getElementById('upload-stmt-modal').classList.remove('open');
      if (res && res.status === 'Failed') {
        toast(`Parse failed (${res.log_name}): ${(res.error_log || '').split('\n').pop() || 'Check PDF password or rule'}`, 'error');
      } else {
        toast(`Parsed ${res.rows_parsed || 0} row(s) (${res.rows_skipped || 0} skipped) into ${res.log_name}`, 'success');
      }
      if (typeof loadStatementData === 'function') await loadStatementData();
    } catch (err) {
      toast(err.message || 'Upload failed', 'error');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Upload & Parse'; }
    }
  };

  window.bulkGenerateRentBillsUI = async function () {
    const bm = localIsoMonth();
    if (!(await portalConfirm(`Generate Draft rent bills for ALL active leases for ${bm}?`))) return;
    try {
      const res = await _stmtPost('bulk_generate_monthly_rent_bills', { billing_month: bm, submit: 0 });
      toast(`Created ${res.created_count || 0} draft bill(s) (${res.skipped || 0} already existed)`, 'success');
      if (typeof loadLeasesAndBills === 'function') await loadLeasesAndBills();
    } catch (e) {
      toast(e.message || 'Failed to bulk generate bills', 'error');
    }
  };

  window.openRentReceiptModal = async function (billName) {
    try {
      const res = await _stmtGet('get_rent_receipt_data', { bill_name: billName });
      let modal = document.getElementById('rent-receipt-modal');
      if (!modal) {
        modal = document.createElement('div');
        modal.id = 'rent-receipt-modal';
        modal.className = 'modal-backdrop';
        modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
        modal.innerHTML = `<div class="modal-dialog" style="max-width:480px;width:95%;">
          <div class="modal-header">
            <h3 style="margin:0;font-size:1.05rem;font-weight:700;">Rent Receipt</h3>
            <button type="button" class="btn btn-outline" style="padding:0.25rem 0.6rem;" onclick="document.getElementById('rent-receipt-modal').classList.remove('open')">&times;</button>
          </div>
          <pre id="rr-text" style="white-space:pre-wrap;background:var(--bg-soft);border:1px solid var(--border-color);border-radius:8px;padding:0.75rem;font-size:0.8rem;line-height:1.45;"></pre>
          <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.6rem;flex-wrap:wrap;">
            <button type="button" class="btn btn-outline" onclick="printRentReceipt()">Print</button>
            <button type="button" class="btn btn-outline" onclick="navigator.clipboard?.writeText(document.getElementById('rr-text').textContent);showToast('Copied receipt','success')">Copy</button>
            <a id="rr-wa-link" href="#" target="_blank" rel="noopener" class="btn btn-primary" style="text-decoration:none;">Share WhatsApp</a>
          </div>
        </div>`;
        document.body.appendChild(modal);
      }
      document.getElementById('rr-text').textContent = res.receipt_text || '';
      const waSafe = (window.FamilyPortalCore && typeof window.FamilyPortalCore.safeUrl === 'function')
        ? window.FamilyPortalCore.safeUrl(res.whatsapp_url || '')
        : (res.whatsapp_url || '#');
      document.getElementById('rr-wa-link').href = waSafe || '#';
      modal.classList.add('open');
    } catch (e) {
      toast(e.message || 'Failed to load receipt', 'error');
    }
  };

  window.openFinanceToolsModal = async function (initialTab) {
    let modal = document.getElementById('finance-tools-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'finance-tools-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      modal.innerHTML = `<div class="modal-dialog" style="max-width:680px;width:96%;">
        <div class="modal-header">
          <h3 style="margin:0;font-size:1.05rem;font-weight:700;">Tax, Dues &amp; Audit Tools</h3>
          <button type="button" class="btn btn-outline" style="padding:0.25rem 0.6rem;" onclick="document.getElementById('finance-tools-modal').classList.remove('open')">&times;</button>
        </div>
        <div style="display:flex;gap:0.4rem;flex-wrap:wrap;margin-bottom:0.75rem;">
          <button type="button" class="btn btn-outline" style="padding:0.26rem 0.6rem;font-size:0.78rem;" onclick="loadFinanceToolTab('tax')">FY Tax Summary</button>
          <button type="button" class="btn btn-outline" style="padding:0.26rem 0.6rem;font-size:0.78rem;" onclick="loadFinanceToolTab('dues')">Family Dues</button>
          <button type="button" class="btn btn-outline" style="padding:0.26rem 0.6rem;font-size:0.78rem;" onclick="loadFinanceToolTab('dups')">Duplicate JEs</button>
        </div>
        <div id="finance-tools-body" style="max-height:65vh;overflow-y:auto;font-size:0.8rem;"></div>
      </div>`;
      document.body.appendChild(modal);
    }
    modal.classList.add('open');
    loadFinanceToolTab(initialTab || 'tax');
  };

  window.loadFinanceToolTab = async function (tab) {
    const body = document.getElementById('finance-tools-body');
    if (!body) return;
    body.innerHTML = '<div style="color:var(--text-muted);">Loading...</div>';
    try {
      if (tab === 'tax') {
        const d = await _stmtGet('get_fy_tax_summary');
        body.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.5rem;"><strong>${esc(d.fy_label)} (${esc(d.from_date)} to ${esc(d.to_date)})</strong><button type="button" class="btn btn-outline" style="padding:0.18rem 0.5rem;font-size:0.74rem;" onclick="window.print()">Print</button></div>
          <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:0.5rem;margin-bottom:0.75rem;">
            <div style="border:1px solid var(--border-color);border-radius:8px;padding:0.5rem;"><div style="font-size:0.7rem;color:var(--text-muted);">Income</div><strong>${esc(inr(d.total_income))}</strong></div>
            <div style="border:1px solid var(--border-color);border-radius:8px;padding:0.5rem;"><div style="font-size:0.7rem;color:var(--text-muted);">Expense</div><strong>${esc(inr(d.total_expense))}</strong></div>
            <div style="border:1px solid var(--border-color);border-radius:8px;padding:0.5rem;"><div style="font-size:0.7rem;color:var(--text-muted);">Net Surplus</div><strong>${esc(inr(d.net_surplus))}</strong></div>
          </div>
          <div style="font-weight:700;margin-bottom:0.3rem;">Tag Totals (${(d.tags || []).length})</div>
          ${(d.tags || []).length ? d.tags.map((t) => `<div style="display:flex;justify-content:space-between;padding:0.25rem 0;border-bottom:1px solid var(--border-color);"><span>${esc(t.tag)} (${t.tx_count})</span><strong>${esc(inr(t.amount))}</strong></div>`).join('') : '<div style="color:var(--text-muted);margin-bottom:0.5rem;">No tagged entries in this FY.</div>'}
          <div style="font-weight:700;margin:0.65rem 0 0.3rem;">Top Expenses</div>
          ${(d.expense || []).map((e) => `<div style="display:flex;justify-content:space-between;padding:0.25rem 0;border-bottom:1px solid var(--border-color);"><span>${(typeof _acctLinkHtml === 'function') ? _acctLinkHtml(e.account, e.account_name, true) : esc(e.account_name)}</span><strong>${esc(inr(e.amount))}</strong></div>`).join('')}`;
      } else if (tab === 'dues') {
        const d = await _stmtGet('get_family_dues_summary');
        const rows = d.dues || [];
        body.innerHTML = rows.length
          ? rows.map((r) => `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;padding:0.45rem 0;border-bottom:1px solid var(--border-color);">
              <div><strong>${esc(r.family_company)}</strong><div style="font-size:0.72rem;color:var(--text-muted);">${(typeof _acctLinkHtml === 'function') ? _acctLinkHtml(r.clearing_account, r.clearing_account, true) : esc(r.clearing_account)} · ${esc(r.direction)}</div></div>
              <div style="display:flex;align-items:center;gap:0.5rem;"><strong>${esc(inr(Math.abs(r.balance)))}</strong>${(d.can_write && Math.abs(r.balance) > 0.01) ? `<button type="button" class="btn btn-primary" style="padding:0.16rem 0.5rem;font-size:0.72rem;" onclick="openSettleDuesModal('${escJs(r.family_company)}', ${r.balance})">Settle</button>` : ''}</div>
            </div>`).join('')
          : '<div style="color:var(--text-muted);">No family clearing accounts mapped.</div>';
      } else if (tab === 'dups') {
        const d = await _stmtGet('scan_duplicate_journal_entries', { days: 90 });
        const dups = d.duplicates || [];
        body.innerHTML = dups.length
          ? `<div style="font-weight:700;margin-bottom:0.4rem;">${dups.length} Possible Duplicate Pair(s) (last ${d.days}d)</div>` +
            dups.map((x) => `<div style="padding:0.4rem 0;border-bottom:1px solid var(--border-color);font-size:0.74rem;">
              <div><strong>${esc(inr(x.amount))}</strong> (${esc(x.side)}) · ${(typeof _acctLinkHtml === 'function') ? _acctLinkHtml(x.account, x.account, true) : esc(x.account)} · ${x.date_diff}d apart</div>
              <div style="color:var(--text-muted);margin-top:0.15rem;">
                <button type="button" class="acct-link-btn" onclick="openRefOrDesk('${escJs(x.je_a)}')">${esc(x.je_a)}</button> (${esc(x.date_a)}) ${esc(x.remark_a)}
                <br><button type="button" class="acct-link-btn" onclick="openRefOrDesk('${escJs(x.je_b)}')">${esc(x.je_b)}</button> (${esc(x.date_b)}) ${esc(x.remark_b)}
              </div>
            </div>`).join('')
          : '<div style="color:var(--text-muted);">No duplicate Journal Entries detected in the last 90 days.</div>';
      }
    } catch (e) {
      body.innerHTML = `<div style="color:#dc2626;">${esc(e.message || 'Failed to load tool.')}</div>`;
    }
  };

  window.openSettleDuesModal = async function (familyCompany, balance) {
    document.getElementById('finance-tools-modal')?.classList.remove('open');
    if (typeof openTxModal !== 'function') return;
    await openTxModal();
    const famPill = document.querySelector('#modal-tx-type-pills .pill-btn[data-type="Family"]');
    if (famPill && typeof setModalTxType === 'function') setModalTxType('Family', famPill);
    const fc = document.getElementById('tx-family-company');
    if (fc) fc.value = familyCompany;
    const ftt = document.getElementById('tx-family-tx-type');
    if (ftt) ftt.value = balance > 0 ? 'Settlement Received' : 'Expense Paid on Behalf';
    const amt = document.getElementById('tx-amount-expr');
    if (amt) { amt.value = String(Math.abs(balance).toFixed(2)); if (typeof updateAmountPreview === 'function') updateAmountPreview(); }
  };

  let _tnebAnomaliesCache = [];

  window.renderTnebAnomaliesBanner = function (owners, prop) {
    const box = document.getElementById('tneb-anomalies-banner');
    if (!box) return;
    const ownerSet = new Set(Array.isArray(owners) ? owners : []);
    const items = _tnebAnomaliesCache.filter((a) =>
      (!ownerSet.size || ownerSet.has(a.owner_company || '')) &&
      (!prop || (a.property || '') === prop)
    );
    if (!items.length) {
      box.style.display = 'none';
      return;
    }
    box.style.display = 'block';
    const scopeLbl = prop ? ` for ${esc(prop)}` : (ownerSet.size ? ` (${ownerSet.size} owner${ownerSet.size === 1 ? '' : 's'})` : '');
    box.innerHTML = `<strong>⚠ ${items.length} Usage Spike${items.length === 1 ? '' : 's'}${scopeLbl} (&ge;40% above avg):</strong> ` +
      items.slice(0, 6).map((a) => {
        const namePart = prop
          ? `<strong>${esc(a.service_no)}</strong>${a.meter_label ? ' (' + esc(a.meter_label) + ')' : ''}`
          : `<button type="button" class="acct-link-btn" style="color:#92400e;font-weight:600;font-size:0.79rem;" onclick="const s=document.getElementById('tneb-property-select');if(s){s.value='${escJs(a.property)}';if(typeof renderTnebTable==='function')renderTnebTable();}">${esc(a.property)}</button>${a.meter_label ? ' (' + esc(a.meter_label) + ')' : ''}`;
        return `${namePart}: <strong>${a.units}u</strong> vs avg ${a.avg_units}u (+${a.spike_pct}%)`;
      }).join(' · ');
  };

  window.loadTnebAnomaliesUI = async function () {
    const box = document.getElementById('tneb-anomalies-banner');
    if (!box) return;
    try {
      const data = await _stmtGet('get_tneb_anomalies', { threshold_pct: 40 });
      _tnebAnomaliesCache = data.anomalies || [];
      const owners = typeof getSelectedTnebOwners === 'function' ? getSelectedTnebOwners() : [];
      const prop = (document.getElementById('tneb-property-select') || {}).value || '';
      renderTnebAnomaliesBanner(owners, prop);
    } catch (_) {
      box.style.display = 'none';
    }
  };

  window.printRentReceipt = function () {
    const txt = document.getElementById('rr-text')?.textContent || '';
    if (!txt) return;
    const win = window.open('', '_blank', 'width=540,height=480');
    if (!win) { window.print(); return; }
    win.document.write(`<!doctype html><html><head><title>Rent Receipt</title><style>body{font-family:system-ui,sans-serif;padding:24px;}pre{white-space:pre-wrap;border:1px solid #cbd5e1;border-radius:8px;padding:16px;font-size:14px;line-height:1.5;}</style></head><body><pre>${esc(txt)}</pre><script>window.onload=()=>window.print();</script></body></html>`);
    win.document.close();
  };

  // ---------- 9. Transactions Bulk Actions & Saved Filter Views ----------
  window._txSelectedSet = new Set();

  function _updateTxBulkBar() {
    const count = window._txSelectedSet.size;
    const bar = document.getElementById('tx-bulk-bar');
    const lbl = document.getElementById('tx-bulk-count');
    if (bar) bar.style.display = count > 0 ? 'flex' : 'none';
    if (lbl) lbl.textContent = `${count} selected`;
  }

  window.toggleTxCardSelect = function (vno, checked) {
    if (checked) window._txSelectedSet.add(vno);
    else window._txSelectedSet.delete(vno);
    _updateTxBulkBar();
  };

  window.selectAllVisibleTx = function () {
    const boxes = document.querySelectorAll('#tx-list .tx-bulk-chk');
    const allChecked = boxes.length > 0 && Array.from(boxes).every((b) => b.checked);
    boxes.forEach((b) => {
      b.checked = !allChecked;
      if (!allChecked) window._txSelectedSet.add(b.dataset.vno);
      else window._txSelectedSet.delete(b.dataset.vno);
    });
    _updateTxBulkBar();
  };

  window.clearTxBulkSelection = function () {
    window._txSelectedSet.clear();
    document.querySelectorAll('#tx-list .tx-bulk-chk').forEach((b) => { b.checked = false; });
    _updateTxBulkBar();
  };

  window.bulkTagSelectedTxUI = async function () {
    const vnos = Array.from(window._txSelectedSet);
    if (!vnos.length) return;
    const tag = (document.getElementById('tx-bulk-tag-input')?.value || '').trim();
    if (!tag) { toast('Enter a tag name first.', 'error'); return; }
    try {
      const res = await _stmtPost('bulk_tag_journal_entries', { voucher_nos: JSON.stringify(vnos), tag });
      toast(`Tagged ${res.updated || 0} transaction(s) with "${tag}"`, 'success');
      document.getElementById('tx-bulk-tag-input').value = '';
      clearTxBulkSelection();
      if (typeof loadTransactions === 'function') loadTransactions(false);
    } catch (e) {
      toast(e.message || 'Bulk tag failed', 'error');
    }
  };

  window.bulkApplyRulesSelectedTxUI = async function () {
    const vnos = Array.from(window._txSelectedSet);
    if (!vnos.length) return;
    try {
      const res = await _stmtPost('bulk_apply_rules_to_jes', { voucher_nos: JSON.stringify(vnos) });
      toast(`Rules matched ${res.matched || 0} of ${res.scanned || 0} transaction(s)`, 'success');
      clearTxBulkSelection();
      if (typeof loadTransactions === 'function') loadTransactions(false);
    } catch (e) {
      toast(e.message || 'Bulk rule run failed', 'error');
    }
  };

  const SAVED_VIEWS_KEY = 'family_erp_saved_tx_views_v1';
  function _getSavedTxViews() {
    try { return JSON.parse(localStorage.getItem(SAVED_VIEWS_KEY) || '[]') || []; } catch (_) { return []; }
  }
  function _setSavedTxViews(arr) {
    try { localStorage.setItem(SAVED_VIEWS_KEY, JSON.stringify(arr)); } catch (_) {}
  }

  window.renderSavedTxViews = function () {
    const box = document.getElementById('tx-saved-views-bar');
    if (!box) return;
    const builtIn = [
      { id: '__this_fy__', label: 'This FY', builtin: true },
      { id: '__cc__', label: 'Credit Cards', builtin: true },
    ];
    const custom = _getSavedTxViews();
    const chips = builtIn.map((v) =>
      `<button type="button" class="pill-btn" style="font-size:0.72rem;padding:0.18rem 0.55rem;" onclick="applyBuiltinTxView('${v.id}')">${esc(v.label)}</button>`
    ).concat(custom.map((v, idx) =>
      `<span style="display:inline-flex;align-items:center;gap:0.15rem;"><button type="button" class="pill-btn" style="font-size:0.72rem;padding:0.18rem 0.55rem;" onclick="applyCustomTxView(${idx})">${esc(v.name)}</button><button type="button" class="acct-link-btn" style="font-size:0.7rem;color:#dc2626;" title="Delete view" onclick="deleteCustomTxView(${idx})">&times;</button></span>`
    ));
    box.innerHTML = `<span style="font-size:0.72rem;color:var(--text-muted);font-weight:600;">Views:</span>` +
      chips.join('') +
      `<button type="button" class="btn btn-outline" style="padding:0.15rem 0.48rem;font-size:0.71rem;margin-left:0.2rem;" onclick="saveCurrentTxViewUI()">+ Save View</button>`;
  };

  window.applyBuiltinTxView = function (id) {
    if (typeof clearAllTxFiltersUI === 'function') clearAllTxFiltersUI();
    if (id === '__this_fy__' && typeof applyTxDatePreset === 'function') {
      applyTxDatePreset('fy');
    } else if (id === '__cc__') {
      const s = document.getElementById('tx-search');
      if (s) s.value = 'Credit Card';
      if (typeof loadTransactions === 'function') loadTransactions(false);
    }
  };

  window.saveCurrentTxViewUI = async function () {
    const name = ((await portalPrompt('Name for this saved filter view:', '')) || '').trim();
    if (!name) return;
    const views = _getSavedTxViews();
    const activeTypes = (typeof txTypeFilters !== 'undefined' && Array.isArray(txTypeFilters)) ? txTypeFilters.slice() : [];
    const activeAccounts = [];
    if (typeof txAccountFilter !== 'undefined' && txAccountFilter) activeAccounts.push(txAccountFilter);
    if (typeof txAccountsFilter !== 'undefined' && Array.isArray(txAccountsFilter)) {
      txAccountsFilter.forEach((a) => { if (a && !activeAccounts.includes(a)) activeAccounts.push(a); });
    }
    views.push({
      name,
      tx_type: typeof txTypeFilter !== 'undefined' ? txTypeFilter : '',
      tx_types: activeTypes,
      accounts: activeAccounts,
      from_date: document.getElementById('tx-from-date')?.value || '',
      to_date: document.getElementById('tx-to-date')?.value || '',
      search: document.getElementById('tx-search')?.value || '',
      search_mode: typeof txSearchMode !== 'undefined' ? txSearchMode : 'or',
      tags: Array.isArray(typeof txSelectedTags !== 'undefined' ? txSelectedTags : null) ? txSelectedTags.slice() : [],
    });
    _setSavedTxViews(views);
    renderSavedTxViews();
    toast(`Saved view "${name}"`, 'success');
  };

  window.applyCustomTxView = function (idx) {
    const v = _getSavedTxViews()[idx];
    if (!v) return;
    if (document.getElementById('tx-from-date')) document.getElementById('tx-from-date').value = v.from_date || '';
    if (document.getElementById('tx-to-date')) document.getElementById('tx-to-date').value = v.to_date || '';
    if (document.getElementById('tx-search')) document.getElementById('tx-search').value = v.search || '';
    if (typeof txSearchMode !== 'undefined') {
      txSearchMode = (v.search_mode === 'and') ? 'and' : 'or';
      if (typeof _syncTxSearchModeBtn === 'function') _syncTxSearchModeBtn();
    }
    if (Array.isArray(v.tags) && typeof txSelectedTags !== 'undefined') {
      txSelectedTags = v.tags.slice();
      if (typeof _syncTxTagFilterUI === 'function') _syncTxTagFilterUI();
    }
    if (typeof txAccountsFilter !== 'undefined') {
      txAccountFilter = '';
      txAccountLabel = '';
      txAccountsFilter = Array.isArray(v.accounts) ? v.accounts.slice() : [];
      if (typeof _syncTxAcctFilterUI === 'function') _syncTxAcctFilterUI();
    }
    if (Array.isArray(v.tx_types) && typeof txTypeFilters !== 'undefined') {
      txTypeFilters = v.tx_types.slice();
      txTypeFilter = txTypeFilters.length === 1 ? txTypeFilters[0] : '';
      if (typeof _syncTxTypePillsUI === 'function') _syncTxTypePillsUI();
      if (typeof loadTransactions === 'function') loadTransactions(false);
    } else {
      const pill = document.querySelector(`#tx-type-pills .pill-btn[data-type="${(window.CSS && CSS.escape) ? CSS.escape(v.tx_type || '') : String(v.tx_type || '').replace(/["\\]/g, '')}"]`);
      if (typeof setTxTypeFilter === 'function') setTxTypeFilter(v.tx_type || '', pill);
      else if (typeof loadTransactions === 'function') loadTransactions(false);
    }
  };

  window.deleteCustomTxView = function (idx) {
    const views = _getSavedTxViews();
    views.splice(idx, 1);
    _setSavedTxViews(views);
    renderSavedTxViews();
  };

  document.addEventListener('click', (e) => {
    document.querySelectorAll('details.owner-multi-dropdown[open]').forEach((d) => {
      if (!d.contains(e.target)) d.removeAttribute('open');
    });
  });

  document.addEventListener('DOMContentLoaded', () => {
    renderSavedTxViews();
    enhanceAllSearchableSelects();
  });

  // ---------- 10. Reusable Searchable Select Enhancer ----------
  const SEARCHABLE_SELECT_SELECTOR = [
    '#stmt-counter-account',
    '#rec-from-account',
    '#rec-to-account',
    '#tpl-from-account',
    '#tpl-to-account',
    '#bud-account',
    '#sg-account',
    '#pref-default-from',
    '#na-parent',
    '#lease-property',
    '#tbill-lease',
    '#us-rule',
    '#tneb-property-select',
    'select[id^="la-target-"]',
    'select[id^="la-counter-"]',
  ].join(', ');

  window.enhanceSelectToSearchable = function (sel) {
    if (!sel || sel.tagName !== 'SELECT' || sel.dataset.searchableEnhanced === '1') return;
    sel.dataset.searchableEnhanced = '1';

    const wrap = document.createElement('div');
    const isInline = sel.id === 'tneb-property-select';
    wrap.className = 'stmt-acct-combo searchable-select-wrap' + (isInline ? ' is-inline' : '');

    const input = document.createElement('input');
    input.type = 'text';
    input.autocomplete = 'off';
    input.className = (sel.className || 'form-control') + ' searchable-select-input';
    input.placeholder = 'Search...';
    if (sel.style.cssText) {
      input.style.cssText = sel.style.cssText.replace(/display\s*:\s*none\s*;?/gi, '');
    }
    input.style.width = isInline ? '185px' : '100%';

    // Transfer required validation to visible input so hidden select never blocks submit
    if (sel.required) {
      sel.required = false;
      input.required = true;
    }

    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'searchable-select-clear';
    clearBtn.title = 'Clear';
    clearBtn.setAttribute('aria-label', 'Clear');
    clearBtn.innerHTML = '&times;';

    const chev = document.createElement('span');
    chev.className = 'searchable-select-chevron';
    chev.innerHTML = '&#9662;';

    const menu = document.createElement('div');
    menu.className = 'stmt-acct-combo-menu';

    const nativeValDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
    const getNativeVal = () => nativeValDesc.get.call(sel);
    const setNativeVal = (v) => nativeValDesc.set.call(sel, v);

    function hasEmptyOption() {
      return Array.from(sel.options || []).some((o) => o.value === '' && !o.disabled);
    }

    function updateClearBtn() {
      const hasVal = getNativeVal() !== '';
      const hasText = input.value.length > 0;
      const show = (document.activeElement === input) ? hasText : hasVal;
      clearBtn.style.display = show ? 'inline-flex' : 'none';
      wrap.classList.toggle('has-clear', show);
    }

    function syncLabelFromSelect() {
      const idx = sel.selectedIndex;
      const opt = idx >= 0 ? sel.options[idx] : null;
      input.value = opt ? (opt.text || opt.value || '') : '';
      if (input.required) {
        input.setCustomValidity(getNativeVal() ? '' : 'Please select a valid option.');
      }
      updateClearBtn();
    }

    function renderMenu(query) {
      const q = String(query || '').trim().toLowerCase();
      const opts = Array.from(sel.options || []).map((o) => ({
        value: o.value,
        label: o.text || o.value,
        disabled: o.disabled,
      })).filter((o) => !o.disabled);
      const matches = q
        ? opts.filter((o) => o.label.toLowerCase().includes(q) || o.value.toLowerCase().includes(q))
        : opts;
      if (!matches.length) {
        menu.innerHTML = '<div class="stmt-acct-combo-item" style="color:var(--text-muted);font-style:italic;pointer-events:none;">No matches</div>';
        return;
      }
      const curVal = getNativeVal();
      menu.innerHTML = matches.slice(0, 80).map((o, i) => {
        const cls = 'stmt-acct-combo-item' + ((i === 0 && q) || (!q && o.value === curVal) ? ' is-active' : '');
        return `<div class="${cls}" data-val="${esc(o.value)}">${esc(o.label)}</div>`;
      }).join('');
      menu.querySelectorAll('.stmt-acct-combo-item[data-val]').forEach((item) => {
        item.addEventListener('mousedown', (ev) => {
          ev.preventDefault();
          pickValue(item.dataset.val);
        });
      });
    }

    function pickValue(val) {
      setNativeVal(val);
      menu.style.display = 'none';
      syncLabelFromSelect();
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    }

    // Patch instance .value setter so programmatic updates sync the visible input
    try {
      Object.defineProperty(sel, 'value', {
        configurable: true,
        get() { return getNativeVal(); },
        set(v) {
          setNativeVal(v);
          syncLabelFromSelect();
        },
      });
    } catch (_) {}

    clearBtn.addEventListener('mousedown', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const focused = (document.activeElement === input);
      const curIdx = sel.selectedIndex;
      const curLabel = curIdx >= 0 && sel.options[curIdx] ? (sel.options[curIdx].text || sel.options[curIdx].value || '') : '';
      const typingQuery = focused && input.value !== curLabel;

      if (typingQuery) {
        input.value = '';
        renderMenu('');
        menu.style.display = 'block';
        updateClearBtn();
        return;
      }

      if (hasEmptyOption() && getNativeVal() !== '') {
        setNativeVal('');
        sel.dispatchEvent(new Event('change', { bubbles: true }));
        if (focused) {
          input.value = '';
          renderMenu('');
          menu.style.display = 'block';
        } else {
          menu.style.display = 'none';
          syncLabelFromSelect();
        }
      } else {
        input.value = '';
        input.focus();
        renderMenu('');
        menu.style.display = 'block';
      }
      updateClearBtn();
    });

    input.addEventListener('focus', () => {
      document.querySelectorAll('.stmt-acct-combo-menu').forEach((m) => { if (m !== menu) m.style.display = 'none'; });
      input.select();
      renderMenu('');
      menu.style.display = 'block';
      updateClearBtn();
    });

    input.addEventListener('input', () => {
      renderMenu(input.value);
      menu.style.display = 'block';
      updateClearBtn();
    });

    input.addEventListener('keydown', (ev) => {
      const items = Array.from(menu.querySelectorAll('.stmt-acct-combo-item[data-val]'));
      if (ev.key === 'Escape') {
        if (menu.style.display === 'block') {
          ev.stopPropagation();
          menu.style.display = 'none';
          syncLabelFromSelect();
        }
        return;
      }
      if (!items.length || menu.style.display !== 'block') return;
      let activeIdx = items.findIndex((x) => x.classList.contains('is-active'));
      if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        activeIdx = (activeIdx + 1) % items.length;
        items.forEach((x, i) => x.classList.toggle('is-active', i === activeIdx));
        items[activeIdx].scrollIntoView({ block: 'nearest' });
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        activeIdx = (activeIdx - 1 + items.length) % items.length;
        items.forEach((x, i) => x.classList.toggle('is-active', i === activeIdx));
        items[activeIdx].scrollIntoView({ block: 'nearest' });
      } else if (ev.key === 'Enter') {
        ev.preventDefault();
        const target = items[activeIdx >= 0 ? activeIdx : 0];
        if (target) pickValue(target.dataset.val);
      }
    });

    input.addEventListener('blur', () => {
      setTimeout(() => {
        menu.style.display = 'none';
        syncLabelFromSelect();
      }, 120);
    });

    sel.addEventListener('change', syncLabelFromSelect);

    const obs = new MutationObserver(() => {
      if (document.activeElement !== input) syncLabelFromSelect();
    });
    obs.observe(sel, { childList: true, subtree: true });

    // Wrap select in place and hide native element
    sel.parentNode.insertBefore(wrap, sel);
    sel.style.display = 'none';
    wrap.appendChild(sel);
    wrap.appendChild(input);
    wrap.appendChild(clearBtn);
    wrap.appendChild(chev);
    wrap.appendChild(menu);

    syncLabelFromSelect();
  };

  window.enhanceAllSearchableSelects = function (root) {
    (root || document).querySelectorAll(SEARCHABLE_SELECT_SELECTOR).forEach(enhanceSelectToSearchable);
  };

  // Auto-enhance dynamically inserted modals (e.g., na-parent, us-rule, la-target-*, la-counter-*)
  const _selBodyObs = new MutationObserver((mutations) => {
    for (const m of mutations) {
      for (const node of m.addedNodes) {
        if (node.nodeType !== 1) continue;
        if (node.matches && node.matches(SEARCHABLE_SELECT_SELECTOR)) enhanceSelectToSearchable(node);
        if (node.querySelectorAll) node.querySelectorAll(SEARCHABLE_SELECT_SELECTOR).forEach(enhanceSelectToSearchable);
      }
    }
  });
  if (document.body) {
    _selBodyObs.observe(document.body, { childList: true, subtree: true });
  } else {
    document.addEventListener('DOMContentLoaded', () => _selBodyObs.observe(document.body, { childList: true, subtree: true }));
  }

  // ---------- 10b. Reusable Clear Button for All Search Boxes & Account Combos ----------
  const CLEARABLE_SEARCH_SELECTOR = [
    'input[type="search"]',
    '.stmt-acct-combo > input[type="text"]',
    '#stmt-subject-filter',
    '.stmt-split-acct',
    '.txd-split-acct',
    '.tx-split-acct',
    'input[list="pending-acct-datalist"]',
  ].join(', ');

  window.enhanceClearableSearch = function (inp) {
    if (!inp || inp.tagName !== 'INPUT') return;
    if (inp.classList.contains('searchable-select-input') || inp.dataset.clearableEnhanced === '1') return;
    inp.dataset.clearableEnhanced = '1';

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'search-clear-btn';
    btn.title = 'Clear';
    btn.setAttribute('aria-label', 'Clear');
    btn.innerHTML = '&times;';

    const nativeInputValDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
    const getVal = () => nativeInputValDesc.get.call(inp);
    const setVal = (v) => nativeInputValDesc.set.call(inp, v);

    function syncBtn() {
      const show = getVal().length > 0 && !inp.disabled && !inp.readOnly;
      btn.style.display = show ? 'inline-flex' : 'none';
      inp.classList.toggle('has-search-clear', show);
    }

    try {
      Object.defineProperty(inp, 'value', {
        configurable: true,
        get() { return getVal(); },
        set(v) {
          setVal(v);
          syncBtn();
        },
      });
    } catch (_) {}

    btn.addEventListener('mousedown', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const wasFocused = (document.activeElement === inp);
      const combo = inp.closest('.stmt-acct-combo');

      setVal('');
      syncBtn();

      if (combo) {
        const fieldId = combo.getAttribute('data-acct-combo');
        const menu = combo.querySelector('.stmt-acct-combo-menu');
        if (fieldId && typeof window.setModalAccountValue === 'function') {
          window.setModalAccountValue(fieldId, '', true);
          if (wasFocused) {
            inp.dispatchEvent(new Event('input', { bubbles: true }));
          } else if (menu) {
            menu.style.display = 'none';
          }
          syncBtn();
          return;
        }
        const stmtRowMatch = (inp.id || '').match(/^(stmt-(?:m-)?row-acct)-(\d+)-(\d+)$/);
        if (stmtRowMatch && !wasFocused && typeof window.pickStmtAcctSearch === 'function') {
          window.pickStmtAcctSearch(null, stmtRowMatch[1], Number(stmtRowMatch[2]), Number(stmtRowMatch[3]), '', stmtRowMatch[1].includes('-m-') ? 'm_acct' : 'acct');
          syncBtn();
          return;
        }
        if (wasFocused) {
          inp.dispatchEvent(new Event('input', { bubbles: true }));
        } else {
          if (inp.hasAttribute('data-saved-value')) inp.setAttribute('data-saved-value', '');
          if (menu) menu.style.display = 'none';
          inp.dispatchEvent(new Event('input', { bubbles: true }));
          inp.dispatchEvent(new Event('change', { bubbles: true }));
          if (menu) menu.style.display = 'none';
        }
        syncBtn();
        return;
      }

      inp.dispatchEvent(new Event('input', { bubbles: true }));
      inp.dispatchEvent(new Event('change', { bubbles: true }));
      inp.focus();
      syncBtn();
    });

    ['input', 'change', 'focus', 'blur'].forEach((evt) => inp.addEventListener(evt, syncBtn));

    const inCombo = Boolean(inp.closest('.stmt-acct-combo'));
    if (!inCombo) {
      const wrap = document.createElement('div');
      wrap.className = 'search-clear-wrap';
      if (inp.style.flex) { wrap.style.flex = inp.style.flex; inp.style.flex = ''; }
      if (inp.style.width) { wrap.style.width = inp.style.width; }
      if (inp.style.minWidth) { wrap.style.minWidth = inp.style.minWidth; inp.style.minWidth = '0'; }
      if (inp.style.maxWidth) { wrap.style.maxWidth = inp.style.maxWidth; inp.style.maxWidth = '100%'; }
      inp.style.width = '100%';
      inp.parentNode.insertBefore(wrap, inp);
      wrap.appendChild(inp);
      wrap.appendChild(btn);
    } else {
      const combo = inp.parentNode;
      if (inp.style.minWidth && !combo.style.minWidth) combo.style.minWidth = inp.style.minWidth;
      if (inp.style.maxWidth && !combo.style.maxWidth) combo.style.maxWidth = inp.style.maxWidth;
      if (inp.style.maxWidth) inp.style.width = '100%';
      combo.insertBefore(btn, inp.nextSibling);
    }

    syncBtn();
  };

  window.enhanceAllClearableSearches = function (root) {
    (root || document).querySelectorAll(CLEARABLE_SEARCH_SELECTOR).forEach(enhanceClearableSearch);
  };

  const _clearBodyObs = new MutationObserver((mutations) => {
    for (const m of mutations) {
      for (const node of m.addedNodes) {
        if (node.nodeType !== 1) continue;
        if (node.matches && node.matches(CLEARABLE_SEARCH_SELECTOR)) enhanceClearableSearch(node);
        if (node.querySelectorAll) node.querySelectorAll(CLEARABLE_SEARCH_SELECTOR).forEach(enhanceClearableSearch);
      }
    }
  });
  if (document.body) {
    window.enhanceAllClearableSearches();
    _clearBodyObs.observe(document.body, { childList: true, subtree: true });
  } else {
    document.addEventListener('DOMContentLoaded', () => {
      window.enhanceAllClearableSearches();
      _clearBodyObs.observe(document.body, { childList: true, subtree: true });
    });
  }

  // ---------- 11. TNEB Property Usage / Amount Movement Chart ----------
  const TNEB_CHART_PALETTE = [
    '#1e3a8a', '#059669', '#d97706', '#dc2626', '#7c3aed', '#0891b2', '#db2777', '#65a30d', '#ea580c', '#475569',
  ];
  const _tnebChartState = {
    metric: 'units',
    type: 'line',
    hidden: new Set(),
    lastArgs: null,
  };

  window.setTnebChartMetric = function (metric, btn) {
    _tnebChartState.metric = metric === 'amount' ? 'amount' : 'units';
    document.querySelectorAll('#tneb-chart-metric-pills .pill-btn').forEach((b) => b.classList.toggle('active', b === btn));
    if (_tnebChartState.lastArgs) renderTnebPropertyChart(..._tnebChartState.lastArgs);
  };

  window.setTnebChartType = function (ctype, btn) {
    _tnebChartState.type = ctype === 'bar' ? 'bar' : 'line';
    document.querySelectorAll('#tneb-chart-type-pills .pill-btn').forEach((b) => b.classList.toggle('active', b === btn));
    if (_tnebChartState.lastArgs) renderTnebPropertyChart(..._tnebChartState.lastArgs);
  };

  window.toggleTnebChartSeries = function (svc) {
    if (_tnebChartState.hidden.has(svc)) _tnebChartState.hidden.delete(svc);
    else _tnebChartState.hidden.add(svc);
    if (_tnebChartState.lastArgs) renderTnebPropertyChart(..._tnebChartState.lastArgs);
  };

  window.renderTnebPropertyChart = function (propFilter, rows, allPeriods, fmtPeriod, periodKey) {
    const card = document.getElementById('tneb-property-chart-card');
    if (!card) return;
    if (!propFilter || !rows || !rows.length || !allPeriods || !allPeriods.length) {
      card.style.display = 'none';
      _tnebChartState.lastArgs = null;
      return;
    }

    _tnebChartState.lastArgs = [propFilter, rows, allPeriods, fmtPeriod, periodKey];
    card.style.display = 'block';

    const titleEl = document.getElementById('tneb-chart-title');
    const subEl = document.getElementById('tneb-chart-subtitle');
    const legendEl = document.getElementById('tneb-chart-legend');
    const wrapEl = document.getElementById('tneb-chart-svg-wrap');
    if (!wrapEl) return;

    const periods = allPeriods.slice(-12);
    const bySvc = {};
    const labelMap = {};
    for (const r of rows) {
      const sn = r.service_no || 'Unknown';
      if (!bySvc[sn]) bySvc[sn] = {};
      if (r.meter_label && !labelMap[sn]) labelMap[sn] = r.meter_label;
      bySvc[sn][periodKey(r)] = r;
    }

    const svcList = Object.keys(bySvc).sort();
    const metric = _tnebChartState.metric;
    const valOf = (rec) => {
      if (!rec) return 0;
      return metric === 'amount' ? Number(rec.amount_to_be_paid || 0) : Number(rec.units_consumed || 0);
    };
    const fmtVal = (v) => metric === 'amount' ? ('₹' + Math.round(v).toLocaleString('en-IN')) : (`${Number(v.toFixed(1))}u`);

    if (titleEl) titleEl.textContent = `${propFilter} — ${metric === 'amount' ? 'Bill Amount' : 'Units Consumed'} Trend`;
    if (subEl) subEl.textContent = `${svcList.length} consumer no${svcList.length === 1 ? '' : 's'} · ${periods.length} period${periods.length === 1 ? '' : 's'}`;

    const colorOf = (sn, idx) => TNEB_CHART_PALETTE[idx % TNEB_CHART_PALETTE.length];
    if (legendEl) {
      legendEl.innerHTML = svcList.map((sn, i) => {
        const c = colorOf(sn, i);
        const hidden = _tnebChartState.hidden.has(sn);
        const lbl = labelMap[sn] ? ` (${labelMap[sn]})` : '';
        return `<button type="button" onclick="toggleTnebChartSeries('${escJs(sn)}')" title="Click to show/hide" style="display:inline-flex;align-items:center;gap:0.32rem;padding:0.16rem 0.5rem;border-radius:999px;border:1px solid var(--border-color);background:var(--card-bg);font-size:0.72rem;cursor:pointer;opacity:${hidden ? '0.4' : '1'};text-decoration:${hidden ? 'line-through' : 'none'};color:var(--text-main);">
          <span style="width:9px;height:9px;border-radius:50%;background:${c};display:inline-block;"></span>
          <span>${esc(sn + lbl)}</span>
        </button>`;
      }).join('');
    }

    const visibleSvcs = svcList.filter((sn) => !_tnebChartState.hidden.has(sn));
    if (!visibleSvcs.length) {
      wrapEl.innerHTML = '<div style="font-size:0.8rem;color:var(--text-muted);padding:1rem;text-align:center;">All consumer numbers hidden — click a legend chip above to show.</div>';
      return;
    }

    // Compute Y range
    let maxVal = 0;
    for (const sn of visibleSvcs) {
      for (const pk of periods) {
        const v = valOf(bySvc[sn][pk]);
        if (v > maxVal) maxVal = v;
      }
    }
    maxVal = Math.max(maxVal, 10);

    const W = Math.max(660, periods.length * 76);
    const H = 240;
    const padL = 56, padR = 20, padT = 16, padB = 42;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const yOf = (v) => padT + plotH - (v / maxVal) * plotH;

    // Gridlines (4 steps)
    let gridSvg = '';
    for (let g = 0; g <= 4; g++) {
      const gv = (maxVal * g) / 4;
      const gy = yOf(gv);
      gridSvg += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W - padR}" y2="${gy.toFixed(1)}" stroke="var(--border-color)" stroke-dasharray="${g === 0 ? '' : '3,3'}" stroke-width="1"/>`;
      gridSvg += `<text x="${padL - 6}" y="${(gy + 3.5).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${esc(metric === 'amount' ? '₹' + Math.round(gv).toLocaleString('en-IN') : Math.round(gv))}</text>`;
    }

    let dataSvg = '';
    let xLabelsSvg = '';

    if (_tnebChartState.type === 'bar') {
      const slotW = plotW / periods.length;
      const groupW = Math.min(slotW * 0.82, Math.max(24, visibleSvcs.length * 16));
      const barW = Math.max(4, groupW / visibleSvcs.length - 2);
      periods.forEach((pk, pi) => {
        const cx = padL + slotW * pi + slotW / 2;
        const startX = cx - groupW / 2;
        visibleSvcs.forEach((sn, si) => {
          const origIdx = svcList.indexOf(sn);
          const color = colorOf(sn, origIdx);
          const rec = bySvc[sn][pk];
          const v = valOf(rec);
          const bh = Math.max(0, (v / maxVal) * plotH);
          const bx = startX + si * (barW + 2);
          const by = padT + plotH - bh;
          const units = rec ? Number(rec.units_consumed || 0) : 0;
          const amt = rec ? Number(rec.amount_to_be_paid || 0) : 0;
          const avg = units > 0 ? (amt / units).toFixed(2) : '0.00';
          const tip = `${sn}${labelMap[sn] ? ' (' + labelMap[sn] + ')' : ''} · ${fmtPeriod(pk)} | ${units}u | ₹${amt.toLocaleString('en-IN')} | ₹${avg}/u`;
          dataSvg += `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="${color}" opacity="0.9"><title>${esc(tip)}</title></rect>`;
        });
        xLabelsSvg += `<text x="${cx.toFixed(1)}" y="${H - 18}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${esc(fmtPeriod(pk))}</text>`;
      });
    } else {
      const xOf = (pi) => periods.length > 1 ? padL + (pi / (periods.length - 1)) * plotW : padL + plotW / 2;
      periods.forEach((pk, pi) => {
        xLabelsSvg += `<text x="${xOf(pi).toFixed(1)}" y="${H - 18}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${esc(fmtPeriod(pk))}</text>`;
      });
      visibleSvcs.forEach((sn) => {
        const origIdx = svcList.indexOf(sn);
        const color = colorOf(sn, origIdx);
        const pts = [];
        let dots = '';
        periods.forEach((pk, pi) => {
          const rec = bySvc[sn][pk];
          if (!rec) return;
          const v = valOf(rec);
          const cx = xOf(pi);
          const cy = yOf(v);
          pts.push(`${cx.toFixed(1)},${cy.toFixed(1)}`);
          const units = Number(rec.units_consumed || 0);
          const amt = Number(rec.amount_to_be_paid || 0);
          const avg = units > 0 ? (amt / units).toFixed(2) : '0.00';
          const tip = `${sn}${labelMap[sn] ? ' (' + labelMap[sn] + ')' : ''} · ${fmtPeriod(pk)} | ${units}u | ₹${amt.toLocaleString('en-IN')} | ₹${avg}/u`;
          dots += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="3.8" fill="${color}" stroke="var(--card-bg)" stroke-width="1.3"><title>${esc(tip)}</title></circle>`;
        });
        if (pts.length > 1) {
          dataSvg += `<polyline fill="none" stroke="${color}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" points="${pts.join(' ')}"/>`;
        }
        dataSvg += dots;
      });
    }

    // Small latest-period summary footnote
    const lastPk = periods[periods.length - 1];
    const lastTotal = visibleSvcs.reduce((acc, sn) => acc + valOf(bySvc[sn][lastPk]), 0);
    const foot = `<div style="display:flex;justify-content:space-between;font-size:0.72rem;color:var(--text-muted);margin-top:0.25rem;flex-wrap:wrap;gap:0.4rem;">
      <span>Hover any point/bar for Units, Amount &amp; &#8377;/unit</span>
      <span>Latest (${esc(fmtPeriod(lastPk))}) visible total: <strong style="color:var(--text-main);">${esc(fmtVal(lastTotal))}</strong></span>
    </div>`;

    wrapEl.innerHTML = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;max-height:270px;height:auto;display:block;">${gridSvg}${dataSvg}${xLabelsSvg}</svg>${foot}`;
  };

  // ---------- 12. Quick Wins: Cover Overspending, History Drawer, Payee Auto-Fill, Stmt Balance Check, Rent Aging & WhatsApp Reminder ----------
  window.openCoverOverspendingModal = function (targetBudgetName) {
    const list = (typeof budgetsCache !== 'undefined' && Array.isArray(budgetsCache)) ? budgetsCache : (window.budgetsCache || []);
    const target = list.find((b) => b.name === targetBudgetName);
    if (!target) return;
    const shortfall = Math.max(0, Math.round(Math.abs(Number(target.remaining || 0)) * 100) / 100);
    const sources = list.filter((b) => b.name !== targetBudgetName && Number(b.remaining || 0) > 0 && Number(b.limit_amount || 0) > 0);
    if (!sources.length) {
      if (window.showToast) showToast('No surplus budgets available to cover overspending.', 'warning');
      return;
    }

    let modal = document.getElementById('cover-budget-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'cover-budget-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    const optsHtml = sources.map((s) => `<option value="${esc(s.name)}">${esc(s.budget_name)} (Remaining ${esc(inr(s.remaining))})</option>`).join('');
    modal.innerHTML = `<div class="modal-dialog" style="max-width:420px;width:95%;">
      <div class="modal-header">
        <h3 style="margin:0;font-size:1rem;">Cover Overspending</h3>
        <button type="button" class="btn btn-outline" style="padding:0.2rem 0.55rem;" onclick="document.getElementById('cover-budget-modal').classList.remove('open')">&times;</button>
      </div>
      <div style="font-size:0.82rem;color:var(--text-muted);margin-bottom:0.75rem;">
        Move budget limit into <strong>${esc(target.budget_name)}</strong> (overspent by <strong style="color:var(--danger-text);">${esc(inr(shortfall))}</strong>).
      </div>
      <div class="form-field">
        <label for="cover-src-budget">Move From (Surplus Budget)</label>
        <select id="cover-src-budget" class="form-control">${optsHtml}</select>
      </div>
      <div class="form-field">
        <label for="cover-amt-input">Amount to Move (&#8377;)</label>
        <input type="number" id="cover-amt-input" class="form-control" step="0.01" min="1" value="${shortfall}">
      </div>
      <div style="display:flex;justify-content:flex-end;gap:0.5rem;margin-top:0.85rem;">
        <button type="button" class="btn btn-outline" onclick="document.getElementById('cover-budget-modal').classList.remove('open')">Cancel</button>
        <button type="button" id="cover-budget-submit-btn" class="btn btn-primary" onclick="submitCoverOverspending('${escJs(targetBudgetName)}')">Move Money</button>
      </div>
    </div>`;
    modal.classList.add('open');
  };

  window.submitCoverOverspending = async function (toBudget) {
    const fromBudget = (document.getElementById('cover-src-budget') || {}).value;
    const amount = Number((document.getElementById('cover-amt-input') || {}).value || 0);
    if (!fromBudget || amount <= 0) {
      if (window.showToast) showToast('Enter a valid amount and source budget.', 'warning');
      return;
    }
    const submitBtn = document.getElementById('cover-budget-submit-btn');
    const url = (typeof _core.apiUrl === 'function')
      ? _core.apiUrl('move_budget_amount')
      : (typeof window.apiUrl === 'function' ? window.apiUrl('move_budget_amount') : '/api/method/family_erp.api.portal.move_budget_amount');
    const body = { from_budget: fromBudget, to_budget: toBudget, amount };
    const comp = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? PORTAL_COMPANY : (window.PORTAL_COMPANY || '');
    if (comp) body.company = comp;
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || '')) },
        credentials: 'same-origin',
        body: JSON.stringify(body),
      });
      const j = await r.json();
      if (!r.ok || j.exc) {
        if (window.showToast) showToast((j._server_messages && j._server_messages.includes('less than') ? 'Source budget limit is too low.' : 'Failed to move budget amount.'), 'error');
        return;
      }
      document.getElementById('cover-budget-modal').classList.remove('open');
      if (window.showToast) showToast(`Moved ${inr(amount)} successfully`, 'success');
      if (typeof window.notifyLedgerChanged === 'function') window.notifyLedgerChanged('budget-cover');
      else {
        if (typeof window.loadBudgets === 'function') window.loadBudgets();
        if (typeof window.loadDashboard === 'function') window.loadDashboard();
      }
    } catch (_) {
      if (window.showToast) showToast('Network error moving budget amount.', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  window.openDocHistoryModal = async function (doctype, docname) {
    let modal = document.getElementById('doc-history-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'doc-history-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    modal.innerHTML = `<div class="modal-dialog" style="max-width:480px;width:95%;">
      <div class="modal-header">
        <div>
          <h3 style="margin:0;font-size:1rem;">Change History</h3>
          <div style="font-size:0.75rem;color:var(--text-muted);">${esc(doctype)} &middot; ${esc(docname)}</div>
        </div>
        <button type="button" class="btn btn-outline" style="padding:0.2rem 0.55rem;" onclick="document.getElementById('doc-history-modal').classList.remove('open')">&times;</button>
      </div>
      <div id="doc-history-body" style="max-height:360px;overflow-y:auto;padding:0.35rem 0;color:var(--text-muted);font-size:0.82rem;">Loading history...</div>
    </div>`;
    modal.classList.add('open');
    try {
      const r = await fetch(apiUrl('get_doc_history', { doctype: doctype, docname: docname }), { credentials: 'same-origin' });
      const j = await r.json();
      const events = (j.message && j.message.events) || [];
      const body = document.getElementById('doc-history-body');
      if (!events.length) {
        body.innerHTML = 'No history recorded yet.';
        return;
      }
      body.innerHTML = events.map((ev) => {
        const dt = String(ev.at || '').slice(0, 16).replace('T', ' ');
        if (ev.type === 'created') {
          return `<div class="history-event"><div><strong>Created</strong> by ${esc(ev.by || 'system')}</div><div style="font-size:0.71rem;color:var(--text-muted);">${esc(dt)}</div></div>`;
        }
        const diffHtml = (ev.changes || []).map((c) => `<div style="font-size:0.74rem;margin-top:0.15rem;"><span style="color:var(--text-muted);">${esc(c.field)}:</span> ${(c.old !== '' && c.old != null) ? `<span style="text-decoration:line-through;opacity:0.7;">${esc(c.old)}</span> &rarr; ` : ''}<strong>${esc(c.new || '(empty)')}</strong></div>`).join('');
        return `<div class="history-event"><div><strong>Updated</strong> by ${esc(ev.by || 'user')} <span style="font-size:0.71rem;color:var(--text-muted);">&middot; ${esc(dt)}</span></div>${diffHtml}</div>`;
      }).join('');
    } catch (_) {
      const body = document.getElementById('doc-history-body');
      if (body) body.innerHTML = 'Failed to load change history.';
    }
  };

  let _payeeTimer = null;
  let _lastPayeeData = null;
  window.debouncedPayeeSuggest = function (val) {
    clearTimeout(_payeeTimer);
    const bar = document.getElementById('tx-payee-suggest');
    if (!bar) return;
    const q = String(val || '').trim();
    if (q.length < 2) {
      bar.style.display = 'none';
      _lastPayeeData = null;
      return;
    }
    _payeeTimer = setTimeout(async () => {
      try {
        const r = await fetch(apiUrl('suggest_payee_defaults', { query: q }), { credentials: 'same-origin' });
        const j = await r.json();
        const msg = j.message || {};
        if (!msg.last) {
          bar.style.display = 'none';
          _lastPayeeData = null;
          return;
        }
        _lastPayeeData = msg.last;
        const chips = (msg.top_accounts || []).map((a) => `<button type="button" class="chip-btn" style="padding:0.12rem 0.42rem;font-size:0.7rem;" onclick="applySuggestedPayeeAccount('${escJs(a.account)}', '${escJs(a.tx_type)}')">${esc(a.account_name)} (${a.count})</button>`).join(' ');
        bar.innerHTML = `<div style="min-width:0;flex:1;">Last: <strong>${esc(inr(msg.last.amount))}</strong> (${esc(msg.last.to_account_name)}) on ${esc(msg.last.posting_date)} ${chips ? `<div style="margin-top:0.2rem;display:flex;gap:0.25rem;flex-wrap:wrap;">${chips}</div>` : ''}</div>
          <button type="button" class="btn btn-outline" style="padding:0.15rem 0.5rem;font-size:0.72rem;white-space:nowrap;" onclick="applyLastPayeeTx()">Auto-fill</button>`;
        bar.style.display = 'flex';
      } catch (_) {}
    }, 280);
  };

  window.applyLastPayeeTx = function () {
    const d = _lastPayeeData;
    if (!d) return;
    const amtEl = document.getElementById('tx-amount-expr') || document.getElementById('tx-amount');
    if (amtEl && !amtEl.value) { amtEl.value = String(d.amount || ''); if (typeof updateAmountPreview === 'function') updateAmountPreview(); }
    if (typeof window.setModalAccountValue === 'function') {
      if (d.from_account) window.setModalAccountValue('tx-from-account', d.from_account, true);
      if (d.to_account) window.setModalAccountValue('tx-to-account', d.to_account, true);
    }
    const bar = document.getElementById('tx-payee-suggest');
    if (bar) bar.style.display = 'none';
  };

  window.applySuggestedPayeeAccount = function (acct, txType) {
    if (!acct) return;
    if (typeof window.setModalAccountValue === 'function') {
      const target = txType === 'Income' ? 'tx-from-account' : 'tx-to-account';
      window.setModalAccountValue(target, acct, true);
    }
  };

  window.checkStatementBalanceUI = async function (logName, idx) {
    const inp = document.getElementById(`stmt-recon-input-${idx}`);
    const out = document.getElementById(`stmt-recon-result-${idx}`);
    if (!out) return;
    const val = inp ? inp.value.trim() : '';
    out.textContent = 'Checking...';
    try {
      const params = { log_name: logName };
      if (val !== '') params.closing_balance = val;
      const r = await fetch(apiUrl('get_statement_balance_check', params), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) {
        out.innerHTML = `<span style="color:var(--warning-text);">${esc(m.message || 'Could not compute balance.')}</span>`;
        return;
      }
      let diffHtml = '';
      if (m.diff !== null && m.diff !== undefined) {
        const ok = Math.abs(Number(m.diff)) < 0.01;
        diffHtml = ok
          ? ` · <strong style="color:var(--success-text);">&#10003; Reconciled (Diff: &#8377;0.00)</strong>`
          : ` · <strong style="color:var(--danger-text);">Diff: ${esc(inr(m.diff))}</strong>`;
      }
      const projVal = (m.projected_closing !== null && m.projected_closing !== undefined) ? m.projected_closing : m.book_balance;
      const netVal = Number(m.pending_net || 0);
      const netStr = `${netVal >= 0 ? '+' : ''}${inr(netVal)}`;
      out.innerHTML = `Book: <strong>${esc(inr(m.book_balance))}</strong> · Pending Net: <strong>${esc(netStr)}</strong> · Projected: <strong>${esc(inr(projVal))}</strong>${diffHtml}`;
    } catch (_) {
      out.innerHTML = '<span style="color:var(--danger-text);">Error checking balance.</span>';
    }
  };

  window.renderRentAgingStrip = function (bills) {
    const unpaid = (bills || []).filter((b) => b.docstatus === 1 && Number(b.outstanding_amount || 0) > 0);
    if (!unpaid.length) return '';
    const now = new Date();
    now.setHours(0, 0, 0, 0);
    const buckets = { cur: 0, d30: 0, d60: 0, d60p: 0 };
    unpaid.forEach((b) => {
      const dt = b.posting_date ? new Date(String(b.posting_date).slice(0, 10) + 'T00:00:00') : now;
      const days = Math.max(0, Math.floor((now - dt) / 86400000));
      const amt = Number(b.outstanding_amount || 0);
      if (days <= 7) buckets.cur += amt;
      else if (days <= 30) buckets.d30 += amt;
      else if (days <= 60) buckets.d60 += amt;
      else buckets.d60p += amt;
    });
    const total = buckets.cur + buckets.d30 + buckets.d60 + buckets.d60p;
    return `<div class="aging-strip">
      <div class="aging-tile"><span>Total Receivable (${unpaid.length})</span><strong>${esc(inr(total))}</strong></div>
      <div class="aging-tile"><span>Current (0–7d)</span><strong>${esc(inr(buckets.cur))}</strong></div>
      <div class="aging-tile${buckets.d30 > 0 ? ' is-warn' : ''}"><span>8–30 days</span><strong>${esc(inr(buckets.d30))}</strong></div>
      <div class="aging-tile${buckets.d60 > 0 ? ' is-warn' : ''}"><span>31–60 days</span><strong>${esc(inr(buckets.d60))}</strong></div>
      <div class="aging-tile${buckets.d60p > 0 ? ' is-danger' : ''}"><span>60+ days overdue</span><strong>${esc(inr(buckets.d60p))}</strong></div>
    </div>`;
  };

  window.copyWhatsAppRentReminder = async function (billName) {
    const lc = (typeof leaseCache !== 'undefined' && leaseCache) ? leaseCache : (window.leaseCache || {});
    const bills = lc.bills || [];
    const b = bills.find((x) => x.name === billName);
    if (!b) return;
    const lines = [
      `Hi ${b.tenant || ''},`,
      `Friendly reminder for *${b.property}* (${b.billing_month}) rent bill:`,
      `- Rent: ${inr(b.rent_amount)}`,
    ];
    if (Number(b.eb_amount || 0) > 0) lines.push(`- EB (${b.eb_units || 0} units): ${inr(b.eb_amount)}`);
    const waterOther = Number(b.water_amount || 0) + Number(b.other_charges || 0);
    if (waterOther > 0) lines.push(`- Water/Other: ${inr(waterOther)}`);
    lines.push(`*Total Due: ${inr(b.outstanding_amount || b.total_amount)}*`);
    lines.push(`Please share payment confirmation once done. Thank you!`);
    const text = lines.join('\n');
    try {
      await navigator.clipboard.writeText(text);
      if (window.showToast) showToast('WhatsApp rent reminder copied!', 'success');
    } catch (_) {
      window.prompt('Copy reminder text:', text);
    }
  };

  // ---------- 12. Native Mobile Polish: Scroll Lock, Back Button, Swipe Sheets, Haptics & Pull-to-Refresh ----------
  function _haptic(ms) {
    try {
      if (navigator.vibrate) navigator.vibrate(ms || 10);
    } catch (_) {}
  }
  window._portalHaptic = _haptic;

  function _getOpenOverlayElements() {
    const out = [];
    document.querySelectorAll('.modal-backdrop.open').forEach((el) => out.push({ type: 'modal', el }));
    const sp = document.getElementById('section-picker-sheet');
    if (sp && sp.classList.contains('open')) out.push({ type: 'section-picker', el: sp });
    const mm = document.getElementById('mobile-more-sheet');
    if (mm && mm.classList.contains('open')) out.push({ type: 'mobile-more', el: mm });
    return out;
  }

  function _closeTopOverlay(item) {
    if (!item) return;
    if (item.type === 'section-picker' && typeof window.closeSectionPicker === 'function') {
      window.closeSectionPicker();
    } else if (item.type === 'mobile-more' && typeof window.closeMobileMoreMenu === 'function') {
      window.closeMobileMoreMenu();
    } else if (item.type === 'modal' && item.el) {
      item.el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
      if (item.el.classList.contains('open')) item.el.classList.remove('open');
    }
  }

  (function initNativeMobileBehaviors() {
    let pushedOverlayDepth = 0;
    let handlingPop = false;
    let pendingSelfPops = 0;
    let lastCount = 0;
    let lastNavKey = '';

    function _getActiveNavState() {
      const activeTabEl = document.querySelector('.tab-content.active');
      const tab = activeTabEl ? activeTabEl.id.replace(/^tab-/, '') : 'dashboard';
      let subTab = '';
      if (tab === 'automation') {
        const autoBtn = document.querySelector('.automation-tab-btn.active');
        subTab = autoBtn ? (autoBtn.dataset.automationTab || '') : '';
      } else if (activeTabEl) {
        const activeSub = activeTabEl.querySelector('.sub-panel.active');
        subTab = activeSub ? activeSub.id.replace(/^tab-/, '') : '';
      }
      return { portalTab: tab, portalSubTab: subTab };
    }

    function _navKey(st) {
      return `${st.portalTab || ''}::${st.portalSubTab || ''}`;
    }

    function _recordNavHistory(forceReplace) {
      if (handlingPop || pendingSelfPops > 0) return;
      const st = _getActiveNavState();
      const key = _navKey(st);
      if (!forceReplace && key === lastNavKey) return;
      lastNavKey = key;
      try {
        if (forceReplace) window.history.replaceState(st, '');
        else window.history.pushState(st, '');
      } catch (_) {}
    }

    function syncOverlayState() {
      const open = _getOpenOverlayElements();
      const count = open.length;
      document.body.classList.toggle('portal-modal-open', count > 0);
      if (!handlingPop) {
        if (count > lastCount) {
          try {
            window.history.pushState({ portalOverlay: true, depth: pushedOverlayDepth + 1 }, '');
            pushedOverlayDepth += 1;
          } catch (_) {}
        } else if (count < lastCount && pushedOverlayDepth > 0) {
          // Manual close (X, backdrop, Save, Cancel, Esc): pop the stale overlay history entry
          const delta = Math.min(lastCount - count, pushedOverlayDepth);
          pushedOverlayDepth -= delta;
          pendingSelfPops += 1;
          try {
            window.history.go(-delta);
          } catch (_) {
            pendingSelfPops = Math.max(0, pendingSelfPops - 1);
          }
        }
      }
      lastCount = count;
    }

    window.addEventListener('popstate', (ev) => {
      if (pendingSelfPops > 0) {
        pendingSelfPops -= 1;
        return;
      }
      const open = _getOpenOverlayElements();
      if (open.length > 0) {
        handlingPop = true;
        if (pushedOverlayDepth > 0) pushedOverlayDepth -= 1;
        _closeTopOverlay(open[open.length - 1]);
        setTimeout(() => {
          handlingPop = false;
          syncOverlayState();
        }, 0);
        return;
      }
      const st = ev.state;
      if (st && st.portalTab) {
        handlingPop = true;
        lastNavKey = _navKey(st);
        window._suppressBreadcrumbPush = true;
        try {
          if (typeof window.showTab === 'function') window.showTab(st.portalTab);
          if (st.portalTab === 'automation' && st.portalSubTab && typeof window.switchAutomationTab === 'function') {
            window.switchAutomationTab(st.portalSubTab);
          } else if (st.portalSubTab && typeof window.showSubTab === 'function') {
            window.showSubTab(st.portalTab, st.portalSubTab);
          }
        } catch (_) {}
        finally {
          window._suppressBreadcrumbPush = false;
        }
        setTimeout(() => { handlingPop = false; }, 0);
      }
    });

    document.addEventListener('DOMContentLoaded', () => {
      // Seed initial history entry with current tab/sub-tab state
      _recordNavHistory(true);

      // Wrap tab/sub-tab switchers so Android/iOS Back navigates through visited tabs
      if (!window._portalHistoryWrapped) {
        window._portalHistoryWrapped = true;
        const _origShowTab = window.showTab;
        if (typeof _origShowTab === 'function') {
          window.showTab = function () {
            const res = _origShowTab.apply(this, arguments);
            setTimeout(() => _recordNavHistory(false), 0);
            return res;
          };
        }
        const _origShowSubTab = window.showSubTab;
        if (typeof _origShowSubTab === 'function') {
          window.showSubTab = function () {
            const res = _origShowSubTab.apply(this, arguments);
            setTimeout(() => _recordNavHistory(false), 0);
            return res;
          };
        }
        const _origSwitchAuto = window.switchAutomationTab;
        if (typeof _origSwitchAuto === 'function') {
          window.switchAutomationTab = function () {
            const res = _origSwitchAuto.apply(this, arguments);
            setTimeout(() => _recordNavHistory(false), 0);
            return res;
          };
        }
      }

      // Observe .open class changes on modals and bottom sheets (including dynamically appended ones)
      const mo = new MutationObserver(() => syncOverlayState());
      const _observedOverlays = new WeakSet();
      const observeOverlay = (el) => {
        if (!el || el.nodeType !== 1 || _observedOverlays.has(el)) return;
        _observedOverlays.add(el);
        mo.observe(el, { attributes: true, attributeFilter: ['class'] });
      };
      document.querySelectorAll('.modal-backdrop, #mobile-more-sheet, #section-picker-sheet').forEach(observeOverlay);
      if (document.body) {
        const bodyMo = new MutationObserver((mutations) => {
          mutations.forEach((m) => {
            m.addedNodes.forEach((node) => {
              if (!node || node.nodeType !== 1) return;
              if (node.matches && node.matches('.modal-backdrop, #mobile-more-sheet, #section-picker-sheet')) {
                observeOverlay(node);
              }
              if (node.querySelectorAll) {
                node.querySelectorAll('.modal-backdrop').forEach(observeOverlay);
              }
            });
          });
        });
        bodyMo.observe(document.body, { childList: true });
      }

      // Subtle haptic pulse on FAB tap
      const fab = document.querySelector('.mobile-fab');
      if (fab) fab.addEventListener('click', () => _haptic(10), { passive: true });

      // Swipe-down to dismiss bottom sheets & mobile modals
      function attachSwipeDismiss(el, getTarget, onClose) {
        let startY = 0;
        let currentY = 0;
        let dragging = false;
        el.addEventListener('touchstart', (e) => {
          if (!e.touches || e.touches.length !== 1) return;
          const target = getTarget();
          if (!target) return;
          if (target.scrollTop > 2) return;
          startY = e.touches[0].clientY;
          currentY = startY;
          dragging = true;
          target.style.transition = 'none';
        }, { passive: true });
        el.addEventListener('touchmove', (e) => {
          if (!dragging || !e.touches || e.touches.length !== 1) return;
          const target = getTarget();
          if (!target) return;
          currentY = e.touches[0].clientY;
          const dy = currentY - startY;
          if (dy > 0) {
            target.style.transform = `translateY(${dy}px)`;
          }
        }, { passive: true });
        const endDrag = () => {
          if (!dragging) return;
          dragging = false;
          const target = getTarget();
          if (!target) return;
          const dy = currentY - startY;
          target.style.transition = '';
          target.style.transform = '';
          if (dy > 85) {
            _haptic(8);
            onClose();
          }
        };
        el.addEventListener('touchend', endDrag, { passive: true });
        el.addEventListener('touchcancel', endDrag, { passive: true });
      }

      const mmSheet = document.getElementById('mobile-more-sheet');
      if (mmSheet) attachSwipeDismiss(mmSheet, () => mmSheet, () => window.closeMobileMoreMenu && window.closeMobileMoreMenu());
      const spSheet = document.getElementById('section-picker-sheet');
      if (spSheet) attachSwipeDismiss(spSheet, () => spSheet, () => window.closeSectionPicker && window.closeSectionPicker());
      document.querySelectorAll('.modal-dialog').forEach((dlg) => {
        const backdrop = dlg.closest('.modal-backdrop');
        if (!backdrop) return;
        attachSwipeDismiss(dlg, () => (window.innerWidth <= 767 ? dlg : null), () => _closeTopOverlay({ type: 'modal', el: backdrop }));
      });

      // Lightweight pull-to-refresh on Home and Transactions
      const ptrEl = document.getElementById('ptr-indicator');
      let ptrStartY = 0;
      let ptrPull = 0;
      let ptrActive = false;
      let ptrRefreshing = false;

      document.addEventListener('touchstart', (e) => {
        if (ptrRefreshing || window.innerWidth > 767) return;
        if (document.body.classList.contains('portal-modal-open')) return;
        if (window.scrollY > 2) return;
        const dashActive = document.getElementById('tab-dashboard')?.classList.contains('active');
        const txActive = document.getElementById('tab-transactions')?.classList.contains('active');
        if (!dashActive && !txActive) return;
        if (!e.touches || e.touches.length !== 1) return;
        ptrStartY = e.touches[0].clientY;
        ptrPull = 0;
        ptrActive = true;
      }, { passive: true });

      document.addEventListener('touchmove', (e) => {
        if (!ptrActive || !ptrEl || !e.touches || e.touches.length !== 1) return;
        const dy = e.touches[0].clientY - ptrStartY;
        if (dy > 12 && window.scrollY <= 0) {
          ptrPull = Math.min(dy * 0.55, 76);
          ptrEl.classList.add('visible');
          ptrEl.style.transform = `translate(-50%, ${Math.round(ptrPull - 20)}px)`;
          ptrEl.textContent = ptrPull >= 56 ? 'Release to refresh' : 'Pull to refresh';
        } else if (dy <= 0) {
          ptrPull = 0;
          ptrEl.classList.remove('visible');
          ptrEl.style.transform = 'translate(-50%, -140%)';
        }
      }, { passive: true });

      document.addEventListener('touchend', async () => {
        if (!ptrActive || !ptrEl) return;
        ptrActive = false;
        if (ptrPull >= 56 && !ptrRefreshing) {
          ptrRefreshing = true;
          _haptic(10);
          ptrEl.textContent = 'Refreshing...';
          ptrEl.style.transform = 'translate(-50%, 10px)';
          try {
            if (document.getElementById('tab-dashboard')?.classList.contains('active') && typeof window.loadDashboard === 'function') {
              await window.loadDashboard();
            } else if (document.getElementById('tab-transactions')?.classList.contains('active') && typeof window.loadTransactions === 'function') {
              await window.loadTransactions(false);
            }
          } catch (_) {}
          setTimeout(() => {
            ptrEl.classList.remove('visible');
            ptrEl.style.transform = 'translate(-50%, -140%)';
            ptrRefreshing = false;
          }, 260);
        } else {
          ptrEl.classList.remove('visible');
          ptrEl.style.transform = 'translate(-50%, -140%)';
        }
      }, { passive: true });
    });

    // Subtle haptic pulse on successful toast
    const _origShowToast = window.showToast;
    if (typeof _origShowToast === 'function') {
      window.showToast = function (msg, type) {
        if (type === 'success') _haptic(12);
        return _origShowToast.apply(this, arguments);
      };
    }
  })();

  // ---------- 13. Custom Async Bottom-Sheet Confirm / Prompt Dialogs ----------
  function _openPortalDialog(opts) {
    return new Promise((resolve) => {
      const modal = document.getElementById('portal-dialog-modal');
      if (!modal) {
        if (opts.mode === 'prompt') resolve(window.prompt(opts.message || '', opts.defaultValue || ''));
        else resolve(window.confirm(opts.message || ''));
        return;
      }
      const titleEl = document.getElementById('portal-dialog-title');
      const msgEl = document.getElementById('portal-dialog-message');
      const inputWrap = document.getElementById('portal-dialog-input-wrap');
      const inputEl = document.getElementById('portal-dialog-input');
      const okBtn = document.getElementById('portal-dialog-ok-btn');
      const cancelBtn = document.getElementById('portal-dialog-cancel-btn');

      titleEl.textContent = opts.title || (opts.mode === 'prompt' ? 'Enter Value' : 'Confirm');
      msgEl.textContent = opts.message || '';
      okBtn.textContent = opts.okText || (opts.mode === 'prompt' ? 'OK' : 'Confirm');
      cancelBtn.textContent = opts.cancelText || 'Cancel';
      okBtn.className = 'btn ' + (opts.danger ? 'btn-danger-outline' : 'btn-primary');

      if (opts.mode === 'prompt') {
        inputWrap.style.display = 'block';
        inputEl.value = opts.defaultValue == null ? '' : String(opts.defaultValue);
      } else {
        inputWrap.style.display = 'none';
      }

      let done = false;
      const finish = (val) => {
        if (done) return;
        done = true;
        window._portalDialogResolve = null;
        modal.classList.remove('open');
        inputEl.onkeydown = null;
        okBtn.onclick = null;
        resolve(opts.mode === 'prompt' ? val : Boolean(val));
      };

      if (typeof window._portalDialogResolve === 'function') {
        const prevResolve = window._portalDialogResolve;
        window._portalDialogResolve = null;
        try { prevResolve(false); } catch (_) {}
      }
      window._portalDialogResolve = (v) => finish(opts.mode === 'prompt' ? null : false);
      okBtn.onclick = () => finish(opts.mode === 'prompt' ? inputEl.value : true);
      inputEl.onkeydown = (ev) => {
        if (ev.key === 'Enter') { ev.preventDefault(); finish(inputEl.value); }
        else if (ev.key === 'Escape') { ev.preventDefault(); finish(null); }
      };

      modal.classList.add('open');
      if (opts.mode === 'prompt') {
        setTimeout(() => { try { inputEl.focus(); inputEl.select(); } catch (_) {} }, 60);
      } else {
        setTimeout(() => { try { okBtn.focus(); } catch (_) {} }, 60);
      }
    });
  }

  window.portalConfirm = function (message, opts) {
    const isDanger = /delete|cancel|remove|undo|cannot be undone/i.test(String(message || ''));
    return _openPortalDialog(Object.assign({
      mode: 'confirm',
      title: isDanger ? 'Please Confirm' : 'Confirm Action',
      message: String(message || ''),
      okText: isDanger ? 'Confirm' : 'Continue',
      danger: isDanger
    }, opts || {}));
  };

  window.portalPrompt = function (message, defaultValue, opts) {
    return _openPortalDialog(Object.assign({
      mode: 'prompt',
      title: 'Input',
      message: String(message || ''),
      defaultValue: defaultValue == null ? '' : String(defaultValue),
      okText: 'Save'
    }, opts || {}));
  };

})();
