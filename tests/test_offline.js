/* Проверка: вход не слетает при обрыве связи. node tests/test_offline.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8')
  .replace(/<script src="\/static\/app\.js[^"]*"><\/script>/, '');
const appJs = fs.readFileSync(path.join(ROOT, 'static/app.js'), 'utf8');

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

function makeDom() {
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  window.WebSocket = class { constructor() { this.readyState = 1; } send() {} close() {} };
  return { dom, window, doc: window.document };
}

(async () => {
  const res = [];

  // --- 1. холодный старт без сети: токен остаётся, через 3 с повтор, затем успех
  {
    const { window, doc } = makeDom();
    let meCalls = 0;
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) {
        meCalls++;
        if (meCalls === 1) return Promise.reject(new TypeError('Failed to fetch'));
        return Promise.resolve({ ok: true, status: 200, json: async () => me });
      }
      if (u.endsWith('/api/chats')) return Promise.resolve({ ok: true, status: 200, json: async () => [] });
      return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
    };
    window.localStorage.setItem('syndicate_token', 'tok-1');
    window.eval(appJs);
    await wait(120);
    res.push(['при обрыве связи токен не стёрт', window.localStorage.getItem('syndicate_token') === 'tok-1']);
    res.push(['показана подсказка «нет связи»', doc.querySelector('#auth-error').textContent.includes('Нет связи')]);
    res.push(['экран входа виден, в приложение не пустило', !doc.querySelector('#auth-screen').classList.contains('hidden')
      && doc.querySelector('#app').classList.contains('hidden')]);
    await wait(3300);
    res.push(['повторная попытка сама восстановила вход', meCalls >= 2 && !doc.querySelector('#app').classList.contains('hidden')]);
    res.push(['подсказка исчезла после входа', doc.querySelector('#auth-error').textContent === '']);
  }

  // --- 2. сервер явно ответил 401: вот тут разлогиниваем
  {
    const { window, doc } = makeDom();
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) return Promise.resolve({ ok: false, status: 401, json: async () => ({ detail: 'Требуется авторизация' }) });
      return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
    };
    window.localStorage.setItem('syndicate_token', 'tok-2');
    window.eval(appJs);
    await wait(150);
    res.push(['на 401 от сервера токен удалён', window.localStorage.getItem('syndicate_token') === null]);
    res.push(['на 401 показан экран входа', !doc.querySelector('#auth-screen').classList.contains('hidden')]);
  }

  // --- 3. неверный пароль: понятное сообщение, а не «сессия истекла»
  {
    const { window, doc } = makeDom();
    window.fetch = (url, opts = {}) => {
      const u = String(url);
      if (u.endsWith('/api/login')) return Promise.resolve({ ok: false, status: 401, json: async () => ({ detail: 'Неверный логин или пароль' }) });
      return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
    };
    window.eval(appJs);
    await wait(80);
    doc.querySelector('#auth-username').value = 'alice';
    doc.querySelector('#auth-password').value = 'wrong';
    doc.querySelector('#auth-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
    await wait(120);
    res.push(['неверный пароль: сообщение сервера как есть', doc.querySelector('#auth-error').textContent === 'Неверный логин или пароль']);
  }

  // --- 4. сеть пропала после входа: сокет переподключается, токен на месте
  {
    const { window, doc } = makeDom();
    window.fetch = (url) => {
      const u = String(url);
      if (u.endsWith('/api/me')) return Promise.resolve({ ok: true, status: 200, json: async () => me });
      if (u.endsWith('/api/chats')) return Promise.resolve({ ok: true, status: 200, json: async () => [] });
      return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
    };
    window.localStorage.setItem('syndicate_token', 'tok-4');
    window.eval(appJs);
    await wait(150);
    window.dispatchEvent(new window.Event('offline'));
    await wait(80);
    res.push(['после обрыва связи вход сохранён', window.localStorage.getItem('syndicate_token') === 'tok-4'
      && !doc.querySelector('#app').classList.contains('hidden')]);
  }

  let failed = 0;
  for (const [name, ok] of res) { console.log((ok ? '✓ ' : '✗ ') + name); if (!ok) failed++; }
  console.log(failed ? '\nПРОВАЛЕНО: ' + failed : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed ? 1 : 0);
})();
