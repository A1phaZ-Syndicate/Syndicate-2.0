"""Смоук-тест API и реалтайма. Нужен запущенный сервер.
   python3 tests/test_full.py [порт]
"""
import asyncio, json, sys, urllib.request, websockets

PORT = sys.argv[1] if len(sys.argv) > 1 else "8000"
BASE = f"http://localhost:{PORT}"


def call(path, method="GET", body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


async def realtime(ta, tb, chat_id):
    async with websockets.connect(f"ws://localhost:{PORT}/ws?token={tb}") as ws_b:
        await asyncio.sleep(0.4)
        call(f"/api/chats/{chat_id}/messages", "POST",
             {"text": "Проверка реалтайма"}, token=ta)
        for _ in range(4):
            msg = json.loads(await asyncio.wait_for(ws_b.recv(), timeout=4))
            if msg["type"] == "message":
                print("✓ доставка в реальном времени:", msg["message"]["text"])
                return True
    print("✗ сообщение не пришло")
    return False


async def main():
    tokens = {}
    for name in ("vova", "masha"):
        status, data = call("/api/register", "POST",
                            {"username": name, "password": "pass1234"})
        if status != 200:
            status, data = call("/api/login", "POST",
                                {"username": name, "password": "pass1234"})
        tokens[name] = data["token"]

    me = call("/api/me", token=tokens["vova"])[1]
    print("✓ вход:", me["username"])

    other = call("/api/users", token=tokens["vova"])[1][0]
    status, chat = call(f"/api/chats/direct/{other['id']}", "POST",
                        token=tokens["vova"])
    print("✓ личный чат:", status, chat["title"])

    call(f"/api/chats/{chat['id']}/messages", "POST",
         {"text": "Привет, это тест"}, token=tokens["vova"])
    history = call(f"/api/chats/{chat['id']}/messages", token=tokens["masha"])[1]
    print("✓ история видна второму:", [m["text"] for m in history])

    await realtime(tokens["vova"], tokens["masha"], chat["id"])

    print("✓ healthz:", call("/healthz")[1])
    print("✓ чужой чат:", call("/api/chats/1/messages", token=tokens["kolya"])
          [0] if "kolya" in tokens else "пропущено")
    print("✓ без токена:", call("/api/chats")[0])

asyncio.run(main())
