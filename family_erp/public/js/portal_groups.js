/* Family Group Settings Tab UI: create/join group, invite code & link, members,
   delegation consent toggle, Head company switcher, and starter rule pack installer. */
(function () {
  const _core = window.FamilyPortalCore || {};
  const esc = _core.esc || ((s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const escJs = _core.escJs || ((s) => esc(String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r/g, '\\r').replace(/\n/g, '\\n')));
  const getCsrf = _core.getCsrf || (() => (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || '')));
  const toast = _core.toast || ((msg, type) => { if (typeof window.showToast === 'function') window.showToast(msg, type || 'info'); });
  const _apiUrl = _core.apiUrl || ((u) => (typeof window.apiUrl === 'function' ? window.apiUrl(u) : u));

  let _fgCache = null;

  async function _post(method, body) {
    const res = await fetch(_apiUrl('/api/method/family_erp.api.portal.' + method), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
      credentials: 'same-origin',
      body: JSON.stringify(body || {}),
    });
    const text = await res.text();
    let j = {};
    try { j = text ? JSON.parse(text) : {}; } catch (_) {
      throw new Error('Request failed (' + res.status + ')');
    }
    if (!res.ok || j.exc) {
      let msg = 'Request failed';
      try {
        const sm = JSON.parse(j._server_messages || '[]');
        if (sm.length) msg = JSON.parse(sm[0]).message || msg;
      } catch (_) {}
      throw new Error(msg);
    }
    return j.message || {};
  }

  function _copyVal(text, label) {
    if (typeof window.copyText === 'function') {
      window.copyText(text);
      return;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast('Copied ' + (label || ''), 'success'));
    }
  }

  function _renderNoGroup(container) {
    container.innerHTML = `
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:1rem;">
        <div class="panel-card" style="margin:0;">
          <h4 style="margin:0 0 0.45rem;font-size:0.95rem;">Create a Family Group</h4>
          <p style="margin:0 0 0.75rem;font-size:0.78rem;color:var(--text-muted);line-height:1.4;">
            Become the Group Head to invite family members, track shared dues, and manage consenting accounts from one portal.
          </p>
          <form onsubmit="fgCreateGroup(event)" style="display:grid;gap:0.55rem;">
            <input type="text" id="fg-create-name" class="form-control" placeholder="Group name (e.g. Sharma Household)" required>
            <input type="text" id="fg-create-company" class="form-control" placeholder="Head company name (optional)">
            <button type="submit" class="btn btn-primary" style="justify-self:start;">Create Group</button>
          </form>
        </div>
        <div class="panel-card" style="margin:0;">
          <h4 style="margin:0 0 0.45rem;font-size:0.95rem;">Join via Invite Code</h4>
          <p style="margin:0 0 0.75rem;font-size:0.78rem;color:var(--text-muted);line-height:1.4;">
            Enter an invite code shared by your Family Group Head. Paired clearing accounts are created automatically.
          </p>
          <form onsubmit="fgJoinGroup(event)" style="display:grid;gap:0.55rem;">
            <input type="text" id="fg-join-code" class="form-control" placeholder="Invite code" required>
            <input type="text" id="fg-join-company" class="form-control" placeholder="Your company name (optional)">
            <label class="chk-item" style="font-size:0.78rem;">
              <input type="checkbox" id="fg-join-consent" checked> Allow Group Head to view &amp; post on my behalf
            </label>
            <button type="submit" class="btn btn-outline" style="justify-self:start;">Join Group</button>
          </form>
        </div>
      </div>`;
  }

  function _renderGroup(container, g) {
    const isHead = Boolean(g.is_head);
    const curUser = (typeof PORTAL_USER !== 'undefined' && PORTAL_USER) || window.PORTAL_USER || '';
    const inviteUrl = g.invite_code ? (window.location.origin + '/family/signup?invite=' + encodeURIComponent(g.invite_code)) : '';
    const members = g.members || [];
    const mappings = g.company_mappings || [];
    const manageable = g.manageable_companies || [];

    const membersHtml = members.map((mb) => {
      const canToggle = (mb.user && curUser && mb.user === curUser) || (isHead && Boolean(mb.can_head_manage));
      const isActive = mb.status === 'Active';
      const roleBadge = mb.role === 'Head'
        ? '<span class="acct-group-badge" style="background:#eff6ff;color:#1d4ed8;font-size:0.65rem;">Head</span>'
        : `<span class="acct-group-badge" style="font-size:0.65rem;">${esc(mb.role)}</span>`;
      const statusBadge = isActive
        ? '<span style="color:#059669;font-size:0.72rem;font-weight:600;">Active</span>'
        : `<span style="color:#dc2626;font-size:0.72rem;font-weight:600;">${esc(mb.status)}</span>`;
      return `
        <tr>
          <td>
            <div style="font-weight:600;font-size:0.82rem;">${esc(mb.display_name || mb.user || mb.company)}</div>
            <div style="font-size:0.72rem;color:var(--text-muted);">${esc(mb.user || '—')}</div>
          </td>
          <td style="font-size:0.8rem;">${esc(mb.company)}</td>
          <td>${roleBadge}</td>
          <td>${statusBadge}</td>
          <td style="text-align:center;">
            ${mb.role === 'Head'
              ? '<span style="font-size:0.72rem;color:var(--text-muted);">Always</span>'
              : (isActive && canToggle
                ? `<label style="display:inline-flex;align-items:center;gap:0.3rem;cursor:pointer;font-size:0.74rem;">
                    <input type="checkbox" ${mb.can_head_manage ? 'checked' : ''} onchange="fgToggleConsent('${escJs(mb.user)}', this.checked)">
                    ${mb.can_head_manage ? 'Allowed' : 'Blocked'}
                   </label>`
                : `<span style="font-size:0.72rem;color:var(--text-muted);">${mb.can_head_manage ? 'Allowed' : 'Blocked'}</span>`)}
          </td>
          <td style="text-align:right;">
            ${isHead && isActive && mb.role !== 'Head'
              ? `<button type="button" class="btn btn-outline" style="padding:0.16rem 0.48rem;font-size:0.72rem;color:#dc2626;border-color:#fecaca;" onclick="fgRemoveMember('${escJs(mb.user)}')">Revoke</button>`
              : ''}
          </td>
        </tr>`;
    }).join('');

    const mappingsHtml = mappings.map((m) => `
      <div style="display:flex;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;padding:0.4rem 0.55rem;border:1px solid var(--border-color);border-radius:6px;font-size:0.76rem;">
        <strong>${esc(m.family_company)}</strong>
        <span style="color:var(--text-muted);">${esc(m.primary_clearing_account || '—')} &harr; ${esc(m.counterparty_clearing_account || '—')}</span>
      </div>`).join('');

    const switcherHtml = isHead && manageable.length > 1 ? `
      <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;margin-top:0.65rem;padding-top:0.65rem;border-top:1px solid var(--border-color);">
        <span style="font-size:0.76rem;font-weight:600;color:var(--text-muted);">Switch Managed Company:</span>
        ${manageable.map((c) => {
          const active = typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY === c;
          return `<button type="button" class="btn ${active ? 'btn-primary' : 'btn-outline'}" style="padding:0.2rem 0.55rem;font-size:0.74rem;" onclick="switchCompany('${escJs(c)}')">${esc(c)}</button>`;
        }).join('')}
      </div>` : '';

    container.innerHTML = `
      <div class="panel-card" style="margin-bottom:0.9rem;">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.75rem;flex-wrap:wrap;">
          <div>
            <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
              <h4 style="margin:0;font-size:1.02rem;font-weight:700;">${esc(g.group_name)}</h4>
              <span class="acct-group-badge" style="font-size:0.66rem;${isHead ? 'background:#eff6ff;color:#1d4ed8;' : ''}">${isHead ? 'Group Head' : 'Member'}</span>
            </div>
            <div style="font-size:0.76rem;color:var(--text-muted);margin-top:0.2rem;">
              Primary: <strong>${esc(g.primary_company)}</strong>
              ${g.slug ? ` &middot; Slug: <code>${esc(g.slug)}</code>` : ''}
              ${g.inbound_alias ? ` &middot; Alias: <code>${esc(g.inbound_alias)}</code>` : ''}
            </div>
          </div>
          ${isHead ? `
          <div style="display:flex;gap:0.4rem;flex-wrap:wrap;">
            <button type="button" class="btn btn-outline" style="padding:0.28rem 0.6rem;font-size:0.76rem;" onclick="fgInstallStarterPack()">Install Starter Rules</button>
            <a href="/family/signup" class="btn btn-outline" style="padding:0.28rem 0.6rem;font-size:0.76rem;text-decoration:none;">Onboarding Page</a>
          </div>` : ''}
        </div>
        ${switcherHtml}
      </div>

      ${isHead ? `
      <div class="panel-card" style="margin-bottom:0.9rem;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;margin-bottom:0.55rem;">
          <h4 style="margin:0;font-size:0.9rem;">Invite Family Members</h4>
          <label class="chk-item" style="font-size:0.76rem;cursor:pointer;">
            <input type="checkbox" ${g.invite_enabled ? 'checked' : ''} onchange="fgToggleInviteEnabled(this.checked)"> Invites Enabled
          </label>
        </div>
        <div style="display:flex;gap:0.45rem;flex-wrap:wrap;align-items:center;">
          <input type="text" class="form-control" value="${esc(inviteUrl)}" readonly style="flex:1 1 240px;font-size:0.78rem;">
          <button type="button" class="btn btn-primary" style="padding:0.32rem 0.65rem;font-size:0.76rem;" onclick="fgCopyInvite('${escJs(inviteUrl)}', 'invite link')">Copy Link</button>
          <button type="button" class="btn btn-outline" style="padding:0.32rem 0.65rem;font-size:0.76rem;" onclick="fgCopyInvite('${escJs(g.invite_code)}', 'invite code')">Copy Code</button>
          <button type="button" class="btn btn-outline" style="padding:0.32rem 0.65rem;font-size:0.76rem;" onclick="fgRegenInvite()">Regenerate</button>
        </div>
        <div style="font-size:0.72rem;color:var(--text-muted);margin-top:0.4rem;">
          Share this link with a family member. When they join, they can grant or revoke Head management consent anytime.
        </div>
      </div>` : ''}

      <div class="panel-card" style="margin-bottom:0.9rem;">
        <div class="panel-header" style="margin-bottom:0.55rem;">
          <h4 class="panel-title" style="font-size:0.9rem;">Members (${members.length})</h4>
        </div>
        <div style="overflow-x:auto;">
          <table class="statement-table" style="width:100%;font-size:0.8rem;">
            <thead>
              <tr>
                <th>Member</th>
                <th>Company</th>
                <th>Role</th>
                <th>Status</th>
                <th style="text-align:center;">Head Can Manage</th>
                <th></th>
              </tr>
            </thead>
            <tbody>${membersHtml || '<tr><td colspan="6" style="color:var(--text-muted);text-align:center;">No members yet.</td></tr>'}</tbody>
          </table>
        </div>
      </div>

      ${mappings.length ? `
      <div class="panel-card" style="margin:0;">
        <h4 style="margin:0 0 0.5rem;font-size:0.9rem;">Inter-Company Clearing Accounts (${mappings.length})</h4>
        <div style="display:grid;gap:0.35rem;">${mappingsHtml}</div>
      </div>` : ''}`;
  }

  window.loadFamilyGroupTab = async function () {
    const el = document.getElementById('family-group-settings-root');
    if (!el) return;
    el.innerHTML = '<div style="color:var(--text-muted);font-size:0.84rem;">Loading family group...</div>';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_my_family_group'), { credentials: 'same-origin' });
      const j = await r.json();
      if (!r.ok || j.exc || !j.message || !j.message.ok) throw new Error('Unable to load group');
      _fgCache = j.message.group || null;
      if (!_fgCache) _renderNoGroup(el);
      else _renderGroup(el, _fgCache);
    } catch (e) {
      el.innerHTML = `<div style="color:#dc2626;font-size:0.82rem;">${esc(e.message || 'Failed to load Family Group.')}</div>`;
    }
  };

  window.fgCopyInvite = _copyVal;

  window.fgCreateGroup = async function (ev) {
    ev.preventDefault();
    try {
      await _post('create_family_group', {
        group_name: document.getElementById('fg-create-name').value.trim(),
        head_company_name: document.getElementById('fg-create-company').value.trim() || null,
      });
      toast('Family Group created!', 'success');
      loadFamilyGroupTab();
    } catch (e) {
      toast(e.message, 'error');
    }
  };

  window.fgJoinGroup = async function (ev) {
    ev.preventDefault();
    try {
      await _post('join_family_group', {
        invite_code: document.getElementById('fg-join-code').value.trim(),
        member_company_name: document.getElementById('fg-join-company').value.trim() || null,
        can_head_manage: document.getElementById('fg-join-consent').checked ? 1 : 0,
      });
      toast('Joined Family Group!', 'success');
      loadFamilyGroupTab();
    } catch (e) {
      toast(e.message, 'error');
    }
  };

  window.fgRegenInvite = async function () {
    if (!confirm('Regenerate invite code? The previous invite link will stop working immediately.')) return;
    try {
      await _post('regenerate_group_invite_code', { invite_enabled: (_fgCache && _fgCache.invite_enabled) ? 1 : 0 });
      toast('Invite code regenerated', 'success');
      loadFamilyGroupTab();
    } catch (e) {
      toast(e.message, 'error');
    }
  };

  window.fgToggleInviteEnabled = async function (enabled) {
    try {
      await _post('update_family_group_settings', { invite_enabled: enabled ? 1 : 0 });
      toast(enabled ? 'Invites enabled' : 'Invites disabled', 'info');
      loadFamilyGroupTab();
    } catch (e) {
      toast(e.message, 'error');
      loadFamilyGroupTab();
    }
  };

  window.fgToggleConsent = async function (memberUser, allowed) {
    try {
      await _post('set_member_consent', { member_user: memberUser, can_head_manage: allowed ? 1 : 0 });
      toast(allowed ? 'Head management allowed' : 'Head management revoked', 'success');
      loadFamilyGroupTab();
    } catch (e) {
      toast(e.message, 'error');
      loadFamilyGroupTab();
    }
  };

  window.fgRemoveMember = async function (memberUser) {
    if (!confirm('Revoke ' + memberUser + ' from this Family Group? Their accounting records will NOT be deleted.')) return;
    try {
      await _post('remove_group_member', { member_user: memberUser });
      toast('Member access revoked', 'info');
      loadFamilyGroupTab();
    } catch (e) {
      toast(e.message, 'error');
    }
  };

  window.fgInstallStarterPack = async function () {
    try {
      const res = await _post('install_starter_rule_pack', {});
      toast(`Starter India Pack ready (${res.created || 0} new rule(s) added)`, 'success');
    } catch (e) {
      toast(e.message, 'error');
    }
  };
})();
