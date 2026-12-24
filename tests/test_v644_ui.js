/* Проверка интерфейса 6.44 без браузера:
   — превью ссылки карточкой под текстом (title/описание/картинка с сервера),
   — полный пикер эмодзи в меню реакций («＋») и панель эмодзи над полем ввода,
   — выбор нескольких сообщений: переслать пачкой и удалить пачкой,
   — экспорт переписки из меню чата (в APK — через мост saveFile).
   node tests/test_v644_ui.js */
const { JSDOM, VirtualConsole } = require('/tmp/node_modules/jsdom');
const path = require('path');

const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб', avatar_color: '#7bc862', online: true, last_seen: 1 };

const chat = {
  id: 1, type: 'direct', title: 'Боб', members: [me, bob], unread: 0, last_read_id: 0,
  last_message: { id: 3, chat_id: 1, user_id: 1, text: 'Моё сообщение', created_at: 1765000003, author_name: 'Алиса', author_color: '#e17076' },
  created_at: 1765000000,
};

const msgs = [
  { id: 1, chat_id: 1, user_id: 2, text: 'Новость: https://example.com/news — читать', created_at: 1765000001, author_name: 'Боб', author_color: '#7bc862' },
  { id: 2, chat_id: 1, user_id: 2, text: 'Просто текст', created_at: 1765000002, author_name: 'Боб', author_color: '#7bc862' },
  { id: 3, chat_id: 1, user_id: 1, text: 'Моё сообщение', created_at: 1765000003, author_name: 'Алиса', author_color: '#e17076' },
];

const PREVIEW = {
  url: 'https://example.com/news', title: 'Новость дня', description: 'Описание новости',
  image: 'https://example.com/img.png', site: 'Example', ok: true,
};

function boot() {
  const vc = new VirtualConsole();
  vc.on('jsdomError', () => {});
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc });
  const { window } = dom;
  const doc = window.document;
  const calls = [], saved = [], opened = [];
  let forwardSeq = 100;
  window.fetch = (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    calls.push([u, method, opts.body || null]);
    const ok = (d) => ({ ok: true, status: 200, json: async () => d });
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat]));
    if (u.includes('/api/chats/1/messages') && method === 'GET') return Promise.resolve(ok(msgs));
    if (u.includes('/api/link-preview')) return Promise.resolve(ok(PREVIEW));
    if (u.includes('/reactions')) return Promise.resolve(ok([]));
    if (u.endsWith('/forward')) return Promise.resolve(ok({
      id: ++forwardSeq, chat_id: 1, user_id: 1, text: 'Переслано', created_at: 1765000100,
      author_name: 'Алиса', author_color: '#e17076',
    }));
    if (method === 'DELETE' && u.includes('/messages/')) return Promise.resolve(ok({ ok: true }));
    if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
    return Promise.resolve(ok({}));
  };
  window.WebSocket = class { constructor(url) { this.url = url; this.readyState = 1; } send() {} close() { this.readyState = 3; } };
  window.SyndicateAndroid = {
    saveFile: (url, name) => saved.push([url, name]),
    openExternal: (url) => opened.push(url),
  };
  window.localStorage.setItem('syndicate_token', 'testtoken');
  uiScripts.run(window);
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
  const dblclick = (el) => el.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true, cancelable: true }));
  return { window, doc, calls, saved, opened, wait, click, dblclick };
}

