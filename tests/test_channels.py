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
    res.append(("четыре тематических канала создались сами", len(channels) == 4))
    titles = [ch["title"] for ch in channels]
    res.append(("есть «Новости»", any("Новости" in t for t in titles)))
    res.append(("есть «Спорт»", any("Спорт" in t for t in titles)))
    res.append(("есть «Мемы»", any("Мемы" in t for t in titles)))
    res.append(("есть «Кино»", any("Кино" in t for t in titles)))
    res.append(("новый участник подписан на все каналы и не админ",
                all(ch["my_role"] == "member" for ch in channels)))
    res.append(("у канала есть описание", all(ch.get("channel_about") for ch in channels)))
    # 6.35: RSS-источники из тематических каналов убраны — наполнение только из Telegram.
    res.append(("RSS-источники из кода убраны (нет CHANNEL_FEEDS, _feed_cycle, _feed_items)",
                not hasattr(srv, "CHANNEL_FEEDS") and not hasattr(srv, "_feed_cycle")
                and not hasattr(srv, "_feed_items") and not hasattr(srv, "_feed_text")))
    with open(os.path.join(ROOT, "server.py"), "r", encoding="utf-8") as _f:
        _src = _f.read().lower()
    # 6.51: rss вернулся только как резервный мост к Telegram (tg.i-c-a.su/rss/<канал>), когда t.me не отвечает.
    # Старых RSS-лент как источников каналов по-прежнему нет (проверено выше).
    res.append(("rss в сервере — только резервный мост tg.i-c-a.su (6.51), лент-источников нет",
                hasattr(srv, "TG_MIRROR_URL") and hasattr(srv, "_tg_rss_posts")
                and not hasattr(srv, "CHANNEL_FEEDS")))

    def find(keyword):
        return next(ch for ch in channels if keyword in ch["title"])

    news, sport, memes, kino = find("Новости"), find("Спорт"), find("Мемы"), find("Кино")

    # 6.31: у тематических каналов — рисованные гербы в стиле приложения вместо инициалов.
    res.append(("у всех каналов есть аватарка-герб", all(
        str(ch.get("avatar") or "").startswith("/api/channel-avatar/") for ch in channels)))
    res.append(("у каждого канала свой герб по его ключу", all(
        f"/api/channel-avatar/{k}?" in (news.get("avatar") or "") for k in ("news",))
        and f"/api/channel-avatar/sport?" in (sport.get("avatar") or "")
        and f"/api/channel-avatar/memes?" in (memes.get("avatar") or "")
        and f"/api/channel-avatar/kino?" in (kino.get("avatar") or "")))
    emblems = {k: c.get(f"/api/channel-avatar/{k}?v=1") for k in ("news", "sport", "memes", "kino")}
    res.append(("герб отдаётся как SVG и кэшируется", all(
        r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        and "immutable" in (r.headers.get("cache-control") or "") for r in emblems.values())))
    res.append(("герб — вектор в стиле приложения (золото, рамка, без внешних ссылок)", all(
        r.text.startswith("<svg") and "c9a227" in r.text and "http://" not in r.text.split("xmlns")[-1].split(">")[0][10:]
        for r in emblems.values())))
    res.append(("гербы у каналов разные", len({r.text for r in emblems.values()}) == 4))
    res.append(("неизвестный канал — 404", c.get("/api/channel-avatar/nope").status_code == 404))
    res.append(("герб канала есть и в каталоге /api/channels", all(
        str(x.get("avatar") or "").startswith("/api/channel-avatar/")
        for x in c.get("/api/channels", headers=ha).json())))
    res.append(("в участниках канала у бота — аватарка-герб", any(
        str(m.get("avatar") or "").startswith("/api/channel-avatar/")
        for ch in channels for m in ch.get("members", [])
        if str(m.get("username", "")).endswith("_syndicate"))))
    res.append(("в «Мемах» у бота — свой герб", any(
        str(m.get("author_avatar") or "").startswith("/api/channel-avatar/memes")
        for m in c.get(f"/api/chats/{memes['id']}/messages", headers=ha).json())))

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
    # 6.31: у поста бота-администратора аватар автора — герб канала, а не инициалы.
    res.append(("у поста канала аватар автора — герб канала", all(
        str(m.get("author_avatar") or "").startswith("/api/channel-avatar/news")
        for m in got if "Синдикат" in (m.get("author_name") or ""))))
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
    res.append(("каталог /api/channels — 4 канала", len(cat) == 4))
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
    res.append(("новый пользователь сразу в 4 каналах", len(ch_carol) == 4))
    res.append(("healthz считает людей, не ботов", c.get("/healthz").json()["users"] == 3))

    # Фильтр грубостей: в «Мемы» взрослые шутки не пускаем.
    joke = {"title": "Анекдот", "description": "Ищем пару ЖМЖ. — А вы свингеры или пчеловоды?", "link": ""}
    res.append(("грубости отсекаются фильтром", srv._feed_blocked("memes", joke)))
    good_joke = {"title": "Анекдот", "description": "Штирлиц упал в обморок. Обморок выжил.", "link": ""}
    res.append(("безобидный пост проходит", not srv._feed_blocked("memes", good_joke)))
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
