/*
 * Telemetry and Interface Module (T.I.M.) service worker.
 *
 * Cache-first for the vendored 3D/PDF payloads, CSS, JS and icons so the shop
 * tablet keeps working with no network. Network-first with a cache fallback for
 * the two read-only JSON feeds the HUD shows (specs, maintenance). Never caches
 * the WebSocket or any writing API call.
 */
// Bump the name whenever the precached assets change: install fills the new
// cache, activate deletes the old one, so no tablet keeps stale JS or CSS.
const CACHE = "tim-v2-10";
const CACHE_PREFIX = "tim-";

const PRECACHE = [
  "/",
  "/static/css/style.css",
  "/static/manifest.webmanifest",
  "/static/js/device-extensions.js",
  "/static/js/lab3d.js",
  "/static/js/lab3d_models.js",
  "/static/js/manual-pane.js",
  "/static/vendor/three/three.module.min.js",
  "/static/vendor/three/OrbitControls.js",
  "/static/vendor/three/GLTFLoader.js",
  "/static/vendor/three/BufferGeometryUtils.js",
  "/static/vendor/pdfjs/pdf.min.mjs",
  "/static/vendor/pdfjs/pdf.worker.min.mjs",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];

const CACHE_FIRST_PREFIXES = [
  "/static/vendor/three/",
  "/static/vendor/pdfjs/",
  "/static/css/",
  "/static/js/",
  "/static/icons/",
];

function isCacheFirst(pathname) {
  if (pathname === "/static/manifest.webmanifest") return true;
  return CACHE_FIRST_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}

function isNetworkFirst(pathname) {
  return /^\/api\/devices\/[^/]+\/(specs|spec-sheet|maintenance)$/.test(pathname)
    || /^\/api\/devices\/[^/]+\/intervals$/.test(pathname);
}

async function putInCache(request, response) {
  if (!response || !response.ok || response.type === "opaque") return;
  try {
    const cache = await caches.open(CACHE);
    await cache.put(request, response.clone());
  } catch (error) {
    /* a full or unavailable cache must never break the page */
  }
}

async function cacheFirst(request) {
  const cached = await caches.match(request);
  if (cached) {
    // Refresh in the background so a shipped update arrives next visit.
    fetch(request)
      .then((response) => putInCache(request, response))
      .catch(() => {});
    return cached;
  }
  try {
    const response = await fetch(request);
    putInCache(request, response);
    return response;
  } catch (error) {
    return new Response("Offline and not cached.", {
      status: 503,
      headers: { "Content-Type": "text/plain" },
    });
  }
}

async function navigateOffline(request) {
  try {
    return await fetch(request);
  } catch (error) {
    const cached = await caches.match(request, { ignoreSearch: true });
    if (cached) return cached;
    // The library shell is precached, so a device page still opens offline.
    const shell = await caches.match("/");
    if (shell) return shell;
    return new Response("Offline and this page was never cached.", {
      status: 503,
      headers: { "Content-Type": "text/plain" },
    });
  }
}

async function networkFirst(request) {
  try {
    const response = await fetch(request);
    putInCache(request, response);
    return response;
  } catch (error) {
    const cached = await caches.match(request);
    if (cached) return cached;
    return new Response(JSON.stringify({ offline: true }), {
      status: 503,
      headers: { "Content-Type": "application/json" },
    });
  }
}

/** `/?shortcut=hud` and `/?shortcut=manual` open the first device directly. */
async function openShortcut(kind) {
  try {
    const response = await fetch("/api/devices", { cache: "no-store" });
    const devices = await response.json();
    if (Array.isArray(devices) && devices.length) {
      const id = devices[0].id;
      const target = kind === "manual"
        ? `/viewer/${id}?page=1`
        : `/devices/${id}?hud=1`;
      return Response.redirect(target, 302);
    }
  } catch (error) {
    /* fall through to the library */
  }
  return Response.redirect("/", 302);
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => Promise.allSettled(PRECACHE.map((path) => cache.add(path))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(
        keys
          .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE)
          .map((key) => caches.delete(key)),
      ))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/ws") || url.pathname.startsWith("/ws/")) return;

  if (request.mode === "navigate" && url.searchParams.get("shortcut")) {
    event.respondWith(openShortcut(url.searchParams.get("shortcut")));
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(navigateOffline(request));
    return;
  }

  if (isCacheFirst(url.pathname)) {
    event.respondWith(cacheFirst(request));
    return;
  }
  if (isNetworkFirst(url.pathname)) {
    event.respondWith(networkFirst(request));
    return;
  }
  // Everything else, including the WebSocket upgrade and other API calls,
  // stays untouched by the worker.
});
