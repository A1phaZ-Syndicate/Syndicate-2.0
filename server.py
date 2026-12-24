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
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache
from html import unescape as _html_unescape
from html.parser import HTMLParser
from typing import List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, Response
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
# 6.38: до 50 МБ — чтобы видео из галереи телефона помещалось (раньше 20 МБ).
MAX_FILE_BYTES = int(os.environ.get("MAX_FILE_BYTES", str(50 * 1024 * 1024)))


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
    is_bot        INTEGER NOT NULL DEFAULT 0,
    is_admin      INTEGER NOT NULL DEFAULT 0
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
    channel_about TEXT,
    channel_owner_id INTEGER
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
    client_id  TEXT,
    tg_source  TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);
-- 6.43: альбом из Telegram-поста (несколько фото/видео) — ОДНО сообщение, вложения по порядку position.
-- Раньше каждое фото альбома приезжало отдельным сообщением; теперь один пост = одно сообщение.
CREATE TABLE IF NOT EXISTS message_media (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    position   INTEGER NOT NULL,
    media_id   TEXT NOT NULL,
    PRIMARY KEY (message_id, position)
);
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
-- Что уже приходило в канал (посты Telegram-каналов): один и тот же пост дважды не публикуем.
CREATE TABLE IF NOT EXISTS feed_items (
    url        TEXT PRIMARY KEY,
    chat_id    INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
-- 6.41: сколько раз не удалось скачать вложение поста (картинку/видео). Пост, у которого
-- вложение не скачалось, НЕ помечается опубликованным — его пробуем снова в следующий заход,
-- пока не получится или не кончатся попытки FEED_MEDIA_RETRY_LIMIT.
CREATE TABLE IF NOT EXISTS feed_retries (
    url        TEXT PRIMARY KEY,
    chat_id    INTEGER NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
);
-- Откуда дублируем посты в тематические каналы: публичные каналы Telegram (t.me/s/<source>).
-- 6.44: превью ссылок (og:-теги страниц) — кеш на неделю, чтобы не дёргать сайты на каждое сообщение
CREATE TABLE IF NOT EXISTS link_previews (
    url         TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    image       TEXT NOT NULL DEFAULT '',
    site        TEXT NOT NULL DEFAULT '',
    ok          INTEGER NOT NULL DEFAULT 0,
    fetched_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tg_sources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source       TEXT NOT NULL,
    channel_key  TEXT NOT NULL,
    created_by   INTEGER NOT NULL DEFAULT 0,
    created_at   INTEGER NOT NULL,
    enabled      INTEGER NOT NULL DEFAULT 1,
    last_check   INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT,
    UNIQUE (source, channel_key)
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


# Кто получает полные права администратора при первом запуске (и при регистрации).
# Меняется переменной окружения ADMIN_USERNAMES: «A1phaZ,second_boss».
ADMIN_USERNAMES = [name.strip().lower() for name in
                   os.environ.get("ADMIN_USERNAMES", "A1phaZ").split(",") if name.strip()]


def _bootstrap_admins(conn: sqlite3.Connection) -> None:
    """Один раз на базу выдаём полные права администратора никам из ADMIN_USERNAMES.
    Дальше правами управляет сам администратор через панель — повторно не навязываем."""
    done = conn.execute("SELECT value FROM settings WHERE key = 'admin_bootstrap'").fetchone()
    if done:
        return
    for name in ADMIN_USERNAMES:
        conn.execute("UPDATE users SET is_admin = 1 WHERE lower(username) = ?", (name,))
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('admin_bootstrap', ?)",
                 (str(int(time.time())),))


def _bootstrap_tg_sources(conn: sqlite3.Connection) -> None:
    """Один раз на базу заводим стартовые правила дублирования из Telegram.
    Дальше список правил ведёт администратор в панели: удалённое им правило
    повторно не возвращаем (как и права админов в _bootstrap_admins)."""
    done = conn.execute("SELECT value FROM settings WHERE key = 'tg_sources_bootstrap'").fetchone()
    if done:
        return
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('tg_sources_bootstrap', ?)",
                 (str(int(time.time())),))
    now = int(time.time())
    for source, channel_key in DEFAULT_TG_SOURCES:
        conn.execute(
            "INSERT OR IGNORE INTO tg_sources (source, channel_key, created_by, created_at) "
            "VALUES (?,?,?,?)", (source, channel_key, 0, now))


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
        if "is_admin" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
        _bootstrap_admins(conn)
        _bootstrap_tg_sources(conn)
        chat_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chats)").fetchall()}
        if "avatar_ver" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN avatar_ver INTEGER NOT NULL DEFAULT 0")
        if "is_channel" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN is_channel INTEGER NOT NULL DEFAULT 0")
        if "channel_key" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN channel_key TEXT")
        if "channel_about" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN channel_about TEXT")
        if "channel_owner_id" not in chat_cols:
            # 6.39: NULL — официальный канал администрации (общий, образец для всех); users.id — личный канал участника.
            conn.execute("ALTER TABLE chats ADD COLUMN channel_owner_id INTEGER")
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
        if "tg_source" not in mcols:
            # 6.43: из какого Telegram-канала приехал пост — подпись «Переслано из @канал» над постом
            conn.execute("ALTER TABLE messages ADD COLUMN tg_source TEXT")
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


def require_admin(user=Depends(current_user)) -> sqlite3.Row:
    """Полные права администратора приложения (не путать с админом конкретной группы)."""
    if not (user["is_admin"] if "is_admin" in user.keys() else 0):
        raise HTTPException(403, "Нужны права администратора")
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


class PasswordChangeIn(BaseModel):
    # 6.58: пользователь меняет свой пароль сам, без администратора
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=6, max_length=128)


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


class AdminUserIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    display_name: Optional[str] = Field(default=None, max_length=48)
    is_admin: bool = False
    is_bot: bool = False


class AdminUserPatch(BaseModel):
    display_name: Optional[str] = Field(default=None, max_length=48)
    password: Optional[str] = Field(default=None, min_length=6, max_length=128)
    is_admin: Optional[bool] = None


class TgSourceIn(BaseModel):
    source: str = Field(min_length=1, max_length=200)
    channel_key: str = Field(min_length=1, max_length=64)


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


# ---------------------------------------------------------------- гербы тематических каналов

# Аватарки тематических каналов рисуем сами — в стиле приложения: почти чёрный фон,
# латунное золото, тонкая ар-деко рамка и свой герб у каждого канала. Картинка
# отдаётся вектором (SVG): резкая на любом размере и весит меньше килобайта.
CHANNEL_AVATAR_VERSION = 1

CHANNEL_AVATAR_STYLE = {
    "news":  {"accent": "#b3475a", "emblem": "news"},    # кровь в акцентах
    "sport": {"accent": "#2f7d55", "emblem": "sport"},
    "memes": {"accent": "#b8862a", "emblem": "memes"},
    "kino":  {"accent": "#7a4fb5", "emblem": "kino"},
}


def channel_avatar_url(key: Optional[str]) -> Optional[str]:
    """Адрес герба тематического канала. Для обычных чатов и групп — None."""
    if not key or key not in CHANNEL_AVATAR_STYLE:
        return None
    return f"/api/channel-avatar/{key}?v={CHANNEL_AVATAR_VERSION}"


def _channel_bot_key(username: Optional[str]) -> Optional[str]:
    """Ключ канала по логину его бота: news_syndicate -> news."""
    if not username or not username.endswith("_syndicate"):
        return None
    key = username[:-len("_syndicate")]
    return key if key in CHANNEL_AVATAR_STYLE else None


def chat_avatar_url(row, has_photo: bool) -> Optional[str]:
    """Аватар чата: загруженное фото группы, а если его нет — герб тематического канала."""
    if row["type"] != "group":
        return None
    photo = group_avatar_url(row["id"], row["avatar_ver"], has_photo)
    if photo:
        return photo
    keys = row.keys() if hasattr(row, "keys") else ()
    return channel_avatar_url(row["channel_key"] if "channel_key" in keys else None)


def _channel_emblem_svg(kind: str) -> str:
    """Золотой герб канала: только векторы — без шрифтов и emoji, чтобы рисовался везде."""
    stroke = ('fill="none" stroke="url(#gold)" stroke-width="2.6" '
              'stroke-linejoin="round" stroke-linecap="round"')
    if kind == "news":   # газетная полоса: шапка, колонка, строки
        return (
            f'<g {stroke}>'
            '<rect x="26" y="20" width="44" height="56" rx="2"/>'
            '<rect x="32" y="37" width="18" height="16" rx="1"/>'
            '</g>'
            '<g fill="url(#gold)">'
            '<rect x="32" y="27" width="32" height="5" rx="1"/>'
            '<rect x="53" y="37" width="11" height="2.4" rx="1.2"/>'
            '<rect x="53" y="43.5" width="11" height="2.4" rx="1.2"/>'
            '<rect x="53" y="50" width="11" height="2.4" rx="1.2"/>'
            '<rect x="32" y="60" width="32" height="2.4" rx="1.2"/>'
            '<rect x="32" y="66" width="21" height="2.4" rx="1.2"/>'
            '</g>'
        )
    if kind == "sport":  # кубок с ручками и ромбом — победа
        return (
            f'<g {stroke}>'
            '<path d="M33 20 H63 V33 C63 44 57 52 48 52 C39 52 33 44 33 33 Z"/>'
            '<path d="M33 24 H24 V32 C24 38.5 28 42.5 33 43.5"/>'
            '<path d="M63 24 H72 V32 C72 38.5 68 42.5 63 43.5"/>'
            '<path d="M48 52 V61"/>'
            '<rect x="40" y="61" width="16" height="5" rx="1"/>'
            '<rect x="34" y="70" width="28" height="5" rx="1"/>'
            '</g>'
            '<path d="M48 29.5 L53.5 35.5 L48 41.5 L42.5 35.5 Z" fill="url(#gold)"/>'
        )
    if kind == "memes":  # улыбающаяся рожа
        return (
            f'<g {stroke}>'
            '<circle cx="48" cy="48" r="25"/>'
            '<path d="M34.5 42.5 Q39.5 37.5 44.5 42.5"/>'
            '<path d="M51.5 42.5 Q56.5 37.5 61.5 42.5"/>'
            '<path d="M34 53.5 Q48 68.5 62 53.5"/>'
            '</g>'
        )
    if kind == "kino":   # киношная бобина
        holes = "".join(
            f'<circle cx="{48 + 12.4 * math.cos(math.radians(a)):.1f}" '
            f'cy="{48 + 12.4 * math.sin(math.radians(a)):.1f}" r="4.6"/>'
            for a in (-90, -18, 54, 126, 198))
        return (
            f'<g {stroke}>'
            '<circle cx="48" cy="48" r="25"/>'
            '<circle cx="48" cy="48" r="5"/>'
            '</g>'
            f'<g fill="url(#gold)">{holes}</g>'
        )
    return ""


@lru_cache(maxsize=16)
def channel_avatar_svg(key: str) -> Optional[str]:
    """SVG-аватарка тематического канала в стиле приложения. None — канала с таким ключом нет."""
    style = CHANNEL_AVATAR_STYLE.get(key)
    if not style:
        return None
    accent = style["accent"]
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96" width="96" height="96">'
        '<defs>'
        '<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#1c1c23"/><stop offset="1" stop-color="#0a0a0d"/>'
        '</linearGradient>'
        '<radialGradient id="glow" cx="50%" cy="34%" r="66%">'
        f'<stop offset="0" stop-color="{accent}" stop-opacity=".52"/>'
        f'<stop offset="1" stop-color="{accent}" stop-opacity="0"/>'
        '</radialGradient>'
        '<linearGradient id="gold" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#f2e2ae"/>'
        '<stop offset=".55" stop-color="#c9a227"/>'
        '<stop offset="1" stop-color="#8d6f18"/>'
        '</linearGradient>'
        '<pattern id="rays" width="7" height="7" patternUnits="userSpaceOnUse" '
        'patternTransform="rotate(45)">'
        '<line x1="0" y1="0" x2="0" y2="7" stroke="#c9a227" stroke-opacity=".07" stroke-width="1"/>'
        '</pattern>'
        '</defs>'
        '<rect width="96" height="96" fill="url(#bg)"/>'
        '<rect width="96" height="96" fill="url(#rays)"/>'
        '<rect width="96" height="96" fill="url(#glow)"/>'
        '<rect x="1.2" y="1.2" width="93.6" height="93.6" rx="4" fill="none" '
        'stroke="#c9a227" stroke-opacity=".8" stroke-width="2"/>'
        '<rect x="5.4" y="5.4" width="85.2" height="85.2" rx="2" fill="none" '
        'stroke="#c9a227" stroke-opacity=".3" stroke-width="1"/>'
        '<g fill="none" stroke="#e8cf85" stroke-opacity=".9" stroke-width="2.2" stroke-linecap="square">'
        '<path d="M5.4 15.4 V5.4 H15.4"/>'
        '<path d="M80.6 5.4 H90.6 V15.4"/>'
        '<path d="M5.4 80.6 V90.6 H15.4"/>'
        '<path d="M80.6 90.6 H90.6 V80.6"/>'
        '</g>'
        + _channel_emblem_svg(style["emblem"]) +
        # нижний декор: тонкие линии и ромб в акцентном цвете канала
        '<path d="M18 85.5 H42 M54 85.5 H78" stroke="#c9a227" stroke-opacity=".5" stroke-width="1"/>'
        f'<path d="M48 82.4 L51.4 85.5 L48 88.6 L44.6 85.5 Z" fill="{accent}"/>'
        '</svg>'
    )


