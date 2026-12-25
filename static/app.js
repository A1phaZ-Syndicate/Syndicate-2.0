/* Syndicate Messenger — клиент. Без сборщиков: открыл и понял. */
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const APP_VERSION = "6.67";
  window.__syndicateVersion = APP_VERSION;

  // Страница могла прийти из старого кеша (service worker отдаёт её из кеша) и
  // ссылаться на старый style.css. Тогда вёрстка «старая» — лечится одной
  // перезагрузкой: новый sw.js уже отдаёт свежую страницу из сети.
  (function fixStaleShell() {
    try {
      const link = document.querySelector('link[href*="style.css?v="]');
      const m = link && /[?&]v=([0-9.]+)/.exec(link.getAttribute("href") || "");
      if (m && m[1] !== APP_VERSION && sessionStorage.getItem("syndicate_shell_v") !== APP_VERSION) {
        sessionStorage.setItem("syndicate_shell_v", APP_VERSION);
        location.reload();
      }
    } catch (_) {}
  })();

  // 6.46: страница могла остаться старой — service worker отдал её из кеша, или приложение/вкладка долго
  // висели в фоне после обновления сервера. Сверяемся с сервером: /healthz отдаёт "web": "<версия>".
  // Если на сервере новее — одна перезагрузка (повтор в той же сессии не делаем, чтобы не зациклиться).
  function versionNewer(serverV, currentV) {
    const a = parseFloat(String(serverV || "").replace(",", "."));
    const b = parseFloat(String(currentV || "").replace(",", "."));
    return isFinite(a) && isFinite(b) && a > b;
  }
  function checkServerVersion() {
    if (typeof fetch !== "function") return;
    fetch("/healthz?t=" + Date.now(), { cache: "no-store" })
      .then((r) => (r && r.ok ? r.json() : null))
      .then((d) => {
        const serverV = d && d.web ? String(d.web) : "";
        if (!versionNewer(serverV, APP_VERSION)) return;
        try {
          if (sessionStorage.getItem("syndicate_shell_v") === serverV) return;
          sessionStorage.setItem("syndicate_shell_v", serverV);
        } catch (_) {}
        location.reload();
      })
      .catch(() => {});
  }
  window.__syndicateCheckVersion = checkServerVersion;
  window.__syndicateVersionNewer = versionNewer;
  checkServerVersion();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) checkServerVersion(); // вернулись в приложение из фона — проверяем ещё раз
  });

  const state = {
    token: localStorage.getItem("syndicate_token") || null,
    me: null,
    chats: [],
    activeId: null,
    people: [],
    ws: null,
    typingTimers: new Map(),
    lastTypingSent: 0,
    replyTo: null,
    pendingImage: null,
    pendingFile: null,
    authMode: "login",
    openSeq: 0,
    currentMessages: [],
    searchTimer: null,
    selectMode: false,     // 6.44: выбор нескольких сообщений
    selectedIds: new Set(),
    newFrom: null,         // 6.58: до какого id всё прочитано — где рисовать «Новые сообщения»
  };

  /* ---- что помним на устройстве между запусками ----
     Чтобы приложение открывалось сразу, не дожидаясь сети: профиль, список чатов,
     последние сообщения каждого чата и место, где читали переписку. */
  const K = {
    me: "syndicate_me",
    chats: "syndicate_chats",
    msgs: (id) => "syndicate_msgs_" + id,
    pos: (id) => "syndicate_pos_" + id,
  };
  function cacheGet(key) {
    try { const raw = localStorage.getItem(key); return raw ? JSON.parse(raw) : null; } catch (_) { return null; }
  }
  function cacheSet(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) {}
  }
  function cacheClear() {
    try {
      for (const k of Object.keys(localStorage)) {
        if (k === K.me || k === K.chats ||
            k.startsWith("syndicate_msgs_") || k.startsWith("syndicate_pos_") ||
            k.startsWith("syndicate_draft_") || k.startsWith("syndicate_outbox_")) {
          localStorage.removeItem(k);
        }
      }
    } catch (_) {}
  }

  async function api(path, options = {}) {
    const opts = { method: options.method || "GET", headers: {} };
    if (state.token) opts.headers.Authorization = "Bearer " + state.token;
    if (options.body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(options.body);
    }
    // 6.37: необязательный таймаут запроса — чтобы ожидание не длилось вечно, если сервер молчит.
    let timer = null;
    if (options.timeout) {
      const ctrl = new AbortController();
      opts.signal = ctrl.signal;
      timer = setTimeout(() => ctrl.abort(), options.timeout);
    }
    let res;
    try {
      res = await fetch(path, opts);
    } catch (ex) {
      if (ex && ex.name === "AbortError") throw new Error("Сервер не ответил вовремя — попробуй ещё раз");
      throw new Error("Нет связи с сервером");
    } finally {
      if (timer) clearTimeout(timer);
    }
    const data = await res.json().catch(() => null);
    if (res.status === 401) {
      const isAuthCall = path === "/api/login" || path === "/api/register";
      if (!isAuthCall && state.token) {
        logout();
        throw new Error("Сессия истекла, войди заново");
      }
      throw new Error((data && data.detail) || "Неверный логин или пароль");
    }
    if (!res.ok) throw new Error((data && data.detail) || "Ошибка сети");
    return data;
  }

  /* ---------------------------------------------------- вложения: сохранить / переслать */

  let toastTimer = null;
  // 6.58: технические ошибки — по-человечески
  function friendlyError(text) {
    const t = String(text || "");
    if (/канал не ответил|мост не ответил|timed out|timeout/i.test(t)) return "Telegram сейчас не отвечает — попробуем ещё раз через минуту.";
    if (/постов не видно/i.test(t)) return "В канале пока не видно постов — проверь имя канала или загляни позже.";
    if (/Failed to fetch|NetworkError|network/i.test(t)) return "Нет связи с сервером — проверь интернет и попробуй ещё раз.";
    return t;
  }

  function toast(text, kind) {
    const el = $("#toast");
    if (!el) return;
    el.textContent = String(text || "");
    el.className = "toast" + (kind ? " " + kind : "");
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  /* Вложения (размеры, сохранение, сжатие фото, загрузка файла) — в static/js/media.js.
     Функции приходят из модуля при установке (см. конец файла). */
  let fmtSize, saveMedia, copyText, resizePhotoFile, uploadChatFile;

  // Короткая подпись сообщения для списка чатов и push («Фото», «Файл: …»).
  // 6.38: короткое слово для вложения — «Фото», «Видео», «Файл: …».
  function mediaWord(media) {
    if (!media) return "Фото";
    if (media.kind === "video") return "Видео";
    if (media.kind === "audio") return "Голосовое";   // 6.58
    if (media.kind === "file") return "Файл: " + (media.name || "");
    return "Фото";
  }

  function msgPreview(m) {
    if (!m) return "";
    if (m.text) return m.text;
    if (m.media) return mediaWord(m.media);
    return "";
  }

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));

  const initials = (name) => {
    const parts = String(name || "?").trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return "?";
    return (parts[0][0] + (parts[1] ? parts[1][0] : "")).toUpperCase();
  };

  // 6.37: колокольчик — вектор, а не эмодзи. Эмодзи в системных шрифтах сидит на разных
  // базовых линиях и вылезает из центра рамки, а SVG центрируется самой вёрсткой.
  const BELL_SVG = '<svg class="icon-bell" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
    '<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"></path>' +
    '<path d="M13.73 21a2 2 0 0 1-3.46 0"></path></svg>';
  const BELL_OFF_SVG = '<svg class="icon-bell icon-bell-off" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
    '<path d="M13.73 21a2 2 0 0 1-3.46 0"></path>' +
    '<path d="M18.63 13A17.89 17.89 0 0 1 18 8"></path>' +
    '<path d="M6.26 6.26A5.86 5.86 0 0 0 6 8c0 7-3 9-3 9h14"></path>' +
    '<path d="M18 8a6 6 0 0 0-9.33-5"></path>' +
    '<path d="m1 1 22 22"></path></svg>';

  const fmtTime = (ts) => new Date(ts * 1000)
    .toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });

  const dayLabel = (ts) => {
    const d = new Date(ts * 1000);
    const today = new Date();
    const yesterday = new Date(Date.now() - 864e5);
    const same = (a, b) => a.toDateString() === b.toDateString();
    if (same(d, today)) return "Сегодня";
    if (same(d, yesterday)) return "Вчера";
    return d.toLocaleDateString("ru-RU", { day: "numeric", month: "long" });
  };

  const listTime = (ts) => {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    if (d.toDateString() === new Date().toDateString()) return fmtTime(ts);
    return d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit" });
  };

  const otherMembers = (chat) => chat.members.filter((m) => m.id !== state.me.id);
  const otherMember = (chat) => otherMembers(chat)[0] || null;

  const plural = (n, one, few, many) => {
    const m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
    return many;
  };

  // Канал — это группа, в которой писать могут только администраторы.
  const channelAdmin = (chat) => !!chat && (chat.created_by === state.me.id || chat.my_role === "admin");
  // 6.52: подписчик личного тематического канала тоже видит «⋯» — там карточка канала (только чтение)
  // и кнопка «Отписаться». Официальные каналы подписчикам по-прежнему не управляются.
  const canManageGroup = (chat) => !!chat && chat.type === "group" && (!chat.is_channel || channelAdmin(chat) || !!chat.is_personal_channel);

  function refreshChannelUi(chat) {
    // 6.42: личный тематический канал — только просмотр постов, даже для владельца и администратора:
    // писать в него нельзя никому. Официальный канал — как раньше: подписчику нельзя, админу можно.
    const personal = !!(chat && chat.is_personal_channel);
    const readOnly = !!(chat && chat.is_channel && (personal || !channelAdmin(chat)));
    document.querySelector(".composer")?.classList.toggle("hidden", readOnly);
    const note = $("#channel-readonly");
    if (note) {
      note.textContent = personal
        ? "📢 Личный канал — только просмотр постов"
        : "📢 В канале пишут только администраторы";
      note.classList.toggle("hidden", !readOnly);
    }
    const leave = $("#btn-leave-chat");
    if (leave) leave.textContent = chat && chat.is_channel ? "Отписаться" : "Покинуть";
    // 6.37: «⟳» в шапке — только у тематических каналов (ручное обновление ленты).
    const refresh = $("#btn-chat-refresh");
    if (refresh) refresh.classList.toggle("hidden", !(chat && chat.is_channel));
    resetChanPull();
  }

  // Версия 6.37: ручное обновление тематического канала — кнопка «⟳» в шапке и «потянуть ленту вниз».
  // Сервер проверяет Telegram-источники этого канала прямо сейчас, не дожидаясь фоновых 5 минут.
  const channelRefresh = { busy: false };
  const chanPull = { startY: null, dist: 0, armed: false };
  const CHAN_PULL_TRIGGER = 64;   // на сколько пикселей потянуть, чтобы отпустить «в обновление»
  const CHAN_PULL_MAX = 110;      // дальше полоска не растёт
  const CHAN_PULL_HINT = "Потяни вниз, чтобы обновить";

  function paintChanPull(height, text, mode) {
    const bar = $("#chan-pull");
    const label = $("#chan-pull-text");
    if (!bar) return;
    bar.style.height = height > 0 ? Math.round(height) + "px" : "0px";
    bar.classList.toggle("on", height > 0);
    bar.classList.toggle("armed", mode === "armed");
    bar.classList.toggle("busy", mode === "busy");
    if (label && text !== undefined) label.textContent = text;
  }

  function resetChanPull() {
    chanPull.startY = null; chanPull.dist = 0; chanPull.armed = false;
    if (!channelRefresh.busy) paintChanPull(0, CHAN_PULL_HINT, "");
  }

  async function refreshChannel(chatId) {
    const id = chatId || state.activeId;
    const chat = state.chats.find((c) => c.id === id);
    if (!chat || !chat.is_channel || channelRefresh.busy) return;
    channelRefresh.busy = true;
    const btn = $("#btn-chat-refresh");
    if (btn) { btn.classList.add("spin"); btn.disabled = true; }
    paintChanPull(30, "Обновляем канал…", "busy");
    try {
      // 6.37: ждём не дольше таймаута — сервер сам отвечает «идёт в фоне», если Telegram тормозит.
      const res = await api(`/api/chats/${id}/refresh`, { method: "POST", timeout: 25000 });
      const posted = Number(res && res.posted) || 0;
      const cooldown = Number(res && res.cooldown) || 0;
      const sources = Number(res && res.sources) || 0;
      if (res && res.busy) toast("Канал уже проверяется — новые посты появятся сами");
      else if (res && res.pending) toast("Telegram отвечает медленно — проверка идёт в фоне, посты появятся сами");
      else if (cooldown > 0) toast(`Канал проверяли только что — повтори через ${cooldown} с`);
      else if (!sources) toast("У канала нет Telegram-источников — добавь в админ-панели", "error");
      else if (posted > 0) toast(posted === 1 ? "Новый пост в канале" : `Новых постов: ${posted}`);
      else toast("Канал проверен — новых постов нет");
      if (posted > 0 && state.activeId === id) await syncActiveChat();
    } catch (ex) {
      toast(friendlyError(ex && ex.message) || "Не получилось обновить канал", "error");
    } finally {
      channelRefresh.busy = false;
      if (btn) { btn.classList.remove("spin"); btn.disabled = false; }
      paintChanPull(0, CHAN_PULL_HINT, "");
    }
  }

  // Колокольчик в шапке чата: 🔔 уведомления включены, 🔕 — отключены.
  function paintChatMute(chat) {
    const bell = $("#btn-chat-mute");
    if (!bell) return;
    const muted = !!(chat && chat.muted);
    const what = chat && chat.is_channel ? "канала" : "чата";
    bell.innerHTML = muted ? BELL_OFF_SVG : BELL_SVG;
    bell.title = muted ? `Включить уведомления ${what}` : `Отключить уведомления ${what}`;
    bell.setAttribute("aria-label", muted ? "Уведомления отключены" : "Уведомления включены");
    bell.classList.toggle("off", muted);
  }

  const chatSubtitle = (chat) => {
    if (chat.type === "group") {
      if (chat.is_channel) {
        if (chat.is_personal_channel) {
          // 6.39: личный тематический канал — вместо «подписчиков» показываем, сколько у него источников.
          // 6.52: но только владельцу. Подписчик, пришедший по ссылке, видит обычный счётчик подписчиков.
          const mine = state.me && chat.channel_owner_id === state.me.id;
          if (!mine) {
            const subs = chat.members.length;
            return "канал · " + subs + " " + plural(subs, "подписчик", "подписчика", "подписчиков");
          }
          const n = Number(chat.channel_sources) || 0;
          return "мой канал · " + n + " " + plural(n, "источник", "источника", "источников");
        }
        return "канал · " + chat.members.length + " " +
          plural(chat.members.length, "подписчик", "подписчика", "подписчиков");
      }
      return chat.members.length + " участников";
    }
    const other = otherMember(chat);
    if (!other) return "Заметки себе";   // 6.58: «Избранное» — чат с самим собой
    if (other.online) return "в сети";
    if (other.last_seen) return "был(а) " + listTime(other.last_seen);
    return "был(а) недавно";
  };

  function switchAuthTab(mode) {
    state.authMode = mode;
    document.querySelectorAll(".tab").forEach((t) => {
      t.classList.toggle("active", t.dataset.tab === mode);
    });
    $("#auth-display").classList.toggle("hidden", mode !== "register");
    // 6.54: подсказка о языке и длине логина/пароля — только при регистрации
    $("#auth-hint")?.classList.toggle("hidden", mode !== "register");
    // 6.58: «Забыли пароль?» — только на вкладке входа
    $("#auth-forgot")?.classList.toggle("hidden", mode !== "login");
    $("#auth-password").setAttribute("autocomplete", mode === "register" ? "new-password" : "current-password");
    $("#auth-submit").textContent = mode === "login" ? "Войти" : "Создать аккаунт";
    $("#auth-error").textContent = "";
  }

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => switchAuthTab(tab.dataset.tab));
  });

  $("#auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("#auth-error");
    err.textContent = "";
    const username = $("#auth-username").value.trim();
    const password = $("#auth-password").value;
    const display_name = $("#auth-display").value.trim();
    try {
      const body = state.authMode === "login"
        ? { username, password }
        : { username, password, display_name: display_name || username };
      const path = state.authMode === "login" ? "/api/login" : "/api/register";
      const data = await api(path, { method: "POST", body });
      cacheClear();
      state.token = data.token;
      localStorage.setItem("syndicate_token", data.token);
      state.me = data.user;
      cacheSet(K.me, data.user);
      // 6.58: только что вошли — онбординг новичка покажется один раз (см. friendly.js)
      try { sessionStorage.setItem("syndicate_just_authed", String(data.user.id)); } catch (_) {}
      bootWithRetry();
    } catch (ex) {
      err.textContent = ex.message;
    }
  });

  function logout() {
    localStorage.removeItem("syndicate_token");
    releaseScrollPin(false);
    cacheClear();
    try { if (window.caches) caches.delete("syndicate-media-v1"); } catch (_) {}
    state.token = null;
    state.me = null;
    state.chats = [];
    state.activeId = null;
    if (state.ws) { try { state.ws.close(); } catch (_) {} state.ws = null; }
    $("#app").classList.add("hidden");
    $("#auth-screen").classList.remove("hidden");
    window.dispatchEvent(new CustomEvent("syn:me", { detail: null }));
    if (ctx.badge) ctx.badge.update(0);
  }

  $("#btn-logout").addEventListener("click", logout);

  function showApp(me) {
    $("#auth-screen").classList.add("hidden");
    $("#app").classList.remove("hidden");
    $("#me-name").textContent = me.display_name;
    paintAvatar($("#me-avatar"), me.avatar_color, me.display_name, me.avatar);
    // 6.37: модули узнают, кто вошёл (например, кнопка администрирования — только у is_admin).
    window.dispatchEvent(new CustomEvent("syn:me", { detail: me }));
  }

  // Ссылка вида /?invite=КОД: показать группу, спросить и вступить. Работает и после входа.
  let inviteBusy = false;
  async function handleInvite() {
    if (inviteBusy || !state.token || !state.me) return;
    const params = new URLSearchParams(location.search);
    const code = params.get("invite");
    if (!code) return;
    inviteBusy = true;
    const clearParam = () => {
      params.delete("invite");
      const qs = params.toString();
      try { history.replaceState(null, "", location.pathname + (qs ? "?" + qs : "") + location.hash); } catch (_) {}
    };
    try {
      const info = await api(`/api/invites/${encodeURIComponent(code)}`);
      clearParam();
      if (info.already_member) {
        await reloadChats();
        openChat(info.chat_id);
        toast((info.is_channel ? "Вы уже подписаны на «" : "Вы уже в группе «") + info.title + "»");
        return;
      }
      // 6.52: по ссылке можно попасть и в личный тематический канал — тогда это подписка, а не «вступление».
      const what = info.is_channel
        ? `Подписаться на канал «${info.title}»? Подписчиков: ${info.members}`
        : `Вступить в группу «${info.title}»? Участников: ${info.members}`;
      if (!window.confirm(what)) return;
      const joined = await api(`/api/invites/${encodeURIComponent(code)}`, { method: "POST" });
      await reloadChats();
      if (joined && joined.chat) openChat(joined.chat.id);
      const joinedTitle = (joined && joined.chat && joined.chat.title) || info.title;
      toast(info.is_channel ? "Вы подписались на канал «" + joinedTitle + "»"
                            : "Вы вступили в группу «" + joinedTitle + "»");
    } catch (ex) {
      clearParam();
      toast(ex.message || "Приглашение недействительно", "error");
    } finally {
      inviteBusy = false;
    }
  }

  async function boot() {
    // 1. Мгновенно показываем то, что уже есть на устройстве (прошлый запуск или прошлый вход).
    if (!state.me) state.me = cacheGet(K.me);
    if (state.me) showApp(state.me);
    if (!state.chats.length) {
      const saved = cacheGet(K.chats);
      if (Array.isArray(saved)) { state.chats = saved; renderChatList(); }
    }
    // 2. Свежее с сервера — двумя запросами параллельно (одна сетевая задержка вместо двух).
    const fresh = await Promise.all([api("/api/me"), api("/api/chats")]);
    state.me = fresh[0];
    cacheSet(K.me, state.me);
    showApp(state.me);
    state.chats = fresh[1];
    cacheSet(K.chats, state.chats);
    renderChatList();
    connectWs();
    if (androidApp) {
      // «Включены» пишем, только когда система разрешает И телефон привязан к серверу.
      refreshNotifyState();
      if (androidApp.requestFcmToken) {
        try { androidApp.requestFcmToken(); } catch (_) {}
      }
    } else if (window.Notification && Notification.permission === "denied") {
      paintNotify("denied");
    } else if (window.Notification && Notification.permission === "granted") {
      // Разрешение есть, но подписки может не быть (потерялась, сменился ключ сервера,
      // сервер переустановлен) — проверяем и при необходимости подписываемся заново.
      subscribePush(false).catch(() => paintNotify("off"));
    } else {
      paintNotify("off");
    }
    handleInvite().catch(() => {});
  }

  function paintAvatar(el, color, name, url) {
    el.style.backgroundColor = color || "#527da3";
    if (url) {
      el.style.backgroundImage = `url("${url}")`;
      el.style.backgroundSize = "cover";
      el.style.backgroundPosition = "center";
      el.textContent = "";
      el.classList.add("has-photo");
    } else {
      el.style.backgroundImage = "";
      el.textContent = initials(name);
      el.classList.remove("has-photo");
    }
  }

  // Готовый кусочек разметки для аватара: фото, если оно есть, иначе инициалы.
  function avatarTag(user, fallbackName, fallbackColor) {
    const color = (user && user.avatar_color) || fallbackColor || "#527da3";
    const name = (user && user.display_name) || fallbackName || "?";
    const url = user && user.avatar;
    if (url) {
      return `<div class="avatar has-photo" style="background-color:${esc(color)};background-image:url('${esc(url)}');background-size:cover;background-position:center"></div>`;
    }
    return `<div class="avatar" style="background-color:${esc(color)}">${esc(initials(name))}</div>`;
  }

  let suppressRowClick = null;

  function unreadTotal() {
    return state.chats.reduce((n, c) => n + (Number(c.unread) || 0), 0);
  }
  function updateUnreadBadge() {
    if (state.me && ctx.badge) ctx.badge.update(unreadTotal());
  }

  /* ---- черновики и очередь исходящих (6.28) ----
     Черновик чата и неотправленные сообщения лежат на устройстве, поэтому переживают перезагрузку.
     У каждого исходящего свой client_id: сервер по нему не делает дубль, а эхо сообщения
     склеивается с локальным пузырём. */
  const DRAFT_PREFIX = "syndicate_draft_";
  const OUTBOX_PREFIX = "syndicate_outbox_";

  function draftGet(chatId) {
    try { return localStorage.getItem(DRAFT_PREFIX + chatId) || ""; } catch (_) { return ""; }
  }
  function draftSet(chatId, text) {
    if (!chatId) return;
    try {
      if (text) localStorage.setItem(DRAFT_PREFIX + chatId, text);
      else localStorage.removeItem(DRAFT_PREFIX + chatId);
    } catch (_) {}
  }

  function newClientId() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    } catch (_) {}
    return "c-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
  }

  function outboxRead(chatId) {
    try {
      const arr = JSON.parse(localStorage.getItem(OUTBOX_PREFIX + chatId) || "[]");
      return Array.isArray(arr) ? arr : [];
    } catch (_) { return []; }
  }
  function outboxWrite(chatId, entries) {
    try {
      if (entries.length) localStorage.setItem(OUTBOX_PREFIX + chatId, JSON.stringify(entries));
      else localStorage.removeItem(OUTBOX_PREFIX + chatId);
    } catch (_) {}
  }
  function outboxAdd(entry) {
    const list = outboxRead(entry.chat_id);
    list.push(entry);
    outboxWrite(entry.chat_id, list);
  }
  function outboxRemove(chatId, clientId) {
    outboxWrite(chatId, outboxRead(chatId).filter((e) => e.client_id !== clientId));
  }
  function outboxPatch(chatId, clientId, patch) {
    outboxWrite(chatId, outboxRead(chatId).map((e) => e.client_id === clientId ? Object.assign({}, e, patch) : e));
  }

  const outboxInflight = new Set();

  function outboxNode(clientId) {
    return Array.from(document.querySelectorAll("#messages .msg.msg-local"))
      .find((el) => el.dataset.cid === clientId) || null;
  }

  // Пузырь исходящего, которое ещё в пути (⏳) или не ушло («не отправлено» + «Повторить»).
  function outboxBubble(entry) {
    const wrap = document.createElement("div");
    wrap.className = "msg own msg-local" + (entry.status === "failed" ? " failed" : " pending");
    wrap.dataset.cid = entry.client_id;
    wrap.dataset.uid = state.me ? state.me.id : "";
    const av = document.createElement("div");
    av.className = "avatar";
    if (state.me) paintAvatar(av, state.me.avatar_color, state.me.display_name, state.me.avatar);
    const b = document.createElement("div");
    b.className = "bubble";
    let html = "";
    if (entry.image) html += `<div class="photo"><img src="${esc(entry.image)}" alt="Фото"></div>`;
    if (entry.text) html += `<span class="text">${esc(entry.text)}</span>`;
    if (entry.status === "failed") {
      html += `<div class="local-state"><span class="local-fail">не отправлено</span>` +
        `<button type="button" class="retry-btn">Повторить</button></div>`;
    } else {
      html += `<div class="local-state"><span class="local-wait" title="Отправляется">⏳</span></div>`;
    }
    b.innerHTML = html;
    const retry = b.querySelector(".retry-btn");
    if (retry) retry.addEventListener("click", (e) => {
      e.stopPropagation();
      outboxSend(entry.chat_id, entry.client_id);
    });
    wrap.appendChild(av);
    wrap.appendChild(b);
    return wrap;
  }

  function outboxPaint(entry) {
    if (state.activeId !== entry.chat_id) return;
    const box = $("#messages");
    if (!box) return;
    const old = outboxNode(entry.client_id);
    const node = outboxBubble(entry);
    if (old) old.replaceWith(node);
    else box.appendChild(node);
    box.scrollTop = box.scrollHeight;
    updateScrollBottomBtn();
  }

  function outboxPaintAll(chatId) {
    if (state.activeId !== chatId) return;
    const box = $("#messages");
    if (!box) return;
    for (const entry of outboxRead(chatId)) {
      if (outboxNode(entry.client_id)) continue;
      box.appendChild(outboxBubble(entry));
    }
    box.scrollTop = box.scrollHeight;
    updateScrollBottomBtn();
  }

  // Отправить (или повторить) одно сообщение из очереди. Повтор идёт с тем же client_id.
  async function outboxSend(chatId, clientId) {
    if (!state.token || outboxInflight.has(clientId)) return;
    const entry = outboxRead(chatId).find((e) => e.client_id === clientId);
    if (!entry) return;
    outboxInflight.add(clientId);
    outboxPatch(chatId, clientId, { status: "pending" });
    const pending = outboxRead(chatId).find((e) => e.client_id === clientId);
    if (pending) outboxPaint(pending);
    try {
      const body = { text: pending.text || "", client_id: clientId };
      if (pending.image) { body.image = pending.image; body.width = pending.width || 0; body.height = pending.height || 0; }
      if (pending.reply_to) body.reply_to = pending.reply_to;
      const sent = await api(`/api/chats/${chatId}/messages`, { method: "POST", body });
      outboxRemove(chatId, clientId);
      const node = outboxNode(clientId);
      if (node) node.remove();
      if (sent && sent.id) {
        const chat = state.chats.find((c) => c.id === chatId);
        if (chat) chat.last_message = sent;
        if (state.activeId === chatId) appendMessage(sent);
        renderChatList();
      }
    } catch (err) {
      outboxPatch(chatId, clientId, { status: "failed" });
      const failed = outboxRead(chatId).find((e) => e.client_id === clientId);
      if (failed) outboxPaint(failed);
    } finally {
      outboxInflight.delete(clientId);
    }
  }

  // Сеть вернулась (открылся сокет / событие online): досылаем всё, что застряло в очереди.
  function outboxFlush() {
    if (!state.token || !state.me) return;
    let chatIds = [];
    try {
      chatIds = Object.keys(localStorage)
        .filter((k) => k.startsWith(OUTBOX_PREFIX))
        .map((k) => Number(k.slice(OUTBOX_PREFIX.length)))
        .filter((id) => id > 0);
    } catch (_) { return; }
    for (const chatId of chatIds) {
      for (const entry of outboxRead(chatId)) outboxSend(chatId, entry.client_id);
    }
  }

  function renderChatList() {
    const list = $("#chat-list");
    const sorted = [...state.chats].sort((a, b) => {
      if (!!a.pinned !== !!b.pinned) return a.pinned ? -1 : 1;
      const ta = a.last_message ? a.last_message.created_at : a.created_at;
      const tb = b.last_message ? b.last_message.created_at : b.created_at;
      return tb - ta;
    });
    list.innerHTML = "";
    if (!sorted.length) {
      list.innerHTML = '<div class="empty-state" style="margin-top:40px;font-size:13px">' +
        "Пока пусто. Найди друга через поиск ↑</div>";
      updateUnreadBadge();
      return;
    }
    for (const chat of sorted) {
      const row = document.createElement("div");
      row.className = "row" + (chat.id === state.activeId ? " active" : "") +
        (chat.unread ? " unread" : "") + (chat.pinned ? " pinned" : "") +
        (chat.muted ? " muted" : "");
      row.dataset.chatId = String(chat.id);
      row.setAttribute("role", "button");
      row.setAttribute("tabindex", "0");
      if (chat.id === state.activeId) row.setAttribute("aria-current", "true");
      const last = chat.last_message;
      const title = chat.type === "direct"
        ? (otherMember(chat)?.display_name || "Чат")
        : chat.title;
      const other = chat.type === "direct" ? otherMember(chat) : null;
      const color = other ? (other.avatar_color || "#527da3") : "#5e8bb5";
      const avHtml = avatarTag(other || (chat.type === "group" ? {
        display_name: title, avatar_color: color, avatar: chat.avatar
      } : null), title, color);
      const preview = last
        ? (last.user_id === state.me.id
            ? "Ты: "
            : (chat.type === "group" ? last.author_name.split(" ")[0] + ": " : "")) + (msgPreview(last) || "Сообщение")
        : "Нет сообщений";
      const online = chat.type === "direct" && otherMember(chat)?.online;

      row.innerHTML = `
        <div class="avatar-wrap">
          ${avHtml}
          ${online ? '<div class="dot-online"></div>' : ""}
        </div>
        <div class="row-body">
          <div class="row-top">
            <div class="row-title">${chat.pinned ? '<span class="row-pin" title="Закреплён">📌</span>' : ""}${chat.is_channel ? '<span class="row-chan" title="Канал">📢</span>' : ""}${esc(title)}</div>
            <div class="row-time">${chat.muted ? '<span class="row-mute" title="Без звука">🔕</span>' : ""}${last ? listTime(last.created_at) : ""}</div>
          </div>
          <div class="row-top">
            <div class="row-sub">${esc(preview).slice(0, 120)}</div>
            ${chat.unread ? `<div class="badge">${chat.unread}</div>` : ""}
          </div>
        </div>
        <button type="button" class="row-more" title="Действия с чатом" aria-label="Действия с чатом">⋯</button>`;
      row.querySelector(".row-more").addEventListener("click", (e) => {
        e.stopPropagation();
        openChatActions(chat);
      });
      row.addEventListener("contextmenu", (e) => { e.preventDefault(); openChatActions(chat); });
      // На телефоне то же меню — долгим нажатием; после него обычный клик не открывает чат.
      let pressTimer = null;
      const pressCancel = () => { if (pressTimer) { clearTimeout(pressTimer); pressTimer = null; } };
      row.addEventListener("touchstart", () => {
        pressCancel();
        pressTimer = setTimeout(() => {
          pressTimer = null;
          suppressRowClick = chat.id;
          openChatActions(chat);
        }, 520);
      }, { passive: true });
      row.addEventListener("touchend", pressCancel);
      row.addEventListener("touchmove", pressCancel);
      row.addEventListener("touchcancel", pressCancel);
      row.addEventListener("click", () => {
        if (suppressRowClick === chat.id) { suppressRowClick = null; return; }
        openChat(chat.id);
      });
      row.addEventListener("keydown", (e) => {
        if (e.target !== row) return;
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openChat(chat.id); }
      });
      list.appendChild(row);
    }
    updateUnreadBadge();
  }

  let searchTimer = null;
  let peopleSeq = 0;

  function closePeopleSearch() {
    clearTimeout(searchTimer);
    searchTimer = null;
    peopleSeq++; // отменяем запоздавший ответ предыдущего запроса
    const panel = $("#people-search-panel");
    const input = $("#search");
    const results = $("#people");
    const button = $("#btn-search-people");
    if (input) input.value = "";
    if (results) { results.innerHTML = ""; results.classList.add("hidden"); }
    if (panel) panel.classList.add("hidden");
    if (button) {
      button.setAttribute("aria-expanded", "false");
      button.classList.remove("active");
    }
  }

  function openPeopleSearch() {
    const panel = $("#people-search-panel");
    const input = $("#search");
    const button = $("#btn-search-people");
    if (!panel || !input) return;
    panel.classList.remove("hidden");
    button?.setAttribute("aria-expanded", "true");
    button?.classList.add("active");
    input.focus();
  }

  async function loadPeople(q) {
    const query = String(q || "").trim();
    if (!query || $("#people-search-panel").classList.contains("hidden")) return;
    const seq = ++peopleSeq;
    try {
      const people = await api("/api/users?q=" + encodeURIComponent(query));
      if (seq !== peopleSeq || $("#people-search-panel").classList.contains("hidden") ||
          $("#search").value.trim() !== query) return;
      state.people = people;
      renderPeople(people, query);
    } catch (err) {
      if (seq === peopleSeq) console.error(err);
    }
  }

  function onSearchInput() {
    const q = $("#search").value.trim();
    clearTimeout(searchTimer);
    peopleSeq++;
    const results = $("#people");
    if (!q) {
      results.innerHTML = "";
      results.classList.add("hidden");
      return; // пустой запрос не должен раскрывать список всех аккаунтов
    }
    results.classList.remove("hidden");
    results.innerHTML = '<div class="people-note">Ищем…</div>';
    searchTimer = setTimeout(() => loadPeople(q), 220);
  }

  $("#btn-search-people")?.addEventListener("click", () => {
    if ($("#people-search-panel").classList.contains("hidden")) openPeopleSearch();
    else closePeopleSearch();
  });
  $("#search")?.addEventListener("input", onSearchInput);
  $("#search")?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); closePeopleSearch(); focusReturn($("#btn-search-people")); }
  });

  // Закрываем окно поиска по нажатию/тапу на любое место за его пределами.
  document.addEventListener("pointerdown", (e) => {
    const panel = $("#people-search-panel");
    const button = $("#btn-search-people");
    if (!panel || panel.classList.contains("hidden")) return;
    if (panel.contains(e.target) || button?.contains(e.target)) return;
    closePeopleSearch();
  });

  function renderPeople(people, query) {
    const box = $("#people");
    if (!String(query || "").trim()) { box.innerHTML = ""; box.classList.add("hidden"); return; }
    box.classList.remove("hidden");
    box.innerHTML = "";
    const note = document.createElement("div");
    note.className = "people-note";
    note.textContent = query
      ? "Нашли по запросу «" + query + "»: " + people.length
      : "Все участники: " + people.length;
    box.appendChild(note);
    if (!people.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.style.fontSize = "13px";
      empty.innerHTML = query
        ? "Никого не нашли.<br><span class=\"muted\">Попробуй другое имя или фамилию — поиск идёт по имени и по логину. Если ищешь по нику — пиши его без @.</span>"
        : "Пока никто не зарегистрировался";
      box.appendChild(empty);
      return;
    }
    for (const p of people) {
      const row = document.createElement("div");
      row.className = "row";
      row.setAttribute("role", "button");
      row.setAttribute("tabindex", "0");
      row.innerHTML = `
        <div class="avatar-wrap">
          ${avatarTag(p)}
          ${p.online ? '<div class="dot-online"></div>' : ""}
        </div>
        <div class="row-body">
          <div class="row-top"><div class="row-title">${esc(p.display_name)}</div></div>
          <div class="row-sub">@${esc(p.username)}${p.online ? " · в сети" : ""}</div>
        </div>`;
      const openPerson = async () => {
        const chat = await api("/api/chats/direct/" + p.id, { method: "POST" });
        upsertChat(chat);
        closePeopleSearch();
        openChat(chat.id);
      };
      row.addEventListener("click", openPerson);
      row.addEventListener("keydown", (e) => {
        if (e.target !== row) return;
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openPerson(); }
      });
      box.appendChild(row);
    }
  }

  async function openChat(chatId) {
    saveScroll(); // запомнить, где читали предыдущий чат
    exitSelectMode(); // 6.44: выбор нескольких сообщений не переживает смену чата
    state.activeId = chatId;
    const chat = state.chats.find((c) => c.id === chatId);
    if (!chat) return;
    const seq = ++state.openSeq;

    $("#chat-pane").classList.remove("empty");
    $("#chat-pane").classList.add("open");
    $("#chat-view").classList.remove("hidden");
    $("#empty-state")?.remove();

    const title = chat.type === "direct" ? (otherMember(chat)?.display_name || "Чат") : chat.title;
    $("#chat-title").textContent = title;
    const headPeer = chat.type === "direct" ? otherMember(chat) : null;
    paintAvatar($("#chat-avatar"),
      headPeer ? headPeer.avatar_color : "#5e8bb5", title,
      headPeer ? headPeer.avatar : (chat.type === "group" ? chat.avatar : null));
    $("#chat-subtitle").textContent = chatSubtitle(chat);
    $("#btn-group-manage").classList.toggle("hidden", !canManageGroup(chat));
    refreshChannelUi(chat);
    paintChatMute(chat);
    renderPinnedBar(chat);
    const typingEl = $("#typing");
    if (typingEl) typingEl.innerHTML = "";
    state.replyTo = null;
    state.pendingImage = null;
    state.pendingFile = null;
    // 6.58: запомнить, докуда было прочитано — нарисовать разделитель «Новые сообщения»
    state.newFrom = chat.unread > 0 ? (Number(chat.last_read_id) || 0) : null;
    $("#attach-menu")?.classList.add("hidden");
    $("#emoji-panel")?.classList.add("hidden");
    paintComposerPreview();
    const draftInput = $("#composer-input");
    if (draftInput) draftInput.value = draftGet(chatId);

    const box = $("#messages");
    const cached = cacheGet(K.msgs(chatId));
    const saved = cacheGet(K.pos(chatId));

    // 1. Сразу показываем переписку из кеша — на том же месте, где её читали.
    if (Array.isArray(cached) && cached.length) {
      renderMessages(cached, saved ? { position: saved } : undefined);
    } else {
      box.innerHTML = skeletonMessages();   // 6.58: скелетоны вместо «Загружаем…»
    }
    // Держим место, пока доезжает раскладка: догружаются картинки, выезжает
    // панель чата на телефоне, применяется шрифт. Отпускаем, как только
    // пользователь сам начал листать.
    pinScroll(chatId, saved || { bottom: true });

    // 2. Свежие сообщения с сервера (если пришли новые — перерисуем, не потеряв место).
    let messages = null;
    try {
      messages = await api(`/api/chats/${chatId}/messages`);
    } catch (_) {
      // нет связи — остаёмся на том, что показали из кеша (при 401 api() уже разлогинил)
      if (seq === state.openSeq && !(Array.isArray(cached) && cached.length)) {
        box.innerHTML = '<div class="empty-state" style="font-size:13px;margin-top:24px">Нет связи с сервером</div>';
      }
      outboxPaintAll(chatId);
      return;
    }
    if (seq !== state.openSeq) return; // пока ждали, открыли другой чат
    state.currentMessages = messages;
    const same = Array.isArray(cached) && cached.length === messages.length &&
      (!messages.length || cached[cached.length - 1].id === messages[messages.length - 1].id);
    if (!same) {
      // Если якорь ещё держится — берём именно его (а не то, куда успела уехать
      // раскладка к моменту ответа сервера).
      const keep = (scrollPin && scrollPin.chatId === chatId) ? scrollPin.pos
        : (box.querySelector(".msg") ? scrollPos(box) : saved) || { bottom: true };
      renderMessages(messages, { position: keep });
      pinScroll(chatId, keep);
    }
    if (!messages.length) {
      // 6.58: пустой чат или канал — не белый экран, а подсказка, что делать
      const isChannel = !!(chat && chat.is_channel);
      box.innerHTML = '<div class="empty-state" style="font-size:13px;margin-top:24px"><p>' +
        (isChannel ? "Пока пусто — загляни позже: посты появятся сами."
                   : "Пока ни одного сообщения. Напиши первым — «Привет» отлично начинает.") +
        '</p></div>';
    }
    outboxPaintAll(chatId);
    cacheSet(K.msgs(chatId), messages);
    renderPinnedBar(chat);
    markRead(chatId, messages.length ? messages[messages.length - 1].id : 0);
    renderChatList();
  }

  /* ---- место чтения: сохраняем по сообщению-якорю (номер + сдвиг от верха экрана),
     а не по «пикселю», чтобы позиция не съезжала, если выше что-то добавилось. ---- */
  function scrollPos(box) {
    const br = box.getBoundingClientRect();
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    let anchorId = null, anchorOffset = 0;
    for (const el of box.querySelectorAll(".msg")) {
      const r = el.getBoundingClientRect();
      if (r.bottom > br.top) {
        anchorId = Number(el.dataset.id);
        anchorOffset = Math.round(r.top - br.top);
        break;
      }
    }
    return { top: Math.round(box.scrollTop), bottom: atBottom, anchorId, anchorOffset };
  }

  function applyScrollPos(box, pos) {
    if (!pos || pos.bottom) { box.scrollTop = box.scrollHeight; return; }
    if (pos.anchorId) {
      const el = box.querySelector(`.msg[data-id="${Number(pos.anchorId)}"]`);
      if (el) {
        const delta = el.getBoundingClientRect().top - box.getBoundingClientRect().top - (pos.anchorOffset || 0);
        box.scrollTop = Math.max(0, box.scrollTop + delta);
        updateScrollBottomBtn();
        return;
      }
    }
    box.scrollTop = pos.top || 0;
    updateScrollBottomBtn();
  }

  /* ---- «приколотая» позиция. Пока чат открывается, лента может ещё
     перестраиваться (грузится фото, на телефоне выезжает панель). В это время
     позицию не сохраняем (иначе промежуточный кадр перетрёт запомненное место)
     и повторно ставим якорь на место, пока пользователь не начал листать сам. */
  let scrollPin = null;

  function releaseScrollPin(save) {
    if (!scrollPin) return;
    clearInterval(scrollPin.timer);
    if (scrollPin.onLoad) $("#messages").removeEventListener("load", scrollPin.onLoad, true);
    scrollPin = null;
    if (save !== false) saveScrollNow();
  }

  function pinScroll(chatId, pos) {
    if (scrollPin) { clearInterval(scrollPin.timer); scrollPin = null; }
    const box = $("#messages");
    if (!pos || !box || state.activeId !== chatId) return;
    const pin = { chatId, pos };
    scrollPin = pin;
    applyScrollPos(box, pos);
    let left = 30; // ~1,5 секунды
    // фото догружается — высота ленты меняется, возвращаем якорь на место
    pin.onLoad = () => {
      if (scrollPin !== pin) return;
      applyScrollPos(box, pin.pos);
      left = Math.max(left, 12);
    };
    box.addEventListener("load", pin.onLoad, true);
    pin.timer = setInterval(() => {
      if (scrollPin !== pin) return;
      if (state.activeId !== pin.chatId || --left <= 0) { releaseScrollPin(); return; }
      applyScrollPos(box, pin.pos);
    }, 50);
  }

  // пользователь сам листает — якорь больше не нужен
  ["touchstart", "wheel", "pointerdown"].forEach((ev) => {
    $("#messages").addEventListener(ev, () => releaseScrollPin(), { passive: true });
  });

  // 6.37: потянуть ленту канала вниз от верха — обновить его, не дожидаясь фоновых 5 минут.
  (function bindChanPull() {
    const box = $("#messages");
    if (!box) return;
    box.addEventListener("touchstart", (e) => {
      const chat = state.chats.find((c) => c.id === state.activeId);
      chanPull.startY = null; chanPull.dist = 0; chanPull.armed = false;
      if (!chat || !chat.is_channel || channelRefresh.busy) return;
      if (e.touches.length !== 1 || box.scrollTop > 0) return;
      chanPull.startY = e.touches[0].clientY;
    }, { passive: true });
    box.addEventListener("touchmove", (e) => {
      if (chanPull.startY === null) return;
      if (box.scrollTop > 0) { resetChanPull(); return; }
      const dy = e.touches[0].clientY - chanPull.startY;
      if (dy <= 0) { chanPull.dist = 0; chanPull.armed = false; paintChanPull(0, CHAN_PULL_HINT, ""); return; }
      chanPull.dist = Math.min(CHAN_PULL_MAX, dy * 0.55);
      chanPull.armed = chanPull.dist >= CHAN_PULL_TRIGGER;
      paintChanPull(chanPull.dist, chanPull.armed ? "Отпусти — обновим канал" : CHAN_PULL_HINT,
        chanPull.armed ? "armed" : "");
      if (e.cancelable) e.preventDefault();
    }, { passive: false });
    const finish = (run) => {
      if (chanPull.startY === null) return;
      const armed = chanPull.armed;
      chanPull.startY = null; chanPull.dist = 0; chanPull.armed = false;
      if (run && armed) refreshChannel(state.activeId);
      else paintChanPull(0, CHAN_PULL_HINT, "");
    };
    box.addEventListener("touchend", () => finish(true));
    box.addEventListener("touchcancel", () => finish(false));
  })();
  document.addEventListener("keydown", (e) => {
    if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End"].includes(e.key)) releaseScrollPin();
  });

  let scrollTimer = null;
  function saveScroll() {
    if (scrollPin) return; // ещё идёт раскладка — запомненное место не трогаем
    saveScrollNow();
  }
  function saveScrollNow() {
    const id = state.activeId;
    if (!id) return;
    const box = $("#messages");
    if (!box || !box.querySelector(".msg")) return;
    cacheSet(K.pos(id), scrollPos(box));
  }
  $("#messages").addEventListener("scroll", () => {
    clearTimeout(scrollTimer);
    scrollTimer = setTimeout(saveScroll, 120);
    updateScrollBottomBtn();
  }, { passive: true });

  /* 6.53: кнопка «вниз до конца» — во всех чатах и каналах (лента одна, #messages).
     Видна, только если лента прокручена вверх дальше порога; нажатие — плавно вниз до последнего сообщения. */
  function updateScrollBottomBtn() {
    const btn = $("#btn-scroll-bottom");
    const box = $("#messages");
    if (!btn || !box) return;
    const away = box.scrollHeight - box.scrollTop - box.clientHeight > 120;
    btn.classList.toggle("hidden", !(away && !!box.querySelector(".msg")));
  }
  function scrollToBottom(smooth) {
    const box = $("#messages");
    if (!box) return;
    releaseScrollPin(false);
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (smooth && !reduce && typeof box.scrollTo === "function") {
      box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
    } else {
      box.scrollTop = box.scrollHeight;
    }
    updateScrollBottomBtn();
  }
  $("#btn-scroll-bottom")?.addEventListener("click", () => scrollToBottom(true));
  window.addEventListener("resize", updateScrollBottomBtn);
  // Свернули приложение на Android — закрываем сокет сами: WebView в фоне засыпает,
  // соединение тихо умирает, а сервер считает телефон «в сети» и не шлёт FCM-уведомление.
  // Вернулись — сразу переподключаемся и догружаем то, что пришло, пока нас не было.
  function suspendSocket() {
    saveScroll();
    wsSuspend = true;
    if (state.ws) { try { state.ws.close(); } catch (_) {} }
  }
  function resumeSocket() {
    if (!state.token) return;
    wsSuspend = false;
    const ws = state.ws;
    // pong ходит раз в 20 с. Тишина дольше 25 с — сокет уже мёртв (телефон спал,
    // сеть сменилась), переподключаемся сразу, не дожидаясь минутного порога.
    const stale = !!ws && ws.readyState === 1 && (Date.now() - wsLastSeen > 25000);
    if (!ws || ws.readyState > 1 || stale) {
      if (ws) { try { ws.close(); } catch (_) {} }
      state.ws = null;
      connectWs();
    }
    resync();
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      if (androidApp) suspendSocket(); else saveScroll();
    } else {
      resumeSocket();
    }
  });
  window.addEventListener("pagehide", saveScroll);
  // В Android WebView событие видимости приходит не всегда (особенно с выключенным
  // экраном). Ловим ещё и возврат фокуса/показ страницы, и первое касание: если
  // сокет спал (wsSuspend) или молчит дольше нормы — поднимаем его немедленно,
  // чтобы сообщения не ждали следующего ping-цикла.
  function wakeSocket() {
    if (document.hidden) return;
    if (wsSuspend) { resumeSocket(); return; }
    const ws = state.ws;
    if (ws && ws.readyState === 1 && Date.now() - wsLastSeen > 25000) resumeSocket();
  }
  window.addEventListener("focus", wakeSocket);
  window.addEventListener("pageshow", wakeSocket);
  document.addEventListener("pointerdown", wakeSocket, { passive: true, capture: true });
  setInterval(wakeSocket, 5000);
  // Android-мост дёргает это из onPause()/onResume(): событие видимости в WebView
  // приходит не всегда, а «свернули / вернули» приложение — всегда.
  window.__syndicatePaused = suspendSocket;
  window.__syndicateResumed = () => { resumeSocket(); refreshNotifyState(); };

  // 6.58: скелетоны на время загрузки ленты — «лента уже почти здесь»
  function skeletonMessages() {
    let html = "";
    for (let i = 0; i < 5; i++) {
      html += `<div class="skel-row${i % 2 ? " own" : ""}"><div class="skel skel-av"></div>` +
        `<div class="skel skel-bubble" style="width:${45 + (i * 11) % 35}%"></div></div>`;
    }
    return html;
  }

  function renderMessages(messages, options = {}) {
    const box = $("#messages");
    box.innerHTML = "";
    let prev = null;
    let newShown = false;
    for (const m of messages) {
      if (!prev || dayLabel(prev.created_at) !== dayLabel(m.created_at)) {
        const sep = document.createElement("div");
        sep.className = "day-sep";
        sep.textContent = dayLabel(m.created_at);
        box.appendChild(sep);
      }
      // 6.58: «Новые сообщения» — перед первым непрочитанным входящим, если в чате было непрочитанное
      if (!newShown && state.newFrom != null && m.id > state.newFrom && m.user_id !== state.me.id) {
        newShown = true;
        const ns = document.createElement("div");
        ns.className = "new-sep";
        ns.textContent = "Новые сообщения";
        box.appendChild(ns);
      }
      box.appendChild(bubble(m, !!prev && prev.user_id === m.user_id &&
        (m.created_at - prev.created_at) < 300 &&
        dayLabel(prev.created_at) === dayLabel(m.created_at)));
      prev = m;
    }
    if (options.position) applyScrollPos(box, options.position);
    else box.scrollTop = box.scrollHeight;
    updateScrollBottomBtn();
  }

  function mediaSrc(id) {
    return `/api/media/${encodeURIComponent(id)}?token=${encodeURIComponent(state.token || "")}`;
  }

  // «@логин» в тексте: подсвечиваем в пузыре; своё упоминание — отдельным фоном.
  const MENTION_SRC = "(^|[^\\w@])@([A-Za-z0-9_.-]{2,32})";

  // Ссылки в сообщениях чатов и каналов: http(s)://… и www.… становятся <a> и открываются в браузере по умолчанию.
  // Хвостовая пунктуация (точка, запятая, закрывающая скобка без пары) в ссылку не входит.
  const LINK_SRC = "(?:https?:\\/\\/|www\\.)[^\\s<>\"']+";
  const LINK_TAIL = ".,;:!?…»”\"'";
  function trimLink(raw) {
    let url = String(raw || "");
    for (;;) {
      const last = url.slice(-1);
      if (last && LINK_TAIL.includes(last)) { url = url.slice(0, -1); continue; }
      if (last === ")") {
        const open = (url.match(/\(/g) || []).length;
        const close = (url.match(/\)/g) || []).length;
        if (close > open) { url = url.slice(0, -1); continue; }
      }
      if (last === "]" && !url.includes("[")) { url = url.slice(0, -1); continue; }
      break;
    }
    return url;
  }
  function isValidLink(url) {
    if (/^https?:\/\/[^\s/?#]+/i.test(url)) return true; // есть хост: https://example.com/…
    return /^www\.[^\s/?#]+\.[^\s/?#]+/i.test(url); // www.example.com/…
  }
  function mentionHtml(chunk) {
    const me = String((state.me && state.me.username) || "").toLowerCase();
    return esc(chunk).replace(new RegExp(MENTION_SRC, "g"), (all, pre, name) => {
      const mine = me && name.toLowerCase() === me;
      return `${pre}<span class="mention${mine ? " mention-me" : ""}">@${name}</span>`;
    });
  }
  function highlightMentions(text) {
    const src = String(text || "");
    const re = new RegExp(LINK_SRC, "gi");
    let out = "", pos = 0, m;
    while ((m = re.exec(src))) {
      const url = trimLink(m[0]);
      if (!isValidLink(url)) continue; // не ссылка — останется обычным текстом
      out += mentionHtml(src.slice(pos, m.index));
      const href = /^www\./i.test(url) ? "https://" + url : url;
      out += `<a class="msg-link" href="${esc(href)}" target="_blank" rel="noopener noreferrer nofollow">${esc(url)}</a>`;
      pos = m.index + url.length;
      re.lastIndex = pos;
    }
    return out + mentionHtml(src.slice(pos));
  }
  function mentionsMe(text) {
    const me = String((state.me && state.me.username) || "").toLowerCase();
    if (!me || !text) return false;
    const re = new RegExp(MENTION_SRC, "g");
    let m;
    while ((m = re.exec(text))) { if (m[2].toLowerCase() === me) return true; }
    return false;
  }

  /* ---- 6.44: превью ссылок — карточка с заголовком/описанием/картинкой (og:-теги) ----
     Ссылку разбирает сервер (/api/link-preview): браузеру не везде можно ходить по чужим сайтам из-за CORS.
     Ответ кешируется на устройстве (localStorage), чтобы не спрашивать сервер на каждый показ. */

  // Первая настоящая ссылка сообщения (та же, что становится <a> в тексте) — для неё и рисуем карточку.
  function firstLinkUrl(text) {
    const src = String(text || "");
    const m = new RegExp(LINK_SRC, "i").exec(src);
    if (!m) return "";
    const url = trimLink(m[0]);
    if (!isValidLink(url)) return "";
    return /^www\./i.test(url) ? "https://" + url : url;
  }

  const LP_PREFIX = "syndicate_lp_";
  const lpMem = new Map();
  const lpQueue = [];
  let lpBusy = false;

  function lpCacheGet(url) {
    if (lpMem.has(url)) return lpMem.get(url);
    try {
      const raw = localStorage.getItem(LP_PREFIX + url);
      if (raw) { const v = JSON.parse(raw); lpMem.set(url, v); return v; }
    } catch (_) {}
    return undefined;
  }

  function lpCacheSet(url, pv) {
    lpMem.set(url, pv);
    try { localStorage.setItem(LP_PREFIX + url, JSON.stringify(pv)); } catch (_) {}
  }

  function lpCardHtml(pv) {
    let host = "";
    try { host = new URL(pv.url).hostname.replace(/^www\./, ""); } catch (_) {}
    const site = pv.site ? String(pv.site) : host;
    const img = /^https?:\/\//i.test(String(pv.image || ""))
      ? `<img class="lp-img" src="${esc(pv.image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : "";
    let body = `<span class="lp-site">${esc(site)}</span>`;
    if (pv.title) body += `<span class="lp-title">${esc(pv.title)}</span>`;
    if (pv.description) body += `<span class="lp-desc">${esc(pv.description)}</span>`;
    // msg-link — чтобы в Android-приложении карточка открывалась в браузере через тот же мост openExternal
    return `<a class="lp-card msg-link" href="${esc(pv.url)}" target="_blank" rel="noopener noreferrer nofollow">` +
      img + `<span class="lp-body">${body}</span></a>`;
  }

  function lpPaint(slot, pv) {
    if (!slot || !pv || !pv.ok) return;
    if (!pv.title && !pv.description && !pv.image) return;
    slot.innerHTML = lpCardHtml(pv);
  }

  // Ссылки спрашиваем по одной: не заваливаем сервер запросами, когда открыт чат с десятками ссылок.
  function lpDrain() {
    if (lpBusy) return;
    const url = lpQueue.shift();
    if (!url) return;
    lpBusy = true;
    const finish = () => { lpBusy = false; lpDrain(); };
    api("/api/link-preview?url=" + encodeURIComponent(url), { timeout: 12000 })
      .then((pv) => {
        const value = (pv && pv.url) ? pv : { url, ok: false };
        lpCacheSet(url, value);
        document.querySelectorAll(".lp-slot").forEach((slot) => {
          if (slot.dataset.url === url) lpPaint(slot, value);
        });
      })
      .catch(() => { /* нет связи / сервер не ответил — просто без карточки */ })
      .then(finish, finish);
  }

  function hydrateLinkPreviews(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll(".lp-slot[data-url]").forEach((slot) => {
      const url = slot.dataset.url;
      if (!url || slot.dataset.lp === "1") return;
      slot.dataset.lp = "1";
      const known = lpCacheGet(url);
      if (known !== undefined) { lpPaint(slot, known); return; }
      if (lpQueue.indexOf(url) === -1 && lpQueue.length < 30) lpQueue.push(url);
    });
    lpDrain();
  }

  // 6.58: галочки «прочитано». Одна ✓ — отправлено, две ✓✓ — собеседник дочитал до этого сообщения (в личке).
  function tickHtml(m, chat) {
    const peer = chat && chat.type === "direct" ? chat.peer_last_read_id : null;
    const read = peer != null && Number(peer) >= Number(m.id);
    return `<span class="tick${read ? " read" : ""}" title="${read ? "Прочитано" : "Отправлено"}">${read ? "✓✓" : "✓"}</span>`;
  }
  function refreshTicks(chat) {
    const box = $("#messages");
    if (!box) return;
    box.querySelectorAll(".msg.own").forEach((el) => {
      const tick = el.querySelector(".tick");
      if (!tick) return;
      const read = chat.peer_last_read_id != null && Number(chat.peer_last_read_id) >= Number(el.dataset.id);
      tick.classList.toggle("read", read);
      tick.textContent = read ? "✓✓" : "✓";
      tick.title = read ? "Прочитано" : "Отправлено";
    });
  }

  function bubble(m, cont) {
    const own = m.user_id === state.me.id;
    const wrap = document.createElement("div");
    wrap.className = "msg" + (own ? " own" : "") + (cont ? " cont" : "");
    wrap.dataset.id = m.id;
    wrap.dataset.uid = m.user_id;
    // 6.44: в режиме выбора у сообщения галочка/подсветка, если оно отмечено
    if (state.selectMode) {
      wrap.classList.add("selectable");
      if (state.selectedIds.has(m.id)) wrap.classList.add("selected");
    }

    const av = document.createElement("div");
    av.className = "avatar";
    paintAvatar(av, m.author_color, m.author_name, m.author_avatar);

    const b = document.createElement("div");
    b.className = "bubble";
    const chat = state.chats.find((c) => c.id === m.chat_id);
    const showAuthor = !own && chat && chat.type === "group" && !cont;

    let html = "";
    if (showAuthor) {
      html += `<div class="author" style="color:${esc(m.author_color)}">${esc(m.author_name)}</div>`;
    }
    if (m.forward_from) {
      html += `<div class="forwarded">Переслано от ${esc(m.forward_from)}</div>`;
    }
    if (m.tg_source) {
      // 6.43: пост приехал из Telegram-канала — подпись сверху, из какого именно
      const tg = String(m.tg_source).replace(/^@+/, "").replace(/[^A-Za-z0-9_]/g, "");
      if (tg) {
        html += `<div class="tg-forward">📨 Переслано из Telegram-канала ` +
          `<a class="tg-forward-link msg-link" href="https://t.me/${esc(tg)}" target="_blank" rel="noopener noreferrer">@${esc(tg)}</a></div>`;
      }
    }
    if (m.reply_to) {
      html += `<div class="quote" data-reply="${Number(m.reply_to.id)}">` +
        `<div class="quote-author">${esc(m.reply_to.author_name)}</div>` +
        `<div class="quote-text">${esc(m.reply_to.text || "Фото")}</div></div>`;
    }
    // 6.43: альбом из Telegram — несколько фото/видео в ОДНОМ сообщении (media_list), как в источнике.
    const mediaList = Array.isArray(m.media_list) && m.media_list.length
      ? m.media_list : (m.media ? [m.media] : []);
    const mediaById = {};
    mediaList.forEach((md) => { if (md && md.id) mediaById[md.id] = md; });
    if (mediaList.length > 1) {
      html += `<div class="album album-n${Math.min(mediaList.length, 4)}">` + mediaList.map((md) => {
        if (md.kind === "video") {
          return `<div class="album-cell album-video" data-media="${esc(md.id)}">` +
            `<video src="${esc(mediaSrc(md.id))}" controls playsinline preload="metadata"></video>` +
            `<button type="button" class="video-expand" title="Открыть во весь экран" aria-label="Открыть видео">⤢</button></div>`;
        }
        return `<div class="album-cell album-photo" data-media="${esc(md.id)}">` +
          `<img src="${esc(mediaSrc(md.id))}" alt="Фото" loading="lazy"` +
          (md.width ? ` width="${Number(md.width)}" height="${Number(md.height)}"` : "") + `></div>`;
      }).join("") + `</div>`;
    } else if (m.media && m.media.kind === "file") {
      html += `<div class="file-card">` +
        `<div class="file-icon">📄</div>` +
        `<div class="file-body"><div class="file-name">${esc(m.media.name || "Файл")}</div>` +
        `<div class="file-size">${fmtSize(m.media.size)}</div></div>` +
        `<button type="button" class="file-btn file-save" title="Сохранить файл">⬇</button>` +
        `<button type="button" class="file-btn file-fwd" title="Переслать">↪</button></div>`;
    } else if (m.media && m.media.kind === "audio") {
      // 6.58: голосовое — плеером прямо в ленте
      html += `<div class="voice"><audio controls preload="metadata" src="${esc(mediaSrc(m.media.id))}"></audio></div>`;
    } else if (m.media && m.media.kind === "video") {
      // 6.38: видео проигрываем прямо в ленте; ⤢ — открыть плеер в лайтбоксе.
      html += `<div class="video"><video src="${esc(mediaSrc(m.media.id))}" controls playsinline preload="metadata"` +
        `></video><button type="button" class="video-expand" title="Открыть во весь экран" aria-label="Открыть видео">⤢</button></div>`;
    } else if (m.media) {
      html += `<div class="photo"><img src="${esc(mediaSrc(m.media.id))}" alt="Фото" loading="lazy"` +
        (m.media.width ? ` width="${Number(m.media.width)}" height="${Number(m.media.height)}"` : "") +
        `></div>`;
    }
    if (m.text) html += `<span class="text">${highlightMentions(m.text)}</span>`;
    // 6.44: под текстом — место под карточку первой ссылки (заполнит hydrateLinkPreviews)
    const lpUrl = m.text ? firstLinkUrl(m.text) : "";
    if (lpUrl) html += `<div class="lp-slot" data-url="${esc(lpUrl)}"></div>`;
    if (m.reactions && m.reactions.length) {
      html += `<div class="reaction-list">` + m.reactions.map((r) =>
        `<button type="button" class="reaction-pill${(r.users || []).includes(state.me.id) ? " mine" : ""}" data-emoji="${esc(r.emoji)}" title="${Number(r.count)} реакций">${esc(r.emoji)} ${Number(r.count)}</button>`).join("") + `</div>`;
    }
    html += `<span class="meta">${fmtTime(m.created_at)}${m.edited_at ? '<span class="edited-mark">изм.</span>' : ""}${own ? tickHtml(m, chat) : ""}` +
      `<button type="button" class="reply-btn" title="Ответить">↩</button></span>`;
    b.innerHTML = html;

    const quote = b.querySelector(".quote");
    if (quote) quote.addEventListener("click", () => jumpToMessage(Number(quote.dataset.reply)));
    // 6.43: вложения альбома: тап по фото — лайтбокс, «⤢» у видео — плеер во весь экран
    b.querySelectorAll(".album .album-cell").forEach((cell) => {
      const md = mediaById[cell.dataset.media];
      if (!md) return;
      if (md.kind === "video") {
        const vid = cell.querySelector("video");
        const expand = cell.querySelector(".video-expand");
        if (expand) expand.addEventListener("click", (e) => {
          e.stopPropagation();
          if (vid) { try { vid.pause(); } catch (_) {} }
          openLightbox(mediaSrc(md.id), md, m);
        });
      } else {
        const img = cell.querySelector("img");
        if (!img) return;
        img.addEventListener("click", () => openLightbox(mediaSrc(md.id), md, m));
        img.addEventListener("error", () => {
          if (img.dataset.retried) return;
          img.dataset.retried = "1";
          img.src = mediaSrc(md.id) + "&retry=" + Date.now();
        });
      }
    });
    const photo = b.querySelector(".photo img");
    if (photo) {
      photo.addEventListener("click", () => openLightbox(photo.src, m.media, m));
      // 6.41: картинка не открылась (сеть моргнула / кеш отдал ошибку) — одна повторная попытка,
      // иначе так и оставалась бы битой до перезахода в чат.
      photo.addEventListener("error", () => {
        if (photo.dataset.retried) return;
        photo.dataset.retried = "1";
        photo.src = mediaSrc(m.media.id) + "&retry=" + Date.now();
      });
    }
    const videoBox = b.querySelector(".video");
    if (videoBox && m.media && m.media.kind === "video") {
      const vid = videoBox.querySelector("video");
      const expand = videoBox.querySelector(".video-expand");
      if (expand) expand.addEventListener("click", (e) => {
        e.stopPropagation();
        if (vid) { try { vid.pause(); } catch (_) {} }
        openLightbox(mediaSrc(m.media.id), m.media, m);
      });
    }
    const fileCard = b.querySelector(".file-card");
    if (fileCard) {
      const media = m.media;
      fileCard.querySelector(".file-body").addEventListener("click", () => saveMedia(media));
      fileCard.querySelector(".file-save").addEventListener("click", (e) => { e.stopPropagation(); saveMedia(media); });
      fileCard.querySelector(".file-fwd").addEventListener("click", (e) => { e.stopPropagation(); openForward(m); });
    }
    const replyBtn = b.querySelector(".reply-btn");
    if (replyBtn) replyBtn.addEventListener("click", (e) => { e.stopPropagation(); startReply(m); });
    b.querySelectorAll(".reaction-pill").forEach((btn) => btn.addEventListener("click", (e) => {
      e.stopPropagation(); toggleReaction(m, btn.dataset.emoji);
    }));

    wrap.appendChild(av);
    wrap.appendChild(b);
    bindLongPress(wrap, m);
    hydrateLinkPreviews(wrap); // 6.44: карточка ссылки (если ссылка уже в кеше — сразу)
    return wrap;
  }

  function appendMessage(m, opts = {}) {
    const box = $("#messages");
    // Одно и то же сообщение может прийти дважды: эхом WebSocket и ответом на отправку.
    if (box.querySelector(`.msg[data-id="${Number(m.id)}"]`)) return false;
    const near = box.scrollHeight - box.scrollTop - box.clientHeight < 160;
    const lastSep = box.querySelector(".day-sep:last-of-type");
    if (!lastSep || lastSep.textContent !== dayLabel(m.created_at)) {
      const sep = document.createElement("div");
      sep.className = "day-sep";
      sep.textContent = dayLabel(m.created_at);
      box.appendChild(sep);
    }
    box.appendChild(bubble(m, false));
    if (state.activeId === m.chat_id) {
      state.currentMessages = state.currentMessages || [];
      if (!state.currentMessages.some((x) => x.id === m.id)) state.currentMessages.push(m);
    }
    if (!opts.quiet) { // quiet — догрузка пропущенного после обрыва, место чтения не трогаем
      if (m.user_id === state.me.id) releaseScrollPin(false);
      if (near || m.user_id === state.me.id) box.scrollTop = box.scrollHeight;
    }
    updateScrollBottomBtn();
    return true;
  }

  function startReply(m) {
    state.replyTo = {
      id: m.id,
      author_name: m.author_name,
      text: m.text || (m.media ? mediaWord(m.media) : ""),
    };
    paintComposerPreview();
    const input = $("#composer-input");
    if (input) input.focus();
  }

  function jumpToMessage(id) {
    releaseScrollPin(false);
    const el = document.querySelector(`#messages .msg[data-id="${Number(id)}"]`);
    if (!el) return;
    if (el.scrollIntoView) el.scrollIntoView({ block: "center", behavior: "smooth" });
    el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 1200);
  }

  let actionMessage = null;

  // Долгое нажатие / двойной клик по сообщению — меню действий:
  // ответить, переслать, сохранить вложение, скопировать текст.
  function openMessageActions(m) {
    actionMessage = m;
    const sheet = $("#msg-actions");
    if (!sheet) return;
    // 6.44: полный пикер реакций каждый раз начинается свёрнутым
    $("#reaction-more")?.classList.add("hidden");
    const hasMedia = !!m.media;
    const saveBtn = sheet.querySelector('[data-act="save"]');
    saveBtn.classList.toggle("hidden", !hasMedia);
    if (hasMedia) saveBtn.textContent = m.media.kind === "file" ? "⬇ Сохранить файл"
      : (m.media.kind === "video" ? "⬇ Сохранить видео" : "⬇ Сохранить фото");
    sheet.querySelector('[data-act="copy"]').classList.toggle("hidden", !m.text);
    sheet.querySelector('[data-act="edit"]').classList.toggle("hidden", m.user_id !== state.me.id || !m.text);
    const chat = state.chats.find((c) => c.id === m.chat_id);
    const canPin = !chat || chat.type !== "group" || chat.created_by === state.me.id || chat.my_role === "admin";
    const pinBtn = sheet.querySelector('[data-act="pin"]');
    pinBtn.classList.toggle("hidden", !canPin);
    pinBtn.textContent = chat && chat.pinned_message_id === m.id ? "⌖ Открепить" : "⌖ Закрепить";
    sheet.classList.remove("hidden");
  }

  function closeMessageActions() {
    $("#msg-actions")?.classList.add("hidden");
    actionMessage = null;
  }

  $("#msg-actions")?.addEventListener("click", (e) => {
    if (e.target.id === "msg-actions") { closeMessageActions(); return; }
    const btn = e.target.closest("[data-act]");
    if (!btn || !actionMessage) return;
    const m = actionMessage;
    const act = btn.dataset.act;
    // 6.44: «＋» только раскрывает/сворачивает сетку эмодзи — меню остаётся открытым
    if (act === "react-more") {
      $("#reaction-more")?.classList.toggle("hidden");
      return;
    }
    closeMessageActions();
    if (act === "reply") startReply(m);
    else if (act === "forward") openForward(m);
    else if (act === "save") saveMedia(m.media);
    else if (act === "copy") copyText(m.text);
    else if (act === "edit") editMessage(m);
    else if (act === "pin") togglePin(m);
    else if (act === "react") toggleReaction(m, btn.dataset.emoji);
    else if (act === "select") enterSelectMode(m); // 6.44: выбрать несколько сообщений
    else if (act === "delete") openDeleteMessage(m);
  });

  function bindLongPress(el, m) {
    let timer = null;
    let lastTapAt = 0;
    const cancel = () => { clearTimeout(timer); timer = null; };
    const skip = (target) => target && target.closest &&
      target.closest(".quote, .photo img, .video, .reply-btn, .file-card, .msg-link, audio");
    el.addEventListener("touchstart", (e) => {
      if (state.selectMode) return; // 6.44: в режиме выбора касание = выбрать/снять выбор
      if (skip(e.target)) return;
      cancel();
      timer = setTimeout(() => { timer = null; openMessageActions(m); }, 520);
    }, { passive: true });
    el.addEventListener("touchend", (e) => {
      cancel();
      // 6.58: двойной тап по сообщению на телефоне — быстрый ответ
      if (state.selectMode || skip(e.target)) return;
      const now = Date.now();
      if (now - lastTapAt < 320) { lastTapAt = 0; startReply(m); return; }
      lastTapAt = now;
    });
    el.addEventListener("touchmove", cancel);
    el.addEventListener("touchcancel", cancel);
    el.addEventListener("dblclick", (e) => {
      if (state.selectMode) return;
      if (skip(e.target)) return;
      openMessageActions(m);
    });
  }

  function updateMessage(m) {
    state.currentMessages = (state.currentMessages || []).map((x) => x.id === m.id ? m : x);
    cacheSet(K.msgs(m.chat_id), state.currentMessages);
    if (state.activeId === m.chat_id) {
      const box = $("#messages");
      const pos = scrollPos(box);
      renderMessages(state.currentMessages, { position: pos });
    }
    const chat = state.chats.find((c) => c.id === m.chat_id);
    if (chat && chat.last_message && chat.last_message.id === m.id) chat.last_message = m;
    renderChatList();
  }

  async function editMessage(m) {
    const text = window.prompt("Изменить сообщение:", m.text || "");
    if (text === null || !text.trim() || text.trim() === m.text) return;
    try { updateMessage(await api(`/api/chats/${m.chat_id}/messages/${m.id}`, { method:"PUT", body:{text:text.trim()} })); }
    catch (ex) { toast(ex.message, "error"); }
  }

  async function toggleReaction(m, emoji) {
    if (!emoji) return;
    try {
      const reactions = await api(`/api/chats/${m.chat_id}/messages/${m.id}/reactions`, { method:"POST", body:{emoji} });
      updateMessage(Object.assign({}, m, { reactions }));
    } catch (ex) { toast(ex.message, "error"); }
  }

  function renderPinnedBar(chat) {
    const bar = $("#pinned-bar");
    if (!bar) return;
    const msg = chat && (state.currentMessages || []).find((m) => m.id === chat.pinned_message_id);
    bar.classList.toggle("hidden", !chat || !chat.pinned_message_id);
    bar.textContent = chat && chat.pinned_message_id
      ? `⌖ Закреплено: ${msg ? ((msg.author_name || "") + " — " + (msg.text || (msg.media ? "вложение" : "сообщение"))) : "перейти к сообщению"}`
      : "";
    bar.onclick = async () => {
      if (!chat || !chat.pinned_message_id) return;
      await loadMessageContext(chat.id, chat.pinned_message_id);
    };
  }

  async function togglePin(m) {
    try {
      await api(`/api/chats/${m.chat_id}/messages/${m.id}/pin`, { method:"POST" });
      await reloadChats();
      const chat = state.chats.find((c) => c.id === m.chat_id);
      renderPinnedBar(chat);
      toast(chat && chat.pinned_message_id === m.id ? "Сообщение закреплено" : "Сообщение откреплено");
    } catch (ex) { toast(ex.message, "error"); }
  }

  async function loadMessageContext(chatId, messageId) {
    try {
      const messages = await api(`/api/chats/${chatId}/messages?around_id=${messageId}&limit=60`);
      state.currentMessages = messages;
      cacheSet(K.msgs(chatId), messages);
      renderMessages(messages);
      requestAnimationFrame(() => {
        const node = document.querySelector(`.msg[data-id="${Number(messageId)}"]`);
        if (node) { node.scrollIntoView({ block:"center" }); node.classList.add("search-hit"); setTimeout(() => node.classList.remove("search-hit"), 1800); }
      });
    } catch (ex) { toast(ex.message, "error"); }
  }

  // Открыть чат и перейти к сообщению (результат общего поиска): вокруг него грузим 60 сообщений.
  async function openChatAt(chatId, messageId) {
    await openChat(chatId);
    if (state.activeId !== chatId) return;
    await loadMessageContext(chatId, messageId);
  }

  function openMessageSearch() {
    if (!state.activeId) return;
    $("#search-modal").classList.remove("hidden");
    $("#message-search").value = "";
    $("#message-search-results").innerHTML = "";
    $("#message-search").focus();
  }
  $("#btn-chat-search")?.addEventListener("click", openMessageSearch);
  $("#search-close")?.addEventListener("click", () => $("#search-modal").classList.add("hidden"));
  $("#search-modal")?.addEventListener("click", (e) => { if (e.target.id === "search-modal") e.currentTarget.classList.add("hidden"); });
  $("#message-search")?.addEventListener("input", (e) => {
    clearTimeout(state.searchTimer);
    const q = e.target.value.trim();
    const results = $("#message-search-results");
    if (q.length < 2) { results.innerHTML = ""; return; }
    const chatId = state.activeId;
    state.searchTimer = setTimeout(async () => {
      try {
        const hits = await api(`/api/chats/${chatId}/messages/search?q=${encodeURIComponent(q)}`);
        if (state.activeId !== chatId || $("#message-search").value.trim() !== q) return;
        results.innerHTML = "";
        if (!hits.length) { results.innerHTML = '<div class="sheet-sub">Ничего не найдено</div>'; return; }
        for (const hit of hits) {
          const btn = document.createElement("button"); btn.className = "search-result"; btn.type = "button";
          const small = document.createElement("small"); small.textContent = `${hit.author_name} · ${new Date(hit.created_at*1000).toLocaleString("ru-RU")}`;
          const text = document.createElement("span"); text.textContent = hit.text || "Вложение";
          btn.append(small,text); btn.addEventListener("click", async () => {
            $("#search-modal").classList.add("hidden"); await loadMessageContext(chatId, hit.id);
          }); results.appendChild(btn);
        }
      } catch (ex) { results.textContent = ex.message; }
    }, 250);
  });

  /* ---- удаление сообщения: у себя или у всех (у собеседника) ---- */

  let deleteMessageTargets = []; // 6.44: одно сообщение или пачка выбранных

  function openDeleteMessages(list) {
    list = (list || []).filter(Boolean);
    const sheet = $("#msg-delete");
    if (!sheet || !list.length) return;
    deleteMessageTargets = list;
    const one = list.length === 1 ? list[0] : null;
    const own = list.every((m) => m.user_id === state.me.id);
    const chat = state.chats.find((c) => c.id === list[0].chat_id);
    const direct = !chat || chat.type === "direct";
    const allBtn = sheet.querySelector('[data-del="all"]');
    allBtn.classList.toggle("hidden", !own);
    allBtn.textContent = direct ? "🗑 Удалить у обоих" : "🗑 Удалить у всех";
    const titleEl = sheet.querySelector(".sheet-title");
    if (titleEl) titleEl.textContent = one ? "Удалить сообщение?" : `Удалить сообщений: ${list.length}?`;
    const sub = $("#msg-delete-sub");
    if (sub) {
      if (!one) {
        sub.textContent = own
          ? "Выбранные сообщения исчезнут " + (direct ? "у обоих." : "у всех участников группы.") + " «У себя» — останутся только у тебя."
          : "Чужие сообщения можно убрать только у себя — у остальных они останутся.";
      } else {
        sub.textContent = own
          ? (direct ? "У обоих — сообщение исчезнет и у собеседника. У себя — останется только у него."
                    : "У всех — сообщение исчезнет у всех участников группы. У себя — увидишь только ты.")
          : "Чужое сообщение можно убрать только у себя — у остальных оно останется.";
      }
    }
    sheet.classList.remove("hidden");
  }

  function openDeleteMessage(m) { return openDeleteMessages([m]); }

  function closeDeleteMessage() {
    $("#msg-delete")?.classList.add("hidden");
    deleteMessageTargets = [];
  }

  $("#msg-delete")?.addEventListener("click", (e) => {
    if (e.target.id === "msg-delete") { closeDeleteMessage(); return; }
    const btn = e.target.closest("[data-del]");
    if (!btn || !deleteMessageTargets.length) return;
    const targets = deleteMessageTargets.slice();
    const scope = btn.dataset.del;
    closeDeleteMessage();
    if (scope === "me" || scope === "all") deleteMessages(targets, scope);
  });

  // Разделитель дня без единого сообщения под ним больше не нужен.
  function tidyDaySeps(box) {
    box.querySelectorAll(".day-sep").forEach((sep) => {
      let el = sep.nextElementSibling;
      let hasMessage = false;
      while (el && !el.classList.contains("day-sep")) {
        if (el.classList.contains("msg")) { hasMessage = true; break; }
        el = el.nextElementSibling;
      }
      if (!hasMessage) sep.remove();
    });
  }

  function removeMessageNode(id) {
    const box = $("#messages");
    if (!box) return;
    box.querySelectorAll(`.msg[data-id="${Number(id)}"]`).forEach((el) => el.remove());
    tidyDaySeps(box);
  }

  function forgetCachedMessage(chatId, id) {
    const cached = cacheGet(K.msgs(chatId));
    if (Array.isArray(cached)) cacheSet(K.msgs(chatId), cached.filter((x) => x.id !== id));
  }

  // 6.38: выкинуть из кеша всю ленту чата (после чистки старых постов канала).
  function forgetCachedMessages(chatId) {
    try { localStorage.removeItem(K.msgs(chatId)); } catch (_) {}
  }

  async function deleteMessages(list, scope) {
    // 6.44: можно удалить одно сообщение (как раньше) или сразу несколько выбранных
    let ok = 0, fail = 0, lastErr = "";
    for (const m of list || []) {
      try {
        await api(`/api/chats/${m.chat_id}/messages/${m.id}?scope=${scope}`, { method: "DELETE" });
        ok++;
        removeMessageNode(m.id);
        forgetCachedMessage(m.chat_id, m.id);
        if (state.replyTo && state.replyTo.id === m.id) { state.replyTo = null; paintComposerPreview(); }
      } catch (err) { fail++; lastErr = (err && err.message) || ""; }
    }
    if (list.length === 1) {
      if (ok) toast(scope === "all" ? "Сообщение удалено у всех" : "Сообщение удалено у тебя");
      else toast(lastErr || "Не удалось удалить сообщение");
    } else {
      if (ok) toast(scope === "all" ? `Удалено у всех: ${ok}` : `Удалено у тебя: ${ok}`);
      if (fail) toast(`Не удалось удалить: ${fail}`);
    }
    exitSelectMode();
    await reloadChats();
  }

  async function deleteMessage(m, scope) { return deleteMessages([m], scope); }

  async function reloadChats() {
    try {
      const chats = await api("/api/chats");
      if (!Array.isArray(chats)) return;
      state.chats = chats;
      cacheSet(K.chats, chats);
      renderChatList();
    } catch (_) {}
  }

  /* ---- удаление чата: у себя или у обоих (у собеседника) ---- */

  let chatActionTarget = null;

  function openChatActions(chat) {
    const sheet = $("#chat-actions");
    if (!sheet) return;
    chatActionTarget = chat;
    const direct = chat.type === "direct";
    const title = direct ? (otherMember(chat)?.display_name || "Чат") : (chat.title || "Группа");
    const head = $("#chat-actions-title");
    if (head) head.textContent = title;
    const allBtn = sheet.querySelector('[data-chat-act="delete-all"]');
    const canAll = direct || chat.created_by === state.me.id;
    allBtn.classList.toggle("hidden", !canAll);
    allBtn.textContent = direct ? "🗑 Удалить у меня и у собеседника" : "🗑 Удалить у всех";
    const meBtn = sheet.querySelector('[data-chat-act="delete-me"]');
    if (meBtn) meBtn.textContent = direct ? "👤 Удалить только у меня" : "👤 Удалить только у себя";
    // «Покинуть группу» — только у групп: в личном чате то же самое делает «Удалить только у меня».
    const leaveBtn = sheet.querySelector('[data-chat-act="leave"]');
    if (leaveBtn) leaveBtn.classList.toggle("hidden", direct);
    const pinBtn = sheet.querySelector('[data-chat-act="pin"]');
    if (pinBtn) pinBtn.textContent = chat.pinned ? "📌 Открепить чат" : "📌 Закрепить чат";
    const muteBtn = sheet.querySelector('[data-chat-act="mute"]');
    if (muteBtn) muteBtn.textContent = chat.muted ? "🔔 Включить звук" : "🔕 Отключить звук";
    sheet.classList.remove("hidden");
  }

  function closeChatActions() {
    $("#chat-actions")?.classList.add("hidden");
    chatActionTarget = null;
  }

  // 6.44: экспорт переписки файлом (.txt). Файл собирает сервер (/api/chats/{id}/export):
  // в браузере скачивается ссылкой, в Android-приложении — через мост saveFile (как медиа).
  function exportChat(chat) {
    if (!chat) return;
    const d = new Date();
    const pad = (x) => String(x).padStart(2, "0");
    const stamp = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}`;
    const title = chat.type === "direct" ? (otherMember(chat)?.display_name || "чат") : (chat.title || "чат");
    const safe = String(title).replace(/[\\/:*?"<>|\s]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 40) || "chat";
    const name = `chat-${safe}-${stamp}.txt`;
    const url = `/api/chats/${chat.id}/export?format=txt&token=${encodeURIComponent(state.token || "")}`;
    const androidApp = window.SyndicateAndroid || null;
    if (androidApp && typeof androidApp.saveFile === "function") {
      try {
        androidApp.saveFile(new URL(url, location.href).href, name);
        toast("Экспорт переписки сохраняем в «Загрузки»…");
        return;
      } catch (_) {}
    }
    try {
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      a.remove();
      toast("Экспорт переписки: " + name);
    } catch (_) { toast("Не удалось выгрузить переписку", "error"); }
  }

  async function setChatSetting(chat, patch) {
    try {
      const fresh = await api(`/api/chats/${chat.id}/settings`, { method: "PUT", body: patch });
      if (fresh && fresh.id) upsertChat(fresh);
      else Object.assign(chat, patch);
      const current = state.chats.find((c) => c.id === chat.id) || chat;
      renderChatList();
      if (state.activeId === chat.id) paintChatMute(current);
      const what = current.is_channel ? "канала" : "чата";
      if (patch.pinned !== undefined) toast(patch.pinned ? "Чат закреплён" : "Чат откреплён");
      else toast(patch.muted ? `Уведомления ${what} отключены` : `Уведомления ${what} включены`);
    } catch (ex) { toast(ex.message, "error"); }
  }

  // 6.37: «⟳» в шапке канала — обновить ленту вручную (то же, что потянуть её вниз).
  $("#btn-chat-refresh")?.addEventListener("click", () => refreshChannel(state.activeId));

  // Колокольчик в шапке открытого чата/канала: вкл/выкл уведомления одним нажатием.
  $("#btn-chat-mute")?.addEventListener("click", () => {
    const chat = state.chats.find((c) => c.id === state.activeId);
    if (chat) setChatSetting(chat, { muted: !chat.muted });
  });

  $("#chat-actions")?.addEventListener("click", (e) => {
    if (e.target.id === "chat-actions") { closeChatActions(); return; }
    const btn = e.target.closest("[data-chat-act]");
    if (!btn || !chatActionTarget) return;
    const chat = chatActionTarget;
    const act = btn.dataset.chatAct;
    closeChatActions();
    if (act === "delete-me") deleteChat(chat, "me");
    else if (act === "delete-all") deleteChat(chat, "all");
    else if (act === "leave") openLeaveChat(chat);
    else if (act === "pin") setChatSetting(chat, { pinned: !chat.pinned });
    else if (act === "mute") setChatSetting(chat, { muted: !chat.muted });
    else if (act === "export") exportChat(chat); // 6.44
  });

  // Вернуться из чата к списку чатов (как кнопка «Назад»). true — чат был открыт и закрыт.
  // Зовётся стрелкой ‹, системной кнопкой «Назад» Android (window.syndicateBack) и после
  // удаления/выхода из открытого чата. Кнопка «Покинуть» в шапке чата делает больше — leaveChat.
  function closeChat() {
    if (!state.activeId) return false;
    state.newFrom = null;
    saveScroll(); // запомнить, где читали, — при следующем открытии вернёмся туда же
    showEmptyPane();
    return true;
  }

  // Пустая панель чата — как до выбора чата (после удаления открытого чата).
  function showEmptyPane() {
    const pane = $("#chat-pane");
    if (!pane) return;
    exitSelectMode(); // 6.44
    releaseScrollPin(false);
    pane.classList.remove("open");
    pane.classList.add("empty");
    $("#chat-view")?.classList.add("hidden");
    if (!document.querySelector("#empty-state")) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.id = "empty-state";
      empty.innerHTML = '<div class="empty-icon">♠</div><p>Выбери чат слева или найди друга через поиск</p>';
      pane.insertBefore(empty, pane.firstChild);
    }
    state.activeId = null;
    renderChatList();
  }

  async function deleteChat(chat, scope) {
    try {
      await api(`/api/chats/${chat.id}?scope=${scope}`, { method: "DELETE" });
      state.chats = state.chats.filter((c) => c.id !== chat.id);
      cacheSet(K.chats, state.chats);
      if (scope === "me") {
        try { localStorage.removeItem(K.msgs(chat.id)); localStorage.removeItem(K.pos(chat.id)); } catch (_) {}
      }
      if (state.activeId === chat.id) showEmptyPane();
      renderChatList();
      const direct = chat.type === "direct";
      toast(scope === "all" ? (direct ? "Чат удалён у тебя и у собеседника" : "Чат удалён у всех")
                            : "Чат удалён у тебя");
    } catch (err) {
      toast(err.message || "Не удалось удалить чат");
    }
  }

  /* ---- покинуть чат: группа — выйти из участников, личный — убрать у себя ---- */

  let leaveChatTarget = null;

  function openLeaveChat(chat) {
    const sheet = $("#leave-chat");
    if (!sheet || !chat) return;
    leaveChatTarget = chat;
    const group = chat.type === "group";
    const name = group ? (chat.title || "Группа") : (otherMember(chat)?.display_name || "Чат");
    const title = $("#leave-chat-title");
    const channel = !!chat.is_channel;
    if (title) title.textContent = channel ? `Отписаться от канала «${name}»?` : group ? `Покинуть группу «${name}»?` : `Покинуть чат с «${name}»?`;
    const sub = $("#leave-chat-sub");
    if (sub) sub.textContent = channel
      ? "Посты канала больше не будут приходить. Вернуться можно через «📢» в шапке — там все каналы."
      : group
      ? "Ты выйдешь из участников группы и перестанешь получать её сообщения. Вернуться можно, только если тебя снова добавят в группу."
      : "Личный чат исчезнет у тебя. Переписка у собеседника останется; если он напишет снова — чат вернётся.";
    sheet.classList.remove("hidden");
  }

  function closeLeaveChat() {
    $("#leave-chat")?.classList.add("hidden");
    leaveChatTarget = null;
  }

  async function leaveChat(chat) {
    try {
      await api(`/api/chats/${chat.id}/leave`, { method: "POST" });
      state.chats = state.chats.filter((c) => c.id !== chat.id);
      cacheSet(K.chats, state.chats);
      try { localStorage.removeItem(K.msgs(chat.id)); localStorage.removeItem(K.pos(chat.id)); } catch (_) {}
      if (state.activeId === chat.id) showEmptyPane();
      renderChatList();
      toast(chat.is_channel ? "Отписались от канала" : chat.type === "group" ? "Группа покинута" : "Чат удалён у тебя");
    } catch (err) {
      toast(err.message || "Не удалось покинуть чат");
    }
  }

  $("#leave-chat")?.addEventListener("click", (e) => {
    if (e.target.id === "leave-chat") { closeLeaveChat(); return; }
    if (e.target.closest("#leave-chat-cancel")) { closeLeaveChat(); return; }
    if (e.target.closest("#leave-chat-confirm")) {
      const chat = leaveChatTarget;
      closeLeaveChat();
      if (chat) leaveChat(chat);
    }
  });

  let lightboxMedia = null;
  let lightboxMessage = null;

  // 6.45: масштаб фото в лайтбоксе — колесо мыши, щипок двумя пальцами, двойной клик/тап, перетаскивание.
  // scale — масштаб, tx/ty — сдвиг в пикселях экрана: transform: translate(tx,ty) scale(s).
  const LB_MIN_SCALE = 1;
  const LB_MAX_SCALE = 5;
  const LB_DBL_SCALE = 2.5;
  const lbZoom = { scale: 1, tx: 0, ty: 0, pointers: new Map(), pinch: null, drag: null, lastTapAt: 0, lastTapX: 0, lastTapY: 0, touchAt: 0 };

  function lbApplyZoom() {
    const img = $("#lightbox-img");
    if (!img) return;
    const z = lbZoom;
    if (z.scale <= 1.001) { z.scale = 1; z.tx = 0; z.ty = 0; }
    img.style.transform = z.scale === 1 ? "" : `translate(${Math.round(z.tx)}px, ${Math.round(z.ty)}px) scale(${z.scale})`;
    img.classList.toggle("zoomed", z.scale > 1);
    const level = $("#lightbox-zoom-reset");
    if (level) level.textContent = Math.round(z.scale * 100) + "%";
  }

  // Не даём увеличенному фото уехать за края: сдвиг ограничен половиной «лишней» ширины/высоты.
  function lbClampZoom() {
    const img = $("#lightbox-img");
    const box = $("#lightbox");
    const z = lbZoom;
    if (!img || !box) return;
    const w = img.offsetWidth, h = img.offsetHeight;
    const cs = getComputedStyle(box);
    const stageW = box.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0);
    const stageH = box.clientHeight - (parseFloat(cs.paddingTop) || 0) - (parseFloat(cs.paddingBottom) || 0);
    if (!w || !h || stageW <= 0 || stageH <= 0) return; // раскладка ещё не посчитана (или тестовый JSDOM)
    const maxX = Math.max(0, (w * z.scale - stageW) / 2);
    const maxY = Math.max(0, (h * z.scale - stageH) / 2);
    z.tx = Math.min(maxX, Math.max(-maxX, z.tx));
    z.ty = Math.min(maxY, Math.max(-maxY, z.ty));
  }

  // Масштаб «вокруг точки» (clientX/clientY): точка под курсором/пальцами остаётся на месте.
  // Без координат — вокруг центра картинки.
  function lbZoomTo(nextScale, clientX, clientY) {
    const img = $("#lightbox-img");
    if (!img) return;
    const z = lbZoom;
    const s1 = Math.min(LB_MAX_SCALE, Math.max(LB_MIN_SCALE, nextScale));
    if (Math.abs(s1 - z.scale) < 0.0001) return;
    const r = img.getBoundingClientRect();
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    const px = typeof clientX === "number" ? clientX : cx;
    const py = typeof clientY === "number" ? clientY : cy;
    const k = 1 - s1 / z.scale;
    z.tx += (px - cx) * k;
    z.ty += (py - cy) * k;
    z.scale = s1;
    lbClampZoom();
    lbApplyZoom();
  }

  function lbToggleZoom(clientX, clientY) {
    const z = lbZoom;
    if (z.scale > 1.01) { z.scale = 1; z.tx = 0; z.ty = 0; lbApplyZoom(); return; }
    lbZoomTo(LB_DBL_SCALE, clientX, clientY);
  }

  function lbResetZoom() {
    const z = lbZoom;
    z.scale = 1; z.tx = 0; z.ty = 0;
    z.pinch = null; z.drag = null; z.pointers.clear();
    z.lastTapAt = 0;
    lbApplyZoom();
  }

  function setLightboxZoomVisible(on) {
    const bar = $("#lightbox-zoom");
    if (bar) bar.classList.toggle("hidden", !on);
  }

  // 6.38: лайтбокс показывает и фото, и видео (#lightbox-video — плеер с управлением).
  function openLightbox(src, media, message) {
    const box = $("#lightbox");
    const img = $("#lightbox-img");
    const vid = $("#lightbox-video");
    if (!box || !img) return;
    lightboxMedia = media || null;
    lightboxMessage = message || null;
    const isVideo = !!(media && media.kind === "video");
    lbResetZoom();
    if (vid && isVideo) {
      img.classList.add("hidden");
      img.removeAttribute("src");
      vid.classList.remove("hidden");
      vid.src = src;
      try { const p = vid.play(); if (p && p.catch) p.catch(() => {}); } catch (_) {}
    } else {
      if (vid) {
        try { vid.pause(); } catch (_) {}
        vid.classList.add("hidden");
        vid.removeAttribute("src");
        try { vid.load(); } catch (_) {}
      }
      img.classList.remove("hidden");
      img.src = isVideo ? "" : src;
    }
    const actions = $("#lightbox-actions");
    if (actions) actions.classList.toggle("hidden", !media);
    setLightboxZoomVisible(!isVideo); // 6.45: кнопки масштаба — только у фото
    box.classList.remove("hidden");
  }

  function closeLightbox() {
    const box = $("#lightbox");
    const img = $("#lightbox-img");
    const vid = $("#lightbox-video");
    if (box) box.classList.add("hidden");
    if (img) { img.src = ""; img.classList.remove("hidden"); }
    if (vid) {
      try { vid.pause(); } catch (_) {}
      vid.classList.add("hidden");
      vid.removeAttribute("src");
      try { vid.load(); } catch (_) {}
    }
    lbResetZoom();
    setLightboxZoomVisible(false);
    lightboxMedia = null;
    lightboxMessage = null;
  }

  // Клик по фону (не по картинке/плееру и не по кнопкам) или по крестику закрывает лайтбокс.
  $("#lightbox")?.addEventListener("click", (e) => {
    if (e.target && e.target.id === "lightbox") closeLightbox();
  });
  $("#lightbox-close")?.addEventListener("click", closeLightbox);
  $("#lightbox-save")?.addEventListener("click", (e) => {
    e.stopPropagation();
    if (lightboxMedia) saveMedia(lightboxMedia);
  });
  $("#lightbox-forward")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const m = lightboxMessage;
    closeLightbox();
    if (m) openForward(m);
  });

  // 6.45: жесты и кнопки масштаба фото в лайтбоксе.
  (function initLightboxZoom() {
    const box = $("#lightbox");
    const img = $("#lightbox-img");
    if (!box || !img) return;
    const z = lbZoom;
    const shownImg = () => !box.classList.contains("hidden") && !img.classList.contains("hidden");
    const pointers = z.pointers;
    const two = () => {
      const pts = Array.from(pointers.values());
      return pts.length >= 2 ? [pts[0], pts[1]] : null;
    };

    // Щипок двумя пальцами: масштаб по расстоянию между пальцами, сдвиг — по их середине.
    function pinchStart() {
      const p = two();
      if (!p) return;
      const r = img.getBoundingClientRect();
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
      z.pinch = {
        dist: Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) || 1,
        scale: z.scale,
        tx: z.tx, ty: z.ty,
        mx: (p[0].x + p[1].x) / 2, my: (p[0].y + p[1].y) / 2,
        cx: cx - z.tx, cy: cy - z.ty, // центр картинки на экране без сдвига
      };
      z.drag = null;
    }
    function pinchMove() {
      const p = two(), pn = z.pinch;
      if (!p || !pn) return;
      const dist = Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) || 1;
      const mx = (p[0].x + p[1].x) / 2, my = (p[0].y + p[1].y) / 2;
      const s = Math.min(LB_MAX_SCALE, Math.max(LB_MIN_SCALE, pn.scale * (dist / pn.dist)));
      // точка картинки, которая была под серединой пальцев в начале щипка
      const ux = (pn.mx - pn.cx - pn.tx) / pn.scale;
      const uy = (pn.my - pn.cy - pn.ty) / pn.scale;
      z.scale = s;
      z.tx = mx - pn.cx - s * ux;
      z.ty = my - pn.cy - s * uy;
      if (z.scale <= 1.001) { z.scale = 1; z.tx = 0; z.ty = 0; }
      lbClampZoom();
      lbApplyZoom();
    }

    img.addEventListener("pointerdown", (e) => {
      if (!shownImg()) return;
      if (e.pointerType === "mouse" && e.button !== 0) return;
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      try { img.setPointerCapture(e.pointerId); } catch (_) {}
      if (pointers.size === 1) {
        z.drag = { x: e.clientX, y: e.clientY, tx: z.tx, ty: z.ty, moved: 0 };
      } else if (pointers.size === 2) {
        pinchStart();
      }
      e.preventDefault();
    });

    img.addEventListener("pointermove", (e) => {
      const p = pointers.get(e.pointerId);
      if (!p || !shownImg()) return;
      p.x = e.clientX; p.y = e.clientY;
      if (pointers.size >= 2) { pinchMove(); e.preventDefault(); return; }
      if (z.drag && z.scale > 1) {
        const dx = e.clientX - z.drag.x, dy = e.clientY - z.drag.y;
        z.drag.moved = Math.max(z.drag.moved, Math.abs(dx) + Math.abs(dy));
        z.tx = z.drag.tx + dx; z.ty = z.drag.ty + dy;
        lbClampZoom();
        lbApplyZoom();
        e.preventDefault();
      }
    });

    function pointerEnd(e) {
      const p = pointers.get(e.pointerId);
      if (!p) return;
      pointers.delete(e.pointerId);
      try { img.releasePointerCapture(e.pointerId); } catch (_) {}
      if (pointers.size < 2) z.pinch = null;
      if (pointers.size === 1) {
        // один палец остался после щипка — продолжаем перетаскивание с него
        const rest = Array.from(pointers.values())[0];
        z.drag = { x: rest.x, y: rest.y, tx: z.tx, ty: z.ty, moved: 99 };
        return;
      }
      if (pointers.size > 0) return;
      const drag = z.drag;
      z.drag = null;
      // Двойной тап (касание без сдвига): переключаем 100% ↔ 250% в точку тапа.
      if (e.type !== "pointerup" || !drag || drag.moved > 12) return;
      const isTouch = e.pointerType !== "mouse";
      if (isTouch) z.touchAt = Date.now();
      const now = Date.now();
      const near = Math.abs(e.clientX - z.lastTapX) < 32 && Math.abs(e.clientY - z.lastTapY) < 32;
      if (now - z.lastTapAt < 350 && near) {
        z.lastTapAt = 0;
        lbToggleZoom(e.clientX, e.clientY);
      } else {
        z.lastTapAt = now; z.lastTapX = e.clientX; z.lastTapY = e.clientY;
      }
    }
    img.addEventListener("pointerup", pointerEnd);
    img.addEventListener("pointercancel", pointerEnd);

    // Двойной клик мышью (и двойной тап в браузерах, которые сами шлют dblclick).
    img.addEventListener("dblclick", (e) => {
      if (!shownImg()) return;
      if (Date.now() - z.touchAt < 600) return; // уже обработано двойным тапом
      e.preventDefault();
      lbToggleZoom(e.clientX, e.clientY);
    });

    // Колесо мыши: плавный масштаб к курсору.
    box.addEventListener("wheel", (e) => {
      if (!shownImg()) return;
      e.preventDefault();
      const dy = e.deltaMode === 1 ? e.deltaY * 16 : (e.deltaMode === 2 ? e.deltaY * 400 : e.deltaY);
      lbZoomTo(z.scale * Math.pow(1.0015, -dy), e.clientX, e.clientY);
    }, { passive: false });

    // Кнопки масштаба.
    $("#lightbox-zoom-in")?.addEventListener("click", (e) => { e.stopPropagation(); lbZoomTo(z.scale * 1.5); });
    $("#lightbox-zoom-out")?.addEventListener("click", (e) => { e.stopPropagation(); lbZoomTo(z.scale / 1.5); });
    $("#lightbox-zoom-reset")?.addEventListener("click", (e) => { e.stopPropagation(); lbResetZoom(); });

    // Клавиатура: + / − / 0 (сброс).
    document.addEventListener("keydown", (e) => {
      if (!shownImg() || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "+" || e.key === "=") { e.preventDefault(); lbZoomTo(z.scale * 1.5); }
      else if (e.key === "-" || e.key === "_") { e.preventDefault(); lbZoomTo(z.scale / 1.5); }
      else if (e.key === "0") { e.preventDefault(); lbResetZoom(); }
    });
  })();
  function paintComposerPreview() {
    const box = $("#composer-preview");
    if (!box) return;
    let html = "";
    if (state.replyTo) {
      html += `<div class="chip reply-chip">` +
        `<div class="chip-body"><div class="chip-head">Ответ: ${esc(state.replyTo.author_name)}</div>` +
        `<div class="chip-text">${esc(state.replyTo.text || "Фото")}</div></div>` +
        `<button type="button" class="chip-cancel" data-cancel="reply" title="Отменить ответ">✕</button></div>`;
    }
    if (state.pendingImage) {
      html += `<div class="chip photo-chip">` +
        `<img class="chip-photo" src="${esc(state.pendingImage.dataUrl)}" alt="">` +
        `<div class="chip-body"><div class="chip-head">Фото прикреплено</div></div>` +
        `<button type="button" class="chip-cancel" data-cancel="photo" title="Убрать фото">✕</button></div>`;
    }
    if (state.pendingFile) {
      html += `<div class="chip file-chip">` +
        `<div class="file-icon">📄</div>` +
        `<div class="chip-body"><div class="chip-head">Файл прикреплён</div>` +
        `<div class="chip-text">${esc(state.pendingFile.name)} · ${fmtSize(state.pendingFile.size)}</div></div>` +
        `<button type="button" class="chip-cancel" data-cancel="file" title="Убрать файл">✕</button></div>`;
    }
    box.innerHTML = html;
    box.classList.toggle("hidden", !html);
  }

  $("#composer-preview")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".chip-cancel");
    if (!btn) return;
    if (btn.dataset.cancel === "reply") state.replyTo = null;
    if (btn.dataset.cancel === "photo") state.pendingImage = null;
    if (btn.dataset.cancel === "file") state.pendingFile = null;
    paintComposerPreview();
  });

  const MAX_FILE_MB = 50;  // 6.38: хватает на видео из галереи телефона

  // Скрепка открывает выбор: «Фото» (сжимается, как раньше) или «Файл» (любой).
  $("#composer-photo")?.addEventListener("click", () => {
    if (!state.activeId) return;
    $("#emoji-panel")?.classList.add("hidden");
    $("#attach-menu")?.classList.toggle("hidden");
  });

  // 6.44: пикер эмодзи над полем ввода — вставляет эмодзи туда, где стоит курсор.
  function insertIntoComposer(text) {
    const input = $("#composer-input");
    if (!input || !text) return;
    const val = String(input.value || "");
    const start = typeof input.selectionStart === "number" ? input.selectionStart : val.length;
    const end = typeof input.selectionEnd === "number" ? input.selectionEnd : start;
    const next = val.slice(0, start) + text + val.slice(end);
    input.value = next.slice(0, 4000);
    const pos = Math.min(start + text.length, input.value.length);
    try { input.setSelectionRange(pos, pos); } catch (_) {}
    input.focus();
    if (state.activeId) draftSet(state.activeId, input.value);
  }
  $("#composer-emoji")?.addEventListener("click", () => {
    if (!state.activeId) return;
    $("#attach-menu")?.classList.add("hidden");
    $("#emoji-panel")?.classList.toggle("hidden");
  });
  $("#emoji-panel")?.addEventListener("click", (e) => {
    const btn = e.target && e.target.closest ? e.target.closest("button[data-emoji]") : null;
    if (!btn) return;
    insertIntoComposer(btn.dataset.emoji);
  });
  $("#attach-photo")?.addEventListener("click", () => {
    $("#attach-menu")?.classList.add("hidden");
    $("#composer-file")?.click();
  });
  $("#attach-file")?.addEventListener("click", () => {
    $("#attach-menu")?.classList.add("hidden");
    $("#composer-anyfile")?.click();
  });

  $("#composer-file")?.addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    try {
      state.pendingImage = await resizePhotoFile(file);
      paintComposerPreview();
    } catch (_) {}
  });

  // «Файл»: картинку всё равно уменьшаем (как фото), остальное — как есть.
  $("#composer-anyfile")?.addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    const type = file.type || "";
    if (type.startsWith("image/") && !type.includes("svg")) {
      try {
        state.pendingImage = await resizePhotoFile(file);
        paintComposerPreview();
        return;
      } catch (_) { /* не прочиталась как картинка — шлём файлом */ }
    }
    if (file.size > MAX_FILE_MB * 1024 * 1024) {
      toast("Файл больше " + MAX_FILE_MB + " МБ");
      return;
    }
    state.pendingFile = { file, name: file.name || "файл", size: file.size };
    paintComposerPreview();
  });

  $("#composer-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#composer-input");
    const text = input.value.trim();
    const image = state.pendingImage;
    const file = state.pendingFile;
    const reply = state.replyTo;
    if ((!text && !image && !file) || !state.activeId) return;
    input.value = "";
    state.pendingImage = null;
    state.pendingFile = null;
    state.replyTo = null;
    paintComposerPreview();
    const chatId = state.activeId;
    draftSet(chatId, "");
    if (file) {
      // Файл шлём сразу (в очереди на устройстве его не сохранить): при сбое вернём текст в поле.
      try {
        const params = new URLSearchParams({ name: file.name, text, client_id: newClientId() });
        if (reply) params.set("reply_to", String(reply.id));
        const sent = await uploadChatFile(chatId, file.file, params);
        if (sent && sent.id && state.activeId === chatId && appendMessage(sent)) {
          const chat = state.chats.find((c) => c.id === chatId);
          if (chat) chat.last_message = sent;
          renderChatList();
        }
      } catch (err) {
        input.value = text;
        state.pendingFile = file;
        if (reply) state.replyTo = reply;
        paintComposerPreview();
        toast(err.message || "Файл не отправился");
        console.error(err);
      }
      return;
    }
    // Текст и фото — в очередь исходящих: пузырь появляется сразу, при сбое — «не отправлено» + «Повторить».
    const entry = {
      client_id: newClientId(),
      chat_id: chatId,
      text,
      image: image ? image.dataUrl : null,
      width: image ? image.width : 0,
      height: image ? image.height : 0,
      reply_to: reply ? reply.id : null,
      created_at: Math.floor(Date.now() / 1000),
      status: "pending",
    };
    outboxAdd(entry);
    outboxPaint(entry);
    outboxSend(chatId, entry.client_id);
  });

  $("#composer-input").addEventListener("input", () => {
    if (state.activeId) draftSet(state.activeId, $("#composer-input").value);
    if (!state.activeId || !state.ws || state.ws.readyState !== 1) return;
    const now = Date.now();
    if (now - state.lastTypingSent < 1800) return;
    state.lastTypingSent = now;
    state.ws.send(JSON.stringify({ type: "typing", chat_id: state.activeId }));
  });

  $("#btn-back").addEventListener("click", closeChat);
  // «Покинуть» в шапке чата — выйти из группы (или убрать личный чат у себя) с подтверждением.
  $("#btn-leave-chat")?.addEventListener("click", () => {
    const chat = state.chats.find((c) => c.id === state.activeId);
    if (chat) openLeaveChat(chat);
  });

  async function markRead(chatId, lastId) {
    if (!lastId) return;
    const chat = state.chats.find((c) => c.id === chatId);
    if (chat && chat.unread === 0 && chat.last_read_id >= lastId) return;
    try {
      await api(`/api/chats/${chatId}/read`, { method: "POST", body: { last_read_id: lastId } });
      if (chat) { chat.unread = 0; chat.last_read_id = lastId; }
      // Прочитали — сразу гасим бейдж строки и общий счётчик (иконка, заголовок вкладки).
      const row = document.querySelector(`#chat-list .row[data-chat-id="${chatId}"]`);
      if (row) {
        row.classList.remove("unread");
        const badge = row.querySelector(".badge");
        if (badge) badge.remove();
      }
      updateUnreadBadge();
    } catch (_) {}
  }

  let wsRetryTimer = null;
  let wsRetryDelay = 1000;
  let wsLastSeen = 0;   // когда последний раз что-то пришло от сервера (pong, событие)
  let wsSuspend = false; // Android: приложение свёрнуто, сокет закрыт намеренно

  function connectWs() {
    if (!state.token || wsSuspend) return;
    if (state.ws && (state.ws.readyState === 0 || state.ws.readyState === 1)) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(
      `${proto}://${location.host}/ws?token=${encodeURIComponent(state.token)}`);
    state.ws = ws;
    wsLastSeen = Date.now();

    ws.onopen = () => {
      wsLastSeen = Date.now();
      wsRetryDelay = 1000;
      try { ws.send(JSON.stringify({ type: "ping" })); } catch (_) {}
      // Пока соединения не было, сообщения могли прийти — догружаем список и открытый чат.
      resync();
      outboxFlush();
    };
    ws.onmessage = (event) => {
      wsLastSeen = Date.now();
      let data;
      try { data = JSON.parse(event.data); } catch (_) { return; }
      handleEvent(data);
    };
    ws.onclose = () => {
      if (state.ws !== ws) return; // это старый сокет, уже заменённый новым
      state.ws = null;
      if (!state.token || wsSuspend) return;
      clearTimeout(wsRetryTimer);
      wsRetryTimer = setTimeout(connectWs, wsRetryDelay);
      wsRetryDelay = Math.min(wsRetryDelay * 2, 10000);
    };
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
  }

  // Мобильная сеть молча роняет соединение: readyState ещё OPEN, а сервер уже не слышит.
  // Поэтому раз в 20 секунд стучимся (сервер отвечает pong), а если минуту тишины —
  // закрываем сокет и переподключаемся; resync() после подключения догрузит пропущенное.
  const WS_PING_MS = 20000;
  const WS_DEAD_MS = 60000;
  setInterval(() => {
    const ws = state.ws;
    if (!ws || ws.readyState !== 1) return;
    if (Date.now() - wsLastSeen > WS_DEAD_MS) {
      try { ws.close(); } catch (_) {}
      return;
    }
    try { ws.send(JSON.stringify({ type: "ping" })); } catch (_) { try { ws.close(); } catch (_) {} }
  }, WS_PING_MS);

  // Догрузить то, что пришло, пока WebSocket был недоступен: список чатов и открытый чат.
  let resyncTimer = null;
  function resync() {
    clearTimeout(resyncTimer);
    resyncTimer = setTimeout(() => { resyncNow().catch(() => {}); }, 30);
  }
  async function resyncNow() {
    if (!state.token) return;
    try {
      const chats = await api("/api/chats");
      state.chats = chats;
      cacheSet(K.chats, chats);
      renderChatList();
    } catch (_) {}
    await syncActiveChat();
  }
  async function syncActiveChat() {
    const chatId = state.activeId;
    if (!chatId) return;
    let messages;
    try { messages = await api(`/api/chats/${chatId}/messages`); } catch (_) { return; }
    if (state.activeId !== chatId) return;
    const box = $("#messages");
    const have = new Set(Array.from(box.querySelectorAll(".msg")).map((el) => Number(el.dataset.id)));
    const fresh = messages.filter((m) => !have.has(m.id)).sort((a, b) => a.id - b.id);
    if (fresh.length) {
      const near = box.scrollHeight - box.scrollTop - box.clientHeight < 160;
      fresh.forEach((m) => appendMessage(m, { quiet: true }));
      if (near) box.scrollTop = box.scrollHeight;
      const last = messages[messages.length - 1];
      if (last) markRead(chatId, last.id);
    }
    updateScrollBottomBtn();
    cacheSet(K.msgs(chatId), messages);
    renderChatList();
  }

  function upsertChat(chat) {
    const idx = state.chats.findIndex((c) => c.id === chat.id);
    if (idx >= 0) state.chats[idx] = Object.assign({}, state.chats[idx], chat);
    else state.chats.push(chat);
  }

  function handleEvent(data) {
    if (data.type === "message") {
      const msg = data.message;
      if (msg && msg.client_id && state.me && msg.user_id === state.me.id) {
        outboxRemove(msg.chat_id, msg.client_id);
        const local = outboxNode(msg.client_id);
        if (local) local.remove();
      }
      const chat = state.chats.find((c) => c.id === msg.chat_id);
      const isActive = state.activeId === msg.chat_id;
      if (msg.user_id !== state.me.id) {
        const mentioned = mentionsMe(msg.text);
        if (mentioned) {
          notifyIncoming("Вас упомянули",
            (chat ? chat.title + ": " : "") + (msgPreview(msg) || "Сообщение"));
        } else if (!chat || !chat.muted) {
          notifyIncoming(chat ? chat.title : msg.author_name, msgPreview(msg) || "Сообщение");
        }
      }
      if (chat) {
        chat.last_message = msg;
        if (!isActive && msg.user_id !== state.me.id) chat.unread = (chat.unread || 0) + 1;
      }
      if (isActive) {
        appendMessage(msg);
        if (msg.user_id !== state.me.id) markRead(msg.chat_id, msg.id);
        clearTyping(msg.chat_id);
      }
      renderChatList();
    } else if (data.type === "message_updated" || data.type === "reactions_updated") {
      if (data.message) updateMessage(data.message);
    } else if (data.type === "pin_updated") {
      const chat=state.chats.find(c=>c.id===data.chat_id);
      if(chat) chat.pinned_message_id=data.message_id || null;
      if(state.activeId===data.chat_id) renderPinnedBar(chat);
      renderChatList();
    } else if (data.type === "chat_removed") {
      state.chats=state.chats.filter(c=>c.id!==data.chat_id);
      if(state.activeId===data.chat_id) showEmptyPane();
      renderChatList();
    } else if (data.type === "message_deleted") {
      if (data.chat_id === state.activeId) removeMessageNode(data.message_id);
      forgetCachedMessage(data.chat_id, data.message_id);
      if (state.replyTo && state.replyTo.id === data.message_id) { state.replyTo = null; paintComposerPreview(); }
      reloadChats();
    } else if (data.type === "channel_cleaned") {
      // 6.38: сервер вычистил старые посты тематического канала — перечитываем ленту, если она открыта.
      forgetCachedMessages(data.chat_id);
      if (data.chat_id === state.activeId) openChat(data.chat_id);
      reloadChats();
    } else if (data.type === "chat_deleted") {
      state.chats = state.chats.filter((c) => c.id !== data.chat_id);
      cacheSet(K.chats, state.chats);
      if (state.activeId === data.chat_id) showEmptyPane();
      renderChatList();
    } else if (data.type === "chat_upsert") {
      upsertChat(data.chat);
      if (data.chat && data.chat.id === state.activeId) {
        const title = data.chat.type === "direct" ? (otherMember(data.chat)?.display_name || "Чат") : data.chat.title;
        $("#chat-title").textContent = title;
        $("#chat-subtitle").textContent = chatSubtitle(data.chat);
        const peer = data.chat.type === "direct" ? otherMember(data.chat) : null;
        paintAvatar($("#chat-avatar"), peer ? peer.avatar_color : "#5e8bb5",
          peer ? peer.display_name : data.chat.title, peer ? peer.avatar : data.chat.avatar);
        $("#btn-group-manage").classList.toggle("hidden", !canManageGroup(data.chat));
        refreshChannelUi(data.chat);
        paintChatMute(data.chat);
        renderPinnedBar(data.chat);
      }
      renderChatList();
    } else if (data.type === "user_registered") {
      if (data.user && state.me && data.user.id !== state.me.id) {
        notifyIncoming("Новый участник", data.user.display_name + " присоединился к синдикату");
      }
      renderChatList();
    } else if (data.type === "user_update") {
      applyUserUpdate(data.user);
    } else if (data.type === "user_deleted") {
      // 6.37: администратор удалил пользователя — перечитываем чаты (личные с ним исчезли).
      const gone = data.user_id;
      const active = state.chats.find((c) => c.id === state.activeId);
      if (active && active.type === "direct" && active.members.some((m) => m.id === gone)) showEmptyPane();
      reloadChats();
    } else if (data.type === "typing") {
      if (data.chat_id === state.activeId && data.user_id !== state.me.id) {
        showTyping(data.chat_id, data.name);
      }
    } else if (data.type === "read") {
      // 6.58: собеседник дочитал до last_read_id — обновляем галочки «прочитано» в личке
      const chat = state.chats.find((c) => c.id === data.chat_id);
      if (chat && data.user_id !== state.me.id && chat.type === "direct") {
        const prev = Number(chat.peer_last_read_id) || 0;
        if (Number(data.last_read_id) > prev) {
          chat.peer_last_read_id = data.last_read_id;
          cacheSet(K.chats, state.chats);
          if (state.activeId === chat.id) refreshTicks(chat);
        }
      }
    } else if (data.type === "presence") {
      for (const chat of state.chats) {
        const member = chat.members.find((m) => m.id === data.user_id);
        if (member) member.online = data.online;
      }
      const active = state.chats.find((c) => c.id === state.activeId);
      if (active) $("#chat-subtitle").textContent = chatSubtitle(active);
      renderChatList();
    }
  }

  function applyUserUpdate(user) {
    if (!user) return;
    if (state.me && user.id === state.me.id) {
      state.me = Object.assign({}, state.me, user);
      paintAvatar($("#me-avatar"), state.me.avatar_color, state.me.display_name, state.me.avatar);
      window.dispatchEvent(new CustomEvent("syn:me", { detail: state.me }));
    }
    for (const chat of state.chats) {
      const member = chat.members.find((m) => m.id === user.id);
      if (member) Object.assign(member, user);
    }
    renderChatList();
    const active = state.chats.find((c) => c.id === state.activeId);
    if (active) {
      if (active.type === "direct") {
        const peer = otherMember(active);
        if (peer && peer.id === user.id) {
          paintAvatar($("#chat-avatar"), peer.avatar_color, peer.display_name, peer.avatar);
        }
      }
      document.querySelectorAll(`.msg[data-uid="${user.id}"] .avatar`).forEach((el) => {
        paintAvatar(el, user.avatar_color, user.display_name, user.avatar);
      });
    }
  }

  /* Фото профиля. Клик по своему аватару открывает выбор файла, картинка
     обрезается в квадрат 256×256 и уходит на сервер. */
  const avatarInput = document.createElement("input");
  avatarInput.type = "file";
  avatarInput.accept = "image/*";
  avatarInput.style.display = "none";
  document.body.appendChild(avatarInput);

  function flashMeStatus(text) {
    const el = $("#me-status");
    if (!el) return;
    el.textContent = text;
    setTimeout(() => { if (el.textContent === text) el.textContent = "в сети"; }, 3000);
  }

  function resizeAvatarFile(file) {
    return new Promise((resolve, reject) => {
      const blobUrl = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        try {
          const side = Math.min(img.naturalWidth, img.naturalHeight);
          const canvas = document.createElement("canvas");
          canvas.width = 256;
          canvas.height = 256;
          const ctx = canvas.getContext("2d");
          ctx.drawImage(img,
            (img.naturalWidth - side) / 2, (img.naturalHeight - side) / 2, side, side,
            0, 0, 256, 256);
          URL.revokeObjectURL(blobUrl);
          resolve(canvas.toDataURL("image/jpeg", 0.86));
        } catch (err) {
          URL.revokeObjectURL(blobUrl);
          reject(err);
        }
      };
      img.onerror = () => {
        URL.revokeObjectURL(blobUrl);
        reject(new Error("Не удалось прочитать картинку"));
      };
      img.src = blobUrl;
    });
  }

  $("#me-avatar")?.addEventListener("click", () => {
    if (!state.token) return;
    avatarInput.click();
  });

  avatarInput.addEventListener("change", async () => {
    const file = avatarInput.files && avatarInput.files[0];
    avatarInput.value = "";
    if (!file) return;
    try {
      const dataUrl = await resizeAvatarFile(file);
      const updated = await api("/api/avatar", { method: "POST", body: { image: dataUrl } });
      applyUserUpdate(updated);
    } catch (err) {
      flashMeStatus("Фото не загрузилось");
    }
  });

  function showTyping(chatId, name) {
    const el = $("#typing");
    if (!el) return;
    el.innerHTML = `<span>${esc(name)} печатает…</span>`;
    clearTimeout(state.typingTimers.get(chatId));
    state.typingTimers.set(chatId, setTimeout(() => { el.innerHTML = ""; }, 3500));
  }

  function clearTyping(chatId) {
    const el = $("#typing");
    if (el) el.innerHTML = "";
    clearTimeout(state.typingTimers.get(chatId));
    state.typingTimers.delete(chatId);
  }

  /* ---- 6.44: выбор нескольких сообщений — переслать или удалить пачкой ---- */

  function updateSelectBar() {
    const bar = $("#select-bar");
    if (!bar) return;
    bar.classList.toggle("hidden", !state.selectMode);
    const label = $("#select-count");
    if (label) label.textContent = `Выбрано: ${state.selectedIds.size}`;
    for (const sel of ["#select-forward", "#select-delete"]) {
      const b = $(sel);
      if (b) b.disabled = state.selectedIds.size === 0;
    }
  }

  function syncSelectClasses() {
    const box = $("#messages");
    if (!box) return;
    box.classList.toggle("selecting", !!state.selectMode);
    box.querySelectorAll(".msg").forEach((el) => {
      const id = Number(el.dataset.id);
      el.classList.toggle("selectable", !!state.selectMode);
      el.classList.toggle("selected", !!state.selectMode && state.selectedIds.has(id));
    });
  }

  function enterSelectMode(m) {
    state.selectMode = true;
    state.selectedIds = new Set();
    if (m && m.id) state.selectedIds.add(m.id);
    syncSelectClasses();
    updateSelectBar();
  }

  function exitSelectMode() {
    if (!state.selectMode && !state.selectedIds.size) return;
    state.selectMode = false;
    state.selectedIds = new Set();
    syncSelectClasses();
    updateSelectBar();
  }

  function toggleSelected(id) {
    const n = Number(id);
    if (!n) return;
    if (state.selectedIds.has(n)) state.selectedIds.delete(n); else state.selectedIds.add(n);
    const el = document.querySelector(`#messages .msg[data-id="${n}"]`);
    if (el) el.classList.toggle("selected", state.selectedIds.has(n));
    updateSelectBar();
  }

  function selectedMessages() {
    return (state.currentMessages || []).filter((m) => state.selectedIds.has(m.id));
  }

  // В режиме выбора клик по сообщению — это отметка (перехватываем раньше остальных обработчиков).
  $("#messages")?.addEventListener("click", (e) => {
    if (!state.selectMode) return;
    const el = e.target && e.target.closest ? e.target.closest(".msg") : null;
    if (!el) return;
    e.preventDefault();
    e.stopPropagation();
    toggleSelected(el.dataset.id);
  }, true);

  $("#select-cancel")?.addEventListener("click", () => exitSelectMode());
  $("#select-forward")?.addEventListener("click", () => {
    const list = selectedMessages();
    if (!list.length) return;
    openForwardMany(list);
  });
  $("#select-delete")?.addEventListener("click", () => {
    const list = selectedMessages();
    if (!list.length) return;
    openDeleteMessages(list);
  });

  /* ---- пересылка сообщений: фото, файлы, текст ---- */

  let forwardQueue = [];

  function openForward(m) { return openForwardMany(m ? [m] : []); }

  async function openForwardMany(items) {
    // 6.44: пересылаем одно сообщение (как раньше) или пачку выбранных по очереди
    forwardQueue = (items || []).filter(Boolean);
    if (!forwardQueue.length) return;
    $("#forward-error").textContent = "";
    $("#forward-modal").classList.remove("hidden");
    const list = $("#forward-list");
    list.innerHTML = '<div class="empty-state" style="font-size:13px">Загружаем…</div>';
    let chats = state.chats;
    try {
      chats = await api("/api/chats");
      state.chats = chats;
      cacheSet(K.chats, chats);
      renderChatList();
    } catch (_) {}
    if (!forwardQueue.length) return;
    const sorted = [...chats].sort((a, b) => {
      const ta = a.last_message ? a.last_message.created_at : a.created_at;
      const tb = b.last_message ? b.last_message.created_at : b.created_at;
      return tb - ta;
    });
    list.innerHTML = "";
    if (!sorted.length) {
      list.innerHTML = '<div class="empty-state" style="font-size:13px">' +
        "Чатов пока нет. Найди собеседника через поиск ↑</div>";
      return;
    }
    for (const chat of sorted) {
      const row = document.createElement("div");
      row.className = "row";
      const title = chat.type === "direct"
        ? (otherMember(chat)?.display_name || "Чат")
        : chat.title;
      const other = chat.type === "direct" ? otherMember(chat) : null;
      const avHtml = avatarTag(other, title, other ? other.avatar_color : "#5e8bb5");
      row.innerHTML = `
        <div class="avatar-wrap">${avHtml}</div>
        <div class="row-body">
          <div class="row-top"><div class="row-title">${esc(title)}</div></div>
          <div class="row-sub">${chat.type === "group" ? "группа" : "личный чат"}</div>
        </div>`;
      row.addEventListener("click", async () => {
        const targets = forwardQueue.slice();
        if (!targets.length) return;
        let ok = 0, lastErr = "";
        for (const fm of targets) {
          try {
            const sent = await api(`/api/chats/${chat.id}/forward`, {
              method: "POST", body: { message_id: fm.id },
            });
            ok++;
            const target = state.chats.find((c) => c.id === chat.id);
            if (target && sent && sent.id) target.last_message = sent;
            if (state.activeId === chat.id) appendMessage(sent);
          } catch (ex) { lastErr = (ex && ex.message) || ""; }
        }
        if (!ok) {
          $("#forward-error").textContent = lastErr || "Не удалось переслать";
          return;
        }
        $("#forward-modal").classList.add("hidden");
        forwardQueue = [];
        exitSelectMode();
        renderChatList();
        cacheSet(K.chats, state.chats);
        if (targets.length === 1) toast("Переслано в «" + title + "»");
        else if (ok === targets.length) toast(`Переслано ${ok} в «${title}»`);
        else toast(`Переслано ${ok} из ${targets.length} в «${title}»`);
      });
      list.appendChild(row);
    }
  }

  $("#forward-cancel")?.addEventListener("click", () => {
    $("#forward-modal").classList.add("hidden");
    forwardQueue = [];
  });
  $("#forward-modal")?.addEventListener("click", (e) => {
    if (e.target.id === "forward-modal") {
      $("#forward-modal").classList.add("hidden");
      forwardQueue = [];
    }
  });

  let deferredInstall = null;

  const isStandalone = () => {
    try {
      return window.matchMedia("(display-mode: standalone)").matches
        || window.navigator.standalone === true;
    } catch (_) { return false; }
  };

  const hideInstallBanner = () => $("#install-banner")?.classList.add("hidden");

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredInstall = e;
    if (!isStandalone() && !localStorage.getItem("syndicate_install_hidden")) {
      $("#install-banner")?.classList.remove("hidden");
    }
  });

  window.addEventListener("appinstalled", () => {
    hideInstallBanner();
    deferredInstall = null;
  });

  $("#install-close")?.addEventListener("click", () => {
    hideInstallBanner();
    localStorage.setItem("syndicate_install_hidden", "1");
  });

  $("#install-go")?.addEventListener("click", async () => {
    if (deferredInstall) {
      deferredInstall.prompt();
      const choice = await deferredInstall.userChoice.catch(() => null);
      if (choice && choice.outcome === "accepted") hideInstallBanner();
      deferredInstall = null;
      return;
    }
    const hint = $("#install-hint");
    if (hint) hint.textContent = "Нажми «Поделиться» внизу экрана → «На экран Домой»";
  });

  function showIosHint() {
    const ua = navigator.userAgent || "";
    const isIos = /iPad|iPhone|iPod/.test(ua) || (/Macintosh/.test(ua) && "ontouchend" in document);
    if (!isIos || isStandalone() || localStorage.getItem("syndicate_install_hidden")) return;
    const go = $("#install-go");
    if (go) go.classList.add("hidden");
    const hint = $("#install-hint");
    if (hint) hint.textContent = "«Поделиться» → «На экран Домой»";
    $("#install-banner")?.classList.remove("hidden");
  }

  /* ------------------------------------------------------------- уведомления */

  // Внутри Android-приложения есть свой мост: он показывает системное
  // уведомление, пока приложение свёрнуто. В браузере работает Web Push.
  const androidApp = window.SyndicateAndroid || null;

  // В WebView нет браузерного Notification API — там про систему знает только Android.
  // Что он отвечает: "on" — уведомления разрешены, "off" — разрешения ещё нет,
  // "denied"/"channel" — выключены в настройках телефона (приложение или канал),
  // null — APK постарше, который про это ничего не знает.
  function androidSystemState() {
    if (!androidApp) return null;
    try {
      if (typeof androidApp.notificationState === "function") {
        return String(androidApp.notificationState());
      }
      // Старый APK умеет только «да/нет». «Нет» — это НЕ «можно включить», а
      // «телефон сейчас не показывает уведомления» (запрещено или выключено в
      // настройках). Пусть так и показываем, иначе строка врёт «включены»,
      // пока на сервере висит старый FCM-токен.
      if (typeof androidApp.notificationsEnabled === "function") {
        return androidApp.notificationsEnabled() ? "on" : "denied";
      }
    } catch (_) {}
    return null;
  }

  // Строка внизу списка чатов показывает, ДОЙДУТ ли уведомления на самом деле:
  //   on     — система разрешает и телефон (или браузер) привязан к серверу;
  //   off    — можно включить (нажатие на строку);
  //   denied — выключены в настройках телефона/браузера;
  //   na     — канал уведомлений на сервере не настроен.
  let notifyMode = "off";
  let notifyBusy = false;
  let notifyFlashTimer = null;

  // Временная надпись в строке уведомлений — что именно произошло после нажатия.
  // Через несколько секунд строка возвращается к обычному состоянию.
  function flashNotify(text, kind) {
    const bar = $("#btn-notify");
    const label = $("#notify-text");
    if (!bar || !label) return;
    clearTimeout(notifyFlashTimer);
    label.textContent = text;
    bar.classList.toggle("on", kind === "ok" ? true : kind !== "err" && notifyMode === "on");
    notifyFlashTimer = setTimeout(() => {
      notifyFlashTimer = null;
      refreshNotifyState();
    }, kind === "wait" ? 5000 : 7000);
  }

  // Проверочное уведомление: сервер шлёт его на привязанные устройства. Так видно,
  // что канал действительно работает, а не просто «разрешение есть».
  async function notifySelfTest() {
    flashNotify("Отправляем проверочное…", "wait");
    let res = null;
    try { res = await api("/api/fcm/test", { method: "POST" }); } catch (_) {}
    if (res && res.ok) {
      flashNotify("Проверочное уведомление отправлено", "ok");
    } else {
      const why = res && res.reason ? String(res.reason) : "не дошло до телефона";
      flashNotify("Не доставлено: " + why.slice(0, 60), "err");
    }
  }

  async function refreshNotifyState() {
    if (!androidApp) return;
    const sys = androidSystemState();
    // Телефон сам говорит, что уведомления не показываются: запрещено в
    // настройках / выключен канал / разрешение ещё не спрашивали. Сервер тут
    // ни при чём — старый FCM-токен на нём не должен превращать это в «включены».
    if (sys === "denied" || sys === "channel") { paintNotify("denied"); return; }
    if (sys === "off") { paintNotify("off"); return; }
    let server = null;
    try { server = await api("/api/fcm/status"); } catch (_) {}
    // Сервер не ответил — не пугаем человека, показываем то, что знает система.
    if (!server) { paintNotify(sys === "on" ? "on" : "off"); return; }
    if (server.enabled === false) { paintNotify("na"); return; }
    // «Включены» — только если система разрешает И телефон реально привязан к
    // серверу (есть FCM-токен): без этого разрешение есть, а уведомления не придут.
    if (sys === "on") { paintNotify(server.my_devices > 0 ? "on" : "off"); return; }
    paintNotify("off");
  }

  // Android зовёт это, когда пользователь ответил на запрос разрешения
  // или вернулся из настроек уведомлений телефона.
  window.__syndicateNotifyChanged = function () {
    if (!androidApp) return;
    refreshNotifyState().then(() => {
      // Разрешение есть, а телефон ещё не привязан — просим токен заново.
      if (notifyMode === "off" && androidSystemState() === "on" && androidApp.requestFcmToken) {
        try { androidApp.requestFcmToken(); } catch (_) {}
      }
    }).catch(() => {});
  };

  function notifyIncoming(title, body) {
    if (!androidApp || !document.hidden) return;
    try {
      androidApp.notify(String(title || "Синдикат"), String(body || "Новое сообщение"));
    } catch (_) {}
  }

  function pushReady() {
    return ("serviceWorker" in navigator) && ("PushManager" in window) && ("Notification" in window);
  }

  function keyToBytes(base64) {
    const pad = "=".repeat((4 - (base64.length % 4)) % 4);
    const raw = atob((base64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function paintNotify(mode) {
    const bar = $("#btn-notify");
    const text = $("#notify-text");
    if (!bar || !text) return;
    clearTimeout(notifyFlashTimer);
    notifyFlashTimer = null;
    notifyMode = mode;
    bar.classList.toggle("on", mode === "on");
    if (mode === "on") text.textContent = "Уведомления включены";
    else if (mode === "denied") text.textContent = androidApp
      ? "Уведомления выключены в настройках телефона"
      : "Запрещены в настройках браузера";
    else if (mode === "na") text.textContent = "Уведомления недоступны";
    else text.textContent = "Включить уведомления";
  }

  async function subscribePush(interactive) {
    if (!pushReady()) { paintNotify("na"); return false; }
    if (Notification.permission === "denied") { paintNotify("denied"); return false; }
    if (Notification.permission === "default") {
      if (!interactive) { paintNotify("off"); return false; }
      const answer = await Notification.requestPermission();
      if (answer !== "granted") {
        paintNotify(answer === "denied" ? "denied" : "off");
        return false;
      }
    }
    try {
      const info = await api("/api/push/key");
      if (!info || !info.enabled) { paintNotify("na"); return false; }
      const reg = await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (!sub) {
        sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: keyToBytes(info.public_key),
        });
      }
      await api("/api/push/subscribe", { method: "POST", body: { subscription: sub.toJSON() } });
      paintNotify("on");
      localStorage.setItem("syndicate_push", "1");
      return true;
    } catch (_) {
      paintNotify("off");
      return false;
    }
  }

  /* Android-приложение присылает токен устройства сюда: сохраняем его на
     сервере, чтобы уведомления доходили, когда приложение закрыто. */
  let fcmPostAt = 0;
  window.__syndicateFcmToken = function (token) {
    if (!token || !state.token) return;
    const value = String(token);
    const now = Date.now();
    // Раньше при совпадении с сохранённым токеном запрос на сервер не уходил вовсе —
    // и если сервер токен потерял (почистил «мёртвые», переустановили базу), привязка
    // не восстанавливалась и уведомления молча не приходили. Теперь пересылаем всегда
    // (не чаще раза в минуту) и пересчитываем состояние строки.
    if (localStorage.getItem("syndicate_fcm") === value && now - fcmPostAt < 60000) return;
    fcmPostAt = now;
    api("/api/fcm/register", { method: "POST", body: { token: value, platform: "android" } })
      .then(() => { localStorage.setItem("syndicate_fcm", value); return refreshNotifyState(); })
      .catch(() => {});
  };

  // Нажатие на строку уведомлений всегда что-то делает:
  //  • система не разрешает/канал выключен — запрос разрешения или экран настроек;
  //  • разрешение есть, но привязки нет — просим FCM-токен;
  //  • «включены» — отправляем проверочное уведомление и показываем результат.
  // Раньше при «включены» нажатие просто ничего не делало.
  $("#btn-notify")?.addEventListener("click", async () => {
    if (!androidApp) {
      subscribePush(true).catch(() => paintNotify("off"));
      return;
    }
    if (notifyBusy) return;
    notifyBusy = true;
    try {
      const sys = androidSystemState();
      const canAsk = typeof androidApp.requestNotifications === "function";
      const canToken = typeof androidApp.requestFcmToken === "function";
      if (!canAsk && !canToken) {
        // APK старше моста уведомлений: сам он ничего не умеет — честно говорим.
        flashNotify("Обновите приложение «Синдикат»", "err");
        return;
      }
      if (sys !== "on" && canAsk) {
        try { androidApp.requestNotifications(); } catch (_) {}
      }
      if (canToken) {
        // Просим токен всегда — даже при «включены»: привязка могла потеряться
        // на сервере (новая база, вторая установка), и тогда статус сам не изменится.
        try { androidApp.requestFcmToken(); } catch (_) {}
      }
      flashNotify("Проверяем…", "wait");
      await new Promise((resolve) => setTimeout(resolve, 900));
      await refreshNotifyState();
      if (notifyMode === "on") await notifySelfTest();
    } finally {
      notifyBusy = false;
    }
  });

  // Нажали на уведомление — открываем нужный чат.
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.addEventListener("message", (event) => {
      const data = event.data || {};
      if (data.type !== "open") return;
      try {
        const url = new URL(data.url, location.origin);
        const chatId = Number(url.searchParams.get("chat") || 0);
        if (chatId) openChat(chatId).catch(() => {});
      } catch (_) {}
    });
  }

  function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    });
  }

  registerServiceWorker();
  setTimeout(showIosHint, 2500);

  /* Если при запуске нет связи (телефон только проснулся, сервер ещё отвечает),
     вход НЕ сбрасываем: токен остаётся в localStorage, а мы пробуем снова.
     Разлогинивает только явный 401 от сервера — это делает api(). */
  let bootRetryTimer = null;

  function bootWithRetry() {
    clearTimeout(bootRetryTimer);
    bootRetryTimer = null;
    boot().then(() => {
      const err = $("#auth-error");
      if (err && err.dataset.boot === "1") { err.textContent = ""; delete err.dataset.boot; }
    }).catch(() => {
      if (!state.token) return; // 401: api() уже разлогинил
      const err = $("#auth-error");
      const appShown = !$("#app").classList.contains("hidden");
      if (err && !appShown) { // приложение из кеша уже на экране — молча пробуем ещё
        err.textContent = "Нет связи с сервером. Пробуем снова\u2026";
        err.dataset.boot = "1";
      }
      bootRetryTimer = setTimeout(bootWithRetry, 3000);
    });
  }

  // Системная кнопка «Назад» Android: MainActivity.onBackPressed() спрашивает у страницы
  // window.syndicateBack(). Закрываем по одному верхнее окно (фото → меню → окна → чат),
  // а когда закрывать нечего — возвращаем false, и оболочка сворачивает приложение.
  function closeTopLayer(includeChat) {
    const shown = (sel) => { const el = $(sel); return !!el && !el.classList.contains("hidden"); };
    const runMod = (at) => backHandlers.slice().sort((a, b) => a.at - b.at)
      .some((h) => h.at === at && h.run());
    if (shown("#onboarding")) {   // 6.58: онбординг новичка — закрывается первым
      if (window.__syndicateFinishOnboarding) window.__syndicateFinishOnboarding();
      else $("#onboarding").classList.add("hidden");
      return true;
    }
    if (runMod(4)) return true;                                        // 6.59: меню в шапке (раньше остальных окон)
    if (runMod(5)) return true;                                        // 6.67: часы и календарь
    if (runMod(10)) return true;                                       // поиск по всем чатам
    if (shown("#search-modal")) { $("#search-modal").classList.add("hidden"); return true; }
    if (shown("#people-search-panel")) { closePeopleSearch(); return true; }
    if (runMod(30)) return true;                                       // настройки отображения
    if (runMod(35)) return true;                                       // администрирование
    if (shown("#lightbox")) { closeLightbox(); return true; }
    if (shown("#msg-actions")) { closeMessageActions(); return true; }
    if (shown("#msg-delete")) { closeDeleteMessage(); return true; }
    if (shown("#password-modal")) {   // 6.58: смена пароля
      if (window.__syndicateClosePassword) window.__syndicateClosePassword();
      else $("#password-modal").classList.add("hidden");
      return true;
    }
    if (shown("#leave-chat")) { closeLeaveChat(); return true; }
    if (shown("#chat-actions")) { closeChatActions(); return true; }
    if (shown("#forward-modal")) { $("#forward-modal").classList.add("hidden"); return true; }
    if (shown("#modal")) { $("#modal").classList.add("hidden"); return true; }
    if (shown("#pchannel-modal")) { $("#pchannel-modal").classList.add("hidden"); return true; }
    if (shown("#channels-modal")) { $("#channels-modal").classList.add("hidden"); return true; }
    if (shown("#emoji-panel")) { $("#emoji-panel").classList.add("hidden"); return true; }
    if (shown("#attach-menu")) { $("#attach-menu").classList.add("hidden"); return true; }
    if (state.selectMode) { exitSelectMode(); return true; } // 6.44: «Назад» выходит из выбора сообщений
    return includeChat ? closeChat() : false; // «Назад» в конце закрывает чат, Escape — нет
  }
  window.syndicateBack = function () { return closeTopLayer(true); };

  // Верхнее (последнее открытое) окно — чтобы Tab не выпускал из него фокус.
  function topDialog() {
    const order = ["#clock-calendar", "#search-all-panel", "#settings-panel", "#admin-panel", "#search-modal", "#forward-modal",
                   "#pchannel-modal", "#modal", "#channels-modal", "#msg-actions", "#msg-delete", "#password-modal", "#chat-actions", "#leave-chat"];
    for (const sel of order) {
      const el = $(sel);
      if (el && !el.classList.contains("hidden")) return el;
    }
    return null;
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (e.defaultPrevented) return;
      if (closeTopLayer(false)) e.preventDefault();
      return;
    }
    if (e.key !== "Tab") return;
    const dialog = topDialog();
    if (!dialog) return;
    const items = Array.from(dialog.querySelectorAll(
      'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'))
      .filter((el) => !el.closest(".hidden"));
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (!dialog.contains(document.activeElement)) { e.preventDefault(); first.focus(); return; }
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });

  // Ссылки в сообщениях: в браузере открываются новой вкладкой (target="_blank" у <a>),
  // в Android-приложении — в браузере по умолчанию через мост SyndicateAndroid.openExternal.
  function openMessageLink(e, a) {
    const href = String(a.getAttribute("href") || "");
    if (!/^https?:\/\//i.test(href)) { e.preventDefault(); return; }
    if (!androidApp) return; // обычный браузер: сработает сама ссылка
    e.preventDefault();
    e.stopPropagation();
    try {
      if (typeof androidApp.openExternal === "function") { androidApp.openExternal(href); return; }
    } catch (_) {}
    // Старый APK без моста: обычный переход — WebViewClient откроет чужую ссылку в браузере.
    window.location.href = href;
  }
  document.addEventListener("click", (e) => {
    const a = e.target && e.target.closest ? e.target.closest("a.msg-link") : null;
    if (a) openMessageLink(e, a);
  });

  /* ---- модули 6.28: static/js/*.js подключаются в index.html перед app.js.
     Каждый модуль регистрируется в window.SynModules и получает общий контекст. ---- */
  // 6.59: вернуть фокус на кнопку; если она сейчас внутри закрытого меню шапки — на сам значок меню
  function focusReturn(el) {
    if (!el) return;
    el.focus();
    if (document.activeElement !== el) $("#btn-side-menu")?.focus();
  }

  const backHandlers = [];
  const ctx = {
    $, state, api, toast, esc, initials, avatarTag, paintAvatar, otherMember, otherMembers,
    chatSubtitle, msgPreview, fmtTime, dayLabel, listTime, plural,
    friendlyError, editMessage, startReply, openMessageActions,
    BELL_SVG, BELL_OFF_SVG, paintChatMute,
    openChat, openChatAt, loadMessageContext, jumpToMessage, openForward,
    reloadChats, upsertChat, renderChatList, renderMessages, appendMessage, saveScroll,
    showEmptyPane, closeChat, logout, resizeAvatarFile,
    getAndroidApp: () => window.SyndicateAndroid || null,
    backHandlers, cacheGet, cacheSet, K, focusReturn,
  };
  for (const mod of (window.SynModules || [])) {
    try { mod.install(ctx); } catch (err) { console.error("Модуль " + mod.name + " не запустился:", err); }
  }
  // Вложения живут в static/js/media.js и приходят из модуля.
  if (ctx.media) {
    fmtSize = ctx.media.fmtSize;
    saveMedia = ctx.media.saveMedia;
    copyText = ctx.media.copyText;
    resizePhotoFile = ctx.media.resizePhotoFile;
    uploadChatFile = ctx.media.uploadChatFile;
  }

  window.addEventListener("online", () => {
    if (state.token) bootWithRetry();
    resumeSocket();
    outboxFlush();
  });

  if (state.token) {
    bootWithRetry();
  } else {
    switchAuthTab("login");
  }
})();
