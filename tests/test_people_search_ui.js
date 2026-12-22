/* Поиск людей — открытие по кнопке, поиск только по запросу, закрытие снаружи / Escape.
   node tests/test_people_search_ui.js */
const { JSDOM, VirtualConsole } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8')
  .replace(/<script src="\/static\/app\.js[^"]*"><\/script>/, '');
const appJs = fs.readFileSync(path.join(ROOT, 'static/app.js'), 'utf8');
const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const found = [{ id: 2, username: 'max_g', display_name: 'Макс Галюткин', avatar_color: '#7bc862', online: false, last_seen: 10 }];
const calls = [];
const vc = new VirtualConsole();
vc.on('jsdomError', (e) => console.error('jsdom:', e.message));
const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc });
const { window } = dom;
const doc = window.document;
window.fetch = (url, opts = {}) => {
  const u = String(url);
  calls.push([u, opts.method || 'GET']);
  const ok = (data) => ({ ok: true, status: 200, json: async () => data });
  if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
  if (u.endsWith('/api/chats')) return Promise.resolve(ok([]));
  if (u.startsWith('/api/users?q=')) return Promise.resolve(ok(found));
  return Promise.resolve(ok({ ok: true }));
};
window.WebSocket = class { constructor(url) { this.url = url; this.readyState = 1; } send() {} close() { this.readyState = 3; } };
window.localStorage.setItem('syndicate_token', 'test-token');
window.eval(appJs);
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
const outsideTap = (el) => el.dispatchEvent(new window.MouseEvent('pointerdown', { bubbles: true, cancelable: true }));
const results = [];
const check = (name, good) => results.push([name, !!good]);

(async () => {
  await wait(120);
  const button = doc.querySelector('#btn-search-people');
  const panel = doc.querySelector('#people-search-panel');
  const input = doc.querySelector('#search');
  const people = doc.querySelector('#people');
  check('поисковое поле и список людей изначально скрыты', panel.classList.contains('hidden') && people.classList.contains('hidden'));
  check('при входе не загружается полный список зарегистрированных', !calls.some(([u]) => u.startsWith('/api/users')));
  check('отдельная кнопка поиска есть и связана с панелью для accessibility', !!button && button.getAttribute('aria-controls') === 'people-search-panel');

  click(button);
  check('кнопка раскрывает поле поиска', !panel.classList.contains('hidden'));
  check('кнопка сообщает aria-expanded=true', button.getAttribute('aria-expanded') === 'true');
  check('открытие панели не выводит всех людей без запроса', people.classList.contains('hidden') && !calls.some(([u]) => u.startsWith('/api/users')));

  input.value = 'Макс';
  input.dispatchEvent(new window.Event('input', { bubbles: true }));
  await wait(300);
  check('поиск отправляется только после ввода запроса', calls.some(([u]) => u === '/api/users?q=%D0%9C%D0%B0%D0%BA%D1%81'));
  check('в результатах показывается совпавший человек', !people.classList.contains('hidden') && people.textContent.includes('Макс Галюткин'));
  check('результат содержит логин найденного участника', people.textContent.includes('@max_g'));

  outsideTap(doc.querySelector('#chat-list'));
  check('тап вне панели закрывает поиск', panel.classList.contains('hidden'));
  check('закрытие вне панели очищает запрос и результаты', input.value === '' && people.classList.contains('hidden') && people.innerHTML === '');
  check('после закрытия aria-expanded=false', button.getAttribute('aria-expanded') === 'false');

  click(button);
  input.value = 'max';
  input.dispatchEvent(new window.Event('input', { bubbles: true }));
  await wait(280);
  click(button);
  check('повторное нажатие кнопки закрывает панель', panel.classList.contains('hidden'));
  check('повторное нажатие очищает поле', input.value === '');

  click(button);
  input.value = 'test';
  input.dispatchEvent(new window.Event('input', { bubbles: true }));
  input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
  check('Escape закрывает поиск', panel.classList.contains('hidden'));

  const failed = results.filter(([, good]) => !good);
  results.forEach(([name, good]) => console.log((good ? '✓ ' : '✗ ') + name));
  console.log(failed.length ? `\nПРОВАЛЕНО: ${failed.length}` : `\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ${results.length}`);
  process.exit(failed.length ? 1 : 0);
})();