def _image_type(blob: bytes) -> Optional[str]:
    """Тип картинки по первым байтам — файлу с расширением верить нельзя."""
    if blob[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp"
    if blob[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def _video_type(blob: bytes) -> Optional[str]:
    """6.38: тип видео по первым байтам (расширению не верим): mp4/mov — ISO BMFF (…ftyp…),
    webm — EBML, ogg — OggS. Понимаем только то, что умеет проиграть браузер."""
    if len(blob) >= 12 and blob[4:8] == b"ftyp":
        return "video/quicktime" if blob[8:12] == b"qt  " else "video/mp4"
    if blob[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    if blob[:4] == b"OggS":
        return "video/ogg"
    return None


def _media_mime(blob: bytes) -> Optional[str]:
    """Что это за вложение: картинка или видео (по содержимому)."""
    return _image_type(blob) or _video_type(blob)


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
    # У ботов тематических каналов фото нет — вместо инициалов у них герб канала.
    is_bot = row["is_bot"] if "is_bot" in row.keys() else 0
    bot_emblem = None if has_photo or not is_bot else channel_avatar_url(
        _channel_bot_key(row["username"] if "username" in row.keys() else None))
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "avatar_color": row["avatar_color"],
        "avatar": avatar_url(row["id"], version) if has_photo else bot_emblem,
        "last_seen": row["last_seen"],
        "online": hub.online(row["id"]),
        "is_admin": bool(row["is_admin"]) if "is_admin" in row.keys() else False,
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


def _message_media_ids(conn: sqlite3.Connection, message_id: int,
                       primary: Optional[str] = None) -> List[str]:
    """6.43: все media.id сообщения — основное вложение и вложения-альбом (message_media), без повторов."""
    ids: List[str] = []
    if primary:
        ids.append(primary)
    for row in conn.execute(
            "SELECT media_id FROM message_media WHERE message_id = ? ORDER BY position",
            (message_id,)).fetchall():
        if row["media_id"] and row["media_id"] not in ids:
            ids.append(row["media_id"])
    return ids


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
    is_video = mime.startswith("video/")
    is_audio = mime.startswith("audio/")   # 6.58: голосовые — плеером прямо в ленте
    # 6.38: kind = "video" — такой файл показываем плеером прямо в ленте, а не карточкой «скачать».
    return {"id": m["id"], "url": media_url(m["id"]),
            "width": m["width"], "height": m["height"],
            "size": m["size"], "mime": mime,
            "name": m["name"] if "name" in m.keys() else None,
            "kind": "image" if is_image else ("video" if is_video else ("audio" if is_audio else "file"))}


def _media_text(media_id: Optional[str], media_name: Optional[str],
                media_mime: Optional[str]) -> str:
    """Подпись вложения в цитате/превью, когда текста нет."""
    if not media_id:
        return ""
    if (media_mime or "").startswith("image/"):
        return "Фото"
    if (media_mime or "").startswith("video/"):
        return "Видео"
    if (media_mime or "").startswith("audio/"):
        return "Голосовое сообщение"   # 6.58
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


def _message_media_list(conn: sqlite3.Connection, message_id: int,
                        primary: Optional[dict] = None) -> List[dict]:
    """6.43: ВСЕ вложения сообщения по порядку. Альбом из Telegram — одно сообщение с несколькими
    фото/видео (таблица message_media); у обычного сообщения — просто его единственное вложение."""
    rows = conn.execute(
        "SELECT md.* FROM message_media mm JOIN media md ON md.id = mm.media_id "
        "WHERE mm.message_id = ? ORDER BY mm.position", (message_id,)).fetchall()
    items = [_media_row_public(r) for r in rows]
    if items:
        return items
    return [primary] if primary else []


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
        "tg_source": row["tg_source"] if "tg_source" in row.keys() else None,
        "edited_at": row["edited_at"] if "edited_at" in row.keys() else None,
        "client_id": row["client_id"] if "client_id" in row.keys() else None,
    }


def _attach_bot_emblem(conn: sqlite3.Connection, payload: dict) -> None:
    """У постов тематического канала вместо инициалов бота — герб канала."""
    if payload.get("author_avatar"):
        return
    row = conn.execute("SELECT username FROM users WHERE id = ? AND is_bot = 1",
                       (payload.get("user_id"),)).fetchone()
    key = _channel_bot_key(row["username"] if row else None)
    if key:
        payload["author_avatar"] = channel_avatar_url(key)


def _decorate_message(conn: sqlite3.Connection, payload: dict) -> dict:
    _attach_bot_emblem(conn, payload)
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
    bot_keys = {r["id"]: _channel_bot_key(r["username"]) for r in conn.execute(
        "SELECT id, username FROM users WHERE is_bot = 1").fetchall()}
    for payload in payloads:
        if not payload.get("author_avatar"):
            key = bot_keys.get(payload["user_id"])
            if key:
                payload["author_avatar"] = channel_avatar_url(key)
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
    # 6.43: все вложения сообщения по порядку (альбом Telegram — несколько фото/видео в одном сообщении)
    albums: dict = {}
    for mm in conn.execute(
            "SELECT mm.message_id AS mid, md.* FROM message_media mm "
            "JOIN media md ON md.id = mm.media_id "
            f"WHERE mm.message_id IN ({marks}) ORDER BY mm.message_id, mm.position", ids).fetchall():
        albums.setdefault(mm["mid"], []).append(_media_row_public(mm))
    for payload in payloads:
        payload["media_list"] = albums.get(payload["id"]) or (
            [payload["media"]] if payload.get("media") else [])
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
    # 6.58: в личном чате знаем, до какого сообщения дочитал собеседник — для галочек «прочитано».
    peer_last_read = None
    if chat["type"] == "direct":
        peer_member = next((m for m in members if m["id"] != me_id), None)
        if peer_member is not None:
            prow = conn.execute(
                "SELECT last_read_id FROM chat_members WHERE chat_id = ? AND user_id = ?",
                (chat_id, peer_member["id"])).fetchone()
            peer_last_read = prow["last_read_id"] if prow else 0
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
        "channel_owner_id": _channel_owner(chat),
        "is_official_channel": bool(chat["is_channel"]) and _channel_owner(chat) is None,
        "is_personal_channel": bool(chat["is_channel"]) and _channel_owner(chat) is not None,
        "channel_sources": _channel_sources_count(conn, chat),
        "created_by": chat["created_by"],
        "avatar": chat_avatar_url(chat, os.path.exists(_group_avatar_path(chat_id))),
        "members": [dict(user_public(m), role=m["member_role"]) for m in members],
        "my_role": next((m["member_role"] for m in members if m["id"] == me_id), "member"),
        "pinned_message_id": (lambda r: r["message_id"] if r else None)(
            conn.execute("SELECT message_id FROM pinned_messages WHERE chat_id = ?", (chat_id,)).fetchone()),
        "last_message": _decorate_message(conn, message_public(
            last, reply_public(conn, last["reply_to"]), media_public(conn, last["media_id"]))) if last else None,
        "unread": unread,
        "last_read_id": last_read,
        "peer_last_read_id": peer_last_read,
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
        return other["display_name"] if other else "\u0417\u0430\u043c\u0435\u0442\u043a\u0438"
    return chat["title"] or "\u0413\u0440\u0443\u043f\u043f\u0430"


def touch_last_seen(user_id: int) -> None:
    with closing(db()) as conn, conn:
        conn.execute("UPDATE users SET last_seen = ? WHERE id = ?",
                     (int(time.time()), user_id))


# ---------------------------------------------------------------- тематические каналы
#
# Каналы-ленты, на которые подписан каждый: новости, спорт, мемы и кино.
# Пишут в канал только администраторы (бот канала), читают все подписчики.
# Новости, спорт, мемы и кино обновляются дублированием постов из Telegram-каналов (фоновый поток).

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
    {
        "key": "kino",
        "title": "🎬 Кино",
        "about": "Новости кино и сериалов: премьеры, трейлеры, кассовые сборы и индустрия. Канал обновляется сам.",
        "bot": "kino_syndicate",
        "bot_name": "Кино · Синдикат",
        "color": "#7a4fb5",
    },
]

FEED_INTERVAL = int(os.environ.get("FEED_INTERVAL", "300"))    # 6.48: как часто проверять Telegram-каналы, сек (было 1200 — 20 минут)
# 6.50: сколько секунд за один заход качать вложения одного источника. Не влезло — остальные посты
# остаются «новыми» и уедут в канал следующим заходом: один тяжёлый альбом не держит цикл часами.
FEED_SOURCE_BUDGET = float(os.environ.get("FEED_SOURCE_BUDGET", "180"))
# 6.50: сторож обновления: как часто проверять поток/замки и через сколько секунд считать замок зависшим.
FEED_WATCHDOG_INTERVAL = float(os.environ.get("FEED_WATCHDOG_INTERVAL", "30"))
FEED_STUCK_SECS = float(os.environ.get("FEED_STUCK_SECS", "900"))

# 6.51: резервный путь к Telegram-каналам. Боевой сервер в РФ (Amvera) периодически не может достучаться до
# t.me — «Network is unreachable» или таймаут — и тогда новые посты не приезжают вообще. В этом случае те же
# посты забираем через публичный RSS-мост tg.i-c-a.su: он ходит в Telegram со своей стороны и отдаёт то же самое
# (ссылки на посты, текст, вложения, время). Адрес моста можно поменять переменной окружения TG_MIRROR_URL.
TG_MIRROR_URL = os.environ.get("TG_MIRROR_URL", "https://tg.i-c-a.su").rstrip("/")
TG_MIRROR_TIMEOUT = float(os.environ.get("TG_MIRROR_TIMEOUT", "15"))
# пока мост отвечает, прямой t.me какое-то время не дёргаем — иначе каждый источник ждёт 15 секунд таймаута
TG_MIRROR_PREFER_SECS = float(os.environ.get("TG_MIRROR_PREFER_SECS", "600"))
FEED_FIRST_LIMIT = 10   # сколько постов положить в канал при первом заходе
# 6.48: FEED_CYCLE_LIMIT (3 новых поста за заход) убран — на повторных заходах публикуются ВСЕ новые посты
# из окна превью t.me/s (≈20 постов), по порядку; ничего не помечается увиденным «в обход» канала.
# 6.41: сколько раз пробовать скачать вложение поста, прежде чем сдаться (пост уйдёт без него).
FEED_MEDIA_RETRY_LIMIT = int(os.environ.get("FEED_MEDIA_RETRY_LIMIT", "4"))
# 6.38: вложения из постов Telegram. Раньше _fetch_bytes читал ровно 2 МБ и большие фото обрезались —
# картинка не открывалась. Теперь качаем целиком (до FEED_FETCH_MAX_BYTES) и ограничиваем по типу.
FEED_FETCH_MAX_BYTES = int(os.environ.get("FEED_FETCH_MAX_BYTES", str(32 * 1024 * 1024)))
FEED_IMAGE_MAX_BYTES = int(os.environ.get("FEED_IMAGE_MAX_BYTES", str(10 * 1024 * 1024)))
FEED_VIDEO_MAX_BYTES = int(os.environ.get("FEED_VIDEO_MAX_BYTES", str(20 * 1024 * 1024)))
# 6.38: посты тематических каналов не храним вечно: раз в неделю чистим всё старше CHANNEL_RETENTION_DAYS дней.
CHANNEL_RETENTION_DAYS = float(os.environ.get("CHANNEL_RETENTION_DAYS", "7"))
CHANNEL_CLEANUP_INTERVAL = int(os.environ.get("CHANNEL_CLEANUP_INTERVAL", str(7 * 24 * 60 * 60)))
CHANNEL_CLEANUP_ENABLED = os.environ.get("CHANNEL_CLEANUP_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
# 6.39: личные тематические каналы участников. Официальные каналы администрации — channel_owner_id IS NULL,
# общие для всех и только для чтения; личный канал принадлежит одному участнику (channel_owner_id = users.id),
# посты в него идут из его собственных Telegram-источников (tg_sources.channel_key = chats.channel_key).
PERSONAL_CHANNEL_LIMIT = int(os.environ.get("PERSONAL_CHANNEL_LIMIT", "10"))   # сколько своих каналов можно завести
PERSONAL_SOURCE_LIMIT = int(os.environ.get("PERSONAL_SOURCE_LIMIT", "20"))     # сколько Telegram-каналов в один личный канал

# Публичные каналы Telegram, из которых по умолчанию дублируем посты в тематические.
# Дальше правила добавляются и удаляются в админ-панели («Дублирование из Telegram»).
DEFAULT_TG_SOURCES = [
    ("txt_mdk", "news"),
    ("bpla_radar12", "news"),
    ("mash", "news"),
    ("sportsru", "sport"),
]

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
    """Новый участник сразу подписан на все официальные тематические каналы (личные каналы других ему не видны)."""
    for row in conn.execute("SELECT id FROM chats WHERE is_channel = 1 AND channel_owner_id IS NULL").fetchall():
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


def _channel_owner(row) -> Optional[int]:
    """6.39: владелец личного тематического канала; None — официальный канал администрации."""
    try:
        return row["channel_owner_id"]
    except (IndexError, KeyError):
        return None


def _channel_sources_count(conn: sqlite3.Connection, chat) -> int:
    """Сколько включённых Telegram-источников подключено к каналу (для подписи «мой канал · N источников»)."""
    try:
        if not chat["is_channel"] or not chat["channel_key"]:
            return 0
        return conn.execute("SELECT COUNT(*) AS c FROM tg_sources WHERE channel_key = ? AND enabled = 1",
                            (chat["channel_key"],)).fetchone()["c"]
    except (IndexError, KeyError):
        return 0


def _official_channel_guard(row, user) -> None:
    """6.39: официальный канал администрации пользователи не редактируют — только админ приложения."""
    if row["is_channel"] and _channel_owner(row) is None and not user["is_admin"]:
        raise HTTPException(403, "Официальный канал администрации менять нельзя — создай свой личный канал")


def _personal_channel_for_owner(conn: sqlite3.Connection, chat_id: int, user_id: int):
    """6.39: личный тематический канал этого участника или понятная ошибка."""
    row = conn.execute("SELECT * FROM chats WHERE id = ? AND is_channel = 1", (chat_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Канал не найден")
    owner = _channel_owner(row)
    if owner is None:
        raise HTTPException(403, "Это официальный канал администрации — менять его нельзя, создай свой")
    if owner != user_id:
        raise HTTPException(403, "Это чужой личный канал")
    return row


def _channel_write_forbidden(conn: sqlite3.Connection, chat_id: int, role: str) -> bool:
    """В канале писать может только администратор; в обычной группе — любой участник.

    6.42: личный тематический канал — только просмотр постов (они приезжают из Telegram-источников).
    Писать в него нельзя НИКОМУ: ни подписчику, ни владельцу, ни администратору приложения.
    Официальные каналы администрации — как раньше: пишут только администраторы.
    """
    row = conn.execute("SELECT is_channel, channel_owner_id FROM chats WHERE id = ?",
                       (chat_id,)).fetchone()
    if not row or not row["is_channel"]:
        return False
    if _channel_owner(row) is not None:
        return True
    return role != "admin"


def _fetch_bytes(url: str, timeout: float = 12.0, max_bytes=None) -> bytes:
    """Скачать страницу t.me / картинку / видео целиком.

    6.38: раньше здесь стояло resp.read(2_000_000) — фото из Telegram больше 2 МБ молча обрезались
    и сохранялись битыми («не все картинки загружаются»). Теперь читаем до FEED_FETCH_MAX_BYTES,
    а если файл не влез — честная ошибка: пост уйдёт без вложения, а не с половинкой картинки.
    6.50: max_bytes — потолок для этого файла (по типу вложения). Если сервер уже в заголовке
    Content-Length сказал, что файл больше потолка, — не качаем вовсе: большое видео с t.me иначе
    тянется впустую целиком, а цикл обновления стоит и не отпускает замок канала.
    """
    cap = FEED_FETCH_MAX_BYTES if max_bytes is None else min(int(max_bytes), FEED_FETCH_MAX_BYTES)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Syndicate channel feed)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        size = 0
        try:
            size = int(str(resp.headers.get("Content-Length") or "0").strip() or 0)
        except (TypeError, ValueError, AttributeError):
            size = 0
        if size and size > cap:
            raise ValueError(f"файл больше {cap // (1024 * 1024)} МБ (Content-Length {size})")
        blob = resp.read(cap + 1)
    if len(blob) > cap:
        raise ValueError(f"файл больше {cap // (1024 * 1024)} МБ")
    return blob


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


# Грубости и взрослые шутки в «Мемы» не пускаем (фильтр для любых источников).
FEED_BLOCK = re.compile(r"(?i)(секс|порн|шлюх|проститут|жмж|мжм|свинг|минет|сиськ|блюд|хуй|пизд|бля|\bеб(?:ать|ал|ет|ут)\b|насил|изнасил|суицид|наркот)")


def _feed_blocked(kind: str, item: dict) -> bool:
    if kind != "memes":
        return False
    hay = f"{item.get('title') or ''} {item.get('description') or ''}".lower()
    return bool(FEED_BLOCK.search(hay))


def _store_remote_media(conn: sqlite3.Connection, chat_id: int, author_id: int, url: str,
                        now: int, video: bool = False) -> Optional[str]:
    """6.38: скачать картинку или видео из поста Telegram и положить в media. None — не вышло
    (сеть/формат/слишком большой файл): пост тогда уйдёт без этого вложения, целиком."""
    url = (url or "").strip()
    if not url.startswith("http"):
        return None
    # 6.40: одна сетевая осечка больше не съедает картинку навсегда — до двух попыток
    blob = None
    for attempt in range(2):
        try:
            blob = _fetch_bytes(url, timeout=30 if video else 20,
                                max_bytes=FEED_VIDEO_MAX_BYTES if video else FEED_IMAGE_MAX_BYTES)
            break
        except Exception:
            if attempt == 0:
                time.sleep(0.4)
    if blob is None:
        return None
    mime = _video_type(blob) if video else _image_type(blob)
    limit = FEED_VIDEO_MAX_BYTES if video else FEED_IMAGE_MAX_BYTES
    if not mime or not blob or len(blob) > limit:
        return None
    width, height = (0, 0) if video else _image_size(blob)
    media_id = secrets.token_hex(16)
    try:
        os.makedirs(MEDIA_DIR, exist_ok=True)
        with open(_media_path(media_id), "wb") as handle:
            handle.write(blob)
    except OSError:
        return None
    conn.execute(
        "INSERT INTO media (id, chat_id, user_id, mime, width, height, size, created_at, name) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (media_id, chat_id, author_id, mime, width, height, len(blob), now, None))
    return media_id


FEED_VIDEO_LINK_LINE = "▶ Видео — смотреть в Telegram: "


def _feed_with_video_links(text: str, urls: List[str]) -> str:
    """6.47: в подпись поста — ссылки на посты Telegram, видео из которых не удалось получить файлом.

    t.me для больших видео отдаёт только кадр-обложку («Media is too big», <video src> нет).
    Раньше этот кадр сохранялся как обычное фото, и видео в канале выглядело статичной картинкой.
    Теперь картинку не подставляем: к тексту добавляется строка «▶ Видео — смотреть в Telegram: <ссылка>».
    """
    links: List[str] = []
    for url in urls or []:
        url = (url or "").strip()
        if url and url not in links:
            links.append(url)
    if not links:
        return text or ""
    note = "\n".join(FEED_VIDEO_LINK_LINE + url for url in links)
    base_text = (text or "").rstrip()
    return (base_text + "\n\n" + note) if base_text else note


def _post_to_channel(conn: sqlite3.Connection, chat_id: int, author_id: int,
                     text: str, image_url: str, now: int,
                     video_url: str = "", require_media: bool = False,
                     album: Optional[List[str]] = None,
                     tg_source: str = "") -> Optional[dict]:
    """Положить новый пост в канал (от имени бота канала): текст и вложение.

    6.38: вложение — видео из поста (video_url), если оно скачалось; иначе картинка (первое фото/превью видео).
    6.43: album — уже сохранённые media.id всех вложений поста по порядку (альбом Telegram: несколько
    фото/видео). Тогда это ОДНО сообщение с несколькими вложениями, как в источнике, а не пачка сообщений.
    tg_source — имя Telegram-канала-источника (@канал): показываем над постом «Переслано из …».
    Пост может быть и без подписи — только с вложением. Возвращает payload сообщения для рассылки в сокеты
    или None, если класть нечего (пустой текст и ни одно вложение не скачалось).
    """
    has_text = bool((text or "").strip())
    album_ids = [mid for mid in (album or []) if mid]
    if not has_text and not image_url and not video_url and not album_ids:
        return None
    media_ids: List[str] = []
    if album_ids:
        media_ids = list(album_ids)
    else:
        media_id = None
        if video_url:
            # 6.47: видео не скачалось — НЕ подменяем его кадром-картинкой:
            # пост уйдёт текстом, ссылку на пост в Telegram добавляет вызывающий код.
            media_id = _store_remote_media(conn, chat_id, author_id, video_url, now, video=True)
        elif image_url:
            media_id = _store_remote_media(conn, chat_id, author_id, image_url, now)
        if media_id:
            media_ids = [media_id]
    media_id = media_ids[0] if media_ids else None
    # 6.41: вложение поста ждёт повторной попытки — подпись без картинки не публикуем,
    # иначе при следующем заходе пост приедет ещё раз (уже с картинкой и дублем подписи).
    if require_media and not media_id:
        return None
    if not has_text and not media_id:
        return None
    cur = conn.execute(
        "INSERT INTO messages (chat_id, user_id, text, created_at, media_id, tg_source) "
        "VALUES (?,?,?,?,?,?)",
        (chat_id, author_id, text or "", now, media_id, tg_source or None))
    message_id = cur.lastrowid
    if len(media_ids) > 1:
        for pos, mid in enumerate(media_ids):
            conn.execute(
                "INSERT INTO message_media (message_id, position, media_id) VALUES (?,?,?)",
                (message_id, pos, mid))
    return _message_payload(conn, message_id)


# ---- дублирование постов из публичных каналов Telegram (веб-превью t.me/s/<канал>)

_TG_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
class _LeasedLock:
    """6.50: замок, который помнит, кто и когда его взял.

    Обычный threading.Lock не отвечает на вопрос «кто его держит и сколько уже». А именно из-за
    этого «Спорт» мог встать навсегда: поток, взявший замок (ручное обновление или фоновый цикл),
    завис на скачивании вложения — и все следующие заходы молча пропускали канал.
    Теперь сторож видит held_for() и может снять зависший замок (force_release), а старый
    владелец, когда очнётся, свой release() уже не сделает (проверка по owner).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owner = None
        self._since: float = 0.0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if timeout is not None and timeout >= 0:
            ok = self._lock.acquire(blocking, timeout)
        else:
            ok = self._lock.acquire(blocking)
        if ok:
            self._owner = threading.get_ident()
            self._since = time.time()
        return ok

    def release(self) -> None:
        if self._owner != threading.get_ident():
            return   # замок уже снят сторожем (или взят другим потоком) — не трогаем чужой
        self._owner = None
        self._since = 0.0
        try:
            self._lock.release()
        except RuntimeError:
            pass

    def busy(self) -> bool:
        """Замок сейчас кем-то держится."""
        return self._owner is not None

    def held_for(self) -> float:
        return (time.time() - self._since) if self._owner is not None else 0.0

    def force_release(self) -> None:
        self._owner = None
        self._since = 0.0
        try:
            self._lock.release()
        except RuntimeError:
            pass


_TG_LOCK = _LeasedLock()  # полный фоновый заход по ВСЕМ каналам (одновременно только один)

# 6.50: что сейчас делает фоновое обновление (для админки и /healthz) и «просьба прервать»
_TG_CYCLE_INFO: dict = {"started_at": 0, "finished_at": 0, "channel": None, "source": None}
_TG_ABORT_AT: float = 0.0


def _tg_should_stop(started_wall: float, budget_end) -> bool:
    """6.50: пора заканчивать заход по источнику — вышло время (budget_end) или сторож просил прервать."""
    if _TG_ABORT_AT and started_wall < _TG_ABORT_AT:
        return True
    if budget_end is not None and time.monotonic() > budget_end:
        return True
    return False
# 6.36–6.37: ручное обновление канала — не дёргаем t.me чаще, чем раз в N секунд на канал.
_TG_REFRESH_LOCK = threading.Lock()
_TG_REFRESH_AT: dict = {}
CHANNEL_REFRESH_COOLDOWN = int(os.environ.get("CHANNEL_REFRESH_COOLDOWN", "15"))
# 6.37: у каждого тематического канала СВОЙ замок. Ручное обновление «Новостей» больше не ждёт глобальный
# фоновый цикл (который обновляет все каналы) и не запускает обновление остальных каналов —
# оно проверяет только Telegram-источники выбранного канала.
_TG_CHANNEL_LOCKS: dict = {}
# 6.37: сколько секунд ручное обновление ждёт ответа Telegram, прежде чем сказать «проверка идёт в фоне».
CHANNEL_REFRESH_WAIT = float(os.environ.get("CHANNEL_REFRESH_WAIT", "10"))


def _tg_normalize_source(raw: str) -> Optional[str]:
    """Имя канала из «t.me/канал», «@канал», «https://t.me/s/канал/123» или просто «канал»."""
    value = (raw or "").strip().lower()
    value = re.sub(r"^https?://", "", value)
    value = re.sub(r"^(www\.)?t\.me/", "", value)
    value = re.sub(r"^s/", "", value)
    value = value.strip("/").lstrip("@")
    value = value.split("/")[0].split("?")[0].split("#")[0].strip()
    if value in ("", "joinchat", "c") or not _TG_NAME_RE.match(value):
        return None
    return value


class _TGNode:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: Optional[dict] = None) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.children: List = []


class _TGTreeParser(HTMLParser):
    """Маленькое дерево HTML — страницу t.me/s/<канал> разбираем без сторонних библиотек."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
            "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _TGNode("root")
        self.stack: List[_TGNode] = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _TGNode(tag, {k: (v or "") for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_TGNode(tag, {k: (v or "") for k, v in attrs}))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def _tg_classes(node: _TGNode) -> set:
    return set((node.attrs.get("class") or "").split())


def _tg_walk(node, skip: frozenset = frozenset()):
    """Обойти дерево, не заходя в узлы с классами из skip (цитата ответа, превью ссылки)."""
    for child in node.children:
        if not isinstance(child, _TGNode):
            continue
        if _tg_classes(child) & skip:
            continue
        yield child
        yield from _tg_walk(child, skip)


def _tg_text(node) -> str:
    parts: List[str] = []
    for child in node.children:
        if isinstance(child, str):
            parts.append(child)
        elif child.tag == "br":
            parts.append("\n")
        elif child.tag in ("script", "style"):
            continue
        else:
            inner = _tg_text(child)
            if child.tag == "a":
                href = child.attrs.get("href") or ""
                if href.startswith("http") and href not in inner and "t.me/" not in href:
                    inner = f"{inner} ({href})" if inner.strip() else href
            parts.append(inner)
    return "".join(parts)


def _tg_clean_text(text: str) -> str:
    text = (text or "").replace("\xa0", " ").replace("\u200b", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _tg_ts(value: str) -> int:
    try:
        return int(datetime.fromisoformat((value or "").replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


def _tg_style_url(node) -> str:
    """Ссылка на картинку из style="background-image:url('…')" у узла t.me."""
    match = re.search(r"background-image\s*:\s*url\(['\"]?([^'\")]+)",
                      node.attrs.get("style") or "")
    url = (match.group(1).strip() if match else "")
    if url.startswith("//"):
        url = "https:" + url
    return url if url.startswith("http") else ""


def _tg_video_url(node) -> str:
    """Ссылка на видео из <video src="…"> (или вложенного <source src="…">)."""
    src = (node.attrs.get("src") or "").strip()
    if not src:
        for inner in node.children:
            if isinstance(inner, _TGNode) and inner.tag == "source":
                src = (inner.attrs.get("src") or "").strip()
                if src:
                    break
    if src.startswith("//"):
        src = "https:" + src
    return src if src.startswith("http") else ""


def _tg_media_items(node, skip: frozenset) -> List[dict]:
    """6.40: ВСЕ вложения поста по порядку, как они видны на странице t.me/s/.

    Раньше из альбома (grouped media) брались только фото, а кадр-превью видео из альбома
    терялся, если в том же посте было фото; из двух видео альбома сохранялось только первое,
    а «кружок» (round video) не попадал в канал вовсе — отсюда «некоторые картинки не грузятся».
    Теперь каждый элемент — {"kind": "photo"|"video", "url": ссылка на файл, "thumb": кадр-превью}.
    """
    items: List[dict] = []

    def walk(cur) -> None:
        for child in cur.children:
            if not isinstance(child, _TGNode):
                continue
            cls = _tg_classes(child)
            if cls & skip:
                continue
            if "tgme_widget_message_video_player" in cls or "tgme_widget_message_roundvideo_player" in cls:
                video = ""
                thumb = ""
                for sub in _tg_walk(child):
                    scls = _tg_classes(sub)
                    if not thumb and ("tgme_widget_message_video_thumb" in scls
                                      or "tgme_widget_message_roundvideo_thumb" in scls):
                        thumb = _tg_style_url(sub)
                    if not video and sub.tag == "video":
                        video = _tg_video_url(sub)
                if video or thumb:
                    items.append({"kind": "video", "url": video, "thumb": thumb})
                continue
            if "tgme_widget_message_photo_wrap" in cls or "tgme_widget_message_sticker" in cls:
                url = _tg_style_url(child)
                if url:
                    items.append({"kind": "photo", "url": url, "thumb": ""})
                continue
            if child.tag == "video":
                url = _tg_video_url(child)
                if url:
                    items.append({"kind": "video", "url": url, "thumb": ""})
                continue
            if "tgme_widget_message_video_thumb" in cls or "tgme_widget_message_roundvideo_thumb" in cls:
                url = _tg_style_url(child)
                if url:
                    items.append({"kind": "video", "url": "", "thumb": url})
                continue
            walk(child)

    walk(node)
    return items


def _tg_posts(html_text: str, name: str) -> List[dict]:
    """Посты публичного канала из веб-превью t.me/s/<канал>.

    6.38: у поста — текст, ВСЕ фото (альбом), ссылка на видео и кадр-превью к нему, время.
    6.40: вложения собираются по порядку (альбомы с видео, несколько видео, «кружки») — см. _tg_media_items.
    Картинки из цитаты ответа и превью ссылки не берём. Пост только с видео/фото (без подписи) тоже берём.
    """
    try:
        parser = _TGTreeParser()
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        return []
    name_l = (name or "").lower()
    skip = frozenset({"tgme_widget_message_reply", "tgme_widget_message_link_preview"})
    posts: List[dict] = []
    for node in _tg_walk(parser.root):
        if "tgme_widget_message" not in _tg_classes(node):
            continue
        uname, _, post_id = (node.attrs.get("data-post") or "").partition("/")
        if not post_id.isdigit() or uname.lower() != name_l:
            continue
        if "service_message" in _tg_classes(node):
            continue
        texts = [_tg_text(sub) for sub in _tg_walk(node, skip)
                 if "tgme_widget_message_text" in _tg_classes(sub)]
        text = _tg_clean_text("\n\n".join(t for t in texts if t.strip()))
        media = _tg_media_items(node, skip)
        images: List[str] = []
        for item in media:
            if item["kind"] == "photo" and item["url"] and item["url"] not in images:
                images.append(item["url"])
        thumb = next((it["thumb"] for it in media if it["kind"] == "video" and it["thumb"]), "")
        video = next((it["url"] for it in media if it["kind"] == "video" and it["url"]), "")
        # у поста с видео кадр-превью играет роль картинки-заглушки, если видео не скачается
        if video and not images and thumb:
            images = [thumb]
        ts = 0
        for sub in _tg_walk(node, skip):
            if sub.tag == "time" and sub.attrs.get("datetime"):
                ts = _tg_ts(sub.attrs["datetime"])
                break
        if not text and not media:
            continue
        posts.append({"id": int(post_id), "url": f"https://t.me/{name_l}/{post_id}",
                      "text": text, "image": images[0] if images else "",
                      "images": images, "video": video, "thumb": thumb, "ts": ts,
                      "media": media})
    posts.sort(key=lambda item: item["id"])
    return posts


# ---- 6.51: резервный путь к постам Telegram-каналов — RSS-мост (см. TG_MIRROR_URL выше)
# Боевой сервер в РФ время от времени не может достучаться до t.me («Network is unreachable» / таймаут) —
# тогда посты берём не со страницы t.me/s, а из RSS-моста. Разбор моста даёт тот же вид поста,
# что _tg_posts: url, текст, вложения по порядку, время; адреса вложений ведут на зеркало (оно же их отдаёт).


def _tg_rss_media(node) -> Optional[dict]:
    """6.51: вложение поста из RSS-моста — <a href="…/media/<канал>/<пост>/файл"><img src="…thumb.jpeg"/></a>.

    Вид тот же, что у _tg_media_items для страницы t.me: {"kind": "photo"|"video", "url", "thumb"}.
    """
    if node.tag != "a":
        return None
    href = (node.attrs.get("href") or "").strip()
    if "/media/" not in href:
        return None
    thumb = ""
    for sub in _tg_walk(node):
        if sub.tag == "img" and not thumb:
            thumb = (sub.attrs.get("src") or "").strip()
            break
    if href.split("?", 1)[0].lower().endswith((".mp4", ".mov", ".webm", ".m4v")):
        return {"kind": "video", "url": href, "thumb": thumb}
    return {"kind": "photo", "url": href, "thumb": ""}


def _tg_rss_text(node, media: List[dict]) -> str:
    """6.51: текст поста из описания RSS-моста; ссылки-вложения уходят в media, а не в текст."""
    parts: List[str] = []
    for child in node.children:
        if isinstance(child, str):
            parts.append(child)
        elif child.tag == "br":
            parts.append("\n")
        elif child.tag in ("script", "style", "img"):
            continue
        elif child.tag == "a":
            item = _tg_rss_media(child)
            if item is not None:
                media.append(item)
                continue
            inner = _tg_rss_text(child, media)
            href = child.attrs.get("href") or ""
            if href.startswith("http") and href not in inner and "t.me/" not in href:
                inner = f"{inner} ({href})" if inner.strip() else href
            parts.append(inner)
        else:
            parts.append(_tg_rss_text(child, media))
    return "".join(parts)


def _tg_rss_posts(xml_text: str, name: str) -> List[dict]:
    """6.51: посты канала из RSS-моста (…/rss/<канал>) — в том же виде, что даёт _tg_posts из t.me."""
    try:
        root = ET.fromstring(xml_text or "")
    except Exception:
        return []
    name_l = (name or "").lower()
    posts: List[dict] = []
    for item in root.findall("./channel/item"):
        link = (item.findtext("link") or "").strip()
        match = re.match(r"https?://t\.me/([^/]+)/(\d+)/?$", link)
        if not match or match.group(1).lower() != name_l:
            continue
        post_id = int(match.group(2))
        media: List[dict] = []
        try:
            parser = _TGTreeParser()
            parser.feed(_html_unescape(item.findtext("description") or ""))
            parser.close()
            text = _tg_clean_text(_tg_rss_text(parser.root, media))
        except Exception:
            continue
        images = [it["url"] for it in media if it["kind"] == "photo" and it["url"]]
        thumb = next((it["thumb"] for it in media if it["kind"] == "video" and it["thumb"]), "")
        video = next((it["url"] for it in media if it["kind"] == "video" and it["url"]), "")
        if video and not images and thumb:
            images = [thumb]
        ts = 0
        try:
            ts = int(parsedate_to_datetime(item.findtext("pubDate") or "").timestamp())
        except Exception:
            ts = 0
        if not text and not media:
            continue
        posts.append({"id": post_id, "url": f"https://t.me/{name_l}/{post_id}",
                      "text": text, "image": images[0] if images else "",
                      "images": images, "video": video, "thumb": thumb, "ts": ts,
                      "media": media})
    posts.sort(key=lambda item: item["id"])
    return posts


_TG_MIRROR_PREFER_UNTIL: float = 0.0   # 6.51: до какого времени ходить в мост раньше, чем в t.me


def _tg_fetch_posts(name: str) -> tuple:
    """6.51: посты канала — с t.me/s, а если тот не ответил — через RSS-мост.

    Возвращает (posts, error): error is None — посты получены. Если пришлось идти в мост, следующие
    TG_MIRROR_PREFER_SECS секунд сначала пробуем мост (чтобы не ждать таймаута t.me на каждом посте),
    а t.me — только если мост не ответил.
    """
    global _TG_MIRROR_PREFER_UNTIL
    direct_err = ""
    mirror_err = ""

    def direct():
        nonlocal direct_err
        try:
            blob = _fetch_bytes(f"https://t.me/s/{urllib.parse.quote(name)}", timeout=15)
        except Exception as exc:  # noqa: BLE001 — сеть
            direct_err = f"канал не ответил: {exc}"
            return None
        posts = _tg_posts(blob.decode("utf-8", "replace"), name)
        if not posts:
            direct_err = "постов не видно: канал закрыт или пуст"
            return None
        direct_err = ""
        return posts

    def mirror():
        nonlocal mirror_err
        try:
            blob = _fetch_bytes(f"{TG_MIRROR_URL}/rss/{urllib.parse.quote(name)}",
                                timeout=TG_MIRROR_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 — сеть
            mirror_err = f"мост не ответил: {exc}"
            return None
        posts = _tg_rss_posts(blob.decode("utf-8", "replace"), name)
        if not posts:
            mirror_err = "мост: постов не видно"
            return None
        mirror_err = ""
        return posts

    prefer_mirror = time.time() < _TG_MIRROR_PREFER_UNTIL
    for fetch in ([mirror, direct] if prefer_mirror else [direct, mirror]):
        posts = fetch()
        if posts:
            if fetch is direct:
                _TG_MIRROR_PREFER_UNTIL = 0.0
            elif not prefer_mirror:
                _TG_MIRROR_PREFER_UNTIL = time.time() + TG_MIRROR_PREFER_SECS
            return posts, None
    error = direct_err or "постов не видно: канал закрыт или пуст"
    if mirror_err:
        error = f"{error}; {mirror_err}"
    return [], error



def _kick_tg_cycle(channel_key: Optional[str] = None) -> None:
    """Сразу проверить Telegram-каналы после добавления правила (если фоновые ленты включены).

    6.39: channel_key — проверить только этот канал (например, личный канал участника), не трогая остальные.
    """
    if os.environ.get("FEED_ENABLED", "1").strip().lower() in {"0", "false", "no", "off"}:
        return
    if channel_key:
        threading.Thread(target=_tg_cycle, args=(channel_key,), name="syndicate-tg-sync", daemon=True).start()
    else:
        threading.Thread(target=_tg_cycle, name="syndicate-tg-sync", daemon=True).start()


def _tg_channel_lock(channel_key: str) -> threading.Lock:
    """Свой замок на каждый тематический канал: пока один канал проверяется, другой проверяется независимо."""
    with _TG_REFRESH_LOCK:
        lock = _TG_CHANNEL_LOCKS.get(channel_key)
        if lock is None:
            lock = _TG_CHANNEL_LOCKS[channel_key] = _LeasedLock()
        return lock


def _tg_sources_for(channel_key: Optional[str]) -> list:
    """Включённые правила tg_sources: все или только источники одного тематического канала."""
    with closing(db()) as conn:
        sql = ("SELECT s.id AS sid, s.source, s.channel_key, c.id AS chat_id, c.created_by, c.title "
               "FROM tg_sources s JOIN chats c ON c.channel_key = s.channel_key AND c.is_channel = 1 "
               "WHERE s.enabled = 1")
        params: list = []
        if channel_key:
            sql += " AND s.channel_key = ?"
            params.append(channel_key)
        return conn.execute(sql + " ORDER BY s.id", params).fetchall()


# ---- 6.49: одноразовый возврат «потерянных» постов Telegram-каналов
#
# Прежние версии (до 6.48) на каждом заходе брали в канал только 3 самых свежих поста, а остальные новые
# помечали в feed_items увиденными НАВСЕГДА. Такие посты в канал уже не попадали никогда — поэтому после
# установки 6.48 «свежие посты из Telegram» всё ещё не появлялись: они числились увиденными. Здесь один раз
# на источник сверяем окно t.me/s с тем, что реально лежит в канале, и снимаем метку с тех, которых в канале нет.
TG_RECONCILE_MARK = "tg_reconcile_6_49"
TG_RECONCILE_MAX_AGE = float(os.environ.get("TG_RECONCILE_MAX_AGE", str(3 * 24 * 3600)))  # старше — не воскрешаем
TG_RECONCILE_SIG = 90  # сколько первых символов текста поста сверяем с сообщением канала
# 6.50: сверка больше не выключается навсегда. После первого полного возврата она каждый заход
# «по-тихому» проверяет только то, что помечено увиденным совсем недавно (TG_HEAL_WINDOW секунд):
# если пост так и не доехал в канал — вернём (не больше TG_HEAL_MAX_TRIES раз на пост).
TG_HEAL_WINDOW = float(os.environ.get("TG_HEAL_WINDOW", str(6 * 3600)))
TG_HEAL_MAX_TRIES = 2


def _tg_norm_text(text: str) -> str:
    """Текст для сверки: без разницы в пробелах и переносах."""
    return " ".join((text or "").split())


def _tg_text_in_message(text: str, message: str) -> bool:
    """6.49: подпись поста уже есть в тексте сообщения канала? Сообщение начинается с подписи поста
    (к ней могла дописаться ссылка на видео). Для коротких подписей — по границе слова,
    чтобы «пост 1» не считался найденным в «пост 10»."""
    if not text or not message:
        return False
    if len(text) > TG_RECONCILE_SIG:
        return message.startswith(text[:TG_RECONCILE_SIG])
    if not message.startswith(text):
        return False
    if len(message) == len(text):
        return True
    nxt = message[len(text)]
    return not (nxt.isalnum() or nxt == "_")


def _tg_reconcile_lost(conn: sqlite3.Connection, src, posts: List[dict],
                       known: set, now: int) -> int:
    """6.49: посты из окна t.me/s, помеченные увиденными, но отсутствующие в канале, снова становятся
    «новыми» — заход сразу положит их в канал (старые выше, свежие ниже).

    Один раз на источник (метка в settings). «Уже в канале» — если в сообщениях канала есть текст,
    содержащий начало подписи поста (первые TG_RECONCILE_SIG символов без пробелов); так же сходятся
    посты, опубликованные до 6.43 без tg_source, и посты с дописанной ссылкой на видео.
    Пост без подписи (только вложение) не трогаем: проверить нечем, а дубль хуже пропуска.
    Старше TG_RECONCILE_MAX_AGE суток не воскрешаем — лента не должна начинаться с древностей.
    Возвращает, сколько постов возвращено.
    """
    name = src["source"]
    chat_id = src["chat_id"]
    channel_key = src["channel_key"]
    mark = f"{TG_RECONCILE_MARK}:{channel_key}:{name.lower()}"
    full = conn.execute("SELECT 1 FROM settings WHERE key = ?", (mark,)).fetchone() is None
    marks: dict = {}
    if not full:
        # 6.50: недавно помеченные увиденными — когда именно (чтобы не трогать старое)
        marks = {r["url"]: int(r["created_at"] or 0) for r in conn.execute(
            "SELECT url, created_at FROM feed_items WHERE chat_id = ?", (chat_id,)).fetchall()}
    texts = [_tg_norm_text(r["text"]) for r in conn.execute(
        "SELECT text FROM messages WHERE chat_id = ?", (chat_id,)).fetchall()]
    restored = 0
    for post in posts:
        post_key = f"{post['url']}#{channel_key}"
        if post_key not in known:
            continue
        if not full and marks.get(post_key, 0) < now - TG_HEAL_WINDOW:
            continue  # помечено давно — это не «только что потеряли»
        if post.get("ts") and now - int(post["ts"]) > TG_RECONCILE_MAX_AGE:
            continue
        text = _tg_norm_text(post.get("text") or "")
        if not text:
            continue
        if any(_tg_text_in_message(text, t) for t in texts):
            continue  # уже есть в канале
        if not full:
            # 6.50: не зацикливаемся — один пост чиним не больше TG_HEAL_MAX_TRIES раз
            tries_key = f"tg_heal_try:{chat_id}:{post_key}"
            tries_row = conn.execute("SELECT value FROM settings WHERE key = ?", (tries_key,)).fetchone()
            tries = int(tries_row["value"]) if tries_row else 0
            if tries >= TG_HEAL_MAX_TRIES:
                continue
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                         (tries_key, str(tries + 1)))
        for key in [post_key] + [u for u in list(known) if u.startswith(post_key + "#m")]:
            conn.execute("DELETE FROM feed_items WHERE chat_id = ? AND url = ?", (chat_id, key))
            known.discard(key)
        restored += 1
    if full:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (mark, str(now)))
    return restored


def _tg_process_sources(sources) -> int:
    """Пройтись по выбранным строкам tg_sources и положить новые посты в их каналы.
    Вызывается только под замком канала (или каналов): так два одновременных захода не задублируют посты."""
    posted = 0
    for src in sources:
        name = src["source"]
        src_started = time.time()
        _TG_CYCLE_INFO["source"] = name
        now = int(time.time())
        # 6.51: t.me/s, а если сервер не смог до него достучаться — те же посты через RSS-мост (_tg_fetch_posts)
        posts, error = _tg_fetch_posts(name)
        payloads: List[dict] = []
        with closing(db()) as conn, conn:
            if error is None:
                chat_id = src["chat_id"]
                known = {r["url"] for r in conn.execute(
                    "SELECT url FROM feed_items WHERE chat_id = ?", (chat_id,)).fetchall()}
                prefix = f"https://t.me/{name.lower()}/"
                seen_before = any(u.startswith(prefix) for u in known)
                # 6.49: один раз на источник — вернуть посты, которые прежние версии пометили увиденными
                # (лимит «3 поста за заход»), но в канал так и не положили.
                if _tg_reconcile_lost(conn, src, posts, known, now):
                    known = {r["url"] for r in conn.execute(
                        "SELECT url FROM feed_items WHERE chat_id = ?", (chat_id,)).fetchall()}
                unseen = [p for p in posts
                          if f"{p['url']}#{src['channel_key']}" not in known]
                # 6.48: первый заход по источнику — берём FEED_FIRST_LIMIT самых свежих постов окна,
                # а древний хвост окна помечаем увиденным (лента не должна начинаться с древностей).
                # На повторных заходах в канал идут ВСЕ новые посты из окна превью t.me/s, по порядку
                # (старые выше, свежие ниже). Раньше и здесь резалось до FEED_CYCLE_LIMIT = 3 постов за заход,
                # а всё, что не влезло, помечалось увиденным НАВСЕГДА: при всплеске публикаций в канал
                # попадали только 3 последних, остальные свежие посты молча терялись —
                # «нажимаю обновить канал, а новые посты не добавляются».
                if not seen_before and len(unseen) > FEED_FIRST_LIMIT:
                    skipped = unseen[:-FEED_FIRST_LIMIT]
                    to_post = unseen[-FEED_FIRST_LIMIT:]
                else:
                    skipped, to_post = [], unseen
                for post in skipped:
                    # 6.50: хвост истории помечаем «старьём» (created_at = 0): тихая сверка чинит только
                    # то, что помечено увиденным недавно, — древний хвост первого захода так и не вернётся.
                    conn.execute(
                        "INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                        (f"{post['url']}#{src['channel_key']}", chat_id, 0))
                # 6.50: отпускаем блокировку записи до скачивания вложений и ограничиваем заход по
                # источнику по времени: длинная очередь (много видео) не должна держать базу и цикл часами.
                conn.commit()
                budget_end = (time.monotonic() + FEED_SOURCE_BUDGET) if FEED_SOURCE_BUDGET > 0 else None
                for post in to_post:
                    if _tg_should_stop(src_started, budget_end):
                        break
                    text = post.get("text") or ""
                    images = [u for u in (post.get("images") or []) if u]
                    if not images and post.get("image"):
                        images = [post["image"]]
                    video = post.get("video") or ""
                    # 6.40: все вложения поста по порядку: фото, видео (с кадром-превью), «кружки».
                    media = list(post.get("media") or [])
                    if not media:
                        if video:
                            media.append({"kind": "video", "url": video,
                                          "thumb": post.get("thumb") or ""})
                        for extra in images:
                            media.append({"kind": "photo", "url": extra, "thumb": ""})
                    # 6.38: пост без подписи, но с фото/видео — тоже публикуем.
                    if not text.strip() and not media:
                        continue
                    if _feed_blocked(src["channel_key"],
                                     {"title": "", "description": text}):
                        continue
                    post_key = f"{post['url']}#{src['channel_key']}"
                    # 6.43: альбом из Telegram (несколько фото/видео) — ОДИН пост-сообщение, как в источнике.
                    # Раньше каждое вложение приезжало отдельным сообщением. Теперь сначала скачиваем все
                    # вложения поста, потом кладём одно сообщение со всеми (таблица message_media).
                    todo: List[dict] = []
                    already = False   # часть вложений уже приехала в прошлый заход (пост старой версии)
                    for idx, item in enumerate(media):
                        item_url = item.get("url") or ""
                        thumb = item.get("thumb") or ""
                        if not item_url and not thumb:
                            continue
                        item_key = f"{post_key}#m{idx}"
                        if item_key in known:
                            already = True
                            continue
                        todo.append({"item": item, "item_key": item_key})
                    caption = "" if already else text   # подпись уже уехала с первым вложением
                    pending = False    # что-то не скачалось — повторим в следующий заход, альбом не режем
                    downloaded: List[str] = []
                    video_links: List[str] = []   # 6.47: видео, которого нет файлом, — ссылкой на пост в Telegram
                    for entry in todo:
                        item = entry["item"]
                        item_url = item.get("url") or ""
                        mid = None
                        if item.get("kind") == "video":
                            if not item_url:
                                # 6.47: t.me отдал только кадр-обложку («Media is too big», <video src> нет).
                                # Раньше кадр сохранялся как фото — видео в канале выглядело картинкой.
                                # Теперь картинку не подставляем: в подпись пойдёт ссылка на пост в Telegram.
                                video_links.append(post["url"])
                                continue
                            mid = _store_remote_media(conn, chat_id, src["created_by"],
                                                      item_url, now, video=True)
                        elif item_url:
                            mid = _store_remote_media(conn, chat_id, src["created_by"], item_url, now)
                        if mid:
                            downloaded.append(mid)
                            conn.commit()   # 6.50: не держим транзакцию, пока качаем следующее вложение
                            continue
                        # 6.41: вложение не скачалось — считаем попытку, пост НЕ помечаем опубликованным:
                        # в следующий заход недокачанные вложения попробуем снова.
                        row = conn.execute("SELECT attempts FROM feed_retries WHERE url = ?",
                                           (entry["item_key"],)).fetchone()
                        attempts = (row["attempts"] if row else 0) + 1
                        if attempts < FEED_MEDIA_RETRY_LIMIT:
                            pending = True
                            conn.execute(
                                "INSERT INTO feed_retries (url, chat_id, attempts, updated_at) "
                                "VALUES (?,?,?,?) ON CONFLICT(url) DO UPDATE SET "
                                "attempts = excluded.attempts, updated_at = excluded.updated_at",
                                (entry["item_key"], chat_id, attempts, now))
                        else:
                            # попытки кончились — сдаёмся по этому вложению и помечаем его обработанным
                            conn.execute(
                                "INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                                (entry["item_key"], chat_id, now))
                            conn.execute("DELETE FROM feed_retries WHERE url = ?", (entry["item_key"],))
                            if item.get("kind") == "video":
                                video_links.append(post["url"])   # 6.47: видео так и не скачалось — ссылкой
                    conn.commit()   # 6.50: скачанное уже в базе — дальше идём без блокировки записи
                    if pending:
                        # 6.43: альбом не публикуем по частям — ждём, пока докачается всё вложение поста;
                        # уже скачанное (без сообщения) убираем, чтобы не висело сиротой и не дублировалось
                        for mid in downloaded:
                            conn.execute("DELETE FROM media WHERE id = ?", (mid,))
                            _remove_media_file(mid)
                        continue
                    if video_links:
                        # 6.47: вместо кадра-картинки — ссылка на пост, где видео открывается
                        caption = _feed_with_video_links(caption, video_links)
                    payload = None
                    if downloaded:
                        # одно сообщение со ВСЕМИ вложениями поста — альбом, как в источнике
                        payload = _post_to_channel(conn, chat_id, src["created_by"],
                                                   caption, "", now, album=downloaded,
                                                   tg_source=name)
                    elif caption.strip():
                        # вложений не было (или они окончательно не скачались) — хотя бы подпись
                        payload = _post_to_channel(conn, chat_id, src["created_by"],
                                                   caption, "", now, tg_source=name)
                    if payload:
                        payloads.append(payload)
                        for entry in todo:
                            conn.execute("DELETE FROM feed_retries WHERE url = ?", (entry["item_key"],))
                    conn.execute(
                        "INSERT OR IGNORE INTO feed_items (url, chat_id, created_at) VALUES (?,?,?)",
                        (post_key, chat_id, now))
                    conn.commit()   # 6.50: каждый пост — своя транзакция
            conn.execute("UPDATE tg_sources SET last_check = ?, last_error = ? WHERE id = ?",
                         (now, error, src["sid"]))
        posted += len(payloads)
        if payloads:
            _announce_channel_posts(src["chat_id"], src["title"], payloads)
    return posted


def _tg_cycle(channel_key: Optional[str] = None, wait: float = 0.0) -> int:
    """Один заход по tg_sources: новые посты канала Telegram — в выбранный тематический канал.

    6.37: channel_key — проверить ТОЛЬКО источники одного тематического канала (ручной заход), не трогая остальные.
    wait — сколько секунд ждать, если ЭТОТ канал уже проверяется (0 — не ждать, выйти сразу).
    Без channel_key — полный фоновый заход по всем каналам (ждёт глобальный _TG_LOCK, как и раньше);
    если какой-то канал прямо сейчас проверяет ручное обновление — этот канал пропускается.
    """
    if channel_key:
        lock = _tg_channel_lock(channel_key)
        if wait > 0:
            if not lock.acquire(timeout=wait):
                return 0
        elif not lock.acquire(blocking=False):
            return 0
        try:
            return _tg_process_sources(_tg_sources_for(channel_key))
        finally:
            lock.release()
    if not _TG_LOCK.acquire(blocking=False):
        return 0
    posted = 0
    try:
        groups: dict = {}
        for src in _tg_sources_for(None):
            groups.setdefault(src["channel_key"], []).append(src)
        for key, rows in groups.items():
            lock = _tg_channel_lock(key)
            if not lock.acquire(blocking=False):
                continue  # этот канал прямо сейчас проверяет ручное обновление — фону его не трогаем
            try:
                posted += _tg_process_sources(rows)
            finally:
                lock.release()
    finally:
        _TG_LOCK.release()
    return posted


def _tg_manual_refresh(channel_key: str, wait: float) -> dict:
    """6.37: ручное обновление ОДНОГО канала. Проверяет только его Telegram-источники и не ждёт глобальный
    фоновый цикл. Возвращает {posted, busy, pending, error}:
      busy    — канал прямо сейчас уже проверяется (фоном или прошлым нажатием), второй раз не лезем;
      pending — Telegram отвечает дольше wait: поток доработает сам, новые посты придут в канал и по WebSocket.
    """
    result: dict = {"posted": 0, "busy": False, "pending": False, "error": None}
    lock = _tg_channel_lock(channel_key)
    if lock.busy():
        result["busy"] = True
        return result
    done = threading.Event()

    def run() -> None:
        # 6.50: замок с владельцем — берём и отпускаем в одном и том же потоке
        if not lock.acquire(blocking=False):
            result["busy"] = True
            done.set()
            return
        try:
            result["posted"] = _tg_process_sources(_tg_sources_for(channel_key))
        except Exception as exc:  # noqa: BLE001 — любой сбой не должен оставлять канал «в проверке»
            result["error"] = str(exc) or exc.__class__.__name__
        finally:
            try:
                lock.release()
            finally:
                done.set()

    threading.Thread(target=run, name=f"syndicate-tg-refresh-{channel_key}", daemon=True).start()
    if not done.wait(wait):
        result["pending"] = True
    return result


_MAIN_LOOP: Optional[asyncio.AbstractEventLoop] = None
_FEED_THREAD: Optional[threading.Thread] = None
_CHANNEL_CLEANUP_LOCK = threading.Lock()
_CHANNEL_CLEANUP_THREAD: Optional[threading.Thread] = None
_CHANNELS_CLEANED_KEY = "channels_cleaned_at"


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
        began = time.time()
        _TG_CYCLE_INFO["started_at"] = int(began)
        _TG_CYCLE_INFO["channel"] = "все"
        _TG_CYCLE_INFO["source"] = None
        try:
            _tg_cycle()
        except Exception as exc:
            print(f"[каналы] Telegram-каналы не обновились: {exc}", flush=True)
        finally:
            _TG_CYCLE_INFO["finished_at"] = int(time.time())
            _TG_CYCLE_INFO["last_secs"] = int(time.time() - began)
        time.sleep(FEED_INTERVAL)


_FEED_WATCHDOG_THREAD: Optional[threading.Thread] = None


def _feed_watchdog_start() -> None:
    global _FEED_WATCHDOG_THREAD
    if _FEED_WATCHDOG_THREAD is None or not _FEED_WATCHDOG_THREAD.is_alive():
        _FEED_WATCHDOG_THREAD = threading.Thread(target=_feed_watchdog,
                                                 name="syndicate-feeds-wd", daemon=True)
        _FEED_WATCHDOG_THREAD.start()


def _feed_watchdog() -> None:
    """6.50: сторож фонового обновления Telegram-каналов.

    Зачем: если поток обновления завис (например, на скачивании вложения из t.me) или умер,
    каналы перестают обновляться молча — «последний пост был в 3:41, и больше ничего».
    Сторож раз в FEED_WATCHDOG_INTERVAL секунд:
      * перезапускает поток обновления, если тот умер;
      * снимает замок (общий цикл или канал), который держат дольше FEED_STUCK_SECS, и запускает
        новый заход: зависший поток после снятия замка сам досрочно выходит из публикации
        (см. _tg_should_stop), а новый заход забирает новые посты.
    """
    while True:
        time.sleep(FEED_WATCHDOG_INTERVAL)
        try:
            _feed_watchdog_pass()
        except Exception as exc:  # noqa: BLE001 — сторож сам не должен умирать
            print(f"[каналы] сторож обновления: {exc}", flush=True)


def _feed_watchdog_pass() -> None:
    """6.50: один обход сторожа (вынесен отдельно — его же проверяет тест)."""
    global _FEED_THREAD, _TG_ABORT_AT
    if _FEED_THREAD is None or not _FEED_THREAD.is_alive():
        _FEED_THREAD = threading.Thread(target=_feed_scheduler, name="syndicate-feeds", daemon=True)
        _FEED_THREAD.start()
        print("[каналы] поток обновления не работал — перезапущен", flush=True)
    stuck_channels = [key for key, lock in list(_TG_CHANNEL_LOCKS.items())
                      if lock.held_for() > FEED_STUCK_SECS]
    cycle_stuck = _TG_LOCK.held_for() > FEED_STUCK_SECS
    if cycle_stuck or stuck_channels:
        _TG_ABORT_AT = time.time()
        if cycle_stuck:
            _TG_LOCK.force_release()
        for key in stuck_channels:
            _TG_CHANNEL_LOCKS[key].force_release()
        names = (["общий цикл"] if cycle_stuck else []) + stuck_channels
        print(f"[каналы] обновление зависло ({', '.join(names)}) дольше "
              f"{int(FEED_STUCK_SECS)} с — снимаю замок и запускаю заход заново", flush=True)
        threading.Thread(target=_tg_cycle, name="syndicate-tg-sync", daemon=True).start()


def _tg_feed_status() -> dict:
    """6.50: что сейчас делает фоновое обновление — для админки и /healthz."""
    thread = _FEED_THREAD
    return {
        "thread": bool(thread is not None and thread.is_alive()),
        "interval": FEED_INTERVAL,
        "started_at": _TG_CYCLE_INFO.get("started_at", 0),
        "finished_at": _TG_CYCLE_INFO.get("finished_at", 0),
        "last_secs": _TG_CYCLE_INFO.get("last_secs", 0),
        "channel": _TG_CYCLE_INFO.get("channel"),
        "source": _TG_CYCLE_INFO.get("source"),
        "held_sec": int(_TG_LOCK.held_for()),
        "channels_busy": {k: int(v.held_for()) for k, v in list(_TG_CHANNEL_LOCKS.items())
                          if v.held_for() > 0},
        "stuck_after": int(FEED_STUCK_SECS),
    }


# ---- 6.38: чистка постов тематических каналов (раз в неделю всё старше CHANNEL_RETENTION_DAYS дней)

def _purge_channel_posts(now: Optional[int] = None, retention_days: Optional[float] = None) -> dict:
    """Удалить посты тематических каналов старше срока хранения (по умолчанию 7 дней).

    Чистим только тематические каналы (is_channel = 1 И channel_key задан): личные чаты и обычные группы
    не трогаем. Вместе с постом уходят его реакции, скрытия, закрепление и файл вложения.
    feed_items остаётся — чтобы уже опубликованный старый пост не приехал в канал повторно.
    Возвращает {chat_id: сколько постов удалено}.
    """
    now = int(now if now is not None else time.time())
    days = CHANNEL_RETENTION_DAYS if retention_days is None else retention_days
    cutoff = int(now - days * 24 * 60 * 60)
    removed: dict = {}
    with closing(db()) as conn, conn:
        channels = conn.execute(
            "SELECT id FROM chats WHERE is_channel = 1 AND channel_key IS NOT NULL ORDER BY id").fetchall()
        for ch in channels:
            chat_id = ch["id"]
            rows = conn.execute(
                "SELECT id, media_id FROM messages WHERE chat_id = ? AND created_at < ?",
                (chat_id, cutoff)).fetchall()
            ids = [r["id"] for r in rows]
            if not ids:
                continue
            media_ids = [r["media_id"] for r in rows if r["media_id"]]
            # 6.43: у поста-альбома вложений несколько — чистим и их тоже
            extra_media = [r["media_id"] for r in conn.execute(
                "SELECT mm.media_id FROM message_media mm JOIN messages m ON m.id = mm.message_id "
                "WHERE m.chat_id = ? AND m.created_at < ?", (chat_id, cutoff)).fetchall()]
            media_ids = list(dict.fromkeys(media_ids + extra_media))
            for i in range(0, len(ids), 400):
                chunk = ids[i:i + 400]
                marks = ",".join("?" * len(chunk))
                conn.execute(f"UPDATE messages SET reply_to = NULL WHERE reply_to IN ({marks})", chunk)
                conn.execute(f"DELETE FROM message_reactions WHERE message_id IN ({marks})", chunk)
                conn.execute(f"DELETE FROM message_hidden WHERE message_id IN ({marks})", chunk)
                conn.execute(f"DELETE FROM pinned_messages WHERE message_id IN ({marks})", chunk)
                conn.execute(f"DELETE FROM messages WHERE id IN ({marks})", chunk)
            for i in range(0, len(media_ids), 400):
                chunk = media_ids[i:i + 400]
                marks = ",".join("?" * len(chunk))
                conn.execute(f"DELETE FROM media WHERE id IN ({marks})", chunk)
            for mid in media_ids:
                _remove_media_file(mid)
            removed[chat_id] = len(ids)
    return removed


def _announce_channel_cleaned(chat_id: int) -> None:
    """Открытым у подписчиков клиентам канала: старые посты вычищены — перечитайте ленту."""
    loop = _MAIN_LOOP
    if loop is None:
        return

    async def announce() -> None:
        with closing(db()) as conn:
            members = chat_member_ids(conn, chat_id)
        await hub.broadcast(members, {"type": "channel_cleaned", "chat_id": chat_id})
    try:
        asyncio.run_coroutine_threadsafe(announce(), loop)
    except RuntimeError:
        pass


def _channel_cleanup_once_if_due(force: bool = False, now: Optional[int] = None) -> int:
    """Раз в CHANNEL_CLEANUP_INTERVAL секунд (по умолчанию неделя) вычистить посты тематических каналов
    старше CHANNEL_RETENTION_DAYS дней (по умолчанию 7). Время последней чистки — в settings.
    force=True — чистить, не глядя на расписание (ручной запуск, тесты). Возвращает число удалённых постов.
    """
    if not CHANNEL_CLEANUP_ENABLED:
        return 0
    if not _CHANNEL_CLEANUP_LOCK.acquire(blocking=False):
        return 0
    try:
        now = int(now if now is not None else time.time())
        with closing(db()) as conn:
            raw = _setting(conn, _CHANNELS_CLEANED_KEY)
        try:
            last = int(raw or 0)
        except ValueError:
            last = 0
        # Первый запуск (last == 0) чистит сразу: старые посты не должны ждать ещё неделю.
        if not force and last and now - last < CHANNEL_CLEANUP_INTERVAL:
            return 0
        removed = _purge_channel_posts(now)
        with closing(db()) as conn, conn:
            _set_setting(conn, _CHANNELS_CLEANED_KEY, str(now))
        total = sum(removed.values())
        if total:
            print(f"[каналы] чистка постов старше {CHANNEL_RETENTION_DAYS:g} дн.: удалено {total} в {len(removed)} каналах",
                  flush=True)
            for chat_id in removed:
                _announce_channel_cleaned(chat_id)
        return total
    finally:
        _CHANNEL_CLEANUP_LOCK.release()


def _channel_cleanup_scheduler() -> None:
    time.sleep(15)
    while True:
        try:
            _channel_cleanup_once_if_due()
        except Exception as exc:  # noqa: BLE001 — фоновый поток не должен падать
            print(f"[каналы] чистка не удалась: {exc}", flush=True)
        time.sleep(30 * 60)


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
def start_channel_cleanup_scheduler() -> None:
    global _CHANNEL_CLEANUP_THREAD
    if _CHANNEL_CLEANUP_THREAD is None or not _CHANNEL_CLEANUP_THREAD.is_alive():
        _CHANNEL_CLEANUP_THREAD = threading.Thread(target=_channel_cleanup_scheduler,
                                                   name="syndicate-channel-cleanup", daemon=True)
        _CHANNEL_CLEANUP_THREAD.start()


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
    _feed_watchdog_start()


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
            "feed_finished": _TG_CYCLE_INFO.get("finished_at", 0),
            "feed_held": int(_TG_LOCK.held_for()),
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
            "created_at, last_seen, is_admin) VALUES (?,?,?,?,?,?,?)",
            (username, display, password_hash,
             PALETTE[secrets.randbelow(len(PALETTE))], now, now,
             1 if username.lower() in ADMIN_USERNAMES else 0))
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


@app.post("/api/me/password")
async def change_my_password(data: PasswordChangeIn, user=Depends(current_user)):
    """6.58: сменить свой пароль. Текущий пароль — обязательное подтверждение,
    чтобы чужой человек за открытым телефоном не переставил пароль молча."""
    ok = await asyncio.to_thread(verify_password, data.current_password, user["password_hash"])
    if not ok:
        raise HTTPException(403, "\u0422\u0435\u043a\u0443\u0449\u0438\u0439 \u043f\u0430\u0440\u043e\u043b\u044c \u043d\u0435\u0432\u0435\u0440\u043d\u044b\u0439")
    if data.current_password == data.new_password:
        raise HTTPException(400, "\u041d\u043e\u0432\u044b\u0439 \u043f\u0430\u0440\u043e\u043b\u044c \u0441\u043e\u0432\u043f\u0430\u0434\u0430\u0435\u0442 \u0441 \u0442\u0435\u043a\u0443\u0449\u0438\u043c \u2014 \u043f\u0440\u0438\u0434\u0443\u043c\u0430\u0439 \u0434\u0440\u0443\u0433\u043e\u0439")
    password_hash = await asyncio.to_thread(hash_password, data.new_password)
    with closing(db()) as conn, conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                     (password_hash, user["id"]))
    return {"ok": True}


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


@app.get("/api/channel-avatar/{key}")
def get_channel_avatar(key: str):
    """Герб тематического канала: вектор в стиле приложения. Публично, как и остальные аватарки."""
    svg = channel_avatar_svg(key)
    if svg is None:
        raise HTTPException(404, "Нет такого канала")
    return Response(content=svg, media_type="image/svg+xml",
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
    is_video = mime.startswith("video/")
    is_audio = mime.startswith("audio/")   # 6.58: голосовые — inline, <audio> играет сразу
    # Чужой HTML/SVG под видом «файла» не должен открываться в нашем домене:
    # всё, что не картинка и не видео, отдаём только как скачиваемый файл.
    # 6.38: видео (mp4/webm — мы сами определили тип по байтам) отдаём inline: <video> проигрывает его
    # прямо в ленте; перемотка идёт Range-запросами, их FileResponse обрабатывает сам.
    headers = {"Cache-Control": "private, max-age=31536000, immutable"}
    if (is_image or is_video or is_audio) and not download:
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
                "SELECT cm.chat_id AS chat_id, cm.role AS member_role, cm.last_read_id AS member_last_read, u.* FROM chat_members cm "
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

        # 6.58: в личке — до какого сообщения дочитал собеседник (галочки «прочитано» на клиенте)
        peer_read = {}
        for r in rows:
            if r["type"] != "direct":
                continue
            for m in members.get(r["id"], []):
                if m["id"] != me_id:
                    peer_read[r["id"]] = m["member_last_read"] or 0

        photos = _avatar_ids()
        group_photos = _group_avatar_ids()
        sources_by_key = {r["channel_key"]: r["c"] for r in conn.execute(
            "SELECT channel_key, COUNT(*) AS c FROM tg_sources WHERE enabled = 1 GROUP BY channel_key").fetchall()}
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
                "channel_owner_id": _channel_owner(row),
                "is_official_channel": bool(row["is_channel"]) and _channel_owner(row) is None,
                "is_personal_channel": bool(row["is_channel"]) and _channel_owner(row) is not None,
                "channel_sources": sources_by_key.get(row["channel_key"], 0) if row["is_channel"] else 0,
                "created_by": row["created_by"],
                "avatar": chat_avatar_url(row, cid in group_photos),
                "members": [dict(user_public(m, photos), role=m["member_role"]) for m in mem],
                "my_role": next((m["member_role"] for m in mem if m["id"] == me_id), "member"),
                "pinned_message_id": row["pinned_message_id"] if "pinned_message_id" in row.keys() else None,
                "last_message": last_by_chat.get(cid),
                "unread": unread.get(cid, 0),
                "last_read_id": row["my_last_read"] or 0,
                "peer_last_read_id": peer_read.get(cid) if row["type"] == "direct" else None,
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
    """6.58: чат с самим собой — «Избранное» (заметки себе); раньше был запрещён."""
    self_chat = other_id == user["id"]
    key = (f"{user['id']}:{user['id']}" if self_chat
           else f"{min(user['id'], other_id)}:{max(user['id'], other_id)}")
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
            for uid in {user["id"], other_id}:
                conn.execute(
                    "INSERT INTO chat_members (chat_id, user_id, role, joined_at) "
                    "VALUES (?,?,?,?)", (chat_id, uid, "member", now))
        else:
            chat_id = chat["id"]
        payload = chat_payload(conn, chat_id, user["id"])
    created = chat is None
    with closing(db()) as conn:
        for uid in {user["id"], other_id}:
            await hub.send(uid, {"type": "chat_upsert",
                                 "chat": chat_payload(conn, chat_id, uid)})
    if created and not self_chat:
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


# ---------------------------------------------------------------- 6.44: превью ссылок

LINK_PREVIEW_TTL = 7 * 24 * 3600
LINK_PREVIEW_MAX_BYTES = 180_000


def _lp_public_url(url: str) -> bool:
    """Можно ли серверу сходить по этой ссылке: только http(s) и только публичный адрес.

    Ссылку присылает пользователь, а качает страницу сервер — поэтому localhost, 127.*, 10.*,
    192.168.*, 169.254.* и прочие внутренние адреса запрещены (иначе через превью можно
    было бы ходить во внутреннюю сеть)."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        except ValueError:
            return False
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            return False
    return True


class _LPRedirect(urllib.request.HTTPRedirectHandler):
    """Редирект разрешаем только туда, куда можно было бы сходить и напрямую."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _lp_public_url(newurl):
            raise urllib.error.HTTPError(newurl, code, "redirect to non-public address", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _LParser(HTMLParser):
    """Достаёт из HTML <title> и мета-теги og: / twitter: / description."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict = {}
        self.title = ""
        self._in_title = False
        self._buf: list = []

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            a = {k.lower(): (v or "") for k, v in attrs}
            key = (a.get("property") or a.get("name") or "").strip().lower()
            if key and key not in self.meta:
                self.meta[key] = (a.get("content") or "").strip()
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = " ".join("".join(self._buf).split())

    def handle_data(self, data):
        if self._in_title:
            self._buf.append(data)


def _lp_clean(value, limit: int = 300) -> str:
    return " ".join(str(value or "").split())[:limit]


def _lp_parse(html: str, base_url: str) -> dict:
    p = _LParser()
    try:
        p.feed(html)
    except Exception:
        pass
    meta = p.meta

    def pick(*keys: str) -> str:
        for key in keys:
            val = _lp_clean(meta.get(key, ""))
            if val:
                return val
        return ""

    title = pick("og:title", "twitter:title") or _lp_clean(p.title, 200)
    description = pick("og:description", "twitter:description", "description")
    site = pick("og:site_name")[:60]
    image = (meta.get("og:image") or meta.get("twitter:image") or "").strip()
    if image:
        image = urllib.parse.urljoin(base_url, image)
        if not image.lower().startswith(("http://", "https://")):
            image = ""
    return {"title": title[:200], "description": description[:400], "image": image[:1000], "site": site}


def _lp_fetch(url: str) -> Optional[dict]:
    """Скачать страницу и вытащить превью. None — не получилось (сайт не ответил / это не HTML)."""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; Syndicate link preview)",
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
        "Accept-Language": "ru,en;q=0.8",
    })
    opener = urllib.request.build_opener(_LPRedirect)
    try:
        with opener.open(req, timeout=6) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if ctype and "html" not in ctype:
                return None
            raw = resp.read(LINK_PREVIEW_MAX_BYTES)
            charset = resp.headers.get_content_charset() or "utf-8"
    except Exception:
        return None
    try:
        html = raw.decode(charset, errors="ignore")
    except LookupError:
        html = raw.decode("utf-8", errors="ignore")
    return _lp_parse(html, url)


