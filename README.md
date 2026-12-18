# Syndicate Messenger

Свой мессенджер для тебя и друзей: личные чаты, группы, история, статусы «в сети»,
индикатор набора. Работает в браузере и **ставится на телефон как приложение**
(иконка на экране, полный экран, без адресной строки).

Вся переписка — в одном файле SQLite на твоём сервере. Никаких сторонних сервисов.

## С чего начать

| Файл | Кому |
|---|---|
| **VERSION.txt** | версия и полный список файлов — начни с него |
| **00-MANUAL-AMVERA.md** | подробная инструкция для Amvera, по шагам, для неспециалиста |
| **04-FCM-CLOSED-APP.md** | уведомления в закрытом APK через Firebase |
| **03-DESIGN-PUSH.md** | дизайн «Синдикат», иконка, push-уведомления |
| **02-ANDROID-APK.md** | установочный файл для Android: сборка APK через GitHub |
| **01-START-HERE.md** | короткая шпаргалка: что нельзя перепутать |
| этот файл | техническая документация: API, тесты, обслуживание |

## Состав

```
messenger/
├── android/               # Android-приложение (WebView-обёртка, APK)
├── server.py              # FastAPI: API + WebSocket + SQLite (один файл)
├── static/
│   ├── index.html         # разметка
│   ├── style.css          # тёмная тема, адаптив под телефон
│   ├── app.js             # клиент, без сборщиков
│   ├── sw.js              # service worker (офлайн-оболочка)
│   ├── manifest.webmanifest
│   └── icons/             # 192/512/180/32 + maskable
├── tests/
│   ├── test_ws.py         # реалтайм, индикатор набора, отказ по токену
│   └── test_dom.js        # 31 проверка интерфейса на jsdom
├── amvera.yaml            # конфигурация Amvera (порт 8000, диск /data)
├── render.yaml            # конфигурация Render
├── Dockerfile
├── docker-compose.yml
├── start-windows.bat      # локальный запуск в Windows
├── run.sh                 # локальный запуск в macOS/Linux
└── requirements.txt
```

## Запуск локально

**Windows:** двойной щелчок по `start-windows.bat` (нужен Python с галочкой «Add to PATH»).

**macOS / Linux:** `chmod +x run.sh && ./run.sh`

**Вручную:**

```bash
pip install -r requirements.txt
python3 server.py
```

**Docker:**

```bash
echo "SECRET_KEY=$(openssl rand -hex 32)" > .env
docker compose up -d --build
```

## Переменные окружения

| Переменная | По умолчанию | Зачем |
|---|---|---|
| `PORT` | `8000` | порт; должен совпадать с `containerPort` на хостинге |
| `DB_PATH` | `./messenger.db` | на хостинге с диском: `/data/messenger.db` |
| `SECRET_KEY` | генерируется в `.secret` рядом с базой (`/data/.secret`) | соль для токенов; без неё входы сохраняются на постоянном диске, с ней — не зависят от диска |

## Проверка состояния

`GET /healthz` — главный инструмент диагностики:

```json
{"ok": true, "users": 3, "messages": 47,
 "db": "/data/messenger.db", "persistent": true}
```

`persistent` вычисляется по пути: лежит ли база внутри `/data`. Если `false`,
при пересборке проекта данные исчезнут — сервер напишет об этом в лог при старте.

## API

