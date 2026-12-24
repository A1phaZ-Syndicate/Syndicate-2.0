"""Вложения постов Telegram (6.38): все фото альбома, видео + кадр-превью, посты без подписи,
и фото больше 2 МБ — раньше _fetch_bytes читал ровно 2 МБ и картинка сохранялась обрезанной.

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_feed_media.py
"""
import importlib.util
import os
import struct
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-feed-media-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "feed-media-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG_TINY = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
            + struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0) + struct.pack(">I", 0))
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 60


def png_of(size: int, w: int = 640, h: int = 480) -> bytes:
    head = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
            + struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0) + struct.pack(">I", 0))
    return head + b"\x00" * (size - len(head))


def photo(pid, name):
    return ('<a class="tgme_widget_message_photo_wrap" href="https://t.me/demo_chan/%d" '
            'style="width:800px;background-image:url(\'https://cdn.example.com/%s\')"></a>' % (pid, name))


def post(pid, text, inner=""):
    return ('<div class="tgme_widget_message_wrap js-widget_message_wrap">'
            '<div class="tgme_widget_message js-widget_message" data-post="demo_chan/%d">'
            '<div class="tgme_widget_message_bubble">%s'
            '<div class="tgme_widget_message_text js-message_text" dir="auto">%s</div>'
            '<a class="tgme_widget_message_date" href="https://t.me/demo_chan/%d">'
            '<time datetime="2026-01-02T03:04:05+00:00" class="time">03:04</time></a>'
            '</div></div></div>' % (pid, inner, text or "", pid))


def video_block(vname, thumbname):
    return ('<a class="tgme_widget_message_video_player js-message_video_player" href="https://t.me/demo_chan/3">'
            '<i class="tgme_widget_message_video_thumb" style="background-image:url(\'https://cdn.example.com/%s\')"></i>'
            '<div class="tgme_widget_message_video_wrap" style="width:1920px;padding-top:100%%">'
            '<video src="https://cdn.example.com/%s?token=abc" class="tgme_widget_message_video js-message_video"'
            ' width="100%%" height="100%%"></video></div>'
            '<time class="message_video_duration js-message_video_duration">0:06</time></a>'
            % (thumbname, vname))


