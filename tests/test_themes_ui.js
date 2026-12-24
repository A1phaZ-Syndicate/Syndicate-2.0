/* Темы оформления «Синдикат» (6.40) и кнопка «Создать свой канал» с SVG-плюсом.
   node tests/test_themes_ui.js */
const { JSDOM, VirtualConsole } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();
const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const vc = new VirtualConsole();
vc.on('jsdomError', (e) => console.error('jsdom:', e.message));
const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc });
const { window } = dom;
const doc = window.document;
window.fetch = (url) => {
  const u = String(url);
  const ok = (data) => ({ ok: true, status: 200, json: async () => data });
  if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
  if (u.endsWith('/api/chats')) return Promise.resolve(ok([]));
  if (u.endsWith('/api/channels')) return Promise.resolve(ok([]));
  return Promise.resolve(ok({ ok: true }));
};
window.WebSocket = class { constructor(url) { this.url = url; this.readyState = 1; } send() {} close() { this.readyState = 3; } };
window.localStorage.setItem('syndicate_token', 'test-token');
uiScripts.run(window);
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
const results = [];
const check = (name, good) => results.push([name, !!good]);

(async () => {
  await wait(120);
  const root = doc.documentElement;
  const radios = [...doc.querySelectorAll('#settings-panel input[name="theme"]')];
  check('в настройках 5 тем: брутальная, для девушек, молодёжная, для руководителя, светлая',
    radios.length === 5 && ['brutal', 'femme', 'youth', 'boss', 'light'].every((v) => radios.some((r) => r.value === v)));
  check('по умолчанию тема «брутальная»', root.getAttribute('data-theme') === 'brutal');

  click(doc.querySelector('#btn-settings'));
  check('кнопка настроек открывает панель с темами',
    !doc.querySelector('#settings-panel').classList.contains('hidden') && radios.every((r) => !!r.closest('#settings-panel')));

  const femme = radios.find((r) => r.value === 'femme');
  femme.checked = true;
  femme.dispatchEvent(new window.Event('change', { bubbles: true }));
  await wait(20);
  check('выбор «Для девушек» ставит html[data-theme="femme"]', root.getAttribute('data-theme') === 'femme');
  let saved = {};
  try { saved = JSON.parse(window.localStorage.getItem('syndicate_settings') || '{}'); } catch (_) {}
  check('тема сохраняется в localStorage (syndicate_settings.theme)', saved.theme === 'femme');

  const youth = radios.find((r) => r.value === 'youth');
  youth.checked = true;
  youth.dispatchEvent(new window.Event('change', { bubbles: true }));
  await wait(20);
  check('переключение на «Молодёжную» применяется сразу', root.getAttribute('data-theme') === 'youth');

  const css = fs.readFileSync(path.join(ROOT, 'static/style.css'), 'utf8');
  check('в CSS есть блоки всех пяти тем',
    ['brutal', 'femme', 'youth', 'boss', 'light'].every((t) => css.includes(`html[data-theme="${t}"]`)));
  check('фоновая графика тем — через --msg-pattern на .messages',
    css.includes('--msg-pattern: url("data:image/svg+xml,') && /\.messages\s*\{[^}]*background-image:\s*var\(--msg-pattern\)/.test(css));
  check('у тем разный стиль иконок (радиус/обводка)',
    css.includes('html[data-theme="femme"] .side-actions button svg') &&
    css.includes('html[data-theme="youth"] .side-actions button svg') &&
    css.includes('html[data-theme="boss"] .side-actions button svg'));

  const add = doc.querySelector('#my-channel-add');
  check('кнопка «Создать свой канал» на месте', !!add && add.textContent.includes('Создать свой канал'));
  check('плюс у кнопки — SVG-иконка, а не полноширинный символ «＋»',
    !!add.querySelector('svg.pchannel-add-plus') && !add.textContent.includes('＋'));

  const failed = results.filter(([, good]) => !good);
  results.forEach(([name, good]) => console.log((good ? 'OK   ' : 'FAIL ') + name));
  console.log(failed.length ? `\nПРОВАЛЕНО: ${failed.length}` : `\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ${results.length}`);
  process.exit(failed.length ? 1 : 0);
})();
