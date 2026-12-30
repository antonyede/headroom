"""Tests for passkey (WebAuthn) auth, password fallback, rate limiting, device cookies, and auth gate."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import struct
import time

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from werkzeug.security import generate_password_hash

from headroom import auth as auth_mod
from headroom.app import create_app
from headroom.config import Config, load_config
from headroom.monitor import Monitor
from headroom.storage import Store


def _make_ec2_keypair():
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_nums = priv.public_key().public_numbers()
    x = pub_nums.x.to_bytes(32, "big")
    y = pub_nums.y.to_bytes(32, "big")
    # COSE_Key map for EC2 ES256 (-7) P-256 (1)
    cose_key = cbor2.dumps({
        1: 2,    # kty: EC2
        3: -7,   # alg: ES256
        -1: 1,   # crv: P-256
        -2: x,
        -3: y,
    })
    return priv, cose_key


def _build_registration_credential(
    challenge_b64u: str,
    rp_id: str,
    origin: str,
    cred_id: bytes,
    cose_key: bytes,
    uv: bool = True,
    up: bool = True,
    sign_count: int = 0,
):
    flags = 0x40  # AT (attested credential data included)
    if up:
        flags |= 0x01
    if uv:
        flags |= 0x04
    rp_id_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    aaguid = b"\x00" * 16
    attested = aaguid + struct.pack(">H", len(cred_id)) + cred_id + cose_key
    auth_data = rp_id_hash + bytes([flags]) + struct.pack(">I", sign_count) + attested
    att_obj = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
    client_data = json.dumps({
        "type": "webauthn.create",
        "challenge": challenge_b64u,
        "origin": origin,
        "crossOrigin": False,
    }).encode("utf-8")
    cred_b64u = bytes_to_base64url(cred_id)
    return {
        "id": cred_b64u,
        "rawId": cred_b64u,
        "type": "public-key",
        "response": {
            "clientDataJSON": bytes_to_base64url(client_data),
            "attestationObject": bytes_to_base64url(att_obj),
            "transports": ["internal", "hybrid"],
        },
    }


def _build_authentication_credential(
    challenge_b64u: str,
    rp_id: str,
    origin: str,
    cred_id: bytes,
    priv_key,
    uv: bool = True,
    up: bool = True,
    sign_count: int = 1,
):
    flags = 0
    if up:
        flags |= 0x01
    if uv:
        flags |= 0x04
    rp_id_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    auth_data = rp_id_hash + bytes([flags]) + struct.pack(">I", sign_count)
    client_data = json.dumps({
        "type": "webauthn.get",
        "challenge": challenge_b64u,
        "origin": origin,
        "crossOrigin": False,
    }).encode("utf-8")
    client_data_hash = hashlib.sha256(client_data).digest()
    signature = priv_key.sign(auth_data + client_data_hash, ec.ECDSA(hashes.SHA256()))
    cred_b64u = bytes_to_base64url(cred_id)
    return {
        "id": cred_b64u,
        "rawId": cred_b64u,
        "type": "public-key",
        "response": {
            "clientDataJSON": bytes_to_base64url(client_data),
            "authenticatorData": bytes_to_base64url(auth_data),
            "signature": bytes_to_base64url(signature),
            "userHandle": None,
        },
    }


@pytest.fixture
def auth_env(tmp_path):
    cfg = Config(
        data_dir=str(tmp_path / "data"),
        base_url="/headroom",
        scan_enabled=False,
        library_source="fixture",
        username="antony",
        password_hash=generate_password_hash("s3cret-pass"),
    )
    store = Store(cfg.db_path)
    mon = Monitor(cfg, store)
    app = create_app(cfg, store, mon)
    return app, cfg, store, mon


PROXY_HEADERS = {
    "X-Forwarded-Host": "ballsoc.lw901.usbx.me",
    "X-Forwarded-Proto": "https",
    "X-Forwarded-For": "203.0.113.10",
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148",
}


def _password_login(client, username="antony", password="s3cret-pass", next_url=None, headers=None):
    payload = {"username": username, "password": password}
    if next_url is not None:
        payload["next"] = next_url
    return client.post(
        "/headroom/api/auth/login",
        json=payload,
        headers=headers if headers is not None else PROXY_HEADERS,
    )


def test_passkey_registration_and_authentication_ceremony(auth_env):
    app, cfg, store, _mon = auth_env
    client = app.test_client()

    # 1. Sign in with password first
    login_resp = _password_login(client)
    assert login_resp.status_code == 200
    login_data = login_resp.get_json()
    assert login_data["ok"] is True
    assert login_data["offer_passkey"] is True
    csrf = login_data["csrf"]
    assert csrf

    # Verify Set-Cookie attributes on device cookie
    set_cookies = login_resp.headers.getlist("Set-Cookie")
    dev_cookie = [c for c in set_cookies if c.startswith(f"{auth_mod.COOKIE_NAME}=")][0]
    assert "HttpOnly" in dev_cookie
    assert "Secure" in dev_cookie
    assert "SameSite=Lax" in dev_cookie
    assert "Path=/headroom" in dev_cookie
    assert f"Max-Age={400 * 86400}" in dev_cookie

    # 2. Request passkey registration options (requires CSRF)
    assert client.post("/headroom/api/auth/passkey/register/options", headers=PROXY_HEADERS).status_code == 400
    opts_resp = client.post(
        "/headroom/api/auth/passkey/register/options",
        headers={**PROXY_HEADERS, "X-CSRF-Token": csrf},
    )
    assert opts_resp.status_code == 200
    reg_opts = opts_resp.get_json()
    assert reg_opts["rp"]["id"] == "ballsoc.lw901.usbx.me"
    assert reg_opts["authenticatorSelection"]["userVerification"] == "required"
    assert reg_opts["authenticatorSelection"]["residentKey"] == "required"

    # 3. Verify registration with real EC2 P-256 credential
    priv_key, cose_key = _make_ec2_keypair()
    cred_id = os.urandom(32)
    reg_cred = _build_registration_credential(
        challenge_b64u=reg_opts["challenge"],
        rp_id="ballsoc.lw901.usbx.me",
        origin="https://ballsoc.lw901.usbx.me",
        cred_id=cred_id,
        cose_key=cose_key,
        uv=True,
    )
    verify_resp = client.post(
        "/headroom/api/auth/passkey/register/verify",
        json={"credential": reg_cred, "name": "Antony's iPhone"},
        headers={**PROXY_HEADERS, "X-CSRF-Token": csrf},
    )
    assert verify_resp.status_code == 200
    verify_data = verify_resp.get_json()
    assert verify_data["ok"] is True
    assert verify_data["passkey"]["name"] == "Antony's iPhone"
    pk_id = verify_data["passkey"]["id"]

    # Replay of the same challenge must fail
    replay = client.post(
        "/headroom/api/auth/passkey/register/verify",
        json={"credential": reg_cred, "name": "Replay"},
        headers={**PROXY_HEADERS, "X-CSRF-Token": csrf},
    )
    assert replay.status_code == 400

    # 4. Authenticate on a brand-new client using only the passkey
    fresh = app.test_client()
    assert fresh.get("/headroom/api/status").status_code == 401

    auth_opts_resp = fresh.post("/headroom/api/auth/passkey/login/options", headers=PROXY_HEADERS)
    assert auth_opts_resp.status_code == 200
    auth_opts = auth_opts_resp.get_json()
    assert auth_opts["rpId"] == "ballsoc.lw901.usbx.me"
    assert auth_opts["userVerification"] == "required"

    # Reject assertion without User Verification (uv=False)
    bad_uv = _build_authentication_credential(
        challenge_b64u=auth_opts["challenge"],
        rp_id="ballsoc.lw901.usbx.me",
        origin="https://ballsoc.lw901.usbx.me",
        cred_id=cred_id,
        priv_key=priv_key,
        uv=False,
        sign_count=1,
    )
    assert fresh.post(
        "/headroom/api/auth/passkey/login/verify",
        json={"credential": bad_uv},
        headers=PROXY_HEADERS,
    ).status_code == 401

    # Fresh challenge + valid UV assertion succeeds
    auth_opts2 = fresh.post("/headroom/api/auth/passkey/login/options", headers=PROXY_HEADERS).get_json()
    good_assert = _build_authentication_credential(
        challenge_b64u=auth_opts2["challenge"],
        rp_id="ballsoc.lw901.usbx.me",
        origin="https://ballsoc.lw901.usbx.me",
        cred_id=cred_id,
        priv_key=priv_key,
        uv=True,
        sign_count=5,
    )
    auth_ok = fresh.post(
        "/headroom/api/auth/passkey/login/verify",
        json={"credential": good_assert, "next": "/headroom/reclaim"},
        headers=PROXY_HEADERS,
    )
    assert auth_ok.status_code == 200
    assert auth_ok.get_json()["next"] == "/headroom/reclaim"

    # Now authenticated!
    assert fresh.get("/headroom/api/status", headers=PROXY_HEADERS).status_code == 200
    stored_pk = store.get_passkey(pk_id)
    assert stored_pk["sign_count"] == 5
    assert stored_pk["last_used_at"] is not None

    # Rename and remove passkey via Settings API
    page = fresh.get("/headroom/settings", headers=PROXY_HEADERS).data.decode("utf-8")
    fresh_csrf = page.split('data-csrf="', 1)[1].split('"', 1)[0]
    assert "Antony&#39;s iPhone" in page or "Antony's iPhone" in page

    ren = fresh.patch(
        f"/headroom/api/auth/passkeys/{pk_id}",
        json={"name": "iPhone 16 Pro"},
        headers={**PROXY_HEADERS, "X-CSRF-Token": fresh_csrf},
    )
    assert ren.status_code == 200
    assert store.get_passkey(pk_id)["name"] == "iPhone 16 Pro"

    rm = fresh.delete(
        f"/headroom/api/auth/passkeys/{pk_id}",
        headers={**PROXY_HEADERS, "X-CSRF-Token": fresh_csrf},
    )
    assert rm.status_code == 200
    assert store.passkey_count() == 0


def test_registration_rejects_missing_user_verification_and_wrong_origin(auth_env):
    app, _cfg, store, _mon = auth_env
    client = app.test_client()
    csrf = _password_login(client).get_json()["csrf"]

    priv, cose_key = _make_ec2_keypair()
    # UV = False
    opts1 = client.post(
        "/headroom/api/auth/passkey/register/options",
        headers={**PROXY_HEADERS, "X-CSRF-Token": csrf},
    ).get_json()
    cred_no_uv = _build_registration_credential(
        opts1["challenge"], "ballsoc.lw901.usbx.me", "https://ballsoc.lw901.usbx.me",
        os.urandom(16), cose_key, uv=False,
    )
    assert client.post(
        "/headroom/api/auth/passkey/register/verify",
        json={"credential": cred_no_uv},
        headers={**PROXY_HEADERS, "X-CSRF-Token": csrf},
    ).status_code == 400

    # Wrong origin
    opts2 = client.post(
        "/headroom/api/auth/passkey/register/options",
        headers={**PROXY_HEADERS, "X-CSRF-Token": csrf},
    ).get_json()
    cred_bad_origin = _build_registration_credential(
        opts2["challenge"], "ballsoc.lw901.usbx.me", "https://evil.example",
        os.urandom(16), cose_key, uv=True,
    )
    assert client.post(
        "/headroom/api/auth/passkey/register/verify",
        json={"credential": cred_bad_origin},
        headers={**PROXY_HEADERS, "X-CSRF-Token": csrf},
    ).status_code == 400
    assert store.passkey_count() == 0


def test_config_rp_id_and_origin_override(tmp_path):
    conf = tmp_path / "config.ini"
    conf.write_text(
        "[storage]\ndata_dir = %s\n[auth]\nusername = antony\npassword_hash = %s\n"
        "rp_id = custom.example.com\norigin = https://custom.example.com/\n"
        % (tmp_path / "data", generate_password_hash("pw")),
        encoding="utf-8",
    )
    cfg = load_config(str(conf))
    assert cfg.rp_id == "custom.example.com"
    assert cfg.origin == "https://custom.example.com"
    store = Store(cfg.db_path)
    app = create_app(cfg, store, Monitor(cfg, store))
    client = app.test_client()
    opts = client.post("/api/auth/passkey/login/options").get_json()
    assert opts["rpId"] == "custom.example.com"


def test_password_rate_limiting_and_reset(auth_env):
    app, _cfg, _store, _mon = auth_env
    now = [1000.0]
    limiter = auth_mod.LoginRateLimiter(free_attempts=3, base_delay=5.0, max_delay=60.0, clock=lambda: now[0])
    # Swap limiter into a fresh app via monkeypatching LoginRateLimiter? Easier: test via app's limiter directly + endpoint.
    app_limiter = app.config["HEADROOM_RATE_LIMITER"]
    app_limiter._clock = lambda: now[0]
    client = app.test_client()

    # 3 free failures -> 401
    for _ in range(3):
        r = _password_login(client, password="wrong")
        assert r.status_code == 401
    # 4th failure records backoff (2s) -> 401, then 5th immediate attempt -> 429
    r4 = _password_login(client, password="wrong")
    assert r4.status_code == 401
    r5 = _password_login(client, password="wrong")
    assert r5.status_code == 429
    assert int(r5.headers["Retry-After"]) >= 1

    # Different IP is not blocked
    other_headers = {**PROXY_HEADERS, "X-Forwarded-For": "198.51.100.77"}
    assert _password_login(client, password="s3cret-pass", headers=other_headers).status_code == 200

    # Advance clock past backoff -> correct password succeeds and resets limiter
    now[0] += 10.0
    assert _password_login(client, password="s3cret-pass").status_code == 200
    assert app_limiter.check("203.0.113.10") == 0


def test_device_cookie_lifecycle_rolling_refresh_revoke_and_sign_out_everywhere(auth_env):
    app, _cfg, store, _mon = auth_env
    c1 = app.test_client()
    c2 = app.test_client()
    c3 = app.test_client()

    r1 = _password_login(c1)
    assert r1.status_code == 200
    csrf1 = r1.get_json()["csrf"]
    raw_cookie = [c for c in r1.headers.getlist("Set-Cookie") if c.startswith(f"{auth_mod.COOKIE_NAME}=")][0]
    raw_token = raw_cookie.split("=", 1)[1].split(";", 1)[0]
    assert len(raw_token) >= 40  # >= 32 random bytes base64url

    # Raw token is NEVER stored in SQLite; only its SHA-256 hash is stored
    devices = store.list_devices()
    assert len(devices) == 1
    dev1_id = devices[0]["id"]
    assert devices[0]["token_hash"] == auth_mod.hash_token(raw_token)
    assert raw_token not in devices[0]["token_hash"]

    # Immediate request within 24h does NOT re-set the cookie
    s1 = c1.get("/headroom/api/status", headers=PROXY_HEADERS)
    assert s1.status_code == 200
    assert not any(c.startswith(f"{auth_mod.COOKIE_NAME}=") for c in s1.headers.getlist("Set-Cookie"))

    # Simulate last_seen_at > 24h ago -> next request rolls cookie forward & updates last_seen_at
    old_ts = int(time.time()) - 90000
    store.touch_device(dev1_id, "203.0.113.10", now=old_ts)
    s2 = c1.get("/headroom/api/status", headers=PROXY_HEADERS)
    assert s2.status_code == 200
    refreshed = [c for c in s2.headers.getlist("Set-Cookie") if c.startswith(f"{auth_mod.COOKIE_NAME}=")]
    assert len(refreshed) == 1
    assert f"Max-Age={400 * 86400}" in refreshed[0]
    assert store.list_devices()[0]["last_seen_at"] > old_ts

    # Sign in two more devices
    _password_login(c2, headers={**PROXY_HEADERS, "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) Safari/605"})
    _password_login(c3, headers={**PROXY_HEADERS, "User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/130.0"})
    assert len(store.list_devices()) == 3

    # Sign out everywhere else from c1 -> keeps c1, revokes c2 and c3
    rev = c1.post("/headroom/api/auth/devices/revoke-others", headers={**PROXY_HEADERS, "X-CSRF-Token": csrf1})
    assert rev.status_code == 200
    assert rev.get_json()["removed"] == 2
    assert len(store.list_devices()) == 1
    assert c1.get("/headroom/api/status", headers=PROXY_HEADERS).status_code == 200
    r_c2 = c2.get("/headroom/api/status", headers=PROXY_HEADERS)
    assert r_c2.status_code == 401
    assert any(c.startswith(f"{auth_mod.COOKIE_NAME}=;") or "Max-Age=0" in c for c in r_c2.headers.getlist("Set-Cookie"))
    assert c3.get("/headroom/", headers=PROXY_HEADERS).status_code == 302

    # Sign out c1 via /api/auth/logout
    assert c1.post("/headroom/api/auth/logout", headers=PROXY_HEADERS).status_code == 400  # CSRF required
    out = c1.post("/headroom/api/auth/logout", headers={**PROXY_HEADERS, "X-CSRF-Token": csrf1})
    assert out.status_code == 200
    assert store.list_devices() == []
    assert c1.get("/headroom/api/status", headers=PROXY_HEADERS).status_code == 401


def test_auth_gate_matrix_and_safe_next_and_basic_fallback(auth_env):
    app, _cfg, _store, _mon = auth_env
    client = app.test_client()

    # Public routes
    assert client.get("/healthz").status_code == 200
    assert client.get("/headroom/manifest.webmanifest").status_code == 200
    assert client.get("/headroom/static/preview/icons/apple-touch-icon.png").status_code == 200
    assert client.get("/headroom/static/preview/preview.css").status_code == 200
    assert client.get("/headroom/static/preview/auth.js").status_code == 200
    login_page = client.get("/headroom/login")
    assert login_page.status_code == 200
    assert b"Sign in with passkey" in login_page.data
    assert "no-store" in login_page.headers.get("Cache-Control", "")

    # Protected browser pages redirect to /headroom/login without WWW-Authenticate
    for path in ("/headroom/", "/headroom/reclaim", "/headroom/settings", "/headroom/more"):
        resp = client.get(path)
        assert resp.status_code == 302, path
        assert "WWW-Authenticate" not in resp.headers
        assert "/headroom/login" in resp.headers["Location"]

    # Protected APIs return 401 JSON without WWW-Authenticate
    api_resp = client.get("/headroom/api/status")
    assert api_resp.status_code == 401
    assert api_resp.is_json
    assert "WWW-Authenticate" not in api_resp.headers

    # Safe next validation prevents open redirects
    assert auth_mod.safe_next_url("https://evil.com/phish", "/headroom/") == "/headroom/"
    assert auth_mod.safe_next_url("//evil.com/phish", "/headroom/") == "/headroom/"
    assert auth_mod.safe_next_url("/other/path", "/headroom/") == "/headroom/"
    assert auth_mod.safe_next_url("/headroom/login", "/headroom/") == "/headroom/"
    assert auth_mod.safe_next_url("/headroom/reclaim?tab=never", "/headroom/") == "/headroom/reclaim?tab=never"

    # HTTP Basic Authorization header still works for scripts/curl
    basic = "Basic " + base64.b64encode(b"antony:s3cret-pass").decode("ascii")
    assert client.get("/headroom/api/status", headers={"Authorization": basic}).status_code == 200
    assert client.get("/headroom/", headers={"Authorization": basic}).status_code == 200


def test_keep_records_username_under_cookie_session_and_csrf_enforced(auth_env):
    app, _cfg, store, _mon = auth_env
    client = app.test_client()
    csrf = _password_login(client).get_json()["csrf"]

    # Missing CSRF rejected
    assert client.post("/headroom/api/keep", json={"id": "movie-101", "kept": True}, headers=PROXY_HEADERS).status_code == 400
    # Valid CSRF succeeds and records username
    ok = client.post(
        "/headroom/api/keep",
        json={"id": "movie-101", "kept": True},
        headers={**PROXY_HEADERS, "X-CSRF-Token": csrf},
    )
    assert ok.status_code == 200
    keeps = {row["id"]: row for row in store.keep_rows()}
    assert keeps["movie-101"]["kept_by"] == "antony"


def test_existing_db_migration_adds_passkeys_and_devices(tmp_path):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT INTO app_settings (key, value) VALUES ('keep', '1')")
        db.execute("CREATE TABLE readings (ts INTEGER NOT NULL, used INTEGER NOT NULL, total INTEGER NOT NULL)")
    store = Store(db_path)
    assert store.setting("keep") == 1
    pk = store.add_passkey(b"cred-1", b"pub-1", sign_count=0, transports=["internal"], name="Mac")
    assert store.get_passkey(pk["id"])["name"] == "Mac"
    dev = store.create_device(auth_mod.hash_token("tok"), "iPhone", "UA", "1.2.3.4")
    assert store.get_device_by_token_hash(auth_mod.hash_token("tok"))["id"] == dev["id"]


def test_service_worker_never_caches_login_or_html(auth_env):
    app, _cfg, _store, _mon = auth_env
    client = app.test_client()
    _password_login(client)
    sw = client.get("/headroom/sw.js", headers=PROXY_HEADERS)
    assert sw.status_code == 200
    body = sw.data.decode("utf-8")
    assert "isLogin" in body
    assert 'contentType.indexOf("text/html") === -1' in body
    assert "!response.redirected" in body
