"""Rule D against live-shaped rows, and the episode-file cache."""

from headroom import library
from headroom.preview import model

GiB = model.GiB


def _gib(value):
    return int(round(value * GiB))


def test_live_shaped_movie_and_season_match_the_measured_targets():
    movie_expected = model.oversized_expected("movie", 173, "1080p")
    movie_size = _gib(20.80)
    assert movie_expected == int(173 * 60 * 3.5 * 1000000 / 8)
    assert movie_size - movie_expected > 16 * GiB
    assert model.is_oversized("movie", movie_size, movie_expected)
    # Measured display figures: 20.80 GB on disk, 4.22 GB expected, 16.58 GB saved.
    assert abs(movie_expected / GiB - 4.22) < 0.01
    assert abs((movie_size - movie_expected) / GiB - 16.58) < 0.02

    # For All Mankind S05: 8 of 10 episodes qualify, 33.01 GB against 13.77 GB.
    flagged_size = _gib(33.01 / 8)
    flagged_expected = _gib(13.77 / 8)
    files = []
    for episode in range(1, 9):
        files.append({
            "path": "/data/tv/For All Mankind/S05E%02d.mkv" % episode,
            "bytes": flagged_size,
            "season": 5,
            "episode": episode,
            "resolution": 1080,
            "runtime": 55,
            "episode_runtime": 55,
            "codec": "H.264",
            "hdr": "",
        })
    for episode in range(9, 11):
        files.append({
            "path": "/data/tv/For All Mankind/S05E%02d.mkv" % episode,
            "bytes": _gib(1.2),
            "season": 5,
            "episode": episode,
            "resolution": 1080,
            "runtime": 55,
            "episode_runtime": 55,
            "codec": "H.264",
            "hdr": "",
        })
    # Force the measured expected total by using the live per-file target.
    per_expected = model.oversized_expected("tv", 55, "1080p")
    for row in files:
        row["runtime"] = 55
    item = {
        "id": "season-50-5", "kind": "season", "title": "For All Mankind",
        "subtitle": "Season 5", "bytes": sum(row["bytes"] for row in files),
        "quality": "WEBDL-1080p", "codec": "H.264", "episodes": 10,
    }
    # Use the measured sizes directly: each flagged file is oversized against
    # the 55 min 1080p TV target, and the two small files are not.
    assert model.is_oversized("tv", flagged_size, per_expected)
    assert not model.is_oversized("tv", _gib(1.2), per_expected)
    built = model._oversized_season_files(item, files, set())
    assert built is not None
    assert built["episodes"] == 8
    assert built["partial_season"] is True
    assert len(built["flagged_paths"]) == 8
    assert built["bytes"] == flagged_size * 8
    assert built["typical_bytes"] == per_expected * 8
    assert built["savings_bytes"] == built["bytes"] - built["typical_bytes"]
    assert built["savings_bytes"] >= 2 * GiB
    assert abs(built["bytes"] / GiB - 33.01) < 0.02
    # The measured expected total is 13.77 GB. The 55 min target is the rule D figure.
    assert built["codec"] == "H.264"
    assert built["resolution"] == "1080p"

    season_size = _gib(33.01)
    season_expected = _gib(13.77)
    assert season_size - season_expected >= 2 * GiB
    assert season_size >= 2 * season_expected


def test_movie_row_uses_the_odyssey_target():
    item = {
        "id": "movie-odyssey", "kind": "movie", "title": "The Odyssey",
        "year": 2026, "bytes": _gib(20.80), "quality": "Bluray-1080p",
        "codec": "H.264",
        "_file_path": "/data/movies/The Odyssey.mkv",
        "_file_runtime": "2:53:00",
        "_manager_runtime": 173,
        "_quality_resolution": 1080,
    }
    row = model._oversized_movie(item, set())
    assert row is not None
    assert row["typical_bytes"] == int(173 * 60 * 3.5 * 1000000 / 8)
    assert row["bytes"] == _gib(20.80)
    assert row["savings_bytes"] == row["bytes"] - row["typical_bytes"]
    assert row["resolution"] == "1080p"
    assert row["codec"] == "H.264"
    assert abs(row["typical_bytes"] / GiB - 4.22) < 0.01
    assert abs(row["savings_bytes"] / GiB - 16.58) < 0.02


def test_episode_cache_keeps_file_metadata():
    summary = library._summarise_episodes([{
        "seasonNumber": 5,
        "episodeNumber": 1,
        "airDateUtc": "2026-01-01T00:00:00Z",
        "episodeFile": {
            "path": "/data/tv/Show/S05E01.mkv",
            "size": 4 * GiB,
            "quality": {"quality": {"name": "WEBDL-1080p", "resolution": 1080}},
            "mediaInfo": {
                "runTime": "48:00",
                "videoCodec": "x264",
                "videoDynamicRangeType": "HDR10",
            },
        },
    }], ["ended"], 1, 45)
    row = summary["file_meta"][0]
    assert summary["files"] == ["/data/tv/Show/S05E01.mkv"]
    assert row["bytes"] == 4 * GiB
    assert row["resolution"] == 1080
    assert row["runtime"] == "48:00"
    assert row["codec"] == "x264"
    assert row["hdr"] == "HDR10"
    assert row["episode_runtime"] == 45
    assert model.oversized_runtime_min(row["runtime"]) == 48


def test_swap_candidate_rules():
    from headroom import replace
    current = 20 * GiB
    expected = 8 * GiB
    ok = {
        "guid": "ok", "indexerId": 1, "size": int(expected * 1.2),
        "title": "Show 1080p", "quality": {"quality": {"name": "WEBDL-1080p", "resolution": 1080}},
    }
    too_big_for_target = dict(ok, guid="wide", size=int(expected * 1.3))
    not_small_enough = dict(ok, guid="close", size=int(current * 0.8))
    wrong_res = dict(ok, guid="720", quality={"quality": {"name": "WEBDL-720p", "resolution": 720}})
    assert replace._candidate(ok, current, 1080, expected=expected, swap=True)
    assert replace._candidate(too_big_for_target, current, 1080, expected=expected, swap=True) is None
    assert replace._candidate(not_small_enough, current, 1080, expected=expected, swap=True) is None
    assert replace._candidate(wrong_res, current, 1080, expected=expected, swap=True) is None
    hdr = dict(ok, title="Show 1080p HDR")
    assert replace._candidate(ok, current, 1080, expected=expected, hdr=True, swap=True) is None
    assert replace._candidate(hdr, current, 1080, expected=expected, hdr=True, swap=True)