def _lp_row(row) -> dict:
    return {"url": row["url"], "title": row["title"], "description": row["description"],
            "image": row["image"], "site": row["site"], "ok": bool(row["ok"])}


@app.get("/api/link-preview")
def link_preview(url: str, user=Depends(current_user)):
    """6.44: карточка ссылки для сообщения — заголовок, описание, картинка (og:-теги).

    Ответ кешируется в link_previews на неделю, включая неудачу (ok: false): иначе один и тот же
    недоступный сайт дёргался бы на каждое сообщение."""
    url = (url or "").strip()
    if len(url) > 2048 or not url.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "Нужна ссылка http:// или https://")
    now = int(time.time())
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM link_previews WHERE url = ?", (url,)).fetchone()
        if row is not None and now - int(row["fetched_at"]) < LINK_PREVIEW_TTL:
            return _lp_row(row)
    if not _lp_public_url(url):
        return {"url": url, "title": "", "description": "", "image": "", "site": "", "ok": False}
    data = _lp_fetch(url)
    ok = bool(data and (data["title"] or data["description"] or data["image"]))
    value = data if ok else {"title": "", "description": "", "image": "", "site": ""}
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO link_previews (url, title, description, image, site, ok, fetched_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (url, value["title"], value["description"], value["image"], value["site"],
             1 if ok else 0, now))
    return {"url": url, "title": value["title"], "description": value["description"],
            "image": value["image"], "site": value["site"], "ok": ok}


