/* Syndicate — service worker.
   Держит оболочку приложения в кэше и принимает push-уведомления,
   когда приложение закрыто. Данные чатов НЕ кэшируем — они всегда
   с сервера, чтобы переписка не отставала. */
const CACHE = "syndicate-shell-v2";
const SHELL = [
  "/",
  "/static/style.css",
  "/static/app.js",
  "/manifest.webmanifest",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(SHELL).catch(() => undefined))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/ws")) return;

  event.respondWith(
    fetch(req)
      .then((res) => {
        if (res && res.ok && url.origin === self.location.origin) {
          const copy = res.clone();
          caches.open(CACHE).then((cache) => cache.put(req, copy)).catch(() => undefined);
        }
        return res;
      })
      .catch(() => caches.match(req).then((hit) => hit || caches.match("/")))
  );
});

/* ------------------------------------------------------------------ push */

/** Пришло уведомление с сервера. Если приложение открыто на экране —
 *  не мешаем: там уже всё видно и так. */
self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (_) {
    data = { title: "Синдикат", body: event.data ? event.data.text() : "" };
  }

  const title = data.title || "Синдикат";
  const body = data.body || "Новое сообщение";
  const url = data.url || "/";

  event.waitUntil((async () => {
    const clientList = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const visible = clientList.some((c) => c.visibilityState === "visible" && c.focused);
    if (visible) return;

    await self.registration.showNotification(title, {
      body,
      icon: "/static/icons/icon-192.png",
      badge: "/static/icons/icon-32.png",
      tag: data.tag || "syndicate",
      renotify: true,
      vibrate: [90, 40, 90],
      data: { url },
      lang: "ru",
      silent: false,
    });
  })());
});

/** Нажали на уведомление: открываем нужный чат. */
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || "/";

  event.waitUntil((async () => {
    const clientList = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of clientList) {
      if (client.url.startsWith(self.location.origin)) {
        await client.focus();
        client.postMessage({ type: "open", url: target });
        return;
      }
    }
    if (self.clients.openWindow) await self.clients.openWindow(target);
  })());
});
