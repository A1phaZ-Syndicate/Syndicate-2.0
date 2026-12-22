"""Видео в личных сообщениях и группах (6.38): загрузка, kind=video, проигрывание с перемоткой (Range),
скачивание, ответы и пересылка. Запуск: python3 tests/test_video.py
"""
import importlib.util
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-video-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "video-test-key"
os.environ["FEED_ENABLED"] = "0"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 400
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 200
GIF = b"GIF89a" + b"\x00" * 40


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(name):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                              "display_name": name.title()}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"], data["token"]

    ha, anna, ta = reg("anna")
    hb, boris, tb = reg("boris")
    hc, carol, tc = reg("carol")
    chat = c.post(f"/api/chats/direct/{boris['id']}", headers=ha).json()
    cid = chat["id"]

    # ---------- 1. отправили видео «файлом» — оно видео, а не файл ----------
    r = c.post(f"/api/chats/{cid}/files", params={"name": "клип.mp4"}, content=MP4, headers=ha)
    res.append(("видео загружено: 200", r.status_code == 200))
    msg = r.json()
    med = msg.get("media") or {}
    res.append(("вложение помечено kind=video, mime video/mp4",
                med.get("kind") == "video" and med.get("mime") == "video/mp4"))
    res.append(("размер и имя видео в ответе", med.get("size") == len(MP4) and med.get("name") == "клип.mp4"))
    res.append(("в тексте сообщения подписи нет", msg.get("text") == ""))

    # ---------- 2. просмотр: inline, видео-тип, перемотка Range ----------
    g = c.get(f"/api/media/{med['id']}?token=" + ta)
    res.append(("участник получает видео: 200, video/mp4, inline",
                g.status_code == 200 and g.headers.get("content-type", "").startswith("video/mp4")
                and "inline" in (g.headers.get("content-disposition") or "")
                and g.content == MP4))
    res.append(("сервер сообщает Accept-Ranges для перемотки",
                g.headers.get("accept-ranges") == "bytes"))
    g2 = c.get(f"/api/media/{med['id']}?token=" + ta, headers={"Range": "bytes=10-19"})
    res.append(("Range-запрос: 206, ровно запрошенный кусок",
                g2.status_code == 206 and g2.content == MP4[10:20]
                and (g2.headers.get("content-range") or "").startswith("bytes 10-19/")))
    g3 = c.get(f"/api/media/{med['id']}?token=" + ta, headers={"Range": "bytes=400-"})
    res.append(("Range с середины до конца: 206 и хвост файла",
                g3.status_code == 206 and g3.content == MP4[400:]))

    # ---------- 3. доступ и скачивание ----------
    res.append(("посторонний видео не видит — 403", c.get(
        f"/api/media/{med['id']}?token=" + tc).status_code == 403))
    res.append(("без входа — 401", c.get(f"/api/media/{med['id']}").status_code == 401))
    g4 = c.get(f"/api/media/{med['id']}?download=1&token=" + ta)
    res.append(("«Сохранить»: attachment и octet-stream",
                g4.status_code == 200 and "attachment" in (g4.headers.get("content-disposition") or "")
                and g4.headers.get("content-type", "").startswith("application/octet-stream")))

    # ---------- 4. лента и список чатов ----------
    hist = c.get(f"/api/chats/{cid}/messages", headers=hb).json()
    res.append(("в истории сообщение с media.kind = video", any(
        (m.get("media") or {}).get("kind") == "video" for m in hist)))
    chats = c.get("/api/chats", headers=hb).json()
    last = next(ch for ch in chats if ch["id"] == cid)["last_message"]
    res.append(("последнее сообщение чата — видео (kind=video)", (last.get("media") or {}).get("kind") == "video"))
    res.append(("превью для списка чатов — «Видео»", srv._message_preview("", last["media"]) == "Видео"))

    # ---------- 5. ответ на видео цитирует «Видео», пересылка сохраняет видео ----------
    reply = c.post(f"/api/chats/{cid}/messages", json={"text": "класс", "reply_to": msg["id"]}, headers=hb).json()
    res.append(("ответ на видео цитирует «Видео»", reply["reply_to"]["text"] == "Видео"))
    group = c.post("/api/chats/group", headers=ha, json={"title": "Кино", "member_ids": [boris["id"]]}).json()
    fwd = c.post(f"/api/chats/{group['id']}/forward", json={"message_id": msg["id"]}, headers=ha).json()
    fmed = fwd.get("media") or {}
    res.append(("пересланное видео — тоже kind=video", fmed.get("kind") == "video" and fmed.get("mime") == "video/mp4"))
    res.append(("пересланное видео — отдельный файл, но байты те же",
                fmed.get("id") != med["id"]
                and c.get(f"/api/media/{fmed.get('id')}?token=" + tb).content == MP4))

    # ---------- 6. webm и gif тоже понимаем; обычный файл остаётся файлом ----------
    r = c.post(f"/api/chats/{cid}/files", params={"name": "ролик.webm"}, content=WEBM, headers=ha).json()
    res.append(("webm — видео (video/webm)", (r.get("media") or {}).get("kind") == "video"
                and r["media"]["mime"] == "video/webm"))
    r = c.post(f"/api/chats/{cid}/files", params={"name": "гифка.gif"}, content=GIF, headers=ha).json()
    res.append(("gif-«файл» показан картинкой (image/gif)", (r.get("media") or {}).get("kind") == "image"
                and r["media"]["mime"] == "image/gif"))
    r = c.post(f"/api/chats/{cid}/files", params={"name": "заметка.txt"}, content=b"hello world", headers=ha).json()
    res.append(("обычный файл остаётся файлом (kind=file)",
                (r.get("media") or {}).get("kind") == "file"
                and r["media"]["mime"] == "application/octet-stream"))

    # ---------- 7. лимит файла поднят до 50 МБ, но он всё ещё есть ----------
    res.append(("лимит файла — 50 МБ", srv.MAX_FILE_BYTES == 50 * 1024 * 1024))
    old_max = srv.MAX_FILE_BYTES
    srv.MAX_FILE_BYTES = 10
    try:
        r = c.post(f"/api/chats/{cid}/files", params={"name": "big.mp4"}, content=MP4, headers=ha)
    finally:
        srv.MAX_FILE_BYTES = old_max
    res.append(("файл больше лимита — 413", r.status_code == 413))

    # ---------- 8. поиск: media_kind видео = video; фильтр «Файлы» видео не показывает ----------
    hits = c.get("/api/messages/search", params={"kind": "file", "limit": 50}, headers=ha).json()
    res.append(("фильтр поиска «Файлы» не показывает видео",
                all(h.get("media_kind") == "file" for h in hits)))

    failed = 0
    for name, ok in res:
        print(("OK   " if ok else "FAIL ") + name)
        if not ok:
            failed += 1
    print()
    if failed:
        print(f"ПРОВАЛЕНО: {failed} из {len(res)}")
        return 1
    print(f"ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: {len(res)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
