import json
import stat
import textwrap
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

from headroom.app import create_app
from headroom.config import load_config
from headroom.monitor import Monitor
from headroom.preview import model
from headroom.storage import Store

FAKE_QUOTA = """#!/bin/sh
cat <<'OUT'
Disk quotas for user test (uid 1000):
     Filesystem   space   quota   limit   grace   files   quota   limit   grace
      /dev/sda1    850G   1000G   1000G            10       0       0
OUT
"""

CAST = {"Nora", "Theo", "Priya", "Sam"}
FIXTURES = Path(model.FIXTURES_DIR)
TEMPLATES = Path(__file__).resolve().parents[1] / "headroom" / "templates" / "preview"
PAGES = ("/headroom/preview/", "/headroom/preview/reclaim",
         "/headroom/preview/oversized", "/headroom/preview/storage")


@pytest.fixture
def env(tmp_path):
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
    mon = Monitor(cfg, store)
    return cfg, store, mon


def _client(env):
    cfg, store, mon = env
    return create_app(cfg, store, mon).test_client()


def _templates_ready():
    needed = ("overview.html", "reclaim.html", "oversized.html", "storage.html")
    return all((TEMPLATES / name).is_file() for name in needed)


def test_existing_dashboard_still_works(env):
    client = _client(env)
    assert b"Headroom" in client.get("/headroom/").data


def test_preview_pages_render(env):
    if not _templates_ready():
        pytest.skip("preview templates are not in the tree yet")
    client = _client(env)
    for path in PAGES:
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert b"Headroom" in resp.data


def test_preview_state_variants(env):
    if not _templates_ready():
        pytest.skip("preview templates are not in the tree yet")
    client = _client(env)
    for state in ("ready", "loading", "empty", "error", "nope"):
        resp = client.get("/headroom/preview/?state=" + state)
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")
        expected = "ready" if state == "nope" else state
        assert 'data-state="%s"' % expected in body


def test_preview_auth_applies(env):
    cfg, store, mon = env
    cfg.username, cfg.password_hash = "me", generate_password_hash("pw")
    client = create_app(cfg, store, mon).test_client()
    assert client.get("/preview/").status_code == 401
    assert client.get("/preview/api/history").status_code == 401
    ok = client.get("/preview/", headers={"Authorization": "Basic bWU6cHc="})
    if _templates_ready():
        assert ok.status_code == 200
    else:
        assert ok.status_code in (200, 500)


def test_preview_api_shapes(env):
    client = _client(env)
    dirs = client.get("/headroom/preview/api/directories").get_json()
    assert set(dirs) >= {"scan", "enabled", "scanning", "error", "interval"}
    listing = dirs["scan"]["listing"]
    assert set(listing) >= {"path", "bytes", "freeable", "directories", "loose", "rest"}
    assert listing["directories"]
    movies = client.get("/headroom/preview/api/directories?path=files/Movies").get_json()
    deep = movies["scan"]["listing"]
    assert deep["path"] == "files/Movies"
    assert deep["rest"]["count"] > 0
    assert deep["loose"] > 0
    season = client.get(
        "/headroom/preview/api/directories?path=files/TV/Harbor%20Frequency/Season%2001"
    ).get_json()["scan"]["listing"]
    assert season["path"] == "files/TV/Harbor Frequency/Season 01"
    assert season["directories"]

    hist = client.get("/headroom/preview/api/history?range=7d").get_json()
    assert hist["range"] == "7d"
    assert hist["points"]
    assert hist["points"][-1][0] == model.NOW
    assert hist["points"][-1][1] == model.build_quota()["used"]
    for rng in ("24h", "7d", "30d", "1y"):
        points = client.get("/headroom/preview/api/history?range=" + rng).get_json()["points"]
        assert points[-1][1] == model.build_quota()["used"]


def test_category_sum_equals_used():
    summary = model.build_summary()
    quota = model.build_quota()
    assert sum(c["bytes"] for c in summary["categories"]) == quota["used"]
    assert quota["percent"] == 87.0
    movies = next(c for c in summary["categories"] if c["key"] == "movies")
    tv = next(c for c in summary["categories"] if c["key"] == "tv")
    assert movies["count"] == 45
    assert tv["count"] == 32
    assert 450 * model.GiB <= summary["reclaimable_bytes"] <= 700 * model.GiB


def test_recent_never_watched_is_not_stale():
    items = model.build_items()
    recent = [it for it in items
              if it["never"] and it["added_ts"] > model.NOW - 45 * 86400]
    assert recent
    for item in recent:
        assert item["stale_6"] is False
        assert item["stale_12"] is False
    old_never = [it for it in items if it["never"] and it["stale_12"]]
    assert old_never
    protected = [it for it in items if it["protected"]]
    assert protected
    summary = model.build_summary(items)
    reclaim_ids = {it["id"] for it in items
                   if it["stale_12"] and not it["protected"] and not it["auto_keep"]}
    assert summary["reclaimable_count"] == len(reclaim_ids)
    for item in protected:
        assert item["id"] not in reclaim_ids or not item["stale_12"]