@app.get("/api/chats/{chat_id}/export")
async def export_chat(chat_id: int, format: str = "txt", user=Depends(current_user)):
    """6.44: выгрузить переписку чата одним файлом.

    txt — человекочитаемый текст («[дата] Автор: сообщение»), json — те же сообщения, что отдаёт
    /api/chats/{id}/messages. Скрытое «у себя» в выгрузку не попадает.
    Файл отдаётся вложением: в браузере скачивается сам, в APK — через тот же мост saveFile,
    что и медиа (ссылка с токеном в query, как у /api/media)."""
    with closing(db()) as conn:
        member = conn.execute(
            "SELECT role FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if chat is None:
            raise HTTPException(404, "Чат не найден")
        if chat["type"] == "direct":
            other = conn.execute(
                "SELECT u.display_name FROM chat_members cm JOIN users u ON u.id = cm.user_id "
                "WHERE cm.chat_id = ? AND cm.user_id != ?", (chat_id, user["id"])).fetchone()
            title = other["display_name"] if other else "Личный чат"
        else:
            title = chat["title"] or ("Канал" if chat["is_channel"] else "Группа")
        hidden_up_to = chat_hidden_up_to(conn, chat_id, user["id"])
        rows = conn.execute(
            "SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color, "
            "u.avatar_ver AS author_avatar_ver FROM messages msg JOIN users u ON u.id = msg.user_id "
            "WHERE msg.chat_id = ? AND msg.id > ? "
            "AND NOT EXISTS (SELECT 1 FROM message_hidden mh WHERE mh.message_id = msg.id AND mh.user_id = ?) "
            "ORDER BY msg.id ASC LIMIT 5000", (chat_id, hidden_up_to, user["id"])).fetchall()
        msgs = public_messages(conn, rows)
    now = int(time.time())
    if format == "json":
        return {"chat": {"id": chat["id"], "type": chat["type"], "title": title,
                          "is_channel": bool(chat["is_channel"])},
                "exported_at": now, "messages": msgs}
    lines = [f"Переписка «{title}»",
             f"Синдикат · выгружено {time.strftime('%d.%m.%Y %H:%M', time.localtime(now))} · сообщений: {len(msgs)}",
             ""]
    for m in msgs:
        body = (m.get("text") or "").strip()
        tags = []
        for md in (m.get("media_list") or []):
            kind = md.get("kind")
            if kind == "video": tags.append("[видео]")
            elif kind == "file": tags.append(f"[файл: {md.get('name') or 'файл'}]")
            else: tags.append("[фото]")
        if tags:
            body = (body + " " if body else "") + " ".join(tags)
        who = m.get("author_name") or "?"
        ts = time.strftime("%d.%m.%Y %H:%M", time.localtime(m.get("created_at") or 0))
        lines.append(f"[{ts}] {who}: {body}")
        reply = m.get("reply_to")
        if reply:
            rtext = " ".join((reply.get("text") or "").split())[:120]
            lines.append(f"    ↪ в ответ на {reply.get('author_name') or '?'}: {rtext}")
    text = "\n".join(lines) + "\n"
    safe_title = re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_")[:60] or "chat"
    fname = f"chat-{safe_title}-{time.strftime('%Y%m%d-%H%M', time.localtime(now))}.txt"
    resp = Response(content=text, media_type="text/plain; charset=utf-8")
    resp.headers["Content-Disposition"] = (
        "attachment; filename=\"export.txt\"; filename*=UTF-8''" + urllib.parse.quote(fname))
    return resp


@app.post("/api/chats/{chat_id}/refresh")
async def refresh_channel(chat_id: int, user=Depends(current_user)):
    """6.36–6.37: обновить тематический канал вручную — проверить ТОЛЬКО его Telegram-источники прямо сейчас.

    Не ждёт фоновый цикл (тот обновляет все каналы сразу) и не запускает обновление других каналов:
    у каждого канала свой замок, а ручной заход проверяет лишь правила этого канала.
    Ответ ограничен по времени CHANNEL_REFRESH_WAIT секунд: если Telegram отвечает медленнее, отдаём
    pending=True («проверка идёт в фоне»), поток доработает сам и посты придут в канал через WebSocket.
    """
    with closing(db()) as conn:
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        chat = conn.execute(
            "SELECT channel_key FROM chats WHERE id = ? AND is_channel = 1", (chat_id,)).fetchone()
        sources = 0
        if chat is not None and chat["channel_key"]:
            sources = conn.execute(
                "SELECT COUNT(*) AS c FROM tg_sources WHERE channel_key = ? AND enabled = 1",
                (chat["channel_key"],)).fetchone()["c"]
    if chat is None or not chat["channel_key"]:
        raise HTTPException(400, "Обновлять вручную можно только тематические каналы")
    key = chat["channel_key"]
    now = time.time()
    with _TG_REFRESH_LOCK:
        left = CHANNEL_REFRESH_COOLDOWN - (now - _TG_REFRESH_AT.get(key, 0.0))
        if left > 0:
            return {"ok": True, "posted": 0, "sources": sources, "cooldown": int(left) + 1,
                    "busy": False, "pending": False}
    if not sources:
        return {"ok": True, "posted": 0, "sources": 0, "cooldown": 0, "busy": False, "pending": False}
    result = await asyncio.to_thread(_tg_manual_refresh, key, CHANNEL_REFRESH_WAIT)
    if result["busy"]:
        # Канал уже проверяется (фоном или прошлым нажатием) — второй раз не лезем и паузу не ставим.
        return {"ok": True, "posted": 0, "sources": sources, "cooldown": 0,
                "busy": True, "pending": False}
    with _TG_REFRESH_LOCK:
        _TG_REFRESH_AT[key] = time.time()
    if result["error"]:
        raise HTTPException(502, "Канал не удалось проверить: " + result["error"])
    return {"ok": True, "posted": int(result["posted"] or 0), "sources": sources, "cooldown": 0,
            "busy": False, "pending": bool(result["pending"])}

def _message_row(conn: sqlite3.Connection, msg_id: int) -> sqlite3.Row:
    return conn.execute(
        "SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color, "
        "u.avatar_ver AS author_avatar_ver "
        "FROM messages msg JOIN users u ON u.id = msg.user_id WHERE msg.id = ?",
        (msg_id,)).fetchone()


def _message_payload(conn: sqlite3.Connection, msg_id: int) -> dict:
    row = _message_row(conn, msg_id)
    media = media_public(conn, row["media_id"])
    payload = _decorate_message(conn, message_public(
        row, reply_public(conn, row["reply_to"]), media))
    payload["media_list"] = _message_media_list(conn, msg_id, media)
    return payload


def _message_preview(text: str, media: Optional[dict]) -> str:
    """Короткий текст для списка чатов и push-уведомления."""
    if text:
        return text
    if media and media.get("kind") == "video":
        return "Видео"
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
                      voice: int = 0, user=Depends(current_user)):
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
    # 6.38: картинка, видео (mp4/webm/ogg) или файл — по содержимому, а не по расширению.
    mime = _media_mime(blob) or "application/octet-stream"
    if voice:
        # 6.58: голосовое из MediaRecorder. По байтам webm/ogg/mp4 — это тот же контейнер, что и видео,
        # но пользователь сказал «голосовое» — значит, аудио (иначе приедет видеоплеером).
        if blob[:4] == b"\x1a\x45\xdf\xa3":
            mime = "audio/webm"
        elif blob[:4] == b"OggS":
            mime = "audio/ogg"
        elif len(blob) >= 12 and blob[4:8] == b"ftyp":
            mime = "audio/mp4"
        elif blob[:3] == b"ID3" or blob[:2] == b"\xff\xfb":
            mime = "audio/mpeg"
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
        # 6.43: пересылаем ВСЕ вложения сообщения по порядку (альбом Telegram — несколько фото/видео)
        copied_ids: List[str] = []
        for src_media in _message_media_ids(conn, src["id"], src["media_id"]):
            m = conn.execute("SELECT * FROM media WHERE id = ?", (src_media,)).fetchone()
            src_path = _media_path(src_media)
            if m is None or not os.path.exists(src_path):
                continue
            new_id = secrets.token_hex(16)
            try:
                os.makedirs(MEDIA_DIR, exist_ok=True)
                shutil.copyfile(src_path, _media_path(new_id))
            except OSError as exc:
                raise HTTPException(500, f"Не удалось переслать вложение: {exc}")
            conn.execute(
                "INSERT INTO media (id, chat_id, user_id, mime, width, height, size, created_at, name) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (new_id, chat_id, user["id"], m["mime"], m["width"], m["height"],
                 m["size"], now, m["name"] if "name" in m.keys() else None))
            copied_ids.append(new_id)
        media_id = copied_ids[0] if copied_ids else None
        text = (src["text"] or "").strip()
        if not text and not media_id:
            raise HTTPException(400, "В сообщении нечего пересылать")
        cur = conn.execute(
            "INSERT INTO messages (chat_id, user_id, text, created_at, reply_to, media_id, forward_from) "
            "VALUES (?,?,?,?,?,?,?)",
            (chat_id, user["id"], text, now, None, media_id, src["author_name"]))
        msg_id = cur.lastrowid
        if len(copied_ids) > 1:
            for pos, mid in enumerate(copied_ids):
                conn.execute(
                    "INSERT INTO message_media (message_id, position, media_id) VALUES (?,?,?)",
                    (msg_id, pos, mid))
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
            media_kind = ("image" if mime.startswith("image/")
                          else ("video" if mime.startswith("video/") else ("file" if mime else None)))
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
    media_ids: List[str] = []
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, me_id)).fetchone()
        if not member and not user["is_admin"]:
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
            can_all = (msg["user_id"] == me_id or bool(user["is_admin"]) or (
                chat is not None and chat["type"] == "group" and chat["created_by"] == me_id))
            if not can_all:
                raise HTTPException(403, "Удалить у всех может автор, а в группе — ещё и её создатель")
            media_id = msg["media_id"]
            # 6.43: у поста-альбома вложений несколько — стираем все, а не только первое
            media_ids = _message_media_ids(conn, message_id, media_id)
            conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
            conn.execute("UPDATE messages SET reply_to = NULL WHERE reply_to = ?", (message_id,))
            for mid in media_ids:
                conn.execute("DELETE FROM media WHERE id = ?", (mid,))
    if scope == "all":
        for mid in media_ids:
            _remove_media_file(mid)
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
        if not member and not user["is_admin"]:
            raise HTTPException(403, "Нет доступа к этому чату")
        chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if chat is None:
            raise HTTPException(404, "Чат не найден")
        if chat["is_channel"] and _channel_owner(chat) is not None:
            # 6.39: личный канал — других участников нет: «у себя» и «у всех» одинаково стирают его целиком
            scope = "all"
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
            if chat["is_channel"] and _channel_owner(chat) is None and not user["is_admin"]:
                raise HTTPException(403, "Официальный канал администрации удалить нельзя")
            if chat["type"] != "direct" and chat["created_by"] != me_id and not user["is_admin"]:
                raise HTTPException(403, "Удалить группу у всех может только её создатель")
            if chat["is_channel"] and _channel_owner(chat) is not None and chat["channel_key"]:
                # 6.39: вместе с личным каналом убираем его Telegram-источники
                conn.execute("DELETE FROM tg_sources WHERE channel_key = ?", (chat["channel_key"],))
            conn.execute("DELETE FROM feed_items WHERE chat_id = ?", (chat_id,))
            conn.execute("DELETE FROM feed_retries WHERE chat_id = ?", (chat_id,))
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
        if chat["is_channel"] and _channel_owner(chat) == me_id:
            raise HTTPException(400, "Это твой личный канал — удали его целиком, если он не нужен")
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
        row = conn.execute("SELECT c.type, c.created_by, c.is_channel, c.channel_owner_id, m.role FROM chats c LEFT JOIN chat_members m "
                           "ON m.chat_id=c.id AND m.user_id=? WHERE c.id=?",
                           (user["id"], chat_id)).fetchone()
        if not row:
            raise HTTPException(404, "Чат не найден")
        if row["type"] != "group":
            raise HTTPException(400, "Это не группа")
        _official_channel_guard(row, user)   # 6.39: аватар официального канала администрации не меняем
        if row["role"] is None and not user["is_admin"]:
            raise HTTPException(403, "Нет доступа к этому чату")
        if user["id"] != row["created_by"] and (row["role"] or "") != "admin" and not user["is_admin"]:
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
        row = conn.execute("SELECT c.type, c.created_by, c.is_channel, c.channel_owner_id, m.role FROM chats c LEFT JOIN chat_members m "
                           "ON m.chat_id=c.id AND m.user_id=? WHERE c.id=?",
                           (user["id"], chat_id)).fetchone()
        if not row:
            raise HTTPException(404, "Чат не найден")
        if row["type"] != "group":
            raise HTTPException(400, "Это не группа")
        _official_channel_guard(row, user)   # 6.39: аватар официального канала администрации не меняем
        if row["role"] is None and not user["is_admin"]:
            raise HTTPException(403, "Нет доступа к этому чату")
        if user["id"] != row["created_by"] and (row["role"] or "") != "admin" and not user["is_admin"]:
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
    row = conn.execute("SELECT c.type, c.created_by, m.role, "
                       "(SELECT is_admin FROM users WHERE id = ?) AS is_admin "
                       "FROM chats c LEFT JOIN chat_members m "
                       "ON m.chat_id = c.id AND m.user_id = ? WHERE c.id = ?",
                       (user_id, user_id, chat_id)).fetchone()
    if not row:
        raise HTTPException(404, "Чат не найден")
    if row["role"] is None and not row["is_admin"]:
        raise HTTPException(403, "Нет доступа к этому чату")
    if row["type"] != "group":
        raise HTTPException(400, "Приглашения есть только у групп")
    if user_id != row["created_by"] and (row["role"] or "") != "admin" and not row["is_admin"]:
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
    # 6.52: по ссылке приходят не только в группы, но и в личные тематические каналы — нужен c.is_channel.
    return conn.execute(
        "SELECT i.chat_id, c.title, c.type, c.created_by, c.avatar_ver, c.is_channel, c.channel_owner_id "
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
    is_channel = bool(row["is_channel"])
    return {"chat_id": row["chat_id"], "title": row["title"] or ("Канал" if is_channel else "Группа"),
            "members": count, "is_channel": is_channel,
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
        title = row["title"] or ("Канал" if row["is_channel"] else "Группа")
    for uid, packet in packets:
        if packet:
            await hub.send(uid, {"type": "chat_upsert", "chat": packet})
    if not already:
        targets = [uid for uid in members if uid != user["id"] and uid not in muted]
        if targets:
            push_soon(targets, {"title": "Новый подписчик" if row["is_channel"] else "Новый участник",
                            "body": (f"{user['display_name']} подписался на канал «{title}»"
                                     if row["is_channel"] else
                                     f"{user['display_name']} вступил в группу «{title}»"),
                            "url": f"/?chat={chat_id}", "tag": f"chat-{chat_id}"})
    chat = next((packet for uid, packet in packets if uid == user["id"] and packet), None)
    return {"joined": not already, "chat": chat}


@app.put("/api/chats/{chat_id}")
async def rename_group(chat_id: int, data: GroupTitleIn, user=Depends(current_user)):
    title = data.title.strip()
    if not title:
        raise HTTPException(400, "Название не может быть пустым")
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT c.type,c.created_by,c.is_channel,c.channel_owner_id,m.role FROM chats c LEFT JOIN chat_members m "
                           "ON m.chat_id=c.id AND m.user_id=? WHERE c.id=?", (user["id"],chat_id)).fetchone()
        if not row: raise HTTPException(404, "Чат не найден")
        if row["type"] != "group": raise HTTPException(400, "Это не группа")
        _official_channel_guard(row, user)   # 6.39: официальный канал администрации переименовать нельзя
        if row["role"] is None and not user["is_admin"]: raise HTTPException(403, "Нет доступа к этому чату")
        if user["id"] != row["created_by"] and (row["role"] or "") != "admin" and not user["is_admin"]:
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
        row=conn.execute("SELECT c.type,c.created_by,m.role FROM chats c LEFT JOIN chat_members m "
                         "ON m.chat_id=c.id AND m.user_id=? WHERE c.id=?",(user["id"],chat_id)).fetchone()
        target=conn.execute("SELECT role FROM chat_members WHERE chat_id=? AND user_id=?",(chat_id,member_id)).fetchone()
        if not row or not target: raise HTTPException(404,"Участник не найден")
        if row["type"] != "group": raise HTTPException(400,"Это не группа")
        if row["role"] is None and not user["is_admin"]: raise HTTPException(403,"Нет доступа к этому чату")
        if user["id"] != row["created_by"] and not user["is_admin"]: raise HTTPException(403,"Назначать администраторов может создатель группы")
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
        row=conn.execute("SELECT c.type,c.created_by,m.role FROM chats c LEFT JOIN chat_members m "
                         "ON m.chat_id=c.id AND m.user_id=? WHERE c.id=?",(user["id"],chat_id)).fetchone()
        target=conn.execute("SELECT role FROM chat_members WHERE chat_id=? AND user_id=?",(chat_id,member_id)).fetchone()
        if not row or not target: raise HTTPException(404,"Участник не найден")
        if row["type"] != "group": raise HTTPException(400,"Это не группа")
        if row["role"] is None and not user["is_admin"]: raise HTTPException(403,"Нет доступа к этому чату")
        if user["id"] != member_id and user["id"] != row["created_by"] and (row["role"] or "") != "admin" and not user["is_admin"]:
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
        mine = conn.execute("SELECT m.role, c.created_by, c.type FROM chats c LEFT JOIN chat_members m "
                            "ON m.chat_id=c.id AND m.user_id=? WHERE c.id=?",
                            (user["id"], chat_id)).fetchone()
        if not mine:
            raise HTTPException(404, "Чат не найден")
        if mine["type"] != "group":
            raise HTTPException(400, "Участников можно добавлять только в группу")
        if mine["role"] is None and not user["is_admin"]:
            raise HTTPException(403, "Нет доступа к этому чату")
        if user["id"] != mine["created_by"] and (mine["role"] or "") != "admin" and not user["is_admin"]:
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
    """Тематические каналы: официальные от администрации (общие, образец для всех) и мои личные (6.39).

    Официальные видны всем, личные — только своему владельцу. Официальные пользователи не редактируют
    (только подписка/уведомления); личные владелец настраивает сам: название, описание, Telegram-источники.
    """
    me = user["id"]
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT * FROM chats WHERE is_channel = 1 AND (channel_owner_id IS NULL OR channel_owner_id = ?) "
            "ORDER BY (channel_owner_id IS NOT NULL), id", (me,)).fetchall()
        out = []
        for row in rows:
            owner = _channel_owner(row)
            personal = owner is not None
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
                "avatar": chat_avatar_url(row, os.path.exists(_group_avatar_path(row["id"]))),
                "last_message": last_view,
                "official": not personal,
                "personal": personal,
                "mine": personal and owner == me,
                "owner_id": owner,
                "can_edit": (owner == me) if personal else bool(user["is_admin"]),
                "sources": _channel_sources_count(conn, row),
            })
    return out


