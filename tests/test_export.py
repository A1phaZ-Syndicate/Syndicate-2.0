"""6.44: проверка экспорта переписки — /api/chats/{id}/export (txt и json)."""
import importlib.util
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="syndicate-export-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "export-test-key"
spec = importlib.util.spec_from_file_location("server", ROOT / "server.py")
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient


def main():
    c = TestClient(srv.app)

    def reg(name):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                            "display_name": name.title()}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"], data["token"]

    ha, a, ta = reg("owner")
    hb, b, _ = reg("member")
    hc, outsider, _ = reg("outsider")

    group = c.post("/api/chats/group", headers=ha,
                   json={"title": "Экспорт-группа", "member_ids": [b["id"]]}).json()
    cid = group["id"]
    m1 = c.post(f"/api/chats/{cid}/messages", headers=ha,
                json={"text": "Первое сообщение"}).json()
    m2 = c.post(f"/api/chats/{cid}/messages", headers=hb,
                json={"text": "Второе, с ответом", "reply_to": m1["id"]}).json()
    m3 = c.post(f"/api/chats/{cid}/messages", headers=ha,
                json={"text": "Третье — скрою у себя"}).json()

    # 1) txt: 200, вложение, все поля на месте
    r = c.get(f"/api/chats/{cid}/export", headers=ha)
    assert r.status_code == 200, r.status_code
    assert r.headers["content-type"].startswith("text/plain"), r.headers["content-type"]
    assert "attachment" in r.headers.get("content-disposition", "")
    body = r.text
    assert "Экспорт-группа" in body
    assert "[owner]".lower() in body.lower() or "Owner:" in body, body
    assert "Первое сообщение" in body and "Второе, с ответом" in body
    assert "в ответ на" in body and "Первое сообщение" in body
    assert "сообщений: 3" in body, body
    assert "\r\n" not in body  # обычные переводы строк

    # 2) скрытое «у себя» (scope=me) в выгрузку не попадает
    assert c.delete(f"/api/chats/{cid}/messages/{m3['id']}?scope=me",
                    headers=ha).status_code == 200
    body_me = c.get(f"/api/chats/{cid}/export", headers=ha).text
    assert "Третье — скрою у себя" not in body_me
    body_b = c.get(f"/api/chats/{cid}/export", headers=hb).text
    assert "Третье — скрою у себя" in body_b  # у собеседника сообщение осталось

    # 3) json: те же сообщения, что отдаёт /api/chats/{id}/messages
    j = c.get(f"/api/chats/{cid}/export", headers=ha, params={"format": "json"})
    assert j.status_code == 200
    data = j.json()
    assert data["chat"]["id"] == cid and data["chat"]["title"] == "Экспорт-группа"
    assert [m["id"] for m in data["messages"]] == [m1["id"], m2["id"]]
    assert data["messages"][1]["reply_to"]["id"] == m1["id"]

    # 4) чужой не получает выгрузку
    assert c.get(f"/api/chats/{cid}/export", headers=hc).status_code == 403
    assert c.get(f"/api/chats/{cid}/export").status_code == 401

    # 5) ссылка с токеном в query (так её отдаёт мост saveFile в APK)
    rt = c.get(f"/api/chats/{cid}/export", params={"token": ta})
    assert rt.status_code == 200 and "Первое сообщение" in rt.text

    # 6) личный чат: в заголовке — имя собеседника
    direct = c.post(f"/api/chats/direct/{b['id']}", headers=ha).json()
    c.post(f"/api/chats/{direct['id']}/messages", headers=ha, json={"text": "Привет лично"})
    dt = c.get(f"/api/chats/{direct['id']}/export", headers=ha).text
    assert "Привет лично" in dt and "Member" in dt, dt

    print("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ:", 12)


if __name__ == "__main__":
    main()
