/* Проверка интерфейса 6.23 без браузера: пин/мьют чата и подсветка @упоминаний.
   node tests/test_features_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8')
  .replace(/<script src="\/static\/app\.js[^"]*"><\/script>/, '');
const appJs = fs.readFileSync(path.join(ROOT, 'static/app.js'), 'utf8');

const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
const { window } = dom;
const doc = window.document;

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб', avatar_color: '#7bc862', online: true, last_seen: 1 };
const group = {
  id: 5, type: 'group', title: 'Банда', members: [me, bob], unread: 0, last_read_id: 0,
  pinned: true, muted: true, created_by: 1, my_role: 'admin',
  last_message: { id: 8, chat_id: 5, user_id: 2, text: 'старое', created_at: 1765000000, author_name: 'Боб', author_color: '#7bc862' },
  created_at: 1764000000,
};
const direct = {
  id: 6, type: 'direct', title: 'Боб', members: [me, bob], unread: 0, last_read_id: 0,
  pinned: false, muted: false, created_by: 1,
  last_message: { id: 7, chat_id: 6, user_id: 2, text: 'свежее', created_at: 1766000000, author_name: 'Боб', author_color: '#7bc862' },
  created_at: 1764000000,
};

const calls = [];
window.fetch = (url, opts = {}) => {
  calls.push([String(url), opts.method || 'GET', opts.body || null]);
  const u = String(url);
  const ok = (d) => ({ ok: true, status: 200, json: async () => d });
  if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
  if (u.endsWith('/api/chats')) return Promise.resolve(ok([direct, group]));
  if (u.includes('/messages/search')) return Promise.resolve(ok([]));
  if (u.includes('/messages') && (opts.method || 'GET') === 'GET') return Promise.resolve(ok([]));
  if (u.includes('/settings') && opts.method === 'PUT') {
    const patch = JSON.parse(opts.body);
    return Promise.resolve(ok(Object.assign({}, group, patch)));
  }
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
window.eval(appJs);

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));

(async () => {
  await wait(150);
  const res = [];

  // Закреплённый чат — первым, несмотря на более старое сообщение.
  const rows = doc.querySelectorAll('#chat-list .row');
  res.push(['чатов в списке два', rows.length === 2]);
  res.push(['закреплённый чат поднят наверх', rows[0].textContent.includes('Банда')]);
  res.push(['у закреплённого есть значок 📌', !!rows[0].querySelector('.row-pin')]);
  res.push(['у чата без звука есть значок 🔕', !!rows[0].querySelector('.row-mute')]);
  res.push(['у обычного чата значков нет', !rows[1].querySelector('.row-pin') && !rows[1].querySelector('.row-mute')]);

  // Меню действий с чатом: кнопки «Открепить» и «Включить звук» для закреплённого и приглушённого.
  click(rows[0].querySelector('.row-more'));
  await wait(30);
  const sheet = doc.querySelector('#chat-actions');
  res.push(['меню действий открылось', !sheet.classList.contains('hidden')]);
  const pinBtn = sheet.querySelector('[data-chat-act="pin"]');
  const muteBtn = sheet.querySelector('[data-chat-act="mute"]');
  res.push(['кнопка закрепа подписана «Открепить»', !!pinBtn && pinBtn.textContent.includes('Открепить')]);
  res.push(['кнопка звука подписана «Включить звук»', !!muteBtn && muteBtn.textContent.includes('Включить звук')]);

  click(pinBtn);
  await wait(60);
  res.push(['клик по «Открепить» шлёт PUT настроек', calls.some((c) => c[1] === 'PUT' && c[0].includes('/api/chats/5/settings') && c[2].includes('"pinned":false'))]);

  // После снятия закрепа группа уходит ниже свежего личного чата — открываем её по названию.
  const groupRow = [...doc.querySelectorAll('#chat-list .row')].find((r) => r.textContent.includes('Банда'));
  res.push(['после открепа группа опустилась ниже свежего чата', !!groupRow && doc.querySelectorAll('#chat-list .row')[1] === groupRow]);
  click(groupRow);
  await wait(120);
  res.push(['группа открылась', doc.querySelector('#chat-title').textContent === 'Банда']);
  sockets[0].onmessage({ data: JSON.stringify({ type: 'message', message: { id: 9, chat_id: 5, user_id: 2, text: 'Эй @alice, глянь!', created_at: 1767000000, author_name: 'Боб', author_color: '#7bc862' } }) });
  await wait(80);
  const mine = doc.querySelector('#messages .mention.mention-me');
  res.push(['упоминание @alice подсвечено как своё', !!mine && mine.textContent === '@alice']);
  sockets[0].onmessage({ data: JSON.stringify({ type: 'message', message: { id: 10, chat_id: 5, user_id: 2, text: 'и тебе @bob привет', created_at: 1767000060, author_name: 'Боб', author_color: '#7bc862' } }) });
  await wait(80);
  const other = [...doc.querySelectorAll('#messages .mention')].find((el) => el.textContent === '@bob');
  res.push(['чужое упоминание @bob без лейбла «своё»', !!other && !other.classList.contains('mention-me')]);
  res.push(['текст сообщения с упоминанием не порушен', doc.querySelector('#messages').textContent.includes('Эй @alice, глянь!')]);

  const failed = res.filter(([, ok]) => !ok);
  for (const [name, ok] of res) console.log((ok ? 'OK ' : 'FAIL ') + name);
  if (failed.length) { console.error('ПРОВАЛЕНО: ' + failed.length); process.exit(1); }
  console.log('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(0);
})();
