// Network first, always: a new version or new data is never hidden behind the cache.
// The cache is only the fallback for when the network or the site cannot be reached.
const CACHE = "global-edge-1";
const SHELL = ["./", "data.json", "font.woff2", "manifest.webmanifest", "icon-192.png"];

self.addEventListener("install", e => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => Promise.all(SHELL.map(u =>
    fetch(u, {cache: "no-store"}).then(r => r.ok ? c.put(u, r) : null).catch(() => null)))));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k.startsWith("global-edge-") && k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  e.respondWith(networkFirst(e.request, url));
});

async function networkFirst(request, url) {
  const cache = await caches.open(CACHE);
  const key = request.mode === "navigate" ? "./" : url.origin + url.pathname;
  const saved = await cache.match(key);
  const abort = new AbortController();
  // only give up early when there is something to fall back on
  const timer = saved ? setTimeout(() => abort.abort(), 8000) : 0;
  try {
    const fresh = await fetch(url.href, {cache: "no-store", signal: abort.signal});
    const body = await fresh.blob(); // the whole file, so a half download is never saved
    const reply = new Response(body, {status: fresh.status, statusText: fresh.statusText, headers: fresh.headers});
    if (fresh.ok) {
      await cache.put(key, reply.clone()).catch(() => {});
      return reply;
    }
    return saved ? marked(saved) : reply;
  } catch (err) {
    if (saved) return marked(saved);
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

async function marked(response) {
  const headers = new Headers(response.headers);
  headers.set("x-ge-cached", "1");
  return new Response(await response.blob(), {status: 200, headers});
}
