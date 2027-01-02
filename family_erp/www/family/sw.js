const CACHE_NAME = 'family-portal-shell-v15';
const SHARE_DB_NAME = 'family_erp_shared_files';
const SHARE_STORE_NAME = 'pending';

function _stashSharedFile(file) {
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(SHARE_DB_NAME, 1);
      req.onupgradeneeded = (ev) => {
        const db = ev.target.result;
        if (!db.objectStoreNames.contains(SHARE_STORE_NAME)) {
          db.createObjectStore(SHARE_STORE_NAME, { keyPath: 'id' });
        }
      };
      req.onsuccess = () => {
        try {
          const tx = req.result.transaction(SHARE_STORE_NAME, 'readwrite');
          tx.objectStore(SHARE_STORE_NAME).put({
            id: 'latest',
            name: file.name || 'shared-statement.pdf',
            type: file.type || 'application/pdf',
            blob: file,
            ts: Date.now(),
          });
          tx.oncomplete = () => resolve(true);
          tx.onerror = () => resolve(false);
        } catch (_) {
          resolve(false);
        }
      };
      req.onerror = () => resolve(false);
    } catch (_) {
      resolve(false);
    }
  });
}
// Public static icons/manifest (stale-while-revalidate)
const STATIC_URLS = [
  '/family/manifest.json',
  '/family/icon.svg',
  '/family/icon-192.png',
  '/family/icon-512.png',
  '/family/icon-maskable-512.png'
];
const STATIC_PATH_SET = new Set(STATIC_URLS);
// App shell HTML pages cached network-first for offline cold-start (never cache /api/ or /login)
const SHELL_PATH_SET = new Set(['/family', '/family/', '/family/quick', '/family/quick/']);

function _isPortalAsset(pathname) {
  return pathname.startsWith('/assets/family_erp/js/') || pathname.startsWith('/assets/family_erp/css/');
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) =>
      Promise.allSettled(STATIC_URLS.map((u) => cache.add(u)))
    ).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'CLEAR_CACHE') {
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys.map((k) => caches.delete(k)))));
  }
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);

  // Handle Web Share Target (OS "Share PDF -> Family ERP")
  if (req.method === 'POST' && url.origin === self.location.origin && url.pathname === '/family/share-target') {
    event.respondWith((async () => {
      try {
        const fd = await req.formData();
        const file = fd.get('statement_file');
        if (file && typeof file.arrayBuffer === 'function') {
          await _stashSharedFile(file);
        }
      } catch (_) {}
      return Response.redirect('/family?shared=1', 303);
    })());
    return;
  }

  if (req.method !== 'GET') return;

  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;

  // 1. Static icons & manifest: stale-while-revalidate
  if (STATIC_PATH_SET.has(url.pathname)) {
    event.respondWith(
      caches.match(req, { ignoreSearch: true }).then((cached) => {
        const net = fetch(req).then((res) => {
          if (res && res.ok && res.type === 'basic') {
            const clone = res.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(url.pathname, clone)).catch(() => {});
          }
          return res;
        }).catch(() => cached || Response.error());
        return cached || net;
      })
    );
    return;
  }

  // 2. App shell HTML (/family, /family/quick) and portal JS/CSS: network-first, cache fallback
  if (SHELL_PATH_SET.has(url.pathname) || _isPortalAsset(url.pathname)) {
    const isShell = SHELL_PATH_SET.has(url.pathname);
    const cacheKey = isShell ? ((url.pathname.replace(/\/$/, '') || '/family') + url.search) : req.url;
    event.respondWith(
      fetch(req).then((res) => {
        const samePath = !res.redirected && (() => {
          try { return new URL(res.url).pathname === url.pathname; } catch (_) { return false; }
        })();
        if (res && res.ok && res.type === 'basic' && (!isShell || samePath)) {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(cacheKey, clone)).catch(() => {});
        }
        return res;
      }).catch(() =>
        caches.match(cacheKey, { ignoreSearch: false })
          .then((cached) => cached || Response.error())
      )
    );
  }
});
