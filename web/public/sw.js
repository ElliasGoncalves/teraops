/* TeraOps service worker: app-shell cache and Web Push. API responses are never cached. */
// v2: earlier versions could cache an authenticating proxy's login redirect; bumping the name drops those caches.
const CACHE = "teraops-shell-v2";
const SHELL = ["/", "/manifest.webmanifest", "/icons/icon.svg", "/icons/icon-192.png", "/icons/icon-512.png"];

// Behind an authenticating proxy (Cloudflare Access) an expired session turns any request into a redirect to
// the proxy's login page. Only a direct, successful, same-origin response may be cached, or the offline shell
// and the icons would be replaced by that redirect.
function cacheable(resp) {
  return resp && resp.ok && resp.type === "basic" && !resp.redirected;
}

function put(key, resp) {
  if (!cacheable(resp)) return;
  const copy = resp.clone();
  caches.open(CACHE).then((c) => c.put(key, copy));
}

self.addEventListener("install", (event) => {
  // Same-origin requests carry the proxy's cookie (credentials "same-origin"). A shell file that cannot be
  // fetched does not block the install: it is cached on first use instead.
  event.waitUntil(
    caches.open(CACHE)
      .then((c) => Promise.all(SHELL.map((path) =>
        fetch(path, { credentials: "same-origin", redirect: "error" })
          .then((resp) => (cacheable(resp) ? c.put(path, resp) : undefined))
          .catch(() => undefined))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/v1/") || url.pathname === "/health") return; // always live

  if (req.mode === "navigate") {
    // Network first so a new version is picked up; the cached shell works offline.
    event.respondWith(
      fetch(req)
        .then((resp) => {
          put("/", resp);
          return resp;
        })
        .catch(() => caches.match("/")),
    );
    return;
  }
  if (url.pathname.startsWith("/assets/") || url.pathname.startsWith("/icons/")) {
    // Hashed build assets never change: cache first.
    event.respondWith(
      caches.match(req).then((hit) => hit || fetch(req).then((resp) => {
        put(req, resp);
        return resp;
      })),
    );
  }
});

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { title: "TeraOps", body: event.data ? event.data.text() : "" };
  }
  const title = data.title || "TeraOps alert";
  event.waitUntil(
    self.registration.showNotification(title, {
      body: data.body || "",
      tag: data.tag || undefined,
      renotify: Boolean(data.tag),
      icon: "/icons/icon-192.png",
      badge: "/icons/badge-96.png",
      data: { url: data.url || "/alerts" },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || "/alerts";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      for (const w of wins) {
        if (new URL(w.url).origin === self.location.origin) {
          w.navigate(target);
          return w.focus();
        }
      }
      return self.clients.openWindow(target);
    }),
  );
});
