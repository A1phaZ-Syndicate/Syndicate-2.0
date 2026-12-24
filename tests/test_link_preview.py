"""6.44: проверка превью ссылок — разбор og:-тегов, защита от внутренних адресов, кеш."""
import importlib.util
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="syndicate-lp-")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
os.environ["SECRET_KEY"] = "lp-test-key"
spec = importlib.util.spec_from_file_location("server", ROOT / "server.py")
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
from fastapi.testclient import TestClient

SAMPLE_HTML = """<!doctype html><html><head>
<title>Просто заголовок</title>
<meta property="og:title" content="Новость   дня">
<meta property="og:description" content="Коротко о главном">
<meta property="og:image" content="/img/cover.png">
<meta property="og:site_name" content="Example">
</head><body>...</body></html>"""


def main():
    # 1) разбор og:-тегов; относительная картинка становится абсолютной
    pv = srv._lp_parse(SAMPLE_HTML, "https://example.com/news/1")
    assert pv["title"] == "Новость дня", pv
    assert pv["description"] == "Коротко о главном"
    assert pv["image"] == "https://example.com/img/cover.png", pv
    assert pv["site"] == "Example"

    # без og: — берём <title> и description, картинки нет
    plain = srv._lp_parse("<html><head><title>  Привет  мир </title>"
                         "<meta name='description' content='Описание'></head></html>", "https://a.example/")
    assert plain["title"] == "Привет мир" and plain["description"] == "Описание" and plain["image"] == "", plain

    # 2) внутренние адреса серверу запрещены (SSRF)
    for bad in ["http://127.0.0.1/", "http://localhost:8000/", "http://10.0.0.5/",
                "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data/",
                "http://[::1]/", "ftp://example.com/x", "javascript:alert(1)"]:
        assert srv._lp_public_url(bad) is False, bad
    assert srv._lp_public_url("http://8.8.8.8/page") is True

    # 3) эндпоинт: авторизация, валидация, кеш
    c = TestClient(srv.app)
    data = c.post("/api/register", json={"username": "alice", "password": "secret123",
                                         "display_name": "Алиса"}).json()
    h = {"Authorization": "Bearer " + data["token"]}
    assert c.get("/api/link-preview", params={"url": "https://example.com/x"}).status_code == 401
    assert c.get("/api/link-preview", headers=h, params={"url": "ftp://example.com/x"}).status_code == 400

    calls = []
    orig_fetch, orig_public = srv._lp_fetch, srv._lp_public_url

    def fake_fetch(url):
        calls.append(url)
        if "broken" in url:
            return None
        return {"title": "Новость дня", "description": "Коротко", "image": "https://example.com/i.png", "site": "Example"}

    srv._lp_fetch = fake_fetch
    srv._lp_public_url = lambda u: True
    try:
        r = c.get("/api/link-preview", headers=h, params={"url": "https://example.com/news"})
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True and j["title"] == "Новость дня" and j["url"] == "https://example.com/news", j
        assert calls == ["https://example.com/news"]
        # повторный запрос той же ссылки — из кеша, сайт второй раз не дёргаем
        r2 = c.get("/api/link-preview", headers=h, params={"url": "https://example.com/news"})
        assert r2.json()["title"] == "Новость дня" and len(calls) == 1

        # неудача тоже кешируется: ok:false, повторно не ходим
        bad = c.get("/api/link-preview", headers=h, params={"url": "https://example.com/broken"})
        assert bad.status_code == 200 and bad.json()["ok"] is False
        bad2 = c.get("/api/link-preview", headers=h, params={"url": "https://example.com/broken"})
        assert bad2.json()["ok"] is False and len(calls) == 2
    finally:
        srv._lp_fetch, srv._lp_public_url = orig_fetch, orig_public

    # 4) внутренний адрес: ok:false и в сеть не ходим
    calls.clear()
    srv._lp_fetch = fake_fetch
    try:
        r = c.get("/api/link-preview", headers=h, params={"url": "http://127.0.0.1/admin"})
        assert r.status_code == 200 and r.json()["ok"] is False and calls == []
    finally:
        srv._lp_fetch = orig_fetch

    print("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ:", 17)


if __name__ == "__main__":
    main()