@app.post("/api/channels/{chat_id}/subscribe")
async def subscribe_channel(chat_id: int, user=Depends(current_user)):
    """Подписаться на официальный канал (или вернуться в него, если отписался). На личный канал чужого участника — нельзя."""
    now = int(time.time())
    with closing(db()) as conn, conn:
        chat = conn.execute("SELECT * FROM chats WHERE id = ? AND is_channel = 1",
                            (chat_id,)).fetchone()
        if chat is None:
            raise HTTPException(404, "Канал не найден")
        owner = _channel_owner(chat)
        if owner is not None and owner != user["id"]:
            raise HTTPException(403, "Это личный канал другого участника")
        conn.execute(
            "INSERT OR IGNORE INTO chat_members (chat_id, user_id, role, joined_at) VALUES (?,?,?,?)",
            (chat_id, user["id"], "member", now))
    with closing(db()) as conn:
        payload = chat_payload(conn, chat_id, user["id"])
    if payload:
        await hub.send(user["id"], {"type": "chat_upsert", "chat": payload})
    return payload


# ---------------------------------------------------------------- личные тематические каналы (6.39)
# Фишка приложения: каждый участник заводит свои тематические каналы и дублирует в них посты
# из любимых Telegram-каналов. Официальные каналы администрации остаются общими и служат образцом.

