"""Plex verification against realistic HTTP response bodies."""

import io
import json
import urllib.error
import urllib.parse
import urllib.request

from headroom import fixes, plex
from headroom.config import Config


class Response(io.BytesIO):
    def __init__(self, body: bytes, content_type: str = "text/xml;charset=utf-8"):
        super().__init__(body)
        self.headers = {"Content-Type": content_type}
        self.status = 200


def movie_xml(*files, deleted=False):
    parts = "".join('<Part id="%d" file="%s"/>' % (i + 1, f) for i, f in enumerate(files))
    deleted_attr = ' deletedAt="1798703000"' if deleted else ""
    return (
        '<MediaContainer size="1" librarySectionID="1" librarySectionTitle="Movies">'
        '<Video ratingKey="269445" type="movie" title="Predator: Badlands" year="2025"%s>'
        '<Media id="10">%s</Media></Video></MediaContainer>' % (deleted_attr, parts)
    ).encode("utf-8")


def install(monkeypatch, handler):
    calls = []

    def urlopen(req, timeout=None):
        assert isinstance(req, urllib.request.Request)
        parsed = urllib.parse.urlsplit(req.full_url)
        query = urllib.parse.parse_qs(parsed.query)
        calls.append((req.get_method(), parsed.path, query))
        return handler(req.get_method(), parsed.path, query)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return calls


