import re
import shutil
from pathlib import Path

import headroom.app as app_module
from headroom import __version__
from test_backend import live_env
from test_preview import _client, env


def make_client(env):
    cfg, store, mon, _conf = env
    return app_module.create_app(cfg, store, mon)


def test_each_asset_change_busts_urls_and_service_worker(env, tmp_path, monkeypatch):
    package = tmp_path / "package"
    source = Path(app_module.__file__).resolve().parent
    package.mkdir()
    for name in ("static", "templates"):
        shutil.copytree(source / name, package / name)

    first = make_client(env)
    version = first.config["HEADROOM_ASSET_VERSION"]
    page = first.test_client().get("/headroom/fixes")
    assert page.status_code == 200
    assert "no-cache" in page.headers["Cache-Control"]
    html = page.get_data(as_text=True)
    refs = re.findall(r'(?:src|href)="([^"]*preview\.(?:css|js)[^"]*)"', html)
    assert len(refs) == 2
    assert all(ref.endswith("?v=" + version) for ref in refs)
    sw = first.test_client().get("/headroom/sw.js").get_data(as_text=True)
    assert 'var CACHE = "headroom-shell-" + VERSION;' in sw
    assert '__HEADROOM_ASSET_VERSION__' not in sw
    assert version in sw
    assert "self.skipWaiting()" in sw and "self.clients.claim()" in sw

    monkeypatch.setattr(app_module, "__file__", str(package / "app.py"))
    same = make_client(env)
    assert same.config["HEADROOM_ASSET_VERSION"] == version
    with (package / "static" / "preview" / "preview.css").open("a") as f:
        f.write("\n/* changed deployment */\n")
    changed = make_client(env)
    new_version = changed.config["HEADROOM_ASSET_VERSION"]
    assert new_version != version
    client = changed.test_client()
    assert new_version in client.get("/headroom/sw.js").get_data(as_text=True)
    changed_html = client.get("/headroom/fixes").get_data(as_text=True)
    assert "preview.css?v=" + new_version in changed_html
    assert client.get("/headroom/static/preview/preview.css?v=" + version).headers["Cache-Control"] == "no-cache"


def test_unauthorized_static_response_is_not_cached(live_env):
    cfg, store, mon, _fake, _conf = live_env
    client = app_module.create_app(cfg, store, mon).test_client()
    resp = client.get("/headroom/static/preview/preview.js")
    assert resp.status_code == 401
    assert resp.headers["Cache-Control"] == "no-store"