class PersonalChannelIn(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    about: str = Field(default="", max_length=300)


class PersonalChannelPatch(BaseModel):
    title: Optional[str] = Field(default=None, max_length=80)
    about: Optional[str] = Field(default=None, max_length=300)


class ChannelSourceIn(BaseModel):
    source: str = Field(min_length=1, max_length=200)


def _channel_source_rows(conn: sqlite3.Connection, channel_key: str) -> List[dict]:
    """Telegram-источники одного канала (для владельца личного канала)."""
    rows = conn.execute(
        "SELECT s.id, s.source, s.channel_key, s.enabled, s.last_check, s.last_error "
        "FROM tg_sources s WHERE s.channel_key = ? ORDER BY s.id", (channel_key,)).fetchall()
    return [{"id": r["id"], "source": r["source"], "url": f"https://t.me/{r['source']}",
             "enabled": bool(r["enabled"]), "last_check": r["last_check"],
             "last_error": r["last_error"]} for r in rows]


@app.post("/api/channels/personal")
async def create_personal_channel(data: PersonalChannelIn, user=Depends(current_user)):
    """Создать свой личный тематический канал. Он виден только владельцу, посты в него идут из его источников."""
    title = data.title.strip()
    about = (data.about or "").strip()
    if not title:
        raise HTTPException(400, "Введи название канала")
    now = int(time.time())
    with closing(db()) as conn, conn:
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM chats WHERE is_channel = 1 AND channel_owner_id = ?",
            (user["id"],)).fetchone()["c"]
        if count >= PERSONAL_CHANNEL_LIMIT:
            raise HTTPException(400, f"У тебя уже {count} своих каналов — это предел")
        key = None
        for _ in range(5):
            candidate = f"u{user['id']}-{secrets.token_hex(4)}"
            if not conn.execute("SELECT 1 FROM chats WHERE channel_key = ?", (candidate,)).fetchone():
                key = candidate
                break
        if key is None:
            raise HTTPException(500, "Не получилось придумать ключ канала — попробуй ещё раз")
        cur = conn.execute(
            "INSERT INTO chats (type, title, created_by, created_at, is_channel, channel_key, channel_about, channel_owner_id) "
            "VALUES ('group', ?, ?, ?, 1, ?, ?, ?)",
            (title, user["id"], now, key, about, user["id"]))
        chat_id = cur.lastrowid
        conn.execute(
            "INSERT OR IGNORE INTO chat_members (chat_id, user_id, role, joined_at) VALUES (?,?,?,?)",
            (chat_id, user["id"], "admin", now))
        payload = chat_payload(conn, chat_id, user["id"])
    if payload:
        await hub.send(user["id"], {"type": "chat_upsert", "chat": payload})
    return payload


