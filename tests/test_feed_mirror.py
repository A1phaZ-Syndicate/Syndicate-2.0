"""6.51: «всё равно не загружает посты» — t.me с сервера не отвечает, посты берутся через RSS-мост.

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_feed_mirror.py
"""
import html
import importlib.util
import os
import struct
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-feed-mirror-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "feed-mirror-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
       + struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0) + struct.pack(">I", 0))
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
NAME = "mirror_chan"


def rss_xml(name: str) -> bytes:
    """Ответ моста как у tg.i-c-a.su/rss/<канал>: описание — HTML, экранированный в XML."""
    def item(pid: int, text: str, media_href: str) -> str:
        thumb = f"https://tg.i-c-a.su/media/{name}/{pid}/preview/thumb.jpeg"
        inner = (f'<a href="{media_href}" target="_blank" rel="nofollow">'
                 f'<img src="{thumb}" style="max-width:100%"/></a><br/><br/>{text}')
        return ("<item><title>[Photo] %s</title><description>%s</description>"
                "<pubDate>Tue, 02 Jan 2026 03:04:05 +0000</pubDate><link>https://t.me/%s/%d</link>"
                "<guid>https://t.me/%s/%d</guid></item>"
                % (text, html.escape(inner, quote=False), name, pid, name, pid))
    items = (item(1, "Пост 1", f"https://tg.i-c-a.su/media/{name}/1/111.jpg")
             + item(2, "Пост 2", f"https://tg.i-c-a.su/media/{name}/2/222.mp4"))
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            "<title>%s</title>%s</channel></rss>" % (name, items)).encode("utf-8")


def widget_html(pid: int) -> str:
    return ('<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" '
            'data-post="%s/%d"><div class="tgme_widget_message_bubble">'
            '<div class="tgme_widget_message_text js-message_text">Пост %d</div>'
            '<a class="tgme_widget_message_date" href="https://t.me/%s/%d">'
            '<time datetime="2026-01-02T03:04:05+00:00" class="time">03:04</time></a>'
            '</div></div></div>' % (NAME, pid, pid, NAME, pid))


def main() -> int:
    res = []
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM tg_sources")
        conn.execute("DELETE FROM feed_items")
        conn.execute("DELETE FROM feed_retries")
        chat = conn.execute(
            "SELECT id, created_by FROM chats WHERE is_channel = 1 AND channel_key = 'news'").fetchone()
        conn.execute(
            "INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
            "VALUES (?,?,?,?,1)", (NAME, "news", chat["created_by"], 1))
        chat_id = chat["id"]

    def msg_count() -> int:
        with srv.closing(srv.db()) as conn:
            return conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                (chat_id,)).fetchone()[0]

    state = {"tme": "fail", "mirror": "ok", "tme_calls": 0, "mirror_calls": 0}

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        if url.startswith("https://t.me/s/"):
            state["tme_calls"] += 1
            if state["tme"] == "fail":
                raise OSError("[Errno 101] Network is unreachable")
            return "".join(widget_html(i) for i in (3, 4)).encode("utf-8")
        if url.startswith(srv.TG_MIRROR_URL + "/rss/"):
            state["mirror_calls"] += 1
            if state["mirror"] == "fail":
                raise OSError("timed out")
            return rss_xml(NAME)
        if url.startswith(srv.TG_MIRROR_URL + "/media/"):
            return MP4 if url.lower().endswith(".mp4") else PNG
        raise OSError("unexpected url " + url)

    real_fetch = srv._fetch_bytes
    srv._fetch_bytes = fake_fetch
    srv._TG_MIRROR_PREFER_UNTIL = 0.0
    before = msg_count()
    try:
        # 1) t.me лежит (Network is unreachable) — посты приезжают через мост
        first = srv._tg_cycle()
        with srv.closing(srv.db()) as conn:
            rows = conn.execute("SELECT text, media_id FROM messages WHERE chat_id = ? "
                                "ORDER BY id", (chat_id,)).fetchall()
            keys1 = {r["url"] for r in conn.execute("SELECT url FROM feed_items").fetchall()}
            mimes = [r["mime"] for r in conn.execute(
                "SELECT md.mime AS mime FROM messages m JOIN media md ON md.id = m.media_id "
                "WHERE m.chat_id = ? ORDER BY m.id", (chat_id,)).fetchall()]
            err1 = conn.execute("SELECT last_error FROM tg_sources WHERE source = ?",
                                (NAME,)).fetchone()["last_error"]
        new_rows = rows[-2:]
        res.append(("t.me не ответил — оба поста приехали через мост (фото и видео)",
                    first == 2 and len(rows) == before + 2
                    and [r["text"] for r in new_rows] == ["Пост 1", "Пост 2"]
                    and all(r["media_id"] for r in new_rows)))
        res.append(("вложения сохранены: у постов фото и видео (media_id и mime на месте)",
                    mimes[-2:] == ["image/png", "video/mp4"]))
        res.append(("ключи ленты — те же t.me-ссылки, что у прямого пути",
                    f"https://t.me/{NAME}/1#news" in keys1
                    and f"https://t.me/{NAME}/2#news" in keys1))
        res.append(("ошибка источника очищена, когда мост сработал", err1 is None))
        res.append(("после моста на время предпочитаем мост (t.me не дёргаем)",
                    srv._TG_MIRROR_PREFER_UNTIL > time.time()))

        # 2) следующий заход: t.me уже не пробуем, дублей нет
        tme_before = state["tme_calls"]
        second = srv._tg_cycle()
        res.append(("повторный заход: сначала мост, t.me не трогаем, дублей нет",
                    second == 0 and state["tme_calls"] == tme_before
                    and msg_count() == before + 2))

        # 3) оба пути лежат — ошибка видна в источнике, пустых сообщений нет
        srv._TG_MIRROR_PREFER_UNTIL = 0.0
        state["mirror"] = "fail"
        srv._tg_cycle()
        with srv.closing(srv.db()) as conn:
            err2 = conn.execute("SELECT last_error FROM tg_sources WHERE source = ?",
                                (NAME,)).fetchone()["last_error"]
        res.append(("оба пути лежат — в last_error видны обе причины",
                    bool(err2) and "канал не ответил" in err2 and "мост не ответил" in err2
                    and msg_count() == before + 2))

        # 4) t.me отпустило — снова берём напрямую, без моста
        state["mirror"] = "ok"
        state["tme"] = "ok"
        third = srv._tg_cycle()
        with srv.closing(srv.db()) as conn:
            texts = [r["text"] for r in conn.execute(
                "SELECT text FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()]
        res.append(("t.me снова отвечает — посты идут напрямую, предпочтение моста снято",
                    third == 2 and texts[-2:] == ["Пост 3", "Пост 4"]
                    and srv._TG_MIRROR_PREFER_UNTIL == 0.0))
    finally:
        srv._fetch_bytes = real_fetch

    failed = [r for r in res if not r[1]]
    for name, ok in res:
        print(("OK " if ok else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else
          "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
