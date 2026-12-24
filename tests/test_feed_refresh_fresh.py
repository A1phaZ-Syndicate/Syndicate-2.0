"""6.48: свежие посты Telegram-каналов не теряются; фоновое обновление раз в 5 минут.

Было: на повторных заходах цикл брал не больше FEED_CYCLE_LIMIT = 3 новых постов, а всё, что не влезло,
помечалось в feed_items увиденным НАВСЕГДА (skipped = unseen[:-3]). Если канал за 20 минут публиковал
4+ поста, в тематический канал попадали только 3 последних, остальные свежие посты пропадали молча —
«нажимаю обновить канал, а посты не добавляются».

Стало: первый заход по источнику — FEED_FIRST_LIMIT свежих постов окна (древний хвост помечается),
на повторных заходах — ВСЕ новые посты из окна превью t.me/s, по порядку; FEED_INTERVAL по умолчанию 300 с.

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_feed_refresh_fresh.py
"""
import importlib.util
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-feed-fresh-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "feed-refresh-fresh-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("FEED_INTERVAL", None)
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402


def post(pid):
    return ('<div class="tgme_widget_message js-widget_message" data-post="demo_chan/%d">'
            '<div class="tgme_widget_message_text js-message_text">пост %d</div>'
            '<a class="tgme_widget_message_date" href="https://t.me/demo_chan/%d">'
            '<time datetime="2026-01-02T03:04:05+00:00" class="time">03:04</time></a>'
            '</div>' % (pid, pid, pid))


def page(lo, hi):
    return "".join(post(i) for i in range(lo, hi + 1))


def main() -> int:
    res = []
    c = TestClient(srv.app)
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM tg_sources")
        conn.execute("DELETE FROM feed_items")
        conn.execute("DELETE FROM feed_retries")
        chat = conn.execute(
            "SELECT id, created_by FROM chats WHERE is_channel = 1 AND channel_key = 'news'").fetchone()
        chat_id = chat["id"]
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        conn.execute(
            "INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
            "VALUES (?,?,?,?,1)", ("demo_chan", "news", chat["created_by"], 1))

    # ---------- 1. интервал фонового обновления ----------
    res.append(("FEED_INTERVAL по умолчанию — 300 с (5 минут, а не 20)",
                srv.FEED_INTERVAL == 300))
    with open(os.path.join(ROOT, "server.py"), encoding="utf-8") as fh:
        src = fh.read()
    res.append(("в _feed_scheduler цикл спит именно FEED_INTERVAL",
                "time.sleep(FEED_INTERVAL)" in src
                and 'os.environ.get("FEED_INTERVAL", "300")' in src))

    # ---------- 2. окно превью: 20 постов; первый заход ----------
    pages = iter([
        page(1, 20),     # первый заход: в канал идут 10 самых свежих (11..20), 1..10 — древний хвост
        page(1, 20),     # повтор без изменений
        page(6, 25),     # всплеск: 5 новых постов (21..25) — раньше 2 из них терялись навсегда
        page(11, 30),    # ещё 5 новых (26..30)
        page(11, 30),    # повтор без изменений
    ])

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        if url.startswith("https://t.me/s/"):
            return next(pages).encode("utf-8")
        raise OSError("unexpected url " + url)

    old_fetch = srv._fetch_bytes
    srv._fetch_bytes = fake_fetch
    try:
        def channel_posts():
            with srv.closing(srv.db()) as conn:
                rows = conn.execute("SELECT text FROM messages WHERE chat_id = ? ORDER BY id",
                                    (chat_id,)).fetchall()
            return [r["text"].replace("пост ", "") for r in rows]

        n1 = srv._tg_cycle()
        res.append(("первый заход: 10 самых свежих постов окна (11..20), древний хвост 1..10 не публикуется",
                    n1 == 10 and channel_posts() == [str(i) for i in range(11, 21)]))
        with srv.closing(srv.db()) as conn:
            known = {r["url"] for r in conn.execute(
                "SELECT url FROM feed_items WHERE chat_id = ?", (chat_id,)).fetchall()}
        res.append(("древний хвост первого захода помечен увиденным (повторно не приедет)",
                    "https://t.me/demo_chan/1#news" in known
                    and "https://t.me/demo_chan/10#news" in known
                    and "https://t.me/demo_chan/11#news" in known))

        n2 = srv._tg_cycle()
        res.append(("повторный заход без изменений: 0 новых, дублей нет",
                    n2 == 0 and len(channel_posts()) == 10))

        n3 = srv._tg_cycle()
        res.append(("всплеск из 5 новых постов (21..25) — в канал пришли ВСЕ 5, по порядку (раньше — только 3)",
                    n3 == 5 and channel_posts()[-5:] == [str(i) for i in range(21, 26)]))

        n4 = srv._tg_cycle()
        res.append(("следующий всплеск (26..30) — тоже все 5, ни одного пропущенного",
                    n4 == 5 and channel_posts()[-10:] == [str(i) for i in range(21, 31)]))

        n5 = srv._tg_cycle()
        res.append(("после догона новых постов больше нет — 0 и без повторов", n5 == 0 and len(channel_posts()) == 20))

        # ---------- 3. кнопка «обновить канал» ----------
        # свежий пост появился в Telegram — кнопка должна положить его в канал сразу, не дожидаясь фона
        pages = iter([page(12, 31)])   # 31 — новый

        def fake_fetch2(url, timeout=12.0, max_bytes=None):
            if url.startswith("https://t.me/s/"):
                return next(pages).encode("utf-8")
            raise OSError("unexpected url " + url)

        srv._fetch_bytes = fake_fetch2
        srv._TG_REFRESH_AT.clear()
        r = c.post("/api/register", json={"username": "anna", "password": "secret123",
                                          "display_name": "Anna"}).json()
        h = {"Authorization": "Bearer " + r["token"]}
        resp = c.post(f"/api/chats/{chat_id}/refresh", headers=h)
        body = resp.json() if resp.status_code == 200 else {}
        res.append(("кнопка «обновить канал»: новый пост 31 сразу в канале (posted = 1)",
                    resp.status_code == 200 and body.get("posted") == 1
                    and channel_posts()[-1] == "31"))
        # повторное нажатие сразу — пауза, а не второй заход
        resp2 = c.post(f"/api/chats/{chat_id}/refresh", headers=h).json()
        res.append(("повторное нажатие сразу — пауза (cooldown), посты не дублируются",
                    resp2.get("cooldown", 0) > 0 and resp2.get("posted") == 0
                    and channel_posts().count("31") == 1))
        # несколько новых постов в окне разом — все после паузы
        pages = iter([page(15, 34)])   # 32..34 новые

        def fake_fetch3(url, timeout=12.0, max_bytes=None):
            if url.startswith("https://t.me/s/"):
                return next(pages).encode("utf-8")
            raise OSError("unexpected url " + url)

        srv._fetch_bytes = fake_fetch3
        srv._TG_REFRESH_AT.clear()
        resp3 = c.post(f"/api/chats/{chat_id}/refresh", headers=h).json()
        res.append(("кнопка: 3 свежих поста разом (32..34) — в канале все три по порядку",
                    resp3.get("posted") == 3 and channel_posts()[-3:] == ["32", "33", "34"]))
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
