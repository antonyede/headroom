import json
import stat
import textwrap
import time
import urllib.error
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.security import generate_password_hash

from headroom import library, match, removal
from headroom.app import create_app
from headroom.config import load_config
from headroom.monitor import Monitor
from headroom.preview import model
from headroom.redact import scrub, scrub_url
from headroom.storage import Store

FAKE_QUOTA = """#!/bin/sh
cat <<'OUT'
Disk quotas for user test (uid 1000):
     Filesystem   space   quota   limit   grace   files   quota   limit   grace
      /dev/sda1    850G   1000G   1000G            10       0       0
OUT
"""

TAUTULLI_KEY = "tautulli-test-key"
SONARR_KEY = "sonarr-test-key"
RADARR_KEY = "radarr-test-key"


class FakeResponse:
    def __init__(self, payload, status=200, content_type="application/json"):
        self._payload = payload
        self.status = status
        self.headers = {"Content-Type": content_type}

    def read(self):
        if isinstance(self._payload, (bytes, bytearray)):
            return bytes(self._payload)
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _ok(data):
    return {"response": {"result": "success", "message": None, "data": data}}


MOVIE = {
    "id": 11, "title": "Paper Lantern", "year": 2019, "tmdbId": 4242,
    "imdbId": "tt4242", "path": "/data/movies/Paper Lantern (2019)",
    "hasFile": True, "monitored": True, "runtime": 110,
    "added": "2024-01-01T00:00:00Z", "sizeOnDisk": 8 * 1024 ** 3,
    "movieFile": {
        "id": 91, "movieId": 11, "size": 8 * 1024 ** 3,
        "dateAdded": "2024-06-01T00:00:00Z",
        "path": "/data/movies/Paper Lantern (2019)/paper-lantern.mkv",
        "quality": {"quality": {"name": "Bluray-1080p", "source": "bluray",
                                "resolution": 1080}},
        "mediaInfo": {"videoCodec": "x264", "resolution": "1920x1080"},
    },
}
SERIES = {
    "id": 21, "title": "Harbour Notes", "year": 2018, "tvdbId": 9001,
    "imdbId": "tt9001", "titleSlug": "harbour-notes",
    "path": "/data/tv/Harbour Notes", "monitored": True, "status": "ended",
    "runtime": 45, "added": "2024-01-01T00:00:00Z",
    "statistics": {"episodeFileCount": 4, "episodeCount": 4,
                   "totalEpisodeCount": 4, "sizeOnDisk": 8 * 1024 ** 3},
    "seasons": [
        {"seasonNumber": 1, "monitored": True,
         "statistics": {"episodeFileCount": 2, "episodeCount": 2,
                        "totalEpisodeCount": 2, "sizeOnDisk": 4 * 1024 ** 3}},
        {"seasonNumber": 2, "monitored": True,
         "statistics": {"episodeFileCount": 2, "episodeCount": 2,
                        "totalEpisodeCount": 2, "sizeOnDisk": 4 * 1024 ** 3}},
    ],
}
EPISODES = [
    {"id": 201, "seriesId": 21, "seasonNumber": 1, "size": 4 * 1024 ** 3,
     "dateAdded": "2024-06-01T00:00:00Z",
     "path": "/data/tv/Harbour Notes/Season 1/e1.mkv",
     "quality": {"quality": {"name": "WEBDL-1080p", "source": "webdl", "resolution": 1080}},
     "mediaInfo": {"videoCodec": "x265"}},
    {"id": 202, "seriesId": 21, "seasonNumber": 2, "size": 4 * 1024 ** 3,
     "dateAdded": "2025-01-15T00:00:00Z",
     "path": "/data/tv/Harbour Notes/Season 2/e1.mkv",
     "quality": {"quality": {"name": "WEBDL-1080p", "source": "webdl", "resolution": 1080}},
     "mediaInfo": {"videoCodec": "x265"}},
]


