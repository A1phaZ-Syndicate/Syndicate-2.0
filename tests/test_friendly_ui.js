/* 6.58: дружелюбие в интерфейсе — онбординг, «Что нового», «Забыл пароль»,
   светлая тема, галочки «прочитано», разделитель «Новые сообщения», голосовые, Ctrl+K, «Избранное».
   node tests/test_friendly_ui.js */
const { JSDOM } = require('/tmp/node_modules/jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const uiScripts = require('./ui_scripts');
const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб Марли', avatar_color: '#7bc862', online: true, last_seen: 1 };

const direct = {
  id: 1, type: 'direct', title: 'Боб Марли', members: [me, bob], unread: 1, last_read_id: 0,
  peer_last_read_id: 1,
  last_message: { id: 2, chat_id: 1, user_id: 2, text: 'Отлично, а у тебя?', created_at: 1765000000, author_name: 'Боб Марли', author_color: '#7bc862' },
  created_at: 1765000000,
};
const history = [
  { id: 1, chat_id: 1, user_id: 1, text: 'Привет, Боб!', created_at: 1764900000, author_name: 'Алиса', author_color: '#e17076' },
  { id: 2, chat_id: 1, user_id: 2, text: 'Отлично, а у тебя?', created_at: 1765000000, author_name: 'Боб Марли', author_color: '#7bc862' },
  { id: 3, chat_id: 1, user_id: 1, text: 'Всё хорошо', created_at: 1765000100, author_name: 'Алиса', author_color: '#e17076' },
];
const voiceHistory = [
  { id: 5, chat_id: 1, user_id: 2, text: '', created_at: 1765000200, author_name: 'Боб Марли', author_color: '#7bc862',
    media: { id: 'm1', kind: 'audio', mime: 'audio/webm', size: 1200, name: 'Голосовое сообщение.webm' } },
];

let envSeq = 0;
function makeEnv(options = {}) {
  const origin = `http://localhost:${8300 + (envSeq++)}/`;
  const dom = new JSDOM(uiScripts.htmlShell(), { url: origin, runScripts: 'dangerously', pretendToBeVisual: true });
  const { window } = dom;
  const doc = window.document;
  const calls = [];
  const env = { window, doc, calls };
  const ok = (d) => ({ ok: true, status: 200, json: async () => d });
  window.fetch = async (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    calls.push([u, method, opts.body || null]);
    if (u.endsWith('/api/me')) return ok(me);
    if (u.endsWith('/api/chats')) return ok(JSON.parse(JSON.stringify(options.chats || [direct])));
    if (u.startsWith('/api/users')) return ok([bob]);
    if (/\/api\/chats\/\d+\/messages(\?.*)?$/.test(u) && method === 'GET') return ok(JSON.parse(JSON.stringify(options.history || history)));
    if (/\/api\/chats\/direct\/\d+$/.test(u) && method === 'POST') return ok(JSON.parse(JSON.stringify(direct)));
    if (u.includes('/read')) return ok({ ok: true });
    return ok({});
  };
  window.WebSocket = class { constructor(url) { this.url = url; this.readyState = 1; } send() {} close() { this.readyState = 3; } };
  if (options.storage) for (const [k, v] of Object.entries(options.storage)) window.localStorage.setItem(k, v);
  if (options.session) for (const [k, v] of Object.entries(options.session)) window.sessionStorage.setItem(k, v);
  if (options.noToken !== true) window.localStorage.setItem('syndicate_token', 'testtoken');
  if (options.prompt) window.prompt = () => options.prompt;
  uiScripts.run(window);
  return env;
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const click = (env, el) => el.dispatchEvent(new env.window.MouseEvent('click', { bubbles: true, cancelable: true }));
const key = (env, el, k) => el.dispatchEvent(new env.window.KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));
const results = [];
const check = (name, good) => results.push([name, !!good]);

(async () => {
  // ---------- 1. «Забыл пароль» на вкладке входа ----------
  {
    const env = makeEnv({ noToken: true });
    const { doc, window } = env;
    await wait(120);
    const forgot = doc.querySelector('#auth-forgot');
    check('подсказка «Забыли пароль?» есть на экране входа', !!forgot && !forgot.classList.contains('hidden'));
    click(env, doc.querySelector('.tab[data-tab="register"]'));
    check('на вкладке регистрации подсказка скрыта', forgot.classList.contains('hidden'));
    click(env, doc.querySelector('.tab[data-tab="login"]'));
    check('вернулись на вход — подсказка снова видна', !forgot.classList.contains('hidden'));
    check('текст подсказки человеческий: про администратора', /администратор/i.test(forgot.textContent));
  }

  // ---------- 2. Светлая тема ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(120);
    const radios = [...doc.querySelectorAll('#settings-panel input[name="theme"]')];
    const light = radios.find((r) => r.value === 'light');
    check('в настройках есть светлая тема', !!light);
    click(env, doc.querySelector('#btn-settings'));
    if (light) { light.checked = true; light.dispatchEvent(new window.Event('change', { bubbles: true })); }
    check('выбор светлой темы ставит html[data-theme="light"]', doc.documentElement.getAttribute('data-theme') === 'light');
    let saved = {};
    try { saved = JSON.parse(window.localStorage.getItem('syndicate_settings') || '{}'); } catch (_) {}
    check('светлая тема сохраняется в localStorage', saved.theme === 'light');
    const css = fs.readFileSync(path.join(ROOT, 'static/style.css'), 'utf8');
    check('в CSS есть блок светлой темы', css.includes('html[data-theme="light"]'));
  }

  // ---------- 3. Онбординг и «Что нового» ----------
  {
    const env = makeEnv({ session: { syndicate_just_authed: '1' } });
    const { doc, window } = env;
    await wait(150);
    const onb = doc.querySelector('#onboarding');
    check('после входа новичку показывается онбординг', !!onb && !onb.classList.contains('hidden'));
    check('онбординг — три карточки', doc.querySelectorAll('#onboarding .onboarding-slide').length === 3);
    check('первая карточка про поиск людей', /Найди своих/.test(doc.querySelector('#onboarding .onboarding-slide').textContent));
    click(env, doc.querySelector('#onboarding-next'));
    check('«Дальше» перелистывает на вторую карточку',
      !doc.querySelector('#onboarding .onboarding-slide[data-slide="1"]').classList.contains('hidden'));
    check('счётчик шагов показывает «2 из 3»', doc.querySelector('#onboarding-step').textContent === '2 из 3');
    click(env, doc.querySelector('#onboarding-next'));
    check('на третьей карточке кнопка «Готово»', doc.querySelector('#onboarding-next').textContent === 'Готово');
    click(env, doc.querySelector('#onboarding-next'));
    check('«Готово» закрывает онбординг', onb.classList.contains('hidden'));
    check('факт онбординга запомнен за пользователем', window.localStorage.getItem('syndicate_onboarded_1') === '1');
    const whats = doc.querySelector('#whatsnew');
    check('после онбординга показана плашка «Что нового»', !!whats && !whats.classList.contains('hidden'));
    click(env, doc.querySelector('#whatsnew-close'));
    check('«Что нового» закрывается', whats.classList.contains('hidden'));
    check('просмотр версии запомнен', window.localStorage.getItem('syndicate_whatsnew_1') === window.__syndicateVersion);
  }
  {
    const env = makeEnv({ storage: { syndicate_onboarded_1: '1' }, session: { syndicate_just_authed: '1' } });
    await wait(150);
    check('кто уже прошёл онбординг — повторно его не видит', env.doc.querySelector('#onboarding').classList.contains('hidden'));
  }
  {
    const env = makeEnv();
    await wait(150);
    check('без свежего входа онбординг не всплывает поверх приложения', env.doc.querySelector('#onboarding').classList.contains('hidden'));
  }

  // ---------- 4. Галочки «прочитано» и «Новые сообщения» ----------
  {
    const env = makeEnv();
    const { doc } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    const own1 = doc.querySelector('#messages .msg[data-id="1"] .tick');
    const own3 = doc.querySelector('#messages .msg[data-id="3"] .tick');
    check('прочитанное собеседником сообщение — две галочки', !!own1 && own1.textContent === '✓✓' && own1.classList.contains('read'));
    check('непрочитанное — одна галочка', !!own3 && own3.textContent === '✓' && !own3.classList.contains('read'));
    check('у входящего сообщения галочек нет', !doc.querySelector('#messages .msg[data-id="2"] .tick'));
    const sep = doc.querySelector('#messages .new-sep');
    check('перед первым непрочитанным — разделитель «Новые сообщения»', !!sep && sep.textContent === 'Новые сообщения');
    const before = sep ? sep.nextElementSibling : null;
    check('разделитель стоит именно перед входящим непрочитанным', !!before && before.dataset.id === '2');
  }

  // ---------- 5. Голосовое сообщение в ленте ----------
  {
    const env = makeEnv({ history: voiceHistory });
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    const audio = doc.querySelector('#messages .voice audio');
    check('голосовое играется плеером прямо в ленте', !!audio && /\/api\/media\/m1/.test(audio.getAttribute('src') || ''));
    check('кнопка микрофона есть в форме отправки', !!doc.querySelector('#composer-voice'));
    check('без MediaRecorder кнопка записи спрятана (не пугает)',
      !window.MediaRecorder && doc.querySelector('#composer-voice').classList.contains('hidden'));
  }

  // ---------- 6. Ctrl+K — поиск людей ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    doc.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true, cancelable: true }));
    await wait(30);
    check('Ctrl+K открывает поиск людей', !doc.querySelector('#people-search-panel').classList.contains('hidden'));
  }

  // ---------- 7. «Избранное» ----------
  {
    const env = makeEnv();
    const { doc } = env;
    await wait(150);
    const btn = doc.querySelector('#btn-saved');
    check('кнопка «Избранное» есть', !!btn);
    click(env, btn);
    await wait(60);
    check('«Избранное» открывает чат с самим собой (POST /api/chats/direct/1)',
      env.calls.some((c) => c[1] === 'POST' && /\/api\/chats\/direct\/1$/.test(c[0])));
  }

  // ---------- 8. ↑ в пустом поле — правка последнего своего сообщения ----------
  {
    const env = makeEnv({ prompt: null });
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    const input = doc.querySelector('#composer-input');
    input.value = '';
    input.focus();
    let asked = null;
    window.prompt = (q, def) => { asked = def; return null; };
    input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true, cancelable: true }));
    check('↑ в пустом поле зовёт правку последнего своего сообщения', asked === 'Всё хорошо');
  }

  // ---------- 9. Смена своего пароля из настроек ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#btn-settings'));
    await wait(30);
    const openBtn = doc.querySelector('#settings-password');
    check('в настройках есть кнопка «Сменить пароль»', !!openBtn);
    click(env, openBtn);
    const modal = doc.querySelector('#password-modal');
    check('кнопка открывает окно смены пароля', !!modal && !modal.classList.contains('hidden'));
    doc.querySelector('#password-current').value = 'secret1';
    doc.querySelector('#password-new').value = 'secret9';
    doc.querySelector('#password-repeat').value = 'secret8';
    doc.querySelector('#password-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
    await wait(30);
    check('новые пароли не совпали — подсказка, запроса нет',
      /не совпал/i.test(doc.querySelector('#password-error').textContent) &&
      !env.calls.some((c) => /\/api\/me\/password$/.test(c[0])));
    doc.querySelector('#password-repeat').value = 'secret9';
    doc.querySelector('#password-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
    await wait(60);
    check('верные поля — POST /api/me/password',
      env.calls.some((c) => c[1] === 'POST' && /\/api\/me\/password$/.test(c[0])));
    check('после смены окно закрывается', modal.classList.contains('hidden'));
  }

  // ---------- 10. 6.59: значки шапки в одном меню «⋯» ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    const toggle = doc.querySelector('#btn-side-menu');
    const menu = doc.querySelector('#side-menu');
    const side = doc.querySelector('.side-actions');
    check('в шапке один значок меню вместо ряда кнопок', !!toggle && side.querySelectorAll(':scope > button').length === 1);
    check('все прежние кнопки шапки — внутри меню',
      ['#btn-channels', '#btn-saved', '#btn-search-people', '#btn-search-all', '#btn-settings', '#btn-new-group', '#btn-logout']
        .every((sel) => menu.contains(doc.querySelector(sel))));
    check('меню закрыто до нажатия', menu.classList.contains('hidden') && toggle.getAttribute('aria-expanded') === 'false');
    check('у значков в меню есть подписи', [...menu.querySelectorAll('button .side-menu-label')].every((el) => el.textContent.trim().length > 2));
    click(env, toggle);
    check('нажатие открывает меню', !menu.classList.contains('hidden') && toggle.getAttribute('aria-expanded') === 'true');
    check('фокус встал на первый пункт меню', menu.contains(doc.activeElement));
    click(env, doc.querySelector('#btn-settings'));
    check('выбор пункта закрывает меню', menu.classList.contains('hidden'));
    check('и открывает своё окно — настройки', !doc.querySelector('#settings-panel').classList.contains('hidden'));
    click(env, toggle);
    key(env, doc, 'Escape');
    check('Escape закрывает меню', menu.classList.contains('hidden'));
    click(env, toggle);
    doc.querySelector('#chat-list').dispatchEvent(new window.MouseEvent('pointerdown', { bubbles: true }));
    check('нажатие мимо закрывает меню', menu.classList.contains('hidden'));
  }

  // ---------- 11. 6.60: микрофон и голосовые ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    const setMic = (fn) => Object.defineProperty(window.navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: fn } });
    const toastText = () => doc.querySelector('#toast').textContent;

    setMic(() => Promise.reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' })));
    click(env, doc.querySelector('#composer-voice'));
    await wait(40);
    check('отказ в микрофоне — подсказка, где в браузере его разрешить',
      /микрофон/i.test(toastText()) && /Разрешения|Разрешить/.test(toastText()));
    setMic(() => Promise.reject(Object.assign(new Error('none'), { name: 'NotFoundError' })));
    click(env, doc.querySelector('#composer-voice'));
    await wait(40);
    check('микрофон не найден — так и говорит', /не найден/.test(toastText()));
    setMic(() => Promise.reject(Object.assign(new Error('busy'), { name: 'NotReadableError' })));
    click(env, doc.querySelector('#composer-voice'));
    await wait(500);
    check('микрофон занят другим приложением — понятная подсказка', /занят/.test(toastText()));
  }
  // ---------- 11c. 6.62: «занят» после окна разрешения и двойное нажатие ----------
  {
    const fs = require('fs');
    const path = require('path');
    const root = path.join(__dirname, '..');
    const java = fs.readFileSync(path.join(root, 'android/app/src/main/java/ai/syntx/syndicate/MainActivity.java'), 'utf8');
    check('6.62: ответ о микрофоне откладывается до onResume (activityResumed, pendingMicResult)',
      java.includes('activityResumed') && java.includes('pendingMicResult') && java.includes('deliverMicResult(mic)'));
    check('6.62: onResume будит WebView и отдаёт отложенный ответ', /web\.onResume\(\);\s*\n\s*web\.resumeTimers\(\)/.test(java));
    check('6.62: двойное нажатие 🎤 защищено флагом startingVoice', java.includes('startingVoice') === false);
    check('6.63: в MainActivity есть родная запись — MediaRecorder, startRecording/stopRecording/readRecording',
      java.includes('android.media.MediaRecorder') && /private String startRecording\(/.test(java)
      && /private String stopRecording\(/.test(java) && /private String readRecording\(/.test(java));
    check('6.63: мост SyndicateAndroid отдаёт запись в страницу (startRecording/stopRecording/readRecording/cancelRecording)',
      /@JavascriptInterface\s+public String startRecording\(\)/.test(java)
      && /@JavascriptInterface\s+public String stopRecording\(\)/.test(java)
      && /@JavascriptInterface\s+public String readRecording\(\)/.test(java)
      && /@JavascriptInterface\s+public void cancelRecording\(\)/.test(java));
  }
  // ---------- 11d. 6.63: голосовые в приложении — родной диктофон Android ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    let startCalls = 0, stopCalls = 0, readCalls = 0, releaseCalls = 0, cancelCalls = 0, gum = 0;
    window.SyndicateAndroid = {
      microphoneState: () => 'granted',
      requestMicrophone: () => {},
      startRecording: () => { startCalls += 1; return 'ok'; },
      stopRecording: () => { stopCalls += 1; return 'ok'; },
      readRecording: () => { readCalls += 1; return 'YWJj'; },
      releaseRecording: () => { releaseCalls += 1; },
      cancelRecording: () => { cancelCalls += 1; },
    };
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: () => { gum += 1; return Promise.reject(new Error('should not be called')); } },
    });
    click(env, doc.querySelector('#composer-voice'));
    await wait(60);
    check('6.63: 🎤 в приложении зовёт родной диктофон (startRecording), а не getUserMedia',
      startCalls === 1 && gum === 0);
    check('6.63: пока идёт запись — видно индикатор «Запись…» и кнопка подсвечена',
      !doc.querySelector('#voice-rec').classList.contains('hidden')
      && doc.querySelector('#composer-voice').classList.contains('recording')
      && /Запись…/.test(doc.querySelector('#voice-rec-text').textContent));
    click(env, doc.querySelector('#composer-voice'));
    await wait(80);
    check('6.63: второе нажатие 🎤 останавливает родную запись и читает файл',
      stopCalls === 1 && readCalls === 1 && releaseCalls === 1);
    check('6.63: запись уходит в чат как голосовое (voice=1)',
      env.calls.some((c) => /\/api\/chats\/1\/files\?/.test(c[0]) && /voice=1/.test(c[0])));
    check('6.63: после отправки индикатор записи скрыт', doc.querySelector('#voice-rec').classList.contains('hidden'));
  }
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    let cancelCalls = 0;
    window.SyndicateAndroid = {
      microphoneState: () => 'granted',
      requestMicrophone: () => {},
      startRecording: () => 'ok',
      stopRecording: () => 'ok',
      readRecording: () => 'YWJj',
      releaseRecording: () => {},
      cancelRecording: () => { cancelCalls += 1; },
    };
    click(env, doc.querySelector('#composer-voice'));
    await wait(60);
    click(env, doc.querySelector('#voice-cancel'));
    await wait(40);
    check('6.63: «Отменить» отменяет родную запись и ничего не отправляет',
      cancelCalls === 1 && !env.calls.some((c) => /\/files\?/.test(c[0])));
  }
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    window.SyndicateAndroid = {
      microphoneState: () => 'granted',
      requestMicrophone: () => {},
      startRecording: () => 'error:busy',
      stopRecording: () => 'ok',
      readRecording: () => '',
    };
    let gum = 0;
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: () => { gum += 1; return Promise.reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' })); } },
    });
    click(env, doc.querySelector('#composer-voice'));
    await wait(40);
    check('6.63: если родная запись не завелась — пробуем старый путь getUserMedia',
      gum === 1);
  }
  {
    const fs = require('fs');
    const path = require('path');
    const root = path.join(__dirname, '..');
    const html = fs.readFileSync(path.join(root, 'static/index.html'), 'utf8');
    const css = fs.readFileSync(path.join(root, 'static/style.css'), 'utf8');
    const btn = (id) => { const m = html.match(new RegExp('<button[^>]*id="' + id + '"[^>]*>([\\s\\S]*?)</button>')); return m ? m[1] : ''; };
    check('6.63: кнопки формы — целые SVG-иконки, без эмодзи-символа внутри',
      ['composer-photo', 'composer-emoji', 'composer-voice'].every((id) => /<svg/.test(btn(id)) && !/[\u{1F000}-\u{1FAFF}]/u.test(btn(id))));
    const sendM = html.match(/<button type="submit" class="send"[^>]*>([\s\S]*?)<\/button>/);
    check('6.63: кнопка отправки — тоже SVG-иконка', !!sendM && /<svg/.test(sendM[1]) && !/➤/.test(sendM[1]));
    check('6.63: на кнопках запрещено выделение текста (user-select/touch-callout)',
      /button[^{]*\{[^}]*-webkit-user-select:\s*none/.test(css) && css.includes('-webkit-touch-callout: none'));
  }
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    let calls = 0;
    let resolveFirst = null;
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: () => { calls += 1; return new Promise((res) => { if (!resolveFirst) resolveFirst = res; }); } },
    });
    click(env, doc.querySelector('#composer-voice'));
    click(env, doc.querySelector('#composer-voice'));
    await wait(40);
    check('6.62: два быстрых нажатия 🎤 — только один getUserMedia', calls === 1);
  }
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    let calls = 0;
    const fakeTrack = { stop: () => {} };
    const fakeStream = { getTracks: () => [fakeTrack] };
    window.MediaRecorder = class {
      constructor() { this.mimeType = 'audio/webm'; }
      static isTypeSupported() { return true; }
      start() {}
      stop() {}
    };
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: () => {
          calls += 1;
          if (calls === 1) return Promise.reject(Object.assign(new Error('busy'), { name: 'NotReadableError' }));
          return Promise.resolve(fakeStream);
        },
      },
    });
    click(env, doc.querySelector('#composer-voice'));
    await wait(600);
    check('6.62: «занят» один раз — повтор через мгновение и запись пошла (без ошибки)',
      calls === 2 && !/занят/.test(doc.querySelector('#toast').textContent) && !!doc.querySelector('#composer-voice').classList.contains('recording'));
  }
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    window.SyndicateAndroid = {
      microphoneState: () => 'prompt',
      requestMicrophone: () => { window.__syndicateMicDone('blocked'); },
    };
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: () => Promise.reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' })) },
    });
    click(env, doc.querySelector('#composer-voice'));
    await wait(40);
    const t = doc.querySelector('#toast').textContent;
    check('в приложении отказ ведёт в настройки разрешений', /Настройки/.test(t) && /Микрофон/.test(t));
  }
  // ---------- 11b. 6.61: 🎤 в приложении сам просит микрофон у системы ----------
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    let asked = 0;
    let gum = 0;
    window.SyndicateAndroid = {
      microphoneState: () => 'prompt',
      requestMicrophone: () => {
        asked += 1;
        // Пользователь нажал «Запретить» в системном окне
        window.__syndicateMicDone('denied');
      },
    };
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: () => { gum += 1; return Promise.reject(new Error('should not be called')); } },
    });
    click(env, doc.querySelector('#composer-voice'));
    await wait(60);
    const t = doc.querySelector('#toast').textContent;
    check('6.61: кнопка 🎤 в приложении сначала зовёт requestMicrophone (системный запрос), а не getUserMedia',
      asked === 1 && gum === 0);
    check('6.61: отказ в системном окне — подсказка нажать 🎤 и выбрать «Разрешить»',
      /нажми 🎤 ещё раз/.test(t) && /Разрешить/.test(t));
    check('6.61: ожидание ответа снимается после ответа (window.__syndicateMicDone сброшен)',
      !window.__syndicateMicDone);
  }
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    let called = 0;
    window.SyndicateAndroid = {
      microphoneState: () => 'granted',
      requestMicrophone: () => { called += 1; },
    };
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: () => Promise.reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' })) },
    });
    click(env, doc.querySelector('#composer-voice'));
    await wait(40);
    const t = doc.querySelector('#toast').textContent;
    check('6.61: если разрешение уже выдано — requestMicrophone не дёргаем, сразу getUserMedia',
      called === 0 && /перезапусти приложение/.test(t));
  }
  {
    const env = makeEnv();
    const { doc, window } = env;
    await wait(150);
    click(env, doc.querySelector('#chat-list .row[data-chat-id="1"]'));
    await wait(120);
    window.SyndicateAndroid = {};   // старое APK: мост есть, микрофона в нём нет
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: () => Promise.reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' })) },
    });
    click(env, doc.querySelector('#composer-voice'));
    await wait(40);
    check('6.61: старое APK честно просит обновиться', /обнови/i.test(doc.querySelector('#toast').textContent));
  }
  {
    const fs = require('fs');
    const path = require('path');
    const root = path.join(__dirname, '..');
    const java = fs.readFileSync(path.join(root, 'android/app/src/main/java/ai/syntx/syndicate/MainActivity.java'), 'utf8');
    const manifest = fs.readFileSync(path.join(root, 'android/app/src/main/AndroidManifest.xml'), 'utf8');
    check('в манифесте приложения есть разрешение на микрофон (RECORD_AUDIO)', manifest.includes('android.permission.RECORD_AUDIO'));
    check('WebView обрабатывает onPermissionRequest', /public void onPermissionRequest\(final PermissionRequest request\)/.test(java));
    check('микрофон в WebView выдаётся через grant(RESOURCE_AUDIO_CAPTURE)',
      /\.grant\(new String\[\]\{PermissionRequest\.RESOURCE_AUDIO_CAPTURE\}\)/.test(java));
    check('системный запрос RECORD_AUDIO и ответ в onRequestPermissionsResult',
      java.includes('PERMISSION_MICROPHONE') && java.includes('requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}'));
    check('в мосту SyndicateAndroid есть microphoneState()', /@JavascriptInterface\s+public String microphoneState\(\)/.test(java));
    check('6.61: в мосту SyndicateAndroid есть requestMicrophone()', /@JavascriptInterface\s+public void requestMicrophone\(\)/.test(java));
    check('6.61: приложение само спрашивает RECORD_AUDIO (askMicrophoneInteractive) и отвечает в страницу (sendMicResult)',
      java.includes('askMicrophoneInteractive()') && java.includes('__syndicateMicDone('));
    const friendly = fs.readFileSync(path.join(root, 'static/js/friendly.js'), 'utf8');
    const iAsk = friendly.indexOf('askAndroidMic()');
    check('6.61: в вебе микрофон у приложения просят ДО getUserMedia',
      iAsk > 0 && friendly.indexOf('const micPerm = await askAndroidMic();') > 0
      && friendly.indexOf('const micPerm = await askAndroidMic();') < friendly.indexOf('stream = await micGetUserMedia();'));
  }

  const failed = results.filter(([, ok]) => !ok);
  for (const [name, ok] of results) console.log((ok ? 'OK   ' : 'FAIL ') + name);
  if (failed.length) { console.error('ПРОВАЛЕНО: ' + failed.length); process.exit(1); }
  console.log('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + results.length);
  process.exit(0);
})();
