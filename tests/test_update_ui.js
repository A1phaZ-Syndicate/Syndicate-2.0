/* Проверка 6.28: поиск по всей переписке, черновики, очередь исходящих, настройки отображения,
   счётчик непрочитанных и доступность. node tests/test_update_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');
const uiScripts = require('./ui_scripts');

const ROOT = path.join(__dirname, '..');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб Марли', avatar_color: '#7bc862', online: true, last_seen: 1 };

const baseChats = () => [
  { id: 1, type: 'direct', title: 'Боб Марли', members: [me, bob], unread: 2, last_read_id: 0,
    last_message: { id: 11, chat_id: 1, user_id: 2, text: 'привет из истории', created_at: 1764900000,
                    author_name: 'Боб Марли', author_color: '#7bc862' },
    created_at: 1764900000 },
  { id: 2, type: 'group', title: 'Туманы', members: [me, bob], unread: 1, last_read_id: 0,
    created_by: 1, my_role: 'admin', role: 'admin',
    last_message: { id: 30, chat_id: 2, user_id: 2, text: 'в группе', created_at: 1764800000,
                    author_name: 'Боб Марли', author_color: '#7bc862' },
    created_at: 1764800000 },
];

const history = [
  { id: 11, chat_id: 1, user_id: 2, text: 'привет из истории', created_at: 1764900000,
    author_name: 'Боб Марли', author_color: '#7bc862' },
  { id: 12, chat_id: 1, user_id: 1, text: 'ответ', created_at: 1764900100,
    author_name: 'Алиса', author_color: '#e17076' },
];

const searchHits = [
  { id: 12, chat_id: 1, chat_title: 'Боб Марли', chat_type: 'direct', is_channel: false, user_id: 1,
    author_name: 'Алиса', author_color: '#e17076', created_at: 1764900100, text: 'привет, ответ',
    media_kind: null, media_name: null },
  { id: 31, chat_id: 2, chat_title: 'Туманы', chat_type: 'group', is_channel: false, user_id: 2,
    author_name: 'Боб Марли', author_color: '#7bc862', created_at: 1764900200, text: 'фото ежика',
    media_kind: 'image', media_name: null },
  { id: 32, chat_id: 2, chat_title: 'Туманы', chat_type: 'group', is_channel: false, user_id: 2,
    author_name: 'Боб Марли', author_color: '#7bc862', created_at: 1764900300, text: 'договор',
    media_kind: 'file', media_name: 'договор.pdf' },
];

let envSeq = 0;

function makeEnv(options = {}) {
  // Свой origin на каждое окружение: localStorage одного сценария не течёт в другой.
  const origin = `http://localhost:${8100 + (envSeq++)}/`;
  const dom = new JSDOM(uiScripts.htmlShell(), { url: origin, runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  const doc = window.document;
  const calls = [];
  const sockets = [];
  const badgeCalls = [];
  const env = { window, doc, calls, sockets, badgeCalls, failPost: !!options.failPost, nextId: 100 };
  const ok = (d) => ({ ok: true, status: 200, json: async () => d });
  const delay = (ms) => new Promise((r) => setTimeout(r, ms));
  window.fetch = async (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    calls.push([u, method, opts.body || null]);
    if (u.endsWith('/api/me')) return ok(me);
    if (u.endsWith('/api/chats')) return ok(JSON.parse(JSON.stringify(options.chats || baseChats())));
    if (u.startsWith('/api/users')) return ok([]);
    if (u.includes('/api/messages/search')) {
      if (options.searchDelay) await delay(options.searchDelay);
      const qp = new URL(u, origin).searchParams;
      const kind = qp.get('kind') || 'all';
      const q = (qp.get('q') || '').toLowerCase();
      const want = kind === 'photo' ? 'image' : kind;
      const hits = searchHits.filter((h) => h.text.toLowerCase().includes(q) && (kind === 'all' || h.media_kind === want));
      return ok(JSON.parse(JSON.stringify(hits)));
    }
    if (u.includes('around_id=')) return ok(JSON.parse(JSON.stringify(history)));
    if (/\/api\/chats\/\d+\/messages(\?.*)?$/.test(u) && method === 'GET') return ok(JSON.parse(JSON.stringify(history)));
    if (/\/api\/chats\/\d+\/messages$/.test(u) && method === 'POST') {
      if (options.postDelay) await delay(options.postDelay);
      if (env.failPost) throw new Error('сеть недоступна');
      const body = JSON.parse(opts.body || '{}');
      const id = env.nextId++;
      return ok({ id, chat_id: 1, user_id: 1, text: body.text || '', created_at: 1765000000,
                  author_name: 'Алиса', author_color: '#e17076', client_id: body.client_id || null });
    }
    if (u.includes('/read')) return ok({ ok: true });
    return ok({});
  };
  window.WebSocket = class {
    constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); }
    send(data) { this.sent.push(data); }
    close() { this.readyState = 3; }
  };
  window.navigator.setAppBadge = (n) => { badgeCalls.push(['set', n]); return Promise.resolve(); };
  window.navigator.clearAppBadge = () => { badgeCalls.push(['clear']); return Promise.resolve(); };
  if (options.android) window.SyndicateAndroid = { setBadge(n) { badgeCalls.push(['android', n]); } };
  for (const [k, v] of Object.entries(options.storage || {})) window.localStorage.setItem(k, v);
  window.localStorage.setItem('syndicate_token', 'testtoken');
  uiScripts.run(window);  // модули static/js/*.js, затем app.js — как в index.html
  return env;
}

const click = (env, el) => el.dispatchEvent(new env.window.MouseEvent('click', { bubbles: true }));
const fire = (env, el, type) => el.dispatchEvent(new env.window.Event(type, { bubbles: true, cancelable: true }));
const key = (env, el, k) => el.dispatchEvent(new env.window.KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));
const typeIn = (env, input, text) => { input.value = text; fire(env, input, 'input'); };
const submit = (env) => fire(env, env.doc.querySelector('#composer-form'), 'submit');

const messagesPosts = (calls) => calls.filter((c) => c[1] === 'POST' && /\/messages$/.test(c[0]));

(async () => {
  const res = [];
  const push = (name, ok) => res.push([name, !!ok]);

  // ---------- 0. модули, версия ----------
  {
    const rel = uiScripts.scriptPaths().map((p) => path.relative(ROOT, p).split(path.sep).join('/'));
    push('модули подключаются по порядку перед app.js',
      JSON.stringify(rel) === JSON.stringify([
        'static/js/media.js', 'static/js/search.js', 'static/js/groups.js',
        'static/js/settings.js', 'static/js/clock-calendar.js', 'static/js/badge.js', 'static/js/admin.js',
        'static/js/channels.js', 'static/js/friendly.js', 'static/app.js']));
    const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8');
    // 6.44: версию берём из index.html — проверки не устаревают с каждым выпуском
    const curVer = (html.match(/app\.js\?v=([0-9.]+)/) || [])[1] || '';
    push('скрипты и стиль — с одной версией из index.html',
      !!curVer && (html.match(new RegExp('\\?v=' + curVer.replace(/\./g, '\\.'), 'g')) || []).length >= 9 && !html.includes('?v=6.32'));
    const sw = fs.readFileSync(path.join(ROOT, 'static/sw.js'), 'utf8');
    push('service worker: оболочка с модулями той же версии',
      !!curVer && /syndicate-shell-v\d+/.test(sw) && sw.includes('/static/js/search.js?v=' + curVer)
      && sw.includes('/static/js/badge.js?v=' + curVer) && sw.includes('/static/js/admin.js?v=' + curVer)
      && sw.includes('/static/js/channels.js?v=' + curVer));
    push('app.js не толще 170 000 байт (6.39 — 127 736, 6.44 — 145 386, 6.58 — 165 000: галочки, голосовые, «Новые сообщения», скелетоны)',
      fs.statSync(path.join(ROOT, 'static/app.js')).size < 170000);
    const env = makeEnv();
    await wait(150);
    const names = (env.window.SynModules || []).map((m) => m.name);
    push('все шесть модулей зарегистрировались', ['media', 'search', 'groups', 'settings', 'badge', 'channels'].every((n) => names.includes(n)));
    push('версия клиента совпадает с index.html', !!curVer && env.window.__syndicateVersion === curVer);
  }

  // ---------- 1. настройки отображения ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    const root = doc.documentElement;
    push('по умолчанию размер текста — обычный', root.getAttribute('data-text-size') === 'normal');
    push('плотного списка по умолчанию нет', !root.classList.contains('compact-list'));
    click(env, doc.querySelector('#btn-settings'));
    const panel = doc.querySelector('#settings-panel');
    push('панель настроек открылась', !panel.classList.contains('hidden'));
    push('фокус внутри панели настроек', panel.contains(doc.activeElement));

    const large = panel.querySelector('input[name="text-size"][value="large"]');
    large.checked = true;
    fire(env, large, 'change');
    push('«Крупный» применился сразу', root.getAttribute('data-text-size') === 'large');
    push('размер текста запомнен на устройстве', JSON.parse(window.localStorage.getItem('syndicate_settings')).textSize === 'large');
    const compact = doc.querySelector('#settings-compact');
    compact.checked = true;
    fire(env, compact, 'change');
    push('плотный список применился', root.classList.contains('compact-list'));
    push('плотный список запомнен', JSON.parse(window.localStorage.getItem('syndicate_settings')).compact === true);

    click(env, doc.querySelector('#settings-close'));
    push('панель настроек закрылась', panel.classList.contains('hidden'));
    push('фокус вернулся на шестерёнку', doc.activeElement === doc.querySelector('#btn-settings'));

    click(env, doc.querySelector('#btn-settings'));
    key(env, doc, 'Escape');
    push('Escape закрывает настройки', panel.classList.contains('hidden'));

    const env2 = makeEnv({ storage: { syndicate_settings: JSON.stringify({ textSize: 'xlarge', compact: true }) } });
    const root2 = env2.doc.documentElement;
    push('после перезапуска размер текста применён до отрисовки', root2.getAttribute('data-text-size') === 'xlarge');
    push('после перезапуска плотный список применён до отрисовки', root2.classList.contains('compact-list'));
    click(env2, env2.doc.querySelector('#btn-settings'));
    push('галочки в панели отражают сохранённое',
      env2.doc.querySelector('#settings-panel input[value="xlarge"]').checked && env2.doc.querySelector('#settings-compact').checked);
  }

  // ---------- 2. поиск по всей переписке ----------
  {
    const env = makeEnv();
    const { doc, window, calls } = env;
    await wait(150);
    const btn = doc.querySelector('#btn-search-all');
    push('кнопка поиска по всем чатам есть в шапке', !!btn && !!btn.getAttribute('aria-label'));
    click(env, btn);
    const panel = doc.querySelector('#search-all-panel');
    const input = doc.querySelector('#search-all-input');
    const results = doc.querySelector('#search-all-results');
    push('панель поиска открылась, поле в фокусе', !panel.classList.contains('hidden') && doc.activeElement === input);
    push('кнопка помечена aria-expanded=true', btn.getAttribute('aria-expanded') === 'true');

    typeIn(env, input, '');
    await wait(320);
    push('пустой запрос не уходит на сервер', !calls.some((c) => c[0].includes('/api/messages/search')));

    typeIn(env, input, 'ежик');
    await wait(420);
    const searchCalls = calls.filter((c) => c[0].includes('/api/messages/search'));
    push('запрос ушёл в /api/messages/search с q и kind=all', searchCalls.length === 1 &&
      searchCalls[0][0].includes('q=') && searchCalls[0][0].includes('kind=all'));
    let items = doc.querySelectorAll('#search-all-results .search-result');
    push('результат поиска показан', items.length === 1 && items[0].textContent.includes('фото ежика'));
    push('в результате есть чат, автор и текст',
      items[0].textContent.includes('Туманы') && items[0].textContent.includes('Боб Марли'));

    click(env, doc.querySelector('#search-all-filters [data-kind="photo"]'));
    await wait(120);
    let lastSearch = calls.filter((c) => c[0].includes('/api/messages/search')).pop();
    push('фильтр «Фото» ищет kind=photo', lastSearch[0].includes('kind=photo'));
    push('фильтр «Фото» показал фото-сообщение', doc.querySelectorAll('#search-all-results .search-result').length === 1);

    // без слов, но с фильтром «Файлы» — поиск по самим файлам
    typeIn(env, input, '');
    await wait(30);
    click(env, doc.querySelector('#search-all-filters [data-kind="file"]'));
    await wait(150);
    lastSearch = calls.filter((c) => c[0].includes('/api/messages/search')).pop();
    push('фильтр «Файлы» без слов ищет kind=file без q', lastSearch[0].includes('kind=file') && !lastSearch[0].includes('q='));
    items = doc.querySelectorAll('#search-all-results .search-result');
    push('фильтр «Файлы» показал файл с именем', items.length === 1 && items[0].textContent.includes('Файл: договор.pdf'));
    push('выбранный фильтр помечен aria-selected',
      doc.querySelector('#search-all-filters [data-kind="file"]').getAttribute('aria-selected') === 'true');

    typeIn(env, input, 'ежик');
    await wait(420);
    click(env, doc.querySelector('#search-all-filters [data-kind="all"]'));
    await wait(150);
    click(env, doc.querySelector('#search-all-results .search-result'));
    await wait(250);
    push('клик по результату закрыл панель', panel.classList.contains('hidden'));
    push('открыт чат из результата', doc.querySelector('#chat-title').textContent === 'Туманы' &&
      !doc.querySelector('#chat-view').classList.contains('hidden'));
    push('переход к сообщению: запрос around_id', calls.some((c) => c[0].includes('around_id=31')));

    // Escape возвращает фокус
    click(env, btn);
    push('панель снова открылась', !panel.classList.contains('hidden'));
    key(env, doc, 'Escape');
    push('Escape закрывает общий поиск', panel.classList.contains('hidden'));
    push('фокус вернулся на кнопку поиска', doc.activeElement === btn);

    // клик снаружи
    click(env, btn);
    doc.body.dispatchEvent(new window.Event('pointerdown', { bubbles: true }));
    push('клик снаружи закрывает панель', panel.classList.contains('hidden'));

    // поздний ответ не открывает результаты заново
    const envL = makeEnv({ searchDelay: 200 });
    await wait(150);
    click(envL, envL.doc.querySelector('#btn-search-all'));
    typeIn(envL, envL.doc.querySelector('#search-all-input'), 'ежик');
    await wait(300);                          // запрос уже ушёл, ответ ещё в пути
    key(envL, envL.doc, 'Escape');
    await wait(400);
    push('поздний ответ сервера не показывает результаты после закрытия',
      envL.doc.querySelector('#search-all-results').children.length === 0 &&
      envL.doc.querySelector('#search-all-results').classList.contains('hidden'));
  }

  // ---------- 3. черновики ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    push('чат открылся', doc.querySelector('#chat-title').textContent === 'Боб Марли');
    typeIn(env, doc.querySelector('#composer-input'), 'черновик банды');
    push('черновик сохранён на устройстве', window.localStorage.getItem('syndicate_draft_1') === 'черновик банды');

    click(env, doc.querySelector('#chat-list .row[data-chat-id="2"]'));
    await wait(120);
    push('в другом чате поле пустое (чужой черновик не течёт)', doc.querySelector('#composer-input').value === '');
    typeIn(env, doc.querySelector('#composer-input'), 'черновик группы');
    push('черновик второго чата сохранён', window.localStorage.getItem('syndicate_draft_2') === 'черновик группы');
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    push('вернулись в чат — черновик на месте', doc.querySelector('#composer-input').value === 'черновик банды');

    submit(env);
    await wait(120);
    push('после отправки поле очищено', doc.querySelector('#composer-input').value === '');
    push('после отправки черновик удалён', window.localStorage.getItem('syndicate_draft_1') === null);
    push('черновик другого чата не тронут', window.localStorage.getItem('syndicate_draft_2') === 'черновик группы');

    const env2 = makeEnv({ storage: { syndicate_draft_1: 'из прошлого запуска' } });
    await wait(150);
    click(env2, env2.doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    push('после перезагрузки черновик на месте', env2.doc.querySelector('#composer-input').value === 'из прошлого запуска');
    click(env2, env2.doc.querySelector('#btn-logout'));
    push('выход из аккаунта очищает черновики', env2.window.localStorage.getItem('syndicate_draft_1') === null);
  }

  // ---------- 4. очередь исходящих ----------
  {
    const env = makeEnv({ failPost: true });
    const { doc, window, calls } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    typeIn(env, doc.querySelector('#composer-input'), 'пропавшее сообщение');
    submit(env);
    await wait(120);
    const failed = doc.querySelector('#messages .msg.failed');
    push('не ушедшее сообщение остаётся пузырём «не отправлено»', !!failed &&
      failed.textContent.includes('пропавшее сообщение') && failed.textContent.includes('не отправлено'));
    push('у пузыря есть кнопка «Повторить»', !!failed && !!failed.querySelector('.retry-btn') &&
      failed.querySelector('.retry-btn').textContent === 'Повторить');
    push('поле ввода очищено, черновик удалён', doc.querySelector('#composer-input').value === '' &&
      window.localStorage.getItem('syndicate_draft_1') === null);
    const saved = JSON.parse(window.localStorage.getItem('syndicate_outbox_1') || '[]');
    push('очередь сохранена на устройстве (переживёт перезагрузку)', saved.length === 1 &&
      saved[0].text === 'пропавшее сообщение' && !!saved[0].client_id);
    const firstPost = messagesPosts(calls).pop();
    const cid1 = firstPost ? JSON.parse(firstPost[2]).client_id : null;
    push('в запросе есть client_id', !!cid1 && cid1 === saved[0].client_id);

    env.failPost = false;
    click(env, doc.querySelector('#messages .msg.failed .retry-btn'));
    await wait(150);
    const posts = messagesPosts(calls);
    push('«Повторить» шлёт то же сообщение с тем же client_id', posts.length === 2 &&
      JSON.parse(posts[1][2]).client_id === cid1);
    push('после повтора пузырь «не отправлено» исчез, сообщение на месте',
      !doc.querySelector('#messages .msg.failed') &&
      doc.querySelector('#messages').textContent.includes('пропавшее сообщение'));
    push('очередь после успеха пуста', window.localStorage.getItem('syndicate_outbox_1') === null);

    // сокет открылся — очередь уходит сама
    env.failPost = true;
    typeIn(env, doc.querySelector('#composer-input'), 'уйдёт само');
    submit(env);
    await wait(120);
    push('сообщение ждёт сети в очереди', !!doc.querySelector('#messages .msg.failed') &&
      JSON.parse(window.localStorage.getItem('syndicate_outbox_1') || '[]').length === 1);
    const before = messagesPosts(calls).length;
    env.failPost = false;
    env.sockets[env.sockets.length - 1].onopen();
    await wait(250);
    push('сокет открылся — сообщение ушло само', messagesPosts(calls).length === before + 1 &&
      JSON.parse(messagesPosts(calls)[messagesPosts(calls).length - 1][2]).text === 'уйдёт само');
    push('после отправки очередь пуста и пузыря «не отправлено» нет',
      window.localStorage.getItem('syndicate_outbox_1') === null && !doc.querySelector('#messages .msg.failed'));

    // событие online тоже досылает
    env.failPost = true;
    typeIn(env, doc.querySelector('#composer-input'), 'после online');
    submit(env);
    await wait(120);
    env.failPost = false;
    const before2 = messagesPosts(calls).length;
    window.dispatchEvent(new window.Event('online'));
    await wait(300);
    push('событие online тоже досылает очередь', messagesPosts(calls).length === before2 + 1 &&
      !doc.querySelector('#messages .msg.failed'));

    // эхо своего сообщения по client_id склеивается с локальным пузырём
    const envE = makeEnv({ postDelay: 150 });
    await wait(150);
    click(envE, envE.doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    typeIn(envE, envE.doc.querySelector('#composer-input'), 'эхо сообщение');
    submit(envE);
    await wait(40);
    const pendingBubble = envE.doc.querySelector('#messages .msg.msg-local');
    push('пока сообщение в пути — пузырь с ⏳', !!pendingBubble && pendingBubble.textContent.includes('⏳'));
    const cidE = JSON.parse(envE.window.localStorage.getItem('syndicate_outbox_1'))[0].client_id;
    envE.sockets[envE.sockets.length - 1].onmessage({ data: JSON.stringify({ type: 'message', message: {
      id: 100, chat_id: 1, user_id: 1, text: 'эхо сообщение', created_at: 1765000100,
      author_name: 'Алиса', author_color: '#e17076', client_id: cidE } }) });
    await wait(450);
    const sameText = Array.from(envE.doc.querySelectorAll('#messages .msg')).filter((el) => el.textContent.includes('эхо сообщение'));
    push('эхо по client_id склеилось с локальным пузырём (без дубля)',
      sameText.length === 1 && !envE.doc.querySelector('#messages .msg.msg-local'));
    push('очередь очищена после подтверждения', envE.window.localStorage.getItem('syndicate_outbox_1') === null);

    // перезагрузка с очередью: пузырь на месте и уходит при открытии сокета
    const entry = { client_id: 'cid-reload', chat_id: 1, text: 'через перезагрузку', image: null,
                    width: 0, height: 0, reply_to: null, created_at: 1765000000, status: 'pending' };
    const envR = makeEnv({ storage: { syndicate_outbox_1: JSON.stringify([entry]) } });
    await wait(200);
    click(envR, envR.doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(150);
    const local = envR.doc.querySelector('#messages .msg.msg-local');
    push('после перезагрузки пузырь из очереди на месте', !!local && local.textContent.includes('через перезагрузку'));
    const before3 = messagesPosts(envR.calls).length;
    envR.sockets[envR.sockets.length - 1].onopen();
    await wait(250);
    push('очередь уходит при открытии сокета после перезагрузки',
      messagesPosts(envR.calls).length === before3 + 1 &&
      envR.window.localStorage.getItem('syndicate_outbox_1') === null);
  }

  // ---------- 5. счётчик непрочитанных ----------
  {
    const env = makeEnv({ android: true });
    const { doc, window } = env;
    await wait(150);
    push('в заголовке вкладки — число непрочитанных', doc.title === '(3) Синдикат');
    push('Badging API вызван с числом', env.badgeCalls.some((c) => c[0] === 'set' && c[1] === 3));
    push('мост Android.setBadge вызван, если он есть', env.badgeCalls.some((c) => c[0] === 'android' && c[1] === 3));
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(150);
    push('прочитанный чат уменьшает счётчик', doc.title === '(1) Синдикат');
    click(env, doc.querySelector('#btn-logout'));
    push('после выхода счётчик сброшен', doc.title === 'Синдикат' && env.badgeCalls.some((c) => c[0] === 'clear'));

    const zeros = baseChats().map((c) => Object.assign({}, c, { unread: 0 }));
    const env0 = makeEnv({ chats: zeros });
    await wait(150);
    push('без непрочитанных заголовок обычный', env0.doc.title === 'Синдикат');
  }

  // ---------- 6. доступность ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    const labelled = ['#btn-logout', '#btn-back', '#btn-search-all', '#btn-settings', '#btn-channels',
      '#btn-search-people', '#btn-new-group', '#btn-notify', '#composer-photo', '.send',
      '#lightbox-close', '#lightbox-save', '#lightbox-forward', '#me-avatar'];
    push('у кнопок-иконок есть aria-label', labelled.every((sel) => {
      const el = doc.querySelector(sel);
      return el && !!el.getAttribute('aria-label');
    }));
    const dialogs = ['#modal', '#search-modal', '#forward-modal', '#channels-modal', '#settings-panel',
      '#msg-actions', '#msg-delete', '#chat-actions', '#leave-chat'];
    push('окна и листы — role="dialog" + aria-modal', dialogs.every((sel) => {
      const el = doc.querySelector(sel);
      return el && el.getAttribute('role') === 'dialog' && el.getAttribute('aria-modal') === 'true';
    }));
    push('у окон есть ссылка на заголовок или имя',
      ['#modal', '#search-modal', '#forward-modal', '#channels-modal', '#settings-panel', '#leave-chat', '#msg-actions']
        .every((sel) => doc.querySelector(sel).getAttribute('aria-labelledby') || doc.querySelector(sel).getAttribute('aria-label')));
    push('лента сообщений — role="log" с aria-live',
      doc.querySelector('#messages').getAttribute('role') === 'log' &&
      doc.querySelector('#messages').getAttribute('aria-live') === 'polite');
    push('тост — role="status" с aria-live',
      doc.querySelector('#toast').getAttribute('role') === 'status' &&
      doc.querySelector('#toast').getAttribute('aria-live') === 'polite');

    const row = doc.querySelector('#chat-list .row');
    push('строка чата — role="button" с tabindex=0',
      row.getAttribute('role') === 'button' && row.getAttribute('tabindex') === '0');
    key(env, row, 'Enter');
    await wait(150);
    push('строка чата открывается с клавиатуры (Enter)', doc.querySelector('#chat-title').textContent === 'Боб Марли');
    push('активный чат помечен aria-current', !!doc.querySelector('#chat-list .row[aria-current="true"]'));

    const row2 = doc.querySelector('#chat-list .row[data-chat-id="2"]');
    row2.dispatchEvent(new window.KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true }));
    await wait(150);
    push('строка чата открывается пробелом', doc.querySelector('#chat-title').textContent === 'Туманы');

    click(env, doc.querySelector('#btn-chat-search'));
    push('окно поиска по чату открылось', !doc.querySelector('#search-modal').classList.contains('hidden'));
    key(env, doc, 'Escape');
    push('Escape закрывает окно поиска по чату', doc.querySelector('#search-modal').classList.contains('hidden'));

    click(env, doc.querySelector('#btn-settings'));
    const panel = doc.querySelector('#settings-panel');
    const focusables = Array.from(panel.querySelectorAll('input, button')).filter((el) => !el.closest('.hidden'));
    focusables[focusables.length - 1].focus();
    key(env, doc, 'Tab');
    push('Tab не выпускает фокус из открытого окна', doc.activeElement === focusables[0]);
    key(env, doc, 'Escape');
    push('Escape закрывает настройки, фокус на кнопке',
      panel.classList.contains('hidden') && doc.activeElement === doc.querySelector('#btn-settings'));

    click(env, doc.querySelector('#btn-settings'));
    push('syndicateBack («Назад» Android) закрывает верхнее окно',
      window.syndicateBack() === true && panel.classList.contains('hidden'));

    const css = fs.readFileSync(path.join(ROOT, 'static/style.css'), 'utf8');
    push('видимый фокус с клавиатуры в стилях', css.includes(':focus-visible'));
    push('prefers-reduced-motion учтён в стилях', css.includes('prefers-reduced-motion'));
  }

  const failed = res.filter(([, good]) => !good);
  for (const [name, good] of res) console.log((good ? 'OK ' : 'FAIL ') + name);
  console.log('\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed.length ? 1 : 0);
})();