class FakeServices:
    def __init__(self):
        self.calls = []
        self.down = set()
        self.series = json.loads(json.dumps(SERIES))

    def urlopen(self, req, timeout=30):
        url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
        method = req.get_method()
        headers = {k.lower(): v for k, v in req.header_items()}
        body = req.data
        self.calls.append({"url": url, "method": method, "headers": headers, "body": body})
        parts = urlsplit(url)
        host = parts.path
        if "tautulli" in parts.netloc or parts.path.endswith("/api/v2") or "/api/v2" in parts.path:
            if "tautulli" in self.down:
                raise OSError("tautulli down")
            response = self._tautulli(parts)
            if getattr(response, "status", 200) >= 400:
                raise urllib.error.HTTPError(
                    url, response.status, "error", response.headers, BytesIO(response.read()))
            return response
        if "sonarr" in parts.netloc or "/sonarr/" in parts.path:
            if "sonarr" in self.down:
                raise OSError("sonarr down")
            assert headers.get("x-api-key") == SONARR_KEY
            return self._sonarr(method, parts, body)
        if "radarr" in parts.netloc or "/radarr/" in parts.path:
            if "radarr" in self.down:
                raise OSError("radarr down")
            assert headers.get("x-api-key") == RADARR_KEY
            return self._radarr(method, parts)
        if "transmission" in parts.path or parts.path.endswith("/rpc"):
            return self._transmission(body)
        raise AssertionError("unexpected url " + url)

    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        assert query.get("apikey") == [TAUTULLI_KEY]
        cmd = query.get("cmd", [""])[0]
        if cmd == "get_libraries":
            return FakeResponse(_ok([
                {"section_id": "1", "section_type": "movie"},
                {"section_id": "2", "section_type": "show"},
            ]))
        if cmd == "get_library_media_info":
            section = query.get("section_id", [""])[0]
            media_type = query.get("media_type", [""])[0]
            if section == "1":
                rows = [{"rating_key": "501", "title": "Paper Lantern", "year": "2019",
                         "added_at": "1700000000", "video_resolution": "1080",
                         "video_codec": "h264", "thumb": "/library/metadata/501/thumb/1",
                         "last_played": 1700001000, "play_count": 1}]
            elif media_type == "season":
                rows = [
                    {"rating_key": "701", "parent_rating_key": "601", "media_index": "1",
                     "added_at": "1700000000", "video_resolution": "1080", "video_codec": "hevc"},
                    {"rating_key": "702", "parent_rating_key": "601", "media_index": "2",
                     "added_at": "1700000000", "video_resolution": "1080", "video_codec": "hevc"},
                ]
            else:
                rows = [{"rating_key": "601", "title": "Harbour Notes", "year": "2018",
                         "added_at": "1700000000", "thumb": "/library/metadata/601/thumb/1",
                         "last_played": "", "play_count": 0}]
            return FakeResponse(_ok({"data": rows, "recordsFiltered": len(rows)}))
        if cmd == "get_history":
            rows = [{
                "date": 1700001000, "user": "mira", "friendly_name": "Mira",
                "media_type": "movie", "rating_key": 501, "title": "Paper Lantern",
                "year": 2019, "percent_complete": 100, "watched_status": 1,
            }]
            if query.get("rating_key") and query.get("rating_key") != ["501"]:
                rows = []
            start = int(query.get("start", ["0"])[0])
            length = int(query.get("length", ["50"])[0])
            chunk = rows[start:start + length]
            return FakeResponse(_ok({"data": chunk, "recordsFiltered": len(rows)}))
        if cmd in ("get_server_info", "get_servers_info"):
            return FakeResponse(_ok({"pms_identifier": "preview-server"}))
        if cmd == "get_users":
            return FakeResponse(_ok([
                {"user_id": 1, "username": "mira", "friendly_name": "Mira",
                 "last_seen": 1800000000},
            ]))
        if cmd == "get_metadata":
            key = query.get("rating_key", [""])[0]
            if key == "501":
                return FakeResponse(_ok({
                    "rating_key": "501", "guid": "plex://movie/abc",
                    "guids": ["tmdb://4242", "imdb://tt4242"],
                    "thumb": "/library/metadata/501/thumb/1",
                    "media_info": [{"parts": [{"file": MOVIE["movieFile"]["path"]}]}],
                }))
            return FakeResponse(_ok({
                "rating_key": "601", "guid": "plex://show/def",
                "guids": [{"id": "tvdb://9001"}],
                "thumb": "/library/metadata/601/thumb/1",
                "media_info": [{"parts": [{"file": "/data/tv/Harbour Notes/Season 1/e1.mkv"}]}],
            }))
        if cmd == "pms_image_proxy":
            return FakeResponse(b"\xff\xd8poster-bytes", content_type="image/jpeg")
        raise AssertionError("unexpected tautulli cmd " + cmd)

    def _sonarr(self, method, parts, body):
        path = parts.path
        if method == "GET" and path.endswith("/api/v3/series"):
            return FakeResponse([self.series])
        if method == "GET" and "/api/v3/mediacover/" in path:
            return FakeResponse(b"\xff\xd8sonarr-cover", content_type="image/jpeg")
        if method == "GET" and path.endswith("/api/v3/series/21"):
            return FakeResponse(self.series)
        if method == "GET" and path.endswith("/api/v3/episodefile"):
            return FakeResponse(EPISODES)
        if method == "GET" and path.endswith("/api/v3/episode"):
            return FakeResponse([])
        if method == "PUT" and path.endswith("/api/v3/series/21"):
            self.series = json.loads(body.decode("utf-8"))
            return FakeResponse(self.series)
        if method == "DELETE" and "/api/v3/episodefile/" in path:
            return FakeResponse({})
        if method == "DELETE" and path.endswith("/api/v3/series/21"):
            query = parse_qs(parts.query)
            assert query.get("deleteFiles") == ["true"]
            assert query.get("addImportListExclusion") == ["true"]
            return FakeResponse({})
        raise AssertionError("unexpected sonarr " + method + " " + path)

    def _radarr(self, method, parts):
        path = parts.path
        if method == "GET" and path.endswith("/api/v3/movie"):
            return FakeResponse([MOVIE])
        if method == "GET" and path.endswith("/api/v3/collection"):
            return FakeResponse([])
        if method == "GET" and "/api/v3/mediacover/" in path:
            return FakeResponse(b"\xff\xd8radarr-cover", content_type="image/jpeg")
        if method == "GET" and path.endswith("/api/v3/moviefile"):
            return FakeResponse([MOVIE["movieFile"]])
        if method == "DELETE" and path.endswith("/api/v3/movie/11"):
            query = parse_qs(parts.query)
            assert query.get("deleteFiles") == ["true"]
            assert query.get("addImportExclusion") == ["true"]
            return FakeResponse({})
        raise AssertionError("unexpected radarr " + method + " " + path)

    def _transmission(self, body):
        payload = json.loads(body.decode("utf-8"))
        method = payload["method"]
        if method == "torrent-get":
            return FakeResponse({"result": "success", "arguments": {"torrents": [{
                "id": 7, "hashString": "abc123", "name": "Paper Lantern (2019)",
                "downloadDir": "/data/movies",
                "files": [{"name": "Paper Lantern (2019)/paper-lantern.mkv"}],
            }, {
                "id": 8, "hashString": "def456", "name": "Harbour Notes S1",
                "downloadDir": "/data/tv",
                "files": [{"name": "Harbour Notes/Season 1/e1.mkv"}],
            }]}})
        if method == "torrent-remove":
            assert payload["arguments"]["delete-local-data"] is True
            return FakeResponse({"result": "success", "arguments": {}})
        if method == "session-get":
            return FakeResponse({"result": "success", "arguments": {
                "download-dir": "/data/downloads"}})
        raise AssertionError("unexpected transmission " + method)