(async () => {
  const res = [];
  const push = (name, cond) => res.push([name, !!cond]);
  const env = boot();
  const { doc, click, dblclick, wait } = env;
  await wait(150);

  const rowToChat = () => doc.querySelector('#chat-list .row');
  const msgEl = (id) => doc.querySelector(`#messages .msg[data-id="${id}"]`);
  const shown = (sel) => { const el = doc.querySelector(sel); return !!el && !el.classList.contains('hidden'); };
  // jsdom не находит кнопку по эмодзи в селекторе атрибута — ищем перебором
  const emojiBtn = (root, emoji) => [...root.querySelectorAll('button[data-emoji]')].find((b) => b.dataset.emoji === emoji);

  click(rowToChat());
  await wait(200);

  // ---------- 1. превью ссылки ----------
  const linkMsg = msgEl(1);
  push('под сообщением со ссылкой — карточка .lp-card', !!linkMsg && !!linkMsg.querySelector('.lp-slot .lp-card'));
  push('в карточке заголовок и описание с сервера',
    linkMsg.querySelector('.lp-title')?.textContent === 'Новость дня'
    && linkMsg.querySelector('.lp-desc')?.textContent === 'Описание новости');
  push('в карточке картинка и сайт', !!linkMsg.querySelector('.lp-img')
    && linkMsg.querySelector('.lp-img').getAttribute('src') === 'https://example.com/img.png'
    && linkMsg.querySelector('.lp-site')?.textContent === 'Example');
  const lpCard = linkMsg.querySelector('.lp-card');
  push('карточка ведёт на ту же ссылку в новой вкладке',
    !!lpCard && lpCard.getAttribute('href') === 'https://example.com/news' && lpCard.target === '_blank');
  push('карточка помечена msg-link — в APK откроется браузером через мост', !!lpCard && lpCard.classList.contains('msg-link'));
  const lpCalls = env.calls.filter((c) => c[0].includes('/api/link-preview'));
  push('сервер спросили про ссылку один раз, адрес закодирован',
    lpCalls.length === 1 && lpCalls[0][0].includes(encodeURIComponent('https://example.com/news')));
  push('у сообщения без ссылки карточки нет', !!msgEl(2) && !msgEl(2).querySelector('.lp-slot'));
  click(lpCard);
  push('клик по карточке в APK уходит в openExternal', env.opened.includes('https://example.com/news'));

  // ---------- 2. полный пикер эмодзи в меню реакций ----------
  dblclick(msgEl(1).querySelector('.text'));
  push('меню действий сообщения открылось', shown('#msg-actions'));
  push('полный пикер сначала свёрнут', !shown('#reaction-more'));
  click(doc.querySelector('#msg-actions .reaction-more-btn'));
  push('«＋» раскрывает полный пикер, меню остаётся открытым', shown('#reaction-more') && shown('#msg-actions'));
  push('в полном пикере 24 эмодзи', doc.querySelectorAll('#reaction-more button[data-emoji]').length === 24);
  click(emojiBtn(doc.querySelector('#reaction-more'), '😴'));
  await wait(60);
  const reactCall = env.calls.filter((c) => c[0].includes('/reactions') && c[1] === 'POST').pop();
  push('реакция из полного пикера уходит на сервер с этим эмодзи', !!reactCall && String(reactCall[2]).includes('😴'));
  push('после реакции меню закрылось', !shown('#msg-actions'));

  // ---------- 3. пикер эмодзи над полем ввода ----------
  click(doc.querySelector('#composer-emoji'));
  push('панель эмодзи над вводом открылась', shown('#emoji-panel'));
  const input = doc.querySelector('#composer-input');
  input.value = 'Привет ';
  input.setSelectionRange(input.value.length, input.value.length);
  click(emojiBtn(doc.querySelector('#emoji-panel'), '😀'));
  push('эмодзи вставился в текст сообщения', input.value === 'Привет 😀');
  push('черновик сохранился вместе с эмодзи',
    env.window.localStorage.getItem('syndicate_draft_1') === 'Привет 😀');
  push('после вставки панель осталась открытой', shown('#emoji-panel'));
  env.window.syndicateBack();
  push('«Назад» закрывает панель эмодзи', !shown('#emoji-panel'));

  // ---------- 4. выбор нескольких сообщений: пересылка пачкой ----------
  dblclick(msgEl(2).querySelector('.text'));
  push('в меню сообщения есть «Выбрать несколько»', !!doc.querySelector('#msg-actions [data-act="select"]'));
  click(doc.querySelector('#msg-actions [data-act="select"]'));
  push('режим выбора: панель «Выбрано: 1» видна', shown('#select-bar')
    && doc.querySelector('#select-count').textContent === 'Выбрано: 1');
  push('выбранное сообщение подсвечено, лента в режиме selecting',
    msgEl(2).classList.contains('selected') && doc.querySelector('#messages').classList.contains('selecting'));
  click(msgEl(3).querySelector('.text'));
  push('клик по второму сообщению добавляет его в выбор',
    doc.querySelector('#select-count').textContent === 'Выбрано: 2' && msgEl(3).classList.contains('selected'));
  click(msgEl(3).querySelector('.text'));
  push('повторный клик снимает выбор',
    doc.querySelector('#select-count').textContent === 'Выбрано: 1' && !msgEl(3).classList.contains('selected'));
  click(msgEl(3).querySelector('.text'));
  push('и снова добавляет', doc.querySelector('#select-count').textContent === 'Выбрано: 2');
  push('в режиме выбора долгое нажатие не открывает меню сообщения', !shown('#msg-actions'));
  click(doc.querySelector('#select-forward'));
  await wait(120);
  push('«Переслать» открыла выбор чата', shown('#forward-modal'));
  click(doc.querySelector('#forward-list .row'));
  await wait(120);
  const fwds = env.calls.filter((c) => c[0].endsWith('/api/chats/1/forward') && c[1] === 'POST');
  push('ушли два запроса пересылки — по одному на выбранное сообщение',
    fwds.length === 2 && String(fwds[0][2]).includes('"message_id":2') && String(fwds[1][2]).includes('"message_id":3'));
  push('после пересылки режим выбора выключен', !shown('#select-bar')
    && !doc.querySelector('#messages').classList.contains('selecting'));

  // ---------- 5. выбор нескольких сообщений: удаление пачкой ----------
  dblclick(msgEl(2).querySelector('.text'));
  click(doc.querySelector('#msg-actions [data-act="select"]'));
  click(msgEl(3).querySelector('.text'));
  click(doc.querySelector('#select-delete'));
  await wait(60);
  push('панель подтверждения: «Удалить сообщений: 2?»', shown('#msg-delete')
    && doc.querySelector('#msg-delete .sheet-title').textContent === 'Удалить сообщений: 2?');
  push('«Удалить у всех» скрыта: среди выбранных есть чужое сообщение',
    doc.querySelector('#msg-delete [data-del="all"]').classList.contains('hidden'));
  const delBefore = env.calls.filter((c) => c[1] === 'DELETE').length;
  click(doc.querySelector('#msg-delete [data-del="me"]'));
  await wait(150);
  const dels = env.calls.filter((c) => c[1] === 'DELETE').slice(delBefore);
  push('оба выбранных удаляются: два DELETE со scope=me',
    dels.length === 2 && dels.every((c) => c[0].includes('scope=me')));
  push('после удаления режим выбора выключен', !shown('#select-bar'));
  push('из ленты убраны оба сообщения', !msgEl(2) && !msgEl(3));

  // ---------- 6. экспорт переписки ----------
  const r = rowToChat();
  r.dispatchEvent(new env.window.MouseEvent('contextmenu', { bubbles: true, cancelable: true }));
  push('меню чата открылось по правому клику', shown('#chat-actions'));
  push('в меню чата есть «Экспорт переписки»', !!doc.querySelector('#chat-actions [data-chat-act="export"]'));
  click(doc.querySelector('#chat-actions [data-chat-act="export"]'));
  await wait(60);
  const sv = env.saved[env.saved.length - 1];
  push('экспорт в APK уходит в saveFile абсолютной ссылкой с токеном',
    !!sv && sv[0].startsWith('http://localhost:8000/api/chats/1/export?format=txt&token=testtoken'));
  push('имя файла экспорта — chat-<чат>-<дата>.txt', !!sv && /^chat-.*\.txt$/.test(sv[1]));

  const failed = res.filter((x) => !x[1]);
  res.forEach((x) => console.log((x[1] ? 'OK ' : 'FAIL ') + x[0]));
  console.log(failed.length ? '\nПРОВАЛЕНО: ' + failed.length : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed.length ? 1 : 0);
})();
