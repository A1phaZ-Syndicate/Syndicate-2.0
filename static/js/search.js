/* Syndicate — поиск по всей переписке: личные чаты, группы и каналы (6.28).
   Кнопка-лупа 🔎 в шапке списка чатов; фильтры: Все / Фото / Файлы / Ссылки.
   API: GET /api/messages/search?q=&kind=all|photo|file|link&limit=50. */
(() => {
  "use strict";

  const KINDS = ["all", "photo", "file", "link"];

  function install(ctx) {
    const { $, api } = ctx;
    const focusReturn = ctx.focusReturn || ((el) => el && el.focus());
    const panel = $("#search-all-panel");
    const input = $("#search-all-input");
    const results = $("#search-all-results");
    const button = $("#btn-search-all");
    const filters = $("#search-all-filters");
    if (!panel || !input || !results) return;

    let kind = "all";
    let timer = null;
    let seq = 0;

    const isOpen = () => !panel.classList.contains("hidden");

    function setKind(next) {
      kind = KINDS.includes(next) ? next : "all";
      if (!filters) return;
      filters.querySelectorAll(".filter-btn").forEach((b) => {
        const on = b.dataset.kind === kind;
        b.classList.toggle("active", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
    }

    function clearResults() {
      results.innerHTML = "";
      results.classList.add("hidden");
    }

    function close(focusBack = true) {
      clearTimeout(timer); timer = null;
      seq++;                                 // поздний ответ сервера уже не покажем
      panel.classList.add("hidden");
      input.value = "";
      setKind("all");
      clearResults();
      button?.setAttribute("aria-expanded", "false");
      if (focusBack) focusReturn(button);
    }

    function open() {
      panel.classList.remove("hidden");
      button?.setAttribute("aria-expanded", "true");
      input.focus();
    }

    function hitTitle(h) {
      if (h.media_kind === "file") {
        const name = "Файл: " + (h.media_name || "файл");
        return h.text ? h.text + " · " + name : name;
      }
      if (h.text) return h.text;
      if (h.media_kind === "image") return "Фото";
      if (h.media_kind === "video") return "Видео";
      return "Вложение";
    }

    function render(hits) {
      results.innerHTML = "";
      if (!hits.length) {
        const none = document.createElement("div");
        none.className = "sheet-sub";
        none.textContent = "Ничего не найдено";
        results.appendChild(none);
        results.classList.remove("hidden");
        return;
      }
      for (const h of hits) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "search-result";
        btn.dataset.chat = String(h.chat_id);
        btn.dataset.id = String(h.id);
        const small = document.createElement("small");
        const date = new Date((h.created_at || 0) * 1000).toLocaleDateString("ru-RU");
        small.textContent = `${h.chat_title || "Чат"} · ${h.author_name || ""} · ${date}`;
        const text = document.createElement("span");
        text.textContent = hitTitle(h);
        btn.append(small, text);
        btn.addEventListener("click", () => {
          close(false);
          if (ctx.openChatAt) ctx.openChatAt(h.chat_id, h.id);
        });
        results.appendChild(btn);
      }
      results.classList.remove("hidden");
    }

    async function run() {
      clearTimeout(timer); timer = null;
      if (!isOpen()) return;
      const q = input.value.trim();
      if (!q && kind === "all") { clearResults(); return; }
      const mySeq = ++seq;
      try {
        const params = new URLSearchParams({ kind, limit: "50" });
        if (q) params.set("q", q);
        const hits = await api(`/api/messages/search?${params.toString()}`);
        if (mySeq !== seq || !isOpen()) return;   // закрыли или уже новый запрос
        if (input.value.trim() !== q) return;
        render(Array.isArray(hits) ? hits : []);
      } catch (ex) {
        if (mySeq !== seq) return;
        results.innerHTML = "";
        const err = document.createElement("div");
        err.className = "sheet-sub";
        err.textContent = ex.message || "Поиск не удался";
        results.appendChild(err);
        results.classList.remove("hidden");
      }
    }

    function schedule() {
      clearTimeout(timer);
      timer = setTimeout(run, 250);
    }

    button?.addEventListener("click", () => { if (isOpen()) close(); else open(); });
    input.addEventListener("input", schedule);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    });
    filters?.addEventListener("click", (e) => {
      const btn = e.target.closest(".filter-btn");
      if (!btn) return;
      setKind(btn.dataset.kind);
      run();
    });
    // нажатие/тап за пределами панели закрывает её и очищает запрос
    document.addEventListener("pointerdown", (e) => {
      if (!isOpen()) return;
      if (panel.contains(e.target) || button?.contains(e.target)) return;
      close(false);
    });

    ctx.backHandlers.push({ at: 10, run: () => { if (isOpen()) { close(); return true; } return false; } });
    ctx.searchAll = { open, close, isOpen, setKind, run };
  }

  (window.SynModules = window.SynModules || []).push({ name: "search", install });
})();
