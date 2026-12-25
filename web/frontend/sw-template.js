/* Generated with a content-derived version by Vite. Only app shell assets belong here. */
const FILES = __PRECACHE_FILES__;
const VERSION = '__BUILD_VERSION__';
const ROOT = self.registration.scope;
const PREFIX = `easel-shell:${ROOT}:`;
const CACHE = PREFIX + VERSION;
const URLS = FILES.map(path => new URL(path, ROOT).href);
const validSession = id => typeof id === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(id);

self.addEventListener('push', event => {
  const data = event.data?.json();
  if (data?.type !== 'chat-complete') return;
  event.waitUntil(self.registration.showNotification('Easel · 本轮对话已结束', {
    body: '轻点查看结果', icon: new URL('app-icon.png?v=lime-1', ROOT).href,
    tag: 'chat-' + data.turn, data: { session: data.session },
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const session = event.notification.data?.session;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window' });
    const app = windows.find(client => {
      const url = new URL(client.url);
      return url.origin + url.pathname === ROOT || url.origin + url.pathname === ROOT + 'index.html';
    });
    if (app) {
      await app.focus();
      if (validSession(session)) app.postMessage({ type: 'OPEN_CHAT', session });
    } else {
      await self.clients.openWindow(validSession(session) ? ROOT + '#/chat/' + session : ROOT);
    }
  })());
});
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(URLS)));
});
self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith(PREFIX) && key !== CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});
self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  const root = new URL(ROOT);
  if (url.origin !== root.origin) return;
  const navigation = request.mode === 'navigate' && (url.pathname === root.pathname || url.pathname === root.pathname + 'index.html');
  // Never cache API/SSE responses, uploads, credentials or generated user files.
  if (!navigation && !URLS.includes(url.href)) return;
  const key = navigation ? ROOT : url.href;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const cached = await cache.match(key);
    return cached || fetch(request);
  })());
});
async function canUpdate(client) {
  return new Promise(resolve => {
    const channel = new MessageChannel();
    const timer = setTimeout(() => { channel.port1.close(); resolve(false); }, 2500);
    channel.port1.onmessage = event => {
      clearTimeout(timer); channel.port1.close(); resolve(event.data?.safe === true);
    };
    client.postMessage({ type: 'CAN_UPDATE' }, [channel.port2]);
  });
}
self.addEventListener('message', event => {
  if (event.data?.type === 'GET_VERSION') {
    event.ports[0]?.postMessage({ version: VERSION });
    return;
  }
  if (event.data?.type !== 'UPDATE') return;
  event.waitUntil((async () => {
    const clients = (await self.clients.matchAll({ type: 'window', includeUncontrolled: true }))
      .filter(client => client.url.startsWith(ROOT));
    const safe = (await Promise.all(clients.map(canUpdate))).every(Boolean);
    event.ports[0]?.postMessage({ safe });
    if (safe) await self.skipWaiting();
  })());
});
