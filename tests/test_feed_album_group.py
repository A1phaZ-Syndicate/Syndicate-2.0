"""6.43: пост из Telegram — ОДНО сообщение с подписью канала-источника и альбомом вложений.

Раньше альбом (несколько фото/видео в одном посте) приезжал пачкой отдельных сообщений.
Теперь: одно сообщение, вложения по порядку в message_media, над постом — «Переслано из @канал».
Проверяем: группировку альбома, источник, повтор при сбое скачивания (альбом не режется),
удаление сообщения/чистку канала вместе со ВСЕМИ вложениями альбома.

Сеть не нужна: _fetch_bytes подменяется. Запуск: python3 tests/test_feed_album_group.py
"""
import importlib.util
import os
import struct
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-album-group-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "album-group-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
       + struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0) + struct.pack(">I", 0))
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 60


def png_of(w: int, h: int) -> bytes:
    head = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
            + struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0) + struct.pack(">I", 0))
    return head + b"\x00" * 40


def photo(name: str) -> str:
    return ('<a class="tgme_widget_message_photo_wrap grouped_media_wrap" href="https://t.me/album_chan/1" '
            'style="width:225px;background-image:url(\'https://cdn.example.com/%s\')"></a>' % name)


def video(name: str, thumb: str) -> str:
    return ('<a class="tgme_widget_message_video_player grouped_media_wrap" href="https://t.me/album_chan/1">'
            '<i class="tgme_widget_message_video_thumb" style="background-image:url(\'https://cdn.example.com/%s\')"></i>'
            '<div class="tgme_widget_message_video_wrap"><video src="https://cdn.example.com/%s" '
            'class="tgme_widget_message_video"></video></div></a>' % (thumb, name))


def post(pid: int, text: str, inner: str = "") -> str:
    return ('<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" '
            'data-post="album_chan/%d"><div class="tgme_widget_message_bubble">%s'
            '<div class="tgme_widget_message_text js-message_text">%s</div>'
            '<a class="tgme_widget_message_date" href="https://t.me/album_chan/%d">'
            '<time datetime="2026-01-02T03:04:05+00:00" class="time">03:04</time></a>'
            '</div></div></div>' % (pid, inner, text, pid))


def widget_html() -> str:
    return "".join([
        # 1: альбом «фото + видео + фото» с подписью
        post(1, "Альбом с видео", photo("p1.jpg") + video("v1.mp4", "t1.jpg") + photo("p2.jpg")),
        # 2: обычное одиночное фото
        post(2, "Одиночное фото", photo("p3.jpg")),
        # 3: только текст
        post(3, "Только текст"),
    ])


FILES = {
    "p1.jpg": PNG, "p2.jpg": png_of(32, 32), "p3.jpg": PNG,
    "t1.jpg": png_of(320, 180), "v1.mp4": MP4,
}


