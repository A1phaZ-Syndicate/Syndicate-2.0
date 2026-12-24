/* Syndicate — настройки отображения: размер текста, плотный список чатов (6.28) и тема оформления (6.40).
   Хранятся на устройстве (localStorage, ключ syndicate_settings) и применяются
   ещё до первой отрисовки: модуль выполняется раньше app.js. */
(() => {
  "use strict";
  const KEY = "syndicate_settings";
  const SIZES = ["normal", "large", "xlarge"];
  // 6.40: темы оформления — одна семья «Синдикат», четыре характера
  const THEMES = ["brutal", "femme", "youth", "boss", "light"];  // 6.58: + светлая тема
  const DEFAULTS = { textSize: "normal", compact: false, theme: "brutal" };

  function read() {
    try {
      const raw = JSON.parse(localStorage.getItem(KEY) || "null");
      if (!raw || typeof raw !== "object") return Object.assign({}, DEFAULTS);
      return {
        textSize: SIZES.includes(raw.textSize) ? raw.textSize : DEFAULTS.textSize,
        compact: !!raw.compact,
        theme: THEMES.includes(raw.theme) ? raw.theme : DEFAULTS.theme,
      };
    } catch (_) {
      return Object.assign({}, DEFAULTS);
    }
  }

  function apply(settings) {
    const root = document.documentElement;
    root.setAttribute("data-text-size", settings.textSize || "normal");
    root.setAttribute("data-theme", THEMES.includes(settings.theme) ? settings.theme : DEFAULTS.theme);
    root.classList.toggle("compact-list", !!settings.compact);
  }

  function install(ctx) {
    const { $ } = ctx;
    const focusReturn = ctx.focusReturn || ((el) => el && el.focus());
    let current = read();
    apply(current);  // до первой отрисовки: скрипт подключён перед app.js

    const panel = $("#settings-panel");
    const openBtn = $("#btn-settings");
    const closeBtn = $("#settings-close");

    function paint() {
      document.querySelectorAll('#settings-panel input[name="text-size"]').forEach((input) => {
        input.checked = input.value === current.textSize;
      });
      const compact = $("#settings-compact");
      if (compact) compact.checked = !!current.compact;
      document.querySelectorAll('#settings-panel input[name="theme"]').forEach((input) => {
        input.checked = input.value === current.theme;
      });
    }

    function save(next) {
      current = next;
      try { localStorage.setItem(KEY, JSON.stringify(current)); } catch (_) {}
      apply(current);
      paint();
    }

    function open() {
      if (!panel) return;
      paint();
      panel.classList.remove("hidden");
      if (openBtn) openBtn.setAttribute("aria-expanded", "true");
      const first = panel.querySelector('input[name="text-size"]:checked') || panel.querySelector("input");
      if (first) first.focus();
    }

    function close(focusBack = true) {
      if (!panel) return;
      panel.classList.add("hidden");
      if (openBtn) openBtn.setAttribute("aria-expanded", "false");
      if (focusBack) focusReturn(openBtn);
    }

    openBtn?.addEventListener("click", () => {
      if (panel && !panel.classList.contains("hidden")) close(); else open();
    });
    closeBtn?.addEventListener("click", () => close());
    panel?.addEventListener("change", (e) => {
      const t = e.target;
      if (t && t.name === "text-size" && SIZES.includes(t.value)) {
        save(Object.assign({}, current, { textSize: t.value }));
      } else if (t && t.id === "settings-compact") {
        save(Object.assign({}, current, { compact: !!t.checked }));
      } else if (t && t.name === "theme" && THEMES.includes(t.value)) {
        save(Object.assign({}, current, { theme: t.value }));
      }
    });

    ctx.backHandlers.push({ at: 30, run: () => {
      if (panel && !panel.classList.contains("hidden")) { close(); return true; }
      return false;
    } });
    ctx.settings = { get: () => Object.assign({}, current), apply, read, THEMES };
  }

  (window.SynModules = window.SynModules || []).push({ name: "settings", install });
})();
