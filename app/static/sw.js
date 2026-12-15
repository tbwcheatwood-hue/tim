/*
 * Telemetry and Interface Module (T.I.M.) service worker.
 *
 * Offline-first for a garage with spotty Wi-Fi:
 * - static assets use stale-while-revalidate (instant load, refresh in the background)
 * - app shell pages and saved data (devices, specs, diagrams, manual PDFs) use
 *   network-first with a cached fallback
 * - live, backup, restore, health, and voice endpoints are never cached
 */
const VERSION = "tim-v3";
const STATIC_CACHE = VERSION;
const RUNTIME_CACHE = "tim-runtime-v3";

const PRECACHE = [
  "/",
  "/settings",
  "/static/css/style.css",
  "/static/manifest.webmanifest",
  "/static/js/workspace.js",
  "/static/js/parts-diagrams.js",
  "/static/js/diagram-viewer.js",
  "/static/js/diagnostics.js",
  "/static/js/manual-pane.js",
  "/static/vendor/pdfjs/pdf.min.mjs",
  "/static/vendor/pdfjs/pdf.worker.min.mjs",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(STATIC_CACHE)
      .then((cache) =>
        Promise.allSettled(PRECACHE.map((url) => cache.add(url))),
      )
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key.startsWith("tim-") && key !== STATIC_CACHE && key !== RUNTIME_CACHE)
            .map((key) => caches.delete(key)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

function isStaticAsset(pathname) {
  return pathname.startsWith("/static/");
}

function isAppShell(pathname) {
  return (
    pathname === "/" ||
    pathname === "/settings" ||
    /^\/devices\/\d+$/.test(pathname) ||
    /^\/viewer\/\d+$/.test(pathname)
  );
}

function isCacheableApi(pathname) {
  if (pathname.startsWith("/api/backup")) return false;
  if (pathname.startsWith("/api/health")) return false;
  if (/^\/api\/(devices|figures|manuals)\/\d+\/(telemetry|voice)\b/.test(pathname)) return false;
  return (
    pathname === "/api/devices" ||
    /^\/api\/devices\/\d+$/.test(pathname) ||
    /^\/api\/devices\/\d+\/(figures|specs)$/.test(pathname) ||
    /^\/api\/figures\/\d+$/.test(pathname) ||
    /^\/api\/manuals\/\d+\/file$/.test(pathname)
  );
}

async function staleWhileRevalidate(event, request) {
  const cache = await caches.open(STATIC_CACHE);
  const cached = await cache.match(request);
  const refresh = fetch(request)
    .then((response) => {
      if (response && response.ok) {
        cache.put(request, response.clone()).catch(() => {});
      }
      return response;
    })
    .catch(() => null);
  if (cached) {
    event.waitUntil(refresh.catch(() => {}));
    return cached;
  }
  const fresh = await refresh;
  if (fresh) return fresh;
  return new Response("Offline and not cached yet.", { status: 503, statusText: "Offline" });
}

async function networkFirst(request, cacheName) {
  const cache = await caches.open(cacheName);
  try {
    const response = await fetch(request);
    if (response && response.ok) {
      cache.put(request, response.clone()).catch(() => {});
    }
    return response;
  } catch (error) {
    const cached = await cache.match(request);
    if (cached) return cached;
    if (request.mode === "navigate") {
      const shell = await caches.match("/");
      if (shell) return shell;
    }
    if (new URL(request.url).pathname.startsWith("/api/")) {
      return new Response(JSON.stringify({ detail: "Offline and no saved copy." }), {
        status: 503,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response("Offline and no saved copy.", { status: 503, statusText: "Offline" });
  }
}

async function clearRuntimeCache() {
  const cache = await caches.open(RUNTIME_CACHE);
  const keys = await cache.keys();
  await Promise.all(keys.map((key) => cache.delete(key)));
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.method !== "GET") {
    // A change to saved data makes the cached copies stale; fetch them again next time.
    if (url.pathname.startsWith("/api/")) {
      event.respondWith(
        fetch(request).then((response) => {
          if (response && response.ok) {
            event.waitUntil(clearRuntimeCache().catch(() => {}));
          }
          return response;
        }),
      );
    }
    return;
  }
  if (url.pathname.startsWith("/ws")) return;
  if (url.pathname.startsWith("/api/")) {
    if (isCacheableApi(url.pathname)) {
      event.respondWith(networkFirst(request, RUNTIME_CACHE));
    }
    return;
  }
  if (isStaticAsset(url.pathname)) {
    event.respondWith(staleWhileRevalidate(event, request));
    return;
  }
  if (isAppShell(url.pathname)) {
    event.respondWith(networkFirst(request, STATIC_CACHE));
  }
});
