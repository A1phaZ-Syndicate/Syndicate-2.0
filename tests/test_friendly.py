"""6.58: дружелюбие на сервере — галочки «прочитано», «Избранное» (чат с собой), голосовые.

Запуск без сервера:  python3 tests/test_friendly.py
"""
import importlib.util
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-friendly-")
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
    anna_id, boris_id = anna["user"]["id"], boris["user"]["id"]

    # ---------------- галочки «прочитано» в личке ----------------
    direct = c.post(f"/api/chats/direct/{boris_id}", headers=ha).json()
    did = direct["id"]
    m1 = c.post(f"/api/chats/{did}/messages", json={"text": "привет"}, headers=ha).json()
    res.append(("в личке у сообщения пока нет отметки собеседника (peer_last_read_id = 0)",
                chats(ha)[did].get("peer_last_read_id") == 0))
    r = c.post(f"/api/chats/{did}/read", json={"last_read_id": m1["id"]}, headers=hb)
    res.append(("собеседник отметил прочитанным — 200", r.status_code == 200))
    res.append(("отправитель видит peer_last_read_id = id сообщения (две галочки)",
                chats(ha)[did].get("peer_last_read_id") == m1["id"]))
    res.append(("у самого читателя своя отметка легла в last_read_id (а не в peer_last_read_id)",
                chats(hb)[did].get("last_read_id") == m1["id"]))
    res.append(("в peer_last_read_id у читателя — отметка собеседника (он писал это сообщение)",
                chats(hb)[did].get("peer_last_read_id") == m1["id"]))
    m2 = c.post(f"/api/chats/{did}/messages", json={"text": "ещё одно"}, headers=ha).json()
    res.append(("новое сообщение — снова одна галочка (peer_last_read_id меньше id)",
                chats(ha)[did].get("peer_last_read_id") == m1["id"] < m2["id"]))
    c.post(f"/api/chats/{did}/read", json={"last_read_id": m2["id"]}, headers=hb)
    res.append(("дочитал до второго — две галочки и на нём",
                chats(ha)[did].get("peer_last_read_id") == m2["id"]))
    g = c.post("/api/chats/group", json={"title": "Группа", "member_ids": [boris_id]}, headers=ha).json()
    res.append(("в группе peer_last_read_id не используется (None)",
                chats(ha)[g["id"]].get("peer_last_read_id") is None))

    # ---------------- «Избранное» — чат с самим собой ----------------
    r = c.post(f"/api/chats/direct/{anna_id}", headers=ha)
    res.append(("можно открыть чат с самим собой — 200", r.status_code == 200))
    saved = r.json()
    res.append(("это личный чат с названием «Заметки»", saved.get("type") == "direct" and saved.get("title") == "Заметки"))
    res.append(("в «Избранном» ровно один участник — я сам",
                [m["id"] for m in saved.get("members", [])] == [anna_id]))
    r2 = c.post(f"/api/chats/direct/{anna_id}", headers=ha).json()
    res.append(("повторное открытие — тот же чат, не дублируется", r2.get("id") == saved["id"]))
    note = c.post(f"/api/chats/{saved['id']}/messages", json={"text": "не забыть купить хлеб"}, headers=ha)
    res.append(("в «Избранное» можно писать", note.status_code == 200 and note.json()["text"] == "не забыть купить хлеб"))
    res.append(("заметка видна в истории «Избранного»",
                [m["id"] for m in c.get(f"/api/chats/{saved['id']}/messages", headers=ha).json()] == [note.json()["id"]]))
    res.append(("чужой «Избранного» не видит — 403",
                c.get(f"/api/chats/{saved['id']}/messages", headers=hb).status_code == 403))
    res.append(("в «Избранном» нет непрочитанных (свои сообщения не считаются)",
                chats(ha)[saved["id"]].get("unread") == 0))

    # ---------------- голосовые сообщения ----------------
    # Минимальный «голосовой» файл: заголовок EBML (webm) — по нему сервер и раньше узнавал видео,
    # но с voice=1 должен сохранить как аудио.
    webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 60
    r = c.post(f"/api/chats/{did}/files?name=voice.webm&voice=1", content=webm,
               headers={**ha, "Content-Type": "application/octet-stream"})
    res.append(("голосовое загружено — 200", r.status_code == 200))
    vm = r.json()
    res.append(("вложение помечено как аудио (kind = audio, mime audio/webm)",
                (vm.get("media") or {}).get("kind") == "audio" and (vm.get("media") or {}).get("mime") == "audio/webm"))
    gv = c.get(f"/api/media/{vm['media']['id']}", headers=ha)
    res.append(("голосовое отдаётся браузеру как аудио (Content-Type audio/webm, не скачивание)",
                gv.status_code == 200 and gv.headers.get("content-type", "").startswith("audio/webm")
                and "attachment" not in gv.headers.get("content-disposition", "")))
    r = c.post(f"/api/chats/{did}/files?name=voice.webm", content=webm,
               headers={**ha, "Content-Type": "application/octet-stream"})
    res.append(("тот же файл без voice=1 — по-прежнему видео (старое поведение не сломано)",
                r.status_code == 200 and (r.json().get("media") or {}).get("kind") == "video"))
    ogg = b"OggS" + b"\x00" * 60
    r = c.post(f"/api/chats/{did}/files?name=voice.ogg&voice=1", content=ogg,
               headers={**ha, "Content-Type": "application/octet-stream"})
    res.append(("ogg с voice=1 — audio/ogg",
                r.status_code == 200 and (r.json().get("media") or {}).get("mime") == "audio/ogg"))
    mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 60
    r = c.post(f"/api/chats/{did}/files?name=voice.m4a&voice=1", content=mp4,
               headers={**ha, "Content-Type": "application/octet-stream"})
    res.append(("m4a с voice=1 — audio/mp4",
                r.status_code == 200 and (r.json().get("media") or {}).get("mime") == "audio/mp4"))
    res.append(("в списке чатов последнее сообщение — голосовое (media.kind = audio)",
                ((chats(ha)[did].get("last_message") or {}).get("media") or {}).get("kind") == "audio"))
    res.append(("подпись голосового в цитате/списке — «Голосовое сообщение» (media_text)",
                srv._media_text(vm["media"]["id"], None, "audio/webm") == "Голосовое сообщение"))

    # ---------------- смена своего пароля (6.58, пункт 2) ----------------
    r = c.post("/api/me/password", json={"current_password": "secret1", "new_password": "secret1"}, headers=ha)
    res.append(("сменить пароль на тот же — 400 (новый совпадает с текущим)", r.status_code == 400))
    r = c.post("/api/me/password", json={"current_password": "wrong", "new_password": "secret9"}, headers=ha)
    res.append(("сменить пароль с неверным текущим — 403", r.status_code == 403))
    r = c.post("/api/me/password", json={"current_password": "secret1", "new_password": "123"}, headers=ha)
    res.append(("слишком короткий новый пароль — 422", r.status_code == 422))
    r = c.post("/api/me/password", json={"current_password": "secret1", "new_password": "secret9"})
    res.append(("без входа пароль не сменить — 401", r.status_code == 401))
    r = c.post("/api/me/password", json={"current_password": "secret1", "new_password": "secret9"}, headers=ha)
    res.append(("свой пароль сменился — 200, ok", r.status_code == 200 and r.json().get("ok") is True))
    r = c.post("/api/login", json={"username": "anna", "password": "secret1"})
    res.append(("старый пароль больше не пускает — 401", r.status_code == 401))
    r = c.post("/api/login", json={"username": "anna", "password": "secret9"})
    res.append(("новый пароль пускает — 200, токен есть", r.status_code == 200 and bool(r.json().get("token"))))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("✓ " if good else "✗ ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
