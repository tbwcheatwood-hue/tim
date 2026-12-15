/* Telemetry and Interface Module (T.I.M.) service worker. Network first, then cache. */
const CACHE = "tim-v2";

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll([
    "/",
    "/static/css/style.css",
    "/static/manifest.webmanifest",
    "/static/js/workspace.js",
    "/static/js/parts-diagrams.js",
    "/static/js/diagram-viewer.js",
    "/static/js/diagnostics.js",
    "/static/vendor/pdfjs/pdf.min.mjs",
  ])).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/ws")) return;
  if (event.request.method !== "GET") return;
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        const copy = response.clone();
        caches.open(CACHE).then((cache) => cache.put(event.request, copy)).catch(() => {});
        return response;
      })
      .catch(() => caches.match(event.request))
  );
});
