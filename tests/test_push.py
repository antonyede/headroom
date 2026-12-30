import os
import stat
import time

from headroom import alerts, push
from headroom.app import create_app
from headroom.quota import QuotaReading
from headroom.storage import Store
from test_backend import live_env, _auth_client, _csrf
from test_preview import _client, env


GIB = 1024 ** 3


def _reading(percent, total=1000 * GIB):
    used = int(total * percent / 100.0)
    return QuotaReading("disk", used, total)


def _subscribe(store, endpoint="https://push.example/device"):
    store.save_push_subscription(endpoint, "p256dh", "auth", "iPhone")
    return endpoint


def _sender(bucket, status=201):
    def send(_data_dir, _subscription, payload):
        bucket.append(payload)
        return status
    return send


def test_space_threshold_hysteresis_notifies_once_each_way(env):
    cfg, store, _mon, _conf = env
    _subscribe(store)
    sent = []
    sender = _sender(sent)
    now = 1_700_000_000

    assert alerts.evaluate_space(cfg, store, _reading(70), sender=sender, now=now) == []
    crossed = alerts.evaluate_space(cfg, store, _reading(81), sender=sender, now=now + 10)
    assert len(crossed) == 1
    assert crossed[0]["title"] == "Seedbox is getting full"
    assert "free" in crossed[0]["body"]
    assert crossed[0]["url"].endswith("/reclaim")

    assert alerts.evaluate_space(cfg, store, _reading(79), sender=sender, now=now + 20) == []
    recovered = alerts.evaluate_space(cfg, store, _reading(77), sender=sender, now=now + 30)
    assert len(recovered) == 1
    assert recovered[0]["title"] == "Seedbox has more room"
    assert len(sent) == 2


def test_space_alert_is_not_repeated_after_restart(env):
    cfg, store, _mon, _conf = env
    _subscribe(store)
    sent = []
    now = 1_700_000_000
    alerts.evaluate_space(cfg, store, _reading(81), sender=_sender(sent), now=now)
    assert len(sent) == 1

    restarted = Store(store.path)
    again = []
    alerts.evaluate_space(cfg, restarted, _reading(82), sender=_sender(again), now=now + 60)
    assert again == []


def test_space_rate_limit_skips_a_second_crossing_within_six_hours(env):
    cfg, store, _mon, _conf = env
    _subscribe(store)
    sent = []
    sender = _sender(sent)
    now = 1_700_000_000
    alerts.evaluate_space(cfg, store, _reading(81), sender=sender, now=now)
    alerts.evaluate_space(cfg, store, _reading(70), sender=sender, now=now + 30)
    alerts.evaluate_space(cfg, store, _reading(81), sender=sender, now=now + 60)
    assert [item["title"] for item in sent] == [
        "Seedbox is getting full",
        "Seedbox has more room",
    ]
    later = []
    alerts.evaluate_space(cfg, store, _reading(70), sender=_sender(later), now=now + 90)
    alerts.evaluate_space(
        cfg, store, _reading(81), sender=_sender(later), now=now + alerts.RATE_SECONDS + 120)
    assert [item["title"] for item in later] == ["Seedbox is getting full"]


def test_subscription_is_dropped_on_410(env):
    cfg, store, _mon, _conf = env
    endpoint = _subscribe(store)
    sent = []

    def gone(_data_dir, subscription, payload):
        sent.append(subscription["endpoint"])
        return 410

    alerts.evaluate_space(cfg, store, _reading(81), sender=gone, now=1_700_000_000)
    assert sent == [endpoint]
    assert store.list_push_subscriptions() == []


