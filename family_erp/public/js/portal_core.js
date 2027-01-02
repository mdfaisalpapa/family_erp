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

  function _normalizeCacheUrl(url) {
    try {
      var base = (typeof root.location !== 'undefined' && root.location.origin) ? root.location.origin : 'http://localhost';
      var u = new URL(String(url || ''), base);
      var pairs = [];
      u.searchParams.forEach(function (v, k) { pairs.push([k, v]); });
      pairs.sort(function (a, b) {
        if (a[0] !== b[0]) return a[0] < b[0] ? -1 : 1;
        return a[1] < b[1] ? -1 : (a[1] > b[1] ? 1 : 0);
      });
      var qs = pairs.map(function (p) { return encodeURIComponent(p[0]) + '=' + encodeURIComponent(p[1]); }).join('&');
      return qs ? (u.pathname + '?' + qs) : u.pathname;
    } catch (_) {
      return String(url || '');
    }
  }

  function _cacheKey(url, companyOverride) {
    var comp = companyOverride || _getCurrentCompany() || '_';
    return _getCurrentUser() + '::' + comp + '::' + _normalizeCacheUrl(url);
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

  var _lastSyncedAt = Date.now();
  var _STALE_AFTER_MS = 30 * 60 * 1000;

  function _updateHeaderSyncIndicator(mode, customLabel) {
    if (typeof document === 'undefined') return;
    var dot = document.getElementById('fp-sync-dot');
    var lbl = document.getElementById('fp-sync-label');
    if (!dot || !lbl) return;
    if (mode === 'offline' || (typeof navigator !== 'undefined' && navigator.onLine === false)) {
      dot.style.background = '#f59e0b';
      lbl.textContent = customLabel || 'Offline';
      return;
    }
    var age = Date.now() - _lastSyncedAt;
    var tStr = _formatCacheTime(_lastSyncedAt);
    if (age > _STALE_AFTER_MS) {
      dot.style.background = '#f59e0b';
      lbl.textContent = tStr ? ('Stale · ' + tStr) : 'Stale';
    } else {
      dot.style.background = '#10b981';
      lbl.textContent = customLabel || (tStr ? ('Synced ' + tStr) : 'Synced');
    }
  }

  function refreshFromServer() {
    _updateHeaderSyncIndicator('online', 'Syncing...');
    _cacheClearCompany(_getCurrentCompany()).then(function () {
      root.location.reload();
    });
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
    _outboxFlushing = true;
    var synced = 0;
    try {
      var items = await _outboxListForCurrent();
      if (!items.length) return 0;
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
        if (typeof root.showToast === 'function') {
          root.showToast('Could not sync: ' + ((res && res.error) || it.label || it.method), 'error');
        }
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

  // ---------- Device-Local PIN & WebAuthn Biometric App Lock ----------
  var _LOCK_AUTO_MS = 2 * 60 * 1000; // Auto-lock after 2 minutes in background
  var _lockHiddenAt = 0;

  function _lockStorageKey() {
    return 'family_erp_app_lock::' + _getCurrentUser();
  }

  function _loadLockConfig() {
    try {
      var raw = root.localStorage && root.localStorage.getItem(_lockStorageKey());
      if (!raw) return null;
      var cfg = JSON.parse(raw);
      return (cfg && cfg.enabled && cfg.pinHash && cfg.pinSalt) ? cfg : null;
    } catch (_) {
      return null;
    }
  }

  function _saveLockConfig(cfg) {
    try {
      if (!root.localStorage) return false;
      if (!cfg) root.localStorage.removeItem(_lockStorageKey());
      else root.localStorage.setItem(_lockStorageKey(), JSON.stringify(cfg));
      return true;
    } catch (_) {
      return false;
    }
  }

  function _bytesToB64(bytes) {
    var bin = '';
    for (var i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin);
  }

  function _b64ToBytes(b64) {
    var bin = atob(String(b64 || ''));
    var out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function _sha256FallbackHex(ascii) {
    // Compact pure-JS SHA-256 for non-HTTPS local dev origins (e.g. http://family.local:8000)
    // where browsers disable crypto.subtle.
    var utf8 = unescape(encodeURIComponent(String(ascii)));
    function rr(n, x) { return (x >>> n) | (x << (32 - n)); }
    var pow = Math.pow, maxW = pow(2, 32), i, j, res = '';
    var words = [], bitLen = utf8.length * 8;
    var hash = [], k = [], pCnt = 0, isComp = {};
    for (var cand = 2; pCnt < 64; cand++) {
      if (!isComp[cand]) {
        for (i = 0; i < 313; i += cand) isComp[i] = cand;
        hash[pCnt] = (pow(cand, 0.5) * maxW) | 0;
        k[pCnt++] = (pow(cand, 1 / 3) * maxW) | 0;
      }
    }
    utf8 += '\x80';
    while ((utf8.length % 64) - 56) utf8 += '\x00';
    for (i = 0; i < utf8.length; i++) {
      j = utf8.charCodeAt(i);
      words[i >> 2] |= j << ((3 - i) % 4) * 8;
    }
    words[words.length] = (bitLen / maxW) | 0;
    words[words.length] = bitLen;
    for (j = 0; j < words.length;) {
      var w = words.slice(j, j += 16);
      var oldH = hash.slice(0);
      hash = hash.slice(0, 8);
      for (i = 0; i < 64; i++) {
        var w15 = w[i - 15], w2 = w[i - 2];
        var a = hash[0], e = hash[4];
        var t1 = hash[7] + (rr(6, e) ^ rr(11, e) ^ rr(25, e)) + ((e & hash[5]) ^ ((~e) & hash[6])) + k[i] +
          (w[i] = (i < 16) ? w[i] : (w[i - 16] + (rr(7, w15) ^ rr(18, w15) ^ (w15 >>> 3)) + w[i - 7] + (rr(17, w2) ^ rr(19, w2) ^ (w2 >>> 10))) | 0);
        var t2 = (rr(2, a) ^ rr(13, a) ^ rr(22, a)) + ((a & hash[1]) ^ (a & hash[2]) ^ (hash[1] & hash[2]));
        hash = [(t1 + t2) | 0].concat(hash);
        hash[4] = (hash[4] + t1) | 0;
      }
      for (i = 0; i < 8; i++) hash[i] = (hash[i] + oldH[i]) | 0;
    }
    for (i = 0; i < 8; i++) {
      for (j = 3; j + 1; j--) {
        var b = (hash[i] >> (j * 8)) & 255;
        res += (b < 16 ? '0' : '') + b.toString(16);
      }
    }
    return res;
  }

  async function _hashPin(pin, saltB64) {
    var raw = String(saltB64) + ':' + String(pin);
    if (root.crypto && root.crypto.subtle) {
      var data = new TextEncoder().encode(raw);
      var buf = await root.crypto.subtle.digest('SHA-256', data);
      return _bytesToB64(new Uint8Array(buf));
    }
    return 'js:' + _sha256FallbackHex(raw);
  }

  function _randomBytes(n) {
    var arr = new Uint8Array(n);
    if (root.crypto && typeof root.crypto.getRandomValues === 'function') {
      root.crypto.getRandomValues(arr);
    } else {
      for (var i = 0; i < n; i++) arr[i] = Math.floor(Math.random() * 256);
    }
    return arr;
  }

  async function enablePinLock(pin) {
    var clean = String(pin || '').trim();
    if (!/^\d{4,6}$/.test(clean)) {
      throw new Error('PIN must be 4 to 6 digits.');
    }
    var saltB64 = _bytesToB64(_randomBytes(16));
    var hashB64 = await _hashPin(clean, saltB64);
    var prev = _loadLockConfig() || {};
    _saveLockConfig({
      enabled: true,
      pinSalt: saltB64,
      pinHash: hashB64,
      credId: prev.credId || ''
    });
    return true;
  }

  async function verifyPin(pin) {
    var cfg = _loadLockConfig();
    if (!cfg) return false;
    var hashB64 = await _hashPin(String(pin || '').trim(), cfg.pinSalt);
    return hashB64 === cfg.pinHash;
  }

  async function enableBiometricLock() {
    var cfg = _loadLockConfig();
    if (!cfg) throw new Error('Set a PIN first as a fallback.');
    if (!root.PublicKeyCredential || !navigator.credentials || !navigator.credentials.create) {
      throw new Error('Biometric unlock is not supported on this device/browser.');
    }
    var userBytes = new TextEncoder().encode(_getCurrentUser());
    var cred = await navigator.credentials.create({
      publicKey: {
        challenge: _randomBytes(32),
        rp: { name: 'Family ERP Portal' },
        user: {
          id: userBytes,
          name: _getCurrentUser(),
          displayName: _getCurrentUser()
        },
        pubKeyCredParams: [{ type: 'public-key', alg: -7 }, { type: 'public-key', alg: -257 }],
        authenticatorSelection: { authenticatorAttachment: 'platform', userVerification: 'required' },
        timeout: 60000,
        attestation: 'none'
      }
    });
    if (!cred || !cred.rawId) throw new Error('Biometric setup cancelled.');
    cfg.credId = _bytesToB64(new Uint8Array(cred.rawId));
    _saveLockConfig(cfg);
    return true;
  }

  async function verifyBiometric() {
    var cfg = _loadLockConfig();
    if (!cfg || !cfg.credId || !navigator.credentials || !navigator.credentials.get) return false;
    try {
      var assertion = await navigator.credentials.get({
        publicKey: {
          challenge: _randomBytes(32),
          allowCredentials: [{ type: 'public-key', id: _b64ToBytes(cfg.credId) }],
          userVerification: 'required',
          timeout: 60000
        }
      });
      return Boolean(assertion);
    } catch (_) {
      return false;
    }
  }

  function disableAppLock() {
    _saveLockConfig(null);
    _removeLockOverlay();
  }

  function _removeLockOverlay() {
    if (typeof document === 'undefined') return;
    var ov = document.getElementById('family-portal-lock-overlay');
    if (ov) ov.remove();
  }

  function showLockScreen() {
    if (typeof document === 'undefined' || !document.body) return;
    var cfg = _loadLockConfig();
    if (!cfg) return;
    if (document.getElementById('family-portal-lock-overlay')) return;

    var ov = document.createElement('div');
    ov.id = 'family-portal-lock-overlay';
    ov.style.cssText = [
      'position:fixed',
      'inset:0',
      'z-index:99999',
      'display:flex',
      'align-items:center',
      'justify-content:center',
      'padding:16px',
      'background:rgba(15,23,42,0.88)',
      'backdrop-filter:blur(14px)',
      '-webkit-backdrop-filter:blur(14px)'
    ].join(';');

    var hasBio = Boolean(cfg.credId && navigator.credentials && navigator.credentials.get);
    ov.innerHTML =
      '<div style="width:100%;max-width:340px;background:#1e293b;color:#f8fafc;border:1px solid rgba(148,163,184,0.25);border-radius:16px;padding:24px;text-align:center;box-shadow:0 12px 40px rgba(0,0,0,0.45);">' +
        '<div style="font-size:1.15rem;font-weight:700;margin-bottom:4px;">Family ERP Locked</div>' +
        '<div style="font-size:0.82rem;color:#94a3b8;margin-bottom:16px;">Enter your PIN' + (hasBio ? ' or use biometrics' : '') + ' to unlock</div>' +
        '<input id="fp-lock-pin" type="password" inputmode="numeric" maxlength="6" autocomplete="off" placeholder="••••" ' +
          'style="width:100%;padding:12px;font-size:1.25rem;letter-spacing:0.35em;text-align:center;border-radius:10px;border:1px solid #475569;background:#0f172a;color:#f8fafc;margin-bottom:10px;">' +
        '<div id="fp-lock-err" style="min-height:1.1em;font-size:0.78rem;color:#fb7185;margin-bottom:8px;"></div>' +
        '<button id="fp-lock-unlock" type="button" style="width:100%;padding:10px;border:none;border-radius:10px;background:#2563eb;color:#fff;font-weight:700;font-size:0.95rem;cursor:pointer;margin-bottom:8px;">Unlock</button>' +
        (hasBio
          ? '<button id="fp-lock-bio" type="button" style="width:100%;padding:10px;border:1px solid #475569;border-radius:10px;background:transparent;color:#e2e8f0;font-weight:600;font-size:0.88rem;cursor:pointer;margin-bottom:8px;">Use Biometrics</button>'
          : '') +
        '<button id="fp-lock-signout" type="button" style="background:none;border:none;color:#94a3b8;font-size:0.78rem;cursor:pointer;text-decoration:underline;margin-top:4px;">Forgot PIN? Sign out &amp; clear cache</button>' +
      '</div>';
    document.body.appendChild(ov);

    var inp = ov.querySelector('#fp-lock-pin');
    var errEl = ov.querySelector('#fp-lock-err');
    var unlockBtn = ov.querySelector('#fp-lock-unlock');
    var bioBtn = ov.querySelector('#fp-lock-bio');
    var signoutBtn = ov.querySelector('#fp-lock-signout');

    async function _tryPin() {
      errEl.textContent = '';
      var ok = await verifyPin(inp.value);
      if (ok) {
        _removeLockOverlay();
      } else {
        errEl.textContent = 'Incorrect PIN';
        inp.value = '';
        inp.focus();
      }
    }

    unlockBtn.addEventListener('click', _tryPin);
    inp.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') _tryPin(); });
    if (bioBtn) {
      bioBtn.addEventListener('click', async function () {
        errEl.textContent = '';
        var ok = await verifyBiometric();
        if (ok) _removeLockOverlay();
        else errEl.textContent = 'Biometric unlock cancelled or failed.';
      });
    }
    signoutBtn.addEventListener('click', async function () {
      disableAppLock();
      await clearLocalCache();
      if (typeof root.doLogout === 'function') root.doLogout();
      else root.location.href = '/login';
    });
    setTimeout(function () { try { inp.focus(); } catch (_) {} }, 50);
  }

  function openLockSettings() {
    if (typeof document === 'undefined' || !document.body) return;
    var existing = document.getElementById('family-portal-lock-settings');
    if (existing) existing.remove();
    var cfg = _loadLockConfig();
    var ov = document.createElement('div');
    ov.id = 'family-portal-lock-settings';
    ov.style.cssText = 'position:fixed;inset:0;z-index:99998;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(15,23,42,0.55);';
    ov.innerHTML =
      '<div style="width:100%;max-width:340px;background:#fff;color:#0f172a;border-radius:14px;padding:20px;box-shadow:0 12px 32px rgba(15,23,42,0.25);">' +
        '<div style="font-size:1rem;font-weight:700;margin-bottom:6px;">App Lock (PIN / Biometrics)</div>' +
        '<div style="font-size:0.78rem;color:#64748b;margin-bottom:12px;">Protects offline cached balances on this device. Status: <strong>' + (cfg ? 'Enabled' : 'Off') + '</strong></div>' +
        '<input id="fp-set-pin" type="password" inputmode="numeric" maxlength="6" placeholder="New 4–6 digit PIN" style="width:100%;padding:10px;border:1px solid #cbd5e1;border-radius:9px;margin-bottom:8px;font-size:0.95rem;">' +
        '<div id="fp-set-msg" style="min-height:1.1em;font-size:0.78rem;margin-bottom:8px;"></div>' +
        '<button id="fp-set-save" type="button" style="width:100%;padding:9px;border:none;border-radius:9px;background:#1e3a8a;color:#fff;font-weight:600;cursor:pointer;margin-bottom:6px;">' + (cfg ? 'Update PIN' : 'Enable PIN Lock') + '</button>' +
        '<button id="fp-set-bio" type="button" style="width:100%;padding:9px;border:1px solid #cbd5e1;border-radius:9px;background:#f8fafc;color:#0f172a;font-weight:600;cursor:pointer;margin-bottom:6px;">' + (cfg && cfg.credId ? 'Re-register Biometrics' : 'Enable Biometrics') + '</button>' +
        (cfg ? '<button id="fp-set-off" type="button" style="width:100%;padding:8px;border:none;border-radius:9px;background:#fee2e2;color:#b91c1c;font-weight:600;cursor:pointer;margin-bottom:6px;">Disable App Lock</button>' : '') +
        '<button id="fp-set-close" type="button" style="width:100%;padding:7px;border:none;background:transparent;color:#64748b;font-weight:600;cursor:pointer;">Close</button>' +
      '</div>';
    document.body.appendChild(ov);
    var msgEl = ov.querySelector('#fp-set-msg');
    ov.querySelector('#fp-set-save').addEventListener('click', async function () {
      try {
        await enablePinLock(ov.querySelector('#fp-set-pin').value);
        msgEl.style.color = '#15803d';
        msgEl.textContent = 'PIN lock enabled on this device.';
      } catch (err) {
        msgEl.style.color = '#b91c1c';
        msgEl.textContent = err.message || 'Could not enable PIN lock.';
      }
    });
    ov.querySelector('#fp-set-bio').addEventListener('click', async function () {
      try {
        await enableBiometricLock();
        msgEl.style.color = '#15803d';
        msgEl.textContent = 'Biometric unlock enabled.';
      } catch (err) {
        msgEl.style.color = '#b91c1c';
        msgEl.textContent = err.message || 'Could not enable biometrics.';
      }
    });
    var offBtn = ov.querySelector('#fp-set-off');
    if (offBtn) {
      offBtn.addEventListener('click', function () {
        disableAppLock();
        ov.remove();
        toast('App lock disabled', 'info');
      });
    }
    ov.querySelector('#fp-set-close').addEventListener('click', function () { ov.remove(); });
  }

  if (typeof document !== 'undefined') {
    var _bootLock = function () {
      if (_loadLockConfig()) showLockScreen();
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _bootLock);
    else _bootLock();

    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'hidden') {
        _lockHiddenAt = Date.now();
      } else if (document.visibilityState === 'visible') {
        if (_lockHiddenAt && (Date.now() - _lockHiddenAt > _LOCK_AUTO_MS) && _loadLockConfig()) {
          showLockScreen();
        }
        flushOutbox();
      }
    });
  }

  // Handle Web Share Target handoff (/family?shared=1) from sw.js
  function _consumeSharedStatement() {
    if (typeof root.location === 'undefined' || typeof indexedDB === 'undefined') return;
    if (!/[?&]shared=1(?:&|$)/.test(root.location.search || '')) return;
    try {
      var cleanUrl = root.location.pathname + (root.location.search || '').replace(/([?&])shared=1(&|$)/, function (_, p1, p2) {
        return (p1 === '?' && p2 === '&') ? '?' : (p2 === '&' ? p1 : '');
      }) + (root.location.hash || '');
      if (root.history && typeof root.history.replaceState === 'function') {
        root.history.replaceState(null, '', cleanUrl || '/family');
      }
    } catch (_) {}

    var req = indexedDB.open('family_erp_shared_files', 1);
    req.onsuccess = function () {
      var db = req.result;
      if (!db.objectStoreNames.contains('pending')) return;
      try {
        var tx = db.transaction('pending', 'readwrite');
        var store = tx.objectStore('pending');
        var getReq = store.get('latest');
        getReq.onsuccess = function () {
          var rec = getReq.result;
          store.delete('latest');
          if (!rec || !rec.blob) return;
          var applyFile = function () {
            if (typeof root.openUploadStatementModal === 'function') {
              root.openUploadStatementModal();
            }
            setTimeout(function () {
              var inp = document.getElementById('us-file');
              if (inp && typeof DataTransfer !== 'undefined') {
                var dt = new DataTransfer();
                var f = (rec.blob instanceof File) ? rec.blob : new File([rec.blob], rec.name || 'shared-statement.pdf', { type: rec.type || 'application/pdf' });
                dt.items.add(f);
                inp.files = dt.files;
                if (typeof root.updateStatementDropLabel === 'function') root.updateStatementDropLabel(inp);
              }
              toast('Shared statement ready — select a rule and tap Upload & Parse.', 'info');
            }, 180);
          };
          if (typeof root.openUploadStatementModal === 'function') applyFile();
          else setTimeout(applyFile, 600);
        };
      } catch (_) {}
    };
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _consumeSharedStatement);
    else _consumeSharedStatement();
  }

  // Lightweight pull-to-refresh disabled on index.html (handled by portal_extras.js #ptr-indicator)
  if (typeof document !== 'undefined' && typeof root.addEventListener === 'function' && !document.getElementById('ptr-indicator')) {
    var _ptrStartY = null;
    var _ptrTriggered = false;
    document.addEventListener('touchstart', function (ev) {
      if (root.scrollY > 0 || !ev.touches || ev.touches.length !== 1) { _ptrStartY = null; return; }
      if (document.querySelector('.modal.show, .modal-backdrop.open, dialog[open]')) { _ptrStartY = null; return; }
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
      _updateHeaderSyncIndicator('offline', 'Offline');
    });
    root.addEventListener('online', function () {
      _setOfflinePill('online', 'Back online');
      _lastSyncedAt = Date.now();
      _updateHeaderSyncIndicator('online');
      flushOutbox();
    });
  }
  if (typeof document !== 'undefined') {
    var _initSyncBadge = function () { _updateHeaderSyncIndicator(); };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _initSyncBadge);
    else _initSyncBadge();
    setInterval(_initSyncBadge, 60000);
  }

  var _rawFetch = (typeof root.fetch === 'function') ? root.fetch.bind(root) : null;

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
      var r = await (_rawFetch || fetch)(url, {
        method: httpMethod,
        headers: headers,
        credentials: opts.credentials || 'same-origin',
        body: (httpMethod === 'GET' || httpMethod === 'HEAD') ? undefined : body
      });
      var json = {};
      try { json = await r.json(); } catch (_) { json = {}; }
      var ok = Boolean(r.ok && !json.exc);
      if (r.status === 401 || r.status === 403) {
        // Session expired or revoked: wipe read cache and SW shell caches immediately
        clearLocalCache();
        try {
          if (typeof navigator !== 'undefined' && navigator.serviceWorker && navigator.serviceWorker.controller) {
            navigator.serviceWorker.controller.postMessage({ type: 'CLEAR_CACHE' });
          }
        } catch (_) {}
      }
      if (ok && cacheable) {
        _lastSyncedAt = Date.now();
        _cacheSet(key, opts.company, json.message, json);
        if (typeof navigator !== 'undefined' && navigator.onLine !== false) {
          _setOfflinePill('hidden');
          _updateHeaderSyncIndicator('online');
        }
      } else if (ok && httpMethod !== 'GET' && httpMethod !== 'HEAD') {
        _lastSyncedAt = Date.now();
        _cacheClearCompany(opts.company);
        _updateHeaderSyncIndicator('online');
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
          _updateHeaderSyncIndicator('offline', tStr ? ('Cached ' + tStr) : 'Cached');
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

  // Transparently cache same-origin safe GET /api/method/family_erp.api.* calls made via raw window.fetch()
  // so legacy call sites (like tag breakdowns, reports, ledgers) also work seamlessly offline/cached.
  if (_rawFetch && !root.__familyFetchWrapped) {
    root.__familyFetchWrapped = true;
    root.fetch = async function (input, init) {
      var urlStr = (typeof input === 'string') ? input : ((input && input.url) ? String(input.url) : '');
      var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      var sameOrigin = !/^https?:/i.test(urlStr) || (typeof root.location !== 'undefined' && urlStr.indexOf(root.location.origin) === 0);
      var cacheable = sameOrigin && _isCacheableGet(method, urlStr, urlStr, {});
      var key = cacheable ? _cacheKey(urlStr, '') : '';
      try {
        var resp = await _rawFetch(input, init);
        if (resp && (resp.status === 401 || resp.status === 403)) {
          clearLocalCache();
          try {
            if (typeof navigator !== 'undefined' && navigator.serviceWorker && navigator.serviceWorker.controller) {
              navigator.serviceWorker.controller.postMessage({ type: 'CLEAR_CACHE' });
            }
          } catch (_) {}
        } else if (cacheable && resp && (resp.status === 502 || resp.status === 503 || resp.status === 504)) {
          var gwCached = await _cacheGet(key);
          if (gwCached && gwCached.json !== undefined) {
            var gwTStr = _formatCacheTime(gwCached.ts);
            _setOfflinePill('offline', gwTStr ? ('Cached · ' + gwTStr) : 'Showing cached data');
            _updateHeaderSyncIndicator('offline', gwTStr ? ('Cached ' + gwTStr) : 'Cached');
            return new Response(JSON.stringify(gwCached.json), {
              status: 200,
              headers: { 'Content-Type': 'application/json', 'X-Family-Cache': '1' }
            });
          }
        } else if (cacheable && resp && resp.ok) {
          _lastSyncedAt = Date.now();
          _updateHeaderSyncIndicator('online');
          resp.clone().json().then(function (json) {
            if (json && !json.exc) {
              _cacheSet(key, '', json.message, json);
            }
          }).catch(function () {});
        } else if (sameOrigin && resp && resp.ok && method !== 'GET' && method !== 'HEAD' && urlStr.indexOf('/api/method/family_erp.api.') >= 0) {
          _lastSyncedAt = Date.now();
          _cacheClearCompany('');
          _updateHeaderSyncIndicator('online');
        }
        return resp;
      } catch (err) {
        if (cacheable) {
          var cached = await _cacheGet(key);
          if (cached && cached.json !== undefined) {
            var tStr = _formatCacheTime(cached.ts);
            _setOfflinePill('offline', tStr ? ('Offline · cached ' + tStr) : 'Offline · showing cached data');
            _updateHeaderSyncIndicator('offline', tStr ? ('Cached ' + tStr) : 'Cached');
            return new Response(JSON.stringify(cached.json), {
              status: 200,
              headers: { 'Content-Type': 'application/json', 'X-Family-Cache': '1' }
            });
          }
        }
        throw err;
      }
    };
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
    refreshFromServer: refreshFromServer,
    queueAction: queueAction,
    flushOutbox: flushOutbox,
    appLock: {
      isEnabled: function () { return Boolean(_loadLockConfig()); },
      enablePin: enablePinLock,
      enableBiometric: enableBiometricLock,
      verifyPin: verifyPin,
      verifyBiometric: verifyBiometric,
      disable: disableAppLock,
      lock: showLockScreen,
      openSettings: openLockSettings
    },
    cache: {
      get: function (key, maxAgeMs) { return _cacheGet(key, maxAgeMs); },
      set: function (key, data, json, company) { return _cacheSet(key, company, data, json); },
      clearCompany: _cacheClearCompany,
      clear: clearLocalCache
    }
  };
})(typeof window !== 'undefined' ? window : globalThis);
