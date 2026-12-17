"""Удаление сообщений и чатов: у себя и у всех (у собеседника).

Запуск без сервера:  python3 tests/test_delete.py
"""
import importlib.util
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-delete-")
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

    def ids(headers, chat_id):
        rows = c.get(f"/api/chats/{chat_id}/messages", headers=headers).json()
        return [m["id"] for m in rows]

    def chats(headers):
        return {ch["id"]: ch for ch in c.get("/api/chats", headers=headers).json()}

    anna, ha = reg("anna", "secret1", "Аня")
    boris, hb = reg("boris", "secret2", "Борис")
    victor, hv = reg("victor", "secret3", "Виктор")
    anna_id, boris_id, victor_id = anna["user"]["id"], boris["user"]["id"], victor["user"]["id"]

    # ---------------- личный чат: удаление сообщения ----------------
    ab = c.post(f"/api/chats/direct/{boris_id}", headers=ha).json()["id"]
    m1 = c.post(f"/api/chats/{ab}/messages", json={"text": "первое"}, headers=ha).json()["id"]
    m2 = c.post(f"/api/chats/{ab}/messages", json={"text": "второе"}, headers=ha).json()["id"]
    res.append(("в личном чате последнее сообщение — от Ани", chats(hb)[ab]["last_message"]["id"] == m2))
    res.append(("у Бориса два непрочитанных от Ани", chats(hb)[ab]["unread"] == 2))

    m3 = c.post(f"/api/chats/{ab}/messages", json={"text": "ответ на второе", "reply_to": m2},
                headers=hb).json()["id"]
    cb = chats(hb)[ab]
    res.append(("своё сообщение обнуляет непрочитанные", cb["unread"] == 0))
    res.append(("в описании чата есть создатель", cb.get("created_by") == anna_id))

    m4 = c.post(f"/api/chats/{ab}/messages", json={"text": "четвёртое"}, headers=ha).json()["id"]
    res.append(("новое от Ани — снова непрочитанное", chats(hb)[ab]["unread"] == 1))

    r = c.delete(f"/api/chats/{ab}/messages/{m4}", params={"scope": "me"}, headers=hb)
    res.append(("«у себя»: 200", r.status_code == 200 and r.json().get("scope") == "me"))
    res.append(("«у себя»: Борис сообщение больше не видит", ids(hb, ab) == [m1, m2, m3]))
    res.append(("«у себя»: у Ани сообщение осталось", ids(ha, ab) == [m1, m2, m3, m4]))
    cb = chats(hb)[ab]
    res.append(("«у себя»: скрытое не считается непрочитанным", cb["unread"] == 0))
    res.append(("«у себя»: превью в списке — предыдущее сообщение", cb["last_message"]["id"] == m3))
    res.append(("«у себя»: у Ани превью прежнее", chats(ha)[ab]["last_message"]["id"] == m4))

    r = c.delete(f"/api/chats/{ab}/messages/{m1}", params={"scope": "all"}, headers=hb)
    res.append(("чужое сообщение «у всех» удалить нельзя (403)", r.status_code == 403))
    res.append(("после отказа сообщение на месте", ids(ha, ab) == [m1, m2, m3, m4]))

    r = c.delete(f"/api/chats/{ab}/messages/{m2}", params={"scope": "all"}, headers=ha)
    res.append(("автор удаляет своё «у всех»: 200", r.status_code == 200 and r.json().get("scope") == "all"))
    res.append(("«у всех»: пропало у Ани", ids(ha, ab) == [m1, m3, m4]))
    res.append(("«у всех»: пропало у Бориса", ids(hb, ab) == [m1, m3]))
    after = c.get(f"/api/chats/{ab}/messages", headers=hb).json()
    res.append(("цитата на удалённое сообщение убрана", after[-1].get("reply_to") is None))
    res.append(("удалённое у всех повторно не находится (404)",
                c.delete(f"/api/chats/{ab}/messages/{m2}", params={"scope": "all"}, headers=ha).status_code == 404))
    res.append(("неизвестный scope — 400",
                c.delete(f"/api/chats/{ab}/messages/{m1}", params={"scope": "всем"}, headers=ha).status_code == 400))
    res.append(("чужой участнику чат — 403",
                c.delete(f"/api/chats/{ab}/messages/{m1}", params={"scope": "me"}, headers=hv).status_code == 403))
    res.append(("сообщение не из этого чата — 404",
                c.delete(f"/api/chats/{ab}/messages/999999", params={"scope": "me"}, headers=ha).status_code == 404))

    # ---------------- вложение: удалил у всех — файла больше нет ----------------
    pdf = b"%PDF-1.4\n" + b"x" * 200
    fmsg = c.post(f"/api/chats/{ab}/files", params={"name": "Договор.pdf"}, content=pdf,
                  headers=ha).json()
    furl = fmsg["media"]["url"] + "?token=" + boris["token"]
    res.append(("файл до удаления скачивается", c.get(furl).status_code == 200))
    c.delete(f"/api/chats/{ab}/messages/{fmsg['id']}", params={"scope": "me"}, headers=hb)
    res.append(("файл, скрытый у себя, ещё доступен остальным", c.get(furl).status_code == 200))
    c.delete(f"/api/chats/{ab}/messages/{fmsg['id']}", params={"scope": "all"}, headers=ha)
    res.append(("после «у всех» файл не отдаётся (404)", c.get(furl).status_code == 404))
    res.append(("и с диска он стёрт", not os.path.exists(srv._media_path(fmsg["media"]["id"]))))

    # ---------------- скрытое у себя нельзя переслать ----------------
    hidden_to_fwd = c.post(f"/api/chats/{ab}/messages", json={"text": "секрет"}, headers=ha).json()["id"]
    bv = c.post(f"/api/chats/direct/{victor_id}", headers=hb).json()["id"]
    c.delete(f"/api/chats/{ab}/messages/{hidden_to_fwd}", params={"scope": "me"}, headers=hb)
    r = c.post(f"/api/chats/{bv}/forward", json={"message_id": hidden_to_fwd}, headers=hb)
    res.append(("скрытое у себя переслать нельзя (404)", r.status_code == 404))
    r = c.post(f"/api/chats/{bv}/forward", json={"message_id": m1}, headers=hb)
    res.append(("видимое сообщение пересылается", r.status_code == 200))

    # ---------------- группа: кто что может ----------------
    g = c.post("/api/chats/group", json={"title": "Семья", "member_ids": [boris_id, victor_id]},
               headers=ha).json()
    gid = g["id"]
    g1 = c.post(f"/api/chats/{gid}/messages", json={"text": "от Бориса"}, headers=hb).json()["id"]
    g2 = c.post(f"/api/chats/{gid}/messages", json={"text": "от Виктора"}, headers=hv).json()["id"]
    res.append(("у группы в списке есть создатель", chats(hb)[gid].get("created_by") == anna_id))
    res.append(("участник не может удалить чужое «у всех» (403)",
                c.delete(f"/api/chats/{gid}/messages/{g1}", params={"scope": "all"}, headers=hv).status_code == 403))
    res.append(("создатель группы может удалить чужое «у всех»",
                c.delete(f"/api/chats/{gid}/messages/{g2}", params={"scope": "all"}, headers=ha).status_code == 200))
    res.append(("после удаления создателем у Виктора его нет", ids(hv, gid) == [g1]))
    res.append(("а у Бориса осталось своё", ids(hb, gid) == [g1]))
    res.append(("участник может удалить чужое «у себя»",
                c.delete(f"/api/chats/{gid}/messages/{g1}", params={"scope": "me"}, headers=hv).status_code == 200))
    res.append(("у Виктора после этого пусто", ids(hv, gid) == []))
    g3 = c.post(f"/api/chats/{gid}/messages", json={"text": "от Ани"}, headers=ha).json()["id"]
    res.append(("новое сообщение видно всем", ids(hv, gid) == [g3] and ids(hb, gid) == [g1, g3]))

    # ---------------- чат: удалить у себя ----------------
    res.append(("участник (не создатель) не может удалить группу у всех (403)",
                c.delete(f"/api/chats/{gid}", params={"scope": "all"}, headers=hb).status_code == 403))
    r = c.delete(f"/api/chats/{gid}", params={"scope": "me"}, headers=hb)
    res.append(("«у себя» чат удаляется", r.status_code == 200 and r.json().get("scope") == "me"))
    res.append(("у Бориса чата больше нет в списке", gid not in chats(hb)))
    res.append(("у Ани и Виктора чат на месте", gid in chats(ha) and gid in chats(hv)))
    res.append(("история у Бориса скрыта", ids(hb, gid) == []))
    res.append(("история у Виктора цела", ids(hv, gid) == [g3]))
    g4 = c.post(f"/api/chats/{gid}/messages", json={"text": "новое"}, headers=hv).json()["id"]
    res.append(("новое сообщение возвращает чат в список", gid in chats(hb)))
    res.append(("и показывает только его, старое остаётся скрытым", ids(hb, gid) == [g4]))
    res.append(("счётчик непрочитанных — только новое", chats(hb)[gid]["unread"] == 1))

    # ---------------- чат: удалить у обоих (личный) ----------------
    av = c.post(f"/api/chats/direct/{victor_id}", headers=ha).json()["id"]
    x1 = c.post(f"/api/chats/{av}/messages", json={"text": "раз"}, headers=ha).json()["id"]
    x2 = c.post(f"/api/chats/{av}/messages", json={"text": "два"}, headers=hv).json()["id"]
    fname = "секрет.txt"
    fm = c.post(f"/api/chats/{av}/files", params={"name": fname}, content=b"data", headers=ha).json()
    res.append(("у Виктора есть чат с Аней", av in chats(hv)))
    r = c.delete(f"/api/chats/{av}", params={"scope": "all"}, headers=hv)
    res.append(("«у обоих» в личном чате: 200", r.status_code == 200 and r.json().get("scope") == "all"))
    res.append(("у Виктора чата нет", av not in chats(hv)))
    res.append(("у Ани чата тоже нет", av not in chats(ha)))
    res.append(("сообщений больше не отдаёт (403)", c.get(f"/api/chats/{av}/messages", headers=hv).status_code == 403))
    res.append(("вложение удалено", c.get(fm["media"]["url"] + "?token=" + anna["token"]).status_code == 404))
    fresh = c.post(f"/api/chats/direct/{victor_id}", headers=ha).json()
    res.append(("личный чат открывается заново и чистый", fresh["id"] != av and
                c.get(f"/api/chats/{fresh['id']}/messages", headers=ha).json() == []))
    y1 = c.post(f"/api/chats/{fresh['id']}/messages", json={"text": "заново"}, headers=ha).json()["id"]
    res.append(("старая переписка не воскресла", ids(hv, fresh["id"]) == [y1]))

    res.append(("создатель может удалить свою группу у всех",
                c.delete(f"/api/chats/{gid}", params={"scope": "all"}, headers=ha).status_code == 200))
    res.append(("группа пропала у всех", gid not in chats(ha) and gid not in chats(hv)))

    # ---------------- вход и мусор ----------------
    res.append(("без входа удалить сообщение — 401",
                c.delete(f"/api/chats/{ab}/messages/{m1}", params={"scope": "me"}).status_code == 401))
    res.append(("без входа удалить чат — 401",
                c.delete(f"/api/chats/{ab}", params={"scope": "all"}).status_code == 401))
    res.append(("несуществующий чат — 403 (чужая земля)",
                c.delete("/api/chats/999999", params={"scope": "me"}, headers=ha).status_code == 403))
    res.append(("неизвестный scope у чата — 400",
                c.delete(f"/api/chats/{ab}", params={"scope": "все"}, headers=ha).status_code == 400))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("✓ " if good else "✗ ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
