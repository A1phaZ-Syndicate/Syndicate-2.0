"""6.41: картинка из поста не скачалась с первого раза — пост НЕ считается опубликованным
и в следующий заход приезжает целиком (с картинкой), а не остаётся без неё навсегда.

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_feed_retry.py
"""
import importlib.util
import os
import struct
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-feed-retry-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "feed-retry-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
       + struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0) + struct.pack(">I", 0))


def widget_html(pid: int) -> str:
    return ('<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" '
            'data-post="retry_chan/%d"><div class="tgme_widget_message_bubble">'
            '<a class="tgme_widget_message_photo_wrap" href="https://t.me/retry_chan/%d" '
            'style="width:800px;background-image:url(\'https://cdn.example.com/p%d.jpg\')"></a>'
            '<div class="tgme_widget_message_text js-message_text">Пост %d</div>'
            '<a class="tgme_widget_message_date" href="https://t.me/retry_chan/%d">'
            '<time datetime="2026-01-02T03:04:05+00:00" class="time">03:04</time></a>'
            '</div></div></div>' % (pid, pid, pid, pid, pid))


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
            "VALUES (?,?,?,?,1)", ("retry_chan", "news", chat["created_by"], 1))
        chat_id = chat["id"]
        before = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                              (chat_id,)).fetchone()[0]

    state = {"cdn_fail": 2, "cdn_calls": 0}

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        if url.startswith("https://t.me/s/"):
            return widget_html(1).encode("utf-8")
        if url.startswith("https://cdn.example.com/"):
            state["cdn_calls"] += 1
            if state["cdn_fail"] > 0:
                state["cdn_fail"] -= 1
                raise OSError("сеть моргнула")
            return PNG
        raise OSError("unexpected url " + url)

    real_fetch = srv._fetch_bytes
    srv._fetch_bytes = fake_fetch
    try:
        first = srv._tg_cycle()
        with srv.closing(srv.db()) as conn:
            keys1 = {r["url"] for r in conn.execute("SELECT url FROM feed_items").fetchall()}
            msgs1 = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                 (chat_id,)).fetchone()[0] - before
        res.append(("сбой скачивания: пост не опубликован и не помечен увиденным (повторим)",
                    first == 0 and msgs1 == 0
                    and "https://t.me/retry_chan/1#news" not in keys1))

        second = srv._tg_cycle()
        with srv.closing(srv.db()) as conn:
            row = conn.execute("SELECT media_id, text FROM messages WHERE chat_id = ? "
                               "ORDER BY id DESC LIMIT 1", (chat_id,)).fetchone()
            msgs2 = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                 (chat_id,)).fetchone()[0] - before
            keys2 = {r["url"] for r in conn.execute("SELECT url FROM feed_items").fetchall()}
            retries = conn.execute("SELECT COUNT(*) FROM feed_retries").fetchone()[0]
        res.append(("следующий заход: пост приехал с картинкой, подпись на месте",
                    second == 1 and msgs2 == 1 and row is not None
                    and row["media_id"] is not None and row["text"] == "Пост 1"))
        res.append(("после успеха пост помечен опубликованным, счётчик попыток очищен",
                    "https://t.me/retry_chan/1#news" in keys2 and retries == 0))

        third = srv._tg_cycle()
        res.append(("повторного дубля нет", third == 0))

        # попытки кончились — сдаёмся, но пост не теряется: уходит хотя бы подпись
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("DELETE FROM tg_sources")
            conn.execute("DELETE FROM feed_items")
            conn.execute("DELETE FROM feed_retries")
            conn.execute(
                "INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
                "VALUES (?,?,?,?,1)", ("retry_chan", "news", 1, 1))
            chat2 = conn.execute("SELECT id FROM chats WHERE channel_key = 'news' AND is_channel = 1").fetchone()["id"]
            before2 = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                   (chat2,)).fetchone()[0]
        state["cdn_fail"] = 999
        old_limit = srv.FEED_MEDIA_RETRY_LIMIT
        srv.FEED_MEDIA_RETRY_LIMIT = 2
        try:
            srv._tg_cycle()
            srv._tg_cycle()
            with srv.closing(srv.db()) as conn:
                rows = conn.execute("SELECT text, media_id FROM messages WHERE chat_id = ? "
                                    "ORDER BY id", (chat2,)).fetchall()
                n = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                 (chat2,)).fetchone()[0] - before2
        finally:
            srv.FEED_MEDIA_RETRY_LIMIT = old_limit
        last = rows[-1] if rows else None
        res.append(("попытки кончились: пост сдался без картинки, но с подписью",
                    n == 1 and last is not None and last["text"] == "Пост 1"
                    and last["media_id"] is None))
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
