/* Syndicate — тематические каналы (модуль 6.39): каталог 📢 и личные каналы участника.

   Официальные каналы администрации (channel_owner_id IS NULL) — общие для всех, только для чтения:
   подписка, уведомления. Пользователь их не редактирует, они служат образцом.
   Личные каналы — фишка приложения: участник сам создаёт свой тематический канал, добавляет в него
   любимые Telegram-каналы (источники) и посты оттуда дублируются в его канал.

   Получает общий контекст из app.js: $, state, api, toast, esc, avatarTag, upsertChat, reloadChats,
   openChat, renderChatList, paintChatMute, BELL_SVG, BELL_OFF_SVG. */
(() => {
  "use strict";

  function install(ctx) {
    const { $, state, api, toast, esc, avatarTag, upsertChat, reloadChats, openChat,
            renderChatList, paintChatMute, BELL_SVG, BELL_OFF_SVG } = ctx;

    const modal = $("#channels-modal");
    const list = $("#channels-list");
    const myList = $("#my-channels-list");
    const addBtn = $("#my-channel-add");
    const createForm = $("#my-channel-form");
    const pModal = $("#pchannel-modal");
    if (!modal || !list) return;

    const EMPTY = (text) => `<div class="empty-state" style="font-size:13px">${text}</div>`;

    function closeChannels() {
      modal.classList.add("hidden");
    }

    /* ---- каталог: официальные каналы администрации (как было) + мои личные ---- */

    function openChannelsModal() {
      list.innerHTML = EMPTY("Загружаем…");
      if (myList) myList.innerHTML = EMPTY("Загружаем…");
      if (createForm) createForm.classList.add("hidden");
      if (addBtn) addBtn.classList.remove("hidden");
      modal.classList.remove("hidden");
      api("/api/channels").then((items) => {
        const all = Array.isArray(items) ? items : [];
        renderOfficial(all.filter((ch) => !ch.personal));
        renderMine(all.filter((ch) => ch.personal));
      }).catch(() => {
        list.innerHTML = EMPTY("Не получилось загрузить каналы");
        if (myList) myList.innerHTML = "";
      });
    }

    function renderOfficial(items) {
      list.innerHTML = "";
      if (!items.length) {
        list.innerHTML = EMPTY("Каналов пока нет");
        return;
      }
      for (const ch of items) {
        const row = document.createElement("div");
        row.className = "row";
        const m = !!ch.muted;
        row.innerHTML = `
          <div class="avatar-wrap">${avatarTag({ display_name: ch.title, avatar_color: "#5e8bb5", avatar: ch.avatar || null }, ch.title, "#5e8bb5")}</div>
          <div class="row-body">
            <div class="row-top">
              <div class="row-title">${esc(ch.title)}${m ? '<span class="row-mute" title="Без звука">🔕</span>' : ""}</div>
              <div class="row-time">${ch.joined ? "подписан" : "подписаться"}</div>
            </div>
            <div class="row-sub">${esc(ch.about || "")}</div>
          </div>${ch.joined ? `<button type="button" class="chan-mute${m ? " off" : ""}" title="${m ? "Включить уведомления канала" : "Отключить уведомления канала"}" aria-label="Уведомления канала">${m ? BELL_OFF_SVG : BELL_SVG}</button>` : ""}`;
        const bell = row.querySelector(".chan-mute");
        if (bell) {
          bell.addEventListener("click", async (e) => {
            e.stopPropagation();
            try {
              const fresh = await api(`/api/chats/${ch.id}/settings`, { method: "PUT", body: { muted: !ch.muted } });
              ch.muted = fresh && typeof fresh.muted === "boolean" ? fresh.muted : !ch.muted;
              if (fresh && fresh.id) upsertChat(fresh);
              else {
                const known = state.chats.find((c) => c.id === ch.id);
                if (known) known.muted = ch.muted;
              }
              bell.innerHTML = ch.muted ? BELL_OFF_SVG : BELL_SVG;
              bell.classList.toggle("off", ch.muted);
              bell.title = ch.muted ? "Включить уведомления канала" : "Отключить уведомления канала";
              renderChatList();
              if (state.activeId === ch.id) paintChatMute(state.chats.find((c) => c.id === ch.id));
              toast(ch.muted ? "Уведомления канала отключены" : "Уведомления канала включены");
            } catch (ex) {
              toast(ex.message || "Не получилось изменить уведомления");
            }
          });
        }
        row.addEventListener("click", async () => {
          try {
            if (!ch.joined) await api(`/api/channels/${ch.id}/subscribe`, { method: "POST" });
            modal.classList.add("hidden");
            await reloadChats();
            openChat(ch.id);
          } catch (ex) {
            toast(ex.message || "Не получилось открыть канал");
          }
        });
        list.appendChild(row);
      }
    }

    function renderMine(items) {
      if (!myList) return;
      myList.innerHTML = "";
      if (!items.length) {
        myList.innerHTML = '<div class="empty-state pchannel-empty">Своих каналов пока нет. Создай свой — и посты из любимых Telegram-каналов поедут в него.</div>';
        return;
      }
      for (const ch of items) {
        const row = document.createElement("div");
        row.className = "row pchannel-row";
        row.dataset.chatId = String(ch.id);
        const n = Number(ch.sources) || 0;
        const sub = [esc(ch.about || ""), "источников: " + n].filter(Boolean).join(" · ");
        row.innerHTML = `
          <div class="avatar-wrap">${avatarTag({ display_name: ch.title, avatar_color: "#5e8bb5", avatar: ch.avatar || null }, ch.title, "#5e8bb5")}</div>
          <div class="row-body">
            <div class="row-top">
              <div class="row-title">${esc(ch.title)}</div>
              <div class="row-time">мой канал</div>
            </div>
            <div class="row-sub">${sub}</div>
          </div>
          <button type="button" class="chan-manage" title="Настроить канал" aria-label="Настроить канал">⚙</button>`;
        row.querySelector(".chan-manage").addEventListener("click", (e) => {
          e.stopPropagation();
          openPChannel(ch);
        });
        row.addEventListener("click", () => {
          closeChannels();
          openChat(ch.id);
        });
        myList.appendChild(row);
      }
    }

    function reloadMineQuiet() {
      if (!myList) return;
      api("/api/channels").then((items) => {
        const all = Array.isArray(items) ? items : [];
        renderMine(all.filter((ch) => ch.personal));
      }).catch(() => {});
    }

    /* ---- создать свой личный канал ---- */

    addBtn?.addEventListener("click", () => {
      createForm?.classList.remove("hidden");
      addBtn.classList.add("hidden");
      const input = createForm?.querySelector('[name="title"]');
      if (input) input.focus();
    });

    $("#my-channel-cancel")?.addEventListener("click", () => {
      createForm?.classList.add("hidden");
      createForm?.reset();
      addBtn?.classList.remove("hidden");
    });

    createForm?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const title = (createForm.querySelector('[name="title"]').value || "").trim();
      const about = (createForm.querySelector('[name="about"]').value || "").trim();
      if (!title) { toast("Введи название канала"); return; }
      try {
        const chat = await api("/api/channels/personal", { method: "POST", body: { title, about } });
        if (chat && chat.id) upsertChat(chat);
        createForm.reset();
        createForm.classList.add("hidden");
        addBtn?.classList.remove("hidden");
        closeChannels();
        await reloadChats();
        toast("Канал создан — добавь Telegram-каналы, из которых дублировать посты");
        openPChannel(chat);
      } catch (ex) {
        toast(ex.message || "Не получилось создать канал", "error");
      }
    });

    /* ---- окно управления личным каналом: название, описание, Telegram-источники ---- */

    let pChannel = null;

    function closePChannel() {
      if (pModal) pModal.classList.add("hidden");
      pChannel = null;
    }

    async function openPChannel(chat) {
      if (!pModal || !chat) return;
      pChannel = chat;
      const titleInput = pModal.querySelector('#pchannel-form [name="title"]');
      const aboutInput = pModal.querySelector('#pchannel-form [name="about"]');
      if (titleInput) titleInput.value = chat.title || "";
      if (aboutInput) aboutInput.value = chat.channel_about || "";
      pModal.classList.remove("hidden");
      await loadSources(chat.id);
    }

    async function loadSources(chatId) {
      const box = $("#pchannel-sources");
      if (!box) return;
      box.innerHTML = EMPTY("Загружаем…");
      try {
        const data = await api(`/api/channels/personal/${chatId}/sources`);
        renderSources((data && data.sources) || []);
      } catch (ex) {
        box.innerHTML = EMPTY(esc(ex.message || "Не получилось загрузить источники"));
      }
    }

    function renderSources(sources) {
      const box = $("#pchannel-sources");
      if (!box) return;
      box.innerHTML = "";
      if (!sources.length) {
        box.innerHTML = '<div class="empty-state pchannel-empty">Пока пусто. Добавь Telegram-канал — его новые посты поедут в твой канал.</div>';
        return;
      }
      for (const s of sources) {
        const row = document.createElement("div");
        row.className = "pchannel-source";
        row.dataset.sourceId = String(s.id);
        const sub = s.last_error ? esc(s.last_error) : (s.last_check ? "проверен" : "ещё не проверялся");
        row.innerHTML = `
          <div class="pchannel-source-body">
            <div class="pchannel-source-title">@${esc(s.source)}</div>
            <div class="pchannel-source-sub${s.last_error ? " err" : ""}">${sub}</div>
          </div>
          <button type="button" class="pchannel-source-del" title="Убрать источник" aria-label="Убрать источник из канала">✕</button>`;
        row.querySelector(".pchannel-source-del").addEventListener("click", async () => {
          if (!pChannel) return;
          try {
            await api(`/api/channels/personal/${pChannel.id}/sources/${s.id}`, { method: "DELETE" });
            toast("Источник убран — уже вышедшие посты остались");
            await loadSources(pChannel.id);
            reloadMineQuiet();
          } catch (ex) {
            toast(ex.message || "Не получилось убрать источник");
          }
        });
        box.appendChild(row);
      }
    }

    $("#pchannel-source-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!pChannel) return;
      const input = e.target.querySelector('[name="source"]');
      const source = (input.value || "").trim();
      if (!source) return;
      try {
        await api(`/api/channels/personal/${pChannel.id}/sources`, { method: "POST", body: { source } });
        input.value = "";
        toast("Источник добавлен — новые посты появятся в канале");
        await loadSources(pChannel.id);
        reloadMineQuiet();
      } catch (ex) {
        toast(ex.message || "Не получилось добавить источник", "error");
      }
    });

    $("#pchannel-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!pChannel) return;
      const title = (e.target.querySelector('[name="title"]').value || "").trim();
      const about = (e.target.querySelector('[name="about"]').value || "").trim();
      if (!title) { toast("Название не может быть пустым"); return; }
      try {
        const fresh = await api(`/api/channels/personal/${pChannel.id}`, { method: "PUT", body: { title, about } });
        if (fresh && fresh.id) {
          upsertChat(fresh);
          pChannel = fresh;
          renderChatList();
          if (state.activeId === fresh.id) {
            const titleEl = $("#chat-title");
            if (titleEl) titleEl.textContent = fresh.title || "";
            const subEl = $("#chat-subtitle");
            if (subEl && ctx.chatSubtitle) subEl.textContent = ctx.chatSubtitle(fresh);
          }
        }
        toast("Канал сохранён");
        reloadMineQuiet();
      } catch (ex) {
        toast(ex.message || "Не получилось сохранить канал", "error");
      }
    });

    $("#pchannel-refresh")?.addEventListener("click", async () => {
      if (!pChannel) return;
      const btn = $("#pchannel-refresh");
      if (btn) btn.disabled = true;
      try {
        const res = await api(`/api/chats/${pChannel.id}/refresh`, { method: "POST" });
        const n = Number(res && res.posted) || 0;
        if (res && res.pending) toast("Проверяем Telegram — посты придут в канал сами");
        else if (res && res.cooldown) toast(`Совсем недавно проверяли — попробуй через ${res.cooldown} с`);
        else toast(n ? `Новых постов: ${n}` : "Новых постов нет");
        await loadSources(pChannel.id);
      } catch (ex) {
        toast(ex.message || "Не получилось проверить сейчас", "error");
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $("#pchannel-delete")?.addEventListener("click", async () => {
      if (!pChannel) return;
      if (!window.confirm(`Удалить канал «${pChannel.title}» целиком? Посты и источники пропадут.`)) return;
      const id = pChannel.id;
      try {
        await api(`/api/chats/${id}?scope=all`, { method: "DELETE" });
        closePChannel();
        closeChannels();
        state.chats = (state.chats || []).filter((c) => c.id !== id);
        renderChatList();
        await reloadChats();
        toast("Канал удалён");
      } catch (ex) {
        toast(ex.message || "Не получилось удалить канал", "error");
      }
    });

    $("#pchannel-close")?.addEventListener("click", closePChannel);
    pModal?.addEventListener("click", (e) => {
      if (e.target.id === "pchannel-modal") closePChannel();
    });

    /* ---- кнопки каталога ---- */

    $("#btn-channels")?.addEventListener("click", openChannelsModal);
    $("#channels-close")?.addEventListener("click", closeChannels);
    modal.addEventListener("click", (e) => {
      if (e.target.id === "channels-modal") closeChannels();
    });

    // Для групп.js: «⋯» в шапке личного канала открывает это окно управления, а не меню группы.
    ctx.channels = { open: openChannelsModal, manage: openPChannel, close: closeChannels, closeManage: closePChannel };
  }

  (window.SynModules = window.SynModules || []).push({ name: "channels", install });
})();
