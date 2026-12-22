"""6.42: личный тематический канал — только просмотр постов. Писать в него нельзя никому:
ни владельцу, ни подписчику, ни администратору приложения. Официальные каналы — как раньше.

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_personal_readonly.py
"""
import importlib.util
import os
import struct
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-personal-ro-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "personal-readonly-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
       + struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0) + struct.pack(">I", 0))


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(name):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                              "display_name": name.title()}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"]

    # первый зарегистрированный — администратор приложения
    hadm, boss = reg("A1phaZ")
    ha, anna = reg("anna")

    # личный канал Анны
    r = c.post("/api/channels/personal", headers=ha, json={"title": "Мой футбол", "about": "Футбол"})
    pid = r.json()["id"]

    # бот-источник кладёт пост в личный канал напрямую (как Telegram-лента)
    with srv.closing(srv.db()) as conn, conn:
        bot_id = conn.execute("SELECT created_by FROM chats WHERE id = ?", (pid,)).fetchone()[0]
        payload = srv._post_to_channel(conn, pid, bot_id, "Пост из Telegram", "", int(srv.time.time()))
    res.append(("пост из Telegram-источника в личном канале появился (просмотр работает)",
                payload is not None and payload.get("text") == "Пост из Telegram"))

    # 1. владелец не может написать
    r = c.post(f"/api/chats/{pid}/messages", headers=ha, json={"text": "я тут главный"})
    res.append(("владелец: сообщение в личный канал — 403", r.status_code == 403))
    # 2. владелец не может прикрепить файл
    r = c.post(f"/api/chats/{pid}/files?name=a.txt&text=hi", headers=ha, content=b"hello")
    res.append(("владелец: файл в личный канал — 403", r.status_code == 403))
    # 3. владелец не может переслать сообщение в личный канал
    direct = c.post(f"/api/chats/direct/{boss['id']}", headers=ha).json()
    dm = c.post(f"/api/chats/{direct['id']}/messages", headers=ha, json={"text": "привет"}).json()
    r = c.post(f"/api/chats/{pid}/forward", headers=ha, json={"message_id": dm["id"]})
    res.append(("владелец: пересылка в личный канал — 403", r.status_code == 403))
    # 4. администратор приложения — тоже мимо (он не участник канала)
    r = c.post(f"/api/chats/{pid}/messages", headers=hadm, json={"text": "я админ"})
    res.append(("администратор приложения в чужой личный канал — 403", r.status_code in (403, 404)))

    # 5. сообщений от людей в канале не прибавилось
    with srv.closing(srv.db()) as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE chat_id = ?", (pid,)).fetchone()["c"]
    res.append(("в личном канале по-прежнему только пост из Telegram", n == 1))

    # 6. официальный канал: администратор писать может, участник — нет (как раньше)
    channels = c.get("/api/channels", headers=ha).json()
    news = next(ch for ch in channels if ch["official"] and "Новости" in ch["title"])
    with srv.closing(srv.db()) as conn:
        bot_id = conn.execute("SELECT id FROM users WHERE username = ?", ("news_syndicate",)).fetchone()["id"]
    bot_h = {"Authorization": "Bearer " + srv.make_token(bot_id)}
    r1 = c.post(f"/api/chats/{news['id']}/messages", headers=bot_h, json={"text": "новость от бота"})
    r2 = c.post(f"/api/chats/{news['id']}/messages", headers=ha, json={"text": "я подписчик"})
    res.append(("официальный канал: бот-администратор пишет — 200", r1.status_code == 200))
    res.append(("официальный канал: подписчик пишет — 403", r2.status_code == 403))

    # 7. бот-лента по-прежнему кладёт посты в личный канал (обходного запрета для ленты нет)
    with srv.closing(srv.db()) as conn, conn:
        payload2 = srv._post_to_channel(conn, pid, bot_id, "Ещё один пост", "", int(srv.time.time()))
    res.append(("лента Telegram по-прежнему публикует посты в личный канал", payload2 is not None))

    failed = [r for r in res if not r[1]]
    for name, ok in res:
        print(("OK " if ok else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else
          "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
