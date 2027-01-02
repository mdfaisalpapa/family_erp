/* Tier-3 bundle UI: YoY & TNEB Variance, Smart Receipt OCR Auto-Fill, Mobile Swipe-to-Triage, 90-Day Rule Replay Simulator, Monthly Household Snapshot */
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

  // ---------- 1. Year-over-Year (YoY) Variance Comparison ----------
  window.loadYoyVariance = async function (fy) {
    const sel = document.getElementById('yoy-fy-select');
    const chosenFy = fy || (sel ? sel.value : '');
    const wrap = document.getElementById('yoy-body-wrap');
    if (!wrap) return;
    wrap.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">Computing YoY variance...</div>';
    try {
      const qs = chosenFy ? `?fy=${encodeURIComponent(chosenFy)}` : '';
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_yoy_variance${qs}`), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) { wrap.innerHTML = 'Could not load YoY comparison.'; return; }
      if (sel && (!sel.options.length || !chosenFy)) {
        sel.innerHTML = (m.fy_options || []).map((f) => `<option value="${esc(f)}"${f === m.fy ? ' selected' : ''}>${esc(f)}</option>`).join('');
      }
      const s = m.summary || {};
      const pctBadge = (p, invertGood) => {
        const num = Number(p || 0);
        if (Math.abs(num) < 0.05) return '<span class="acct-group-badge">0%</span>';
        const good = invertGood ? num < 0 : num > 0;
        return `<span class="tx-badge ${good ? 'status-pill-ok' : 'status-pill-over'}">${num > 0 ? '+' : ''}${num}%</span>`;
      };
      const renderCatTable = (title, rows, invertGood) => {
        if (!rows || !rows.length) return '';
        return `<div class="panel-card" style="margin-bottom:0.85rem;padding:0.85rem;">
          <h4 style="margin:0 0 0.5rem;font-size:0.9rem;">${esc(title)}</h4>
          <div class="stmt-rows-table-wrap"><table class="statement-table">
            <thead><tr><th>Category</th><th class="num">${esc(m.fy)}</th><th class="num">${esc(m.prev_fy)}</th><th class="num">Delta</th><th class="num">Var %</th></tr></thead>
            <tbody>${rows.map((row) => `<tr>
              <td><strong>${esc(row.category)}</strong></td>
              <td class="num">${esc(inr(row.current))}</td>
              <td class="num" style="color:var(--text-muted);">${esc(inr(row.previous))}</td>
              <td class="num" style="font-weight:600;color:${(invertGood ? row.delta <= 0 : row.delta >= 0) ? 'var(--success-text)' : 'var(--danger-text)'};">${row.delta >= 0 ? '+' : ''}${esc(inr(row.delta))}</td>
              <td class="num">${pctBadge(row.pct, invertGood)}</td>
            </tr>`).join('')}</tbody>
          </table></div>
          <div class="stmt-rows-mobile-cards">${rows.slice(0, 15).map((row) => `<div class="acct-row" style="justify-content:space-between;gap:0.4rem;">
            <div><strong>${esc(row.category)}</strong><div style="font-size:0.71rem;color:var(--text-muted);">${esc(m.prev_fy)}: ${esc(inr(row.previous))}</div></div>
            <div style="text-align:right;"><strong>${esc(inr(row.current))}</strong><div>${pctBadge(row.pct, invertGood)}</div></div>
          </div>`).join('')}</div>
        </div>`;
      };

      const tnebHtml = (m.tneb_variance || []).length
        ? `<div class="panel-card" style="padding:0.85rem;">
            <h4 style="margin:0 0 0.5rem;font-size:0.9rem;">TNEB Electricity YoY (${esc(m.fy)} vs ${esc(m.prev_fy)})</h4>
            <div class="stmt-rows-table-wrap"><table class="statement-table">
              <thead><tr><th>Property</th><th class="num">${esc(m.fy)} Units</th><th class="num">${esc(m.prev_fy)} Units</th><th class="num">${esc(m.fy)} Amt</th><th class="num">${esc(m.prev_fy)} Amt</th><th class="num">Amt %</th></tr></thead>
              <tbody>${m.tneb_variance.map((t) => `<tr>
                <td><strong>${esc(t.property)}</strong></td>
                <td class="num">${t.cur_units}u</td>
                <td class="num" style="color:var(--text-muted);">${t.prev_units}u</td>
                <td class="num">${esc(inr(t.cur_amount))}</td>
                <td class="num" style="color:var(--text-muted);">${esc(inr(t.prev_amount))}</td>
                <td class="num">${pctBadge(t.amount_pct, true)}</td>
              </tr>`).join('')}</tbody>
            </table></div>
            <div class="stmt-rows-mobile-cards">${m.tneb_variance.map((t) => `<div class="stmt-mobile-card">
              <div style="display:flex;justify-content:space-between;align-items:center;"><strong>${esc(t.property)}</strong>${pctBadge(t.amount_pct, true)}</div>
              <div style="display:flex;justify-content:space-between;font-size:0.76rem;color:var(--text-muted);margin-top:0.25rem;">
                <span>${esc(m.fy)}: ${t.cur_units}u · ${esc(inr(t.cur_amount))}</span>
                <span>${esc(m.prev_fy)}: ${t.prev_units}u · ${esc(inr(t.prev_amount))}</span>
              </div>
            </div>`).join('')}</div>
          </div>`
        : '';

      wrap.innerHTML = `
        <div class="aging-strip" style="margin-bottom:0.85rem;">
          <div class="aging-tile"><span>Income (${esc(m.fy)})</span><strong style="color:var(--success-text);">${esc(inr(s.cur_income))}</strong><div style="font-size:0.69rem;color:var(--text-muted);">vs ${esc(inr(s.prev_income))} ${pctBadge(s.income_pct, false)}</div></div>
          <div class="aging-tile"><span>Expense (${esc(m.fy)})</span><strong style="color:var(--danger-text);">${esc(inr(s.cur_expense))}</strong><div style="font-size:0.69rem;color:var(--text-muted);">vs ${esc(inr(s.prev_expense))} ${pctBadge(s.expense_pct, true)}</div></div>
          <div class="aging-tile"><span>Surplus (${esc(m.fy)})</span><strong>${esc(inr(s.cur_surplus))}</strong><div style="font-size:0.69rem;color:var(--text-muted);">vs ${esc(inr(s.prev_surplus))}</div></div>
        </div>
        ${renderCatTable(`Expense Variance (${m.fy} vs ${m.prev_fy})`, m.expense_variance, true)}
        ${renderCatTable(`Income Variance (${m.fy} vs ${m.prev_fy})`, m.income_variance, false)}
        ${tnebHtml}`;
    } catch (_) {
      wrap.innerHTML = 'Error loading YoY comparison.';
    }
  };

  // ---------- 2. Smart Receipt OCR Auto-Fill ----------
  window.scanReceiptAutofillUI = async function () {
    const fileInp = document.getElementById('tx-receipt-files');
    const statusEl = document.getElementById('tx-ocr-status');
    const file = fileInp && fileInp.files && fileInp.files[0];
    if (!file) { toast('Attach a receipt image or PDF first.', 'warning'); return; }
    if (statusEl) statusEl.textContent = 'Scanning receipt with local OCR...';
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.scan_receipt_for_autofill'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
          credentials: 'same-origin',
          body: JSON.stringify({ filename: file.name, content_base64: reader.result }),
        });
        const j = await r.json();
        const m = j.message || {};
        if (!m.ok) {
          if (statusEl) statusEl.textContent = m.message || 'OCR could not read receipt.';
          return;
        }
        const filled = [];
        if (m.amount) {
          const amtEl = document.getElementById('tx-amount-expr') || document.getElementById('tx-amount');
          if (amtEl) { amtEl.value = String(m.amount); if (typeof updateAmountPreview === 'function') updateAmountPreview(); filled.push(`₹${m.amount}`); }
        }
        if (m.date) {
          const dtEl = document.getElementById('tx-date');
          if (dtEl) { dtEl.value = m.date; filled.push(m.date); }
        }
        if (m.description) {
          const dEl = document.getElementById('tx-description');
          if (dEl && !dEl.value.trim()) { dEl.value = m.description; filled.push(m.description); }
        }
        if (statusEl) statusEl.textContent = filled.length ? `Auto-filled (${m.engine}): ${filled.join(' · ')}` : `Scanned (${m.engine}) — no clear fields detected.`;
        toast(filled.length ? 'Receipt auto-filled!' : 'No amount/date detected.', filled.length ? 'success' : 'info');
      } catch (_) {
        if (statusEl) statusEl.textContent = 'OCR request failed.';
      }
    };
    reader.readAsDataURL(file);
  };

  // ---------- 3. Mobile Swipe-to-Triage on Pending Inbox Cards ----------
  function _attachSwipeToCard(card) {
    if (!card || card.dataset.swipeBound === '1') return;
    card.dataset.swipeBound = '1';
    let startX = 0, curX = 0, active = false;
    card.addEventListener('touchstart', (ev) => {
      if (!ev.touches || ev.touches.length !== 1) return;
      startX = ev.touches[0].clientX;
      curX = startX;
      active = true;
    }, { passive: true });
    card.addEventListener('touchmove', (ev) => {
      if (!active || !ev.touches || ev.touches.length !== 1) return;
      curX = ev.touches[0].clientX;
      const dx = curX - startX;
      if (Math.abs(dx) > 12) {
        card.style.transform = `translateX(${Math.max(-95, Math.min(95, dx))}px)`;
        card.style.background = dx > 35 ? 'var(--success-bg)' : (dx < -35 ? 'var(--warning-bg)' : '');
      }
    }, { passive: true });
    card.addEventListener('touchend', () => {
      if (!active) return;
      active = false;
      const dx = curX - startX;
      card.style.transform = '';
      card.style.background = '';
      if (Math.abs(dx) < 75) return;
      const chk = card.querySelector('input[type="checkbox"]');
      if (dx > 75 && chk) {
        if (!chk.checked) chk.click();
        toast('Selected for Import (swipe right)', 'success');
      } else if (dx < -75) {
        const skipBtn = Array.from(card.querySelectorAll('button')).find((b) => /skip/i.test(b.textContent || ''));
        if (skipBtn) skipBtn.click();
      }
    }, { passive: true });
  }

  function _bindPendingSwipes() {
    const inbox = document.getElementById('pending-inbox-list');
    if (!inbox) return;
    inbox.querySelectorAll('.stmt-rows-mobile-cards > div').forEach(_attachSwipeToCard);
  }
  const _swipeObs = new MutationObserver(_bindPendingSwipes);
  const _initSwipe = () => {
    const inbox = document.getElementById('pending-inbox-list');
    if (inbox) { _bindPendingSwipes(); _swipeObs.observe(inbox, { childList: true, subtree: true }); }
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _initSwipe);
  else _initSwipe();

  // ---------- 4. 90-Day Rule Replay Simulator ----------
  window.openRuleReplay90dModal = function (prefillPattern) {
    let m = document.getElementById('rule-replay-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'rule-replay-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:560px;width:96%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">90-Day Rule Replay Simulator</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('rule-replay-modal').classList.remove('open')">&times;</button></div>
      <div style="display:flex;gap:0.4rem;flex-wrap:wrap;margin-bottom:0.7rem;">
        <input id="replay-pattern-input" class="form-control" style="flex:1;min-width:190px;" placeholder="Keyword or regex (e.g. SWIGGY|ZOMATO)" value="${esc(prefillPattern || '')}" onkeydown="if(event.key==='Enter') runRuleReplay90dUI()">
        <select id="replay-days-select" class="company-select"><option value="30">30d</option><option value="90" selected>90d</option><option value="180">180d</option></select>
        <button type="button" class="btn btn-primary" onclick="runRuleReplay90dUI()">Replay</button>
      </div>
      <div id="replay-result-body" style="font-size:0.8rem;color:var(--text-muted);max-height:55vh;overflow-y:auto;">Enter a keyword/regex and click Replay to preview impact across historical statements.</div>
    </div>`;
    m.classList.add('open');
    if (prefillPattern) window.runRuleReplay90dUI();
  };

  window.runRuleReplay90dUI = async function () {
    const pat = (document.getElementById('replay-pattern-input') || {}).value || '';
    const days = (document.getElementById('replay-days-select') || {}).value || 90;
    const out = document.getElementById('replay-result-body');
    if (!out) return;
    out.textContent = 'Scanning statements...';
    try {
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.simulate_rule_replay_90d?pattern=${encodeURIComponent(pat)}&days=${days}`), { credentials: 'same-origin' });
      const j = await r.json();
      if (!r.ok || j.exc) {
        const msg = (j && (j.exception || j._server_messages)) || `HTTP ${r.status}`;
        out.textContent = 'Replay failed: ' + msg;
        toast('Rule replay failed.', 'error');
        return;
      }
      const m = j.message || {};
      if (!m.ok) { out.textContent = m.message || 'Replay failed.'; return; }
      out.innerHTML = `<div class="aging-strip" style="margin-bottom:0.65rem;">
      <div class="aging-tile"><span>Scanned Rows</span><strong>${m.scanned_rows}</strong></div>
      <div class="aging-tile"><span>Matches</span><strong style="color:var(--primary);">${m.matched_count}</strong></div>
      <div class="aging-tile"><span>Total Value</span><strong>${esc(inr(m.total_amount))}</strong></div>
      <div class="aging-tile${m.conflict_count > 0 ? ' is-warn' : ''}"><span>Rule Overlaps</span><strong>${m.conflict_count}</strong></div>
    </div>` + ((m.samples || []).length
        ? m.samples.map((s) => `<div style="padding:0.32rem 0.45rem;border-bottom:1px solid var(--border-subtle);font-size:0.75rem;display:flex;justify-content:space-between;gap:0.4rem;">
          <div style="min-width:0;"><strong>${esc(s.date)}</strong> · ${esc(s.narration)}<div style="font-size:0.69rem;color:var(--text-muted);">${esc(s.current_account)} · ${esc(s.status)}${s.existing_rule ? ` · <em>${esc(s.existing_rule)}</em>` : ''}</div></div>
          <strong style="white-space:nowrap;">${esc(inr(s.amount))}</strong>
        </div>`).join('')
        : '<div style="color:var(--text-muted);">No matching rows in this window.</div>');
    } catch (e) {
      out.textContent = 'Replay failed: ' + (e && e.message ? e.message : 'Network error');
      toast('Rule replay failed.', 'error');
    }
  };

  // ---------- 5. Monthly Household Snapshot Preview & Send ----------
  window.openMonthlySnapshotModal = async function () {
    let m = document.getElementById('monthly-snapshot-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'monthly-snapshot-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:660px;width:96%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Monthly Household Snapshot</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('monthly-snapshot-modal').classList.remove('open')">&times;</button></div>
      <div id="monthly-snapshot-body" style="max-height:65vh;overflow-y:auto;padding:0.5rem;border:1px solid var(--border-color);border-radius:8px;background:#fff;color:#1e293b;">Loading preview...</div>
      <div id="monthly-snapshot-smtp-status" style="margin-top:0.55rem;"></div>
      <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.55rem;">
        <button type="button" class="btn btn-outline" onclick="document.getElementById('monthly-snapshot-modal').classList.remove('open')">Close</button>
        <button type="button" class="btn btn-primary" onclick="sendMonthlySnapshotNowUI()">Send Email Now</button>
      </div>
    </div>`;
    m.classList.add('open');
    if (typeof window.checkEmailDigestStatusInto === 'function') window.checkEmailDigestStatusInto('monthly-snapshot-smtp-status');
    const body = document.getElementById('monthly-snapshot-body');
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.preview_monthly_snapshot'), { credentials: 'same-origin' });
      const j = await r.json();
      if (!r.ok || j.exc) {
        if (body) body.textContent = 'Could not load preview.';
        toast('Could not load monthly snapshot preview.', 'error');
        return;
      }
      if (body && j.message && j.message.ok) body.innerHTML = j.message.html;
      else if (body) body.textContent = (j.message && j.message.reason) || 'Could not load preview.';
    } catch (e) {
      if (body) body.textContent = 'Could not load preview: ' + (e && e.message ? e.message : 'Network error');
      toast('Could not load monthly snapshot preview.', 'error');
    }
  };

  let _sendingMonthlySnapshot = false;
  window.sendMonthlySnapshotNowUI = async function (btn) {
    if (_sendingMonthlySnapshot) return;
    _sendingMonthlySnapshot = true;
    const origDisabled = btn ? btn.disabled : false;
    if (btn) btn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.send_monthly_snapshot_now'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
      });
      const j = await r.json();
      if (!r.ok || j.exc) {
        toast('Failed to send monthly snapshot.', 'error');
        return;
      }
      const m = j.message || {};
      if (m.ok) toast(`Snapshot emailed to ${(m.recipients || []).join(', ')}`, 'success');
      else toast(m.reason || 'Could not send email (check SMTP setup).', 'warning');
    } catch (e) {
      toast('Failed to send monthly snapshot: ' + (e && e.message ? e.message : 'Network error'), 'error');
    } finally {
      _sendingMonthlySnapshot = false;
      if (btn) btn.disabled = origDisabled;
    }
  };
})();
