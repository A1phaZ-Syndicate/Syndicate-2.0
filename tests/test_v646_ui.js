/* Проверка 6.46: автообновление страницы в приложении (WebView) и в браузере.
   — при загрузке сверяемся с /healthz: если на сервере версия новее — перезагрузка;
   — повторно в той же сессии не перезагружаем (защита от зацикливания);
   — при возврате в приложение из фона (visibilitychange) проверяем ещё раз;
   — service worker не кеширует /healthz и перезагружает открытые страницы при смене оболочки.
   node tests/test_v646_ui.js */
const { JSDOM, VirtualConsole } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');
const uiScripts = require('./ui_scripts');

const ROOT = path.join(__dirname, '..');
const html = uiScripts.htmlShell();
const appJs = uiScripts.scripts().join('\n');
const APP_VERSION = (appJs.match(/APP_VERSION = "([0-9.]+)"/) || [])[1] || '';
const sw = fs.readFileSync(path.join(ROOT, 'static/sw.js'), 'utf8');
const htmlSrc = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8');

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };

function nextVersion(v) {
  const p = String(v).split('.');
  return p.slice(0, -1).concat(String(Number(p[p.length - 1]) + 1)).join('.');
}
const NEWER = nextVersion(APP_VERSION);

function boot(serverWeb, opts = {}) {
  const vc = new VirtualConsole();
  const navErrors = [];
  vc.on('jsdomError', (e) => {
    const m = String((e && e.message) || e || '');
    if (/navigation/i.test(m)) navErrors.push(m);
  });
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc });
  const { window } = dom;
  const doc = window.document;
  const calls = [];
  window.fetch = (url, o = {}) => {
    const u = String(url);
    calls.push([u, (o && o.cache) || '']);
    const ok = (d) => ({ ok: true, status: 200, json: async () => d });
    if (u.includes('/healthz')) return Promise.resolve(ok({ ok: true, web: serverWeb }));
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    if (u.endsWith('/api/chats')) return Promise.resolve(ok([]));
    return Promise.resolve(ok({}));
  };
  window.WebSocket = class { constructor() { this.readyState = 1; } send() {} close() {} };
  if (opts.guard) window.sessionStorage.setItem('syndicate_shell_v', opts.guard);
  uiScripts.run(window);
  return { window, doc, calls, navErrors, wait };
}

(async () => {
  const res = [];
  const push = (name, cond) => res.push([name, !!cond]);

  push('версия в app.js — число вида 6.NN', /^\d+\.\d+$/.test(APP_VERSION));

  // ---------- 1. на сервере та же версия — перезагрузки нет ----------
  {
    const env = boot(APP_VERSION);
    await env.wait(120);
    const hz = env.calls.filter((c) => c[0].includes('/healthz'));
    push('при загрузке один раз спрашиваем /healthz', hz.length === 1);
    push('/healthz запрашивается мимо кеша (no-store)', hz[0][1] === 'no-store');
    push('та же версия — перезагрузки нет', env.navErrors.length === 0);
  }

  // ---------- 2. на сервере версия новее — одна перезагрузка ----------
  {
    const env = boot(NEWER);
    await env.wait(120);
    push('сервер новее — страница перезагружается', env.navErrors.length === 1);
    push('после перезагрузки в sessionStorage записана новая версия',
      env.window.sessionStorage.getItem('syndicate_shell_v') === NEWER);
    // возврат из фона: сервер всё ещё новее, но в этой сессии уже перезагружались — второй раз нельзя
    env.doc.dispatchEvent(new env.window.Event('visibilitychange'));
    await env.wait(120);
    push('повторная проверка в той же сессии не перезагружает страницу', env.navErrors.length === 1);
  }

  // ---------- 3. сервер старше (откат) — перезагрузки нет ----------
  {
    const env = boot('6.01');
    await env.wait(120);
    push('сервер старше страницы — не перезагружаем', env.navErrors.length === 0);
  }

  // ---------- 4. возврат в приложение из фона: версия на сервере стала новее ----------
  {
    const env = boot(APP_VERSION);
    await env.wait(120);
    push('пока в фоне — перезагрузки не было', env.navErrors.length === 0);
    let web = APP_VERSION;
    const origFetch = env.window.fetch;
    env.window.fetch = (url, o) => (String(url).includes('/healthz')
      ? Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true, web }) })
      : origFetch(url, o));
    web = NEWER;
    Object.defineProperty(env.doc, 'hidden', { value: false, configurable: true });
    env.doc.dispatchEvent(new env.window.Event('visibilitychange'));
    await env.wait(120);
    push('вернулись в приложение, на сервере новее — перезагрузка', env.navErrors.length === 1);
  }

  // ---------- 5. сравнение версий ----------
  {
    const env = boot(APP_VERSION);
    await env.wait(80);
    const newer = env.window.__syndicateVersionNewer;
    push('сравнение версий: 6.46 > 6.45, 6.45 не > 6.45, 6.9 > 6.46',
      typeof newer === 'function' && newer('6.46', '6.45') === true && newer('6.45', '6.45') === false
      && newer('6.9', '6.46') === true && newer('', '6.45') === false && newer('6.45', '') === false);
    push('проверка версии доступна снаружи (window.__syndicateCheckVersion)',
      typeof env.window.__syndicateCheckVersion === 'function');
  }

  // ---------- 6. service worker ----------
  push('service worker: /healthz не отдаётся из кеша', /pathname === "\/healthz"\)\s*return/.test(sw)
    && /\/healthz/.test(sw));
  push('service worker: при активации новой оболочки открытые страницы перезагружаются',
    /clients\.matchAll/.test(sw) && /c\.navigate\(c\.url\)/.test(sw));
  push('service worker: /healthz исключён ДО ветки кеша «остальное»',
    sw.indexOf('pathname === "/healthz"') < sw.indexOf('// Остальное: из кеша сразу'));
  push('service worker: оболочка с версией из index.html',
    sw.includes('app.js?v=' + APP_VERSION) && htmlSrc.includes('app.js?v=' + APP_VERSION)
    && /syndicate-shell-v\d+/.test(sw));

  const failed = res.filter((x) => !x[1]);
  res.forEach((x) => console.log((x[1] ? 'OK ' : 'FAIL ') + x[0]));
  console.log(failed.length ? '\nПРОВАЛЕНО: ' + failed.length : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed.length ? 1 : 0);
})();
