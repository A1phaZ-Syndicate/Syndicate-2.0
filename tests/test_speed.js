/* Проверка: приложение открывается сразу из кеша, чат — с того же места.
   node tests/test_speed.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8')
  .replace(/<script src="\/static\/app\.js[^"]*"><\/script>/, '');
const appJs = fs.readFileSync(path.join(ROOT, 'static/app.js'), 'utf8');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const bob = { id: 2, username: 'bob', display_name: 'Боб', avatar_color: '#7bc862', online: true, last_seen: 1 };
const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const chat = (id) => ({
  id, type: 'direct', title: 'Боб', members: [me, bob], unread: 0, last_read_id: 0,
  last_message: { id: 60, chat_id: id, user_id: 2, text: 'последнее', created_at: 1765000000, author_name: 'Боб', author_color: '#7bc862' },
  created_at: 1765000000,
});
const history = Array.from({ length: 60 }, (_, i) => ({
  id: i + 1, chat_id: 1, user_id: i % 2 ? 2 : 1, text: 'сообщение ' + (i + 1),
  created_at: 1764900000 + i, author_name: i % 2 ? 'Боб' : 'Алиса', author_color: '#7bc862',
}));

function makeDom(storage) {
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  window.WebSocket = class { constructor() { this.readyState = 1; } send() {} close() {} };
  for (const [k, v] of Object.entries(storage || {})) window.localStorage.setItem(k, v);

  // Геометрия экрана: каждое сообщение 50px, видимое окно 400px.
  const box = window.document.querySelector('#messages');
  let top = 0;
  Object.defineProperty(box, 'scrollTop', { get: () => top, set: (v) => { top = Math.max(0, v); }, configurable: true });
  Object.defineProperty(box, 'clientHeight', { get: () => 400, configurable: true });
  Object.defineProperty(box, 'scrollHeight', { get: () => box.querySelectorAll('.msg').length * 50, configurable: true });
  window.HTMLElement.prototype.getBoundingClientRect = function () {
    if (this.id === 'messages') return { top: 0, bottom: 400, height: 400 };
    if (this.classList && this.classList.contains('msg')) {
      const list = Array.from(box.querySelectorAll('.msg'));
      const y = list.indexOf(this) * 50 - top;
      return { top: y, bottom: y + 50, height: 50 };
    }
    return { top: 0, bottom: 0, height: 0 };
  };
  return { window, doc: window.document };
}

function ok(data) { return { ok: true, status: 200, json: async () => data }; }

(async () => {
  const res = [];
  const storage = {
    syndicate_token: 'tok',
    syndicate_me: JSON.stringify(me),
    syndicate_chats: JSON.stringify([chat(1), chat(2)]),
    syndicate_msgs_1: JSON.stringify(history),
  };

  // --- 1. сеть висит: приложение всё равно уже на экране из кеша
  {
    const { window, doc } = makeDom(storage);
    window.fetch = () => new Promise(() => {}); // сервер не отвечает
    window.eval(appJs);
    await wait(60);
    res.push(['при медленной сети приложение показано сразу', !doc.querySelector('#app').classList.contains('hidden')]);
    res.push(['имя из кеша', doc.querySelector('#me-name').textContent === 'Алиса']);
    res.push(['список чатов из кеша', doc.querySelectorAll('#chat-list .row').length === 2]);
  }

  // --- 2. ответ пришёл: список заменяется свежим и запоминается
  {
    const { window, doc } = makeDom(storage);
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
      if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat(1), chat(2), chat(3)]));
      return Promise.resolve(ok([]));
    };
    window.eval(appJs);
    await wait(60);
    res.push(['свежий список с сервера заменил кеш', doc.querySelectorAll('#chat-list .row').length === 3]);
    res.push(['свежий список сохранён', JSON.parse(window.localStorage.getItem('syndicate_chats')).length === 3]);
  }

  // --- 3. чат открывается из кеша мгновенно: сообщения видны, пока запрос ещё идёт
  {
    const { window, doc } = makeDom(storage);
    let release;
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
      if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat(1)]));
      if (u.includes('/messages') && u.includes('/api/chats/')) return new Promise((r) => { release = () => r(ok(history)); });
      return Promise.resolve(ok({ ok: true }));
    };
    window.eval(appJs);
    await wait(60);
    doc.querySelector('#chat-list .row').dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    await wait(40);
    res.push(['сообщения из кеша видны сразу, не дожидаясь сервера', doc.querySelectorAll('#messages .msg').length === 60]);
    res.push(['без сохранённой позиции чат у конца', doc.querySelector('#messages').scrollTop > 0]);
    release(); await wait(40);
    res.push(['после ответа сервера всё на месте', doc.querySelectorAll('#messages .msg').length === 60]);
  }

  // --- 4. позиция запоминается при прокрутке
  const storage2 = Object.assign({}, storage);
  {
    const { window, doc } = makeDom(storage2);
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
      if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat(1)]));
      if (u.includes('/messages') && u.includes('/api/chats/')) return Promise.resolve(ok(history));
      return Promise.resolve(ok({ ok: true }));
    };
    window.eval(appJs);
    await wait(60);
    doc.querySelector('#chat-list .row').dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    await wait(60);
    const box = doc.querySelector('#messages');
    box.dispatchEvent(new window.Event('wheel')); // пользователь сам начал листать — якорь отпущен
    box.scrollTop = 1000;
    box.dispatchEvent(new window.Event('scroll'));
    await wait(220);
    const pos = JSON.parse(window.localStorage.getItem('syndicate_pos_1') || 'null');
    res.push(['позиция запомнена (не у конца)', !!pos && pos.bottom === false]);
    res.push(['якорь — сообщение 21 (на экране 21..28)', !!pos && pos.anchorId === 21]);
    Object.assign(storage2, { syndicate_pos_1: window.localStorage.getItem('syndicate_pos_1') });
  }

  // --- 4b. пока раскладка доезжает (фото, выезд панели), случайный сброс
  //         прокрутки не уносит чат в начало — якорь возвращается на место
  {
    const { window, doc } = makeDom(Object.assign({}, storage2));
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
      if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat(1)]));
      if (u.includes('/messages') && u.includes('/api/chats/')) return Promise.resolve(ok(history));
      return Promise.resolve(ok({ ok: true }));
    };
    window.eval(appJs);
    await wait(60);
    doc.querySelector('#chat-list .row').dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    await wait(80);
    const box = doc.querySelector('#messages');
    box.scrollTop = 0; // как будто раскладка на миг схлопнулась
    box.dispatchEvent(new window.Event('scroll'));
    await wait(250);
    res.push(['сбой раскладки во время открытия не уносит чат в начало',
      Math.abs(box.scrollTop - 1000) <= 1]);
    res.push(['и не перетирает запомненное место',
      JSON.parse(window.localStorage.getItem('syndicate_pos_1') || 'null')?.anchorId === 21]);
  }

  // --- 5. новое открытие приложения: чат встаёт на то же место
  {
    const { window, doc } = makeDom(storage2);
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
      if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat(1)]));
      if (u.includes('/messages') && u.includes('/api/chats/')) return Promise.resolve(ok(history));
      return Promise.resolve(ok({ ok: true }));
    };
    window.eval(appJs);
    await wait(60);
    doc.querySelector('#chat-list .row').dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    await wait(80);
    const box = doc.querySelector('#messages');
    res.push(['после перезапуска чат на прежнем месте (scrollTop 1000)', Math.abs(box.scrollTop - 1000) <= 1]);
    res.push(['видно то же сообщение, что читали', (() => {
      const list = Array.from(box.querySelectorAll('.msg'));
      const first = list.find((el) => el.getBoundingClientRect().bottom > 0);
      return first && Number(first.dataset.id) === 21;
    })()]);
  }

  // --- 6. переписка осталась у конца и пришли новые сообщения — остаёмся у конца
  {
    const s = Object.assign({}, storage);
    const { window, doc } = makeDom(s);
    const withNew = history.concat([{ id: 61, chat_id: 1, user_id: 2, text: 'новое', created_at: 1765100000, author_name: 'Боб', author_color: '#7bc862' }]);
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
      if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat(1)]));
      // в кеше 60 сообщений, а на сервере уже 61 — как будто пришло новое, пока приложение было закрыто
      if (u.includes('/messages') && u.includes('/api/chats/')) return Promise.resolve(ok(withNew));
      return Promise.resolve(ok({ ok: true }));
    };
    window.eval(appJs);
    await wait(60);
    doc.querySelector('#chat-list .row').dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    await wait(80);
    const box = doc.querySelector('#messages');
    res.push(['у конца: до ответа сервера внизу', box.scrollHeight - box.scrollTop - box.clientHeight <= 40]);
    res.push(['после новых сообщений — по-прежнему у конца', box.scrollHeight - box.scrollTop - box.clientHeight <= 40
      && doc.querySelector('#messages').textContent.includes('новое')]);
  }

  let failed = 0;
  for (const [name, good] of res) { console.log((good ? '✓ ' : '✗ ') + name); if (!good) failed++; }
  console.log(failed ? '\nПРОВАЛЕНО: ' + failed : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed ? 1 : 0);
})();
