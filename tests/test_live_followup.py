"""Follow-up fixes for leftovers, oversized runtime, protected size, watches and the chart."""

import json
import os
from copy import deepcopy
from pathlib import Path

from headroom import library, transmission
from headroom.preview import model
from headroom.storage import Store


FIXTURES = Path(model.FIXTURES_DIR)


def _payloads():
    data = {}
    for path in FIXTURES.glob("*.json"):
        data[path.name] = json.loads(path.read_text(encoding="utf-8"))
    return data


def test_cached_leftovers_drop_library_folders_by_path_title_and_hardlink(tmp_path):
    root = tmp_path / "home"
    library_dir = root / "files" / "TV" / "The Agency"
    library_dir.mkdir(parents=True)
    episode = library_dir / "e1.mkv"
    episode.write_bytes(b"episode")
    downloads = root / "downloads"
    downloads.mkdir()
    linked = downloads / "Agency copy"
    linked.mkdir()
    os.link(episode, linked / "e1.mkv")
    stray = downloads / "old.partial"
    stray.write_bytes(b"stray")
    info = os.stat(episode)
    guard = {
        "paths": [str(library_dir)],
        "titles": {"agency"},
        "inodes": {(info.st_dev, info.st_ino)},
    }
    cached = [
        {"path": "files/TV/The Agency", "is_dir": True, "bytes": 35, "freeable": 35, "mtime": 1},
        {"path": "files/TV", "is_dir": True, "bytes": 35, "freeable": 35, "mtime": 1},
        {"path": "downloads/Agency copy", "is_dir": True, "bytes": 7, "freeable": 0, "mtime": 1},
        {"path": "downloads/old.partial", "is_dir": False, "bytes": 5, "freeable": 5, "mtime": 1},
        {"path": "files/Movies/Ted Lasso", "is_dir": True, "bytes": 35, "freeable": 35, "mtime": 1},
    ]
    kept = transmission.without_library(cached, guard, root=str(root))
    assert [item["path"] for item in kept] == [
        "downloads/old.partial", "files/Movies/Ted Lasso",
    ]
    mixed = root / "files" / "TV"
    (mixed / "untracked.mkv").write_bytes(b"download")
    kept = transmission.without_library(
        [{"path": "files/TV", "is_dir": True, "bytes": 40, "freeable": 40, "mtime": 1}],
        guard, root=str(root))
    assert [item["path"] for item in kept] == ["files/TV"]
    # A Plex section root is library content, including titles Sonarr does not manage.
    rooted = dict(guard)
    rooted["paths"] = list(guard["paths"]) + [str(root / "files" / "TV"), str(root / "files" / "Movies")]
    kept = transmission.without_library(cached, rooted, root=str(root))
    assert [item["path"] for item in kept] == ["downloads/old.partial"]


def test_serving_a_cached_report_reapplies_the_library_filter(tmp_path):
    root = tmp_path / "home"
    show = root / "files" / "TV" / "Ted Lasso"
    show.mkdir(parents=True)
    (show / "e1.mkv").write_bytes(b"show")
    store = Store(tmp_path / "h.db")
    store.save_library_state(
        movies=[],
        series=[{"id": 1, "title": "Ted Lasso", "path": str(show)}],
    )
    report = {
        "root": str(root),
        "leftovers": {"items": [
            {"path": "files/TV/Ted Lasso", "bytes": 35},
            {"path": "downloads/stray.mkv", "bytes": 4},
        ]},
    }
    cleaned = library.clean_leftover_report(report, None, store)
    assert [item["path"] for item in cleaned["leftovers"]["items"]] == ["downloads/stray.mkv"]


