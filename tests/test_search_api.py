"""Поиск по всей переписке и защита от дублей по client_id (6.28).

Поиск: GET /api/messages/search?q=&kind=all|photo|file|link&limit=
  • находит слова в личных чатах, группах и каналах, где я состою;
  • регистр и «ё»/«е» не важны; видны название чата, автор, дата, текст;
  • фильтры: все / фото / файлы / ссылки;
  • удалённое у себя и скрытая часть чатов в выдачу не попадают, чужие чаты — тоже.

Дедупликация: повтор POST .../messages (или .../files) с тем же client_id не создаёт второе
сообщение, а возвращает уже созданное.

Запуск: python3 tests/test_search_api.py
"""
import base64
import importlib.util
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-search-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "search-test-key"
os.environ["FEED_ENABLED"] = "0"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 96
PHOTO_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(name, display):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                             "display_name": display}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"]

    ha, alice = reg("alice", "Алиса")
    hb, bob = reg("bob", "Боб")
    hc, carol = reg("carol", "Кэрол")

    direct = c.post(f"/api/chats/direct/{bob['id']}", headers=ha).json()
    group = c.post("/api/chats/group", headers=ha,
                   json={"title": "Туманы", "member_ids": [bob["id"]]}).json()
    # Чат, куда Алису не звали: его сообщения искать нельзя.
    foreign_chat = c.post(f"/api/chats/direct/{carol['id']}", headers=hb).json()

    def send(headers, chat, text, **extra):
        body = {"text": text}
        body.update(extra)
        r = c.post(f"/api/chats/{chat['id']}/messages", headers=headers, json=body)
        assert r.status_code == 200, r.text
        return r.json()

    m_direct = send(hb, direct, "Привет, Ёжик и кактус")
    m_photo = send(ha, direct, "ёжик на фото", image=PHOTO_URL, width=10, height=10)
    m_link = send(ha, direct, "Смотри https://example.com/ezhik — ёжик там")
    m_group = send(hb, group, "ёжик в тумане")
    m_foreign = send(hb, foreign_chat, "ёжик чужой")
    r_file = c.post(f"/api/chats/{group['id']}/files",
                    params={"name": "ежик.txt", "text": "файл про ежика"},
                    headers=ha, content=b"hello-file")
    assert r_file.status_code == 200, r_file.text
    m_file = r_file.json()

    def search(headers, **params):
        r = c.get("/api/messages/search", headers=headers, params=params)
        assert r.status_code == 200, r.text
        return r.json()

    ids = lambda hits: [h["id"] for h in hits]

    # ---------- 1. поиск по словам ----------
    hits = search(ha, q="ежик")
    found = ids(hits)
    res.append(("поиск находит сообщения из личного чата и группы",
                m_direct["id"] in found and m_group["id"] in found and m_file["id"] in found))
    res.append(("поиск не находит сообщения чужого чата", m_foreign["id"] not in found))
    res.append(("«ё» и «е» не различаются", m_direct["id"] in ids(search(ha, q="ЕЖИК"))))
    res.append(("регистр не важен", ids(search(ha, q="Привет, ежик и кактус")) == [m_direct["id"]]))
    res.append(("все слова запроса должны быть в сообщении",
                m_group["id"] not in ids(search(ha, q="ежик тумане кактус"))))
    res.append(("пустой запрос без фильтра — пустая выдача", search(ha, q="") == []))
    res.append(("запрос без q тоже не вываливает всё", search(ha) == []))
    res.append(("в выдаче есть название чата", any(h["chat_title"] == "Туманы" for h in hits)))
    res.append(("название личного чата — имя собеседника",
                next(h for h in hits if h["id"] == m_direct["id"])["chat_title"] == "Боб"))
    one = next(h for h in hits if h["id"] == m_direct["id"])
    res.append(("в выдаче есть автор, цвет, дата и текст",
                one["author_name"] == "Боб" and one["author_color"] and one["created_at"] > 0
                and one["text"] == "Привет, Ёжик и кактус"))
    res.append(("в выдаче есть вид чата и признак канала",
                one["chat_type"] == "direct" and one["is_channel"] is False))
    res.append(("у текстового сообщения media_kind = None", one["media_kind"] is None))
    res.append(("сообщение другой участницы (Кэрол) ей видно",
                m_foreign["id"] in ids(search(hc, q="ежик"))))

    # ---------- 2. фильтры ----------
    res.append(("фильтр «Фото» — только фото", ids(search(ha, q="ежик", kind="photo")) == [m_photo["id"]]))
    photos_any = search(ha, kind="photo")
    res.append(("фильтр «Фото» без слов тоже работает",
                m_photo["id"] in ids(photos_any)
                and all(h["media_kind"] == "image" for h in photos_any)))
    res.append(("фильтр «Файлы» — только файлы", ids(search(ha, q="ежик", kind="file")) == [m_file["id"]]))
    links_hits = search(ha, q="ежик", kind="link")
    res.append(("фильтр «Ссылки» — только сообщения со ссылкой",
                ids(links_hits) == [m_link["id"]]))
    res.append(("в фильтре «Ссылки» только сообщения со ссылкой",
                all("http" in h["text"] or "www." in h["text"] for h in search(ha, kind="link"))))
    res.append(("фильтр «Ссылки» без слов находит ссылку", m_link["id"] in ids(search(ha, kind="link"))))
    res.append(("фильтр «Фото» не показывает текстовые сообщения с тем же словом",
                m_direct["id"] not in ids(search(ha, q="ежик", kind="photo"))))
    ph = search(ha, q="ежик", kind="photo")[0]
    res.append(("у фото в выдаче media_kind = image",
                ph["media_kind"] == "image"))
    fl = search(ha, q="ежик", kind="file")[0]
    res.append(("у файла в выдаче media_kind = file и его имя",
                fl["media_kind"] == "file" and fl["media_name"] == "ежик.txt"))
    res.append(("неизвестный вид поиска считается «все»",
                ids(search(ha, q="ежик", kind="video")) == ids(hits)))

    # ---------- 3. limit ----------
    res.append(("limit ограничивает выдачу", len(search(ha, q="ежик", limit=1)) == 1))
    res.append(("limit больше 100 режется до 100", len(search(ha, q="ежик", limit=1000)) <= 100))

    # ---------- 4. удалённое и скрытое ----------
    r = c.delete(f"/api/chats/{group['id']}/messages/{m_group['id']}", headers=ha, params={"scope": "me"})
    res.append(("удалить у себя — 200", r.status_code == 200))
    res.append(("удалённое у себя в поиск не попадает", m_group["id"] not in ids(search(ha, q="ежик"))))
    res.append(("у Боба это сообщение по-прежнему в поиске", m_group["id"] in ids(search(hb, q="ежик"))))

    # скрыть весь чат у себя
    r = c.delete(f"/api/chats/{direct['id']}", headers=ha, params={"scope": "me"})
    res.append(("удалить чат у себя — 200", r.status_code == 200))
    hits_after = ids(search(ha, q="ежик"))
    res.append(("скрытая у меня часть чата в поиск не попадает",
                m_direct["id"] not in hits_after and m_photo["id"] not in hits_after
                and m_link["id"] not in hits_after))
    res.append(("доступ к чужому чату поиском не получить: Боб всё ещё видит свой чат с Кэрол",
                m_foreign["id"] in ids(search(hb, q="ежик"))))

    # ---------- 5. повтор по client_id ----------
    r1 = c.post(f"/api/chats/{group['id']}/messages", headers=ha,
                json={"text": "одно сообщение", "client_id": "cid-1"})
    r2 = c.post(f"/api/chats/{group['id']}/messages", headers=ha,
                json={"text": "одно сообщение", "client_id": "cid-1"})
    res.append(("повтор с тем же client_id — 200", r1.status_code == 200 and r2.status_code == 200))
    res.append(("повтор с тем же client_id возвращает то же сообщение",
                r1.json()["id"] == r2.json()["id"]))
    res.append(("в сообщении есть client_id", r1.json().get("client_id") == "cid-1"))
    hist = c.get(f"/api/chats/{group['id']}/messages", headers=ha).json()
    res.append(("в истории сообщение ровно одно",
                sum(1 for m in hist if m.get("text") == "одно сообщение") == 1))
    r3 = c.post(f"/api/chats/{group['id']}/messages", headers=ha,
                json={"text": "другое сообщение", "client_id": "cid-2"})
    res.append(("другой client_id — новое сообщение", r3.json()["id"] != r1.json()["id"]))
    r4 = c.post(f"/api/chats/{group['id']}/messages", headers=hb,
                json={"text": "одно сообщение", "client_id": "cid-1"})
    res.append(("у другого участника тот же client_id — своё сообщение",
                r4.json()["id"] != r1.json()["id"] and r4.status_code == 200))
    r5 = c.post(f"/api/chats/{group['id']}/messages", headers=ha,
                json={"text": "без номера попытки"})
    r6 = c.post(f"/api/chats/{group['id']}/messages", headers=ha,
                json={"text": "без номера попытки"})
    res.append(("без client_id два одинаковых сообщения остаются двумя",
                r5.json()["id"] != r6.json()["id"]))
    res.append(("слишком длинный client_id не принимается",
                c.post(f"/api/chats/{group['id']}/messages", headers=ha,
                       json={"text": "x", "client_id": "c" * 65}).status_code == 422))

    # ---------- 6. файлы с client_id ----------
    f1 = c.post(f"/api/chats/{group['id']}/files",
                params={"name": "договор.pdf", "text": "документ", "client_id": "file-1"},
                headers=ha, content=b"%PDF-1.4 fake")
    f2 = c.post(f"/api/chats/{group['id']}/files",
                params={"name": "договор.pdf", "text": "документ", "client_id": "file-1"},
                headers=ha, content=b"%PDF-1.4 fake")
    res.append(("повтор файла с тем же client_id — то же сообщение",
                f1.status_code == 200 and f2.status_code == 200 and f1.json()["id"] == f2.json()["id"]))
    hist = c.get(f"/api/chats/{group['id']}/messages", headers=ha).json()
    res.append(("файл в истории один",
                sum(1 for m in hist if m.get("text") == "документ") == 1))
    res.append(("у файла есть client_id", f1.json().get("client_id") == "file-1"))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("OK " if good else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
