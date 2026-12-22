/* Syndicate — создание и управление группой, аватар группы (модуль 6.28).
   Получает общий контекст из app.js: $, state, api, toast, openChat, reloadChats … */
(() => {
  "use strict";

  function install(ctx) {
    const { $, state, api, toast, esc, avatarTag, openChat, reloadChats, renderChatList,
            upsertChat, resizeAvatarFile } = ctx;

    // ---- аватар группы: свой скрытый input, открывается из меню управления группой ----
    const groupAvatarInput = document.createElement("input");
    groupAvatarInput.type = "file";
    groupAvatarInput.accept = "image/*";
    groupAvatarInput.style.display = "none";
    document.body.appendChild(groupAvatarInput);
    groupAvatarInput.addEventListener("change", async () => {
      const file = groupAvatarInput.files && groupAvatarInput.files[0];
      const chatId = Number(groupAvatarInput.dataset.chatId);
      groupAvatarInput.value = "";
      delete groupAvatarInput.dataset.chatId;
      if (!file || !chatId) return;
      try {
        const image = await resizeAvatarFile(file);
        await api(`/api/chats/${chatId}/avatar`, { method: "POST", body: { image } });
        await reloadChats();
        const fresh = state.chats.find((c) => c.id === chatId);
        if (fresh) openChat(fresh.id);
        toast("Аватар группы обновлён");
      } catch (err) {
        toast(err.message || "Не удалось загрузить аватар группы", "error");
      }
    });

    // ---- меню управления группой (кнопка ⋯ в шапке чата) ----
    async function manageGroup() {
      const chat = state.chats.find((c) => c.id === state.activeId);
      if (!chat || chat.type !== "group") return;
      // 6.39: у тематического канала «⋯» в шапке — это управление каналом (личным), а не меню группы.
      if (chat.is_channel) {
        if (ctx.channels && typeof ctx.channels.manage === "function") ctx.channels.manage(chat);
        return;
      }
      const admin = chat.created_by === state.me.id || chat.my_role === "admin";
      const actions = admin ? "1 — переименовать\n2 — добавить участника\n3 — удалить участника\n4 — права администратора\n5 — выбрать/сменить аватар\n6 — убрать аватар\n7 — ссылка-приглашение\n8 — отозвать ссылку-приглашение" : "1 — список участников";
      const choice = window.prompt(`Группа «${chat.title}»\nУчастники: ${chat.members.map((m) => m.display_name + (m.role === "admin" ? " (админ)" : "")).join(", ")}\n\n${actions}`);
      if (choice === null) return;
      try {
        if (!admin) return;
        if (choice.trim() === "7") {
          const inv = await api(`/api/chats/${chat.id}/invite`, { method: "POST" });
          const link = `${location.origin}/?invite=${encodeURIComponent(inv.code)}`;
          let copied = false;
          try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              await navigator.clipboard.writeText(link);
              copied = true;
            }
          } catch (_) {}
          window.prompt(copied
            ? "Ссылка-приглашение скопирована. Вступить по ней может любой зарегистрированный:"
            : "Ссылка-приглашение в группу:", link);
          return;
        } else if (choice.trim() === "8") {
          if (!window.confirm("Отозвать ссылку-приглашение? Старые ссылки перестанут работать.")) return;
          await api(`/api/chats/${chat.id}/invite`, { method: "DELETE" });
          toast("Ссылка-приглашение отозвана");
          return;
        } else if (choice.trim() === "5") {
          groupAvatarInput.dataset.chatId = String(chat.id);
          groupAvatarInput.click();
          return;
        } else if (choice.trim() === "6") {
          if (!chat.avatar) { toast("У группы пока нет аватара"); return; }
          if (window.confirm("Убрать аватар группы?")) {
            await api(`/api/chats/${chat.id}/avatar`, { method: "DELETE" });
            await reloadChats();
            const fresh = state.chats.find((c) => c.id === chat.id);
            if (fresh) openChat(fresh.id);
          }
          return;
        } else if (choice.trim() === "1") {
          const title = window.prompt("Новое название группы:", chat.title);
          if (title && title.trim()) await api(`/api/chats/${chat.id}`, { method: "PUT", body: { title: title.trim() } });
        } else if (choice.trim() === "2") {
          const q = window.prompt("Имя или логин участника для поиска:"); if (!q) return;
          const people = await api(`/api/users?q=${encodeURIComponent(q)}&limit=20`);
          if (!people.length) { toast("Пользователи не найдены"); return; }
          const list = people.map((p, i) => `${i + 1}. ${p.display_name} (@${p.username})${chat.members.some((m) => m.id === p.id) ? " — уже в группе" : ""}`).join("\n");
          const n = Number(window.prompt(`${list}\nНомер участника:`)); const person = people[n - 1];
          if (person && !chat.members.some((m) => m.id === person.id)) await api(`/api/chats/${chat.id}/members`, { method: "POST", body: { user_id: person.id } });
        } else if (choice.trim() === "3" || choice.trim() === "4") {
          const eligible = chat.members.filter((m) => m.id !== chat.created_by);
          if (!eligible.length) { toast("Других участников нет"); return; }
          const list = eligible.map((m, i) => `${i + 1}. ${m.display_name} (${m.role || "member"})`).join("\n");
          const n = Number(window.prompt(`${list}\nНомер участника:`)); const person = eligible[n - 1]; if (!person) return;
          if (choice.trim() === "3") {
            if (window.confirm(`Удалить ${person.display_name} из группы?`)) await api(`/api/chats/${chat.id}/members/${person.id}`, { method: "DELETE" });
          } else {
            const role = person.role === "admin" ? "member" : "admin";
            if (window.confirm(`${role === "admin" ? "Назначить администратором" : "Снять права администратора у"} ${person.display_name}?`))
              await api(`/api/chats/${chat.id}/members/${person.id}`, { method: "PUT", body: { role } });
          }
        }
        await reloadChats();
        const fresh = state.chats.find((c) => c.id === chat.id); if (fresh) openChat(fresh.id);
      } catch (ex) { toast(ex.message, "error"); }
    }
    $("#btn-group-manage")?.addEventListener("click", manageGroup);

    // ---- окно «Новый чат»: название, поиск и отметка участников ----
    let selectedMembers = new Set();
    let groupPeople = [];

    function paintGroupCount() {
      const el = $("#group-count");
      if (el) el.textContent = selectedMembers.size ? "· выбрано: " + selectedMembers.size : "";
    }

    function renderGroupPeople() {
      const box = $("#modal-people");
      if (!box) return;
      const q = (($("#group-search")?.value) || "").trim().toLowerCase().replace(/ё/g, "е");
      box.innerHTML = "";
      const matches = groupPeople.filter((p) => {
        if (!q) return true;
        const hay = ((p.display_name || "") + " " + (p.username || "")).toLowerCase().replace(/ё/g, "е");
        return hay.includes(q);
      });
      if (!matches.length) {
        box.innerHTML = '<div class="empty-state" style="font-size:13px">' +
          (q ? "Никого не нашли" : "Других пользователей пока нет") + "</div>";
        return;
      }
      for (const p of matches) {
        const row = document.createElement("label");
        row.className = "row" + (selectedMembers.has(p.id) ? " selected" : "");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.className = "pick";
        cb.value = String(p.id);
        cb.checked = selectedMembers.has(p.id);
        const onToggle = () => {
          if (cb.checked) selectedMembers.add(p.id); else selectedMembers.delete(p.id);
          row.classList.toggle("selected", cb.checked);
          paintGroupCount();
        };
        cb.addEventListener("change", onToggle);
        row.addEventListener("click", (e) => {
          // клик по строке (не по самой галочке) тоже отмечает участника
          if (e.target === cb) return;
          e.preventDefault();
          cb.checked = !cb.checked;
          onToggle();
        });
        row.appendChild(cb);
        const tmp = document.createElement("div");
        tmp.innerHTML = avatarTag(p);
        if (tmp.firstElementChild) row.appendChild(tmp.firstElementChild);
        const body = document.createElement("div");
        body.className = "row-body";
        const top = document.createElement("div");
        top.className = "row-top";
        const title = document.createElement("div");
        title.className = "row-title";
        title.textContent = p.display_name;
        top.appendChild(title);
        const sub = document.createElement("div");
        sub.className = "row-sub";
        sub.textContent = "@" + p.username;
        body.appendChild(top);
        body.appendChild(sub);
        row.appendChild(body);
        box.appendChild(row);
      }
    }

    $("#btn-new-group")?.addEventListener("click", async () => {
      selectedMembers = new Set();
      groupPeople = [];
      $("#group-title").value = "";
      if ($("#group-search")) $("#group-search").value = "";
      $("#modal-error").textContent = "";
      paintGroupCount();
      $("#modal").classList.remove("hidden");
      const box = $("#modal-people");
      box.innerHTML = '<div class="empty-state" style="font-size:13px">Загружаем…</div>';
      try {
        groupPeople = await api("/api/users?q=");
      } catch (_) { groupPeople = []; }
      if (!$("#modal").classList.contains("hidden")) renderGroupPeople();
    });

    $("#group-search")?.addEventListener("input", renderGroupPeople);

    $("#modal-cancel")?.addEventListener("click", () => $("#modal").classList.add("hidden"));
    $("#modal")?.addEventListener("click", (e) => {
      if (e.target.id === "modal") $("#modal").classList.add("hidden");
    });

    $("#modal-create")?.addEventListener("click", async () => {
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

    ctx.groups = { manageGroup };
  }

  (window.SynModules = window.SynModules || []).push({ name: "groups", install });
})();
