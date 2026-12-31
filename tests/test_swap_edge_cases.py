from datetime import datetime, timezone
from pathlib import Path

import pytest

from headroom import library, replace, stalls
from headroom.servarr import ServiceError
from test_stalled_swaps import e, G, rel  # noqa: F401
from test_live_fixes_2 import env, ready  # noqa: F401


def event(e, kind, guid="first", episode=None, did=None):
    title = rel(guid)["title"]
    if episode:
        title = title.replace("First.Film.2018", "Show.S01E%02d" % (episode - 100))
    row = {
        "eventType": kind,
        "date": datetime.fromtimestamp(e.clock.now, timezone.utc).isoformat(),
        "downloadId": did or ("download-" + guid + ("-%d" % episode if episode else "")),
        "sourceTitle": title,
        "data": {"guid": guid},
    }
    if episode:
        row["episodeId"] = episode
    return row


def guard_writes(e, monkeypatch):
    calls = []
    cls = replace.Radarr

    def forbidden(self, *args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Vanished downloads must not modify manager history or queue")

    for name in ("post", "put", "delete"):
        monkeypatch.setattr(cls, name, forbidden, raising=False)
    return calls


def test_vanished_movie_retries_only_after_30_minutes(e, monkeypatch):
    writes = guard_writes(e, monkeypatch)
    e.job()
    e.history = [event(e, "grabbed")]
    e.clock.now += 30 * 60 - 1
    e.advance()
    assert e.grabs == []
    assert "tried" not in e.saved()

    e.clock.now += 1
    e.advance()
    job = e.saved()
    assert e.grabs == ["second"]
    assert job["state"] == "downloading" and job["attempt"] == 2
    assert "first" in job["tried"]["guids"]
    assert rel("first")["title"] in job["tried"]["titles"]
    assert "download-first" in job["tried"]["download_ids"]
    assert not writes and not e.removed
    assert e.size == 20 * G


def test_vanished_download_without_guid_records_title(e):
    e.job(guid="")
    e.releases = e.releases[1:]
    e.clock.now += 31 * 60
    e.advance()
    assert e.q(1)["title"] in e.saved()["tried"]["titles"]
    assert e.grabs == ["second"]


@pytest.mark.parametrize("condition", ["queued", "imported", "history_unavailable"])
def test_download_is_not_replaced_when_present_imported_or_unknown(e, monkeypatch, condition):
    e.job()
    e.history = [event(e, "grabbed")]
    if condition == "queued":
        row = e.q(1)
        row["downloadId"] = "download-first"
        e.queue = [row]
    elif condition == "imported":
        e.history.append(event(e, "downloadFolderImported"))
    else:
        original = replace.Radarr.get

        def get(self, path, query=None):
            if path.startswith("/api/v3/history/"):
                raise ServiceError("Radarr", "unavailable", 503)
            return original(self, path, query)

        monkeypatch.setattr(replace.Radarr, "get", get)
    e.clock.now += 31 * 60
    e.advance()
    assert not e.grabs
    assert not e.saved().get("tried")
    assert e.saved()["state"] == "downloading"


def test_vanished_movie_stops_after_three_attempts_and_never_reuses_release(e, monkeypatch):
    writes = guard_writes(e, monkeypatch)
    e.job(notified=False)
    for attempt, guid in enumerate(("first", "second", "third"), 1):
        e.queue = []
        e.history = list(getattr(e, "history", [])) + [event(e, "grabbed", guid)]
        e.clock.now += 31 * 60
        # A previously returned release remains listed by the indexer.
        e.advance()
        job = e.saved()
        # Each failed download immediately starts the next attempt, up to three.
        expected = min(attempt + 1, 3)
        assert job["downloads"]["movie"]["attempt"] == expected
        assert job["attempt"] == expected
        assert guid in job["tried"]["guids"]
    assert e.grabs == ["second", "third"]
    assert "fourth" not in e.grabs
    assert job["state"] == "failed" and job.get("gave_up")
    assert len(e.notices) == 1
    e.advance()
    assert len(e.notices) == 1
    assert not writes


def test_vanished_movie_without_alternative_gives_up_and_notifies(e):
    e.job(notified=False)
    duplicate = rel("duplicate", 2 * G, title=rel("first")["title"])
    e.releases = [rel("first", G), duplicate]
    e.clock.now += 30 * 60
    e.advance()
    job = e.saved()
    assert not e.grabs
    assert job["state"] == "failed"
    assert len(e.notices) == 1
    assert e.size == 20 * G


def season_job(e):
    e.job("season-3-1", release_title="Smaller episode releases",
          guid="episodes:first:101,first:102", notified=False,
          episode_releases=[
              {"episode_id": 101, "guid": "first101", "title": "Show.S01E01.1080p.WEB-DL.x265-first"},
              {"episode_id": 102, "guid": "first102", "title": "Show.S01E02.1080p.WEB-DL.x265-first"},
          ])


def test_vanished_season_retries_only_missing_episode(e, monkeypatch):
    writes = guard_writes(e, monkeypatch)
    season_job(e)
    first = event(e, "grabbed", episode=101)
    second = event(e, "grabbed", episode=102)
    first["data"]["guid"] = "first101"
    second["data"]["guid"] = "first102"
    e.history = [first, second]
    present = e.q(2, second["sourceTitle"], 40, episode=102)
    present["downloadId"] = second["downloadId"]
    e.queue = [present]
    e.clock.now += 31 * 60
    e.advance("season-3-1")
    job = e.saved("season-3-1")
    assert len(e.grabs) == 1
    assert job["downloads"]["episode-101"]["attempt"] == 2
    assert job["downloads"]["episode-102"]["attempt"] == 1
    assert job["downloads"]["episode-101"]["title"].startswith("Show.S01E01")
    assert "first101" in job["tried"]["guids"]
    assert "first102" not in job["tried"]["guids"]
    assert present in e.queue
    assert job["state"] == "downloading"
    assert not writes


def test_vanished_season_leaves_imported_episode_alone(e):
    season_job(e)
    e.history = [
        event(e, "grabbed", episode=101),
        event(e, "grabbed", episode=102),
        event(e, "downloadFolderImported", episode=102),
    ]
    e.clock.now += 31 * 60
    e.advance("season-3-1")
    job = e.saved("season-3-1")
    assert len(e.grabs) == 1
    assert job["downloads"]["episode-101"]["attempt"] == 2
    assert job["downloads"]["episode-102"]["attempt"] == 1


def test_vanished_season_pack_retries_each_episode_separately(e):
    e.job("season-3-1", release_title="Show.S01.1080p.WEB-DL.x265-first")
    e.history = [event(e, "grabbed", episode=n, did="pack") for n in (101, 102)]
    for h in e.history:
        h["sourceTitle"] = "Show.S01.1080p.WEB-DL.x265-first"
    e.clock.now += 31 * 60
    e.advance("season-3-1")
    job = e.saved("season-3-1")
    assert len(e.grabs) == 2
    assert job["individual_episodes"]
    assert {k: t["attempt"] for k, t in job["downloads"].items()} == {
        "episode-101": 2, "episode-102": 2}
    assert job["downloads"]["episode-101"]["title"].startswith("Show.S01E01")
    assert job["downloads"]["episode-102"]["title"].startswith("Show.S01E02")
    assert "first" in job["tried"]["guids"]


def test_vanished_episode_gives_up_without_affecting_other_episode(e):
    season_job(e)
    e.history = [event(e, "grabbed", episode=n) for n in (101, 102)]
    present = e.q(2, e.history[1]["sourceTitle"], 40, episode=102)
    present["downloadId"] = e.history[1]["downloadId"]
    e.queue = [present]
    e.releases = []
    e.clock.now += 31 * 60
    e.advance("season-3-1")
    job = e.saved("season-3-1")
    assert job["downloads"]["episode-101"].get("gave_up")
    assert not job["downloads"]["episode-102"].get("gave_up")
    assert job["state"] == "downloading"
    assert not e.grabs
    assert present in e.queue
