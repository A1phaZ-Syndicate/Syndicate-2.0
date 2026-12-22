/* Syndicate — вложения: размеры, сохранение, сжатие фото, загрузка файла (модуль 6.28).
   Получает общий контекст из app.js: state, toast, logout, getAndroidApp. */
(() => {
  "use strict";

  function install(ctx) {
    const { state, toast, logout, getAndroidApp } = ctx;

    function fmtSize(bytes) {
      const n = Number(bytes) || 0;
      if (n < 1024) return n + " Б";
      if (n < 1024 * 1024) return (n / 1024).toFixed(1).replace(".", ",") + " КБ";
      return (n / (1024 * 1024)).toFixed(1).replace(".", ",") + " МБ";
    }

    function mediaExt(mime) {
      if (mime === "image/png") return ".png";
      if (mime === "image/webp") return ".webp";
      if (mime === "image/jpeg") return ".jpg";
      if (mime === "image/gif") return ".gif";
      // 6.38: видео тоже сохраняем со своим расширением.
      if (mime === "video/mp4") return ".mp4";
      if (mime === "video/webm") return ".webm";
      if (mime === "video/quicktime") return ".mov";
      if (mime === "video/ogg") return ".ogv";
      return "";
    }

    // Имя, под которым фото/файл ляжет в «Загрузки».
    function mediaFileName(media) {
      if (media && media.name) return media.name;
      const d = new Date();
      const pad = (x) => String(x).padStart(2, "0");
      const stamp = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}`;
      const base = media && media.kind === "video" ? "video_" : "photo_";
      return `${base}${stamp}${mediaExt(media && media.mime)}`;
    }

    function mediaDownloadUrl(id) {
      return `/api/media/${encodeURIComponent(id)}?download=1&token=${encodeURIComponent(state.token || "")}`;
    }

    // «Сохранить»: в браузере — скачиваем blob и отдаём браузеру под настоящим
    // именем; в Android-приложении — через мост saveFile (системные «Загрузки»).
    async function saveMedia(media) {
      if (!media || !media.id) return false;
      const name = mediaFileName(media);
      const androidApp = getAndroidApp ? getAndroidApp() : window.SyndicateAndroid || null;
      if (androidApp && typeof androidApp.saveFile === "function") {
        try {
          // Ссылка абсолютная: системный загрузчик Android не понимает путь «/api/…».
          const absUrl = new URL(mediaDownloadUrl(media.id), location.href).href;
          androidApp.saveFile(absUrl, name);
          toast("Сохраняем в «Загрузки»…");
          return true;
        } catch (_) {}
      }
      try {
        const res = await fetch(mediaDownloadUrl(media.id));
        if (!res.ok) throw new Error(String(res.status));
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = name;
        a.style.display = "none";
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 8000);
        toast("Сохранено: " + name);
        return true;
      } catch (_) {
        if (androidApp) toast("Нажми и удерживай фото → «Сохранить изображение»");
        else toast("Не удалось сохранить");
        return false;
      }
    }

    async function copyText(text) {
      if (!text) return;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
          toast("Текст скопирован");
          return;
        }
      } catch (_) {}
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
        toast("Текст скопирован");
      } catch (_) {
        toast("Не удалось скопировать");
      }
    }

    function resizePhotoFile(file, maxSide = 1600, quality = 0.82) {
      return new Promise((resolve, reject) => {
        const blobUrl = URL.createObjectURL(file);
        const img = new Image();
        img.onload = () => {
          try {
            let w = img.naturalWidth, h = img.naturalHeight;
            const k = Math.min(1, maxSide / Math.max(w, h));
            w = Math.max(1, Math.round(w * k));
            h = Math.max(1, Math.round(h * k));
            const canvas = document.createElement("canvas");
            canvas.width = w;
            canvas.height = h;
            canvas.getContext("2d").drawImage(img, 0, 0, w, h);
            URL.revokeObjectURL(blobUrl);
            resolve({ dataUrl: canvas.toDataURL("image/jpeg", quality), width: w, height: h });
          } catch (err) {
            URL.revokeObjectURL(blobUrl);
            reject(err);
          }
        };
        img.onerror = () => {
          URL.revokeObjectURL(blobUrl);
          reject(new Error("Не удалось прочитать картинку"));
        };
        img.src = blobUrl;
      });
    }

    // Загрузка файла: тело запроса — сам файл, без base64 (20 МБ = 20 МБ).
    async function uploadChatFile(chatId, blob, params) {
      const res = await fetch(`/api/chats/${chatId}/files?${params.toString()}`, {
        method: "POST",
        headers: {
          Authorization: "Bearer " + (state.token || ""),
          "Content-Type": "application/octet-stream",
        },
        body: blob,
      });
      const data = await res.json().catch(() => null);
      if (res.status === 401) { logout(); throw new Error("Сессия истекла, войди заново"); }
      if (!res.ok) throw new Error((data && data.detail) || "Файл не отправился");
      return data;
    }

    ctx.media = { fmtSize, mediaExt, mediaFileName, mediaDownloadUrl, saveMedia, copyText,
                  resizePhotoFile, uploadChatFile };
  }

  (window.SynModules = window.SynModules || []).push({ name: "media", install });
})();
