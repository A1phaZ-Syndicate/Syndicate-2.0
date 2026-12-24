/* Syndicate — администрирование (6.34): полные права администратора приложения.
   Кнопка в шапке появляется только у того, у кого is_admin (сервер отдаёт это в /api/me).
   В панели: пользователи (создать, сменить имя/пароль, выдать/снять права, удалить)
   и все чаты приложения (удалить любой — личный, группу, канал).
   Все запросы идут на /api/admin/*, сервер ещё раз проверяет права. */
(() => {
  "use strict";

  function install(ctx) {
    const { state, api, toast, esc } = ctx;
    const $ = ctx.$;
    const focusReturn = ctx.focusReturn || ((el) => el && el.focus());
    const panel = $("#admin-panel");
    const openBtn = $("#btn-admin");
    const closeBtn = $("#admin-close");
    const overviewEl = $("#admin-overview");
    const bodyEl = $("#admin-body");
    if (!panel || !openBtn || !bodyEl || !overviewEl) return;

    let loading = false;

    const isAdmin = () => !!(state.me && state.me.is_admin);
    const msg = (ex, fallback) => (ex && ex.message) || fallback;

    function close(focusBack = true) {
      if (panel.classList.contains("hidden")) return;
      panel.classList.add("hidden");
      openBtn.setAttribute("aria-expanded", "false");
      if (focusBack) focusReturn(openBtn);
    }

    function refreshButton() {
      openBtn.classList.toggle("hidden", !isAdmin());
      if (!isAdmin()) close(false);
    }

    function userRow(u) {
      const row = document.createElement("div");
      row.className = "admin-row";
      row.dataset.uid = u.id;
      const tags = (u.is_admin ? '<span class="admin-tag">админ</span>' : "") +
        (u.is_bot ? '<span class="admin-tag bot">бот</span>' : "");
      row.innerHTML = `
        <div class="admin-row-body">
          <div class="admin-row-title">${esc(u.display_name)}${tags}</div>
          <div class="admin-row-sub">@${esc(u.username)} · чатов: ${Number(u.chats) || 0} · сообщений: ${Number(u.messages) || 0}</div>
        </div>
        <div class="admin-acts">
          <button type="button" class="admin-btn" data-act="role">${u.is_admin ? "снять права" : "сделать админом"}</button>
          <button type="button" class="admin-btn" data-act="pass">пароль</button>
          <button type="button" class="admin-btn danger" data-act="del">удалить</button>
        </div>`;
      return row;
    }

    function usersSection(users) {
      const sec = document.createElement("section");
      sec.className = "admin-section";
      sec.id = "admin-users-section";
      sec.innerHTML = `
        <div class="admin-section-title">Пользователи · ${users.length}</div>
        <form id="admin-new-user" class="admin-form">
          <input name="username" placeholder="логин" autocomplete="off" maxlength="32" required>
          <input name="display_name" placeholder="имя" autocomplete="off" maxlength="48">
          <input name="password" type="password" placeholder="пароль" autocomplete="new-password" minlength="6" maxlength="128" required>
          <label class="admin-check"><input type="checkbox" name="is_admin"> админ</label>
          <button type="submit">Создать</button>
        </form>
        <div id="admin-users"></div>`;
      const list = sec.querySelector("#admin-users");
      for (const u of users) list.appendChild(userRow(u));

      list.addEventListener("click", async (e) => {
        const btn = e.target && e.target.closest ? e.target.closest("button[data-act]") : null;
        if (!btn) return;
        const row = btn.closest(".admin-row");
        const u = users.find((x) => String(x.id) === row.dataset.uid);
        if (!u) return;
        btn.disabled = true;
        try {
          if (btn.dataset.act === "role") {
            const yes = window.confirm(u.is_admin
              ? `Снять полные права администратора с ${u.display_name}?`
              : `Выдать ${u.display_name} полные права администратора?`);
            if (!yes) return;
            const fresh = await api(`/api/admin/users/${u.id}`, { method: "PATCH", body: { is_admin: !u.is_admin } });
            if (state.me && fresh && fresh.id === state.me.id) {
              state.me = Object.assign({}, state.me, fresh);
              refreshButton();
            }
            toast(fresh && fresh.is_admin ? "Права администратора выданы" : "Права администратора сняты");
            await load();
          } else if (btn.dataset.act === "pass") {
            const pwd = window.prompt(`Новый пароль для ${u.display_name} (не короче 6 символов):`);
            if (pwd === null) return;
            if (pwd.length < 6) { toast("Пароль — не короче 6 символов", "error"); return; }
            await api(`/api/admin/users/${u.id}`, { method: "PATCH", body: { password: pwd } });
            toast("Пароль изменён");
          } else if (btn.dataset.act === "del") {
            const yes = window.confirm(`Удалить пользователя ${u.display_name} (@${u.username})? Его сообщения, вложения и личные чаты будут стёрты безвозвратно.`);
            if (!yes) return;
            await api(`/api/admin/users/${u.id}`, { method: "DELETE" });
            toast("Пользователь удалён");
            ctx.reloadChats();
            await load();
          }
        } catch (ex) {
          toast(msg(ex, "Не получилось"), "error");
        } finally {
          btn.disabled = false;
        }
      });

      sec.querySelector("#admin-new-user").addEventListener("submit", async (e) => {
        e.preventDefault();
        const form = e.target;
        const field = (name) => form.querySelector(`[name="${name}"]`);
        const body = {
          username: field("username").value.trim(),
          display_name: field("display_name").value.trim() || null,
          password: field("password").value,
          is_admin: field("is_admin").checked,
        };
        if (!/^[A-Za-z0-9_]+$/.test(body.username)) {
          toast("Логин: только латиница, цифры и _", "error");
          return;
        }
        try {
          const made = await api("/api/admin/users", { method: "POST", body });
          toast("Пользователь " + (made && made.display_name) + " создан");
          await load();
        } catch (ex) {
          toast(msg(ex, "Не получилось создать пользователя"), "error");
        }
      });
      return sec;
    }

    function chatRow(ch) {
      const row = document.createElement("div");
      row.className = "admin-row";
      row.dataset.cid = ch.id;
      const kind = ch.is_channel ? "канал" : (ch.type === "direct" ? "личный чат" : "группа");
      const creator = ch.creator_name ? " · создатель: " + esc(ch.creator_name) : "";
      row.innerHTML = `
        <div class="admin-row-body">
          <div class="admin-row-title">${esc(ch.title)}</div>
          <div class="admin-row-sub">${kind} · участников: ${Number(ch.members) || 0} · сообщений: ${Number(ch.messages) || 0}${creator}</div>
        </div>
        <div class="admin-acts"><button type="button" class="admin-btn danger" data-act="delchat">удалить</button></div>`;
      return row;
    }

    function chatsSection(chats) {
      const sec = document.createElement("section");
      sec.className = "admin-section";
      sec.id = "admin-chats-section";
      sec.innerHTML = `<div class="admin-section-title">Чаты · ${chats.length}</div><div id="admin-chats"></div>`;
      const list = sec.querySelector("#admin-chats");
      for (const ch of chats) list.appendChild(chatRow(ch));
      list.addEventListener("click", async (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('button[data-act="delchat"]') : null;
        if (!btn) return;
        const row = btn.closest(".admin-row");
        const ch = chats.find((x) => String(x.id) === row.dataset.cid);
        if (!ch) return;
        if (!window.confirm(`Удалить чат «${ch.title}» целиком? Переписка и вложения будут стёрты у всех.`)) return;
        btn.disabled = true;
        try {
          await api(`/api/admin/chats/${ch.id}`, { method: "DELETE" });
          toast("Чат удалён");
          ctx.reloadChats();
          await load();
        } catch (ex) {
          toast(msg(ex, "Не получилось удалить чат"), "error");
        } finally {
          btn.disabled = false;
        }
      });
      return sec;
    }

    function tgSection(data) {
      const sources = (data && data.sources) || [];
      const channels = (data && data.channels) || [];
      const sec = document.createElement("section");
      sec.className = "admin-section";
      sec.id = "admin-tg-section";
      const options = channels.map((ch) => `<option value="${esc(ch.key)}">${esc(ch.title)}</option>`).join("");
      // 6.50: видно, жив ли фоновый сбор постов и когда он последний раз отработал
      const f = (data && data.feed) || null;
      let feedNote = "";
      if (f) {
        feedNote = f.thread ? "сбор постов: работает" : "сбор постов: поток стоит — перезапустится сам";
        if (f.finished_at) feedNote += " · последний заход: " + new Date(Number(f.finished_at) * 1000).toLocaleString();
        else feedNote += " · заходов ещё не было";
        if (f.source) feedNote += " · сейчас: @" + f.source;
        if (f.held_sec > 60) feedNote += " · цикл идёт уже " + Math.round(f.held_sec / 60) + " мин";
        else if (f.held_sec > 0) feedNote += " · цикл идёт";
        if (f.channels_busy) {
          const busy = Object.keys(f.channels_busy);
          if (busy.length) feedNote += " · заняты каналы: " + busy.join(", ");
        }
      }
      sec.innerHTML = `
        <div class="admin-section-title">Дублирование из Telegram · ${sources.length}</div>
        ${feedNote ? `<div class="admin-note" id="admin-tg-feed">${esc(feedNote)}</div>` : ""}
        <form id="admin-tg-form" class="admin-form">
          <input name="source" placeholder="t.me/канал или @канал" autocomplete="off" maxlength="200" required>
          <select name="channel_key" aria-label="Куда дублировать">${options}</select>
          <button type="submit">Добавить</button>
        </form>
        <div id="admin-tg-list"></div>
        <div class="admin-tg-foot"><button type="button" class="admin-btn" id="admin-tg-sync">проверить сейчас</button></div>`;
      const list = sec.querySelector("#admin-tg-list");
      if (!sources.length) {
        list.innerHTML = `<div class="admin-note">Пока пусто: впиши канал Telegram и выбери, куда из него дублировать посты.</div>`;
      }
      for (const s of sources) {
        const row = document.createElement("div");
        row.className = "admin-row";
        row.dataset.tgid = s.id;
        let status = "ещё не проверялся";
        if (s.last_check) status = "проверен: " + new Date(Number(s.last_check) * 1000).toLocaleString();
        if (s.last_error) status += " · " + s.last_error;
        row.innerHTML = `
          <div class="admin-row-body">
            <div class="admin-row-title">@${esc(s.source)} → ${esc(s.channel_title || s.channel_key)}</div>
            <div class="admin-row-sub">${esc(status)}</div>
          </div>
          <div class="admin-acts">
            <a class="admin-btn" href="${esc(s.url)}" target="_blank" rel="noopener">открыть</a>
            <button type="button" class="admin-btn danger" data-act="deltg">удалить</button>
          </div>`;
        list.appendChild(row);
      }
      list.addEventListener("click", async (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('button[data-act="deltg"]') : null;
        if (!btn) return;
        const row = btn.closest(".admin-row");
        const src = sources.find((x) => String(x.id) === row.dataset.tgid);
        if (!src) return;
        if (!window.confirm(`Убрать дублирование из @${src.source}? Уже вышедшие посты останутся.`)) return;
        btn.disabled = true;
        try {
          await api(`/api/admin/tg-sources/${src.id}`, { method: "DELETE" });
          toast("Правило удалено");
          await load();
        } catch (ex) {
          toast(msg(ex, "Не получилось удалить правило"), "error");
          btn.disabled = false;
        }
      });
      sec.querySelector("#admin-tg-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const form = e.target;
        const body = {
          source: form.querySelector('[name="source"]').value.trim(),
          channel_key: form.querySelector('[name="channel_key"]').value,
        };
        if (!body.source) { toast("Впиши имя канала Telegram", "error"); return; }
        const submit = form.querySelector('button[type="submit"]');
        submit.disabled = true;
        try {
          const made = await api("/api/admin/tg-sources", { method: "POST", body });
          toast(`Канал @${(made && made.source) || body.source} добавлен`);
          await load();
        } catch (ex) {
          toast(msg(ex, "Не получилось добавить канал"), "error");
          submit.disabled = false;
        }
      });
      const syncBtn = sec.querySelector("#admin-tg-sync");
      if (syncBtn) syncBtn.addEventListener("click", async () => {
        syncBtn.disabled = true;
        try {
          const res = await api("/api/admin/tg-sources/sync", { method: "POST" });
          toast(`Проверено. Новых постов: ${Number(res && res.posted) || 0}`);
          await load();
        } catch (ex) {
          toast(msg(ex, "Не получилось проверить каналы"), "error");
          syncBtn.disabled = false;
        }
      });
      return sec;
    }

    function sizeText(n) {
      n = Number(n) || 0;
      if (n >= 1048576) return (n / 1048576).toFixed(1) + " МБ";
      return Math.max(1, Math.round(n / 1024)) + " КБ";
    }

    async function load() {
      if (!isAdmin() || loading) return;
      loading = true;
      try {
        const [ov, users, chats, tg] = await Promise.all([
          api("/api/admin/overview"), api("/api/admin/users"), api("/api/admin/chats"),
          api("/api/admin/tg-sources")]);
        overviewEl.innerHTML = [
          `пользователей: <b>${Number(ov.users) || 0}</b>`,
          `админов: <b>${Number(ov.admins) || 0}</b>`,
          `чатов: <b>${Number(ov.chats) || 0}</b>`,
          `каналов: <b>${Number(ov.channels) || 0}</b>`,
          `сообщений: <b>${Number(ov.messages) || 0}</b>`,
          `вложений: <b>${Number(ov.media) || 0}</b> (${sizeText(ov.media_bytes)})`,
          `версия: <b>${esc(ov.version || "")}</b>`,
        ].map((s) => `<span>${s}</span>`).join("");
        bodyEl.innerHTML = "";
        bodyEl.appendChild(usersSection(users));
        bodyEl.appendChild(tgSection(tg));
        bodyEl.appendChild(chatsSection(chats));
      } catch (ex) {
        overviewEl.innerHTML = "";
        bodyEl.innerHTML = `<div class="admin-note">${esc(msg(ex, "Не получилось загрузить данные администратора"))}</div>`;
      } finally {
        loading = false;
      }
    }

    async function open() {
      if (!isAdmin()) return;
      document.querySelectorAll(".people-search-panel").forEach((p) => {
        if (p !== panel) p.classList.add("hidden");
      });
      panel.classList.remove("hidden");
      openBtn.setAttribute("aria-expanded", "true");
      overviewEl.textContent = "Загрузка…";
      bodyEl.innerHTML = "";
      await load();
      if (closeBtn) closeBtn.focus();
    }

    openBtn.addEventListener("click", () => {
      if (!panel.classList.contains("hidden")) close(); else open();
    });
    if (closeBtn) closeBtn.addEventListener("click", () => close());

    ctx.backHandlers.push({ at: 35, run: () => {
      if (!panel.classList.contains("hidden")) { close(); return true; }
      return false;
    } });

    window.addEventListener("syn:me", refreshButton);
    refreshButton();
    ctx.admin = { open, close, refresh: () => { refreshButton(); if (!panel.classList.contains("hidden")) load(); } };
  }

  (window.SynModules = window.SynModules || []).push({ name: "admin", install });
})();
