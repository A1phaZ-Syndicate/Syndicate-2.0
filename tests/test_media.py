"""Ответы на сообщения и фото в переписке. Запуск без сервера:
   python3 tests/test_media.py
"""
import base64
import importlib.util
import os
import struct
import sys
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-media-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "test-key"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402


def tiny_png() -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
            + chunk(b"IEND", b""))


def main() -> int:
    c = TestClient(srv.app)
    a = c.post("/api/register", json={"username": "ann", "password": "secret1", "display_name": "Аня"}).json()
    b = c.post("/api/register", json={"username": "bor", "password": "secret2", "display_name": "Боря"}).json()
    d = c.post("/api/register", json={"username": "vic", "password": "secret3", "display_name": "Вик"}).json()
    ha = {"Authorization": "Bearer " + a["token"]}
    hb = {"Authorization": "Bearer " + b["token"]}
    hd = {"Authorization": "Bearer " + d["token"]}
    chat = c.post(f"/api/chats/direct/{b['user']['id']}", headers=ha).json()
    cid = chat["id"]

    res = []
    m1 = c.post(f"/api/chats/{cid}/messages", json={"text": "Привет"}, headers=ha).json()
    res.append(("обычное сообщение без ответа и фото", m1["reply_to"] is None and m1["media"] is None))

    m2 = c.post(f"/api/chats/{cid}/messages", json={"text": "И тебе", "reply_to": m1["id"]}, headers=hb).json()
    res.append(("ответ содержит автора и текст цитаты",
                m2["reply_to"]["id"] == m1["id"] and m2["reply_to"]["author_name"] == "Аня"
                and m2["reply_to"]["text"] == "Привет"))

    hist = c.get(f"/api/chats/{cid}/messages", headers=ha).json()
    res.append(("цитата приходит в истории", hist[-1]["reply_to"]["text"] == "Привет"))

    img = "data:image/png;base64," + base64.b64encode(tiny_png()).decode()
    m3 = c.post(f"/api/chats/{cid}/messages", json={"text": "", "image": img, "width": 1, "height": 1}, headers=ha).json()
    res.append(("фото без подписи сохранено", bool(m3["media"]) and m3["text"] == ""))
    res.append(("размеры фото вернулись", m3["media"]["width"] == 1 and m3["media"]["height"] == 1))

    g = c.get(m3["media"]["url"] + "?token=" + a["token"])
    res.append(("участник получает картинку", g.status_code == 200 and g.content[:4] == b"\x89PNG"))
    res.append(("посторонний получает 403", c.get(m3["media"]["url"] + "?token=" + d["token"]).status_code == 403))
    res.append(("без входа 401", c.get(m3["media"]["url"]).status_code == 401))

    other = c.post(f"/api/chats/direct/{d['user']['id']}", headers=ha).json()
    res.append(("ответ на сообщение из другого чата отбит",
                c.post(f"/api/chats/{other['id']}/messages", json={"text": "x", "reply_to": m1["id"]},
                       headers=ha).status_code == 400))
    res.append(("ответ на несуществующее сообщение отбит",
                c.post(f"/api/chats/{cid}/messages", json={"text": "x", "reply_to": 99999},
                       headers=ha).status_code == 400))
    res.append(("пустое сообщение отбито",
                c.post(f"/api/chats/{cid}/messages", json={"text": ""}, headers=ha).status_code == 400))
    bad = "data:image/png;base64," + base64.b64encode(b"not an image" * 4).decode()
    res.append(("мусор вместо фото отбит",
                c.post(f"/api/chats/{cid}/messages", json={"image": bad}, headers=ha).status_code == 400))
    big = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"0" * (3 * 1024 * 1024 + 10)).decode()
    res.append(("фото больше 3 МБ отбито",
                c.post(f"/api/chats/{cid}/messages", json={"image": big}, headers=ha).status_code == 413))

    m4 = c.post(f"/api/chats/{cid}/messages",
                json={"text": "Смотри", "image": img, "reply_to": m1["id"], "width": 1, "height": 1},
                headers=hb).json()
    res.append(("подпись + фото + ответ в одном сообщении",
                m4["text"] == "Смотри" and bool(m4["media"]) and m4["reply_to"]["id"] == m1["id"]))

    chats = c.get("/api/chats", headers=ha).json()
    last = next(ch for ch in chats if ch["id"] == cid)["last_message"]
    res.append(("последнее сообщение в списке чатов с фото", bool(last["media"]) and last["text"] == "Смотри"))

    m5 = c.post(f"/api/chats/{cid}/messages", json={"text": "красиво", "reply_to": m3["id"]}, headers=hb).json()
    res.append(("ответ на фото без подписи цитирует «Фото»", m5["reply_to"]["text"] == "Фото"))

    chats = c.get("/api/chats", headers=ha).json()
    res.append(("в списке чатов видна цитата последнего ответа",
                next(ch for ch in chats if ch["id"] == cid)["last_message"]["reply_to"]["text"] == "Фото"))

    failed = 0
    for name, ok in res:
        print(("✓ " if ok else "✗ ") + name)
        failed += 0 if ok else 1
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
