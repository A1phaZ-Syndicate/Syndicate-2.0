"""Быстрая доставка: отправка сообщения не ждёт push-сервисы, а «в сети» — это
недавний ping, а не просто запись о сокете (уснувший телефон получает FCM).

    python3 tests/test_delivery.py
"""
import importlib.util
import os
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-delivery-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "test-key"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402


def main() -> int:
    res = []
    with TestClient(srv.app) as c:
        a = c.post("/api/register", json={"username": "ann", "password": "secret1"}).json()
        b = c.post("/api/register", json={"username": "bob", "password": "secret1"}).json()
        ha = {"Authorization": "Bearer " + a["token"]}
        chat = c.post(f"/api/chats/direct/{b['user']['id']}", headers=ha).json()
        cid = chat["id"]

        # 1. push «висит» 2 секунды — отправка всё равно отвечает сразу
        called = []
        orig_push = srv.push_users

        async def slow_push(user_ids, payload, exclude=None):
            called.append(list(user_ids))
            await srv.asyncio.sleep(2.0)
            return 0

        srv.push_users = slow_push
        t0 = time.time()
        r = c.post(f"/api/chats/{cid}/messages", json={"text": "привет"}, headers=ha)
        elapsed = time.time() - t0
        res.append(("сообщение сохранено", r.status_code == 200 and r.json()["text"] == "привет"))
        res.append(("ответ на отправку не ждёт push-сервисы (< 1 с при «висящем» push)", elapsed < 1.0))
        deadline = time.time() + 1.5
        while time.time() < deadline and not called:
            time.sleep(0.02)
        res.append(("уведомление всё-таки уходит — в фоне", bool(called) and b["user"]["id"] in called[0]))
        time.sleep(0.2)
        srv.push_users = orig_push

        # 2. «В сети» = недавний ping, а не просто открытый сокет
        h = srv.Hub()
        h.sockets[7] = {object()}
        h.last_activity[7] = time.time()
        res.append(("клиент только что пинговал — в сети", h.active(7) is True))
        h.last_activity[7] = time.time() - 120
        res.append(("телефон уснул (сокет есть, ping нет) — не в сети", h.active(7) is False))
        res.append(("без сокета — не в сети", h.active(8) is False))

        # 3. Уснувшему телефону push уходит, активному — нет
        uid = b["user"]["id"]
        with srv.closing(srv.db()) as conn, conn:
            conn.execute(
                "INSERT INTO fcm_tokens (user_id, token, platform, created_at, updated_at) "
                "VALUES (?,?,?,?,?)",
                (uid, "tok-sleeping", "android", int(time.time()), int(time.time())))
        hits = []
        orig_send = srv._fcm_send_one
        orig_sa = srv.FCM_SA
        orig_skip = srv.FCM_SKIP_WHEN_ONLINE
        orig_hub = srv.hub
        srv._fcm_send_one = lambda token, *rest: (hits.append(token) or ("ok", ""))
        srv.FCM_SA = {"project_id": "test"}
        srv.FCM_SKIP_WHEN_ONLINE = True
        srv.hub = h
        h.sockets[uid] = {object()}
        h.last_activity[uid] = time.time()
        srv.asyncio.run(srv.fcm_users([uid], {"title": "t", "body": "b"}))
        res.append(("активному в приложении push не дублируется", hits == []))
        h.last_activity[uid] = time.time() - 120
        srv.asyncio.run(srv.fcm_users([uid], {"title": "t", "body": "b"}))
        res.append(("уснувшему телефону push уходит", hits == ["tok-sleeping"]))
        srv._fcm_send_one = orig_send
        srv.FCM_SA = orig_sa
        srv.FCM_SKIP_WHEN_ONLINE = orig_skip
        srv.hub = orig_hub

        # 4. healthz показывает, какая веб-версия реально загружена
        info = c.get("/healthz").json()
        res.append(("healthz отдаёт номер веб-версии", bool(info.get("web")) and "." in info.get("web", "")))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("✓ " if good else "✗ ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
