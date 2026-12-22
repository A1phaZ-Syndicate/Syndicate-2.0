/* Проверка интерфейса 6.38 без браузера: видео в ленте (плеер), лайтбокс с видео, «Сохранить видео»,
   отправка видео из композера и событие чистки канала channel_cleaned.
   node tests/test_video_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ok = (d) => ({ ok: true, status: 200, json: async () => d });

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб Марли', avatar_color: '#7bc862', online: true, last_seen: 1 };

const VIDEO = { id: 'd'.repeat(32), url: '/api/media/' + 'd'.repeat(32), width: 0, height: 0, size: 2500000, mime: 'video/mp4', name: null, kind: 'video' };
const PHOTO = { id: 'a'.repeat(32), url: '/api/media/' + 'a'.repeat(32), width: 10, height: 10, size: 2048, mime: 'image/jpeg', name: null, kind: 'image' };

const chatDirect = {
  id: 1, type: 'direct', title: 'Боб Марли', members: [me, bob], unread: 0, last_read_id: 0, created_at: 100,
  last_message: { id: 2, chat_id: 1, user_id: 2, text: '', created_at: 1765000000, author_name: 'Боб Марли', media: VIDEO },
};
const chatGroup = {
  id: 2, type: 'group', title: 'Семья', members: [me, bob], unread: 0, last_read_id: 0, created_at: 50,
  last_message: { id: 4, chat_id: 2, user_id: 2, text: 'всем привет', created_at: 1764900000, author_name: 'Боб Марли' },
};
const history = [
  { id: 1, chat_id: 1, user_id: 2, text: '', created_at: 1764900000, author_name: 'Боб Марли', author_color: '#7bc862', media: VIDEO },
  { id: 2, chat_id: 1, user_id: 2, text: '', created_at: 1764900100, author_name: 'Боб Марли', author_color: '#7bc862', media: PHOTO },
];

function makeEnv() {
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  const calls = [];
  const anchors = [];
  window.HTMLAnchorElement.prototype.click = function () { anchors.push({ href: this.href, download: this.download }); };
  window.URL.createObjectURL = () => 'blob:mock-url';
  window.URL.revokeObjectURL = () => {};
  // jsdom не умеет играть видео — заглушки, чтобы плеер не писал «Not implemented»
  window.HTMLMediaElement.prototype.play = function () { return Promise.resolve(); };
  window.HTMLMediaElement.prototype.pause = function () {};
  window.HTMLMediaElement.prototype.load = function () {};
  window.fetch = (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    calls.push([u, method, opts.body || null, opts.headers || {}]);
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    if (u.endsWith('/api/chats')) return Promise.resolve(ok(JSON.parse(JSON.stringify([chatDirect, chatGroup]))));
    if (u.includes('/api/chats/1/messages') && method === 'GET') return Promise.resolve(ok(JSON.parse(JSON.stringify(history))));
    if (/\/api\/chats\/\d+\/messages/.test(u) && method === 'GET') return Promise.resolve(ok([]));
    if (u.includes('/files') && method === 'POST') {
      const fileMsg = {
        id: 91, chat_id: 1, user_id: 1, text: 'моё видео', created_at: 1765100100,
        author_name: 'Алиса', author_color: '#e17076',
        media: { id: 'e'.repeat(32), url: '/api/media/' + 'e'.repeat(32), width: 0, height: 0, size: 2048, mime: 'video/mp4', name: 'отпуск.mp4', kind: 'video' },
      };
      return Promise.resolve(ok(fileMsg));
    }
    if (u.startsWith('/api/media/')) return Promise.resolve({ ok: true, status: 200, blob: async () => new Blob(['x']), json: async () => ({}) });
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
  const dblclick = (el) => el.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true }));
  return { window, doc, calls, anchors, sockets, click, dblclick };
}

function fileInput(input, file) {
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  input.dispatchEvent(new input.ownerDocument.defaultView.Event('change', { bubbles: true }));
}

const res = [];
const push = (name, good) => res.push([name, !!good]);
process.on('unhandledRejection', (err) => {
  console.log('\nОШИБКА ВЫПОЛНЕНИЯ:', err && err.stack ? err.stack.split('\n').slice(0, 3).join(' | ') : err);
  res.forEach((r) => console.log((r[1] ? '✓ ' : '✗ ') + r[0]));
  process.exit(1);
});

(async () => {
  const env = makeEnv();
  const { doc, window, click, dblclick, calls, anchors, sockets } = env;
  await wait(160);

  // ---------- 1. список чатов: у видео подпись «Видео» ----------
  push('в списке чатов у видео подпись «Видео» (а не «Фото»)',
    doc.querySelector('#chat-list').textContent.includes('Видео'));

  // ---------- 2. лента: видео — плеером, а не картинкой/файлом ----------
  click(doc.querySelector('#chat-list .row'));
  await wait(200);
  const videoEl = doc.querySelector('#messages .video video');
  push('в ленте видео — тег <video> с управлением и playsinline',
    !!videoEl && videoEl.hasAttribute('controls') && videoEl.hasAttribute('playsinline'));
  push('src видео ведёт на /api/media/<id> с токеном',
    !!videoEl && videoEl.getAttribute('src').includes('/api/media/' + 'd'.repeat(32)) &&
    videoEl.getAttribute('src').includes('token=testtoken'));
  push('у видео нет карточки «файл» и нет <img> вместо него',
    !doc.querySelector('#messages .file-card') && !!doc.querySelector('#messages .video'));
  push('рядом с видео есть кнопка «во весь экран» ⤢', !!doc.querySelector('#messages .video .video-expand'));

  // ---------- 3. ⤢ открывает лайтбокс с плеером ----------
  click(doc.querySelector('#messages .video .video-expand'));
  await wait(60);
  const lb = doc.querySelector('#lightbox');
  const lbVid = doc.querySelector('#lightbox-video');
  const lbImg = doc.querySelector('#lightbox-img');
  push('⤢ открывает лайтбокс', !lb.classList.contains('hidden'));
  push('в лайтбоксе показан плеер с тем же видео, а картинка спрятана',
    !lbVid.classList.contains('hidden') && !!lbVid.getAttribute('src') &&
    lbVid.getAttribute('src').includes('/api/media/' + 'd'.repeat(32)) &&
    lbImg.classList.contains('hidden'));
  push('кнопки «Сохранить» и «Переслать» в лайтбоксе есть',
    !doc.querySelector('#lightbox-actions').classList.contains('hidden') &&
    !!doc.querySelector('#lightbox-save') && !!doc.querySelector('#lightbox-forward'));

  // клик по самому видео лайтбокс не закрывает (это управление плеером)
  click(lbVid);
  await wait(30);
  push('клик по видео в лайтбоксе его не закрывает', !lb.classList.contains('hidden'));
  // клик по фону — закрывает
  click(lb);
  await wait(30);
  push('клик по фону закрывает лайтбокс', lb.classList.contains('hidden'));
  push('после закрытия плеер остановлен и очищен, картинка снова видна',
    !lbVid.getAttribute('src') && lbVid.classList.contains('hidden') && !lbImg.classList.contains('hidden'));

  // ---------- 4. «Сохранить видео»: имя video_….mp4, запрос с download=1 ----------
  click(doc.querySelector('#messages .video .video-expand'));
  await wait(40);
  click(doc.querySelector('#lightbox-save'));
  await wait(120);
  const saveCall = calls.find((c) => c[0].includes('/api/media/' + 'd'.repeat(32)) && c[0].includes('download=1'));
  push('«Сохранить» видео запрашивает файл с download=1 и токеном', !!saveCall && saveCall[0].includes('token=testtoken'));
  push('сохранённое видео называется video_….mp4', anchors.length === 1 && /^video_\d{4}-\d{2}-\d{2}_\d{4}\.mp4$/.test(anchors[0].download));
  click(doc.querySelector('#lightbox-close'));
  await wait(30);

  // ---------- 5. меню действий: «⬇ Сохранить видео» ----------
  dblclick(doc.querySelector('#messages .msg[data-id="1"] .bubble'));
  await wait(60);
  const saveBtn = doc.querySelector('#msg-actions [data-act="save"]');
  push('в меню действий у видео — «⬇ Сохранить видео»',
    !doc.querySelector('#msg-actions').classList.contains('hidden') &&
    saveBtn.textContent.includes('Сохранить видео'));
  click(doc.querySelector('#msg-actions [data-act="save"]'));
  await wait(120);
  push('«Сохранить видео» из меню тоже качает файл', calls.some((c) => c[0].includes('/api/media/' + 'd'.repeat(32)) && c[0].includes('download=1')));

  // ---------- 6. ответ на видео цитирует «Видео» ----------
  dblclick(doc.querySelector('#messages .msg[data-id="1"] .bubble'));
  await wait(60);
  click(doc.querySelector('#msg-actions [data-act="reply"]'));
  await wait(40);
  push('при ответе на видео в превью композера — «Видео»',
    doc.querySelector('#composer-preview').textContent.includes('Видео'));

  // ---------- 7. отправить видео из композера ----------
  const clip = new window.File([new Uint8Array([0, 0, 0, 24, 102, 116, 121, 112])], 'отпуск.mp4', { type: 'video/mp4' });
  Object.defineProperty(clip, 'size', { value: 2048 });
  fileInput(doc.querySelector('#composer-anyfile'), clip);
  await wait(60);
  push('видео прикреплено как файл (не ушло в сжатие фото): «отпуск.mp4 · 2,0 КБ»',
    doc.querySelector('#composer-preview').textContent.includes('отпуск.mp4 · 2,0 КБ'));
  doc.querySelector('#composer-input').value = 'моё видео';
  doc.querySelector('#composer-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
  await wait(160);
  const upCall = calls.find((c) => c[0].includes('/api/chats/1/files') && c[1] === 'POST');
  push('видео отправлено на /api/chats/1/files', !!upCall && upCall[0].includes('name='));
  push('отправленное видео появилось в ленте плеером',
    !!Array.from(doc.querySelectorAll('#messages .video video')).find((v) => v.getAttribute('src').includes('e'.repeat(32))));
  push('в списке чатов последнее сообщение — отправленное видео («моё видео»)', doc.querySelector('#chat-list').textContent.includes('моё видео'));

  // ---------- 8. событие чистки канала: лента перечитывается ----------
  const before = calls.filter((c) => c[0].includes('/api/chats/1/messages') && c[1] === 'GET').length;
  sockets[0].onmessage({ data: JSON.stringify({ type: 'channel_cleaned', chat_id: 1 }) });
  await wait(200);
  const after = calls.filter((c) => c[0].includes('/api/chats/1/messages') && c[1] === 'GET').length;
  push('channel_cleaned перечитывает открытую ленту канала', after > before);
  push('после перечитывания видео снова в ленте плеером', !!doc.querySelector('#messages .video video'));

  const failed = res.filter(([, good]) => !good);
  for (const [name, good] of res) console.log((good ? 'OK ' : 'FAIL ') + name);
  console.log('\n' + (failed.length ? 'ПРОВАЛЕНО: ' + failed.length : 'ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length));
  process.exit(failed.length ? 1 : 0);
})();