def test_version_change_drops_the_cached_scan(tmp_path):
    db = tmp_path / "h.db"
    store = Store(db)
    store.save_scan("/home", 10, [("files", 10, 10)], 0.2, 10, {"leftovers": {"items": [1]}})
    assert store.scan_info()["version"]
    assert store.reclaim_report() is not None
    import sqlite3
    con = sqlite3.connect(str(db))
    con.execute("UPDATE dir_scan SET version = '1.2.1'")
    con.commit()
    con.close()
    store.clear_scan()
    assert store.scan_info() is None
    assert store.reclaim_report() is None

    # Opening a database from before the version column drops the old scan.
    con = sqlite3.connect(str(db))
    con.execute("DROP TABLE dir_scan")
    con.execute(
        "CREATE TABLE dir_scan (id INTEGER PRIMARY KEY, ts INTEGER, root TEXT, "
        "total INTEGER, duration REAL)"
    )
    con.execute("INSERT INTO dir_scan VALUES (1, 1, '/home', 5, 0.1)")
    con.execute("INSERT INTO reclaim (id, json) VALUES (1, '{}')")
    con.commit()
    con.close()
    again = Store(db)
    assert again.scan_info() is None
    assert again.reclaim_report() is None


def test_oversized_uses_runtime_fallbacks_when_sonarr_runtime_is_zero():
    assert model.estimate_runtime("season", 0, 0, 4) == 180
    assert model.estimate_runtime("movie", 0, 0, 1) == 110
    assert model.estimate_runtime("season", 0, 42 * 60 * 1000, 4) == 168
    assert model.estimate_runtime("season", 0, 46, 4) == 184
    assert model.estimate_runtime("season", 24, 0, 4) == 24

    payloads = _payloads()
    show = next(row for row in payloads["sonarr_series.json"] if row.get("seasons"))
    show["runtime"] = 0
    season = next(item for item in show["seasons"] if int((item.get("statistics") or {}).get("episodeFileCount") or 0) > 0)
    season["statistics"]["sizeOnDisk"] = 80 * model.GiB
    model.use_runtime(payloads, model.NOW)
    try:
        library_view = model.build_library()
        season_id = "season-%s-%s" % (show["id"], season["seasonNumber"])
        source = next(item for item in library_view["oversized_src"] if item["id"] == season_id)
        assert source["_runtime_min"] > 0
        oversized = model.build_oversized(library_view)
        # Rule D does not invent a runtime. A zero Sonarr runtime with no file
        # runtime leaves the season off the list.
        source_runtime = model.oversized_runtime_min(source.get("_fallback_runtime"))
        if source_runtime <= 0:
            assert all(item["id"] != season_id for item in oversized)
        else:
            assert any(item["id"] == season_id for item in oversized)
    finally:
        model.clear_runtime()


def test_protected_show_uses_plex_size_or_says_no_files():
    payloads = _payloads()
    show = payloads["sonarr_series.json"][0]
    show_id = "show-%s" % show["id"]
    for season in show.get("seasons") or []:
        stats = season.setdefault("statistics", {})
        stats["episodeFileCount"] = 0
        stats["sizeOnDisk"] = 0
    show.setdefault("statistics", {})["sizeOnDisk"] = 0
    media = payloads["get_library_media_info_shows.json"]["response"]["data"]["data"]
    row = next((item for item in media if item.get("title") == show["title"]), None)
    if row is None:
        row = {"title": show["title"], "rating_key": show.get("_plex_key") or "1"}
        media.append(row)
    row["file_size"] = 8 * model.GiB
    for season_row in payloads["get_library_media_info_seasons.json"]["response"]["data"]["data"]:
        season_row["file_size"] = 0
    model.use_runtime(payloads, model.NOW)
    try:
        entry = next(item for item in model.build_library()["entries"] if item["id"] == show_id)
        assert entry["bytes"] == 8 * model.GiB
        assert entry.get("size_label") in ("", None)
    finally:
        model.clear_runtime()

    payloads = _payloads()
    show = payloads["sonarr_series.json"][0]
    show_id = "show-%s" % show["id"]
    for season in show.get("seasons") or []:
        stats = season.setdefault("statistics", {})
        stats["episodeFileCount"] = 0
        stats["sizeOnDisk"] = 0
    show.setdefault("statistics", {})["sizeOnDisk"] = 0
    show["path"] = "/no/such/headroom/show"
    show["_plex_key"] = "20001"
    for item in payloads["get_library_media_info_shows.json"]["response"]["data"]["data"]:
        if item.get("title") == show["title"]:
            item["file_size"] = 0
    for season_row in payloads["get_library_media_info_seasons.json"]["response"]["data"]["data"]:
        season_row["file_size"] = 0
    model.use_runtime(payloads, model.NOW)
    try:
        entry = next(item for item in model.build_library()["entries"] if item["id"] == show_id)
        assert entry["bytes"] == 0
        assert entry["size_label"] == "No files on disk"
        assert "No files on disk" in entry["notes"]
    finally:
        model.clear_runtime()


