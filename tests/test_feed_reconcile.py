"""6.49: «потерянные» свежие посты Telegram-каналов возвращаются в канал.

Прошлая версия (до 6.48) брала в канал 3 самых свежих поста за заход, а остальные новые помечала
в feed_items увиденными НАВСЕГДА. После установки 6.48 такие посты всё ещё не появлялись: они
числились увиденными. 6.49 один раз на источник сверяет окно t.me/s с каналом и снимает метку
с тех постов, которых в канале нет.

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_feed_reconcile.py
"""
import importlib.util
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-feed-reconcile-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "feed-reconcile-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)
os.environ.pop("TG_RECONCILE_MAX_AGE", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)


def post(pid, age_min=0):
    ts = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - age_min * 60))
    return ('<div class="tgme_widget_message js-widget_message" data-post="lost_chan/%d">'
            '<div class="tgme_widget_message_text js-message_text">свежий пост номер %d</div>'
            '<a class="tgme_widget_message_date" href="https://t.me/lost_chan/%d">'
            '<time datetime="%s" class="time">03:04</time></a></div>' % (pid, pid, pid, ts))


def reset_channel(conn, chat_id):
    conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM feed_items WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM feed_retries WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM settings WHERE key LIKE 'tg_reconcile%'")


def add_source(conn, source, channel_key, chat):
    conn.execute("DELETE FROM tg_sources WHERE source = ? AND channel_key = ?", (source, channel_key))
    conn.execute(
        "INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) VALUES (?,?,?,?,1)",
        (source, channel_key, chat["created_by"], 1))


def mark_seen(conn, keys, chat_id):
    now = int(time.time())
    for key in keys:
        conn.execute("INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                     (key, chat_id, now))


def channel_posts(chat_id):
    with srv.closing(srv.db()) as conn:
        rows = conn.execute("SELECT text FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()
    out = []
    for r in rows:
        t = r["text"] or ""
        out.append(t.split("номер ")[1].split(" ")[0] if "номер " in t else t)
    return out


def main() -> int:
    res = []
    win = "".join(post(i, age_min=(20 - i)) for i in range(1, 21))  # окно из 20 свежих постов
    old = ('<div class="tgme_widget_message js-widget_message" data-post="old_chan/1">'
           '<div class="tgme_widget_message_text js-message_text">древний пост</div>'
           '<a class="tgme_widget_message_date" href="https://t.me/old_chan/1">'
           '<time datetime="2025-01-01T00:00:00+00:00" class="time">00:00</time></a></div>')
    pages = []

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        if url.startswith("https://t.me/s/lost_chan"):
            return pages[0].encode("utf-8")
        if url.startswith("https://t.me/s/old_chan"):
            return old.encode("utf-8")
        raise OSError("unexpected url " + url)

    with srv.closing(srv.db()) as conn:
        chat = conn.execute(
            "SELECT id, created_by FROM chats WHERE is_channel = 1 AND channel_key = 'news'").fetchone()
    chat_id = chat["id"]

    def clean():
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("DELETE FROM tg_sources")
            reset_channel(conn, chat_id)

    old_fetch = srv._fetch_bytes
    srv._fetch_bytes = fake_fetch
    try:
        # ---------- 1. как было: старый сервер оставил 18..20 в канале, а 1..17 пометил увиденными ----------
        clean()
        with srv.closing(srv.db()) as conn, conn:
            add_source(conn, "lost_chan", "news", chat)
            for i in (18, 19, 20):
                conn.execute(
                    "INSERT INTO messages (chat_id, user_id, text, created_at, tg_source) VALUES (?,?,?,?,?)",
                    (chat_id, chat["created_by"], "свежий пост номер %d" % i, int(time.time()), "lost_chan"))
            mark_seen(conn, ["https://t.me/lost_chan/%d#news" % i for i in range(1, 21)], chat_id)
        pages[:] = [win]
        posted = srv._tg_cycle()
        got = channel_posts(chat_id)
        res.append(("6.49: потерянные свежие посты 1..17 вернулись в канал — все и по порядку",
                    posted == 17 and got == ["18", "19", "20"] + [str(i) for i in range(1, 18)]))
        res.append(("уже лежавшие в канале 18..20 не задублировались",
                    got.count("18") == 1 and got.count("19") == 1 and got.count("20") == 1))

        posted = srv._tg_cycle()
        res.append(("повторный заход — ничего не дублируется", posted == 0 and channel_posts(chat_id) == got))

        with srv.closing(srv.db()) as conn:
            mark = conn.execute("SELECT value FROM settings WHERE key = ?",
                                ("tg_reconcile_6_49:news:lost_chan",)).fetchone()
        res.append(("отметка «сверено» записана — одноразово на источник", mark is not None))

        # ---------- 2. новые посты после 6.49 приходят как обычно ----------
        pages[:] = ["".join(post(i, age_min=(10 - i)) for i in range(6, 26))]  # 21..25 новые
        posted = srv._tg_cycle()
        res.append(("новые посты 21..25 после сверки приходят нормально",
                    posted == 5 and channel_posts(chat_id)[-5:] == [str(i) for i in range(21, 26)]))

        # ---------- 3. древности не воскрешаем ----------
        clean()
        with srv.closing(srv.db()) as conn, conn:
            add_source(conn, "old_chan", "news", chat)
            mark_seen(conn, ["https://t.me/old_chan/1#news"], chat_id)
        posted = srv._tg_cycle()
        res.append(("пост старше TG_RECONCILE_MAX_AGE (2025 год) не возвращается",
                    posted == 0 and "древний пост" not in channel_posts(chat_id)))

        # ---------- 4. пост, опубликованный ещё ДО 6.43 (tg_source пуст), узнаём по тексту ----------
        clean()
        with srv.closing(srv.db()) as conn, conn:
            add_source(conn, "lost_chan", "news", chat)
            conn.execute(
                "INSERT INTO messages (chat_id, user_id, text, created_at, tg_source) VALUES (?,?,?,?,NULL)",
                (chat_id, chat["created_by"], "свежий пост номер 20", int(time.time())))
            mark_seen(conn, ["https://t.me/lost_chan/%d#news" % i for i in range(1, 21)], chat_id)
        pages[:] = [win]
        posted = srv._tg_cycle()
        got = channel_posts(chat_id)
        res.append(("пост без tg_source (старая публикация) не дублируется — сверка по тексту",
                    posted == 19 and got.count("20") == 1 and len(got) == 20))

        # ---------- 5. пустой новый источник: первый заход как раньше — 10 самых свежих ----------
        clean()
        with srv.closing(srv.db()) as conn, conn:
            add_source(conn, "lost_chan", "news", chat)
        pages[:] = [win]
        posted = srv._tg_cycle()
        got = channel_posts(chat_id)
        res.append(("первый заход на пустом канале: 10 самых свежих (11..20), хвост 1..10 не публикуется",
                    posted == 10 and got == [str(i) for i in range(11, 21)]))
        posted = srv._tg_cycle()
        res.append(("и хвост первого захода не возвращается сверкой (метка «сверено» уже стоит)",
                    posted == 0 and channel_posts(chat_id) == got))
    finally:
        srv._fetch_bytes = old_fetch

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
