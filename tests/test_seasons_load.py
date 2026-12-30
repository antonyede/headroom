"""Season ranking, non-blocking pages, and movie files the chart used to drop."""

import sqlite3
import stat
import textwrap
import threading
import time

import pytest

from headroom import library, localdb
from headroom.app import create_app
from headroom.config import load_config
from headroom.monitor import Monitor
from headroom.preview import model
from headroom.scanner import walk
from headroom.storage import Store

FAKE_QUOTA = """#!/bin/sh
cat <<'OUT'
Disk quotas for user test (uid 1000):
     Filesystem   space   quota   limit   grace   files   quota   limit   grace
      /dev/sda1    850G   1000G   1000G            10       0       0
OUT
"""


@pytest.fixture
def page_env(tmp_path):
    script = tmp_path / "fakequota"
    script.write_text(FAKE_QUOTA)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    conf = tmp_path / "config.ini"
    conf.write_text(textwrap.dedent("""
        [server]
        port = 12345
        base_url = headroom/
        [monitor]
        quota_command = %s
        [directories]
        path = %s
        [storage]
        data_dir = %s
    """ % (script, tmp_path, tmp_path / "data")))
    cfg = load_config(str(conf))
    store = Store(cfg.db_path)
    monitor = Monitor(cfg, store)
    client = create_app(cfg, store, monitor).test_client()
    return store, client


def test_pages_return_while_hourly_locks_are_held(page_env):
    store, client = page_env
    held = threading.Event()
    release = threading.Event()

    def hold():
        library._BUILD_LOCK.acquire()
        store._lock.acquire()
        held.set()
        release.wait(5)
        store._lock.release()
        library._BUILD_LOCK.release()

    worker = threading.Thread(target=hold)
    worker.start()
    assert held.wait(2)
    try:
        started = time.time()
        home = client.get("/headroom/")
        reclaim = client.get("/headroom/reclaim")
        elapsed = time.time() - started
    finally:
        release.set()
        worker.join(2)
    assert home.status_code == 200
    assert reclaim.status_code == 200
    assert elapsed < 1.0


def test_show_ranks_on_the_sum_of_its_past_seasons():
    show = next(entry for entry in model.build_library()["entries"] if entry["id"] == "show-301")
    past = [season for season in show["seasons"] if season["role"] == "past" and season.get("index") is not None]
    assert past
    assert show["index"] == sum(season["index"] for season in past)
    latest = next(season for season in show["seasons"] if season["role"] == "latest")
    assert latest["default"] is False
    assert latest["tag"] == "Latest"
    assert all(season["tag"] in ("", "Airing", "Latest") for season in show["seasons"])
    spanned = [season["air_label"] for season in show["seasons"] if "–" in (season.get("air_label") or "")]
    assert spanned


def test_airing_season_is_protected():
    show = next(entry for entry in model.build_library()["entries"] if entry["id"] == "show-311")
    roles = {season["number"]: season for season in show["seasons"]}
    assert roles[2]["role"] == "airing"
    assert roles[2]["tag"] == "Airing"
    assert roles[1]["role"] == "latest"
    assert roles[1]["default"] is False