def test_plex_movie_matches_a_watch_under_another_rating_key():
    payloads = _payloads()
    payloads["plex_movies.json"] = [{
        "id": "plex-2424",
        "rating_key": "2424",
        "title": "Castle in the Sky",
        "year": 1986,
        "bytes": 4 * model.GiB,
        "guids": ["tmdb://129"],
        "added_at": model.NOW - 400 * model.DAY,
        "path": "/data/movies/Castle in the Sky",
    }]
    payloads["get_history.json"]["response"]["data"]["data"].append({
        "id": 88001,
        "date": model.NOW - 87 * model.DAY,
        "user": "mira",
        "friendly_name": "Mira",
        "media_type": "movie",
        "rating_key": "284994",
        "title": "Castle in the Sky",
        "year": 1986,
        "guid": "",
        "percent_complete": "70",
        "watched_status": "0",
    })
    model.use_runtime(payloads, model.NOW)
    try:
        entry = next(item for item in model.build_library()["entries"] if item["id"] == "plex-2424")
        assert entry["last_watched_ts"] == model.NOW - 87 * model.DAY
        assert entry["status"] == "new"
        assert entry["reclaim_bytes"] == 0
    finally:
        model.clear_runtime()

    payloads = _payloads()
    payloads["plex_movies.json"] = [{
        "id": "plex-2424",
        "rating_key": "2424",
        "title": "Castle in the Sky",
        "year": 1986,
        "bytes": 4 * model.GiB,
        "guids": ["tmdb://129"],
        "added_at": model.NOW - 400 * model.DAY,
    }]
    payloads["get_history.json"]["response"]["data"]["data"].append({
        "id": 88002,
        "date": model.NOW - 20 * model.DAY,
        "user": "mira",
        "friendly_name": "Mira",
        "media_type": "movie",
        "rating_key": "284994",
        "title": "Different title",
        "year": 1986,
        "guid": "tmdb://129",
        "percent_complete": "70",
        "watched_status": "0",
    })
    model.use_runtime(payloads, model.NOW)
    try:
        entry = next(item for item in model.build_library()["entries"] if item["id"] == "plex-2424")
        assert entry["last_watched_ts"] == model.NOW - 20 * model.DAY
        assert entry["status"] == "new"
    finally:
        model.clear_runtime()


def test_chart_children_sum_to_the_parent_and_never_exceed_it():
    tree = model.build_tree()
    for child in tree["children"]:
        kids = child.get("children") or []
        if not kids:
            continue
        assert sum(int(item["bytes"]) for item in kids) == int(child["bytes"])
        assert all(int(item["bytes"]) <= int(child["bytes"]) for item in kids)

    node = {
        "key": "movies", "name": "Movies", "bytes": 100,
        "children": [
            {"id": "a", "name": "A", "bytes": 80},
            {"id": "b", "name": "B", "bytes": 40},
        ],
    }
    balanced = model.balance_chart(deepcopy(node))
    assert [item["bytes"] for item in balanced["children"]] == [80, 40]
    assert balanced["bytes"] == 100

    short = {
        "key": "tv", "name": "TV Shows", "bytes": 100,
        "children": [{"id": "show-1", "name": "Show", "bytes": 70}],
    }
    filled = model.balance_chart(short)
    assert sum(item["bytes"] for item in filled["children"]) == 100
    assert filled["children"][-1]["name"] == "Other / unmatched"
    assert filled["children"][-1]["bytes"] == 30
    assert filled["children"][0]["bytes"] == 70


