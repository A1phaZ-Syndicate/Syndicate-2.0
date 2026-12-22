"""Вложения постов Telegram (6.40): альбом «видео + фото», несколько видео, «кружки» — ничего не теряется.

Сеть не нужна. Запуск: python3 tests/test_feed_album_media.py
"""
import importlib.util
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="syndicate-feed-album-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "feed-album-test-key"
os.environ["FEED_ENABLED"] = "0"
os.environ.pop("ADMIN_USERNAMES", None)

spec = importlib.util.spec_from_file_location("server", os.path.join(ROOT, "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)


def post(pid, text, inner=""):
    return ('<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="demo_chan/%d">'
            '<div class="tgme_widget_message_bubble">%s'
            '<div class="tgme_widget_message_text js-message_text">%s</div>'
            '<a class="tgme_widget_message_date" href="https://t.me/demo_chan/%d">'
            '<time datetime="2026-01-02T03:04:05+00:00" class="time">03:04</time></a>'
            '</div></div></div>' % (pid, inner, text or "", pid))


def photo(name):
    return ('<a class="tgme_widget_message_photo_wrap grouped_media_wrap" href="https://t.me/demo_chan/1" '
            'style="width:225px;background-image:url(\'https://cdn.example.com/%s\')"></a>' % name)


def video_player(vname, thumbname):
    return ('<a class="tgme_widget_message_video_player grouped_media_wrap" href="https://t.me/demo_chan/2">'
            '<i class="tgme_widget_message_video_thumb" style="background-image:url(\'https://cdn.example.com/%s\')"></i>'
            '<div class="tgme_widget_message_video_wrap"><video src="https://cdn.example.com/%s" '
            'class="tgme_widget_message_video"></video></div></a>' % (thumbname, vname))


def roundvideo(thumbname, vname):
    return ('<div class="tgme_widget_message_roundvideo_player">'
            '<div class="tgme_widget_message_roundvideo_wrap">'
            '<i class="tgme_widget_message_roundvideo_thumb" '
            'style="background-image:url(\'https://cdn.example.com/%s\')"></i>'
            '<video src="https://cdn.example.com/%s"></video></div></div>' % (thumbname, vname))


def widget_html():
    return "".join([
        # 1: альбом «видео + два фото» — раньше кадр-превью видео терялся
        post(1, "Альбом с видео", video_player("a1.mp4", "a1.jpg") + photo("p1.jpg") + photo("p2.jpg")),
        # 2: два видео в одном альбоме — раньше сохранялось только первое
        post(2, "Два видео", video_player("v1.mp4", "v1.jpg") + video_player("v2.mp4", "v2.jpg")),
        # 3: «кружок» — раньше не попадал в канал вовсе
        post(3, "Кружок", roundvideo("r3.jpg", "r3.mp4")),
        # 4: обычное фото
        post(4, "Фото", photo("p4.jpg")),
    ])


def main() -> int:
    res = []
    posts = {p["id"]: p for p in srv._tg_posts(widget_html(), "demo_chan")}

    m1 = posts[1]["media"]
    res.append(("альбом «видео + фото»: 3 вложения по порядку",
                [it["kind"] for it in m1] == ["video", "photo", "photo"]))
    res.append(("у видео из альбома есть и файл, и кадр-превью",
                m1[0]["url"] == "https://cdn.example.com/a1.mp4"
                and m1[0]["thumb"] == "https://cdn.example.com/a1.jpg"))
    res.append(("фото альбома — оба, в прежних полях images",
                posts[1]["images"] == ["https://cdn.example.com/p1.jpg", "https://cdn.example.com/p2.jpg"]))

    m2 = posts[2]["media"]
    res.append(("два видео альбома — оба сохранены",
                [it["url"] for it in m2] == ["https://cdn.example.com/v1.mp4",
                                             "https://cdn.example.com/v2.mp4"]
                and [it["thumb"] for it in m2] == ["https://cdn.example.com/v1.jpg",
                                                   "https://cdn.example.com/v2.jpg"]))

    m3 = posts[3]["media"]
    res.append(("«кружок» — видео с кадром-превью",
                len(m3) == 1 and m3[0]["kind"] == "video"
                and m3[0]["url"] == "https://cdn.example.com/r3.mp4"
                and m3[0]["thumb"] == "https://cdn.example.com/r3.jpg"))

    res.append(("обычное фото — как раньше",
                posts[4]["images"] == ["https://cdn.example.com/p4.jpg"]
                and posts[4]["media"] == [{"kind": "photo", "url": "https://cdn.example.com/p4.jpg", "thumb": ""}]))

    failed = [name for name, ok in res if not ok]
    for name, ok in res:
        print(("OK   " if ok else "FAIL ") + name)
    print("\n" + (f"ПРОВАЛЕНО: {len(failed)}" if failed else f"ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: {len(res)}"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
