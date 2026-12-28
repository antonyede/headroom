import json
import sqlite3
import time
from copy import deepcopy
from pathlib import Path

from headroom import library, localdb
from headroom.preview import model
from test_backend import _auth_client, live_env
from test_preview import _client, env


FIXTURES = Path(model.FIXTURES_DIR)


def _payloads():
    data = {}
    for path in FIXTURES.glob("*.json"):
        data[path.name] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _history(payloads):
    return payloads["get_history.json"]["response"]["data"]["data"]


def _movie(payloads, movie_id):
    return next(row for row in payloads["radarr_movies.json"] if row["id"] == movie_id)


def _show(payloads, show_id):
    return next(row for row in payloads["sonarr_series.json"] if row["id"] == show_id)


def _entry(item_id):
    return next(row for row in model.build_library()["entries"] if row["id"] == item_id)


def _play(**fields):
    row = {
        "id": fields.pop("id", 9001),
        "date": fields.pop("date", 1700001000),
        "user": "mira",
        "friendly_name": "Mira",
        "media_type": "movie",
        "rating_key": "",
        "title": "",
        "year": "",
        "grandparent_title": "",
        "grandparent_rating_key": "",
        "parent_media_index": "",
        "media_index": "",
        "guid": "",
        "grandparent_guid": "",
        "percent_complete": "100",
        "watched_status": "1",
    }
    row.update(fields)
    return row


def test_old_rating_key_matches_by_guid():
    payloads = _payloads()
    movie = _movie(payloads, 103)
    movie["_plex_key"] = "294001"
    _history(payloads).append(_play(
        rating_key="186831", title="Something Else", year=1999,
        guid="tmdb://500103",
    ))
    model.use_runtime(payloads, model.NOW)
    try:
        entry = _entry("movie-103")
        assert entry["never"] is False
        assert entry["last_watched_ts"] == 1700001000
        assert entry["watchers"][0]["name"] == "Mira"
    finally:
        model.clear_runtime()


def test_title_year_ignores_a_trailing_year():
    payloads = _payloads()
    movie = _movie(payloads, 103)
    movie["title"] = "Copper Lanterns"
    _history(payloads).append(_play(
        id=9002, rating_key="1", title="Copper Lanterns (2018)", year=2018,
    ))
    show = _show(payloads, 307)
    show["title"] = "Moth & Marrow (2017)"
    _history(payloads).append(_play(
        id=9003, media_type="episode", rating_key="2",
        grandparent_rating_key="3", grandparent_title="Moth & Marrow",
        title="Pilot", parent_media_index=1, media_index=1, year=2017,
    ))
    model.use_runtime(payloads, model.NOW)
    try:
        assert _entry("movie-103")["never"] is False
        assert _entry("show-307")["never"] is False
    finally:
        model.clear_runtime()


def test_duplicate_plex_copies_share_plays():
    payloads = _payloads()
    movie = _movie(payloads, 103)
    movie["_plex_key"] = "294728"
    payloads["plex_watch.json"] = {
        "aliases": {"294728": ["282886", "294728"], "282886": ["282886", "294728"]},
        "guids": {
            "294728": ["plex://movie/local", "tmdb://500103"],
            "282886": ["local://282886", "tmdb://500103"],
        },
        "items": {},
        "seasons": {},
    }
    _history(payloads).append(_play(
        rating_key="282886", title="Other Copy", year=1990, guid="local://282886",
    ))
    model.use_runtime(payloads, model.NOW)
    try:
        entry = _entry("movie-103")
        assert entry["never"] is False
        assert entry["_plays"] == 1
    finally:
        model.clear_runtime()


def test_plex_view_count_and_partial_watch():
    payloads = _payloads()
    movie = _movie(payloads, 103)
    movie["_plex_key"] = "9001"
    show = _show(payloads, 307)
    show["_plex_key"] = "9002"
    payloads["plex_watch.json"] = {
        "aliases": {},
        "guids": {},
        "items": {
            "9001": {"view_count": 2, "view_rows": 0, "last_viewed_at": 1600000000, "partial": False},
            "9002": {"view_count": 0, "view_rows": 0, "last_viewed_at": 1600000100, "partial": True},
        },
        "seasons": {},
    }
    model.use_runtime(payloads, model.NOW)
    try:
        watched = _entry("movie-103")
        assert watched["never"] is False
        assert watched["last_watched_ts"] == 1600000000
        partial = _entry("show-307")
        assert partial["never"] is False
        assert partial["last_watched_ts"] == 1600000100
        assert "Partly watched in Plex." in partial["notes"]
    finally:
        model.clear_runtime()