def test_push_test_endpoint_sends_with_a_mock(env, monkeypatch):
    cfg, store, mon, _conf = env
    client = create_app(cfg, store, mon).test_client()
    csrf = _csrf_from(client)
    _subscribe(store)
    seen = []

    def fake_deliver(_cfg, _store, payload, sender=None):
        seen.append(payload)
        return 1

    monkeypatch.setattr(push, "deliver", fake_deliver)
    denied = client.post("/headroom/api/push/test", json={"csrf": "nope"})
    assert denied.status_code == 400
    resp = client.post(
        "/headroom/api/push/test",
        json={"csrf": csrf},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True
    assert seen and seen[0]["title"] == "Headroom notifications are on"
    assert seen[0]["url"].startswith("/headroom/")


def test_settings_notifications_section_renders(env):
    client = _client(env)
    body = client.get("/headroom/settings").data.decode("utf-8")
    assert "Notifications" in body
    assert "Enable" in body
    assert "Send test" in body
    assert "Getting full" in body
    assert "Nearly full" in body
    assert "Sync problem" in body
    assert "Stuck download" in body
    assert "Seedbox is getting full" in body
    assert "Key users" in body


def test_vapid_key_is_private_and_stable(env):
    cfg, store, mon, _conf = env
    create_app(cfg, store, mon)
    path = push.vapid_path(cfg.data_dir)
    assert path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    first = push.public_key(cfg.data_dir)
    push._CACHE.clear()
    assert push.public_key(cfg.data_dir) == first
    page = _client(env).get("/headroom/api/push").get_json()
    assert page["public_key"] == first
    assert "private" not in str(page).lower()


def test_live_alerts_do_not_read_fixture_downloads(live_env):
    cfg, store, _mon, _fake, _conf = live_env
    names = [item["name"] for item in alerts.live_incomplete(cfg, store)]
    assert names == []
    store.save_library_state(payloads={"look.json": {"incomplete": [{
        "name": "Live.Download.mkv.part",
        "path": "/data/Live.Download.mkv.part",
        "bytes": 2 * GIB,
    }], "music": {"artists": []}}})
    names = [item["name"] for item in alerts.live_incomplete(cfg, store)]
    assert names == ["Live.Download.mkv.part"]
    fixture = _client_fixture_names()
    assert "Live.Download.mkv.part" not in fixture


def test_stuck_download_alerts_once_per_file(live_env):
    cfg, store, _mon, _fake, _conf = live_env
    _subscribe(store)
    start = 1_700_000_000
    alerts.observe_incomplete(cfg, store, [{
        "name": "Star.Wars.Episode.III.mkv.part",
        "path": "/downloads/Star.Wars.Episode.III.mkv.part",
        "bytes": 3 * GIB,
    }], now=start)
    early = []
    alerts.evaluate_library(cfg, store, sender=_sender(early), now=start + 3600)
    assert early == []
    sent = []
    alerts.evaluate_library(cfg, store, sender=_sender(sent), now=start + alerts.STUCK_SECONDS + 10)
    assert len(sent) == 1
    assert sent[0]["title"] == "A download looks stuck"
    again = []
    alerts.evaluate_library(cfg, store, sender=_sender(again), now=start + alerts.STUCK_SECONDS + 20)
    assert again == []


def test_sync_problem_waits_six_hours_and_recovers(live_env):
    cfg, store, _mon, _fake, _conf = live_env
    _subscribe(store)
    now = int(time.time())
    store.save_library_state(synced_at=now - 7 * 3600, error="Tautulli did not respond")
    sent = []
    alerts.evaluate_library(cfg, store, sender=_sender(sent), now=now)
    assert len(sent) == 1
    assert sent[0]["title"] == "Headroom couldn't refresh"
    store.save_library_state(synced_at=now, error=None)
    recovered = []
    alerts.evaluate_library(cfg, store, sender=_sender(recovered), now=now + 30)
    assert len(recovered) == 1
    assert recovered[0]["title"] == "Headroom can refresh again"


def test_service_worker_handles_push_without_caching_pages(env):
    body = _client(env).get("/headroom/sw.js").data.decode("utf-8")
    assert 'addEventListener("push"' in body
    assert 'addEventListener("notificationclick"' in body
    assert "showNotification" in body
    page_branch = body.split("if (page)", 1)[1].split("if (!isShell", 1)[0]
    assert "cache.put" not in page_branch
    assert "caches.match" not in page_branch


def _csrf_from(client):
    body = client.get("/headroom/settings").data.decode("utf-8")
    marker = 'data-csrf="'
    start = body.index(marker) + len(marker)
    return body[start:body.index('"', start)]


def _client_fixture_names():
    from headroom.preview import model
    look = model.build_look([])
    return [item.get("name") for item in (look.get("incomplete") or {}).get("items") or []]
