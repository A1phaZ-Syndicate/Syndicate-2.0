/* Проверка интерфейса 6.26 без браузера: ссылки в сообщениях чатов и каналов кликабельны
   и открываются в браузере по умолчанию (в вебе — новая вкладка, в APK — браузер через мост).
   node tests/test_links_ui.js */
const { JSDOM, VirtualConsole } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8')
  .replace(/<script src="\/static\/app\.js[^"]*"><\/script>/, '');
const appJs = fs.readFileSync(path.join(ROOT, 'static/app.js'), 'utf8');

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб', avatar_color: '#7bc862', online: true, last_seen: 1 };

const chat = {
  id: 1, type: 'direct', title: 'Боб', members: [me, bob], unread: 0, last_read_id: 0,
  last_message: { id: 9, chat_id: 1, user_id: 2, text: 'ссылка', created_at: 1765000000, author_name: 'Боб', author_color: '#7bc862' },
  created_at: 1765000000,
};
const channel = {
  id: 10, type: 'group', is_channel: true, title: '📰 Новости', channel_about: 'Лента',
  members: [me, bob], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 2, my_role: 'member',
  last_message: { id: 20, chat_id: 10, user_id: 2, text: 'пост', created_at: 1765000100, author_name: 'Боб', author_color: '#7bc862' },
  created_at: 1764000000,
};
const msgs = [
  { id: 1, chat_id: 1, user_id: 2, text: 'Смотри https://example.com/news?q=1&x=2 — там всё.', created_at: 1765000001, author_name: 'Боб', author_color: '#7bc862' },
  { id: 2, chat_id: 1, user_id: 2, text: 'Сайт www.example.org/page.', created_at: 1765000002, author_name: 'Боб', author_color: '#7bc862' },
  { id: 3, chat_id: 1, user_id: 2, text: '(https://ru.wikipedia.org/wiki/Кот_(животное))', created_at: 1765000003, author_name: 'Боб', author_color: '#7bc862' },
  { id: 4, chat_id: 1, user_id: 2, text: 'Почта test@example.com и javascript:alert(1) — не ссылки.', created_at: 1765000004, author_name: 'Боб', author_color: '#7bc862' },
  { id: 5, chat_id: 1, user_id: 2, text: '@bob глянь https://example.com/a — @alice', created_at: 1765000005, author_name: 'Боб', author_color: '#7bc862' },
  { id: 6, chat_id: 1, user_id: 2, text: 'https://example.com/"onmouseover="alert(1)', created_at: 1765000006, author_name: 'Боб', author_color: '#7bc862' },
];
const chanMsgs = [
  { id: 20, chat_id: 10, user_id: 2, text: 'Подробности: http://news.example.com/a.', created_at: 1765000200, author_name: 'Боб', author_color: '#7bc862' },
];

function boot(android) {
  const vc = new VirtualConsole();
  vc.on('jsdomError', () => {}); // переход по ссылке в jsdom не реализован — это не ошибка теста
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc });
  const { window } = dom;
  const doc = window.document;
  const calls = [];
  window.fetch = (url, opts = {}) => {
    calls.push([String(url), opts.method || 'GET', opts.body || null]);
    const u = String(url);
    const ok = (d) => ({ ok: true, status: 200, json: async () => d });
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat, channel]));
    if (u.includes('/api/chats/1/messages')) return Promise.resolve(ok(msgs));
    if (u.includes('/api/chats/10/messages')) return Promise.resolve(ok(chanMsgs));
    if (u.includes('/messages') && (opts.method || 'GET') === 'GET') return Promise.resolve(ok([]));
    if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
    return Promise.resolve(ok({}));
  };
  window.WebSocket = class {
    constructor(url) { this.url = url; this.readyState = 1; }
    send() {}
    close() { this.readyState = 3; }
  };
  if (android) window.SyndicateAndroid = android;
  window.localStorage.setItem('syndicate_token', 'testtoken');
  window.eval(appJs);
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
  return { window, doc, calls, wait, click };
}