def test_empty_sonarr_series_are_hidden():
    payloads = _payloads()
    payloads["sonarr_series.json"].append({
        "id": 999, "title": "Empty Shelf", "year": 2024, "path": "/tv/Empty Shelf",
        "monitored": True, "runtime": 45, "added": "2020-01-01T00:00:00Z",
        "status": "ended", "tvdbId": 1, "titleSlug": "empty-shelf",
        "seasons": [{"seasonNumber": 1, "monitored": True,
                     "statistics": {"episodeFileCount": 0, "sizeOnDisk": 0}}],
    })
    model.use_runtime(payloads, model.NOW)
    try:
        ids = {row["id"] for row in model.build_library()["entries"]}
        assert "show-999" not in ids
        assert "show-307" in ids
    finally:
        model.clear_runtime()


def test_tautulli_reader_keeps_guid(tmp_path):
    path = str(tmp_path / "tautulli.db")
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE session_history (
            id INTEGER PRIMARY KEY, rating_key INTEGER, parent_rating_key INTEGER,
            grandparent_rating_key INTEGER, media_type TEXT, user TEXT, user_id INTEGER,
            friendly_name TEXT, started INTEGER, stopped INTEGER,
            watched_status INTEGER, percent_complete INTEGER
        );
        CREATE TABLE session_history_metadata (
            id INTEGER PRIMARY KEY, title TEXT, year INTEGER, grandparent_title TEXT,
            parent_media_index INTEGER, media_index INTEGER, guid TEXT, grandparent_guid TEXT
        );
        INSERT INTO session_history VALUES
            (7, 186831, NULL, NULL, 'movie', 'mira', 1, 'Mira', 1700000900, 1700001000, 1, 100);
        INSERT INTO session_history_metadata VALUES
            (7, 'Copper Lanterns', 2018, '', NULL, NULL, 'tmdb://500103', '');
    """)
    db.commit()
    db.close()
    rows, highest = localdb.read_tautulli_history(path, 0)
    assert highest == 7
    assert rows[0]["guid"] == "tmdb://500103"
    assert rows[0]["rating_key"] == 186831


def test_plex_reader_counts_views_and_partial(tmp_path):
    path = str(tmp_path / "plex.db")
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE metadata_items (
            id INTEGER PRIMARY KEY, metadata_type INTEGER, parent_id INTEGER,
            title TEXT, year INTEGER, added_at INTEGER, guid TEXT, "index" INTEGER
        );
        CREATE TABLE metadata_item_settings (
            id INTEGER PRIMARY KEY, account_id INTEGER, guid TEXT,
            view_count INTEGER, last_viewed_at INTEGER
        );
        CREATE TABLE metadata_item_views (
            id INTEGER PRIMARY KEY, guid TEXT, viewed_at INTEGER
        );
        INSERT INTO metadata_items VALUES
            (11, 1, NULL, 'Watched Film', 2018, 1500000000, 'plex://movie/watched', 1),
            (12, 1, NULL, 'Partial Film', 2018, 1500000000, 'plex://movie/partial', 1),
            (13, 1, NULL, 'Views Film', 2018, 1500000000, 'plex://movie/views', 1);
        INSERT INTO metadata_item_settings VALUES
            (1, 1, 'plex://movie/watched', 2, 1600000000),
            (2, 1, 'plex://movie/partial', 0, 1600000100);
        INSERT INTO metadata_item_views VALUES
            (1, 'plex://movie/views', 1600000200);
    """)
    db.commit()
    db.close()
    items = localdb.read_plex_items(path)
    assert items["11"]["watch"]["view_count"] == 2
    assert items["11"]["watch"]["partial"] is False
    assert items["12"]["watch"]["partial"] is True
    assert items["12"]["watch"]["view_count"] == 0
    assert items["13"]["watch"]["view_rows"] == 1
    assert items["13"]["watch"]["last_viewed_at"] == 1600000200


def test_local_history_backfill_does_not_call_tautulli(live_env, tmp_path):
    cfg, store, mon, fake, _conf = live_env
    tautulli = str(tmp_path / "tautulli.db")
    db = sqlite3.connect(tautulli)
    db.executescript("""
        CREATE TABLE users (
            user_id INTEGER, username TEXT, friendly_name TEXT, last_seen INTEGER
        );
        CREATE TABLE session_history (
            id INTEGER PRIMARY KEY, rating_key INTEGER, parent_rating_key INTEGER,
            grandparent_rating_key INTEGER, media_type TEXT, user TEXT, user_id INTEGER,
            friendly_name TEXT, started INTEGER, stopped INTEGER,
            watched_status INTEGER, percent_complete INTEGER
        );
        CREATE TABLE session_history_metadata (
            id INTEGER PRIMARY KEY, title TEXT, year INTEGER, grandparent_title TEXT,
            parent_media_index INTEGER, media_index INTEGER, guid TEXT, grandparent_guid TEXT
        );
        INSERT INTO users VALUES (1, 'mira', 'Mira', 1800000000);
        INSERT INTO session_history VALUES
            (7, 501, NULL, NULL, 'movie', 'mira', 1, 'Mira', 1700000900, 1700001000, 1, 100);
        INSERT INTO session_history_metadata VALUES
            (7, 'Paper Lantern', 2019, '', NULL, NULL, 'tmdb://4242', '');
    """)
    db.commit()
    db.close()
    cfg.tautulli_db_path = tautulli
    store.add_history([{
        "id": 7, "date": 1700001000, "rating_key": 501, "media_type": "movie",
        "user": "mira", "friendly_name": "Mira", "title": "Paper Lantern", "year": 2019,
        "watched_status": 1, "percent_complete": 100,
    }])
    store.save_library_state(history_max_id=7, history_complete=1)
    assert store.history_needs_guid()
    fake.calls.clear()
    assert library.sync(cfg, store, full=True)["ok"]
    assert not any("cmd=get_history" in call["url"] for call in fake.calls)
    rows = store.history_rows()
    assert rows[0]["guid"] == "tmdb://4242"


