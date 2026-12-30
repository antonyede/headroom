import os
from pathlib import Path

from headroom import fixes, localdb, tvfiles
from headroom.preview import model


def _touch(path: Path, size: int) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return str(path)


def test_missing_in_plex_size_ignores_deleted_versions(tmp_path):
    current = _touch(tmp_path / "Movies" / "Film" / "film.mkv", 40)
    gone = str(tmp_path / "Movies" / "Film" / "film.old.mkv")
    payloads = {
        "radarr_movies.json": [],
        "plex_catalog.json": [{
            "rating_key": "9", "title": "Film", "year": 2020,
            "files": [current, gone], "size": 40 + 36_900_000_000,
            "guids": [], "section_id": "1", "plex_deleted": True,
        }],
        "plex_movies.json": [],
        "movie_copies.json": [],
        "_torrents": [],
    }
    found = fixes.detect(payloads)
    row = found["groups"][0]["items"][0]
    assert row["bytes"] == 40
    assert found["bytes"] == 40


def test_movie_entry_uses_the_file_on_disk(tmp_path):
    import json
    from pathlib import Path
    path = _touch(tmp_path / "film.mkv", 25)
    payloads = {}
    for fixture in Path(model.FIXTURES_DIR).glob("*.json"):
        payloads[fixture.name] = json.loads(fixture.read_text(encoding="utf-8"))
    payloads["radarr_movies.json"] = [{
        "id": 1, "title": "Film", "year": 2020, "hasFile": True,
        "path": str(tmp_path),
        "movieFile": {"path": path, "size": 25 + 1000},
        "sizeOnDisk": 25 + 1000,
    }]
    payloads["sonarr_series.json"] = []
    payloads["plex_movies.json"] = []
    payloads["tv_files.json"] = {"roots": [], "shows": [], "files": []}
    model.use_runtime(payloads, model.NOW)
    try:
        entry = next(item for item in model.build_library()["entries"] if item["id"] == "movie-1")
        assert entry["bytes"] == 25
    finally:
        model.clear_runtime()


def test_tv_walk_keeps_specials_and_stops_at_the_show_folder(tmp_path):
    root = tmp_path / "TV"
    special = _touch(root / "Solar System" / "Specials" / "Solar.System.S00E01.mkv", 30)
    episode = _touch(root / "Solar System" / "Season 1" / "Solar.System.S01E01.mkv", 20)
    other = _touch(root / "Episodes" / "Season 1" / "Episodes.S01E01.mkv", 15)
    found = tvfiles.walk([str(root)], [{
        "id": 7, "title": "Episodes", "path": str(root / "Episodes"), "year": 2020,
    }], [], None)
    titles = {row["title"]: row for row in found["shows"]}
    assert "Solar System" in titles
    assert titles["Solar System"]["managed"] is False
    assert titles["Episodes"]["bytes"] == 15
    seasons = {row["season"] for row in titles["Solar System"]["files"]}
    assert 0 in seasons and 1 in seasons
    assert tvfiles.show_folder(special, [str(root)]) == str(root / "Solar System")
    assert tvfiles.show_folder(str(root), [str(root)]) == ""
    assert os.path.isfile(episode) and os.path.isfile(other)


def test_attach_files_drops_a_missing_old_version(tmp_path):
    import sqlite3
    present = tmp_path / "film.mkv"
    present.write_bytes(b"film")
    missing = tmp_path / "film.old.mkv"
    plex = tmp_path / "plex.db"
    db = sqlite3.connect(plex)
    db.executescript("""
        CREATE TABLE metadata_items (
            id INTEGER PRIMARY KEY, metadata_type INTEGER, parent_id INTEGER,
            title TEXT, year INTEGER, added_at INTEGER, guid TEXT
        );
        CREATE TABLE media_items (id INTEGER PRIMARY KEY, metadata_item_id INTEGER);
        CREATE TABLE media_parts (
            id INTEGER PRIMARY KEY, media_item_id INTEGER, file TEXT, size INTEGER
        );
        INSERT INTO metadata_items VALUES (1, 1, NULL, 'Film', 2020, 1, '');
        INSERT INTO media_items VALUES (11, 1);
    """)
    db.execute("INSERT INTO media_parts VALUES (1, 11, ?, 4)", (str(present),))
    db.execute("INSERT INTO media_parts VALUES (2, 11, ?, 36900)", (str(missing),))
    db.commit()
    db.close()
    items = localdb.read_plex_items(str(plex))
    assert items["1"]["files"] == [str(present)]
    assert items["1"]["size"] == 4
