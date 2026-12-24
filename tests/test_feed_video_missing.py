"""6.47: «Media is too big» из Telegram — не картинка в тематическом канале.

t.me/s для больших видео отдаёт только кадр-обложку: в блоке video_player нет <video src>,
а вместо плеера — «Media is too big». Раньше этот кадр сохранялся как обычное фото, и в канале
видео выглядело статичной картинкой. Теперь обложка НЕ сохраняется, а в подпись поста добавляется
«▶ Видео — смотреть в Telegram: <ссылка на пост>». Большие видео в альбоме с фото тоже не теряются.

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_feed_video_missing.py
"""
import importlib.util
import os
import struct
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-feed-video-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "feed-video-missing-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG_TINY = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
            + struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0) + struct.pack(">I", 0))
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 60
NOTE = "▶ Видео — смотреть в Telegram: "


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


def big_video_block(pid, thumbname):
    """Как у t.me/s для видео, которое не влезает в веб-превью: <video src> нет, только обложка."""
    return ('<a class="tgme_widget_message_video_player not_supported js-message_video_player" '
            'href="https://t.me/demo_chan/%d">'
            '<i class="tgme_widget_message_video_thumb" style="background-image:url(\'https://cdn.example.com/%s\')"></i>'
            '<div class="tgme_widget_message_video_wrap" style="width:720px;padding-top:133.33333333333%%">'
            '</div>'
            '<div class="message_video_play js-message_video_play"></div>'
            '<time class="message_video_duration js-message_video_duration">1:28</time>'
            '<div class="message_media_not_supported_wrap"><div class="message_media_not_supported">'
            '<div class="message_media_not_supported_label">Media is too big</div>'
            '<span class="message_media_view_in_telegram">VIEW IN TELEGRAM</span>'
            '</div></div></a>' % (pid, thumbname))


def video_block(pid, vname, thumbname):
    return ('<a class="tgme_widget_message_video_player js-message_video_player" '
            'href="https://t.me/demo_chan/%d">'
            '<i class="tgme_widget_message_video_thumb" style="background-image:url(\'https://cdn.example.com/%s\')"></i>'
            '<div class="tgme_widget_message_video_wrap" style="width:1920px;padding-top:100%%">'
            '<video src="https://cdn.example.com/%s?token=abc" class="tgme_widget_message_video js-message_video"'
            ' width="100%%" height="100%%"></video></div>'
            '<time class="message_video_duration js-message_video_duration">0:06</time></a>'
            % (pid, thumbname, vname))


