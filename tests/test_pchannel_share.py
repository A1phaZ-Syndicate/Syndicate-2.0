"""6.52: ссылка-приглашение в личный тематический канал (частный канал владельца).

Владелец создаёт ссылку и отзывает её; другой участник по ссылке подписывается на канал,
читает посты, но не может менять название, аватар, источники и звать других.
Сеть не нужна. Запуск: python3 tests/test_pchannel_share.py
"""
import base64
import importlib.util
import os
import struct
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-share-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "share-test-key"
os.environ["FEED_ENABLED"] = "0"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
       + struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0) + struct.pack(">I", 0) + b"\x00" * 40)


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(name):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                              "display_name": name.title()}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"]

    hb, boris = reg("boris")
    ha, anna = reg("anna")

    # ---------- владелец: свой личный канал и ссылка ----------
    ch = c.post("/api/channels/personal", json={"title": "Кино Бориса", "about": "Кино и сериалы"},
                headers=hb).json()
    cid = ch["id"]
    res.append(("личный канал создан", ch["is_personal_channel"] and ch["channel_owner_id"] == boris["id"]))
    c.post(f"/api/channels/personal/{cid}/sources", json={"source": "kinochannel"}, headers=hb)

    r = c.post(f"/api/chats/{cid}/invite", headers=hb)
    res.append(("владелец создаёт ссылку-приглашение (200)", r.status_code == 200 and bool(r.json().get("code"))))
    code = r.json()["code"]
    code2 = c.post(f"/api/chats/{cid}/invite", headers=hb).json()["code"]
    res.append(("повторный запрос возвращает ту же ссылку", code2 == code))

    res.append(("чужой участник ссылку создать не может (403)",
                c.post(f"/api/chats/{cid}/invite", headers=ha).status_code == 403))
    res.append(("чужой участник ссылку отозвать не может (403)",
                c.delete(f"/api/chats/{cid}/invite", headers=ha).status_code == 403))

    # ---------- что видно по ссылке до подписки ----------
    peek = c.get(f"/api/invites/{code}", headers=ha).json()
    res.append(("по ссылке видно, что это канал, а не группа", peek.get("is_channel") is True))
    res.append(("по ссылке видно название канала и число подписчиков",
                peek["title"] == "Кино Бориса" and peek["members"] == 1))
    res.append(("до подписки already_member = false", peek.get("already_member") is False))
    res.append(("посторонний без входа ссылку не видит (401)",
                c.get(f"/api/invites/{code}").status_code == 401))

    # ---------- подписка по ссылке ----------
    r = c.post(f"/api/invites/{code}", headers=ha)
    res.append(("подписка по ссылке (200, joined=true)", r.status_code == 200 and r.json().get("joined") is True))
    joined = r.json()["chat"]
    res.append(("подписчик получил канал: личный, я — участник",
                joined["id"] == cid and joined["is_personal_channel"] and joined["my_role"] == "member"))

    chats = c.get("/api/chats", headers=ha).json()
    res.append(("канал появился в списке чатов подписчика", any(x["id"] == cid for x in chats)))
    res.append(("подписчик читает посты канала (200)", c.get(f"/api/chats/{cid}/messages", headers=ha).status_code == 200))
    res.append(("подписчик писать в канал не может (403)",
                c.post(f"/api/chats/{cid}/messages", json={"text": "привет"}, headers=ha).status_code in (403, 400)))
    res.append(("в канале теперь 2 подписчика", c.get(f"/api/invites/{code}", headers=ha).json()["members"] == 2))

    # ---------- подписчик не управляет каналом ----------
    res.append(("подписчик не переименовывает канал (403)",
                c.put(f"/api/channels/personal/{cid}", json={"title": "взлом"}, headers=ha).status_code == 403))
    res.append(("подписчик не видит Telegram-источники (403)",
                c.get(f"/api/channels/personal/{cid}/sources", headers=ha).status_code == 403))
    res.append(("подписчик не добавляет источники (403)",
                c.post(f"/api/channels/personal/{cid}/sources", json={"source": "mash"},
                       headers=ha).status_code == 403))
    res.append(("подписчик не меняет аватар канала (403)",
                c.post(f"/api/chats/{cid}/avatar", json={"image": base64.b64encode(PNG).decode()},
                       headers=ha).status_code == 403))
    res.append(("подписчик не удаляет канал (403)",
                c.delete(f"/api/chats/{cid}?scope=all", headers=ha).status_code == 403))
    res.append(("подписчик не удаляет чужой канал у себя целиком — только отписка",
                any(x["id"] == cid for x in c.get("/api/chats", headers=ha).json())))

    # ---------- владелец ставит аватар канала ----------
    r = c.post(f"/api/chats/{cid}/avatar", json={"image": base64.b64encode(PNG).decode()}, headers=hb)
    res.append(("владелец ставит аватар канала (200)", r.status_code == 200 and r.json().get("ok") is True))
    res.append(("аватар канала — фото группы, а не герб",
                (r.json().get("avatar") or "").startswith(f"/api/group-avatar/{cid}")))
    anna_chat = next((x for x in c.get("/api/chats", headers=ha).json() if x["id"] == cid), None)
    res.append(("подписчик видит аватар канала в списке чатов",
                bool(anna_chat) and (anna_chat.get("avatar") or "").startswith(f"/api/group-avatar/{cid}")))
    res.append(("официальный канал аватар менять нельзя (403)",
                c.post("/api/chats/1/avatar", json={"image": base64.b64encode(PNG).decode()},
                       headers=hb).status_code in (403, 404)))

    # ---------- отзыв ссылки ----------
    res.append(("владелец отзывает ссылку (200)", c.delete(f"/api/chats/{cid}/invite", headers=hb).status_code == 200))
    res.append(("отозванная ссылка не открывается (404)", c.get(f"/api/invites/{code}", headers=ha).status_code == 404))
    res.append(("по отозванной ссылке подписаться нельзя (404)",
                c.post(f"/api/invites/{code}", headers=ha).status_code == 404))

    # ---------- отписка подписчика ----------
    r = c.post(f"/api/chats/{cid}/leave", headers=ha)
    res.append(("подписчик может отписаться (200)", r.status_code == 200 and r.json().get("ok") is True))
    res.append(("после отписки канала нет в списке чатов подписчика",
                not any(x["id"] == cid for x in c.get("/api/chats", headers=ha).json())))
    res.append(("после отписки посты не читаются (403)",
                c.get(f"/api/chats/{cid}/messages", headers=ha).status_code == 403))
    res.append(("канал владельца после отписки подписчика жив",
                any(x["id"] == cid for x in c.get("/api/chats", headers=hb).json())))
    res.append(("владелец свой канал покинуть не может (400)",
                c.post(f"/api/chats/{cid}/leave", headers=hb).status_code == 400))

    # ---------- новая ссылка после отзыва ----------
    new_code = c.post(f"/api/chats/{cid}/invite", headers=hb).json()["code"]
    res.append(("новая ссылка отличается от старой", new_code and new_code != code))
    r = c.post(f"/api/invites/{new_code}", headers=ha)
    res.append(("по новой ссылке подписчик возвращается в канал", r.status_code == 200 and r.json().get("joined") is True))
    res.append(("подписчик снова читает посты (200)", c.get(f"/api/chats/{cid}/messages", headers=ha).status_code == 200))
    res.append(("чужой личный канал не попадает в общий каталог",
                not any(x.get("id") == cid for x in c.get("/api/channels", headers=ha).json()
                        if not x.get("official"))))

    failed = [n for n, good in res if not good]
    for name, good in res:
        print(("OK   " if good else "FAIL ") + name)
    print()
    print("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "ПРОВАЛЕНО: %d" % len(failed))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
