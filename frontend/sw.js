/* 民宿推荐 PWA Service Worker：静态资源缓存优先、API 网络优先，离线只回退已缓存页面。
 * 不缓存 /api/、/api/im/ws、/uploads/（图片由 Nginx 单独缓存），避免陈旧业务数据。
 */
const CACHE = 'homestay-v1';
const SHELL = [
  '/', '/index.html', '/login.html', '/pay.html', '/admin.html',
  '/config.js', '/manifest.webmanifest', '/icon.svg'
];

self.addEventListener('install', function (e) {
  e.waitUntil(caches.open(CACHE).then(function (c) {
    return c.addAll(SHELL);
  }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener('activate', function (e) {
  e.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (k) { return k !== CACHE; })
      .map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});

self.addEventListener('fetch', function (e) {
  const url = new URL(e.request.url);
  if (url.origin !== self.location.origin) return;          // 外部资源（地图 SDK）交给浏览器
  if (e.request.method !== 'GET') return;                   // 写请求 never cache
  if (url.pathname.indexOf('/api/') === 0 || url.pathname.indexOf('/uploads/') === 0) return;

  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(function () {
      return caches.match('/index.html');
    }));
    return;
  }
  e.respondWith(caches.match(e.request).then(function (hit) {
    if (hit) return hit;
    return fetch(e.request).then(function (resp) {
      if (resp && resp.status === 200) {
        const copy = resp.clone();
        caches.open(CACHE).then(function (c) { c.put(e.request, copy); });
      }
      return resp;
    });
  }));
});
