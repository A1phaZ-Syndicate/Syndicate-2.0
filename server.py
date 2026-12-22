"""
Syndicate Messenger — свой мессенджер в духе Telegram.
FastAPI + WebSocket + SQLite. Один файл, никаких внешних сервисов.

Переменные окружения:
  PORT       — порт (хостинги задают сами)
  DB_PATH    — где лежит база; на Amvera/Render: /data/messenger.db
  SECRET_KEY — соль для токенов (обязательно на сервере)
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import html as html_mod
from contextlib import closing
from email.utils import parsedate_to_datetime
from typing import List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backup_tools import create_backup  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "messenger.db"))
STATIC_DIR = os.path.join(BASE_DIR, "static")
TOKEN_TTL = 60 * 60 * 24 * 60  # 60 дней
PERSISTENT_ROOT = "/data"
# Аватары лежат рядом с базой: на Amvera это /data/avatars, локально — рядом с messenger.db.
AVATAR_DIR = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "avatars")
# Фото из переписки лежат рядом: /data/media/<id>.img
MEDIA_DIR = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "media")
MAX_IMAGE_BYTES = 3 * 1024 * 1024
# Файлы (документы, архивы, видео…) шлём как есть; фото по-прежнему сжимаются в браузере.
MAX_FILE_BYTES = 20 * 1024 * 1024


# ---------------------------------------------------------------- конфигурация

def _load_secret() -> bytes:
    """Соль для токенов входа.

    Лежит рядом с базой: на Amvera это /data/.secret — на постоянном диске.
    В папке с кодом (/app) соль терялась при каждой пересборке и перезапуске
    контейнера, и все входы слетали. Если рядом с кодом остался старый .secret,
    забираем его себе — тогда после обновления старые входы ещё живы.
    """
    env = os.environ.get("SECRET_KEY")
    if env:
        return env.encode()
    folder = os.path.dirname(os.path.abspath(DB_PATH))
    path = os.path.join(folder, ".secret")
    legacy = os.path.join(BASE_DIR, ".secret")
    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read()
    if os.path.exists(legacy) and os.path.abspath(legacy) != os.path.abspath(path):
        try:
            with open(legacy, "rb") as f:
                old = f.read()
            os.makedirs(folder, exist_ok=True)
            with open(path, "wb") as f:
                f.write(old)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return old
        except OSError:
            pass
    value = secrets.token_bytes(32)
    try:
        os.makedirs(folder, exist_ok=True)
        with open(path, "wb") as f:
            f.write(value)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as exc:
        print(f"[вход] не удалось сохранить .secret в {folder}: {exc}", flush=True)
    return value


SECRET = _load_secret()


def storage_report() -> dict:
    """Лежит ли база на постоянном диске. Человеку это важнее любых настроек."""
    absolute = os.path.abspath(DB_PATH)
    persistent = absolute.startswith(PERSISTENT_ROOT + os.sep) or absolute == PERSISTENT_ROOT
    return {"db": absolute, "persistent": persistent}


def announce_storage() -> None:
    info = storage_report()
    if info["persistent"]:
        print(f"[база] {info['db']} — постоянное хранилище, переписка сохранится",
              flush=True)
    else:
        print("=" * 68, flush=True)
        print("[ВНИМАНИЕ] База лежит ВНЕ постоянного диска:", flush=True)
        print(f"           {info['db']}", flush=True)
        print("           При пересборке проекта переписка и аккаунты исчезнут.", flush=True)
        print("           Исправление: переменная DB_PATH = /data/messenger.db", flush=True)
        print("=" * 68, flush=True)


# Соединения живут, пока жив поток: на постоянном диске /data каждое новое
# подключение к SQLite стоит около секунды (чтение страниц по сети), а закрытие
# последнего соединения в WAL делает чекпойнт и удаляет -wal/-shm файлы. Из-за
# этого один запрос /api/me занимал 1 с, а отправка сообщения — 4–6 секунд.
# Теперь у каждого потока своё соединение, оно не закрывается и держит страницы
# базы в кеше (cache_size ниже).
_tls = threading.local()
_want_journal_memory = False


class _KeepOpenConnection(sqlite3.Connection):
    """close() ничего не делает: соединение принадлежит потоку и живёт дальше."""

    def close(self):  # noqa: D401
        pass


def db() -> sqlite3.Connection:
    """Соединение с базой — одно на поток, с прогретым кешем страниц."""
    conn = getattr(_tls, "conn", None)
    if conn is not None and getattr(_tls, "conn_path", None) == DB_PATH:
        return conn
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False,
                           factory=_KeepOpenConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA cache_size=-16000")  # 16 МБ кеша страниц
    conn.execute("PRAGMA temp_store=MEMORY")
    if _want_journal_memory:
        # WAL на этом диске не заработал — журнал в памяти (см. init_db).
        try:
            conn.execute("PRAGMA journal_mode=MEMORY")
        except sqlite3.Error:
            pass
    _tls.conn = conn
    _tls.conn_path = DB_PATH
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    avatar_color  TEXT NOT NULL,
    created_at    INTEGER NOT NULL,
    last_seen     INTEGER NOT NULL DEFAULT 0,
    avatar_ver    INTEGER NOT NULL DEFAULT 0,
    is_bot        INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chats (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    type        TEXT NOT NULL CHECK (type IN ('direct', 'group')),
    title       TEXT,
    direct_key  TEXT UNIQUE,
    created_by  INTEGER NOT NULL REFERENCES users(id),
    created_at  INTEGER NOT NULL,
    avatar_ver  INTEGER NOT NULL DEFAULT 0,
    is_channel  INTEGER NOT NULL DEFAULT 0,
    channel_key TEXT,
    channel_about TEXT
);
CREATE TABLE IF NOT EXISTS chat_members (
    chat_id      INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role         TEXT NOT NULL DEFAULT 'member',
    joined_at    INTEGER NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    pinned       INTEGER NOT NULL DEFAULT 0,
    muted        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    text       TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    reply_to   INTEGER,
    media_id   TEXT,
    forward_from TEXT,
    client_id  TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);
CREATE INDEX IF NOT EXISTS idx_members_user ON chat_members(user_id);
CREATE TABLE IF NOT EXISTS message_reactions (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    emoji TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (message_id, user_id, emoji)
);
CREATE INDEX IF NOT EXISTS idx_reactions_message ON message_reactions(message_id);
CREATE TABLE IF NOT EXISTS pinned_messages (
    chat_id INTEGER PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    pinned_by INTEGER NOT NULL REFERENCES users(id),
    pinned_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS push_subs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint   TEXT NOT NULL UNIQUE,
    p256dh     TEXT NOT NULL,
    auth       TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_push_user ON push_subs(user_id);
CREATE TABLE IF NOT EXISTS fcm_tokens (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token      TEXT NOT NULL UNIQUE,
    platform   TEXT NOT NULL DEFAULT 'android',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fcm_user ON fcm_tokens(user_id);
CREATE TABLE IF NOT EXISTS media (
    id         TEXT PRIMARY KEY,
    chat_id    INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    mime       TEXT NOT NULL,
    width      INTEGER NOT NULL DEFAULT 0,
    height     INTEGER NOT NULL DEFAULT 0,
    size       INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    name       TEXT
);
CREATE INDEX IF NOT EXISTS idx_media_chat ON media(chat_id);
-- Что уже приходило из лент в канал: один и тот же пост дважды не публикуем.
CREATE TABLE IF NOT EXISTS feed_items (
    url        TEXT PRIMARY KEY,
    chat_id    INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
-- Что я удалил у себя: сообщение остаётся в базе для остальных, а мне не показывается.
CREATE TABLE IF NOT EXISTS message_hidden (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    hidden_at  INTEGER NOT NULL,
    PRIMARY KEY (message_id, user_id)
);
-- Чат, удалённый у себя: скрыты все сообщения с id <= hidden_up_to. Новое сообщение вернёт чат в список.
CREATE TABLE IF NOT EXISTS chat_hidden (
    chat_id      INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    hidden_up_to INTEGER NOT NULL DEFAULT 0,
    hidden_at    INTEGER NOT NULL,
    PRIMARY KEY (chat_id, user_id)
);
-- Ссылка-приглашение в группу: одна активная на чат, пока её не отзовут.
CREATE TABLE IF NOT EXISTS group_invites (
    code       TEXT PRIMARY KEY,
    chat_id    INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    created_by INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invites_chat ON group_invites(chat_id);
"""

PALETTE = ["#e17076", "#7bc862", "#e5ca77", "#65aadd", "#a695e7",
           "#ee7aae", "#6ec9cb", "#faa774", "#5e6ed6", "#c96d6d"]


def init_db() -> None:
    global _want_journal_memory
    folder = os.path.dirname(DB_PATH)
    if folder and not os.path.isdir(folder):
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            print(f"[база] не удалось создать папку {folder}: {exc}", flush=True)
    with closing(db()) as conn:
        try:
            # Быстрый параллельный доступ; один раз на базу (режим хранится в заголовке файла).
            mode = str(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
        except sqlite3.Error:
            mode = ""
        if mode != "wal":
            # На сетевом диске /data WAL может не включиться (общий -shm файл).
            # В обычном журнале каждая запись делает несколько fsync — это секунды.
            # Журнал в памяти: запись без диска; незавершённая транзакция при
            # аварийном отключении контейнера может повредить базу — но база
            # лежит на /data и переживает обычные перезапуски.
            _want_journal_memory = True
            try:
                conn.execute("PRAGMA journal_mode=MEMORY")
                print("[база] WAL не включился на этом диске — журнал в памяти "
                      "(запись быстрая)", flush=True)
            except sqlite3.Error as exc:
                print(f"[база] журнал не переключить: {exc}", flush=True)
    with closing(db()) as conn, conn:
        conn.executescript(SCHEMA)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "avatar_ver" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN avatar_ver INTEGER NOT NULL DEFAULT 0")
        if "is_bot" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN is_bot INTEGER NOT NULL DEFAULT 0")
        chat_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chats)").fetchall()}
        if "avatar_ver" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN avatar_ver INTEGER NOT NULL DEFAULT 0")
        if "is_channel" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN is_channel INTEGER NOT NULL DEFAULT 0")
        if "channel_key" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN channel_key TEXT")
        if "channel_about" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN channel_about TEXT")
        cmcols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_members)").fetchall()}
        if "pinned" not in cmcols:
            conn.execute("ALTER TABLE chat_members ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        if "muted" not in cmcols:
            conn.execute("ALTER TABLE chat_members ADD COLUMN muted INTEGER NOT NULL DEFAULT 0")
        mcols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "reply_to" not in mcols:
            conn.execute("ALTER TABLE messages ADD COLUMN reply_to INTEGER")
        if "media_id" not in mcols:
            conn.execute("ALTER TABLE messages ADD COLUMN media_id TEXT")
        if "forward_from" not in mcols:
            conn.execute("ALTER TABLE messages ADD COLUMN forward_from TEXT")
        if "edited_at" not in mcols:
            conn.execute("ALTER TABLE messages ADD COLUMN edited_at INTEGER")
        if "client_id" not in mcols:
            conn.execute("ALTER TABLE messages ADD COLUMN client_id TEXT")
        # Повтор отправки с тем же client_id не создаёт дубль: одна строка на (чат, client_id).
        conn.execute("DROP INDEX IF EXISTS idx_messages_client")  # старый, не по пользователю
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_client_user "
                     "ON messages(chat_id, user_id, client_id) WHERE client_id IS NOT NULL")
        # имя файла (у старых фото его нет — фото называем сами при сохранении)
        dcols = {r["name"] for r in conn.execute("PRAGMA table_info(media)").fetchall()}
        if "name" not in dcols:
            conn.execute("ALTER TABLE media ADD COLUMN name TEXT")
    for folder, label in ((AVATAR_DIR, "аватары"), (MEDIA_DIR, "фото")):
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            print(f"[{label}] не удалось создать папку {folder}: {exc}", flush=True)
    announce_storage()