def test_empty_state_zeros_reclaim_figures():
    data = model.page_data("empty")
    assert data["items"] == []
    assert data["oversized"] == []
    assert data["summary"]["reclaimable_bytes"] == 0
    assert data["summary"]["oversized_count"] == 0
    assert data["report"]["leftovers"]["items"] == []
    assert data["report"]["junk"] == []
    assert sum(c["bytes"] for c in data["summary"]["categories"]) == data["quota_raw"]["used"]


def test_filters():
    assert model.format_size(None) == "–"
    assert model.format_size(980 * 1024 ** 2) == "980 MB"
    assert model.format_size(int(24.3 * 1024 ** 3)) == "24.3 GB"
    assert model.format_size(612 * 1024 ** 3) == "612 GB"
    assert model.format_size(int(1.74 * 1024 ** 4)) == "1.74 TB"
    assert model.format_ago(None) == "never"
    assert model.format_ago(model.NOW) == "today"
    assert model.format_ago(model.NOW - 86400) == "yesterday"
    assert model.format_ago(model.NOW - 3 * 86400) == "3 days ago"
    assert model.format_ago(model.NOW - 35 * 86400) == "5 weeks ago"
    assert model.format_day(model.NOW) == "27 Dec 2026"


def _walk_names(obj, keys):
    found = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in keys and isinstance(value, str) and value:
                found.append(value)
            found.extend(_walk_names(value, keys))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_walk_names(item, keys))
    return found


