/* Statement Parser Templates & Live Tester modal for built-in and custom JSON bank/CC configs */
(function () {
  const _core = window.FamilyPortalCore || {};
  const esc = _core.esc || ((s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const getCsrf = _core.getCsrf || (() => (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || '')));
  const toast = _core.toast || ((msg, type) => { if (typeof window.showToast === 'function') window.showToast(msg, type || 'info'); });
  const _apiUrl = _core.apiUrl || ((u) => (typeof window.apiUrl === 'function' ? window.apiUrl(u) : u));

  let _tplList = [];
  let _selectedName = '';

  async function _post(method, body) {
    const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.' + method), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
      credentials: 'same-origin',
      body: JSON.stringify(body || {}),
    });
    const text = await r.text();
    let j = {};
    try { j = text ? JSON.parse(text) : {}; } catch (_) {
      throw new Error('Request failed (' + r.status + ')');
    }
    if (!r.ok || j.exc) {
      let msg = 'Request failed';
      try {
        const sm = JSON.parse(j._server_messages || '[]');
        if (sm.length) msg = JSON.parse(sm[0]).message || msg;
      } catch (_) {}
      throw new Error(msg);
    }
    return j.message || {};
  }

  function _ensureModal() {
    let el = document.getElementById('parser-templates-modal');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'parser-templates-modal';
    el.className = 'modal-backdrop';
    el.onclick = (e) => { if (e.target === el) el.classList.remove('open'); };
    el.innerHTML = `
      <div class="modal-dialog" style="max-width:860px;width:96%;max-height:92vh;overflow-y:auto;">
        <div class="modal-header">
          <h3 style="margin:0;font-size:1.05rem;font-weight:700;">JSON Statement Parser Templates</h3>
          <button type="button" class="btn btn-outline" style="padding:0.22rem 0.58rem;" onclick="document.getElementById('parser-templates-modal').classList.remove('open')">&times;</button>
        </div>
        <div style="display:grid;grid-template-columns:220px 1fr;gap:0.85rem;">
          <div>
            <button type="button" class="btn btn-primary" style="width:100%;font-size:0.78rem;padding:0.32rem;margin-bottom:0.5rem;" onclick="ptNewTemplate()">+ New Custom Template</button>
            <div id="pt-list" style="display:grid;gap:0.3rem;max-height:460px;overflow-y:auto;"></div>
          </div>
          <div style="display:grid;gap:0.55rem;">
            <div style="display:grid;grid-template-columns:1fr 1fr 140px;gap:0.45rem;">
              <input type="text" id="pt-key" class="form-control" placeholder="key (e.g. icici_cc)" style="font-size:0.8rem;">
              <input type="text" id="pt-label" class="form-control" placeholder="Display label" style="font-size:0.8rem;">
              <select id="pt-mode" class="form-control" style="font-size:0.8rem;">
                <option value="line_regex">line_regex</option>
                <option value="multiline_block">multiline_block</option>
                <option value="running_balance">running_balance</option>
                <option value="prev_fragment_line">prev_fragment_line</option>
              </select>
            </div>
            <textarea id="pt-json" class="form-control" rows="10" style="font-family:monospace;font-size:0.75rem;" placeholder='{"key":"icici_cc","mode":"line_regex","line_regex":"..."}'></textarea>
            <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
              <button type="button" class="btn btn-primary" style="padding:0.28rem 0.7rem;font-size:0.78rem;" onclick="ptSaveTemplate()">Save Template</button>
              <button type="button" class="btn btn-outline" style="padding:0.28rem 0.7rem;font-size:0.78rem;" onclick="ptTestTemplate()">Test on Sample Text</button>
              <button type="button" id="pt-del-btn" class="btn btn-outline" style="display:none;padding:0.28rem 0.7rem;font-size:0.78rem;color:#dc2626;border-color:#fecaca;" onclick="ptDeleteTemplate()">Delete Custom</button>
            </div>
            <textarea id="pt-sample" class="form-control" rows="5" style="font-family:monospace;font-size:0.74rem;" placeholder="Paste sample PDF text here to preview parsed rows..."></textarea>
            <div id="pt-preview" style="font-size:0.76rem;color:var(--text-muted);max-height:200px;overflow-y:auto;"></div>
          </div>
        </div>
      </div>`;
    document.body.appendChild(el);
    return el;
  }

  function _renderList() {
    const box = document.getElementById('pt-list');
    if (!box) return;
    box.innerHTML = _tplList.map((t, i) => `
      <button type="button" class="btn btn-outline" style="text-align:left;padding:0.35rem 0.5rem;font-size:0.75rem;display:grid;gap:0.1rem;" onclick="ptSelectTemplate(${i})">
        <strong>${esc(t.label || t.key)}</strong>
        <span style="font-size:0.68rem;color:var(--text-muted);">${esc(t.key)} &middot; ${esc(t.source)}</span>
      </button>`).join('');
  }

  window.openParserTemplatesModal = async function () {
    const el = _ensureModal();
    el.classList.add('open');
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.list_parser_templates'), { credentials: 'same-origin' });
      const j = await r.json();
      _tplList = (j.message && j.message.templates) || [];
      _renderList();
      if (_tplList.length) ptSelectTemplate(0);
    } catch (e) {
      toast('Failed to load parser templates', 'error');
    }
  };

  window.ptSelectTemplate = function (idx) {
    const t = _tplList[idx];
    if (!t) return;
    _selectedName = t.source === 'custom' && t.can_edit ? (t.name || '') : '';
    document.getElementById('pt-key').value = t.key || '';
    document.getElementById('pt-label').value = t.label || '';
    document.getElementById('pt-mode').value = t.mode || 'line_regex';
    document.getElementById('pt-json').value = t.config_json || '';
    document.getElementById('pt-del-btn').style.display = (t.source === 'custom' && t.can_edit) ? '' : 'none';
    document.getElementById('pt-preview').innerHTML = '';
  };

  window.ptNewTemplate = function () {
    _selectedName = '';
    document.getElementById('pt-key').value = '';
    document.getElementById('pt-label').value = '';
    document.getElementById('pt-mode').value = 'line_regex';
    document.getElementById('pt-json').value = JSON.stringify({
      key: 'my_bank_cc',
      label: 'My Bank Credit Card',
      mode: 'line_regex',
      regex_flags: ['IGNORECASE'],
      date_formats: ['%d/%m/%Y'],
      line_regex: '^(?P<date>\\d{2}/\\d{2}/\\d{4})\\s+(?P<body>.+?)\\s+(?P<amt>[0-9,]+\\.\\d{2})\\s+(?P<dc>Dr|Cr)$',
      credit_tokens: ['CR'],
    }, null, 2);
    document.getElementById('pt-del-btn').style.display = 'none';
    document.getElementById('pt-preview').innerHTML = '';
  };

  window.ptSaveTemplate = async function () {
    try {
      await _post('save_parser_template', {
        template_data: {
          name: _selectedName || undefined,
          template_key: document.getElementById('pt-key').value.trim(),
          label: document.getElementById('pt-label').value.trim(),
          mode: document.getElementById('pt-mode').value,
          config_json: document.getElementById('pt-json').value,
        },
      });
      toast('Parser template saved!', 'success');
      openParserTemplatesModal();
    } catch (e) {
      toast(e.message, 'error');
    }
  };

  window.ptDeleteTemplate = async function () {
    const key = document.getElementById('pt-key').value.trim();
    const target = _selectedName || key;
    if (!target || !confirm('Delete custom parser template "' + key + '"?')) return;
    try {
      await _post('delete_parser_template', { name: target });
      toast('Deleted ' + key, 'info');
      openParserTemplatesModal();
    } catch (e) {
      toast(e.message, 'error');
    }
  };

  window.ptTestTemplate = async function () {
    const out = document.getElementById('pt-preview');
    out.innerHTML = 'Running dry-run preview...';
    try {
      const res = await _post('test_parser_config', {
        config_json: document.getElementById('pt-json').value,
        sample_text: document.getElementById('pt-sample').value,
      });
      if (!res.ok) {
        out.innerHTML = `<div style="color:#dc2626;">${(res.errors || ['Invalid config']).map(esc).join('<br>')}</div>`;
        return;
      }
      const rows = res.rows || [];
      const table = rows.slice(0, 20).map((r) => `<tr><td>${esc(r.tx_date)}</td><td>${esc(r.tx_type)}</td><td style="text-align:right;">₹${Number(r.amount || 0).toFixed(2)}</td><td>${esc(r.narration)}</td></tr>`).join('');
      out.innerHTML = `<div style="margin-bottom:0.3rem;color:#059669;font-weight:600;">Parsed ${res.count} row(s) across ${res.pages} page(s)${res.detected_suffixes && res.detected_suffixes.length ? ' &middot; Suffixes: ' + esc(res.detected_suffixes.join(', ')) : ''}</div>`
        + (rows.length ? `<table class="statement-table" style="width:100%;font-size:0.72rem;"><thead><tr><th>Date</th><th>Type</th><th style="text-align:right;">Amount</th><th>Narration</th></tr></thead><tbody>${table}</tbody></table>` : '');
    } catch (e) {
      out.innerHTML = `<div style="color:#dc2626;">${esc(e.message)}</div>`;
    }
  };
})();
