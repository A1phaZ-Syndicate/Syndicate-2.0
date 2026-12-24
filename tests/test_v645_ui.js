/* Проверка интерфейса 6.45 без браузера — масштаб фото в лайтбоксе:
   — кнопки «− / 100% / ＋» и индикатор масштаба,
   — колесо мыши, двойной клик, клавиатура (+ / − / 0),
   — щипок двумя пальцами и двойной тап (pointer-события),
   — перетаскивание увеличенного фото,
   — сброс при закрытии/открытии, у видео панели масштаба нет.
   node tests/test_v645_ui.js */
const { JSDOM, VirtualConsole } = require('/tmp/node_modules/jsdom');

const uiScripts = require('./ui_scripts');
const html = uiScripts.htmlShell();

const me = { id: 1, username: 'alice', display_name: 'Алиса', avatar_color: '#e17076', online: true, last_seen: 1 };
const bob = { id: 2, username: 'bob', display_name: 'Боб', avatar_color: '#7bc862', online: true, last_seen: 1 };

const PHOTO = { id: 'a'.repeat(32), url: '/api/media/' + 'a'.repeat(32), width: 1200, height: 800, size: 2048, mime: 'image/jpeg', name: null, kind: 'image' };
const VIDEO = { id: 'v'.repeat(32), url: '/api/media/' + 'v'.repeat(32), width: 640, height: 360, size: 90000, mime: 'video/mp4', name: null, kind: 'video' };

const chat = {
  id: 1, type: 'direct', title: 'Боб', members: [me, bob], unread: 0, last_read_id: 0,
  last_message: { id: 1, chat_id: 1, user_id: 2, text: 'фото заката', created_at: 1765000001, author_name: 'Боб', author_color: '#7bc862' },
  created_at: 1765000000,
};

const msgs = [
  { id: 1, chat_id: 1, user_id: 2, text: 'фото заката', created_at: 1765000001, author_name: 'Боб', author_color: '#7bc862', media: PHOTO },
  { id: 2, chat_id: 1, user_id: 2, text: '', created_at: 1765000002, author_name: 'Боб', author_color: '#7bc862', media: VIDEO },
  { id: 3, chat_id: 1, user_id: 2, text: 'просто текст', created_at: 1765000003, author_name: 'Боб', author_color: '#7bc862' },
];

function boot() {
  const vc = new VirtualConsole();
  vc.on('jsdomError', () => {});
  const dom = new JSDOM(html, { url: 'http://localhost:8000/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc });
  const { window } = dom;
  const doc = window.document;
  const calls = [];
  window.fetch = (url, opts = {}) => {
    const u = String(url);
    const method = opts.method || 'GET';
    calls.push([u, method, opts.body || null]);
    const ok = (d) => ({ ok: true, status: 200, json: async () => d });
    if (u.endsWith('/api/me')) return Promise.resolve(ok(me));
    if (u.endsWith('/api/chats')) return Promise.resolve(ok([chat]));
    if (u.includes('/api/chats/1/messages') && method === 'GET') return Promise.resolve(ok(msgs));
    if (u.includes('/reactions')) return Promise.resolve(ok([]));
    if (u.includes('/read')) return Promise.resolve(ok({ ok: true }));
    return Promise.resolve(ok({}));
  };
  window.WebSocket = class { constructor(url) { this.url = url; this.readyState = 1; } send() {} close() { this.readyState = 3; } };
  window.localStorage.setItem('syndicate_token', 'testtoken');
  uiScripts.run(window);
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const click = (el) => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
  const dblclick = (el) => el.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true, cancelable: true }));
  // Pointer-событие: в jsdom PointerEvent есть, но pointerType может не прокидываться — задаём явно.
  const pointer = (el, type, { id = 1, x = 0, y = 0, pointerType = 'touch', button = 0 } = {}) => {
    const ev = new window.MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, button });
    try { Object.defineProperty(ev, 'pointerId', { value: id }); } catch (_) {}
    try { Object.defineProperty(ev, 'pointerType', { value: pointerType }); } catch (_) {}
    el.dispatchEvent(ev);
    return ev;
  };
  return { window, doc, calls, wait, click, dblclick, pointer };
}