@app.put("/api/channels/personal/{chat_id}")
async def update_personal_channel(chat_id: int, data: PersonalChannelPatch, user=Depends(current_user)):
    """Переименовать свой личный канал / поменять описание. Официальный канал администрации — нельзя."""
    with closing(db()) as conn, conn:
        row = _personal_channel_for_owner(conn, chat_id, user["id"])
        title = row["title"] if data.title is None else data.title.strip()
        about = (row["channel_about"] or "") if data.about is None else data.about.strip()
        if not title:
            raise HTTPException(400, "Название не может быть пустым")
        conn.execute("UPDATE chats SET title = ?, channel_about = ? WHERE id = ?", (title, about, chat_id))
        payload = chat_payload(conn, chat_id, user["id"])
    if payload:
        await hub.send(user["id"], {"type": "chat_upsert", "chat": payload})
    return payload


@app.get("/api/channels/personal/{chat_id}/sources")
def personal_channel_sources(chat_id: int, user=Depends(current_user)):
    """Telegram-каналы, из которых дублируются посты в мой личный канал."""
    with closing(db()) as conn:
        row = _personal_channel_for_owner(conn, chat_id, user["id"])
        return {"chat_id": chat_id, "sources": _channel_source_rows(conn, row["channel_key"]),
                "limit": PERSONAL_SOURCE_LIMIT}


@app.post("/api/channels/personal/{chat_id}/sources")
async def personal_channel_source_add(chat_id: int, data: ChannelSourceIn, user=Depends(current_user)):
    """Добавить любимый Telegram-канал в мой личный канал: новые посты оттуда поедут сюда."""
    source = _tg_normalize_source(data.source)
    if not source:
        raise HTTPException(400, "Не похоже на имя канала: нужен t.me/имя, @имя или просто имя")
    with closing(db()) as conn, conn:
        row = _personal_channel_for_owner(conn, chat_id, user["id"])
        key = row["channel_key"]
        count = conn.execute("SELECT COUNT(*) AS c FROM tg_sources WHERE channel_key = ?",
                             (key,)).fetchone()["c"]
        if count >= PERSONAL_SOURCE_LIMIT:
            raise HTTPException(400, f"В один канал можно добавить не больше {PERSONAL_SOURCE_LIMIT} источников")
        if conn.execute("SELECT 1 FROM tg_sources WHERE lower(source) = ? AND channel_key = ?",
                        (source, key)).fetchone():
            raise HTTPException(409, "Этот Telegram-канал уже добавлен")
        now = int(time.time())
        cur = conn.execute(
            "INSERT INTO tg_sources (source, channel_key, created_by, created_at) VALUES (?,?,?,?)",
            (source, key, user["id"], now))
        source_id = cur.lastrowid
        created = next((r for r in _channel_source_rows(conn, key) if r["id"] == source_id), None)
    _kick_tg_cycle(key)
    return created or {"id": source_id, "source": source, "channel_key": key}


@app.delete("/api/channels/personal/{chat_id}/sources/{source_id}")
async def personal_channel_source_delete(chat_id: int, source_id: int, user=Depends(current_user)):
    """Убрать Telegram-источник из моего личного канала. Уже вышедшие посты остаются."""
    with closing(db()) as conn, conn:
        row = _personal_channel_for_owner(conn, chat_id, user["id"])
        src = conn.execute("SELECT id FROM tg_sources WHERE id = ? AND channel_key = ?",
                           (source_id, row["channel_key"])).fetchone()
        if src is None:
            raise HTTPException(404, "Такого источника у канала нет")
        conn.execute("DELETE FROM tg_sources WHERE id = ?", (source_id,))
    return {"ok": True, "id": source_id}