def test_plex_only_library_folder_is_not_a_leftover(tmp_path):
    import sqlite3
    root = tmp_path / "home"
    tv = root / "files" / "TV"
    movies = root / "files" / "Movies"
    show = tv / "Cesar Millan - Better Human Better Dog"
    show.mkdir(parents=True)
    episode = show / "e1.mkv"
    episode.write_bytes(b"plex-only-episode")
    movies.mkdir(parents=True)
    film = movies / "ROTS Ultimate Edition.mp4"
    film.write_bytes(b"plex-only-film")
    downloads = root / "downloads"
    downloads.mkdir()
    stray = downloads / "old.partial"
    stray.write_bytes(b"stray")
    plex = tmp_path / "plex.db"
    db = sqlite3.connect(plex)
    db.executescript("""
        CREATE TABLE metadata_items (
            id INTEGER PRIMARY KEY, metadata_type INTEGER, parent_id INTEGER,
            title TEXT, year INTEGER, added_at INTEGER, guid TEXT, library_section_id INTEGER
        );
        CREATE TABLE media_items (id INTEGER PRIMARY KEY, metadata_item_id INTEGER);
        CREATE TABLE media_parts (
            id INTEGER PRIMARY KEY, media_item_id INTEGER, file TEXT, size INTEGER
        );
        CREATE TABLE library_sections (id INTEGER PRIMARY KEY, name TEXT, section_type INTEGER);
        CREATE TABLE section_locations (
            id INTEGER PRIMARY KEY, library_section_id INTEGER, root_path TEXT
        );
        INSERT INTO library_sections VALUES (1, 'Movies', 1), (2, 'TV', 2);
        INSERT INTO metadata_items VALUES
            (10, 2, NULL, 'Cesar Millan - Better Human Better Dog', 2020, 1, '', 2),
            (11, 4, 10, 'Episode', 2020, 1, '', 2),
            (20, 1, NULL, 'ROTS Ultimate Edition', 2005, 1, '', 1);
        INSERT INTO media_items VALUES (1, 11), (2, 20);
    """)
    db.execute("INSERT INTO section_locations VALUES (1, 2, ?), (2, 1, ?)", (str(tv), str(movies)))
    db.execute("INSERT INTO media_parts VALUES (1, 1, ?, 16)", (str(episode),))
    db.execute("INSERT INTO media_parts VALUES (2, 2, ?, 14)", (str(film),))
    db.commit()
    db.close()

    class Cfg:
        plex_db_path = str(plex)

    guard = library.library_guard(Cfg(), None)
    items = [
        {"path": "files/TV/Cesar Millan - Better Human Better Dog", "is_dir": True, "bytes": 16, "freeable": 16, "mtime": 1},
        {"path": "files/Movies/ROTS Ultimate Edition.mp4", "is_dir": False, "bytes": 14, "freeable": 14, "mtime": 1},
        {"path": "downloads/old.partial", "is_dir": False, "bytes": 5, "freeable": 5, "mtime": 1},
    ]
    kept = transmission.without_library(items, guard, root=str(root))
    assert [item["path"] for item in kept] == ["downloads/old.partial"]

    report = {
        "root": str(root),
        "leftovers": {
            "folders": ["downloads"],
            "items": items + [{"path": "files/TV", "is_dir": True, "bytes": 16, "freeable": 16, "mtime": 1}],
        },
    }
    cleaned = library.clean_leftover_report(report, Cfg(), None)
    assert [item["path"] for item in cleaned["leftovers"]["items"]] == ["downloads/old.partial"]


def test_scan_cache_key_changes_when_the_app_version_does_not(tmp_path):
    from headroom import __version__, scan_cache_version
    store = Store(tmp_path / "h.db")
    store.save_scan("/home", 10, [("files", 10, 10)], 0.2, 10, {"leftovers": {"items": [1]}})
    key = store.scan_info()["version"]
    assert key == scan_cache_version()
    assert key != __version__
    assert key.startswith(__version__)


