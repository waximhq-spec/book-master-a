// Book Master service worker: the app opens instantly from the phone's own copy, then checks for a
// newer version in the background. Book data (/api/) is never cached here: it is always live.
const V = "bm-v1";
const SHELL = ["/", "/app.js", "/style.css", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(V).then((c) => Promise.allSettled(SHELL.map((u) => c.add(u)))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== V).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});

const tag = (r) => r && (r.headers.get("etag") || r.headers.get("last-modified"));
async function tell() { for (const c of await self.clients.matchAll()) c.postMessage("update"); }

async function fresh(req, key, had) {
  const res = await fetch(req);
  if (res.ok) {
    const cache = await caches.open(V);
    await cache.put(key, res.clone());
    if (had && tag(had) && tag(res) && tag(had) !== tag(res)) tell();
  }
  return res;
}

self.addEventListener("fetch", (e) => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== "GET" || u.origin !== location.origin || u.pathname.startsWith("/api/")) return;
  const key = r.mode === "navigate" ? "/" : r;
  e.respondWith((async () => {
    const hit = await (await caches.open(V)).match(key);
    if (u.pathname.startsWith("/vendor/")) return hit || fresh(r, key, null);   // big libraries that rarely change
    const net = fresh(r, key, hit);
    if (hit) { e.waitUntil(net.catch(() => {})); return hit; }                    // instant, updated for next time
    return net;
  })());
});