def test_fixture_history_loads_on_demand(env):
    client = _client(env)
    page = client.get("/headroom/reclaim")
    body = page.data.decode("utf-8")
    assert "Copper Lanterns" in body
    detail = client.get("/headroom/api/library/item-detail?id=movie-101")
    assert detail.status_code == 200
    assert "Watch history" in detail.data.decode("utf-8")
    data = client.get("/headroom/api/library/item-history?id=movie-101").get_json()
    assert data["watchers"]
    assert data["watchers"][0]["history"]


def test_poster_etag_and_long_cache(env):
    client = _client(env)
    first = client.get("/headroom/art/movie-101")
    assert first.status_code == 200
    assert "max-age=2592000" in first.headers.get("Cache-Control", "")
    etag = first.headers.get("ETag")
    assert etag
    again = client.get("/headroom/art/movie-101", headers={"If-None-Match": etag})
    assert again.status_code == 304


def test_duplicate_copies_alias_by_title_without_a_shared_id():
    payloads = _payloads()
    movie = _movie(payloads, 103)
    movie["_plex_key"] = "294728"
    watch = library._plex_watch_payload({
        "294728": {
            "rating_key": "294728", "metadata_type": 1, "title": "Copper Lanterns",
            "year": 2018, "guid": "plex://movie/current", "guids": [], "watch": {},
        },
        "282886": {
            "rating_key": "282886", "metadata_type": 1, "title": "Copper Lanterns",
            "year": 2018, "guid": "local://282886", "guids": [], "watch": {},
        },
    })
    assert "282886" in watch["aliases"]["294728"]
    payloads["plex_watch.json"] = watch
    _history(payloads).append(_play(
        rating_key="282886", title="A Different Cut", year=1999, guid="local://282886",
    ))
    model.use_runtime(payloads, model.NOW)
    try:
        entry = _entry("movie-103")
        assert entry["never"] is False
        assert entry["watchers"][0]["name"] == "Mira"
    finally:
        model.clear_runtime()


def test_title_match_ignores_punctuation_and_a_year_off_by_one():
    payloads = _payloads()
    movie = _movie(payloads, 103)
    movie["title"] = "Copper Lanterns: Extended"
    movie["year"] = 2018
    movie["_plex_key"] = "9003"
    _history(payloads).append(_play(
        rating_key="111", title="Copper Lanterns Extended", year=2017,
    ))
    model.use_runtime(payloads, model.NOW)
    try:
        entry = _entry("movie-103")
        assert entry["never"] is False
        assert entry["watchers"][0]["name"] == "Mira"
    finally:
        model.clear_runtime()


def test_plex_views_match_an_external_guid(tmp_path):
    path = str(tmp_path / "plex.db")
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE metadata_items (
            id INTEGER PRIMARY KEY, metadata_type INTEGER, parent_id INTEGER,
            title TEXT, year INTEGER, added_at INTEGER, guid TEXT, "index" INTEGER
        );
        CREATE TABLE guids (
            metadata_item_id INTEGER, guid TEXT
        );
        CREATE TABLE metadata_item_views (
            id INTEGER PRIMARY KEY, guid TEXT, viewed_at INTEGER
        );
        INSERT INTO metadata_items VALUES
            (21, 1, NULL, 'Secret Service', 2015, 1500000000, 'plex://movie/secret', 1);
        INSERT INTO guids VALUES (21, 'imdb://tt2802144');
        INSERT INTO metadata_item_views VALUES (1, 'imdb://tt2802144', 1600000300);
    """)
    db.commit()
    db.close()
    items = localdb.read_plex_items(path)
    assert items["21"]["watch"]["view_rows"] == 1
    assert items["21"]["watch"]["last_viewed_at"] == 1600000300
    assert items["21"]["watch"]["partial"] is False


def test_page_does_not_wait_for_a_running_sync(live_env):
    cfg, store, mon, fake, _conf = live_env
    assert library.sync(cfg, store, full=True)["ok"]
    client = _auth_client(cfg, store, mon)
    library._RUNNING = True
    try:
        started = time.time()
        page = client.get("/headroom/")
        assert page.status_code == 200
        assert time.time() - started < 2
    finally:
        library._RUNNING = False
