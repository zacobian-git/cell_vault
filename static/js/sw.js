/* Cell Vault service worker: served at /sw.js (see routes/pwa_routes.py).
 *
 * What it does:
 * - Pages always come from the network. Lab data is never stored on the phone, which matters on shared
 *   lab phones. Without a connection the user gets the offline page instead of the browser's error page.
 * - CSS, scripts, icons and fonts are cached as they load, so the offline page and a slow network still look right.
 * - Shows push notifications (culture observation reminders) and opens the right page when one is tapped.
 *
 * Bump VERSION when this file's caching rules change; old caches are then removed.
 */
const VERSION = 'cv-2026-12-20';
const SHELL = 'shell-' + VERSION;
const ASSETS = 'assets-' + VERSION;
const OFFLINE_URL = '/offline';
const PRECACHE = [OFFLINE_URL, '/static/icons/icon-192.png', '/static/icons/badge-96.png'];
const ASSET_HOSTS = ['cdn.jsdelivr.net', 'cdnjs.cloudflare.com', 'fonts.googleapis.com', 'fonts.gstatic.com'];

self.addEventListener('install', event => {
  event.waitUntil(caches.open(SHELL).then(cache => cache.addAll(PRECACHE)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== SHELL && k !== ASSETS).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function isAsset(url) {
  if (url.origin === self.location.origin) {
    // Uploaded files (profile photos, documents) are personal: never cache them
    return url.pathname.startsWith('/static/') && !url.pathname.startsWith('/static/uploads/');
  }
  return ASSET_HOSTS.includes(url.hostname);
}

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);

  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => caches.match(OFFLINE_URL)));
    return;
  }

  if (isAsset(url)) {
    // Network first, so a deploy's new CSS shows at once; the cached copy covers a dropped connection
    event.respondWith(
      fetch(request).then(response => {
        if (response && (response.ok || response.type === 'opaque')) {
          const copy = response.clone();
          caches.open(ASSETS).then(cache => cache.put(request, copy));
        }
        return response;
      }).catch(() => caches.match(request))
    );
  }
  // Everything else (pages' JSON, downloads) goes straight to the network as usual
});

self.addEventListener('push', event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data && event.data.text() }; }
  const title = data.title || 'Cell Vault';
  event.waitUntil(self.registration.showNotification(title, {
    body: data.body || '',
    icon: '/static/icons/icon-192.png',
    badge: '/static/icons/badge-96.png',
    tag: data.tag || undefined,
    renotify: !!data.tag,
    data: { url: typeof data.url === 'string' && data.url.startsWith('/') ? data.url : '/dashboard' },
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const target = new URL(event.notification.data && event.notification.data.url || '/dashboard', self.location.origin);
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of windows) {
      if (new URL(client.url).origin === target.origin && 'focus' in client) {
        await client.focus();
        if ('navigate' in client) return client.navigate(target.href);
        return;
      }
    }
    return self.clients.openWindow(target.href);
  })());
});
