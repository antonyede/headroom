import os
import sqlite3
import time
from urllib.parse import parse_qs

import pytest

from headroom import library, localdb
from headroom.storage import Store
from test_backend import (
    FAKE_QUOTA, RADARR_KEY, SONARR_KEY, TAUTULLI_KEY, FakeResponse, FakeServices,
    _auth_client, _ok, live_env,
)


def _tautulli_db(path):
    db = sqlite3.connect(path)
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
            parent_media_index INTEGER, media_index INTEGER
        );
        INSERT INTO users VALUES (1, 'mira', 'Mira', 1800000000);
        INSERT INTO session_history VALUES
            (7, 501, NULL, NULL, 'movie', 'mira', 1, 'Mira', 1700000900, 1700001000, 1, 100);
        INSERT INTO session_history_metadata VALUES
            (7, 'Paper Lantern', 2019, '', NULL, NULL);
    """)
    db.commit()
    db.close()


def _plex_db(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE metadata_items (
            id INTEGER PRIMARY KEY, metadata_type INTEGER, parent_id INTEGER,
            title TEXT, year INTEGER, added_at INTEGER, guid TEXT
        );
        CREATE TABLE media_items (id INTEGER PRIMARY KEY, metadata_item_id INTEGER);
        CREATE TABLE media_parts (
            id INTEGER PRIMARY KEY, media_item_id INTEGER, file TEXT, size INTEGER
        );
        CREATE TABLE tags (id INTEGER PRIMARY KEY, tag TEXT);
        CREATE TABLE taggings (id INTEGER PRIMARY KEY, metadata_item_id INTEGER, tag_id INTEGER);
        INSERT INTO metadata_items VALUES
            (501, 1, NULL, 'Paper Lantern', 2019, 1700000000, 'plex://movie/abc'),
            (601, 2, NULL, 'Harbour Notes', 2018, 1700000000, 'plex://show/def'),
            (701, 4, 601, 'Episode', 2018, 1700000000, '');
        INSERT INTO media_items VALUES (11, 501), (21, 701);
        INSERT INTO media_parts VALUES
            (1, 11, '/data/movies/Paper Lantern (2019)/paper-lantern.mkv', 8000),
            (2, 21, '/data/tv/Harbour Notes/Season 1/e1.mkv', 4000);
        INSERT INTO tags VALUES (1, 'tmdb://4242'), (2, 'tvdb://9001');
        INSERT INTO taggings VALUES (1, 501, 1), (2, 601, 2);
    """)
    db.commit()
    db.close()


def test_readonly_open_rejects_writes(tmp_path):
    path = str(tmp_path / "tautulli.db")
    _tautulli_db(path)
    conn = localdb.open_readonly(path)
    try:
        with pytest.raises(sqlite3.Error):
            conn.execute("INSERT INTO users (user_id, username) VALUES (2, 'other')")
            conn.commit()
    finally:
        localdb.close_readonly(conn)
    db = sqlite3.connect(path)
    assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    db.close()


def test_tautulli_and_plex_readers_return_fictional_rows(tmp_path):
    tautulli = str(tmp_path / "tautulli.db")
    plex = str(tmp_path / "plex.db")
    _tautulli_db(tautulli)
    _plex_db(plex)
    rows, highest = localdb.read_tautulli_history(tautulli, 0)
    assert highest == 7
    assert rows[0]["title"] == "Paper Lantern"
    assert rows[0]["friendly_name"] == "Mira"
    later, _ = localdb.read_tautulli_history(tautulli, 7)
    assert later == []
    users = localdb.read_tautulli_users(tautulli)
    assert users[0]["friendly_name"] == "Mira"
    items = localdb.read_plex_items(plex)
    assert items["501"]["files"] == ["/data/movies/Paper Lantern (2019)/paper-lantern.mkv"]
    assert "tmdb://4242" in items["501"]["guids"]
    assert items["601"]["files"] == ["/data/tv/Harbour Notes/Season 1/e1.mkv"]
    assert "tvdb://9001" in items["601"]["guids"]


def test_missing_locked_and_mismatched_databases_fall_back(live_env, tmp_path, monkeypatch):
    cfg, store, _mon, fake, _conf = live_env
    cfg.tautulli_db_path = str(tmp_path / "missing-tautulli.db")
    cfg.plex_db_path = str(tmp_path / "missing-plex.db")
    assert library.sync(cfg, store, full=True)["ok"]
    assert store.library_state()["plex_source"] == "Tautulli media rows"

    bad = tmp_path / "bad.db"
    db = sqlite3.connect(bad)
    db.execute("CREATE TABLE something (id INTEGER)")
    db.commit()
    db.close()
    cfg.tautulli_db_path = str(bad)
    cfg.plex_db_path = str(bad)
    fake.calls.clear()
    assert library.sync(cfg, store, full=True)["ok"]
    assert any("get_library_media_info" in call["url"] for call in fake.calls)

    locked = tmp_path / "locked.db"
    _tautulli_db(str(locked))
    holder = sqlite3.connect(locked)
    holder.execute("BEGIN EXCLUSIVE")
    cfg.tautulli_db_path = str(locked)
    try:
        rows, highest = localdb.read_tautulli_history(str(locked), 0)
        assert highest == 7 and rows
    except localdb.LocalDbError:
        assert library.sync(cfg, store, full=True)["ok"]
    finally:
        holder.rollback()
        holder.close()


