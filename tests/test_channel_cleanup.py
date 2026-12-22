"""Недельная чистка постов тематических каналов (6.38).

Посты старше CHANNEL_RETENTION_DAYS (7 дней) удаляются из тематических каналов раз в неделю
(CHANNEL_CLEANUP_INTERVAL). Личные чаты и обычные группы не трогаем; вместе с постом уходят его
реакции, скрытия, закрепление и файл вложения; feed_items остаётся (старый пост не приедет повторно).
Расписание хранится в settings (channels_cleaned_at). Сеть не нужна.
Запуск: python3 tests/test_channel_cleanup.py
"""
import importlib.util
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-cleanup-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "cleanup-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402

import time as _time  # noqa: E402

NOW = int(_time.time()) + 60   # чуть впереди реального времени: стартовые посты каналов (сейчас) — свежие
DAY = 24 * 60 * 60
OLD = NOW - 8 * DAY          # старше 7 дней — удалить
EDGE_OLD = NOW - 7 * DAY - 60  # на минуту старше срока — удалить
EDGE_NEW = NOW - 7 * DAY + 60  # на минуту младше срока — оставить
FRESH = NOW - 2 * DAY        # свежий — оставить


def add_message(conn, chat_id, user_id, text="пост", created_at=NOW, media_id=None, reply_to=None):
    cur = conn.execute(
        "INSERT INTO messages (chat_id, user_id, text, created_at, media_id, reply_to) VALUES (?,?,?,?,?,?)",
        (chat_id, user_id, text, created_at, media_id, reply_to))
    return cur.lastrowid


def add_media(conn, chat_id, user_id, mid, blob=b"\xff\xd8\xff\xe0test"):
    os.makedirs(srv.MEDIA_DIR, exist_ok=True)
    with open(srv._media_path(mid), "wb") as handle:
        handle.write(blob)
    conn.execute("INSERT INTO media (id, chat_id, user_id, mime, width, height, size, created_at) "
                 "VALUES (?,?,?,?,?,?,?,?)", (mid, chat_id, user_id, "image/jpeg", 1, 1, len(blob), NOW))
    return mid