def test_chart_season_stays_at_the_reclaim_size_when_episodes_are_larger():
    payloads = _payloads()
    show = next(row for row in payloads["sonarr_series.json"] if row["id"] == 301)
    season = next(item for item in show["seasons"] if item["seasonNumber"] == 1)
    reclaim = int(season["statistics"]["sizeOnDisk"])
    payloads["episodes.json"] = [
        {"id": "episode-301-1-1", "show_id": 301, "season": 1, "episode": 1,
         "title": "Episode 1", "bytes": reclaim},
        {"id": "episode-301-1-1", "show_id": 301, "season": 1, "episode": 1,
         "title": "Episode 1 again", "bytes": reclaim},
    ]
    model.use_runtime(payloads, model.NOW)
    try:
        library_view = model.build_library()
        entry = next(item for item in library_view["entries"] if item["id"] == "show-301")
        season_entry = next(item for item in entry["seasons"] if item["number"] == 1)
        tree = model.build_tree(library_view["entries"])
        tv = next(child for child in tree["children"] if child["key"] == "tv")
        show_node = next(child for child in tv["children"] if child.get("id") == "show-301")
        season_node = next(child for child in show_node["children"] if child.get("id") == season_entry["id"])
        assert season_node["bytes"] == season_entry["bytes"] == reclaim
        assert show_node["bytes"] == entry["bytes"]
        assert sum(int(child["bytes"]) for child in season_node["children"]) == reclaim
        assert tree["bytes"] == model.build_quota()["used"]
        movies = {item["id"]: item["bytes"] for item in library_view["entries"] if item["kind"] == "movie"}
        movie_node = next(child for child in tree["children"] if child["key"] == "movies")

        def walk(node):
            if node.get("id") in movies:
                assert int(node["bytes"]) == int(movies[node["id"]])
            for child in node.get("children") or []:
                walk(child)

        walk(movie_node)
    finally:
        model.clear_runtime()


def test_plex_view_newer_than_tautulli_protects_the_movie():
    payloads = _payloads()
    movie = next(row for row in payloads["radarr_movies.json"] if row["id"] == 103)
    movie["_plex_key"] = "2424"
    payloads["plex_watch.json"] = {
        "items": {
            "2424": {
                "view_count": 1,
                "view_rows": 0,
                "last_viewed_at": model.NOW - 3 * model.DAY,
                "partial": False,
            }
        },
        "seasons": {},
        "guids": {},
        "aliases": {},
    }
    # An older Tautulli date must not hide the newer Plex view.
    payloads["get_history.json"]["response"]["data"]["data"].append({
        "id": 99001,
        "date": model.NOW - 200 * model.DAY,
        "user": "mira",
        "friendly_name": "Mira",
        "media_type": "movie",
        "rating_key": "2424",
        "title": movie["title"],
        "year": movie["year"],
        "guid": "",
        "percent_complete": "100",
        "watched_status": "1",
    })
    model.use_runtime(payloads, model.NOW)
    try:
        entry = next(item for item in model.build_library()["entries"] if item["id"] == "movie-103")
        assert entry["last_watched_ts"] == model.NOW - 3 * model.DAY
        assert entry["status"] == "new"
        assert entry["reclaim_bytes"] == 0
    finally:
        model.clear_runtime()


def test_leftover_filter_is_built_once_per_scan(tmp_path, monkeypatch):
    root = tmp_path / "home"
    show = root / "files" / "TV" / "Ted Lasso"
    show.mkdir(parents=True)
    (show / "e1.mkv").write_bytes(b"show")
    store = Store(tmp_path / "h.db")
    store.save_library_state(movies=[], series=[{"id": 1, "title": "Ted Lasso", "path": str(show)}])
    store.save_scan(str(root), 10, [("files", 10, 10)], 0.2, 10, {"leftovers": {"items": []}})
    report = {
        "root": str(root),
        "leftovers": {"items": [
            {"path": "files/TV/Ted Lasso", "bytes": 4},
            {"path": "downloads/stray.mkv", "bytes": 4},
        ]},
    }
    calls = {"n": 0}
    real = library.library_guard

    def wrapped(cfg, current, walk=True):
        calls["n"] += 1
        return real(cfg, current, walk=walk)

    library.reset_leftover_cache()
    monkeypatch.setattr(library, "library_guard", wrapped)
    first = library.clean_leftover_report(report, None, store)
    second = library.clean_leftover_report(dict(report), None, store)
    assert calls["n"] == 1
    assert first["leftovers"]["items"] == second["leftovers"]["items"]
    assert [item["path"] for item in second["leftovers"]["items"]] == ["downloads/stray.mkv"]


