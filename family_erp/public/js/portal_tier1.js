/* Tier-1 bundle UI (Complete): Safe to Spend, Reviewed workflow + bulk + Notes thread, Since Last Run modal + dismiss, Side-by-side Pending Match + Dismiss, Goal Sinking-Fund + pace marker, CC Cycle Progress + Due Dates + Pay Card */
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

  let _reviewedSet = new Set();
  let _lastDueData = { due_rules: [], unbilled_leases: [], current_month: '' };
  window._txNeedsReviewOnly = Boolean(window._txNeedsReviewOnly);

  async function _refreshReviewedCache() {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_reviewed_jes'), { credentials: 'same-origin' });
      const j = await r.json();
      _reviewedSet = new Set((j.message && j.message.reviewed) || []);
    } catch (_) {}
  }

  // ---------- 1. Home: Safe to Spend Strip + Since Last Run Due Banner ----------
  window.openNeedsReviewTransactions = async function () {
    await _refreshReviewedCache();
    if (typeof window.applyHomeDrilldownFilters === 'function') {
      window.applyHomeDrilldownFilters({ needsReview: true });
      _syncNeedsReviewFilterBtn();
      return;
    }
    window._txNeedsReviewOnly = true;
    if (typeof window.showTab === 'function') window.showTab('transactions');
    _syncNeedsReviewFilterBtn();
    if (typeof window.loadTransactions === 'function') {
      try { await window.loadTransactions(false); } catch (_) {}
    }
    _syncNeedsReviewFilterBtn();
  };

  window.toggleNeedsReviewFilter = async function () {
    window._txNeedsReviewOnly = !window._txNeedsReviewOnly;
    _syncNeedsReviewFilterBtn();
    if (typeof window.loadTransactions === 'function') {
      try { await window.loadTransactions(false); } catch (_) {}
    }
  };

  function _syncNeedsReviewFilterBtn() {
    const btn = document.getElementById('tx-needs-review-btn');
    const markAll = document.getElementById('tx-mark-all-reviewed-btn');
    const on = Boolean(window._txNeedsReviewOnly);
    if (btn) {
      btn.classList.toggle('btn-primary', on);
      btn.classList.toggle('btn-outline', !on);
      btn.textContent = on ? 'Needs Review ✓' : 'Needs Review';
    }
    if (markAll) {
      markAll.style.display = on ? 'inline-flex' : 'none';
    }
  }

  window.applyNeedsReviewDomFilter = function () {
    // Needs Review filtering is now performed server-side via needs_review=1 in get_transactions.
  };

  window.markVisibleTxAllReviewed = async function () {
    const voucherSet = new Set();
    document.querySelectorAll('#tab-transactions .clickable-tx-row, #tx-list-container [data-voucher]').forEach((row) => {
      if (row.style.display === 'none') return;
      const v = row.dataset.voucher || (row.getAttribute('onclick') || '').match(/openTxDetailModal\('([^']+)'\)/)?.[1] || '';
      if (v && !_reviewedSet.has(v)) voucherSet.add(v);
    });
    const vouchers = Array.from(voucherSet);
    if (!vouchers.length) { toast('No unreviewed visible transactions.', 'info'); return; }
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.mark_all_jes_reviewed'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ voucher_nos: JSON.stringify(vouchers) }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to mark all reviewed', 'error'); return; }
      vouchers.forEach((v) => _reviewedSet.add(v));
      toast(`Marked ${vouchers.length} transaction(s) reviewed`, 'success');
      if (window._txNeedsReviewOnly && typeof window.loadTransactions === 'function') {
        window.loadTransactions(false);
      } else {
        applyNeedsReviewDomFilter();
      }
      window.loadHomeTier1Widgets();
    } catch (_) {
      toast('Network error marking reviewed', 'error');
    }
  };

  window.dismissDueBannerSession = function () {
    try { sessionStorage.setItem('family_due_banner_dismissed', '1'); } catch (_) {}
    const el = document.getElementById('home-due-review-banner');
    if (el) el.style.display = 'none';
  };

  window.openSinceLastRunModal = function () {
    let m = document.getElementById('due-review-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'due-review-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    const rules = _lastDueData.due_rules || [];
    const leases = _lastDueData.unbilled_leases || [];
    const rulesHtml = rules.length
      ? `<div style="margin-bottom:0.85rem;">
          <div style="font-size:0.78rem;font-weight:700;margin-bottom:0.35rem;">Due Recurring Rules (${rules.length})</div>
          <div style="display:grid;gap:0.35rem;">${rules.map((r) => `<label style="display:flex;align-items:center;gap:0.5rem;padding:0.4rem 0.55rem;border:1px solid var(--border-color);border-radius:8px;font-size:0.78rem;cursor:pointer;">
            <input type="checkbox" class="due-rule-chk" value="${esc(r.name)}" checked>
            <span style="flex:1;"><strong>${esc(r.rule_name || r.name)}</strong><div style="font-size:0.7rem;color:var(--text-muted);">${esc(r.frequency)} · Due ${esc(r.next_run_date)}</div></span>
            <strong>${esc(inr(r.amount))}</strong>
          </label>`).join('')}</div>
          <div style="display:flex;justify-content:flex-end;margin-top:0.5rem;">
            <button type="button" class="btn btn-primary" style="padding:0.28rem 0.65rem;font-size:0.76rem;" onclick="postSelectedDueRules()">Post Selected Rules</button>
          </div>
        </div>`
      : '';
    const leasesHtml = leases.length
      ? `<div>
          <div style="font-size:0.78rem;font-weight:700;margin-bottom:0.35rem;">Unbilled Leases for ${esc(_lastDueData.current_month)} (${leases.length})</div>
          <div style="display:grid;gap:0.3rem;margin-bottom:0.5rem;">${leases.map((l) => `<div style="display:flex;justify-content:space-between;align-items:center;padding:0.38rem 0.55rem;border:1px solid var(--border-color);border-radius:8px;font-size:0.77rem;">
            <span><strong>${esc(l.property)}</strong> (${esc(l.tenant)})</span>
            <strong>${esc(inr(l.monthly_rent))}</strong>
          </div>`).join('')}</div>
          <div style="display:flex;justify-content:flex-end;">
            <button type="button" class="btn btn-outline" style="padding:0.28rem 0.65rem;font-size:0.76rem;" onclick="document.getElementById('due-review-modal').classList.remove('open');showTab('properties')">Open Properties &rarr;</button>
          </div>
        </div>`
      : '';
    m.innerHTML = `<div class="modal-dialog" style="max-width:480px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Since Last Run — Due Items</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('due-review-modal').classList.remove('open')">&times;</button></div>
      ${rulesHtml}${leasesHtml}
      ${(!rules.length && !leases.length) ? '<div style="font-size:0.82rem;color:var(--text-muted);">All caught up!</div>' : ''}
    </div>`;
    m.classList.add('open');
  };

  let _postingDueRules = false;
  window.postSelectedDueRules = async function () {
    if (_postingDueRules) return;
    const names = Array.from(document.querySelectorAll('.due-rule-chk:checked')).map((c) => c.value);
    if (!names.length) { toast('Select at least one rule.', 'warning'); return; }
    _postingDueRules = true;
    const postBtn = document.querySelector('#due-review-modal button.btn-primary');
    if (postBtn) postBtn.disabled = true;
    let ok = 0;
    try {
      for (const nm of names) {
        try {
          const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.run_recurring_rule_now'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
            credentials: 'same-origin',
            body: JSON.stringify({ name: nm }),
          });
          const j = await r.json().catch(() => ({}));
          if (r.ok && !j.exc) ok++;
        } catch (_) {}
      }
      const m = document.getElementById('due-review-modal');
      if (m) m.classList.remove('open');
      toast(`Posted ${ok}/${names.length} due recurring rule(s)`, ok === names.length ? 'success' : 'warning');
      window.loadHomeTier1Widgets();
      if (typeof window.notifyLedgerChanged === 'function') window.notifyLedgerChanged('recurring-post');
      else if (typeof window.loadDashboard === 'function') window.loadDashboard();
    } finally {
      _postingDueRules = false;
      if (postBtn) postBtn.disabled = false;
    }
  };

  window.loadHomeTier1Widgets = async function () {
    const stsEl = document.getElementById('home-safe-to-spend-strip');
    const dueEl = document.getElementById('home-due-review-banner');
    await _refreshReviewedCache();

    if (stsEl) {
      try {
        const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_safe_to_spend'), { credentials: 'same-origin' });
        const j = await r.json();
        const m = j.message || {};
        if (m.ok) {
          const safeColor = m.safe_to_spend < 0 ? 'var(--danger-text)' : 'var(--success-text)';
          const revPill = m.needs_review_count > 0
            ? `<button type="button" class="btn btn-outline" style="padding:0.2rem 0.55rem;font-size:0.74rem;color:var(--warning-text);border-color:rgba(245,158,11,0.45);" onclick="openNeedsReviewTransactions()">Needs Review (${m.needs_review_count}) &rarr;</button>`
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
      let dismissed = false;
      try { dismissed = sessionStorage.getItem('family_due_banner_dismissed') === '1'; } catch (_) {}
      if (dismissed) { dueEl.style.display = 'none'; return; }
      try {
        const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_due_review_items'), { credentials: 'same-origin' });
        const j = await r.json();
        const m = j.message || {};
        _lastDueData = m;
        if (m.ok && m.total_due > 0) {
          const parts = [];
          if ((m.due_rules || []).length) parts.push(`<strong>${m.due_rules.length}</strong> recurring rule${m.due_rules.length === 1 ? '' : 's'} due`);
          if ((m.unbilled_leases || []).length) parts.push(`<strong>${m.unbilled_leases.length}</strong> rent bill${m.unbilled_leases.length === 1 ? '' : 's'} not generated for ${esc(m.current_month)}`);
          dueEl.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;font-size:0.79rem;">
            <div>&#9200; <strong>Since Last Run:</strong> ${parts.join(' &middot; ')}</div>
            <div style="display:flex;gap:0.35rem;align-items:center;flex-wrap:wrap;">
              <button type="button" class="btn btn-primary" style="padding:0.18rem 0.55rem;font-size:0.72rem;" onclick="openSinceLastRunModal()">Review &amp; Post (${m.total_due})</button>
              <button type="button" class="btn btn-outline" style="padding:0.14rem 0.42rem;font-size:0.72rem;" title="Dismiss for this session" onclick="dismissDueBannerSession()">&times;</button>
            </div>
          </div>`;
          dueEl.style.display = 'block';
        } else {
          dueEl.style.display = 'none';
        }
      } catch (_) {}
    }
  };

  // ---------- 2. Reviewed ✓ Toggle + Family Notes Thread in Transaction Details ----------
  window.syncTxDetailReviewedBtn = function (voucherNo) {
    const btn = document.getElementById('txd-reviewed-btn');
    if (btn && voucherNo) {
      const isRev = _reviewedSet.has(voucherNo);
      btn.textContent = isRev ? 'Reviewed ✓' : 'Mark Reviewed';
      btn.classList.toggle('btn-primary', isRev);
      btn.classList.toggle('btn-outline', !isRev);
    }
    if (voucherNo) window.loadTxComments(voucherNo);
  };

  window.toggleCurrentTxReviewed = async function () {
    const voucherNo = (typeof currentDetailVoucher !== 'undefined') ? currentDetailVoucher : '';
    if (!voucherNo) return;
    const prevState = _reviewedSet.has(voucherNo);
    const nextState = prevState ? 0 : 1;
    // Optimistic UI update
    if (nextState) _reviewedSet.add(voucherNo);
    else _reviewedSet.delete(voucherNo);
    window.syncTxDetailReviewedBtn(voucherNo);
    try {
      if (typeof navigator !== 'undefined' && navigator.onLine === false && window.FamilyPortalCore && window.FamilyPortalCore.queueAction) {
        await window.FamilyPortalCore.queueAction('toggle_je_reviewed', { voucher_no: voucherNo, reviewed: nextState }, 'Review toggle');
        toast(nextState ? 'Reviewed (queued offline)' : 'Unmarked (queued offline)', 'info');
        return;
      }
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.toggle_je_reviewed'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ voucher_no: voucherNo, reviewed: nextState }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) {
        // Revert optimistic update on server rejection
        if (prevState) _reviewedSet.add(voucherNo);
        else _reviewedSet.delete(voucherNo);
        window.syncTxDetailReviewedBtn(voucherNo);
        toast('Failed to update review state', 'error');
        return;
      }
      toast(nextState ? 'Marked as reviewed' : 'Unmarked review', 'success');
      if (typeof window.loadHomeTier1Widgets === 'function') window.loadHomeTier1Widgets();
    } catch (_) {
      if (window.FamilyPortalCore && window.FamilyPortalCore.queueAction) {
        await window.FamilyPortalCore.queueAction('toggle_je_reviewed', { voucher_no: voucherNo, reviewed: nextState }, 'Review toggle');
        toast(nextState ? 'Reviewed (queued offline)' : 'Unmarked (queued offline)', 'info');
      } else {
        if (prevState) _reviewedSet.add(voucherNo);
        else _reviewedSet.delete(voucherNo);
        window.syncTxDetailReviewedBtn(voucherNo);
        toast('Network error updating review state', 'error');
      }
    }
  };

  window.loadTxComments = async function (voucherNo) {
    const el = document.getElementById('txd-comments-list');
    if (!el || !voucherNo) return;
    el.innerHTML = '<span style="color:var(--text-muted);font-size:0.74rem;">Loading notes...</span>';
    try {
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_tx_comments?voucher_no=${encodeURIComponent(voucherNo)}`), { credentials: 'same-origin' });
      const j = await r.json();
      const items = (j.message && j.message.comments) || [];
      el.innerHTML = items.length
        ? items.map((c) => `<div style="padding:0.28rem 0.45rem;border-left:2px solid var(--primary);background:var(--bg-soft);border-radius:4px;font-size:0.75rem;"><div>${esc(c.content)}</div><div style="font-size:0.67rem;color:var(--text-muted);">${esc(c.by)} &middot; ${esc(String(c.at || '').slice(0, 16))}</div></div>`).join('')
        : '<span style="color:var(--text-muted);font-size:0.74rem;">No family notes yet.</span>';
    } catch (_) {
      el.innerHTML = '';
    }
  };

  window.postTxCommentUI = async function () {
    const voucherNo = (typeof currentDetailVoucher !== 'undefined') ? currentDetailVoucher : '';
    const inp = document.getElementById('txd-comment-input');
    const text = inp ? inp.value.trim() : '';
    if (!voucherNo || !text) return;
    const _appendOptimisticNote = (label) => {
      const el = document.getElementById('txd-comments-list');
      if (!el) return;
      const html = `<div style="padding:0.28rem 0.45rem;border-left:2px solid #b45309;background:var(--bg-soft);border-radius:4px;font-size:0.75rem;"><div>${esc(text)}</div><div style="font-size:0.67rem;color:#b45309;">${esc(label)}</div></div>`;
      if (el.textContent && el.textContent.indexOf('No family notes yet') >= 0) el.innerHTML = html;
      else el.insertAdjacentHTML('afterbegin', html);
    };
    try {
      if (typeof navigator !== 'undefined' && navigator.onLine === false && window.FamilyPortalCore && window.FamilyPortalCore.queueAction) {
        await window.FamilyPortalCore.queueAction('add_tx_comment', { voucher_no: voucherNo, comment: text }, 'Family note');
        inp.value = '';
        _appendOptimisticNote('Pending sync');
        toast('Note queued offline', 'info');
        return;
      }
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.add_tx_comment'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ voucher_no: voucherNo, comment: text }),
      });
      const j = await r.json().catch(() => ({}));
      if (r.ok && !j.exc) {
        inp.value = '';
        window.loadTxComments(voucherNo);
        toast('Note added', 'success');
      } else {
        toast('Failed to add note', 'error');
      }
    } catch (_) {
      if (window.FamilyPortalCore && window.FamilyPortalCore.queueAction) {
        await window.FamilyPortalCore.queueAction('add_tx_comment', { voucher_no: voucherNo, comment: text }, 'Family note');
        inp.value = '';
        _appendOptimisticNote('Pending sync');
        toast('Note queued offline', 'info');
      } else {
        toast('Network error adding note', 'error');
      }
    }
  };

  // ---------- 3. Side-by-Side Possible Match Card + Dismiss ----------
  window.loadPendingPossibleMatches = async function () {
    const wrap = document.getElementById('pending-possible-matches');
    if (!wrap) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_pending_possible_matches?limit=20'), { credentials: 'same-origin' });
      const j = await r.json();
      const matches = (j.message && j.message.matches) || [];
      if (!matches.length) {
        wrap.style.display = 'none';
        wrap.innerHTML = '';
        return;
      }
      wrap.style.display = 'block';
      wrap.innerHTML = `<details open style="margin-bottom:0.75rem;border:1px solid rgba(104,151,232,0.4);border-radius:8px;padding:0.55rem 0.7rem;background:var(--bg-soft);">
        <summary style="cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;font-size:0.8rem;font-weight:700;color:var(--primary);">
          <span>Possible Matches Found (${matches.length}) — Link to existing Journal Entries instead of duplicating</span>
          <button type="button" class="btn btn-primary" style="padding:0.16rem 0.55rem;font-size:0.71rem;" onclick="event.preventDefault();event.stopPropagation();linkAllSafeMatchesUI()">Link All Safe (&plusmn;2d)</button>
        </summary>
        <div style="display:grid;gap:0.45rem;margin-top:0.5rem;">${matches.map((m) => `<div style="display:grid;grid-template-columns:1fr auto 1fr auto;gap:0.5rem;align-items:center;border:1px solid var(--border-color);border-radius:8px;padding:0.45rem 0.6rem;background:var(--card-bg);font-size:0.75rem;">
          <div style="min-width:0;"><strong>Statement Row</strong> · ${esc(m.tx_date)} · <strong>${esc(inr(m.amount))}</strong><div style="color:var(--text-muted);overflow-wrap:anywhere;">${esc(m.narration || '-')} (${esc(m.target_account)})</div></div>
          <div style="font-weight:700;color:var(--primary);">&harr;</div>
          <div style="min-width:0;"><strong><button type="button" class="acct-link-btn" onclick="openRefOrDesk('${escJs(m.je_name)}')">${esc(m.je_name)}</button></strong> · ${esc(m.je_date)} · <strong>${esc(inr(m.je_amount))}</strong><div style="color:var(--text-muted);overflow-wrap:anywhere;">${esc(m.je_remark || '-')}${m.je_ref ? ` · Ref ${esc(m.je_ref)}` : ''}</div></div>
          <div style="display:flex;gap:0.3rem;white-space:nowrap;">
            <button type="button" class="btn btn-primary" style="padding:0.2rem 0.5rem;font-size:0.72rem;" onclick="linkPendingMatchUI('${escJs(m.row_name)}', '${escJs(m.je_name)}')">Link</button>
            <button type="button" class="btn btn-outline" style="padding:0.2rem 0.42rem;font-size:0.72rem;" title="Not a match" onclick="dismissPendingMatchUI('${escJs(m.row_name)}', '${escJs(m.je_name)}')">Dismiss</button>
          </div>
        </div>`).join('')}</div>
      </details>`;
    } catch (_) {
      wrap.style.display = 'none';
    }
  };

  window.linkPendingMatchUI = async function (rowName, jeName) {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.link_pending_row_to_je'), {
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

  window.linkAllSafeMatchesUI = async function () {
    if (!(await portalConfirm('Link all pending rows whose amount matches an existing Journal Entry within ±2 days?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.link_all_safe_pending_matches'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ max_days_diff: 2 }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) {
        toast('Failed to bulk-link matches', 'error');
        return;
      }
      const linked = (j.message && j.message.linked) || 0;
      toast(`Bulk-linked ${linked} safe match(es)`, linked > 0 ? 'success' : 'info');
      if (typeof window.loadPendingInbox === 'function') window.loadPendingInbox();
    } catch (_) {
      toast('Network error bulk-linking matches', 'error');
    }
  };

  window.dismissPendingMatchUI = async function (rowName, jeName) {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.dismiss_pending_match'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ row_name: rowName, je_name: jeName }),
      });
      const j = await r.json().catch(() => ({}));
      if (r.ok && !j.exc) {
        toast('Match dismissed', 'info');
        window.loadPendingPossibleMatches();
      } else {
        toast('Failed to dismiss match', 'error');
      }
    } catch (_) {}
  };

  // ---------- 4. Goal Sinking-Fund Target + Pace Marker ----------
  window.computeGoalSinkingHint = function (g) {
    if (!g || !g.target_date) return '';
    const rem = Number(g.target_amount || 0) - Number(g.current_amount || 0);
    if (rem <= 0) return '<span style="color:var(--success-text);font-weight:600;">Target reached!</span>';
    const now = new Date();
    const tgt = new Date(String(g.target_date).slice(0, 10) + 'T00:00:00');
    if (Number.isNaN(tgt.getTime())) return '';
    const diffDays = Math.ceil((tgt - now) / 86400000);
    if (diffDays <= 0) return `<span style="color:var(--danger-text);font-weight:600;">Past due (${esc(inr(rem))} left)</span>`;
    const months = Math.max(1, Math.round((diffDays / 30.4375) * 10) / 10);
    const perMonth = rem / Math.max(1, Math.ceil(diffDays / 30.4375));
    return `Save <strong>${esc(inr(perMonth))}/mo</strong> (${months} mo left)`;
  };

  window.computeGoalPacePct = function (g) {
    if (!g || !g.target_date) return null;
    const now = new Date();
    const tgt = new Date(String(g.target_date).slice(0, 10) + 'T00:00:00');
    const start = g.creation ? new Date(String(g.creation).slice(0, 10) + 'T00:00:00') : new Date(now.getFullYear(), 0, 1);
    if (Number.isNaN(tgt.getTime()) || Number.isNaN(start.getTime())) return null;
    const span = tgt - start;
    if (span <= 0) return null;
    return Math.max(2, Math.min(98, Math.round(((now - start) / span) * 100)));
  };

  // ---------- 5. Credit Card Cycle Progress + Due Dates + Default-Bank Pay Card ----------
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
  function _cycleProgress(stmtDay) {
    const d = Number(stmtDay || 0);
    if (d < 1 || d > 31) return null;
    const now = new Date();
    now.setHours(0, 0, 0, 0);
    const curDay = now.getDate();
    let startDt;
    if (curDay >= d) {
      const maxCur = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate();
      startDt = new Date(now.getFullYear(), now.getMonth(), Math.min(d, maxCur));
    } else {
      const maxPrev = new Date(now.getFullYear(), now.getMonth(), 0).getDate();
      startDt = new Date(now.getFullYear(), now.getMonth() - 1, Math.min(d, maxPrev));
    }
    const maxNext = new Date(startDt.getFullYear(), startDt.getMonth() + 2, 0).getDate();
    const endDt = new Date(startDt.getFullYear(), startDt.getMonth() + 1, Math.min(d, maxNext));
    const totalDays = Math.max(28, Math.round((endDt - startDt) / 86400000));
    const dayOfCycle = Math.max(1, Math.min(totalDays, Math.round((now - startDt) / 86400000) + 1));
    return { day: dayOfCycle, totalDays: totalDays, pct: Math.round((dayOfCycle / totalDays) * 100) };
  }

  function _ordinal(n) {
    const num = Math.abs(Math.floor(Number(n) || 0));
    const mod100 = num % 100;
    if (mod100 >= 11 && mod100 <= 13) return `${num}th`;
    const s = ({ 1: 'st', 2: 'nd', 3: 'rd' })[num % 10] || 'th';
    return `${num}${s}`;
  }

  window.openCcSettingModal = async function (acct, acctName) {
    let bankAccounts = null;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_cc_settings'), { credentials: 'same-origin' });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) {
        _ccSettingsCache = j.message.settings || _ccSettingsCache;
        bankAccounts = j.message.bank_accounts || [];
      }
    } catch (_) {}
    if (!bankAccounts) {
      toast('Could not load card settings — please retry.', 'error');
      return;
    }
    const cur = _ccSettingsCache[acct] || {};
    let m = document.getElementById('cc-setting-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'cc-setting-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    const bankOpts = [`<option value="">— None (skip auto-debit check) —</option>`].concat(
      bankAccounts.map((b) => `<option value="${esc(b.name)}"${cur.pay_account === b.name ? ' selected' : ''}>${esc(b.label)}</option>`)
    ).join('');
    m.innerHTML = `<div class="modal-dialog" style="max-width:410px;width:94%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Card Settings</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('cc-setting-modal').classList.remove('open')">&times;</button></div>
      <div style="font-size:0.78rem;color:var(--text-muted);margin-bottom:0.65rem;">${esc(acctName || acct)}</div>
      <form onsubmit="submitCcSettingForm(event, '${escJs(acct)}')">
        <div class="form-field"><label>Credit Limit (&#8377;)</label><input type="number" id="ccs-limit" step="1" min="0" class="form-control" value="${cur.limit || ''}"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Statement Day (1–31)</label><input type="number" id="ccs-stmt" min="1" max="31" class="form-control" value="${cur.stmt_day || ''}" placeholder="e.g. 15"></div>
          <div class="form-field"><label>Due Day (1–31)</label><input type="number" id="ccs-due" min="1" max="31" class="form-control" value="${cur.due_day || ''}" placeholder="e.g. 5"></div>
        </div>
        <div class="form-field"><label>Default Payment Bank (auto-debit check)</label><select id="ccs-pay-acct" class="form-control">${bankOpts}</select></div>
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
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_cc_setting'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({
          account: acct,
          limit: document.getElementById('ccs-limit').value || 0,
          stmt_day: document.getElementById('ccs-stmt').value || '',
          due_day: document.getElementById('ccs-due').value || '',
          pay_account: (document.getElementById('ccs-pay-acct') || {}).value || '',
        }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) {
        document.getElementById('cc-setting-modal').classList.remove('open');
        toast('Card settings saved', 'success');
        if (typeof window.loadCreditCardCycles === 'function') window.loadCreditCardCycles();
      } else {
        toast('Failed to save card settings', 'error');
      }
    } catch (_) {
      toast('Network error saving card settings', 'error');
    }
  };

  window.payCreditCardUI = async function (acct, owed) {
    if (typeof window.openTxModal !== 'function') return;
    await window.openTxModal();
    let tries = 0;
    const applyFields = () => {
      const toEl = document.getElementById('tx-to-account');
      if (!toEl && tries < 20) {
        tries++;
        requestAnimationFrame(applyFields);
        return;
      }
      const trBtn = document.querySelector('#modal-tx-type-pills .pill-btn[data-type="Transfer"]');
      if (trBtn && typeof window.setModalTxType === 'function') window.setModalTxType('Transfer', trBtn);
      if (typeof window.setModalAccountValue === 'function') {
        // Auto-select default bank account if available
        const defBank = (_ccSettingsCache[acct] && _ccSettingsCache[acct].pay_account)
          || (typeof preferencesCache !== 'undefined' && preferencesCache && preferencesCache.default_from_account)
          || ((typeof formOptionsCache !== 'undefined' && formOptionsCache && formOptionsCache.bank_cash && formOptionsCache.bank_cash[0]) ? formOptionsCache.bank_cash[0].name : '');
        if (defBank) window.setModalAccountValue('tx-from-account', defBank, true);
        window.setModalAccountValue('tx-to-account', acct, true);
      }
      const amtEl = document.getElementById('tx-amount-expr') || document.getElementById('tx-amount');
      if (amtEl && owed > 0) { amtEl.value = String(Math.round(owed * 100) / 100); if (typeof updateAmountPreview === 'function') updateAmountPreview(); }
      const descEl = document.getElementById('tx-description');
      if (descEl) descEl.value = `Credit card bill payment - ${acct.split(' - ')[0]}`;
    };
    requestAnimationFrame(applyFields);
  };

  window.flagCreditCardCashbackUI = async function (account, accountName, defaultAmt, stmtDate) {
    const raw = window.prompt(
      `Flag statement cashback for ${accountName || account}\n\nThis reduces the displayed Statement Due until the next statement arrives and auto-syncs.\n\nCashback amount (₹):`,
      String(Number(defaultAmt || 0).toFixed(2))
    );
    if (raw === null) return;
    const amt = parseFloat(String(raw).replace(/[₹,\s]/g, ''));
    if (!amt || amt <= 0) { toast('Enter a valid cashback amount greater than 0.', 'warning'); return; }
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.flag_cc_statement_cashback'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({
          account,
          amount: amt,
          statement_date: stmtDate || '',
          note: 'Settled in statement',
        }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast((j._server_messages && 'Failed to flag cashback') || 'Failed to flag cashback', 'error'); return; }
      toast(`Flagged ${inr(amt)} cashback on ${accountName || account}`, 'success');
      if (typeof window.loadCreditCardCycles === 'function') window.loadCreditCardCycles();
    } catch (_) {
      toast('Network error flagging cashback', 'error');
    }
  };

  window.clearCreditCardCashbackUI = async function (account, accountName) {
    if (!window.confirm(`Clear the flagged cashback for ${accountName || account}?`)) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.clear_cc_statement_cashback'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ account }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to clear cashback flag', 'error'); return; }
      toast(`Cleared cashback flag on ${accountName || account}`, 'success');
      if (typeof window.loadCreditCardCycles === 'function') window.loadCreditCardCycles();
    } catch (_) {
      toast('Network error clearing cashback flag', 'error');
    }
  };

  window.loadCreditCardCycles = async function () {
    const grid = document.getElementById('cc-cycles-grid');
    const badge = document.getElementById('cc-total-owed-badge');
    if (!grid) return;
    grid.innerHTML = '<div>Loading credit cards...</div>';
    try {
      const [rc, rs] = await Promise.all([
        fetch(_apiUrl('/api/method/family_erp.api.portal.get_credit_card_cycles'), { credentials: 'same-origin' }),
        fetch(_apiUrl('/api/method/family_erp.api.portal.get_cc_settings'), { credentials: 'same-origin' }),
      ]);
      const jc = await rc.json();
      const js = await rs.json();
      const m = jc.message || {};
      const cards = m.cards || [];
      _ccSettingsCache = (js.message && js.message.settings) || {};
      const canW = Boolean(js.message && js.message.can_write);
      if (badge) {
        const stmtTot = (m.total_statement_due !== undefined && m.total_statement_due !== null) ? Number(m.total_statement_due || 0) : null;
        badge.textContent = stmtTot !== null
          ? `Stmt Due: ${inr(stmtTot)} · Total Owed: ${inr(m.total_owed || 0)}`
          : `Total Owed: ${inr(m.total_owed || 0)}`;
      }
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
        const stmtDue = c.statement_due_date || '';
        const stmtDueRem = (c.statement_due_remaining !== undefined && c.statement_due_remaining !== null)
          ? Math.max(0, Number(c.statement_due_remaining || 0))
          : null;
        const hasPendingDue = stmtDueRem !== null ? stmtDueRem >= 1 : false;
        let dueDays = null;
        if (hasPendingDue) {
          if (stmtDue) {
            const t0 = new Date(); t0.setHours(0, 0, 0, 0);
            const td = new Date(stmtDue + 'T00:00:00');
            if (!isNaN(td.getTime())) dueDays = Math.round((td - t0) / 86400000);
          } else {
            dueDays = _daysUntilDayOfMonth(cfg.due_day);
          }
        }
        const cyc = _cycleProgress(cfg.stmt_day);
        const dueBadge = dueDays !== null
          ? `<span class="pie-period-badge" style="${dueDays <= 5 ? 'background:var(--warning-bg);color:var(--warning-text);' : ''}">${dueDays < 0 ? `Overdue ${Math.abs(dueDays)}d` : `Due in ${dueDays}d`}</span>`
          : '';
        const dueText = (hasPendingDue && stmtDue) ? ` · Due ${esc(stmtDue)}` : (hasPendingDue && cfg.due_day ? ` · Due ${_ordinal(cfg.due_day)}` : '');
        const pendingCb = Math.max(0, Number(c.pending_cashback || 0));
        const payAmt = hasPendingDue ? stmtDueRem : owed;
        const cbPill = pendingCb > 0
          ? `<div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;padding:0.22rem 0.5rem;border-radius:6px;background:var(--success-bg,#dcfce7);color:var(--success-text,#166534);font-size:0.71rem;font-weight:600;">
              <span>Cashback flagged: ${esc(inr(pendingCb))}${c.pending_cashback_stmt_date ? ` <span style="font-weight:400;opacity:0.85;">(syncs next stmt)</span>` : ''}</span>
              ${canW ? `<button type="button" title="Clear cashback flag" style="border:none;background:transparent;color:inherit;font-weight:700;cursor:pointer;padding:0 0.2rem;line-height:1;" onclick="event.stopPropagation(); clearCreditCardCashbackUI('${escJs(c.account)}', '${escJs(c.account_name)}')">&times;</button>` : ''}
            </div>`
          : '';
        return `<div class="acct-row acct-row-clickable" role="button" tabindex="0" onclick="openBankAccount('${escJs(c.account)}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openBankAccount('${escJs(c.account)}');}" style="flex-direction:column;align-items:stretch;gap:0.45rem;padding:0.85rem;">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;">
            <div>
              <strong>${esc(c.account_name)}</strong> ${dueBadge}
              <div style="font-size:0.72rem;color:var(--text-muted);">${c.last_stmt_date ? `Last stmt: ${esc(c.last_stmt_date)}` : 'No statement log yet'}${cfg.stmt_day ? ` · Bill ${_ordinal(cfg.stmt_day)}` : ''}${dueText}</div>
            </div>
            ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.69rem;" onclick="event.stopPropagation(); openCcSettingModal('${escJs(c.account)}', '${escJs(c.account_name)}')">Setup</button>` : ''}
          </div>
          ${stmtDueRem !== null ? `<div style="display:flex;justify-content:space-between;align-items:baseline;">
            <span style="font-size:0.74rem;color:var(--text-muted);">Statement Due</span>
            <strong style="font-size:1.05rem;font-variant-numeric:tabular-nums;color:${hasPendingDue ? 'var(--danger-text)' : 'var(--success-text)'};">${esc(inr(stmtDueRem))}</strong>
          </div>` : ''}
          ${cbPill}
          <div style="display:flex;justify-content:space-between;align-items:baseline;">
            <span style="font-size:0.74rem;color:var(--text-muted);">Current Balance Owed</span>
            <strong style="font-size:${stmtDueRem !== null ? '0.92rem' : '1.1rem'};font-variant-numeric:tabular-nums;color:${owed > 0 ? 'var(--text-main)' : 'var(--success-text)'};">${esc(inr(c.current_owed))}</strong>
          </div>
          ${cyc ? `<div>
            <div style="display:flex;justify-content:space-between;font-size:0.7rem;color:var(--text-muted);margin-bottom:0.15rem;"><span>Cycle progress: Day ${cyc.day} of ${cyc.totalDays || 30}</span><span>${cyc.pct}%</span></div>
            <div class="cat-track" style="height:5px;"><div class="cat-fill" style="width:${cyc.pct}%;background:var(--primary-light);"></div></div>
          </div>` : ''}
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
          ${canW && (hasPendingDue || payAmt > 0) ? `<div style="display:flex;justify-content:flex-end;gap:0.4rem;flex-wrap:wrap;">
            ${hasPendingDue ? `<button type="button" class="btn btn-outline" style="padding:0.28rem 0.6rem;font-size:0.74rem;color:var(--success-text,#166534);border-color:var(--success-text,#166534);" onclick="event.stopPropagation(); flagCreditCardCashbackUI('${escJs(c.account)}', '${escJs(c.account_name)}', ${stmtDueRem}, '${escJs(c.last_stmt_date || '')}')">Cashback</button>` : ''}
            ${payAmt > 0 ? `<button type="button" class="btn btn-primary" style="padding:0.28rem 0.65rem;font-size:0.75rem;" onclick="event.stopPropagation(); payCreditCardUI('${escJs(c.account)}', ${payAmt})">${hasPendingDue ? 'Pay Stmt Due' : 'Pay Card'} &rarr;</button>` : ''}
          </div>` : ''}
        </div>`;
      }).join('');
    } catch (_) {
      grid.innerHTML = '<div>Error loading credit card cycles.</div>';
    }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => setTimeout(() => window.loadHomeTier1Widgets(), 350));
  } else {
    setTimeout(() => window.loadHomeTier1Widgets(), 350);
  }
})();
