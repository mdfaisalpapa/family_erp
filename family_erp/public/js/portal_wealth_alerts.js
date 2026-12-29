/* Upgrades 1-4 UI: Reward Points Tracker, Investment Lots/XIRR/STCG-LTCG, Email Alert Parser Tester & Dedup Stats, 1-Click On-Behalf-of-Owner Family Due */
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

  // ---------- 1. Reward Points Tracker ----------
  let _rewardsCache = [];
  window.loadRewardCardsUI = async function () {
    const strip = document.getElementById('rewards-summary-strip');
    const wrap = document.getElementById('rewards-grid-wrap');
    if (!wrap) return;
    wrap.innerHTML = 'Loading reward points...';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_reward_cards'), { credentials: 'same-origin' });
      const j = await r.json();
      if (!r.ok || j.exc) { wrap.innerHTML = 'Could not load reward points.'; return; }
      const m = j.message || {};
      _rewardsCache = m.cards || [];
      const canW = Boolean(m.can_write);
      if (strip) {
        strip.innerHTML = `
        <div class="aging-tile"><span>Total Reward Points</span><strong>${Number(m.total_points || 0).toLocaleString('en-IN')} pts</strong></div>
        <div class="aging-tile"><span>Est. Redemption Value</span><strong style="color:var(--success-text);">${esc(inr(m.total_value_inr))}</strong></div>
        <div class="aging-tile"><span>Cards Tracked</span><strong>${_rewardsCache.length}</strong></div>`;
      }
      if (!_rewardsCache.length) {
        wrap.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">No reward programs added yet. Click <strong>+ Add Card Points</strong> to track HDFC, ICICI, SBI, Axis, or Amex reward points.</div>';
        return;
      }
      wrap.innerHTML = `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(275px,1fr));gap:0.75rem;">${_rewardsCache.map((c) => {
        const hist = (c.history || []).slice(0, 3).map((h) => `<div style="display:flex;justify-content:space-between;font-size:0.69rem;color:var(--text-muted);"><span>${esc(h.date)} · ${esc(h.type)} ${h.note ? `(${esc(h.note)})` : ''}</span><strong style="color:${h.delta >= 0 ? 'var(--success-text)' : 'var(--danger-text)'};">${h.delta >= 0 ? '+' : ''}${h.delta}</strong></div>`).join('');
        return `<div class="acct-row" style="flex-direction:column;align-items:stretch;gap:0.4rem;padding:0.8rem;">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;">
          <div><strong>${esc(c.name)}</strong><div style="font-size:0.71rem;color:var(--text-muted);">${esc(c.program)} · ₹${c.value_per_point}/pt${c.expiry_date ? ` · Exp ${esc(c.expiry_date)}` : ''}</div></div>
          <strong style="font-size:1rem;">${Number(c.points || 0).toLocaleString('en-IN')} pts</strong>
        </div>
        <div style="display:flex;justify-content:space-between;font-size:0.77rem;"><span>Est. Value</span><strong style="color:var(--success-text);">${esc(inr(c.est_value_inr))}</strong></div>
        ${hist ? `<div style="border-top:1px dashed var(--border-color);padding-top:0.3rem;display:grid;gap:0.15rem;">${hist}</div>` : ''}
        ${canW ? `<div style="display:flex;gap:0.3rem;flex-wrap:wrap;justify-content:flex-end;">
          <button type="button" class="btn btn-primary" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="logRewardPointsPrompt('${escJs(c.id)}','earn')">+ Earn</button>
          <button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="logRewardPointsPrompt('${escJs(c.id)}','redeem')">Redeem</button>
          <button type="button" class="btn btn-outline" style="padding:0.14rem 0.42rem;font-size:0.7rem;" onclick="openRewardCardModal('${escJs(c.id)}')">Edit</button>
          <button type="button" class="btn btn-danger-outline" style="padding:0.14rem 0.42rem;font-size:0.7rem;" onclick="deleteRewardCardUI('${escJs(c.id)}')">Del</button>
        </div>` : ''}
      </div>`;
      }).join('')}</div>`;
    } catch (_) {
      wrap.innerHTML = 'Error loading reward points.';
    }
  };

  window.openRewardCardModal = function (cid) {
    const ex = cid ? _rewardsCache.find((x) => x.id === cid) : null;
    let m = document.getElementById('reward-card-modal');
    if (!m) {
      m = document.createElement('div'); m.id = 'reward-card-modal'; m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:420px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">${ex ? 'Edit Reward Card' : 'Add Reward Card'}</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('reward-card-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="submitRewardCardForm(event, '${escJs(ex ? ex.id : '')}')">
        <div class="form-field"><label>Card / Program Name</label><input id="rw-name" class="form-control" required value="${esc(ex ? ex.name : '')}" placeholder="e.g. HDFC Infinia"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Points Balance</label><input id="rw-pts" type="number" step="0.1" min="0" class="form-control" required value="${ex ? ex.points : 0}"></div>
          <div class="form-field"><label>Value per Pt (&#8377;)</label><input id="rw-vpp" type="number" step="0.01" min="0.01" class="form-control" value="${ex ? ex.value_per_point : 0.25}"></div>
        </div>
        <div class="form-field"><label>Expiry Date (optional)</label><input id="rw-exp" type="date" class="form-control" value="${esc(ex ? ex.expiry_date : '')}"></div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.8rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('reward-card-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save</button>
        </div>
      </form>
    </div>`;
    m.classList.add('open');
  };

  window.submitRewardCardForm = async function (ev, id) {
    ev.preventDefault();
    const submitBtn = ev.target && ev.target.querySelector ? ev.target.querySelector('button[type="submit"]') : null;
    const payload = {
      id, name: document.getElementById('rw-name').value, points: document.getElementById('rw-pts').value || 0,
      value_per_point: document.getElementById('rw-vpp').value || 0.25, expiry_date: document.getElementById('rw-exp').value || '',
    };
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_reward_card'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ card_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { document.getElementById('reward-card-modal').classList.remove('open'); toast('Reward card saved', 'success'); loadRewardCardsUI(); }
      else toast('Failed to save reward card', 'error');
    } catch (_) {
      toast('Network error saving reward card', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  window.logRewardPointsPrompt = async function (cid, entryType) {
    const val = await portalPrompt(`Enter points to ${entryType}:`, '500');
    if (!val || !(Number(val) > 0)) return;
    const note = (await portalPrompt('Note (optional):', entryType === 'earn' ? 'Statement earn' : 'Voucher redeem')) || '';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.log_reward_points'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ card_id: cid, delta: Number(val), entry_type: entryType, note }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast(`Updated points (${entryType})`, 'success'); loadRewardCardsUI(); }
      else toast('Failed to update points', 'error');
    } catch (_) {
      toast('Network error updating points', 'error');
    }
  };

  window.deleteRewardCardUI = async function (cid) {
    if (!(await portalConfirm('Delete this reward card tracker?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.delete_reward_card'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ card_id: cid }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Deleted', 'info'); loadRewardCardsUI(); }
      else toast('Failed to delete reward card', 'error');
    } catch (_) {
      toast('Network error deleting reward card', 'error');
    }
  };

  // ---------- 2. Investment Lots, FIFO STCG/LTCG & XIRR ----------
  let _lotFilterHolder = '';
  let _lotFilterFy = '';

  window.setLotHolderFilter = function (holder) {
    _lotFilterHolder = String(holder || '');
    loadPortfolioAnalyticsUI();
  };
  window.setLotFyFilter = function (fy) {
    _lotFilterFy = String(fy || '');
    loadPortfolioAnalyticsUI();
  };

  window.loadPortfolioAnalyticsUI = async function () {
    const wrap = document.getElementById('inv-lots-analytics-body');
    if (!wrap) return;
    wrap.innerHTML = 'Computing XIRR &amp; FIFO capital gains...';
    try {
      const qs = new URLSearchParams();
      if (_lotFilterHolder) qs.set('holder', _lotFilterHolder);
      if (_lotFilterFy) qs.set('fy', _lotFilterFy);
      const qStr = qs.toString() ? `?${qs.toString()}` : '';
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_portfolio_analytics${qStr}`), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!r.ok || j.exc || !m.ok) { wrap.innerHTML = 'Could not load portfolio analytics.'; return; }
      const lots = m.lots || [];
      const holders = m.holders || [];
      const fyOpts = m.fy_options || [];
      const canW = Boolean(m.can_write);
      const xirrTxt = m.xirr_pct !== null && m.xirr_pct !== undefined ? `${m.xirr_pct}%` : 'Need buy+value';
      const holderBadge = (h) => {
        const lbl = String(h || '').trim();
        if (!lbl) return '<span style="color:var(--text-muted);">—</span>';
        const isSaba = lbl.toLowerCase().includes('saba');
        const isIbbu = lbl.toLowerCase().includes('ibbu');
        const style = isSaba
          ? 'background:#fdf2f8;color:#be185d;border:1px solid #fbcfe8;'
          : (isIbbu
            ? 'background:#ecfdf5;color:#047857;border:1px solid #a7f3d0;'
            : 'background:#eff6ff;color:#1d4ed8;border:1px solid #bfdbfe;');
        return `<span class="acct-group-badge" style="${style}white-space:nowrap;">${esc(lbl)}</span>`;
      };
      const filterBar = (holders.length > 0 || fyOpts.length > 0)
        ? `<div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;margin-bottom:0.55rem;">
            <div class="pill-group" style="flex-wrap:wrap;">
              <button type="button" class="pill-btn${!_lotFilterHolder ? ' active' : ''}" onclick="setLotHolderFilter('')">All Holders</button>
              ${holders.map((h) => `<button type="button" class="pill-btn${_lotFilterHolder === h ? ' active' : ''}" onclick="setLotHolderFilter('${escJs(h)}')">${esc(h)}</button>`).join('')}
            </div>
            <div style="display:flex;align-items:center;gap:0.35rem;">
              <label for="inv-lot-fy-filter" style="font-size:0.72rem;color:var(--text-muted);font-weight:600;">FY:</label>
              <select id="inv-lot-fy-filter" class="form-control" style="padding:0.2rem 0.45rem;font-size:0.75rem;height:auto;width:auto;" onchange="setLotFyFilter(this.value)">
                <option value="">All FYs</option>
                ${fyOpts.map((f) => `<option value="${esc(f)}"${_lotFilterFy === f ? ' selected' : ''}>${esc(f)}</option>`).join('')}
              </select>
            </div>
          </div>`
        : '';
      wrap.innerHTML = `
      ${filterBar}
      <div class="aging-strip" style="margin-bottom:0.6rem;">
        <div class="aging-tile"><span>Portfolio XIRR</span><strong style="color:var(--primary);">${esc(xirrTxt)}</strong></div>
        <div class="aging-tile"><span>STCG (&le;12 mo)${_lotFilterFy ? ` · ${esc(_lotFilterFy)}` : ''}</span><strong>${esc(inr(m.stcg))}</strong></div>
        <div class="aging-tile"><span>LTCG (&gt;12 mo)${_lotFilterFy ? ` · ${esc(_lotFilterFy)}` : ''}</span><strong style="color:var(--success-text);">${esc(inr(m.ltcg))}</strong></div>
        <div class="aging-tile"><span>Dividends Logged</span><strong>${esc(inr(m.dividends))}</strong></div>
      </div>
      ${lots.length ? `<div class="stmt-rows-table-wrap"><table class="statement-table">
        <thead><tr><th>Date</th><th>Holder</th><th>Security / Scheme</th><th>Type</th><th class="num">Units</th><th class="num">Price</th><th class="num">Amount</th>${canW ? '<th class="num">Del</th>' : ''}</tr></thead>
        <tbody>${lots.map((l) => `<tr>
          <td style="white-space:nowrap;">${esc(l.date)}</td><td>${holderBadge(l.holder)}</td><td><strong>${esc(l.symbol)}</strong></td><td><span class="acct-group-badge">${esc(l.lot_type)}</span></td>
          <td class="num">${l.units}</td><td class="num">${esc(inr(l.price))}</td><td class="num">${esc(inr(l.amount))}</td>
          ${canW ? `<td class="num"><button type="button" class="btn btn-danger-outline" style="padding:0.1rem 0.35rem;font-size:0.68rem;" onclick="deleteInvestmentLotUI('${escJs(l.id)}')">&times;</button></td>` : ''}
        </tr>`).join('')}</tbody></table></div>
      <div class="stmt-rows-mobile-cards">${lots.map((l) => `<div style="border:1px solid var(--border-color);border-radius:8px;padding:0.5rem 0.65rem;font-size:0.77rem;display:grid;gap:0.2rem;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:0.4rem;"><strong>${esc(l.symbol)}</strong><span class="acct-group-badge">${esc(l.lot_type)}</span></div>
        <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;font-size:0.71rem;color:var(--text-muted);"><span>${esc(l.date)}</span>${holderBadge(l.holder)}<span>${l.units} units @ ${esc(inr(l.price))}</span></div>
        <div style="display:flex;justify-content:space-between;align-items:center;"><strong>${esc(inr(l.amount))}</strong>${canW ? `<button type="button" class="btn btn-danger-outline" style="padding:0.1rem 0.42rem;font-size:0.68rem;" onclick="deleteInvestmentLotUI('${escJs(l.id)}')">Del</button>` : ''}</div>
      </div>`).join('')}</div>` : '<div style="font-size:0.78rem;color:var(--text-muted);">No buy/sell/dividend lots match this filter.</div>'}`;
    } catch (_) {
      wrap.innerHTML = 'Error loading portfolio analytics.';
    }
  };

  window.openInvestmentLotModal = function () {
    let m = document.getElementById('inv-lot-modal');
    if (!m) {
      m = document.createElement('div'); m.id = 'inv-lot-modal'; m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:430px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Log Investment Lot</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('inv-lot-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="submitInvestmentLotForm(event)">
        <div class="form-field"><label>Security / MF Scheme</label><input id="lt-sym" class="form-control" required placeholder="e.g. Parag Parikh Flexi Cap"></div>
        <div class="form-field"><label>Holder (optional)</label><input id="lt-holder" class="form-control" placeholder="e.g. Faisal, Saba, Ibbu"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Date</label><input id="lt-dt" type="date" class="form-control" required value="${localIsoDate()}"></div>
          <div class="form-field"><label>Type</label><select id="lt-type" class="form-control"><option>Buy</option><option>Sell</option><option>Dividend</option></select></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Units</label><input id="lt-units" type="number" step="0.0001" min="0" class="form-control" value="0"></div>
          <div class="form-field"><label>Price / NAV (&#8377;)</label><input id="lt-price" type="number" step="0.01" min="0" class="form-control" value="0"></div>
        </div>
        <div class="form-field"><label>Total Amount (optional override &#8377;)</label><input id="lt-amt" type="number" step="0.01" min="0" class="form-control" placeholder="Auto = units × price"></div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.8rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('inv-lot-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save Lot</button>
        </div>
      </form>
    </div>`;
    m.classList.add('open');
  };

  window.submitInvestmentLotForm = async function (ev) {
    ev.preventDefault();
    const submitBtn = ev.target && ev.target.querySelector ? ev.target.querySelector('button[type="submit"]') : null;
    const payload = {
      symbol: document.getElementById('lt-sym').value,
      holder: (document.getElementById('lt-holder') || {}).value || '',
      date: document.getElementById('lt-dt').value,
      lot_type: document.getElementById('lt-type').value, units: document.getElementById('lt-units').value || 0,
      price: document.getElementById('lt-price').value || 0, amount: document.getElementById('lt-amt').value || 0,
    };
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_investment_lot'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ lot_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { document.getElementById('inv-lot-modal').classList.remove('open'); toast('Lot saved', 'success'); loadPortfolioAnalyticsUI(); }
      else toast('Failed to save lot', 'error');
    } catch (_) {
      toast('Network error saving lot', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  window.deleteInvestmentLotUI = async function (lid) {
    if (!(await portalConfirm('Delete this investment lot?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.delete_investment_lot'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin', body: JSON.stringify({ lot_id: lid }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Lot deleted', 'info'); loadPortfolioAnalyticsUI(); }
      else toast('Failed to delete lot', 'error');
    } catch (_) {
      toast('Network error deleting lot', 'error');
    }
  };

  // ---------- 3. Email Transaction Alert Tester & Alert-vs-Statement Dedup Stats ----------
  window.openAlertTesterModal = async function () {
    let m = document.getElementById('alert-tester-modal');
    if (!m) {
      m = document.createElement('div'); m.id = 'alert-tester-modal'; m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:96%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Instant Email Alert Parser &amp; Dedup Stats</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('alert-tester-modal').classList.remove('open')">&times;</button></div>
      <div id="alert-dedup-stats" style="margin-bottom:0.65rem;"></div>
      <div style="font-size:0.75rem;color:var(--text-muted);margin-bottom:0.5rem;">Statements check <code>reference_no</code> (and ±2d exact amount) against existing <code>Alert:</code> logs so only missed transactions are imported.</div>
      <input id="al-subj" class="form-control" placeholder="Subject (e.g. HDFC Bank Alert: Rs. 450.00 debited)" style="margin-bottom:0.4rem;">
      <textarea id="al-body" class="form-control" rows="4" placeholder="Paste bank/card/UPI alert email text (with UTR/Ref No)..." style="margin-bottom:0.45rem;"></textarea>
      <button type="button" class="btn btn-primary" style="padding:0.28rem 0.65rem;font-size:0.76rem;" onclick="runAlertTestParseUI()">Test Parse &amp; Check Ref</button>
      <div id="al-test-out" style="margin-top:0.55rem;font-size:0.78rem;"></div>
    </div>`;
    m.classList.add('open');
    try {
      const sr = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_alert_vs_statement_stats'), { credentials: 'same-origin' });
      const sj = await sr.json();
      const sm = sj.message || {};
      const stEl = document.getElementById('alert-dedup-stats');
      if (stEl && sr.ok && !sj.exc && sm.ok) {
        stEl.innerHTML = `<div class="aging-strip" style="margin-bottom:0;"><div class="aging-tile"><span>Alert Rows Captured</span><strong>${sm.alert_rows}</strong></div><div class="aging-tile"><span>Stmt Rows Deduped by Alerts</span><strong style="color:var(--success-text);">${sm.stmt_deduped_by_alert}</strong></div></div>`;
      }
    } catch (_) {}
  };

  window.runAlertTestParseUI = async function () {
    const subj = (document.getElementById('al-subj') || {}).value || '';
    const body = (document.getElementById('al-body') || {}).value || '';
    const out = document.getElementById('al-test-out');
    if (!out) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.preview_tx_alert_parse'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ subject: subj, body }),
      });
      const j = await r.json();
      const m = j.message || {};
      if (!r.ok || j.exc || !m.ok) { out.innerHTML = `<span style="color:var(--warning-text);">${esc(m.message || 'Not recognized as alert.')}</span>`; return; }
      const p = m.parsed || {};
      out.innerHTML = `<div style="padding:0.5rem 0.65rem;border:1px solid var(--border-color);border-radius:7px;background:var(--bg-soft);">
      <strong>${esc(p.tx_type)}</strong> · <strong>${esc(inr(p.amount))}</strong> · ${esc(p.tx_date)}<br>
      Narration: ${esc(p.narration)}<br>
      Ref No: <code>${esc(p.reference_no || 'none')}</code> ${m.ref_exists_in_logs ? '<span class="tx-badge status-pill-warning">Already in logs</span>' : '<span class="tx-badge status-pill-ok">New ref</span>'}
    </div>`;
    } catch (_) {
      out.innerHTML = '<span style="color:var(--danger-text);">Network error testing alert parser.</span>';
    }
  };

  // ---------- 4. 1-Click "On Behalf of Owner" Family Due Booking ----------
  window.openOnBehalfDueModal = function (ownerCompany, amount, desc) {
    let m = document.getElementById('on-behalf-modal');
    if (!m) {
      m = document.createElement('div'); m.id = 'on-behalf-modal'; m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      document.body.appendChild(m);
    }
    m.innerHTML = `<div class="modal-dialog" style="max-width:420px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Book Inter-Company Family Due</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('on-behalf-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="submitOnBehalfDueForm(event)">
        <div class="form-field"><label>Owner Company</label><input id="ob-owner" class="form-control" required value="${esc(ownerCompany || '')}" placeholder="e.g. Farida Begum"></div>
        <div class="form-field"><label>Type</label><select id="ob-type" class="form-control"><option>Expense Paid on Behalf</option><option>Settlement Received</option><option>Advance Given</option><option>Refund on Behalf</option></select></div>
        <div class="form-field"><label>Amount (&#8377;)</label><input id="ob-amt" type="number" step="0.01" min="0.01" class="form-control" required value="${amount || ''}"></div>
        <div class="form-field"><label>Description</label><input id="ob-desc" class="form-control" required value="${esc(desc || '')}"></div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.8rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('on-behalf-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Book Paired Entry</button>
        </div>
      </form>
    </div>`;
    m.classList.add('open');
  };

  window.submitOnBehalfDueForm = async function (ev) {
    ev.preventDefault();
    const submitBtn = ev.target && ev.target.querySelector ? ev.target.querySelector('button[type="submit"]') : null;
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.record_on_behalf_family_due'), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({
          owner_company: document.getElementById('ob-owner').value,
          transaction_type: document.getElementById('ob-type').value,
          amount: document.getElementById('ob-amt').value,
          description: document.getElementById('ob-desc').value,
        }),
      });
      const j = await r.json();
      const m = j.message || {};
      if (r.ok && !j.exc && m.ok) {
        document.getElementById('on-behalf-modal').classList.remove('open');
        toast(`Booked Family Transaction ${m.family_transaction}`, 'success');
      } else {
        let msg = 'Failed to book family due (check company mapping).';
        try {
          if (j._server_messages) {
            const parsed = JSON.parse(j._server_messages);
            const first = JSON.parse(parsed[0] || '{}');
            if (first.message) msg = first.message;
          }
        } catch (_) {}
        toast(msg, 'error');
      }
    } catch (_) {
      toast('Network error booking family due', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };
})();