(async () => {
  const res = [];

  // ---------- обычный браузер (нет SyndicateAndroid) ----------
  const b = boot(null);
  await b.wait(150);
  const rowByTitle = (ctx, title) => [...ctx.doc.querySelectorAll('#chat-list .row')]
    .find((r) => r.querySelector('.row-title') && r.querySelector('.row-title').textContent.includes(title));
  b.click(rowByTitle(b, 'Боб'));
  await b.wait(150);

  const bubbles = [...b.doc.querySelectorAll('#messages .msg')];
  const anchorsOf = (i) => [...bubbles[i].querySelectorAll('a')];
  const textOf = (i) => bubbles[i].querySelector('.text').textContent;
  res.push(['в чате шесть сообщений отрисованы', bubbles.length === 6]);

  const a0 = anchorsOf(0);
  res.push(['ссылка https:// в сообщении стала кликабельной', a0.length === 1 && a0[0].getAttribute('href') === 'https://example.com/news?q=1&x=2']);
  res.push(['параметр & в адресе не потерялся', a0[0].getAttribute('href').endsWith('?q=1&x=2')]);
  res.push(['текст ссылки — сам адрес, без хвостовой пунктуации', a0[0].textContent === 'https://example.com/news?q=1&x=2' && textOf(0).endsWith('— там всё.')]);
  res.push(['ссылка открывается в новой вкладке браузера', a0[0].target === '_blank']);
  res.push(['у ссылки rel noopener noreferrer nofollow', /noopener/.test(a0[0].rel) && /noreferrer/.test(a0[0].rel) && /nofollow/.test(a0[0].rel)]);
  res.push(['у ссылки класс msg-link для оформления', a0[0].classList.contains('msg-link')]);

  const a1 = anchorsOf(1);
  res.push(['ссылка без схемы www. стала ссылкой', a1.length === 1 && a1[0].getAttribute('href') === 'https://www.example.org/page']);
  res.push(['текст www-ссылки показан как написан, точка осталась снаружи', a1[0].textContent === 'www.example.org/page' && textOf(1) === 'Сайт www.example.org/page.']);

  const a2 = anchorsOf(2);
  res.push(['скобки внутри адреса сохранены, лишняя закрывающая — снаружи',
    a2.length === 1 && a2[0].getAttribute('href') === 'https://ru.wikipedia.org/wiki/Кот_(животное)'
    && textOf(2) === '(https://ru.wikipedia.org/wiki/Кот_(животное))']);

  res.push(['почта и javascript: ссылками не становятся', anchorsOf(3).length === 0]);
  res.push(['javascript: не попал в href', !b.doc.querySelector('#messages').innerHTML.includes('href="javascript')]);

  const a4 = anchorsOf(4);
  const mentions = [...bubbles[4].querySelectorAll('.mention')].map((x) => x.textContent);
  res.push(['упоминания @логин рядом со ссылкой по-прежнему подсвечены', mentions.includes('@bob') && mentions.includes('@alice')]);
  res.push(['ссылка и упоминания в одном сообщении не мешают друг другу', a4.length === 1 && a4[0].getAttribute('href') === 'https://example.com/a' && bubbles[4].textContent.includes('@bob глянь')]);

  const a5 = anchorsOf(5);
  res.push(['кавычка в адресе обрывает ссылку и не ломает разметку', a5.length === 1 && a5[0].getAttribute('href') === 'https://example.com/']);
  res.push(['внедрённый атрибут не стал обработчиком', !bubbles[5].querySelector('[onmouseover]') && bubbles[5].textContent.includes('"onmouseover="alert(1)')]);

  // клик в браузере: ссылку не перехватываем, target=_blank откроет её в браузере по умолчанию
  const ev = new b.window.MouseEvent('click', { bubbles: true, cancelable: true });
  a0[0].dispatchEvent(ev);
  res.push(['в браузере клик по ссылке не перехватывается — откроется сама', ev.defaultPrevented === false]);

  // канал: пост ленты — та же кликабельная ссылка
  b.click(rowByTitle(b, 'Новости'));
  await b.wait(150);
  const chanLink = b.doc.querySelector('#messages .msg a.msg-link');
  res.push(['в канале ссылка в посте тоже кликабельна', !!chanLink && chanLink.getAttribute('href') === 'http://news.example.com/a' && chanLink.target === '_blank']);
  res.push(['в канале точка после ссылки не вошла в адрес', !!chanLink && chanLink.textContent === 'http://news.example.com/a' && b.doc.querySelector('#messages').textContent.includes('http://news.example.com/a.')]);

  // ---------- Android-приложение: ссылка уходит в браузер по умолчанию ----------
  const opened = [];
  const a = boot({ openExternal: (u) => opened.push(u) });
  await a.wait(150);
  a.click(rowByTitle(a, 'Боб'));
  await a.wait(150);
  const alink = a.doc.querySelector('#messages a.msg-link');
  const aev = new a.window.MouseEvent('click', { bubbles: true, cancelable: true });
  alink.dispatchEvent(aev);
  res.push(['в Android-приложении клик зовёт SyndicateAndroid.openExternal', opened.length === 1 && opened[0] === 'https://example.com/news?q=1&x=2']);
  res.push(['в Android-приложении переход внутри WebView перехвачен', aev.defaultPrevented === true]);

  // ---------- исходники: мост в APK и стиль ссылки ----------
  const java = fs.readFileSync(path.join(ROOT, 'android/app/src/main/java/ai/syntx/syndicate/MainActivity.java'), 'utf8');
  res.push(['в APK есть мост openExternal с ACTION_VIEW (браузер по умолчанию)',
    /@JavascriptInterface\s+public void openExternal\(String url\)/.test(java) && java.includes('new Intent(Intent.ACTION_VIEW, Uri.parse(raw))')]);
  const css = fs.readFileSync(path.join(ROOT, 'static/style.css'), 'utf8');
  res.push(['стиль ссылки .msg-link добавлен в оформление', css.includes('.msg-link')]);
  res.push(['service worker обновлён до новой версии оболочки', fs.readFileSync(path.join(ROOT, 'static/sw.js'), 'utf8').includes('syndicate-shell-v24')]);

  const failed = res.filter(([, ok]) => !ok);
  for (const [name, ok] of res) console.log((ok ? 'OK ' : 'FAIL ') + name);
  if (failed.length) { console.error('ПРОВАЛЕНО: ' + failed.length); process.exit(1); }
  console.log('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(0);
})();