(async () => {
  const res = [];
  const push = (name, cond) => res.push([name, !!cond]);
  const env = boot();
  const { window, doc, click, dblclick, pointer, wait } = env;
  await wait(150);

  const img = doc.querySelector('#lightbox-img');
  const box = doc.querySelector('#lightbox');
  const shown = (sel) => { const el = doc.querySelector(sel); return !!el && !el.classList.contains('hidden'); };
  const level = () => doc.querySelector('#lightbox-zoom-reset').textContent;
  const scaleOf = () => {
    const m = /scale\(([\d.]+)\)/.exec(img.style.transform || '');
    return m ? parseFloat(m[1]) : 1;
  };

  click(doc.querySelector('#chat-list .row'));
  await wait(200);

  // ---------- 1. открытие фото: панель масштаба ----------
  push('в лайтбоксе есть панель масштаба и кнопки − / 100% / ＋',
    !!doc.querySelector('#lightbox-zoom') && !!doc.querySelector('#lightbox-zoom-in')
    && !!doc.querySelector('#lightbox-zoom-out') && !!doc.querySelector('#lightbox-zoom-reset'));
  push('до открытия панель масштаба скрыта', !shown('#lightbox-zoom'));
  push('фото нельзя «утащить» нативной перетаскиваемой картинкой', img.getAttribute('draggable') === 'false');
  click(doc.querySelector('#messages .photo img'));
  await wait(60);
  push('лайтбокс открыт, панель масштаба видна, масштаб 100%',
    shown('#lightbox') && shown('#lightbox-zoom') && level() === '100%' && scaleOf() === 1 && !img.classList.contains('zoomed'));

  // ---------- 2. кнопки «＋» / «−» / «100%» ----------
  click(doc.querySelector('#lightbox-zoom-in'));
  push('«＋» увеличивает до 150%', Math.abs(scaleOf() - 1.5) < 0.001 && level() === '150%'
    && /scale\(1\.5\)/.test(img.style.transform) && img.classList.contains('zoomed'));
  click(doc.querySelector('#lightbox-zoom-in'));
  push('ещё «＋» — 225%', Math.abs(scaleOf() - 2.25) < 0.001 && level() === '225%');
  click(doc.querySelector('#lightbox-zoom-out'));
  push('«−» уменьшает до 150%', Math.abs(scaleOf() - 1.5) < 0.001 && level() === '150%');
  click(doc.querySelector('#lightbox-zoom-reset'));
  push('«100%» сбрасывает масштаб и убирает transform', scaleOf() === 1 && level() === '100%'
    && img.style.transform === '' && !img.classList.contains('zoomed'));
  push('кнопки масштаба не закрывают лайтбокс', shown('#lightbox'));

  // ---------- 3. двойной клик ----------
  dblclick(img);
  push('двойной клик — 250% в точку нажатия', Math.abs(scaleOf() - 2.5) < 0.001 && level() === '250%');
  dblclick(img);
  push('повторный двойной клик — обратно 100%', scaleOf() === 1 && level() === '100%' && img.style.transform === '');

  // ---------- 4. колесо мыши ----------
  const wheelEv = new window.WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: -100, clientX: 300, clientY: 200 });
  box.dispatchEvent(wheelEv);
  const afterWheel = scaleOf();
  push('колесо вверх увеличивает масштаб', afterWheel > 1.05 && afterWheel < 1.3 && level() === Math.round(afterWheel * 100) + '%');
  push('колесо не прокручивает страницу под лайтбоксом', wheelEv.defaultPrevented);
  box.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: 100, clientX: 300, clientY: 200 }));
  push('колесо вниз возвращает к 100%', scaleOf() === 1 && level() === '100%');

  // ---------- 5. клавиатура ----------
  doc.dispatchEvent(new window.KeyboardEvent('keydown', { key: '+', bubbles: true, cancelable: true }));
  push('клавиша «+» — 150%', Math.abs(scaleOf() - 1.5) < 0.001);
  doc.dispatchEvent(new window.KeyboardEvent('keydown', { key: '-', bubbles: true, cancelable: true }));
  push('клавиша «−» — обратно 100%', scaleOf() === 1);
  doc.dispatchEvent(new window.KeyboardEvent('keydown', { key: '=', bubbles: true, cancelable: true }));
  doc.dispatchEvent(new window.KeyboardEvent('keydown', { key: '0', bubbles: true, cancelable: true }));
  push('клавиша «0» сбрасывает масштаб', scaleOf() === 1 && level() === '100%');

  // ---------- 6. перетаскивание увеличенного фото ----------
  dblclick(img);
  pointer(img, 'pointerdown', { id: 1, x: 100, y: 100, pointerType: 'mouse' });
  pointer(img, 'pointermove', { id: 1, x: 140, y: 125, pointerType: 'mouse' });
  push('увеличенное фото тянется за мышью (translate)', /translate\(40px, 25px\)/.test(img.style.transform));
  pointer(img, 'pointerup', { id: 1, x: 140, y: 125, pointerType: 'mouse' });
  push('после перетаскивания масштаб не сбросился', Math.abs(scaleOf() - 2.5) < 0.001);
  click(doc.querySelector('#lightbox-zoom-reset'));
  push('сброс после перетаскивания обнуляет и сдвиг', img.style.transform === '' && level() === '100%');

  // ---------- 7. щипок двумя пальцами ----------
  pointer(img, 'pointerdown', { id: 1, x: 100, y: 100, pointerType: 'touch' });
  pointer(img, 'pointerdown', { id: 2, x: 200, y: 100, pointerType: 'touch' });
  pointer(img, 'pointermove', { id: 2, x: 300, y: 100, pointerType: 'touch' });
  push('щипок: расстояние между пальцами выросло вдвое — масштаб 200%',
    Math.abs(scaleOf() - 2) < 0.001 && level() === '200%');
  pointer(img, 'pointermove', { id: 2, x: 250, y: 100, pointerType: 'touch' });
  push('пальцы сведены до 150 px — масштаб 150%', Math.abs(scaleOf() - 1.5) < 0.001);
  pointer(img, 'pointermove', { id: 2, x: 20, y: 100, pointerType: 'touch' });
  push('масштаб не опускается ниже 100%', scaleOf() === 1 && level() === '100%');
  pointer(img, 'pointerup', { id: 1, x: 100, y: 100, pointerType: 'touch' });
  pointer(img, 'pointerup', { id: 2, x: 20, y: 100, pointerType: 'touch' });
  push('после щипка лайтбокс не закрылся и масштаб 100%', shown('#lightbox') && scaleOf() === 1);

  // ---------- 8. двойной тап ----------
  pointer(img, 'pointerdown', { id: 5, x: 200, y: 150, pointerType: 'touch' });
  pointer(img, 'pointerup', { id: 5, x: 200, y: 150, pointerType: 'touch' });
  pointer(img, 'pointerdown', { id: 6, x: 202, y: 152, pointerType: 'touch' });
  pointer(img, 'pointerup', { id: 6, x: 202, y: 152, pointerType: 'touch' });
  push('двойной тап — 250%', Math.abs(scaleOf() - 2.5) < 0.001 && level() === '250%');
  pointer(img, 'pointerdown', { id: 7, x: 200, y: 150, pointerType: 'touch' });
  pointer(img, 'pointerup', { id: 7, x: 200, y: 150, pointerType: 'touch' });
  pointer(img, 'pointerdown', { id: 8, x: 200, y: 150, pointerType: 'touch' });
  pointer(img, 'pointerup', { id: 8, x: 200, y: 150, pointerType: 'touch' });
  push('ещё двойной тап — обратно 100%', scaleOf() === 1 && level() === '100%');
  await wait(650); // даём «остыть» защите от двойного срабатывания touch → dblclick

  // ---------- 9. закрытие и повторное открытие ----------
  dblclick(img);
  push('перед закрытием масштаб 250%', Math.abs(scaleOf() - 2.5) < 0.001);
  click(doc.querySelector('#lightbox-close'));
  push('после закрытия масштаб сброшен, панель скрыта', img.style.transform === '' && !shown('#lightbox-zoom'));
  click(doc.querySelector('#messages .photo img'));
  await wait(60);
  push('повторное открытие — снова 100%', level() === '100%' && scaleOf() === 1 && img.style.transform === '');
  click(doc.querySelector('#lightbox')); // клик по фону
  push('клик по фону закрывает лайтбокс', !shown('#lightbox'));

  // ---------- 10. видео: панели масштаба нет ----------
  const vidExpand = doc.querySelector('#messages .video .video-expand');
  push('у видео есть кнопка «во весь экран»', !!vidExpand);
  click(vidExpand);
  await wait(60);
  push('лайтбокс с видео открыт, панель масштаба скрыта', shown('#lightbox') && shown('#lightbox-video')
    && !shown('#lightbox-zoom'));
  doc.dispatchEvent(new window.KeyboardEvent('keydown', { key: '+', bubbles: true, cancelable: true }));
  push('у видео «+» не масштабирует картинку', img.style.transform === '');
  box.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: -100 }));
  push('у видео колесо не масштабирует картинку', img.style.transform === '');
  click(doc.querySelector('#lightbox-close'));

  // ---------- 11. вёрстка: стили зума в style.css ----------
  const fs = require('fs');
  const path = require('path');
  const css = fs.readFileSync(path.join(__dirname, '..', 'static/style.css'), 'utf8');
  push('в style.css есть touch-action: none и панель .lightbox-zoom',
    /\.lightbox img \{[^}]*touch-action:\s*none/.test(css) && /\.lightbox-zoom \{/.test(css) && /\.lightbox-zoom-btn/.test(css));
  const htmlSrc = fs.readFileSync(path.join(__dirname, '..', 'static/index.html'), 'utf8');
  const curVer = (htmlSrc.match(/app\.js\?v=([0-9.]+)/) || [])[1] || '';
  push('версия оболочки совпадает с index.html', !!curVer && htmlSrc.includes('app.js?v=' + curVer)
    && htmlSrc.includes('style.css?v=' + curVer)
    && uiScripts.scripts().some((code) => code.includes('APP_VERSION = "' + curVer + '"')));
  const swSrc = fs.readFileSync(path.join(__dirname, '..', 'static/sw.js'), 'utf8');
  push('service worker: оболочка с версией из index.html', /syndicate-shell-v\d+/.test(swSrc) && swSrc.includes('app.js?v=' + curVer));

  const failed = res.filter((x) => !x[1]);
  res.forEach((x) => console.log((x[1] ? 'OK ' : 'FAIL ') + x[0]));
  console.log(failed.length ? '\nПРОВАЛЕНО: ' + failed.length : '\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: ' + res.length);
  process.exit(failed.length ? 1 : 0);
})();
