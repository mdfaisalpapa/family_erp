/* Family ERP Portal Extras — modular UI features loaded from /assets/family_erp/js/portal_extras.js */
(function () {
  const esc = (s) => (typeof escHtml === 'function' ? escHtml(s) : String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const inr = (n) => (typeof fmtInr === 'function' ? fmtInr(n) : '₹' + Number(n || 0).toFixed(2));
  const toast = (m, t) => (typeof showToast === 'function' ? showToast(m, t) : console.log(t, m));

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
            <div style="min-width:0;"><strong>${esc(inr(m.amount))}</strong> · ${esc(m.target_account)} (${esc(m.tx_date)}) ↔ <strong>${esc(m.je_name)}</strong> (${esc(m.je_account)}, ${esc(m.je_date)})<div style="color:var(--text-muted);font-size:0.68rem;">${esc(m.narration)}</div></div>
            ${data.can_write ? `<button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;color:#b45309;" onclick="bulkSkipSelectedPendingRows(['${esc(m.row_name)}'])">Skip Duplicate</button>` : ''}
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
        actionBtn = ` <button type="button" class="btn btn-outline" style="padding:0.12rem 0.45rem;font-size:0.7rem;" onclick="applyTnebShareToBill(${Number(d.share_amount)}, '${esc(d.service_no)}', '${esc(d.split_mode)}')">Apply Share (${esc(inr(d.share_amount))})</button>`;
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
    if (!confirm(`Mark bill ${billName} as PAID and create an ERPNext Payment Entry?`)) return;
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
      el.innerHTML = items.slice(0, 12).map((it) => {
        const chipBg = it.overdue ? 'background:#fef2f2;color:#dc2626;' : (it.kind === 'TNEB' ? 'background:#fef3c7;color:#92400e;' : (it.kind === 'Rent Due' ? 'background:#dcfce7;color:#166534;' : 'background:#eff6ff;color:#1d4ed8;'));
        return `<div onclick="showTab('${esc(it.tab)}')" style="cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:0.5rem;padding:0.38rem 0;border-bottom:1px solid var(--border-color);font-size:0.79rem;">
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
          ${data.can_write ? `<button type="button" class="btn btn-primary" style="padding:0.16rem 0.5rem;font-size:0.72rem;" onclick="applySuggestedBudget('${esc(s.account)}','${esc(s.account_name)}',${s.suggested_limit})">Set ${esc(inr(s.suggested_limit))}</button>` : `<strong>${esc(inr(s.suggested_limit))}</strong>`}
        </div>`).join('');
    } catch (e) {
      panel.innerHTML = `<span style="color:#dc2626;font-size:0.8rem;">${esc(e.message || 'Failed to compute suggestions.')}</span>`;
    }
  };

  window.applySuggestedBudget = async function (account, name, limitAmt) {
    try {
      await _stmtPost('save_budget_limit', {
        budget_data: JSON.stringify({
          budget_name: name,
          expense_account: account,
          period_type: 'Monthly',
          limit_amount: limitAmt,
          is_active: 1,
        }),
      });
      toast(`Budget created for ${name}: ${inr(limitAmt)}/mo`, 'success');
      if (typeof loadBudgets === 'function') loadBudgets();
      document.getElementById('budget-suggestions-panel').style.display = 'none';
    } catch (e) {
      toast(e.message || 'Failed to create budget', 'error');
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
      { label: 'Accounts', sub: 'Tab', run: () => showTab('accounts') },
      { label: 'Budgets & Savings Goals', sub: 'Tab', run: () => showTab('budget') },
      { label: 'Reports (Balance Sheet & I&E)', sub: 'Tab', run: () => showTab('reports') },
      { label: 'Fund Flow', sub: 'Tab', run: () => showTab('fund-flow') },
      { label: 'Properties & Leases', sub: 'Tab', run: () => showTab('properties') },
      { label: 'TNEB Readings', sub: 'Tab', run: () => showTab('tneb') },
      { label: 'Automation & Statements Inbox', sub: 'Tab', run: () => showTab('automation') },
    ];
    const idx = _cpIndex || {};
    const acctItems = (idx.accounts || []).map((a) => ({
      label: a.account_name || a.name,
      sub: `Account · ${a.root_type || ''}`,
      run: () => { showTab('accounts'); },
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

  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      openCommandPalette();
    } else if (e.key === 'Escape') {
      closeCommandPalette();
    }
  });

  document.addEventListener('DOMContentLoaded', () => {
    setTimeout(() => { if (typeof loadDashboardExtras === 'function') loadDashboardExtras(); }, 250);
  });
})();
