/* Syndicate — «дружелюбие» (6.58): онбординг новичка, «Что нового» после обновления,
   «Избранное» (заметки себе), голосовые сообщения и горячие клавиши.
   Модуль получает общий контекст из app.js (см. ctx в конце app.js). */
(() => {
  "use strict";

  function install(ctx) {
    const { $, state, api, toast, upsertChat, openChat, appendMessage, renderChatList,
            editMessage } = ctx;
    const media = ctx.media || {};
    const APP_VERSION = window.__syndicateVersion || "6.64";
    const ONB_PREFIX = "syndicate_onboarded_";
    const WHATS_PREFIX = "syndicate_whatsnew_";

    /* ---------- 1. Онбординг: три карточки после первого входа ---------- */
    const onboarding = $("#onboarding");
    let onbSlide = 0;
    let onbUser = null;

    function paintOnboarding() {
      if (!onboarding) return;
      onboarding.querySelectorAll(".onboarding-slide").forEach((el) => {
        el.classList.toggle("hidden", Number(el.dataset.slide) !== onbSlide);
      });
      const step = $("#onboarding-step");
      if (step) step.textContent = (onbSlide + 1) + " из 3";
      const next = $("#onboarding-next");
      if (next) next.textContent = onbSlide >= 2 ? "Готово" : "Дальше";
    }

    function finishOnboarding() {
      if (onbUser != null) {
        try {
          localStorage.setItem(ONB_PREFIX + onbUser, "1");
          sessionStorage.removeItem("syndicate_just_authed");
        } catch (_) {}
      }
      onboarding?.classList.add("hidden");
      maybeShowWhatsNew();
    }
    window.__syndicateFinishOnboarding = finishOnboarding;

    function openOnboarding(uid) {
      if (!onboarding) return;
      onbUser = uid;
      onbSlide = 0;
      paintOnboarding();
      onboarding.classList.remove("hidden");
    }

    $("#onboarding-next")?.addEventListener("click", () => {
      if (onbSlide >= 2) { finishOnboarding(); return; }
      onbSlide += 1;
      paintOnboarding();
    });
    $("#onboarding-skip")?.addEventListener("click", finishOnboarding);
    onboarding?.addEventListener("click", (e) => {
      const act = e.target.closest("[data-onb-action]");
      if (!act) return;
      const what = act.dataset.onbAction;
      finishOnboarding();
      if (what === "search") { $("#btn-search-people")?.click(); $("#search")?.focus(); }
      else if (what === "channels") { $("#btn-channels")?.click(); }
      else if (what === "notify") { $("#btn-notify")?.click(); }
    });

    /* ---------- 2. «Что нового» — один раз на версию ---------- */
    function maybeShowWhatsNew() {
      const box = $("#whatsnew");
      if (!box || !state.me) return;
      let seen = "";
      try { seen = localStorage.getItem(WHATS_PREFIX + state.me.id) || ""; } catch (_) {}
      if (seen === APP_VERSION) return;
      box.classList.remove("hidden");
    }
    function hideWhatsNew() {
      $("#whatsnew")?.classList.add("hidden");
      if (state.me) {
        try { localStorage.setItem(WHATS_PREFIX + state.me.id, APP_VERSION); } catch (_) {}
      }
    }
    $("#whatsnew-close")?.addEventListener("click", hideWhatsNew);

    // showApp() в app.js сообщает, кто вошёл (syn:me) — тогда и показываем онбординг/«что нового»
    window.addEventListener("syn:me", (e) => {
      const me = e.detail;
      if (!me) {
        $("#whatsnew")?.classList.add("hidden");
        onboarding?.classList.add("hidden");
        return;
      }
      let done = "";
      let justAuthed = false;
      try {
        done = localStorage.getItem(ONB_PREFIX + me.id) || "";
        justAuthed = sessionStorage.getItem("syndicate_just_authed") === String(me.id);
      } catch (_) {}
      if (!done && justAuthed) openOnboarding(me.id);
      else maybeShowWhatsNew();
    });

    /* ---------- 3. «Избранное» — заметки себе (личный чат с самим собой) ---------- */
    $("#btn-saved")?.addEventListener("click", async () => {
      if (!state.me) return;
      try {
        const chat = await api("/api/chats/direct/" + state.me.id, { method: "POST" });
        if (chat && chat.id) { upsertChat(chat); renderChatList(); openChat(chat.id); }
      } catch (ex) { toast(ex.message || "Не получилось открыть «Избранное»", "error"); }
    });

    /* ---------- 4. Голосовые сообщения ---------- */
    const voiceBtn = $("#composer-voice");
    const voiceRec = $("#voice-rec");
    const voiceText = $("#voice-rec-text");
    let rec = null;   // { recorder, stream, chunks, startedAt, timer, cancelled, mime }

    // 6.63: в приложении запись идёт родным диктофоном Android (мост MainActivity), даже если в
    // WebView нет MediaRecorder — поэтому кнопку записи там не прячем.
    function nativeRecAvailable() {
      const app = androidApp();
      return !!(app && typeof app.startRecording === "function" && typeof app.stopRecording === "function"
        && typeof app.readRecording === "function");
    }

    if (!window.MediaRecorder && !nativeRecAvailable()) {
      voiceBtn?.classList.add("hidden");   // совсем старый браузер — записывать нечем
    }

    // 6.60: доступ к микрофону. Раньше на любую ошибку было одно «проверь разрешение в браузере» —
    // теперь подсказка по причине: запрещено, нет микрофона, занят, нужен https или приложение Android.
    function androidApp() {
      try { return ctx.getAndroidApp ? ctx.getAndroidApp() : (window.SyndicateAndroid || null); } catch (_) { return null; }
    }

    function micErrorText(err) {
      const app = androidApp();
      const name = (err && err.name) || "";
      if (name === "NotFoundError" || name === "DevicesNotFoundError" || name === "OverconstrainedError") {
        return "Микрофон не найден — проверь, что он не отключён в системе";
      }
      if (name === "NotReadableError" || name === "TrackStartError") {
        // 6.62: «занят» бывает и от самой страницы (двойное нажатие, прерванная запись, WebView на паузе).
        if (app) {
          return "Микрофон занят или не открылся — нажми 🎤 ещё раз; если не помогает, перезапусти приложение";
        }
        return "Микрофон занят другим приложением — закрой его и попробуй ещё раз";
      }
      if (app) {
        // 6.61: старое APK (до 6.60) вообще не умеет спрашивать микрофон — так и говорим.
        if (typeof app.microphoneState !== "function" || typeof app.requestMicrophone !== "function") {
          return "Это старое приложение Android — обнови его до новой версии APK, и голосовые заработают";
        }
        let st = "";
        try { st = app.microphoneState(); } catch (_) {}
        if (st === "denied") {
          return "Микрофон выключен в настройках приложения: Настройки → Приложения → Синдикат → Разрешения → Микрофон";
        }
        if (st === "granted") {
          return "Микрофон разрешён, но не открылся — нажми 🎤 ещё раз или перезапусти приложение";
        }
        return "Микрофон не разрешён — нажми 🎤 ещё раз и выбери «Разрешить» в системном запросе";
      }
      return "Браузер не пустил к микрофону. Нажми на значок слева от адреса сайта → Разрешения → Микрофон → Разрешить, и попробуй ещё раз";
    }

    // 6.61: в приложении Android сначала просим микрофон прямо у системы (мост requestMicrophone),
    // и только потом открываем getUserMedia. Так системный запрос появляется сразу по нажатию 🎤,
    // даже если WebView не присылает свой onPermissionRequest.
    function askAndroidMic() {
      const app = androidApp();
      if (!app || typeof app.requestMicrophone !== "function") return Promise.resolve("skip");
      let st = "";
      try { st = app.microphoneState ? app.microphoneState() : ""; } catch (_) {}
      if (st === "granted") return Promise.resolve("granted");
      return new Promise((resolve) => {
        let done = false;
        let timer = null;
        const finish = (state) => {
          if (done) return;
          done = true;
          if (window.__syndicateMicDone === finish) window.__syndicateMicDone = null;
          if (timer) clearTimeout(timer);
          resolve(state || "timeout");
        };
        timer = setTimeout(() => finish("timeout"), 60000);
        window.__syndicateMicDone = finish;
        try { app.requestMicrophone(); } catch (_) { finish("skip"); }
      });
    }

    function voiceExt(mime) {
      if (/ogg/.test(mime)) return ".ogg";
      if (/mp4|aac/.test(mime)) return ".m4a";
      return ".webm";
    }

    function stopVoice(cancel) {
      if (!rec) return;
      const cur = rec;
      rec = null;
      cur.cancelled = !!cancel;
      clearInterval(cur.timer);
      voiceBtn?.classList.remove("recording");
      voiceRec?.classList.add("hidden");
      // 6.63: родная запись приложения — файл читаем через мост и отправляем как Blob (audio/mp4)
      if (cur.native) {
        const app = androidApp();
        if (cancel) {
          try { app && app.cancelRecording && app.cancelRecording(); } catch (_) {}
          return;
        }
        let state = "none";
        try { state = app.stopRecording(); } catch (_) { state = "error"; }
        if (state === "short" || state === "none") {
          try { app && app.releaseRecording && app.releaseRecording(); } catch (_) {}
          toast("Запись слишком короткая — нажми 🎤, говори и ещё раз нажми 🎤");
          return;
        }
        let b64 = "";
        try { b64 = app.readRecording() || ""; } catch (_) { b64 = ""; }
        try { app && app.releaseRecording && app.releaseRecording(); } catch (_) {}
        if (!b64) { toast("Запись не получилась — попробуй ещё раз", "error"); return; }
        let blob = null;
        try {
          const bin = atob(b64);
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
          blob = new Blob([bytes], { type: "audio/mp4" });
        } catch (_) { blob = null; }
        if (!blob || !blob.size) { toast("Запись не получилась — попробуй ещё раз", "error"); return; }
        sendVoice({ chunks: [blob], mime: "audio/mp4", cancelled: false });
        return;
      }
      try { cur.recorder.stop(); } catch (_) {}
      try { cur.stream.getTracks().forEach((t) => t.stop()); } catch (_) {}
    }

    async function sendVoice(cur) {
      if (cur.cancelled) return;
      const blob = new Blob(cur.chunks, { type: cur.mime });
      if (!blob.size) { toast("Запись пустая — попробуй ещё раз"); return; }
      const chatId = state.activeId;
      if (!chatId) return;
      const params = new URLSearchParams({
        name: "Голосовое сообщение" + voiceExt(cur.mime),
        voice: "1",
        client_id: "v" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8),
      });
      if (state.replyTo) params.set("reply_to", String(state.replyTo.id));
      try {
        const sent = await media.uploadChatFile(chatId, blob, params);
        if (sent && sent.id && state.activeId === chatId) {
          if (appendMessage(sent)) {
            const chat = state.chats.find((c) => c.id === chatId);
            if (chat) chat.last_message = sent;
            renderChatList();
          }
        }
      } catch (err) { toast(err.message || "Голосовое не отправилось", "error"); }
    }

    // 6.62: два быстрых нажатия 🎤 больше не запускают два getUserMedia разом (второй получал
    // NotReadableError — «микрофон занят»), и «занят» после системного окна больше не тупик:
    // ждём мгновение и пробуем ещё раз.
    let startingVoice = false;

    async function startVoice() {
      if (startingVoice) return;
      startingVoice = true;
      try {
        await startVoiceInner();
      } finally {
        startingVoice = false;
      }
    }

    function micGetUserMediaOnce() {
      return navigator.mediaDevices.getUserMedia({ audio: true });
    }

    async function micGetUserMedia() {
      try {
        return await micGetUserMediaOnce();
      } catch (err) {
        const name = (err && err.name) || "";
        if (name !== "NotReadableError" && name !== "TrackStartError") throw err;
        await new Promise((r) => setTimeout(r, 400));
        return await micGetUserMediaOnce();
      }
    }

    async function startVoiceInner() {
      if (!state.activeId) return;
      if (window.isSecureContext === false) {
        toast("Микрофон работает только по защищённому адресу https://", "error");
        return;
      }
      // 6.63: в приложении родной диктофон работает и без navigator.mediaDevices в WebView
      if (!nativeRecAvailable() && (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)) {
        toast("Браузер не даёт доступ к микрофону — открой сайт в Chrome, Safari или в приложении", "error");
        return;
      }
      // 6.61: в приложении системный запрос о микрофоне — прямо по нажатию 🎤
      const micPerm = await askAndroidMic();
      if (micPerm === "denied") {
        toast("Микрофон не разрешён — нажми 🎤 ещё раз и выбери «Разрешить» в системном запросе", "error");
        return;
      }
      if (micPerm === "blocked") {
        toast("Микрофон выключен в настройках приложения: Настройки → Приложения → Синдикат → Разрешения → Микрофон", "error");
        return;
      }
      if (micPerm === "timeout") {
        toast("Не дождались ответа о доступе к микрофону — нажми 🎤 ещё раз", "error");
        return;
      }
      // 6.63: в приложении — родной диктофон Android, без getUserMedia в WebView
      // (именно он падал с NotReadableError «микрофон занят»).
      if (nativeRecAvailable()) {
        const app = androidApp();
        let started = "";
        try { started = app.startRecording(); } catch (_) { started = "error"; }
        if (started === "ok") {
          const cur = { native: true, startedAt: Date.now(), cancelled: false, timer: null };
          rec = cur;
          voiceBtn?.classList.add("recording");
          voiceRec?.classList.remove("hidden");
          const tick = () => {
            const s = Math.floor((Date.now() - cur.startedAt) / 1000);
            const mm = Math.floor(s / 60), ss = String(s % 60).padStart(2, "0");
            if (voiceText) voiceText.textContent = `Запись… ${mm}:${ss} — нажми 🎤, чтобы отправить`;
            if (s >= 120) stopVoice(false);   // голосовое — не длиннее двух минут
          };
          tick();
          cur.timer = setInterval(tick, 500);
          return;
        }
        if (started === "denied") {
          toast("Микрофон не разрешён — нажми 🎤 ещё раз и выбери «Разрешить» в системном запросе", "error");
          return;
        }
        // родная запись не завелась — пробуем прежний путь через getUserMedia
      }
      let stream;
      try {
        stream = await micGetUserMedia();
      } catch (err) {
        try { console.warn("Микрофон:", (err && (err.name || err.message)) || err); } catch (_) {}
        toast(micErrorText(err), "error");
        return;
      }
      const prefer = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
      let mime = "";
      try {
        if (window.MediaRecorder.isTypeSupported) {
          mime = prefer.find((t) => window.MediaRecorder.isTypeSupported(t)) || "";
        }
      } catch (_) {}
      let recorder = null;
      try {
        recorder = mime ? new window.MediaRecorder(stream, { mimeType: mime }) : new window.MediaRecorder(stream);
      } catch (_) { recorder = null; }
      if (!recorder) {   // 6.60: выбранный формат не завёлся — пробуем без него
        try { recorder = new window.MediaRecorder(stream); mime = ""; } catch (_) { recorder = null; }
      }
      if (!recorder) {
        try { stream.getTracks().forEach((t) => t.stop()); } catch (_) {}
        toast("Запись голоса не поддерживается этим браузером", "error");
        return;
      }
      const cur = {
        recorder, stream, chunks: [], startedAt: Date.now(), cancelled: false, timer: null,
        mime: recorder.mimeType || mime || "audio/webm",
      };
      rec = cur;
      recorder.ondataavailable = (e) => { if (e.data && e.data.size) cur.chunks.push(e.data); };
      recorder.onstop = () => { sendVoice(cur); };
      recorder.start();
      voiceBtn?.classList.add("recording");
      voiceRec?.classList.remove("hidden");
      const tick = () => {
        const s = Math.floor((Date.now() - cur.startedAt) / 1000);
        const mm = Math.floor(s / 60), ss = String(s % 60).padStart(2, "0");
        if (voiceText) voiceText.textContent = `Запись… ${mm}:${ss} — нажми 🎤, чтобы отправить`;
      };
      tick();
      cur.timer = setInterval(tick, 500);
    }

    voiceBtn?.addEventListener("click", () => {
      if (rec) { stopVoice(false); return; }
      startVoice();
    });
    $("#voice-cancel")?.addEventListener("click", () => stopVoice(true));

    // 6.63: долгое нажатие на кнопку (в т.ч. в приложении Android) больше не превращается в выделение
    // текста на кнопке — кнопки теперь целые иконки, а выделение на них запрещено.
    document.addEventListener("selectstart", (e) => {
      const t = e.target;
      if (t && t.closest && t.closest("button")) e.preventDefault();
    });
    document.addEventListener("contextmenu", (e) => {
      const t = e.target;
      if (t && t.closest && t.closest("button")) e.preventDefault();
    });

    /* ---------- 6. Смена своего пароля — из настроек, без администратора ---------- */
    const pwModal = $("#password-modal");
    function openPassword() {
      if (!pwModal) return;
      ["#password-current", "#password-new", "#password-repeat"].forEach((sel) => {
        const input = $(sel);
        if (input) input.value = "";
      });
      const err = $("#password-error");
      if (err) err.textContent = "";
      pwModal.classList.remove("hidden");
      setTimeout(() => $("#password-current")?.focus(), 0);
    }
    function closePassword() { pwModal?.classList.add("hidden"); }
    window.__syndicateClosePassword = closePassword;
    $("#settings-password")?.addEventListener("click", openPassword);
    $("#password-cancel")?.addEventListener("click", closePassword);
    pwModal?.addEventListener("click", (e) => { if (e.target === pwModal) closePassword(); });
    $("#password-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const err = $("#password-error");
      if (err) err.textContent = "";
      const cur = $("#password-current")?.value || "";
      const nw = $("#password-new")?.value || "";
      const rep = $("#password-repeat")?.value || "";
      if (!cur) { if (err) err.textContent = "Введи текущий пароль"; return; }
      if (nw.length < 6) { if (err) err.textContent = "Новый пароль — от 6 символов"; return; }
      if (nw !== rep) { if (err) err.textContent = "Новые пароли не совпали — проверь раскладку"; return; }
      if (nw === cur) { if (err) err.textContent = "Новый пароль совпадает с текущим — придумай другой"; return; }
      const btn = $("#password-save");
      if (btn) btn.disabled = true;
      try {
        await api("/api/me/password", { method: "POST", body: { current_password: cur, new_password: nw } });
        closePassword();
        toast("Пароль сменён — в следующий раз входи с новым");
      } catch (ex) {
        if (err) err.textContent = ex.message || "Пароль не сменился — попробуй ещё раз";
      } finally { if (btn) btn.disabled = false; }
    });

    /* ---------- 5. Горячие клавиши: Ctrl+K — поиск, ↑ в пустом поле — правка последнего ---------- */
    document.addEventListener("keydown", (e) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && !e.altKey && (e.key === "k" || e.key === "K" || e.key === "л" || e.key === "Л")) {
        e.preventDefault();
        $("#btn-search-people")?.click();
        setTimeout(() => $("#search")?.focus(), 0);
        return;
      }
      if (e.key === "ArrowUp" && !mod && !e.altKey) {
        const input = $("#composer-input");
        if (!input || document.activeElement !== input || (input.value || "") !== "") return;
        const own = (state.currentMessages || []).filter((m) => m.user_id === state.me.id && m.text);
        const last = own[own.length - 1];
        if (!last) return;
        e.preventDefault();
        editMessage(last);
      }
    });
    /* ---------- 7. 6.59: меню в шапке — один значок «⋯» вместо ряда кнопок ---------- */
    const sideToggle = $("#btn-side-menu");
    const sideMenu = $("#side-menu");
    const sideMenuOpen = () => !!sideMenu && !sideMenu.classList.contains("hidden");

    function setSideMenu(open, focusToggle) {
      if (!sideMenu) return;
      sideMenu.classList.toggle("hidden", !open);
      sideToggle?.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) {
        const first = sideMenu.querySelector("button:not(.hidden)");
        first?.focus();
      } else if (focusToggle) {
        sideToggle?.focus();
      }
    }

    sideToggle?.addEventListener("click", () => setSideMenu(!sideMenuOpen(), true));
    // пункт выбран — меню закрываем; фокус остаётся тому окну, которое он открыл
    sideMenu?.addEventListener("click", (e) => {
      const item = e.target && e.target.closest ? e.target.closest("button") : null;
      if (item && !item.classList.contains("hidden")) setSideMenu(false, false);
    });
    document.addEventListener("pointerdown", (e) => {
      if (!sideMenuOpen()) return;
      if (sideMenu.contains(e.target) || sideToggle?.contains(e.target)) return;
      setSideMenu(false, false);
    });
    ctx.backHandlers.push({ at: 4, run: () => { if (sideMenuOpen()) { setSideMenu(false, true); return true; } return false; } });

  }

  (window.SynModules = window.SynModules || []).push({ name: "friendly", install });
})();
