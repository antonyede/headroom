import json
from pathlib import Path

from headroom.preview import model
from test_preview import _client, env
from test_watched import _entry, _history, _movie, _payloads


def test_reclaim_page_renders_only_the_first_rows(env):
    client = _client(env)
    body = client.get("/headroom/reclaim").data.decode("utf-8")
    ranked_rows = body.count('class="item"') + body.count('class="item season-item"')
    # First paint is the ranked page plus the kept and unranked show folds.
    assert ranked_rows <= 32
    assert body.count('class="item season-item"') <= 20
    assert 'id="entries-data"' in body
    assert "Free up" in body
    assert ">Free<" not in body
    assert "File details" not in body.split("data-file-dialog", 1)[0] or "data-file-sheet" in body
    page = client.get("/headroom/api/reclaim/entries").get_json()
    assert len(page["entries"]) >= body.count('class="item"')
    assert len(client.get("/headroom/reclaim").data) < 300 * 1024


def test_overview_drops_make_room_and_uses_compact_sizes(env):
    client = _client(env)
    body = client.get("/headroom/").data.decode("utf-8")
    side = body.split('class="overview-side"', 1)[1]
    assert "Make room" not in side
    assert "next-target" not in side
    assert "Save about" not in side
    assert "Save " not in side.split("Also worth a look", 1)[1]
    assert "Older format (H.264)" not in side
    assert "Unusually large versions" not in side
    assert " total" not in side.split("Also worth a look", 1)[1]


def test_settings_store_key_users(env):
    client = _client(env)
    page = client.get("/headroom/settings")
    assert page.status_code == 200
    assert b"Key users" in page.data
    assert b"Nora" in page.data
    token = client.get("/headroom/settings").data.decode("utf-8")
    csrf = token.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    saved = client.post("/headroom/settings", data={"csrf": csrf, "key_user": "Nora"})
    assert saved.status_code == 200
    assert b"Saved." in saved.data
    cfg, store, _mon, _conf = env
    assert store.setting("key_users") == ["Nora"]


def test_key_user_lowers_deletability_and_recent_watch_is_protected():
    entries = model.build_library()["entries"]
    ranked = next(
        entry for entry in entries
        if entry["status"] == "ranked" and entry.get("watchers")
        and all((watcher.get("last_watched_ts") or 0) < model.NOW - 90 * model.DAY
                for watcher in entry["watchers"])
    )
    name = ranked["watchers"][0]["name"]
    before = ranked["index"]
    model.apply_key_users(entries, [name])
    updated = next(entry for entry in entries if entry["id"] == ranked["id"])
    assert updated["status"] == "ranked"
    if updated["kind"] == "show":
        assert updated["index"] == int(round(before * 0.5))
    else:
        assert updated["index"] == model.reclaim_index(
            updated["reclaim_bytes"], updated["months_idle"], updated["favourite"], True)
    assert updated["index"] < before or updated["favourite"]
    assert any("key user" in note for note in updated["notes"])
    tip = model.status_tip(updated)
    assert "key user" in tip

    entries = model.build_library()["entries"]
    recent = next(
        entry for entry in entries
        if entry["status"] == "ranked" and any(
            (watcher.get("last_watched_ts") or 0) >= model.NOW - 90 * model.DAY
            for watcher in entry.get("watchers") or [])
    )
    recent_name = next(
        watcher["name"] for watcher in recent["watchers"]
        if (watcher.get("last_watched_ts") or 0) >= model.NOW - 90 * model.DAY
    )
    model.apply_key_users(entries, [recent_name])
    protected = next(entry for entry in entries if entry["id"] == recent["id"])
    assert protected["status"] == "new"
    assert protected["index"] is None
    assert any("last 90 days" in note for note in protected["notes"])


def test_old_plex_plays_are_not_favourites_and_name_the_viewer():
    payloads = _payloads()
    movie = _movie(payloads, 103)
    movie["_plex_key"] = "86007"
    title = movie["title"]
    _history(payloads)[:] = [
        row for row in _history(payloads)
        if (row.get("title") or "") != title
    ]
    old = 1560000000  # June 2019, before the fixture history and older than three years.
    payloads["plex_watch.json"] = {
        "aliases": {},
        "guids": {},
        "items": {
            "86007": {
                "view_count": 2,
                "view_rows": 0,
                "last_viewed_at": old,
                "partial": False,
                "accounts": [{"name": "Nora", "view_count": 2, "last_viewed_at": old}],
            }
        },
        "seasons": {},
    }
    model.use_runtime(payloads, model.NOW)
    try:
        entry = _entry("movie-103")
        assert entry["never"] is False
        assert entry["last_watched_ts"] == old
        assert entry["favourite"] is False
        assert entry["watchers"]
        assert entry["watchers"][0]["name"] == "Nora"
        assert entry["watchers"][0]["before_history"] is True
        assert entry["watchers"][0]["history"][0]["label"] == "Played 2 times"
        assert "before detailed history began" in entry["watchers"][0]["history_note"]
    finally:
        model.clear_runtime()

    payloads = _payloads()
    movie = _movie(payloads, 103)
    movie["_plex_key"] = "86007"
    title = movie["title"]
    _history(payloads)[:] = [
        row for row in _history(payloads)
        if (row.get("title") or "") != title
    ]
    payloads["plex_watch.json"] = {
        "aliases": {},
        "guids": {},
        "items": {
            "86007": {"view_count": 2, "view_rows": 0, "last_viewed_at": old, "partial": False}
        },
        "seasons": {},
    }
    model.use_runtime(payloads, model.NOW)
    try:
        entry = _entry("movie-103")
        assert entry["favourite"] is False
        assert entry["watchers"][0]["name"] == "Unknown user"
        assert entry["watchers"][0]["progress"] == "Played 2 times"
    finally:
        model.clear_runtime()


def test_incomplete_files_under_10_mb_are_left_out(tmp_path):
    from headroom import library

    class Cfg:
        scan_path = str(tmp_path)

    small = tmp_path / "tiny.mkv.part"
    big = tmp_path / "big.mkv.part"
    small.write_bytes(b"x" * 100)
    big.write_bytes(b"x" * (10 * 1024 * 1024))
    found = library._incomplete_files(Cfg(), [])
    names = [row["name"] for row in found]
    assert "big.mkv.part" in names
    assert "tiny.mkv.part" not in names


def test_look_pages_offer_select_all(env):
    client = _client(env)
    incomplete = client.get("/headroom/look/incomplete", follow_redirects=True).data.decode("utf-8")
    h264 = client.get("/headroom/look/h264", follow_redirects=True).data.decode("utf-8")
    assert "Select all" in incomplete
    assert "Select all" in h264
    assert "data-file-sheet" in incomplete
    assert "Open in…" not in h264
