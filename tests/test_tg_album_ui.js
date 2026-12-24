/* Проверка интерфейса 6.43 без браузера: пост из Telegram — подпись канала-источника сверху
   («Переслано из Telegram-канала @sportsru») и альбом из нескольких фото/видео ОДНИМ сообщением
   сеткой, как в источнике. Раньше каждое фото альбома приезжало отдельным сообщением.
   node tests/test_tg_album_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();

const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
const { window } = dom;
const doc = window.document;

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ok = (d) => ({ ok: true, status: 200, json: async () => d });

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bot = { id: 99, username: 'news_syndicate', display_name: 'Новости · Синдикат', avatar_color: '#b3475a', online: false, last_seen: 1 };

const chanNews = {
  id: 10, type: 'group', is_channel: true, title: '📰 Новости', channel_about: 'Главное из лент',
  members: [me, bot], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 99, my_role: 'member', avatar: '/api/channel-avatar/news?v=1',
  last_message: { id: 3, chat_id: 10, user_id: 99, text: 'Альбом с видео', created_at: 1767000300, author_name: 'Новости · Синдикат', author_color: '#b3475a' },
  created_at: 1764000000,
};
const catalog = [
  { id: 10, title: '📰 Новости', about: 'Главное из лент', joined: true, muted: false, subscribers: 5, avatar: '/api/channel-avatar/news?v=1', last_message: null },
];

const media = (id, kind, mime, w, h) => ({
  id: id.repeat(32), url: '/api/media/' + id.repeat(32), width: w, height: h, size: 2048, mime, name: null, kind,
});
const P1 = media('1', 'image', 'image/png', 640, 480);
const V1 = media('2', 'video', 'video/mp4', 0, 0);
const P2 = media('3', 'image', 'image/png', 32, 32);
const P3 = media('4', 'image', 'image/png', 640, 480);

const history = [
  // 6.43: альбом из трёх вложений — одно сообщение, над ним подпись канала-источника
  { id: 1, chat_id: 10, user_id: 99, text: 'Альбом с видео', created_at: 1764900000,
    author_name: 'Новости · Синдикат', author_color: '#b3475a', tg_source: 'sportsru',
    media: P1, media_list: [P1, V1, P2] },
  // одиночное фото — как раньше, с подписью источника
  { id: 2, chat_id: 10, user_id: 99, text: 'Одиночное фото', created_at: 1764900100,
    author_name: 'Новости · Синдикат', author_color: '#b3475a', tg_source: 'sportsru',
    media: P3, media_list: [P3] },
  // старый пост без источника (до 6.43) — подписи канала нет, вёрстка как раньше
  { id: 3, chat_id: 10, user_id: 99, text: 'Старый пост', created_at: 1764900200,
    author_name: 'Новости · Синдикат', author_color: '#b3475a', media: P3 },
];

const calls = [];
window.fetch = (url, opts = {}) => {
  const u = String(url);
  const method = opts.method || 'GET';
  calls.push([u, method, opts.body || null]);
  if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
  if (u.endsWith('/api/channels')) return Promise.resolve(ok(catalog));
  if (u.endsWith('/api/chats')) return Promise.resolve(ok([JSON.parse(JSON.stringify(chanNews))]));
  if (u.includes('/api/chats/10/messages') && method === 'GET') return Promise.resolve(ok(history));
  if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
  if (u.startsWith('/api/media/')) return Promise.resolve({ ok: true, status: 200, blob: async () => new Blob(['x']) });
  return Promise.resolve(ok({}));
};
window.WebSocket = class {
  constructor() { this.readyState = 1; this.sent = []; }
  send(d) { this.sent.push(d); }
  close() { this.readyState = 3; }
};
window.localStorage.setItem('syndicate_token', 'testtoken');

const res = [];
const push = (name, good) => res.push([name, !!good]);
process.on('unhandledRejection', (err) => {
  console.log('\nОШИБКА ВЫПОЛНЕНИЯ:', err && err.stack ? err.stack.split('\n').slice(0, 3).join(' | ') : err);
  res.forEach((r) => console.log((r[1] ? '✓ ' : '✗ ') + r[0]));
  process.exit(1);
});

(async () => {
  uiScripts.run(window);
  const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
  await wait(160);

  const row = [...doc.querySelectorAll('#chat-list .row')].find((r) => r.textContent.includes('Новости'));
  push('канал «Новости» в списке чатов', !!row);
  click(row);
  await wait(200);

  const msgs = [...doc.querySelectorAll('#messages .msg')];
  push('в канале 3 сообщения (альбом — ОДНО сообщение, а не три)', msgs.length === 3);

  const albumMsg = msgs.find((m) => m.textContent.includes('Альбом с видео'));
  push('альбом нарисован сеткой .album', !!albumMsg && !!albumMsg.querySelector('.album'));
  const cells = albumMsg ? [...albumMsg.querySelectorAll('.album .album-cell')] : [];
  push('в альбоме 3 вложения: 2 фото и 1 видео', cells.length === 3
    && albumMsg.querySelectorAll('.album .album-photo img').length === 2
    && albumMsg.querySelectorAll('.album .album-video video').length === 1);
  push('фото альбома грузятся своими media id по порядку',
    albumMsg.querySelectorAll('.album .album-photo img')[0].getAttribute('src').includes(P1.id)
    && albumMsg.querySelectorAll('.album .album-photo img')[1].getAttribute('src').includes(P2.id));
  push('видео альбома — свой плеер с src видео из альбома',
    albumMsg.querySelector('.album .album-video video').getAttribute('src').includes(V1.id)
    && albumMsg.querySelector('.album .album-video .video-expand'));
  push('подпись альбома под сеткой', !!albumMsg.querySelector('.text')
    && albumMsg.querySelector('.text').textContent === 'Альбом с видео');

  // подпись канала-источника сверху над постом
  const fwd = albumMsg.querySelector('.tg-forward');
  push('над постом из Telegram — подпись «Переслано из Telegram-канала @sportsru»',
    !!fwd && fwd.textContent.includes('Переслано из Telegram-канала') && fwd.textContent.includes('@sportsru'));
  const link = fwd ? fwd.querySelector('.tg-forward-link') : null;
  push('название канала — ссылка на t.me/sportsru',
    !!link && link.getAttribute('href') === 'https://t.me/sportsru' && link.textContent === '@sportsru');
  push('подпись источника стоит ВЫШЕ вложений поста',
    !!fwd && !!(fwd.compareDocumentPosition(albumMsg.querySelector('.album')) & window.Node.DOCUMENT_POSITION_FOLLOWING));
  push('подпись источника есть и у одиночного поста',
    !!msgs.find((m) => m.textContent.includes('Одиночное фото'))?.querySelector('.tg-forward'));
  push('у старого поста без источника подписи канала нет',
    !msgs.find((m) => m.textContent.includes('Старый пост'))?.querySelector('.tg-forward'));

  // одиночное фото — как раньше: .photo img, без сетки
  const single = msgs.find((m) => m.textContent.includes('Одиночное фото'));
  push('одиночное фото — как раньше (.photo img, без .album)',
    !!single.querySelector('.photo img') && !single.querySelector('.album'));

  // лайтбокс: тап по второму фото альбома открывает именно его
  click(albumMsg.querySelectorAll('.album .album-photo img')[1]);
  await wait(60);
  push('тап по фото альбома открывает лайтбокс с этим фото',
    !doc.querySelector('#lightbox').classList.contains('hidden')
    && doc.querySelector('#lightbox-img').src.includes(P2.id)
    && !doc.querySelector('#lightbox-actions').classList.contains('hidden'));
  click(doc.querySelector('#lightbox-close'));
  await wait(40);
  push('лайтбокс закрылся', doc.querySelector('#lightbox').classList.contains('hidden'));

  // лайтбокс видео из альбома по кнопке «⤢»
  click(albumMsg.querySelector('.album .album-video .video-expand'));
  await wait(60);
  push('«⤢» у видео альбома открывает плеер во весь экран',
    !doc.querySelector('#lightbox').classList.contains('hidden')
    && !doc.querySelector('#lightbox-video').classList.contains('hidden')
    && doc.querySelector('#lightbox-video').src.includes(V1.id));
  click(doc.querySelector('#lightbox-close'));
  await wait(40);

  // старое сообщение без media_list рисуется как раньше
  push('сообщение без media_list (старый сервер) — одиночное фото работает',
    !!doc.querySelector('#messages .photo img'));

  const failed = res.filter((r) => !r[1]);
  res.forEach((r) => console.log((r[1] ? 'OK ' : 'FAIL ') + r[0]));
  console.log(failed.length ? '\nПРОВАЛЕНО: ' + failed.length : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed.length ? 1 : 0);
})();
