import threading
import time

import pytest

from headroom import library
from headroom.preview import model
from test_backend import live_env
from test_cold_start import _inflate
from test_watched import _payloads


def _live_payloads():
    payloads, movies, series, _history = _inflate(_payloads())
    return payloads, movies, series


def test_live_mode_never_loads_fixture_files():
    model.clear_runtime()
    model.set_live(True)
    try:
        with pytest.raises(KeyError):
            model._load("radarr_movies.json")
        assert model._optional_payload("look.json", {"incomplete": []}) == {"incomplete": []}
    finally:
        model.set_live(False)
        model.clear_runtime()


def test_validation_rejects_a_fixture_view():
    model.clear_runtime()
    view = model.page_data()
    view["category_events"] = []
    view["watch_version"] = model.WATCH_VERSION
    assert library.view_looks_like_fixture(view)
    assert not library.view_is_acceptable(view, None)

    previous = {
        "chart": {"key": "used"},
        "category_events": [],
        "entries": [{"id": "movie-%d" % n, "kind": "movie", "title": "Film %d" % n, "path": "/srv/%d" % n}
                    for n in range(10)]
        + [{"id": "show-%d" % n, "kind": "show", "title": "Show %d" % n, "path": "/srv/s%d" % n}
           for n in range(10)],
    }
    smaller = {
        "chart": {"key": "used"},
        "category_events": [],
        "entries": previous["entries"][:4],
    }
    assert not library.view_is_acceptable(smaller, previous)


def test_request_during_rebuild_does_not_serve_fixture_data(live_env, monkeypatch):
    cfg, store, _mon, _fake, _conf = live_env
    payloads, movies, series = _live_payloads()
    view = library._build_view(payloads, int(time.time()), store, cfg)
    assert view is not None
    assert not library.view_looks_like_fixture(view)
    store.save_library_state(
        payloads=payloads, movies=movies, series=series, view=view,
        synced_at=int(time.time()), library_at=int(time.time()),
    )

    started = threading.Event()
    release = threading.Event()
    real = model.page_data

    def slow_page_data(state="ready"):
        if threading.current_thread().name == "rebuild":
            started.set()
            release.wait(3)
        return real(state)

    monkeypatch.setattr(model, "page_data", slow_page_data)
    built = {}

    def rebuild():
        built["view"] = library._build_view(payloads, int(time.time()), store, cfg)

    worker = threading.Thread(target=rebuild, name="rebuild")
    worker.start()
    assert started.wait(3)
    library.activate(cfg, store)
    served = model.page_data()
    titles = {entry.get("title") for entry in served.get("entries") or []}
    assert "Harbor Frequency" not in titles
    assert "Paper Satellites" not in titles
    release.set()
    worker.join(5)
    assert built.get("view") is not None
    rebuilt_titles = {entry.get("title") for entry in built["view"].get("entries") or []}
    assert "Harbor Frequency" not in rebuilt_titles
    assert any(str(title).startswith("Live ") or str(title).startswith("Catalog ") for title in rebuilt_titles)


def test_startup_discards_a_saved_fixture_view(live_env):
    cfg, store, _mon, _fake, _conf = live_env
    model.clear_runtime()
    fixture_view = model.page_data()
    fixture_view["category_events"] = []
    fixture_view["watch_version"] = model.WATCH_VERSION
    payloads, movies, series = _live_payloads()
    store.save_library_state(
        payloads=payloads, movies=movies, series=series, view=fixture_view,
        synced_at=int(time.time()), library_at=int(time.time()),
    )
    try:
        library.activate(cfg, store)
        served = model.page_data()
        titles = {entry.get("title") for entry in served.get("entries") or []}
        assert "Harbor Frequency" not in titles
    except library.LibraryError as exc:
        assert "Still loading your library" in str(exc)
    saved = (store.library_meta() or {}).get("view")
    assert not library.view_looks_like_fixture(saved)
