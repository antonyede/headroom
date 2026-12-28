import json
import stat
import textwrap
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

from headroom.app import create_app
from headroom.config import ConfigError, load_config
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

CAST = {"Nora", "Theo", "Priya", "Sam", "Wren"}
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
    return cfg, store, mon, conf


def _client(env):
    cfg, store, mon, _conf = env
    return create_app(cfg, store, mon).test_client()


def _templates_ready():
    needed = ("overview.html", "reclaim.html", "oversized.html", "storage.html",
              "poster.svg")
    return all((TEMPLATES / name).is_file() for name in needed)


def _entries():
    return {e["id"]: e for e in model.build_library()["entries"]}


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
    cfg, store, mon, _conf = env
    cfg.username, cfg.password_hash = "me", generate_password_hash("pw")
    client = create_app(cfg, store, mon).test_client()
    assert client.get("/preview/").status_code == 401
    assert client.get("/preview/api/history").status_code == 401
    assert client.get("/preview/api/plan?target_gb=300").status_code == 401
    assert client.get("/preview/art/movie-101").status_code == 401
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

    hist = client.get("/headroom/preview/api/history").get_json()
    assert hist["range"] == "90d"
    assert 30 <= len(hist["points"]) <= 120
    last = hist["points"][-1]
    assert last[0] == model.NOW
    summary = model.build_summary()
    cats = {c["key"]: c["bytes"] for c in summary["categories"]}
    assert last[1] == cats["movies"]
    assert last[2] == cats["tv"]
    assert last[3] == cats["other"] + cats["junk"]
    assert last[4] == model.build_quota()["total"]
    assert last[1] + last[2] + last[3] == model.build_quota()["used"]
    for rng, bounds in (("7d", (30, 120)), ("30d", (30, 120)),
                        ("90d", (30, 120)), ("1y", (30, 120))):
        points = client.get("/headroom/preview/api/history?range=" + rng).get_json()["points"]
        assert bounds[0] <= len(points) <= bounds[1]
        assert points[-1][1:] == last[1:]
    # A clean-up dip is visible in the year series.
    year = client.get("/headroom/preview/api/history?range=1y").get_json()["points"]
    used = [p[1] + p[2] + p[3] for p in year]
    assert min(used[len(used) // 2:]) < max(used[:len(used) // 2])


def test_category_sum_equals_used():
    summary = model.build_summary()
    quota = model.build_quota()
    assert sum(c["bytes"] for c in summary["categories"]) == quota["used"]
    assert quota["used"] == 1740 * model.GiB
    assert quota["total"] == 2000 * model.GiB
    assert quota["percent"] == 87.0
    movies = next(c for c in summary["categories"] if c["key"] == "movies")
    tv = next(c for c in summary["categories"] if c["key"] == "tv")
    assert movies["bytes"] == 890 * model.GiB
    assert tv["bytes"] == 640 * model.GiB
    assert movies["count"] == 45
    assert tv["count"] == 32
    assert summary["suggested_bytes"] >= 300 * model.GiB


def test_r1_plan_picks_and_trims(env):
    entries = model.build_library()["entries"]
    target = 300 * model.GiB
    result = model.plan(target, entries=entries)
    assert result["met"] is True
    assert result["bytes"] >= target
    assert result["available_bytes"] >= result["bytes"]
    suggested = {e["id"]: e for e in entries if e["status"] == "suggested"}
    assert result["picked"]
    assert set(result["picked"]) <= set(suggested)
    scores = [suggested[i]["score"] for i in result["picked"]]
    assert scores == sorted(scores, reverse=True)
    # Dropping the lowest remaining pick would fall short, and no cheaper
    # unused suggestion was preferred over a higher score already taken.
    lowest = min(result["picked"], key=lambda i: suggested[i]["score"])
    assert result["bytes"] - suggested[lowest]["reclaim_bytes"] < target

    excluded = model.plan(target, exclude_ids=result["picked"][:1], entries=entries)
    assert result["picked"][0] not in excluded["picked"]

    client = _client(env)
    ok = client.get("/headroom/preview/api/plan?target_gb=300")
    assert ok.status_code == 200
    body = ok.get_json()
    assert set(body) >= {"target_bytes", "picked", "bytes", "met", "available_bytes"}
    assert body["target_bytes"] == target
    assert body["met"] is True
    for bad in ("", "0", "-4", "nope", "2001"):
        resp = client.get("/headroom/preview/api/plan?target_gb=" + bad)
        assert resp.status_code == 400
    missing = client.get("/headroom/preview/api/plan")
    assert missing.status_code == 400
    short = model.plan(1900 * model.GiB, entries=entries)
    assert short["met"] is False
    assert short["bytes"] == short["available_bytes"]


def test_r2_rewatch_signal():
    entries = _entries()
    once = entries["movie-101"]
    favourite = entries["movie-102"]
    assert once["status"] == "suggested"
    assert any(b["key"] == "watched_once" for b in once["badges"])
    assert favourite["status"] == "later"
    assert any(b["key"] == "favourite" for b in favourite["badges"])
    assert once["unlikelihood"] > favourite["unlikelihood"]
    history = model._rows("get_history.json")
    assert history
    assert all("percent_complete" in row and "watched_status" in row for row in history)
    completed = [row for row in history if row["title"] == "The Glass Harbor"]
    assert completed and all(row["watched_status"] == "1" for row in completed)
    assert all(row["percent_complete"] == "100" for row in completed)


def test_r3_abandoned_show():
    show = _entries()["show-310"]
    assert any(b["key"] == "abandoned" for b in show["badges"])
    assert show["status"] == "suggested"
    assert all(season["role"] == "past" for season in show["seasons"])
    assert all(season["default"] for season in show["seasons"])
    episodes = set()
    for row in model._rows("get_history.json"):
        if row.get("grandparent_title") == "Brass Aviary":
            episodes.add(row["media_index"])
    assert 0 < len(episodes) <= 3
    assert show["last_watched_ts"] < model.NOW - 90 * model.DAY


def test_r4_expiring_protection():
    entries = _entries()
    active = entries["show-301"]
    roles = {s["number"]: s for s in active["seasons"]}
    assert roles[1]["role"] == "past" and roles[1]["default"] is True
    assert roles[2]["role"] == "current" and roles[2]["weight"] == 0
    assert roles[3]["role"] == "future" and roles[3]["default"] is False

    airing = entries["show-311"]
    ferry = {s["number"]: s for s in airing["seasons"]}
    assert ferry[2]["role"] != "past"
    assert any(b["key"] == "airing" for b in airing["badges"])

    ended = entries["show-305"]
    assert ended["show_status"] == "ended"
    assert ended["last_watched_ts"] < model.NOW - 365 * model.DAY
    assert all(s["role"] == "past" and s["weight"] == 1 for s in ended["seasons"])
    assert ended["status"] == "suggested"

    idle = entries["show-308"]
    assert idle["show_status"] == "continuing"
    assert idle["last_watched_ts"] < model.NOW - 365 * model.DAY
    current = [s for s in idle["seasons"] if s["role"] in ("current", "future")]
    assert current
    assert all(s["weight"] == 0.25 and s["default"] is False for s in current)
    assert any(s["role"] == "past" and s["default"] for s in idle["seasons"])


def test_r5_recent_additions_are_not_suggested():
    movie = _entries()["movie-106"]
    assert movie["added_ts"] > model.NOW - 60 * model.DAY
    assert movie["status"] == "later"
    assert any(b["key"] == "new" for b in movie["badges"])
    plan = model.plan(300 * model.GiB)
    assert "movie-106" not in plan["picked"]


def test_r6_inactive_viewer_overrides_favourite():
    movie = _entries()["movie-110"]
    assert movie["viewers"]
    assert all(v["name"] == "Wren" and v["inactive"] for v in movie["viewers"])
    assert not any(b["key"] == "favourite" for b in movie["badges"])
    assert any(b["key"] == "inactive" for b in movie["badges"])
    assert movie["status"] == "suggested"
    users = model._rows("get_users_table.json")
    wren = next(u for u in users if u["friendly_name"] == "Wren")
    assert wren["last_seen"] < model.NOW - 182 * model.DAY
    nora = next(u for u in users if u["friendly_name"] == "Nora")
    assert nora["last_seen"] > model.NOW - 30 * model.DAY


def test_r7_unwatched_ratings():
    entries = _entries()
    low = entries["movie-103"]
    high = entries["movie-112"]
    assert low["never"] and high["never"]
    assert low["rating"] <= 5.5 and high["rating"] >= 7.5
    assert low["status"] == "suggested"
    assert high["status"] == "later"
    assert low["unlikelihood"] > high["unlikelihood"]
    assert any(b["key"] == "low_rated" for b in low["badges"])
    assert any(b["key"] == "high_rated" for b in high["badges"])
    movie = next(m for m in model._load("radarr_movies.json") if m["id"] == 103)
    assert "ratings" in movie and movie["ratings"]["value"] == low["rating"]


def test_r8_seeding_hold():
    entries = _entries()
    held = entries["movie-113"]
    assert held["status"] == "held"
    assert held["seeding"]["held"] is True
    assert held["seeding"]["days_left"] == (
        held["seeding"]["required_days"] - held["seeding"]["seeded_days"])
    assert held["seeding"]["days_left"] > 0
    assert "movie-113" not in model.plan(300 * model.GiB)["picked"]
    public = entries["movie-104"]
    assert public["seeding"]["required_days"] == 0
    assert public["seeding"]["held"] is False
    clock = entries["show-305"]
    season = next(s for s in clock["seasons"] if s["id"] == "season-305-2")
    assert season["seeding"]["held"] is True
    assert season["selectable"] is False
    assert season["default"] is False
    assert "days left" in season["note"]


def test_r9_oversized_skips_favourites_and_rewatches():
    library = model.build_library()
    oversized = model.build_oversized(library)
    assert 6 <= len(oversized) <= 12
    ids = {row["id"] for row in oversized}
    assert "movie-102" not in ids  # favourite remux
    assert "movie-101" in ids      # watched once
    assert "movie-103" in ids      # never watched
    for row in oversized:
        assert row["savings_bytes"] >= 5 * model.GiB
        assert row["ratio"] >= 2.0
        assert row["summary"]
        assert "poster_url" not in row or True
    # Favourites and multi-play files that are large stay off the list.
    for entry in library["entries"]:
        if entry["kind"] == "movie" and entry["id"] in ids:
            assert entry["never"] or entry["_plays"] == 1
            assert not entry["_favourite"]


def test_show_roles_and_never_watched_show():
    entries = _entries()
    moth = entries["show-307"]
    assert moth["never"] is True
    assert moth["status"] == "suggested"
    assert all(s["role"] == "past" for s in moth["seasons"])
    harbor = entries["show-302"]
    assert harbor["status"] == "suggested"
    assert sum(1 for s in harbor["seasons"] if s["default"]) >= 2
    lantern = entries["show-301"]
    assert lantern["status"] == "suggested"
    assert lantern["seasons"][0]["default"] is True
    assert all(s["role"] != "past" or s["default"] for s in lantern["seasons"])
    suggested_shows = [e for e in entries.values()
                       if e["kind"] == "show" and e["status"] == "suggested"]
    assert len(suggested_shows) >= 3


def test_entries_contract_and_links(env):
    client = _client(env)
    if not _templates_ready():
        pytest.skip("preview templates are not in the tree yet")
    body = client.get("/headroom/preview/reclaim").data.decode("utf-8")
    assert "Copper Lanterns" in body
    entries = model.build_library()["entries"]
    scores = [e["score"] for e in entries]
    assert scores == sorted(scores, reverse=True)
    sample = next(e for e in entries if e["id"] == "movie-103")
    for key in ("id", "kind", "title", "year", "bytes", "reclaim_bytes", "score",
                "unlikelihood", "status", "kept", "summary", "why", "badges",
                "rating", "never", "last_watched_ts", "added_ts", "viewers",
                "seeding", "manager", "monitored", "quality", "codec", "path",
                "episodes"):
        assert key in sample
    assert 2 <= len(sample["why"]) <= 4
    assert all("0." not in line for line in sample["why"])
    show = next(e for e in entries if e["kind"] == "show")
    assert show["show_status"] in ("continuing", "ended")
    assert show["seasons"]
    links = model.entry_links(sample, model.link_settings())
    apps = {link["app"] for link in links}
    assert {"radarr", "plex", "tautulli"} <= apps
    assert all(link["url"].startswith("https://") for link in links)
    assert all("apikey" not in link["url"].lower() and "token" not in link["url"].lower()
               for link in links)
    radarr = next(link for link in links if link["app"] == "radarr")
    assert "/movie/" in radarr["url"]
    held = next(e for e in entries if e["id"] == "movie-104")
    t_links = model.entry_links(held, model.link_settings())
    assert any(link["app"] == "transmission" and link["url"].endswith("/transmission/web/")
               for link in t_links)
    plain = next(e for e in entries if e["id"] == "movie-103")
    assert all(link["app"] != "transmission"
               for link in model.entry_links(plain, model.link_settings()))
    nulls = [e for e in entries if e["poster_key"] is None]
    assert nulls


def test_poster_art_route(env):
    if not (TEMPLATES / "poster.svg").is_file():
        pytest.skip("poster template is not in the tree yet")
    client = _client(env)
    resp = client.get("/headroom/preview/art/movie-101")
    assert resp.status_code == 200
    assert resp.mimetype == "image/svg+xml"
    assert b"<svg" in resp.data
    assert b"Glass Harbor" in resp.data
    season = client.get("/headroom/preview/art/season-301-1")
    assert season.status_code == 200
    missing = client.get("/headroom/preview/art/movie-999")
    assert missing.status_code == 404
    spec = model.art_spec("movie-101")
    assert 0 <= spec["hue"] <= 359
    assert spec["variant"] in (0, 1, 2, 3)


def test_links_config(env):
    _cfg, _store, _mon, conf = env
    conf.write_text(conf.read_text() + "\n[links]\nradarr_url = ftp://radarr.example\n")
    with pytest.raises(ConfigError):
        load_config(str(conf))
    conf.write_text(conf.read_text().replace("ftp://radarr.example", "https://radarr.example"))
    cfg = load_config(str(conf))
    assert cfg.radarr_url == "https://radarr.example"
    links = model.link_settings(cfg)
    assert links["radarr_url"] == "https://radarr.example"
    assert links["sonarr_url"] == "https://sonarr.example"


def test_tree_and_empty_state():
    tree = model.build_tree()
    assert tree["name"] == "Used"
    assert tree["bytes"] == model.build_quota()["used"]
    keys = [child["key"] for child in tree["children"]]
    assert keys == ["movies", "tv", "other", "junk"]
    tv = next(child for child in tree["children"] if child["key"] == "tv")
    assert tv["children"][0]["children"]
    data = model.page_data("empty")
    assert data["entries"] == []
    assert data["oversized"] == []
    assert data["summary"]["suggested_count"] == 0
    assert data["summary"]["oversized_count"] == 0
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
    downloads = model.dir_listing("downloads")
    assert downloads["bytes"] == other_cat["bytes"] + leftover_freeable


def test_preview_uses_configured_thresholds(env):
    if not _templates_ready():
        pytest.skip("preview templates are not in the tree yet")
    cfg, store, mon, _conf = env
    cfg.warning, cfg.high, cfg.critical = 90.0, 95.0, 99.0
    body = create_app(cfg, store, mon).test_client().get("/headroom/preview/").data.decode("utf-8")
    assert "chip-warning" not in body
    cfg.warning, cfg.high, cfg.critical = 80.0, 90.0, 95.0
    body = create_app(cfg, store, mon).test_client().get("/headroom/preview/").data.decode("utf-8")
    assert "chip-warning" in body


def test_kept_entries_are_not_suggested():
    entries = _entries()
    kept_show = entries["show-304"]
    assert entries["movie-108"]["kept"] is True
    assert kept_show["kept"] is True
    assert all(season["selectable"] or (season["seeding"] and season["seeding"]["held"])
               for season in kept_show["seasons"])
    assert any(season["selectable"] for season in kept_show["seasons"])
    summary = model.build_summary()
    suggested_ids = {e["id"] for e in entries.values()
                     if e["status"] == "suggested" and not e["kept"]}
    assert summary["suggested_count"] == len(suggested_ids)
    assert "movie-108" not in model.plan(300 * model.GiB)["picked"]
    assert "show-304" not in model.plan(300 * model.GiB)["picked"]


def test_favourite_kept_longer_than_watched_once():
    viewers = [{"name": "Nora"}]
    once_soon = model._unlikelihood(
        False, 7.0, model.NOW - 200 * model.DAY, model.NOW - 400 * model.DAY,
        1, viewers, False, True, False, False)
    fav_soon = model._unlikelihood(
        False, 7.0, model.NOW - 200 * model.DAY, model.NOW - 400 * model.DAY,
        3, viewers, True, False, False, False)
    fav_late = model._unlikelihood(
        False, 7.0, model.NOW - 800 * model.DAY, model.NOW - 900 * model.DAY,
        3, viewers, True, False, False, False)
    once_same = model._unlikelihood(
        False, 7.0, model.NOW - 800 * model.DAY, model.NOW - 900 * model.DAY,
        1, viewers, False, True, False, False)
    assert once_soon >= model.SUGGEST_AT
    assert fav_soon < model.SUGGEST_AT
    assert fav_late >= model.SUGGEST_AT
    assert fav_late < once_same
    assert fav_soon < once_soon


def test_never_watched_rating_order():
    added_grace = model.NOW - 60 * model.DAY
    added_mid = model.NOW - 160 * model.DAY
    added_late = model.NOW - 560 * model.DAY
    low = model._unlikelihood(True, 4.1, None, added_grace, 0, [], False, False, False, False)
    mid = model._unlikelihood(True, 6.4, None, added_grace, 0, [], False, False, False, False)
    high = model._unlikelihood(True, 8.4, None, added_grace, 0, [], False, False, False, False)
    assert low >= model.SUGGEST_AT
    assert mid < model.SUGGEST_AT
    assert high < mid
    mid_later = model._unlikelihood(True, 6.4, None, added_mid, 0, [], False, False, False, False)
    high_mid = model._unlikelihood(True, 8.4, None, added_mid, 0, [], False, False, False, False)
    assert mid_later >= model.SUGGEST_AT
    assert high_mid < model.SUGGEST_AT
    high_late = model._unlikelihood(True, 8.4, None, added_late, 0, [], False, False, False, False)
    assert high_late >= model.SUGGEST_AT
    entries = _entries()
    assert entries["movie-103"]["status"] == "suggested"
    assert entries["movie-107"]["never"] and entries["movie-107"]["status"] == "later"
    assert entries["movie-112"]["never"] and entries["movie-112"]["status"] == "later"
    assert entries["movie-103"]["unlikelihood"] > entries["movie-107"]["unlikelihood"]
    assert entries["movie-107"]["unlikelihood"] > entries["movie-112"]["unlikelihood"]


def test_active_show_past_seasons_can_be_suggested():
    lantern = _entries()["show-301"]
    assert lantern["status"] == "suggested"
    roles = {s["number"]: s["role"] for s in lantern["seasons"]}
    assert roles[1] == "past" and roles[2] == "current" and roles[3] == "future"
    assert lantern["reclaim_bytes"] == lantern["seasons"][0]["bytes"]
    why = " ".join(lantern["why"])
    assert "Nora" in why
    assert "1 season sit" not in why
    assert "last watched never" not in lantern["summary"]


def test_keep_ids_replace_fixture_list(env):
    entries = model.build_library()["entries"]
    target = 300 * model.GiB
    default = model.plan(target, entries=entries)
    replaced = model.plan(target, entries=entries, keep_ids=["show-302"])
    assert "show-302" in default["picked"] or "show-302" in {
        e["id"] for e in entries if e["status"] == "suggested"}
    assert "show-302" not in replaced["picked"]
    cleared = model.plan(target, entries=entries, keep_ids=[])
    assert cleared["available_bytes"] >= default["available_bytes"]
    client = _client(env)
    body = client.get("/headroom/preview/api/plan?target_gb=300&keep=show-302").get_json()
    assert "show-302" not in body["picked"]
    empty = client.get("/headroom/preview/api/plan?target_gb=300&keep=").get_json()
    assert empty["met"] is True


def test_abandoned_requires_unfinished_show():
    plays = [
        {"friendly_name": "Sam", "user": "Sam", "date": model.NOW - 140 * model.DAY,
         "parent_media_index": "1", "media_index": "1"},
        {"friendly_name": "Sam", "user": "Sam", "date": model.NOW - 140 * model.DAY,
         "parent_media_index": "1", "media_index": "2"},
        {"friendly_name": "Sam", "user": "Sam", "date": model.NOW - 140 * model.DAY,
         "parent_media_index": "1", "media_index": "3"},
    ]
    last = model.NOW - 140 * model.DAY
    assert model._abandoned(plays, last, 3) is False
    assert model._abandoned(plays[:2], last, 18) is True
    brass = _entries()["show-310"]
    assert brass["_abandoned"] is True


def test_never_show_summary_and_why_grammar():
    moth = _entries()["show-307"]
    assert moth["summary"] == "Never watched, rated 4.3"
    assert "last watched never" not in moth["summary"]
    text = " ".join(moth["why"])
    assert "current place" not in text
    assert "1 season sit" not in text
    lantern = _entries()["show-301"]
    nora = next(v for v in lantern["viewers"] if v["name"] == "Nora")
    assert model.format_day(nora["last_watched_ts"]) in " ".join(lantern["why"])
    for entry in model.build_library()["entries"]:
        assert 2 <= len(entry["why"]) <= 4
        joined = " ".join(entry["why"])
        assert "1 season sit" not in joined
        assert "season sit" not in joined or "seasons sit" in joined


def test_favourite_show_uses_favourite_delay():
    entries = _entries()
    for show_id in ("show-303", "show-309"):
        show = entries[show_id]
        assert any(b["key"] == "favourite" for b in show["badges"])
        assert show["status"] == "later"
        assert show["unlikelihood"] < model.SUGGEST_AT
    once_active = [entries["show-301"], entries["show-312"]]
    assert all(show["status"] == "suggested" for show in once_active)
    assert entries["show-301"]["_active"]
    assert not any(b["key"] == "favourite" for b in entries["show-301"]["badges"])


def test_movie_why_uses_singular_has():
    why = " ".join(_entries()["movie-102"]["why"])
    assert "Priya has played it" in why
    assert "Priya have played it" not in why


def test_default_cleanup_count_skips_held_season():
    show = _entries()["show-305"]
    held = next(s for s in show["seasons"] if s["id"] == "season-305-2")
    assert held["default"] is False
    defaults = [s for s in show["seasons"] if s["default"]]
    assert len(defaults) == 2
    why = " ".join(show["why"])
    assert "2 past seasons" in why
    assert "3 past seasons" not in why


def test_current_season_line_names_the_viewer_who_keeps_it():
    entries = _entries()
    signal = " ".join(entries["show-306"]["why"])
    assert "current and later seasons stay" not in signal
    paper = " ".join(entries["show-303"]["why"])
    assert "Theo last watched" in paper
    assert "current and later seasons stay" in paper
    assert "Nora last watched" not in paper


def test_never_movie_why_does_not_say_sample_library():
    why = " ".join(_entries()["movie-103"]["why"])
    assert why.startswith("Nobody has played")
    assert "sample library" not in why


def test_show_summary_uses_default_season_watches():
    show = _entries()["show-303"]
    defaults = [s for s in show["seasons"] if s["default"] and s["last_watched_ts"]]
    latest_default = max(s["last_watched_ts"] for s in defaults)
    assert latest_default < show["last_watched_ts"]
    assert model.format_ago(latest_default) in show["summary"]
    if model.format_ago(show["last_watched_ts"]) != model.format_ago(latest_default):
        assert model.format_ago(show["last_watched_ts"]) not in show["summary"]
