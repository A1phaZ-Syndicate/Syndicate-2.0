#!/usr/bin/env python3
"""Администраторы Syndicate без запущенного сервера.

  python3 manage.py admins                  — кто сейчас администратор
  python3 manage.py promote A1phaZ          — выдать полные права администратора
  python3 manage.py demote A1phaZ           — снять полные права
  python3 manage.py reset-password A1phaZ   — задать новый пароль (спросит дважды)

База: DB_PATH (по умолчанию messenger.db рядом с server.py; на Amvera/Render: /data/messenger.db).
"""
import base64
import getpass
import hashlib
import os
import secrets
import sqlite3
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "messenger.db"))


def connect() -> sqlite3.Connection:
    if not os.path.exists(DB_PATH):
        sys.exit(f"База не найдена: {DB_PATH} (задайте DB_PATH)")
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "is_admin" not in cols:  # старая база: колонки администратора ещё нет
        conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    return conn


def find(conn: sqlite3.Connection, username: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM users WHERE lower(username) = lower(?)",
                       (username.strip(),)).fetchone()
    if row is None:
        sys.exit(f"Нет такого пользователя: {username}")
    return row


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return "pbkdf2${}${}".format(base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = args[0]
    conn = connect()
    with conn:
        if cmd == "admins":
            rows = conn.execute("SELECT username, display_name, is_admin FROM users "
                                "ORDER BY is_admin DESC, username").fetchall()
            for r in rows:
                print(("* " if r["is_admin"] else "  ") + f"{r['username']} ({r['display_name']})")
            return 0
        if len(args) < 2:
            sys.exit("Использование: python3 manage.py promote|demote|reset-password ЛОГИН")
        user = find(conn, args[1])
        if cmd == "promote":
            conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (user["id"],))
            print(f"{user['username']} — теперь администратор")
        elif cmd == "demote":
            left = conn.execute("SELECT COUNT(*) FROM users WHERE is_admin = 1 AND id != ?",
                                (user["id"],)).fetchone()[0]
            if user["is_admin"] and left == 0:
                sys.exit("Отказ: это последний администратор")
            conn.execute("UPDATE users SET is_admin = 0 WHERE id = ?", (user["id"],))
            print(f"{user['username']} — больше не администратор")
        elif cmd == "reset-password":
            pwd = getpass.getpass(f"Новый пароль для {user['username']}: ")
            if len(pwd) < 6:
                sys.exit("Пароль — не короче 6 символов")
            if pwd != getpass.getpass("Повторите: "):
                sys.exit("Пароли не совпадают")
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                         (hash_password(pwd), user["id"]))
            print("Пароль изменён")
        else:
            sys.exit(f"Неизвестная команда: {cmd}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
