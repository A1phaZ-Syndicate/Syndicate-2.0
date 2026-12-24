"""6.50: «Спорт встал после 3:41 и больше не обновляется» — обновление больше не залипает навсегда.

Проверяем:
  * замок с владельцем: сторож видит, сколько его держат, и может снять (_LeasedLock);
  * сторож (_feed_watchdog_pass): снимает зависший общий цикл и замок канала, запускает заход заново;
  * бюджет времени на источник: длинная очередь вложений не держит цикл, остаток уедет следующим заходом;
  * _fetch_bytes не качает файл, если Content-Length уже больше потолка;
  * лечение недавно потерянных постов: после первой сверки 6.49 она продолжает тихо чинить
    то, что помечено увиденным недавно и в канал не доехало (но не больше TG_HEAL_MAX_TRIES раз).

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_feed_watchdog.py
"""
import importlib.util
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-feed-watchdog-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "feed-watchdog-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)


def post(pid, text=None, age_min=0):
    text = ("свежий пост номер %d" % pid) if text is None else text
    ts = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - age_min * 60))
    return ('<div class="tgme_widget_message js-widget_message" data-post="heal_chan/%d">'
            '<div class="tgme_widget_message_text js-message_text">%s</div>'
            '<a class="tgme_widget_message_date" href="https://t.me/heal_chan/%d">'
            '<time datetime="%s" class="time">03:04</time></a></div>' % (pid, text, pid, ts))


PAGES = []
PAGE_PREFIX = "https://t.me/s/heal_chan"


def fake_fetch(url, timeout=12.0, max_bytes=None):
    if url.startswith(PAGE_PREFIX):
        return PAGES[0].encode("utf-8")
    raise OSError("unexpected url " + url)