def widget_html():
    return "".join([
        # 1: текст + большое видео (файла нет в превью)
        post(1, "Пост с большим видео", big_video_block(1, "big1.jpg")),
        # 2: только большое видео, без подписи
        post(2, "", big_video_block(2, "big2.jpg")),
        # 3: большое видео + фото в одном посте
        post(3, "Обложка и фото", big_video_block(3, "big3.jpg") + photo(3, "p3.jpg")),
        # 4: обычное видео — должно остаться видео
        post(4, "", video_block(4, "v4.mp4", "t4.jpg")),
        # 5: два больших видео в одном посте — ссылка в подписи одна
        post(5, "", big_video_block(5, "big5a.jpg") + big_video_block(5, "big5b.jpg")),
    ])


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(name):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                              "display_name": name.title()}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"], data["token"]

    ha, anna, ta = reg("anna")
    hb, boris, tb = reg("A1phaZ")   # стартовый админ — есть доступ к /api/admin/tg-sources
    chats = c.get("/api/chats", headers=ha).json()
    news = next(ch for ch in chats if ch.get("is_channel") and "Новости" in ch["title"])

    # ---------- 1. разбор: у большого видео есть только обложка, файла нет ----------
    posts = {p["id"]: p for p in srv._tg_posts(widget_html(), "demo_chan")}
    m1 = posts[1]["media"]
    res.append(("разбор: большое видео — kind=video, url пустой, thumb = кадр-обложка",
                len(m1) == 1 and m1[0]["kind"] == "video" and m1[0]["url"] == ""
                and m1[0]["thumb"] == "https://cdn.example.com/big1.jpg"))
    res.append(("разбор: у большого видео нет post['video'] и post['image']",
                posts[1]["video"] == "" and posts[1]["image"] == ""))
    res.append(("разбор: обычное видео по-прежнему с файлом и обложкой",
                posts[4]["video"] == "https://cdn.example.com/v4.mp4?token=abc"
                and posts[4]["media"][0]["thumb"] == "https://cdn.example.com/t4.jpg"))

    # ---------- 2. подготовка канала и подмена сети ----------
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM tg_sources")
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (news["id"],))
        conn.execute("DELETE FROM feed_items")

    fetch_log = []

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        fetch_log.append(url)
        if url.startswith("https://t.me/s/"):
            return widget_html().encode("utf-8")
        if url.startswith("https://cdn.example.com/"):
            name = url.rsplit("/", 1)[-1].split("?")[0]
            if name.startswith("big"):
                return PNG_TINY          # обложка была бы «скачана», если бы код её сохранял
            if name == "p3.jpg" or name == "t4.jpg":
                return PNG_TINY
            if name == "v4.mp4":
                return MP4
            raise OSError("нет файла " + name)
        raise OSError("unexpected url " + url)

    real_fetch = srv._fetch_bytes
    srv._fetch_bytes = fake_fetch
    try:
        r = c.post("/api/admin/tg-sources", headers=hb, json={"source": "demo_chan", "channel_key": "news"})
        res.append(("правило demo_chan → Новости добавлено", r.status_code == 200))
        posted = srv._tg_cycle()
        res.append(("цикл: 5 постов опубликовано (включая посты без подписи)", posted == 5))

        with srv.closing(srv.db()) as conn:
            rows = conn.execute(
                "SELECT m.id, m.text, m.media_id, md.mime, md.size AS msize FROM messages m "
                "LEFT JOIN media md ON md.id = m.media_id WHERE m.chat_id = ? ORDER BY m.id",
                (news["id"],)).fetchall()
            msgs = [dict(r) for r in rows]
            mmedia = {}
            for m in msgs:
                mmedia[m["id"]] = [r["mime"] for r in conn.execute(
                    "SELECT md.mime FROM message_media mm JOIN media md ON md.id = mm.media_id "
                    "WHERE mm.message_id = ? ORDER BY mm.position", (m["id"],)).fetchall()]

        by_text = lambda needle: [m for m in msgs if needle in (m["text"] or "")]
        post1 = by_text("Пост с большим видео")
        res.append(("пост «текст + большое видео»: текст сохранён и добавлена ссылка на пост в Telegram",
                    len(post1) == 1 and post1[0]["media_id"] is None
                    and post1[0]["text"] == "Пост с большим видео\n\n" + NOTE + "https://t.me/demo_chan/1"))
        post2 = [m for m in msgs if m["text"] == NOTE + "https://t.me/demo_chan/2"]
        res.append(("пост только с большим видео (без подписи) вышел со ссылкой, без картинки",
                    len(post2) == 1 and post2[0]["media_id"] is None))
        post3 = by_text("Обложка и фото")
        res.append(("большое видео + фото: фото на месте, в подписи — ссылка на видео",
                    len(post3) == 1 and post3[0]["mime"] == "image/png"
                    and post3[0]["text"] == "Обложка и фото\n\n" + NOTE + "https://t.me/demo_chan/3"))
        post4 = [m for m in msgs if m["mime"] == "video/mp4"]
        res.append(("обычное видео осталось видео (video/mp4), без добавок в подписи",
                    len(post4) == 1 and post4[0]["text"] == "" and post4[0]["media_id"] is not None))
        post5 = by_text("https://t.me/demo_chan/5")
        res.append(("два больших видео в одном посте — одна ссылка в подписи",
                    len(post5) == 1 and post5[0]["text"].count(NOTE) == 1
                    and post5[0]["text"] == NOTE + "https://t.me/demo_chan/5"))
        res.append(("обложки больших видео как картинки не скачивались и не сохранялись",
                    not any("big" in u for u in fetch_log)
                    and not any(m["media_id"] and m["mime"] == "image/png" and m["msize"] == len(PNG_TINY)
                                and m["text"] == "" for m in msgs)))
        res.append(("повторный цикл ничего не дублирует (посты помечены увиденными)", srv._tg_cycle() == 0))
    finally:
        srv._fetch_bytes = real_fetch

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