def test_movie_fix_unpacks_plex_response_and_polls_until_present(tmp_path, monkeypatch):
    movie = tmp_path / "Predator.Badlands.2025.mkv"
    movie.write_bytes(b"video")
    other = str(tmp_path / "Predator.Badlands.alternate.mkv")
    checks = []

    def handler(method, path, query):
        assert method == "GET"
        if path == "/library/sections/1/refresh":
            return Response(b"", "text/html")
        assert path == "/library/sections/1/all"
        assert query == {"title": ["Predator: Badlands"]}
        checks.append(path)
        body = movie_xml(other) if len(checks) == 1 else movie_xml(other, str(movie))
        return Response(body)

    calls = install(monkeypatch, handler)
    monkeypatch.setattr(fixes, "PLEX_SCAN_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(fixes, "PLEX_SCAN_POLL_SECONDS", 0.001)
    cfg = Config(plex_server_url="http://plex.local:32400", plex_token="test-token")
    result = fixes.apply_fix(cfg, None, {
        "id": "fix-predator", "group": "missing_plex", "title": "Predator: Badlands",
        "path": str(movie), "section_id": "1", "media": "movie",
    })
    assert result["status"] == "Fixed", result
    assert len(checks) == 2
    assert sum(path.endswith("/refresh") for _, path, _ in calls) == 1


def test_tv_fix_reads_episode_files_instead_of_show_listing(tmp_path, monkeypatch):
    episode = tmp_path / "Ted.Lasso.S04E01.mkv"
    episode.write_bytes(b"video")

    def handler(method, path, query):
        if path.endswith("/refresh"):
            return Response(b"")
        if path == "/library/sections/2/all" and query == {"title": ["Ted Lasso"]}:
            return Response(b'<MediaContainer size="1"><Directory ratingKey="274107" type="show" title="Ted Lasso"/></MediaContainer>')
        if path == "/library/sections/2/all" and not query:
            return Response(b'<MediaContainer size="1"><Directory ratingKey="274107" type="show" title="Ted Lasso"/></MediaContainer>')
        if path == "/library/sections/2/all" and query.get("type") == ["4"]:
            return Response((
                '<MediaContainer size="1"><Video ratingKey="281671" type="episode" '
                'grandparentRatingKey="274107" grandparentTitle="Ted Lasso">'
                '<Media><Part file="%s"/></Media></Video></MediaContainer>' % episode
            ).encode())
        raise AssertionError((path, query))

    install(monkeypatch, handler)
    cfg = Config(plex_server_url="http://plex.local:32400", plex_token="test-token")
    result = fixes.apply_fix(cfg, None, {
        "id": "fix-tv", "group": "missing_plex", "title": "Ted Lasso",
        "path": str(episode), "section_id": "2", "media": "tv",
    })
    assert result["status"] == "Fixed", result
    assert plex.section_has_file("http://plex.local:32400", "t", "2", str(episode)) is True
    assert plex.section_has_file("http://plex.local:32400", "t", "2", str(tmp_path / "other.mkv"), "Ted Lasso") is False


def test_tv_falls_back_to_show_episodes(monkeypatch):
    def handler(method, path, query):
        if path == "/library/sections/2/all" and "title" in query:
            return Response(b'<MediaContainer><Directory ratingKey="42" type="show" title="Show"/></MediaContainer>')
        if path == "/library/sections/2/all":
            return Response(b'<MediaContainer size="0"/>')
        if path == "/library/metadata/42/allLeaves":
            return Response(b'<MediaContainer><Video type="episode"><Media><Part file="/tv/Show/ep.mkv"/></Media></Video></MediaContainer>')
        raise AssertionError(path)

    install(monkeypatch, handler)
    assert plex.section_has_file("http://plex", "t", "2", "/tv/Show/ep.mkv", "Show") is True


def test_plex_missing_deleted_and_unavailable_responses(monkeypatch):
    path = "/movies/Predator.mkv"
    install(monkeypatch, lambda *a: Response(b'<MediaContainer size="0"/>'))
    assert plex.section_has_file("http://plex", "t", "1", path, "Predator") is False

    install(monkeypatch, lambda *a: Response(movie_xml(path, deleted=True)))
    assert plex.section_has_file("http://plex", "t", "1", path, "Predator") is False

    install(monkeypatch, lambda *a: Response(b"not xml"))
    assert plex.section_has_file("http://plex", "t", "1", path, "Predator") is None

    def unavailable(method, p, query):
        raise urllib.error.URLError("unavailable")

    install(monkeypatch, unavailable)
    assert plex.section_has_file("http://plex", "t", "1", path, "Predator") is None


def json_response(data):
    body = b"" if data is None else json.dumps(data).encode("utf-8")
    return Response(body, "application/json")


def test_radarr_and_sonarr_fixes_use_real_json_client_responses(tmp_path, monkeypatch):
    movie = tmp_path / "Film.2024.mkv"
    episode = tmp_path / "Show.S01E01.mkv"
    movie.write_bytes(b"movie")
    episode.write_bytes(b"episode")
    state = {"radarr": None, "sonarr": False}
    posts = []
    lookup = {"title": "Film", "year": 2024, "tmdbId": 123}
    show = {"title": "Show", "year": 2020, "tvdbId": 456}

    def handler(req, timeout=None):
        parsed = urllib.parse.urlsplit(req.full_url)
        path = parsed.path
        method = req.get_method()
        if parsed.netloc == "plex.local":
            return Response(b"")
        body = json.loads(req.data) if req.data else None
        if method == "POST":
            posts.append((parsed.netloc, path, body))
        if parsed.netloc == "radarr.local":
            m = state["radarr"]
            if path == "/api/v3/movie" and method == "GET":
                return json_response([m] if m else [])
            if path == "/api/v3/movie/lookup/tmdb":
                return json_response(lookup)
            if path == "/api/v3/movie" and method == "POST":
                state["radarr"] = dict(body, id=7, hasFile=False, path=str(tmp_path / "Film"))
                return json_response(state["radarr"])
            if path in ("/api/v3/qualityprofile",):
                return json_response([{"id": 1, "name": "Any"}])
            if path == "/api/v3/rootfolder":
                return json_response([{"path": str(tmp_path)}])
            if path == "/api/v3/manualimport":
                return json_response([{"path": str(movie), "quality": {"quality": {"id": 7}}, "rejections": []}])
            if path == "/api/v3/command":
                state["radarr"].update(hasFile=True, movieFile={"path": str(tmp_path / "Film" / movie.name)})
                return json_response({"id": 99, "status": "queued"})
            if path == "/api/v3/movie/7":
                return json_response(state["radarr"])
        if parsed.netloc == "sonarr.local":
            if path == "/api/v3/series/lookup":
                return json_response([show])
            if path == "/api/v3/series" and method == "GET":
                return json_response([dict(show, id=8)] if state["sonarr"] else [])
            if path == "/api/v3/series" and method == "POST":
                state["sonarr"] = True
                return json_response(dict(show, id=8))
            if path == "/api/v3/languageprofile":
                return json_response([{"id": 1, "name": "English"}])
            if path == "/api/v3/qualityprofile":
                return json_response([{"id": 1, "name": "Any"}])
            if path == "/api/v3/rootfolder":
                return json_response([{"path": str(tmp_path)}])
            if path == "/api/v3/manualimport":
                return json_response([{"path": str(episode), "episodes": [{"id": 11}], "quality": {}, "rejections": []}])
            if path == "/api/v3/command":
                if body.get("name") == "ManualImport":
                    state["imported"] = True
                return json_response(None)
            if path == "/api/v3/episodefile":
                return json_response([{"path": str(episode)}] if state.get("imported") else [])
        raise AssertionError((method, req.full_url))

    monkeypatch.setattr(urllib.request, "urlopen", handler)
    monkeypatch.setattr(fixes, "_drop_torrent_keep_file", lambda cfg, path: None)
    monkeypatch.setattr(fixes, "IMPORT_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(fixes, "IMPORT_POLL_SECONDS", 0.001)
    cfg = Config(
        radarr_url="http://radarr.local", radarr_api_key="r",
        sonarr_url="http://sonarr.local", sonarr_api_key="s",
        plex_server_url="http://plex.local", plex_token="p",
    )
    added = fixes.apply_fix(cfg, None, {
        "id": "add-movie", "group": "not_in_radarr", "media": "movie",
        "title": "Film", "path": str(movie), "tmdb_id": "123", "section_id": "1",
    })
    assert added["status"] == "Fixed", added

    state["radarr"].update(hasFile=False, movieFile={})
    imported = fixes.apply_fix(cfg, None, {
        "id": "import-movie", "group": "missing_radarr", "media": "movie",
        "title": "Film", "path": str(movie), "radarr_id": 7, "section_id": "1",
    })
    assert imported["status"] == "Fixed", imported

    added_tv = fixes.apply_fix(cfg, None, {
        "id": "add-tv", "group": "not_in_radarr", "media": "tv",
        "title": "Show", "path": str(tmp_path), "tvdb_id": "456", "section_id": "2",
    })
    assert added_tv["status"] == "Needs attention", added_tv
    assert added_tv["detail"].startswith("Sonarr rescan requested")

    imported_tv = fixes.apply_fix(cfg, None, {
        "id": "import-tv", "group": "missing_radarr", "media": "tv",
        "title": "Show", "path": str(episode), "series_id": 8,
    })
    assert imported_tv["status"] == "Fixed", imported_tv
    assert len([p for p in posts if p[1] in ("/api/v3/movie", "/api/v3/series")]) == 2