def test_deleted_plex_item_keeps_a_file_that_is_still_on_disk(tmp_path):
    present = tmp_path / "present.mkv"
    present.write_bytes(b"film")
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
        INSERT INTO metadata_items VALUES (1, 1, NULL, 'Return of the Jedi', 1983, 1, '', 1702339200);
        INSERT INTO media_items VALUES (11, 1, NULL);
    """)
    db.execute("INSERT INTO media_parts VALUES (1, 11, ?, 33320, NULL)", (str(present),))
    db.commit()
    db.close()
    items = localdb.read_plex_items(str(plex))
    assert items["1"]["files"] == [str(present)]
    rows = library._untracked_movies([], items, {}, [], [])
    assert rows and rows[0]["files"] == [str(present)]


def test_radarr_movie_without_a_file_uses_the_plex_copy():
    movies = [{
        "id": 11, "title": "Paper Lantern", "tmdbId": 4242,
        "hasFile": False, "path": "/data/movies/Paper Lantern",
    }]
    plex_for_movie = {11: {"files": [], "size": 0}}
    library._adopt_plex_files(movies, plex_for_movie)
    assert movies[0]["hasFile"] is False

    film = "/data/movies/Paper Lantern/film.mkv"
    plex_items = {
        "501": {
            "rating_key": "501", "metadata_type": 1, "title": "Paper Lantern", "year": 2019,
            "guids": ["tmdb://4242"], "files": [film], "library_section_id": "1", "size": 40,
        },
    }
    rows = library._untracked_movies(movies, plex_items, {}, [{"id": "1", "section_type": 1}], [])
    assert [row["files"] for row in rows] == [[film]]


def test_second_copy_is_listed_apart_from_the_charted_file(tmp_path):
    first = tmp_path / "film.mkv"
    second = tmp_path / "film-2160p.mkv"
    first.write_bytes(b"a" * 100)
    second.write_bytes(b"b" * 400)
    movies = [{
        "id": 7, "title": "Spider-Man", "hasFile": True, "sizeOnDisk": 100,
        "movieFile": {"path": str(first), "size": 100},
    }]
    plex_items = {
        "9": {
            "rating_key": "9", "metadata_type": 1, "title": "Spider-Man",
            "files": [str(first), str(second)], "size": 500,
        },
    }
    copies = library._movie_copies(movies, plex_items, [])
    assert [row["path"] for row in copies] == [str(second)]
    assert copies[0]["bytes"] == 400
    assert copies[0]["id"].startswith("copy-")

    only_other = {
        "9": {
            "rating_key": "9", "metadata_type": 1, "title": "Spider-Man",
            "guids": [], "files": [str(second)], "size": 400,
        },
    }
    movies[0]["tmdbId"] = 1
    only_other["9"]["guids"] = ["tmdb://1"]
    other = library._movie_copies(movies, only_other, [])
    assert [row["path"] for row in other] == [str(second)]
    assert library._untracked_movies(movies, only_other, {}, [], []) == []


def test_old_part_files_in_the_movies_root_are_incomplete(tmp_path):
    movies = tmp_path / "Movies"
    movies.mkdir()
    part = movies / "Old.Film.mkv.part"
    part.write_bytes(b"x" * (11 * 1024 * 1024))
    class Cfg:
        scan_path = str(tmp_path)
    found = library._incomplete_files(Cfg(), [], [str(movies)])
    assert [row["name"] for row in found] == ["Old.Film.mkv.part"]


def test_scan_records_video_files_and_can_skip_an_unchanged_folder(tmp_path):
    folder = tmp_path / "Movies"
    folder.mkdir()
    film = folder / "loose.mkv"
    film.write_bytes(b"v" * 2048)
    first = walk(str(tmp_path), depth=3)
    assert any(row[0].endswith("loose.mkv") for row in first["videos"])
    previous = {"dirs": {
        rel: {"bytes": row[0], "freeable": row[1], "size": row[2], "mtime": row[3], "links": bool(row[4])}
        for rel, row in first["subtrees"].items()
    }, "videos": first["videos"]}
    second = walk(str(tmp_path), depth=3, previous=previous)
    assert second["total"] == first["total"]
    assert "Movies" in second["skipped"]


def test_deleting_a_loose_movie_leaves_the_movies_folder(tmp_path):
    from headroom import removal
    movies = tmp_path / "Movies"
    movies.mkdir()
    film = movies / "Loose.Film.mkv"
    film.write_bytes(b"film")
    other = movies / "Keep.mkv"
    other.write_bytes(b"keep")

    class Store:
        def library_state(self):
            return {"payloads": {"space.json": {"roots": {"movies": [str(movies)]}}}}

    removal._delete_plex_movie(type("Cfg", (), {"plex_db_path": "", "plex_url": ""})(), Store(), {
        "title": "Loose Film", "files": [str(film)], "section_id": "",
    })
    assert not film.exists()
    assert other.exists()
    assert movies.is_dir()


def test_air_label_uses_a_short_year_range():
    start = int(model.datetime(2018, 9, 1, tzinfo=model.timezone.utc).timestamp())
    same = int(model.datetime(2018, 12, 1, tzinfo=model.timezone.utc).timestamp())
    nxt = int(model.datetime(2019, 5, 1, tzinfo=model.timezone.utc).timestamp())
    later = int(model.datetime(2021, 5, 1, tzinfo=model.timezone.utc).timestamp())
    assert model._air_label(start, same) == "2018"
    assert model._air_label(start, nxt) == "2018–19"
    assert model._air_label(start, later) == "2018–2021"


def test_unmatched_remainder_explains_itself():
    node = {"key": "movies", "name": "Movies", "bytes": 100,
            "children": [{"id": "a", "name": "A", "bytes": 70}]}
    filled = model.balance_chart(node)
    rest = filled["children"][-1]
    assert rest["name"] == "Other / unmatched"
    assert "samples" in rest["tip"]
