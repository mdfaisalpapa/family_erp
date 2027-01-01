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

  var _IDB_NAME = 'family_erp_portal_cache';
  var _IDB_STORE = 'api_cache';
  var _OUTBOX_STORE = 'action_outbox';
  var _IDB_VERSION = 2;
  var _DEFAULT_MAX_AGE_MS = 24 * 60 * 60 * 1000; // 24h stale-offline window
  var _idbPromise = null;
  var _offlinePillTimer = null;
  var _outboxFlushing = false;

  var _CACHE_SKIP_RE = /logout|csrf|password|credential|inbox|poll_|export|download|generate_pdf|email_log|get_statement_log_email/i;

  function _getCurrentUser() {
    if (typeof PORTAL_USER !== 'undefined' && PORTAL_USER) return String(PORTAL_USER);
    if (root.PORTAL_USER) return String(root.PORTAL_USER);
    return 'default';
  }

  function _getCurrentCompany() {
    if (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) return String(PORTAL_COMPANY);
    if (root.PORTAL_COMPANY) return String(root.PORTAL_COMPANY);
    return '';
  }

  function _cacheKey(url, companyOverride) {
    var comp = companyOverride || _getCurrentCompany() || '_';
    return _getCurrentUser() + '::' + comp + '::' + String(url || '');
  }

  function _isCacheableGet(httpMethod, method, url, opts) {
    if (opts && opts.noCache) return false;
    if (httpMethod !== 'GET') return false;
    var s = String(method || '') + ' ' + String(url || '');
    if (s.indexOf('/api/method/family_erp.api.') < 0) return false;
    if (_CACHE_SKIP_RE.test(s)) return false;
    return true;
  }

  function _openIdb() {
    if (typeof indexedDB === 'undefined') return Promise.resolve(null);
    if (_idbPromise) return _idbPromise;
    _idbPromise = new Promise(function (resolve) {
      try {
        var req = indexedDB.open(_IDB_NAME, _IDB_VERSION);
        req.onupgradeneeded = function (ev) {
          var db = ev.target.result;
          if (!db.objectStoreNames.contains(_IDB_STORE)) {
            db.createObjectStore(_IDB_STORE, { keyPath: 'key' });
          }
          if (!db.objectStoreNames.contains(_OUTBOX_STORE)) {
            db.createObjectStore(_OUTBOX_STORE, { keyPath: 'id' });
          }
        };
        req.onsuccess = function () { resolve(req.result); };
        req.onerror = function () { resolve(null); };
      } catch (_) {
        resolve(null);
      }
    });
    return _idbPromise;
  }

  function _cacheGet(key, maxAgeMs) {
    return _openIdb().then(function (db) {
      if (!db) return null;
      return new Promise(function (resolve) {
        try {
          var tx = db.transaction(_IDB_STORE, 'readonly');
          var req = tx.objectStore(_IDB_STORE).get(key);
          req.onsuccess = function () {
            var rec = req.result || null;
            if (!rec) return resolve(null);
            var limit = (typeof maxAgeMs === 'number' && maxAgeMs > 0) ? maxAgeMs : _DEFAULT_MAX_AGE_MS;
            if (Date.now() - Number(rec.ts || 0) > limit) return resolve(null);
            resolve(rec);
          };
          req.onerror = function () { resolve(null); };
        } catch (_) {
          resolve(null);
        }
      });
    });
  }

  function _cacheSet(key, company, data, json) {
    return _openIdb().then(function (db) {
      if (!db) return false;
      return new Promise(function (resolve) {
        try {
          var tx = db.transaction(_IDB_STORE, 'readwrite');
          tx.objectStore(_IDB_STORE).put({
            key: key,
            user: _getCurrentUser(),
            company: company || _getCurrentCompany() || '_',
            ts: Date.now(),
            data: data,
            json: json
          });
          tx.oncomplete = function () { resolve(true); };
          tx.onerror = function () { resolve(false); };
        } catch (_) {
          resolve(false);
        }
      });
    });
  }

  function _cacheClearCompany(company) {
    var target = company || _getCurrentCompany() || '';
    if (!target) return clearLocalCache();
    return _openIdb().then(function (db) {
      if (!db) return false;
      return new Promise(function (resolve) {
        try {
          var tx = db.transaction(_IDB_STORE, 'readwrite');
          var store = tx.objectStore(_IDB_STORE);
          var req = store.openCursor();
          req.onsuccess = function (ev) {
            var cur = ev.target.result;
            if (!cur) return;
            if (cur.value && cur.value.company === target) {
              cur.delete();
            }
            cur.continue();
          };
          tx.oncomplete = function () { resolve(true); };
          tx.onerror = function () { resolve(false); };
        } catch (_) {
          resolve(false);
        }
      });
    });
  }

  function clearLocalCache() {
    return _openIdb().then(function (db) {
      if (!db) return false;
      return new Promise(function (resolve) {
        try {
          var tx = db.transaction(_IDB_STORE, 'readwrite');
          tx.objectStore(_IDB_STORE).clear();
          tx.oncomplete = function () { resolve(true); };
          tx.onerror = function () { resolve(false); };
        } catch (_) {
          resolve(false);
        }
      });
    });
  }

  function _formatCacheTime(ts) {
    try {
      var d = new Date(ts);
      return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    } catch (_) {
      return '';
    }
  }

  function _setOfflinePill(state, text) {
    if (typeof document === 'undefined' || !document.body) return;
    if (_offlinePillTimer) {
      clearTimeout(_offlinePillTimer);
      _offlinePillTimer = null;
    }
    var el = document.getElementById('family-portal-offline-pill');
    if (state === 'hidden') {
      if (el) el.style.display = 'none';
      return;
    }
    if (!el) {
      el = document.createElement('div');
      el.id = 'family-portal-offline-pill';
      el.setAttribute('role', 'status');
      el.setAttribute('aria-live', 'polite');
      el.style.cssText = [
        'position:fixed',
        'left:16px',
        'bottom:72px',
        'z-index:10050',
        'padding:6px 12px',
        'border-radius:999px',
        'font-size:12px',
        'font-weight:600',
        'box-shadow:0 4px 14px rgba(15,23,42,0.18)',
        'pointer-events:none',
        'transition:opacity 0.2s ease'
      ].join(';');
      document.body.appendChild(el);
    }
    if (state === 'online') {
      el.style.background = '#15803d';
      el.style.color = '#ffffff';
      el.textContent = text || 'Back online';
      el.style.display = 'block';
      _offlinePillTimer = setTimeout(function () {
        el.style.display = 'none';
      }, 2200);
    } else {
      el.style.background = '#b45309';
      el.style.color = '#ffffff';
      el.textContent = text || 'Offline · showing cached data';
      el.style.display = 'block';
    }
  }

  function _newActionId() {
    if (root.crypto && typeof root.crypto.randomUUID === 'function') {
      return root.crypto.randomUUID();
    }
    return 'act-' + Date.now() + '-' + Math.random().toString(36).slice(2, 10);
  }

  function _outboxListForCurrent() {
    var user = _getCurrentUser();
    var comp = _getCurrentCompany() || '_';
    return _openIdb().then(function (db) {
      if (!db || !db.objectStoreNames.contains(_OUTBOX_STORE)) return [];
      return new Promise(function (resolve) {
        try {
          var tx = db.transaction(_OUTBOX_STORE, 'readonly');
          var req = tx.objectStore(_OUTBOX_STORE).getAll();
          req.onsuccess = function () {
            var rows = (req.result || []).filter(function (x) {
              return x && x.user === user && x.company === comp;
            });
            rows.sort(function (a, b) { return Number(a.created_at || 0) - Number(b.created_at || 0); });
            resolve(rows);
          };
          req.onerror = function () { resolve([]); };
        } catch (_) {
          resolve([]);
        }
      });
    });
  }

  function _outboxDelete(id) {
    return _openIdb().then(function (db) {
      if (!db || !db.objectStoreNames.contains(_OUTBOX_STORE)) return false;
      return new Promise(function (resolve) {
        try {
          var tx = db.transaction(_OUTBOX_STORE, 'readwrite');
          tx.objectStore(_OUTBOX_STORE).delete(id);
          tx.oncomplete = function () { resolve(true); };
          tx.onerror = function () { resolve(false); };
        } catch (_) {
          resolve(false);
        }
      });
    });
  }

  function queueAction(method, body, label) {
    var item = {
      id: _newActionId(),
      user: _getCurrentUser(),
      company: _getCurrentCompany() || '_',
      method: String(method || ''),
      body: body || {},
      label: String(label || method || 'Action'),
      created_at: Date.now()
    };
    return _openIdb().then(function (db) {
      if (!db || !db.objectStoreNames.contains(_OUTBOX_STORE)) return false;
      return new Promise(function (resolve) {
        try {
          var tx = db.transaction(_OUTBOX_STORE, 'readwrite');
          tx.objectStore(_OUTBOX_STORE).put(item);
          tx.oncomplete = function () {
            _outboxListForCurrent().then(function (rows) {
              _setOfflinePill('offline', rows.length + ' change' + (rows.length === 1 ? '' : 's') + ' pending sync');
            });
            resolve(true);
          };
          tx.onerror = function () { resolve(false); };
        } catch (_) {
          resolve(false);
        }
      });
    });
  }

  async function flushOutbox() {
    if (_outboxFlushing) return 0;
    if (typeof navigator !== 'undefined' && navigator.onLine === false) return 0;
    var items = await _outboxListForCurrent();
    if (!items.length) return 0;
    _outboxFlushing = true;
    var synced = 0;
    try {
      for (var i = 0; i < items.length; i++) {
        var it = items[i];
        var res = await portalFetch(it.method, { method: 'POST', body: it.body, noCache: true });
        if (res && res.ok) {
          await _outboxDelete(it.id);
          synced += 1;
          continue;
        }
        if (res && (res.status === 401 || res.status === 403)) {
          _setOfflinePill('offline', 'Session expired — log in to sync');
          return synced;
        }
        if (res && res.status === 0) {
          return synced;
        }
        // Drop permanent validation errors only after alerting user
        await _outboxDelete(it.id);
      }
    } finally {
      _outboxFlushing = false;
      var left = await _outboxListForCurrent();
      if (left.length) {
        _setOfflinePill('offline', left.length + ' change' + (left.length === 1 ? '' : 's') + ' pending sync');
      } else if (synced > 0) {
        _setOfflinePill('online', 'Synced ' + synced + ' queued change' + (synced === 1 ? '' : 's'));
      }
    }
    return synced;
  }

  // Lightweight pull-to-refresh on touch devices when scrolled to top (no open modal)
  if (typeof document !== 'undefined' && typeof root.addEventListener === 'function') {
    var _ptrStartY = null;
    var _ptrTriggered = false;
    document.addEventListener('touchstart', function (ev) {
      if (root.scrollY > 0 || !ev.touches || ev.touches.length !== 1) { _ptrStartY = null; return; }
      if (document.querySelector('.modal.show, .modal-backdrop, dialog[open]')) { _ptrStartY = null; return; }
      _ptrStartY = ev.touches[0].clientY;
      _ptrTriggered = false;
    }, { passive: true });
    document.addEventListener('touchmove', function (ev) {
      if (_ptrStartY === null || _ptrTriggered || !ev.touches || ev.touches.length !== 1) return;
      var dy = ev.touches[0].clientY - _ptrStartY;
      if (dy > 80 && root.scrollY <= 0) {
        _ptrTriggered = true;
        _setOfflinePill('online', 'Refreshing...');
        _cacheClearCompany(_getCurrentCompany()).then(function () {
          root.location.reload();
        });
      }
    }, { passive: true });
    document.addEventListener('touchend', function () {
      _ptrStartY = null;
      _ptrTriggered = false;
    }, { passive: true });
  }

  if (typeof root.addEventListener === 'function') {
    root.addEventListener('offline', function () {
      _setOfflinePill('offline', 'Offline · showing cached data');
    });
    root.addEventListener('online', function () {
      _setOfflinePill('online', 'Back online');
      flushOutbox();
    });
  }
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'visible') flushOutbox();
    });
  }

  async function portalFetch(method, opts) {
    opts = opts || {};
    var httpMethod = String(opts.method || (opts.body !== undefined ? 'POST' : 'GET')).toUpperCase();
    var params = opts.params && typeof opts.params === 'object' ? Object.assign({}, opts.params) : {};
    if (opts.company && !params.company) params.company = opts.company;
    var url = apiUrl(method, params);
    var cacheable = _isCacheableGet(httpMethod, method, url, opts);
    var key = cacheable ? _cacheKey(url, opts.company) : '';
    var maxAgeMs = opts.maxAgeMs;

    if (cacheable && typeof opts.onCached === 'function') {
      _cacheGet(key, maxAgeMs).then(function (rec) {
        if (rec) {
          try { opts.onCached(rec.data, Date.now() - Number(rec.ts || 0), rec.ts); } catch (_) {}
        }
      });
    }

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
      if (ok && cacheable) {
        _cacheSet(key, opts.company, json.message, json);
        if (typeof navigator !== 'undefined' && navigator.onLine !== false) {
          _setOfflinePill('hidden');
        }
      } else if (ok && httpMethod !== 'GET' && httpMethod !== 'HEAD') {
        _cacheClearCompany(opts.company);
      }
      return {
        ok: ok,
        status: r.status,
        data: json.message,
        json: json,
        fromCache: false,
        error: ok ? '' : _extractErrorMessage(json, r.statusText)
      };
    } catch (e) {
      if (cacheable) {
        var cached = await _cacheGet(key, maxAgeMs);
        if (cached) {
          var tStr = _formatCacheTime(cached.ts);
          _setOfflinePill('offline', tStr ? ('Offline · cached ' + tStr) : 'Offline · showing cached data');
          return {
            ok: true,
            status: 200,
            data: cached.data,
            json: cached.json || { message: cached.data },
            fromCache: true,
            cachedAt: cached.ts,
            error: ''
          };
        }
      }
      return {
        ok: false,
        status: 0,
        data: undefined,
        json: {},
        fromCache: false,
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
    withButtonDisabled: withButtonDisabled,
    clearLocalCache: clearLocalCache,
    queueAction: queueAction,
    flushOutbox: flushOutbox,
    cache: {
      get: function (key, maxAgeMs) { return _cacheGet(key, maxAgeMs); },
      set: function (key, data, json, company) { return _cacheSet(key, company, data, json); },
      clearCompany: _cacheClearCompany,
      clear: clearLocalCache
    }
  };
})(typeof window !== 'undefined' ? window : globalThis);
