"""Файлы, «Сохранить как», пересылка сообщений, поиск людей, создание группы.

Запуск без сервера:  python3 tests/test_files_forward.py
"""
import base64
import importlib.util
import os
import struct
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-files-")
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
    res = []
    c = TestClient(srv.app)

    def reg(username, password, display_name):
        r = c.post("/api/register", json={"username": username, "password": password,
                                          "display_name": display_name}).json()
        return r, {"Authorization": "Bearer " + r["token"]}

    anna, ha = reg("anna", "secret1", "Аня")
    boris, hb = reg("boris", "secret2", "Борис")
    victor, hv = reg("victor", "secret3", "Виктор")
    anna_id, boris_id, victor_id = anna["user"]["id"], boris["user"]["id"], victor["user"]["id"]

    chat_ab = c.post(f"/api/chats/direct/{boris_id}", headers=ha).json()
    cab = chat_ab["id"]
    chat_bv = c.post(f"/api/chats/direct/{victor_id}", headers=hb).json()
    cbv = chat_bv["id"]

    # ---------------- файлы ----------------
    pdf = b"%PDF-1.4\n" + b"x" * 500
    r = c.post(f"/api/chats/{cab}/files", params={"name": "Договор аренды.pdf", "text": "Вот файл"},
               content=pdf, headers={**ha, "Content-Type": "application/octet-stream"})
    m_file = r.json()
    res.append(("файл отправлен, 200", r.status_code == 200 and bool(m_file.get("id"))))
    med = m_file.get("media") or {}
    res.append(("вложение помечено как файл", med.get("kind") == "file"))
    res.append(("имя файла сохранилось (кириллица и пробелы)", med.get("name") == "Договор аренды.pdf"))
    res.append(("размер файла верный", med.get("size") == len(pdf)))
    res.append(("подпись к файлу на месте", m_file.get("text") == "Вот файл"))
    res.append(("файл не считается картинкой", med.get("mime") == "application/octet-stream"))

    r2 = c.post(f"/api/chats/{cab}/files", params={"name": "без подписи.txt"}, content=b"hello", headers=ha)
    res.append(("файл без подписи отправлен", r2.status_code == 200 and r2.json()["text"] == ""))
    res.append(("подпись-цитата для файла: «Файл: …»", (r2.json()["media"] or {}).get("name") == "без подписи.txt"))

    # ---------------- «Сохранить как» ----------------
    url = med["url"]
    dl = c.get(url + "?download=1&token=" + anna["token"])
    disp = dl.headers.get("content-disposition", "")
    res.append(("скачивание: 200 и те же байты", dl.status_code == 200 and dl.content == pdf))
    res.append(("скачивание: attachment с настоящим именем",
                disp.startswith("attachment") and "%D0%94%D0%BE%D0%B3%D0%BE%D0%B2%D0%BE%D1%80" in disp))
    res.append(("файл отдан как поток, а не как текст/HTML",
                dl.headers.get("content-type", "").startswith("application/octet-stream")))
    res.append(("участник чата видит файл без download", c.get(url + "?token=" + boris["token"]).status_code == 200))
    res.append(("посторонний не видит файл (403)", c.get(url + "?token=" + victor["token"]).status_code == 403))
    res.append(("без входа — 401", c.get(url).status_code == 401))

    # HTML под видом файла не открывается в нашем домене
    html = b"<html><script>alert(1)</script></html>"
    h = c.post(f"/api/chats/{cab}/files", params={"name": "evil.html"}, content=html, headers=ha).json()
    hd = c.get(h["media"]["url"] + "?download=1&token=" + anna["token"])
    res.append(("HTML-файл отдаётся только как скачиваемый octet-stream",
                hd.headers.get("content-disposition", "").startswith("attachment")
                and hd.headers.get("content-type", "").startswith("application/octet-stream")))

    # имя с путём и запрещёнными символами чистится
    bad = c.post(f"/api/chats/{cab}/files", params={"name": "../../etc/па<с>порт?.doc"},
                 content=b"data", headers=ha).json()
    res.append(("путь и запрещённые символы вырезаны из имени: «../../etc/па<с>порт?.doc» → «паспорт.doc»",
                bad["media"]["name"] == "паспорт.doc"))

    # пустой файл и слишком большой
    res.append(("пустой файл — 400",
                c.post(f"/api/chats/{cab}/files", params={"name": "0.txt"}, content=b"", headers=ha).status_code == 400))
    big = b"x" * (srv.MAX_FILE_BYTES + 1)
    res.append(("файл больше 20 МБ — 413",
                c.post(f"/api/chats/{cab}/files", params={"name": "big.bin"}, content=big, headers=ha).status_code == 413))

    # картинка, присланная «файлом», становится фото
    png = tiny_png()
    pic = c.post(f"/api/chats/{cab}/files", params={"name": "снимок.png"}, content=png, headers=ha).json()
    res.append(("PNG «файлом» показан картинкой", pic["media"]["kind"] == "image"
                and pic["media"]["mime"] == "image/png"))
    pd = c.get(pic["media"]["url"] + "?download=1&token=" + anna["token"])
    res.append(("«Сохранить» у фото даёт attachment с именем «снимок.png»",
                pd.headers.get("content-disposition", "").startswith("attachment")
                and "%D1%81%D0%BD%D0%B8%D0%BC%D0%BE%D0%BA.png" in pd.headers.get("content-disposition", "")))
    pi = c.get(pic["media"]["url"] + "?token=" + anna["token"])
    res.append(("фото без download — inline, картинкой",
                pi.headers.get("content-disposition", "").startswith("inline")
                and pi.headers.get("content-type", "").startswith("image/png")))

    # обычное фото из сообщения (старый путь base64) тоже отдаётся с именем
    img = "data:image/png;base64," + base64.b64encode(png).decode()
    m_photo = c.post(f"/api/chats/{cab}/messages", json={"text": "", "image": img, "width": 1, "height": 1}, headers=ha).json()
    res.append(("фото из сообщения — kind=image", m_photo["media"]["kind"] == "image"))
    photo_dl = c.get(m_photo["media"]["url"] + "?download=1&token=" + anna["token"])
    res.append(("у старого фото имя собирается само: photo-….jpg/png",
                photo_dl.headers.get("content-disposition", "").startswith("attachment")
                and "photo-" in photo_dl.headers.get("content-disposition", "")))

    # список чатов: последнее сообщение-файл приходит с kind/name
    chats = c.get("/api/chats", headers=ha).json()
    chat_now = next(ch for ch in chats if ch["id"] == cab)
    lm = chat_now["last_message"]
    res.append(("в списке чатов у последнего сообщения есть вложение",
                bool(lm.get("media")) and lm["media"].get("kind") in ("image", "file")))

    # ---------------- пересылка ----------------
    # Аня шлёт Борису фото; Борис пересылает его Виктору
    src = c.post(f"/api/chats/{cab}/messages", json={"text": "смотри", "image": img, "width": 1, "height": 1}, headers=ha).json()
    fwd = c.post(f"/api/chats/{cbv}/forward", json={"message_id": src["id"]}, headers=hb)
    fm = fwd.json()
    res.append(("пересылка фото: 200", fwd.status_code == 200 and bool(fm.get("id"))))
    res.append(("пересланное: автор — Борис, «переслано от Ани»",
                fm.get("user_id") == boris_id and fm.get("forward_from") == "Аня"))
    res.append(("пересланное: текст и картинка на месте",
                fm.get("text") == "смотри" and (fm.get("media") or {}).get("kind") == "image"))
    res.append(("у пересланного вложения свой id", fm["media"]["id"] != src["media"]["id"]))
    res.append(("Виктор видит пересланное фото", c.get(fm["media"]["url"] + "?token=" + victor["token"]).status_code == 200))
    res.append(("Аня (не участник нового чата) фото не видит (403)",
                c.get(fm["media"]["url"] + "?token=" + anna["token"]).status_code == 403))
    res.append(("исходное фото Борис по-прежнему видит",
                c.get(src["media"]["url"] + "?token=" + boris["token"]).status_code == 200))

    # пересылка файла
    # (файл в чате Аня—Борис; пересылает его Борис — он участник обоих чатов)
    fwd_file = c.post(f"/api/chats/{cbv}/forward", json={"message_id": m_file["id"]}, headers=hb).json()
    res.append(("пересылка файла: имя и размер сохранились",
                fwd_file["media"]["name"] == "Договор аренды.pdf" and fwd_file["media"]["size"] == len(pdf)
                and fwd_file["media"]["kind"] == "file"))
    fd = c.get(fwd_file["media"]["url"] + "?download=1&token=" + victor["token"])
    res.append(("Виктор скачивает пересланный файл", fd.status_code == 200 and fd.content == pdf))

    # пересылка текста без вложения
    t = c.post(f"/api/chats/{cab}/messages", json={"text": "просто текст"}, headers=ha).json()
    tf = c.post(f"/api/chats/{cbv}/forward", json={"message_id": t["id"]}, headers=hb).json()
    res.append(("пересылка текста: без вложения, с пометкой",
                tf.get("text") == "просто текст" and tf.get("media") is None and tf.get("forward_from") == "Аня"))

    # пересылка из чужого чата — нельзя
    res.append(("чужое сообщение переслать нельзя (403)",
                c.post(f"/api/chats/{cbv}/forward", json={"message_id": t["id"]}, headers=hv).status_code == 403))
    res.append(("в чужой чат переслать нельзя (403)",
                c.post(f"/api/chats/{cab}/forward", json={"message_id": t["id"]}, headers=hv).status_code == 403))
    res.append(("несуществующее сообщение — 404",
                c.post(f"/api/chats/{cbv}/forward", json={"message_id": 999999}, headers=hb).status_code == 404))

    # пересылка в группу
    grp = c.post("/api/chats/group", json={"title": "  Семья  ", "member_ids": [boris_id, victor_id]}, headers=ha).json()
    res.append(("группа: название обрезано", grp.get("title") == "Семья"))
    res.append(("группа: все трое участников", sorted(m["id"] for m in grp["members"]) == sorted([anna_id, boris_id, victor_id])))
    gmsg = c.post(f"/api/chats/{grp['id']}/messages", json={"text": "всем привет"}, headers=ha).json()
    gf = c.post(f"/api/chats/{cbv}/forward", json={"message_id": gmsg["id"]}, headers=hb)
    res.append(("пересылка сообщения из группы в личный чат работает", gf.status_code == 200))
    res.append(("пересланное из группы: от Ани, текст тот же",
                gf.json().get("text") == "всем привет" and gf.json().get("forward_from") == "Аня"))

    # группа без участников и с пустым названием — не создаётся
    res.append(("группа без участников — 400",
                c.post("/api/chats/group", json={"title": "Один", "member_ids": []}, headers=ha).status_code == 400))
    res.append(("группа с названием из пробелов — 400",
                c.post("/api/chats/group", json={"title": "   ", "member_ids": [boris_id]}, headers=ha).status_code == 400))

    # ---------------- поиск людей ----------------
    reg("petrov_ivan", "secret4", "Петров Иван")
    reg("artem_p", "secret5", "Артём П.")
    all_users = c.get("/api/users", headers=ha).json()
    names = [u["display_name"] for u in all_users]
    res.append(("без запроса возвращаются все, кроме себя",
                "Петров Иван" in names and "Борис" in names and "Аня" not in names))
    res.append(("поиск по имени: «петров» находит Петрова Ивана",
                [u["display_name"] for u in c.get("/api/users?q=петров", headers=ha).json()] == ["Петров Иван"]))
    res.append(("поиск не зависит от регистра: «ПЕТРОВ»", len(c.get("/api/users?q=ПЕТРОВ", headers=ha).json()) == 1))
    res.append(("поиск по двум словам: «иван петров»",
                len(c.get("/api/users?q=иван петров", headers=ha).json()) == 1))
    res.append(("«ё» и «е» не важны: «артем» находит «Артём»",
                [u["display_name"] for u in c.get("/api/users?q=артем", headers=ha).json()] == ["Артём П."]))
    res.append(("поиск по логину тоже работает: «artem»",
                len(c.get("/api/users?q=artem", headers=ha).json()) == 1))
    res.append(("несуществующее имя — пустой список", c.get("/api/users?q=ззззз", headers=ha).json() == []))
    res.append(("limit ограничивает выдачу", len(c.get("/api/users?limit=2", headers=ha).json()) == 2))
    res.append(("без входа список людей не отдаётся (401)", c.get("/api/users").status_code == 401))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("✓ " if good else "✗ ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