# ---------------------------------------------------------------- безопасность

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return "pbkdf2${}${}".format(
        base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, hash_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
    except Exception:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return hmac.compare_digest(dk, expected)


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_token(user_id: int) -> str:
    payload = _b64e(json.dumps({"uid": user_id,
                                "exp": int(time.time()) + TOKEN_TTL}).encode())
    sig = hmac.new(SECRET, payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def read_token(token: Optional[str]) -> Optional[int]:
    if not token or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(SECRET, payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(_b64d(payload))
    except Exception:
        return None
    if int(data.get("exp", 0)) < time.time():
        return None
    return int(data["uid"])


def current_user(authorization: Optional[str] = Header(None),
                 token: Optional[str] = Query(None)) -> sqlite3.Row:
    raw = None
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
    elif token:
        raw = token
    uid = read_token(raw)
    if uid is None:
        raise HTTPException(401, "Требуется авторизация")
    with closing(db()) as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if user is None:
        raise HTTPException(401, "Пользователь не найден")
    return user


# ---------------------------------------------------------------- сокеты

class Hub:
    def __init__(self) -> None:
        self.sockets: dict[int, set[WebSocket]] = {}
        # Когда от клиента последний раз что-то пришло (ping раз в 20 с).
        # Сокет в списке — ещё не значит «в сети»: телефон мог уснуть, а соединение
        # на сервере так и висит. Тогда push (FCM) обязан уйти, иначе сообщение
        # «застрянет» до пробуждения телефона.
        self.last_activity: dict[int, float] = {}

    async def connect(self, user_id: int, ws: WebSocket) -> None:
        await ws.accept()
        self.sockets.setdefault(user_id, set()).add(ws)
        self.last_activity[user_id] = time.time()

    def touch(self, user_id: int) -> None:
        self.last_activity[user_id] = time.time()

    def disconnect(self, user_id: int, ws: WebSocket) -> None:
        group = self.sockets.get(user_id)
        if group:
            group.discard(ws)
            if not group:
                self.sockets.pop(user_id, None)

    def online(self, user_id: int) -> bool:
        return bool(self.sockets.get(user_id))

    def active(self, user_id: int, ttl: float = 45.0) -> bool:
        """Связь реально живая: есть сокет и клиент недавно подал голос (ping)."""
        if not self.sockets.get(user_id):
            return False
        return time.time() - self.last_activity.get(user_id, 0.0) < ttl

    async def send(self, user_id: int, payload: dict) -> None:
        # Один залипший сокет не должен задерживать остальных: шлём параллельно
        # и с ограничением по времени.
        async def one(ws):
            try:
                await asyncio.wait_for(ws.send_json(payload), 3)
            except Exception:
                self.disconnect(user_id, ws)

        group = list(self.sockets.get(user_id, ()))
        if group:
            await asyncio.gather(*(one(ws) for ws in group))

    async def broadcast(self, user_ids, payload: dict) -> None:
        seen = []
        for uid in user_ids:
            if uid not in seen:
                seen.append(uid)
        await asyncio.gather(*(self.send(uid, payload) for uid in seen))


hub = Hub()

# ---------------------------------------------------------------- push

try:
    from pywebpush import WebPushException, webpush
    PUSH_LIB = True
except Exception:  # библиотека не установилась — уведомления просто выключены
    WebPushException = Exception
    PUSH_LIB = False

VAPID_PRIVATE: Optional[str] = None
VAPID_PUBLIC: Optional[str] = None
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:admin@syndicate.local")


def _setting(conn: sqlite3.Connection, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def init_push() -> None:
    """Ключи VAPID лежат в базе, то есть на /data, и переживают пересборку.
    Благодаря этому подписки не отваливаются после обновления приложения."""
    global VAPID_PRIVATE, VAPID_PUBLIC
    if not PUSH_LIB:
        print("[push] pywebpush не установлен — уведомления выключены", flush=True)
        return
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except Exception as exc:
        print(f"[push] нет cryptography: {exc}", flush=True)
        return
    with closing(db()) as conn, conn:
        private = _setting(conn, "vapid_private")
        public = _setting(conn, "vapid_public")
        if not (private and public):
            key = ec.generate_private_key(ec.SECP256R1())
            private = key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption()).decode()
            nums = key.public_key().public_numbers()
            raw = b"\x04" + nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
            public = _b64e(raw)
            _set_setting(conn, "vapid_private", private)
            _set_setting(conn, "vapid_public", public)
            print("[push] ключи VAPID созданы", flush=True)
    VAPID_PRIVATE, VAPID_PUBLIC = private, public
    print("[push] уведомления готовы", flush=True)


def _send_one(sub: sqlite3.Row, payload: dict):
    try:
        webpush(
            subscription_info={
                "endpoint": sub["endpoint"],
                "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
            },
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=VAPID_PRIVATE,
            vapid_claims={"sub": VAPID_SUBJECT},
            timeout=6,
        )
        return True
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return "gone" if status in (404, 410) else False
    except Exception:
        return False


async def _webpush_users(user_ids, payload, exclude: Optional[int] = None) -> int:
    """Отправить push. payload — словарь или функция(uid) -> словарь.
    Мёртвые подписки (404/410) удаляем сразу, чтобы не копить мусор."""
    if not (PUSH_LIB and VAPID_PRIVATE):
        return 0
    ids = [u for u in dict.fromkeys(user_ids) if u != exclude]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    with closing(db()) as conn:
        rows = conn.execute(
            f"SELECT * FROM push_subs WHERE user_id IN ({marks})", ids).fetchall()
    if not rows:
        return 0
    dead, sent = [], 0
    for row in rows:
        body = payload(row["user_id"]) if callable(payload) else payload
        if not body:
            continue
        result = await asyncio.to_thread(_send_one, row, body)
        if result == "gone":
            dead.append(row["endpoint"])
        elif result:
            sent += 1
    if dead:
        with closing(db()) as conn, conn:
            conn.executemany("DELETE FROM push_subs WHERE endpoint = ?", [(e,) for e in dead])
    return sent




# ---------------------------------------------------------------- fcm
# Уведомления в закрытом Android-приложении. Работает через Firebase Cloud
# Messaging (HTTP v1, старый legacy-API Google отключил в 2024).
# Нужен служебный ключ сервисного аккаунта: файл на /data или env FCM_CREDENTIALS.

FCM_SA: Optional[dict] = None
FCM_PROJECT: Optional[str] = None
FCM_SKIP_WHEN_ONLINE = os.environ.get("FCM_SKIP_WHEN_ONLINE", "1") != "0"
_fcm_cache = {"token": None, "exp": 0}


def init_fcm() -> None:
    global FCM_SA, FCM_PROJECT
    raw = os.environ.get("FCM_CREDENTIALS", "").strip()
    path = os.environ.get("FCM_CREDENTIALS_FILE") or os.path.join(
        PERSISTENT_ROOT, "fcm-service-account.json")
    if not raw and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read().strip()
        except OSError as exc:
            print(f"[fcm] файл ключа не читается: {exc}", flush=True)
    if not raw:
        print("[fcm] ключ Firebase не найден — уведомления в закрытом "
              "приложении выключены", flush=True)
        return
    try:
        account = json.loads(raw)
        FCM_PROJECT = str(account["project_id"])
        FCM_SA = account
        print(f"[fcm] проект {FCM_PROJECT} — уведомления в закрытом приложении "
              f"готовы", flush=True)
    except Exception as exc:
        print(f"[fcm] ключ не разобрать: {exc}", flush=True)


def _fcm_assertion(account: dict, now: int) -> str:
    """Подписанный JWT для Google OAuth2. Подпись RS256 через cryptography —
    она уже стоит вместе с pywebpush, отдельная библиотека не нужна."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": account["client_email"],
        "scope": "https://www.googleapis.com/auth/firebase.messaging",
        "aud": account.get("token_uri", "https://oauth2.googleapis.com/token"),
        "iat": now,
        "exp": now + 3600,
    }

    def enc(value: dict) -> str:
        return _b64e(json.dumps(value, separators=(",", ":")).encode())

    signing_input = f"{enc(header)}.{enc(claims)}"
    key = serialization.load_pem_private_key(account["private_key"].encode(), password=None)
    signature = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{_b64e(signature)}"


def _fcm_access_token() -> Optional[str]:
    if not FCM_SA:
        return None
    now = int(time.time())
    if _fcm_cache["token"] and int(_fcm_cache["exp"]) > now + 60:
        return _fcm_cache["token"]
    endpoint = FCM_SA.get("token_uri", "https://oauth2.googleapis.com/token")
    body = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": _fcm_assertion(FCM_SA, now),
    }).encode()
    request = urllib.request.Request(endpoint, data=body, method="POST")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(request, timeout=8) as response:
        data = json.loads(response.read())
    _fcm_cache["token"] = data["access_token"]
    _fcm_cache["exp"] = now + int(data.get("expires_in", 3600))
    return _fcm_cache["token"]


def _fcm_send_one(device_token: str, title: str, body: str,
                  url: str, tag: str):
    """Возвращает пару: статус и подробность для журнала.
    Статус: ok / gone (устройство больше не существует) / fail."""
    access = _fcm_access_token()
    if not access:
        return "fail", "Google не выдал ключ доступа — проверьте ключ Firebase"
    message = {
        "message": {
            "token": device_token,
            "notification": {"title": title, "body": body},
            "data": {"url": url or "/", "tag": tag or "syndicate"},
            "android": {
                "priority": "high",
                "notification": {
                    "channel_id": "syndicate_messages",
                    "color": "#C9A227",
                    "sound": "default",
                    "default_vibrate_timings": True,
                },
            },
        }
    }
    endpoint = f"https://fcm.googleapis.com/v1/projects/{FCM_PROJECT}/messages:send"
    request = urllib.request.Request(
        endpoint, data=json.dumps(message).encode(), method="POST")
    request.add_header("Authorization", f"Bearer {access}")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            if response.status == 200:
                return "ok", ""
            return "fail", f"FCM ответил кодом {response.status}"
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        message = text
        try:
            message = json.loads(text).get("error", {}).get("message", text)
        except Exception:
            pass
        if "UNREGISTERED" in text or exc.code == 404:
            return "gone", "токен устарел: устройство переустановлено или данные приложения очищены"
        if exc.code == 401:
            _fcm_cache["token"] = None
            return "fail", "Google не принял ключ доступа — перезапустите приложение"
        if "not a valid FCM registration token" in text:
            return "fail", "FCM не признал токен устройства — откройте приложение и войдите заново"
        if "has not been used in project" in text or "apiKey" in text or "PERMISSION_DENIED" in text:
            return "fail", "В проекте Firebase не включён FCM API или ключ не от того проекта"
        return "fail", f"FCM отказал ({exc.code}): {message[:160]}"
    except Exception as exc:
        return "fail", f"нет связи с FCM: {exc}"


async def fcm_users(user_ids, payload, exclude: Optional[int] = None,
                    force: bool = False) -> int:
    """Разослать FCM на телефоны. payload — словарь или функция(uid) -> словарь.
    force=True — не пропускать тех, кто сейчас в сети (так работает только
    проверка канала: иначе её нельзя выполнить из открытого браузера)."""
    if not FCM_SA:
        return 0
    ids = [u for u in dict.fromkeys(user_ids) if u != exclude]
    if not ids:
        return 0
    if FCM_SKIP_WHEN_ONLINE and not force:
        # «В сети» — только если от клиента недавно был ping (см. Hub.active).
        ids = [u for u in ids if not hub.active(u)]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    with closing(db()) as conn:
        rows = conn.execute(
            f"SELECT * FROM fcm_tokens WHERE user_id IN ({marks})", ids).fetchall()
    if not rows:
        return 0
    jobs = []
    for row in rows:
        body = payload(row["user_id"]) if callable(payload) else payload
        if not body:
            continue
        jobs.append((row["token"], body))
    if not jobs:
        return 0
    # Все устройства разом, а не по очереди: одно недоступное больше не держит остальные.
    results = await asyncio.gather(*(
        asyncio.to_thread(
            _fcm_send_one, token,
            str(body.get("title") or "Синдикат"),
            str(body.get("body") or ""),
            str(body.get("url") or "/"),
            str(body.get("tag") or "syndicate"))
        for token, body in jobs))
    dead = [token for (token, _body), (result, _detail) in zip(jobs, results) if result == "gone"]
    sent = sum(1 for result, _detail in results if result == "ok")
    if dead:
        with closing(db()) as conn, conn:
            conn.executemany("DELETE FROM fcm_tokens WHERE token = ?", [(d,) for d in dead])
    return sent


async def push_users(user_ids, payload, exclude: Optional[int] = None) -> int:
    """Единая точка: браузерные подписки (Web Push) плюс телефоны (FCM).
    Каждый канал молча выключается, если не настроен."""
    # Браузеры и телефоны — параллельно: веб-push больше не ждёт FCM и наоборот.
    web, fcm = await asyncio.gather(
        _webpush_users(user_ids, payload, exclude),
        fcm_users(user_ids, payload, exclude),
        return_exceptions=True)
    sent = 0
    for name, part in (("webpush", web), ("fcm", fcm)):
        if isinstance(part, Exception):
            print(f"[push] {name}: {part}", flush=True)
        else:
            sent += part
    return sent


_push_tasks: set = set()


async def _push_users_safe(user_ids, payload, exclude: Optional[int] = None) -> None:
    try:
        await push_users(user_ids, payload, exclude=exclude)
    except Exception as exc:
        print(f"[push] фоновая отправка: {exc}", flush=True)


def push_soon(user_ids, payload, exclude: Optional[int] = None) -> None:
    """Уведомления — в фон. Ответ на сообщение не ждёт браузерные push-сервисы и FCM
    (там таймауты по 6–8 с на каждый сервис/устройство; на мобильной сети это и была
    «долгая отправка»). Получателю в чате сообщение уже ушло по WebSocket выше."""
    try:
        task = asyncio.create_task(_push_users_safe(list(user_ids), payload, exclude=exclude))
    except RuntimeError:
        return
    _push_tasks.add(task)
    task.add_done_callback(_push_tasks.discard)


# ---------------------------------------------------------------- схемы

class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    display_name: Optional[str] = Field(default=None, max_length=48)


class LoginIn(BaseModel):
    username: str
    password: str


class MessageIn(BaseModel):
    text: str = Field(default="", max_length=4000)
    reply_to: Optional[int] = None
    image: Optional[str] = Field(default=None, max_length=8_000_000)
    width: int = Field(default=0, ge=0, le=20000)
    height: int = Field(default=0, ge=0, le=20000)
    # Номер попытки клиента: повтор отправки с тем же client_id не создаёт дубль.
    client_id: Optional[str] = Field(default=None, max_length=64)


class GroupIn(BaseModel):
    title: str = Field(min_length=1, max_length=64)
    member_ids: List[int] = Field(default_factory=list)


class ReadIn(BaseModel):
    last_read_id: int


class MemberIn(BaseModel):
    user_id: int


class EditMessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ReactionIn(BaseModel):
    emoji: str = Field(min_length=1, max_length=8)


class GroupTitleIn(BaseModel):
    title: str = Field(min_length=1, max_length=64)


class MemberRoleIn(BaseModel):
    role: str = Field(pattern="^(admin|member)$")


class ChatSettingsIn(BaseModel):
    pinned: Optional[bool] = None
    muted: Optional[bool] = None


class PushSubIn(BaseModel):
    subscription: dict = Field(default_factory=dict)


class FcmTokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=4096)
    platform: str = Field(default="android", max_length=24)


class AvatarIn(BaseModel):
    image: str = Field(min_length=32, max_length=2_000_000)


# ---------------------------------------------------------------- утилиты

def _avatar_path(user_id: int) -> str:
    return os.path.join(AVATAR_DIR, f"{user_id}.img")


def _group_avatar_path(chat_id: int) -> str:
    return os.path.join(AVATAR_DIR, f"group_{chat_id}.img")


def _group_avatar_ids() -> set:
    try:
        return {int(name[6:-4]) for name in os.listdir(AVATAR_DIR)
                if name.startswith("group_") and name.endswith(".img")
                and name[6:-4].isdigit()}
    except OSError:
        return set()


def group_avatar_url(chat_id: int, version: int, available: bool = True) -> Optional[str]:
    if not version or not available:
        return None
    return f"/api/group-avatar/{chat_id}?v={version}"


def _image_type(blob: bytes) -> Optional[str]:
    """Тип картинки по первым байтам — файлу с расширением верить нельзя."""
    if blob[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp"
    return None


def avatar_url(user_id: int, version: int) -> Optional[str]:
    """Ссылка на аватар. Номер версии в адресе сбрасывает кеш при замене фото."""
    if not version:
        return None
    return f"/api/avatar/{user_id}?v={version}"


def _avatar_ids() -> set:
    """Кто из пользователей точно имеет фото профиля — одним listdir вместо пачки os.path.exists."""
    try:
        return {int(name[:-4]) for name in os.listdir(AVATAR_DIR)
                if name.endswith(".img") and name[:-4].isdigit()}
    except OSError:
        return set()


def user_public(row: sqlite3.Row, photos: Optional[set] = None) -> dict:
    version = row["avatar_ver"] if "avatar_ver" in row.keys() else 0
    if photos is not None:
        has_photo = bool(version) and row["id"] in photos
    else:
        has_photo = bool(version) and os.path.exists(_avatar_path(row["id"]))
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "avatar_color": row["avatar_color"],
        "avatar": avatar_url(row["id"], version) if has_photo else None,
        "last_seen": row["last_seen"],
        "online": hub.online(row["id"]),
    }


def _media_path(media_id: str) -> str:
    return os.path.join(MEDIA_DIR, f"{media_id}.img")


def _remove_media_file(media_id: Optional[str]) -> None:
    """Стереть файл вложения с диска (после удаления сообщения/чата у всех)."""
    if not media_id:
        return
    try:
        os.remove(_media_path(media_id))
    except OSError:
        pass


def chat_hidden_up_to(conn: sqlite3.Connection, chat_id: int, user_id: int) -> int:
    """До какого сообщения включительно чат скрыт у меня. 0 — чат не скрыт."""
    row = conn.execute("SELECT hidden_up_to FROM chat_hidden WHERE chat_id = ? AND user_id = ?",
                       (chat_id, user_id)).fetchone()
    return row["hidden_up_to"] if row else 0


def media_url(media_id: str) -> str:
    return f"/api/media/{media_id}"


def _media_row_public(m: sqlite3.Row) -> dict:
    """Описание вложения для клиента.

    kind: "image" — показываем картинкой (по клику увеличивается), "file" —
    карточка файла с именем и размером; скачиваются оба одинаково.
    """
    mime = m["mime"] or "application/octet-stream"
    is_image = mime.startswith("image/")
    return {"id": m["id"], "url": media_url(m["id"]),
            "width": m["width"], "height": m["height"],
            "size": m["size"], "mime": mime,
            "name": m["name"] if "name" in m.keys() else None,
            "kind": "image" if is_image else "file"}


def _media_text(media_id: Optional[str], media_name: Optional[str],
                media_mime: Optional[str]) -> str:
    """Подпись вложения в цитате/превью, когда текста нет."""
    if not media_id:
        return ""
    if (media_mime or "").startswith("image/"):
        return "Фото"
    return f"Файл: {media_name}" if media_name else "Файл"


def _reply_row_public(r: sqlite3.Row) -> dict:
    text = (r["text"] or "").strip()
    if not text and r["media_id"]:
        keys = r.keys()
        text = _media_text(r["media_id"],
                           r["media_name"] if "media_name" in keys else None,
                           r["media_mime"] if "media_mime" in keys else None)
    return {"id": r["id"], "author_name": r["author_name"], "text": text[:160]}


_REPLY_SQL = ("SELECT msg.id, msg.text, msg.media_id, u.display_name AS author_name, "
              "md.name AS media_name, md.mime AS media_mime "
              "FROM messages msg JOIN users u ON u.id = msg.user_id "
              "LEFT JOIN media md ON md.id = msg.media_id ")


def reply_public(conn: sqlite3.Connection, reply_id: Optional[int]) -> Optional[dict]:
    if not reply_id:
        return None
    r = conn.execute(_REPLY_SQL + "WHERE msg.id = ?", (reply_id,)).fetchone()
    return _reply_row_public(r) if r is not None else None


def media_public(conn: sqlite3.Connection, media_id: Optional[str]) -> Optional[dict]:
    if not media_id:
        return None
    m = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    return _media_row_public(m) if m is not None else None


def message_public(row: sqlite3.Row, reply: Optional[dict] = None,
                   media: Optional[dict] = None) -> dict:
    return {
        "id": row["id"],
        "chat_id": row["chat_id"],
        "user_id": row["user_id"],
        "text": row["text"],
        "created_at": row["created_at"],
        "author_name": row["author_name"],
        "author_color": row["author_color"],
        "author_avatar": avatar_url(row["user_id"], row["author_avatar_ver"])
        if "author_avatar_ver" in row.keys() and row["author_avatar_ver"] else None,
        "reply_to": reply,
        "media": media,
        "forward_from": row["forward_from"] if "forward_from" in row.keys() else None,
        "edited_at": row["edited_at"] if "edited_at" in row.keys() else None,
        "client_id": row["client_id"] if "client_id" in row.keys() else None,
    }


def _decorate_message(conn: sqlite3.Connection, payload: dict) -> dict:
    rows = conn.execute(
        "SELECT emoji, COUNT(*) AS count, GROUP_CONCAT(user_id) AS users "
        "FROM message_reactions WHERE message_id = ? GROUP BY emoji ORDER BY emoji",
        (payload["id"],)).fetchall()
    payload["reactions"] = [{"emoji": r["emoji"], "count": r["count"],
                             "users": [int(x) for x in (r["users"] or "").split(",") if x]}
                            for r in rows]
    pin = conn.execute("SELECT chat_id FROM pinned_messages WHERE message_id = ?",
                       (payload["id"],)).fetchone()
    payload["pinned"] = bool(pin)
    return payload


def public_messages(conn: sqlite3.Connection, rows) -> List[dict]:
    """Пачка сообщений: ответы и фото подтягиваются одним запросом на всех."""
    reply_ids = {r["reply_to"] for r in rows if r["reply_to"]}
    media_ids = {r["media_id"] for r in rows if r["media_id"]}
    replies: dict = {}
    medias: dict = {}
    if reply_ids:
        marks = ",".join("?" for _ in reply_ids)
        for rr in conn.execute(_REPLY_SQL + f"WHERE msg.id IN ({marks})",
                               tuple(reply_ids)).fetchall():
            replies[rr["id"]] = _reply_row_public(rr)
    if media_ids:
        marks = ",".join("?" for _ in media_ids)
        for mm in conn.execute(f"SELECT * FROM media WHERE id IN ({marks})",
                               tuple(media_ids)).fetchall():
            medias[mm["id"]] = _media_row_public(mm)
    payloads = [message_public(r, replies.get(r["reply_to"]), medias.get(r["media_id"]))
                for r in rows]
    if not payloads:
        return payloads
    marks = ",".join("?" for _ in payloads)
    ids = [m["id"] for m in payloads]
    reactions: dict = {}
    for rr in conn.execute(
            "SELECT message_id, emoji, COUNT(*) AS count, GROUP_CONCAT(user_id) AS users "
            f"FROM message_reactions WHERE message_id IN ({marks}) GROUP BY message_id, emoji", ids).fetchall():
        reactions.setdefault(rr["message_id"], []).append({
            "emoji": rr["emoji"], "count": rr["count"],
            "users": [int(x) for x in (rr["users"] or "").split(",") if x]})
    pinned = {r["message_id"] for r in conn.execute(
        f"SELECT message_id FROM pinned_messages WHERE message_id IN ({marks})", ids).fetchall()}
    for payload in payloads:
        payload["reactions"] = reactions.get(payload["id"], [])
        payload["pinned"] = payload["id"] in pinned
    return payloads


def chat_member_ids(conn: sqlite3.Connection, chat_id: int) -> List[int]:
    rows = conn.execute("SELECT user_id FROM chat_members WHERE chat_id = ?",
                        (chat_id,)).fetchall()
    return [r["user_id"] for r in rows]


def chat_payload(conn: sqlite3.Connection, chat_id: int, me_id: int) -> Optional[dict]:
    chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    if chat is None:
        return None
    members = conn.execute(
        "SELECT u.*, m.role AS member_role FROM chat_members m JOIN users u ON u.id = m.user_id "
        "WHERE m.chat_id = ? ORDER BY u.display_name", (chat_id,)).fetchall()
    if me_id not in [m["id"] for m in members]:
        return None
    hidden_up_to = chat_hidden_up_to(conn, chat_id, me_id)
    last = conn.execute(
        "SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color, u.avatar_ver AS author_avatar_ver "
        "FROM messages msg JOIN users u ON u.id = msg.user_id "
        "WHERE msg.chat_id = ? AND msg.id > ? "
        "AND NOT EXISTS (SELECT 1 FROM message_hidden mh WHERE mh.message_id = msg.id AND mh.user_id = ?) "
        "ORDER BY msg.id DESC LIMIT 1", (chat_id, hidden_up_to, me_id)).fetchone()
    mine = conn.execute(
        "SELECT last_read_id, pinned, muted FROM chat_members WHERE chat_id = ? AND user_id = ?",
        (chat_id, me_id)).fetchone()
    last_read = mine["last_read_id"] if mine else 0
    unread = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE chat_id = ? AND id > ? AND user_id != ? "
        "AND NOT EXISTS (SELECT 1 FROM message_hidden mh WHERE mh.message_id = messages.id AND mh.user_id = ?)",
        (chat_id, max(last_read, hidden_up_to), me_id, me_id)).fetchone()["c"]

    title = chat["title"]
    if chat["type"] == "direct":
        other = next((m for m in members if m["id"] != me_id), None)
        title = other["display_name"] if other else "Заметки"

    return {
        "id": chat["id"],
        "type": chat["type"],
        "title": title,
        "is_channel": bool(chat["is_channel"]),
        "channel_about": chat["channel_about"],
        "created_by": chat["created_by"],
        "avatar": group_avatar_url(chat_id, chat["avatar_ver"],
                                   os.path.exists(_group_avatar_path(chat_id))) if chat["type"] == "group" else None,
        "members": [dict(user_public(m), role=m["member_role"]) for m in members],
        "my_role": next((m["member_role"] for m in members if m["id"] == me_id), "member"),
        "pinned_message_id": (lambda r: r["message_id"] if r else None)(
            conn.execute("SELECT message_id FROM pinned_messages WHERE chat_id = ?", (chat_id,)).fetchone()),
        "last_message": _decorate_message(conn, message_public(
            last, reply_public(conn, last["reply_to"]), media_public(conn, last["media_id"]))) if last else None,
        "unread": unread,
        "last_read_id": last_read,
        "pinned": bool(mine["pinned"]) if mine else False,
        "muted": bool(mine["muted"]) if mine else False,
        "created_at": chat["created_at"],
    }


def chat_title_for(conn: sqlite3.Connection, chat_id: int, viewer_id: int) -> str:
    chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    if chat is None:
        return "\u0421\u0438\u043d\u0434\u0438\u043a\u0430\u0442"
    if chat["type"] == "direct":
        other = conn.execute(
            "SELECT u.display_name FROM chat_members m JOIN users u ON u.id = m.user_id "
            "WHERE m.chat_id = ? AND m.user_id != ? LIMIT 1", (chat_id, viewer_id)).fetchone()
        return other["display_name"] if other else "\u041b\u0438\u0447\u043d\u044b\u0439 \u0447\u0430\u0442"
    return chat["title"] or "\u0413\u0440\u0443\u043f\u043f\u0430"


def touch_last_seen(user_id: int) -> None:
    with closing(db()) as conn, conn:
        conn.execute("UPDATE users SET last_seen = ? WHERE id = ?",
                     (int(time.time()), user_id))


# ---------------------------------------------------------------- тематические каналы
#
# Каналы-ленты, на которые подписан каждый: новости, спорт и мемы.
# Пишут в канал только администраторы (бот канала), читают все подписчики.
# Новости и спорт обновляются из RSS-лент фоновым потоком.

THEMATIC_CHANNELS = [
    {
        "key": "news",
        "title": "📰 Новости",
        "about": "Главное из новостных лент — коротко и без воды. Канал обновляется сам.",
        "bot": "news_syndicate",
        "bot_name": "Новости · Синдикат",
        "color": "#b3475a",
    },
    {
        "key": "sport",
        "title": "⚽ Спорт",
        "about": "Футбол, хоккей, бокс и остальной спорт — свежие новости круглый день.",
        "bot": "sport_syndicate",
        "bot_name": "Спорт · Синдикат",
        "color": "#2f7d55",
    },
    {
        "key": "memes",
        "title": "😄 Мемы",
        "about": "Мемы и анекдоты для настроения. Заходи, когда грустно.",
        "bot": "memes_syndicate",
        "bot_name": "Мемы · Синдикат",
        "color": "#b8862a",
    },
]

# Что откуда тянем: (подпись источника, адрес RSS).
CHANNEL_FEEDS = {
    "news": [("Лента.ру", "https://lenta.ru/rss/news")],
    "sport": [("Sports.ru", "https://www.sports.ru/rss/all_news.xml"),
              ("Чемпионат", "https://www.championat.com/rss/news/")],
    "memes": [("Анекдоты", "https://anekdot.ru/rss/export_j.xml")],
}
FEED_INTERVAL = int(os.environ.get("FEED_INTERVAL", "1200"))   # как часто ходить по лентам, сек
FEED_FIRST_LIMIT = 10   # сколько постов положить в канал при первом заходе
FEED_CYCLE_LIMIT = 3    # не больше стольких новых постов за один заход

# Текстовые мемы для стартового наполнения канала «Мемы» (рядом с картинками).
MEME_TEXTS = [
    "В чате 40 непрочитанных. Ты: «сейчас всё посмотрю».",
    "— Как дела?\n— Как в анекдоте: смешно, но грустно.",
    "Сегодня в планах: ничего. Уже начал — идёт отлично.",
    "Утро добрым не бывает. Оно бывает только у тех, кто ещё спит.",
]


def _ensure_channels() -> None:
    """Создаёт тематические каналы, если их ещё нет, и подписывает на них всех."""
    now = int(time.time())
    created: List[str] = []
    with closing(db()) as conn, conn:
        for spec in THEMATIC_CHANNELS:
            if conn.execute("SELECT 1 FROM chats WHERE channel_key = ?", (spec["key"],)).fetchone():
                continue
            bot = conn.execute("SELECT id FROM users WHERE username = ?", (spec["bot"],)).fetchone()
            if bot is None:
                cur = conn.execute(
                    "INSERT INTO users (username, display_name, password_hash, avatar_color, "
                    "created_at, last_seen, is_bot) VALUES (?,?,?,?,?,?,1)",
                    (spec["bot"], spec["bot_name"], "!", spec["color"], now, 0))
                bot_id = cur.lastrowid
            else:
                bot_id = bot["id"]
            cur = conn.execute(
                "INSERT INTO chats (type, title, created_by, created_at, is_channel, channel_key, channel_about) "
                "VALUES ('group', ?, ?, ?, 1, ?, ?)",
                (spec["title"], bot_id, now, spec["key"], spec["about"]))
            chat_id = cur.lastrowid
            conn.execute(
                "INSERT OR IGNORE INTO chat_members (chat_id, user_id, role, joined_at) VALUES (?,?,?,?)",
                (chat_id, bot_id, "admin", now))
            for row in conn.execute("SELECT id FROM users WHERE is_bot = 0").fetchall():
                conn.execute(
                    "INSERT OR IGNORE INTO chat_members (chat_id, user_id, role, joined_at) VALUES (?,?,?,?)",
                    (chat_id, row["id"], "member", now))
            _seed_channel(conn, chat_id, spec, bot_id, now)
            created.append(spec["title"])
    if created:
        print(f"[каналы] созданы: {', '.join(created)}", flush=True)


def subscribe_new_user(conn: sqlite3.Connection, user_id: int, now: int) -> None:
    """Новый участник сразу подписан на все тематические каналы."""
    for row in conn.execute("SELECT id FROM chats WHERE is_channel = 1").fetchall():
        conn.execute(
            "INSERT OR IGNORE INTO chat_members (chat_id, user_id, role, joined_at) VALUES (?,?,?,?)",
            (row["id"], user_id, "member", now))


def _seed_channel(conn: sqlite3.Connection, chat_id: int, spec: dict, bot_id: int, now: int) -> None:
    """Стартовые посты канала: картинки-мемы из static/seed/memes и пара текстовых."""
    if spec["key"] != "memes":
        return
    folder = os.path.join(STATIC_DIR, "seed", "memes")
    try:
        with open(os.path.join(folder, "memes.json"), "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError):
        manifest = []
    for item in manifest:
        try:
            with open(os.path.join(folder, item.get("file", "")), "rb") as handle:
                blob = handle.read()
        except OSError:
            continue
        mime = _image_type(blob)
        if not mime or len(blob) > MAX_IMAGE_BYTES:
            continue
        media_id = secrets.token_hex(16)
        try:
            os.makedirs(MEDIA_DIR, exist_ok=True)
            with open(_media_path(media_id), "wb") as handle:
                handle.write(blob)
        except OSError:
            continue
        conn.execute(
            "INSERT INTO media (id, chat_id, user_id, mime, width, height, size, created_at, name) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (media_id, chat_id, bot_id, mime, int(item.get("width") or 0),
             int(item.get("height") or 0), len(blob), now, item.get("file")))
        conn.execute(
            "INSERT INTO messages (chat_id, user_id, text, created_at, media_id) VALUES (?,?,?,?,?)",
            (chat_id, bot_id, item.get("caption") or "", now, media_id))
    for text in MEME_TEXTS:
        conn.execute("INSERT INTO messages (chat_id, user_id, text, created_at) VALUES (?,?,?,?)",
                     (chat_id, bot_id, text, now))


def _muted_member_ids(conn: sqlite3.Connection, chat_id: int) -> set:
    """Кому чат/канал «без звука»: push им не шлём (только личное упоминание @логин)."""
    return {r["user_id"] for r in conn.execute(
        "SELECT user_id FROM chat_members WHERE chat_id = ? AND muted = 1", (chat_id,)).fetchall()}


def _channel_push_targets(conn: sqlite3.Connection, chat_id: int) -> List[int]:
    """Кому слать push о новых постах канала: все подписчики, кроме «без звука»."""
    muted = _muted_member_ids(conn, chat_id)
    return [uid for uid in chat_member_ids(conn, chat_id) if uid not in muted]


def _channel_write_forbidden(conn: sqlite3.Connection, chat_id: int, role: str) -> bool:
    """В канале писать может только администратор; в обычной группе — любой участник."""
    if role == "admin":
        return False
    row = conn.execute("SELECT is_channel FROM chats WHERE id = ?", (chat_id,)).fetchone()
    return bool(row and row["is_channel"])


# ---- лента: RSS -> посты канала

def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _strip_html(text: str) -> str:
    """Текст из RSS: <br> в переводы строк, теги и сущности — долой."""
    text = re.sub(r"(?i)<br\s*/?>", "\n", text or "")
    text = re.sub(r"(?i)</p\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_mod.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def _feed_items(blob: bytes) -> List[dict]:
    """Разобрать RSS/Atom в список записей."""
    root = ET.fromstring(blob)
    items: List[dict] = []
    for node in root.iter():
        if _local_tag(node.tag) not in ("item", "entry"):
            continue
        item = {"title": "", "description": "", "link": "", "guid": "", "enclosure": "", "pubDate": ""}
        for child in list(node):
            name = _local_tag(child.tag)
            if name == "link":
                item["link"] = (child.text or "").strip() or child.attrib.get("href", "")
            elif name == "enclosure":
                item["enclosure"] = child.attrib.get("url") or ""
            elif name == "guid":
                item["guid"] = (child.text or "").strip()
            elif name in ("title", "description", "summary", "pubDate", "published", "updated"):
                key = {"summary": "description", "published": "pubDate", "updated": "pubDate"}.get(name, name)
                item[key] = (child.text or "").strip()
        item["guid"] = item["guid"] or item["link"]
        if item["guid"]:
            items.append(item)
    return items


def _feed_ts(value: str) -> int:
    try:
        return int(parsedate_to_datetime(value).timestamp())
    except Exception:
        return 0


def _fetch_bytes(url: str, timeout: float = 12.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Syndicate channel feed)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(2_000_000)


def _image_size(blob: bytes):
    """Ширина и высота картинки по её заголовку — без библиотеки картинок."""
    if blob[:8] == b"\x89PNG\r\n\x1a\n" and len(blob) >= 24:
        return int.from_bytes(blob[16:20], "big"), int.from_bytes(blob[20:24], "big")
    if blob[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(blob):
            if blob[i] != 0xFF:
                i += 1
                continue
            marker = blob[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            size = int.from_bytes(blob[i + 2:i + 4], "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(blob[i + 7:i + 9], "big"), int.from_bytes(blob[i + 5:i + 7], "big")
            i += 2 + size
    return 0, 0


# Грубости и взрослые шутки из ленты анекдотов в канал не пускаем.
FEED_BLOCK = re.compile(r"(?i)(секс|порн|шлюх|проститут|жмж|мжм|свинг|минет|сиськ|блюд|хуй|пизд|бля|\bеб(?:ать|ал|ет|ут)\b|насил|изнасил|суицид|наркот)")


def _feed_blocked(kind: str, item: dict) -> bool:
    if kind != "memes":
        return False
    hay = f"{item.get('title') or ''} {item.get('description') or ''}".lower()
    return bool(FEED_BLOCK.search(hay))


def _feed_text(kind: str, item: dict) -> str:
    """Текст поста канала из записи ленты."""
    title = _strip_html(item.get("title") or "")
    desc = _strip_html(item.get("description") or "")
    link = item.get("link") or ""
    if kind == "memes":
        body = desc or title
        return f"{body}\n\n{link}".strip() if link else body
    parts: List[str] = []
    if title:
        parts.append(title)
    if desc and desc != title:
        parts.append(desc if len(desc) <= 300 else desc[:297].rstrip() + "…")
    if link:
        parts.append(link)
    return "\n\n".join(parts)


def _feed_cycle() -> int:
    """Один заход по лентам: новое — постами в канал, всё виденное — в feed_items."""
    posted = 0
    with closing(db()) as conn:
        channels = {r["channel_key"]: r for r in conn.execute(
            "SELECT id, channel_key, created_by, title FROM chats "
            "WHERE is_channel = 1 AND channel_key IS NOT NULL").fetchall()}
    for key, feeds in CHANNEL_FEEDS.items():
        channel = channels.get(key)
        if channel is None:
            continue
        chat_id = channel["id"]
        candidates: List[tuple] = []
        for _source, url in feeds:
            try:
                for item in _feed_items(_fetch_bytes(url)):
                    candidates.append((_feed_ts(item.get("pubDate") or ""), item["guid"], item))
            except Exception as exc:
                print(f"[каналы] лента {url} не ответила: {exc}", flush=True)
        if not candidates:
            continue
        candidates.sort(key=lambda x: -x[0])
        payloads: List[dict] = []
        with closing(db()) as conn, conn:
            known = {r["url"] for r in conn.execute(
                "SELECT url FROM feed_items WHERE chat_id = ?", (chat_id,)).fetchall()}
            unseen = [c for c in candidates if c[1] not in known]
            limit = FEED_FIRST_LIMIT if not known else FEED_CYCLE_LIMIT
            to_post = list(reversed(unseen[:limit]))  # старые раньше, свежие ниже
            now = int(time.time())
            for _ts, uid, _item in unseen:
                conn.execute("INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                             (uid, chat_id, now))
            for _ts, _uid, item in to_post:
                if _feed_blocked(key, item):
                    continue
                text = _feed_text(key, item)
                if not text:
                    continue
                media_id = None
                image_url = item.get("enclosure") or ""
                if image_url.startswith("http"):
                    try:
                        blob = _fetch_bytes(image_url, timeout=8)
                        mime = _image_type(blob) if blob else None
                        if mime and len(blob) <= MAX_IMAGE_BYTES:
                            media_id = secrets.token_hex(16)
                            os.makedirs(MEDIA_DIR, exist_ok=True)
                            with open(_media_path(media_id), "wb") as handle:
                                handle.write(blob)
                            width, height = _image_size(blob)
                            conn.execute(
                                "INSERT INTO media (id, chat_id, user_id, mime, width, height, size, created_at) "
                                "VALUES (?,?,?,?,?,?,?,?)",
                                (media_id, chat_id, channel["created_by"], mime, width, height, len(blob), now))
                    except Exception:
                        media_id = None
                cur = conn.execute(
                    "INSERT INTO messages (chat_id, user_id, text, created_at, media_id) VALUES (?,?,?,?,?)",
                    (chat_id, channel["created_by"], text, now, media_id))
                payloads.append(_message_payload(conn, cur.lastrowid))
            posted += len(payloads)
        if payloads:
            _announce_channel_posts(chat_id, channel["title"], payloads)
    return posted


_MAIN_LOOP: Optional[asyncio.AbstractEventLoop] = None
_FEED_THREAD: Optional[threading.Thread] = None


def _announce_channel_posts(chat_id: int, title: str, payloads: List[dict]) -> None:
    """Новые посты ленты: в сокеты — каждый, push — один на пачку (по последнему)."""
    loop = _MAIN_LOOP
    if loop is None or not payloads:
        return

    async def announce() -> None:
        with closing(db()) as conn:
            members = chat_member_ids(conn, chat_id)
            targets = _channel_push_targets(conn, chat_id)
        for payload in payloads:
            await hub.broadcast(members, {"type": "message", "message": payload})
        if not targets:
            return
        newest = payloads[-1]
        preview = _message_preview(newest.get("text") or "", newest.get("media"))
        push_soon(targets, {"title": title,
                            "body": (preview or "Новый пост в канале")[:200],
                            "url": f"/?chat={chat_id}", "tag": f"chat-{chat_id}"})
    try:
        asyncio.run_coroutine_threadsafe(announce(), loop)
    except RuntimeError:
        pass


def _feed_scheduler() -> None:
    time.sleep(5)
    while True:
        try:
            _feed_cycle()
        except Exception as exc:
            print(f"[каналы] лента не обновилась: {exc}", flush=True)
        time.sleep(FEED_INTERVAL)


# ---------------------------------------------------------------- приложение

app = FastAPI(title="Syndicate Messenger", docs_url=None, redoc_url=None)
# Ответы сжимаются: список чатов 14 КБ -> ~2 КБ, app.js 38 КБ -> ~9 КБ.
# На мобильной сети это главное, что ускоряет первую загрузку.
app.add_middleware(GZipMiddleware, minimum_size=500)
init_db()
_ensure_channels()
init_push()
init_fcm()

_BACKUP_LOCK = threading.Lock()
_BACKUP_THREAD: Optional[threading.Thread] = None


def _backup_directory() -> str:
    return os.environ.get("BACKUP_DIR", os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "backups"))


def _backup_once_if_due() -> None:
    if os.environ.get("BACKUP_ENABLED", "1").strip().lower() in {"0", "false", "no", "off"}:
        return
    if not _BACKUP_LOCK.acquire(blocking=False):
        return
    try:
        folder = _backup_directory()
        os.makedirs(folder, exist_ok=True)
        newest = max((os.path.getmtime(os.path.join(folder, name))
                      for name in os.listdir(folder)
                      if name.startswith("messenger-") and name.endswith(".zip")), default=0)
        if time.time() - newest < 24 * 60 * 60:
            return
        path = create_backup(
            DB_PATH, folder, AVATAR_DIR, MEDIA_DIR,
            os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), ".secret"), retain=14)
        print(f"[backup] проверенная копия создана: {path} ({os.path.getsize(path)} bytes)", flush=True)
    except Exception as exc:
        print(f"[backup] ОШИБКА: автоматическая копия не создана: {exc}", flush=True)
    finally:
        _BACKUP_LOCK.release()


def _backup_scheduler() -> None:
    while True:
        _backup_once_if_due()
        time.sleep(6 * 60 * 60)


@app.on_event("startup")
def start_backup_scheduler() -> None:
    global _BACKUP_THREAD
    if _BACKUP_THREAD is None or not _BACKUP_THREAD.is_alive():
        _BACKUP_THREAD = threading.Thread(target=_backup_scheduler,
                                          name="syndicate-backups", daemon=True)
        _BACKUP_THREAD.start()


@app.on_event("startup")
async def start_channel_feeds() -> None:
    """Запоминаем цикл событий (лента шлёт посты из фонового потока) и запускаем её."""
    global _MAIN_LOOP, _FEED_THREAD
    _MAIN_LOOP = asyncio.get_running_loop()
    if os.environ.get("FEED_ENABLED", "1").strip().lower() in {"0", "false", "no", "off"}:
        return
    if _FEED_THREAD is None or not _FEED_THREAD.is_alive():
        _FEED_THREAD = threading.Thread(target=_feed_scheduler, name="syndicate-feeds", daemon=True)
        _FEED_THREAD.start()


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"),
                        headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(os.path.join(STATIC_DIR, "manifest.webmanifest"),
                        media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    # Service worker обязан лежать в корне, иначе не управляет страницей.
    return FileResponse(os.path.join(STATIC_DIR, "sw.js"),
                        media_type="application/javascript",
                        headers={"Cache-Control": "no-cache",
                                 "Service-Worker-Allowed": "/"})


def _web_version() -> str:
    """Номер версии app.js из index.html — чтобы было видно, что загружено на сервер."""
    try:
        with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as handle:
            match = re.search(r"app\.js\?v=([0-9.]+)", handle.read())
        return match.group(1) if match else ""
    except OSError:
        return ""


@app.get("/healthz")
def healthz():
    """Проверка живости + ответ на главный вопрос: база на диске или нет."""
    started = time.perf_counter()
    with closing(db()) as conn:
        users = conn.execute("SELECT COUNT(*) AS c FROM users WHERE is_bot = 0").fetchone()["c"]
        messages = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
        try:
            journal = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        except sqlite3.Error:
            journal = "?"
    db_ms = int((time.perf_counter() - started) * 1000)
    info = storage_report()
    return {"ok": True, "users": users, "messages": messages,
            "db": info["db"], "persistent": info["persistent"],
            "journal": journal, "db_ms": db_ms,
            "web": _web_version(),
            "secret": "env" if os.environ.get("SECRET_KEY") else "file"}


# ---- авторизация

@app.post("/api/register")
async def register(data: RegisterIn):
    username = data.username.strip()
    if not username.replace("_", "").isalnum():
        raise HTTPException(400, "Логин: только латиница, цифры и _")
    display = (data.display_name or username).strip() or username
    now = int(time.time())
    # pbkdf2 — это ~100 мс счёта; в потоке он не тормозит остальные запросы
    password_hash = await asyncio.to_thread(hash_password, data.password)
    with closing(db()) as conn, conn:
        exists = conn.execute("SELECT 1 FROM users WHERE username = ?",
                              (username,)).fetchone()
        if exists:
            raise HTTPException(409, "Такой логин уже занят")
        cur = conn.execute(
            "INSERT INTO users (username, display_name, password_hash, avatar_color, "
            "created_at, last_seen) VALUES (?,?,?,?,?,?)",
            (username, display, password_hash,
             PALETTE[secrets.randbelow(len(PALETTE))], now, now))
        user_id = cur.lastrowid
        subscribe_new_user(conn, user_id, now)
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        others = [r["id"] for r in conn.execute(
            "SELECT id FROM users WHERE id != ?", (user_id,)).fetchall()]
    public = user_public(user)
    await hub.broadcast(list(hub.sockets.keys()),
                        {"type": "user_registered", "user": public})
    push_soon(others, {"title": "\u041d\u043e\u0432\u044b\u0439 \u0443\u0447\u0430\u0441\u0442\u043d\u0438\u043a",
                              "body": f"{public['display_name']} \u043f\u0440\u0438\u0441\u043e\u0435\u0434\u0438\u043d\u0438\u043b\u0441\u044f \u043a \u0441\u0438\u043d\u0434\u0438\u043a\u0430\u0442\u0443",
                              "url": "/", "tag": "new-user"})
    return {"token": make_token(user_id), "user": public}


@app.post("/api/login")
def login(data: LoginIn):
    with closing(db()) as conn:
        user = conn.execute("SELECT * FROM users WHERE username = ?",
                            (data.username.strip(),)).fetchone()
    if user is None or not verify_password(data.password, user["password_hash"]):
        raise HTTPException(401, "Неверный логин или пароль")
    touch_last_seen(user["id"])
    return {"token": make_token(user["id"]), "user": user_public(user)}


@app.get("/api/me")
def me(user=Depends(current_user)):
    return user_public(user)


@app.get("/api/avatar/{user_id}")
def get_avatar(user_id: int):
    """Фото профиля. Один и тот же адрес с ?v= не меняется — можно кешировать."""
    path = _avatar_path(user_id)
    if not os.path.exists(path):
        raise HTTPException(404, "Нет фото")
    with open(path, "rb") as handle:
        head = handle.read(12)
    media = _image_type(head) or "image/jpeg"
    return FileResponse(path, media_type=media,
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/api/group-avatar/{chat_id}")
def get_group_avatar(chat_id: int):
    """Аватар группы. Как и аватары профилей, изображение публично и кэшируется по версии."""
    with closing(db()) as conn:
        row = conn.execute("SELECT type, avatar_ver FROM chats WHERE id=?", (chat_id,)).fetchone()
    path = _group_avatar_path(chat_id)
    if not row or row["type"] != "group" or not row["avatar_ver"] or not os.path.exists(path):
        raise HTTPException(404, "Нет аватара группы")
    with open(path, "rb") as handle:
        media = _image_type(handle.read(12)) or "image/jpeg"
    return FileResponse(path, media_type=media,
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.post("/api/avatar")
async def set_avatar(data: AvatarIn, user=Depends(current_user)):
    """Загрузить фото профиля. Приходит готовый квадрат 256x256 в data-адресе."""
    raw = data.image.strip()
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[1] if "," in raw else ""
    try:
        blob = base64.b64decode(raw, validate=True)
    except Exception:
        raise HTTPException(400, "Картинка не распознана")
    if not blob:
        raise HTTPException(400, "Пустая картинка")
    if len(blob) > 600 * 1024:
        raise HTTPException(413, "Картинка больше 600 КБ")
    if not _image_type(blob):
        raise HTTPException(400, "Подойдёт JPEG, PNG или WebP")
    try:
        os.makedirs(AVATAR_DIR, exist_ok=True)
        tmp = _avatar_path(user["id"]) + ".tmp"
        with open(tmp, "wb") as handle:
            handle.write(blob)
        os.replace(tmp, _avatar_path(user["id"]))
    except OSError as exc:
        raise HTTPException(500, f"Не удалось сохранить картинку: {exc}")
    with closing(db()) as conn, conn:
        conn.execute("UPDATE users SET avatar_ver = avatar_ver + 1 WHERE id = ?",
                     (user["id"],))
        fresh = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    public = user_public(fresh)
    await hub.broadcast(list(hub.sockets.keys()), {"type": "user_update", "user": public})
    return public


@app.delete("/api/avatar")
async def clear_avatar(user=Depends(current_user)):
    """Убрать фото профиля — вернутся инициалы на цветном фоне."""
    path = _avatar_path(user["id"])
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError as exc:
            raise HTTPException(500, f"Не удалось удалить картинку: {exc}")
    with closing(db()) as conn, conn:
        conn.execute("UPDATE users SET avatar_ver = avatar_ver + 1 WHERE id = ?",
                     (user["id"],))
        fresh = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    public = user_public(fresh)
    await hub.broadcast(list(hub.sockets.keys()), {"type": "user_update", "user": public})
    return public


def _download_name(name: Optional[str], mime: str, media_id: str) -> str:
    """Имя для «Сохранить как»: исходное, а для старых фото — собранное из id."""
    if name:
        return name
    ext = {"image/png": ".png", "image/webp": ".webp", "image/jpeg": ".jpg"}.get(mime, "")
    return f"photo-{media_id[:8]}{ext}"


def _content_disposition(filename: str, inline: bool = False) -> str:
    """Имя файла в заголовке: ASCII-запасное и точное (RFC 5987) — для кириллицы."""
    fallback = "".join(
        c if (c.isascii() and (c.isalnum() or c in "-_. ")) else "_" for c in filename
    ).strip(" .") or "file"
    quoted = urllib.parse.quote(filename, safe="")
    return (f"{'inline' if inline else 'attachment'}; filename=\"{fallback}\"; "
            f"filename*=UTF-8''{quoted}")


@app.get("/api/media/{media_id}")
def get_media(media_id: str, download: int = 0, user=Depends(current_user)):
    """Фото и файлы из переписки. Видят только участники чата, где вложение отправлено.

    download=1 — отдать как файл (Content-Disposition: attachment) с настоящим
    именем: «Сохранить» кладёт рядом именно «фото.jpg» или «договор.pdf», а не id.
    """
    if not media_id or len(media_id) > 64 or any(c not in "0123456789abcdef" for c in media_id):
        raise HTTPException(404, "Нет вложения")
    path = _media_path(media_id)
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
        if row is None or not os.path.exists(path):
            raise HTTPException(404, "Нет вложения")
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (row["chat_id"], user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому вложению")
        mime = row["mime"] or "application/octet-stream"
        name = _download_name(row["name"] if "name" in row.keys() else None, mime, media_id)
    is_image = mime.startswith("image/")
    # Чужой HTML/SVG под видом «файла» не должен открываться в нашем домене:
    # всё, что не картинка, отдаём только как скачиваемый файл.
    headers = {"Cache-Control": "private, max-age=31536000, immutable"}
    if is_image and not download:
        headers["Content-Disposition"] = _content_disposition(name, inline=True)
        media_type = mime
    else:
        headers["Content-Disposition"] = _content_disposition(name, inline=False)
        media_type = mime if is_image else "application/octet-stream"
    return FileResponse(path, media_type=media_type, headers=headers)


def _fold(text: str) -> str:
    """Сравнение без регистра и без различий «ё»/«е» — для поиска по-русски."""
    return (text or "").casefold().replace("ё", "е")


@app.get("/api/users")
def list_users(q: str = "", limit: int = 200, user=Depends(current_user)):
    """Кто уже зарегистрирован.

    Без q — все участники (до limit): человека можно найти, не зная его логина, —
    по имени, фамилии или части слова. С q — те, у кого КАЖДОЕ слово запроса
    встречается в имени или логине (регистр и «ё» не важны). SQLite LIKE для
    кириллицы регистронезависимость не умеет — сравниваем в Python.
    """
    limit = max(1, min(int(limit), 500))
    words = [w for w in _fold(q.strip()).split() if w]
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM users WHERE id != ? AND is_bot = 0 ORDER BY display_name",
                            (user["id"],)).fetchall()
    if words:
        def matches(row) -> bool:
            hay = _fold(row["display_name"]) + " " + _fold(row["username"])
            return all(w in hay for w in words)
        rows = [r for r in rows if matches(r)]
    return [user_public(r) for r in rows[:limit]]


@app.get("/api/chats")
def list_chats(user=Depends(current_user)):
    """Список чатов одним заходом.

    Раньше на каждый чат шло 6 запросов + os.path.exists на каждого участника
    (у кого 25 чатов — полторы сотни обращений к базе и диску на одно открытие
    приложения). Теперь: 1 запрос на чаты, 1 на участников, 1 на последние
    сообщения, 1 на непрочитанные — и один listdir на аватары.
    """
    me_id = user["id"]
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT c.*, m.last_read_id AS my_last_read, m.role AS my_role, "
            "m.pinned AS my_pinned, m.muted AS my_muted, "
            "(SELECT pm.message_id FROM pinned_messages pm WHERE pm.chat_id=c.id) AS pinned_message_id "
            "FROM chat_members m "
            "JOIN chats c ON c.id = m.chat_id WHERE m.user_id = ?", (me_id,)).fetchall()
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        marks = ",".join("?" for _ in ids)

        members: dict = {}
        for r in conn.execute(
                "SELECT cm.chat_id AS chat_id, cm.role AS member_role, u.* FROM chat_members cm "
                "JOIN users u ON u.id = cm.user_id "
                f"WHERE cm.chat_id IN ({marks}) ORDER BY u.display_name", ids).fetchall():
            members.setdefault(r["chat_id"], []).append(r)

        hidden_up_to = {r["chat_id"]: r["hidden_up_to"] for r in conn.execute(
            "SELECT chat_id, hidden_up_to FROM chat_hidden WHERE user_id = ?", (me_id,)).fetchall()}

        # Последнее сообщение — то, что я не удалял у себя и что новее скрытой части чата.
        last_rows = conn.execute(
            "SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color, "
            "u.avatar_ver AS author_avatar_ver FROM messages msg "
            "JOIN users u ON u.id = msg.user_id "
            "WHERE msg.id IN (SELECT MAX(m2.id) FROM messages m2 "
            "LEFT JOIN chat_hidden ch2 ON ch2.chat_id = m2.chat_id AND ch2.user_id = ? "
            f"WHERE m2.chat_id IN ({marks}) AND m2.id > COALESCE(ch2.hidden_up_to, 0) "
            "AND NOT EXISTS (SELECT 1 FROM message_hidden mh WHERE mh.message_id = m2.id AND mh.user_id = ?) "
            "GROUP BY m2.chat_id)", [me_id, *ids, me_id]).fetchall()
        last_by_chat = {r["chat_id"]: p for r, p in zip(last_rows, public_messages(conn, last_rows))}

        unread = {r["chat_id"]: r["c"] for r in conn.execute(
            "SELECT msg.chat_id AS chat_id, COUNT(*) AS c FROM messages msg "
            "JOIN chat_members cm ON cm.chat_id = msg.chat_id AND cm.user_id = ? "
            "LEFT JOIN chat_hidden ch ON ch.chat_id = msg.chat_id AND ch.user_id = ? "
            f"WHERE msg.chat_id IN ({marks}) AND msg.id > cm.last_read_id AND msg.user_id != ? "
            "AND msg.id > COALESCE(ch.hidden_up_to, 0) "
            "AND NOT EXISTS (SELECT 1 FROM message_hidden mh WHERE mh.message_id = msg.id AND mh.user_id = ?) "
            "GROUP BY msg.chat_id", [me_id, me_id, *ids, me_id, me_id]).fetchall()}

        photos = _avatar_ids()
        group_photos = _group_avatar_ids()
        chats = []
        for row in rows:
            cid = row["id"]
            mem = members.get(cid, [])
            if me_id not in [m["id"] for m in mem]:
                continue
            if cid in hidden_up_to and cid not in last_by_chat:
                continue  # чат удалён у меня, и с тех пор в нём никто не писал
            title = row["title"]
            if row["type"] == "direct":
                other = next((m for m in mem if m["id"] != me_id), None)
                title = other["display_name"] if other else "\u0417\u0430\u043c\u0435\u0442\u043a\u0438"
            chats.append({
                "id": cid,
                "type": row["type"],
                "title": title,
                "is_channel": bool(row["is_channel"]),
                "channel_about": row["channel_about"],
                "created_by": row["created_by"],
                "avatar": group_avatar_url(cid, row["avatar_ver"], cid in group_photos) if row["type"] == "group" else None,
                "members": [dict(user_public(m, photos), role=m["member_role"]) for m in mem],
                "my_role": next((m["member_role"] for m in mem if m["id"] == me_id), "member"),
                "pinned_message_id": row["pinned_message_id"] if "pinned_message_id" in row.keys() else None,
                "last_message": last_by_chat.get(cid),
                "unread": unread.get(cid, 0),
                "last_read_id": row["my_last_read"] or 0,
                "pinned": bool(row["my_pinned"]),
                "muted": bool(row["my_muted"]),
                "created_at": row["created_at"],
            })
    chats.sort(key=lambda c: (0 if c["pinned"] else 1,
                              -(c["last_message"]["created_at"] if c["last_message"]
                                else c["created_at"])))
    return chats


@app.post("/api/chats/direct/{other_id}")
async def open_direct(other_id: int, user=Depends(current_user)):
    if other_id == user["id"]:
        raise HTTPException(400, "Нельзя открыть чат с самим собой")
    key = f"{min(user['id'], other_id)}:{max(user['id'], other_id)}"
    now = int(time.time())
    with closing(db()) as conn, conn:
        other = conn.execute("SELECT * FROM users WHERE id = ?", (other_id,)).fetchone()
        if other is None:
            raise HTTPException(404, "Пользователь не найден")
        chat = conn.execute("SELECT * FROM chats WHERE direct_key = ?", (key,)).fetchone()
        if chat is None:
            cur = conn.execute(
                "INSERT INTO chats (type, direct_key, created_by, created_at) "
                "VALUES ('direct', ?, ?, ?)", (key, user["id"], now))
            chat_id = cur.lastrowid
            for uid in (user["id"], other_id):
                conn.execute(
                    "INSERT INTO chat_members (chat_id, user_id, role, joined_at) "
                    "VALUES (?,?,?,?)", (chat_id, uid, "member", now))
        else:
            chat_id = chat["id"]
        payload = chat_payload(conn, chat_id, user["id"])
    created = chat is None
    with closing(db()) as conn:
        for uid in (user["id"], other_id):
            await hub.send(uid, {"type": "chat_upsert",
                                 "chat": chat_payload(conn, chat_id, uid)})
    if created:
        push_soon([other_id], {"title": "\u041d\u043e\u0432\u044b\u0439 \u0447\u0430\u0442",
                                      "body": f"{user['display_name']} \u043d\u0430\u0447\u0430\u043b \u043f\u0435\u0440\u0435\u043f\u0438\u0441\u043a\u0443 \u0441 \u0442\u043e\u0431\u043e\u0439",
                                      "url": f"/?chat={chat_id}",
                                      "tag": f"chat-{chat_id}"})
    return payload


@app.post("/api/chats/group")
async def create_group(data: GroupIn, user=Depends(current_user)):
    now = int(time.time())
    title = data.title.strip()
    if not title:
        raise HTTPException(400, "\u0412\u0432\u0435\u0434\u0438 \u043d\u0430\u0437\u0432\u0430\u043d\u0438\u0435 \u0433\u0440\u0443\u043f\u043f\u044b")
    members = {user["id"]} | {int(m) for m in data.member_ids}
    if len(members) < 2:
        raise HTTPException(400, "\u041e\u0442\u043c\u0435\u0442\u044c \u0445\u043e\u0442\u044f \u0431\u044b \u043e\u0434\u043d\u043e\u0433\u043e \u0443\u0447\u0430\u0441\u0442\u043d\u0438\u043a\u0430")
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO chats (type, title, created_by, created_at) VALUES ('group', ?, ?, ?)",
            (title, user["id"], now))
        chat_id = cur.lastrowid
        for uid in members:
            if not conn.execute("SELECT 1 FROM users WHERE id = ?", (uid,)).fetchone():
                continue
            conn.execute(
                "INSERT OR IGNORE INTO chat_members (chat_id, user_id, role, joined_at) "
                "VALUES (?,?,?,?)",
                (chat_id, uid, "admin" if uid == user["id"] else "member", now))
    with closing(db()) as conn:
        for uid in members:
            single = chat_payload(conn, chat_id, uid)
            if single:
                await hub.send(uid, {"type": "chat_upsert", "chat": single})
        result = chat_payload(conn, chat_id, user["id"])
    push_soon(members, {"title": "\u0412\u0430\u0441 \u0434\u043e\u0431\u0430\u0432\u0438\u043b\u0438 \u0432 \u0433\u0440\u0443\u043f\u043f\u0443",
                               "body": f"\u00ab{title}\u00bb \u2014 \u0443\u0447\u0430\u0441\u0442\u043d\u0438\u043a\u043e\u0432: {len(members)}",
                               "url": f"/?chat={chat_id}",
                               "tag": f"chat-{chat_id}"},
                     exclude=user["id"])
    return result


@app.get("/api/chats/{chat_id}/messages")
def get_messages(chat_id: int, before: Optional[int] = None, around_id: Optional[int] = None,
                 limit: int = 60, user=Depends(current_user)):
    limit = max(1, min(limit, 200))
    with closing(db()) as conn:
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        hidden_up_to = chat_hidden_up_to(conn, chat_id, user["id"])
        sql = ("SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color, u.avatar_ver AS author_avatar_ver "
               "FROM messages msg JOIN users u ON u.id = msg.user_id WHERE msg.chat_id = ? AND msg.id > ? "
               "AND NOT EXISTS (SELECT 1 FROM message_hidden mh WHERE mh.message_id = msg.id AND mh.user_id = ?)")
        params: list = [chat_id, hidden_up_to, user["id"]]
        if around_id:
            sql += " AND msg.id < ?"
            params.append(around_id + max(1, min(limit, 200)) // 2 + 1)
        elif before:
            sql += " AND msg.id < ?"
            params.append(before)
        sql += " ORDER BY msg.id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        return public_messages(conn, list(reversed(rows)))


def _message_row(conn: sqlite3.Connection, msg_id: int) -> sqlite3.Row:
    return conn.execute(
        "SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color, "
        "u.avatar_ver AS author_avatar_ver "
        "FROM messages msg JOIN users u ON u.id = msg.user_id WHERE msg.id = ?",
        (msg_id,)).fetchone()


def _message_payload(conn: sqlite3.Connection, msg_id: int) -> dict:
    row = _message_row(conn, msg_id)
    return _decorate_message(conn, message_public(
        row, reply_public(conn, row["reply_to"]), media_public(conn, row["media_id"])))


def _message_preview(text: str, media: Optional[dict]) -> str:
    """Короткий текст для списка чатов и push-уведомления."""
    if text:
        return text
    if media and media.get("kind") == "file":
        return "Файл: " + (media.get("name") or "файл")
    return "Фото"


MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_.-]{2,32})")


def _mention_ids(conn: sqlite3.Connection, chat_id: int, text: Optional[str]) -> List[int]:
    """Кого из участников чата упомянули через @логин."""
    if not text:
        return []
    names = {m.group(1).casefold() for m in MENTION_RE.finditer(text)}
    if not names:
        return []
    rows = conn.execute(
        "SELECT u.id, u.username FROM chat_members m JOIN users u ON u.id = m.user_id "
        "WHERE m.chat_id = ?", (chat_id,)).fetchall()
    return [r["id"] for r in rows if r["username"].casefold() in names]


async def _announce_message(members: List[int], titles: dict, payload: dict,
                            user, preview: str) -> None:
    """Разослать новое сообщение в сокеты и push — один код на все виды отправки.

    Чат «без звука» push не шлёт, но упоминание @логин всё равно пробивается.
    """
    await hub.broadcast(members, {"type": "message", "message": payload})
    short = preview if len(preview) <= 120 else preview[:117] + "\u2026"
    chat_id = payload["chat_id"]
    with closing(db()) as conn:
        muted = {r["user_id"] for r in conn.execute(
            "SELECT user_id FROM chat_members WHERE chat_id = ? AND muted = 1", (chat_id,)).fetchall()}
        mentioned = set(_mention_ids(conn, chat_id, payload.get("text")))
    targets = [uid for uid in members
               if uid != user["id"] and (uid not in muted or uid in mentioned)]

    def push_body(uid: int) -> dict:
        title = titles.get(uid, "\u0421\u0438\u043d\u0434\u0438\u043a\u0430\u0442")
        if uid in mentioned:
            title = "Вас упомянули · " + title
        return {"title": title,
                "body": f"{user['display_name']}: {short}",
                "url": f"/?chat={chat_id}",
                "tag": f"chat-{chat_id}"}

    push_soon(targets, push_body, exclude=user["id"])


@app.post("/api/chats/{chat_id}/messages")
async def post_message(chat_id: int, data: MessageIn, user=Depends(current_user)):
    text = data.text.strip()
    blob = None
    mime = None
    if data.image:
        raw = data.image.strip()
        if raw.startswith("data:"):
            raw = raw.split(",", 1)[1] if "," in raw else ""
        try:
            blob = base64.b64decode(raw, validate=True)
        except Exception:
            raise HTTPException(400, "\u041a\u0430\u0440\u0442\u0438\u043d\u043a\u0430 \u043d\u0435 \u0440\u0430\u0441\u043f\u043e\u0437\u043d\u0430\u043d\u0430")
        if not blob:
            raise HTTPException(400, "\u041f\u0443\u0441\u0442\u0430\u044f \u043a\u0430\u0440\u0442\u0438\u043d\u043a\u0430")
        if len(blob) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "\u0424\u043e\u0442\u043e \u0431\u043e\u043b\u044c\u0448\u0435 3 \u041c\u0411")
        mime = _image_type(blob)
        if not mime:
            raise HTTPException(400, "\u041f\u043e\u0434\u043e\u0439\u0434\u0451\u0442 JPEG, PNG \u0438\u043b\u0438 WebP")
    if not text and not blob:
        raise HTTPException(400, "\u041f\u0443\u0441\u0442\u043e\u0435 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435")
    now = int(time.time())
    media_id = None
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT role FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u044d\u0442\u043e\u043c\u0443 \u0447\u0430\u0442\u0443")
        if _channel_write_forbidden(conn, chat_id, member["role"]):
            raise HTTPException(403, "В канале пишут только администраторы")
        client_id = (data.client_id or "").strip()[:64] or None
        if client_id:
            # \u042d\u0442\u043e \u043f\u043e\u0432\u0442\u043e\u0440 \u043e\u0442\u043f\u0440\u0430\u0432\u043a\u0438 (\u0441\u0435\u0442\u044c \u043e\u0431\u043e\u0440\u0432\u0430\u043b\u0430\u0441\u044c \u043f\u043e\u0441\u043b\u0435 \u0437\u0430\u043f\u0438\u0441\u0438): \u043e\u0442\u0434\u0430\u0451\u043c \u0443\u0436\u0435 \u0441\u043e\u0437\u0434\u0430\u043d\u043d\u043e\u0435, \u043d\u0435 \u0434\u0443\u0431\u043b\u0438\u0440\u0443\u0435\u043c.
            same = conn.execute(
                "SELECT id FROM messages WHERE chat_id = ? AND client_id = ? AND user_id = ?",
                (chat_id, client_id, user["id"])).fetchone()
            if same is not None:
                return _message_payload(conn, same["id"])
        if data.reply_to:
            target = conn.execute("SELECT id, chat_id FROM messages WHERE id = ?",
                                  (data.reply_to,)).fetchone()
            if target is None or target["chat_id"] != chat_id:
                raise HTTPException(400, "\u0421\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u0434\u043b\u044f \u043e\u0442\u0432\u0435\u0442\u0430 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u043e")
        if blob:
            media_id = secrets.token_hex(16)
            try:
                os.makedirs(MEDIA_DIR, exist_ok=True)
                with open(_media_path(media_id), "wb") as handle:
                    handle.write(blob)
            except OSError as exc:
                raise HTTPException(500, f"\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u0441\u043e\u0445\u0440\u0430\u043d\u0438\u0442\u044c \u0444\u043e\u0442\u043e: {exc}")
            conn.execute(
                "INSERT INTO media (id, chat_id, user_id, mime, width, height, size, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (media_id, chat_id, user["id"], mime, data.width, data.height, len(blob), now))
        try:
            cur = conn.execute(
                "INSERT INTO messages (chat_id, user_id, text, created_at, reply_to, media_id, client_id) "
                "VALUES (?,?,?,?,?,?,?)",
                (chat_id, user["id"], text, now, data.reply_to, media_id, client_id))
        except sqlite3.IntegrityError:
            # \u0414\u0432\u0435 \u043e\u0434\u0438\u043d\u0430\u043a\u043e\u0432\u044b\u0435 \u043e\u0442\u043f\u0440\u0430\u0432\u043a\u0438 \u043e\u0434\u043d\u043e\u0432\u0440\u0435\u043c\u0435\u043d\u043d\u043e: \u0432\u0442\u043e\u0440\u0443\u044e \u0443\u043f\u0435\u0440\u043b\u0430 \u0443\u043d\u0438\u043a\u0430\u043b\u044c\u043d\u043e\u0441\u0442\u044c (\u0447\u0430\u0442, client_id).
            conn.rollback()
            same = conn.execute(
                "SELECT id FROM messages WHERE chat_id = ? AND client_id = ? AND user_id = ?",
                (chat_id, client_id, user["id"])).fetchone() if client_id else None
            if same is None:
                raise HTTPException(409, "\u0421\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u0443\u0436\u0435 \u043e\u0442\u043f\u0440\u0430\u0432\u043b\u0435\u043d\u043e")
            return _message_payload(conn, same["id"])
        msg_id = cur.lastrowid
        payload = _message_payload(conn, msg_id)
        conn.execute("UPDATE chat_members SET last_read_id = ? WHERE chat_id = ? AND user_id = ?",
                     (msg_id, chat_id, user["id"]))
        members = chat_member_ids(conn, chat_id)
        titles = {uid: chat_title_for(conn, chat_id, uid) for uid in members}
    await _announce_message(members, titles, payload, user,
                            _message_preview(text, payload.get("media")))
    return payload


def _clean_file_name(name: str) -> str:
    """Имя файла от клиента: без путей, управляющих символов и лишних точек."""
    raw = (name or "").replace("\\", "/").split("/")[-1].strip()
    raw = "".join(ch for ch in raw if ch >= " " and ch not in '<>:"|?*')
    raw = raw[:120].strip(" .")
    return raw or "\u0444\u0430\u0439\u043b"


@app.post("/api/chats/{chat_id}/files")
async def upload_file(chat_id: int, request: Request, name: str = "", text: str = "",
                      reply_to: Optional[int] = None, client_id: str = "",
                      user=Depends(current_user)):
    """Прислать файл (документ, архив, видео…) — тело запроса и есть файл.

    Содержимое едет как есть, без base64: 20 МБ файла — это 20 МБ, а не 27 МБ
    JSON. Имя — в ?name=, подпись — в ?text=, ответ — как у обычного сообщения.
    Картинку, присланную «файлом», показываем картинкой.
    """
    text = (text or "").strip()[:4000]
    safe_name = _clean_file_name(name)
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_FILE_BYTES:
        raise HTTPException(413, f"\u0424\u0430\u0439\u043b \u0431\u043e\u043b\u044c\u0448\u0435 {MAX_FILE_BYTES // (1024 * 1024)} \u041c\u0411")
    blob = await request.body()
    if not blob:
        raise HTTPException(400, "\u041f\u0443\u0441\u0442\u043e\u0439 \u0444\u0430\u0439\u043b")
    if len(blob) > MAX_FILE_BYTES:
        raise HTTPException(413, f"\u0424\u0430\u0439\u043b \u0431\u043e\u043b\u044c\u0448\u0435 {MAX_FILE_BYTES // (1024 * 1024)} \u041c\u0411")
    mime = _image_type(blob) or "application/octet-stream"
    now = int(time.time())
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT role FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u044d\u0442\u043e\u043c\u0443 \u0447\u0430\u0442\u0443")
        if _channel_write_forbidden(conn, chat_id, member["role"]):
            raise HTTPException(403, "В канале пишут только администраторы")
        fcid = (client_id or "").strip()[:64] or None
        if fcid:
            same = conn.execute(
                "SELECT id FROM messages WHERE chat_id = ? AND client_id = ? AND user_id = ?",
                (chat_id, fcid, user["id"])).fetchone()
            if same is not None:
                return _message_payload(conn, same["id"])
        if reply_to:
            target = conn.execute("SELECT id, chat_id FROM messages WHERE id = ?",
                                  (reply_to,)).fetchone()
            if target is None or target["chat_id"] != chat_id:
                raise HTTPException(400, "\u0421\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u0434\u043b\u044f \u043e\u0442\u0432\u0435\u0442\u0430 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u043e")
        media_id = secrets.token_hex(16)
        try:
            os.makedirs(MEDIA_DIR, exist_ok=True)
            with open(_media_path(media_id), "wb") as handle:
                handle.write(blob)
        except OSError as exc:
            raise HTTPException(500, f"\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u0441\u043e\u0445\u0440\u0430\u043d\u0438\u0442\u044c \u0444\u0430\u0439\u043b: {exc}")
        conn.execute(
            "INSERT INTO media (id, chat_id, user_id, mime, width, height, size, created_at, name) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (media_id, chat_id, user["id"], mime, 0, 0, len(blob), now, safe_name))
        cur = conn.execute(
            "INSERT INTO messages (chat_id, user_id, text, created_at, reply_to, media_id, client_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (chat_id, user["id"], text, now, reply_to, media_id, fcid))
        msg_id = cur.lastrowid
        payload = _message_payload(conn, msg_id)
        conn.execute("UPDATE chat_members SET last_read_id = ? WHERE chat_id = ? AND user_id = ?",
                     (msg_id, chat_id, user["id"]))
        members = chat_member_ids(conn, chat_id)
        titles = {uid: chat_title_for(conn, chat_id, uid) for uid in members}
    await _announce_message(members, titles, payload, user,
                            _message_preview(text, payload.get("media")))
    return payload


class ForwardIn(BaseModel):
    message_id: int


@app.post("/api/chats/{chat_id}/forward")
async def forward_message(chat_id: int, data: ForwardIn, user=Depends(current_user)):
    """Переслать сообщение (текст и/или вложение) в другой чат.

    Вложение копируется в новый чат со своим id: доступ к фото/файлу по-прежнему
    только у участников того чата, куда его переслали (и исходного).
    """
    now = int(time.time())
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT role FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u044d\u0442\u043e\u043c\u0443 \u0447\u0430\u0442\u0443")
        if _channel_write_forbidden(conn, chat_id, member["role"]):
            raise HTTPException(403, "В канале пишут только администраторы")
        src = conn.execute(
            "SELECT msg.*, u.display_name AS author_name FROM messages msg "
            "JOIN users u ON u.id = msg.user_id WHERE msg.id = ?",
            (data.message_id,)).fetchone()
        if src is None:
            raise HTTPException(404, "\u0421\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u043e")
        # Удалённое у себя пересылать нельзя: для меня его уже нет.
        if conn.execute("SELECT 1 FROM message_hidden WHERE message_id = ? AND user_id = ?",
                         (data.message_id, user["id"])).fetchone():
            raise HTTPException(404, "Сообщение не найдено")
        source_member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (src["chat_id"], user["id"])).fetchone()
        if not source_member:
            raise HTTPException(403, "\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u0438\u0441\u0445\u043e\u0434\u043d\u043e\u043c\u0443 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u044e")
        media_id = None
        if src["media_id"]:
            m = conn.execute("SELECT * FROM media WHERE id = ?", (src["media_id"],)).fetchone()
            src_path = _media_path(src["media_id"])
            if m is not None and os.path.exists(src_path):
                media_id = secrets.token_hex(16)
                try:
                    os.makedirs(MEDIA_DIR, exist_ok=True)
                    shutil.copyfile(src_path, _media_path(media_id))
                except OSError as exc:
                    raise HTTPException(500, f"\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u043f\u0435\u0440\u0435\u0441\u043b\u0430\u0442\u044c \u0432\u043b\u043e\u0436\u0435\u043d\u0438\u0435: {exc}")
                conn.execute(
                    "INSERT INTO media (id, chat_id, user_id, mime, width, height, size, created_at, name) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (media_id, chat_id, user["id"], m["mime"], m["width"], m["height"],
                     m["size"], now, m["name"] if "name" in m.keys() else None))
        text = (src["text"] or "").strip()
        if not text and not media_id:
            raise HTTPException(400, "\u0412 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0438 \u043d\u0435\u0447\u0435\u0433\u043e \u043f\u0435\u0440\u0435\u0441\u044b\u043b\u0430\u0442\u044c")
        cur = conn.execute(
            "INSERT INTO messages (chat_id, user_id, text, created_at, reply_to, media_id, forward_from) "
            "VALUES (?,?,?,?,?,?,?)",
            (chat_id, user["id"], text, now, None, media_id, src["author_name"]))
        msg_id = cur.lastrowid
        payload = _message_payload(conn, msg_id)
        conn.execute("UPDATE chat_members SET last_read_id = ? WHERE chat_id = ? AND user_id = ?",
                     (msg_id, chat_id, user["id"]))
        members = chat_member_ids(conn, chat_id)
        titles = {uid: chat_title_for(conn, chat_id, uid) for uid in members}
    await _announce_message(members, titles, payload, user,
                            _message_preview(text, payload.get("media")))
    return payload


@app.put("/api/chats/{chat_id}/messages/{message_id}")
async def edit_message(chat_id: int, message_id: int, data: EditMessageIn,
                       user=Depends(current_user)):
    text = data.text.strip()
    if not text:
        raise HTTPException(400, "Сообщение не может быть пустым")
    with closing(db()) as conn, conn:
        member = conn.execute("SELECT 1 FROM chat_members WHERE chat_id=? AND user_id=?",
                              (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        msg = conn.execute("SELECT * FROM messages WHERE id=? AND chat_id=?",
                           (message_id, chat_id)).fetchone()
        if not msg:
            raise HTTPException(404, "Сообщение не найдено")
        if msg["user_id"] != user["id"]:
            raise HTTPException(403, "Редактировать можно только свои сообщения")
        if int(time.time()) - msg["created_at"] > 48 * 3600:
            raise HTTPException(400, "С момента отправки прошло больше 48 часов")
        conn.execute("UPDATE messages SET text=?, edited_at=? WHERE id=?",
                     (text, int(time.time()), message_id))
        payload = _message_payload(conn, message_id)
        members = chat_member_ids(conn, chat_id)
    await hub.broadcast(members, {"type": "message_updated", "message": payload})
    return payload


ALLOWED_REACTIONS = {"👍", "❤️", "😂", "😮", "😢", "🔥", "🎉", "🙏"}


@app.post("/api/chats/{chat_id}/messages/{message_id}/reactions")
async def toggle_reaction(chat_id: int, message_id: int, data: ReactionIn,
                          user=Depends(current_user)):
    emoji = data.emoji
    if emoji not in ALLOWED_REACTIONS:
        raise HTTPException(400, "Такая реакция не поддерживается")
    with closing(db()) as conn, conn:
        if not conn.execute("SELECT 1 FROM chat_members WHERE chat_id=? AND user_id=?",
                             (chat_id, user["id"])).fetchone():
            raise HTTPException(403, "Нет доступа к этому чату")
        if not conn.execute("SELECT 1 FROM messages WHERE id=? AND chat_id=?",
                            (message_id, chat_id)).fetchone():
            raise HTTPException(404, "Сообщение не найдено")
        existing = conn.execute("SELECT 1 FROM message_reactions WHERE message_id=? AND user_id=? AND emoji=?",
                                (message_id, user["id"], emoji)).fetchone()
        if existing:
            conn.execute("DELETE FROM message_reactions WHERE message_id=? AND user_id=? AND emoji=?",
                         (message_id, user["id"], emoji))
        else:
            conn.execute("INSERT INTO message_reactions(message_id,user_id,emoji,created_at) VALUES(?,?,?,?)",
                         (message_id, user["id"], emoji, int(time.time())))
        payload = _message_payload(conn, message_id)
        members = chat_member_ids(conn, chat_id)
    await hub.broadcast(members, {"type": "reactions_updated", "message": payload})
    return payload["reactions"]


@app.post("/api/chats/{chat_id}/messages/{message_id}/pin")
async def toggle_pin(chat_id: int, message_id: int, user=Depends(current_user)):
    with closing(db()) as conn, conn:
        membership = conn.execute("SELECT role FROM chat_members WHERE chat_id=? AND user_id=?",
                                  (chat_id, user["id"])).fetchone()
        if not membership:
            raise HTTPException(403, "Нет доступа к этому чату")
        chat = conn.execute("SELECT * FROM chats WHERE id=?", (chat_id,)).fetchone()
        msg = conn.execute("SELECT id FROM messages WHERE id=? AND chat_id=?", (message_id, chat_id)).fetchone()
        if not msg or not chat:
            raise HTTPException(404, "Сообщение не найдено")
        if chat["type"] == "group" and user["id"] != chat["created_by"] and membership["role"] != "admin":
            raise HTTPException(403, "Закреплять сообщения могут администраторы группы")
        current = conn.execute("SELECT message_id FROM pinned_messages WHERE chat_id=?", (chat_id,)).fetchone()
        if current and current["message_id"] == message_id:
            conn.execute("DELETE FROM pinned_messages WHERE chat_id=?", (chat_id,))
            pinned = False
        else:
            conn.execute("INSERT INTO pinned_messages(chat_id,message_id,pinned_by,pinned_at) VALUES(?,?,?,?) "
                         "ON CONFLICT(chat_id) DO UPDATE SET message_id=excluded.message_id, "
                         "pinned_by=excluded.pinned_by, pinned_at=excluded.pinned_at",
                         (chat_id, message_id, user["id"], int(time.time())))
            pinned = True
        members = chat_member_ids(conn, chat_id)
    await hub.broadcast(members, {"type": "pin_updated", "chat_id": chat_id,
                                  "message_id": message_id if pinned else None})
    return {"ok": True, "pinned": pinned, "message_id": message_id if pinned else None}


@app.get("/api/chats/{chat_id}/messages/search")
def search_messages(chat_id: int, q: str = Query(..., min_length=1, max_length=120),
                    limit: int = 50, user=Depends(current_user)):
    words = [w for w in _fold(q.strip()).split() if w]
    if not words:
        return []
    with closing(db()) as conn:
        if not conn.execute("SELECT 1 FROM chat_members WHERE chat_id=? AND user_id=?",
                             (chat_id, user["id"])).fetchone():
            raise HTTPException(403, "Нет доступа к этому чату")
        rows = conn.execute("SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color, "
                            "u.avatar_ver AS author_avatar_ver FROM messages msg JOIN users u ON u.id=msg.user_id "
                            "WHERE msg.chat_id=? ORDER BY msg.id DESC LIMIT 5000", (chat_id,)).fetchall()
        hidden = {r["message_id"] for r in conn.execute(
            "SELECT message_id FROM message_hidden WHERE user_id=?", (user["id"],)).fetchall()}
        hidden_up_to = chat_hidden_up_to(conn, chat_id, user["id"])
        found = [r for r in rows if r["id"] not in hidden and r["id"] > hidden_up_to
                 and all(w in _fold(r["text"] or "") for w in words)]
        found = found[:max(1, min(int(limit), 100))]
        out = public_messages(conn, found)
    return [{"id": m["id"], "created_at": m["created_at"], "author_name": m["author_name"],
             "text": m["text"][:220], "message": m} for m in out]


LINK_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


@app.get("/api/messages/search")
def search_all_messages(q: str = Query("", max_length=120), kind: str = "all",
                        limit: int = 50, user=Depends(current_user)):
    """Поиск по всей переписке: личные чаты, группы и каналы, где я состою.

    kind: all — всё, photo — фото, file — файлы, link — сообщения со ссылками.
    Своё удалённое (message_hidden) и скрытая часть чатов (chat_hidden) в выдачу не попадают;
    чужие чаты — тоже: выбираем только сообщения чатов, где я участник.
    Регистр и «ё»/«е» не важны — как в поиске по одному чату.
    """
    if kind not in ("all", "photo", "file", "link"):
        kind = "all"
    words = [w for w in _fold(q.strip()).split() if w]
    limit = max(1, min(int(limit), 100))
    if not words and kind == "all":
        return []  # пустой запрос не вываливает всю переписку
    me_id = user["id"]
    found: List[dict] = []
    with closing(db()) as conn:
        hidden = {r["message_id"] for r in conn.execute(
            "SELECT message_id FROM message_hidden WHERE user_id = ?", (me_id,)).fetchall()}
        hidden_chats = {r["chat_id"]: r["hidden_up_to"] for r in conn.execute(
            "SELECT chat_id, hidden_up_to FROM chat_hidden WHERE user_id = ?", (me_id,)).fetchall()}
        cursor = conn.execute(
            "SELECT msg.id, msg.chat_id, msg.user_id, msg.text, msg.created_at, "
            "u.display_name AS author_name, u.avatar_color AS author_color, "
            "c.type AS chat_type, c.is_channel AS chat_is_channel, "
            "md.mime AS media_mime, md.name AS media_name "
            "FROM messages msg JOIN users u ON u.id = msg.user_id "
            "JOIN chats c ON c.id = msg.chat_id "
            "JOIN chat_members cm ON cm.chat_id = msg.chat_id AND cm.user_id = ? "
            "LEFT JOIN media md ON md.id = msg.media_id "
            "ORDER BY msg.id DESC", (me_id,))
        for r in cursor:
            if r["id"] in hidden or r["id"] <= hidden_chats.get(r["chat_id"], 0):
                continue
            text = r["text"] or ""
            mime = r["media_mime"] or ""
            media_kind = "image" if mime.startswith("image/") else ("file" if mime else None)
            if kind == "photo" and media_kind != "image":
                continue
            if kind == "file" and media_kind != "file":
                continue
            if kind == "link" and not LINK_RE.search(text):
                continue
            if words and not all(w in _fold(text) for w in words):
                continue
            found.append({
                "id": r["id"], "chat_id": r["chat_id"],
                "chat_title": chat_title_for(conn, r["chat_id"], me_id),
                "chat_type": r["chat_type"], "is_channel": bool(r["chat_is_channel"]),
                "user_id": r["user_id"], "author_name": r["author_name"],
                "author_color": r["author_color"], "created_at": r["created_at"],
                "text": text[:220], "media_kind": media_kind, "media_name": r["media_name"],
            })
            if len(found) >= limit:
                break
    return found


@app.post("/api/chats/{chat_id}/read")
async def mark_read(chat_id: int, data: ReadIn, user=Depends(current_user)):
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT last_read_id FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        if data.last_read_id > member["last_read_id"]:
            conn.execute(
                "UPDATE chat_members SET last_read_id = ? WHERE chat_id = ? AND user_id = ?",
                (data.last_read_id, chat_id, user["id"]))
        members = chat_member_ids(conn, chat_id)
    await hub.broadcast(members, {"type": "read", "chat_id": chat_id,
                                  "user_id": user["id"], "last_read_id": data.last_read_id})
    return {"ok": True}


# ---------------------------------------------------------------- удаление сообщений и чатов

@app.delete("/api/chats/{chat_id}/messages/{message_id}")
async def delete_message(chat_id: int, message_id: int, scope: str = "me",
                         user=Depends(current_user)):
    """Удалить сообщение. scope=me — только у себя, scope=all — у всех («у собеседника»).

    У себя может любой участник чата. У всех — автор сообщения, а в группе ещё и её создатель.
    Удалённое у всех стирается из базы вместе с вложением; удалённое у себя просто перестаёт
    мне показываться — у остальных остаётся.
    """
    if scope not in ("me", "all"):
        raise HTTPException(400, "scope: me или all")
    me_id = user["id"]
    now = int(time.time())
    media_id = None
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, me_id)).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        msg = conn.execute("SELECT * FROM messages WHERE id = ? AND chat_id = ?",
                           (message_id, chat_id)).fetchone()
        if msg is None:
            raise HTTPException(404, "Сообщение не найдено")
        chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        members = chat_member_ids(conn, chat_id)
        if scope == "me":
            conn.execute(
                "INSERT OR IGNORE INTO message_hidden (message_id, user_id, hidden_at) VALUES (?,?,?)",
                (message_id, me_id, now))
        else:
            can_all = msg["user_id"] == me_id or (
                chat is not None and chat["type"] == "group" and chat["created_by"] == me_id)
            if not can_all:
                raise HTTPException(403, "Удалить у всех может автор, а в группе — ещё и её создатель")
            media_id = msg["media_id"]
            conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
            conn.execute("UPDATE messages SET reply_to = NULL WHERE reply_to = ?", (message_id,))
            if media_id:
                conn.execute("DELETE FROM media WHERE id = ?", (media_id,))
    if scope == "all":
        _remove_media_file(media_id)
        await hub.broadcast(members, {"type": "message_deleted", "chat_id": chat_id,
                                      "message_id": message_id, "scope": "all"})
    else:
        await hub.send(me_id, {"type": "message_deleted", "chat_id": chat_id,
                               "message_id": message_id, "scope": "me"})
    return {"ok": True, "chat_id": chat_id, "message_id": message_id, "scope": scope}


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: int, scope: str = "me", user=Depends(current_user)):
    """Удалить чат. scope=me — только у себя: история скрывается, и чат вернётся,
    когда в нём появится новое сообщение. scope=all — у всех участников: переписка и
    вложения стираются совсем. У всех в личном чате может любой из двоих, в группе — только
    её создатель.
    """
    if scope not in ("me", "all"):
        raise HTTPException(400, "scope: me или all")
    me_id = user["id"]
    now = int(time.time())
    media_ids: List[str] = []
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, me_id)).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if chat is None:
            raise HTTPException(404, "Чат не найден")
        members = chat_member_ids(conn, chat_id)
        if scope == "me":
            last_id = conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM messages WHERE chat_id = ?",
                                   (chat_id,)).fetchone()["m"]
            conn.execute(
                "INSERT OR REPLACE INTO chat_hidden (chat_id, user_id, hidden_up_to, hidden_at) "
                "VALUES (?,?,?,?)", (chat_id, me_id, last_id, now))
            conn.execute(
                "UPDATE chat_members SET last_read_id = MAX(last_read_id, ?) "
                "WHERE chat_id = ? AND user_id = ?", (last_id, chat_id, me_id))
        else:
            if chat["type"] != "direct" and chat["created_by"] != me_id:
                raise HTTPException(403, "Удалить группу у всех может только её создатель")
            media_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM media WHERE chat_id = ?", (chat_id,)).fetchall()]
            conn.execute("DELETE FROM message_hidden WHERE message_id IN "
                         "(SELECT id FROM messages WHERE chat_id = ?)", (chat_id,))
            conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
            conn.execute("DELETE FROM media WHERE chat_id = ?", (chat_id,))
            conn.execute("DELETE FROM chat_hidden WHERE chat_id = ?", (chat_id,))
            conn.execute("DELETE FROM chat_members WHERE chat_id = ?", (chat_id,))
            conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
    if scope == "me":
        await hub.send(me_id, {"type": "chat_deleted", "chat_id": chat_id, "scope": "me"})
    else:
        for mid in media_ids:
            _remove_media_file(mid)
        await hub.broadcast(members, {"type": "chat_deleted", "chat_id": chat_id, "scope": "all"})
    return {"ok": True, "chat_id": chat_id, "scope": scope}


@app.post("/api/chats/{chat_id}/leave")
async def leave_chat(chat_id: int, user=Depends(current_user)):
    """Покинуть чат.

    Группа — выйти из участников: чат пропадает у меня, остальные остаются в нём и получают
    обновлённый состав (chat_upsert). Если ушёл последний участник, группа удаляется целиком
    вместе с перепиской и вложениями.
    Личный чат — то же, что «удалить у себя»: чат скрывается, переписка у собеседника остаётся,
    и чат вернётся, если собеседник напишет снова.
    """
    me_id = user["id"]
    now = int(time.time())
    media_ids: List[str] = []
    packets: List[tuple] = []
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, me_id)).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if chat is None:
            raise HTTPException(404, "Чат не найден")
        if chat["type"] == "direct":
            last_id = conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM messages WHERE chat_id = ?",
                                   (chat_id,)).fetchone()["m"]
            conn.execute(
                "INSERT OR REPLACE INTO chat_hidden (chat_id, user_id, hidden_up_to, hidden_at) "
                "VALUES (?,?,?,?)", (chat_id, me_id, last_id, now))
            conn.execute(
                "UPDATE chat_members SET last_read_id = MAX(last_read_id, ?) "
                "WHERE chat_id = ? AND user_id = ?", (last_id, chat_id, me_id))
            members = []
        else:
            conn.execute("DELETE FROM chat_members WHERE chat_id = ? AND user_id = ?",
                         (chat_id, me_id))
            conn.execute("DELETE FROM chat_hidden WHERE chat_id = ? AND user_id = ?",
                         (chat_id, me_id))
            conn.execute(
                "DELETE FROM message_hidden WHERE user_id = ? AND message_id IN "
                "(SELECT id FROM messages WHERE chat_id = ?)", (me_id, chat_id))
            members = chat_member_ids(conn, chat_id)
            if members:
                packets = [(uid, chat_payload(conn, chat_id, uid)) for uid in members]
            else:
                # Ушёл последний участник — группы больше нет: стираем переписку и вложения.
                media_ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM media WHERE chat_id = ?", (chat_id,)).fetchall()]
                conn.execute("DELETE FROM message_hidden WHERE message_id IN "
                             "(SELECT id FROM messages WHERE chat_id = ?)", (chat_id,))
                conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
                conn.execute("DELETE FROM media WHERE chat_id = ?", (chat_id,))
                conn.execute("DELETE FROM chat_hidden WHERE chat_id = ?", (chat_id,))
                conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
    for mid in media_ids:
        _remove_media_file(mid)
    for uid, single in packets:
        if single:
            await hub.send(uid, {"type": "chat_upsert", "chat": single})
    await hub.send(me_id, {"type": "chat_deleted", "chat_id": chat_id, "scope": "me"})
    return {"ok": True, "chat_id": chat_id, "type": chat["type"],
            "members_left": len(members), "gone": not members}



# ---------------------------------------------------------------- push: api

@app.get("/api/push/key")
def push_key(user=Depends(current_user)):
    with closing(db()) as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM push_subs WHERE user_id = ?",
                             (user["id"],)).fetchone()["c"]
    return {"enabled": bool(PUSH_LIB and VAPID_PUBLIC),
            "public_key": VAPID_PUBLIC or "",
            "subscriptions": count}


@app.post("/api/push/subscribe")
def push_subscribe(data: PushSubIn, user=Depends(current_user)):
    sub = data.subscription or {}
    endpoint = str(sub.get("endpoint") or "")[:2000]
    keys = sub.get("keys") or {}
    p256dh = str(keys.get("p256dh") or "")[:400]
    auth = str(keys.get("auth") or "")[:400]
    if not endpoint.startswith("http") or not p256dh or not auth:
        raise HTTPException(400, "\u041f\u043b\u043e\u0445\u0430\u044f \u043f\u043e\u0434\u043f\u0438\u0441\u043a\u0430")
    now = int(time.time())
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO push_subs (user_id, endpoint, p256dh, auth, created_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET "
            "user_id = excluded.user_id, p256dh = excluded.p256dh, auth = excluded.auth",
            (user["id"], endpoint, p256dh, auth, now))
    return {"ok": True}


@app.post("/api/push/unsubscribe")
def push_unsubscribe(data: PushSubIn, user=Depends(current_user)):
    endpoint = str((data.subscription or {}).get("endpoint") or "")[:2000]
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM push_subs WHERE endpoint = ? AND user_id = ?",
                     (endpoint, user["id"]))
    return {"ok": True}


@app.post("/api/fcm/register")
def fcm_register(data: FcmTokenIn, user=Depends(current_user)):
    """Телефон присылает свой токен FCM после входа. Один токен — одно устройство."""
    now = int(time.time())
    token = data.token.strip()
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO fcm_tokens (user_id, token, platform, created_at, updated_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(token) DO UPDATE SET "
            "user_id = excluded.user_id, platform = excluded.platform, "
            "updated_at = excluded.updated_at",
            (user["id"], token, data.platform[:24], now, now))
    return {"ok": True}


@app.post("/api/fcm/unregister")
def fcm_unregister(data: FcmTokenIn, user=Depends(current_user)):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM fcm_tokens WHERE token = ? AND user_id = ?",
                     (data.token.strip(), user["id"]))
    return {"ok": True}


@app.get("/api/fcm/status")
def fcm_status(user=Depends(current_user)):
    with closing(db()) as conn:
        mine = conn.execute("SELECT COUNT(*) AS c FROM fcm_tokens WHERE user_id = ?",
                            (user["id"],)).fetchone()["c"]
        total = conn.execute("SELECT COUNT(*) AS c FROM fcm_tokens").fetchone()["c"]
    return {"enabled": bool(FCM_SA), "project": FCM_PROJECT or "",
            "my_devices": mine, "all_devices": total}


@app.post("/api/fcm/test")
async def fcm_test(user=Depends(current_user)):
    """Проверка телефонного канала. Шлёт напрямую в FCM, даже если человек
    сейчас в сети в браузере: иначе из открытой вкладки её не выполнить."""
    with closing(db()) as conn:
        rows = conn.execute("SELECT token FROM fcm_tokens WHERE user_id = ?",
                            (user["id"],)).fetchall()
    if not rows:
        return {"ok": False, "sent": 0, "enabled": bool(FCM_SA), "my_devices": 0,
                "reason": "Телефон ещё не зарегистрирован — откройте приложение и войдите"}
    if not FCM_SA:
        return {"ok": False, "sent": 0, "enabled": False, "my_devices": len(rows),
                "reason": "Ключ Firebase не загружен на сервер"}
    sent, problems, dead = 0, [], []
    for row in rows:
        status, detail = await asyncio.to_thread(
            _fcm_send_one, row["token"], "Синдикат",
            "Проверка закрытого приложения. Уведомления работают.",
            "/", "test-fcm")
        if status == "ok":
            sent += 1
        elif status == "gone":
            dead.append(row["token"])
            problems.append(detail)
        else:
            problems.append(detail)
    if dead:
        with closing(db()) as conn, conn:
            conn.executemany("DELETE FROM fcm_tokens WHERE token = ?", [(d,) for d in dead])
    out = {"ok": sent > 0, "sent": sent, "enabled": True,
           "my_devices": len(rows) - len(dead)}
    if problems:
        out["reason"] = problems[0]
    return out


@app.post("/api/push/test")
async def push_test(user=Depends(current_user)):
    sent = await push_users([user["id"]], {
        "title": "\u0421\u0438\u043d\u0434\u0438\u043a\u0430\u0442",
        "body": "\u0421\u0432\u044f\u0437\u044c \u0435\u0441\u0442\u044c. \u0423\u0432\u0435\u0434\u043e\u043c\u043b\u0435\u043d\u0438\u044f \u0440\u0430\u0431\u043e\u0442\u0430\u044e\u0442.",
        "url": "/", "tag": "test"})
    return {"ok": True, "sent": sent, "enabled": bool(PUSH_LIB and VAPID_PUBLIC)}


@app.post("/api/chats/{chat_id}/avatar")
async def set_group_avatar(chat_id: int, data: AvatarIn, user=Depends(current_user)):
    raw = data.image.strip()
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[1] if "," in raw else ""
    try:
        blob = base64.b64decode(raw, validate=True)
    except Exception:
        raise HTTPException(400, "Картинка не распознана")
    if not blob:
        raise HTTPException(400, "Пустая картинка")
    if len(blob) > 600 * 1024:
        raise HTTPException(413, "Картинка больше 600 КБ")
    if not _image_type(blob):
        raise HTTPException(400, "Подойдёт JPEG, PNG или WebP")
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT c.type, m.role FROM chats c JOIN chat_members m "
                           "ON m.chat_id=c.id WHERE c.id=? AND m.user_id=?",
                           (chat_id, user["id"])).fetchone()
        if not row:
            raise HTTPException(403, "Нет доступа к этому чату")
        if row["type"] != "group":
            raise HTTPException(400, "Это не группа")
        chat = conn.execute("SELECT created_by FROM chats WHERE id=?", (chat_id,)).fetchone()
        if user["id"] != chat["created_by"] and row["role"] != "admin":
            raise HTTPException(403, "Менять аватар группы могут только администраторы")
        try:
            os.makedirs(AVATAR_DIR, exist_ok=True)
            path = _group_avatar_path(chat_id)
            tmp = path + ".tmp"
            with open(tmp, "wb") as handle:
                handle.write(blob)
            os.replace(tmp, path)
        except OSError as exc:
            raise HTTPException(500, f"Не удалось сохранить аватар группы: {exc}")
        conn.execute("UPDATE chats SET avatar_ver=avatar_ver+1 WHERE id=?", (chat_id,))
        members = chat_member_ids(conn, chat_id)
        packets = [(uid, chat_payload(conn, chat_id, uid)) for uid in members]
    for uid, packet in packets:
        if packet:
            await hub.send(uid, {"type": "chat_upsert", "chat": packet})
    return {"ok": True, "avatar": packets[0][1]["avatar"] if packets and packets[0][1] else None}


@app.delete("/api/chats/{chat_id}/avatar")
async def clear_group_avatar(chat_id: int, user=Depends(current_user)):
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT c.type, c.created_by, m.role FROM chats c JOIN chat_members m "
                           "ON m.chat_id=c.id WHERE c.id=? AND m.user_id=?",
                           (chat_id, user["id"])).fetchone()
        if not row:
            raise HTTPException(403, "Нет доступа к этому чату")
        if row["type"] != "group":
            raise HTTPException(400, "Это не группа")
        if user["id"] != row["created_by"] and row["role"] != "admin":
            raise HTTPException(403, "Менять аватар группы могут только администраторы")
        path = _group_avatar_path(chat_id)
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError as exc:
                raise HTTPException(500, f"Не удалось удалить аватар группы: {exc}")
        conn.execute("UPDATE chats SET avatar_ver=avatar_ver+1 WHERE id=?", (chat_id,))
        members = chat_member_ids(conn, chat_id)
        packets = [(uid, chat_payload(conn, chat_id, uid)) for uid in members]
    for uid, packet in packets:
        if packet:
            await hub.send(uid, {"type": "chat_upsert", "chat": packet})
    return {"ok": True, "avatar": None}


@app.put("/api/chats/{chat_id}/settings")
async def set_chat_settings(chat_id: int, data: ChatSettingsIn, user=Depends(current_user)):
    """Личные настройки чата: закреплён ли он у меня и приходят ли push."""
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT pinned, muted FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        pinned = member["pinned"] if data.pinned is None else (1 if data.pinned else 0)
        muted = member["muted"] if data.muted is None else (1 if data.muted else 0)
        conn.execute("UPDATE chat_members SET pinned = ?, muted = ? WHERE chat_id = ? AND user_id = ?",
                     (pinned, muted, chat_id, user["id"]))
        packet = chat_payload(conn, chat_id, user["id"])
    if packet:
        await hub.send(user["id"], {"type": "chat_upsert", "chat": packet})
    return packet or {"ok": True}


def _invite_admin_check(conn: sqlite3.Connection, chat_id: int, user_id: int) -> None:
    """Ссылкой-приглашением управляют создатель и администраторы группы."""
    row = conn.execute("SELECT c.type, c.created_by, m.role FROM chats c JOIN chat_members m "
                       "ON m.chat_id = c.id WHERE c.id = ? AND m.user_id = ?",
                       (chat_id, user_id)).fetchone()
    if not row:
        raise HTTPException(403, "Нет доступа к этому чату")
    if row["type"] != "group":
        raise HTTPException(400, "Приглашения есть только у групп")
    if user_id != row["created_by"] and row["role"] != "admin":
        raise HTTPException(403, "Приглашать по ссылке могут только администраторы")


@app.get("/api/chats/{chat_id}/invite")
def get_group_invite(chat_id: int, user=Depends(current_user)):
    with closing(db()) as conn:
        _invite_admin_check(conn, chat_id, user["id"])
        inv = conn.execute("SELECT code FROM group_invites WHERE chat_id = ? ORDER BY created_at LIMIT 1",
                           (chat_id,)).fetchone()
    return {"code": inv["code"] if inv else None}


@app.post("/api/chats/{chat_id}/invite")
async def create_group_invite(chat_id: int, user=Depends(current_user)):
    """Одна ссылка на группу: повторный запрос возвращает ту же, пока не отозвана."""
    with closing(db()) as conn, conn:
        _invite_admin_check(conn, chat_id, user["id"])
        inv = conn.execute("SELECT code FROM group_invites WHERE chat_id = ? ORDER BY created_at LIMIT 1",
                           (chat_id,)).fetchone()
        if inv:
            code = inv["code"]
        else:
            code = secrets.token_urlsafe(12)
            conn.execute("INSERT INTO group_invites (code, chat_id, created_by, created_at) VALUES (?,?,?,?)",
                         (code, chat_id, user["id"], int(time.time())))
    return {"code": code, "invite": f"/?invite={code}"}


@app.delete("/api/chats/{chat_id}/invite")
def revoke_group_invite(chat_id: int, user=Depends(current_user)):
    with closing(db()) as conn, conn:
        _invite_admin_check(conn, chat_id, user["id"])
        conn.execute("DELETE FROM group_invites WHERE chat_id = ?", (chat_id,))
    return {"ok": True}


def _invite_row(conn: sqlite3.Connection, code: str):
    return conn.execute(
        "SELECT i.chat_id, c.title, c.type, c.created_by, c.avatar_ver "
        "FROM group_invites i JOIN chats c ON c.id = i.chat_id "
        "WHERE i.code = ? AND c.type = 'group'", (code,)).fetchone()


@app.get("/api/invites/{code}")
def peek_group_invite(code: str, user=Depends(current_user)):
    """Что за группа за ссылкой — показать до вступления."""
    with closing(db()) as conn:
        row = _invite_row(conn, code)
        if not row:
            raise HTTPException(404, "Приглашение недействительно или отозвано")
        count = conn.execute("SELECT COUNT(*) AS c FROM chat_members WHERE chat_id = ?",
                             (row["chat_id"],)).fetchone()["c"]
        already = conn.execute("SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
                               (row["chat_id"], user["id"])).fetchone()
    return {"chat_id": row["chat_id"], "title": row["title"] or "Группа", "members": count,
            "avatar": group_avatar_url(row["chat_id"], row["avatar_ver"],
                                       os.path.exists(_group_avatar_path(row["chat_id"]))),
            "already_member": bool(already)}


@app.post("/api/invites/{code}")
async def join_group_by_invite(code: str, user=Depends(current_user)):
    now = int(time.time())
    with closing(db()) as conn, conn:
        row = _invite_row(conn, code)
        if not row:
            raise HTTPException(404, "Приглашение недействительно или отозвано")
        chat_id = row["chat_id"]
        already = conn.execute("SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
                               (chat_id, user["id"])).fetchone()
        if not already:
            conn.execute("INSERT INTO chat_members (chat_id, user_id, role, joined_at) VALUES (?,?,?,?)",
                         (chat_id, user["id"], "member", now))
            # Если чат был скрыт «у себя» — по ссылке он снова появляется в списке.
            conn.execute("DELETE FROM chat_hidden WHERE chat_id = ? AND user_id = ?", (chat_id, user["id"]))
        conn.execute(
            "UPDATE chat_members SET last_read_id = MAX(last_read_id, "
            "(SELECT COALESCE(MAX(id), 0) FROM messages WHERE chat_id = ?)) "
            "WHERE chat_id = ? AND user_id = ?", (chat_id, chat_id, user["id"]))
        members = chat_member_ids(conn, chat_id)
        packets = [(uid, chat_payload(conn, chat_id, uid)) for uid in members]
        muted = {r["user_id"] for r in conn.execute(
            "SELECT user_id FROM chat_members WHERE chat_id = ? AND muted = 1", (chat_id,)).fetchall()}
        title = row["title"] or "Группа"
    for uid, packet in packets:
        if packet:
            await hub.send(uid, {"type": "chat_upsert", "chat": packet})
    if not already:
        targets = [uid for uid in members if uid != user["id"] and uid not in muted]
        if targets:
            push_soon(targets, {"title": "Новый участник",
                                "body": f"{user['display_name']} вступил в группу «{title}»",
                                "url": f"/?chat={chat_id}", "tag": f"chat-{chat_id}"})
    chat = next((packet for uid, packet in packets if uid == user["id"] and packet), None)
    return {"joined": not already, "chat": chat}


@app.put("/api/chats/{chat_id}")
async def rename_group(chat_id: int, data: GroupTitleIn, user=Depends(current_user)):
    title = data.title.strip()
    if not title:
        raise HTTPException(400, "Название не может быть пустым")
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT c.type,c.created_by,m.role FROM chats c JOIN chat_members m "
                           "ON m.chat_id=c.id WHERE c.id=? AND m.user_id=?", (chat_id,user["id"])).fetchone()
        if not row: raise HTTPException(403, "Нет доступа к этому чату")
        if row["type"] != "group": raise HTTPException(400, "Это не группа")
        if user["id"] != row["created_by"] and row["role"] != "admin":
            raise HTTPException(403, "Переименовывать группу может администратор")
        conn.execute("UPDATE chats SET title=? WHERE id=?", (title,chat_id))
        members=chat_member_ids(conn,chat_id)
        packets=[(uid,chat_payload(conn,chat_id,uid)) for uid in members]
    for uid,packet in packets:
        if packet: await hub.send(uid,{"type":"chat_upsert","chat":packet})
    return {"ok":True,"title":title}


@app.put("/api/chats/{chat_id}/members/{member_id}")
async def set_member_role(chat_id: int, member_id: int, data: MemberRoleIn, user=Depends(current_user)):
    with closing(db()) as conn, conn:
        row=conn.execute("SELECT c.type,c.created_by,m.role FROM chats c JOIN chat_members m "
                         "ON m.chat_id=c.id WHERE c.id=? AND m.user_id=?",(chat_id,user["id"])).fetchone()
        target=conn.execute("SELECT role FROM chat_members WHERE chat_id=? AND user_id=?",(chat_id,member_id)).fetchone()
        if not row or not target: raise HTTPException(404,"Участник не найден")
        if row["type"] != "group": raise HTTPException(400,"Это не группа")
        if user["id"] != row["created_by"]: raise HTTPException(403,"Назначать администраторов может создатель группы")
        if member_id == row["created_by"] and data.role != "admin":
            raise HTTPException(400,"Создатель должен оставаться администратором")
        conn.execute("UPDATE chat_members SET role=? WHERE chat_id=? AND user_id=?",(data.role,chat_id,member_id))
        members=chat_member_ids(conn,chat_id)
        packets=[(uid,chat_payload(conn,chat_id,uid)) for uid in members]
    for uid,packet in packets:
        if packet: await hub.send(uid,{"type":"chat_upsert","chat":packet})
    return {"ok":True,"role":data.role}


@app.delete("/api/chats/{chat_id}/members/{member_id}")
async def remove_group_member(chat_id: int, member_id: int, user=Depends(current_user)):
    with closing(db()) as conn, conn:
        row=conn.execute("SELECT c.type,c.created_by,m.role FROM chats c JOIN chat_members m "
                         "ON m.chat_id=c.id WHERE c.id=? AND m.user_id=?",(chat_id,user["id"])).fetchone()
        target=conn.execute("SELECT role FROM chat_members WHERE chat_id=? AND user_id=?",(chat_id,member_id)).fetchone()
        if not row or not target: raise HTTPException(404,"Участник не найден")
        if row["type"] != "group": raise HTTPException(400,"Это не группа")
        if user["id"] != member_id and user["id"] != row["created_by"] and row["role"] != "admin":
            raise HTTPException(403,"Удалять участников может администратор")
        if member_id == row["created_by"]: raise HTTPException(400,"Создателя группы нельзя удалить")
        conn.execute("DELETE FROM chat_members WHERE chat_id=? AND user_id=?",(chat_id,member_id))
        conn.execute("DELETE FROM message_hidden WHERE user_id=? AND message_id IN (SELECT id FROM messages WHERE chat_id=?)",
                     (member_id,chat_id))
        members=chat_member_ids(conn,chat_id)
        packets=[(uid,chat_payload(conn,chat_id,uid)) for uid in members]
    await hub.send(member_id,{"type":"chat_removed","chat_id":chat_id})
    for uid,packet in packets:
        if packet: await hub.send(uid,{"type":"chat_upsert","chat":packet})
    return {"ok":True}


@app.post("/api/chats/{chat_id}/members")
async def add_member(chat_id: int, data: MemberIn, user=Depends(current_user)):
    now = int(time.time())
    with closing(db()) as conn, conn:
        mine = conn.execute("SELECT m.role, c.created_by, c.type FROM chat_members m JOIN chats c "
                            "ON c.id=m.chat_id WHERE m.chat_id=? AND m.user_id=?",
                            (chat_id, user["id"])).fetchone()
        if not mine:
            raise HTTPException(403, "Нет доступа к этому чату")
        if mine["type"] != "group":
            raise HTTPException(400, "Участников можно добавлять только в группу")
        if user["id"] != mine["created_by"] and mine["role"] != "admin":
            raise HTTPException(403, "Добавлять участников могут только администраторы")
        target = conn.execute("SELECT * FROM users WHERE id = ?", (data.user_id,)).fetchone()
        if target is None:
            raise HTTPException(404, "\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d")
        already = conn.execute("SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
                               (chat_id, data.user_id)).fetchone()
        if not already:
            conn.execute(
                "INSERT INTO chat_members (chat_id, user_id, role, joined_at) VALUES (?,?,?,?)",
                (chat_id, data.user_id, "member", now))
        chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        group_title = (chat["title"] if chat else None) or "\u0413\u0440\u0443\u043f\u043f\u0430"
        members = chat_member_ids(conn, chat_id)
        packets = [(uid, chat_payload(conn, chat_id, uid)) for uid in members]
    for uid, single in packets:
        if single:
            await hub.send(uid, {"type": "chat_upsert", "chat": single})
    if not already:
        push_soon([data.user_id], {
            "title": "\u0412\u0430\u0441 \u0434\u043e\u0431\u0430\u0432\u0438\u043b\u0438 \u0432 \u0433\u0440\u0443\u043f\u043f\u0443",
            "body": f"\u00ab{group_title}\u00bb \u2014 {user['display_name']} \u0434\u043e\u0431\u0430\u0432\u0438\u043b \u0442\u0435\u0431\u044f",
            "url": f"/?chat={chat_id}", "tag": f"chat-{chat_id}"})
    return {"ok": True, "already": bool(already)}


@app.get("/api/channels")
def list_channels(user=Depends(current_user)):
    """Тематические каналы: видно, на что подписан, а на что ещё нет."""
    me = user["id"]
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM chats WHERE is_channel = 1 ORDER BY id").fetchall()
        out = []
        for row in rows:
            mine = conn.execute("SELECT muted FROM chat_members WHERE chat_id = ? AND user_id = ?",
                                (row["id"], me)).fetchone()
            joined = mine is not None
            subs = conn.execute(
                "SELECT COUNT(*) AS c FROM chat_members WHERE chat_id = ? AND user_id IN "
                "(SELECT id FROM users WHERE is_bot = 0)", (row["id"],)).fetchone()["c"]
            last = conn.execute("SELECT * FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT 1",
                                (row["id"],)).fetchone()
            last_view = None
            if last is not None:
                author = conn.execute("SELECT display_name FROM users WHERE id = ?",
                                      (last["user_id"],)).fetchone()
                last_view = {"text": last["text"], "created_at": last["created_at"],
                             "author_name": author["display_name"] if author else "",
                             "has_media": bool(last["media_id"])}
            out.append({
                "id": row["id"],
                "title": row["title"],
                "about": row["channel_about"] or "",
                "joined": joined,
                "muted": bool(mine["muted"]) if mine else False,
                "subscribers": subs,
                "avatar": group_avatar_url(row["id"], row["avatar_ver"],
                                           os.path.exists(_group_avatar_path(row["id"]))) or None,
                "last_message": last_view,
            })
    return out


@app.post("/api/channels/{chat_id}/subscribe")
async def subscribe_channel(chat_id: int, user=Depends(current_user)):
    """Подписаться на канал (или вернуться в него, если отписался)."""
    now = int(time.time())
    with closing(db()) as conn, conn:
        chat = conn.execute("SELECT * FROM chats WHERE id = ? AND is_channel = 1",
                            (chat_id,)).fetchone()
        if chat is None:
            raise HTTPException(404, "Канал не найден")
        conn.execute(
            "INSERT OR IGNORE INTO chat_members (chat_id, user_id, role, joined_at) VALUES (?,?,?,?)",
            (chat_id, user["id"], "member", now))
    with closing(db()) as conn:
        payload = chat_payload(conn, chat_id, user["id"])
    if payload:
        await hub.send(user["id"], {"type": "chat_upsert", "chat": payload})
    return payload


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, token: Optional[str] = Query(None)):
    uid = read_token(token)
    if uid is None:
        await ws.close(code=4401)
        return
    with closing(db()) as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if user is None:
        await ws.close(code=4401)
        return

    await hub.connect(uid, ws)
    touch_last_seen(uid)
    await hub.broadcast(list(hub.sockets.keys()),
                        {"type": "presence", "user_id": uid, "online": True})
    try:
        while True:
            raw = await ws.receive_text()
            hub.touch(uid)  # клиент жив и на связи (ping раз в 20 с)
            try:
                event = json.loads(raw)
            except Exception:
                continue
            kind = event.get("type")
            if kind == "typing":
                chat_id = int(event.get("chat_id") or 0)
                with closing(db()) as conn:
                    members = chat_member_ids(conn, chat_id) if chat_id else []
                for member in members:
                    if member != uid:
                        await hub.send(member, {"type": "typing", "chat_id": chat_id,
                                                "user_id": uid,
                                                "name": user["display_name"]})
            elif kind == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hub.disconnect(uid, ws)
        touch_last_seen(uid)
        if not hub.online(uid):
            await hub.broadcast(list(hub.sockets.keys()),
                                {"type": "presence", "user_id": uid, "online": False})


@app.middleware("http")
async def static_no_cache(request, call_next):
    """Статика всегда сверяется с сервером: после обновления файлов браузер
    не должен оставаться на старом app.js из кеша."""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        if request.query_params.get("v"):
            # адрес с номером версии не меняется — браузер и WebView держат файл у себя
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
