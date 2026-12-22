/* Syndicate — счётчик непрочитанных: иконка приложения, заголовок вкладки,
   мост Android SyndicateAndroid.setBadge(n) (модуль 6.28). */
(() => {
  "use strict";
  const TITLE = "Синдикат";

  function install(ctx) {
    let last = null;

    function update(total) {
      const n = Math.max(0, Number(total) || 0);
      if (n === last) return;
      last = n;
      // Заголовок вкладки: «(3) Синдикат»
      try { document.title = n > 0 ? `(${n}) ${TITLE}` : TITLE; } catch (_) {}
      // Badging API (установленная PWA)
      try {
        if (n > 0 && typeof navigator.setAppBadge === "function") {
          const p = navigator.setAppBadge(n);
          if (p && typeof p.catch === "function") p.catch(() => {});
        } else if (n === 0 && typeof navigator.clearAppBadge === "function") {
          const p = navigator.clearAppBadge();
          if (p && typeof p.catch === "function") p.catch(() => {});
        }
      } catch (_) {}
      // Android-оболочка: старые APK моста не знают — просто пропускаем вызов.
      try {
        const app = ctx.getAndroidApp ? ctx.getAndroidApp() : window.SyndicateAndroid;
        if (app && typeof app.setBadge === "function") app.setBadge(n);
      } catch (_) {}
    }

    ctx.badge = { update, reset: () => { last = null; update(0); } };
  }

  (window.SynModules = window.SynModules || []).push({ name: "badge", install });
})();
