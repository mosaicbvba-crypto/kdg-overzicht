const C = "kdg-v1";
self.addEventListener("install", e => { e.waitUntil(caches.open(C).then(c => c.addAll(["./", "index.html", "icon-192.png"]))); self.skipWaiting(); });
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (u.pathname.endsWith("data.enc")) return;            // gegevens altijd vers via netwerk
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
});
