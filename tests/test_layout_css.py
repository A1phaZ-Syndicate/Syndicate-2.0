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

    failed = [r for r in res if not r[1]]
    for name, ok in res:
        print(("OK " if ok else "FAIL ") + name)
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: %d" % len(res) if not failed else
          "\nПРОВАЛЕНО: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
