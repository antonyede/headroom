import time

from headroom import library
from headroom.preview import model
from test_backend import live_env, _auth_client
from test_fixture_race import _live_payloads


FIXTURE_USERS = {"Nora", "Theo", "Priya", "Sam", "Wren", "Alexandria Montgomery-Whitfield"}


LIVE_USERS = ["Ada Plex", "Bo Plex", "Cy Plex", "Dee Plex", "Eli Plex"]


def _live_users(payloads):
    rows = payloads["get_users_table.json"]["response"]["data"]["data"]
    names = []
    for index, row in enumerate(rows):
        name = LIVE_USERS[index] if index < len(LIVE_USERS) else "Plex user %d" % index
        row["friendly_name"] = name
        row["username"] = name.lower().replace(" ", "-")
        names.append(name)
    return names


def _save_live_view(cfg, store, payloads, movies, series):
    view = library._build_view(payloads, int(time.time()), store, cfg)
    assert view is not None
    store.save_library_state(
        payloads=payloads, movies=movies, series=series, view=view,
        synced_at=int(time.time()), library_at=int(time.time()),
    )
    store.set_schema_version(2)
    return view


def test_live_settings_lists_snapshot_users_from_the_saved_view(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    payloads, movies, series = _live_payloads()
    expected = _live_users(payloads)
    view = _save_live_view(cfg, store, payloads, movies, series)
    assert view.get("known_users") == expected

    def no_rebuild(*_args, **_kwargs):
        raise AssertionError("settings request rebuilt the library")

    monkeypatch.setattr(library, "start_warm", lambda *a, **k: None)
    monkeypatch.setattr(library, "_build_view", no_rebuild)
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/settings")
    assert page.status_code == 200
    body = page.data.decode("utf-8")
    for name in expected:
        assert name in body
    for name in FIXTURE_USERS:
        assert name not in body
    assert "Live Harbor Frequency" in client.get("/headroom/").data.decode("utf-8")
    assert model._RUNTIME.get("payloads") is None
    csrf = body.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    saved = client.post("/headroom/settings", data={"csrf": csrf, "key_user": expected[0]})
    assert saved.status_code == 200
    assert store.setting("key_users") == [expected[0]]


def test_live_settings_reads_users_from_an_older_saved_view(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    payloads, movies, series = _live_payloads()
    expected = _live_users(payloads)
    view = _save_live_view(cfg, store, payloads, movies, series)
    view = dict(view)
    view.pop("known_users", None)
    store.save_library_state(view=view)
    library.publish_view(store, view)
    monkeypatch.setattr(library, "start_warm", lambda *a, **k: None)
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/settings")
    assert page.status_code == 200
    body = page.data.decode("utf-8")
    for name in expected:
        assert name in body
    for name in FIXTURE_USERS:
        assert name not in body


def test_live_settings_without_users_is_an_empty_state(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    payloads, movies, series = _live_payloads()
    view = _save_live_view(cfg, store, payloads, movies, series)
    view = dict(view)
    view["known_users"] = []
    store.save_library_state(payloads={"quota.json": {}}, view=view)
    library.publish_view(store, view)
    monkeypatch.setattr(library, "start_warm", lambda *a, **k: None)
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/settings")
    assert page.status_code == 200
    body = page.data.decode("utf-8")
    assert "Users will appear after the first sync" in body
    for name in FIXTURE_USERS:
        assert name not in body


def test_live_sample_states_keep_serving_the_saved_view(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    payloads, movies, series = _live_payloads()
    _live_users(payloads)
    _save_live_view(cfg, store, payloads, movies, series)
    monkeypatch.setattr(library, "start_warm", lambda *a, **k: None)
    client = _auth_client(cfg, store, mon)
    for state in ("loading", "empty", "error"):
        page = client.get("/headroom/?state=" + state)
        assert page.status_code == 200
        body = page.data.decode("utf-8")
        assert "Live Harbor Frequency" in body
        assert 'data-state="ready"' in body


def test_live_incomplete_plan_does_not_need_the_source_snapshot(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    payloads, movies, series = _live_payloads()
    view = _save_live_view(cfg, store, payloads, movies, series)
    monkeypatch.setattr(library, "start_warm", lambda *a, **k: None)
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/")
    csrf = page.data.decode("utf-8").split('data-csrf="', 1)[1].split('"', 1)[0]
    items = ((view.get("look") or {}).get("incomplete") or {}).get("items") or []
    item_id = items[0]["id"] if items else "missing"
    resp = client.post(
        "/headroom/api/look/incomplete/plan",
        json={"ids": [item_id]},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code != 500
