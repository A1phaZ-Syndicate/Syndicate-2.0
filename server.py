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
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from typing import List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "messenger.db"))
STATIC_DIR = os.path.join(BASE_DIR, "static")
TOKEN_TTL = 60 * 60 * 24 * 60  # 60 дней
PERSISTENT_ROOT = "/data"


# ---------------------------------------------------------------- конфигурация

def _load_secret() -> bytes:
    env = os.environ.get("SECRET_KEY")
    if env:
        return env.encode()
    path = os.path.join(BASE_DIR, ".secret")
    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read()
    value = secrets.token_bytes(32)
    with open(path, "wb") as f:
        f.write(value)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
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


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    avatar_color  TEXT NOT NULL,
    created_at    INTEGER NOT NULL,
    last_seen     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chats (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    type        TEXT NOT NULL CHECK (type IN ('direct', 'group')),
    title       TEXT,
    direct_key  TEXT UNIQUE,
    created_by  INTEGER NOT NULL REFERENCES users(id),
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_members (
    chat_id      INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role         TEXT NOT NULL DEFAULT 'member',
    joined_at    INTEGER NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    text       TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);
CREATE INDEX IF NOT EXISTS idx_members_user ON chat_members(user_id);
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
"""

PALETTE = ["#e17076", "#7bc862", "#e5ca77", "#65aadd", "#a695e7",
           "#ee7aae", "#6ec9cb", "#faa774", "#5e6ed6", "#c96d6d"]


def init_db() -> None:
    folder = os.path.dirname(DB_PATH)
    if folder and not os.path.isdir(folder):
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            print(f"[база] не удалось создать папку {folder}: {exc}", flush=True)
    with closing(db()) as conn, conn:
        conn.executescript(SCHEMA)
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

    async def connect(self, user_id: int, ws: WebSocket) -> None:
        await ws.accept()
        self.sockets.setdefault(user_id, set()).add(ws)

    def disconnect(self, user_id: int, ws: WebSocket) -> None:
        group = self.sockets.get(user_id)
        if group:
            group.discard(ws)
            if not group:
                self.sockets.pop(user_id, None)

    def online(self, user_id: int) -> bool:
        return bool(self.sockets.get(user_id))

    async def send(self, user_id: int, payload: dict) -> None:
        for ws in list(self.sockets.get(user_id, ())):
            try:
                await ws.send_json(payload)
            except Exception:
                self.disconnect(user_id, ws)

    async def broadcast(self, user_ids, payload: dict) -> None:
        seen = set()
        for uid in user_ids:
            if uid in seen:
                continue
            seen.add(uid)
            await self.send(uid, payload)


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
            timeout=10,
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
    with urllib.request.urlopen(request, timeout=20) as response:
        data = json.loads(response.read())
    _fcm_cache["token"] = data["access_token"]
    _fcm_cache["exp"] = now + int(data.get("expires_in", 3600))
    return _fcm_cache["token"]


def _fcm_send_one(device_token: str, title: str, body: str,
                  url: str, tag: str) -> str:
    """Возвращает ok / gone (устройство больше не существует) / fail."""
    access = _fcm_access_token()
    if not access:
        return "fail"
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
        with urllib.request.urlopen(request, timeout=15) as response:
            return "ok" if response.status == 200 else "fail"
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        if "UNREGISTERED" in text or exc.code == 404:
            return "gone"
        if exc.code == 401:
            _fcm_cache["token"] = None
        return "fail"
    except Exception:
        return "fail"


async def fcm_users(user_ids, payload, exclude: Optional[int] = None) -> int:
    """Разослать FCM на телефоны. payload — словарь или функция(uid) -> словарь."""
    if not FCM_SA:
        return 0
    ids = [u for u in dict.fromkeys(user_ids) if u != exclude]
    if not ids:
        return 0
    if FCM_SKIP_WHEN_ONLINE:
        ids = [u for u in ids if not hub.online(u)]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    with closing(db()) as conn:
        rows = conn.execute(
            f"SELECT * FROM fcm_tokens WHERE user_id IN ({marks})", ids).fetchall()
    if not rows:
        return 0
    dead, sent = [], 0
    for row in rows:
        body = payload(row["user_id"]) if callable(payload) else payload
        if not body:
            continue
        result = await asyncio.to_thread(
            _fcm_send_one, row["token"],
            str(body.get("title") or "Синдикат"),
            str(body.get("body") or ""),
            str(body.get("url") or "/"),
            str(body.get("tag") or "syndicate"))
        if result == "gone":
            dead.append(row["token"])
        elif result == "ok":
            sent += 1
    if dead:
        with closing(db()) as conn, conn:
            conn.executemany("DELETE FROM fcm_tokens WHERE token = ?", [(d,) for d in dead])
    return sent


async def push_users(user_ids, payload, exclude: Optional[int] = None) -> int:
    """Единая точка: браузерные подписки (Web Push) плюс телефоны (FCM).
    Каждый канал молча выключается, если не настроен."""
    sent = 0
    try:
        sent += await _webpush_users(user_ids, payload, exclude)
    except Exception as exc:
        print(f"[push] webpush: {exc}", flush=True)
    try:
        sent += await fcm_users(user_ids, payload, exclude)
    except Exception as exc:
        print(f"[fcm] отправка: {exc}", flush=True)
    return sent


# ---------------------------------------------------------------- схемы

class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    display_name: Optional[str] = Field(default=None, max_length=48)


class LoginIn(BaseModel):
    username: str
    password: str


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class GroupIn(BaseModel):
    title: str = Field(min_length=1, max_length=64)
    member_ids: List[int] = Field(default_factory=list)


class ReadIn(BaseModel):
    last_read_id: int


class MemberIn(BaseModel):
    user_id: int


class PushSubIn(BaseModel):
    subscription: dict = Field(default_factory=dict)


class FcmTokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=4096)
    platform: str = Field(default="android", max_length=24)


# ---------------------------------------------------------------- утилиты

def user_public(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "avatar_color": row["avatar_color"],
        "last_seen": row["last_seen"],
        "online": hub.online(row["id"]),
    }


def message_public(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "chat_id": row["chat_id"],
        "user_id": row["user_id"],
        "text": row["text"],
        "created_at": row["created_at"],
        "author_name": row["author_name"],
        "author_color": row["author_color"],
    }


def chat_member_ids(conn: sqlite3.Connection, chat_id: int) -> List[int]:
    rows = conn.execute("SELECT user_id FROM chat_members WHERE chat_id = ?",
                        (chat_id,)).fetchall()
    return [r["user_id"] for r in rows]


def chat_payload(conn: sqlite3.Connection, chat_id: int, me_id: int) -> Optional[dict]:
    chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    if chat is None:
        return None
    members = conn.execute(
        "SELECT u.* FROM chat_members m JOIN users u ON u.id = m.user_id "
        "WHERE m.chat_id = ? ORDER BY u.display_name", (chat_id,)).fetchall()
    if me_id not in [m["id"] for m in members]:
        return None
    last = conn.execute(
        "SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color "
        "FROM messages msg JOIN users u ON u.id = msg.user_id "
        "WHERE msg.chat_id = ? ORDER BY msg.id DESC LIMIT 1", (chat_id,)).fetchone()
    mine = conn.execute(
        "SELECT last_read_id FROM chat_members WHERE chat_id = ? AND user_id = ?",
        (chat_id, me_id)).fetchone()
    last_read = mine["last_read_id"] if mine else 0
    unread = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE chat_id = ? AND id > ? AND user_id != ?",
        (chat_id, last_read, me_id)).fetchone()["c"]

    title = chat["title"]
    if chat["type"] == "direct":
        other = next((m for m in members if m["id"] != me_id), None)
        title = other["display_name"] if other else "Заметки"

    return {
        "id": chat["id"],
        "type": chat["type"],
        "title": title,
        "members": [user_public(m) for m in members],
        "last_message": message_public(last) if last else None,
        "unread": unread,
        "last_read_id": last_read,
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


# ---------------------------------------------------------------- приложение

app = FastAPI(title="Syndicate Messenger", docs_url=None, redoc_url=None)
init_db()
init_push()
init_fcm()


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


@app.get("/healthz")
def healthz():
    """Проверка живости + ответ на главный вопрос: база на диске или нет."""
    with closing(db()) as conn:
        users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        messages = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
    info = storage_report()
    return {"ok": True, "users": users, "messages": messages,
            "db": info["db"], "persistent": info["persistent"]}


# ---- авторизация

@app.post("/api/register")
async def register(data: RegisterIn):
    username = data.username.strip()
    if not username.replace("_", "").isalnum():
        raise HTTPException(400, "Логин: только латиница, цифры и _")
    display = (data.display_name or username).strip() or username
    now = int(time.time())
    with closing(db()) as conn, conn:
        exists = conn.execute("SELECT 1 FROM users WHERE username = ?",
                              (username,)).fetchone()
        if exists:
            raise HTTPException(409, "Такой логин уже занят")
        cur = conn.execute(
            "INSERT INTO users (username, display_name, password_hash, avatar_color, "
            "created_at, last_seen) VALUES (?,?,?,?,?,?)",
            (username, display, hash_password(data.password),
             PALETTE[secrets.randbelow(len(PALETTE))], now, now))
        user_id = cur.lastrowid
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        others = [r["id"] for r in conn.execute(
            "SELECT id FROM users WHERE id != ?", (user_id,)).fetchall()]
    public = user_public(user)
    await hub.broadcast(list(hub.sockets.keys()),
                        {"type": "user_registered", "user": public})
    await push_users(others, {"title": "\u041d\u043e\u0432\u044b\u0439 \u0443\u0447\u0430\u0441\u0442\u043d\u0438\u043a",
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


@app.get("/api/users")
def list_users(q: str = "", user=Depends(current_user)):
    # Поиск в Python: SQLite LIKE не знает регистронезависимости для кириллицы.
    needle = q.strip().casefold()
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM users WHERE id != ? ORDER BY display_name",
                            (user["id"],)).fetchall()
    if needle:
        rows = [r for r in rows
                if needle in r["display_name"].casefold()
                or needle in r["username"].casefold()]
    return [user_public(r) for r in rows[:40]]


@app.get("/api/chats")
def list_chats(user=Depends(current_user)):
    with closing(db()) as conn:
        ids = [r["chat_id"] for r in conn.execute(
            "SELECT chat_id FROM chat_members WHERE user_id = ?", (user["id"],))]
        chats = [chat_payload(conn, cid, user["id"]) for cid in ids]
    chats = [c for c in chats if c]
    chats.sort(key=lambda c: (c["last_message"]["created_at"] if c["last_message"]
                              else c["created_at"]), reverse=True)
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
        await push_users([other_id], {"title": "\u041d\u043e\u0432\u044b\u0439 \u0447\u0430\u0442",
                                      "body": f"{user['display_name']} \u043d\u0430\u0447\u0430\u043b \u043f\u0435\u0440\u0435\u043f\u0438\u0441\u043a\u0443 \u0441 \u0442\u043e\u0431\u043e\u0439",
                                      "url": f"/?chat={chat_id}",
                                      "tag": f"chat-{chat_id}"})
    return payload


@app.post("/api/chats/group")
async def create_group(data: GroupIn, user=Depends(current_user)):
    now = int(time.time())
    members = {user["id"]} | {int(m) for m in data.member_ids}
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO chats (type, title, created_by, created_at) VALUES ('group', ?, ?, ?)",
            (data.title.strip(), user["id"], now))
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
    await push_users(members, {"title": "\u0412\u0430\u0441 \u0434\u043e\u0431\u0430\u0432\u0438\u043b\u0438 \u0432 \u0433\u0440\u0443\u043f\u043f\u0443",
                               "body": f"\u00ab{data.title.strip()}\u00bb \u2014 \u0443\u0447\u0430\u0441\u0442\u043d\u0438\u043a\u043e\u0432: {len(members)}",
                               "url": f"/?chat={chat_id}",
                               "tag": f"chat-{chat_id}"},
                     exclude=user["id"])
    return result


@app.get("/api/chats/{chat_id}/messages")
def get_messages(chat_id: int, before: Optional[int] = None, limit: int = 60,
                 user=Depends(current_user)):
    limit = max(1, min(limit, 200))
    with closing(db()) as conn:
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        sql = ("SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color "
               "FROM messages msg JOIN users u ON u.id = msg.user_id WHERE msg.chat_id = ?")
        params: list = [chat_id]
        if before:
            sql += " AND msg.id < ?"
            params.append(before)
        sql += " ORDER BY msg.id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
    return [message_public(r) for r in reversed(rows)]


@app.post("/api/chats/{chat_id}/messages")
async def post_message(chat_id: int, data: MessageIn, user=Depends(current_user)):
    text = data.text.strip()
    if not text:
        raise HTTPException(400, "Пустое сообщение")
    now = int(time.time())
    with closing(db()) as conn, conn:
        member = conn.execute(
            "SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(403, "Нет доступа к этому чату")
        cur = conn.execute(
            "INSERT INTO messages (chat_id, user_id, text, created_at) VALUES (?,?,?,?)",
            (chat_id, user["id"], text, now))
        msg_id = cur.lastrowid
        row = conn.execute(
            "SELECT msg.*, u.display_name AS author_name, u.avatar_color AS author_color "
            "FROM messages msg JOIN users u ON u.id = msg.user_id WHERE msg.id = ?",
            (msg_id,)).fetchone()
        payload = message_public(row)
        conn.execute("UPDATE chat_members SET last_read_id = ? WHERE chat_id = ? AND user_id = ?",
                     (msg_id, chat_id, user["id"]))
        members = chat_member_ids(conn, chat_id)
        titles = {uid: chat_title_for(conn, chat_id, uid) for uid in members}
    await hub.broadcast(members, {"type": "message", "message": payload})
    preview = text if len(text) <= 120 else text[:117] + "\u2026"
    await push_users(
        members,
        lambda uid: {"title": titles.get(uid, "\u0421\u0438\u043d\u0434\u0438\u043a\u0430\u0442"),
                     "body": f"{user['display_name']}: {preview}",
                     "url": f"/?chat={chat_id}",
                     "tag": f"chat-{chat_id}"},
        exclude=user["id"],
    )
    return payload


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
    """Проверка именно телефонного канала: не зависит от того, открыто ли приложение."""
    if not FCM_SA:
        with closing(db()) as conn:
            mine = conn.execute("SELECT COUNT(*) AS c FROM fcm_tokens WHERE user_id = ?",
                                (user["id"],)).fetchone()["c"]
        return {"ok": False, "sent": 0, "enabled": False, "my_devices": mine,
                "reason": "Ключ Firebase не загружен на сервер"}
    with closing(db()) as conn:
        rows = conn.execute("SELECT 1 FROM fcm_tokens WHERE user_id = ?",
                            (user["id"],)).fetchall()
    sent = 0
    for _ in rows:
        sent += await fcm_users([user["id"]], {
            "title": "Синдикат",
            "body": "Проверка закрытого приложения. Уведомления работают.",
            "url": "/", "tag": "test-fcm"})
    return {"ok": sent > 0, "sent": sent, "enabled": True, "my_devices": len(rows)}


@app.post("/api/push/test")
async def push_test(user=Depends(current_user)):
    sent = await push_users([user["id"]], {
        "title": "\u0421\u0438\u043d\u0434\u0438\u043a\u0430\u0442",
        "body": "\u0421\u0432\u044f\u0437\u044c \u0435\u0441\u0442\u044c. \u0423\u0432\u0435\u0434\u043e\u043c\u043b\u0435\u043d\u0438\u044f \u0440\u0430\u0431\u043e\u0442\u0430\u044e\u0442.",
        "url": "/", "tag": "test"})
    return {"ok": True, "sent": sent, "enabled": bool(PUSH_LIB and VAPID_PUBLIC)}


@app.post("/api/chats/{chat_id}/members")
async def add_member(chat_id: int, data: MemberIn, user=Depends(current_user)):
    now = int(time.time())
    with closing(db()) as conn, conn:
        mine = conn.execute("SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?",
                            (chat_id, user["id"])).fetchone()
        if not mine:
            raise HTTPException(403, "\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u044d\u0442\u043e\u043c\u0443 \u0447\u0430\u0442\u0443")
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
        await push_users([data.user_id], {
            "title": "\u0412\u0430\u0441 \u0434\u043e\u0431\u0430\u0432\u0438\u043b\u0438 \u0432 \u0433\u0440\u0443\u043f\u043f\u0443",
            "body": f"\u00ab{group_title}\u00bb \u2014 {user['display_name']} \u0434\u043e\u0431\u0430\u0432\u0438\u043b \u0442\u0435\u0431\u044f",
            "url": f"/?chat={chat_id}", "tag": f"chat-{chat_id}"})
    return {"ok": True, "already": bool(already)}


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


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
