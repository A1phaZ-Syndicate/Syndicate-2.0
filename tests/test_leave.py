"""«Покинуть чат»: группа — выйти из участников, личный — убрать у себя, последний участник — группа исчезает.

Запуск без сервера:  python3 tests/test_leave.py
"""
import importlib.util
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-leave-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "test-key"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(username, password, display_name):
        r = c.post("/api/register", json={"username": username, "password": password,
                                          "display_name": display_name}).json()
        return r, {"Authorization": "Bearer " + r["token"]}

    def chats(headers):
        return {ch["id"]: ch for ch in c.get("/api/chats", headers=headers).json()}

    anna, ha = reg("anna", "secret1", "Аня")
    boris, hb = reg("boris", "secret2", "Борис")
    victor, hv = reg("victor", "secret3", "Виктор")
    boris_id, victor_id = boris["user"]["id"], victor["user"]["id"]

    # ---------------- группа: Борис покидает «Семью» ----------------
    g = c.post("/api/chats/group", json={"title": "Семья", "member_ids": [boris_id, victor_id]},
               headers=ha).json()
    gid = g["id"]
    m1 = c.post(f"/api/chats/{gid}/messages", json={"text": "привет всем"}, headers=hb).json()["id"]

    r = c.post(f"/api/chats/{gid}/leave", headers=hb)
    res.append(("группа: участник покидает чат — 200", r.status_code == 200 and r.json().get("members_left") == 2))
    res.append(("группа пропала из списка у того, кто вышел", gid not in chats(hb)))
    res.append(("группа осталась у остальных", gid in chats(ha) and gid in chats(hv)))
    res.append(("в составе группы больше нет вышедшего",
                [m["id"] for m in chats(ha)[gid]["members"]] == [anna["user"]["id"], victor_id]))
    res.append(("остальные видят обновлённый состав без него",
                [m["id"] for m in chats(hv)[gid]["members"]] == [anna["user"]["id"], victor_id]))
    res.append(("вышедшему закрыты сообщения группы (403)",
                c.get(f"/api/chats/{gid}/messages", headers=hb).status_code == 403))
    res.append(("вышедший не может писать в группу (403)",
                c.post(f"/api/chats/{gid}/messages", json={"text": "я тут"}, headers=hb).status_code == 403))
    res.append(("повторно «покинуть» ту же группу — 403",
                c.post(f"/api/chats/{gid}/leave", headers=hb).status_code == 403))
    m2 = c.post(f"/api/chats/{gid}/messages", json={"text": "он ушёл"}, headers=ha)
    res.append(("остальные продолжают переписку", m2.status_code == 200))
    res.append(("история группы у остальных цела",
                [m["id"] for m in c.get(f"/api/chats/{gid}/messages", headers=ha).json()][:2] == [m1, m2.json()["id"]]))
    res.append(("создатель тоже может покинуть группу — 200",
                c.post(f"/api/chats/{gid}/leave", headers=ha).status_code == 200))

    # ---------------- последний участник: группа исчезает целиком ----------------
    g2 = c.post("/api/chats/group", json={"title": "Двое", "member_ids": [victor_id]}, headers=ha).json()
    g2id = g2["id"]
    c.post(f"/api/chats/{g2id}/messages", json={"text": "останусь ли я"}, headers=hv)
    r = c.post(f"/api/chats/{g2id}/leave", headers=hv)
    res.append(("первый из двоих вышел — группа жива, остался один", r.status_code == 200 and
                r.json().get("members_left") == 1 and r.json().get("gone") is False))
    res.append(("пока в группе есть кто-то, она остаётся у него", g2id in chats(ha)))
    r = c.post(f"/api/chats/{g2id}/leave", headers=ha)
    res.append(("последний участник выходит — группа удалена", r.status_code == 200 and r.json().get("gone") is True))
    res.append(("ушедшего последним чата тоже нет в списке", g2id not in chats(ha) and g2id not in chats(hv)))
    with srv.closing(srv.db()) as conn:
        left_members = conn.execute("SELECT COUNT(*) AS c FROM chat_members WHERE chat_id = ?", (g2id,)).fetchone()["c"]
        left_msgs = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE chat_id = ?", (g2id,)).fetchone()["c"]
        left_chat = conn.execute("SELECT COUNT(*) AS c FROM chats WHERE id = ?", (g2id,)).fetchone()["c"]
    res.append(("от группы не осталось ни участников, ни сообщений, ни самой группы",
                left_members == 0 and left_msgs == 0 and left_chat == 0))

    # ---------------- личный чат: «покинуть» = убрать у себя ----------------
    ab = c.post(f"/api/chats/direct/{boris_id}", headers=ha).json()["id"]
    d1 = c.post(f"/api/chats/{ab}/messages", json={"text": "личное"}, headers=ha).json()["id"]
    r = c.post(f"/api/chats/{ab}/leave", headers=ha)
    res.append(("личный чат: «покинуть» — 200", r.status_code == 200))
    res.append(("личный чат пропал у того, кто вышел", ab not in chats(ha)))
    res.append(("у собеседника личный чат остался", ab in chats(hb)))
    res.append(("собеседник видит переписку", [m["id"] for m in c.get(f"/api/chats/{ab}/messages", headers=hb).json()] == [d1]))
    d2 = c.post(f"/api/chats/{ab}/messages", json={"text": "эй, ты тут?"}, headers=hb).json()["id"]
    back = chats(ha)
    res.append(("собеседник написал — чат вернулся к вышедшему", ab in back))
    res.append(("вернулся с новым сообщением", back[ab]["last_message"]["id"] == d2))
    res.append(("старое до выхода остаётся скрытым, чат вернулся только с новым",
                [m["id"] for m in c.get(f"/api/chats/{ab}/messages", headers=ha).json()] == [d2]))

    # ---------------- вход и чужие чаты ----------------
    res.append(("без входа «покинуть» — 401", c.post(f"/api/chats/{ab}/leave").status_code == 401))
    res.append(("чужой чат — 403 (не участник)", c.post("/api/chats/999999/leave", headers=ha).status_code == 403))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("✓ " if good else "✗ ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