# ---------------------------------------------------------------- администрирование
# Глобальный администратор приложения: users.is_admin = 1. Права есть только у него —
# админ группы (chat_members.role) остаётся админом одной группы и сюда не попадает.

def _purge_chat(conn: sqlite3.Connection, chat_id: int):
    """Стереть чат целиком: сообщения, вложения, участников, приглашения, закрепления.
    Возвращает (media_ids, member_ids): файлы удалить с диска, участникам сообщить chat_deleted."""
    members = chat_member_ids(conn, chat_id)
    media_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM media WHERE chat_id = ?", (chat_id,)).fetchall()]
    conn.execute("DELETE FROM message_hidden WHERE message_id IN "
                 "(SELECT id FROM messages WHERE chat_id = ?)", (chat_id,))
    conn.execute("DELETE FROM pinned_messages WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM group_invites WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM media WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM chat_hidden WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM chat_members WHERE chat_id = ?", (chat_id,))
    chat = conn.execute("SELECT is_channel, channel_key, channel_owner_id FROM chats WHERE id = ?",
                        (chat_id,)).fetchone()
    if chat is not None and chat["is_channel"] and chat["channel_owner_id"] is not None and chat["channel_key"]:
        conn.execute("DELETE FROM tg_sources WHERE channel_key = ?", (chat["channel_key"],))
    conn.execute("DELETE FROM feed_items WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM feed_retries WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
    return media_ids, members


def _purge_user(conn: sqlite3.Connection, user_id: int):
    """Стереть пользователя и всё его: сообщения, вложения, личные чаты, членство, подписки.
    Группы и каналы, где он был создателем, остаются: владение переходит старшему админу группы
    (или первому вступившему); если других участников нет — чат стирается.
    Возвращает (media_ids, deleted[(chat_id, members)], updated_chat_ids)."""
    media_ids: List[str] = []
    deleted: List[tuple] = []
    updated: List[int] = []

    def drop(cid: int) -> None:
        mids, members = _purge_chat(conn, cid)
        media_ids.extend(mids)
        deleted.append((cid, members))

    for chat in conn.execute("SELECT id, type FROM chats WHERE created_by = ?",
                             (user_id,)).fetchall():
        cid = chat["id"]
        others = [r["user_id"] for r in conn.execute(
            "SELECT user_id FROM chat_members WHERE chat_id = ? AND user_id != ? "
            "ORDER BY (role = 'admin') DESC, joined_at, user_id", (cid, user_id)).fetchall()]
        if chat["type"] == "direct" or not others:
            drop(cid)
        else:
            conn.execute("UPDATE chats SET created_by = ? WHERE id = ?", (others[0], cid))
            conn.execute("UPDATE chat_members SET role = 'admin' WHERE chat_id = ? AND user_id = ?",
                         (cid, others[0]))
            updated.append(cid)
    for r in conn.execute("SELECT chat_id FROM chat_members WHERE user_id = ?",
                          (user_id,)).fetchall():
        cid = r["chat_id"]
        chat = conn.execute("SELECT id, type FROM chats WHERE id = ?", (cid,)).fetchone()
        if chat is None:
            continue
        if chat["type"] == "direct":
            drop(cid)
        else:
            conn.execute("DELETE FROM chat_members WHERE chat_id = ? AND user_id = ?", (cid, user_id))
            if cid not in updated:
                updated.append(cid)
    media_ids.extend(r["id"] for r in conn.execute(
        "SELECT id FROM media WHERE user_id = ?", (user_id,)).fetchall())
    conn.execute("DELETE FROM pinned_messages WHERE pinned_by = ?", (user_id,))
    conn.execute("DELETE FROM group_invites WHERE created_by = ?", (user_id,))
    conn.execute("DELETE FROM message_hidden WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM chat_hidden WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM push_subs WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM fcm_tokens WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM media WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    gone = {d[0] for d in deleted}
    return media_ids, deleted, [cid for cid in updated if cid not in gone]


def _admins_left(conn: sqlite3.Connection, except_id: int) -> int:
    return conn.execute("SELECT COUNT(*) AS c FROM users WHERE is_admin = 1 AND id != ?",
                        (except_id,)).fetchone()["c"]


@app.get("/api/admin/overview")
def admin_overview(admin=Depends(require_admin)):
    """Сводка для панели администратора."""
    with closing(db()) as conn:
        one = lambda sql: conn.execute(sql).fetchone()[0]
        media = conn.execute("SELECT COUNT(*) AS c, COALESCE(SUM(size), 0) AS s FROM media").fetchone()
        return {
            "users": one("SELECT COUNT(*) FROM users WHERE is_bot = 0"),
            "bots": one("SELECT COUNT(*) FROM users WHERE is_bot = 1"),
            "admins": one("SELECT COUNT(*) FROM users WHERE is_admin = 1"),
            "chats": one("SELECT COUNT(*) FROM chats"),
            "channels": one("SELECT COUNT(*) FROM chats WHERE is_channel = 1 AND channel_owner_id IS NULL"),
            "personal_channels": one("SELECT COUNT(*) FROM chats WHERE is_channel = 1 AND channel_owner_id IS NOT NULL"),
            "messages": one("SELECT COUNT(*) FROM messages"),
            "media": media["c"], "media_bytes": media["s"],
            "version": _web_version(),
        }


@app.get("/api/admin/users")
def admin_users(admin=Depends(require_admin)):
    """Все пользователи приложения с правами и счётчиками."""
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT u.*, (SELECT COUNT(*) FROM chat_members m WHERE m.user_id = u.id) AS n_chats, "
            "(SELECT COUNT(*) FROM messages msg WHERE msg.user_id = u.id) AS n_messages "
            "FROM users u ORDER BY u.is_admin DESC, u.is_bot, u.id").fetchall()
        out = []
        for r in rows:
            item = user_public(r)
            item.update({"is_admin": bool(r["is_admin"]), "is_bot": bool(r["is_bot"]),
                         "created_at": r["created_at"], "chats": r["n_chats"],
                         "messages": r["n_messages"]})
            out.append(item)
        return out


@app.post("/api/admin/users")
async def admin_create_user(data: AdminUserIn, admin=Depends(require_admin)):
    """Создать пользователя за него (логин, пароль, имя, права)."""
    username = data.username.strip()
    if not username.replace("_", "").isalnum():
        raise HTTPException(400, "Логин: только латиница, цифры и _")
    display = (data.display_name or username).strip() or username
    password_hash = await asyncio.to_thread(hash_password, data.password)
    now = int(time.time())
    with closing(db()) as conn, conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            raise HTTPException(409, "Такой логин уже занят")
        cur = conn.execute(
            "INSERT INTO users (username, display_name, password_hash, avatar_color, "
            "created_at, last_seen, is_admin, is_bot) VALUES (?,?,?,?,?,?,?,?)",
            (username, display, password_hash, PALETTE[secrets.randbelow(len(PALETTE))],
             now, now, int(bool(data.is_admin)), int(bool(data.is_bot))))
        user_id = cur.lastrowid
        subscribe_new_user(conn, user_id, now)
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    public = user_public(user)
    await hub.broadcast(list(hub.sockets.keys()),
                        {"type": "user_registered", "user": public})
    return public


@app.patch("/api/admin/users/{user_id}")
async def admin_patch_user(user_id: int, data: AdminUserPatch, admin=Depends(require_admin)):
    """Изменить пользователя: имя, пароль, полные права администратора."""
    with closing(db()) as conn, conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise HTTPException(404, "Пользователь не найден")
        if data.display_name is not None:
            name = data.display_name.strip()
            if not name:
                raise HTTPException(400, "Имя не может быть пустым")
            conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (name, user_id))
        if data.password is not None:
            password_hash = await asyncio.to_thread(hash_password, data.password)
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                         (password_hash, user_id))
        if data.is_admin is not None:
            if not data.is_admin and user["is_admin"]:
                if user_id == admin["id"]:
                    raise HTTPException(400, "Нельзя снять права администратора с себя")
                if _admins_left(conn, user_id) == 0:
                    raise HTTPException(400, "В приложении должен остаться хотя бы один администратор")
            conn.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(bool(data.is_admin)), user_id))
        fresh = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    public = user_public(fresh)
    await hub.broadcast(list(hub.sockets.keys()), {"type": "user_update", "user": public})
    return public


@app.delete("/api/admin/users/{user_id}")
async def admin_delete_user(user_id: int, admin=Depends(require_admin)):
    """Удалить пользователя насовсем: сообения, вложения, личные чаты стираются."""
    if user_id == admin["id"]:
        raise HTTPException(400, "Нельзя удалить самого себя")
    with closing(db()) as conn, conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise HTTPException(404, "Пользователь не найден")
        if user["is_admin"] and _admins_left(conn, user_id) == 0:
            raise HTTPException(400, "Нельзя удалить последнего администратора")
        media_ids, deleted, updated = _purge_user(conn, user_id)
        packets = []
        for cid in updated:
            for uid in chat_member_ids(conn, cid):
                packets.append((uid, chat_payload(conn, cid, uid)))
    for mid in media_ids:
        _remove_media_file(mid)
    try:
        os.remove(_avatar_path(user_id))
    except OSError:
        pass
    for cid, members in deleted:
        await hub.broadcast(members, {"type": "chat_deleted", "chat_id": cid, "scope": "all"})
    for uid, packet in packets:
        if packet:
            await hub.send(uid, {"type": "chat_upsert", "chat": packet})
    await hub.broadcast(list(hub.sockets.keys()),
                        {"type": "user_deleted", "user_id": user_id})
    return {"ok": True, "user_id": user_id}


@app.get("/api/admin/chats")
def admin_chats(admin=Depends(require_admin)):
    """Все чаты приложения: личные, группы, каналы."""
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT c.*, u.display_name AS creator_name, "
            "(SELECT COUNT(*) FROM chat_members m WHERE m.chat_id = c.id) AS n_members, "
            "(SELECT COUNT(*) FROM messages msg WHERE msg.chat_id = c.id) AS n_messages, "
            "(SELECT GROUP_CONCAT(u2.display_name, ', ') FROM chat_members m2 "
            " JOIN users u2 ON u2.id = m2.user_id WHERE m2.chat_id = c.id) AS member_names "
            "FROM chats c LEFT JOIN users u ON u.id = c.created_by "
            "ORDER BY c.id DESC").fetchall()
    out = []
    for r in rows:
        title = r["title"] or r["member_names"] or f"Чат №{r['id']}"
        out.append({"id": r["id"], "type": r["type"], "title": title,
                    "is_channel": bool(r["is_channel"]), "channel_key": r["channel_key"],
                    "created_by": r["created_by"], "creator_name": r["creator_name"],
                    "created_at": r["created_at"], "members": r["n_members"],
                    "messages": r["n_messages"]})
    return out


@app.delete("/api/admin/chats/{chat_id}")
async def admin_delete_chat(chat_id: int, admin=Depends(require_admin)):
    """Удалить любой чат целиком — независимо от того, кто его создал."""
    with closing(db()) as conn, conn:
        chat = conn.execute("SELECT id FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if chat is None:
            raise HTTPException(404, "Чат не найден")
        media_ids, members = _purge_chat(conn, chat_id)
    for mid in media_ids:
        _remove_media_file(mid)
    try:
        os.remove(_group_avatar_path(chat_id))
    except OSError:
        pass
    await hub.broadcast(members, {"type": "chat_deleted", "chat_id": chat_id, "scope": "all"})
    return {"ok": True, "chat_id": chat_id}


def _thematic_channel_list(conn: sqlite3.Connection) -> List[dict]:
    """Тематические каналы, куда можно дублировать: ключ, название, id чата."""
    return [{"key": r["channel_key"], "title": r["title"], "chat_id": r["id"]} for r in conn.execute(
        "SELECT id, channel_key, title FROM chats "
        "WHERE is_channel = 1 AND channel_owner_id IS NULL AND channel_key IS NOT NULL ORDER BY id").fetchall()]


def _tg_source_rows(conn: sqlite3.Connection) -> List[dict]:
    rows = conn.execute(
        "SELECT s.id, s.source, s.channel_key, s.created_by, s.created_at, s.enabled, "
        "s.last_check, s.last_error, c.title AS channel_title "
        "FROM tg_sources s LEFT JOIN chats c ON c.channel_key = s.channel_key AND c.is_channel = 1 "
        "WHERE c.channel_owner_id IS NULL "   # 6.39: в админке — только правила официальных каналов
        "ORDER BY s.id").fetchall()
    return [{"id": r["id"], "source": r["source"], "channel_key": r["channel_key"],
             "channel_title": r["channel_title"], "url": f"https://t.me/{r['source']}",
             "enabled": bool(r["enabled"]), "created_at": r["created_at"],
             "last_check": r["last_check"], "last_error": r["last_error"]} for r in rows]


@app.get("/api/admin/tg-sources")
def admin_tg_sources(admin=Depends(require_admin)):
    """Правила дублирования из Telegram: откуда тянем и в какой тематический канал кладём."""
    with closing(db()) as conn:
        return {"sources": _tg_source_rows(conn), "channels": _thematic_channel_list(conn),
                "feed": _tg_feed_status()}


@app.post("/api/admin/tg-sources")
async def admin_tg_source_add(data: TgSourceIn, admin=Depends(require_admin)):
    """Добавить правило: публичный канал Telegram → тематический канал приложения."""
    source = _tg_normalize_source(data.source)
    if not source:
        raise HTTPException(400, "Не похоже на имя канала: нужен t.me/имя, @имя или просто имя")
    with closing(db()) as conn, conn:
        channel = conn.execute(
            "SELECT id FROM chats WHERE is_channel = 1 AND channel_owner_id IS NULL AND channel_key = ?",
            (data.channel_key,)).fetchone()
        if channel is None:
            raise HTTPException(404, "Такого тематического канала администрации нет")
        if conn.execute("SELECT 1 FROM tg_sources WHERE lower(source) = ? AND channel_key = ?",
                        (source, data.channel_key)).fetchone():
            raise HTTPException(409, "Этот канал уже дублируется туда")
        now = int(time.time())
        cur = conn.execute(
            "INSERT INTO tg_sources (source, channel_key, created_by, created_at) VALUES (?,?,?,?)",
            (source, data.channel_key, admin["id"], now))
        source_id = cur.lastrowid
        created = next((r for r in _tg_source_rows(conn) if r["id"] == source_id), None)
    _kick_tg_cycle()
    return created or {"id": source_id, "source": source, "channel_key": data.channel_key}


@app.delete("/api/admin/tg-sources/{source_id}")
async def admin_tg_source_delete(source_id: int, admin=Depends(require_admin)):
    """Убрать правило дублирования. Уже вышедшие посты в канале остаются."""
    with closing(db()) as conn, conn:
        row = conn.execute(
            "SELECT s.id, c.channel_owner_id AS owner FROM tg_sources s "
            "LEFT JOIN chats c ON c.channel_key = s.channel_key WHERE s.id = ?", (source_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Правило не найдено")
        if row["owner"] is not None:
            raise HTTPException(403, "Это источник личного канала — им управляет владелец")
        conn.execute("DELETE FROM tg_sources WHERE id = ?", (source_id,))
    return {"ok": True, "id": source_id}


@app.post("/api/admin/tg-sources/sync")
async def admin_tg_sources_sync(admin=Depends(require_admin)):
    """Проверить все Telegram-каналы прямо сейчас, не дожидаясь фонового цикла."""
    posted = await asyncio.to_thread(_tg_cycle)
    return {"ok": True, "posted": posted}


@app.delete("/api/admin/messages/{message_id}")
async def admin_delete_message(message_id: int, admin=Depends(require_admin)):
    """Удалить любое сообщение у всех, даже если администратор не участник чата."""
    with closing(db()) as conn, conn:
        msg = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        if msg is None:
            raise HTTPException(404, "Сообщение не найдено")
        chat_id, media_id = msg["chat_id"], msg["media_id"]
        # 6.43: у поста-альбома вложений несколько — стираем все, а не только первое
        media_ids = _message_media_ids(conn, message_id, media_id)
        conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        conn.execute("UPDATE messages SET reply_to = NULL WHERE reply_to = ?", (message_id,))
        conn.execute("DELETE FROM pinned_messages WHERE message_id = ?", (message_id,))
        for mid in media_ids:
            conn.execute("DELETE FROM media WHERE id = ?", (mid,))
        members = chat_member_ids(conn, chat_id)
    for mid in media_ids:
        _remove_media_file(mid)
    await hub.broadcast(members, {"type": "message_deleted", "chat_id": chat_id,
                                  "message_id": message_id, "scope": "all"})
    return {"ok": True, "chat_id": chat_id, "message_id": message_id}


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