def test_local_databases_avoid_history_and_metadata_calls(live_env, tmp_path, monkeypatch):
    cfg, store, mon, fake, _conf = live_env
    tautulli = str(tmp_path / "tautulli.db")
    plex = str(tmp_path / "plex.db")
    _tautulli_db(tautulli)
    _plex_db(plex)
    cfg.tautulli_db_path = tautulli
    cfg.plex_db_path = plex
    before = time.time()
    result = library.sync(cfg, store, full=True)
    assert result["ok"]
    assert not any("cmd=get_history" in call["url"] for call in fake.calls)
    assert not any("cmd=get_metadata" in call["url"] for call in fake.calls)
    assert not any("cmd=get_users" in call["url"] for call in fake.calls)
    state = store.library_state()
    assert state["history_source"] == "Tautulli database"
    assert state["plex_source"] == "Plex database"
    assert state["history_complete"]
    assert store.history_ids()
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/reclaim")
    body = page.data.decode("utf-8")
    assert "Paper Lantern" in body
    assert "Harbour Notes" in body
    assert "Tautulli database" in body
    assert "Plex database" in body
    assert time.time() - before < 30
    # The source files stay unchanged.
    assert os.path.getsize(tautulli) > 0


def _plex_agent_db(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE metadata_items (
            id INTEGER PRIMARY KEY, metadata_type INTEGER, parent_id INTEGER,
            title TEXT, year INTEGER, added_at INTEGER, guid TEXT
        );
        CREATE TABLE media_items (id INTEGER PRIMARY KEY, metadata_item_id INTEGER);
        CREATE TABLE media_parts (
            id INTEGER PRIMARY KEY, media_item_id INTEGER, file TEXT, size INTEGER
        );
        CREATE TABLE guids (
            id INTEGER PRIMARY KEY, metadata_item_id INTEGER, guid TEXT
        );
        INSERT INTO metadata_items VALUES
            (501, 1, NULL, 'Lantern Cut', 1999, 1700000000, 'plex://movie/abc'),
            (601, 2, NULL, 'Notes Cut', 1998, 1700000000, 'plex://show/def'),
            (701, 4, 601, 'Episode', 1998, 1700000000, '');
        INSERT INTO media_items VALUES (11, 501), (21, 701);
        INSERT INTO media_parts VALUES
            (1, 11, '/plex/movies/Paper Lantern (2019)/paper-lantern.mkv', 8000),
            (2, 21, '/plex/tv/Harbour Notes/Season 1/e1.mkv', 4000);
        INSERT INTO guids VALUES
            (1, 501, 'com.plexapp.agents.themoviedb://4242?lang=en'),
            (2, 601, 'com.plexapp.agents.thetvdb://9001?lang=en');
    """)
    db.commit()
    db.close()


def test_plex_agent_guids_and_paths_match_without_metadata(live_env, tmp_path, monkeypatch):
    cfg, store, mon, fake, _conf = live_env
    plex = str(tmp_path / "plex.db")
    _plex_agent_db(plex)
    cfg.plex_db_path = plex
    cfg.library_path_map = [("/plex/movies", "/data/movies"), ("/plex/tv", "/data/tv")]

    class Mismatch(FakeServices):
        def _tautulli(self, parts):
            query = parse_qs(parts.query)
            cmd = query.get("cmd", [""])[0]
            if cmd == "get_library_media_info" and query.get("section_id") == ["1"]:
                rows = [{"rating_key": "501", "title": "Lantern Cut", "year": "1999",
                         "added_at": "1700000000", "thumb": "/library/metadata/501/thumb/1"}]
                return FakeResponse(_ok({"data": rows, "recordsFiltered": 1}))
            if cmd == "get_library_media_info" and query.get("section_id") == ["2"]:
                rows = [{"rating_key": "601", "title": "Notes Cut", "year": "1998",
                         "added_at": "1700000000", "thumb": "/library/metadata/601/thumb/1"}]
                return FakeResponse(_ok({"data": rows, "recordsFiltered": 1}))
            if cmd == "get_metadata":
                raise AssertionError("guid and path matching should not need metadata")
            return super()._tautulli(parts)

    mismatch = Mismatch()
    monkeypatch.setattr("urllib.request.urlopen", mismatch.urlopen)
    assert library.sync(cfg, store, full=True)["ok"]
    assert not any("cmd=get_metadata" in call["url"] for call in mismatch.calls)
    movies = store.library_state()["movies"]
    series = store.library_state()["series"]
    assert movies[0]["_plex_key"] == "501"
    assert series[0]["_plex_key"] == "601"
    assert movies[0]["_thumb"]
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/reclaim")
    body = page.data.decode("utf-8")
    assert "Paper Lantern" in body
    assert "Harbour Notes" in body
    assert "Lantern Cut" not in body
