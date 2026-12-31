import time
from types import SimpleNamespace

from headroom import replace


def wait_done(store, item_id, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        job = store.replace_jobs().get(item_id) or {}
        if job.get("state") not in ("queued", "searching", "swapping"):
            return job
        time.sleep(0.1)
    return store.replace_jobs().get(item_id) or {}


def test_background_swap_grabs_best_fixture_release(tmp_path, monkeypatch):
    from headroom.storage import Store
    store = Store(tmp_path / "headroom.db")
    monkeypatch.setattr(replace, "FIXTURE_SEARCH_SECONDS", 0)
    monkeypatch.setattr(replace.library, "source_of", lambda cfg: "fixture")
    monkeypatch.setattr(replace, "_entry", lambda item_id: {
        "id": item_id, "title": "Sample Film", "bytes": 20 * 1024 ** 3,
    })
    cfg = SimpleNamespace(base_url="/headroom", library_source="fixture")
    started = replace.start_background(cfg, store, ["movie-101"], swap=True)
    assert started["queued"] == ["movie-101"]
    job = wait_done(store, "movie-101")
    assert job["background"] is True
    assert job["state"] == "grabbed"
    assert job["saved_bytes"] > 0


def test_background_swap_records_reason_when_nothing_found(tmp_path, monkeypatch):
    from headroom.storage import Store
    store = Store(tmp_path / "headroom.db")
    monkeypatch.setattr(replace, "FIXTURE_SEARCH_SECONDS", 0)
    monkeypatch.setattr(replace, "search", lambda *a, **k: {
        "releases": [], "message": "No releases from indexers",
    })
    monkeypatch.setattr(replace, "_entry", lambda item_id: {"id": item_id, "title": "Lomu", "bytes": 1})
    cfg = SimpleNamespace(base_url="/headroom", library_source="fixture")
    replace.start_background(cfg, store, ["movie-2"], efficient=True)
    job = wait_done(store, "movie-2")
    assert job["state"] == "no_release"
    assert job["message"] == "No releases from indexers"


def test_push_uses_vapid_object(monkeypatch, tmp_path):
    from headroom import push
    seen = {}

    def fake_webpush(**kwargs):
        seen["key"] = kwargs["vapid_private_key"]
        class R:
            status_code = 201
        return R()

    monkeypatch.setattr(push, "webpush", fake_webpush)
    push.ensure_vapid(str(tmp_path))
    status = push.send_one(str(tmp_path), {
        "endpoint": "https://web.push.apple.com/x", "p256dh": "a", "auth": "b",
    }, {"title": "t"})
    assert status == 201
    assert not isinstance(seen["key"], str)


def test_connections_keep_wal_and_wait_longer(tmp_path):
    from headroom.storage import Store
    store = Store(tmp_path / "headroom.db")
    with store._connect() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000
