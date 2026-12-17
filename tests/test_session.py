"""Вход не слетает после перезапуска сервера и при обрыве связи.

    python3 tests/test_session.py

Проверяем две вещи:
1. Соль для токенов лежит рядом с базой (/data/.secret), а не в папке с кодом.
   Значит, пересборка и перезапуск контейнера не разлогинивают людей.
2. Старый .secret из папки с кодом подхватывается — старые входы остаются живы.
"""
import importlib.util
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(db_path):
    os.environ["DB_PATH"] = db_path
    os.environ.pop("SECRET_KEY", None)
    spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    res = []
    tmp = tempfile.mkdtemp(prefix="syndicate-session-")
    db_path = os.path.join(tmp, "messenger.db")
    legacy = os.path.join(ROOT, ".secret")
    had_legacy = os.path.exists(legacy)
    legacy_bytes = open(legacy, "rb").read() if had_legacy else None
    try:
        if had_legacy:
            os.remove(legacy)

        # первый запуск: база новая, соль создаётся рядом с базой
        srv = load(db_path)
        token = srv.make_token(7)
        secret_file = os.path.join(tmp, ".secret")
        res.append(("соль лежит рядом с базой, а не в папке с кодом",
                    os.path.exists(secret_file) and not os.path.exists(legacy)))
        res.append(("токен читается сразу", srv.read_token(token) == 7))

        # «пересборка»: папка с кодом чистая, база и соль на месте
        srv2 = load(db_path)
        res.append(("после перезапуска токен всё ещё действителен", srv2.read_token(token) == 7))

        # чужой сервер с другой солью (SECRET_KEY задан явно) токен не примет
        os.environ["SECRET_KEY"] = "other-secret"
        spec = importlib.util.spec_from_file_location("server_other", os.path.join(ROOT, "server.py"))
        other = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(other)
        res.append(("с чужим SECRET_KEY токен не подходит", other.read_token(token) is None))
        os.environ.pop("SECRET_KEY", None)

        # старый .secret в папке с кодом подхватывается и переносится к базе
        tmp2 = tempfile.mkdtemp(prefix="syndicate-session2-")
        old_secret = os.urandom(32)
        with open(legacy, "wb") as f:
            f.write(old_secret)
        srv3 = load(os.path.join(tmp2, "messenger.db"))
        moved = os.path.join(tmp2, ".secret")
        res.append(("старый .secret подхвачен из папки с кодом",
                    os.path.exists(moved) and open(moved, "rb").read() == old_secret))
        res.append(("старый токен из старой соли остаётся валидным",
                    srv3.read_token(srv3.make_token(9)) == 9 and srv3.SECRET == old_secret))
        shutil.rmtree(tmp2, ignore_errors=True)
    finally:
        if os.path.exists(legacy):
            os.remove(legacy)
        if had_legacy and legacy_bytes is not None:
            with open(legacy, "wb") as f:
                f.write(legacy_bytes)
        shutil.rmtree(tmp, ignore_errors=True)

    failed = 0
    for name, ok in res:
        print(("✓ " if ok else "✗ ") + name)
        failed += 0 if ok else 1
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else "\nПРОВАЛЕНО: %d" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
