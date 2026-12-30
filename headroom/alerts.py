"""Quiet Web Push alerts for free space, sync problems, and stuck downloads."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional

from . import library, push
from .preview import model

log = logging.getLogger("headroom.alerts")

HYSTERESIS = 2.0
RATE_SECONDS = 6 * 3600
SYNC_SECONDS = 6 * 3600
STUCK_SECONDS = 3 * 86400
STUCK_MIN_BYTES = 1024 ** 3
STATE_KEY = "notify_state"
PREFS_KEY = "notify_prefs"

_LOCK = threading.Lock()

DEFAULT_PREFS = {
    "getting_full": True,
    "nearly_full": True,
    "sync": True,
    "stuck": True,
}


def prefs_for(cfg, store) -> Dict[str, Any]:
    saved = store.setting(PREFS_KEY, {}) if store is not None else {}
    if not isinstance(saved, dict):
        saved = {}
    getting = _percent(saved.get("getting_full_percent"), cfg.warning)
    nearly = _percent(saved.get("nearly_full_percent"), cfg.high)
    if nearly <= getting:
        nearly = min(99.0, getting + 1.0)
    prefs = dict(DEFAULT_PREFS)
    for key in DEFAULT_PREFS:
        if key in saved:
            prefs[key] = bool(saved[key])
    prefs["getting_full_percent"] = getting
    prefs["nearly_full_percent"] = nearly
    return prefs


def save_prefs(cfg, store, incoming: Dict[str, Any]) -> Dict[str, Any]:
    current = prefs_for(cfg, store)
    for key in DEFAULT_PREFS:
        if key in incoming:
            current[key] = bool(incoming[key])
    if "getting_full_percent" in incoming:
        current["getting_full_percent"] = _percent(incoming.get("getting_full_percent"), current["getting_full_percent"])
    if "nearly_full_percent" in incoming:
        current["nearly_full_percent"] = _percent(incoming.get("nearly_full_percent"), current["nearly_full_percent"])
    if current["nearly_full_percent"] <= current["getting_full_percent"]:
        current["nearly_full_percent"] = min(99.0, current["getting_full_percent"] + 1.0)
    store.save_setting(PREFS_KEY, current)
    return current


def evaluate_space(cfg, store, reading, sender=None, now: Optional[int] = None) -> List[Dict[str, Any]]:
    """Notify when free space crosses Getting full or Nearly full, with hysteresis."""
    if reading is None or not reading.total:
        return []
    stamp = int(now if now is not None else time.time())
    percent = reading.used / float(reading.total) * 100.0
    with _LOCK:
        prefs = prefs_for(cfg, store)
        state = _state(store)
        previous = state.get("space_band") or "ok"
        band = space_band(percent, previous, prefs["getting_full_percent"], prefs["nearly_full_percent"])
        state["space_band"] = band
        notified = state.get("space_notified") or "ok"
        sent = []
        if _rank(band) > _rank(notified):
            alert = _space_alert(cfg, reading, band, recovering=False)
            if alert and prefs.get(band) and _allowed(state, "space:" + band, stamp, recovery=False):
                if _deliver(cfg, store, alert, sender):
                    state["space_notified"] = band
                    _mark(state, "space:" + band, stamp)
                    sent.append(alert)
        elif _rank(band) < _rank(notified):
            alert = _space_alert(cfg, reading, notified, recovering=True)
            if alert and _deliver(cfg, store, alert, sender):
                state["space_notified"] = band
                sent.append(alert)
        _save_state(store, state)
        return sent


def evaluate_library(cfg, store, sender=None, now: Optional[int] = None) -> List[Dict[str, Any]]:
    """Check sync health and stuck downloads from data the refresh loop already has."""
    if library.source_of(cfg) != "live" or store is None:
        return []
    stamp = int(now if now is not None else time.time())
    sent = []
    with _LOCK:
        state = _state(store)
        prefs = prefs_for(cfg, store)
        sent.extend(_evaluate_sync(cfg, store, state, prefs, sender, stamp))
        sent.extend(_evaluate_stuck(cfg, store, state, prefs, sender, stamp))
        _save_state(store, state)
    return sent


def refresh_incomplete(cfg, store, now: Optional[int] = None) -> None:
    """Record incomplete-file sizes from the download folders. No service calls."""
    if library.source_of(cfg) != "live" or store is None:
        return
    state = store.library_state() or {}
    payloads = state.get("payloads") or {}
    torrents = payloads.get("_torrents")
    try:
        items = library._incomplete_files(cfg, torrents)
    except Exception:
        log.exception("Could not check incomplete downloads")
        items = live_incomplete(cfg, store)
    observe_incomplete(cfg, store, items, now=now)


def space_band(percent: float, previous: str, getting: float, nearly: float) -> str:
    previous = previous if previous in ("ok", "getting_full", "nearly_full") else "ok"
    if previous == "nearly_full":
        if percent >= nearly - HYSTERESIS:
            return "nearly_full"
        if percent >= getting - HYSTERESIS:
            return "getting_full"
        return "ok"
    if previous == "getting_full":
        if percent >= nearly:
            return "nearly_full"
        if percent >= getting - HYSTERESIS:
            return "getting_full"
        return "ok"
    if percent >= nearly:
        return "nearly_full"
    if percent >= getting:
        return "getting_full"
    return "ok"


def note_transmission(store, error: Optional[str], now: Optional[int] = None) -> None:
    if store is None:
        return
    stamp = int(now if now is not None else time.time())
    with _LOCK:
        _note_transmission(store, error, stamp)


def _note_transmission(store, error: Optional[str], stamp: int) -> None:
    state = _state(store)
    if error:
        if not state.get("transmission_since"):
            state["transmission_since"] = stamp
        state["transmission_error"] = str(error)[:180]
    else:
        state.pop("transmission_since", None)
        state.pop("transmission_error", None)
    _save_state(store, state)


def observe_incomplete(cfg, store, items: List[Dict[str, Any]], now: Optional[int] = None) -> None:
    """Remember incomplete-file sizes so a later check can see a stall."""
    if store is None:
        return
    stamp = int(now if now is not None else time.time())
    with _LOCK:
        state = _state(store)
        previous = state.get("stuck_files") or {}
        if not isinstance(previous, dict):
            previous = {}
        current = {}
        for item in items or []:
            path = str(item.get("path") or "")
            if not path:
                continue
            size = int(item.get("bytes") or 0)
            old = previous.get(path) if isinstance(previous.get(path), dict) else None
            if old and int(old.get("bytes") or 0) == size:
                current[path] = {
                    "bytes": size,
                    "progress_at": int(old.get("progress_at") or stamp),
                    "notified": bool(old.get("notified")),
                    "name": str(item.get("name") or old.get("name") or path),
                }
            else:
                current[path] = {
                    "bytes": size,
                    "progress_at": stamp,
                    "notified": False,
                    "name": str(item.get("name") or path),
                }
        state["stuck_files"] = current
        _save_state(store, state)


def live_incomplete(cfg, store) -> List[Dict[str, Any]]:
    """Incomplete files from the saved live library. Never reads fixture data."""
    if library.source_of(cfg) != "live" or store is None:
        return []
    state = store.library_state() or {}
    payloads = state.get("payloads") or {}
    look = payloads.get("look.json") or {}
    items = look.get("incomplete") or []
    if isinstance(items, dict):
        items = items.get("items") or []
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rows.append({
            "name": str(item.get("name") or ""),
            "path": str(item.get("path") or item.get("name") or ""),
            "bytes": int(item.get("bytes") or 0),
        })
    return rows


def _evaluate_sync(cfg, store, state, prefs, sender, stamp) -> List[Dict[str, Any]]:
    meta = store.library_meta() or {}
    library_bad = bool(meta.get("error"))
    synced = int(meta.get("synced_at") or 0)
    if library_bad:
        if not state.get("library_since"):
            state["library_since"] = synced or stamp
    else:
        state.pop("library_since", None)
    problems = []
    if library_bad and stamp - int(state.get("library_since") or stamp) >= SYNC_SECONDS:
        problems.append(str(meta.get("error") or "The library refresh failed."))
    transmission_since = int(state.get("transmission_since") or 0)
    if transmission_since and stamp - transmission_since >= SYNC_SECONDS:
        problems.append(str(state.get("transmission_error") or "Transmission did not respond."))
    sent = []
    alerted = bool(state.get("sync_alerted"))
    if problems and prefs.get("sync") and not alerted:
        body = problems[0]
        alert = _payload(
            cfg,
            "Headroom couldn't refresh",
            body,
            _url(cfg, "/"),
            "sync",
        )
        if _allowed(state, "sync", stamp, recovery=False) and _deliver(cfg, store, alert, sender):
            state["sync_alerted"] = True
            _mark(state, "sync", stamp)
            sent.append(alert)
    elif not problems and alerted:
        alert = _payload(
            cfg,
            "Headroom can refresh again",
            "Plex, Tautulli, Sonarr, Radarr, and Transmission are responding.",
            _url(cfg, "/"),
            "sync",
        )
        if _deliver(cfg, store, alert, sender):
            state["sync_alerted"] = False
            sent.append(alert)
    return sent


def _evaluate_stuck(cfg, store, state, prefs, sender, stamp) -> List[Dict[str, Any]]:
    current = state.get("stuck_files") or {}
    if not isinstance(current, dict):
        current = {}
    if not prefs.get("stuck"):
        return []
    sent = []
    for path, row in current.items():
        if not isinstance(row, dict):
            continue
        if row.get("notified"):
            continue
        if int(row.get("bytes") or 0) < STUCK_MIN_BYTES:
            continue
        if stamp - int(row.get("progress_at") or stamp) < STUCK_SECONDS:
            continue
        if not _allowed(state, "stuck", stamp, recovery=False):
            break
        name = row["name"] or "A download"
        alert = _payload(
            cfg,
            "A download looks stuck",
            "%s has not grown for 3 days · %s" % (name, _size(int(row.get("bytes") or 0))),
            _url(cfg, "/look/incomplete"),
            "stuck",
        )
        if _deliver(cfg, store, alert, sender):
            row["notified"] = True
            _mark(state, "stuck", stamp)
            sent.append(alert)
            break
    state["stuck_files"] = current
    return sent


def _space_alert(cfg, reading, band: str, recovering: bool) -> Optional[Dict[str, Any]]:
    free = max(int(reading.total) - int(reading.used), 0)
    percent = int(round(reading.used / float(reading.total) * 100.0))
    detail = "%s free (%d%% used)" % (_size(free), percent)
    if recovering:
        return _payload(cfg, "Seedbox has more room", detail, _url(cfg, "/"), "space")
    if band == "nearly_full":
        return _payload(cfg, "Seedbox is nearly full", detail, _url(cfg, "/reclaim"), "space")
    if band == "getting_full":
        return _payload(cfg, "Seedbox is getting full", detail, _url(cfg, "/reclaim"), "space")
    return None


def _payload(cfg, title: str, body: str, url: str, kind: str) -> Dict[str, Any]:
    root = (cfg.base_url or "").rstrip("/")
    return {
        "title": title,
        "body": body,
        "url": url,
        "icon": (root + "/static/preview/icons/icon-192.png") if root else "/static/preview/icons/icon-192.png",
        "kind": kind,
    }


def _url(cfg, path: str) -> str:
    root = (cfg.base_url or "").rstrip("/")
    if not path.startswith("/"):
        path = "/" + path
    return (root + path) if root else path


def _deliver(cfg, store, payload, sender) -> bool:
    if not store.list_push_subscriptions():
        return False
    return push.deliver(cfg, store, payload, sender=sender) > 0


def _allowed(state, kind: str, stamp: int, recovery: bool) -> bool:
    if recovery:
        return True
    last = int((state.get("last_sent") or {}).get(kind) or 0)
    return not last or stamp - last >= RATE_SECONDS


def _mark(state, kind: str, stamp: int) -> None:
    sent = dict(state.get("last_sent") or {})
    sent[kind] = stamp
    state["last_sent"] = sent


def _state(store) -> Dict[str, Any]:
    state = store.setting(STATE_KEY, {})
    return dict(state) if isinstance(state, dict) else {}


def _save_state(store, state: Dict[str, Any]) -> None:
    store.save_setting(STATE_KEY, state)


def _rank(band: str) -> int:
    return {"ok": 0, "getting_full": 1, "nearly_full": 2}.get(band, 0)


def _percent(value, default) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = float(default)
    return max(1.0, min(99.0, number))


def _size(value: int) -> str:
    return model.format_size(value).replace("\u00a0", " ")