Аутентификация: `Authorization: Bearer <token>` (или `?token=` для сокета).

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/register` | `{username, password, display_name}` → токен |
| POST | `/api/login` | `{username, password}` → токен |
| GET | `/api/me` | текущий пользователь |
| GET | `/api/users?q=` | поиск людей (регистронезависимый, включая кириллицу) |
| GET | `/api/chats` | чаты с последним сообщением и непрочитанными |
| POST | `/api/chats/direct/{user_id}` | открыть/создать личный чат |
| POST | `/api/chats/group` | `{title, member_ids}` |
| GET | `/api/chats/{id}/messages?before=&limit=` | история |
| POST | `/api/chats/{id}/messages` | `{text}` → сообщение |
| POST | `/api/chats/{id}/read` | `{last_read_id}` |
| WS | `/ws?token=` | события: `message`, `typing`, `presence`, `read`, `chat_upsert` |

Токен = `base64(payload).hmac_sha256(payload, SECRET)`, живёт 60 дней,
подпись сверяется через `hmac.compare_digest`.

## Возможности

| Есть | Детали |
|---|---|
| Регистрация и вход | PBKDF2-SHA256, 200 000 итераций, соль на пользователя |
| Личные чаты | создаются по клику на найденного человека, не дублируются |
| Группы | название, участники, имена авторов в ленте |
| Реалтайм | WebSocket, доставка мгновенная |
| История | SQLite, последние 60 сообщений на чат (до 200 через `limit`) |
| Непрочитанные | счётчик, сбрасывается при открытии |
| Присутствие | «в сети» / «был(а) 14:32», точка на аватаре |
| Несколько устройств | телефон + ноутбук одновременно |

| Нет | Как добавлять |
|---|---|
| Фото, файлы | эндпоинт загрузки + `StaticFiles` |
| Голосовые, звонки | MediaRecorder / WebRTC |
| Push при закрытом приложении | Service Worker + Web Push (VAPID) |
| Редактирование, удаление | поля `edited_at`, `deleted_at` |
| Сквозное шифрование | ключи и шифрование на клиенте |

## Тесты

```bash
python3 server.py &          # нужен запущенный сервер + пользователи vova/masha
python3 tests/test_ws.py     # реалтайм, «печатает», отказ по плохому токену
node tests/test_dom.js       # 31 проверка интерфейса (нужен jsdom)
python3 tests/test_leave.py  # «покинуть чат»: группа, личный чат, последний участник
```

## Обслуживание

**Бэкап** (вся переписка — один файл):

```bash
docker compose exec messenger python3 -c "
import sqlite3
src = sqlite3.connect('/data/messenger.db')
dst = sqlite3.connect('/data/backup.db')
src.backup(dst); dst.close(); print('готово')"
docker cp syndicate-messenger:/data/backup.db ./backup-$(date +%F).db
```

**Обновление:** `git pull && docker compose up -d --build` — база в томе не трогается.

**Удалить пользователя:**

```bash
docker compose exec messenger python3 -c "
import sqlite3
c = sqlite3.connect('/data/messenger.db')
c.execute('DELETE FROM users WHERE username = ?', ('ник',))
c.commit()"
```

## Безопасность — честно

- Переписка **не имеет сквозного шифрования**: владелец сервера (ты) может прочитать базу.
- Трафик шифруется только между браузером и сервером (HTTPS).
- Нет ограничения частоты попыток входа — если сервер открыт в интернет, добавь
  rate limiting на прокси или `fail2ban`.
- `.secret`, `.env` и базу не коммить в git (уже в `.gitignore`).

Для «переписываемся своей компанией» — нормально. Для чувствительного — Signal или Matrix.


---

## Уведомления (Web Push)

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/push/key` | ключ VAPID и признак `enabled` |
| POST | `/api/push/subscribe` | сохранить подписку |
| POST | `/api/push/unsubscribe` | удалить подписку |
| POST | `/api/push/test` | уведомление себе |
| POST | `/api/chats/{id}/members` | добавить участника в группу |

Ключи VAPID генерируются при первом запуске и хранятся в таблице `settings`,
то есть на `/data` — после пересборки подписки живут.

Подробности — в `03-DESIGN-PUSH.md`.

