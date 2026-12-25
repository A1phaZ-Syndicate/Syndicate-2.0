/* Syndicate — service worker.
   Держит оболочку приложения в кеше и принимает push-уведомления, когда приложение закрыто.
   Данные чатов НЕ кешируем — они всегда с сервера (их кеширует сам клиент в localStorage).

   Быстрая загрузка: файлы с номером версии (/static/app.js?v=6.67) не меняются —
   отдаём их из кеша сразу, без ожидания сети. Страницу показываем из кеша,
   а свежую версию подтягиваем в фоне (она пригодится при следующем открытии). */
const CACHE = "syndicate-shell-v63";
// Фото из переписки: держим последние 10 штук, чтобы чат открывался с теми же
// картинками сразу, без ожидания сети (и работал в метро/лифте).
const MEDIA_CACHE = "syndicate-media-v1";
const MEDIA_LIMIT = 10;
const SHELL = [
  "/",
  "/static/style.css?v=6.67",
  "/static/js/media.js?v=6.67",
  "/static/js/search.js?v=6.67",
  "/static/js/groups.js?v=6.67",
  "/static/js/settings.js?v=6.67",
  "/static/js/clock-calendar.js?v=6.67",
  "/static/js/badge.js?v=6.67",
  "/static/js/admin.js?v=6.67",
  "/static/js/channels.js?v=6.67",
  "/static/js/friendly.js?v=6.67",
  "/static/app.js?v=6.67",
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
      .then((keys) => Promise.all(
        keys.filter((k) => k !== CACHE && k !== MEDIA_CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
      // 6.46: новая версия оболочки встала — перезагружаем открытые страницы, чтобы они не остались на старой.
      // В приложении (WebView) это избавляет от «зума нет, хотя на сервере он уже есть».
      .then(() => self.clients.matchAll({ type: "window", includeUncontrolled: true }))
      .then((list) => Promise.all(list.map((c) => {
        try { return c.navigate(c.url).catch(() => undefined); } catch (_) { return undefined; }
      })))
      .catch(() => undefined)
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Фото из переписки: сначала из кеша (мгновенно), иначе из сети и запомнить.
  // Кеш — последние MEDIA_LIMIT штук, ключ без токена: /api/media/<id>.
  if (url.pathname.startsWith("/api/media/")) {
    const key = url.origin + url.pathname;
    event.respondWith((async () => {
      const cache = await caches.open(MEDIA_CACHE);
      const hit = await cache.match(key);
      if (hit) {
        // обновляем «свежесть»: переносим в конец очереди на удаление
        cache.delete(key).then(() => cache.put(key, hit.clone())).catch(() => undefined);
        return hit;
      }
      let res;
      try { res = await fetch(req); } catch (_) { return Response.error(); }
      const type = (res.headers.get("content-type") || "").toLowerCase();
      if (res.ok && type.startsWith("image/")) {
        cache.put(key, res.clone()).then(async () => {
          const keys = await cache.keys();
          for (let i = 0; i < keys.length - MEDIA_LIMIT; i++) await cache.delete(keys[i]);
        }).catch(() => undefined);
      }
      return res;
    })());
    return;
  }

  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/ws")) return;
  // 6.46: /healthz — живая проверка версии, из кеша её отдавать нельзя
  if (url.pathname === "/healthz") return;

  // Файлы с номером версии не меняются: из кеша — мгновенно, в сеть — только если лёг впервые.
  if (url.pathname.startsWith("/static/") && url.searchParams.has("v")) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE);
      const hit = await cache.match(req);
      if (hit) return hit;
      const res = await fetch(req);
      if (res && res.ok) cache.put(req, res.clone()).catch(() => undefined);
      return res;
    })());
    return;
  }

  // Страница: если сеть отвечает быстро (до 1,2 с) — берём свежую, иначе
  // показываем из кеша и подтягиваем свежую в фон. Так после обновления не
  // застревает старая вёрстка, а на медленной сети приложение всё равно
  // открывается мгновенно.
  const isNav = req.mode === "navigate";
  if (isNav) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE);
      const net = fetch(req).then((res) => {
        if (res && res.ok) cache.put("/", res.clone()).catch(() => undefined);
        return res;
      });
      const quick = await Promise.race([
        net.catch(() => null),
        new Promise((r) => setTimeout(() => r(null), 1200)),
      ]);
      if (quick) return quick;
      const hit = await cache.match("/");
      try { event.waitUntil(net.catch(() => undefined)); } catch (_) {}
      return hit || await net.catch(() => Response.error());
    })());
    return;
  }

  // Остальное: из кеша сразу, свежее — в фон на следующий раз.
  const key = req;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const hit = await cache.match(key);
    const net = fetch(req).then((res) => {
      if (res && res.ok) cache.put(key, res.clone()).catch(() => undefined);
      return res;
    });
    if (hit) {
      try { event.waitUntil(net.catch(() => undefined)); } catch (_) {}
      return hit;
    }
    try { return await net; } catch (_) { return Response.error(); }
  })());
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
