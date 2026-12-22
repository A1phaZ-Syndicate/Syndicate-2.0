/* Проверка интерфейса 6.24–6.25 без браузера: каналы — бейдж, режим «только чтение», каталог «📢», колокольчик уведомлений.
   node tests/test_channels_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();
const appJs = uiScripts.scripts();  // модули static/js/*.js, затем app.js — как в index.html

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
const chanMemes = {
  id: 11, type: 'group', is_channel: true, title: '😄 Мемы', channel_about: 'Мемы и анекдоты',
  members: [me, bot, bob], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 1, my_role: 'admin',
  avatar: '/api/channel-avatar/memes?v=1',
  last_message: { id: 101, chat_id: 11, user_id: 99, text: '', created_at: 1767000200, author_name: 'Мемы · Синдикат', author_color: '#b8862a', media: { kind: 'image', url: '/api/media/abc' } },
  created_at: 1764000000,
};
const group = {
  id: 12, type: 'group', is_channel: false, title: 'Банда', members: [me, bob], unread: 0, last_read_id: 0,
  pinned: false, muted: false, created_by: 1, my_role: 'admin',
  last_message: { id: 102, chat_id: 12, user_id: 2, text: 'привет', created_at: 1767000100, author_name: 'Боб', author_color: '#7bc862' },
  created_at: 1764000000,
};
const catalog = [
  { id: 10, title: '📰 Новости', about: 'Главное из лент', joined: true, muted: false, subscribers: 5, avatar: '/api/channel-avatar/news?v=1', last_message: null },
  { id: 11, title: '😄 Мемы', about: 'Мемы и анекдоты', joined: true, muted: false, subscribers: 5, avatar: '/api/channel-avatar/memes?v=1', last_message: null },
  { id: 14, title: '⚽ Спорт', about: 'Футбол, хоккей, бокс', joined: false, muted: false, subscribers: 5, avatar: '/api/channel-avatar/sport?v=1', last_message: null },
];

const calls = [];
window.fetch = (url, opts = {}) => {
  calls.push([String(url), opts.method || 'GET', opts.body || null]);
  const u = String(url);
  const ok = (d) => ({ ok: true, status: 200, json: async () => d });
  if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
  if (u.endsWith('/api/channels')) return Promise.resolve(ok(catalog));
  if (u.includes('/api/channels/') && u.endsWith('/subscribe')) return Promise.resolve(ok(Object.assign({}, chanNews, { id: 14, title: '⚽ Спорт' })));
  if (u.endsWith('/api/chats')) return Promise.resolve(ok([chanNews, chanMemes, group]));
  if (u.includes('/messages/search')) return Promise.resolve(ok([]));
  if (u.includes('/messages') && (opts.method || 'GET') === 'GET') return Promise.resolve(ok([]));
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

(async () => {
  await wait(150);
  const res = [];

  const rows = [...doc.querySelectorAll('#chat-list .row')];
  const newsRow = rows.find((r) => r.textContent.includes('Новости'));
  const memesRow = rows.find((r) => r.textContent.includes('Мемы'));
  const groupRow = rows.find((r) => r.textContent.includes('Банда'));
  res.push(['каналы в списке чатов есть', !!newsRow && !!memesRow]);
  res.push(['у канала в списке значок 📢', !!newsRow.querySelector('.row-chan')]);
  // 6.31: у тематического канала в списке — рисованный герб вместо инициалов.
  const newsAv = newsRow.querySelector('.avatar');
  res.push(['у канала в списке — аватарка-герб', !!newsAv && newsAv.classList.contains('has-photo')
    && (newsAv.style.backgroundImage || '').includes('/api/channel-avatar/news')]);
  res.push(['у обычной группы герба нет', !groupRow.querySelector('.avatar').classList.contains('has-photo')]);
  res.push(['у обычной группы значка 📢 нет', !!groupRow && !groupRow.querySelector('.row-chan')]);

  // Канал, где я обычный подписчик: писать нельзя.
  click(newsRow);
  await wait(120);
  res.push(['канал открылся', doc.querySelector('#chat-title').textContent === '📰 Новости']);
  res.push(['подзаголовок канала — «канал · N подписчиков»',
    doc.querySelector('#chat-subtitle').textContent === 'канал · 2 подписчика']);
  res.push(['композер подписчику скрыт', doc.querySelector('.composer').classList.contains('hidden')]);
  res.push(['показана надпись «пишут только администраторы»',
    !doc.querySelector('#channel-readonly').classList.contains('hidden')]);
  res.push(['кнопка называется «Отписаться»', doc.querySelector('#btn-leave-chat').textContent === 'Отписаться']);
  res.push(['кнопки управления группой у подписчика нет',
    doc.querySelector('#btn-group-manage').classList.contains('hidden')]);

  // 6.25: колокольчик уведомлений в шапке открытого канала
  const bell = doc.querySelector('#btn-chat-mute');
  // 6.32: колокольчик — SVG-значок, а не эмодзи: эмодзи съезжал из центра рамки.
  res.push(['в шапке чата есть колокольчик уведомлений', !!bell && !!bell.querySelector('svg.icon-bell')
    && !bell.classList.contains('off')]);
  click(bell);
  await wait(80);
  res.push(['клик по колокольчику шлёт PUT настроек с muted:true',
    calls.some((c) => c[1] === 'PUT' && c[0].endsWith('/api/chats/10/settings') && c[2].includes('"muted":true'))]);
  res.push(['после отключения колокольчик стал перечёркнутым', doc.querySelector('#btn-chat-mute').classList.contains('off')
    && !!doc.querySelector('#btn-chat-mute svg.icon-bell-off')]);
  res.push(['в списке у канала появился значок «без звука»', !!doc.querySelector('#chat-list .row .row-mute')]);
  click(doc.querySelector('#btn-chat-mute'));
  await wait(80);
  res.push(['повторный клик возвращает уведомления (muted:false)',
    !doc.querySelector('#btn-chat-mute').classList.contains('off')
    && !!doc.querySelector('#btn-chat-mute svg.icon-bell')
    && calls.some((c) => c[1] === 'PUT' && c[0].endsWith('/api/chats/10/settings') && c[2].includes('"muted":false'))]);
  res.push(['после возврата значка «без звука» в списке нет', !doc.querySelector('#chat-list .row .row-mute')]);

  // Канал, где я админ: писать можно, управление доступно.
  click(memesRow);
  await wait(120);
  res.push(['в своём канале композер виден', !doc.querySelector('.composer').classList.contains('hidden')]);
  res.push(['в своём канале надписи-заглушки нет', doc.querySelector('#channel-readonly').classList.contains('hidden')]);
  res.push(['админу канала управление доступно', !doc.querySelector('#btn-group-manage').classList.contains('hidden')]);

  // Обычная группа: композер на месте, режима «только чтение» нет.
  click(groupRow);
  await wait(120);
  res.push(['в обычной группе композер виден', !doc.querySelector('.composer').classList.contains('hidden')]);
  res.push(['в обычной группе заглушки канала нет', doc.querySelector('#channel-readonly').classList.contains('hidden')]);
  res.push(['в обычной группе кнопка «Покинуть»', doc.querySelector('#btn-leave-chat').textContent === 'Покинуть']);

  // Каталог каналов по кнопке 📢.
  click(doc.querySelector('#btn-channels'));
  await wait(80);
  const modal = doc.querySelector('#channels-modal');
  res.push(['каталог каналов открылся', !modal.classList.contains('hidden')]);
  const items = [...doc.querySelectorAll('#channels-list .row')];
  // 6.31: в каталоге у каналов — те же гербы
  const catAv = items.find((r) => r.textContent.includes('Новости')).querySelector('.avatar');
  res.push(['в каталоге у канала — герб', !!catAv && catAv.classList.contains('has-photo')
    && (catAv.style.backgroundImage || '').includes('/api/channel-avatar/news')]);
  res.push(['в каталоге три канала', items.length === 3]);
  res.push(['видно, на что уже подписан', items[0].textContent.includes('подписан')]);
  const sportRow = items.find((r) => r.textContent.includes('Спорт'));
  res.push(['у неподписанного канала — «подписаться»', !!sportRow && sportRow.textContent.includes('подписаться')]);
  // 6.25: у канала в каталоге — свой колокольчик уведомлений
  const newsCatRow = items.find((r) => r.textContent.includes('Новости'));
  const catBell = newsCatRow.querySelector('.chan-mute');
  res.push(['у подписанного канала в каталоге есть колокольчик', !!catBell && !!catBell.querySelector('svg.icon-bell')
    && !catBell.classList.contains('off')]);
  res.push(['у неподписанного канала колокольчика нет', !sportRow.querySelector('.chan-mute')]);
  click(catBell);
  await wait(80);
  res.push(['колокольчик в каталоге шлёт PUT настроек с muted:true',
    calls.some((c) => c[1] === 'PUT' && c[0].endsWith('/api/chats/10/settings') && c[2].includes('"muted":true'))]);
  res.push(['после клика в каталоге колокольчик стал перечёркнутым', catBell.classList.contains('off')
    && !!catBell.querySelector('svg.icon-bell-off')]);
  res.push(['каталог остался открыт, канал не открылся', !modal.classList.contains('hidden')
    && doc.querySelector('#chat-title').textContent === 'Банда']);
  res.push(['в списке чатов канал помечен «без звука»', !!doc.querySelector('#chat-list .row .row-mute')]);
  click(sportRow);
  await wait(120);
  res.push(['клик по каналу шлёт POST /api/channels/14/subscribe',
    calls.some((c) => c[1] === 'POST' && c[0].endsWith('/api/channels/14/subscribe'))]);
  res.push(['после подписки каталог закрылся', modal.classList.contains('hidden')]);

  const failed = res.filter(([, ok]) => !ok);
  for (const [name, ok] of res) console.log((ok ? 'OK ' : 'FAIL ') + name);
  if (failed.length) { console.error('ПРОВАЛЕНО: ' + failed.length); process.exit(1); }
  console.log('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(0);
})();
