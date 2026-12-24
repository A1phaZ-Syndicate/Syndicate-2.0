"""Дублирование постов из Telegram-каналов (6.35).

Проверяет: стартовые правила (txt_mdk, bpla_radar12, mash → Новости, sportsru → Спорт);
API админ-панели (только админ, добавление по ссылке/@имени, дубли и ошибки, удаление);
разбор веб-превью t.me/s/<канал> (текст, фото, дата, без цитаты ответа и служебных);
фоновый цикл _tg_cycle: первые 10 постов, потом по 3 новых, дедупликация,
одна и та же лента сразу в два канала, ошибка канала не роняет цикл.
Сеть не нужна: _fetch_bytes подменяется в тесте.

Запуск: python3 tests/test_tg_sources.py
"""
import base64
import importlib.util
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-tg-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "tg-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def widget_html(name: str, last_id: int = 12) -> str:
    """Страница t.me/s/<name>: посты 1..last_id с фото, один с цитатой ответа, один служебный."""
    chunks = []
    for pid in range(1, last_id + 1):
        reply = ""
        if pid == 2:
            reply = ('<a class="tgme_widget_message_reply" href="https://t.me/%s/1">'
                     '<div class="tgme_widget_message_text js-message_text">это цитата, не берём</div></a>'
                     % name)
        chunks.append(
            '<div class="tgme_widget_message_wrap js-widget_message_wrap">'
            '<div class="tgme_widget_message js-widget_message" data-post="%s/%d">'
            '<div class="tgme_widget_message_bubble">%s'
            '<div class="tgme_widget_message_text js-message_text" dir="auto">'
            'Пост %d<br/>вторая строка &amp; <b>жирным</b></div>'
            '<a class="tgme_widget_message_photo_wrap" href="https://t.me/%s/%d" '
            'style="width:800px;background-image:url(\'https://cdn.example.com/%d.jpg\')"></a>'
            '<a class="tgme_widget_message_date" href="https://t.me/%s/%d">'
            '<time datetime="2026-01-02T03:04:%02d+00:00" class="time">03:04</time></a>'
            '</div></div></div>'
            % (name, pid, reply, pid, name, pid, pid, name, pid, pid % 60))
    chunks.append(
        '<div class="tgme_widget_message_wrap js-widget_message_wrap">'
        '<div class="tgme_widget_message service_message js-widget_message" data-post="%s/999">'
        '<div class="tgme_widget_message_text js-message_text">служебное сообщение</div>'
        '</div></div>' % name)
    return "<html><body>%s</body></html>" % "".join(chunks)


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(username, password="secret1"):
        r = c.post("/api/register", json={"username": username, "password": password,
                                          "display_name": username}).json()
        return r["user"], {"Authorization": "Bearer " + r["token"]}

    boss, hb = reg("A1phaZ", "boss-secret")
    anna, ha = reg("anna", "anna-secret")

    # ---------------- стартовые правила ----------------
    r = c.get("/api/admin/tg-sources", headers=hb)
    data = r.json()
    pairs = sorted((s["source"], s["channel_key"]) for s in data["sources"])
    res.append(("стартовые правила: txt_mdk, bpla_radar12, mash → Новости, sportsru → Спорт",
                r.status_code == 200 and pairs == [("bpla_radar12", "news"), ("mash", "news"),
                                                   ("sportsru", "sport"), ("txt_mdk", "news")]))
    channel_keys = sorted(ch["key"] for ch in data["channels"])
    res.append(("в списке каналов для выбора — все тематические",
                channel_keys == ["kino", "memes", "news", "sport"]))
    res.append(("у правил есть название канала-получателя",
                all(s["channel_title"] for s in data["sources"])))

    # ---------------- права ----------------
    res.append(("без прав админа: список — 403", c.get("/api/admin/tg-sources", headers=ha).status_code == 403))
    res.append(("без прав админа: добавить — 403",
                c.post("/api/admin/tg-sources", headers=ha,
                       json={"source": "t.me/hacked", "channel_key": "news"}).status_code == 403))
    res.append(("без прав админа: удалить — 403",
                c.delete("/api/admin/tg-sources/1", headers=ha).status_code == 403))
    res.append(("без прав админа: синхронизация — 403",
                c.post("/api/admin/tg-sources/sync", headers=ha).status_code == 403))

    # ---------------- добавление ----------------
    res.append(("ссылка-приглашение t.me/+… не принимается",
                c.post("/api/admin/tg-sources", headers=hb,
                       json={"source": "https://t.me/+AbCdEf", "channel_key": "news"}).status_code == 400))
    res.append(("слишком короткое имя не принимается",
                c.post("/api/admin/tg-sources", headers=hb,
                       json={"source": "ab", "channel_key": "news"}).status_code == 400))
    r = c.post("/api/admin/tg-sources", headers=hb,
               json={"source": "https://t.me/New_Channel", "channel_key": "kino"})
    made = r.json()
    res.append(("канал по ссылке добавлен, имя нормализовано",
                r.status_code == 200 and made.get("source") == "new_channel"
                and made.get("channel_key") == "kino" and made.get("channel_title") is not None))
    res.append(("повтор того же правила — 409",
                c.post("/api/admin/tg-sources", headers=hb,
                       json={"source": "@new_channel", "channel_key": "kino"}).status_code == 409))
    res.append(("тот же канал в другой тематический — можно",
                c.post("/api/admin/tg-sources", headers=hb,
                       json={"source": "new_channel", "channel_key": "memes"}).status_code == 200))
    res.append(("несуществующий тематический канал — 404",
                c.post("/api/admin/tg-sources", headers=hb,
                       json={"source": "some_channel", "channel_key": "nope"}).status_code == 404))
    r = c.delete(f"/api/admin/tg-sources/{made['id']}", headers=hb)
    res.append(("правило удаляется", r.status_code == 200 and r.json().get("id") == made["id"]))
    res.append(("повторное удаление — 404",
                c.delete(f"/api/admin/tg-sources/{made['id']}", headers=hb).status_code == 404))

    # ---------------- разбор веб-превью ----------------
    posts = srv._tg_posts(widget_html("demo_chan", 2), "demo_chan")
    res.append(("разбор: только свои посты, служебные пропущены",
                len(posts) == 2 and [p["id"] for p in posts] == [1, 2]))
    res.append(("разбор: <br> → перевод строки, сущности раскрыты",
                "Пост 1\nвторая строка & жирным" in posts[0]["text"]))
    res.append(("разбор: цитата ответа не попадает в текст",
                "цитата" not in posts[1]["text"] and "Пост 2" in posts[1]["text"]))
    res.append(("разбор: фото и дата извлечены",
                posts[0]["image"] == "https://cdn.example.com/1.jpg"
                and srv._tg_ts("2026-01-02T03:04:01+00:00") > 0 and posts[0]["ts"] > 0))
    res.append(("нормализация источника: ссылка, @, /s/, пост",
                srv._tg_normalize_source("t.me/txt_mdk") == "txt_mdk"
                and srv._tg_normalize_source("@Mash") == "mash"
                and srv._tg_normalize_source("https://t.me/s/sportsru/123") == "sportsru"))

    # ---------------- фоновый цикл (без сети) ----------------
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM tg_sources")
    state = {"last_id": 12, "broken": False}
    real_fetch = srv._fetch_bytes

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        if state["broken"]:
            raise OSError("сеть недоступна")
        if url.startswith("https://t.me/s/"):
            name = url.rsplit("/", 1)[-1]
            return widget_html(name, state["last_id"]).encode("utf-8")
        if url.startswith("https://cdn.example.com/"):
            return PNG_1X1
        raise OSError("unexpected url " + url)

    srv._fetch_bytes = fake_fetch
    try:
        c.post("/api/admin/tg-sources", headers=hb, json={"source": "demo_chan", "channel_key": "news"})
        c.post("/api/admin/tg-sources", headers=hb, json={"source": "demo_chan", "channel_key": "sport"})
        with srv.closing(srv.db()) as conn:
            chats = {r["channel_key"]: r["id"] for r in conn.execute(
                "SELECT id, channel_key FROM chats WHERE is_channel = 1 AND channel_key IS NOT NULL")}
            before = {k: conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                      (v,)).fetchone()[0] for k, v in chats.items()}

        # чужие записи ленты в канале (RSS) не должны урезать первый заход TG-источника до 3
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                         ("https://lenta.ru/rss/item-1", chats["news"], 1))
        posted = srv._tg_cycle()
        res.append(("первый заход: по 10 свежих постов в каждый из двух каналов", posted == 20))
        with srv.closing(srv.db()) as conn:
            news_n = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                  (chats["news"],)).fetchone()[0] - before["news"]
            sport_n = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                   (chats["sport"],)).fetchone()[0] - before["sport"]
            media_n = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ? AND media_id IS NOT NULL",
                                   (chats["news"],)).fetchone()[0]
            texts = [r["text"] for r in conn.execute(
                "SELECT text FROM messages WHERE chat_id = ?", (chats["news"],)).fetchall()]
            authors = {r["user_id"] for r in conn.execute(
                "SELECT user_id FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT 10",
                (chats["news"],)).fetchall()}
            bot_id = conn.execute("SELECT created_by FROM chats WHERE id = ?",
                                  (chats["news"],)).fetchone()[0]
            keys = {r["url"] for r in conn.execute("SELECT url FROM feed_items").fetchall()}
            last_text = conn.execute("SELECT text FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT 1",
                                     (chats["news"],)).fetchone()["text"]
        res.append(("первый заход: в каждый канал 10 постов", news_n == 10 and sport_n == 10))
        res.append(("посты кладёт бот канала", authors == {bot_id}))
        res.append(("фото постов скачиваются", media_n > 0))
        res.append(("дедупликация своя у каждого канала",
                    "https://t.me/demo_chan/12#news" in keys and "https://t.me/demo_chan/12#sport" in keys))
        res.append(("самые свежие посты — последними", last_text.startswith("Пост 12")))
        posted2 = srv._tg_cycle()
        res.append(("повторный заход: новых постов нет", posted2 == 0))

        state["last_id"] = 13
        posted3 = srv._tg_cycle()
        res.append(("появился один новый пост — ушёл в оба канала", posted3 == 2))

        state["broken"] = True
        posted4 = srv._tg_cycle()
        with srv.closing(srv.db()) as conn:
            errs = [r["last_error"] for r in conn.execute("SELECT last_error FROM tg_sources").fetchall()]
        res.append(("канал не ответил: цикл не упал, ошибка записана",
                    posted4 == 0 and all(e and "не ответил" in e for e in errs)))
    finally:
        srv._fetch_bytes = real_fetch

    # ---------------- удалённое админом не возвращается ----------------
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM tg_sources WHERE source = 'mash'")
    srv.init_db()
    with srv.closing(srv.db()) as conn:
        mash = conn.execute("SELECT COUNT(*) FROM tg_sources WHERE source = 'mash'").fetchone()[0]
    res.append(("удалённое правило при перезапуске не возвращается", mash == 0))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("OK " if good else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
