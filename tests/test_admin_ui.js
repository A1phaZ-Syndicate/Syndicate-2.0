/* Проверка интерфейса 6.35 без браузера: кнопка администрирования только у is_admin,
   панель со сводкой, пользователями и чатами; создание/правка/удаление пользователей,
   удаление чатов, закрытие по Escape. node tests/test_admin_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const path = require('path');
const uiScripts = require('./ui_scripts');

const ROOT = path.join(__dirname, '..');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const mkMe = (isAdmin) => ({
  id: 1, username: 'A1phaZ', display_name: 'A1phaZ', avatar_color: '#e17076',
  online: true, last_seen: 1, is_admin: !!isAdmin,
});

function makeEnv(isAdmin) {
  const dom = new JSDOM(uiScripts.htmlShell(), { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  const doc = window.document;
  const calls = [];
  let me = mkMe(isAdmin);
  let users = [
    { id: 1, username: 'A1phaZ', display_name: 'A1phaZ', is_admin: true, is_bot: false, chats: 4, messages: 2, avatar_color: '#e17076', online: true, last_seen: 1 },
    { id: 2, username: 'anna', display_name: 'Аня', is_admin: false, is_bot: false, chats: 3, messages: 5, avatar_color: '#7bc862', online: false, last_seen: 1 },
    { id: 3, username: 'news_syndicate', display_name: 'Новости · Синдикат', is_admin: false, is_bot: true, chats: 1, messages: 12, avatar_color: '#b3475a', online: false, last_seen: 0 },
  ];
  const chats = [
    { id: 10, type: 'group', title: '📰 Новости', is_channel: true, created_by: 3, creator_name: 'Новости · Синдикат', created_at: 1, members: 4, messages: 12 },
    { id: 12, type: 'group', title: 'Банда', is_channel: false, created_by: 2, creator_name: 'Аня', created_at: 1, members: 2, messages: 7 },
    { id: 13, type: 'direct', title: 'Аня, Борис', is_channel: false, created_by: 2, creator_name: 'Аня', created_at: 1, members: 2, messages: 3 },
  ];
  const overview = { users: 2, bots: 1, admins: 1, chats: 3, channels: 1, messages: 22, media: 3, media_bytes: 2048, version: '6.39' };
  let tgSources = [
    { id: 1, source: 'mash', channel_key: 'news', channel_title: '📰 Новости', url: 'https://t.me/mash', last_check: 1700000000, last_error: null },
    { id: 2, source: 'sportsru', channel_key: 'sport', channel_title: '⚽ Спорт', url: 'https://t.me/sportsru', last_check: 0, last_error: 'канал не ответил: timeout' },
  ];
  const tgChannels = [{ key: 'news', title: '📰 Новости' }, { key: 'sport', title: '⚽ Спорт' }];
  const ok = (d, status = 200) => ({ ok: status < 400, status, json: async () => d });
  window.fetch = async (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push([u, method, body]);
    if (u.endsWith('/api/me')) return ok(me);
    if (u.endsWith('/api/channels')) return ok([]);
    if (u.endsWith('/api/chats')) return ok([]);
    if (u.includes('/messages/search')) return ok([]);
    if (u.includes('/messages') && method === 'GET') return ok([]);
    if (u.endsWith('/api/admin/overview')) return ok(overview);
    if (u.endsWith('/api/admin/chats') && method === 'GET') return ok(chats);
    if (u.endsWith('/api/admin/users') && method === 'GET') return ok(users);
    if (u.endsWith('/api/admin/tg-sources') && method === 'GET') return ok({ sources: tgSources, channels: tgChannels });
    if (u.endsWith('/api/admin/tg-sources/sync') && method === 'POST') return ok({ ok: true, posted: 2 });
    if (u.endsWith('/api/admin/tg-sources') && method === 'POST') {
      const norm = String(body.source || '').replace(/^https?:\/\//, '').replace(/^t\.me\//, '').replace(/^@/, '').toLowerCase();
      const fresh = { id: 50 + tgSources.length, source: norm, channel_key: body.channel_key,
        channel_title: body.channel_key === 'sport' ? '⚽ Спорт' : '📰 Новости',
        url: 'https://t.me/' + norm, last_check: 0, last_error: null };
      tgSources = tgSources.concat([fresh]);
      return ok(fresh);
    }
    const mTg = /\/api\/admin\/tg-sources\/(\d+)$/.exec(u);
    if (mTg && method === 'DELETE') {
      tgSources = tgSources.filter((x) => x.id !== Number(mTg[1]));
      return ok({ ok: true });
    }
    if (u.endsWith('/api/admin/users') && method === 'POST') {
      const fresh = { id: 90, username: body.username, display_name: body.display_name || body.username,
        is_admin: !!body.is_admin, is_bot: false, chats: 4, messages: 0, avatar_color: '#5e6ed6', online: false, last_seen: 1 };
      users = users.concat([fresh]);
      return ok(fresh);
    }
    const mUser = /\/api\/admin\/users\/(\d+)$/.exec(u);
    if (mUser && method === 'PATCH') {
      const id = Number(mUser[1]);
      users = users.map((x) => x.id === id ? Object.assign({}, x, body) : x);
      const fresh = users.find((x) => x.id === id);
      if (id === 1 && typeof body.is_admin === 'boolean') { me = Object.assign({}, me, { is_admin: body.is_admin }); }
      return ok(fresh);
    }
    if (mUser && method === 'DELETE') {
      users = users.filter((x) => x.id !== Number(mUser[1]));
      return ok({ ok: true });
    }
    const mChat = /\/api\/admin\/chats\/(\d+)$/.exec(u);
    if (mChat && method === 'DELETE') {
      const id = Number(mChat[1]);
      const idx = chats.findIndex((x) => x.id === id);
      if (idx >= 0) chats.splice(idx, 1);
      return ok({ ok: true });
    }
    return ok({});
  };
  window.confirm = () => true;
  window.prompt = () => 'newpass1';
  window.localStorage.setItem('syndicate_token', 'testtoken');
  uiScripts.run(window);
  const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
  return { window, doc, calls, click, users: () => users, chats: () => chats };
}

(async () => {
  const res = [];
  const push = (name, ok) => res.push([name, !!ok]);

  // ---------------- администратор ----------------
  const env = makeEnv(true);
  const { window, doc, calls, click } = env;
  await wait(200);
  const btn = doc.querySelector('#btn-admin');
  const panel = doc.querySelector('#admin-panel');
  push('кнопка администрирования есть в шапке', !!btn);
  push('у администратора кнопка видна', !btn.classList.contains('hidden'));
  push('у администратора есть подпись и описание', !!btn.getAttribute('aria-label') && btn.getAttribute('aria-controls') === 'admin-panel');
  push('панель администрирования — диалог', panel.getAttribute('role') === 'dialog' && panel.getAttribute('aria-modal') === 'true'
    && panel.getAttribute('aria-labelledby') === 'admin-title');
  push('панель закрыта до нажатия', panel.classList.contains('hidden'));

  click(btn);
  await wait(150);
  push('панель открылась', !panel.classList.contains('hidden'));
  push('кнопка нажата — aria-expanded=true', btn.getAttribute('aria-expanded') === 'true');
  push('сводка загружена', doc.querySelector('#admin-overview').textContent.includes('пользователей: 2')
    && doc.querySelector('#admin-overview').textContent.includes('админов: 1')
    && doc.querySelector('#admin-overview').textContent.includes('сообщений: 22'));
  push('запрошены сводка, пользователи и чаты', calls.some((c) => c[0].endsWith('/api/admin/overview'))
    && calls.some((c) => c[0].endsWith('/api/admin/users') && c[1] === 'GET')
    && calls.some((c) => c[0].endsWith('/api/admin/chats') && c[1] === 'GET'));

  const rows = () => [...doc.querySelectorAll('#admin-users .admin-row')];
  push('в списке пользователей — все трое', rows().length === 3);
  const annaRow = rows().find((r) => r.textContent.includes('@anna'));
  push('у администратора метка «админ»', rows()[0].querySelector('.admin-tag').textContent === 'админ');
  push('у бота метка «бот»', rows()[2].textContent.includes('бот'));
  push('у обычного пользователя меток нет', !!annaRow && !annaRow.querySelector('.admin-tag'));
  push('в строке видны логин и счётчики', annaRow.textContent.includes('чатов: 3') && annaRow.textContent.includes('сообщений: 5'));

  // ---------------- дублирование из Telegram ----------------
  const tgRows = () => [...doc.querySelectorAll('#admin-tg-list .admin-row')];
  push('в панели есть раздел дублирования из Telegram', !!doc.querySelector('#admin-tg-section'));
  push('в разделе — поле канала и выбор тематического канала', !!doc.querySelector('#admin-tg-form input[name="source"]')
    && doc.querySelectorAll('#admin-tg-form select[name="channel_key"] option').length === 2);
  push('правила дублирования показаны с направлением', tgRows().length === 2
    && tgRows()[0].textContent.includes('@mash') && tgRows()[0].textContent.includes('Новости')
    && tgRows()[1].textContent.includes('@sportsru') && tgRows()[1].textContent.includes('Спорт'));
  push('ошибка последней проверки видна в строке', tgRows()[1].textContent.includes('канал не ответил'));
  const tgForm = doc.querySelector('#admin-tg-form');
  tgForm.querySelector('input[name="source"]').value = 't.me/test_channel';
  tgForm.querySelector('select[name="channel_key"]').value = 'sport';
  tgForm.dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
  await wait(200);
  push('новая ссылка уходит на сервер (POST /api/admin/tg-sources)', calls.some((c) => c[0].endsWith('/api/admin/tg-sources')
    && c[1] === 'POST' && c[2] && c[2].source === 't.me/test_channel' && c[2].channel_key === 'sport'));
  push('новое правило появилось в списке', tgRows().length === 3 && tgRows()[2].textContent.includes('@test_channel'));
  const delTgBtn = tgRows()[2].querySelector('button[data-act="deltg"]');
  click(delTgBtn);
  await wait(200);
  push('правило удаляется (DELETE /api/admin/tg-sources/…)', calls.some((c) => /\/api\/admin\/tg-sources\/\d+$/.test(c[0])
    && c[1] === 'DELETE') && tgRows().length === 2);
  const syncBtn = doc.querySelector('#admin-tg-sync');
  click(syncBtn);
  await wait(200);
  push('кнопка «проверить сейчас» запускает синхронизацию', calls.some((c) => c[0].endsWith('/api/admin/tg-sources/sync')
    && c[1] === 'POST'));

  // выдать права Анне
  const roleBtn = annaRow.querySelector('button[data-act="role"]');
  push('кнопка называется «сделать админом»', roleBtn.textContent === 'сделать админом');
  click(roleBtn);
  await wait(150);
  const patch = calls.find((c) => c[0].endsWith('/api/admin/users/2') && c[1] === 'PATCH' && c[2] && c[2].is_admin === true);
  push('выдача прав шлёт PATCH is_admin=true', !!patch);
  const annaRow2 = rows().find((r) => r.textContent.includes('@anna'));
  push('после выдачи у Анны метка «админ»', annaRow2.textContent.includes('админ'));
  push('кнопка стала «снять права»', annaRow2.querySelector('button[data-act="role"]').textContent === 'снять права');

  // сменить пароль
  window.prompt = () => 'newpass1';
  click(annaRow2.querySelector('button[data-act="pass"]'));
  await wait(80);
  push('смена пароля шлёт PATCH password', calls.some((c) => c[0].endsWith('/api/admin/users/2') && c[1] === 'PATCH'
    && c[2] && c[2].password === 'newpass1'));
  push('пароль короче 6 символов не отправляется', (() => {
    const before = calls.length;
    window.prompt = () => '123';
    click(rows().find((r) => r.textContent.includes('@anna')).querySelector('button[data-act="pass"]'));
    return calls.length === before;
  })());

  // создать пользователя
  const form = doc.querySelector('#admin-new-user');
  const field = (n) => form.querySelector(`[name="${n}"]`);
  field('username').value = 'clara';
  field('display_name').value = 'Клара';
  field('password').value = 'secret1';
  form.dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
  await wait(150);
  const post = calls.find((c) => c[0].endsWith('/api/admin/users') && c[1] === 'POST');
  push('создание шлёт POST с логином, именем и паролем', !!post && post[2].username === 'clara'
    && post[2].display_name === 'Клара' && post[2].password === 'secret1' && post[2].is_admin === false);
  push('новый пользователь появился в списке', rows().some((r) => r.textContent.includes('@clara') && r.textContent.includes('Клара')));
  push('форма создания очистилась после перезагрузки списка', doc.querySelector('#admin-new-user [name="username"]').value === '');

  // удалить пользователя
  const claraRow = rows().find((r) => r.textContent.includes('@clara'));
  click(claraRow.querySelector('button[data-act="del"]'));
  await wait(150);
  push('удаление шлёт DELETE /api/admin/users/{id}', calls.some((c) => c[0].endsWith('/api/admin/users/90') && c[1] === 'DELETE'));
  push('удалённый пропал из списка', !rows().some((r) => r.textContent.includes('@clara')));

  // чаты
  const chatRows = () => [...doc.querySelectorAll('#admin-chats .admin-row')];
  push('в списке чатов — все три', chatRows().length === 3);
  const bandRow = chatRows().find((r) => r.textContent.includes('Банда'));
  push('у чата виден тип и создатель', bandRow.textContent.includes('группа') && bandRow.textContent.includes('создатель: Аня'));
  push('у канала виден тип «канал»', chatRows().find((r) => r.textContent.includes('Новости')).textContent.includes('канал'));
  click(bandRow.querySelector('button[data-act="delchat"]'));
  await wait(150);
  push('удаление чата шлёт DELETE /api/admin/chats/{id}', calls.some((c) => c[0].endsWith('/api/admin/chats/12') && c[1] === 'DELETE'));
  push('удалённый чат пропал из списка', !chatRows().some((r) => r.textContent.includes('Банда')) && chatRows().length === 2);

  // закрытие: Escape и крестик
  doc.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  push('Escape закрывает панель', panel.classList.contains('hidden'));
  push('фокус вернулся на кнопку', doc.activeElement === btn);
  click(btn);
  await wait(100);
  doc.querySelector('#admin-close').dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
  push('крестик закрывает панель', panel.classList.contains('hidden'));

  // снятие прав с себя: кнопка администрирования исчезает
  click(btn);
  await wait(120);
  click(rows()[0].querySelector('button[data-act="role"]'));
  await wait(150);
  push('снятие прав с себя шлёт PATCH is_admin=false',
    calls.some((c) => c[0].endsWith('/api/admin/users/1') && c[1] === 'PATCH' && c[2] && c[2].is_admin === false));
  push('кнопка администрирования скрылась', btn.classList.contains('hidden'));
  push('панель закрылась', panel.classList.contains('hidden'));

  // ---------------- обычный пользователь ----------------
  const plain = makeEnv(false);
  await wait(200);
  push('у обычного пользователя кнопки администрирования не видно',
    plain.doc.querySelector('#btn-admin').classList.contains('hidden'));
  push('обычный пользователь не запрашивает админ-данные',
    !plain.calls.some((c) => c[0].includes('/api/admin/')));

  // ---------------- гость (без входа) ----------------
  const guest = makeEnv(false);
  guest.window.localStorage.removeItem('syndicate_token');
  await wait(150);
  push('до входа кнопка администрирования скрыта', guest.doc.querySelector('#btn-admin').classList.contains('hidden'));

  let failed = 0;
  for (const [name, good] of res) {
    console.log((good ? 'OK ' : 'FAIL ') + name);
    if (!good) failed++;
  }
  console.log(failed ? `\nПРОВАЛЕНО: ${failed}` : `\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ${res.length}`);
  process.exit(failed ? 1 : 0);
})();