def channel_texts(chat_id):
    with srv.closing(srv.db()) as conn:
        return [r["text"] or "" for r in conn.execute(
            "SELECT text FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()]


def clean(chat_id):
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        conn.execute("DELETE FROM feed_items WHERE chat_id = ?", (chat_id,))
        conn.execute("DELETE FROM feed_retries WHERE chat_id = ?", (chat_id,))
        conn.execute("DELETE FROM settings WHERE key LIKE 'tg_heal_try%' OR key LIKE 'tg_reconcile%'")
        conn.execute("DELETE FROM tg_sources WHERE channel_key = 'news'")


def mark_seen(conn, chat_id, pids, created_at):
    for pid in pids:
        conn.execute("INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                     ("https://t.me/heal_chan/%d#news" % pid, chat_id, created_at))


def main() -> int:
    res = []
    with srv.closing(srv.db()) as conn:
        chat = conn.execute(
            "SELECT id, created_by FROM chats WHERE is_channel = 1 AND channel_key = 'news'").fetchone()
    chat_id = chat["id"]
    chat_user = chat["created_by"]
    now = int(time.time())

    # ---------- 1. _LeasedLock ----------
    lk = srv._LeasedLock()
    res.append(("замок берётся и помнит, что его держат", lk.acquire(blocking=False) and lk.held_for() >= 0))
    res.append(("занятый замок второй раз не берётся", not lk.acquire(blocking=False)))
    lk.force_release()
    res.append(("сторож снял замок — его можно взять заново", lk.acquire(blocking=False)))
    real_owner = lk._owner
    lk._owner = 111111  # как будто это «старый» владелец, который очнулся после снятия
    lk.release()
    res.append(("release старого владельца не снимает чужой замок", lk.held_for() > 0))
    lk._owner = real_owner
    lk.release()
    res.append(("свой release снимает замок", lk.held_for() == 0))

    # ---------- 2. _tg_should_stop: бюджет и просьба прервать ----------
    t0 = time.time()
    res.append(("пока время есть и сторож молчит — продолжаем", srv._tg_should_stop(t0, None) is False))
    res.append(("время бюджета вышло — останавливаемся", srv._tg_should_stop(t0, time.monotonic() - 1) is True))
    old_abort = srv._TG_ABORT_AT
    srv._TG_ABORT_AT = t0 + 5
    res.append(("сторож просил прервать этот заход — останавливаемся", srv._tg_should_stop(t0, None) is True))
    res.append(("новый заход после просьбы не трогаем", srv._tg_should_stop(t0 + 10, None) is False))
    srv._TG_ABORT_AT = old_abort

    # ---------- 3. _fetch_bytes: Content-Length больше потолка — даже не читаем ----------
    class FakeResp:
        def __init__(self):
            self.headers = {"Content-Length": str(50 * 1024 * 1024)}
            self.read_calls = 0

        def read(self, n=-1):
            self.read_calls += 1
            return b"x" * 100

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    fake = FakeResp()
    real_urlopen = srv.urllib.request.urlopen
    srv.urllib.request.urlopen = lambda *a, **k: fake
    try:
        raised = False
        try:
            srv._fetch_bytes("https://cdn.example/x.mp4", timeout=5, max_bytes=20 * 1024 * 1024)
        except ValueError:
            raised = True
    finally:
        srv.urllib.request.urlopen = real_urlopen
    res.append(("огромное видео по Content-Length отсеивается сразу, без чтения",
                raised and fake.read_calls == 0))

    # ---------- 4. сторож снимает зависший общий цикл и замок канала ----------
    real_cycle = srv._tg_cycle
    called = []
    srv._tg_cycle = lambda *a, **k: called.append(1)
    real_feed_thread = srv._FEED_THREAD
    srv._FEED_THREAD = threading.Thread(target=lambda: time.sleep(120), daemon=True)
    srv._FEED_THREAD.start()
    srv._TG_ABORT_AT = 0.0
    srv._TG_LOCK.acquire(blocking=False)
    srv._TG_LOCK._since = time.time() - 3600  # «общий цикл завис час назад»
    ch_lock = srv._tg_channel_lock("sport")
    ch_lock.acquire(blocking=False)
    ch_lock._since = time.time() - 3600      # «канал держит замок час»
    try:
        srv._feed_watchdog_pass()
        time.sleep(0.3)
        res.append(("сторож снял зависший общий цикл", srv._TG_LOCK.held_for() == 0))
        res.append(("сторож снял зависший замок канала «Спорт»", ch_lock.held_for() == 0))
        res.append(("сторож запросил прерывание старого захода", srv._TG_ABORT_AT > 0))
        res.append(("сторож запустил новый заход обновления", bool(called)))
        res.append(("после снятия замок можно взять заново (следующий цикл не пропустит канал)",
                    srv._TG_LOCK.acquire(blocking=False)))
    finally:
        srv._TG_LOCK.force_release()
        ch_lock.force_release()
        srv._tg_cycle = real_cycle
        srv._FEED_THREAD = real_feed_thread
        srv._TG_ABORT_AT = 0.0

    # ---------- 5. лечение недавно потерянных постов (сверка 6.49 уже была) ----------
    old_fetch = srv._fetch_bytes
    srv._fetch_bytes = fake_fetch
    try:
        clean(chat_id)
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
                         "VALUES (?,?,?,?,1)", ("heal_chan", "news", chat_user, 1))
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)",
                         ("tg_reconcile_6_49:news:heal_chan", str(now)))
            mark_seen(conn, chat_id, range(1, 6), now)   # помечены увиденными только что, но в канале их нет
        PAGES[:] = ["".join(post(i) for i in range(1, 6))]
        posted = srv._tg_cycle()
        res.append(("посты, помеченные увиденными недавно, но не доехавшие в канал, вернулись",
                    posted == 5 and len(channel_texts(chat_id)) == 5))
        posted = srv._tg_cycle()
        res.append(("повторный заход — без дублей", posted == 0 and len(channel_texts(chat_id)) == 5))

        # помеченные давно (7 часов назад) — не трогаем
        clean(chat_id)
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
                         "VALUES (?,?,?,?,1)", ("heal_chan", "news", chat_user, 1))
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)",
                         ("tg_reconcile_6_49:news:heal_chan", str(now)))
            mark_seen(conn, chat_id, range(6, 11), now - 7 * 3600)
        PAGES[:] = ["".join(post(i) for i in range(6, 11))]
        posted = srv._tg_cycle()
        res.append(("давно помеченные посты сверка не воскрешает", posted == 0 and not channel_texts(chat_id)))

        # один пост лечим не больше TG_HEAL_MAX_TRIES раз
        clean(chat_id)
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)",
                         ("tg_reconcile_6_49:news:heal_chan", str(now)))
        one = [{"id": 11, "url": "https://t.me/heal_chan/11", "text": "уникальный текст для сверки",
                "image": "", "images": [], "video": "", "thumb": "", "ts": now, "media": []}]
        src_row = {"source": "heal_chan", "chat_id": chat_id, "channel_key": "news"}
        tries = []
        for _ in range(3):
            with srv.closing(srv.db()) as conn, conn:
                conn.execute("INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                             ("https://t.me/heal_chan/11#news", chat_id, int(time.time())))
                known = {r["url"] for r in conn.execute(
                    "SELECT url FROM feed_items WHERE chat_id = ?", (chat_id,)).fetchall()}
                tries.append(srv._tg_reconcile_lost(conn, src_row, one, known, int(time.time())))
        res.append(("один и тот же пост лечится не больше двух раз (нет зацикливания)",
                    tries == [1, 1, 0]))

        # ---------- 6. бюджет времени на источник ----------
        clean(chat_id)
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
                         "VALUES (?,?,?,?,1)", ("heal_chan", "news", chat_user, 1))
            conn.execute("DELETE FROM settings WHERE key LIKE 'tg_reconcile%'")
        PAGES[:] = ["".join(post(21 + i, age_min=10 - i) for i in range(3))]
        old_budget = srv.FEED_SOURCE_BUDGET
        srv.FEED_SOURCE_BUDGET = 0.000001
        posted_small = srv._tg_cycle()
        srv.FEED_SOURCE_BUDGET = 180
        posted_big = srv._tg_cycle()
        srv.FEED_SOURCE_BUDGET = old_budget
        res.append(("бюджет кончился — заход остановлен, не все посты ушли", posted_small < 3))
        res.append(("следующий заход забрал отложенные посты, в канале все 3",
                    posted_big == 3 - posted_small and len(channel_texts(chat_id)) == 3))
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
