from headroom.app import create_app
from test_backend import live_env, _auth_client
from test_preview import _client, env


def test_manifest_describes_the_headroom_app(env):
    client = _client(env)
    page = client.get("/headroom/")
    body = page.data.decode("utf-8")
    assert 'rel="manifest"' in body
    assert 'crossorigin="use-credentials"' in body
    assert 'name="apple-mobile-web-app-capable"' in body
    assert "viewport-fit=cover" in body
    assert 'apple-touch-icon' in body
    assert 'media="(prefers-color-scheme: light)"' in body
    assert 'media="(prefers-color-scheme: dark)"' in body

    resp = client.get("/headroom/manifest.webmanifest")
    assert resp.status_code == 200
    assert "application/manifest+json" in resp.headers.get("Content-Type", "")
    assert "no-cache" in resp.headers.get("Cache-Control", "")
    data = resp.get_json()
    assert data["name"] == "Headroom"
    assert data["short_name"] == "Headroom"
    assert data["start_url"] == "/headroom/"
    assert data["scope"] == "/headroom/"
    assert data["display"] == "standalone"
    assert data["theme_color"]
    assert data["background_color"]
    sizes = {icon["sizes"] for icon in data["icons"]}
    purposes = {icon.get("purpose") for icon in data["icons"]}
    assert "192x192" in sizes
    assert "512x512" in sizes
    assert "maskable" in purposes
    for icon in data["icons"]:
        assert icon["src"].startswith("/headroom/static/preview/icons/")
        icon_resp = client.get(icon["src"])
        assert icon_resp.status_code == 200
        assert icon_resp.data[:8] == b"\x89PNG\r\n\x1a\n"
    touch = client.get("/headroom/static/preview/icons/apple-touch-icon.png")
    assert touch.status_code == 200
    assert touch.data[:8] == b"\x89PNG\r\n\x1a\n"

    def png_size(data):
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")

    assert png_size(client.get("/headroom/static/preview/icons/icon-192.png").data) == (192, 192)
    assert png_size(client.get("/headroom/static/preview/icons/icon-512.png").data) == (512, 512)
    assert png_size(client.get("/headroom/static/preview/icons/icon-maskable-512.png").data) == (512, 512)
    assert png_size(touch.data) == (180, 180)


def test_service_worker_caches_only_the_shell(env):
    client = _client(env)
    resp = client.get("/headroom/sw.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers.get("Content-Type", "")
    assert resp.headers.get("Service-Worker-Allowed") == "/headroom/"
    assert "no-cache" in resp.headers.get("Cache-Control", "")
    body = resp.data.decode("utf-8")
    assert "static/preview/preview.css" in body
    assert "static/preview/preview.js" in body
    assert "/api/" in body
    assert 'request.mode === "navigate"' in body
    assert "fetch(request)" in body
    page_branch = body.split("if (page)", 1)[1].split("if (!isShell", 1)[0]
    assert "fetch(request)" in page_branch
    assert "cache.put" not in page_branch
    assert "caches.match" not in page_branch
    page = client.get("/headroom/").data.decode("utf-8")
    assert 'data-sw="/headroom/sw.js"' in page
    assert 'data-sw-scope="/headroom/"' in page


def test_manifest_and_icons_are_public_but_service_worker_requires_auth(live_env):
    cfg, store, mon, _fake, _conf = live_env
    client = create_app(cfg, store, mon).test_client()
    # iOS fetches the home-screen icon and manifest without credentials.
    assert client.get("/headroom/manifest.webmanifest").status_code == 200
    assert client.get("/headroom/static/preview/icons/apple-touch-icon.png").status_code == 200
    assert client.get("/headroom/static/preview/preview.js").status_code == 401
    assert client.get("/headroom/sw.js").status_code == 401
    authed = _auth_client(cfg, store, mon)
    assert authed.get("/headroom/manifest.webmanifest").status_code == 200
    assert authed.get("/headroom/sw.js").status_code == 200
    assert authed.get("/headroom/manifest.webmanifest").get_json()["scope"] == "/headroom/"
