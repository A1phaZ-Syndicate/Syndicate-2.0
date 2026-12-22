/* Проверка интерфейса 6.39 без браузера: личные тематические каналы участника.
   Официальные каналы — только для чтения; «Мои тематические каналы» — создать, добавить Telegram-источники,
   переименовать, проверить сейчас, удалить; «⋯» в шапке личного канала открывает окно управления.
   node tests/test_personal_channels_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ok = (d) => ({ ok: true, status: 200, json: async () => d });

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bot = { id: 99, username: 'news_syndicate', display_name: 'Новости · Синдикат', avatar_color: '#b3475a', online: false, last_seen: 1 };

const chanNews = {
  id: 10, type: 'group', is_channel: true, is_official_channel: true, is_personal_channel: false,
  title: '📰 Новости', channel_about: 'Главное из лент', members: [me, bot], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 99, my_role: 'member', avatar: '/api/channel-avatar/news?v=1', last_message: null, created_at: 1764000000,
};
const chanMine = {
  id: 20, type: 'group', is_channel: true, is_official_channel: false, is_personal_channel: true,
  channel_owner_id: 1, channel_sources: 2, title: 'Мой футбол', channel_about: 'Футбол и хоккей',
  members: [me], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 1, my_role: 'admin', avatar: null, last_message: null, created_at: 1764000000,
};
const catalogOfficial = {
  id: 10, title: '📰 Новости', about: 'Главное из лент', joined: true, muted: false, subscribers: 5,
  avatar: '/api/channel-avatar/news?v=1', last_message: null, official: true, personal: false, mine: false, can_edit: false, sources: 0,
};
const catalogMine = {
  id: 20, title: 'Мой футбол', about: 'Футбол и хоккей', joined: true, muted: false, subscribers: 1,
  avatar: null, last_message: null, official: false, personal: true, mine: true, owner_id: 1, can_edit: true, sources: 2,
};

function makeEnv() {
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  const calls = [];
  let chats = [JSON.parse(JSON.stringify(chanNews)), JSON.parse(JSON.stringify(chanMine))];
  const sources = {
    20: [{ id: 101, source: 'sportsru', url: 'https://t.me/sportsru', enabled: true, last_check: 1767000000, last_error: null },
         { id: 102, source: 'rian_ru', url: 'https://t.me/rian_ru', enabled: true, last_check: 0, last_error: null }],
    21: [],
  };
  let nextSourceId = 200;
  window.confirm = () => true;
  window.fetch = (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push([u, method, opts.body || null]);
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    if (u.endsWith('/api/channels') && method === 'GET') {
      const list = [catalogOfficial];
      if (chats.some((ch) => ch.id === 20)) list.push(catalogMine);
      if (chats.some((ch) => ch.id === 21)) {
        const c21 = chats.find((ch) => ch.id === 21);
        list.push({ id: 21, title: c21.title, about: c21.channel_about, joined: true, muted: false, subscribers: 1,
          avatar: null, last_message: null, official: false, personal: true, mine: true, owner_id: 1, can_edit: true,
          sources: (sources[21] || []).length });
      }
      return Promise.resolve(ok(JSON.parse(JSON.stringify(list))));
    }
    if (u.endsWith('/api/channels/personal') && method === 'POST') {
      const chat = {
        id: 21, type: 'group', is_channel: true, is_official_channel: false, is_personal_channel: true,
        channel_owner_id: 1, channel_sources: 0, title: body.title, channel_about: body.about || '',
        members: [me], unread: 0, last_read_id: 0, pinned: false, muted: false,
        created_by: 1, my_role: 'admin', avatar: null, last_message: null, created_at: 1765100000,
      };
      chats.push(chat);
      return Promise.resolve(ok(JSON.parse(JSON.stringify(chat))));
    }
    if (u.includes('/api/channels/personal/21/sources') && method === 'GET') {
      return Promise.resolve(ok({ chat_id: 21, sources: JSON.parse(JSON.stringify(sources[21])), limit: 20 }));
    }
    if (u.includes('/api/channels/personal/20/sources') && method === 'GET') {
      return Promise.resolve(ok({ chat_id: 20, sources: JSON.parse(JSON.stringify(sources[20])), limit: 20 }));
    }
    if (u.match(/\/api\/channels\/personal\/(\d+)\/sources$/) && method === 'POST') {
      const id = Number(u.match(/personal\/(\d+)/)[1]);
      const src = { id: nextSourceId++, source: String(body.source || '').replace(/^@/, '').replace(/^(https?:\/\/)?t\.me\//, ''), url: 'https://t.me/x', enabled: true, last_check: 0, last_error: null };
      sources[id].push(src);
      return Promise.resolve(ok(JSON.parse(JSON.stringify(src))));
    }
    if (u.match(/\/api\/channels\/personal\/(\d+)\/sources\/(\d+)$/) && method === 'DELETE') {
      const m = u.match(/personal\/(\d+)\/sources\/(\d+)/);
      const id = Number(m[1]), sid = Number(m[2]);
      sources[id] = sources[id].filter((x) => x.id !== sid);
      return Promise.resolve(ok({ ok: true, id: sid }));
    }
    if (u.match(/\/api\/channels\/personal\/(\d+)$/) && method === 'PUT') {
      const id = Number(u.match(/personal\/(\d+)/)[1]);
      const chat = chats.find((ch) => ch.id === id);
      if (chat) { chat.title = body.title; chat.channel_about = body.about; }
      return Promise.resolve(ok(JSON.parse(JSON.stringify(chat))));
    }
    if (u.includes('/api/chats/21/refresh') && method === 'POST') {
      return Promise.resolve(ok({ ok: true, posted: 2, sources: 1, cooldown: 0, busy: false, pending: false }));
    }
    if (u.includes('/api/chats/21?scope=all') && method === 'DELETE') {
      chats = chats.filter((ch) => ch.id !== 21);
      return Promise.resolve(ok({ ok: true, chat_id: 21, scope: 'all' }));
    }
    if (u.endsWith('/api/chats') && method === 'GET') return Promise.resolve(ok(JSON.parse(JSON.stringify(chats))));
    if (/\/api\/chats\/\d+\/messages/.test(u) && method === 'GET') return Promise.resolve(ok([]));
    if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
    return Promise.resolve(ok({}));
  };
  const sockets = [];
  window.WebSocket = class {
    constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); }
    send(d) { this.sent.push(d); }
    close() { this.readyState = 3; }
  };
  window.localStorage.setItem('syndicate_token', 'testtoken');
  uiScripts.run(window);
  const doc = window.document;
  const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
  const fire = (el, type) => el.dispatchEvent(new window.Event(type, { bubbles: true, cancelable: true }));
  return { window, doc, calls, chats: () => chats, click, fire };
}

const res = [];
const push = (name, good) => res.push([name, !!good]);
process.on('unhandledRejection', (err) => {
  console.log('\nОШИБКА ВЫПОЛНЕНИЯ:', err && err.stack ? err.stack.split('\n').slice(0, 3).join(' | ') : err);
  res.forEach((r) => console.log((r[1] ? 'OK ' : 'FAIL ') + r[0]));
  process.exit(1);
});

(async () => {
  const env = makeEnv();
  const { doc, window, click, fire, calls } = env;
  await wait(180);

  // ---------- 1. подзаголовок личного канала ----------
  const rows = [...doc.querySelectorAll('#chat-list .row')];
  const mineRow = rows.find((r) => r.textContent.includes('Мой футбол'));
  push('личный канал есть в списке чатов', !!mineRow);
  click(mineRow);
  await wait(150);
  push('подзаголовок личного канала — «мой канал · 2 источника»',
    doc.querySelector('#chat-subtitle').textContent === 'мой канал · 2 источника');
  push('у личного канала в шапке есть «⋯» (управление)', !doc.querySelector('#btn-group-manage').classList.contains('hidden'));
  // 6.42: в личный тематический канал писать нельзя никому — даже владельцу. Только просмотр постов.
  push('личный канал: композер скрыт даже у владельца (только просмотр)',
    doc.querySelector('.composer').classList.contains('hidden'));
  push('личный канал: показана надпись «только просмотр постов»',
    !doc.querySelector('#channel-readonly').classList.contains('hidden')
    && doc.querySelector('#channel-readonly').textContent.includes('только просмотр постов'));

  // «⋯» в шапке личного канала открывает окно управления каналом (а не меню группы)
  click(doc.querySelector('#btn-group-manage'));
  await wait(150);
  push('«⋯» открывает окно управления личным каналом', !doc.querySelector('#pchannel-modal').classList.contains('hidden'));
  push('в окне — название и описание канала из ленты',
    doc.querySelector('#pchannel-form [name="title"]').value === 'Мой футбол'
    && doc.querySelector('#pchannel-form [name="about"]').value === 'Футбол и хоккей');
  push('в окне — 2 Telegram-источника канала', doc.querySelectorAll('#pchannel-sources .pchannel-source').length === 2
    && doc.querySelector('#pchannel-sources').textContent.includes('@sportsru'));
  click(doc.querySelector('#pchannel-close'));
  await wait(40);
  push('окно управления закрывается', doc.querySelector('#pchannel-modal').classList.contains('hidden'));

  // официальный канал: только чтение
  const newsRow = rows.find((r) => r.textContent.includes('Новости'));
  click(newsRow);
  await wait(150);
  push('официальный канал: «⋯» в шапке нет', doc.querySelector('#btn-group-manage').classList.contains('hidden'));
  push('официальный канал: композер скрыт (только чтение)', doc.querySelector('.composer').classList.contains('hidden'));

  // ---------- 2. каталог: официальные и мои ----------
  click(doc.querySelector('#btn-channels'));
  await wait(120);
  push('каталог открылся', !doc.querySelector('#channels-modal').classList.contains('hidden'));
  push('официальные — в своём списке (1), как раньше', doc.querySelectorAll('#channels-list .row').length === 1
    && doc.querySelector('#channels-list').textContent.includes('подписан'));
  push('в каталоге есть раздел «Мои тематические каналы»', doc.querySelector('#channels-modal').textContent.includes('Мои тематические каналы'));
  const myRows = [...doc.querySelectorAll('#my-channels-list .row')];
  push('мой канал в разделе «Мои»: подпись «мой канал», «источников: 2» и ⚙',
    myRows.length === 1 && myRows[0].textContent.includes('мой канал')
    && myRows[0].textContent.includes('источников: 2') && !!myRows[0].querySelector('.chan-manage'));
  push('кнопка «＋ Создать свой канал» на месте', !!doc.querySelector('#my-channel-add')
    && doc.querySelector('#my-channel-add').textContent.includes('Создать свой канал'));

  // ---------- 3. создать свой канал ----------
  click(doc.querySelector('#my-channel-add'));
  await wait(40);
  push('форма создания канала показалась', !doc.querySelector('#my-channel-form').classList.contains('hidden'));
  doc.querySelector('#my-channel-form [name="title"]').value = 'Мой кино';
  doc.querySelector('#my-channel-form [name="about"]').value = 'Кино и сериалы';
  fire(doc.querySelector('#my-channel-form'), 'submit');
  await wait(200);
  const createCall = calls.find((c) => c[1] === 'POST' && c[0].endsWith('/api/channels/personal'));
  push('создание шлёт POST /api/channels/personal с названием и описанием',
    !!createCall && createCall[2].includes('"title":"Мой кино"') && createCall[2].includes('"about":"Кино и сериалы"'));
  push('после создания открылось окно управления новым каналом',
    !doc.querySelector('#pchannel-modal').classList.contains('hidden')
    && doc.querySelector('#pchannel-form [name="title"]').value === 'Мой кино');
  push('каталог закрылся, новый канал в списке чатов',
    doc.querySelector('#channels-modal').classList.contains('hidden')
    && doc.querySelector('#chat-list').textContent.includes('Мой кино'));
  push('у нового канала пока нет источников — подсказка', doc.querySelector('#pchannel-sources').textContent.includes('Пока пусто'));

  // ---------- 4. добавить Telegram-источник ----------
  doc.querySelector('#pchannel-source-form [name="source"]').value = 't.me/mash';
  fire(doc.querySelector('#pchannel-source-form'), 'submit');
  await wait(160);
  const addSrc = calls.find((c) => c[1] === 'POST' && c[0].endsWith('/api/channels/personal/21/sources'));
  push('добавление источника шлёт POST /api/channels/personal/21/sources', !!addSrc && addSrc[2].includes('"source":"t.me/mash"'));
  push('источник появился в списке окна', doc.querySelector('#pchannel-sources').textContent.includes('@mash'));

  // ---------- 5. переименовать ----------
  doc.querySelector('#pchannel-form [name="title"]').value = 'Кино 24/7';
  doc.querySelector('#pchannel-form [name="about"]').value = 'Только премьеры';
  fire(doc.querySelector('#pchannel-form'), 'submit');
  await wait(160);
  const putCall = calls.find((c) => c[1] === 'PUT' && c[0].endsWith('/api/channels/personal/21'));
  push('сохранение шлёт PUT /api/channels/personal/21', !!putCall && putCall[2].includes('"title":"Кино 24/7"') && putCall[2].includes('"about":"Только премьеры"'));
  push('название в списке чатов обновилось', doc.querySelector('#chat-list').textContent.includes('Кино 24/7'));

  // ---------- 6. проверить сейчас ----------
  click(doc.querySelector('#pchannel-refresh'));
  await wait(160);
  push('«Проверить сейчас» шлёт POST /api/chats/21/refresh',
    calls.some((c) => c[1] === 'POST' && c[0].endsWith('/api/chats/21/refresh')));
  push('тост: новых постов 2', doc.querySelector('#toast').textContent.includes('Новых постов: 2'));

  // ---------- 7. убрать источник ----------
  const beforeDel = calls.length;
  const srcRows = [...doc.querySelectorAll('#pchannel-sources .pchannel-source')];
  click(srcRows[0].querySelector('.pchannel-source-del'));
  await wait(160);
  push('крестик у источника шлёт DELETE /api/channels/personal/21/sources/<id>',
    calls.slice(beforeDel).some((c) => c[1] === 'DELETE' && /\/api\/channels\/personal\/21\/sources\/\d+$/.test(c[0])));
  push('источник пропал из списка', !doc.querySelector('#pchannel-sources').textContent.includes('@mash'));

  // ---------- 8. удалить канал целиком ----------
  click(doc.querySelector('#pchannel-delete'));
  await wait(200);
  push('удаление шлёт DELETE /api/chats/21?scope=all',
    calls.some((c) => c[1] === 'DELETE' && c[0].includes('/api/chats/21?scope=all')));
  push('оба окна закрылись', doc.querySelector('#pchannel-modal').classList.contains('hidden')
    && doc.querySelector('#channels-modal').classList.contains('hidden'));
  push('канал пропал из списка чатов', !doc.querySelector('#chat-list').textContent.includes('Кино 24/7'));

  // ---------- 9. у официального канала в каталоге нет ⚙ и нельзя менять ----------
  click(doc.querySelector('#btn-channels'));
  await wait(120);
  const offRow = doc.querySelector('#channels-list .row');
  push('у официального канала в каталоге нет кнопки ⚙', !!offRow && !offRow.querySelector('.chan-manage'));
  push('официальный канал в каталоге — «подписан» и с колокольчиком', offRow.textContent.includes('подписан') && !!offRow.querySelector('.chan-mute'));

  // ---------- 10. клик по своему каналу в каталоге открывает его ленту ----------
  const myRow2 = doc.querySelector('#my-channels-list .row');
  click(myRow2);
  await wait(200);
  push('клик по своему каналу в каталоге открывает канал', doc.querySelector('#chat-title').textContent === 'Мой футбол');

  const failed = res.filter(([, good]) => !good);
  for (const [name, good] of res) console.log((good ? 'OK ' : 'FAIL ') + name);
  console.log('\n' + (failed.length ? 'ПРОВАЛЕНО: ' + failed.length : 'ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length));
  process.exit(failed.length ? 1 : 0);
})();
