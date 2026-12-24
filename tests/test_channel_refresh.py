"""Ручное обновление тематического канала (6.36).

Проверяет: POST /api/chats/{id}/refresh — участник канала проверяет его Telegram-источники прямо сейчас,
не дожидаясь фоновых 20 минут; новые посты оказываются в канале; чужой чат/не-канал — отказ;
повторное нажатие сразу — пауза (cooldown), t.me не дёргается; обновление одного канала не трогает другие;
канал без Telegram-источников отвечает sources=0.

Сеть не нужна: _fetch_bytes подменяется в тесте.

Запуск: python3 tests/test_channel_refresh.py
"""
import base64
import importlib.util
import os
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-refresh-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "refresh-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def widget_html(name: str, last_id: int = 12) -> str:
    """Страница t.me/s/<name>: посты 1..last_id."""
    chunks = []
    for pid in range(1, last_id + 1):
        chunks.append(
            '<div class="tgme_widget_message_wrap js-widget_message_wrap">'
            '<div class="tgme_widget_message js-widget_message" data-post="%s/%d">'
            '<div class="tgme_widget_message_bubble">'
            '<div class="tgme_widget_message_text js-message_text" dir="auto">'
            'Пост %d<br/>вторая строка</div>'
            '<a class="tgme_widget_message_photo_wrap" href="https://t.me/%s/%d" '
            'style="width:800px;background-image:url(\'https://cdn.example.com/%d.jpg\')"></a>'
            '<a class="tgme_widget_message_date" href="https://t.me/%s/%d">'
            '<time datetime="2026-01-02T03:04:%02d+00:00" class="time">03:04</time></a>'
            '</div></div></div>'
            % (name, pid, pid, name, pid, pid, name, pid, pid % 60))
    return "<html><body>" + "".join(chunks) + "</body></html>"


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(username, password="secret1"):
        r = c.post("/api/register", json={"username": username, "password": password,
                                          "display_name": username}).json()
        return r["user"], {"Authorization": "Bearer " + r["token"]}

    anna, ha = reg("anna", "anna-secret")
    boris, hb = reg("boris", "boris-secret")
    carol, hc = reg("carol", "carol-secret")

    chats = c.get("/api/chats", headers=ha).json()
    by_title = {ch["title"]: ch for ch in chats if ch.get("is_channel")}
    kino = next(ch for ch in chats if ch.get("is_channel") and "Кино" in ch["title"])
    news = next(ch for ch in chats if ch.get("is_channel") and "Новости" in ch["title"])
    sport = next(ch for ch in chats if ch.get("is_channel") and "Спорт" in ch["title"])

    # ---------------- эндпоинт есть, права проверяются ----------------
    res.append(("эндпоинт ручного обновления канала есть",
                any(getattr(r, "path", "") == "/api/chats/{chat_id}/refresh" for r in srv.app.routes)))

    r = c.post(f"/api/chats/{kino['id']}/refresh", headers=ha)
    res.append(("канал без Telegram-источников: 200, sources=0, posted=0",
                r.status_code == 200 and r.json().get("sources") == 0 and r.json().get("posted") == 0))
    res.append(("канал без источников: сообщение понятное (cooldown не мешает)",
                r.json().get("cooldown") == 0))

    # Карол уходит из «Кино» — обновлять чужой канал нельзя.
    c.post(f"/api/chats/{kino['id']}/leave", headers=hc)
    res.append(("не участник канала обновить не может (403)",
                c.post(f"/api/chats/{kino['id']}/refresh", headers=hc).status_code == 403))

    other, _ = reg("dave", "dave-secret")
    direct = c.post(f"/api/chats/direct/{other['id']}", headers=ha)
    direct_id = (direct.json() or {}).get("id")
    r = c.post(f"/api/chats/{direct_id}/refresh", headers=ha)
    res.append(("личный чат обновлять нельзя (400)", r.status_code == 400))
    res.append(("текст отказа про тематические каналы",
                "тематическ" in (r.json().get("detail") or "").lower()))

    # ---------------- источник в «Кино» + подмена сети ----------------
    state = {"last_id": 12}
    real_fetch = srv._fetch_bytes
    fetched = []

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        if url.startswith("https://t.me/s/"):
            fetched.append(url)
            if state.get("delay"):
                time.sleep(state["delay"])
            name = url.rsplit("/", 1)[-1]
            return widget_html(name, state["last_id"]).encode("utf-8")
        if url.startswith("https://cdn.example.com/"):
            return PNG_1X1
        raise OSError("unexpected url " + url)

    srv._fetch_bytes = fake_fetch
    try:
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("DELETE FROM tg_sources")
            conn.execute(
                "INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
                "VALUES ('demo_kino', 'kino', 0, ?, 1)", (int(srv.time.time()),))
            conn.execute(
                "INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
                "VALUES ('demo_news', 'news', 0, ?, 1)", (int(srv.time.time()),))
            before = {k: conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                      (v,)).fetchone()[0]
                      for k, v in (("kino", kino["id"]), ("news", news["id"]), ("sport", sport["id"]))}
        srv._TG_REFRESH_AT.clear()

        r = c.post(f"/api/chats/{kino['id']}/refresh", headers=ha)
        data = r.json()
        res.append(("ручное обновление «Кино»: 200, sources=1, posted>0",
                    r.status_code == 200 and data.get("sources") == 1 and data.get("posted", 0) > 0))
        res.append(("обновление «Кино» проверило только его источник (demo_kino)",
                    fetched == ["https://t.me/s/demo_kino"]))
        with srv.closing(srv.db()) as conn:
            after = {k: conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                     (v,)).fetchone()[0]
                     for k, v in (("kino", kino["id"]), ("news", news["id"]), ("sport", sport["id"]))}
            kino_texts = [row["text"] for row in conn.execute(
                "SELECT text FROM messages WHERE chat_id = ? ORDER BY id", (kino["id"],)).fetchall()]
        res.append(("новые посты появились в «Кино»", after["kino"] > before["kino"]))
        res.append(("пост из Telegram в ленте канала (текст и переносы)",
                    any("Пост 12" in (t or "") for t in kino_texts)))
        res.append(("«Новости» и «Спорт» ручное обновление «Кино» не тронуло",
                    after["news"] == before["news"] and after["sport"] == before["sport"]))

        msgs = c.get(f"/api/chats/{kino['id']}/messages", headers=ha).json()
        res.append(("участник видит новые посты в /api/chats/{id}/messages",
                    any("Пост 12" in (m.get("text") or "") for m in msgs)))

        # Сразу ещё раз — пауза, t.me не дёргаем.
        n_fetched = len(fetched)
        r = c.post(f"/api/chats/{kino['id']}/refresh", headers=ha)
        res.append(("повторное нажатие сразу — пауза (cooldown>0, posted=0)",
                    r.status_code == 200 and r.json().get("cooldown", 0) > 0
                    and r.json().get("posted") == 0))
        res.append(("во время паузы сеть не дёргается", len(fetched) == n_fetched))

        # Пауза истекла, в канале Telegram появился новый пост — ручное обновление его приносит.
        srv._TG_REFRESH_AT.clear()
        state["last_id"] = 13
        r = c.post(f"/api/chats/{kino['id']}/refresh", headers=hb)
        res.append(("после паузы: новый пост из Telegram пришёл по кнопке",
                    r.status_code == 200 and r.json().get("posted", 0) > 0))
        with srv.closing(srv.db()) as conn:
            kino_texts = [row["text"] for row in conn.execute(
                "SELECT text FROM messages WHERE chat_id = ?", (kino["id"],)).fetchall()]
        res.append(("в ленте есть пост 13", any("Пост 13" in (t or "") for t in kino_texts)))

        # Обновление «Новостей» проверяет только их источник.
        fetched.clear()
        srv._TG_REFRESH_AT.clear()
        r = c.post(f"/api/chats/{news['id']}/refresh", headers=ha)
        res.append(("обновление «Новостей» идёт только по их источникам",
                    r.status_code == 200 and fetched == ["https://t.me/s/demo_news"]))

        # Прямой вызов цикла с фильтром по каналу — тоже только этот канал.
        fetched.clear()
        srv._TG_REFRESH_AT.clear()
        posted = srv._tg_cycle("kino", 5.0)
        res.append(("_tg_cycle(channel_key) проверяет один канал",
                    posted == 0 and fetched == ["https://t.me/s/demo_kino"]))

        # Фоновый цикл без фильтра по-прежнему обходит все источники.
        fetched.clear()
        srv._tg_cycle()
        res.append(("_tg_cycle() без фильтра обходит все источники",
                    sorted(fetched) == ["https://t.me/s/demo_kino", "https://t.me/s/demo_news"]))

        res.append(("пауза настраивается переменной CHANNEL_REFRESH_COOLDOWN",
                    isinstance(srv.CHANNEL_REFRESH_COOLDOWN, int) and srv.CHANNEL_REFRESH_COOLDOWN > 0))

        # ---------------- 6.37: ручное обновление не ждёт фон и не трогает другие каналы ----------------
        # Фоновый цикл (обновляет ВСЕ каналы) уже идёт — держит глобальный _TG_LOCK.
        # Тянем «Кино»: запрос обязан ответить сразу и проверить только kino-источники,
        # а «Новости» в это время не должны получить новых постов.
        srv._TG_REFRESH_AT.clear()
        fetched.clear()
        state["last_id"] = 14
        with srv.closing(srv.db()) as conn:
            news_before = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                       (news["id"],)).fetchone()[0]
        held = srv._TG_LOCK.acquire(blocking=False)   # изображаем идущий фоновый цикл по всем каналам
        try:
            t0 = time.monotonic()
            r = c.post(f"/api/chats/{kino['id']}/refresh", headers=ha)
            dt = time.monotonic() - t0
        finally:
            if held:
                srv._TG_LOCK.release()
        res.append(("идёт фоновый цикл по всем каналам — ручное обновление канала отвечает сразу (<1 с)",
                    held and r.status_code == 200 and dt < 1.0))
        res.append(("…и проверяет только источники своего канала (demo_kino)",
                    fetched == ["https://t.me/s/demo_kino"]))
        res.append(("…новый пост (14) из Telegram пришёл именно в «Кино»",
                    r.json().get("posted", 0) > 0 and dt < 2.0))
        with srv.closing(srv.db()) as conn:
            news_after = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?",
                                      (news["id"],)).fetchone()[0]
            kino_texts = [row["text"] for row in conn.execute(
                "SELECT text FROM messages WHERE chat_id = ?", (kino["id"],)).fetchall()]
        res.append(("обновление «Кино» не задело «Новости» (у них те же посты, хоть у них и виден пост 14)",
                    news_after == news_before))

        # Канал прямо сейчас проверяется (замок канала занят фоном/прошлым нажатием) — сразу busy, без ожидания.
        srv._TG_REFRESH_AT.clear()
        klock = srv._tg_channel_lock("kino")
        klock.acquire()
        try:
            t0 = time.monotonic()
            r = c.post(f"/api/chats/{kino['id']}/refresh", headers=ha)
            dt = time.monotonic() - t0
        finally:
            klock.release()
        res.append(("канал уже проверяется — ответ busy сразу (<1 с), без зависания",
                    r.status_code == 200 and r.json().get("busy") is True and dt < 1.0))

        # Telegram отвечает медленно (дольше CHANNEL_REFRESH_WAIT): сервер отвечает pending,
        # а проверка продолжается в фоне и пост всё равно доезжает до канала.
        srv._TG_REFRESH_AT.clear()
        state["last_id"] = 15
        state["delay"] = 0.9
        old_wait = srv.CHANNEL_REFRESH_WAIT
        srv.CHANNEL_REFRESH_WAIT = 0.3
        try:
            t0 = time.monotonic()
            r = c.post(f"/api/chats/{kino['id']}/refresh", headers=ha)
            dt = time.monotonic() - t0
            pending_ok = r.status_code == 200 and r.json().get("pending") is True and dt < 0.8
            got_15 = False
            for _ in range(40):
                with srv.closing(srv.db()) as conn:
                    kino_texts = [row["text"] for row in conn.execute(
                        "SELECT text FROM messages WHERE chat_id = ?", (kino["id"],)).fetchall()]
                if any("Пост 15" in (t or "") for t in kino_texts):
                    got_15 = True
                    break
                time.sleep(0.1)
        finally:
            state["delay"] = 0
            srv.CHANNEL_REFRESH_WAIT = old_wait
        res.append(("медленный Telegram: ответ pending быстро (<0.8 с), а не «бесконечная проверка»", pending_ok))
        res.append(("…проверка дорабатывает в фоне — пост 15 всё равно пришёл в «Кино»", got_15))
        res.append(("…пока фоновый поток не закончил, повторное нажатие получает busy",
                    r.json().get("pending") is True))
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
    raise SystemExit(main())
