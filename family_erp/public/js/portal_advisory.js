/* Home-page Smart Advisory widget: prioritized, dismissible tax, portfolio, cash, CC, loan & bill alerts */
(function () {
  const _core = window.FamilyPortalCore || {};
  const esc = _core.esc || ((s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const escJs = _core.escJs || ((s) => esc(String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r/g, '\\r').replace(/\n/g, '\\n')));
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

  function _sevStyle(sev) {
    if (sev === 'high') return 'border-left:3px solid #dc2626;background:rgba(220,38,38,0.04);';
    if (sev === 'warn') return 'border-left:3px solid #d97706;background:rgba(217,119,6,0.04);';
    return 'border-left:3px solid #2563eb;background:rgba(37,99,235,0.03);';
  }

  function _sevBadge(sev, cat) {
    const bg = sev === 'high' ? 'background:#fef2f2;color:#b91c1c;' : (sev === 'warn' ? 'background:#fffbeb;color:#b45309;' : 'background:#eff6ff;color:#1d4ed8;');
    return `<span class="acct-group-badge" style="${bg}font-size:0.65rem;padding:0.08rem 0.38rem;">${esc(cat)}</span>`;
  }

  function _renderAdvisories() {
    const el = document.getElementById('home-smart-advisory-card');
    if (!el || !_advCache) return;
    const m = _advCache;
    const items = m.items || [];
    if (!items.length && !m.dismissed_count) {
      el.style.display = 'none';
      return;
    }
    el.style.display = 'block';
    const shown = _advShowAll ? items : items.slice(0, 4);
    const canW = Boolean(m.can_write);
    const regime = m.tax_regime || 'New';

    const rowsHtml = shown.map((c) => `
      <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:0.6rem;padding:0.55rem 0.7rem;border:1px solid var(--border-color);border-radius:8px;${_sevStyle(c.severity)}">
        <div style="min-width:0;flex:1 1 auto;">
          <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;margin-bottom:0.15rem;">
            ${_sevBadge(c.severity, c.category)}
            <strong style="font-size:0.82rem;color:var(--text-main);">${esc(c.title)}</strong>
          </div>
          <div style="font-size:0.75rem;color:var(--text-muted);line-height:1.38;">${esc(c.message)}${c.disclaimer ? ' <span style="opacity:0.8;">(Verify with CA.)</span>' : ''}</div>
        </div>
        <div style="display:flex;align-items:center;gap:0.3rem;flex-shrink:0;flex-wrap:wrap;justify-content:flex-end;">
          ${c.tab ? `<button type="button" class="btn btn-outline" style="padding:0.18rem 0.5rem;font-size:0.71rem;white-space:nowrap;" onclick="jumpAdvisoryTarget('${escJs(c.tab)}','${escJs(c.subtab || '')}')">${esc(c.action_label || 'Open')} &rarr;</button>` : ''}
          ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.18rem 0.42rem;font-size:0.7rem;color:var(--text-muted);" title="Snooze for 30 days" onclick="dismissHomeAdvisoryUI('${escJs(c.id)}')">&times;</button>` : ''}
        </div>
      </div>`).join('');

    el.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;margin-bottom:0.55rem;">
        <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
          <h3 class="panel-title" style="margin:0;font-size:0.92rem;">Smart Advisory</h3>
          <span class="acct-group-badge" style="font-size:0.66rem;">${esc(m.fy || '')}</span>
          ${items.length ? `<span style="font-size:0.72rem;color:var(--text-muted);">${items.length} tip${items.length === 1 ? '' : 's'}</span>` : ''}
        </div>
        <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
          ${canW ? `<div class="pill-group" title="Tax regime for advisory checks">
            <button type="button" class="pill-btn${regime === 'New' ? ' active' : ''}" style="padding:0.14rem 0.48rem;font-size:0.68rem;" onclick="switchAdvisoryRegimeUI('New')">New Regime</button>
            <button type="button" class="pill-btn${regime === 'Old' ? ' active' : ''}" style="padding:0.14rem 0.48rem;font-size:0.68rem;" onclick="switchAdvisoryRegimeUI('Old')">Old Regime</button>
          </div>` : ''}
          ${m.dismissed_count > 0 && canW ? `<button type="button" class="acct-link-btn" style="font-size:0.7rem;color:var(--text-muted);" onclick="restoreHomeAdvisoriesUI()">Reset (${m.dismissed_count})</button>` : ''}
          ${items.length > 4 ? `<button type="button" class="acct-link-btn" style="font-size:0.72rem;font-weight:600;color:var(--primary);" onclick="toggleAdvisoryShowAll()">${_advShowAll ? 'Show top 4' : `Show all (${items.length})`}</button>` : ''}
        </div>
      </div>
      <div style="display:grid;gap:0.45rem;">${rowsHtml || '<div style="font-size:0.76rem;color:var(--text-muted);">All advisories snoozed. Click Reset to view them again.</div>'}</div>`;
  }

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
        const pill = document.querySelector(`.sub-pill[data-subtab="${subtab}"]`);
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

  document.addEventListener('DOMContentLoaded', () => {
    setTimeout(() => { if (typeof window.loadHomeAdvisories === 'function') window.loadHomeAdvisories(); }, 250);
  });
})();
