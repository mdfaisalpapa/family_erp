/* Shared Family Portal Core helpers: escaping, currency formatting, CSRF, and toasts. */
(function (root) {
  function esc(s) {
    if (typeof root.escHtml === 'function' && root.escHtml !== esc) {
      return root.escHtml(s);
    }
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function escJs(s) {
    if (typeof root.escJsAttr === 'function' && root.escJsAttr !== escJs) {
      return root.escJsAttr(s);
    }
    var jsSafe = String(s == null ? '' : s)
      .replace(/\\/g, '\\\\')
      .replace(/'/g, "\\'")
      .replace(/\r/g, '\\r')
      .replace(/\n/g, '\\n')
      .replace(/\u2028/g, '\\u2028')
      .replace(/\u2029/g, '\\u2029');
    return esc(jsSafe);
  }

  function inr(n) {
    if (typeof root.fmtInr === 'function') {
      return root.fmtInr(n);
    }
    var v = Number(n || 0);
    return (v < 0 ? '-₹ ' : '₹ ') + Math.abs(v).toLocaleString('en-IN', {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2
    });
  }

  function getCsrf() {
    if (typeof PORTAL_CSRF_TOKEN !== 'undefined') return PORTAL_CSRF_TOKEN;
    return root.PORTAL_CSRF_TOKEN || '';
  }

  function toast(msg, type) {
    if (typeof root.showToast === 'function') {
      root.showToast(msg, type || 'info');
    } else if (typeof console !== 'undefined' && console.log) {
      console.log(type || 'info', msg);
    }
  }

  function apiUrl(methodOrPath, params) {
    var path = String(methodOrPath || '');
    if (path.indexOf('/') !== 0) {
      path = '/api/method/family_erp.api.portal.' + path;
    }
    var isPreview = (typeof IS_ADMIN_PREVIEW !== 'undefined' && IS_ADMIN_PREVIEW) || Boolean(root.IS_ADMIN_PREVIEW);
    var comp = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? PORTAL_COMPANY : (root.PORTAL_COMPANY || '');
    var qIdx = path.indexOf('?');
    var base = qIdx >= 0 ? path.slice(0, qIdx) : path;
    var sp = new URLSearchParams(qIdx >= 0 ? path.slice(qIdx + 1) : '');
    if (params && typeof params === 'object') {
      Object.keys(params).forEach(function (k) {
        if (params[k] !== undefined && params[k] !== null && params[k] !== '') {
          sp.set(k, params[k]);
        }
      });
    }
    if (isPreview && comp && !sp.has('company')) {
      sp.set('company', comp);
    }
    var qs = sp.toString();
    return qs ? (base + '?' + qs) : base;
  }

  function safeUrl(u) {
    var s = String(u == null ? '' : u).trim();
    if (!s) return '';
    if (s.indexOf('/') === 0 && s.indexOf('//') !== 0) return s;
    if (/^https?:\/\//i.test(s)) return s;
    return '';
  }

  function neutralizeCsvCell(val) {
    var s = val == null ? '' : String(val);
    if (/^[=+\-@\t\r]/.test(s)) return "'" + s;
    return s;
  }

  function _extractErrorMessage(json, statusText) {
    if (json && json._server_messages) {
      try {
        var msgs = JSON.parse(json._server_messages);
        if (Array.isArray(msgs) && msgs.length) {
          var first = typeof msgs[0] === 'string' ? JSON.parse(msgs[0]) : msgs[0];
          if (first && first.message) {
            return String(first.message).replace(/<[^>]*>/g, '').trim();
          }
        }
      } catch (_) {}
    }
    if (json && json.message && typeof json.message === 'string') return json.message;
    if (json && json.exc_type) return String(json.exc_type);
    return statusText || 'Request failed';
  }

  async function portalFetch(method, opts) {
    opts = opts || {};
    var httpMethod = String(opts.method || (opts.body !== undefined ? 'POST' : 'GET')).toUpperCase();
    var params = opts.params && typeof opts.params === 'object' ? Object.assign({}, opts.params) : {};
    if (opts.company && !params.company) params.company = opts.company;
    var url = apiUrl(method, params);
    var headers = Object.assign({}, opts.headers || {});
    if (httpMethod !== 'GET' && httpMethod !== 'HEAD' && !headers['X-Frappe-CSRF-Token']) {
      headers['X-Frappe-CSRF-Token'] = getCsrf();
    }
    var body = opts.body;
    if (body !== undefined && body !== null && typeof body === 'object' &&
        (typeof FormData === 'undefined' || !(body instanceof FormData)) &&
        (typeof URLSearchParams === 'undefined' || !(body instanceof URLSearchParams))) {
      if (!headers['Content-Type']) headers['Content-Type'] = 'application/json';
      body = JSON.stringify(body);
    }
    try {
      var r = await fetch(url, {
        method: httpMethod,
        headers: headers,
        credentials: opts.credentials || 'same-origin',
        body: (httpMethod === 'GET' || httpMethod === 'HEAD') ? undefined : body
      });
      var json = {};
      try { json = await r.json(); } catch (_) { json = {}; }
      var ok = Boolean(r.ok && !json.exc);
      return {
        ok: ok,
        status: r.status,
        data: json.message,
        json: json,
        error: ok ? '' : _extractErrorMessage(json, r.statusText)
      };
    } catch (e) {
      return {
        ok: false,
        status: 0,
        data: undefined,
        json: {},
        error: (e && e.message) ? e.message : 'Network error'
      };
    }
  }

  async function withButtonDisabled(btn, fn) {
    if (btn) btn.disabled = true;
    try {
      return await fn();
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  root.FamilyPortalCore = {
    esc: esc,
    escJs: escJs,
    inr: inr,
    getCsrf: getCsrf,
    toast: toast,
    apiUrl: apiUrl,
    safeUrl: safeUrl,
    neutralizeCsvCell: neutralizeCsvCell,
    portalFetch: portalFetch,
    withButtonDisabled: withButtonDisabled
  };
})(typeof window !== 'undefined' ? window : globalThis);
