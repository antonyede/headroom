"""Oversized swaps against realistic fake Radarr and Sonarr release endpoints."""

import json
import stat
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from werkzeug.security import generate_password_hash

from headroom import replace
from headroom.app import create_app
from headroom.config import load_config
from headroom.monitor import Monitor
from headroom.preview import model
from headroom.storage import Store
from test_preview import FAKE_QUOTA

RADARR_KEY = "radarr-key"
SONARR_KEY = "sonarr-key"
GIB = 1024 ** 3


def _release(guid, size, resolution=1080, rejected=False, quality="WEBDL-1080p"):
    return {
        "guid": guid,
        "indexerId": 3,
        "indexer": "FakeIndexer",
        "title": "Release %s" % guid,
        "size": size,
        "rejected": rejected,
        "seeders": 12,
        "videoCodec": "x265",
        "quality": {"quality": {"name": quality, "resolution": resolution}},
    }


class FakeArr(BaseHTTPRequestHandler):
    state = None

    def log_message(self, fmt, *args):
        return

    def _send(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        self.state["calls"].append(("GET", parts.path, query))
        if parts.path.endswith("/api/v3/release") and "movieId" in query:
            movie_id = query["movieId"][0]
            if movie_id == "11":
                self._send([
                    _release("small-hevc", 8 * GIB),
                    _release("too-big", 30 * GIB),
                    _release("rejected", 6 * GIB, rejected=True),
                    _release("low-res", 5 * GIB, resolution=480, quality="DVD"),
                ])
                return
            self._send([_release("still-big", 28 * GIB)])
            return
        if parts.path.endswith("/api/v3/release") and "seasonNumber" in query:
            if self.state.get("pack"):
                self._send([_release("season-pack", 6 * GIB)])
            else:
                self._send([_release("season-big", 40 * GIB)])
            return
        if parts.path.endswith("/api/v3/release") and "episodeId" in query:
            self._send([_release("ep-%s" % query["episodeId"][0], 1 * GIB)])
            return
        if parts.path.endswith("/api/v3/movie/11"):
            self._send({"id": 11, "sizeOnDisk": self.state["movie_bytes"],
                        "movieFile": {"id": 6 if self.state["movie_bytes"] < 20 * GIB else 5,
                                      "size": self.state["movie_bytes"],
                                      "path": "/data/movies/new.mkv" if self.state["movie_bytes"] < 20 * GIB else "/data/movies/film.mkv"},
                        "monitored": True})
            return
        if parts.path.endswith("/api/v3/queue"):
            self._send({"records": list(self.state["queue"])})
            return
        if parts.path.endswith("/api/v3/manualimport"):
            if self.state.get("deleted"):
                self._send([{"path": "/data/downloads/small.mkv", "rejections": []}])
            else:
                self._send([{"path": "/data/downloads/small.mkv", "rejections": [
                    {"reason": "Not an upgrade for existing movie file"}
                ]}])
            return
        if parts.path.endswith("/api/v3/moviefile"):
            rows = [{"id": 6, "size": self.state["movie_bytes"], "path": "/data/movies/new.mkv"}]
            if not self.state.get("deleted"):
                rows.append({"id": 5, "size": 20 * GIB, "path": "/data/movies/film.mkv"})
            self._send(rows)
            return
        if parts.path.endswith("/api/v3/episode"):
            self._send([
                {"id": 101, "seasonNumber": 1, "hasFile": True, "episodeFile": {"size": 10 * GIB}},
                {"id": 102, "seasonNumber": 1, "hasFile": True, "episodeFile": {"size": 10 * GIB}},
            ])
            return
        if parts.path.endswith("/api/v3/episodefile"):
            self._send([
                {"id": 201, "seasonNumber": 1, "size": 10 * GIB, "path": "/data/tv/s1e1.mkv"},
                {"id": 202, "seasonNumber": 1, "size": 10 * GIB, "path": "/data/tv/s1e2.mkv"},
            ])
            return
        self._send({"error": "unexpected"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        parts = urlsplit(self.path)
        self.state["calls"].append(("POST", parts.path, body))
        if parts.path.endswith("/api/v3/release"):
            if self.state.get("fail_grab"):
                self._send({"message": "grab failed"}, 500)
                return
            self.state["grabs"].append(body)
            self.state["queue"] = [{
                "movieId": 11, "seriesId": 21, "seasonNumber": 1,
                "status": "completed", "trackedDownloadState": "importPending",
                "outputPath": "/data/downloads/small.mkv",
            }]
            self._send({})
            return
        if parts.path.endswith("/api/v3/command"):
            self.state["commands"].append(body)
            if body.get("name") == "ManualImport":
                self.state["movie_bytes"] = 8 * GIB
            self._send({"id": 1})
            return
        self._send({}, 404)

    def do_DELETE(self):
        parts = urlsplit(self.path)
        self.state["calls"].append(("DELETE", parts.path, {}))
        self.state["deleted"] = True
        self._send({})


def _serve():
    state = {
        "calls": [], "grabs": [], "commands": [], "queue": [],
        "movie_bytes": 20 * GIB, "deleted": False, "fail_grab": False, "pack": True,
    }
    FakeArr.state = state
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeArr)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state


def _live_client(tmp_path, port):
    script = tmp_path / "fakequota"
    script.write_text(FAKE_QUOTA)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    conf = tmp_path / "config.ini"
    conf.write_text(textwrap.dedent("""
        [server]
        base_url = headroom/
        [monitor]
        quota_command = %s
        [storage]
        data_dir = %s
        [library]
        source = live
        [tautulli]
        url = http://127.0.0.1:%d
        api_key = tautulli-key
        [sonarr]
        url = http://127.0.0.1:%d
        api_key = %s
        [radarr]
        url = http://127.0.0.1:%d
        api_key = %s
        [auth]
        username = antony
        password_hash = %s
    """ % (script, tmp_path / "data", port, port, SONARR_KEY, port, RADARR_KEY,
           generate_password_hash("pw"))))
    cfg = load_config(str(conf))
    store = Store(cfg.db_path)
    app = create_app(cfg, store, Monitor(cfg, store))
    client = app.test_client()
    client.environ_base["HTTP_AUTHORIZATION"] = "Basic YW50b255OnB3"
    return client, cfg, store


def _view():
    model.set_live(True)
    model._RUNTIME["payloads"] = None
    model._RUNTIME["view"] = {
        "entries": [
            {"id": "movie-11", "kind": "movie", "title": "Paper Lantern", "bytes": 20 * GIB,
             "quality": "Bluray-1080p", "seasons": []},
            {"id": "movie-12", "kind": "movie", "title": "No Smaller", "bytes": 20 * GIB,
             "quality": "Bluray-1080p", "seasons": []},
            {"id": "show-21", "kind": "show", "title": "Harbour Notes", "bytes": 20 * GIB,
             "seasons": [{"id": "season-21-1", "bytes": 20 * GIB, "quality": "WEBDL-1080p"}]},
        ],
        "oversized": [
            {"id": "movie-11", "savings_bytes": 10 * GIB, "typical_bytes": 10 * GIB, "bytes": 20 * GIB},
            {"id": "season-21-1", "savings_bytes": 10 * GIB, "typical_bytes": 10 * GIB, "bytes": 20 * GIB},
        ],
    }


def test_live_search_picks_a_smaller_release_and_grab_failure_deletes_nothing(tmp_path):
    server, state = _serve()
    try:
        client, cfg, store = _live_client(tmp_path, server.server_address[1])
        _view()
        found = replace.search(cfg, "movie-11", swap=True)
        guids = [row["guid"] for row in found["releases"]]
        assert guids == ["small-hevc"]
        assert found["releases"][0]["bytes"] == 8 * GIB
        assert found["releases"][0]["saved_bytes"] == 12 * GIB
        missing = replace.search(cfg, "movie-12", swap=True)
        assert missing["releases"] == []
        assert missing["message"] == "Only larger releases"

        state["fail_grab"] = True
        try:
            replace.grab(cfg, store, "movie-11", "small-hevc", 3)
            assert False, "grab should fail"
        except replace.ReplaceError as exc:
            assert "left in place" in str(exc)
        assert not any(call[0] == "DELETE" for call in state["calls"])
        assert store.replace_jobs()["movie-11"]["state"] == "failed"
    finally:
        model.clear_runtime()
        server.shutdown()


def test_swap_removes_the_old_file_only_after_the_replacement_is_imported(tmp_path):
    server, state = _serve()
    try:
        client, cfg, store = _live_client(tmp_path, server.server_address[1])
        _view()
        result = replace.grab(cfg, store, "movie-11", "small-hevc", 3)
        assert result["ok"] is True
        assert state["grabs"]
        assert not any(call[0] == "DELETE" for call in state["calls"])
        replace.advance_swap(cfg, store, "movie-11")
        assert state["deleted"] is True
        assert store.replace_jobs()["movie-11"]["state"] == "grabbed"
        deletes = [call for call in state["calls"] if call[0] == "DELETE"]
        imports = [call for call in state["calls"] if call[0] == "POST" and call[1].endswith("/command")
                   and call[2].get("name") == "ManualImport"]
        assert deletes and imports
        assert state["calls"].index(imports[0]) < state["calls"].index(deletes[0])
    finally:
        model.clear_runtime()
        server.shutdown()


def test_season_search_uses_a_pack_or_episode_releases(tmp_path):
    server, state = _serve()
    try:
        client, cfg, store = _live_client(tmp_path, server.server_address[1])
        _view()
        pack = replace.search(cfg, "season-21-1", swap=True)
        assert pack["releases"][0]["guid"] == "season-pack"
        state["pack"] = False
        episodes = replace.search(cfg, "season-21-1", swap=True)
        assert episodes["releases"]
        assert episodes["releases"][0]["episodes"]
        assert episodes["releases"][0]["bytes"] == 2 * GIB
    finally:
        model.clear_runtime()
        server.shutdown()


def test_kept_page_migrates_old_keeps_and_records_the_username(tmp_path):
    script = tmp_path / "fakequota"
    script.write_text(FAKE_QUOTA)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    data = tmp_path / "data"
    data.mkdir()
    (data / "keeps.json").write_text('["movie-103"]', encoding="utf-8")
    conf = tmp_path / "config.ini"
    conf.write_text(textwrap.dedent("""
        [server]
        base_url = headroom/
        [monitor]
        quota_command = %s
        [library]
        source = fixture
        [storage]
        data_dir = %s
        [auth]
        username = antony
        password_hash = %s
    """ % (script, data, generate_password_hash("pw"))))
    cfg = load_config(str(conf))
    store = Store(cfg.db_path)
    client = create_app(cfg, store, Monitor(cfg, store)).test_client()
    client.environ_base["HTTP_AUTHORIZATION"] = "Basic YW50b255OnB3"
    page = client.get("/headroom/reclaim/kept").data.decode("utf-8")
    assert "Kept earlier" in page
    assert "antony" not in page.split("Kept earlier", 1)[1][:80]
    assert 'data-tip="Kept: click to unkeep"' in page
    assert 'class="keep tip-btn"' in page
    assert ">Unkeep</button>" not in page.split("data-kept-dock", 1)[0]
    html = client.get("/headroom/reclaim").data.decode("utf-8")
    token = html.split('data-csrf="', 1)[1].split('"', 1)[0]
    kept = client.post("/headroom/api/keep", json={"id": "movie-101", "kept": True},
                       headers={"X-CSRF-Token": token})
    assert kept.status_code == 200
    page = client.get("/headroom/reclaim/kept").data.decode("utf-8")
    assert "antony" in page
    assert "Kept earlier" in page
    oversized = client.get("/headroom/oversized").data.decode("utf-8")
    assert 'data-id="movie-101"' not in oversized
    gone = client.post("/headroom/api/unkeep", json={"ids": ["movie-101", "movie-103"]},
                       headers={"X-CSRF-Token": token})
    assert gone.status_code == 200
    page = client.get("/headroom/reclaim/kept").data.decode("utf-8")
    assert "Nothing kept" in page
