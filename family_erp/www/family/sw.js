const CACHE_NAME = 'family-portal-static-v4';
// Only cache public, non-sensitive static assets. Never cache SSR /family HTML or /api/ data.
const STATIC_URLS = [
  '/family/manifest.json',
  '/family/icon.svg',
  '/family/icon-192.png',
  '/family/icon-512.png',
  '/family/icon-maskable-512.png'
];
const STATIC_PATH_SET = new Set(STATIC_URLS);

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
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (!STATIC_PATH_SET.has(url.pathname)) return;

  event.respondWith(
    caches.match(req, { ignoreSearch: true }).then((cached) => {
      const net = fetch(req).then((res) => {
        if (res && res.ok) {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(url.pathname, clone)).catch(() => {});
        }
        return res;
      }).catch(() => cached || Response.error());
      return cached || net;
    })
  );
});
