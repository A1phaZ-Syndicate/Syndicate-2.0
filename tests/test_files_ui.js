/* Проверка: сохранить фото и файл, переслать сообщение, отправить файл,
   выбрать участника в группе, найти человека без знания логина.
   node tests/test_files_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8')
  .replace(/<script src="\/static\/app\.js[^"]*"><\/script>/, '');
const appJs = fs.readFileSync(path.join(ROOT, 'static/app.js'), 'utf8');
const css = fs.readFileSync(path.join(ROOT, 'static/style.css'), 'utf8');

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ok = (d) => ({ ok: true, status: 200, json: async () => d });

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб Марли', avatar_color: '#7bc862', online: true, last_seen: 1 };
const carol = { id: 3, username: 'carol', display_name: 'Карол', avatar_color: '#65aadd', online: false, last_seen: 1 };
const dmitry = { id: 4, username: 'dmitry_p', display_name: 'Петров Дмитрий', avatar_color: '#a695e7', online: false, last_seen: 1 };

const PHOTO = { id: 'a'.repeat(32), url: '/api/media/' + 'a'.repeat(32), width: 10, height: 10, size: 2048, mime: 'image/jpeg', name: null, kind: 'image' };
const FILE = { id: 'b'.repeat(32), url: '/api/media/' + 'b'.repeat(32), width: 0, height: 0, size: 1234, mime: 'application/octet-stream', name: 'Договор.pdf', kind: 'file' };

const chatDirect = {
  id: 1, type: 'direct', title: 'Боб Марли', members: [me, bob], unread: 0, last_read_id: 3, created_at: 100,
  last_message: { id: 3, chat_id: 1, user_id: 1, text: '', created_at: 1765000000, author_name: 'Алиса',
    media: { ...FILE, size: 1234 } },
};
const chatGroup = {
  id: 2, type: 'group', title: 'Семья', members: [me, bob, carol], unread: 0, last_read_id: 0, created_at: 50,
  last_message: { id: 4, chat_id: 2, user_id: 2, text: 'всем привет', created_at: 1764900000, author_name: 'Боб Марли' },
};
const history = [
  { id: 1, chat_id: 1, user_id: 2, text: 'фото заката', created_at: 1764900000, author_name: 'Боб Марли', author_color: '#7bc862', media: PHOTO },
  { id: 2, chat_id: 1, user_id: 2, text: '', created_at: 1764900100, author_name: 'Боб Марли', author_color: '#7bc862', media: FILE },
  { id: 3, chat_id: 1, user_id: 1, text: 'это переслано', created_at: 1764900200, author_name: 'Алиса', author_color: '#e17076', forward_from: 'Аня' },
];
const allUsers = [bob, carol, dmitry];

function makeEnv(options = {}) {
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  const calls = [];
  const anchors = [];
  window.HTMLAnchorElement.prototype.click = function () { anchors.push({ href: this.href, download: this.download }); };
  window.URL.createObjectURL = () => 'blob:mock-url';
  window.URL.revokeObjectURL = () => {};
  window.SyndicateAndroid = options.bridge || undefined;
  if (options.bridge) { window.SyndicateAndroid = options.bridge; }
  const sent = [];
  window.fetch = (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    calls.push([u, method, opts.body || null, opts.headers || {}]);
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    // Копия на каждый запрос: иначе пересылка в одном тесте меняет общий объект чата
    // (last_message) и следующий тест получает чаты в другом порядке.
    if (u.endsWith('/api/chats')) return Promise.resolve(ok(JSON.parse(JSON.stringify([chatDirect, chatGroup]))));
    if (u.includes('/api/users')) {
      const q = decodeURIComponent((u.split('q=')[1] || '').split('&')[0] || '').trim().toLowerCase();
      const found = q ? allUsers.filter((p) => ((p.display_name + ' ' + p.username).toLowerCase().includes(q))) : allUsers;
      return Promise.resolve(ok(found));
    }
    if (u.includes('/api/chats/1/messages') && method === 'GET') return Promise.resolve(ok(history));
    if (u.includes('/api/chats/2/messages') && method === 'GET') return Promise.resolve(ok([]));
    if (/\/api\/chats\/\d+\/messages/.test(u) && method === 'GET') return Promise.resolve(ok([]));
    if (u.includes('/messages') && method === 'POST') {
      const body = JSON.parse(opts.body || '{}');
      return Promise.resolve(ok({ id: 90, chat_id: 1, user_id: 1, text: body.text || '', created_at: 1765100000, author_name: 'Алиса', author_color: '#e17076' }));
    }
    if (u.includes('/files') && method === 'POST') {
      const fileMsg = {
        id: 91, chat_id: 1, user_id: 1, text: decodeURIComponent((u.match(/text=([^&]*)/) || ['', ''])[1]).replace(/\+/g, ' '),
        created_at: 1765100100, author_name: 'Алиса', author_color: '#e17076',
        media: { id: 'c'.repeat(32), url: '/api/media/' + 'c'.repeat(32), width: 0, height: 0, size: 777, mime: 'application/pdf', name: 'Отчёт.pdf', kind: 'file' },
      };
      sent.push(fileMsg);
      return Promise.resolve(ok(fileMsg));
    }
    if (u.includes('/forward') && method === 'POST') {
      const body = JSON.parse(opts.body || '{}');
      const fwd = { id: 92, chat_id: Number(u.match(/chats\/(\d+)\/forward/)[1]), user_id: 1, text: 'это переслано', created_at: 1765100200, author_name: 'Алиса', author_color: '#e17076', forward_from: 'Аня', media: PHOTO };
      sent.push({ ...fwd, forward_of: body.message_id });
      return Promise.resolve(ok(fwd));
    }
    if (u.includes('/api/chats/group') && method === 'POST') {
      const body = JSON.parse(opts.body || '{}');
      const chat = { id: 77, type: 'group', title: body.title, members: [me, bob], unread: 0, last_read_id: 0, created_at: 1765100300, last_message: null };
      sent.push({ ...chat, member_ids: body.member_ids });
      return Promise.resolve(ok(chat));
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
  window.eval(appJs);
  const doc = window.document;
  const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
  const dblclick = (el) => el.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true }));
  return { window, doc, calls, anchors, sent, sockets, click, dblclick };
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

  // ---------- 1. основной экран: превью файла в списке чатов ----------
  {
    const env = makeEnv();
    const { doc, window, click, dblclick, calls, anchors, sent } = env;
    await wait(160);
    push('в списке чатов у файла подпись «Файл: Договор.pdf»',
      doc.querySelector('#chat-list').textContent.includes('Файл: Договор.pdf'));

    // открыть личный чат
    click(doc.querySelector('#chat-list .row'));
    await wait(200);
    push('в чате фото, файл и «переслано от»',
      !!doc.querySelector('#messages .photo img') &&
      !!doc.querySelector('#messages .file-card .file-name') &&
      doc.querySelector('#messages .file-name').textContent === 'Договор.pdf' &&
      doc.querySelector('#messages .forwarded').textContent === 'Переслано от Аня');
    push('у файла виден размер', doc.querySelector('#messages .file-size').textContent === '1,2 КБ');

    // ---------- 2. сохранить фото через лайтбокс ----------
    click(doc.querySelector('#messages .photo img'));
    await wait(60);
    push('лайтбокс открыт и в нём кнопки «Сохранить» и «Переслать»',
      !doc.querySelector('#lightbox').classList.contains('hidden') &&
      !doc.querySelector('#lightbox-actions').classList.contains('hidden') &&
      !!doc.querySelector('#lightbox-save') && !!doc.querySelector('#lightbox-forward'));
    click(doc.querySelector('#lightbox-save'));
    await wait(120);
    const mediaCall = calls.find((c) => c[0].includes('/api/media/') && c[0].includes('download=1'));
    push('«Сохранить» запрашивает фото с download=1 и токеном',
      !!mediaCall && mediaCall[0].includes('token=testtoken'));
    push('браузер получил файл с именем photo_….jpg',
      anchors.length === 1 && /^photo_\d{4}-\d{2}-\d{2}_\d{4}\.jpg$/.test(anchors[0].download));
    push('показана плашка «Сохранено: …»', doc.querySelector('#toast').textContent.startsWith('Сохранено:'));
    click(doc.querySelector('#lightbox-close'));
    await wait(40);

    // ---------- 3. переслать фото через лайтбокс ----------
    click(doc.querySelector('#messages .photo img'));
    await wait(40);
    click(doc.querySelector('#lightbox-forward'));
    await wait(160);
    push('«Переслать» из лайтбокса открывает окно выбора чата',
      doc.querySelector('#lightbox').classList.contains('hidden') &&
      !doc.querySelector('#forward-modal').classList.contains('hidden'));
    const fwdRows = doc.querySelectorAll('#forward-list .row');
    push('в окне пересылки — все чаты (личный и группа)', fwdRows.length === 2);
    click(fwdRows[1]); // группа «Семья»
    await wait(120);
    const fwdCall = sent.find((s) => s.forward_of);
    push('пересылка ушла в выбранный чат с id сообщения',
      !!fwdCall && fwdCall.chat_id === 2 && fwdCall.forward_of === 1);
    push('окно пересылки закрылось, показано «Переслано в «Семья»»',
      doc.querySelector('#forward-modal').classList.contains('hidden') &&
      doc.querySelector('#toast').textContent === 'Переслано в «Семья»');

    // ---------- 4. карточка файла: сохранить и переслать ----------
    const before = anchors.length;
    click(doc.querySelector('#messages .file-body'));
    await wait(120);
    const fileSaveCall = calls.find((c) => c[0].includes('/api/media/' + 'b'.repeat(32)) && c[0].includes('download=1'));
    push('клик по файлу скачивает его с download=1', !!fileSaveCall && anchors.length === before + 1);
    push('скачанный файл назван «Договор.pdf»', anchors[anchors.length - 1].download === 'Договор.pdf');
    click(doc.querySelector('#messages .file-fwd'));
    await wait(160);
    push('кнопка ↪ у файла открывает окно пересылки',
      !doc.querySelector('#forward-modal').classList.contains('hidden'));
    click(doc.querySelector('#forward-cancel'));
    await wait(40);

    // ---------- 5. меню действий по двойному клику ----------
    dblclick(doc.querySelector('#messages .msg[data-id="3"] .text'));
    await wait(60);
    push('двойной клик по тексту открывает меню действий', !doc.querySelector('#msg-actions').classList.contains('hidden'));
    push('у текста нет «Сохранить», но есть «Переслать» и «Копировать»',
      doc.querySelector('#msg-actions [data-act="save"]').classList.contains('hidden') &&
      !doc.querySelector('#msg-actions [data-act="forward"]').classList.contains('hidden') &&
      !doc.querySelector('#msg-actions [data-act="copy"]').classList.contains('hidden'));
    click(doc.querySelector('#msg-actions [data-act="forward"]'));
    await wait(160);
    push('«Переслать» из меню открывает окно выбора чата',
      !doc.querySelector('#forward-modal').classList.contains('hidden') &&
      doc.querySelector('#msg-actions').classList.contains('hidden'));
    click(doc.querySelector('#forward-cancel'));
    await wait(40);

    // ---------- 6. отправить файл ----------
    click(doc.querySelector('#composer-photo'));
    await wait(30);
    push('скрепка открывает меню «Фото / Файл»', !doc.querySelector('#attach-menu').classList.contains('hidden'));
    click(doc.querySelector('#attach-file'));
    await wait(30);
    push('после выбора «Файл» меню закрывается', doc.querySelector('#attach-menu').classList.contains('hidden'));
    const pdf = new window.File([new Uint8Array([1, 2, 3, 4])], 'Отчёт.pdf', { type: 'application/pdf' });
    Object.defineProperty(pdf, 'size', { value: 777 });
    fileInput(doc.querySelector('#composer-anyfile'), pdf);
    await wait(60);
    push('прикреплённый файл виден в превью: «Отчёт.pdf · 777 Б»',
      doc.querySelector('#composer-preview').textContent.includes('Отчёт.pdf · 777 Б'));
    doc.querySelector('#composer-input').value = 'вот отчёт';
    doc.querySelector('#composer-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
    await wait(160);
    const upCall = calls.find((c) => c[0].includes('/api/chats/1/files?') && c[1] === 'POST');
    const upQuery = upCall ? decodeURIComponent(upCall[0].replace(/\+/g, ' ')) : '';
    push('файл ушёл на /api/chats/1/files с именем и подписью',
      !!upCall && upQuery.includes('name=Отчёт.pdf') && upQuery.includes('text=вот отчёт'));
    push('тело запроса — сам файл (без base64)', upCall && upCall[2] === pdf);
    push('в чате появилась карточка отправленного файла',
      Array.from(doc.querySelectorAll('#messages .file-name')).some((el) => el.textContent === 'Отчёт.pdf'));
    push('превью композера очищено', doc.querySelector('#composer-preview').classList.contains('hidden'));

    // ---------- 7. группа: выбрать участника и создать ----------
    click(doc.querySelector('#btn-new-group'));
    await wait(120);
    push('окно группы открыто, люди загружены', !doc.querySelector('#modal').classList.contains('hidden') &&
      doc.querySelectorAll('#modal-people .row').length === 3);
    const first = doc.querySelector('#modal-people .row');
    const cb = first.querySelector('input[type="checkbox"]');
    push('у строки участника есть галочка-чекбокс', !!cb && cb.classList.contains('pick'));
    click(first);
    await wait(30);
    push('клик по строке отмечает участника', cb.checked === true && first.classList.contains('selected'));
    push('счётчик показывает «выбрано: 1»', doc.querySelector('#group-count').textContent.includes('выбрано: 1'));
    click(first);
    await wait(30);
    push('повторный клик снимает отметку', cb.checked === false && !first.classList.contains('selected'));
    click(first);
    doc.querySelector('#group-search').value = 'петров';
    doc.querySelector('#group-search').dispatchEvent(new window.Event('input', { bubbles: true }));
    await wait(30);
    push('поиск в окне группы фильтрует по имени',
      doc.querySelectorAll('#modal-people .row').length === 1 &&
      doc.querySelector('#modal-people .row').textContent.includes('Петров Дмитрий'));
    doc.querySelector('#group-search').value = '';
    doc.querySelector('#group-search').dispatchEvent(new window.Event('input', { bubbles: true }));
    doc.querySelector('#group-title').value = 'Новая группа';
    click(doc.querySelector('#modal-create'));
    await wait(160);
    const grpCall = sent.find((s) => s.member_ids);
    push('группа создаётся с отмеченным участником', !!grpCall && grpCall.title === 'Новая группа' &&
      Array.isArray(grpCall.member_ids) && grpCall.member_ids.length === 1 && grpCall.member_ids[0] === bob.id);
    push('после создания окно группы закрылось', doc.querySelector('#modal').classList.contains('hidden'));

    // ---------- 8. поиск людей: все участники без запроса ----------
    const peopleBefore = calls.filter((c) => c[0].includes('/api/users')).length;
    doc.querySelector('#search').value = '';
    doc.querySelector('#search').dispatchEvent(new window.Event('focus', { bubbles: false }));
    await wait(80);
    push('фокус на пустом поиске показывает всех зарегистрированных',
      !doc.querySelector('#people').classList.contains('hidden') &&
      doc.querySelectorAll('#people .row').length === allUsers.length);
    push('и пишет «Все участники: 3»', doc.querySelector('#people .people-note').textContent === 'Все участники: 3');
    doc.querySelector('#search').value = 'пет';
    doc.querySelector('#search').dispatchEvent(new window.Event('input', { bubbles: true }));
    await wait(320);
    push('поиск по части имени («пет») находит Петрова Дмитрия',
      doc.querySelectorAll('#people .row').length === 1 &&
      doc.querySelector('#people .row').textContent.includes('Петров Дмитрий'));
    push('и подписывает: «Нашли по запросу «пет»: 1»',
      doc.querySelector('#people .people-note').textContent === 'Нашли по запросу «пет»: 1');
    push('поиск ушёл на сервер с запросом', calls.slice(peopleBefore).some((c) => c[0].includes('/api/users?q=%D0%BF%D0%B5%D1%82')));
    doc.querySelector('#search').value = 'ззз';
    doc.querySelector('#search').dispatchEvent(new window.Event('input', { bubbles: true }));
    await wait(320);
    push('когда никого не нашли — подсказка, что искать по имени',
      doc.querySelector('#people').textContent.includes('Никого не нашли') &&
      doc.querySelector('#people').textContent.includes('по имени'));
  }

  // ---------- 9. Android: сохранить через мост ----------
  {
    const saved = [];
    const bridge = { notificationState: () => 'on', requestNotifications() {}, requestFcmToken() {}, saveFile(url, name) { saved.push([url, name]); } };
    const env = makeEnv({ bridge });
    const { doc, click } = env;
    await wait(160);
    click(doc.querySelector('#chat-list .row'));
    await wait(200);
    click(doc.querySelector('#messages .photo img'));
    await wait(40);
    click(doc.querySelector('#lightbox-save'));
    await wait(60);
    push('в приложении «Сохранить» уходит в системный загрузчик (мост saveFile)',
      saved.length === 1 && saved[0][0].includes('download=1') && /^photo_.*\.jpg$/.test(saved[0][1]));
    push('мост saveFile получает абсолютную ссылку, а не «/api/…»',
      saved.length === 1 && /^http:\/\/localhost:8000\/api\/media\//.test(saved[0][0]));
  }

  // ---------- 10. мост saveFile и DownloadListener есть в самом Android-приложении ----------
  {
    const java = fs.readFileSync(path.join(ROOT, 'android/app/src/main/java/ai/syntx/syndicate/MainActivity.java'), 'utf8');
    const manifest = fs.readFileSync(path.join(ROOT, 'android/app/src/main/AndroidManifest.xml'), 'utf8');
    res.push(['в MainActivity есть @JavascriptInterface saveFile(url, name)',
      /@JavascriptInterface\s+public void saveFile\(String url, String name\)/.test(java)]);
    res.push(['saveFile отдаёт файл системному загрузчику (DownloadManager.enqueue)',
      java.includes('DownloadManager') && java.includes('manager.enqueue(request)')]);
    res.push(['файл ложится в общие «Загрузки» (DIRECTORY_DOWNLOADS)',
      java.includes('Environment.DIRECTORY_DOWNLOADS') && java.includes('setDestinationInExternalPublicDir')]);
    res.push(['у WebView есть запасной DownloadListener', java.includes('setDownloadListener(')]);
    res.push(['имя из Content-Disposition с кириллицей разбирается (filename*=UTF-8)',
      java.includes('filename*=') && java.includes('URLDecoder.decode')]);
    res.push(['скачать можно только с нашего сервера', java.includes('isOurUrl')]);
    res.push(['повторное сохранение не падает: имя (1), (2)…', java.includes('uniquePublicName')]);
    res.push(['в манифесте разрешение на память только до Android 10',
      /android\.permission\.WRITE_EXTERNAL_STORAGE"[\s\S]{0,80}?maxSdkVersion="28"/.test(manifest)]);
  }

  // ---------- 11. стили: чекбокс участника не сжат общими стилями ввода ----------
  const pickCss = (/\.modal-people \.row input\[type="checkbox"\]\s*\{([^}]*)\}/s.exec(css) || [null, ''])[1];
  res.push(['в CSS у чекбокса участника сброшены padding/width (был 0×0)',
    /padding:\s*0\b/.test(pickCss) && /width:\s*20px/.test(pickCss)]);
  res.push(['в CSS есть подсветка выбранной строки', css.includes('.modal-people .row.selected')]);

  // ---------- 12. удаление сообщения и чата: у себя / у всех ----------
  {
    const env = makeEnv();
    const { doc, click, dblclick, calls, sockets } = env;
    await wait(160);
    const rows = () => Array.from(doc.querySelectorAll('#chat-list .row'));
    push('у каждой строки чата есть кнопка «⋯» для действий с чатом',
      doc.querySelectorAll('#chat-list .row-more').length === rows().length && rows().length === 2);

    // личный чат: «⋯» → меню, «у обоих» доступно
    click(rows()[0].querySelector('.row-more'));
    push('«⋯» у личного чата открывает меню удаления чата', !doc.querySelector('#chat-actions').classList.contains('hidden'));
    push('в личном чате есть «удалить у меня и у собеседника»',
      !doc.querySelector('#chat-actions [data-chat-act="delete-all"]').classList.contains('hidden') &&
      doc.querySelector('#chat-actions [data-chat-act="delete-all"]').textContent.includes('собеседника'));
    click(doc.querySelector('#chat-actions [data-chat-act="cancel"]'));
    push('«Отмена» закрывает меню чата', doc.querySelector('#chat-actions').classList.contains('hidden'));

    // группа: «у всех» только у создателя (в моке создатель не я)
    click(rows()[1].querySelector('.row-more'));
    push('в чужой группе «у всех» не предлагается, только «у себя»',
      doc.querySelector('#chat-actions [data-chat-act="delete-all"]').classList.contains('hidden') &&
      !doc.querySelector('#chat-actions [data-chat-act="delete-me"]').classList.contains('hidden'));
    click(doc.querySelector('#chat-actions [data-chat-act="cancel"]'));

    // удалить своё сообщение у всех
    click(rows()[0]);   // открыть личный чат
    await wait(200);
    dblclick(doc.querySelector('#messages .msg[data-uid="1"] .text'));
    push('в меню сообщения есть «Удалить»', !doc.querySelector('#msg-actions').classList.contains('hidden') &&
      !!doc.querySelector('#msg-actions [data-act="delete"]'));
    click(doc.querySelector('#msg-actions [data-act="delete"]'));
    push('«Удалить» открывает выбор: у себя или у всех',
      !doc.querySelector('#msg-delete').classList.contains('hidden') &&
      !doc.querySelector('#msg-delete [data-del="all"]').classList.contains('hidden') &&
      doc.querySelector('#msg-delete [data-del="all"]').textContent.includes('у обоих'));
    const before = calls.length;
    click(doc.querySelector('#msg-delete [data-del="all"]'));
    await wait(60);
    const delCall = calls.slice(before).find((c) => c[1] === 'DELETE');
    push('своё сообщение удаляется запросом DELETE …?scope=all',
      !!delCall && delCall[0] === '/api/chats/1/messages/3?scope=all');
    push('удалённое сообщение исчезает из ленты', !doc.querySelector('#messages .msg[data-id="3"]'));
    push('и показывает «удалено у всех»', doc.querySelector('#toast').textContent.includes('у всех'));

    // по сокету: сообщение удалено у всех — пропадает без запроса
    sockets[0].onmessage({ data: JSON.stringify({ type: 'message_deleted', chat_id: 1, message_id: 2, scope: 'all' }) });
    await wait(60);
    push('по сокету: удалённое у всех сообщение пропадает и без запроса', !doc.querySelector('#messages .msg[data-id="2"]'));

    // чужое сообщение: только «у себя»
    dblclick(doc.querySelector('#messages .msg[data-uid="2"] .text'));
    click(doc.querySelector('#msg-actions [data-act="delete"]'));
    push('у чужого сообщения «у всех» нет, только «у себя»',
      doc.querySelector('#msg-delete [data-del="all"]').classList.contains('hidden') &&
      !doc.querySelector('#msg-delete [data-del="me"]').classList.contains('hidden'));
    const before2 = calls.length;
    click(doc.querySelector('#msg-delete [data-del="me"]'));
    await wait(60);
    const delCall2 = calls.slice(before2).find((c) => c[1] === 'DELETE');
    push('чужое сообщение удаляется только у себя (?scope=me)',
      !!delCall2 && delCall2[0] === '/api/chats/1/messages/1?scope=me');
    push('и пропадает из ленты', !doc.querySelector('#messages .msg[data-id="1"]'));

    // удалить открытый чат у обоих
    click(rows()[0].querySelector('.row-more'));
    const before3 = calls.length;
    click(doc.querySelector('#chat-actions [data-chat-act="delete-all"]'));
    await wait(60);
    const chatDel = calls.slice(before3).find((c) => c[1] === 'DELETE');
    push('чат удаляется запросом DELETE /api/chats/1?scope=all', !!chatDel && chatDel[0] === '/api/chats/1?scope=all');
    push('удалённый чат пропадает из списка', doc.querySelectorAll('#chat-list .row').length === 1);
    push('открытый чат закрывается — панель пустая',
      doc.querySelector('#chat-pane').classList.contains('empty') && !!doc.querySelector('#empty-state'));

    // по сокету: чат удалён на другом устройстве
    sockets[0].onmessage({ data: JSON.stringify({ type: 'chat_deleted', chat_id: 2, scope: 'me' }) });
    await wait(30);
    push('по сокету: удалённый чат исчезает из списка', doc.querySelectorAll('#chat-list .row').length === 0);
  }

  // создателю группы доступно «удалить у всех»
  {
    chatGroup.created_by = me.id;
    const env = makeEnv();
    await wait(160);
    const groupRow = env.doc.querySelectorAll('#chat-list .row')[1];
    env.click(groupRow.querySelector('.row-more'));
    push('создателю группы доступно «удалить у всех»',
      !env.doc.querySelector('#chat-actions [data-chat-act="delete-all"]').classList.contains('hidden'));
    delete chatGroup.created_by;
  }

  const failed = res.filter((r) => !r[1]);
  res.forEach((r) => console.log((r[1] ? '✓ ' : '✗ ') + r[0]));
  console.log(failed.length ? `\nПРОВАЛЕНО: ${failed.length}` : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed.length ? 1 : 0);
})();