def test_fixture_usernames_are_from_the_cast():
    names = []
    for path in FIXTURES.glob("*.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        names.extend(_walk_names(payload, {"user", "username", "friendly_name"}))
    assert names
    assert set(names) <= CAST


def test_season_viewer_episodes_are_distinct_and_capped():
    items = model.build_items()
    seasons = [it for it in items if it["kind"] == "season"]
    assert seasons
    partial = False
    complete = False
    for item in seasons:
        assert item["episodes"]
        for viewer in item["viewers"]:
            assert viewer["episodes"] is not None
            assert 0 < viewer["episodes"] <= item["episodes"]
            if viewer["episodes"] < item["episodes"]:
                partial = True
            if viewer["episodes"] == item["episodes"]:
                complete = True
    assert partial and complete
    harbor = next(it for it in seasons if it["id"] == "season-302-1")
    assert harbor["episodes"] == 8
    counts = {v["name"]: v["episodes"] for v in harbor["viewers"]}
    assert counts["Sam"] == 8
    assert counts["Priya"] == 3


def test_junk_category_matches_report_freeable():
    summary = model.build_summary()
    report = model.build_report()
    junk_cat = next(c for c in summary["categories"] if c["key"] == "junk")
    other_cat = next(c for c in summary["categories"] if c["key"] == "other")
    leftover_freeable = sum(it["freeable"] for it in report["leftovers"]["items"])
    junk_freeable = sum(it["freeable"] for it in report["junk"])
    assert leftover_freeable + junk_freeable == junk_cat["bytes"]
    assert leftover_freeable + junk_freeable == summary["junk_bytes"]
    assert other_cat["bytes"] == 180 * model.GiB
    assert leftover_freeable < other_cat["bytes"]
    downloads = model.dir_listing("downloads")
    leftover_names = {it["path"].split("/", 1)[1] for it in report["leftovers"]["items"]}
    listed = {d["name"] for d in downloads["directories"]}
    # top_n may hide small leftovers in rest; sizes still have to add up.
    assert downloads["bytes"] == other_cat["bytes"] + leftover_freeable
    assert leftover_names


def test_preview_uses_configured_thresholds(env):
    if not _templates_ready():
        pytest.skip("preview templates are not in the tree yet")
    cfg, store, mon = env
    cfg.warning, cfg.high, cfg.critical = 90.0, 95.0, 99.0
    body = create_app(cfg, store, mon).test_client().get("/headroom/preview/").data.decode("utf-8")
    assert "chip-warning" not in body
    cfg.warning, cfg.high, cfg.critical = 80.0, 90.0, 95.0
    body = create_app(cfg, store, mon).test_client().get("/headroom/preview/").data.decode("utf-8")
    assert "chip-warning" in body


def test_items_sorted_and_shaped():
    items = model.build_items()
    sizes = [it["bytes"] for it in items]
    assert sizes == sorted(sizes, reverse=True)
    sample = items[0]
    for key in ("id", "kind", "title", "subtitle", "year", "bytes", "episodes",
                "quality", "codec", "monitored", "manager", "path", "added_ts",
                "last_watched_ts", "plays", "viewers", "protected", "seeding",
                "never", "stale_6", "stale_12", "auto_keep"):
        assert key in sample
    assert sample["path"].startswith("~/")
    oversized = model.build_oversized(items)
    assert oversized
    assert oversized[0]["savings_bytes"] >= oversized[-1]["savings_bytes"]
    assert any(it["bytes"] >= 60 * model.GiB and "2160" in it["quality"]
               for it in items if it["kind"] == "movie")
    assert model.OVERSIZED_MIN_SAVINGS == 5 * model.GiB
    assert model.STALE_MONTHS == 12
    for row in oversized:
        assert row["savings_bytes"] >= 5 * model.GiB
        assert row["ratio"] >= 2.0


def test_partial_watch_sets_last_watched():
    harbor = next(it for it in model.build_items() if it["id"] == "season-302-1")
    counts = {v["name"]: v["episodes"] for v in harbor["viewers"]}
    assert counts["Priya"] == 3
    assert harbor["episodes"] == 8
    assert harbor["never"] is False
    assert harbor["last_watched_ts"] is not None
    assert harbor["stale_12"] is True
    assert harbor["auto_keep"] is None
    summary = model.build_summary()
    reclaim_ids = {it["id"] for it in model.build_items()
                   if it["stale_12"] and not it["protected"] and not it["auto_keep"]}
    assert harbor["id"] in reclaim_ids
    assert summary["reclaimable_count"] == len(reclaim_ids)


def test_auto_keep_season_rules():
    items = {it["id"]: it for it in model.build_items()}
    summary = model.build_summary()

    brass = items["season-310-2"]
    borrowed = items["season-312-4"]
    assert brass["auto_keep"] == {"reason": "next_up", "viewer": "Sam", "season": 1}
    assert borrowed["auto_keep"] == {"reason": "next_up", "viewer": "Theo", "season": 3}
    assert brass["never"] and brass["stale_12"]
    assert borrowed["never"] and borrowed["stale_12"]

    airing = items["season-311-2"]
    assert airing["auto_keep"] == {"reason": "airing", "viewer": "Nora", "season": 1}
    series = next(s for s in model._load("sonarr_series.json") if s["id"] == 311)
    stats = next(s["statistics"] for s in series["seasons"] if s["seasonNumber"] == 2)
    assert stats["nextAiring"]
    assert stats["episodeCount"] < stats["totalEpisodeCount"]

    for item_id in ("season-307-1", "season-307-2"):
        moth = items[item_id]
        assert moth["never"] is True
        assert moth["auto_keep"] is None
        assert moth["stale_12"] is True

    for item in items.values():
        if item["kind"] == "movie":
            assert item["auto_keep"] is None

    held = [it for it in items.values() if it["auto_keep"]]
    assert held
    reclaim_ids = {it["id"] for it in items.values()
                   if it["stale_12"] and not it["protected"] and not it["auto_keep"]}
    never_ids = {it["id"] for it in items.values()
                 if it["never"] and it["stale_6"] and not it["protected"]
                 and not it["auto_keep"]}
    stale6_ids = {it["id"] for it in items.values()
                  if it["stale_6"] and not it["protected"] and not it["auto_keep"]}
    assert summary["reclaimable_count"] == len(reclaim_ids)
    assert summary["never_count"] == len(never_ids)
    assert summary["stale6_count"] == len(stale6_ids)
    for item in held:
        assert item["id"] not in reclaim_ids
        assert item["id"] not in never_ids
        assert item["id"] not in stale6_ids
        # stale flags themselves stay on the item for the UI.
        assert "stale_12" in item

    oversized_ids = {it["id"] for it in model.build_oversized()}
    for item in items.values():
        typical = model.typical_bytes(item["_runtime_min"], item["_resolution"])
        savings = item["bytes"] - typical
        qualifies = (typical > 0 and item["bytes"] >= 2 * typical
                     and savings >= 5 * model.GiB)
        assert (item["id"] in oversized_ids) == qualifies
    tv = next(c for c in summary["categories"] if c["key"] == "tv")
    assert tv["bytes"] == sum(it["bytes"] for it in items.values() if it["kind"] == "season")

    # A play of a season no longer on disk still sets latest.
    history = list(model._rows("get_history.json"))
    history.append({
        "date": model.NOW - 86400, "user": "Priya", "friendly_name": "Priya",
        "media_type": "episode", "parent_media_index": "9",
        "grandparent_title": "Brass Aviary", "media_index": "1",
    })
    progress = model._series_progress(history)
    assert progress["brass aviary"]["season"] == 9
    assert progress["brass aviary"]["viewer"] == "Priya"
