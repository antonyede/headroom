from types import SimpleNamespace

import pytest

from headroom import replace
from headroom.servarr import ServiceError

G = 1024 ** 3
CUTOFF = "Existing file meets cutoff: HDTV-1080p []"


def release(title="Film.2020.1080p.WEB-DL.x265", size=4 * G, resolution=1080,
            reasons=(), guid="one"):
    return {
        "guid": guid, "indexerId": 3, "title": title, "size": size,
        "quality": {"quality": {"name": "WEBDL-%sp" % resolution, "resolution": resolution}},
        "rejected": bool(reasons), "rejections": list(reasons),
        "protocol": "torrent", "seeders": 10,
    }


@pytest.fixture
def env(monkeypatch):
    state = {
        "rows": [], "error": None,
        "movie": {"id": 1, "status": "released", "isAvailable": True},
        "entry": {"id": "movie-1", "title": "Film", "bytes": 8 * G, "quality": "1080p"},
    }

    class FakeRadarr:
        def __init__(self, *args, **kwargs):
            state.setdefault("timeouts", []).append(kwargs.get("timeout"))

        def releases(self, movie_id):
            if state["error"]:
                raise state["error"]
            return state["rows"]

        def movie(self, movie_id):
            return state["movie"]

    monkeypatch.setattr(replace, "Radarr", FakeRadarr)
    monkeypatch.setattr(replace, "_entry", lambda item_id: dict(state["entry"], id=item_id))
    monkeypatch.setattr(replace.library, "source_of", lambda cfg: "live")
    monkeypatch.setattr(replace, "_swap_basis", lambda item_id: {
        "bytes": 8 * G, "resolution": "1080p", "typical_bytes": 2 * G,
    })
    state["cfg"] = SimpleNamespace(radarr_url="http://radarr", radarr_api_key="test")
    return state


def test_older_format_allows_smaller_modern_codec_despite_cutoff(env):
    env["rows"] = [
        release("Film 2160p x265", 1 * G, 2160, [CUTOFF], "4k"),
        release(size=6 * G, reasons=[CUTOFF, "Existing file and the Quality profile does not allow upgrades"]),
        release("Film 1080p x264", 1 * G, reasons=[CUTOFF], guid="h264"),
    ]
    found = replace.search(env["cfg"], "movie-1", efficient=True)
    assert [r["guid"] for r in found["releases"]] == ["one"]
    assert env["timeouts"][0] >= 180
    # Oversized retains its expected-size limit.
    oversized = replace.search(env["cfg"], "movie-1", swap=True)
    assert [r["guid"] for r in oversized["releases"]] == ["h264"]


@pytest.mark.parametrize("reason", [
    "Not enough seeders: 0. Minimum seeders: 1",
    "English is wanted, but found French",
    "Hardcode subs found: Generic Hardcoded Subs",
    "Release is blocklisted",
    "CAM is not wanted in profile",
])
def test_other_rejections_still_block_replacements(env, reason):
    env["rows"] = [release(size=1 * G, reasons=[CUTOFF, reason])]
    assert not replace.search(env["cfg"], "movie-1", efficient=True)["releases"]
    assert not replace.search(env["cfg"], "movie-1", swap=True)["releases"]


def test_older_format_marks_smaller_fallback_when_no_modern_codec(env):
    env["rows"] = [release("Film 1080p x264", size=3 * G, reasons=[CUTOFF])]
    found = replace.search(env["cfg"], "movie-1", efficient=True)
    assert found["releases"][0]["fallback"] is True
    assert "No HEVC or AV1" in found["message"]


@pytest.mark.parametrize("rows,message", [
    ([release(size=9 * G, reasons=[CUTOFF])], "Only larger releases"),
    ([release(size=3 * G, resolution=720)], "No releases at the same resolution"),
    ([], "No releases from indexers"),
])
def test_specific_reasons(env, rows, message):
    env["rows"] = rows
    found = replace.search(env["cfg"], "movie-1", efficient=True)
    assert found["releases"] == []
    assert found["message"] == message


def test_missing_unreleased_and_timeout(env):
    assert replace.search(env["cfg"], "plex-1", efficient=True)["message"].startswith("Not in Radarr")
    env["movie"] = {"id": 1, "status": "announced", "isAvailable": False}
    assert "not released yet" in replace.search(env["cfg"], "movie-1", efficient=True)["message"]
    env["error"] = ServiceError("Radarr", "Radarr returned HTTP 404", status=404)
    assert replace.search(env["cfg"], "movie-1", efficient=True)["message"] == "Not in Radarr"
    env["error"] = ServiceError("Radarr", "Could not reach Radarr: timed out")
    with pytest.raises(replace.ReplaceError, match="Radarr search timed out"):
        replace.search(env["cfg"], "movie-1", efficient=True)
