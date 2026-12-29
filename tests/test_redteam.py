"""Regressions for season roles, watch grace, leftovers, duplicates and H.264."""

import os

from headroom import library, transmission
from headroom.preview import model


def test_past_seasons_stop_before_the_current_season():
    entries = {entry["id"]: entry for entry in model.build_library()["entries"]}
    lantern = entries["show-301"]
    roles = {season["number"]: season for season in lantern["seasons"]}
    assert roles[3]["role"] == "current"
    assert roles[3]["default"] is False
    assert roles[1]["role"] == "past"
    assert all(season["default"] is False for season in lantern["seasons"] if season["role"] != "past")

    ended = entries["show-305"]
    latest = max(season["number"] for season in ended["seasons"])
    current = next(season for season in ended["seasons"] if season["number"] == latest)
    assert current["role"] == "current"
    assert current["default"] is False
    assert all(season["role"] == "past" for season in ended["seasons"] if season["number"] < latest)

    only = [entry for entry in entries.values() if entry["kind"] == "show" and len(entry["seasons"]) == 1]
    for show in only:
        assert show["seasons"][0]["role"] == "current"
        assert show["seasons"][0]["default"] is False


def test_recent_watch_is_protected_even_when_the_file_is_old():
    movie = next(entry for entry in model.build_library()["entries"] if entry["id"] == "movie-102")
    assert movie["added_ts"] < model.NOW - 90 * model.DAY
    assert movie["last_watched_ts"] > model.NOW - 90 * model.DAY
    assert movie["status"] == "new"
    assert movie["reclaim_bytes"] == 0
    assert movie["rank"] is None

    show = next(entry for entry in model.build_library()["entries"] if entry["id"] == "show-301")
    season = next(item for item in show["seasons"] if item["number"] == 2)
    assert season["last_watched_ts"] > model.NOW - 90 * model.DAY
    assert season["default"] is False


def test_leftovers_skip_library_folders_and_hardlinks(tmp_path):
    library_dir = tmp_path / "TV" / "Paper Kites"
    library_dir.mkdir(parents=True)
    episode = library_dir / "e1.mkv"
    episode.write_bytes(b"episode-bytes")
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    linked = downloads / "Paper Kites"
    linked.mkdir()
    os.link(episode, linked / "e1.mkv")
    stray = downloads / "old-partial.mkv"
    stray.write_bytes(b"stray")
    items = [
        {"path": str(linked), "is_dir": True, "bytes": 12, "freeable": 12, "mtime": 1},
        {"path": str(library_dir), "is_dir": True, "bytes": 12, "freeable": 12, "mtime": 1},
        {"path": str(stray), "is_dir": False, "bytes": 5, "freeable": 5, "mtime": 1},
    ]
    info = os.stat(episode)
    guard = {
        "paths": [str(library_dir)],
        "titles": {"paper kites"},
        "inodes": {(info.st_dev, info.st_ino)},
    }
    kept = transmission.without_library(items, guard)
    assert [item["path"] for item in kept] == [str(stray)]


def test_plex_and_radarr_copies_merge_by_id_then_path():
    movies = [{
        "id": 11, "title": "Paper Lantern", "tmdbId": 4242, "imdbId": "tt4242",
        "path": "/data/movies/Paper Lantern",
        "movieFile": {"path": "/data/movies/Paper Lantern/film.mkv"},
    }]
    plex_items = {
        "501": {
            "rating_key": "501", "metadata_type": 1, "title": "Lantern Cut", "year": 2019,
            "guids": ["tmdb://4242"], "files": ["/plex/movies/Paper Lantern/film.mkv"],
            "library_section_id": "1", "size": 10,
        },
        "802": {
            "rating_key": "802", "metadata_type": 1, "title": "Paper Lantern", "year": 2019,
            "guids": [], "files": ["/data/movies/Paper Lantern/film.mkv"],
            "library_section_id": "1", "size": 10,
        },
        "803": {
            "rating_key": "803", "metadata_type": 1, "title": "Other Film", "year": 2020,
            "guids": ["tmdb://9999"], "files": ["/data/movies/Other Film/film.mkv"],
            "library_section_id": "1", "size": 10,
        },
    }
    rows = library._untracked_movies(movies, plex_items, {}, [], [])
    assert [row["id"] for row in rows] == ["plex-803"]


def test_h264_estimate_uses_bitrate_and_hides_small_gains():
    big = {
        "bytes": 8 * model.GiB, "_runtime_min": 120, "_resolution": "1080p", "quality": "WEB-DL 1080p",
    }
    saving = model._h264_saving(big)
    assert saving >= model.H264_MIN_SAVING
    assert saving < big["bytes"]
    assert saving != big["bytes"] // 2

    small = dict(big, bytes=1 * model.GiB)
    assert model._h264_saving(small) == 0

    modest = {"bytes": int(2.2 * model.GiB), "_runtime_min": 120, "_resolution": "1080p"}
    assert model._h264_saving(modest) == 0
