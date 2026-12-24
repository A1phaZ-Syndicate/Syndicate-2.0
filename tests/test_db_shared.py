"""Постоянные соединения с базой: одно на поток, не закрывается, страницы в кеше.

Раньше каждый запрос открывал новое соединение SQLite (на диске /data это ~1 с) и
закрывал его (в WAL — чекпойнт и удаление -wal/-shm): /api/me 1 с, отправка
сообщения 4–6 с, иногда зависание. Проверяем, что этого больше нет.

    python3 tests/test_db_shared.py
"""
import importlib.util
import os
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-db-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "test-key"
os.environ["FEED_ENABLED"] = "0"

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)


def main() -> int:
    res = []
    c1 = srv.db()
    c2 = srv.db()
    res.append(("в одном потоке — одно и то же соединение", c1 is c2))

    # closing(db()) больше не закрывает соединение
    with srv.closing(srv.db()) as conn:
        conn.execute("SELECT COUNT(*) FROM users").fetchone()
    try:
        c1.execute("SELECT 1").fetchone()
        still_ok = True
    except Exception:
        still_ok = False
    res.append(("closing(db()) не закрывает соединение", still_ok))
    res.append(("после with соединение то же самое", srv.db() is c1))

    # transaction context manager по-прежнему работает
    with srv.closing(srv.db()) as conn, conn:
        conn.execute("INSERT INTO users (username, display_name, password_hash, avatar_color, created_at, last_seen) "
                     "VALUES ('persist1','P','x','#fff',1,1)")
    n = c1.execute("SELECT COUNT(*) AS c FROM users WHERE username='persist1'").fetchone()["c"]
    res.append(("запись в with conn коммитится", n == 1))
    try:
        with srv.closing(srv.db()) as conn, conn:
            conn.execute("INSERT INTO users (username, display_name, password_hash, avatar_color, created_at, last_seen) "
                         "VALUES ('persist1','P','x','#fff',1,1)")  # дубликат username
    except Exception:
        pass
    n2 = c1.execute("SELECT COUNT(*) AS c FROM users WHERE username='persist1'").fetchone()["c"]
    res.append(("откат при ошибке: соединение не сломано", n2 == 1))

    # в другом потоке — своё соединение
    other = {}

    def worker():
        other["conn"] = srv.db()
        other["users"] = other["conn"].execute("SELECT COUNT(*) AS c FROM users WHERE is_bot = 0").fetchone()["c"]

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    res.append(("в другом потоке — другое соединение", other.get("conn") is not c1))
    res.append(("и в нём видны закоммиченные данные", other.get("users") == 1))

    # кеш страниц большой (16 МБ)
    cache = c1.execute("PRAGMA cache_size").fetchone()[0]
    res.append(("кеш страниц 16 МБ", cache == -16000))

    # 200 запросов подряд на прогретом соединении — быстро (локально < 0.5 с)
    t0 = time.perf_counter()
    for _ in range(200):
        c1.execute("SELECT COUNT(*) FROM users").fetchone()
    dt = time.perf_counter() - t0
    res.append(("200 запросов подряд без переоткрытия — %.3f с (< 0.5 с)" % dt, dt < 0.5))

    # healthz отдаёт режим журнала и время работы с базой
    from fastapi.testclient import TestClient
    with TestClient(srv.app) as client:
        info = client.get("/healthz").json()
    res.append(("healthz: есть поле journal", info.get("journal") in ("wal", "memory", "delete", "truncate", "persist")))
    res.append(("healthz: есть поле db_ms (число)", isinstance(info.get("db_ms"), int)))
    import re as _re
    with open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8") as _fh:
        _web_ver = _re.search(r"app\.js\?v=([0-9.]+)", _fh.read()).group(1)
    res.append(("healthz: web — как версия в index.html", info.get("web") == _web_ver))

    failed = [r for r in res if not r[1]]
    for name, good in res:
        print(("✓ " if good else "✗ ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
