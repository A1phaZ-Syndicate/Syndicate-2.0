"""Тематические каналы 6.24–6.25: новости, спорт, мемы.

Каналы создаются сами при старте, на них подписан каждый; писать могут только
администраторы канала (бот), читать и реагировать — все подписчики.
Запуск: python3 tests/test_channels.py
"""
import importlib.util
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-channels-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "channels-test-key"
os.environ["FEED_ENABLED"] = "0"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402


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
    res.append(("три тематических канала создались сами", len(channels) == 3))
    titles = [ch["title"] for ch in channels]
    res.append(("есть «Новости»", any("Новости" in t for t in titles)))
    res.append(("есть «Спорт»", any("Спорт" in t for t in titles)))
    res.append(("есть «Мемы»", any("Мемы" in t for t in titles)))
    res.append(("новый участник подписан на все каналы и не админ",
                all(ch["my_role"] == "member" for ch in channels)))
    res.append(("у канала есть описание", all(ch.get("channel_about") for ch in channels)))

    def find(keyword):
        return next(ch for ch in channels if keyword in ch["title"])

    news, sport, memes = find("Новости"), find("Спорт"), find("Мемы")

    # Стартовое наполнение: в «Мемах» — картинки и текстовые мемы.
    mem_msgs = c.get(f"/api/chats/{memes['id']}/messages", headers=ha).json()
    res.append(("в «Мемах» есть стартовые мемы-картинки",
                sum(1 for m in mem_msgs if m.get("media")) >= 6))
    res.append(("у мемов-картинок размер задан", all(
        (m["media"] or {}).get("width") for m in mem_msgs if m.get("media"))))
    res.append(("в «Мемах» есть и текстовые посты",
                any(m.get("text") and not m.get("media") for m in mem_msgs)))
    res.append(("мемы-картинки можно скачать",
                c.get(mem_msgs[0]["media"]["url"] if mem_msgs[0].get("media") else
                      next(m["media"]["url"] for m in mem_msgs if m.get("media")),
                      headers=ha).status_code == 200))

    # Права: обычный подписчик писать не может.
    r = c.post(f"/api/chats/{news['id']}/messages", headers=ha, json={"text": "я сюда пишу"})
    res.append(("подписчик не может писать в канал (403)", r.status_code == 403))
    res.append(("текст отказа понятный", "администратор" in (r.json().get("detail") or "")))
    r = c.post(f"/api/chats/{news['id']}/files?name=a.txt&text=hi", headers=ha, content=b"hello")
    res.append(("подписчик не может загружать файлы в канал (403)", r.status_code == 403))

    # Бот-администратор писать может.
    with srv.closing(srv.db()) as conn:
        bot_row = conn.execute("SELECT id, username FROM users WHERE username = ?",
                               ("news_syndicate",)).fetchone()
        chan_row = conn.execute("SELECT created_by FROM chats WHERE id = ?", (news["id"],)).fetchone()
    res.append(("канал ведёт бот-администратор", bot_row is not None
                and chan_row["created_by"] == bot_row["id"]))
    bot_h = {"Authorization": "Bearer " + srv.make_token(bot_row["id"])}
    r = c.post(f"/api/chats/{news['id']}/messages", headers=bot_h, json={"text": "Свежая новость"})
    res.append(("бот-админ публикует пост (200)", r.status_code == 200))
    post_id = r.json()["id"]

    # Читать и реагировать может любой подписчик.
    got = c.get(f"/api/chats/{news['id']}/messages", headers=ha).json()
    res.append(("подписчик видит пост канала", any(m["id"] == post_id for m in got)))
    r = c.post(f"/api/chats/{news['id']}/messages/{post_id}/reactions",
               headers=ha, json={"emoji": "\u2764\ufe0f"})
    res.append(("реакция подписчика в канале работает", r.status_code == 200))

    # Ботов нет среди «людей»: поиск и список участников их не показывают.
    people = c.get("/api/users", headers=ha).json()
    res.append(("ботов каналов нет в списке людей",
                all(not u["username"].endswith("_syndicate") for u in people)))
    res.append(("в списке людей — только boris (без ботов и без себя)",
                {u["username"] for u in people} == {"boris"}))

    # Каталог каналов и отписка/подписка.
    cat = c.get("/api/channels", headers=ha).json()
    res.append(("каталог /api/channels — 3 канала", len(cat) == 3))
    res.append(("в каталоге видно, что подписан", all(x["joined"] for x in cat)))
    res.append(("каталог считает подписчиков-людей", all(x["subscribers"] == 2 for x in cat)))
    res.append(("у канала виден последний пост в каталоге",
                any(x["id"] == news["id"] and x["last_message"] for x in cat)))
    r = c.post(f"/api/chats/{news['id']}/leave", headers=ha)
    res.append(("отписаться от канала можно", r.status_code == 200))
    cat = c.get("/api/channels", headers=ha).json()
    res.append(("после отписки канал помечен joined=False",
                next(x for x in cat if x["id"] == news["id"])["joined"] is False))
    res.append(("отписанного канала нет в списке чатов",
                all(ch["id"] != news["id"] for ch in c.get("/api/chats", headers=ha).json())))
    r = c.post(f"/api/channels/{news['id']}/subscribe", headers=ha)
    res.append(("подписка обратно через /api/channels/{id}/subscribe", r.status_code == 200))
    res.append(("канал снова в списке чатов",
                any(ch["id"] == news["id"] and ch["is_channel"]
                    for ch in c.get("/api/chats", headers=ha).json())))
    r = c.post(f"/api/channels/{memes['id']}/subscribe", headers=ha)
    res.append(("подписка на канал, где уже подписан, не падает", r.status_code == 200))
    r = c.post("/api/channels/999999/subscribe", headers=ha)
    res.append(("подписка на несуществующий канал — 404", r.status_code == 404))

    # Повторный запуск не плодит каналы и не дублирует стартовые посты.
    with srv.closing(srv.db()) as conn:
        before_chats = conn.execute("SELECT COUNT(*) AS c FROM chats").fetchone()["c"]
        before_msgs = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
    srv._ensure_channels()
    with srv.closing(srv.db()) as conn:
        after_chats = conn.execute("SELECT COUNT(*) AS c FROM chats").fetchone()["c"]
        after_msgs = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
    res.append(("повторный старт не создаёт новые каналы", before_chats == after_chats))
    res.append(("повторный старт не дублирует стартовые посты", before_msgs == after_msgs))

    # Новый зарегистрированный сразу подписан.
    hc, carol = reg("carol")
    ch_carol = [ch for ch in c.get("/api/chats", headers=hc).json() if ch.get("is_channel")]
    res.append(("новый пользователь сразу в 3 каналах", len(ch_carol) == 3))
    res.append(("healthz считает людей, не ботов", c.get("/healthz").json()["users"] == 3))

    # Разбор ленты: RSS -> запись; текст поста; фильтр грубостей.
    rss = """<?xml version="1.0"?><rss><channel><title>Тест</title>
    <item><title>Заголовок новости</title><link>https://example.org/news/1</link>
      <description><![CDATA[Короткая подводка<br>вторая строка]]></description>
      <pubDate>Mon, 21 Dec 2026 12:00:00 +0300</pubDate>
      <guid>https://example.org/news/1</guid>
      <enclosure url="https://example.org/pic.jpg" type="image/jpeg"/></item></channel></rss>"""
    items = srv._feed_items(rss.encode("utf-8"))
    res.append(("RSS разобран в запись", len(items) == 1 and items[0]["link"].endswith("/news/1")))
    res.append(("у записи есть guid, описание и картинка",
                items[0]["guid"].endswith("/news/1") and "вторая строка" in items[0]["description"]
                and items[0]["enclosure"].endswith("pic.jpg")))
    news_text = srv._feed_text("news", items[0])
    res.append(("текст новости: заголовок, подводка без тегов и ссылка",
                news_text.startswith("Заголовок новости") and "<br>" not in news_text
                and news_text.endswith("https://example.org/news/1")))
    joke = {"title": "Анекдот", "description": "Ищем пару ЖМЖ. — А вы свингеры или пчеловоды?", "link": ""}
    res.append(("грубости из анекдотов отсекаются фильтром", srv._feed_blocked("memes", joke)))
    good_joke = {"title": "Анекдот", "description": "Штирлиц упал в обморок. Обморок выжил.", "link": ""}
    res.append(("безобидный анекдот проходит", not srv._feed_blocked("memes", good_joke)))
    res.append(("фильтр не трогает новости и спорт", not srv._feed_blocked("news", joke)))

    # 6.25: уведомления выбранного чата или канала отключаются («без звука»)
    cat = c.get("/api/channels", headers=ha).json()
    res.append(("в каталоге видно, что уведомления включены", all(x.get("muted") is False for x in cat)))
    r = c.put(f"/api/chats/{sport['id']}/settings", headers=ha, json={"muted": True})
    res.append(("канал можно поставить «без звука»", r.status_code == 200 and r.json().get("muted") is True))
    cat = c.get("/api/channels", headers=ha).json()
    res.append(("каталог показывает канал «без звука»",
                next(x for x in cat if x["id"] == sport["id"])["muted"] is True))
    res.append(("у другого подписчика канал по-прежнему со звуком",
                next(x for x in c.get("/api/channels", headers=hb).json()
                     if x["id"] == sport["id"])["muted"] is False))
    res.append(("в списке чатов у канала muted=True",
                next(ch for ch in c.get("/api/chats", headers=ha).json()
                     if ch["id"] == sport["id"])["muted"] is True))
    with srv.closing(srv.db()) as conn:
        targets = srv._channel_push_targets(conn, sport["id"])
        muted_ids = srv._muted_member_ids(conn, sport["id"])
    res.append(("push о новых постах канала не идёт тому, кто отключил уведомления",
                anna["id"] in muted_ids and anna["id"] not in targets))
    res.append(("остальным подписчикам push о канале по-прежнему идёт", boris["id"] in targets))
    r = c.put(f"/api/chats/{sport['id']}/settings", headers=ha, json={"muted": True})
    res.append(("повторное «без звука» не падает", r.status_code == 200 and r.json()["muted"] is True))
    r = c.put(f"/api/chats/{sport['id']}/settings", headers=ha, json={"muted": False})
    res.append(("звук каналу можно вернуть", r.status_code == 200 and r.json().get("muted") is False))
    with srv.closing(srv.db()) as conn:
        res.append(("после возврата push снова идёт всем подписчикам",
                    anna["id"] in srv._channel_push_targets(conn, sport["id"])))
    res.append(("настройка «без звука» личная: у boris она не поменялась",
                next(ch for ch in c.get("/api/chats", headers=hb).json()
                     if ch["id"] == sport["id"])["muted"] is False))
    group = c.post("/api/chats/group", headers=ha,
                   json={"title": "Тихая группа", "member_ids": [boris["id"]]}).json()
    r = c.put(f"/api/chats/{group['id']}/settings", headers=ha, json={"muted": True})
    res.append(("обычный чат тоже отключает уведомления", r.status_code == 200 and r.json().get("muted") is True))
    with srv.closing(srv.db()) as conn:
        res.append(("замьюченный участник не получает push и по обычному чату",
                    anna["id"] not in srv._channel_push_targets(conn, group["id"])
                    and boris["id"] in srv._channel_push_targets(conn, group["id"])))
    res.append(("отключить уведомления можно только в своём чате",
                c.put(f"/api/chats/{group['id']}/settings", headers=hc, json={"muted": True}).status_code == 403))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("OK " if good else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
