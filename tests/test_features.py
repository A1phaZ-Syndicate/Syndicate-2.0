"""Integration checks for edit/reactions/pins, group administration and message search."""
import importlib.util
import os
import tempfile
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
    assert c.put(f"/api/chats/{cid}",headers=hb,json={"title":"Nope"}).status_code == 403
    assert c.put(f"/api/chats/{cid}",headers=ha,json={"title":"Renamed"}).json()["title"] == "Renamed"
    assert c.post(f"/api/chats/{cid}/members",headers=hb,json={"user_id":outsider["id"]}).status_code == 403
    assert c.post(f"/api/chats/{cid}/members",headers=ha,json={"user_id":outsider["id"]}).status_code == 200
    assert c.put(f"/api/chats/{cid}/members/{outsider['id']}",headers=ha,json={"role":"admin"}).status_code == 200
    assert c.put(f"/api/chats/{cid}/members/{a['id']}",headers=ha,json={"role":"member"}).status_code == 400
    assert c.delete(f"/api/chats/{cid}/members/{b['id']}",headers=ha).status_code == 200
    chats = c.get("/api/chats",headers=ha).json()
    assert chats[0]["title"] == "Renamed" and chats[0]["pinned_message_id"] == mid
    print("FEATURE TESTS PASSED: edit, reaction toggle, pin permissions, search, group admin")

if __name__ == "__main__":
    main()
