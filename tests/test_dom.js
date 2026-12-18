/* Проверка интерфейса без браузера: node tests/test_dom.js */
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
const bob = { id: 2, username: 'bob', display_name: 'Боб Марли', avatar_color: '#7bc862', online: true, last_seen: 1 };
const chat = {
  id: 1, type: 'direct', title: 'Боб Марли', members: [me, bob], unread: 1, last_read_id: 0,
  last_message: { id: 2, chat_id: 1, user_id: 2, text: 'Отлично, а у тебя?', created_at: 1765000000, author_name: 'Боб Марли', author_color: '#7bc862' },
  created_at: 1765000000,
};
const history = [
  { id: 1, chat_id: 1, user_id: 1, text: 'Привет, Боб!', created_at: 1764900000, author_name: 'Алиса', author_color: '#e17076' },
  { id: 2, chat_id: 1, user_id: 2, text: 'Отлично, а у тебя?', created_at: 1765000000, author_name: 'Боб Марли', author_color: '#7bc862' },
];

const calls = [];
window.fetch = (url, opts = {}) => {
  calls.push([String(url), opts.method || 'GET', opts.body || null]);
  const u = String(url);
  const ok = (d) => ({ ok: true, status: 200, json: async () => d });
  if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
  if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat]));
  if (u.includes('/messages') && (opts.method || 'GET') === 'GET') return Promise.resolve(ok(history));
  if (u.includes('/messages') && opts.method === 'POST') {
    const text = JSON.parse(opts.body).text;
    return Promise.resolve(ok({ id: 3, chat_id: 1, user_id: 1, text, created_at: 1765100000, author_name: 'Алиса', author_color: '#e17076' }));
  }
  if (u.endsWith('/leave')) return Promise.resolve(ok({ ok: true }));
  if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
  if (u.includes('/api/users')) return Promise.resolve(ok([bob]));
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
  res.push(['экран чатов открылся', !doc.querySelector('#app').classList.contains('hidden')]);
  res.push(['имя пользователя в шапке', doc.querySelector('#me-name').textContent === 'Алиса']);
  res.push(['в списке один чат', doc.querySelectorAll('#chat-list .row').length === 1]);
  res.push(['виден бейдж непрочитанных', !!doc.querySelector('#chat-list .badge')]);
  res.push(['превью последнего сообщения', doc.querySelector('#chat-list .row-sub').textContent.includes('Отлично')]);
  res.push(['websocket с токеном', sockets.length === 1 && sockets[0].url.includes('token=testtoken')]);
  res.push(['манифест подключён', !!doc.querySelector('link[rel="manifest"]')]);
  res.push(['иконка для iPhone есть', !!doc.querySelector('link[rel="apple-touch-icon"]')]);

  click(doc.querySelector('#chat-list .row'));
  await wait(130);
  res.push(['сообщения отрисованы', doc.querySelectorAll('#messages .msg').length === 2]);
  res.push(['заголовок = имя собеседника', doc.querySelector('#chat-title').textContent === 'Боб Марли']);
  res.push(['статус "в сети"', doc.querySelector('#chat-subtitle').textContent === 'в сети']);
  res.push(['своё сообщение справа', !!doc.querySelector('#messages .msg.own')]);
  res.push(['ушла отметка о прочтении', calls.some((c) => c[0].includes('/read') && c[1] === 'POST')]);

  const input = doc.querySelector('#composer-input');
  input.value = 'Новое сообщение';
  doc.querySelector('#composer-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
  await wait(110);
  res.push(['сообщение ушло на сервер', calls.some((c) => c[1] === 'POST' && c[0].includes('/messages') && c[2].includes('Новое сообщение'))]);
  res.push(['поле ввода очистилось', input.value === '']);

  input.value = 'печатаю';
  input.dispatchEvent(new window.Event('input', { bubbles: true }));
  res.push(['отправлен индикатор набора', sockets[0].sent.some((s) => s.includes('typing'))]);

  sockets[0].onmessage({ data: JSON.stringify({ type: 'message', message: { id: 4, chat_id: 1, user_id: 2, text: 'Эй, ты тут?', created_at: 1765200000, author_name: 'Боб Марли', author_color: '#7bc862' } }) });
  await wait(90);
  res.push(['входящее появилось сразу', doc.querySelector('#messages').textContent.includes('Эй, ты тут?')]);

  sockets[0].onmessage({ data: JSON.stringify({ type: 'typing', chat_id: 1, user_id: 2, name: 'Боб Марли' }) });
  await wait(60);
  res.push(['видно "печатает"', doc.querySelector('#typing').textContent.includes('печатает')]);

  sockets[0].onmessage({ data: JSON.stringify({ type: 'presence', user_id: 2, online: false }) });
  await wait(60);
  res.push(['статус стал "был(а)"', doc.querySelector('#chat-subtitle').textContent.startsWith('был')]);

  // «Покинуть чат» и системная кнопка «Назад» Android (window.syndicateBack).
  res.push(['кнопка «Покинуть» есть в шапке чата', !!doc.querySelector('#btn-leave-chat') && doc.querySelector('#btn-leave-chat').textContent.includes('Покинуть')]);
  doc.querySelector('#msg-actions').classList.remove('hidden');
  res.push(['«Назад» сначала закрывает верхнее окно (меню сообщения)', window.syndicateBack() === true && doc.querySelector('#msg-actions').classList.contains('hidden') && doc.querySelector('#chat-pane').classList.contains('open')]);
  click(doc.querySelector('#btn-leave-chat'));
  await wait(40);
  res.push(['«Покинуть» спрашивает подтверждение, чат ещё открыт', !doc.querySelector('#leave-chat').classList.contains('hidden') && doc.querySelector('#chat-pane').classList.contains('open')]);
  res.push(['«Назад» закрывает окно «Покинуть», чат остаётся', window.syndicateBack() === true && doc.querySelector('#leave-chat').classList.contains('hidden') && doc.querySelector('#chat-pane').classList.contains('open')]);
  res.push(['«Назад» в открытом чате ведёт к списку чатов', window.syndicateBack() === true && !doc.querySelector('#chat-pane').classList.contains('open') && doc.querySelector('#chat-pane').classList.contains('empty')]);
  res.push(['«Назад» в списке чатов не перехватывается — приложение свернётся', window.syndicateBack() === false]);
  click(doc.querySelector('#chat-list .row'));
  await wait(130);
  res.push(['чат снова открыт', doc.querySelector('#chat-pane').classList.contains('open')]);
  click(doc.querySelector('#btn-leave-chat'));
  await wait(40);
  click(doc.querySelector('#leave-chat-confirm'));
  await wait(90);
  res.push(['после подтверждения — запрос «покинуть» на сервер', calls.some((c) => c[1] === 'POST' && c[0].endsWith('/api/chats/1/leave'))]);
  res.push(['чат исчез из списка, панель пустая', doc.querySelectorAll('#chat-list .row').length === 0 && doc.querySelector('#chat-pane').classList.contains('empty')]);

  const ev = new window.Event('beforeinstallprompt');
  ev.preventDefault = () => {};
  let prompted = false;
  ev.prompt = () => { prompted = true; };
  ev.userChoice = Promise.resolve({ outcome: 'accepted' });
  window.dispatchEvent(ev);
  await wait(60);
  const banner = doc.querySelector('#install-banner');
  res.push(['баннер установки показан', !banner.classList.contains('hidden')]);
  click(doc.querySelector('#install-go'));
  await wait(80);
  res.push(['нажатие вызывает системное окно', prompted]);
  res.push(['после согласия баннер скрыт', banner.classList.contains('hidden')]);

  const failed = res.filter((r) => !r[1]);
  res.forEach((r) => console.log((r[1] ? '✓ ' : '✗ ') + r[0]));
  console.log(failed.length ? `\nПРОВАЛЕНО: ${failed.length}` : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed.length ? 1 : 0);
})();
