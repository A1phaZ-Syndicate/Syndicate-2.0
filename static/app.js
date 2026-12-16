/* Syndicate Messenger — клиент. Без сборщиков: открыл и понял. */
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const state = {
    token: localStorage.getItem("syndicate_token") || null,
    me: null,
    chats: [],
    activeId: null,
    people: [],
    ws: null,
    typingTimers: new Map(),
    lastTypingSent: 0,
    authMode: "login",
  };

  async function api(path, options = {}) {
    const opts = { method: options.method || "GET", headers: {} };
    if (state.token) opts.headers.Authorization = "Bearer " + state.token;
    if (options.body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(options.body);
    }
    const res = await fetch(path, opts);
    if (res.status === 401) {
      logout();
      throw new Error("Сессия истекла, войди заново");
    }
    const data = await res.json().catch(() => null);
    if (!res.ok) throw new Error((data && data.detail) || "Ошибка сети");
    return data;
  }

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));

  const initials = (name) => {
    const parts = String(name || "?").trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return "?";
    return (parts[0][0] + (parts[1] ? parts[1][0] : "")).toUpperCase();
  };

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

  const chatSubtitle = (chat) => {
    if (chat.type === "group") return chat.members.length + " участников";
    const other = otherMember(chat);
    if (!other) return "";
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
      state.token = data.token;
      localStorage.setItem("syndicate_token", data.token);
      state.me = data.user;
      await boot();
    } catch (ex) {
      err.textContent = ex.message;
    }
  });

  function logout() {
    localStorage.removeItem("syndicate_token");
    state.token = null;
    state.me = null;
    state.chats = [];
    state.activeId = null;
    if (state.ws) { try { state.ws.close(); } catch (_) {} state.ws = null; }
    $("#app").classList.add("hidden");
    $("#auth-screen").classList.remove("hidden");
  }

  $("#btn-logout").addEventListener("click", logout);

  async function boot() {
    if (!state.me) state.me = await api("/api/me");
    $("#auth-screen").classList.add("hidden");
    $("#app").classList.remove("hidden");
    $("#me-name").textContent = state.me.display_name;
    paintAvatar($("#me-avatar"), state.me.avatar_color, state.me.display_name);
    state.chats = await api("/api/chats");
    renderChatList();
    connectWs();
    if (window.Notification && Notification.permission === "granted") paintNotify("on");
    else if (window.Notification && Notification.permission === "denied") paintNotify("denied");
    ensurePushSilently();
    if (androidApp && androidApp.requestFcmToken) {
      try { androidApp.requestFcmToken(); } catch (_) {}
    }
  }

  function paintAvatar(el, color, name) {
    el.style.background = color || "#527da3";
    el.textContent = initials(name);
  }

  function renderChatList() {
    const list = $("#chat-list");
    const sorted = [...state.chats].sort((a, b) => {
      const ta = a.last_message ? a.last_message.created_at : a.created_at;
      const tb = b.last_message ? b.last_message.created_at : b.created_at;
      return tb - ta;
    });
    list.innerHTML = "";
    if (!sorted.length) {
      list.innerHTML = '<div class="empty-state" style="margin-top:40px;font-size:13px">' +
        "Пока пусто. Найди друга через поиск ↑</div>";
      return;
    }
    for (const chat of sorted) {
      const row = document.createElement("div");
      row.className = "row" + (chat.id === state.activeId ? " active" : "") +
        (chat.unread ? " unread" : "");
      const last = chat.last_message;
      const title = chat.type === "direct"
        ? (otherMember(chat)?.display_name || "Чат")
        : chat.title;
      const color = chat.type === "direct"
        ? (otherMember(chat)?.avatar_color || "#527da3")
        : "#5e8bb5";
      const preview = last
        ? (last.user_id === state.me.id
            ? "Ты: "
            : (chat.type === "group" ? last.author_name.split(" ")[0] + ": " : "")) + last.text
        : "Нет сообщений";
      const online = chat.type === "direct" && otherMember(chat)?.online;

      row.innerHTML = `
        <div class="avatar-wrap">
          <div class="avatar" style="background:${color}">${esc(initials(title))}</div>
          ${online ? '<div class="dot-online"></div>' : ""}
        </div>
        <div class="row-body">
          <div class="row-top">
            <div class="row-title">${esc(title)}</div>
            <div class="row-time">${last ? listTime(last.created_at) : ""}</div>
          </div>
          <div class="row-top">
            <div class="row-sub">${esc(preview).slice(0, 120)}</div>
            ${chat.unread ? `<div class="badge">${chat.unread}</div>` : ""}
          </div>
        </div>`;
      row.addEventListener("click", () => openChat(chat.id));
      list.appendChild(row);
    }
  }

  let searchTimer = null;
  $("#search").addEventListener("input", (e) => {
    const q = e.target.value.trim();
    clearTimeout(searchTimer);
    if (!q) { $("#people").classList.add("hidden"); return; }
    searchTimer = setTimeout(async () => {
      try {
        const people = await api("/api/users?q=" + encodeURIComponent(q));
        state.people = people;
        renderPeople(people);
      } catch (err) { console.error(err); }
    }, 220);
  });

  function renderPeople(people) {
    const box = $("#people");
    box.classList.remove("hidden");
    box.innerHTML = "";
    if (!people.length) {
      box.innerHTML = '<div class="empty-state" style="font-size:13px">Никого не нашли</div>';
      return;
    }
    for (const p of people) {
      const row = document.createElement("div");
      row.className = "row";
      row.innerHTML = `
        <div class="avatar-wrap">
          <div class="avatar" style="background:${p.avatar_color}">${esc(initials(p.display_name))}</div>
          ${p.online ? '<div class="dot-online"></div>' : ""}
        </div>
        <div class="row-body">
          <div class="row-top"><div class="row-title">${esc(p.display_name)}</div></div>
          <div class="row-sub">@${esc(p.username)}${p.online ? " · в сети" : ""}</div>
        </div>`;
      row.addEventListener("click", async () => {
        const chat = await api("/api/chats/direct/" + p.id, { method: "POST" });
        upsertChat(chat);
        $("#search").value = "";
        box.classList.add("hidden");
        openChat(chat.id);
      });
      box.appendChild(row);
    }
  }

  async function openChat(chatId) {
    state.activeId = chatId;
    const chat = state.chats.find((c) => c.id === chatId);
    if (!chat) return;

    $("#chat-pane").classList.remove("empty");
    $("#chat-pane").classList.add("open");
    $("#chat-view").classList.remove("hidden");
    $("#empty-state")?.remove();

    const title = chat.type === "direct" ? (otherMember(chat)?.display_name || "Чат") : chat.title;
    $("#chat-title").textContent = title;
    paintAvatar($("#chat-avatar"),
      chat.type === "direct" ? otherMember(chat)?.avatar_color : "#5e8bb5", title);
    $("#chat-subtitle").textContent = chatSubtitle(chat);
    const typingEl = $("#typing");
    if (typingEl) typingEl.innerHTML = "";

    const messages = await api(`/api/chats/${chatId}/messages`);
    renderMessages(messages);
    markRead(chatId, messages.length ? messages[messages.length - 1].id : 0);
    renderChatList();
  }

  function renderMessages(messages) {
    const box = $("#messages");
    box.innerHTML = "";
    let prev = null;
    for (const m of messages) {
      if (!prev || dayLabel(prev.created_at) !== dayLabel(m.created_at)) {
        const sep = document.createElement("div");
        sep.className = "day-sep";
        sep.textContent = dayLabel(m.created_at);
        box.appendChild(sep);
      }
      box.appendChild(bubble(m, !!prev && prev.user_id === m.user_id &&
        (m.created_at - prev.created_at) < 300 &&
        dayLabel(prev.created_at) === dayLabel(m.created_at)));
      prev = m;
    }
    box.scrollTop = box.scrollHeight;
  }

  function bubble(m, cont) {
    const own = m.user_id === state.me.id;
    const wrap = document.createElement("div");
    wrap.className = "msg" + (own ? " own" : "") + (cont ? " cont" : "");
    wrap.dataset.id = m.id;

    const av = document.createElement("div");
    av.className = "avatar";
    av.style.background = m.author_color || "#527da3";
    av.textContent = initials(m.author_name);

    const b = document.createElement("div");
    b.className = "bubble";
    const chat = state.chats.find((c) => c.id === m.chat_id);
    const showAuthor = !own && chat && chat.type === "group" && !cont;
    b.innerHTML = (showAuthor
      ? `<div class="author" style="color:${m.author_color}">${esc(m.author_name)}</div>` : "") +
      `<span>${esc(m.text)}</span>` +
      `<span class="meta">${fmtTime(m.created_at)}${own ? " ✓" : ""}</span>`;

    wrap.appendChild(av);
    wrap.appendChild(b);
    return wrap;
  }

  function appendMessage(m) {
    const box = $("#messages");
    const near = box.scrollHeight - box.scrollTop - box.clientHeight < 160;
    const lastSep = box.querySelector(".day-sep:last-of-type");
    if (!lastSep || lastSep.textContent !== dayLabel(m.created_at)) {
      const sep = document.createElement("div");
      sep.className = "day-sep";
      sep.textContent = dayLabel(m.created_at);
      box.appendChild(sep);
    }
    box.appendChild(bubble(m, false));
    if (near || m.user_id === state.me.id) box.scrollTop = box.scrollHeight;
  }

  $("#composer-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#composer-input");
    const text = input.value.trim();
    if (!text || !state.activeId) return;
    input.value = "";
    try {
      await api(`/api/chats/${state.activeId}/messages`, {
        method: "POST", body: { text },
      });
    } catch (err) {
      input.value = text;
      console.error(err);
    }
  });

  $("#composer-input").addEventListener("input", () => {
    if (!state.activeId || !state.ws || state.ws.readyState !== 1) return;
    const now = Date.now();
    if (now - state.lastTypingSent < 1800) return;
    state.lastTypingSent = now;
    state.ws.send(JSON.stringify({ type: "typing", chat_id: state.activeId }));
  });

  $("#btn-back").addEventListener("click", () => {
    $("#chat-pane").classList.remove("open");
    state.activeId = null;
    renderChatList();
  });

  async function markRead(chatId, lastId) {
    if (!lastId) return;
    const chat = state.chats.find((c) => c.id === chatId);
    if (chat && chat.unread === 0 && chat.last_read_id >= lastId) return;
    try {
      await api(`/api/chats/${chatId}/read`, { method: "POST", body: { last_read_id: lastId } });
      if (chat) { chat.unread = 0; chat.last_read_id = lastId; }
    } catch (_) {}
  }

  function connectWs() {
    if (!state.token) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(
      `${proto}://${location.host}/ws?token=${encodeURIComponent(state.token)}`);
    state.ws = ws;

    ws.onmessage = (event) => {
      let data;
      try { data = JSON.parse(event.data); } catch (_) { return; }
      handleEvent(data);
    };
    ws.onclose = () => {
      state.ws = null;
      if (state.token) setTimeout(connectWs, 2000);
    };
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
  }

  function upsertChat(chat) {
    const idx = state.chats.findIndex((c) => c.id === chat.id);
    if (idx >= 0) state.chats[idx] = Object.assign({}, state.chats[idx], chat);
    else state.chats.push(chat);
  }

  function handleEvent(data) {
    if (data.type === "message") {
      const msg = data.message;
      const chat = state.chats.find((c) => c.id === msg.chat_id);
      const isActive = state.activeId === msg.chat_id;
      if (msg.user_id !== state.me.id) {
        notifyIncoming(chat ? chat.title : msg.author_name, msg.text);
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
    } else if (data.type === "chat_upsert") {
      upsertChat(data.chat);
      renderChatList();
    } else if (data.type === "user_registered") {
      if (data.user && state.me && data.user.id !== state.me.id) {
        notifyIncoming("Новый участник", data.user.display_name + " присоединился к синдикату");
      }
      renderChatList();
    } else if (data.type === "typing") {
      if (data.chat_id === state.activeId && data.user_id !== state.me.id) {
        showTyping(data.chat_id, data.name);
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

  let selectedMembers = new Set();

  $("#btn-new-group").addEventListener("click", async () => {
    selectedMembers = new Set();
    $("#group-title").value = "";
    $("#modal-error").textContent = "";
    $("#modal").classList.remove("hidden");
    const people = await api("/api/users?q=");
    const box = $("#modal-people");
    box.innerHTML = "";
    if (!people.length) {
      box.innerHTML = '<div class="empty-state" style="font-size:13px">' +
        "Других пользователей пока нет</div>";
      return;
    }
    for (const p of people) {
      const row = document.createElement("label");
      row.className = "row";
      row.innerHTML = `
        <input type="checkbox" value="${p.id}">
        <div class="avatar" style="background:${p.avatar_color}">${esc(initials(p.display_name))}</div>
        <div class="row-body">
          <div class="row-top"><div class="row-title">${esc(p.display_name)}</div></div>
          <div class="row-sub">@${esc(p.username)}</div>
        </div>`;
      row.querySelector("input").addEventListener("change", (e) => {
        if (e.target.checked) selectedMembers.add(p.id);
        else selectedMembers.delete(p.id);
      });
      box.appendChild(row);
    }
  });

  $("#modal-cancel").addEventListener("click", () => $("#modal").classList.add("hidden"));
  $("#modal").addEventListener("click", (e) => {
    if (e.target.id === "modal") $("#modal").classList.add("hidden");
  });

  $("#modal-create").addEventListener("click", async () => {
    const title = $("#group-title").value.trim();
    const err = $("#modal-error");
    if (!title) { err.textContent = "Введи название группы"; return; }
    if (!selectedMembers.size) { err.textContent = "Отметь хотя бы одного участника"; return; }
    try {
      const chat = await api("/api/chats/group", {
        method: "POST",
        body: { title, member_ids: [...selectedMembers] },
      });
      upsertChat(chat);
      $("#modal").classList.add("hidden");
      renderChatList();
      openChat(chat.id);
    } catch (ex) {
      err.textContent = ex.message;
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
    bar.classList.toggle("on", mode === "on");
    if (mode === "on") text.textContent = "Уведомления включены";
    else if (mode === "denied") text.textContent = "Запрещены в настройках браузера";
    else if (mode === "na") text.textContent = "Уведомления недоступны";
    else text.textContent = "Включить уведомления";
  }

  async function subscribePush(interactive) {
    if (!pushReady()) { paintNotify(androidApp ? "on" : "na"); return false; }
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
  window.__syndicateFcmToken = function (token) {
    if (!token || !state.token) return;
    const value = String(token);
    if (localStorage.getItem("syndicate_fcm") === value) return;
    api("/api/fcm/register", { method: "POST", body: { token: value, platform: "android" } })
      .then(() => localStorage.setItem("syndicate_fcm", value))
      .catch(() => {});
  };

  function ensurePushSilently() {
    if (localStorage.getItem("syndicate_push") !== "1") return;
    if (!pushReady() || Notification.permission !== "granted") return;
    subscribePush(false).catch(() => {});
  }

  $("#btn-notify")?.addEventListener("click", () => {
    subscribePush(true).catch(() => paintNotify("off"));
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

  if (state.token) {
    boot().catch(() => logout());
  } else {
    switchAuthTab("login");
  }
})();
