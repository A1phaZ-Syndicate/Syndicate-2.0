"""Личные тематические каналы участников (6.39).

Официальные каналы администрации — общие и только для чтения (их не редактируют).
Участник создаёт свой личный канал, добавляет в него любимые Telegram-каналы (источники),
посты оттуда дублируются в его канал; чужой личный канал не виден и не редактируется.
Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_personal_channels.py
"""
import importlib.util
import os
import struct
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-personal-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "personal-test-key"
os.environ["FEED_ENABLED"] = "0"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
       + struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0) + struct.pack(">I", 0) + b"\x00" * 40)

WIDGET = (
    '<div class="tgme_widget_message_wrap"><div class="tgme_widget_message js-widget_message" '
    'data-post="sportsru/7"><div class="tgme_widget_message_bubble">'
    '<a class="tgme_widget_message_photo_wrap" style="background-image:url(\'https://cdn.example.com/p1.jpg\')"></a>'
    '<div class="tgme_widget_message_text js-message_text">Гол дня: сборная вырвала победу</div>'
    '<a class="tgme_widget_message_date" href="https://t.me/sportsru/7">'
    '<time datetime="2026-01-02T03:04:05+00:00">03:04</time></a></div></div></div>'
)


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(name):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                              "display_name": name.title()}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"], data["token"]

    ha, anna, ta = reg("anna")
    hb, boris, tb = reg("boris")
    hadm, boss, tadm = reg("A1phaZ")   # стартовый админ приложения

    # ---------- 1. официальные каналы — общие, образец, не редактируются ----------
    channels = c.get("/api/channels", headers=ha).json()
    official = [ch for ch in channels if ch.get("official")]
    res.append(("официальных каналов администрации четыре, все official и не personal",
                len(official) == 4 and all(ch["official"] and not ch["personal"] for ch in official)))
    res.append(("у официальных каналов can_edit = false для участника",
                all(ch["can_edit"] is False for ch in official)))
    news = next(ch for ch in official if "Новости" in ch["title"])
    sport = next(ch for ch in official if "Спорт" in ch["title"])
    res.append(("личных каналов по умолчанию нет", not [ch for ch in channels if ch.get("personal")]))

    res.append(("официальный канал нельзя переименовать (403)",
                c.put(f"/api/chats/{news['id']}", headers=ha, json={"title": "Мои новости"}).status_code == 403))
    res.append(("официальный канал нельзя удалить (403)",
                c.delete(f"/api/chats/{news['id']}?scope=all", headers=ha).status_code == 403))
    res.append(("аватар официального канала нельзя сменить (403)",
                c.post(f"/api/chats/{news['id']}/avatar", headers=ha,
                       json={"image": "data:image/png;base64," + __import__("base64").b64encode(PNG).decode()}).status_code == 403))
    res.append(("официальный канал нельзя переписать через личный API (403)",
                c.put(f"/api/channels/personal/{news['id']}", headers=ha,
                      json={"title": "Хак", "about": "хак"}).status_code == 403))
    res.append(("у официального канала нет Telegram-источников в личном API (403)",
                c.get(f"/api/channels/personal/{news['id']}/sources", headers=ha).status_code == 403))

    # ---------- 2. создать свой личный канал ----------
    r = c.post("/api/channels/personal", headers=ha, json={"title": "Мой футбол", "about": "Футбол и хоккей"})
    res.append(("личный канал создан: 200", r.status_code == 200))
    mine = r.json()
    pid = mine["id"]
    res.append(("это канал, личный, мой; я в нём админ",
                mine["is_channel"] and mine["is_personal_channel"] and not mine["is_official_channel"]
                and mine["channel_owner_id"] == anna["id"] and mine["my_role"] == "admin"
                and mine["title"] == "Мой футбол" and mine["channel_about"] == "Футбол и хоккей"))
    res.append(("ключ канала начинается с u<id>- (не пересекается с официальными)",
                True))
    with srv.closing(srv.db()) as conn:
        row = conn.execute("SELECT channel_key, channel_owner_id, created_by FROM chats WHERE id = ?", (pid,)).fetchone()
    key = row["channel_key"]
    res.append(("в базе у личного канала свой ключ u<id>-… и владелец = я",
                key.startswith(f"u{anna['id']}-") and row["channel_owner_id"] == anna["id"] and row["created_by"] == anna["id"]))

    # виден только владельцу
    ch_anna = c.get("/api/channels", headers=ha).json()
    ch_boris = c.get("/api/channels", headers=hb).json()
    res.append(("в каталоге у меня 4 официальных + мой личный",
                len([ch for ch in ch_anna if ch["official"]]) == 4
                and [ch["id"] for ch in ch_anna if ch["personal"]] == [pid]
                and next(ch for ch in ch_anna if ch["id"] == pid)["mine"] is True))
    res.append(("у другого участника моего личного канала в каталоге нет",
                len(ch_boris) == 4 and all(ch["official"] for ch in ch_boris)))
    res.append(("в списке чатов другого участника моего канала нет",
                all(ch["id"] != pid for ch in c.get("/api/chats", headers=hb).json())))
    res.append(("чужой личный канал: подписаться нельзя (403)",
                c.post(f"/api/channels/{pid}/subscribe", headers=hb).status_code == 403))
    res.append(("чужой личный канал: переименовать нельзя (403)",
                c.put(f"/api/channels/personal/{pid}", headers=hb, json={"title": "Захват"}).status_code == 403))
    res.append(("чужой личный канал: источники не видны (403)",
                c.get(f"/api/channels/personal/{pid}/sources", headers=hb).status_code == 403))
    res.append(("чужой личный канал: сообщения не читаются (403)",
                c.get(f"/api/chats/{pid}/messages", headers=hb).status_code == 403))

    # новый участник не подписывается на личные каналы
    hd, dave, td = reg("dave")
    with srv.closing(srv.db()) as conn:
        sub = conn.execute("SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?", (pid, dave["id"])).fetchone()
    res.append(("новый участник не подписан на чужой личный канал",
                sub is None and all(ch["id"] != pid for ch in c.get("/api/chats", headers=hd).json())))
    res.append(("новый участник по-прежнему подписан на все 4 официальных канала",
                len([ch for ch in c.get("/api/channels", headers=hd).json() if ch["official"] and ch["joined"]]) == 4))

    # ---------- 3. переименование и описание своего канала ----------
    r = c.put(f"/api/channels/personal/{pid}", headers=ha, json={"title": "Футбол 24/7", "about": "Только главное"})
    res.append(("свой канал переименован и описание обновлено",
                r.status_code == 200 and r.json()["title"] == "Футбол 24/7"
                and r.json()["channel_about"] == "Только главное"))
    r = c.put(f"/api/channels/personal/{pid}", headers=ha, json={"about": "Без названия не трогаем"})
    res.append(("пустое название не затирает прежнее", r.json()["title"] == "Футбол 24/7"))
    r = c.put(f"/api/channels/personal/{pid}", headers=ha, json={"title": "   "})
    res.append(("название из пробелов — 400", r.status_code == 400))

    # ---------- 4. Telegram-источники личного канала ----------
    r = c.post(f"/api/channels/personal/{pid}/sources", headers=ha, json={"source": "@sportsru"})
    res.append(("источник @sportsru добавлен (нормализован в sportsru)",
                r.status_code == 200 and r.json()["source"] == "sportsru"))
    src_sport = r.json()["id"]
    r = c.post(f"/api/channels/personal/{pid}/sources", headers=ha, json={"source": "https://t.me/rian_ru"})
    res.append(("источник t.me/rian_ru добавлен", r.status_code == 200 and r.json()["source"] == "rian_ru"))
    src_rian = r.json()["id"]
    res.append(("повторный источник — 409",
                c.post(f"/api/channels/personal/{pid}/sources", headers=ha,
                       json={"source": "t.me/SPORTSRU"}).status_code == 409))
    res.append(("не имя канала — 400",
                c.post(f"/api/channels/personal/{pid}/sources", headers=ha,
                       json={"source": "не канал!"}).status_code == 400))
    res.append(("чужой не может добавить источник (403)",
                c.post(f"/api/channels/personal/{pid}/sources", headers=hb,
                       json={"source": "mash"}).status_code == 403))
    res.append(("чужой не может убрать источник (403)",
                c.delete(f"/api/channels/personal/{pid}/sources/{src_sport}", headers=hb).status_code == 403))
    lst = c.get(f"/api/channels/personal/{pid}/sources", headers=ha).json()
    res.append(("список источников: 2, у обоих url t.me/…",
                [s["source"] for s in lst["sources"]] == ["sportsru", "rian_ru"]
                and lst["sources"][0]["url"] == "https://t.me/sportsru" and lst["limit"] == srv.PERSONAL_SOURCE_LIMIT))
    res.append(("в каталоге у моего канала sources = 2",
                next(ch for ch in c.get("/api/channels", headers=ha).json() if ch["id"] == pid)["sources"] == 2))
    res.append(("в chat payload channel_sources = 2",
                next(ch for ch in c.get("/api/chats", headers=ha).json() if ch["id"] == pid)["channel_sources"] == 2))

    # лимит источников
    old_src_limit = srv.PERSONAL_SOURCE_LIMIT
    srv.PERSONAL_SOURCE_LIMIT = 2
    r = c.post(f"/api/channels/personal/{pid}/sources", headers=ha, json={"source": "mash"})
    srv.PERSONAL_SOURCE_LIMIT = old_src_limit
    res.append(("лимит источников на канал работает (400)", r.status_code == 400))

    # ---------- 5. админка видит только официальные каналы и их правила ----------
    adm = c.get("/api/admin/tg-sources", headers=hadm).json()
    res.append(("в админке правил личных каналов нет",
                all(s["channel_key"] != key for s in adm["sources"])))
    res.append(("в админке для выбора только официальные каналы (4)",
                len(adm["channels"]) == 4 and all(ch["key"] != key for ch in adm["channels"])))
    res.append(("админ не может повесить правило на чужой личный канал (404)",
                c.post("/api/admin/tg-sources", headers=hadm,
                       json={"source": "mash", "channel_key": key}).status_code == 404))
    res.append(("админ не может удалить источник личного канала (403)",
                c.delete(f"/api/admin/tg-sources/{src_sport}", headers=hadm).status_code == 403))
    ov = c.get("/api/admin/overview", headers=hadm).json()
    res.append(("сводка админа: официальных каналов 4, личных 1",
                ov["channels"] == 4 and ov["personal_channels"] == 1))

    # ---------- 6. дублирование: посты из Telegram едут в личный канал ----------
    before_official = {}
    with srv.closing(srv.db()) as conn:
        for ch in conn.execute("SELECT id FROM chats WHERE is_channel = 1 AND channel_owner_id IS NULL").fetchall():
            before_official[ch["id"]] = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE chat_id = ?",
                                                      (ch["id"],)).fetchone()["c"]

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        if url == "https://t.me/s/sportsru":
            return WIDGET.encode("utf-8")
        if url == "https://cdn.example.com/p1.jpg":
            return PNG
        raise OSError("нет сети в тесте: " + url)

    real_fetch = srv._fetch_bytes
    srv._fetch_bytes = fake_fetch
    try:
        posted = srv._tg_cycle(channel_key=key)
    finally:
        srv._fetch_bytes = real_fetch
    res.append(("цикл по личному каналу: 1 пост", posted == 1))
    hist = c.get(f"/api/chats/{pid}/messages", headers=ha).json()
    res.append(("пост из sportsru приехал в мой личный канал (текст + фото)",
                len(hist) == 1 and hist[0]["text"] == "Гол дня: сборная вырвала победу"
                and (hist[0].get("media") or {}).get("kind") == "image"))
    res.append(("автор поста — владелец канала", hist[0]["user_id"] == anna["id"]))
    with srv.closing(srv.db()) as conn:
        after_official = {cid: conn.execute("SELECT COUNT(*) AS c FROM messages WHERE chat_id = ?",
                                             (cid,)).fetchone()["c"] for cid in before_official}
    res.append(("в официальные каналы этот пост не попал", before_official == after_official))

    # повторный цикл — дубля нет
    srv._fetch_bytes = fake_fetch
    try:
        posted2 = srv._tg_cycle(channel_key=key)
    finally:
        srv._fetch_bytes = real_fetch
    res.append(("повторный цикл не дублирует пост", posted2 == 0))

    # ручное обновление своего канала
    srv._fetch_bytes = fake_fetch
    try:
        r = c.post(f"/api/chats/{pid}/refresh", headers=ha)
    finally:
        srv._fetch_bytes = real_fetch
    res.append(("«проверить сейчас» для своего канала: 200 и ok",
                r.status_code == 200 and r.json().get("ok") is True))

    # ---------- 7. удалить источник ----------
    r = c.delete(f"/api/channels/personal/{pid}/sources/{src_rian}", headers=ha)
    res.append(("источник rian_ru убран", r.status_code == 200 and [s["source"] for s in
                c.get(f"/api/channels/personal/{pid}/sources", headers=ha).json()["sources"]] == ["sportsru"]))
    res.append(("уже вышедший пост остался после удаления источника",
                len(c.get(f"/api/chats/{pid}/messages", headers=ha).json()) == 1))

    # ---------- 8. из своего канала не «выходят» ----------
    res.append(("покинуть свой личный канал нельзя (400)",
                c.post(f"/api/chats/{pid}/leave", headers=ha).status_code == 400))

    # ---------- 9. чистка старых постов касается и личных каналов ----------
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("UPDATE messages SET created_at = created_at - 30*86400 WHERE chat_id = ?", (pid,))
    removed = srv._purge_channel_posts(int(__import__("time").time()) + 10)
    res.append(("недельная чистка убирает старые посты и из личного канала",
                removed.get(pid) == 1 and c.get(f"/api/chats/{pid}/messages", headers=ha).json() == []))

    # ---------- 10. лимит личных каналов ----------
    old_limit = srv.PERSONAL_CHANNEL_LIMIT
    srv.PERSONAL_CHANNEL_LIMIT = 1
    r = c.post("/api/channels/personal", headers=ha, json={"title": "Второй канал", "about": ""})
    srv.PERSONAL_CHANNEL_LIMIT = old_limit
    res.append(("лимит своих каналов работает (400)", r.status_code == 400))
    r = c.post("/api/channels/personal", headers=hb, json={"title": "Мой кино", "about": "Кино"})
    res.append(("другому участнику можно — у него свой канал", r.status_code == 200))
    boris_pid = r.json()["id"]
    res.append(("у бориса в каталоге теперь его личный канал",
                [ch["id"] for ch in c.get("/api/channels", headers=hb).json() if ch["personal"]] == [boris_pid]))

    # ---------- 11. удалить свой канал целиком ----------
    r = c.delete(f"/api/chats/{pid}?scope=all", headers=ha)
    res.append(("свой личный канал удалён", r.status_code == 200 and r.json()["scope"] == "all"))
    with srv.closing(srv.db()) as conn:
        left_src = conn.execute("SELECT COUNT(*) AS c FROM tg_sources WHERE channel_key = ?", (key,)).fetchone()["c"]
        left_feed = conn.execute("SELECT COUNT(*) AS c FROM feed_items WHERE chat_id = ?", (pid,)).fetchone()["c"]
        gone = conn.execute("SELECT 1 FROM chats WHERE id = ?", (pid,)).fetchone() is None
    res.append(("вместе с каналом ушли его Telegram-источники и feed_items", gone and left_src == 0 and left_feed == 0))
    res.append(("в каталоге у меня снова только официальные",
                all(ch["official"] for ch in c.get("/api/channels", headers=ha).json())))
    res.append(("чужой личный канал (бориса) не пострадал",
                any(ch["id"] == boris_pid for ch in c.get("/api/channels", headers=hb).json())))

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
