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

  root.FamilyPortalCore = {
    esc: esc,
    escJs: escJs,
    inr: inr,
    getCsrf: getCsrf,
    toast: toast,
    apiUrl: apiUrl,
    safeUrl: safeUrl
  };
})(typeof window !== 'undefined' ? window : globalThis);
