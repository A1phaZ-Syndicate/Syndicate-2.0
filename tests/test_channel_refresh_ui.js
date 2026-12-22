/* Проверка интерфейса 6.36 без браузера: ручное обновление тематического канала —
   кнопка «⟳» в шапке и «потянуть ленту вниз» от верха.
   node tests/test_channel_refresh_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();
const appJs = uiScripts.scripts();

const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
const { window } = dom;
const doc = window.document;

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bot = { id: 99, username: 'news_syndicate', display_name: 'Новости · Синдикат', avatar_color: '#b3475a', online: false, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб', avatar_color: '#7bc862', online: true, last_seen: 1 };

const chanNews = {
  id: 10, type: 'group', is_channel: true, title: '📰 Новости', channel_about: 'Главное из лент',
  members: [me, bot], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 99, my_role: 'member',
  avatar: '/api/channel-avatar/news?v=1',
  last_message: { id: 100, chat_id: 10, user_id: 99, text: 'Заголовок', created_at: 1767000300, author_name: 'Новости · Синдикат', author_color: '#b3475a' },
  created_at: 1764000000,
};
const group = {
  id: 12, type: 'group', is_channel: false, title: 'Банда', members: [me, bob], unread: 0, last_read_id: 0,
  pinned: false, muted: false, created_by: 1, my_role: 'admin',
  last_message: { id: 102, chat_id: 12, user_id: 2, text: 'привет', created_at: 1767000100, author_name: 'Боб', author_color: '#7bc862' },
  created_at: 1764000000,
};
const msgs = [
  { id: 100, chat_id: 10, user_id: 99, text: 'Заголовок', created_at: 1767000300, author_name: 'Новости · Синдикат', author_color: '#b3475a' },
];

const calls = [];
let refreshReply = { ok: true, posted: 2, sources: 1, cooldown: 0 };
window.fetch = (url, opts = {}) => {
  const u = String(url);
  const method = opts.method || 'GET';
  calls.push([u, method, opts.body || null]);
  const ok = (d) => ({ ok: true, status: 200, json: async () => d });
  if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
  if (u.endsWith('/api/channels')) return Promise.resolve(ok([]));
  if (u.endsWith('/api/chats')) return Promise.resolve(ok([chanNews, group]));
  if (u.endsWith('/api/chats/10/refresh') && method === 'POST') return Promise.resolve(ok(refreshReply));
  if (u.includes('/messages/search')) return Promise.resolve(ok([]));
  if (u.endsWith('/api/chats/10/messages') && method === 'GET') return Promise.resolve(ok(msgs));
  if (u.endsWith('/api/chats/12/messages') && method === 'GET') return Promise.resolve(ok([]));
  if (u.includes('/messages') && method === 'GET') return Promise.resolve(ok([]));
  if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
  return Promise.resolve(ok({}));
};

const sockets = [];
window.WebSocket = class {
  constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); }
  send(data) { this.sent.push(data); }
  close() { this.readyState = 3; }
};

window.localStorage.setItem('syndicate_token', 'testtoken');
uiScripts.run(window);

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
const touch = (el, type, y) => {
  const ev = new window.Event(type, { bubbles: true, cancelable: true });
  const list = type === 'touchend' || type === 'touchcancel' ? [] : [{ clientY: y, clientX: 50 }];
  Object.defineProperty(ev, 'touches', { value: list });
  el.dispatchEvent(ev);
  return ev;
};

(async () => {
  await wait(150);
  const res = [];
  const box = doc.querySelector('#messages');
  const bar = doc.querySelector('#chan-pull');
  const barText = doc.querySelector('#chan-pull-text');
  const btn = doc.querySelector('#btn-chat-refresh');
  const toast = doc.querySelector('#toast');
  const refreshPosts = () => calls.filter((c) => c[1] === 'POST' && c[0].endsWith('/api/chats/10/refresh')).length;

  // Открываем канал-ленту.
  const rows = [...doc.querySelectorAll('#chat-list .row')];
  click(rows.find((r) => r.textContent.includes('Новости')));
  await wait(150);

  res.push(['кнопка «⟳» есть в шапке канала', !!btn && btn.textContent.includes('⟳')]);
  res.push(['в канале кнопка «⟳» видна', !btn.classList.contains('hidden')]);
  res.push(['полоска «потяни вниз» есть и изначально спрятана', !!bar && bar.style.height === '0px']);

  // 1. Кнопка: проверяет Telegram-источники канала и показывает, сколько новых постов.
  click(btn);
  await wait(120);
  res.push(['клик по «⟳» шлёт POST /api/chats/10/refresh', refreshPosts() === 1]);
  res.push(['после обновления видно, сколько новых постов', toast.textContent.includes('Новых постов: 2')]);
  res.push(['после обновления полоска снова убрана', bar.style.height === '0px']);
  res.push(['после обновления кнопка не в режиме ожидания', !btn.classList.contains('spin') && !btn.disabled]);
  res.push(['после новых постов лента перечитана', calls.some((c) => c[1] === 'GET' && c[0].endsWith('/api/chats/10/messages'))]);

  // 2. Пауза: сервер просит подождать — говорим об этом понятно.
  refreshReply = { ok: true, posted: 0, sources: 1, cooldown: 7 };
  click(btn);
  await wait(120);
  res.push(['при паузе показываем, через сколько можно повторить', toast.textContent.includes('через 7 с')]);

  // 2б. 6.37: канал уже проверяется / Telegram отвечает медленно — понятный тост и кнопка освобождается.
  refreshReply = { ok: true, posted: 0, sources: 1, cooldown: 0, busy: true };
  click(btn);
  await wait(120);
  res.push(['ответ busy — тост «Канал уже проверяется»', toast.textContent.includes('Канал уже проверяется')]);
  res.push(['после busy кнопка снова доступна', !btn.classList.contains('spin') && !btn.disabled]);
  refreshReply = { ok: true, posted: 0, sources: 1, cooldown: 0, pending: true };
  click(btn);
  await wait(120);
  res.push(['ответ pending — тост про проверку в фоне', toast.textContent.includes('проверка идёт в фоне')]);
  res.push(['после pending спинера нет', !btn.classList.contains('spin') && !btn.disabled]);
  refreshReply = { ok: true, posted: 0, sources: 1, cooldown: 0, busy: false, pending: false };
  click(btn);
  await wait(120);
  res.push(['обычный «пустой» ответ — «новых постов нет»', toast.textContent.includes('новых постов нет')]);

  // 3. Потянуть ленту вниз: мало — подсказка, много — отпускаем и обновляем.
  refreshReply = { ok: true, posted: 0, sources: 1, cooldown: 0 };
  const before = refreshPosts();
  touch(box, 'touchstart', 100);
  touch(box, 'touchmove', 140);   // 40 px * 0.55 = 22 px — мало
  res.push(['при лёгком потягивании — подсказка «потяни вниз»', barText.textContent === 'Потяни вниз, чтобы обновить']);
  res.push(['полоска растёт на высоту потягивания', parseInt(bar.style.height, 10) > 0]);
  touch(box, 'touchend', 140);
  await wait(60);
  res.push(['лёгкое потягивание не обновляет канал', refreshPosts() === before]);
  res.push(['после отпускания полоска убрана', bar.style.height === '0px']);

  touch(box, 'touchstart', 100);
  touch(box, 'touchmove', 260);   // 160 px * 0.55 = 88 px — хватает
  res.push(['потянули сильно — «Отпусти — обновим канал»', barText.textContent === 'Отпусти — обновим канал']);
  res.push(['полоска помечена «готово» (armed)', bar.classList.contains('armed')]);
  res.push(['тянем от верха — браузерная прокрутка не мешает (preventDefault)',
    (() => { const ev = touch(box, 'touchmove', 300); return ev.defaultPrevented; })()]);
  touch(box, 'touchend', 300);
  await wait(120);
  res.push(['отпустили — пошло ручное обновление', refreshPosts() === before + 1]);
  res.push(['после обновления полоска убрана', bar.style.height === '0px']);
  res.push(['после обновления кнопка не крутится', !btn.classList.contains('spin')]);

  // 4. Обновление не в канале: кнопки нет, жест ничего не делает.
  click(doc.querySelector('#btn-back'));
  await wait(100);
  click([...doc.querySelectorAll('#chat-list .row')].find((r) => r.textContent.includes('Банда')));
  await wait(120);
  res.push(['в обычной группе кнопки «⟳» нет', btn.classList.contains('hidden')]);
  const beforeGroup = calls.length;
  touch(box, 'touchstart', 100);
  touch(box, 'touchmove', 300);
  touch(box, 'touchend', 300);
  await wait(80);
  res.push(['в обычной группе потягивание ничего не шлёт',
    calls.slice(beforeGroup).every((c) => !c[0].endsWith('/refresh'))]);
  res.push(['в обычной группе полоска не вылезает', bar.style.height === '0px']);

  const failed = res.filter(([, ok]) => !ok);
  for (const [name, ok] of res) console.log((ok ? 'OK ' : 'FAIL ') + name);
  if (failed.length) { console.error('ПРОВАЛЕНО: ' + failed.length); process.exit(1); }
  console.log('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(0);
})();