def widget_html():
    return "".join([
        post(1, "Первый пост", photo(1, "one.jpg")),
        post(2, "Альбом из двух", photo(2, "album1.jpg") + photo(2, "album2.jpg")),
        post(3, "", video_block("v3.mp4", "thumb3.jpg")),
        post(4, "", photo(4, "only.jpg")),
        # 5: пост с цитатой-фото (из цитаты картинку не берём) и фото 2.5 МБ
        post(5, "Большое фото", (
            '<a class="tgme_widget_message_reply" href="https://t.me/demo_chan/1">'
            '<div class="tgme_widget_message_text js-message_text">это цитата, не берём</div>'
            + photo(1, "reply.jpg") + '</a>' + photo(5, "big.jpg"))),
        # 6: большое видео (не влезет) — останется кадр-превью картинкой
        post(6, "Видео не влезло", video_block("v6.mp4", "thumb6.jpg")),
    ])


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(name):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                              "display_name": name.title()}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"], data["token"]

    ha, anna, ta = reg("anna")
    hb, boris, tb = reg("A1phaZ")   # логин из стартовых админов — есть доступ к /api/admin/tg-sources
    hc, carol, tc = reg("carol")
    chats = c.get("/api/chats", headers=ha).json()
    news = next(ch for ch in chats if ch.get("is_channel") and "Новости" in ch["title"])

    # ---------- 1. _video_type / gif ----------
    res.append(("_video_type: mp4, webm, mov, ogg",
                srv._video_type(MP4) == "video/mp4"
                and srv._video_type(b"\x1a\x45\xdf\xa3" + b"\x00" * 16) == "video/webm"
                and srv._video_type(b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 8) == "video/quicktime"
                and srv._video_type(b"OggS" + b"\x00" * 16) == "video/ogg"))
    res.append(("_video_type не путает картинку с видео и наоборот",
                srv._video_type(PNG_TINY) is None and srv._image_type(MP4) is None))
    res.append(("_image_type узнаёт GIF", srv._image_type(b"GIF89a" + b"\x00" * 20) == "image/gif"))
    res.append(("_media_mime: картинка и видео по содержимому",
                srv._media_mime(PNG_TINY) == "image/png" and srv._media_mime(MP4) == "video/mp4"))

    # ---------- 2. разбор t.me: фото, альбом, видео, превью, без цитаты ----------
    posts = srv._tg_posts(widget_html(), "demo_chan")
    by_id = {p["id"]: p for p in posts}
    res.append(("разбор: 6 постов, включая посты без подписи (видео и фото)", len(posts) == 6))
    res.append(("разбор: у альбома оба фото", by_id[2]["images"] == [
        "https://cdn.example.com/album1.jpg", "https://cdn.example.com/album2.jpg"]))
    res.append(("разбор: у видео ссылка на mp4 и кадр-превью",
                by_id[3]["video"] == "https://cdn.example.com/v3.mp4?token=abc"
                and by_id[3]["image"] == "https://cdn.example.com/thumb3.jpg"))
    res.append(("разбор: фото из цитаты ответа не попало в пост",
                by_id[5]["images"] == ["https://cdn.example.com/big.jpg"]
                and all("reply.jpg" not in u for u in by_id[5]["images"])))

    # ---------- 3. скачивание без обрезки (реальный _fetch_bytes с подменой urlopen) ----------
    big_blob = png_of(2_500_000)

    class FakeResp:
        def __init__(self, data):
            self.data = data

        def read(self, n=-1):
            return self.data if n is None or n < 0 else self.data[:n]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    real_urlopen = urllib.request.urlopen
    urllib.request.urlopen = lambda req, timeout=None: FakeResp(big_blob)
    try:
        got = srv._fetch_bytes("https://cdn.example.com/big.jpg", timeout=5)
    finally:
        urllib.request.urlopen = real_urlopen
    res.append(("_fetch_bytes отдаёт файл 2.5 МБ целиком (раньше резал на 2 000 000)", got == big_blob))
    old_cap = srv.FEED_FETCH_MAX_BYTES
    srv.FEED_FETCH_MAX_BYTES = 1000
    urllib.request.urlopen = lambda req, timeout=None: FakeResp(b"\x00" * 2000)
    too_big = False
    try:
        srv._fetch_bytes("https://cdn.example.com/huge.bin", timeout=5)
    except ValueError:
        too_big = True
    finally:
        urllib.request.urlopen = real_urlopen
        srv.FEED_FETCH_MAX_BYTES = old_cap
    res.append(("_fetch_bytes: файл больше лимита — честная ошибка, а не обрезанный файл", too_big))

    # ---------- 4. цикл: вложения попадают в канал ----------
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM tg_sources")
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (news["id"],))
        conn.execute("DELETE FROM feed_items")
    files = {
        "one.jpg": PNG_TINY, "album1.jpg": PNG_TINY, "album2.jpg": png_of(200, 32, 32),
        "only.jpg": PNG_TINY, "big.jpg": big_blob,
        "thumb3.jpg": PNG_TINY, "thumb6.jpg": PNG_TINY,
        "v3.mp4": MP4, "v6.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 5000,
    }

    fetch_log = []

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        fetch_log.append(url)
        if url.startswith("https://t.me/s/"):
            return widget_html().encode("utf-8")
        if url.startswith("https://cdn.example.com/"):
            name = url.rsplit("/", 1)[-1].split("?")[0]
            if name in files:
                return files[name]
            raise OSError("нет файла " + name)
        raise OSError("unexpected url " + url)

    old_timeout_max = srv.FEED_VIDEO_MAX_BYTES
    srv.FEED_VIDEO_MAX_BYTES = 2000    # v3 (88 байт) влезает, v6 (5 КБ) — нет
    srv._fetch_bytes = fake_fetch
    real_fetch = fake_fetch
    try:
        r = c.post("/api/admin/tg-sources", headers=hb, json={"source": "demo_chan", "channel_key": "news"})
        res.append(("правило demo_chan → Новости добавлено", r.status_code == 200))
        posted = srv._tg_cycle()
        # 6.43: альбом из нескольких фото/видео — ОДНО сообщение-пост, как в источнике.
        # 6.47: видео не влезло в лимит — больше НЕ превью-картинкой: пост ждёт повтора (см. раздел 7).
        # 1 (фото) + 1 (альбом из 2 фото одним сообщением) + 1 (видео) + 1 (фото без подписи)
        # + 1 (большое фото) = 5; пост 6 (видео не влезло) — на повтор
        res.append(("цикл: 5 сообщений (альбом — одним постом, видео, посты без подписи; видео не влезло — ждёт повтора)",
                    posted == 5))

        with srv.closing(srv.db()) as conn:
            rows = conn.execute(
                "SELECT m.id, m.text, m.media_id, md.mime, md.size AS msize FROM messages m "
                "LEFT JOIN media md ON md.id = m.media_id WHERE m.chat_id = ? ORDER BY m.id",
                (news["id"],)).fetchall()
            msgs = [dict(r) for r in rows]
        res.append(("в канале 5 сообщений с вложениями", len(msgs) == 5 and all(m["media_id"] for m in msgs)))
        video_msgs = [m for m in msgs if (m["mime"] or "").startswith("video/")]
        res.append(("видео-пост без подписи сохранён видео (video/mp4)", len(video_msgs) == 1
                    and video_msgs[0]["mime"] == "video/mp4" and video_msgs[0]["msize"] == len(MP4)
                    and video_msgs[0]["text"] == ""))
        with srv.closing(srv.db()) as conn:
            album_msg = conn.execute(
                "SELECT m.id, m.text, COUNT(mm.media_id) AS cnt FROM messages m "
                "JOIN message_media mm ON mm.message_id = m.id WHERE m.chat_id = ? "
                "GROUP BY m.id", (news["id"],)).fetchall()
            only_photo = [m for m in msgs if (m["mime"] or "").startswith("image/") and m["msize"] == len(PNG_TINY)
                          and m["text"] == ""]
            album_w = [r["width"] for r in conn.execute(
                "SELECT md.width FROM message_media mm JOIN media md ON md.id = mm.media_id "
                "WHERE mm.message_id = ? ORDER BY mm.position", (album_msg[0]["id"],)).fetchall()] if album_msg else []
        res.append(("альбом из двух фото — ОДНО сообщение с подписью и двумя вложениями по порядку (640×480, 32×32)",
                    len(album_msg) == 1 and album_msg[0]["cnt"] == 2
                    and album_msg[0]["text"] == "Альбом из двух" and album_w == [640, 32]))
        res.append(("пост только с фото (без подписи) опубликован", len(only_photo) == 1))
        res.append(("видео не влезло в лимит — картинкой не подменяется (поста в канале пока нет)",
                    not any(m["text"] == "Видео не влезло" for m in msgs)
                    and not any("thumb6" in u for u in fetch_log)))
        big_rows = [m for m in msgs if m["msize"] == len(big_blob)]
        res.append(("большое фото 2.5 МБ сохранено целиком", len(big_rows) == 1))
        with srv.closing(srv.db()) as conn:
            mrow = conn.execute("SELECT width, height FROM media WHERE id = ?",
                                (big_rows[0]["media_id"],)).fetchone()
            mpath = srv._media_path(big_rows[0]["media_id"])
            on_disk = os.path.getsize(mpath)
        res.append(("размеры большого фото разобраны, файл на диске не обрезан",
                    mrow["width"] == 640 and mrow["height"] == 480 and on_disk == len(big_blob)))

        # ---------- 5. видео отдаётся плееру: inline, video/mp4, Range → 206 ----------
        vid = video_msgs[0]
        g = c.get(f"/api/media/{vid['media_id']}?token=" + ta)
        res.append(("видео участнику: 200, video/mp4, inline (не attachment)",
                    g.status_code == 200 and g.headers.get("content-type", "").startswith("video/mp4")
                    and "inline" in (g.headers.get("content-disposition") or "")
                    and g.content == MP4))
        g2 = c.get(f"/api/media/{vid['media_id']}?token=" + ta,
                   headers={"Range": "bytes=0-7"})
        res.append(("видео с Range-запросом (перемотка): 206 и кусок файла",
                    g2.status_code == 206 and g2.content == MP4[:8]
                    and (g2.headers.get("content-range") or "").startswith("bytes 0-7/")))
        g3 = c.get(f"/api/media/{vid['media_id']}?download=1&token=" + ta)
        res.append(("видео с download=1 — файлом (attachment)", g3.status_code == 200
                    and "attachment" in (g3.headers.get("content-disposition") or "")))
        # carol отписалась от канала — ей видео недоступно
        c.post(f"/api/chats/{news['id']}/leave", headers=hc)
        res.append(("видео постороннему — 403", c.get(
            f"/api/media/{vid['media_id']}?token=" + tc).status_code == 403))

        # ---------- 6. сообщение несёт kind=video, а чат — «Видео» в превью ----------
        hist = c.get(f"/api/chats/{news['id']}/messages", headers=ha).json()
        vmsg = next(m for m in hist if (m.get("media") or {}).get("kind") == "video")
        res.append(("в ленте у сообщения media.kind = video", vmsg["media"]["mime"] == "video/mp4"))
        res.append(("_message_preview для видео — «Видео»",
                    srv._message_preview("", vmsg["media"]) == "Видео"))

        # ---------- 7. 6.47: видео так и не скачалось — пост со ссылкой, а не картинкой ----------
        for _ in range(srv.FEED_MEDIA_RETRY_LIMIT):
            srv._tg_cycle()
        with srv.closing(srv.db()) as conn:
            rows = conn.execute(
                "SELECT m.id, m.text, m.media_id, md.mime FROM messages m "
                "LEFT JOIN media md ON md.id = m.media_id WHERE m.chat_id = ? ORDER BY m.id",
                (news["id"],)).fetchall()
            link_msgs = [dict(r) for r in rows if "Видео не влезло" in (r["text"] or "")]
        res.append(("видео не скачалось за все попытки — пост ушёл текстом со ссылкой на Telegram, без картинки",
                    len(link_msgs) == 1 and link_msgs[0]["media_id"] is None
                    and link_msgs[0]["text"].startswith("Видео не влезло")
                    and ("▶ Видео — смотреть в Telegram: https://t.me/demo_chan/6"
                         in link_msgs[0]["text"])))
        res.append(("обложку нескачанного видео как картинку не качали",
                    not any("thumb6" in u for u in fetch_log)))
    finally:
        srv._fetch_bytes = real_fetch
        srv.FEED_VIDEO_MAX_BYTES = old_timeout_max

    failed = 0
    for name, ok in res:
        print(("OK   " if ok else "FAIL ") + name)
        if not ok:
            failed += 1
    print()
    if failed:
        print(f"ПРОВАЛЕНО: {failed} из {len(res)}")
        return 1
    print(f"ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: {len(res)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
