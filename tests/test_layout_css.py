"""6.42: габариты вёрстки в APK (WebView) и запрет писать в личный канал.

Статическая проверка правил, которые чинят вылеты за экран на телефонах 320–412 dp:
модалки шире экрана, кнопки в «Моём канале» уезжали вправо, окно не прокручивалось по высоте.
Плюс: личный канал — только просмотр (сервер + клиент), системный шрифт Android не раздувает вёрстку.
Браузер не нужен. Запуск: python3 tests/test_layout_css.py
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSS = open(os.path.join(ROOT, "static", "style.css"), encoding="utf-8").read()
IDX = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
APP = open(os.path.join(ROOT, "static", "app.js"), encoding="utf-8").read()
SRV = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
AND = open(os.path.join(ROOT, "android", "app", "src", "main", "java", "ai", "syntx",
                        "syndicate", "MainActivity.java"), encoding="utf-8").read()


def block(text, selector):
    i = text.index(selector + " {")
    return text[i:text.index("}", i)]


def main() -> int:
    res = []
    modal = block(CSS, ".modal")
    card = block(CSS, ".modal-card")
    acts = block(CSS, ".modal-actions")
    settings = block(CSS, ".settings-panel")

    res.append(("модалка: колонка сетки по ширине экрана (minmax(0, 1fr))",
                "grid-template-columns: minmax(0, 1fr)" in modal))
    res.append(("карточка модалки: может сжиматься (min-width: 0) и прокручивается по высоте",
                "min-width: 0" in card and "overflow-y: auto" in card))
    res.append(("кнопки в окнах переносятся на следующую строку",
                "flex-wrap: wrap" in acts))
    res.append(("настройки отображения не выше экрана и прокручиваются",
                "max-height:" in settings and "overflow-y: auto" in settings))
    res.append(("кнопка «Создать свой канал»: плюс — SVG 15×15, без символа «＋»",
                "width: 15px; height: 15px" in block(CSS, ".pchannel-add-plus")
                and "＋" not in IDX[IDX.index('id="my-channel-add"'):IDX.index('id="my-channel-add"') + 500]))
    res.append(("вьюпорт: width=device-width и viewport-fit=cover",
                "width=device-width" in IDX and "viewport-fit=cover" in IDX))
    res.append(("APK: системный масштаб шрифта не раздувает вёрстку (setTextZoom(100))",
                "settings.setTextZoom(100)" in AND))

    # личный канал — только просмотр
    i = SRV.index("def _channel_write_forbidden")
    fn = SRV[i:i + 900]
    res.append(("сервер: в личном канале писать нельзя никому (даже владельцу/админу)",
                "_channel_owner(row) is not None" in fn and "return True" in fn))
    res.append(("клиент: композер скрыт для личного канала и подпись «только просмотр постов»",
                "chat.is_personal_channel" in APP and "только просмотр постов" in APP))

    # 6.52–6.53: окно «Мой канал» — аватар владельца, ссылка-приглашение и крупный шрифт
    pc_card = block(CSS, ".pchannel-card")
    pc_inv = block(CSS, ".pchannel-invite-row")
    pc_acts = block(CSS, ".pchannel-actions")
    pc_ghost = block(CSS, ".pchannel-actions .ghost")
    pc_wrap = block(CSS, ".pchannel-card .ghost")
    pc_inv_in = block(CSS, ".pchannel-invite-row input")
    res.append(("окно канала: размеры текста в em — «Крупный»/«Очень крупный» масштабируют окно целиком",
                "font-size: 16px" in pc_card
                and 'html[data-text-size="large"] .pchannel-card' in CSS
                and 'html[data-text-size="xlarge"] .pchannel-card' in CSS
                and ".pchannel-card input { font-size: 1em;" in CSS))
    res.append(("окно канала: поля ссылки-приглашения переносятся, поле не сжимается в нитку",
                "flex-wrap: wrap" in pc_inv and "flex: 1 1 11em" in pc_inv_in and "min-width: 0" in pc_inv_in))
    res.append(("окно канала: кнопки — переносом по ширине, а не жёсткой сеткой 2×2",
                "display: flex; flex-wrap: wrap" in pc_acts
                and "grid-template-columns" not in pc_acts
                and "flex: 1 1 10em" in pc_ghost and "min-width: 0" in pc_ghost))
    res.append(("окно канала: текст в кнопках переносится, длинные слова не вылезают за карточку",
                "white-space: normal" in pc_wrap and "overflow-wrap: break-word" in pc_wrap
                and "overflow-wrap: anywhere" in block(CSS, ".pchannel-label")))
    res.append(("окно канала: заголовок и подпись шапки переносятся (не обрезаются в одну строку)",
                "overflow-wrap: anywhere" in block(CSS, ".pchannel-head-title")))
    res.append(("окно канала: аватар — кнопка владельца, у подписчика прячется карандаш",
                'id="pchannel-avatar"' in IDX and 'id="pchannel-avatar-slot"' in IDX
                and ".pchannel-avatar.hidden-edit .pchannel-avatar-edit" in CSS))
    res.append(("окно канала: ссылка-приглашение и карточка «только чтение» есть в разметке",
                'id="pchannel-invite-block"' in IDX and 'id="pchannel-invite"' in IDX
                and 'id="pchannel-readonly"' in IDX and 'id="pchannel-leave"' in IDX))
    res.append(("окно канала: подписчик личного канала тоже видит «⋯» (карточка + «Отписаться»)",
                "|| !!chat.is_personal_channel" in APP))

    res.append(("кнопка «вниз до конца» есть в ленте и не перекрывает поле ввода — отдельный слой .messages-area",
                'id="btn-scroll-bottom"' in IDX and 'class="messages-area"' in IDX
                and "position: relative" in block(CSS, ".messages-area")
                and "position: absolute" in block(CSS, ".scroll-bottom")))
    res.append(("кнопка «вниз до конца» прячется, пока лента внизу, и показывается при прокрутке вверх",
                "updateScrollBottomBtn" in APP and "scrollToBottom" in APP
                and 'classList.toggle("hidden"' in APP))
    res.append(("кнопка «вниз до конца» — круглая, со стрелкой SVG, без текстового символа",
                "border-radius: 50%" in block(CSS, ".scroll-bottom")
                and ".scroll-bottom svg" in CSS and "M12 5v14" in IDX))

    # 6.54: контрастные разделители и подсказка при регистрации
    res.append(("6.57: разделители частей приложения прежней толщины 1px, но контрастным цветом --line-2 (а не --line)",
                "--line-2:" in CSS
                and "2px solid var(--line-2)" not in CSS
                and "border-right: 1px solid var(--line-2)" in block(CSS, "#sidebar")
                and "border-bottom: 1px solid var(--line-2)" in block(CSS, ".chat-head")
                and "border-top: 1px solid var(--line-2)" in block(CSS, ".composer")
                and "border-bottom: 1px solid var(--line-2)" in block(CSS, ".tabs")
                and "border: 1px solid var(--line)" in block(CSS, "#auth-form input, .modal-card input")))
    res.append(("рамка поля ввода светлее прежней (#24242c), но темнее разделителей",
                "--line: #24242c" not in CSS
                and "--line: #4a4a5c" in CSS and "--line-2: #7d7d99" in CSS))
    res.append(("подсказка при регистрации: язык ввода и длина логина и пароля",
                'id="auth-hint"' in IDX
                and "3–32 символа" in IDX and "6–128 символов" in IDX and "латиница" in IDX
                and 'class="auth-hint hidden"' in IDX and ".auth-hint" in CSS
                and 'classList.toggle("hidden", mode !== "register")' in APP))
    res.append(("поля логина и пароля ограничены по длине на стороне браузера",
                'id="auth-username"' in IDX and 'minlength="3" maxlength="32"' in IDX
                and 'minlength="6" maxlength="128"' in IDX))

    # 6.55: заливка полей ввода контрастирует с основным фоном
    res.append(("поле ввода: своя светлая заливка --field-bg во всех темах",
                "--field-bg: #2e2e3d" in CSS and "--field-bg: #3d2d4c" in CSS
                and "--field-bg: #2a2a60" in CSS and "--field-bg: #26324a" in CSS))
    res.append(("заливка --field-bg применена к полю сообщения, поиску, входу и админ-формам",
                "background: var(--field-bg);" in block(CSS, "#composer-input")
                and "background: var(--field-bg);" in block(CSS, "#search")
                and "background: var(--field-bg);" in block(CSS, "#search-all-input")
                and "background: var(--field-bg);" in block(CSS, "#auth-form input, .modal-card input")
                and "background: var(--field-bg);" in block(CSS, ".admin-form input, .admin-form select")))
    res.append(("фокус поля ввода — золотая рамка с ореолом, подсказки светлее",
                "box-shadow: 0 0 0 1px rgba(var(--gold-rgb), .28)" in block(CSS, "#composer-input:focus")
                and "#composer-input::placeholder { color: #a39c8e; }" in CSS
                and "#5c574c" not in block(CSS, "#composer-input::placeholder")))

    # 6.56: поле ввода сжимается, кнопки смайлика и отправки не вылезают за экран
    res.append(("форма отправки: поле ввода сжимается (min-width: 0), кнопки фиксированной ширины",
                "min-width: 0" in block(CSS, "#composer-input")
                and "flex: 1 1 0" in block(CSS, "#composer-input")
                and "min-width: 0" in block(CSS, ".composer form")
                and "min-width: 42px" in block(CSS, ".composer-photo")
                and "min-width: 42px" in block(CSS, ".send")))
    res.append(("узкие экраны (<=420px): меньше отступы и зазоры в строке отправки",
                "@media (max-width: 420px)" in CSS
                and ".composer form { gap: 6px; }" in CSS
                and ".composer-photo, .send { width: 40px; height: 40px; flex: 0 0 40px; min-width: 40px; }" in CSS))

    failed = [r for r in res if not r[1]]
    for name, ok in res:
        print(("OK " if ok else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else
          "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
