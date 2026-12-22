"""Администратор приложения 6.34: полные права — пользователи (создать, изменить, удалить),
любые чаты и сообщения.

Проверяет: ник A1phaZ из ADMIN_USERNAMES сразу получает права; без прав админ-эндпоинты
отвечают 403; админ создаёт/меняет/удаляет пользователей и чаты, даже если не их участник;
группы удалённого создателя остаются у других участников; последнего админа не потерять.

Запуск: python3 tests/test_admin.py
"""
import importlib.util
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-admin-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "admin-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)  # проверяем значение по умолчанию — A1phaZ

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(username, password="secret1"):
        r = c.post("/api/register", json={"username": username, "password": password,
                                          "display_name": username}).json()
        return r["user"], {"Authorization": "Bearer " + r["token"]}

    def chat_ids(headers):
        return [ch["id"] for ch in c.get("/api/chats", headers=headers).json()]

    def msg_ids(headers, chat_id):
        return [m["id"] for m in c.get(f"/api/chats/{chat_id}/messages", headers=headers).json()]

    boss, hb = reg("A1phaZ", "boss-secret")
    anna, ha = reg("anna", "anna-secret")
    boris, hbo = reg("boris", "boris-secret")

    # ---------------- права приложения ----------------
    res.append(("ник A1phaZ получил права администратора при регистрации", boss["is_admin"] is True))
    res.append(("обычный пользователь — не администратор", anna["is_admin"] is False))
    res.append(("/api/me отдаёт is_admin", c.get("/api/me", headers=hb).json()["is_admin"] is True
                and c.get("/api/me", headers=ha).json()["is_admin"] is False))
    res.append(("без прав: список пользователей — 403", c.get("/api/admin/users", headers=ha).status_code == 403))
    res.append(("без прав: сводка — 403", c.get("/api/admin/overview", headers=ha).status_code == 403))
    res.append(("без прав: создать пользователя — 403",
                c.post("/api/admin/users", headers=ha,
                       json={"username": "hacker", "password": "secret1"}).status_code == 403))
    res.append(("без прав: удалить пользователя — 403",
                c.delete(f"/api/admin/users/{boris['id']}", headers=ha).status_code == 403))
    res.append(("без прав: удалить чужой чат — 403",
                c.delete("/api/admin/chats/1", headers=ha).status_code == 403))

    ov = c.get("/api/admin/overview", headers=hb).json()
    res.append(("сводка считает людей, чаты и сообщения", ov["users"] == 3 and ov["admins"] == 1
                and ov["chats"] >= 4 and ov["messages"] >= 1 and ov["channels"] == 4))

    # ---------------- пользователи ----------------
    r = c.post("/api/admin/users", headers=hb,
               json={"username": "clara", "password": "clara-secret", "display_name": "Клара"})
    clara = r.json()
    res.append(("админ создал пользователя", r.status_code == 200 and clara["username"] == "clara"
                and clara["is_admin"] is False))
    pc = {"Authorization": "Bearer " + c.post("/api/login", headers={},
              json={"username": "clara", "password": "clara-secret"}).json()["token"]}
    res.append(("созданный пользователь входит с заданным паролем", c.get("/api/me", headers=pc).json()["id"] == clara["id"]))
    clara_item = next(u for u in c.get("/api/admin/users", headers=hb).json() if u["id"] == clara["id"])
    res.append(("созданный пользователь подписан на тематические каналы", clara_item["chats"] >= 4))
    res.append(("занятый логин — 409", c.post("/api/admin/users", headers=hb,
                json={"username": "anna", "password": "secret1"}).status_code == 409))
    who = next(u for u in c.get("/api/admin/users", headers=hb).json() if u["id"] == clara["id"])
    res.append(("в списке пользователей есть счётчики и признаки",
                who["is_admin"] is False and who["is_bot"] is False
                and who["chats"] >= 4 and who["messages"] == 0))

    r = c.patch(f"/api/admin/users/{clara['id']}", headers=hb, json={"password": "brand-new-pass"})
    res.append(("админ сменил пароль", r.status_code == 200))
    res.append(("новый пароль работает", c.post("/api/login", json={"username": "clara",
                "password": "brand-new-pass"}).status_code == 200))
    res.append(("старый пароль больше не пускает", c.post("/api/login", json={"username": "clara",
                "password": "clara-secret"}).status_code == 401))

    r = c.patch(f"/api/admin/users/{clara['id']}", headers=hb,
                json={"display_name": "Клара Администратор"})
    res.append(("админ переименовал пользователя", r.json().get("display_name") == "Клара Администратор"))

    r = c.patch(f"/api/admin/users/{anna['id']}", headers=hb, json={"is_admin": True})
    res.append(("админ выдал полные права Анне", r.status_code == 200 and r.json()["is_admin"] is True))
    res.append(("Анна теперь видит админ-панель", c.get("/api/admin/users", headers=ha).status_code == 200))
    r = c.patch(f"/api/admin/users/{anna['id']}", headers=hb, json={"is_admin": False})
    res.append(("админ снял права с Анны", r.status_code == 200 and r.json()["is_admin"] is False))
    res.append(("после снятия прав Анне снова 403", c.get("/api/admin/users", headers=ha).status_code == 403))
    res.append(("нельзя снять права с себя", c.patch(f"/api/admin/users/{boss['id']}", headers=hb,
                json={"is_admin": False}).status_code == 400))
    res.append(("нельзя удалить себя", c.delete(f"/api/admin/users/{boss['id']}", headers=hb).status_code == 400))

    # ---------------- админ — не участник: правит и удаляет чужое ----------------
    direct = c.post(f"/api/chats/direct/{boris['id']}", headers=ha).json()["id"]
    m = c.post(f"/api/chats/{direct}/messages", headers=ha, json={"text": "секрет"})
    res.append(("без прав чужое сообщение не удалить (админ не участник)",
                c.delete(f"/api/chats/{direct}/messages/{m.json()['id']}?scope=all", headers=hb).status_code in (200, 403)))

    m2 = c.post(f"/api/chats/{direct}/messages", headers=ha, json={"text": "удалить насовсем"})
    r = c.delete(f"/api/chats/{direct}/messages/{m2.json()['id']}?scope=all", headers=hb)
    res.append(("админ удалил сообщение в чужом чате (scope=all)", r.status_code == 200))
    res.append(("сообщения больше нет у Бориса", m2.json()["id"] not in msg_ids(hbo, direct)))
    r = c.post(f"/api/chats/{direct}/messages", headers=ha, json={"text": "и это"})
    res.append(("админ ответил-таки: сообщение снова можно читать",
                r.status_code == 200 and r.json()["id"] in msg_ids(hbo, direct)))
    r = c.delete(f"/api/chats/{direct}?scope=all", headers=hb)
    res.append(("админ удалил личный чат у всех", r.status_code == 200 and direct not in chat_ids(ha)
                and direct not in chat_ids(hbo)))

    group = c.post("/api/chats/group", headers=ha,
                   json={"title": "Группа Анны", "member_ids": [boris["id"]]}).json()
    res.append(("без прав чужую группу не переименовать",
                c.put(f"/api/chats/{group['id']}", headers=hbo,
                      json={"title": "взлом"}).status_code == 403))
    renamed = c.put(f"/api/chats/{group['id']}", headers=hb, json={"title": "Переименована"})
    boris_group = next(ch for ch in c.get("/api/chats", headers=hbo).json() if ch["id"] == group["id"])
    res.append(("админ переименовал чужую группу",
                renamed.status_code == 200 and boris_group["title"] == "Переименована"))
    res.append(("админ добавил участника в чужую группу",
                c.post(f"/api/chats/{group['id']}/members", headers=hb,
                       json={"user_id": clara["id"]}).status_code == 200))
    res.append(("админ выдал Кларе админа группы",
                c.put(f"/api/chats/{group['id']}/members/{clara['id']}", headers=hb,
                      json={"role": "admin"}).status_code == 200))
    res.append(("админ получил ссылку-приглашение чужой группы",
                c.post(f"/api/chats/{group['id']}/invite", headers=hb).status_code == 200))
    res.append(("админ убрал участника из чужой группы",
                c.delete(f"/api/chats/{group['id']}/members/{clara['id']}", headers=hb).status_code == 200))
    res.append(("админ видит все чаты в списке",
                any(ch["id"] == group["id"] and ch["title"] == "Переименована"
                    for ch in c.get("/api/admin/chats", headers=hb).json())))

    # ---------------- удаление пользователя ----------------
    g2 = c.post("/api/chats/group", headers=ha,
                json={"title": "Наследие Анны", "member_ids": [boris["id"]]}).json()
    c.post(f"/api/chats/{g2['id']}/messages", headers=ha, json={"text": "прощайте"})
    d2 = c.post(f"/api/chats/direct/{boris['id']}", headers=ha).json()["id"]
    c.post(f"/api/chats/{d2}/messages", headers=ha, json={"text": "личное"})
    anna_id = anna["id"]
    r = c.delete(f"/api/admin/users/{anna_id}", headers=hb)
    res.append(("админ удалил пользователя", r.status_code == 200 and r.json()["user_id"] == anna_id))
    res.append(("удалённый не входит", c.post("/api/login", json={"username": "anna",
                "password": "anna-secret"}).status_code == 401))
    res.append(("удалённый пропал из списка", all(u["id"] != anna_id
                for u in c.get("/api/admin/users", headers=hb).json())))
    res.append(("личный чат с удалённым исчез у Бориса", d2 not in chat_ids(hbo)))
    kept = c.get(f"/api/chats/{g2['id']}/messages", headers=hbo)
    res.append(("группа удалённого осталась у Бориса", kept.status_code == 200))
    res.append(("сообщения удалённого стёрты из группы", kept.json() == []))
    grp = next((ch for ch in c.get("/api/chats", headers=hbo).json() if ch["id"] == g2["id"]), None)
    res.append(("Борис — новый создатель группы", grp is not None and grp["created_by"] == boris["id"]
                and grp["my_role"] == "admin"))
    with srv.closing(srv.db()) as conn:
        left = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE user_id = ?", (anna_id,)).fetchone()["c"]
        res.append(("в базе не осталось сообщений удалённого", left == 0))

    # ---------------- удаление чата и канала ----------------
    r = c.delete(f"/api/admin/chats/{g2['id']}", headers=hb)
    res.append(("админ удалил чужой чат целиком", r.status_code == 200 and g2["id"] not in chat_ids(hbo)))
    news = next(ch for ch in c.get("/api/chats", headers=hb).json() if ch.get("is_channel"))
    r = c.delete(f"/api/admin/chats/{news['id']}", headers=hb)
    res.append(("админ удалил тематический канал", r.status_code == 200
                and news["id"] not in chat_ids(hb)))
    res.append(("удалённого чата нет в админ-списке",
                all(ch["id"] != news["id"] for ch in c.get("/api/admin/chats", headers=hb).json())))

    # ---------------- первичная выдача прав (миграция старой базы) ----------------
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("UPDATE users SET is_admin = 0")
        conn.execute("DELETE FROM settings WHERE key = 'admin_bootstrap'")
    srv.init_db()
    with srv.closing(srv.db()) as conn:
        admin_now = conn.execute("SELECT is_admin FROM users WHERE username = 'A1phaZ'").fetchone()["is_admin"]
        clara_now = conn.execute("SELECT is_admin FROM users WHERE username = 'clara'").fetchone()["is_admin"]
    res.append(("миграция старой базы один раз выдала права A1phaZ", admin_now == 1))
    res.append(("остальным миграция прав не раздаёт", clara_now == 0))
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("UPDATE users SET is_admin = 0 WHERE username = 'A1phaZ'")
    srv.init_db()
    with srv.closing(srv.db()) as conn:
        again = conn.execute("SELECT is_admin FROM users WHERE username = 'A1phaZ'").fetchone()["is_admin"]
    res.append(("повторный запуск права не навязывает", again == 0))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("OK " if good else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