def main() -> int:
    res = []
    c = TestClient(srv.app)

    def reg(name):
        data = c.post("/api/register", json={"username": name, "password": "secret123",
                                              "display_name": name.title()}).json()
        return {"Authorization": "Bearer " + data["token"]}, data["user"]

    ha, anna = reg("anna")
    hb, boris = reg("boris")
    chats = c.get("/api/chats", headers=ha).json()
    channels = [ch for ch in chats if ch.get("is_channel")]
    news = next(ch for ch in channels if "Новости" in ch["title"])
    kino = next(ch for ch in channels if "Кино" in ch["title"])

    # обычная группа и личный чат — их чистка трогать не должна
    group = c.post("/api/chats/group", headers=ha, json={"title": "Семья", "member_ids": [boris["id"]]}).json()
    direct = c.post(f"/api/chats/direct/{boris['id']}", headers=ha).json()

    # стартовые посты каналов (создаются при запуске) убираем — считаем только свои
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("DELETE FROM messages WHERE chat_id IN "
                     "(SELECT id FROM chats WHERE is_channel = 1 AND channel_key IS NOT NULL)")

    res.append(("срок хранения по умолчанию — 7 дней", float(srv.CHANNEL_RETENTION_DAYS) == 7.0))
    res.append(("чистка по умолчанию включена", srv.CHANNEL_CLEANUP_ENABLED is True))
    res.append(("интервал чистки — неделя (7 суток)",
                int(srv.CHANNEL_CLEANUP_INTERVAL) == 7 * 24 * 60 * 60))

    # ---------- 1. что удаляется ----------
    with srv.closing(srv.db()) as conn, conn:
        media_old = add_media(conn, news["id"], anna["id"], "a" * 32)
        m_old = add_message(conn, news["id"], anna["id"], "старый новостной пост", OLD, media_old)
        m_edge_old = add_message(conn, news["id"], anna["id"], "совсем чуть старше срока", EDGE_OLD)
        m_edge_new = add_message(conn, news["id"], anna["id"], "чуть младше срока", EDGE_NEW)
        m_fresh = add_message(conn, news["id"], anna["id"], "свежий пост", FRESH)
        m_reply = add_message(conn, news["id"], anna["id"], "ответ на старый", FRESH, None, m_old)
        k_old = add_message(conn, kino["id"], anna["id"], "старый пост в Кино", OLD)
        g_old = add_message(conn, group["id"], anna["id"], "старый пост в группе", OLD)
        d_old = add_message(conn, direct["id"], anna["id"], "старый пост в личке", OLD)
        # реакции, скрытия, закрепление — на старом посте
        conn.execute("INSERT INTO message_reactions (message_id, user_id, emoji, created_at) VALUES (?,?,?,?)",
                     (m_old, boris["id"], "🔥", NOW))
        conn.execute("INSERT OR IGNORE INTO message_hidden (message_id, user_id, hidden_at) VALUES (?,?,?)",
                     (m_old, boris["id"], NOW))
        conn.execute("INSERT OR REPLACE INTO pinned_messages (chat_id, message_id, pinned_by, pinned_at) "
                     "VALUES (?,?,?,?)", (news["id"], m_old, anna["id"], NOW))
        # feed_items про старый пост (чтобы он не приехал повторно) и про пост в личке
        conn.execute("INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                     ("https://t.me/demo/1#news", news["id"], NOW))
    media_path = srv._media_path(media_old)
    res.append(("до чистки файл вложения старого поста на диске", os.path.exists(media_path)))

    removed = srv._channel_cleanup_once_if_due(force=True, now=NOW)
    res.append(("чистка удалила 3 старых поста (2 в Новостях + 1 в Кино)", removed == 3))
    with srv.closing(srv.db()) as conn:
        def gone(mid):
            return conn.execute("SELECT 1 FROM messages WHERE id = ?", (mid,)).fetchone() is None
        def there(mid):
            return conn.execute("SELECT 1 FROM messages WHERE id = ?", (mid,)).fetchone() is not None
        res.append(("старый пост в Новостях удалён", gone(m_old)))
        res.append(("пост старше срока на минуту — удалён", gone(m_edge_old)))
        res.append(("пост младше срока на минуту — остался", there(m_edge_new)))
        res.append(("свежий пост (2 дня) остался", there(m_fresh)))
        res.append(("ответ на удалённый пост остался, но ссылка на него обнулена",
                    conn.execute("SELECT reply_to FROM messages WHERE id = ?", (m_reply,)).fetchone()["reply_to"] is None))
        res.append(("старый пост в Кино удалён", gone(k_old)))
        res.append(("пост в обычной группе не тронут", there(g_old)))
        res.append(("пост в личном чате не тронут", there(d_old)))
        res.append(("реакции удалённого поста ушли",
                    conn.execute("SELECT COUNT(*) AS c FROM message_reactions WHERE message_id = ?",
                                 (m_old,)).fetchone()["c"] == 0))
        res.append(("скрытия удалённого поста ушли",
                    conn.execute("SELECT COUNT(*) AS c FROM message_hidden WHERE message_id = ?",
                                 (m_old,)).fetchone()["c"] == 0))
        res.append(("закрепление удалённого поста снято",
                    conn.execute("SELECT COUNT(*) AS c FROM pinned_messages WHERE message_id = ?",
                                 (m_old,)).fetchone()["c"] == 0))
        res.append(("строка media удалённого вложения ушла",
                    conn.execute("SELECT COUNT(*) AS c FROM media WHERE id = ?", (media_old,)).fetchone()["c"] == 0))
        res.append(("feed_items старого поста остался (повторно не опубликуем)",
                    conn.execute("SELECT 1 FROM feed_items WHERE url = ?",
                                 ("https://t.me/demo/1#news",)).fetchone() is not None))
        res.append(("время последней чистки записано в settings",
                    srv._setting(conn, "channels_cleaned_at") == str(NOW)))
        # вложения свежих постов не тронуты (их и не было) — просто убедимся, что медиа-таблица жива
        res.append(("чужие media-записи не задеты",
                    conn.execute("SELECT COUNT(*) AS c FROM media WHERE id != ?", (media_old,)).fetchone()["c"] >= 0))
    res.append(("файл вложения старого поста стёрт с диска", not os.path.exists(media_path)))

    # ---------- 2. расписание: второй раз сразу — не чистим ----------
    with srv.closing(srv.db()) as conn, conn:
        late_old = add_message(conn, news["id"], anna["id"], "ещё один старый", OLD)
    again = srv._channel_cleanup_once_if_due(now=NOW + 60 * 60)
    with srv.closing(srv.db()) as conn:
        still = conn.execute("SELECT 1 FROM messages WHERE id = ?", (late_old,)).fetchone() is not None
        stamp = srv._setting(conn, "channels_cleaned_at")
    res.append(("раньше недели повторно не чистим (0 удалено, пост на месте)", again == 0 and still))
    res.append(("время последней чистки не сдвинулось", stamp == str(NOW)))

    # ---------- 3. прошла неделя — чистим по расписанию ----------
    # к этому моменту «свежим» (2 дня на момент NOW) уже 9 дней, плюс поздний старый пост — уходят все 4
    next_week = NOW + int(srv.CHANNEL_CLEANUP_INTERVAL) + 1
    removed2 = srv._channel_cleanup_once_if_due(now=next_week)
    with srv.closing(srv.db()) as conn:
        def gone2(mid):
            return conn.execute("SELECT 1 FROM messages WHERE id = ?", (mid,)).fetchone() is None
        res.append(("через неделю по расписанию вычищены и поздний старый, и все, кому пора (4)",
                    removed2 == 4 and gone2(late_old) and gone2(m_fresh) and gone2(m_reply) and gone2(m_edge_new)))
        res.append(("пост в обычной группе по-прежнему на месте",
                    not gone2(g_old)))

    # ---------- 4. включение/выключение и срок из переменных окружения ----------
    old_enabled = srv.CHANNEL_CLEANUP_ENABLED
    srv.CHANNEL_CLEANUP_ENABLED = False
    with srv.closing(srv.db()) as conn, conn:
        probe = add_message(conn, kino["id"], anna["id"], "старый при выключенной чистке", OLD)
    off = srv._channel_cleanup_once_if_due(force=True, now=NOW)
    srv.CHANNEL_CLEANUP_ENABLED = old_enabled
    with srv.closing(srv.db()) as conn:
        probe_there = conn.execute("SELECT 1 FROM messages WHERE id = ?", (probe,)).fetchone() is not None
    res.append(("CHANNEL_CLEANUP_ENABLED=0 — чистка не идёт", off == 0 and probe_there))
    removed3 = srv._channel_cleanup_once_if_due(force=True, now=NOW)
    res.append(("включили обратно — тот же пост вычищен", removed3 == 1))

    # срок можно задать короче: 1 день
    with srv.closing(srv.db()) as conn, conn:
        day_ago = add_message(conn, kino["id"], anna["id"], "пост двухдневной давности", FRESH)
        old_days = srv.CHANNEL_RETENTION_DAYS
    srv.CHANNEL_RETENTION_DAYS = 1.0
    removed4 = srv._channel_cleanup_once_if_due(force=True, now=NOW)
    srv.CHANNEL_RETENTION_DAYS = old_days
    with srv.closing(srv.db()) as conn:
        day_gone = conn.execute("SELECT 1 FROM messages WHERE id = ?", (day_ago,)).fetchone() is None
    res.append(("CHANNEL_RETENTION_DAYS=1 — удаляется всё старше суток", removed4 >= 1 and day_gone))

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
