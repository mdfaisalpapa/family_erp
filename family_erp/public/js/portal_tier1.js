/* Tier-1 bundle UI: Safe to Spend, Reviewed toggle, Since Last Run due banner, Side-by-side Pending Match card, Goal Sinking-Fund target, CC Due Dates & Pay Card */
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

  // ---------- 1. Home: Safe to Spend Strip + Since Last Run Due Banner ----------
  let _reviewedSet = new Set();
  async function _refreshReviewedCache() {
    try {
      const r = await fetch('/api/method/family_erp.api.portal.get_reviewed_jes', { credentials: 'same-origin' });
      const j = await r.json();
      _reviewedSet = new Set((j.message && j.message.reviewed) || []);
    } catch (_) {}
  }

  window.loadHomeTier1Widgets = async function () {
    const stsEl = document.getElementById('home-safe-to-spend-strip');
    const dueEl = document.getElementById('home-due-review-banner');
    _refreshReviewedCache();

    if (stsEl) {
      try {
        const r = await fetch('/api/method/family_erp.api.portal.get_safe_to_spend', { credentials: 'same-origin' });
        const j = await r.json();
        const m = j.message || {};
        if (m.ok) {
          const safeColor = m.safe_to_spend < 0 ? 'var(--danger-text)' : 'var(--success-text)';
          const revPill = m.needs_review_count > 0
            ? `<button type="button" class="btn btn-outline" style="padding:0.2rem 0.55rem;font-size:0.74rem;color:var(--warning-text);border-color:rgba(245,158,11,0.45);" onclick="showTab('transactions')">Needs Review (${m.needs_review_count}) &rarr;</button>`
            : `<span class="pie-period-badge" style="color:var(--success-text);">All Reviewed &#10003;</span>`;
          stsEl.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.75rem;flex-wrap:wrap;">
            <div>
              <span style="font-size:0.74rem;color:var(--text-muted);text-transform:uppercase;letter-spacing:0.03em;font-weight:700;">Safe to Spend</span>
              <strong style="font-size:1.18rem;margin-left:0.5rem;color:${safeColor};font-variant-numeric:tabular-nums;">${esc(inr(m.safe_to_spend))}</strong>
              <span style="font-size:0.72rem;color:var(--text-muted);margin-left:0.5rem;">= Cash ${esc(inr(m.liquid_cash))} &minus; Budgets ${esc(inr(m.remaining_budget))} &minus; Due 30d ${esc(inr(m.upcoming_due_30d))} &minus; Goals ${esc(inr(m.goals_reserved))}</span>
            </div>
            ${revPill}
          </div>`;
          stsEl.style.display = 'block';
        }
      } catch (_) {}
    }

    if (dueEl) {
      try {
        const r = await fetch('/api/method/family_erp.api.portal.get_due_review_items', { credentials: 'same-origin' });
        const j = await r.json();
        const m = j.message || {};
        if (m.ok && m.total_due > 0) {
          const parts = [];
          if ((m.due_rules || []).length) {
            parts.push(`<strong>${m.due_rules.length}</strong> recurring rule${m.due_rules.length === 1 ? '' : 's'} due`);
          }
          if ((m.unbilled_leases || []).length) {
            parts.push(`<strong>${m.unbilled_leases.length}</strong> rent bill${m.unbilled_leases.length === 1 ? '' : 's'} not generated for ${esc(m.current_month)}`);
          }
          const links = [];
          if ((m.due_rules || []).length) {
            links.push(`<button type="button" class="btn btn-outline" style="padding:0.18rem 0.5rem;font-size:0.72rem;" onclick="showTab('automation')">Review Recurring &rarr;</button>`);
          }
          if ((m.unbilled_leases || []).length) {
            links.push(`<button type="button" class="btn btn-primary" style="padding:0.18rem 0.5rem;font-size:0.72rem;" onclick="showTab('properties')">Generate Rent Bills &rarr;</button>`);
          }
          dueEl.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;font-size:0.79rem;">
            <div>&#9200; <strong>Since Last Run:</strong> ${parts.join(' &middot; ')}</div>
            <div style="display:flex;gap:0.35rem;flex-wrap:wrap;">${links.join('')}</div>
          </div>`;
          dueEl.style.display = 'block';
        } else {
          dueEl.style.display = 'none';
        }
      } catch (_) {}
    }
  };

  // ---------- 2. Reviewed ✓ Toggle inside Transaction Detail Modal ----------
  window.syncTxDetailReviewedBtn = function (voucherNo) {
    const btn = document.getElementById('txd-reviewed-btn');
    if (!btn || !voucherNo) return;
    const isRev = _reviewedSet.has(voucherNo);
    btn.textContent = isRev ? 'Reviewed ✓' : 'Mark Reviewed';
    btn.classList.toggle('btn-primary', isRev);
    btn.classList.toggle('btn-outline', !isRev);
  };

  window.toggleCurrentTxReviewed = async function () {
    const voucherNo = (typeof currentDetailVoucher !== 'undefined') ? currentDetailVoucher : '';
    if (!voucherNo) return;
    const nextState = _reviewedSet.has(voucherNo) ? 0 : 1;
    try {
      const r = await fetch('/api/method/family_erp.api.portal.toggle_je_reviewed', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ voucher_no: voucherNo, reviewed: nextState }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to update review state', 'error'); return; }
      if (nextState) _reviewedSet.add(voucherNo);
      else _reviewedSet.delete(voucherNo);
      window.syncTxDetailReviewedBtn(voucherNo);
      toast(nextState ? 'Marked as reviewed' : 'Unmarked review', 'success');
      if (typeof window.loadHomeTier1Widgets === 'function') window.loadHomeTier1Widgets();
    } catch (_) {
      toast('Network error updating review state', 'error');
    }
  };

  // ---------- 3. Side-by-Side Possible Match Card in Pending Inbox ----------
  window.loadPendingPossibleMatches = async function () {
    const wrap = document.getElementById('pending-possible-matches');
    if (!wrap) return;
    try {
      const r = await fetch('/api/method/family_erp.api.portal.get_pending_possible_matches?limit=20', { credentials: 'same-origin' });
      const j = await r.json();
      const matches = (j.message && j.message.matches) || [];
      if (!matches.length) {
        wrap.style.display = 'none';
        wrap.innerHTML = '';
        return;
      }
      wrap.style.display = 'block';
      wrap.innerHTML = `<details open style="margin-bottom:0.75rem;border:1px solid rgba(104,151,232,0.4);border-radius:8px;padding:0.55rem 0.7rem;background:var(--bg-soft);">
        <summary style="cursor:pointer;font-size:0.8rem;font-weight:700;color:var(--primary);">Possible Matches Found (${matches.length}) — Link to existing Journal Entries instead of duplicating</summary>
        <div style="display:grid;gap:0.45rem;margin-top:0.5rem;">${matches.map((m) => `<div style="display:grid;grid-template-columns:1fr auto 1fr auto;gap:0.5rem;align-items:center;border:1px solid var(--border-color);border-radius:8px;padding:0.45rem 0.6rem;background:var(--card-bg);font-size:0.75rem;">
          <div style="min-width:0;"><strong>Statement Row</strong> · ${esc(m.tx_date)} · <strong>${esc(inr(m.amount))}</strong><div style="color:var(--text-muted);overflow-wrap:anywhere;">${esc(m.narration || '-')} (${esc(m.target_account)})</div></div>
          <div style="font-weight:700;color:var(--primary);">&harr;</div>
          <div style="min-width:0;"><strong><button type="button" class="acct-link-btn" onclick="openRefOrDesk('${esc(m.je_name)}')">${esc(m.je_name)}</button></strong> · ${esc(m.je_date)} · <strong>${esc(inr(m.je_amount))}</strong><div style="color:var(--text-muted);overflow-wrap:anywhere;">${esc(m.je_remark || '-')}${m.je_ref ? ` · Ref ${esc(m.je_ref)}` : ''}</div></div>
          <button type="button" class="btn btn-primary" style="padding:0.2rem 0.55rem;font-size:0.72rem;white-space:nowrap;" onclick="linkPendingMatchUI('${esc(m.row_name)}', '${esc(m.je_name)}')">Link</button>
        </div>`).join('')}</div>
      </details>`;
    } catch (_) {
      wrap.style.display = 'none';
    }
  };

  window.linkPendingMatchUI = async function (rowName, jeName) {
    try {
      const r = await fetch('/api/method/family_erp.api.portal.link_pending_row_to_je', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ row_name: rowName, je_name: jeName }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to link row to JE', 'error'); return; }
      toast(`Linked & marked imported (${jeName})`, 'success');
      if (typeof window.loadPendingInbox === 'function') window.loadPendingInbox();
    } catch (_) {
      toast('Network error linking row', 'error');
    }
  };

  // ---------- 4. Goal Sinking-Fund Monthly Target Calculator ----------
  window.computeGoalSinkingHint = function (g) {
    if (!g || !g.target_date) return '';
    const rem = Number(g.target_amount || 0) - Number(g.current_amount || 0);
    if (rem <= 0) return '<span style="color:var(--success-text);font-weight:600;">Target reached!</span>';
    const now = new Date();
    const tgt = new Date(g.target_date + 'T00:00:00');
    const diffDays = Math.ceil((tgt - now) / 86400000);
    if (diffDays <= 0) return `<span style="color:var(--danger-text);font-weight:600;">Past due (${esc(inr(rem))} left)</span>`;
    const months = Math.max(1, Math.round((diffDays / 30.4375) * 10) / 10);
    const perMonth = rem / Math.max(1, Math.ceil(diffDays / 30.4375));
    return `Save <strong>${esc(inr(perMonth))}/mo</strong> (${months} mo left)`;
  };

  // ---------- 5. Server-Persisted Credit Card Settings, Due Dates & 1-Click Pay Card ----------
  let _ccSettingsCache = {};
  function _daysUntilDayOfMonth(dayNum) {
    const d = Number(dayNum || 0);
    if (d < 1 || d > 31) return null;
    const now = new Date();
    now.setHours(0, 0, 0, 0);
    const candidate = new Date(now.getFullYear(), now.getMonth(), Math.min(d, new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate()));
    if (candidate < now) {
      const nextMo = new Date(now.getFullYear(), now.getMonth() + 1, 1);
      candidate.setFullYear(nextMo.getFullYear(), nextMo.getMonth(), Math.min(d, new Date(nextMo.getFullYear(), nextMo.getMonth() + 1, 0).getDate()));
    }
    return Math.ceil((candidate - now) / 86400000);
  }

  window.openCcSettingModal = function (acct, acctName) {
    const cur = _ccSettingsCache[acct] || {};
    let m = document.getElementById('cc-setting-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'cc-setting-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:390px;width:94%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Card Settings</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('cc-setting-modal').classList.remove('open')">&times;</button></div>
      <div style="font-size:0.78rem;color:var(--text-muted);margin-bottom:0.65rem;">${esc(acctName || acct)}</div>
      <form onsubmit="submitCcSettingForm(event, '${esc(acct)}')">
        <div class="form-field"><label>Credit Limit (&#8377;)</label><input type="number" id="ccs-limit" step="1" min="0" class="form-control" value="${cur.limit || ''}"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Statement Day (1–31)</label><input type="number" id="ccs-stmt" min="1" max="31" class="form-control" value="${cur.stmt_day || ''}" placeholder="e.g. 15"></div>
          <div class="form-field"><label>Due Day (1–31)</label><input type="number" id="ccs-due" min="1" max="31" class="form-control" value="${cur.due_day || ''}" placeholder="e.g. 5"></div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:0.5rem;margin-top:0.8rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('cc-setting-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save</button>
        </div>
      </form>
    </div>`;
    m.classList.add('open');
  };

  window.submitCcSettingForm = async function (ev, acct) {
    ev.preventDefault();
    const r = await fetch('/api/method/family_erp.api.portal.save_cc_setting', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
      credentials: 'same-origin',
      body: JSON.stringify({
        account: acct,
        limit: document.getElementById('ccs-limit').value || 0,
        stmt_day: document.getElementById('ccs-stmt').value || '',
        due_day: document.getElementById('ccs-due').value || '',
      }),
    });
    if (r.ok) {
      document.getElementById('cc-setting-modal').classList.remove('open');
      toast('Card settings saved', 'success');
      if (typeof window.loadCreditCardCycles === 'function') window.loadCreditCardCycles();
    } else {
      toast('Failed to save card settings', 'error');
    }
  };

  window.payCreditCardUI = async function (acct, owed) {
    if (typeof window.openTxModal !== 'function') return;
    await window.openTxModal();
    setTimeout(() => {
      const trBtn = document.querySelector('#modal-tx-type-pills .pill-btn[data-type="Transfer"]');
      if (trBtn && typeof window.setModalTxType === 'function') window.setModalTxType('Transfer', trBtn);
      if (typeof window.setModalAccountValue === 'function') window.setModalAccountValue('tx-to-account', acct, true);
      const amtEl = document.getElementById('tx-amount');
      if (amtEl && owed > 0) amtEl.value = String(Math.round(owed * 100) / 100);
      const descEl = document.getElementById('tx-description');
      if (descEl) descEl.value = `Credit card bill payment - ${acct.split(' - ')[0]}`;
    }, 180);
  };

  // Enhance loadCreditCardCycles to use server-saved settings + Due-in-N-days + Pay Card button
  window.loadCreditCardCycles = async function () {
    const grid = document.getElementById('cc-cycles-grid');
    const badge = document.getElementById('cc-total-owed-badge');
    if (!grid) return;
    grid.innerHTML = '<div>Loading credit cards...</div>';
    try {
      const [rc, rs] = await Promise.all([
        fetch('/api/method/family_erp.api.portal.get_credit_card_cycles', { credentials: 'same-origin' }),
        fetch('/api/method/family_erp.api.portal.get_cc_settings', { credentials: 'same-origin' }),
      ]);
      const jc = await rc.json();
      const js = await rs.json();
      const m = jc.message || {};
      const cards = m.cards || [];
      _ccSettingsCache = (js.message && js.message.settings) || {};
      const canW = Boolean(js.message && js.message.can_write);
      if (badge) badge.textContent = `Total Owed: ${inr(m.total_owed || 0)}`;
      if (!cards.length) {
        grid.innerHTML = '<div style="color:var(--text-muted);">No Credit Card liability accounts found.</div>';
        return;
      }
      grid.innerHTML = cards.map((c) => {
        const cfg = _ccSettingsCache[c.account] || {};
        const lim = Number(cfg.limit || 0);
        const owed = Math.max(0, Number(c.current_owed || 0));
        const utilPct = lim > 0 ? Math.min(100, Math.round((owed / lim) * 100)) : null;
        const utilCls = utilPct !== null ? (utilPct >= 75 ? 'over' : (utilPct >= 40 ? 'warning' : 'ok')) : '';
        const dueDays = _daysUntilDayOfMonth(cfg.due_day);
        const dueBadge = dueDays !== null
          ? `<span class="pie-period-badge" style="${dueDays <= 5 ? 'background:var(--warning-bg);color:var(--warning-text);' : ''}">Due in ${dueDays}d</span>`
          : '';
        return `<div class="acct-row" style="flex-direction:column;align-items:stretch;gap:0.45rem;padding:0.85rem;">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;">
            <div>
              <strong><button type="button" class="acct-link-btn" onclick="openBankAccount('${esc(c.account)}')">${esc(c.account_name)}</button></strong> ${dueBadge}
              <div style="font-size:0.72rem;color:var(--text-muted);">${c.last_stmt_date ? `Last stmt: ${esc(c.last_stmt_date)}` : 'No statement log yet'}${cfg.stmt_day ? ` · Bill ${cfg.stmt_day}th` : ''}${cfg.due_day ? ` · Due ${cfg.due_day}th` : ''}</div>
            </div>
            ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.69rem;" onclick="openCcSettingModal('${esc(c.account)}', '${esc(c.account_name)}')">Setup</button>` : ''}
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
          ${canW && owed > 0 ? `<button type="button" class="btn btn-primary" style="padding:0.28rem 0.65rem;font-size:0.75rem;align-self:flex-end;" onclick="payCreditCardUI('${esc(c.account)}', ${owed})">Pay Card &rarr;</button>` : ''}
        </div>`;
      }).join('');
    } catch (_) {
      grid.innerHTML = '<div>Error loading credit card cycles.</div>';
    }
  };

  // Auto-load Home Tier-1 widgets once page is ready
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => setTimeout(() => window.loadHomeTier1Widgets(), 350));
  } else {
    setTimeout(() => window.loadHomeTier1Widgets(), 350);
  }
})();
