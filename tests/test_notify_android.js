/* Проверка: строка уведомлений в Android-приложении показывает правду
   (включены / можно включить / выключены в настройках телефона), нажатие на неё
   всегда что-то делает (в т.ч. при «включены» — проверочное уведомление),
   а сокет просыпается по касанию, даже если событие видимости не пришло.
   node tests/test_notify_android.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();
const appJs = uiScripts.scripts();  // модули static/js/*.js, затем app.js — как в index.html

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ok = (d) => ({ ok: true, status: 200, json: async () => d });

function makeDom(bridge, server) {
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  const sockets = [];
  const calls = [];
  window.WebSocket = class {
    constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); }
    send(data) { this.sent.push(data); }
    close() { this.readyState = 3; }
  };
  window.SyndicateAndroid = bridge;
  window.fetch = (url, opts = {}) => {
    const u = String(url);
    calls.push([u, opts.method || 'GET']);
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    if (u.endsWith('/api/chats')) return Promise.resolve(ok([]));
    if (u.endsWith('/api/fcm/status')) return Promise.resolve(ok(server));
    if (u.endsWith('/api/fcm/test')) return Promise.resolve(ok({ ok: true, sent: 1, enabled: true, my_devices: 1 }));
    return Promise.resolve(ok({ ok: true }));
  };
  window.localStorage.setItem('syndicate_token', 'testtoken');
  uiScripts.run(window);
  return { window, doc: window.document, sockets, calls };
}

const click = (win, el) => el.dispatchEvent(new win.MouseEvent('click', { bubbles: true }));

(async () => {
  const res = [];
  const base = { requestFcmToken() {}, requestNotifications() {} };

  // 1. Телефон запретил уведомления, а на сервере висит старый FCM-токен:
  //    строка НЕ должна говорить «включены».
  {
    const { window, doc } = makeDom({ ...base, notificationState: () => 'denied' }, { enabled: true, my_devices: 3 });
    await wait(120);
    const bar = doc.querySelector('#btn-notify');
    res.push(['запрещено в телефоне → строка не «включены»', !bar.classList.contains('on')]);
    res.push(['и написано, что выключены в настройках телефона',
      doc.querySelector('#notify-text').textContent.includes('выключены в настройках телефона')]);
    window.__syndicateNotifyChanged && window.__syndicateNotifyChanged();
    await wait(60);
    res.push(['после перепроверки — всё ещё не «включены»', !doc.querySelector('#btn-notify').classList.contains('on')]);
  }

  // 2. Старый APK (умеет только да/нет): «нет» — тоже не «включены».
  {
    const { doc } = makeDom({ ...base, notificationsEnabled: () => false }, { enabled: true, my_devices: 3 });
    await wait(120);
    res.push(['старый APK, нет разрешения → не «включены»', !doc.querySelector('#btn-notify').classList.contains('on')]);
    res.push(['и сказано «выключены в настройках телефона»',
      doc.querySelector('#notify-text').textContent.includes('выключены в настройках телефона')]);
  }

  // 3. Канал «Сообщения» выключен в настройках приложения.
  {
    const { doc } = makeDom({ ...base, notificationState: () => 'channel' }, { enabled: true, my_devices: 1 });
    await wait(120);
    res.push(['канал выключен → не «включены»', !doc.querySelector('#btn-notify').classList.contains('on')]);
  }

  // 4. Разрешение есть и телефон привязан — действительно «включены».
  {
    const { doc } = makeDom({ ...base, notificationState: () => 'on' }, { enabled: true, my_devices: 1 });
    await wait(120);
    res.push(['разрешено и привязано → «Уведомления включены»',
      doc.querySelector('#btn-notify').classList.contains('on') &&
      doc.querySelector('#notify-text').textContent === 'Уведомления включены']);
  }

  // 5. Разрешение есть, но токен на сервере не привязан — «Включить уведомления».
  {
    const { doc } = makeDom({ ...base, notificationState: () => 'on' }, { enabled: true, my_devices: 0 });
    await wait(120);
    res.push(['разрешено, но не привязано → «Включить уведомления»',
      !doc.querySelector('#btn-notify').classList.contains('on') &&
      doc.querySelector('#notify-text').textContent === 'Включить уведомления']);
  }

  // 6. Разрешение ещё не спрашивали — то же «Включить уведомления».
  {
    const { doc } = makeDom({ ...base, notificationState: () => 'off' }, { enabled: true, my_devices: 0 });
    await wait(120);
    res.push(['ещё не спрашивали → «Включить уведомления»',
      doc.querySelector('#notify-text').textContent === 'Включить уведомления']);
  }

  // 7. Касание после паузы поднимает сокет, даже если visibilitychange не пришёл.
  {
    const { window, doc, sockets } = makeDom({ ...base, notificationState: () => 'on' }, { enabled: true, my_devices: 1 });
    await wait(120);
    const before = sockets.length;
    window.__syndicatePaused(); // как onPause() в приложении
    await wait(20);
    doc.dispatchEvent(new window.Event('pointerdown', { bubbles: true }));
    await wait(60);
    res.push(['после паузы первое касание переподключает сокет', sockets.length > before]);
  }

  // 8. Нажатие при «включены» — не мёртвая кнопка: шлёт проверочное уведомление.
  {
    const { window, doc, calls } = makeDom({ ...base, notificationState: () => 'on' }, { enabled: true, my_devices: 1 });
    await wait(120);
    click(window, doc.querySelector('#btn-notify'));
    await wait(150);
    res.push(['нажатие при «включены» показывает «Проверяем…»',
      doc.querySelector('#notify-text').textContent === 'Проверяем…' ||
      doc.querySelector('#notify-text').textContent.includes('проверочное')]);
    await wait(1400);
    res.push(['ушёл запрос проверочного уведомления на сервер',
      calls.some((c) => c[0].endsWith('/api/fcm/test') && c[1] === 'POST')]);
    res.push(['и показан результат: «Проверочное уведомление отправлено»',
      doc.querySelector('#notify-text').textContent === 'Проверочное уведомление отправлено']);
  }

  // 9. Старый APK без requestFcmToken/requestNotifications: нажатие честно говорит обновить.
  {
    const { window, doc } = makeDom({ notificationsEnabled: () => false }, { enabled: true, my_devices: 1 });
    await wait(120);
    click(window, doc.querySelector('#btn-notify'));
    await wait(80);
    res.push(['APK без моста → «Обновите приложение «Синдикат»»',
      doc.querySelector('#notify-text').textContent.includes('Обновите приложение')]);
  }

  // 10. Есть только requestFcmToken (старый APK): нажатие при «включить» просит токен.
  {
    let asked = 0;
    const bridge = { notificationsEnabled: () => true, requestFcmToken: () => { asked += 1; } };
    const { window, doc } = makeDom(bridge, { enabled: true, my_devices: 0 });
    await wait(120);
    const before = asked;
    click(window, doc.querySelector('#btn-notify'));
    await wait(80);
    res.push(['нажатие «Включить уведомления» просит FCM-токен у приложения', asked > before]);
  }

  // 11. APK 1.6: в оболочке есть мост setBadge и он вызывается из веба (счётчик на иконке).
  {
    const main = fs.readFileSync(path.join(ROOT, 'android/app/src/main/java/ai/syntx/syndicate/MainActivity.java'), 'utf8');
    const notif = fs.readFileSync(path.join(ROOT, 'android/app/src/main/java/ai/syntx/syndicate/Notifications.java'), 'utf8');
    res.push(['в APK есть мост SyndicateAndroid.setBadge(int)', /@JavascriptInterface\s+public void setBadge\(int/.test(main)]);
    res.push(['setBadge рисует число на иконке (setNumber)', notif.includes('setNumber(n)') && notif.includes('setShowBadge(true)')]);
    let got = null;
    const { window } = makeDom({ setBadge: (n) => { got = n; } }, { enabled: true, my_devices: 1 });
    await wait(400);
    res.push(['веб вызывает SyndicateAndroid.setBadge при старте', got === 0]);
    const g = window.SynModules && window.SynModules.find((m) => m.name === 'badge');
    res.push(['модуль badge установлен', !!g]);
  }

  const failed = res.filter((r) => !r[1]);
  res.forEach((r) => console.log((r[1] ? '✓ ' : '✗ ') + r[0]));
  console.log(failed.length ? `\nПРОВАЛЕНО: ${failed.length}` : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed.length ? 1 : 0);
})();
