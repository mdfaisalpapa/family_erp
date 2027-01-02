/* Home-page Smart Advisory widget: prioritized, dismissible tax, portfolio, cash, CC, loan & bill alerts */
(function () {
  const _core = window.FamilyPortalCore || {};
  const esc = _core.esc || ((s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const escJs = _core.escJs || ((s) => esc(String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r/g, '\\r').replace(/\n/g, '\\n')));
  const inr = _core.inr || ((n) => '₹' + Math.round(Number(n || 0)).toLocaleString('en-IN'));
  const getCsrf = _core.getCsrf || (() => (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || '')));
  const toast = _core.toast || ((msg, type) => { if (typeof window.showToast === 'function') window.showToast(msg, type || 'info'); });
  const _apiUrl = _core.apiUrl || ((u) => {
    if (typeof window.apiUrl === 'function') return window.apiUrl(u);
    const isP = (typeof IS_ADMIN_PREVIEW !== 'undefined' && IS_ADMIN_PREVIEW) || Boolean(window.IS_ADMIN_PREVIEW);
    const c = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? PORTAL_COMPANY : (window.PORTAL_COMPANY || '');
    if (!isP || !c || /[?&]company=/.test(u)) return u;
    return u + (u.includes('?') ? '&' : '?') + 'company=' + encodeURIComponent(c);
  });

  let _advCache = null;
  let _advShowAll = false;
  const _advExpanded = new Set();

  function _sevStyle(sev) {
    if (sev === 'high') return 'border-left:3px solid #dc2626;background:rgba(220,38,38,0.04);';
    if (sev === 'warn') return 'border-left:3px solid #d97706;background:rgba(217,119,6,0.04);';
    return 'border-left:3px solid #2563eb;background:rgba(37,99,235,0.03);';
  }

  function _sevBadge(sev, cat) {
    const bg = sev === 'high'
      ? 'background:var(--danger-bg);color:var(--danger-text);'
      : (sev === 'warn'
        ? 'background:var(--warning-bg);color:var(--warning-text);'
        : 'background:rgba(37,99,235,0.14);color:var(--primary,#3b82f6);');
    return `<span class="acct-group-badge" style="${bg}font-size:0.65rem;padding:0.08rem 0.38rem;">${esc(cat)}</span>`;
  }

  function _metricCell(text, num) {
    if (text === null || text === undefined || text === '') return '';
    if (num === null || num === undefined || Number.isNaN(Number(num))) {
      return `<span>${esc(text)}</span>`;
    }
    const n = Number(num);
    const col = n >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
    return `<strong style="color:${col};">${esc(text)}</strong>`;
  }

  function _renderDetailsPanel(details) {
    if (!details || (!Array.isArray(details.rows) && !details.guide)) return '';
    const cols = details.columns || [];
    const rows = details.rows || [];
    const hasC2 = Boolean(cols[4]);
    const c2Low = (cols[2] || '').toLowerCase();
    const cFmt = c2Low.includes('day') ? 'days' : (c2Low === 'log' ? 'none' : 'inr');
    const tblHtml = rows.length ? `
      <div style="overflow-x:auto;">
        <table style="width:100%;font-size:0.74rem;border-collapse:collapse;margin-top:0.25rem;">
          <thead>
            <tr style="border-bottom:1px solid var(--border-color);color:var(--text-muted);">
              <th align="left" style="padding:0.28rem 0.35rem;font-weight:600;">${esc(cols[0] || 'Item')}</th>
              <th align="left" style="padding:0.28rem 0.35rem;font-weight:600;">${esc(cols[1] || 'Member')}</th>
              <th align="right" style="padding:0.28rem 0.35rem;font-weight:600;">${esc(cols[2] || 'Value')}</th>
              <th align="right" style="padding:0.28rem 0.35rem;font-weight:600;white-space:nowrap;">${esc(cols[3] || '')}</th>
              ${hasC2 ? `<th align="right" style="padding:0.28rem 0.35rem;font-weight:600;white-space:nowrap;">${esc(cols[4])}</th>` : ''}
            </tr>
          </thead>
          <tbody>
            ${rows.map((r) => `
              <tr style="border-bottom:1px solid var(--border-subtle,var(--border-color));">
                <td style="padding:0.3rem 0.38rem;color:var(--text-main);"><strong>${esc(r.name)}</strong></td>
                <td style="padding:0.3rem 0.38rem;color:var(--text-muted);white-space:nowrap;">${esc(r.holder || '—')}</td>
                <td align="right" style="padding:0.3rem 0.38rem;color:${Number(r.value) < 0 ? 'var(--danger-text)' : 'var(--text-main)'};font-variant-numeric:tabular-nums;white-space:nowrap;">${(r.value === null || r.value === undefined || cFmt === 'none') ? '—' : (cFmt === 'days' ? `${esc(r.value)}d` : esc(inr(r.value)))}</td>
                <td align="right" style="padding:0.3rem 0.38rem;font-variant-numeric:tabular-nums;white-space:nowrap;">${_metricCell(r.c1, r.c1_num)}</td>
                ${hasC2 ? `<td align="right" style="padding:0.3rem 0.38rem;font-variant-numeric:tabular-nums;white-space:nowrap;">${_metricCell(r.c2, r.c2_num)}</td>` : ''}
              </tr>`).join('')}
          </tbody>
          ${details.total_value !== null && details.total_value !== undefined ? `
            <tfoot>
              <tr>
                <td colspan="2" style="padding:0.34rem 0.38rem;font-size:0.71rem;color:var(--text-muted);">Total (${rows.length} item${rows.length === 1 ? '' : 's'})</td>
                <td align="right" style="padding:0.34rem 0.38rem;color:var(--text-main);font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap;">${esc(inr(details.total_value))}</td>
                <td colspan="${hasC2 ? 2 : 1}"></td>
              </tr>
            </tfoot>` : ''}
        </table>
      </div>` : '';
    const guideHtml = details.guide
      ? `<div style="margin-top:0.45rem;padding:0.45rem 0.6rem;border-radius:6px;background:var(--bg-soft);border:1px solid var(--border-subtle,var(--border-color));font-size:0.72rem;line-height:1.42;color:var(--text-muted);"><strong style="color:var(--text-main);">How to read this:</strong> ${esc(details.guide)}</div>`
      : '';
    const noteHtml = details.note
      ? `<div style="margin-top:0.38rem;padding:0.32rem 0.55rem;border-radius:6px;background:var(--warning-bg);font-size:0.7rem;color:var(--warning-text);line-height:1.38;">${esc(details.note)}</div>`
      : '';
    return `<div style="margin-top:0.5rem;padding:0.5rem 0.65rem;border:1px solid var(--border-color);border-radius:8px;background:var(--card-bg);">${tblHtml}${guideHtml}${noteHtml}</div>`;
  }

  function _renderAdvisories() {
    const homeEl = document.getElementById('home-smart-advisory-card');
    const pageEl = document.getElementById('advisory-page-root');
    const navBadge = document.getElementById('nav-advisory-badge');
    if ((!homeEl && !pageEl) || !_advCache) return;
    const m = _advCache;
    const items = m.items || [];
    const canW = Boolean(m.can_write);
    const regime = m.tax_regime || 'New';
    const highCnt = items.filter((c) => c.severity === 'high').length;
    const warnCnt = items.filter((c) => c.severity === 'warn').length;

    if (navBadge) {
      if (items.length > 0) {
        navBadge.textContent = String(items.length);
        navBadge.style.display = 'inline-block';
        navBadge.style.background = highCnt > 0 ? '#ef4444' : (warnCnt > 0 ? '#f59e0b' : '#3b82f6');
      } else {
        navBadge.style.display = 'none';
      }
    }

    // Compact 1-line summary bar on Home (moves full advisory feed to dedicated Advisory tab)
    if (homeEl) {
      if (!items.length && !m.dismissed_count) {
        homeEl.style.display = 'none';
      } else {
        homeEl.style.display = 'block';
        homeEl.style.padding = '0.52rem 0.8rem';
        const parts = [];
        if (highCnt) parts.push(`<span style="color:#b91c1c;font-weight:700;">${highCnt} urgent</span>`);
        if (warnCnt) parts.push(`<span style="color:#b45309;font-weight:600;">${warnCnt} review</span>`);
        const infoCnt = items.length - highCnt - warnCnt;
        if (infoCnt > 0) parts.push(`<span style="color:var(--text-muted);">${infoCnt} info</span>`);
        homeEl.innerHTML = `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:0.6rem;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;font-size:0.79rem;">
              <strong style="color:var(--text-main);">Smart Advisory</strong>
              <span class="acct-group-badge" style="font-size:0.65rem;">${esc(m.fy || '')}</span>
              <span style="color:var(--text-muted);">${items.length ? parts.join(' &middot; ') : 'All caught up'}</span>
            </div>
            <div style="display:flex;align-items:center;gap:0.4rem;flex-shrink:0;">
              ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.16rem 0.5rem;font-size:0.71rem;" onclick="openZakaathCalculatorModal()">Zakaath</button>` : ''}
              <button type="button" class="btn btn-primary" style="padding:0.16rem 0.58rem;font-size:0.71rem;" onclick="showTab('advisory')">Open Advisory &rarr;</button>
            </div>
          </div>`;
      }
    }

    // Full Advisory & Insights page inside #tab-advisory
    if (pageEl) {
      const rowsHtml = items.map((c) => {
        const hasDetails = Boolean(c.details && ((c.details.rows && c.details.rows.length) || c.details.guide));
        const isOpen = hasDetails && _advExpanded.has(c.id);
        const detCnt = (c.details && c.details.rows && c.details.rows.length) || 0;
        return `
        <div style="padding:0.68rem 0.85rem;border:1px solid var(--border-color);border-radius:8px;${_sevStyle(c.severity)}">
          <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:0.65rem;flex-wrap:wrap;">
            <div style="min-width:220px;flex:1 1 260px;">
              <div style="display:flex;align-items:center;gap:0.38rem;flex-wrap:wrap;margin-bottom:0.2rem;">
                ${_sevBadge(c.severity, c.category)}
                <strong style="font-size:0.84rem;color:var(--text-main);">${esc(c.title)}</strong>
                ${c.disclaimer ? '<span style="font-size:0.63rem;padding:0.06rem 0.34rem;border-radius:4px;border:1px solid var(--border-color);color:var(--text-muted);white-space:nowrap;">Verify with CA</span>' : ''}
              </div>
              <div style="font-size:0.76rem;color:var(--text-muted);line-height:1.45;">${esc(c.message)}</div>
            </div>
            <div style="display:flex;align-items:center;gap:0.3rem;flex-shrink:0;flex-wrap:wrap;justify-content:flex-end;">
              ${hasDetails ? `<button type="button" class="btn btn-outline" style="padding:0.18rem 0.5rem;font-size:0.71rem;white-space:nowrap;" onclick="toggleAdvisoryDetailsUI('${escJs(c.id)}')">${isOpen ? 'Hide details &#9652;' : `View details${detCnt ? ` (${detCnt})` : ''} &#9662;`}</button>` : ''}
              ${c.tab && String(c.id || '').startsWith('zakaath_advisor_')
                ? `<button type="button" class="btn btn-outline" style="padding:0.18rem 0.5rem;font-size:0.71rem;white-space:nowrap;" onclick="openZakaathCalculatorModal()">Calculator &rarr;</button>`
                : (c.tab ? `<button type="button" class="btn btn-outline" style="padding:0.18rem 0.5rem;font-size:0.71rem;white-space:nowrap;" onclick="jumpAdvisoryTarget('${escJs(c.tab)}','${escJs(c.subtab || '')}')">${esc(c.action_label || 'Open')} &rarr;</button>` : '')}
              ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.18rem 0.42rem;font-size:0.7rem;color:var(--text-muted);" title="Snooze for 30 days" onclick="dismissHomeAdvisoryUI('${escJs(c.id)}')">&times;</button>` : ''}
            </div>
          </div>
          ${isOpen ? _renderDetailsPanel(c.details) : ''}
        </div>`;
      }).join('');

      pageEl.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:0.6rem;flex-wrap:wrap;margin-bottom:0.75rem;">
          <div style="display:flex;align-items:center;gap:0.48rem;flex-wrap:wrap;">
            <h2 class="panel-title" style="margin:0;font-size:1.02rem;">Insights &amp; Advisory</h2>
            <span class="acct-group-badge" style="font-size:0.68rem;">${esc(m.fy || '')}</span>
            ${items.length ? `<span style="font-size:0.74rem;color:var(--text-muted);">${items.length} tip${items.length === 1 ? '' : 's'}</span>` : ''}
          </div>
          <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
            ${canW ? `<div class="pill-group" title="Tax regime for advisory checks">
              <button type="button" class="pill-btn${regime === 'New' ? ' active' : ''}" style="padding:0.16rem 0.52rem;font-size:0.7rem;" onclick="switchAdvisoryRegimeUI('New')">New Regime</button>
              <button type="button" class="pill-btn${regime === 'Old' ? ' active' : ''}" style="padding:0.16rem 0.52rem;font-size:0.7rem;" onclick="switchAdvisoryRegimeUI('Old')">Old Regime</button>
            </div>` : ''}
            ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.18rem 0.52rem;font-size:0.71rem;" title="Open interactive Zakaath Calculator" onclick="openZakaathCalculatorModal()">Zakaath Calculator</button>` : ''}
            ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.18rem 0.52rem;font-size:0.71rem;" title="Configure advisory thresholds" onclick="openAdvisorySettingsModal()">Thresholds</button>` : ''}
            ${m.dismissed_count > 0 && canW ? `<button type="button" class="acct-link-btn" style="font-size:0.72rem;color:var(--text-muted);" onclick="restoreHomeAdvisoriesUI()">Reset (${m.dismissed_count})</button>` : ''}
          </div>
        </div>
        <div style="display:grid;gap:0.55rem;">${rowsHtml || '<div style="font-size:0.78rem;color:var(--text-muted);padding:0.5rem 0;">All advisories snoozed. Click Reset to view them again.</div>'}</div>`;
    }
  }

  window.toggleAdvisoryDetailsUI = function (id) {
    if (_advExpanded.has(id)) _advExpanded.delete(id);
    else _advExpanded.add(id);
    _renderAdvisories();
  };

  window.loadHomeAdvisories = async function () {
    const el = document.getElementById('home-smart-advisory-card');
    if (!el) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_home_advisories'), { credentials: 'same-origin' });
      const j = await r.json();
      if (!r.ok || j.exc || !j.message || !j.message.ok) return;
      _advCache = j.message;
      _renderAdvisories();
    } catch (_) {}
  };

  window.toggleAdvisoryShowAll = function () {
    _advShowAll = !_advShowAll;
    _renderAdvisories();
  };

  window.jumpAdvisoryTarget = function (tab, subtab) {
    if (tab && typeof window.showTab === 'function') window.showTab(tab);
    if (subtab) {
      setTimeout(() => {
        const escAttr = (window.CSS && CSS.escape) ? CSS.escape(subtab) : String(subtab).replace(/["\\]/g, '\\$&');
        const pill = document.querySelector(`.sub-pill[data-subtab="${escAttr}"]`);
        if (typeof window.showSubTab === 'function') window.showSubTab(tab, subtab, pill);
      }, 50);
    }
  };

  window.dismissHomeAdvisoryUI = async function (id) {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.dismiss_home_advisory'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ advisory_id: id, days: 30 }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Snoozed for 30 days', 'info'); loadHomeAdvisories(); }
    } catch (_) {}
  };

  window.restoreHomeAdvisoriesUI = async function () {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.restore_home_advisories'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Restored all advisories', 'success'); loadHomeAdvisories(); }
    } catch (_) {}
  };

  window.switchAdvisoryRegimeUI = async function (regime) {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.set_advisory_tax_regime'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ regime }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast(`Switched to ${regime} Regime`, 'info'); loadHomeAdvisories(); }
    } catch (_) {}
  };

  window.openAdvisorySettingsModal = async function () {
    let s = null;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_advisory_settings'), { credentials: 'same-origin' });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) {
        s = j.message.settings || {};
      }
    } catch (_) {}
    if (!s) {
      toast('Could not load advisory settings — please retry.', 'error');
      return;
    }
    let modal = document.getElementById('advisory-settings-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'advisory-settings-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    modal.innerHTML = `<div class="modal-dialog" style="max-width:440px;width:94%;">
      <div class="modal-header"><h3>Smart Advisory Thresholds</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('advisory-settings-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="saveAdvisorySettingsUI(event)" style="display:grid;gap:0.55rem;">
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:0.45rem;">
          <div class="form-field"><label>Cash Min (mo)</label><input id="adv-op-min" type="number" step="0.5" min="0.5" class="form-control" value="${esc(s.op_min_months ?? 1)}"></div>
          <div class="form-field"><label>Target (mo)</label><input id="adv-op-tgt" type="number" step="0.5" min="0.5" class="form-control" value="${esc(s.op_target_months ?? 2)}"></div>
          <div class="form-field"><label>Max (mo)</label><input id="adv-op-max" type="number" step="0.5" min="1" class="form-control" value="${esc(s.op_max_months ?? 2.5)}"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.45rem;">
          <div class="form-field"><label>Emergency Target (mo)</label><input id="adv-em" type="number" step="0.5" min="1" class="form-control" value="${esc(s.emergency_months ?? 6)}"></div>
          <div class="form-field"><label>Drawdown Alert (%)</label><input id="adv-dd" type="number" step="1" min="10" max="80" class="form-control" value="${esc(s.drawdown_pct ?? 25)}"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:0.45rem;">
          <div class="form-field"><label>Lag 1Y (%)</label><input id="adv-l1" type="number" step="0.5" min="1" class="form-control" value="${esc(s.lag_1y_pct ?? 5)}"></div>
          <div class="form-field"><label>Lag 3Y (%)</label><input id="adv-l3" type="number" step="0.5" min="0.5" class="form-control" value="${esc(s.lag_3y_pct ?? 3)}"></div>
          <div class="form-field"><label>Run-Up 1Y (%)</label><input id="adv-ru" type="number" step="5" min="25" class="form-control" value="${esc(s.runup_1y_pct ?? 80)}"></div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.35rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('advisory-settings-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save</button>
        </div>
      </form>
    </div>`;
    modal.classList.add('open');
  };

  window.saveAdvisorySettingsUI = async function (ev) {
    ev.preventDefault();
    const payload = {
      op_min_months: document.getElementById('adv-op-min').value,
      op_target_months: document.getElementById('adv-op-tgt').value,
      op_max_months: document.getElementById('adv-op-max').value,
      emergency_months: document.getElementById('adv-em').value,
      drawdown_pct: document.getElementById('adv-dd').value,
      lag_1y_pct: document.getElementById('adv-l1').value,
      lag_3y_pct: document.getElementById('adv-l3').value,
      runup_1y_pct: document.getElementById('adv-ru').value,
    };
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_advisory_settings'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ settings_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) {
        document.getElementById('advisory-settings-modal').classList.remove('open');
        toast('Advisory thresholds saved', 'success');
        loadHomeAdvisories();
      } else {
        toast('Failed to save thresholds', 'error');
      }
    } catch (_) {
      toast('Network error saving thresholds', 'error');
    }
  };

  function _fmtZkInr(v) {
    const n = Number(v || 0);
    return '₹' + Math.round(n).toLocaleString('en-IN');
  }

  function _renderZakaathSummaryHtml(s) {
    if (!s || !s.by_person) return '';
    const rows = Object.entries(s.by_person).map(([owner, b]) => `
      <tr>
        <td style="padding:0.32rem 0.45rem;font-weight:600;">${esc(owner)}</td>
        <td style="padding:0.32rem 0.45rem;text-align:right;font-variant-numeric:tabular-nums;">${_fmtZkInr(b.net_zakatable)}</td>
        <td style="padding:0.32rem 0.45rem;text-align:center;font-size:0.7rem;">${b.meets_nisab ? '<span style="color:#059669;font-weight:600;">Above Nisab</span>' : '<span style="color:var(--text-muted);">Below</span>'}</td>
        <td style="padding:0.32rem 0.45rem;text-align:right;font-weight:700;font-variant-numeric:tabular-nums;">${_fmtZkInr(b.zakaath_due)}</td>
      </tr>`).join('');
    return `
      <div style="border:1px solid var(--border-color);border-radius:8px;overflow:hidden;margin-bottom:0.65rem;">
        <table style="width:100%;border-collapse:collapse;font-size:0.76rem;">
          <thead>
            <tr style="background:var(--bg-subtle, rgba(0,0,0,0.03));text-align:left;color:var(--text-muted);">
              <th style="padding:0.32rem 0.45rem;">Person</th>
              <th style="padding:0.32rem 0.45rem;text-align:right;">Net Zakatable</th>
              <th style="padding:0.32rem 0.45rem;text-align:center;">Status</th>
              <th style="padding:0.32rem 0.45rem;text-align:right;">Zakaath @ 2.5%</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
          <tfoot>
            <tr style="border-top:1px solid var(--border-color);background:var(--bg-subtle, rgba(0,0,0,0.02));font-weight:700;">
              <td style="padding:0.35rem 0.45rem;">Total (${esc(s.fy || '')})</td>
              <td style="padding:0.35rem 0.45rem;text-align:right;">${_fmtZkInr(s.net_zakatable)}</td>
              <td style="padding:0.35rem 0.45rem;text-align:center;font-size:0.69rem;color:var(--text-muted);">Nisab ${_fmtZkInr(s.nisab_value)}</td>
              <td style="padding:0.35rem 0.45rem;text-align:right;color:var(--primary);">${_fmtZkInr(s.zakaath_due)}</td>
            </tr>
          </tfoot>
        </table>
        <div style="padding:0.34rem 0.5rem;font-size:0.72rem;color:var(--text-muted);display:flex;justify-content:space-between;flex-wrap:wrap;gap:0.3rem;border-top:1px solid var(--border-color);">
          <span>Paid in ${esc(s.fy || '')}: <strong>${_fmtZkInr(s.paid_fy)}</strong></span>
          <span>Remaining Due: <strong style="color:${s.remaining_due > 0 ? '#b45309' : '#059669'};">${_fmtZkInr(s.remaining_due)}</strong></span>
        </div>
      </div>`;
  }

  let _zkProfileCache = null;
  let _zkJewelDraft = [];
  let _zkAccountOwnerDraft = {};

  function _renderZkAccountRows(accountRows) {
    if (!accountRows || !accountRows.length) return '<div style="font-size:0.72rem;color:var(--text-muted);">No active bank, cash, wallet, or gold accounts found.</div>';
    return accountRows.map((ar) => {
      const curOwner = _zkAccountOwnerDraft[ar.account] !== undefined ? _zkAccountOwnerDraft[ar.account] : (ar.owner || '');
      const shortName = String(ar.account || '').replace(/\s*-\s*[A-Z0-9]+$/, '');
      return `
        <div style="display:grid;grid-template-columns:1fr 86px 108px;gap:0.35rem;align-items:center;font-size:0.73rem;">
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-main);" title="${esc(ar.account)}">${esc(shortName)}</span>
          <span style="text-align:right;font-variant-numeric:tabular-nums;color:var(--text-muted);">${_fmtZkInr(ar.balance)}</span>
          <input type="text" class="form-control" style="font-size:0.72rem;padding:0.18rem 0.36rem;" list="zk-owners-list" value="${esc(curOwner)}" data-zk-acc="${esc(ar.account)}" oninput="window._zkUpdateAccOwner(this.dataset.zkAcc,this.value)">
        </div>`;
    }).join('');
  }

  window._zkUpdateAccOwner = function (acc, val) {
    if (!acc) return;
    _zkAccountOwnerDraft[acc] = String(val || '').trim();
  };

  function _renderZkJewelRows(knownOwners) {
    const opts = (knownOwners && knownOwners.length ? knownOwners : ['Primary']).slice();
    return _zkJewelDraft.map((item, idx) => `
      <div style="display:grid;grid-template-columns:1fr 90px 72px auto;gap:0.35rem;align-items:center;">
        <input type="text" class="form-control" style="font-size:0.75rem;padding:0.25rem 0.4rem;" placeholder="Owner" list="zk-owners-list" value="${esc(item.owner || opts[0])}" oninput="window._zkUpdateJewel(${idx},'owner',this.value)">
        <input type="number" step="1" min="0" class="form-control" style="font-size:0.75rem;padding:0.25rem 0.4rem;" placeholder="Grams" value="${esc(item.weight_grams ?? 0)}" oninput="window._zkUpdateJewel(${idx},'weight_grams',this.value)">
        <input type="number" step="1" min="1" max="24" class="form-control" style="font-size:0.75rem;padding:0.25rem 0.4rem;" placeholder="Karat" value="${esc(item.purity_karat ?? 22)}" oninput="window._zkUpdateJewel(${idx},'purity_karat',this.value)">
        <button type="button" class="btn btn-outline" style="padding:0.18rem 0.42rem;font-size:0.72rem;" title="Remove row" onclick="window._zkRemoveJewel(${idx})">&times;</button>
      </div>`).join('');
  }

  window._zkUpdateJewel = function (idx, field, val) {
    if (!_zkJewelDraft[idx]) return;
    _zkJewelDraft[idx][field] = (field === 'owner') ? val : Number(val || 0);
  };
  window._zkRemoveJewel = function (idx) {
    _zkJewelDraft.splice(idx, 1);
    const wrap = document.getElementById('zk-jewel-rows');
    if (wrap) wrap.innerHTML = _renderZkJewelRows((window._zkKnownOwners || []));
  };
  window._zkAddJewel = function () {
    const owners = window._zkKnownOwners || ['Primary'];
    _zkJewelDraft.push({ id: 'jewel-' + Date.now(), owner: owners[0], description: 'Gold jewellery', weight_grams: 0, purity_karat: 22, use_type: 'stored' });
    const wrap = document.getElementById('zk-jewel-rows');
    if (wrap) wrap.innerHTML = _renderZkJewelRows(owners);
  };

  window.openZakaathCalculatorModal = async function () {
    let data = null;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_zakaath_profile'), { credentials: 'same-origin' });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) {
        data = j.message;
      }
    } catch (_) {}
    if (!data || !data.summary) {
      toast('Could not load Zakaath calculator — please retry.', 'error');
      return;
    }
    const s = data.summary;
    const p = s.profile || {};
    _zkProfileCache = p;
    const knownOwners = Array.isArray(s.known_owners) && s.known_owners.length ? s.known_owners : [s.primary_owner || 'Primary'];
    window._zkKnownOwners = knownOwners;
    _zkJewelDraft = Array.isArray(p.jewellery_items)
      ? p.jewellery_items.map((x) => Object.assign({}, x))
      : [];
    const accRows = Array.isArray(s.account_rows) ? s.account_rows : [];
    _zkAccountOwnerDraft = Object.assign({}, p.account_owner_map || {});
    accRows.forEach((ar) => {
      if (_zkAccountOwnerDraft[ar.account] === undefined) {
        _zkAccountOwnerDraft[ar.account] = ar.owner || (s.primary_owner || 'Primary');
      }
    });
    const ownerDatalist = knownOwners.map((o) => `<option value="${esc(o)}"></option>`).join('');
    const noteLine = Number(p.mehr_tolas || 0) > 0 || p.mehr_settlement_note
      ? `Deferred obligation / Mehr (${esc(p.mehr_tolas || 0)} tolas): ${esc(p.mehr_settlement_note || '')}. `
      : '';

    const jewelAccs = Array.isArray(s.jewellery_accounts) ? s.jewellery_accounts : [];
    const jewelAccHtml = jewelAccs.length
      ? `<div style="border:1px solid var(--border-color);border-radius:8px;padding:0.45rem 0.6rem;">
          <div style="font-size:0.74rem;font-weight:600;color:var(--text-main);margin-bottom:0.3rem;">Jewellery Accounts (Auto-synced to Zakaath)</div>
          <div style="display:grid;gap:0.28rem;">${jewelAccs.map((ja) => {
            const label = String(ja.account || '').replace(/\s*-\s*FH$/i, '');
            const diff = Math.round(Number(ja.live_value || 0) - Number(ja.book_value || 0));
            const metalTxt = esc(ja.metal || 'Gold');
            const dedTxt = Number(ja.selling_deduction_pct || 0) > 0 ? ` · -${esc(ja.selling_deduction_pct)}% selling ded.` : '';
            const purityTxt = (ja.metal === 'Silver' && Number(ja.purity_karat) > 24) ? `${esc(ja.purity_karat)}` : `${esc(ja.purity_karat)}K`;
            return `<div style="display:flex;align-items:center;justify-content:space-between;gap:0.45rem;font-size:0.74rem;padding:0.2rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));">
              <div>
                <strong>${esc(label)}</strong> <span style="color:var(--text-muted);">· ${esc(ja.owner)} · ${metalTxt} ${purityTxt}${dedTxt}</span>
                <div style="font-size:0.69rem;color:var(--text-muted);">${esc(ja.zakatable_grams)}g zakatable / ${esc(ja.total_grams)}g total (${esc(ja.exempt_grams)}g exempt) · Net Live ${esc(inr(ja.live_value))}${Math.abs(diff) > 100 ? ` (Book ${esc(inr(ja.book_value))})` : ''}</div>
              </div>
              <div style="display:flex;align-items:center;gap:0.4rem;">
                <strong style="font-variant-numeric:tabular-nums;">${esc(inr(ja.zakatable_value))}</strong>
                <button type="button" class="btn btn-outline" style="padding:0.12rem 0.42rem;font-size:0.68rem;" onclick="window.openJewelleryTxModal('${escJs(ja.account)}')">+ Buy/Sell</button>
                <button type="button" class="btn btn-outline" style="padding:0.12rem 0.42rem;font-size:0.68rem;" onclick="window.openEditAccountModal('${escJs(ja.account)}')">Edit</button>
              </div>
            </div>`;
          }).join('')}</div>
        </div>`
      : '';
    let modal = document.getElementById('zakaath-calc-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'zakaath-calc-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    modal.innerHTML = `<div class="modal-dialog" style="max-width:580px;width:95%;">
      <datalist id="zk-owners-list">${ownerDatalist}</datalist>
      <div class="modal-header">
        <h3 style="margin:0;">Zakaath Calculator (${esc(s.fy || '')})</h3>
        <button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('zakaath-calc-modal').classList.remove('open')">&times;</button>
      </div>
      <div id="zk-summary-wrap">${_renderZakaathSummaryHtml(s)}</div>
      <form onsubmit="saveZakaathCalculatorUI(event)" style="display:grid;gap:0.6rem;">
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:0.45rem;">
          <div class="form-field"><label style="display:flex;align-items:center;justify-content:space-between;"><span>24K Gold (₹/g)</span><button type="button" class="btn btn-outline" style="padding:0.04rem 0.35rem;font-size:0.62rem;" onclick="window._zkFetchLiveRates()">Live</button></label><input id="zk-gold-rate" type="number" step="10" min="100" class="form-control" value="${esc(p.gold_rate_24k ?? 10000)}"></div>
          <div class="form-field"><label>Nisab (g 24K)</label><input id="zk-nisab-g" type="number" step="0.01" min="1" class="form-control" value="${esc(p.nisab_gold_grams ?? 87.48)}"></div>
          <div class="form-field"><label>Equity Zakatable (%)</label><input id="zk-eq-pct" type="number" step="1" min="0" max="100" class="form-control" value="${esc(p.equity_zakatable_pct ?? 100)}"></div>
        </div>
        ${jewelAccHtml}
        <details${jewelAccs.length ? '' : ' open'} style="border:1px solid var(--border-color);border-radius:8px;padding:0.42rem 0.6rem;">
          <summary style="font-size:0.74rem;font-weight:600;color:var(--text-main);cursor:pointer;">${jewelAccs.length ? 'Manual Jewellery Memo Items (optional fallback)' : 'Jewellery Memo Items (Owner · Grams · Karat)'}</summary>
          <div style="display:flex;align-items:center;justify-content:flex-end;margin:0.35rem 0 0.25rem;">
            <button type="button" class="btn btn-outline" style="padding:0.12rem 0.45rem;font-size:0.69rem;" onclick="window._zkAddJewel()">+ Add</button>
          </div>
          <div id="zk-jewel-rows" style="display:grid;gap:0.35rem;">${_renderZkJewelRows(knownOwners)}</div>
        </details>
        <details style="border:1px solid var(--border-color);border-radius:8px;padding:0.42rem 0.6rem;">
          <summary style="font-size:0.74rem;font-weight:600;color:var(--text-main);cursor:pointer;">Account &rarr; Owner Mapping (${accRows.length} accounts)</summary>
          <div style="display:grid;gap:0.32rem;max-height:190px;overflow-y:auto;margin-top:0.45rem;padding-right:0.2rem;">${_renderZkAccountRows(accRows)}</div>
        </details>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.35rem;font-size:0.78rem;padding:0.15rem 0;">
          <label style="display:flex;align-items:center;gap:0.35rem;cursor:pointer;"><input id="zk-inc-jewel" type="checkbox"${p.include_personal_jewellery ? ' checked' : ''}> Include jewellery items</label>
          <label style="display:flex;align-items:center;gap:0.35rem;cursor:pointer;"><input id="zk-inc-recv" type="checkbox"${p.include_receivables ? ' checked' : ''}> Include family receivables</label>
          <label style="display:flex;align-items:center;gap:0.35rem;cursor:pointer;"><input id="zk-inc-pf" type="checkbox"${p.include_pf ? ' checked' : ''}> Include Provident Fund</label>
          <label style="display:flex;align-items:center;gap:0.35rem;cursor:pointer;"><input id="zk-ded-lt" type="checkbox"${p.deduct_long_term_debt ? ' checked' : ''}> Deduct long-term loans</label>
        </div>
        <div style="font-size:0.69rem;color:var(--text-muted);line-height:1.35;">
          Members (${esc(knownOwners.join(', '))}) are detected automatically from your company, holdings &amp; jewellery. Let-out/residential properties are exempt on asset value (only accumulated rental cash counts). ${noteLine}Confirm final ruling with your scholar.
        </div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.2rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('zakaath-calc-modal').classList.remove('open')">Close</button>
          <button type="submit" class="btn btn-primary">Save &amp; Recalculate</button>
        </div>
      </form>
    </div>`;
    modal.classList.add('open');
  };

  window._zkFetchLiveRates = async function () {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.fetch_metal_market_rates?force=1'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (r.ok && m.ok && m.gold_24k) {
        const inp = document.getElementById('zk-gold-rate');
        if (inp) inp.value = Math.round(Number(m.gold_24k));
        toast(`Live rates: Gold 24K ₹${Math.round(m.gold_24k)}/g · Silver ₹${Math.round(m.silver_999 || 0)}/g (click Save & Recalculate)`, 'success');
      } else {
        toast('Could not fetch live metal rates', 'error');
      }
    } catch (_) {
      toast('Network error fetching live metal rates', 'error');
    }
  };

  window.saveZakaathCalculatorUI = async function (ev) {
    ev.preventDefault();
    const prev = _zkProfileCache || {};
    const cleanJewels = _zkJewelDraft.filter((x) => Number(x.weight_grams || 0) > 0);
    const cleanAccMap = {};
    Object.entries(_zkAccountOwnerDraft || {}).forEach(([k, v]) => {
      const val = String(v || '').trim();
      if (k && val) cleanAccMap[k] = val;
    });
    const payload = Object.assign({}, prev, {
      enabled: true,
      gold_rate_24k: Number(document.getElementById('zk-gold-rate').value || 10000),
      nisab_gold_grams: Number(document.getElementById('zk-nisab-g').value || 87.48),
      equity_zakatable_pct: Number(document.getElementById('zk-eq-pct').value || 100),
      include_personal_jewellery: document.getElementById('zk-inc-jewel').checked,
      include_receivables: document.getElementById('zk-inc-recv').checked,
      include_pf: document.getElementById('zk-inc-pf').checked,
      deduct_long_term_debt: document.getElementById('zk-ded-lt').checked,
      jewellery_items: cleanJewels,
      account_owner_map: cleanAccMap,
    });
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_zakaath_profile'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ profile_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) {
        _zkProfileCache = j.message.summary.profile;
        window._zkKnownOwners = j.message.summary.known_owners || window._zkKnownOwners;
        const wrap = document.getElementById('zk-summary-wrap');
        if (wrap) wrap.innerHTML = _renderZakaathSummaryHtml(j.message.summary);
        toast('Zakaath calculator updated', 'success');
        loadHomeAdvisories();
      } else {
        toast('Failed to save Zakaath settings', 'error');
      }
    } catch (_) {
      toast('Network error saving Zakaath settings', 'error');
    }
  };

  // ===== Household Members (people sharing THIS company ledger — distinct from Family Group inter-company entities) =====
  let _hmDraft = [];
  let _hmCanWrite = false;

  function _renderHouseholdMembersTab() {
    const root = document.getElementById('household-members-settings-root');
    if (!root) return;
    const rows = _hmDraft.map((m, idx) => `
      <div style="display:grid;grid-template-columns:1fr 120px 80px auto;gap:0.4rem;align-items:center;padding:0.35rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));">
        <input type="text" class="form-control" style="font-size:0.8rem;padding:0.28rem 0.45rem;" placeholder="Name (e.g. Faisal, Saba)" value="${esc(m.name || '')}" ${_hmCanWrite ? '' : 'disabled'} oninput="window._hmUpdate(${idx},'name',this.value)">
        <input type="text" class="form-control" style="font-size:0.8rem;padding:0.28rem 0.45rem;" placeholder="Relation" value="${esc(m.relation || '')}" ${_hmCanWrite ? '' : 'disabled'} oninput="window._hmUpdate(${idx},'relation',this.value)">
        <label style="display:flex;align-items:center;gap:0.25rem;font-size:0.74rem;cursor:pointer;white-space:nowrap;">
          <input type="radio" name="hm-primary" ${m.is_primary ? 'checked' : ''} ${_hmCanWrite ? '' : 'disabled'} onchange="window._hmSetPrimary(${idx})"> Primary
        </label>
        ${_hmCanWrite ? `<button type="button" class="btn btn-outline" style="padding:0.2rem 0.48rem;font-size:0.74rem;" title="Remove" onclick="window._hmRemove(${idx})">&times;</button>` : '<span></span>'}
      </div>`).join('');
    root.innerHTML = `
      <div class="panel-header" style="margin-bottom:0.5rem;">
        <h3 class="panel-title" style="margin:0;">Household Members</h3>
        ${_hmCanWrite ? `<button type="button" class="btn btn-outline" style="padding:0.2rem 0.55rem;font-size:0.74rem;" onclick="window._hmAdd()">+ Add Member</button>` : ''}
      </div>
      <div style="font-size:0.76rem;color:var(--text-muted);margin-bottom:0.65rem;line-height:1.42;">
        People living in or sharing <strong>this</strong> company ledger (used for <strong>Zakaath</strong>, <strong>Account &rarr; Owner Mapping</strong>, and jewellery). Separate from <strong>Family Group</strong>, which links independent companies via inter-company clearing accounts.
      </div>
      <div style="display:grid;gap:0.15rem;margin-bottom:0.75rem;">${rows || '<div style="font-size:0.78rem;color:var(--text-muted);">No members yet.</div>'}</div>
      ${_hmCanWrite ? `<div style="display:flex;justify-content:flex-end;gap:0.45rem;"><button type="button" class="btn btn-primary" style="padding:0.36rem 0.85rem;font-size:0.8rem;" onclick="window.saveHouseholdMembersUI()">Save Members</button></div>` : ''}`;
  }

  window._hmUpdate = function (idx, field, val) {
    if (_hmDraft[idx]) _hmDraft[idx][field] = val;
  };
  window._hmSetPrimary = function (idx) {
    _hmDraft.forEach((m, i) => { m.is_primary = (i === idx); });
  };
  window._hmRemove = function (idx) {
    if (_hmDraft.length <= 1) { toast('Keep at least one household member.', 'info'); return; }
    _hmDraft.splice(idx, 1);
    if (!_hmDraft.some((m) => m.is_primary)) _hmDraft[0].is_primary = true;
    _renderHouseholdMembersTab();
  };
  window._hmAdd = function () {
    _hmDraft.push({ id: 'hm-' + Date.now(), name: '', relation: '', is_primary: _hmDraft.length === 0 });
    _renderHouseholdMembersTab();
  };

  window.loadHouseholdMembersTab = async function () {
    const root = document.getElementById('household-members-settings-root');
    if (!root) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_household_members'), { credentials: 'same-origin' });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) {
        _hmDraft = (j.message.members || []).map((m) => Object.assign({}, m));
        _hmCanWrite = Boolean(j.message.can_write);
        _renderHouseholdMembersTab();
      }
    } catch (_) {}
  };

  window.saveHouseholdMembersUI = async function () {
    const clean = _hmDraft.filter((m) => String(m.name || '').trim());
    if (!clean.length) { toast('Enter at least one member name.', 'error'); return; }
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_household_members'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ members_json: JSON.stringify(clean) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) {
        _hmDraft = j.message.members || clean;
        _renderHouseholdMembersTab();
        toast('Household members saved', 'success');
        if (typeof window.loadHomeAdvisories === 'function') window.loadHomeAdvisories();
      } else {
        toast('Failed to save household members', 'error');
      }
    } catch (_) {
      toast('Network error saving household members', 'error');
    }
  };

  // ===== Edit Account Modal (Name, Parent Group, Type, Owner, Disabled) =====
  window.openEditAccountModal = async function (accountName) {
    if (!accountName) return;
    let meta = null;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_portal_account_meta?account=' + encodeURIComponent(accountName)), { credentials: 'same-origin' });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) meta = j.message;
    } catch (_) {}
    if (!meta || !meta.account) {
      toast('Could not load account details.', 'error');
      return;
    }
    const a = meta.account;
    const jm = meta.jewellery_meta || {};
    const isJewel = a.account_type === 'Jewellery' || Boolean(jm.is_jewellery);
    const parentOpts = (meta.parent_options || []).map((p) => `<option value="${esc(p.name)}"${p.name === a.parent_account ? ' selected' : ''}>${esc(p.account_name || p.name)}</option>`).join('');
    const typeOpts = (meta.account_types || ['']).map((t) => `<option value="${esc(t)}"${t === (a.account_type || '') ? ' selected' : ''}>${esc(t || '(None)')}</option>`).join('');
    const memberOpts = (meta.members || []).map((m) => `<option value="${esc(m.name)}"${m.name === meta.current_owner ? ' selected' : ''}>${esc(m.name)}${m.is_primary ? ' (Primary)' : ''}</option>`).join('');

    let modal = document.getElementById('edit-account-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'edit-account-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    modal.innerHTML = `<div class="modal-dialog" style="max-width:460px;width:95%;">
      <div class="modal-header">
        <h3 style="margin:0;">Edit Account</h3>
        <button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('edit-account-modal').classList.remove('open')">&times;</button>
      </div>
      <form onsubmit="window.saveEditAccountUI(event)" style="display:grid;gap:0.6rem;">
        <input type="hidden" id="ea-orig-name" value="${esc(a.name)}">
        <div class="form-field" style="margin:0;"><label>Account Name</label><input id="ea-name" type="text" class="form-control" required value="${esc(a.account_name || '')}"></div>
        <div class="form-field" style="margin:0;"><label>Parent Group (${esc(a.root_type)})</label><select id="ea-parent" class="form-control">${parentOpts}</select></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field" style="margin:0;"><label>Account Type</label><select id="ea-type" class="form-control" onchange="document.getElementById('ea-jewel-fields').style.display=this.value==='Jewellery'?'grid':'none'">${typeOpts}</select></div>
          <div class="form-field" style="margin:0;"><label>Owner (Member)</label><select id="ea-owner" class="form-control">${memberOpts}</select></div>
        </div>
        <div id="ea-jewel-fields" style="display:${isJewel ? 'grid' : 'none'};gap:0.45rem;padding:0.55rem;border:1px solid var(--border-color);border-radius:8px;">
          <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:0.45rem;">
            <div class="form-field" style="margin:0;"><label>Metal</label><select id="ea-j-metal" class="form-control"><option value="Gold"${(jm.metal || 'Gold') === 'Gold' ? ' selected' : ''}>Gold</option><option value="Silver"${jm.metal === 'Silver' ? ' selected' : ''}>Silver</option></select></div>
            <div class="form-field" style="margin:0;"><label>Total Grams</label><input id="ea-j-total" type="number" step="0.01" min="0" class="form-control" value="${esc(jm.total_grams ?? 0)}"></div>
            <div class="form-field" style="margin:0;"><label>Exempt Wear (g)</label><input id="ea-j-exempt" type="number" step="0.01" min="0" class="form-control" value="${esc(jm.exempt_grams ?? 0)}"></div>
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.45rem;">
            <div class="form-field" style="margin:0;"><label>Purity (Karat / 999)</label><input id="ea-j-karat" type="number" step="0.5" min="1" max="1000" class="form-control" value="${esc(jm.purity_karat ?? 22)}"></div>
            <div class="form-field" style="margin:0;"><label>Selling Ded. (%)</label><input id="ea-j-ded" type="number" step="0.5" min="0" max="50" class="form-control" value="${esc(jm.selling_deduction_pct ?? 0)}" placeholder="Wastage/melting"></div>
          </div>
          <div style="font-size:0.68rem;color:var(--text-muted);">Value is computed from weight, purity, live market rate &amp; selling expense % if sold.</div>
        </div>
        <label style="display:flex;align-items:center;gap:0.4rem;font-size:0.8rem;cursor:pointer;">
          <input id="ea-disabled" type="checkbox"${a.disabled ? ' checked' : ''}> Archive / Disable this account
        </label>
        <div style="font-size:0.7rem;color:var(--text-muted);">Renaming safely updates all linked GL entries. Root Type (${esc(a.root_type)}) cannot be changed.</div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:0.45rem;margin-top:0.2rem;flex-wrap:wrap;">
          ${isJewel ? `<button type="button" class="btn btn-outline" style="font-size:0.78rem;" onclick="window.openJewelleryTxModal('${escJs(a.name)}')">+ Record Buy / Sell</button>` : '<span></span>'}
          <div style="display:flex;gap:0.45rem;">
            <button type="button" class="btn btn-outline" onclick="document.getElementById('edit-account-modal').classList.remove('open')">Cancel</button>
            <button type="submit" class="btn btn-primary">Save Account</button>
          </div>
        </div>
        ${isJewel ? `<div id="ea-jewel-history" style="border-top:1px solid var(--border-color);padding-top:0.5rem;margin-top:0.2rem;font-size:0.74rem;color:var(--text-muted);">Loading jewellery transactions...</div>` : ''}
      </form>
    </div>`;
    modal.classList.add('open');
    if (isJewel) {
      window._loadJewelHistoryInModal(a.name);
    }
  };

  window.saveEditAccountUI = async function (ev) {
    ev.preventDefault();
    const payload = {
      account: document.getElementById('ea-orig-name').value,
      new_account_name: document.getElementById('ea-name').value.trim(),
      parent_account: document.getElementById('ea-parent').value,
      account_type: document.getElementById('ea-type').value,
      owner_member: document.getElementById('ea-owner').value,
      disabled: document.getElementById('ea-disabled').checked ? 1 : 0,
      jewel_metal: (document.getElementById('ea-j-metal') || {}).value || 'Gold',
      jewel_total_grams: Number((document.getElementById('ea-j-total') || {}).value || 0),
      jewel_exempt_grams: Number((document.getElementById('ea-j-exempt') || {}).value || 0),
      jewel_karat: Number((document.getElementById('ea-j-karat') || {}).value || 22),
      jewel_selling_deduction_pct: Number((document.getElementById('ea-j-ded') || {}).value || 0),
    };
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.update_portal_account'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify(payload),
      });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) {
        document.getElementById('edit-account-modal').classList.remove('open');
        toast('Account updated', 'success');
        if (typeof window.loadAccountsOverview === 'function') window.loadAccountsOverview();
        if (typeof window.loadHomeAdvisories === 'function') window.loadHomeAdvisories();
      } else {
        let msg = 'Could not update account';
        if (j._server_messages) {
          try { msg = String(JSON.parse(JSON.parse(j._server_messages)[0]).message || msg).replace(/<[^>]+>/g, ''); } catch (_) {}
        }
        toast(msg, 'error');
      }
    } catch (_) {
      toast('Network error updating account', 'error');
    }
  };

  // ===== Dedicated Jewellery Transaction Modal (Buy / Sell / Adjust by weight, purity & selling deduction %) =====
  let _jtxRates = { gold_24k: 10000, silver_999: 128 };
  window._jewelleryAccountSet = window._jewelleryAccountSet || new Set();

  window.refreshJewelleryAccountSet = async function () {
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_jewellery_accounts_list'), { credentials: 'same-origin' });
      const j = await r.json();
      if (r.ok && j.message && Array.isArray(j.message.accounts)) {
        window._jewelleryAccountSet = new Set(j.message.accounts);
      }
    } catch (_) {}
  };

  window._loadJewelHistoryInModal = async function (accountName) {
    const el = document.getElementById('ea-jewel-history');
    if (!el) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_jewellery_tx_history?account=' + encodeURIComponent(accountName)), { credentials: 'same-origin' });
      const j = await r.json();
      const rows = (r.ok && j.message && Array.isArray(j.message.transactions)) ? j.message.transactions : [];
      if (!rows.length) {
        el.innerHTML = '<div style="color:var(--text-muted);">No tracked jewellery entries yet.</div>';
        return;
      }
      el.innerHTML = `<div style="font-weight:600;color:var(--text-main);margin-bottom:0.25rem;">Jewellery Entries (${rows.length})</div>` +
        rows.slice(0, 8).map((tx) => {
          const sign = tx.action === 'sell' ? '-' : '+';
          const canEdit = tx.action !== 'opening';
          return `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.4rem;padding:0.2rem 0;border-bottom:1px solid var(--border-subtle,var(--border-color));">
            <div>
              <strong style="text-transform:uppercase;font-size:0.68rem;">${esc(tx.action)}</strong> · ${esc(tx.posting_date || '')} · <strong>${sign}${esc(tx.grams)}g</strong> ${esc(tx.metal)} (${esc(tx.purity_karat)}K)
              ${tx.note ? `<div style="font-size:0.68rem;color:var(--text-muted);">${esc(tx.note)}</div>` : ''}
            </div>
            ${canEdit ? `<button type="button" class="btn btn-outline" style="padding:0.1rem 0.38rem;font-size:0.68rem;" onclick="window.openJewelleryTxModal('${escJs(accountName)}', '${escJs(tx.action)}', '${escJs(tx.voucher_no)}')">Edit</button>` : '<span style="font-size:0.66rem;color:var(--text-muted);">Opening</span>'}
          </div>`;
        }).join('');
    } catch (_) {
      el.innerHTML = '';
    }
  };

  window._jtxRecalc = function () {
    const act = (document.getElementById('jtx-action') || {}).value || 'buy';
    const metal = (document.getElementById('jtx-metal') || {}).value || 'Gold';
    const wt = Math.max(0, Number((document.getElementById('jtx-grams') || {}).value || 0));
    const karat = Math.max(1, Number((document.getElementById('jtx-karat') || {}).value || (metal === 'Silver' ? 925 : 22)));
    const ded = Math.max(0, Math.min(50, Number((document.getElementById('jtx-ded') || {}).value || 0)));
    const purity = metal === 'Gold' ? (Math.min(24, karat) / 24) : (karat > 24 ? karat / 1000 : karat / 24);
    const rate = metal === 'Gold' ? Number(_jtxRates.gold_24k || 10000) : Number(_jtxRates.silver_999 || 128);
    const gross = wt * purity * rate;
    const net = gross * (1 - ded / 100);
    const preview = document.getElementById('jtx-preview');
    if (preview) {
      preview.innerHTML = act === 'sell'
        ? `Live metal: <strong>${esc(inr(Math.round(gross)))}</strong> · After -${esc(ded)}% ded.: <strong>${esc(inr(Math.round(net)))}</strong> (@ ₹${Math.round(rate)}/g)`
        : `Live metal value: <strong>${esc(inr(Math.round(gross)))}</strong> (@ ₹${Math.round(rate)}/g ${esc(metal === 'Gold' ? '24K' : '999')})`;
    }
    const cashWrap = document.getElementById('jtx-cash-wrap');
    const dedWrap = document.getElementById('jtx-ded-wrap');
    const splitWrap = document.getElementById('jtx-split-wrap');
    const cashLbl = document.getElementById('jtx-cash-label');
    if (cashWrap) cashWrap.style.display = act === 'adjust' ? 'none' : 'grid';
    if (dedWrap) dedWrap.style.display = act === 'sell' ? 'block' : 'none';
    if (splitWrap) splitWrap.style.display = act === 'buy' ? 'flex' : 'none';
    if (cashLbl) cashLbl.textContent = act === 'sell' ? 'Amount Received (₹)' : 'Total Paid incl. Making/GST (₹)';
  };

  window.openJewelleryTxModal = async function (accountName, defaultAction, editVoucherNo) {
    if (!accountName) return;
    let meta = null, opts = null, editEntry = null;
    try {
      const reqs = [
        fetch(_apiUrl('/api/method/family_erp.api.portal.get_portal_account_meta?account=' + encodeURIComponent(accountName)), { credentials: 'same-origin' }),
        fetch(_apiUrl('/api/method/family_erp.api.portal.get_jewellery_tx_options'), { credentials: 'same-origin' }),
      ];
      if (editVoucherNo) {
        reqs.push(fetch(_apiUrl('/api/method/family_erp.api.portal.get_jewellery_tx_detail?voucher_no=' + encodeURIComponent(editVoucherNo)), { credentials: 'same-origin' }));
      }
      const resArr = await Promise.all(reqs);
      const jm = await resArr[0].json();
      const jo = await resArr[1].json();
      if (resArr[0].ok && jm.message && jm.message.ok) meta = jm.message;
      if (resArr[1].ok && jo.message && jo.message.ok) opts = jo.message;
      if (resArr[2]) {
        const jd = await resArr[2].json();
        if (resArr[2].ok && jd.message && jd.message.ok) editEntry = jd.message.entry;
      }
    } catch (_) {}
    if (!meta || !opts) { toast('Could not load jewellery transaction options.', 'error'); return; }
    const a = meta.account || {};
    const jm = meta.jewellery_meta || {};
    _jtxRates = opts.rates || _jtxRates;
    const initAct = (editEntry && editEntry.action) || defaultAction || 'buy';
    const initDate = (editEntry && editEntry.posting_date) || new Date().toISOString().slice(0, 10);
    const initMetal = (editEntry && editEntry.metal) || jm.metal || 'Gold';
    const initGrams = editEntry ? (editEntry.grams || '') : '';
    const initKarat = (editEntry && editEntry.purity_karat) || jm.purity_karat || 22;
    const initDed = editEntry ? (editEntry.selling_deduction_pct ?? 5) : (jm.selling_deduction_pct ?? 5);
    const initCounter = (editEntry && editEntry.counter_account) || '';
    const initCash = editEntry && editEntry.cash_amount ? editEntry.cash_amount : '';
    const initSplit = editEntry ? Boolean(editEntry.split_making_charges) : true;
    const initExempt = editEntry ? Boolean(editEntry.is_exempt_wear) : false;
    const initNote = (editEntry && editEntry.note) || '';
    const counterOpts = (opts.accounts || []).map((x) => `<option value="${esc(x.name)}"${x.name === initCounter ? ' selected' : ''}>${esc(x.account_name || x.name)}</option>`).join('');

    let modal = document.getElementById('jewellery-tx-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'jewellery-tx-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    modal.innerHTML = `<div class="modal-dialog" style="max-width:480px;width:95%;">
      <div class="modal-header">
        <h3 style="margin:0;">${editVoucherNo ? 'Edit' : 'New'} Jewellery Entry — ${esc(a.account_name || accountName)}</h3>
        <button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('jewellery-tx-modal').classList.remove('open')">&times;</button>
      </div>
      <form onsubmit="window.saveJewelleryTxUI(event)" style="display:grid;gap:0.55rem;">
        <input type="hidden" id="jtx-account" value="${esc(accountName)}">
        <input type="hidden" id="jtx-edit-voucher" value="${esc(editVoucherNo || '')}">
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.45rem;">
          <div class="form-field" style="margin:0;"><label>Action</label><select id="jtx-action" class="form-control" onchange="window._jtxRecalc()"><option value="buy"${initAct === 'buy' ? ' selected' : ''}>Buy Jewellery</option><option value="sell"${initAct === 'sell' ? ' selected' : ''}>Sell / Exchange</option><option value="adjust"${initAct === 'adjust' ? ' selected' : ''}>Gift / Weight Adjust</option>${initAct === 'opening' ? '<option value="opening" selected>Opening Balance</option>' : ''}</select></div>
          <div class="form-field" style="margin:0;"><label>Date</label><input id="jtx-date" type="date" class="form-control" value="${esc(initDate)}" required></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:0.45rem;">
          <div class="form-field" style="margin:0;"><label>Metal</label><select id="jtx-metal" class="form-control" onchange="window._jtxRecalc()"><option value="Gold"${initMetal === 'Gold' ? ' selected' : ''}>Gold</option><option value="Silver"${initMetal === 'Silver' ? ' selected' : ''}>Silver</option></select></div>
          <div class="form-field" style="margin:0;"><label>Weight (g)</label><input id="jtx-grams" type="number" step="0.01" min="0.01" class="form-control" required placeholder="e.g. 20" value="${esc(initGrams)}" oninput="window._jtxRecalc()"></div>
          <div class="form-field" style="margin:0;"><label>Purity (K / 999)</label><input id="jtx-karat" type="number" step="0.5" min="1" max="1000" class="form-control" value="${esc(initKarat)}" oninput="window._jtxRecalc()"></div>
        </div>
        <div id="jtx-ded-wrap" style="display:none;" class="form-field"><label>Selling Deduction / Wastage (%)</label><input id="jtx-ded" type="number" step="0.5" min="0" max="50" class="form-control" value="${esc(initDed)}" oninput="window._jtxRecalc()"></div>
        <div id="jtx-preview" style="font-size:0.74rem;padding:0.38rem 0.55rem;border-radius:6px;background:var(--bg-muted,#f8fafc);border:1px solid var(--border-color);color:var(--text-main);"></div>
        <div id="jtx-cash-wrap" style="display:grid;grid-template-columns:1fr 1fr;gap:0.45rem;">
          <div class="form-field" style="margin:0;"><label>Bank / Card Account</label><select id="jtx-counter" class="form-control">${counterOpts}</select></div>
          <div class="form-field" style="margin:0;"><label id="jtx-cash-label">Total Paid incl. Making/GST (₹)</label><input id="jtx-cash" type="number" step="1" min="0" class="form-control" value="${esc(initCash)}" placeholder="Blank = live metal value"></div>
        </div>
        <label id="jtx-split-wrap" style="display:flex;align-items:center;gap:0.35rem;font-size:0.78rem;cursor:pointer;"><input id="jtx-split" type="checkbox"${initSplit ? ' checked' : ''}> Book making charges &amp; GST above metal value as expense</label>
        <label style="display:flex;align-items:center;gap:0.35rem;font-size:0.78rem;cursor:pointer;"><input id="jtx-exempt" type="checkbox"${initExempt ? ' checked' : ''}> Mark these grams as regular / exempt wear</label>
        <div class="form-field" style="margin:0;"><label>Note (optional)</label><input id="jtx-note" type="text" class="form-control" value="${esc(initNote)}" placeholder="e.g. Necklace from Malabar / exchange"></div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;margin-top:0.2rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('jewellery-tx-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">${editVoucherNo ? 'Update Entry' : 'Save Transaction'}</button>
        </div>
      </form>
    </div>`;
    modal.classList.add('open');
    window._jtxRecalc();
  };

  window.saveJewelleryTxUI = async function (ev) {
    ev.preventDefault();
    const editVoucher = (document.getElementById('jtx-edit-voucher') || {}).value || '';
    const payload = {
      account: document.getElementById('jtx-account').value,
      action: document.getElementById('jtx-action').value,
      posting_date: document.getElementById('jtx-date').value,
      metal: document.getElementById('jtx-metal').value,
      grams: Number(document.getElementById('jtx-grams').value || 0),
      purity_karat: Number(document.getElementById('jtx-karat').value || 22),
      selling_deduction_pct: Number((document.getElementById('jtx-ded') || {}).value || 0),
      counter_account: (document.getElementById('jtx-counter') || {}).value || '',
      cash_amount: (document.getElementById('jtx-cash') || {}).value || '',
      split_making_charges: (document.getElementById('jtx-split') || {}).checked ? 1 : 0,
      is_exempt_wear: (document.getElementById('jtx-exempt') || {}).checked ? 1 : 0,
      note: (document.getElementById('jtx-note') || {}).value || '',
      edit_voucher_no: editVoucher || '',
    };
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.record_jewellery_transaction'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify(payload),
      });
      const j = await r.json();
      if (r.ok && !j.exc && j.message && j.message.ok) {
        document.getElementById('jewellery-tx-modal').classList.remove('open');
        toast(`Jewellery ${editVoucher ? 'updated' : payload.action + ' saved'} (${payload.grams}g ${payload.metal})`, 'success');
        if (typeof window.refreshJewelleryAccountSet === 'function') window.refreshJewelleryAccountSet();
        if (typeof window.loadAccountsOverview === 'function') window.loadAccountsOverview();
        if (typeof window.loadHomeAdvisories === 'function') window.loadHomeAdvisories();
        if (document.getElementById('edit-account-modal')?.classList.contains('open') && typeof window._loadJewelHistoryInModal === 'function') {
          window._loadJewelHistoryInModal(payload.account);
        }
        if (document.getElementById('zakaath-calc-modal')?.classList.contains('open') && typeof window.openZakaathCalculator === 'function') {
          window.openZakaathCalculator();
        }
      } else {
        let msg = 'Could not save jewellery transaction';
        if (j._server_messages) {
          try { msg = String(JSON.parse(JSON.parse(j._server_messages)[0]).message || msg).replace(/<[^>]+>/g, ''); } catch (_) {}
        }
        toast(msg, 'error');
      }
    } catch (_) {
      toast('Network error saving jewellery transaction', 'error');
    }
  };

  document.addEventListener('DOMContentLoaded', () => {
    setTimeout(() => {
      if (typeof window.loadHomeAdvisories === 'function') window.loadHomeAdvisories();
      if (typeof window.refreshJewelleryAccountSet === 'function') window.refreshJewelleryAccountSet();
    }, 250);
  });
})();