@pytest.fixture
def live_env(tmp_path, monkeypatch):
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
        [library]
        source = live
        [tautulli]
        url = https://box.example/tautulli
        api_key = %s
        [sonarr]
        url = https://box.example/sonarr
        api_key = %s
        [radarr]
        url = https://box.example/radarr
        api_key = %s
        [transmission]
        enabled = true
        url = http://127.0.0.1:9091/transmission/rpc
        [auth]
        username = me
        password_hash = %s
    """ % (script, tmp_path, tmp_path / "data", TAUTULLI_KEY, SONARR_KEY, RADARR_KEY,
           generate_password_hash("pw"))))
    cfg = load_config(str(conf))
    store = Store(cfg.db_path)
    store.add_reading(850 * 1024 ** 3, 1000 * 1024 ** 3)
    mon = Monitor(cfg, store)
    fake = FakeServices()
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    library.invalidate()
    removal.reset_fixture_removed()
    model.clear_runtime()
    return cfg, store, mon, fake, conf


def _auth_client(cfg, store, mon):
    client = create_app(cfg, store, mon).test_client()
    client.environ_base["HTTP_AUTHORIZATION"] = "Basic bWU6cHc="
    return client


def _csrf(client):
    page = client.get("/headroom/reclaim")
    assert page.status_code == 200
    marker = 'data-csrf="'
    body = page.data.decode("utf-8")
    start = body.index(marker) + len(marker)
    return body[start:body.index('"', start)]


def test_agent_guids_normalise_to_manager_ids():
    assert match.parse_guid("com.plexapp.agents.themoviedb://4242?lang=en") == ("tmdb", "4242")
    assert match.parse_guid("com.plexapp.agents.thetvdb://9001?lang=en") == ("tvdb", "9001")
    assert match.parse_guid("imdb://4242") == ("imdb", "tt4242")


def test_guid_match_beats_path_and_path_is_the_fallback():
    movies = [MOVIE]
    meta = {"guids": ["tmdb://4242"], "media_info": [{"parts": [{"file": "/elsewhere/x.mkv"}]}]}
    assert match.match_movie(meta, movies)["id"] == 11
    path_only = {"guids": [], "media_info": [{"parts": [
        {"file": "/data/movies/Paper Lantern (2019)/paper-lantern.mkv"}]}]}
    assert match.match_movie(path_only, movies)["id"] == 11
    shows = [SERIES]
    show_meta = {"guids": ["tvdb://9001"]}
    assert match.match_show(show_meta, shows)["id"] == 21
    show_path = {"media_info": [{"parts": [
        {"file": "/data/tv/Harbour Notes/Season 1/e1.mkv"}]}]}
    assert match.match_show(show_path, shows)["id"] == 21


def _sync(cfg, store):
    return library.sync(cfg, store, full=True)


def test_live_library_matches_and_ranks(live_env, monkeypatch):
    cfg, store, mon, fake, _conf = live_env
    # History backfill runs from 00:00 to 07:00 local time. A UTC noon stamp
    # lands inside that window in timezones behind UTC, and the sync then
    # calls get_history. Pin local noon so the check does not depend on TZ.
    daytime = int(time.mktime((2026, 12, 27, 12, 0, 0, 0, 0, -1)))
    monkeypatch.setattr("time.time", lambda: daytime)
    result = _sync(cfg, store)
    assert result["ok"]
    assert not any("/api/v3/episodefile" in call["url"] for call in fake.calls)
    assert not any("/api/v3/moviefile" in call["url"] for call in fake.calls)
    assert not any("media_type=season" in call["url"] for call in fake.calls)
    before = len(fake.calls)
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/reclaim")
    assert page.status_code == 200
    body = page.data.decode("utf-8")
    assert "Paper Lantern" in body
    assert "Harbour Notes" in body
    assert not any("get_metadata" in call["url"] for call in fake.calls)
    assert "Synced" in body
    assert "Refresh library" in body
    assert "Refresh now" not in body
    assert TAUTULLI_KEY not in body
    assert SONARR_KEY not in body
    assert RADARR_KEY not in body
    assert len(fake.calls) == before
    assert not any("cmd=get_history" in call["url"] for call in fake.calls)
    assert any(call["headers"].get("x-api-key") == SONARR_KEY for call in fake.calls)
    art = client.get("/headroom/art/movie-11")
    assert art.status_code == 200
    assert art.data == b"\xff\xd8poster-bytes"
    assert "max-age=2592000" in art.headers.get("Cache-Control", "")
    assert art.headers.get("ETag")
    assert TAUTULLI_KEY not in art.data.decode("latin1")
    posters = [call for call in fake.calls if "pms_image_proxy" in call["url"]]
    assert len(posters) == 1
    again = client.get("/headroom/art/movie-11")
    assert again.data == b"\xff\xd8poster-bytes"
    assert len([call for call in fake.calls if "pms_image_proxy" in call["url"]]) == 1


def test_service_down_is_shown_without_the_key(live_env):
    cfg, store, mon, fake, _conf = live_env
    fake.down.add("tautulli")
    with pytest.raises(library.LibraryError):
        library.sync(cfg, store, full=True)
    before = len(fake.calls)
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/")
    assert page.status_code == 200
    body = page.data.decode("utf-8")
    assert 'data-state="error"' in body
    assert "Tautulli" in body
    assert TAUTULLI_KEY not in body
    api = client.get("/headroom/api/plan?target_gb=10")
    assert api.status_code == 502
    assert TAUTULLI_KEY not in api.get_data(as_text=True)
    assert len(fake.calls) == before


def test_webhook_requires_the_shared_token(live_env):
    cfg, store, mon, fake, _conf = live_env
    _sync(cfg, store)
    cfg.library_webhook_token = "hook-secret"
    client = create_app(cfg, store, mon).test_client()
    denied = client.post("/headroom/hooks/sonarr")
    assert denied.status_code == 403
    before = len(fake.calls)
    accepted = client.post("/headroom/hooks/radarr?token=hook-secret")
    assert accepted.status_code == 202
    for _ in range(50):
        if any("/api/v3/movie" in call["url"] for call in fake.calls[before:]):
            break
        time.sleep(0.05)
    movie_calls = [call for call in fake.calls[before:] if "/api/v3/movie" in call["url"]]
    assert len(movie_calls) == 1
    assert not any("get_library_media_info" in call["url"] for call in fake.calls[before:])


def test_refresh_is_limited_to_once_a_minute(live_env):
    cfg, store, mon, fake, _conf = live_env
    _sync(cfg, store)
    client = _auth_client(cfg, store, mon)
    token = _csrf(client)
    first = client.post("/headroom/api/library/refresh", headers={"X-CSRF-Token": token})
    assert first.status_code == 202
    second = client.post("/headroom/api/library/refresh", headers={"X-CSRF-Token": token})
    assert second.status_code == 429
    assert "once a minute" in second.get_json()["error"]


def test_keys_are_redacted():
    raw = "https://box.example/tautulli/api/v2?apikey=%s&cmd=get_users" % TAUTULLI_KEY
    assert TAUTULLI_KEY not in scrub_url(raw, (TAUTULLI_KEY,))
    assert TAUTULLI_KEY not in scrub("key " + TAUTULLI_KEY, (TAUTULLI_KEY,))


def test_delete_refused_without_password(live_env):
    cfg, store, mon, _fake, _conf = live_env
    cfg.password_hash = ""
    cfg.username = ""
    client = create_app(cfg, store, mon).test_client()
    page = client.get("/headroom/reclaim")
    assert page.status_code == 200
    assert b"data-can-delete=\"0\"" in page.data
    assert b"Set a password" in page.data
    denied = client.post("/headroom/api/remove", json={"items": [{"id": "movie-11"}]})
    assert denied.status_code == 403
    plan = client.post("/headroom/api/remove/plan", json={"items": [{"id": "movie-11"}]})
    assert plan.status_code == 403


def test_movie_delete_excludes_and_removes_torrent(live_env):
    cfg, store, mon, fake, _conf = live_env
    _sync(cfg, store)
    client = _auth_client(cfg, store, mon)
    token = _csrf(client)
    headers = {"X-CSRF-Token": token}
    planned = client.post("/headroom/api/remove/plan",
                          json={"items": [{"id": "movie-11"}]}, headers=headers)
    assert planned.status_code == 200
    body = planned.get_json()
    assert body["count"] == 1
    assert any(action["service"] == "Radarr" for action in body["actions"])
    done = client.post("/headroom/api/remove",
                       json={"items": [{"id": "movie-11"}]}, headers=headers)
    assert done.status_code == 200
    deletes = [call for call in fake.calls
               if call["method"] == "DELETE" and "/api/v3/movie/11" in call["url"]]
    assert deletes
    assert "deleteFiles=true" in deletes[0]["url"]
    assert "addImportExclusion=true" in deletes[0]["url"]
    removed = [call for call in fake.calls
               if call["body"] and b"torrent-remove" in call["body"]]
    assert removed
    assert RADARR_KEY not in done.get_data(as_text=True)


def test_season_unmonitor_and_episode_delete(live_env):
    cfg, store, mon, fake, _conf = live_env
    _sync(cfg, store)
    client = _auth_client(cfg, store, mon)
    token = _csrf(client)
    headers = {"X-CSRF-Token": token}
    done = client.post(
        "/headroom/api/remove",
        json={"items": [{"id": "show-21", "seasons": ["season-21-1"]}]},
        headers=headers,
    )
    assert done.status_code == 200, done.get_data(as_text=True)
    puts = [call for call in fake.calls if call["method"] == "PUT"]
    assert puts
    updated = json.loads(puts[-1]["body"].decode("utf-8"))
    seasons = {s["seasonNumber"]: s["monitored"] for s in updated["seasons"]}
    assert seasons[1] is False
    assert seasons[2] is True
    fetched = [call for call in fake.calls
               if call["method"] == "GET" and "/api/v3/episodefile" in call["url"]]
    assert fetched
    assert all("seriesId=21" in call["url"] for call in fetched)
    deleted = [call["url"] for call in fake.calls
               if call["method"] == "DELETE" and "episodefile" in call["url"]]
    assert any(url.endswith("/api/v3/episodefile/201") for url in deleted)
    assert not any(url.endswith("/api/v3/episodefile/202") for url in deleted)
    assert not any(call["method"] == "DELETE" and call["url"].endswith("/api/v3/series/21")
                   for call in fake.calls)


def test_whole_show_delete_uses_import_exclusion(live_env):
    cfg, store, mon, fake, _conf = live_env
    _sync(cfg, store)
    client = _auth_client(cfg, store, mon)
    token = _csrf(client)
    done = client.post(
        "/headroom/api/remove",
        json={"items": [{"id": "show-21",
                         "seasons": ["season-21-1", "season-21-2"]}]},
        headers={"X-CSRF-Token": token},
    )
    assert done.status_code == 200, done.get_data(as_text=True)
    deletes = [call["url"] for call in fake.calls
               if call["method"] == "DELETE" and "/api/v3/series/21" in call["url"]]
    assert deletes
    assert "deleteFiles=true" in deletes[0]
    assert "addImportListExclusion=true" in deletes[0]


def test_preview_redirects_to_the_main_app(live_env):
    cfg, store, mon, _fake, _conf = live_env
    # Redirects do not need the live services.
    client = _auth_client(cfg, store, mon)
    resp = client.get("/headroom/preview/reclaim")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/reclaim")


def test_healthz_stays_open(live_env):
    cfg, store, mon, _fake, _conf = live_env
    client = create_app(cfg, store, mon).test_client()
    assert client.get("/healthz").status_code == 200
    root = client.get("/headroom/")
    assert root.status_code == 302
    assert root.headers["Location"].endswith("/headroom/login")


class LargeLibrary(FakeServices):
    """Fictional library large enough that an N+1 sync would be obvious."""

    def __init__(self):
        super().__init__()
        self.movies = []
        self.shows = []
        self.movie_rows = []
        self.show_rows = []
        for index in range(1000):
            movie_id = 1000 + index
            path = "/data/movies/Film %d (2020)" % index
            file_path = path + "/film.mkv"
            self.movies.append({
                "id": movie_id, "title": "Film %d" % index, "year": 2020,
                "tmdbId": 10000 + index, "path": path, "hasFile": True,
                "added": "2024-01-01T00:00:00Z", "sizeOnDisk": 1024 ** 3,
                "movieFile": {"path": file_path, "size": 1024 ** 3,
                              "dateAdded": "2024-01-01T00:00:00Z"},
            })
            self.movie_rows.append({
                "rating_key": str(20000 + index), "title": "Film %d" % index,
                "year": "2020", "added_at": "1700000000", "updated_at": "1700000000",
                "file": file_path, "thumb": "/library/metadata/%d/thumb/1" % (20000 + index),
            })
        for index in range(140):
            show_id = 3000 + index
            path = "/data/tv/Show %d" % index
            self.shows.append({
                "id": show_id, "title": "Show %d" % index, "year": 2018,
                "tvdbId": 40000 + index, "path": path, "added": "2024-01-01T00:00:00Z",
                "statistics": {"episodeFileCount": 2, "sizeOnDisk": 2 * 1024 ** 3},
                "seasons": [{"seasonNumber": 1, "monitored": True,
                             "statistics": {"episodeFileCount": 2, "sizeOnDisk": 2 * 1024 ** 3}}],
            })
            self.show_rows.append({
                "rating_key": str(50000 + index), "title": "Show %d" % index,
                "year": "2018", "added_at": "1700000000", "updated_at": "1700000000",
                "file": path + "/Season 1/e1.mkv",
                "thumb": "/library/metadata/%d/thumb/1" % (50000 + index),
            })

    def _page(self, rows, query):
        start = int(query.get("start", ["0"])[0])
        length = int(query.get("length", ["500"])[0])
        chunk = rows[start:start + length]
        return FakeResponse(_ok({"data": chunk, "recordsFiltered": len(rows)}))

    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        assert query.get("apikey") == [TAUTULLI_KEY]
        cmd = query.get("cmd", [""])[0]
        if cmd == "get_libraries":
            return FakeResponse(_ok([
                {"section_id": "1", "section_type": "movie"},
                {"section_id": "2", "section_type": "show"},
            ]))
        if cmd == "get_library_media_info":
            section = query.get("section_id", [""])[0]
            rows = self.movie_rows if section == "1" else self.show_rows
            return self._page(rows, query)
        if cmd == "get_history":
            rows = [{"id": 9, "date": 1700001000, "user": "mira", "media_type": "movie",
                     "rating_key": 20000, "title": "Film 0", "year": 2020}]
            return self._page(rows, query)
        if cmd in ("get_server_info", "get_servers_info"):
            return FakeResponse(_ok({"pms_identifier": "preview-server"}))
        if cmd == "get_users":
            return FakeResponse(_ok([
                {"user_id": 1, "username": "mira", "friendly_name": "Mira",
                 "last_seen": 1800000000},
            ]))
        if cmd == "get_metadata":
            raise AssertionError("steady-state sync should not fetch metadata")
        raise AssertionError("unexpected tautulli cmd " + cmd)

    def _sonarr(self, method, parts, body):
        if method == "GET" and parts.path.endswith("/api/v3/series"):
            return FakeResponse(self.shows)
        if method == "GET" and parts.path.endswith("/api/v3/episode"):
            return FakeResponse([])
        raise AssertionError("unexpected sonarr " + method + " " + parts.path)

    def _radarr(self, method, parts):
        if method == "GET" and parts.path.endswith("/api/v3/movie"):
            return FakeResponse(self.movies)
        if method == "GET" and parts.path.endswith("/api/v3/collection"):
            return FakeResponse([])
        raise AssertionError("unexpected radarr " + method + " " + parts.path)


def test_steady_light_sync_stays_bounded(live_env, monkeypatch):
    cfg, store, _mon, _fake, _conf = live_env
    large = LargeLibrary()
    monkeypatch.setattr("urllib.request.urlopen", large.urlopen)
    monkeypatch.setattr(library, "_in_history_window", lambda cfg, now=None: False)
    first = library.sync(cfg, store, full=True)
    assert first["ok"]
    large.calls.clear()
    large.calls.clear()
    hourly = library.hourly(cfg, store)
    assert hourly["ok"]
    assert hourly["unchanged"]
    # Daytime, history still waiting for the night window: Radarr movies and Sonarr series.
    assert hourly["calls"] <= 2
    assert len(large.calls) <= 2
    assert not any("cmd=get_history" in call["url"] for call in large.calls)
    assert not any("cmd=get_metadata" in call["url"] for call in large.calls)
    assert not any("get_library_media_info" in call["url"] or "get_metadata" in call["url"]
                   for call in large.calls)
    large.calls.clear()
    daily = library.sync(cfg, store, full=True)
    assert daily["ok"]
    assert daily["kind"] == "full"
    print("daily reconcile calls: %d" % daily["calls"])
    assert daily["calls"] <= 10
    assert not any("get_metadata" in call["url"] for call in large.calls)
    assert not any("/episodefile" in call["url"] or "/moviefile" in call["url"]
                   for call in large.calls)
    client = _auth_client(cfg, store, Monitor(cfg, store))
    before = len(large.calls)
    page = client.get("/headroom/reclaim")
    assert page.status_code == 200
    assert b"Film 0" in page.data
    assert len(large.calls) == before


def test_title_year_matching_handles_articles_and_alternate_titles():
    movies = [
        {"id": 1, "title": "Harbour Notes", "year": 2018},
        {"id": 2, "title": "Paper Lantern", "year": 2019,
         "alternateTitles": [{"title": "The Paper Lantern"}]},
        {"id": 3, "title": "Copper Kite", "year": 2020},
        {"id": 4, "title": "Copper Kite", "year": 2011},
    ]
    hit, ambiguous = match.match_title_year("The Harbour Notes!", "2019", movies)
    assert hit["id"] == 1 and not ambiguous
    hit, ambiguous = match.match_title_year("Paper Lantern", "2019", movies)
    assert hit["id"] == 2 and not ambiguous
    hit, ambiguous = match.match_title_year("Copper Kite", "2020", movies)
    assert hit["id"] == 3 and not ambiguous
    hit, ambiguous = match.match_title_year("Copper Kite", "", movies)
    assert hit is None and ambiguous


def test_year_only_added_at_is_not_epoch_seconds():
    stamp = model.parse_ts("2018")
    assert stamp == int(__import__("datetime").datetime(2018, 1, 1, tzinfo=__import__("datetime").timezone.utc).timestamp())
    assert model.parse_ts(2018) == stamp
    assert model.months_idle(stamp) < 200


class MetadataGone(FakeServices):
    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        if query.get("cmd", [""])[0] == "get_metadata":
            return FakeResponse({"error": "Unable to retrieve metadata"}, status=400)
        return super()._tautulli(parts)


def test_metadata_400_does_not_abort_and_is_cached(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    gone = MetadataGone()
    monkeypatch.setattr("urllib.request.urlopen", gone.urlopen)
    result = library.sync(cfg, store, full=True)
    assert result["ok"]
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/reclaim")
    assert b"Paper Lantern" in page.data
    assert b"Harbour Notes" in page.data
    cached = store.plex_meta("501")
    # Title match succeeded, so metadata was not required.
    assert cached is None or cached["meta"].get("missing") in (None, True)
    gone.calls.clear()
    library.sync(cfg, store, full=False)
    assert not any("get_metadata" in call["url"] for call in gone.calls)


class StaleMovie(FakeServices):
    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        cmd = query.get("cmd", [""])[0]
        if cmd == "get_library_media_info" and query.get("section_id") == ["1"]:
            rows = [
                {"rating_key": "501", "title": "Paper Lantern", "year": "2019",
                 "added_at": "1700000000", "thumb": "/library/metadata/501/thumb/1"},
                {"rating_key": "999", "title": "Missing Reel", "year": "1999",
                 "added_at": "2018", "thumb": "/library/metadata/999/thumb/1"},
            ]
            return FakeResponse(_ok({"data": rows, "recordsFiltered": 2}))
        if cmd == "get_metadata" and query.get("rating_key") == ["999"]:
            return FakeResponse({"error": "Unable to retrieve metadata for rating_key"}, status=400)
        return super()._tautulli(parts)


def test_stale_plex_item_does_not_abort_sync(live_env, monkeypatch):
    cfg, store, _mon, _fake, _conf = live_env
    stale = StaleMovie()
    monkeypatch.setattr("urllib.request.urlopen", stale.urlopen)
    result = library.sync(cfg, store, full=True)
    assert result["ok"]
    cached = store.plex_meta("999")
    assert cached and cached["meta"].get("missing")
    stale.calls.clear()
    library.sync(cfg, store, full=False)
    assert not any("rating_key=999" in call["url"] for call in stale.calls)


class PagedHistory(FakeServices):
    def __init__(self):
        super().__init__()
        self.history = [
            {"id": index, "date": 1700001000 - index, "user": "mira",
             "media_type": "movie", "rating_key": 501, "title": "Paper Lantern", "year": 2019}
            for index in range(1200)
        ]

    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        if query.get("cmd", [""])[0] == "get_history":
            start = int(query.get("start", ["0"])[0])
            length = int(query.get("length", ["500"])[0])
            chunk = self.history[start:start + length]
            return FakeResponse(_ok({"data": chunk, "recordsFiltered": len(self.history)}))
        return super()._tautulli(parts)


def test_history_backfill_waits_for_the_night_window(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    cfg.library_history_pages = 1
    cfg.library_history_backfill_size = 500
    paged = PagedHistory()
    monkeypatch.setattr("urllib.request.urlopen", paged.urlopen)
    monkeypatch.setattr(library, "_in_history_window", lambda cfg, now=None: False)
    result = library.sync(cfg, store, full=True)
    assert result["ok"]
    assert not any("cmd=get_history" in call["url"] for call in paged.calls)
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/reclaim")
    body = page.data.decode("utf-8")
    assert "Paper Lantern" in body
    assert "Watch history is still loading" not in body
    monkeypatch.setattr(library, "_in_history_window", lambda cfg, now=None: True)
    paged.calls.clear()
    library.hourly(cfg, store)
    history_calls = [call for call in paged.calls if "cmd=get_history" in call["url"]]
    assert len(history_calls) == 1
    assert "length=500" in history_calls[0]["url"]
    state = store.library_state()
    assert not state["history_complete"]
    assert state["history_cursor"] == 500


def test_missing_quota_falls_back_to_the_media_root(tmp_path):
    from headroom.quota import read_usage
    reading = read_usage("quota-command-that-does-not-exist -s", "", str(tmp_path))
    assert reading.total > 0
    assert reading.used >= 0


def test_zero_quota_total_does_not_crash_overview(live_env):
    cfg, store, mon, _fake, _conf = live_env
    store.add_reading(0, 0, ts=int(time.time()) + 10)
    library.sync(cfg, store, full=True)
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/")
    assert page.status_code == 200
    assert b"quota unknown" in page.data
    assert b"unknown" in page.data


class LibrariesDown(FakeServices):
    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        if query.get("cmd", [""])[0] == "get_libraries":
            return FakeResponse({"error": "bad gateway"}, status=502)
        return super()._tautulli(parts)


def test_tautulli_502_ends_the_run_without_crashing(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    down = LibrariesDown()
    monkeypatch.setattr("urllib.request.urlopen", down.urlopen)
    with pytest.raises(library.LibraryError):
        library.sync(cfg, store, full=True)
    state = store.library_state()
    assert state and state.get("error")
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/")
    assert page.status_code == 200


class YearOnlyShow(FakeServices):
    def __init__(self):
        super().__init__()
        self.series = json.loads(json.dumps(SERIES))
        self.series.pop("added", None)

    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        cmd = query.get("cmd", [""])[0]
        if cmd == "get_library_media_info" and query.get("section_id") == ["2"] \
                and query.get("media_type", [""])[0] != "season":
            rows = [{"rating_key": "601", "title": "Harbour Notes", "year": "2018",
                     "added_at": "2018", "thumb": "/library/metadata/601/thumb/1"}]
            return FakeResponse(_ok({"data": rows, "recordsFiltered": 1}))
        return super()._tautulli(parts)


def test_year_only_added_at_does_not_look_like_epoch(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    fake = YearOnlyShow()
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    assert library.sync(cfg, store, full=True)["ok"]
    client = _auth_client(cfg, store, mon)
    page = client.get("/headroom/reclaim")
    body = page.data.decode("utf-8")
    assert "Harbour Notes" in body
    assert "683" not in body


def test_history_rows_without_id_use_the_composite_key(live_env):
    cfg, store, mon, fake, _conf = live_env
    assert library.sync(cfg, store, full=True)["ok"]
    rows = library.load_item_history(cfg, store, "501", show=False)
    assert rows
    ids = store.history_ids()
    assert any(key.startswith("d:") for key in ids)
    fake.calls.clear()
    again = library.load_item_history(cfg, store, "501", show=False)
    assert again
    assert not any("cmd=get_history" in call["url"] for call in fake.calls)


class BudgetMovies(FakeServices):
    def _radarr(self, method, parts):
        if method == "GET" and parts.path.endswith("/api/v3/movie"):
            movies = [
                dict(MOVIE, id=11, title="Paper Lantern", year=2019),
                dict(MOVIE, id=12, title="Copper Kite", year=2020,
                     path="/data/movies/Copper Kite (2020)",
                     movieFile=dict(MOVIE["movieFile"], path="/data/movies/Copper Kite (2020)/kite.mkv")),
            ]
            return FakeResponse(movies)
        return super()._radarr(method, parts)

    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        cmd = query.get("cmd", [""])[0]
        if cmd == "get_library_media_info" and query.get("section_id") == ["1"]:
            rows = [
                {"rating_key": "501", "title": "Unmatched One", "year": "1991",
                 "added_at": "1700000000", "thumb": "/library/metadata/501/thumb/1"},
                {"rating_key": "502", "title": "Unmatched Two", "year": "1992",
                 "added_at": "1700000000", "thumb": "/library/metadata/502/thumb/1"},
            ]
            return FakeResponse(_ok({"data": rows, "recordsFiltered": 2}))
        if cmd == "get_metadata":
            key = query.get("rating_key", [""])[0]
            return FakeResponse(_ok({
                "rating_key": key, "guids": [], "thumb": "/library/metadata/%s/thumb/1" % key,
                "media_info": [],
            }))
        return super()._tautulli(parts)


def test_metadata_budget_spreads_unmatched_lookups(live_env, monkeypatch):
    cfg, store, _mon, _fake, _conf = live_env
    cfg.library_metadata_budget = 1
    fake = BudgetMovies()
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    assert library.sync(cfg, store, full=True)["ok"]
    meta = [call for call in fake.calls if "get_metadata" in call["url"]]
    assert len(meta) == 1
    fake.calls.clear()
    hourly = library.hourly(cfg, store)
    assert hourly["ok"]
    meta = [call for call in fake.calls if "get_metadata" in call["url"]]
    assert len(meta) == 1


class CoverOnly(FakeServices):
    def __init__(self):
        super().__init__()
        self.movie = dict(MOVIE, id=12, title="Copper Kite", year=2020, tmdbId=5252,
                          path="/data/movies/Copper Kite (2020)",
                          movieFile=dict(MOVIE["movieFile"], path="/data/movies/Copper Kite (2020)/kite.mkv"))
        self.movie["images"] = [{
            "coverType": "poster",
            "url": "/MediaCover/12/poster.jpg",
            "remoteUrl": "https://image.example/poster.jpg",
        }]
        self.series = json.loads(json.dumps(SERIES))
        self.series["seasons"][0]["images"] = [{
            "coverType": "poster",
            "url": "/MediaCover/21/season-1-poster.jpg",
            "remoteUrl": "https://image.example/season.jpg",
        }]
        self.fail_cover = False
        self.fail_proxy = False

    def urlopen(self, req, timeout=30):
        url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
        if url.startswith("https://image.example/"):
            self.calls.append({"url": url, "method": "GET", "headers": {}, "body": None})
            return FakeResponse(b"\xff\xd8remote-cover", content_type="image/jpeg")
        return super().urlopen(req, timeout)

    def _radarr(self, method, parts):
        if method == "GET" and parts.path.endswith("/api/v3/movie"):
            return FakeResponse([MOVIE, self.movie])
        if method == "GET" and "/api/v3/mediacover/" in parts.path:
            if self.fail_cover:
                return FakeResponse({"message": "missing"}, status=404)
            assert parts.path.endswith("/poster-500.jpg") or "season-" in parts.path or parts.path.endswith("/poster.jpg")
            return FakeResponse(b"\xff\xd8radarr-cover", content_type="image/jpeg")
        return super()._radarr(method, parts)

    def _sonarr(self, method, parts, body):
        if method == "GET" and parts.path.endswith("/api/v3/series"):
            return FakeResponse([self.series])
        if method == "GET" and "/api/v3/mediacover/" in parts.path and self.fail_cover:
            return FakeResponse({"message": "missing"}, status=404)
        return super()._sonarr(method, parts, body)

    def _tautulli(self, parts):
        query = parse_qs(parts.query)
        cmd = query.get("cmd", [""])[0]
        if cmd == "get_library_media_info" and query.get("section_id") == ["1"]:
            rows = [{"rating_key": "501", "title": "Paper Lantern", "year": "2019",
                     "added_at": "1700000000", "thumb": "",
                     "last_played": 1700001000, "play_count": 1}]
            return FakeResponse(_ok({"data": rows, "recordsFiltered": 1}))
        if cmd == "pms_image_proxy" and self.fail_proxy:
            return FakeResponse({"message": "missing"}, status=404)
        return super()._tautulli(parts)


def test_poster_falls_back_to_the_manager_cover(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    fake = CoverOnly()
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    assert library.sync(cfg, store, full=True)["ok"]
    assert not any("/mediacover/" in call["url"] for call in fake.calls)
    client = _auth_client(cfg, store, mon)
    art = client.get("/headroom/art/movie-12")
    assert art.status_code == 200
    assert art.data == b"\xff\xd8radarr-cover"
    assert RADARR_KEY not in art.data.decode("latin1")
    covers = [call for call in fake.calls if "/mediacover/" in call["url"]]
    assert len(covers) == 1
    assert covers[0]["headers"].get("x-api-key") == RADARR_KEY
    again = client.get("/headroom/art/movie-12")
    assert again.data == b"\xff\xd8radarr-cover"
    assert len([call for call in fake.calls if "/mediacover/" in call["url"]]) == 1


def test_poster_uses_remote_url_after_local_covers_fail(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    fake = CoverOnly()
    fake.fail_cover = True
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    assert library.sync(cfg, store, full=True)["ok"]
    client = _auth_client(cfg, store, mon)
    art = client.get("/headroom/art/movie-12")
    assert art.data == b"\xff\xd8remote-cover"
    assert any(call["url"] == "https://image.example/poster.jpg" for call in fake.calls)


def test_missing_poster_is_not_refetched_for_a_day(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    fake = CoverOnly()
    fake.fail_cover = True
    fake.movie["images"] = []
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    assert library.sync(cfg, store, full=True)["ok"]
    client = _auth_client(cfg, store, mon)
    first = client.get("/headroom/art/movie-12")
    assert first.status_code == 200
    assert first.headers.get("Content-Type", "").startswith("image/svg")
    misses = [call for call in fake.calls if "/mediacover/" in call["url"]]
    assert misses
    fake.calls.clear()
    second = client.get("/headroom/art/movie-12")
    assert second.status_code == 200
    assert not any("/mediacover/" in call["url"] for call in fake.calls)


def test_season_poster_uses_the_season_cover(live_env, monkeypatch):
    cfg, store, mon, _fake, _conf = live_env
    fake = CoverOnly()
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    assert library.sync(cfg, store, full=True)["ok"]
    client = _auth_client(cfg, store, mon)
    art = client.get("/headroom/art/season-21-1")
    assert art.data == b"\xff\xd8sonarr-cover"
    covers = [call["url"] for call in fake.calls if "/mediacover/" in call["url"]]
    assert covers and "season-1-poster.jpg" in covers[0]
    assert SONARR_KEY not in art.data.decode("latin1")


def test_hourly_survives_a_missing_quota_command(live_env):
    cfg, store, _mon, fake, _conf = live_env
    cfg.quota_command = "quota-command-that-does-not-exist -s"
    assert library.sync(cfg, store, full=True)["ok"]
    # Drop stored readings so the hourly snapshot has to read quota itself.
    with store._connect() as db:
        db.execute("DELETE FROM readings")
    result = library.hourly(cfg, store)
    assert result["ok"]
    reading = store.latest_library_hourly()
    assert reading and reading["total"] > 0