def main() -> int:
    res = []
    c = TestClient(srv.app)
    data = c.post("/api/register", json={"username": "reader", "password": "secret123",
                                         "display_name": "Reader"}).json()
    ha = {"Authorization": "Bearer " + data["token"]}

    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM tg_sources")
        conn.execute("DELETE FROM feed_items")
        conn.execute("DELETE FROM feed_retries")
        chat = conn.execute(
            "SELECT id, created_by FROM chats WHERE is_channel = 1 AND channel_key = 'news'").fetchone()
        chat_id = chat["id"]
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        conn.execute("DELETE FROM media WHERE chat_id = ?", (chat_id,))

    state = {"fail": set(), "calls": 0}

    def fake_fetch(url, timeout=12.0, max_bytes=None):
        if url.startswith("https://t.me/s/"):
            return widget_html().encode("utf-8")
        if url.startswith("https://cdn.example.com/"):
            state["calls"] += 1
            name = url.rsplit("/", 1)[-1].split("?")[0]
            if name in state["fail"]:
                raise OSError("сеть моргнула: " + name)
            if name in FILES:
                return FILES[name]
            raise OSError("нет файла " + name)
        raise OSError("unexpected url " + url)

    real_fetch = srv._fetch_bytes
    srv._fetch_bytes = fake_fetch
    try:
        # ---------- 1. один пост-альбом = одно сообщение ----------
        state["fail"] = {"p2.jpg"}          # второе фото альбома не скачалось с первого раза
        with srv.closing(srv.db()) as conn, conn:
            conn.execute(
                "INSERT INTO tg_sources (source, channel_key, created_by, created_at, enabled) "
                "VALUES (?,?,?,?,1)", ("album_chan", "news", chat["created_by"], 1))
        first = srv._tg_cycle()
        with srv.closing(srv.db()) as conn:
            n1 = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE chat_id = ?", (chat_id,)).fetchone()["c"]
            m1 = conn.execute("SELECT COUNT(*) AS c FROM media WHERE chat_id = ?", (chat_id,)).fetchone()["c"]
            album_n1 = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE chat_id = ? AND text = ?",
                                    (chat_id, "Альбом с видео")).fetchone()["c"]
        # одиночное фото и текст публикуются сразу; альбом ждёт, пока докачается всё, и не оставляет сирот
        res.append(("альбом не режется: одно фото не скачалось — пост не опубликован, сирот в media нет",
                    first == 2 and n1 == 2 and album_n1 == 0 and m1 == 1))

        state["fail"] = set()
        posted = srv._tg_cycle()
        # альбом (1 сообщение) + одиночное фото (1) + только текст (1) = 3
        res.append(("следующий заход: альбом приехал ОДНИМ сообщением (1 новый пост)",
                    posted == 1))

        with srv.closing(srv.db()) as conn:
            rows = conn.execute(
                "SELECT id, text, media_id, tg_source FROM messages WHERE chat_id = ? ORDER BY id",
                (chat_id,)).fetchall()
            msgs = [dict(r) for r in rows]
        album_msg = next((m for m in msgs if m["text"] == "Альбом с видео"), None)
        res.append(("в канале ровно 3 сообщения: альбом, одиночное фото, текст", len(msgs) == 3))
        res.append(("у всех постов подпись источника — канал album_chan",
                    all(m["tg_source"] == "album_chan" for m in msgs)))

        with srv.closing(srv.db()) as conn:
            album_media = conn.execute(
                "SELECT mm.position, mm.media_id, md.mime, md.width FROM message_media mm "
                "JOIN media md ON md.id = mm.media_id WHERE mm.message_id = ? ORDER BY mm.position",
                (album_msg["id"],)).fetchall() if album_msg else []
            album_media = [dict(r) for r in album_media]
            media_count = conn.execute("SELECT COUNT(*) AS c FROM media WHERE chat_id = ?",
                                       (chat_id,)).fetchone()["c"]
        res.append(("альбом — 3 вложения по порядку: фото 640×480, видео, фото 32×32",
                    len(album_media) == 3
                    and album_media[0]["mime"] == "image/png" and album_media[0]["width"] == 640
                    and album_media[1]["mime"] == "video/mp4"
                    and album_media[2]["mime"] == "image/png" and album_media[2]["width"] == 32))
        res.append(("первое вложение альбома — основное (media_id сообщения)",
                    bool(album_msg) and album_msg["media_id"] == album_media[0]["media_id"]))
        res.append(("в media нет сирот: 3 вложения альбома + 1 одиночное фото = 4",
                    media_count == 4))

        # ---------- 2. API отдаёт все вложения альбома по порядку ----------
        got = c.get(f"/api/chats/{chat_id}/messages", headers=ha).json()
        api_album = next((m for m in got if m.get("text") == "Альбом с видео"), None)
        res.append(("API: у сообщения-альбома media_list из 3 вложений по порядку",
                    api_album is not None and [x["mime"] for x in api_album.get("media_list") or []]
                    == ["image/png", "video/mp4", "image/png"]))
        res.append(("API: у сообщения-альбома media — первое вложение (совместимость)",
                    api_album is not None and api_album["media"]["id"] == api_album["media_list"][0]["id"]))
        single = next((m for m in got if m.get("text") == "Одиночное фото"), None)
        res.append(("API: у одиночного фото media_list из одного вложения",
                    single is not None and len(single.get("media_list") or []) == 1))
        text_only = next((m for m in got if m.get("text") == "Только текст"), None)
        res.append(("API: у текстового поста media_list пуст и media = null",
                    text_only is not None and (text_only.get("media_list") or []) == []
                    and text_only.get("media") is None))
        res.append(("API: у всех постов есть tg_source = album_chan",
                    all(m.get("tg_source") == "album_chan" for m in got)))
        vids = [x for x in (api_album or {}).get("media_list") or [] if x["kind"] == "video"]
        res.append(("API: видео из альбома помечено kind = video",
                    len(vids) == 1 and vids[0]["mime"] == "video/mp4"))
        files_ok = True
        for mid in [x["id"] for x in (api_album or {}).get("media_list") or []]:
            if c.get(f"/api/media/{mid}?token=" + data["token"]).status_code != 200:
                files_ok = False
        res.append(("API: все 3 вложения альбома отдаются участнику (200)", files_ok))

        # ---------- 2b. пересылка поста-альбома переносит ВСЕ вложения ----------
        reg2 = c.post("/api/register", json={"username": "friend", "password": "secret123",
                                              "display_name": "Friend"}).json()
        direct = c.post(f"/api/chats/direct/{reg2['user']['id']}", headers=ha).json()
        fw = c.post(f"/api/chats/{direct['id']}/forward", headers=ha,
                    json={"message_id": album_msg["id"]})
        fwj = fw.json() if fw.status_code == 200 else {}
        res.append(("пересылка поста-альбома: в новом чате тоже 3 вложения по порядку",
                    fw.status_code == 200
                    and [x["mime"] for x in fwj.get("media_list") or []]
                    == ["image/png", "video/mp4", "image/png"]))
        res.append(("пересылка: подпись «Переслано от …» есть, источник канала не тащится",
                    fwj.get("forward_from") == (api_album or {}).get("author_name")
                    and bool(fwj.get("forward_from")) and not fwj.get("tg_source")))

        # ---------- 3. удаление сообщения у всех стирает ВСЕ вложения альбома ----------
        bot_h = {"Authorization": "Bearer " + srv.make_token(chat["created_by"])}
        with srv.closing(srv.db()) as conn:
            album_media_ids = [x["media_id"] for x in album_media]
        r = c.delete(f"/api/chats/{chat_id}/messages/{album_msg['id']}?scope=all", headers=bot_h)
        with srv.closing(srv.db()) as conn:
            left_rows = conn.execute(
                "SELECT COUNT(*) AS c FROM media WHERE id IN (?,?,?)", tuple(album_media_ids)).fetchone()["c"]
            left_mm = conn.execute(
                "SELECT COUNT(*) AS c FROM message_media WHERE message_id = ?", (album_msg["id"],)).fetchone()["c"]
        left_files = [mid for mid in album_media_ids if os.path.exists(srv._media_path(mid))]
        res.append(("удаление поста-альбома у всех: 200, все 3 вложения и файлы стёрты",
                    r.status_code == 200 and left_rows == 0 and left_mm == 0 and not left_files))

        # ---------- 4. чистка старых постов канала уносит вложения альбома ----------
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
            conn.execute("DELETE FROM media WHERE chat_id = ?", (chat_id,))
            conn.execute("DELETE FROM feed_items")
            conn.execute("DELETE FROM feed_retries")
        srv._tg_cycle()
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("UPDATE messages SET created_at = created_at - 30*86400 WHERE chat_id = ?",
                         (chat_id,))
            old_media = [r["id"] for r in conn.execute(
                "SELECT id FROM media WHERE chat_id = ?", (chat_id,)).fetchall()]
        removed = srv._purge_channel_posts(now=int(srv.time.time()), retention_days=7)
        with srv.closing(srv.db()) as conn:
            left_media = conn.execute("SELECT COUNT(*) AS c FROM media WHERE chat_id = ?",
                                      (chat_id,)).fetchone()["c"]
            left_mm2 = conn.execute(
                "SELECT COUNT(*) AS c FROM message_media mm JOIN messages m ON m.id = mm.message_id "
                "WHERE m.chat_id = ?", (chat_id,)).fetchone()["c"]
        left_old_files = [mid for mid in old_media if os.path.exists(srv._media_path(mid))]
        res.append(("чистка канала: старые посты и ВСЕ вложения их альбомов удалены",
                    removed.get(chat_id, 0) == 3 and left_media == 0 and left_mm2 == 0
                    and not left_old_files))
    finally:
        srv._fetch_bytes = real_fetch

    failed = [r for r in res if not r[1]]
    for name, ok in res:
        print(("OK " if ok else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else
          "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
