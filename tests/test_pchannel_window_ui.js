/* 6.52: окно «Мой канал» — аватар канала от владельца, ссылка-приглашение и режим «только чтение» для подписчика.
   Проверка интерфейса без браузера (jsdom). Запуск: node tests/test_pchannel_window_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ok = (d) => ({ ok: true, status: 200, json: async () => d });

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const owner = { id: 7, username: 'boris', display_name: 'Борис', avatar_color: '#527da3', online: false, last_seen: 1 };

const chanMine = {
  id: 20, type: 'group', is_channel: true, is_official_channel: false, is_personal_channel: true,
  channel_owner_id: 1, channel_sources: 2, title: 'Мой футбол', channel_about: 'Футбол и хоккей',
  members: [me], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 1, my_role: 'admin', avatar: null, last_message: null, created_at: 1764000000,
};
const chanOther = {
  id: 30, type: 'group', is_channel: true, is_official_channel: false, is_personal_channel: true,
  channel_owner_id: 7, channel_sources: 1, title: 'Чужой канал про кино', channel_about: 'Кино и сериалы',
  members: [me, owner], unread: 0, last_read_id: 0, pinned: false, muted: false,
  created_by: 7, my_role: 'member', avatar: '/api/group-avatar/30?v=1', last_message: null, created_at: 1764000000,
};

function makeEnv(kind) {
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  const calls = [];
  const state = {
    chats: kind === 'owner' ? [JSON.parse(JSON.stringify(chanMine))] : [JSON.parse(JSON.stringify(chanOther))],
    invite: kind === 'owner' ? null : null,
    invites: 0,
  };
  const sources = { 20: [{ id: 101, source: 'sportsru', url: 'https://t.me/sportsru', enabled: true, last_check: 1767000000, last_error: null },
                         { id: 102, source: 'rian_ru', url: 'https://t.me/rian_ru', enabled: true, last_check: 0, last_error: null }] };
  window.confirm = () => true;
  window.prompt = (text, value) => { calls.push(['prompt', text || '', value || null]); return null; };
  window.fetch = (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push([u, method, opts.body || null]);
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    if (u.endsWith('/api/channels') && method === 'GET') {
      const list = [];
      if (kind === 'owner') {
        list.push({ id: 20, title: 'Мой футбол', about: 'Футбол и хоккей', joined: true, muted: false, subscribers: 1,
          avatar: null, last_message: null, official: false, personal: true, mine: true, owner_id: 1, can_edit: true, sources: 2 });
      }
      return Promise.resolve(ok(list));
    }
    if (u.match(/\/api\/channels\/personal\/(\d+)\/sources$/) && method === 'GET') {
      const id = Number(u.match(/personal\/(\d+)/)[1]);
      return Promise.resolve(ok({ chat_id: id, sources: JSON.parse(JSON.stringify(sources[id] || [])), limit: 20 }));
    }
    if (u.match(/\/api\/chats\/(\d+)\/invite$/) && method === 'GET') {
      return Promise.resolve(ok({ code: state.invite }));
    }
    if (u.match(/\/api\/chats\/(\d+)\/invite$/) && method === 'POST') {
      state.invite = 'pch-code-1';
      state.invites += 1;
      return Promise.resolve(ok({ code: state.invite, invite: '/?invite=' + state.invite }));
    }
    if (u.match(/\/api\/chats\/(\d+)\/invite$/) && method === 'DELETE') {
      state.invite = null;
      return Promise.resolve(ok({ ok: true }));
    }
    if (u.match(/\/api\/chats\/(\d+)\/avatar$/) && method === 'POST') {
      const id = Number(u.match(/chats\/(\d+)/)[1]);
      const chat = state.chats.find((c) => c.id === id);
      if (chat) chat.avatar = `/api/group-avatar/${id}?v=2`;
      return Promise.resolve(ok({ ok: true, avatar: `/api/group-avatar/${id}?v=2` }));
    }
    if (u.match(/\/api\/chats\/(\d+)\/leave$/) && method === 'POST') {
      return Promise.resolve(ok({ ok: true, gone: false }));
    }
    if (u.endsWith('/api/chats') && method === 'GET') return Promise.resolve(ok(JSON.parse(JSON.stringify(state.chats))));
    if (/\/api\/chats\/\d+\/messages/.test(u) && method === 'GET') return Promise.resolve(ok([]));
    if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
    return Promise.resolve(ok({}));
  };
  window.WebSocket = class {
    constructor(url) { this.url = url; this.readyState = 1; }
    send() {}
    close() { this.readyState = 3; }
  };
  window.localStorage.setItem('syndicate_token', 'testtoken');
  uiScripts.run(window);
  const doc = window.document;
  const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
  const fire = (el, type) => el.dispatchEvent(new window.Event(type, { bubbles: true, cancelable: true }));
  return { window, doc, calls, click, fire, state };
}

const res = [];
const push = (name, good) => res.push([name, !!good]);
process.on('unhandledRejection', (err) => {
  console.log('\nОШИБКА ВЫПОЛНЕНИЯ:', err && err.stack ? err.stack.split('\n').slice(0, 3).join(' | ') : err);
  res.forEach((r) => console.log((r[1] ? 'OK ' : 'FAIL ') + r[0]));
  process.exit(1);
});

(async () => {
  /* ---------------- 1. владелец: окошко, аватар, ссылка ---------------- */
  const env = makeEnv('owner');
  const { doc, window, click, fire, calls } = env;
  await wait(180);

  const row = [...doc.querySelectorAll('#chat-list .row')].find((r) => r.textContent.includes('Мой футбол'));
  push('личный канал есть в списке чатов', !!row);
  click(row);
  await wait(150);
  click(doc.querySelector('#btn-group-manage'));
  await wait(160);

  const modal = doc.querySelector('#pchannel-modal');
  push('окно «Мой канал» открылось', !modal.classList.contains('hidden'));
  push('заголовок окна — «Мой канал»', doc.querySelector('#pchannel-heading').textContent === 'Мой канал');
  push('в шапке окна — название канала', doc.querySelector('#pchannel-head-title').textContent === 'Мой футбол');
  push('в шапке окна — «мой канал · 2 источника»',
    doc.querySelector('#pchannel-head-sub').textContent === 'мой канал · 2 источника');
  push('аватар в шапке окна — кнопка владельца (доступна)',
    !doc.querySelector('#pchannel-avatar').disabled && !!doc.querySelector('#pchannel-avatar-slot .avatar'));
  push('форма названия видна владельцу', !doc.querySelector('#pchannel-about-block').classList.contains('hidden'));
  push('блок источников виден владельцу', !doc.querySelector('#pchannel-sources-block').classList.contains('hidden'));
  push('карточка «только чтение» владельцу скрыта', doc.querySelector('#pchannel-readonly').classList.contains('hidden'));
  push('у владельца есть «Удалить канал», но нет «Отписаться»',
    !doc.querySelector('#pchannel-delete').classList.contains('hidden')
    && doc.querySelector('#pchannel-leave').classList.contains('hidden'));

  // ---- ссылка-приглашение ----
  push('блок ссылки-приглашения виден владельцу', !doc.querySelector('#pchannel-invite-block').classList.contains('hidden'));
  push('пока ссылки нет — кнопка «Создать ссылку-приглашение»',
    !!doc.querySelector('#pchannel-invite-create')
    && doc.querySelector('#pchannel-invite-create').textContent.includes('Создать ссылку-приглашение'));
  click(doc.querySelector('#pchannel-invite-create'));
  await wait(150);
  push('создание ссылки шлёт POST /api/chats/20/invite',
    calls.some((c) => c[1] === 'POST' && c[0].endsWith('/api/chats/20/invite')));
  const linkInput = doc.querySelector('#pchannel-invite-link');
  push('ссылка показана в поле и ведёт на ?invite=…',
    !!linkInput && linkInput.value === 'http://localhost:8000/?invite=pch-code-1' && linkInput.readOnly);
  push('рядом — кнопка «Копировать» и «Отозвать ссылку»',
    !!doc.querySelector('#pchannel-invite-copy') && !!doc.querySelector('#pchannel-invite-revoke'));

  click(doc.querySelector('#pchannel-invite-copy'));
  await wait(120);
  const prompted = calls.find((c) => c[0] === 'prompt' && (c[2] || '').includes('?invite=pch-code-1'));
  push('без буфера обмена ссылка показывается в окне (prompt)', !!prompted);

  click(doc.querySelector('#pchannel-invite-revoke'));
  await wait(150);
  push('отзыв ссылки шлёт DELETE /api/chats/20/invite',
    calls.some((c) => c[1] === 'DELETE' && c[0].endsWith('/api/chats/20/invite')));
  push('после отзыва — снова кнопка «Создать ссылку-приглашение»', !!doc.querySelector('#pchannel-invite-create'));

  // ---- аватар канала ----
  const avatarInput = doc.querySelector('input[data-pchannel-avatar="1"]');
  push('у окна есть скрытый файловый input для аватара', !!avatarInput && avatarInput.type === 'file');
  let opened = 0;
  avatarInput.addEventListener('click', (e) => { opened += 1; e.preventDefault(); });
  click(doc.querySelector('#pchannel-avatar'));
  push('клик по аватару открывает выбор файла', opened === 1);

  // подменяем картинку/канвас: в jsdom их нет, а нам нужно дойти до POST /api/chats/20/avatar
  window.URL.createObjectURL = () => 'blob:avatar';
  window.URL.revokeObjectURL = () => {};
  window.Image = class {
    set src(_v) { this.naturalWidth = 256; this.naturalHeight = 256; setTimeout(() => this.onload && this.onload(), 0); }
  };
  window.HTMLCanvasElement.prototype.getContext = () => ({ drawImage() {} });
  window.HTMLCanvasElement.prototype.toDataURL = () => 'data:image/jpeg;base64,AAAA';
  Object.defineProperty(avatarInput, 'files', {
    configurable: true,
    value: [new window.File(['png'], 'avatar.png', { type: 'image/png' })],
  });
  fire(avatarInput, 'change');
  await wait(200);
  const posted = calls.find((c) => c[1] === 'POST' && c[0].endsWith('/api/chats/20/avatar'));
  push('выбор файла шлёт POST /api/chats/20/avatar с картинкой',
    !!posted && typeof posted[2] === 'string' && posted[2].includes('data:image/jpeg;base64'));
  push('аватар в шапке окна обновился',
    (doc.querySelector('#pchannel-avatar-slot .avatar').getAttribute('style') || '').includes('/api/group-avatar/20?v=2'));

  click(doc.querySelector('#pchannel-close'));
  push('окно закрывается', doc.querySelector('#pchannel-modal').classList.contains('hidden'));

  /* ---------------- 2. подписчик по ссылке: только чтение + «Отписаться» ---------------- */
  const env2 = makeEnv('sub');
  const d2 = env2.doc;
  const w2 = env2.window;
  await wait(180);

  const otherRow = [...d2.querySelectorAll('#chat-list .row')].find((r) => r.textContent.includes('Чужой канал про кино'));
  push('канал, на который я подписан по ссылке, есть в списке чатов', !!otherRow);
  env2.click(otherRow);
  await wait(150);
  push('подзаголовок чужого канала — «канал · 2 подписчика»',
    d2.querySelector('#chat-subtitle').textContent === 'канал · 2 подписчика');
  push('у подписчика есть «⋯» — карточка канала', !d2.querySelector('#btn-group-manage').classList.contains('hidden'));
  push('подписчику канал только для чтения (композера нет)', d2.querySelector('.composer').classList.contains('hidden'));
  env2.click(d2.querySelector('#btn-group-manage'));
  await wait(160);

  push('окно подписчика открылось', !d2.querySelector('#pchannel-modal').classList.contains('hidden'));
  push('заголовок окна подписчика — «Канал»', d2.querySelector('#pchannel-heading').textContent === 'Канал');
  push('в шапке — «канал · 2 подписчика»', d2.querySelector('#pchannel-head-sub').textContent === 'канал · 2 подписчика');
  push('подписчику не показаны форма названия, ссылка и источники',
    d2.querySelector('#pchannel-about-block').classList.contains('hidden')
    && d2.querySelector('#pchannel-invite-block').classList.contains('hidden')
    && d2.querySelector('#pchannel-sources-block').classList.contains('hidden'));
  push('подписчику показана карточка «О канале» с описанием и подписчиками',
    !d2.querySelector('#pchannel-readonly').classList.contains('hidden')
    && d2.querySelector('#pchannel-readonly-text').textContent.includes('Кино и сериалы')
    && d2.querySelector('#pchannel-readonly-text').textContent.includes('2 подписчика'));
  push('аватар подписчику не поменять (кнопка заблокирована)', d2.querySelector('#pchannel-avatar').disabled);
  push('у подписчика есть «Отписаться», но нет «Удалить канал» и «Проверить сейчас»',
    !d2.querySelector('#pchannel-leave').classList.contains('hidden')
    && d2.querySelector('#pchannel-delete').classList.contains('hidden')
    && d2.querySelector('#pchannel-refresh').classList.contains('hidden')
    && d2.querySelector('#pchannel-invite-block').classList.contains('hidden'));

  env2.click(d2.querySelector('#pchannel-leave'));
  await wait(160);
  push('«Отписаться» шлёт POST /api/chats/30/leave',
    env2.calls.some((c) => c[1] === 'POST' && c[0].endsWith('/api/chats/30/leave')));
  push('после отписки окно закрылось', d2.querySelector('#pchannel-modal').classList.contains('hidden'));

  /* ---------------- 3. подписчик не может поменять аватар даже по кнопке ---------------- */
  const env3 = makeEnv('sub');
  await wait(120);
  const row3 = [...env3.doc.querySelectorAll('#chat-list .row')].find((r) => r.textContent.includes('Чужой'));
  env3.click(row3);
  await wait(120);
  env3.click(env3.doc.querySelector('#btn-group-manage'));
  await wait(120);
  const before = env3.calls.length;
  env3.click(env3.doc.querySelector('#pchannel-avatar'));
  await wait(80);
  push('клик по чужому аватару не шлёт загрузку',
    !env3.calls.slice(before).some((c) => c[0].endsWith('/avatar')));

  const failed = res.filter(([, good]) => !good);
  for (const [name, good] of res) console.log((good ? 'OK ' : 'FAIL ') + name);
  console.log('\n' + (failed.length ? 'ПРОВАЛЕНО: ' + failed.length : 'ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length));
  process.exit(failed.length ? 1 : 0);
})();