def test_folder_hardlinked_except_a_subtitle_is_library_content(tmp_path):
    library_dir = tmp_path / "TV" / "The Chosen"
    library_dir.mkdir(parents=True)
    video = library_dir / "episode.mkv"
    video.write_bytes(b"v" * 1000)
    downloads = tmp_path / "downloads" / "The.Chosen.S03E08"
    downloads.mkdir(parents=True)
    os.link(video, downloads / "episode.mkv")
    (downloads / "episode.srt").write_bytes(b"s" * 20)
    info = os.stat(video)
    guard = {"paths": [str(library_dir)], "inodes": {(info.st_dev, info.st_ino)}}
    kept = transmission.without_library(
        [{"path": str(downloads), "is_dir": True, "bytes": 1020, "freeable": 20, "mtime": 1}],
        guard)
    assert kept == []
    loose = tmp_path / "downloads" / "mixed"
    loose.mkdir()
    (loose / "keep.mkv").write_bytes(b"k" * 100)
    kept = transmission.without_library(
        [{"path": str(loose), "is_dir": True, "bytes": 100, "freeable": 100, "mtime": 1}],
        guard)
    assert [item["path"] for item in kept] == [str(loose)]


def test_deleted_or_missing_plex_files_are_not_ranked(tmp_path):
    import sqlite3
    from headroom import localdb

    present = tmp_path / "present.mkv"
    present.write_bytes(b"film")
    missing = tmp_path / "gone.mkv"
    plex = tmp_path / "plex.db"
    db = sqlite3.connect(plex)
    db.executescript("""
        CREATE TABLE metadata_items (
            id INTEGER PRIMARY KEY, metadata_type INTEGER, parent_id INTEGER,
            title TEXT, year INTEGER, added_at INTEGER, guid TEXT, deleted_at INTEGER
        );
        CREATE TABLE media_items (
            id INTEGER PRIMARY KEY, metadata_item_id INTEGER, deleted_at INTEGER
        );
        CREATE TABLE media_parts (
            id INTEGER PRIMARY KEY, media_item_id INTEGER, file TEXT, size INTEGER, deleted_at INTEGER
        );
        INSERT INTO metadata_items VALUES
            (1, 1, NULL, 'Return of the Jedi', 1983, 1, '', 1702339200),
            (2, 1, NULL, 'Still Here', 2001, 1, '', NULL),
            (3, 1, NULL, 'Missing File', 2002, 1, '', NULL);
        INSERT INTO media_items VALUES (11, 1, NULL), (12, 2, NULL), (13, 3, NULL);
    """)
    db.execute("INSERT INTO media_parts VALUES (1, 11, ?, 33320, NULL)", (str(present),))
    db.execute("INSERT INTO media_parts VALUES (2, 12, ?, 4000, NULL)", (str(present),))
    db.execute("INSERT INTO media_parts VALUES (3, 13, ?, 5000, NULL)", (str(missing),))
    db.commit()
    db.close()
    items = localdb.read_plex_items(str(plex))
    assert items["1"]["files"] == [str(present)]
    assert items["1"]["size"] == 4
    assert items["2"]["files"] == [str(present)]
    assert items["2"]["size"] == 4
    assert items["3"]["files"] == []
    assert items["3"]["size"] == 0

    payloads = _payloads()
    payloads["plex_movies.json"] = [{
        "id": "plex-198902", "rating_key": "198902", "title": "Return of the Jedi",
        "year": 1983, "bytes": 33320, "added_at": 1, "files": [], "guids": [],
    }]
    model.use_runtime(payloads, model.NOW)
    try:
        ids = [entry["id"] for entry in model.build_library()["entries"]]
        assert "plex-198902" not in ids
        movies = next(child for child in model.build_tree()["children"] if child["key"] == "movies")
        child_bytes = sum(int(child["bytes"]) for child in movies.get("children") or []
                          if child.get("name") != "Other / unmatched")
        assert child_bytes <= int(movies["bytes"])
    finally:
        model.clear_runtime()
