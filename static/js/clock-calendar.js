/* Syndicate — локальные часы и календарь. Без внешних библиотек и сетевых запросов. */
(() => {
  "use strict";

  function install(ctx) {
    const { $ } = ctx;
    const panel = $("#clock-calendar");
    const openBtn = $("#btn-clock-calendar");
    const closeBtn = $("#clock-calendar-close");
    const timeEl = $("#clock-time");
    const dateEl = $("#clock-date");
    const monthEl = $("#calendar-month");
    const daysEl = $("#calendar-days");
    const selectedEl = $("#calendar-selected");
    if (!panel || !openBtn || !daysEl) return;

    const monthFmt = new Intl.DateTimeFormat("ru-RU", { month: "long", year: "numeric" });
    const dateFmt = new Intl.DateTimeFormat("ru-RU", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    const selectedFmt = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long", year: "numeric" });
    const pad = (n) => String(n).padStart(2, "0");
    const dateKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const localDate = (y, m, d) => new Date(y, m, d, 12, 0, 0, 0);
    let view = new Date();
    view = localDate(view.getFullYear(), view.getMonth(), 1);
    let selected = new Date();
    let interval = null;

    function paintClock() {
      const now = new Date();
      timeEl.textContent = `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
      timeEl.dateTime = now.toISOString();
      dateEl.textContent = dateFmt.format(now);
    }

    function paintCalendar() {
      const year = view.getFullYear();
      const month = view.getMonth();
      monthEl.textContent = monthFmt.format(view);
      const first = localDate(year, month, 1);
      const startOffset = (first.getDay() + 6) % 7; // Monday-first
      const start = localDate(year, month, 1 - startOffset);
      const todayKey = dateKey(new Date());
      const selectedKey = dateKey(selected);
      const fragment = document.createDocumentFragment();
      for (let i = 0; i < 42; i++) {
        const day = localDate(start.getFullYear(), start.getMonth(), start.getDate() + i);
        const key = dateKey(day);
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "calendar-day";
        btn.setAttribute("role", "gridcell");
        btn.setAttribute("aria-label", dateFmt.format(day));
        btn.setAttribute("aria-pressed", key === selectedKey ? "true" : "false");
        btn.textContent = String(day.getDate());
        if (day.getMonth() !== month) btn.classList.add("outside");
        if (day.getDay() === 0 || day.getDay() === 6) btn.classList.add("weekend");
        if (key === todayKey) btn.classList.add("today");
        if (key === selectedKey) btn.classList.add("selected");
        btn.addEventListener("click", () => {
          selected = day;
          view = localDate(day.getFullYear(), day.getMonth(), 1);
          paintCalendar();
          daysEl.querySelector(".calendar-day.selected")?.focus();
        });
        fragment.appendChild(btn);
      }
      daysEl.replaceChildren(fragment);
      selectedEl.textContent = `Выбрано: ${selectedFmt.format(selected)}`;
    }

    function open() {
      selected = new Date();
      view = localDate(selected.getFullYear(), selected.getMonth(), 1);
      paintClock();
      paintCalendar();
      panel.classList.remove("hidden");
      interval = window.setInterval(paintClock, 1000);
      closeBtn?.focus();
    }

    function close(restoreFocus = true) {
      panel.classList.add("hidden");
      if (interval !== null) window.clearInterval(interval);
      interval = null;
      if (restoreFocus) ctx.focusReturn ? ctx.focusReturn(openBtn) : openBtn.focus();
    }

    openBtn.addEventListener("click", open);
    closeBtn?.addEventListener("click", () => close());
    panel.addEventListener("click", (e) => { if (e.target === panel) close(); });
    $("#calendar-prev")?.addEventListener("click", () => {
      view = localDate(view.getFullYear(), view.getMonth() - 1, 1);
      paintCalendar();
    });
    $("#calendar-next")?.addEventListener("click", () => {
      view = localDate(view.getFullYear(), view.getMonth() + 1, 1);
      paintCalendar();
    });
    $("#calendar-today")?.addEventListener("click", () => {
      selected = new Date();
      view = localDate(selected.getFullYear(), selected.getMonth(), 1);
      paintClock();
      paintCalendar();
    });

    ctx.backHandlers.push({ at: 5, run: () => {
      if (panel.classList.contains("hidden")) return false;
      close();
      return true;
    } });
  }

  (window.SynModules = window.SynModules || []).push({ name: "clock-calendar", install });
})();
