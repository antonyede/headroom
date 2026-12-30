import textwrap
import stat

from headroom.app import create_app
from headroom.config import load_config
from headroom.monitor import Monitor
from headroom.preview import model
from headroom.storage import Store
from test_preview import FAKE_QUOTA


def _client(tmp_path):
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
    return create_app(cfg, store, Monitor(cfg, store)).test_client()


def test_watch_progress_uses_percent_and_watched_status():
    stopped = {"percent_complete": 21, "watched_status": 0, "play_duration": 569}
    finished = {"percent_complete": 98, "watched_status": 1, "play_duration": 11101, "paused_counter": 8653}
    unknown = {"play_duration": 569}
    assert model.progress_label(model._complete(stopped), model._percent(stopped)) == "Stopped at 21%"
    assert model._complete(finished)
    assert model.progress_label(True, 98) == "Watched"
    assert model._percent_value(unknown) is None
    assert model.progress_label(False, None, False) == "Started"
    offset = {"view_offset": 210, "duration": 1000}
    assert model._percent(offset) == 21


def test_missing_year_is_not_shown(tmp_path):
    client = _client(tmp_path)
    body = client.get("/headroom/reclaim").data.decode("utf-8")
    assert 'item-subtitle">0<' not in body
    assert "Replace with smaller (soon)" not in client.get("/headroom/oversized").data.decode("utf-8")


def test_replace_search_filters_and_recommends(tmp_path):
    client = _client(tmp_path)
    page = client.get("/headroom/oversized").data.decode("utf-8")
    assert "data-replace" in page
    assert "Swap for a smaller version" in page
    found = client.get("/headroom/api/replace/search?id=movie-101").get_json()
    assert found["releases"]
    assert found["releases"][0]["recommended"] is True
    assert all(row["saved_bytes"] > 0 for row in found["releases"])
    efficient = client.get("/headroom/api/replace/search?id=movie-101&efficient=1").get_json()
    assert efficient["releases"]
    assert all(row["codec"] in ("HEVC", "AV1") for row in efficient["releases"])
    denied = client.post("/headroom/api/replace/grab", json={
        "id": "movie-101", "guid": "fix-hevc", "indexer_id": 1,
    })
    assert denied.status_code == 403
    h264 = client.get("/headroom/look/h264", follow_redirects=True).data.decode("utf-8")
    assert "Swap H.264 for smaller HEVC" in h264
    assert "does not transcode" in h264
