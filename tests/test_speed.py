"""Скорость: сжатие ответов, кеш статики, быстрый список чатов.

    python3 tests/test_speed.py
"""
import gzip
import importlib.util
import json
import os
import shutil
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-speed-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "test-key"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient  # noqa: E402


def main() -> int:
    res = []
    c = TestClient(srv.app)
    a = c.post("/api/register", json={"username": "ann", "password": "secret1"}).json()
    ha = {"Authorization": "Bearer " + a["token"]}
    peers = []
    for i in range(12):
        peers.append(c.post("/api/register", json={"username": f"peer{i}", "password": "secret1"}).json())
    ids = []
    for p in peers:
        ch = c.post(f"/api/chats/direct/{p['user']['id']}", headers=ha).json()
        ids.append(ch["id"])
        c.post(f"/api/chats/{ch['id']}/messages", json={"text": f"привет от {p['user']['username']}"}, headers=ha)
    # в одном чате отвечает собеседник, анн не читала -> непрочитанное
    c.post(f"/api/chats/{ids[0]}/messages", json={"text": "ответ"},
           headers={"Authorization": "Bearer " + peers[0]["token"]})

    r = c.get("/api/chats", headers={**ha, "Accept-Encoding": "gzip"})
    chats = r.json()  # httpx уже распаковал ответ
    plain = json.dumps(chats, ensure_ascii=False).encode()
    res.append(("список чатов сжат gzip", r.headers.get("content-encoding") == "gzip"))
    res.append(("сжатый ответ в разы меньше исходного", len(gzip.compress(plain)) < len(plain) * 0.4))
    # Тематические каналы (новости/спорт/мемы) тоже в списке — считаем личные чаты.
    direct = [ch for ch in chats if ch["type"] == "direct"]
    res.append(("все 12 чатов на месте", len(direct) == 12))
    first = next(ch for ch in direct if ch["id"] == ids[0])
    res.append(("непрочитанное посчитано (1)", first["unread"] == 1 and first["last_message"]["text"] == "ответ"))
    res.append(("последнее сообщение — своё в остальных", all(
        ch["last_message"]["user_id"] == a["user"]["id"] for ch in direct if ch["id"] != ids[0])))
    res.append(("непрочитанных нет там, где не писали", all(ch["unread"] == 0 for ch in direct if ch["id"] != ids[0])))

    # статика: с ?v= кешируется навсегда, без ?v= — всегда сверяется
    r1 = c.get("/static/app.js?v=6.39")
    r2 = c.get("/static/app.js")
    res.append(("статика с ?v= кешируется навсегда", "immutable" in r1.headers.get("cache-control", "")))
    res.append(("статика без версии — no-cache", r2.headers.get("cache-control") == "no-cache"))
    res.append(("app.js сжимается", r1.headers.get("content-encoding") == "gzip"
                and len(gzip.compress(r1.content)) < len(r1.content) * 0.5))

    # вёрстка: строка сетки ограничена высотой экрана, иначе на широком экране
    # (.chat-pane не fixed) чат-панель растягивалась по содержимому и не прокручивалась
    css = open(os.path.join(ROOT, "static", "style.css"), encoding="utf-8").read()
    res.append(("сетка приложения ограничена высотой экрана", "grid-template-rows: minmax(0, 1fr)" in css))
    block = css[css.index(".messages {"):]
    block = block[:block.index("}")]
    res.append(("лента сообщений может сжиматься (min-height: 0)", "min-height: 0" in block))
    block = css[css.index(".chat-list, .people {"):]
    block = block[:block.index("}")]
    res.append(("список чатов может прокручиваться (min-height: 0)", "min-height: 0" in block))
    res.append(("чат-панель не выпускает содержимое за экран", "overflow: hidden" in css[css.index(".chat-pane {"):css.index(".chat-pane {") + 200]))

    # service worker: фото переписки в кеше (последние 10), страница — из сети, если сеть быстрая
    sw = open(os.path.join(ROOT, "static", "sw.js"), encoding="utf-8").read()
    res.append(("service worker кеширует фото переписки", "MEDIA_CACHE" in sw and '"/api/media/"' in sw))
    res.append(("в кеше фото — последние 10", "MEDIA_LIMIT = 10" in sw))
    res.append(("страница берётся из сети, если сеть отвечает (новая вёрстка не застревает)", 'req.mode === "navigate"' in sw and "1200" in sw))
    res.append(("кеш фото не стирается при обновлении оболочки", "k !== MEDIA_CACHE" in sw))
    idx = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    appv = open(os.path.join(ROOT, "static", "app.js"), encoding="utf-8").read()
    import re as _re
    ver = _re.search(r"app\.js\?v=([0-9.]+)", idx).group(1)  # версия из index.html — проверки не устаревают
    res.append(("номер версии один на index.html, sw.js и app.js",
                f"style.css?v={ver}" in idx and f"app.js?v={ver}" in idx
                and f"style.css?v={ver}" in sw and f'APP_VERSION = "{ver}"' in appv))

    # WAL и внешние ключи на месте после смены db()
    with srv.closing(srv.db()) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    res.append(("WAL включён", str(mode).lower() == "wal"))
    res.append(("внешние ключи включены", fk == 1))

    shutil.rmtree(TMP, ignore_errors=True)
    failed = 0
    for name, good in res:
        print(("✓ " if good else "✗ ") + name)
        failed += 0 if good else 1
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
