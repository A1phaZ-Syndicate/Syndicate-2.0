"""Integration checks for edit/reactions/pins, group administration and message search."""
import asyncio
import importlib.util
import os
import tempfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="syndicate-features-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "features-test-key"
spec = importlib.util.spec_from_file_location("server", ROOT / "server.py")
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient


def main():
    c = TestClient(srv.app)
    def reg(name):
        data = c.post("/api/register", json={"username":name,"password":"secret123","display_name":name.title()}).json()
        return {"Authorization":"Bearer "+data["token"]}, data["user"]
    ha, a = reg("owner")
    hb, b = reg("member")
    hc, outsider = reg("outsider")
    group = c.post("/api/chats/group",headers=ha,json={"title":"Test group","member_ids":[b["id"]]}).json()
    cid = group["id"]
    msg = c.post(f"/api/chats/{cid}/messages",headers=ha,json={"text":"Привет, Ёж!"}).json()
    mid = msg["id"]

    r = c.put(f"/api/chats/{cid}/messages/{mid}",headers=ha,json={"text":"Привет, Ёж!"})
    assert r.status_code == 200 and r.json()["edited_at"]
    assert c.put(f"/api/chats/{cid}/messages/{mid}",headers=hb,json={"text":"чужое"}).status_code == 403
    r = c.post(f"/api/chats/{cid}/messages/{mid}/reactions",headers=hb,json={"emoji":"❤️"})
    assert r.status_code == 200 and r.json()[0]["count"] == 1
    assert c.post(f"/api/chats/{cid}/messages/{mid}/reactions",headers=hb,json={"emoji":"❤️"}).json() == []
    assert c.post(f"/api/chats/{cid}/messages/{mid}/pin",headers=hb).status_code == 403
    assert c.post(f"/api/chats/{cid}/messages/{mid}/pin",headers=ha).json()["pinned"] is True
    assert c.get(f"/api/chats/{cid}/messages/search",headers=hb,params={"q":"ёж"}).json()[0]["id"] == mid
    assert c.get(f"/api/chats/{cid}/messages/search",headers=hb,params={"q":"еж"}).json()[0]["id"] == mid
    assert c.get(f"/api/chats/{cid}/messages/search",headers=hc,params={"q":"ёж"}).status_code == 403
    # Group avatar: upload works for the creator/admin, not for ordinary members.
    image = "data:image/png;base64," + "iVBORw0KGgo="  # valid PNG signature for endpoint validation
    assert c.post(f"/api/chats/{cid}/avatar",headers=hb,json={"image":image}).status_code == 403
    assert c.put(f"/api/chats/{cid}/members/{b['id']}",headers=ha,json={"role":"admin"}).status_code == 200
    admin_upload = c.post(f"/api/chats/{cid}/avatar",headers=hb,json={"image":image})
    assert admin_upload.status_code == 200 and admin_upload.json()["avatar"]
    assert c.delete(f"/api/chats/{cid}/avatar",headers=hb).status_code == 200
    assert c.put(f"/api/chats/{cid}/members/{b['id']}",headers=ha,json={"role":"member"}).status_code == 200
    uploaded = c.post(f"/api/chats/{cid}/avatar",headers=ha,json={"image":image})
    assert uploaded.status_code == 200 and uploaded.json()["avatar"].startswith("/api/group-avatar/")
    assert c.get(uploaded.json()["avatar"].split("?")[0]).status_code == 200
    assert next(x for x in c.get("/api/chats",headers=hb).json() if x["id"] == cid)["avatar"] == uploaded.json()["avatar"]
    assert c.delete(f"/api/chats/{cid}/avatar",headers=hb).status_code == 403
    assert c.delete(f"/api/chats/{cid}/avatar",headers=ha).status_code == 200
    assert next(x for x in c.get("/api/chats",headers=ha).json() if x["id"] == cid)["avatar"] is None
    assert c.put(f"/api/chats/{cid}",headers=hb,json={"title":"Nope"}).status_code == 403
    assert c.put(f"/api/chats/{cid}",headers=ha,json={"title":"Renamed"}).json()["title"] == "Renamed"
    assert c.post(f"/api/chats/{cid}/members",headers=hb,json={"user_id":outsider["id"]}).status_code == 403
    assert c.post(f"/api/chats/{cid}/members",headers=ha,json={"user_id":outsider["id"]}).status_code == 200
    assert c.put(f"/api/chats/{cid}/members/{outsider['id']}",headers=ha,json={"role":"admin"}).status_code == 200
    assert c.put(f"/api/chats/{cid}/members/{a['id']}",headers=ha,json={"role":"member"}).status_code == 400
    assert c.delete(f"/api/chats/{cid}/members/{b['id']}",headers=ha).status_code == 200
    chats = [x for x in c.get("/api/chats",headers=ha).json() if x["id"] == cid]
    assert chats[0]["title"] == "Renamed" and chats[0]["pinned_message_id"] == mid

    # 6.23: закрепление и «без звука» — личная настройка участника, у других не меняется.
    r = c.put(f"/api/chats/{cid}/settings",headers=ha,json={"pinned":True,"muted":True})
    assert r.status_code == 200 and r.json()["pinned"] is True and r.json()["muted"] is True
    assert c.put(f"/api/chats/{cid}/settings",headers=hb,json={"pinned":True}).status_code == 403
    mine = next(x for x in c.get("/api/chats",headers=ha).json() if x["id"] == cid)
    assert mine["pinned"] is True and mine["muted"] is True
    other = next(x for x in c.get("/api/chats",headers=hc).json() if x["id"] == cid)
    assert other["pinned"] is False and other["muted"] is False
    assert c.put(f"/api/chats/{cid}/settings",headers=ha,json={"pinned":False}).json()["pinned"] is False
    assert c.put("/api/chats/999999/settings",headers=ha,json={"pinned":True}).status_code == 403

    # 6.23: ссылка-приглашение — одна активная на группу, только создатель/админ.
    assert c.post(f"/api/chats/{cid}/invite",headers=hb).status_code == 403   # b не в группе
    inv = c.post(f"/api/chats/{cid}/invite",headers=ha)                        # создатель
    assert inv.status_code == 200 and inv.json()["code"]
    code = inv.json()["code"]
    assert c.post(f"/api/chats/{cid}/invite",headers=ha).json()["code"] == code
    assert c.get(f"/api/chats/{cid}/invite",headers=ha).json()["code"] == code
    assert c.get(f"/api/chats/{cid}/invite",headers=hc).json()["code"] == code  # админ видит ту же ссылку
    peek = c.get(f"/api/invites/{code}",headers=hb)
    assert peek.status_code == 200 and peek.json()["chat_id"] == cid
    assert peek.json()["already_member"] is False and peek.json()["title"] == "Renamed"
    assert c.get("/api/invites/no-such-code",headers=hb).status_code == 404
    joined = c.post(f"/api/invites/{code}",headers=hb)
    assert joined.status_code == 200 and joined.json()["joined"] is True
    assert joined.json()["chat"]["id"] == cid
    assert any(ch["id"] == cid for ch in c.get("/api/chats",headers=hb).json())
    again = c.post(f"/api/invites/{code}",headers=hb)
    assert again.status_code == 200 and again.json()["joined"] is False
    assert c.get(f"/api/invites/{code}",headers=hb).json()["already_member"] is True
    assert c.post(f"/api/chats/{cid}/invite",headers=hb).status_code == 403   # обычный участник
    assert c.delete(f"/api/chats/{cid}/invite",headers=hb).status_code == 403
    assert c.delete(f"/api/chats/{cid}/invite",headers=hc).status_code == 200  # админ может отозвать
    assert c.get(f"/api/invites/{code}",headers=hb).status_code == 404
    assert c.post(f"/api/invites/{code}",headers=hc).status_code == 404
    assert c.get(f"/api/chats/{cid}/invite",headers=ha).json()["code"] is None
    new_code = c.post(f"/api/chats/{cid}/invite",headers=hc).json()["code"]
    assert new_code and new_code != code                                      # новая ссылка после отзыва

    # 6.23: упоминание @логин распознаётся только среди участников чата.
    with closing(srv.db()) as conn:
        assert set(srv._mention_ids(conn,cid,"Привет @owner и @member, а @nobody мимо!")) == {a["id"],b["id"]}
        assert srv._mention_ids(conn,cid,"без упоминаний @") == []

    # 6.23: «без звука» гасит push, но упоминание @логин всё равно пробивается.
    captured = []
    orig_push = srv.push_soon
    srv.push_soon = lambda ids,payload,exclude=None: captured.append((list(ids),payload))
    try:
        assert c.put(f"/api/chats/{cid}/settings",headers=hb,json={"muted":True}).status_code == 200
        titles = {a["id"]:"Renamed",b["id"]:"Renamed",outsider["id"]:"Renamed"}
        plain = {"chat_id":cid,"text":"ага","id":1,"user_id":a["id"]}
        asyncio.run(srv._announce_message([a["id"],b["id"],outsider["id"]],titles,plain,a,"ага"))
        ids,push = captured[-1]
        assert b["id"] not in ids and outsider["id"] in ids and a["id"] not in ids
        assert "упомянули" not in push(outsider["id"])["title"]
        ping = dict(plain,text="эй @member")
        asyncio.run(srv._announce_message([a["id"],b["id"],outsider["id"]],titles,ping,a,"эй @member"))
        ids,push = captured[-1]
        assert b["id"] in ids and "упомянули" in push(b["id"])["title"]
    finally:
        srv.push_soon = orig_push

    print("FEATURE TESTS PASSED: edit, reaction toggle, pin permissions, search, group admin, chat settings, invite links, mentions")

if __name__ == "__main__":
    main()
