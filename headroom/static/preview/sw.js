/* App shell only. Pages stay network-first and library data is never cached. */
var CACHE = "headroom-shell-v8";
var SHELL = [
  "static/preview/preview.css",
  "static/preview/preview.js",
  "static/preview/icons/icon-192.png",
  "static/preview/icons/icon-512.png",
  "static/preview/icons/icon-maskable-512.png",
  "static/preview/icons/apple-touch-icon.png"
];

function scopeUrl(path) {
  return new URL(path, self.registration.scope).href;
}

self.addEventListener("install", function (event) {
  event.waitUntil(caches.open(CACHE).then(function (cache) {
    return cache.addAll(SHELL.map(scopeUrl));
  }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (event) {
  event.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (key) { return key !== CACHE; }).map(function (key) {
      return caches.delete(key);
    }));
  }).then(function () { return self.clients.claim(); }));
});

function isApi(url) {
  return url.pathname.indexOf("/api/") !== -1 || url.pathname.indexOf("/art/") !== -1;
}

function isShell(url) {
  return SHELL.some(function (path) {
    return url.pathname.indexOf("/" + path) !== -1 || url.pathname.slice(-path.length) === path;
  });
}

self.addEventListener("fetch", function (event) {
  var request = event.request;
  if (request.method !== "GET") return;
  var url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (isApi(url)) return;

  var page = request.mode === "navigate" || (request.headers.get("accept") || "").indexOf("text/html") !== -1;
  if (page) {
    event.respondWith(fetch(request));
    return;
  }
  if (!isShell(url)) return;
  event.respondWith(fetch(request).then(function (response) {
    if (response && response.ok) {
      var copy = response.clone();
      caches.open(CACHE).then(function (cache) { cache.put(request, copy); });
    }
    return response;
  }).catch(function () {
    return caches.match(request, { ignoreSearch: true });
  }));
});
