/* 6.53: кнопка «вниз до конца» во всех чатах и каналах.
   Проверка интерфейса без браузера (jsdom). Запуск: node tests/test_scroll_bottom_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ok = (d) => ({ ok: true, status: 200, json: async () => d });

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб Марли', avatar_color: '#7bc862', online: true, last_seen: 1 };

const direct = {
  id: 1, type: 'direct', title: 'Боб Марли', members: [me, bob], unread: 0, last_read_id: 0,
  last_message: null, created_at: 1765000000,
};
const chan = {
  id: 2, type: 'group', is_channel: true, is_official_channel: false, is_personal_channel: false,
  title: 'Новости', members: [me, bob], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 2, my_role: 'member', avatar: null, last_message: null, created_at: 1765000000,
};
const history = {
  1: [
    { id: 1, chat_id: 1, user_id: 1, text: 'Привет, Боб!', created_at: 1764900000, author_name: 'Алиса', author_color: '#e17076' },
    { id: 2, chat_id: 1, user_id: 2, text: 'Отлично, а у тебя?', created_at: 1765000000, author_name: 'Боб Марли', author_color: '#7bc862' },
  ],
  2: [
    { id: 10, chat_id: 2, user_id: 2, text: 'Пост в канале', created_at: 1765000000, author_name: 'Боб Марли', author_color: '#7bc862' },
  ],
};

const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
const { window } = dom;
const doc = window.document;

window.fetch = (url, opts = {}) => {
  const u = String(url);
  const method = opts.method || 'GET';
  if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
  if (u.endsWith('/api/chats')) return Promise.resolve(ok([direct, chan]));
  if (u.endsWith('/api/channels')) return Promise.resolve(ok([]));
  const m = u.match(/\/api\/chats\/(\d+)\/messages/);
  if (m && method === 'GET') return Promise.resolve(ok(history[Number(m[1])] || []));
  if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
  return Promise.resolve(ok({}));
};
window.WebSocket = class {
  constructor(url) { this.url = url; this.readyState = 1; }
  send() {}
  close() { this.readyState = 3; }
};
window.localStorage.setItem('syndicate_token', 'testtoken');
uiScripts.run(window);

const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
const fire = (el, type) => el.dispatchEvent(new window.Event(type, { bubbles: true }));

// jsdom не считает раскладку — задаём высоты ленты сами, как будто она прокручивается.
function layout(box, scrollHeight, clientHeight, scrollTop) {
  Object.defineProperty(box, 'scrollHeight', { value: scrollHeight, configurable: true });
  Object.defineProperty(box, 'clientHeight', { value: clientHeight, configurable: true });
  box.scrollTop = scrollTop;
}

(async () => {
  const res = [];
  const push = (name, good) => res.push([name, !!good]);
  await wait(180);

  const rowOf = (title) => [...doc.querySelectorAll('#chat-list .row')].find((r) => r.textContent.includes(title));
  const btn = doc.querySelector('#btn-scroll-bottom');
  push('кнопка «вниз до конца» есть в разметке ленты', !!btn && !!doc.querySelector('.messages-area #messages'));

  /* ---- личный чат ---- */
  click(rowOf('Боб Марли'));
  await wait(160);
  const box = doc.querySelector('#messages');
  layout(box, 1000, 400, 1000);
  fire(box, 'scroll');
  await wait(20);
  push('личный чат: лента внизу — кнопка скрыта', btn.classList.contains('hidden'));

  fire(box, 'scroll'); // лента прокручена вверх
  layout(box, 1000, 400, 100);
  fire(box, 'scroll');
  await wait(20);
  push('личный чат: лента прокручена вверх — кнопка видна', !btn.classList.contains('hidden'));

  click(btn);
  await wait(20);
  push('личный чат: нажатие прокручивает к последнему сообщению', box.scrollTop === 1000);
  fire(box, 'scroll');
  await wait(20);
  push('личный чат: после прокрутки к низу кнопка снова скрыта', btn.classList.contains('hidden'));

  layout(box, 1000, 400, 920);
  fire(box, 'scroll');
  await wait(20);
  push('личный чат: у самого низа (меньше 120 px) кнопка не показывается', btn.classList.contains('hidden'));

  /* ---- канал ---- */
  click(rowOf('Новости'));
  await wait(160);
  layout(box, 1000, 400, 0);
  fire(box, 'scroll');
  await wait(20);
  push('канал: лента прокручена вверх — кнопка видна', !btn.classList.contains('hidden'));
  click(btn);
  await wait(20);
  push('канал: нажатие прокручивает к последнему посту', box.scrollTop === 1000);

  /* ---- пустая лента ---- */
  doc.querySelector('#messages').innerHTML = '';
  layout(box, 1000, 400, 0);
  fire(box, 'scroll');
  await wait(20);
  push('пустая лента: кнопка не показывается', btn.classList.contains('hidden'));

  const failed = res.filter((r) => !r[1]);
  res.forEach((r) => console.log((r[1] ? 'OK ' : 'FAIL ') + r[0]));
  console.log('\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length + (failed.length ? '\nПРОВАЛЕНО: ' + failed.length : ''));
  process.exit(failed.length ? 1 : 0);
})().catch((err) => {
  console.log('ОШИБКА ВЫПОЛНЕНИЯ:', err && err.stack ? err.stack.split('\n').slice(0, 3).join(' | ') : err);
  process.exit(1);
});
