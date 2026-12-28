"""Hourly Movies / TV / Other snapshots and the usage-chart series.

Hourly rows stay for 30 days. After that, each UTC day is replaced by that
day's last hourly snapshot and kept indefinitely. Dates before the first
real snapshot are estimated from files still on disk and are not stored.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .config import Config
from .preview.model import parse_ts
from .quota import QuotaError, read_usage
from .radarr import Radarr
from .servarr import ServiceError
from .sonarr import Sonarr
from .storage import Store

log = logging.getLogger("headroom.snapshots")

HOUR = 3600
DAY = 86400
HOURLY_KEEP_DAYS = 30
RANGES = {"7d": 7 * DAY, "30d": 30 * DAY, "90d": 90 * DAY, "1y": 365 * DAY}
SHORT_RANGES = ("7d", "30d")
ESTIMATE_NOTE = (
    "The lighter dashed stretch is an estimate from files still on disk. "
    "Titles deleted before Headroom started recording are unknown."
)

_LOCK = threading.Lock()


def movie_bytes(movies: List[Dict]) -> int:
    return sum(int(movie.get("sizeOnDisk") or 0) for movie in movies)


def tv_bytes(series: List[Dict]) -> int:
    total = 0
    for show in series:
        stats = show.get("statistics") or {}
        if stats.get("sizeOnDisk") is not None:
            total += int(stats.get("sizeOnDisk") or 0)
            continue
        for season in show.get("seasons") or []:
            total += int((season.get("statistics") or {}).get("sizeOnDisk") or 0)
    return total


def split_other(used: int, movies: int, tv: int) -> int:
    return max(int(used) - int(movies) - int(tv), 0)


def hour_start(ts: int) -> int:
    return int(ts) - (int(ts) % HOUR)


def day_start(ts: int) -> int:
    return int(ts) - (int(ts) % DAY)


def grain_for(rng: str) -> str:
    return "hourly" if rng in SHORT_RANGES else "daily"


def maybe_capture(cfg: Config, store: Store, now: Optional[int] = None) -> Optional[Dict]:
    """Record a snapshot when the last one is missing or at least an hour old."""
    if store is None:
        return None
    stamp = int(now if now is not None else time.time())
    latest = store.latest_library_hourly()
    if latest and stamp - int(latest["ts"]) < HOUR and hour_start(latest["ts"]) == hour_start(stamp):
        rollup(store, stamp)
        return latest
    return capture(cfg, store, stamp)


def capture(cfg: Config, store: Store, now: Optional[int] = None,
            movies: Optional[List[Dict]] = None, series: Optional[List[Dict]] = None) -> Dict:
    """Read quota, Radarr and Sonarr, then store one hourly row."""
    stamp = int(now if now is not None else time.time())
    with _LOCK:
        latest = store.latest_library_hourly()
        if latest and hour_start(latest["ts"]) == hour_start(stamp):
            rollup(store, stamp)
            return latest
        used, total = _quota_pair(cfg, store)
        if movies is None or series is None:
            movies, series = _library_lists(cfg, store, stamp)
        split = _split_from_store(store, movies, series, used)
        store.add_library_hourly(
            stamp, used, total, split["movies"], split["tv"], split["other"], split["music"])
        rollup(store, stamp)
        return {
            "ts": stamp, "used": used, "total": total,
            "movies": split["movies"], "tv": split["tv"],
            "music": split["music"], "other": split["other"],
        }


def rollup(store: Store, now: Optional[int] = None) -> int:
    """Turn hourly rows into daily last-value rows once their UTC day is older than 30 days."""
    stamp = int(now if now is not None else time.time())
    cutoff_day = day_start(stamp - HOURLY_KEEP_DAYS * DAY)
    rolled = 0
    for day in store.library_hourly_days_before(cutoff_day):
        if store.rollup_library_day(day):
            rolled += 1
    return rolled


def chart_payload(cfg: Config, store: Store, rng: str,
                  now: Optional[int] = None) -> Dict[str, Any]:
    if rng not in RANGES:
        rng = "90d"
    stamp = int(now if now is not None else time.time())
    grain = grain_for(rng)
    since = stamp - RANGES[rng]
    recorded = _recorded_points(store, since, stamp, grain)
    first_real = store.first_library_ts()
    estimated_rows: List[Dict] = []
    if first_real is None or first_real > since:
        estimated_rows = _estimate_points(cfg, store, since, first_real, stamp, grain)
    points = []
    estimated = []
    for row in estimated_rows:
        points.append(_point(row))
        estimated.append(True)
    for row in recorded:
        if first_real is not None and row["ts"] < first_real:
            continue
        points.append(_point(row))
        estimated.append(False)
    return {
        "range": rng,
        "grain": grain,
        "points": points,
        "estimated": estimated,
        "estimate_note": ESTIMATE_NOTE if any(estimated) else None,
    }


def _recorded_points(store: Store, since: int, now: int, grain: str) -> List[Dict]:
    if grain == "hourly":
        return store.library_hourly_since(since)
    by_day = {}
    for row in store.library_daily_since(day_start(since)):
        by_day[int(row["day"])] = row
    for row in store.library_hourly_since(since):
        day = day_start(row["ts"])
        current = by_day.get(day)
        if current is None or row["ts"] >= current["ts"]:
            by_day[day] = row
    return [by_day[day] for day in sorted(by_day) if by_day[day]["ts"] >= since or day >= day_start(since)]


def _estimate_points(cfg: Config, store: Store, since: int, first_real: Optional[int],
                     now: int, grain: str) -> List[Dict]:
    until = int(first_real) if first_real is not None else now
    if until <= since:
        return []
    events = _file_events(store)
    if not events:
        return []
    step = HOUR if grain == "hourly" else DAY
    start = hour_start(since) if grain == "hourly" else day_start(since)
    stamps = []
    cursor = start
    while cursor < until:
        if cursor >= since:
            stamps.append(cursor)
        cursor += step
    if not stamps:
        stamps = [since]
    points = []
    for ts in stamps:
        movies, tv = _sizes_at(events, ts)
        reading = store.reading_at_or_before(ts) or store.latest_reading()
        used = int(reading["used"]) if reading else movies + tv
        total = int(reading["total"]) if reading else 0
        points.append({
            "ts": ts, "used": used, "total": total,
            "movies": movies, "tv": tv, "music": 0,
            "other": split_other(used, movies, tv),
        })
    return points


def _library_lists(cfg: Config, store: Store, now: int) -> Tuple[List[Dict], List[Dict]]:
    state = store.library_state() if store is not None else None
    if state and state.get("movies") is not None and state.get("synced_at") \
            and now - int(state["synced_at"]) < HOUR:
        return list(state["movies"] or []), list(state["series"] or [])
    movies = Radarr(cfg.radarr_url, cfg.radarr_api_key).movies()
    series = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key).series()
    if store is not None:
        store.save_library_state(movies=movies, series=series)
    return movies, series


def _file_events(store: Store) -> List[Tuple[int, str, int]]:
    state = store.library_state() if store is not None else None
    movies = list((state or {}).get("movies") or [])
    series = list((state or {}).get("series") or [])
    events = []
    for movie in movies:
        info = movie.get("movieFile") or {}
        size = int(info.get("size") or movie.get("sizeOnDisk") or 0)
        added = parse_ts(info.get("dateAdded") or movie.get("added"))
        if size and added:
            events.append((added, "movies", size))
    for show in series:
        added = parse_ts(show.get("added"))
        size = tv_bytes([show])
        if size and added:
            events.append((added, "tv", size))
    events.sort(key=lambda item: item[0])
    return events


def _sizes_at(events: List[Tuple[int, str, int]], ts: int) -> Tuple[int, int]:
    movies = 0
    tv = 0
    for added, kind, size in events:
        if added > ts:
            break
        if kind == "movies":
            movies += size
        else:
            tv += size
    return movies, tv


def _quota_pair(cfg: Config, store: Store) -> Tuple[int, int]:
    reading = store.latest_reading()
    if reading:
        return int(reading["used"]), int(reading["total"])
    try:
        live = read_usage(cfg.quota_command, cfg.filesystem, cfg.scan_path)
    except (QuotaError, OSError) as exc:
        log.warning("Quota unavailable, recording snapshot with unknown capacity: %s", exc)
        return 0, 0
    return int(live.used), int(live.total)


def _split_from_store(store: Store, movies: List[Dict], series: List[Dict], used: int) -> Dict[str, int]:
    state = store.library_state() if store is not None else None
    quota = ((state or {}).get("payloads") or {}).get("quota.json") or {}
    if quota.get("movies_bytes") is not None:
        movie_total = int(quota.get("movies_bytes") or 0)
        tv_total = int(quota.get("tv_bytes") or 0)
        music = int(quota.get("music_bytes") or 0)
        other = int(quota.get("other_only_bytes") or 0) + int(quota.get("downloads_bytes") or 0)
        return {"movies": movie_total, "tv": tv_total, "music": music, "other": other}
    movie_total = movie_bytes(movies)
    tv_total = tv_bytes(series)
    return {"movies": movie_total, "tv": tv_total, "music": 0,
            "other": split_other(used, movie_total, tv_total)}


def _point(row: Dict) -> List[int]:
    return [int(row["ts"]), int(row["movies"]), int(row["tv"]),
            int(row.get("music") or 0), int(row["other"]), int(row["total"])]