## Уведомления в закрытом Android-приложении

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/fcm/register` | сохранить токен телефона |
| POST | `/api/fcm/unregister` | удалить токен |
| GET | `/api/fcm/status` | `enabled`, `project`, `my_devices`, `all_devices` |
| POST | `/api/fcm/test` | проверка телефонного канала |

Сервер ищет ключ сервисного аккаунта Firebase в `FCM_CREDENTIALS` (JSON строкой)
или в файле `/data/fcm-service-account.json`. Без ключа канал молча выключен.
Отправка идёт через FCM HTTP v1, JWT подписывается вручную (`cryptography`),
поэтому лишняя библиотека не нужна.

Переменная `FCM_SKIP_WHEN_ONLINE=0` отключает правило «не слать, если человек
сейчас в сети» — тогда уведомление придёт на телефон даже при открытом браузере.

Подробности — в `04-FCM-CLOSED-APP.md`.

## Фото профиля

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/avatar` | загрузить фото (`{"image": "data:image/jpeg;base64,..."}`), вернёт пользователя |
| GET | `/api/avatar/{id}?v=N` | отдать картинку, кешируется навсегда |
| DELETE | `/api/avatar` | убрать фото, вернутся инициалы |

Файлы лежат в `<папка базы>/avatars/<id>.img`: на Amvera это `/data/avatars`.
В таблице `users` колонка `avatar_ver` растёт при каждой замене и сбрасывает кеш.
При смене фото всем онлайн рассылается `{"type": "user_update", "user": {...}}`.
Принимаются JPEG, PNG, WebP до 600 КБ; клиент сам обрезает в квадрат 256×256.

## Ответы и фото в переписке

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/chats/{id}/messages` | `{"text": "...", "reply_to": 12, "image": "data:image/jpeg;base64,...", "width": 800, "height": 600}` — любой из `text`/`image` |
| GET | `/api/media/{id}?token=...` | фото из переписки, только участникам чата |

Файлы лежат в `<папка базы>/media/<id>.img`: на Amvera это `/data/media`.
Таблица `media` хранит чат, автора и размеры; `messages.reply_to` ссылается
на сообщение, на которое отвечают. Ответ приходит в сообщении как
`reply_to: {"id", "author_name", "text"}`, фото — как `media: {"id", "url",
"width", "height"}`. Принимаются JPEG, PNG, WebP до 3 МБ; клиент сам сжимает
до 1600 px по длинной стороне.

## Вход и сессии

Токен живёт 60 дней и хранится в браузере в `localStorage` (`syndicate_token`).
Соль для токенов: `SECRET_KEY` из окружения, иначе файл `.secret` рядом с базой
(на Amvera — `/data/.secret`), поэтому пересборка и перезапуск контейнера входы
не сбрасывают. `/healthz` показывает `"secret": "file"` или `"env"`.

Если при старте нет связи, приложение не разлогинивает: показывает «Нет связи с
сервером. Пробуем снова…» и повторяет попытку каждые 3 секунды. Разлогинивает
только ответ 401. Проверки: `python3 tests/test_session.py`, `node tests/test_offline.js`.

## Скорость и место чтения (версия 6.8)

- Клиент кеширует на устройстве (localStorage) профиль, список чатов, последние
  60 сообщений каждого чата и позицию чтения: `syndicate_me`, `syndicate_chats`,
  `syndicate_msgs_<chat_id>`, `syndicate_pos_<chat_id>`. При старте всё показывается
  сразу, свежее подтягивается в фоне (`/api/me` и `/api/chats` — параллельно).
- Позиция в чате хранится якорем (номер сообщения + сдвиг) и восстанавливается
  при открытии чата и после перезапуска приложения.
- Сервер: gzip (`GZipMiddleware`), список чатов — 5 запросов на весь список,
  `PRAGMA journal_mode=WAL` один раз в `init_db()`, `synchronous=NORMAL`,
  `busy_timeout=5000`.
- Статика с `?v=` отдаётся с `Cache-Control: immutable`; при обновлении файлов
  поднимай номер версии в `index.html` и `SHELL` в `sw.js`.
- Проверки: `python3 tests/test_speed.py`, `node tests/test_speed.js`.
