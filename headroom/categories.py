"""One category split for Where it goes, Over time, and stored readings.

Movies includes every film on disk, whether or not Radarr manages it.
Downloads stay separate from Other. Junk is the reclaimable remainder.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Iterable, List, Optional, Tuple

KEYS = ("movies", "tv", "music", "other", "downloads", "junk")
LABELS = {
    "movies": "Movies",
    "tv": "TV Shows",
    "music": "Music",
    "other": "Other",
    "downloads": "Downloads",
    "junk": "Junk & caches",
}
SCHEMA_VERSION = 2


def empty() -> Dict[str, int]:
    return {key: 0 for key in KEYS}


def from_quota(quota: Optional[Dict[str, Any]], entries: Optional[List[Dict]] = None,
               used: Optional[int] = None) -> Dict[str, int]:
    quota = quota or {}
    entries = entries or []
    if quota.get("movies_bytes") is not None:
        movies = int(quota.get("movies_bytes") or 0)
    else:
        movies = sum(int(row.get("bytes") or 0) for row in entries if row.get("kind") == "movie")
    if quota.get("tv_bytes") is not None:
        tv = int(quota.get("tv_bytes") or 0)
    else:
        tv = sum(int(row.get("bytes") or 0) for row in entries if row.get("kind") == "show")
    music = int(quota.get("music_bytes") or 0)
    downloads = int(quota.get("downloads_bytes") or 0)
    junk = int(quota.get("junk_bytes") or 0)
    if quota.get("other_only_bytes") is not None:
        other = int(quota.get("other_only_bytes") or 0)
    elif quota.get("other_bytes") is not None:
        other = max(int(quota.get("other_bytes") or 0) - music - downloads, 0)
    else:
        other = 0
    split = {
        "movies": movies, "tv": tv, "music": music, "other": other,
        "downloads": downloads, "junk": junk,
    }
    if used is not None:
        accounted = sum(split.values())
        if accounted < int(used):
            split["other"] += int(used) - accounted
    return split


def point(ts: int, split: Dict[str, int], total: int) -> List[int]:
    return [int(ts)] + [int(split.get(key) or 0) for key in KEYS] + [int(total)]


def sizes_at(events: Iterable[Tuple[int, str, int]], ts: int) -> Dict[str, int]:
    split = empty()
    for added, kind, size in events:
        if added > ts:
            break
        if kind in split:
            split[kind] += int(size)
    return split


def fit_used(split: Dict[str, int], used: int, absorb_unknown: bool = True) -> Dict[str, int]:
    """Keep a historical point on its recorded used total.

    Unknown bytes are added to Other only when absorb_unknown is true.
    Estimated history leaves that gap unmarked instead of calling it Other.
    """
    out = {key: int(split.get(key) or 0) for key in KEYS}
    accounted = sum(out.values())
    used = int(used)
    if accounted < used and absorb_unknown:
        out["other"] += used - accounted
    elif accounted > used and accounted:
        # Current files can exceed an older used figure. Scale, then put the
        # rounding remainder in Other so the point still adds up.
        scaled = empty()
        running = 0
        for key in KEYS:
            scaled[key] = int(out[key] * used / accounted)
            running += scaled[key]
        scaled["other"] += used - running
        out = scaled
    return out


def walk_events(roots: Iterable[str], kind: str) -> List[Tuple[int, str, int]]:
    events = []
    seen = set()
    for root in roots or []:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [name for name in dirnames if not os.path.islink(os.path.join(dirpath, name))]
            for name in filenames:
                full = os.path.join(dirpath, name)
                try:
                    stat = os.stat(full, follow_symlinks=False)
                except OSError:
                    continue
                marker = (stat.st_dev, stat.st_ino)
                if marker in seen:
                    continue
                seen.add(marker)
                events.append((int(stat.st_mtime), kind, int(stat.st_size)))
    return events
