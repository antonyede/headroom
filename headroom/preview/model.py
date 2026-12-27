"""Join preview fixtures into the design-preview view model."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

NOW = int(datetime(2026, 12, 27, 19, 0, tzinfo=timezone.utc).timestamp())
GiB = 1024 ** 3

# Typical video bitrate (Mbit/s) used to flag unusually large versions.
TYPICAL_BITRATE_MBPS = {
    "480p": 4.0, "576p": 5.0, "720p": 6.0, "1080p": 8.0, "2160p": 22.0,
}

OVERSIZED_RATIO = 2.0
OVERSIZED_MIN_SAVINGS = 5 * GiB
STALE_MONTHS = 12
TOP_N = 15
FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
_CACHE = {}  # type: Dict[str, Any]


def _load(name: str) -> Any:
    if name not in _CACHE:
        with open(os.path.join(FIXTURES_DIR, name), encoding="utf-8") as fh:
            _CACHE[name] = json.load(fh)
    return _CACHE[name]


def _rows(name: str) -> List[Dict]:
    return list(_load(name)["response"]["data"]["data"])


def parse_ts(value: Any) -> Optional[int]:
    if value in (None, "", 0, "0"):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def shift_months(ts: int, months: int) -> int:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    month_index = dt.month - 1 + months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    if month == 12:
        nxt = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        nxt = datetime(year, month + 1, 1, tzinfo=timezone.utc)
    dim = (nxt - datetime(year, month, 1, tzinfo=timezone.utc)).days
    return int(dt.replace(year=year, month=month, day=min(dt.day, dim)).timestamp())


def older_than_months(ts: Optional[int], months: int, now: int = NOW) -> bool:
    return ts is not None and ts < shift_months(now, -months)


def user_hue(name: str) -> int:
    total = 0
    for ch in name:
        total = (total * 33 + ord(ch)) % 360
    return total


def home_path(path: str) -> str:
    prefix = "/home/preview/"
    return "~/" + path[len(prefix):] if path.startswith(prefix) else path


def quality_label(quality: Dict, resolution: str) -> str:
    name = str(quality.get("name") or "")
    source = str(quality.get("source") or "").lower()
    modifier = str(quality.get("modifier") or "").lower()
    res = quality.get("resolution")
    label = ("%sp" % res) if res else resolution
    if modifier == "remux" or "remux" in name.lower():
        return "Remux %s" % label
    if source in ("webdl", "webrip", "web") or "web" in name.lower():
        return "WEB-DL %s" % label
    if source == "bluray" or "bluray" in name.lower():
        return "Bluray %s" % label
    return name.replace("-", " ") if name else "WEB-DL %s" % resolution


def resolution_label(value: Any) -> str:
    text = str(value or "1080").lower()
    if "x" in text:
        text = text.split("x")[-1]
    digits = "".join(ch for ch in text if ch.isdigit()) or "1080"
    height = int(digits)
    if height >= 2000:
        return "2160p"
    if height >= 1000:
        return "1080p"
    if height >= 700:
        return "720p"
    return "480p"


def typical_bytes(runtime_min: int, resolution: str) -> int:
    mbps = TYPICAL_BITRATE_MBPS.get(resolution, TYPICAL_BITRATE_MBPS["1080p"])
    return int(max(int(runtime_min), 1) * 60 * mbps * 1000000 / 8)


def bitrate_mbps(size: int, runtime_min: int) -> float:
    return round(size * 8 / (max(int(runtime_min), 1) * 60) / 1000000.0, 1)


def _norm(title: str) -> str:
    return " ".join((title or "").lower().split())


def build_items() -> List[Dict]:
    movies = _load("radarr_movies.json")
    series_list = _load("sonarr_series.json")
    movie_media = {_norm(r["title"]) + "|" + str(r.get("year") or ""): r
                   for r in _rows("get_library_media_info_movies.json")}
    show_key_title = {str(r["rating_key"]): r["title"]
                      for r in _rows("get_library_media_info_shows.json")}
    season_media = {}
    for row in _rows("get_library_media_info_seasons.json"):
        show = show_key_title.get(str(row.get("parent_rating_key") or ""), "")
        season_media[_norm(show) + "|" + str(row.get("media_index") or "")] = row

    flags = _load("preview_flags.json")
    protected = set(flags.get("protected") or [])
    seeding = set(flags.get("seeding") or [])
    season_quality = flags.get("season_quality") or {}

    movie_plays = {}  # type: Dict[str, List[Dict]]
    season_plays = {}  # type: Dict[str, List[Dict]]
    history = _rows("get_history.json")
    for row in history:
        if row.get("media_type") == "movie":
            key = _norm(row.get("title") or "") + "|" + str(row.get("year") or "")
            movie_plays.setdefault(key, []).append(row)
        elif row.get("media_type") == "episode":
            key = _norm(row.get("grandparent_title") or "") + "|" + str(
                row.get("parent_media_index") or "")
            season_plays.setdefault(key, []).append(row)
    progress = _series_progress(history)

    items = []  # type: List[Dict]
    for movie in movies:
        if not movie.get("hasFile"):
            continue
        key = _norm(movie["title"]) + "|" + str(movie.get("year") or "")
        media = movie_media.get(key) or {}
        file_info = movie.get("movieFile") or {}
        quality = ((file_info.get("quality") or {}).get("quality")) or {}
        media_info = file_info.get("mediaInfo") or {}
        item_id = "movie-%s" % movie["id"]
        res = resolution_label(quality.get("resolution") or media.get("video_resolution")
                               or media_info.get("resolution"))
        last, plays, viewers = _watch_stats(movie_plays.get(key) or [], media, "movie")
        items.append(_item(
            item_id, "movie", movie["title"], str(movie.get("year") or ""),
            int(movie.get("year") or 0),
            int(file_info.get("size") or movie.get("sizeOnDisk") or 0),
            None, quality_label(quality, res),
            str(media_info.get("videoCodec") or media.get("video_codec") or "").upper(),
            bool(movie.get("monitored")), "Radarr",
            home_path(movie.get("path") or ""),
            parse_ts(media.get("added_at")) or parse_ts(movie.get("added")) or NOW,
            last, plays, viewers, item_id in protected, item_id in seeding,
            int(movie.get("runtime") or 0), res, None,
        ))

    for series in series_list:
        runtime = int(series.get("runtime") or 0)
        for season in series.get("seasons") or []:
            stats = season.get("statistics") or {}
            files = int(stats.get("episodeFileCount") or 0)
            size = int(stats.get("sizeOnDisk") or 0)
            if files <= 0 or size <= 0:
                continue
            season_no = int(season.get("seasonNumber") or 0)
            item_id = "season-%s-%s" % (series["id"], season_no)
            key = _norm(series["title"]) + "|" + str(season_no)
            media = season_media.get(key) or {}
            qinfo = season_quality.get(item_id) or {}
            res = resolution_label(qinfo.get("resolution") or media.get("video_resolution"))
            last, plays, viewers = _watch_stats(
                season_plays.get(key) or [], media, "season", files)
            monitored = bool(qinfo["monitored"]) if "monitored" in qinfo else (
                bool(season.get("monitored")) and bool(series.get("monitored", True)))
            path = home_path(series.get("path") or "") + "/Season %02d" % season_no
            items.append(_item(
                item_id, "season", series["title"], "Season %d" % season_no,
                int(series.get("year") or 0), size, files,
                qinfo.get("quality") or ("WEB-DL %s" % res),
                str(qinfo.get("codec") or media.get("video_codec") or "").upper(),
                monitored, "Sonarr", path,
                parse_ts(media.get("added_at")) or parse_ts(series.get("added")) or NOW,
                last, plays, viewers, item_id in protected, item_id in seeding,
                runtime * files, res,
                _auto_keep(series["title"], season_no, stats, progress),
            ))

    items.sort(key=lambda it: it["bytes"], reverse=True)
    return items


def _watch_stats(plays: List[Dict], media: Dict, kind: str,
                 episode_limit: Optional[int] = None
                 ) -> Tuple[Optional[int], int, List[Dict]]:
    viewers_map = {}  # type: Dict[str, Dict]
    episodes = {}  # type: Dict[str, set]
    last = None  # type: Optional[int]
    for row in plays:
        name = row.get("friendly_name") or row.get("user") or ""
        ts = parse_ts(row.get("date"))
        if not name or ts is None:
            continue
        last = ts if last is None else max(last, ts)
        slot = viewers_map.setdefault(name, {"plays": 0, "last_watched_ts": ts})
        slot["plays"] += 1
        slot["last_watched_ts"] = max(slot["last_watched_ts"], ts)
        if kind == "season" and row.get("media_index") not in (None, ""):
            episodes.setdefault(name, set()).add(str(row["media_index"]))
    media_last = parse_ts(media.get("last_played"))
    if media_last:
        last = media_last if last is None else max(last, media_last)
    play_count = len(plays) or int(media.get("play_count") or 0)
    viewers = []
    for name, slot in viewers_map.items():
        count = len(episodes.get(name) or [])
        if episode_limit is not None:
            count = min(count, episode_limit)
        viewers.append({
            "name": name, "initial": name[:1].upper(), "hue": user_hue(name),
            "plays": slot["plays"],
            "episodes": count if kind == "season" else None,
            "last_watched_ts": slot["last_watched_ts"],
        })
    viewers.sort(key=lambda v: (-v["plays"], v["name"]))
    return last, play_count, viewers


def _series_progress(history: List[Dict]) -> Dict[str, Dict]:
    """Highest season anyone played, including seasons no longer on disk."""
    progress = {}  # type: Dict[str, Dict]
    for row in history:
        if row.get("media_type") != "episode":
            continue
        title = _norm(row.get("grandparent_title") or "")
        try:
            season = int(row.get("parent_media_index"))
        except (TypeError, ValueError):
            continue
        ts = parse_ts(row.get("date")) or 0
        name = row.get("friendly_name") or row.get("user") or ""
        slot = progress.get(title)
        if slot is None or season > slot["season"]:
            progress[title] = {"season": season, "viewer": name, "ts": ts}
        elif season == slot["season"] and ts >= slot["ts"]:
            slot["viewer"] = name
            slot["ts"] = ts
    return progress


def _season_airing(stats: Dict) -> bool:
    if stats.get("nextAiring"):
        return True
    episode_count = stats.get("episodeCount")
    total = stats.get("totalEpisodeCount")
    return (episode_count is not None and total is not None
            and int(episode_count) < int(total))


def _auto_keep(title: str, season_no: int, stats: Dict,
               progress: Dict[str, Dict]) -> Optional[Dict]:
    info = progress.get(_norm(title))
    if not info:
        return None
    latest = info["season"]
    airing = _season_airing(stats)
    if season_no > latest:
        reason = "airing" if airing else "next_up"
    elif airing and season_no >= latest:
        reason = "airing"
    else:
        return None
    return {"reason": reason, "viewer": info["viewer"], "season": latest}


def _item(item_id, kind, title, subtitle, year, size, episodes, quality, codec,
          monitored, manager, path, added, last, plays, viewers, protected,
          seeding, runtime, resolution, auto_keep) -> Dict:
    never = last is None
    stale_src = added if never else last
    return {
        "id": item_id, "kind": kind, "title": title, "subtitle": subtitle,
        "year": year, "bytes": size, "episodes": episodes, "quality": quality,
        "codec": codec, "monitored": monitored, "manager": manager, "path": path,
        "added_ts": added, "last_watched_ts": last, "plays": plays,
        "viewers": viewers, "protected": protected, "seeding": seeding,
        "auto_keep": auto_keep, "never": never,
        "stale_6": older_than_months(stale_src, 6),
        "stale_12": older_than_months(stale_src, 12),
        "_runtime_min": runtime, "_resolution": resolution,
    }


def public_item(item: Dict) -> Dict:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def build_oversized(items: Optional[List[Dict]] = None) -> List[Dict]:
    if items is None:
        items = build_items()
    out = []
    for item in items:
        runtime = int(item["_runtime_min"])
        resolution = item["_resolution"]
        typical = typical_bytes(runtime, resolution)
        size = int(item["bytes"])
        savings = size - typical
        if typical > 0 and size >= OVERSIZED_RATIO * typical and savings >= OVERSIZED_MIN_SAVINGS:
            row = public_item(item)
            row.update({
                "typical_bytes": typical, "ratio": round(size / float(typical), 2),
                "savings_bytes": savings, "resolution": resolution,
                "bitrate_mbps": bitrate_mbps(size, runtime), "runtime_min": runtime,
            })
            out.append(row)
    out.sort(key=lambda it: it["savings_bytes"], reverse=True)
    return out


def _held(item: Dict) -> bool:
    return bool(item.get("protected") or item.get("auto_keep"))


def build_summary(items: Optional[List[Dict]] = None,
                  oversized: Optional[List[Dict]] = None,
                  empty: bool = False) -> Dict:
    if items is None:
        items = build_items()
    if oversized is None:
        oversized = build_oversized(items)
    quota = _load("quota.json")
    movies = sum(it["bytes"] for it in items if it["kind"] == "movie")
    tv = sum(it["bytes"] for it in items if it["kind"] == "season")
    reclaimable = [it for it in items if it["stale_12"] and not _held(it)]
    stale6 = [it for it in items if it["stale_6"] and not _held(it)]
    never = [it for it in items if it["never"] and it["stale_6"] and not _held(it)]
    summary = {
        "stale_months": STALE_MONTHS,
        "reclaimable_bytes": sum(it["bytes"] for it in reclaimable),
        "reclaimable_count": len(reclaimable),
        "stale6_bytes": sum(it["bytes"] for it in stale6),
        "stale6_count": len(stale6),
        "never_bytes": sum(it["bytes"] for it in never),
        "never_count": len(never),
        "categories": [
            {"key": "movies", "label": "Movies", "bytes": movies,
             "count": sum(1 for it in items if it["kind"] == "movie")},
            {"key": "tv", "label": "TV Shows", "bytes": tv,
             "count": sum(1 for it in items if it["kind"] == "season")},
            {"key": "other", "label": "Downloads & other",
             "bytes": int(quota["other_bytes"]), "count": None},
            {"key": "junk", "label": "Junk & caches",
             "bytes": int(quota["junk_bytes"]), "count": None},
        ],
        "junk_bytes": int(quota["junk_bytes"]),
        "oversized_bytes": sum(it["savings_bytes"] for it in oversized),
        "oversized_count": len(oversized),
    }
    if empty:
        for key in ("reclaimable_bytes", "reclaimable_count", "stale6_bytes",
                    "stale6_count", "never_bytes", "never_count",
                    "oversized_bytes", "oversized_count"):
            summary[key] = 0
    return summary


def build_quota() -> Dict:
    quota = _load("quota.json")
    used, total = int(quota["used"]), int(quota["total"])
    history = quota.get("history") or {}
    percent = used / total * 100 if total else None
    return {
        "used": used, "total": total, "free": max(total - used, 0),
        "percent": round(percent, 1) if percent is not None else 0.0,
        "change_24h": _change_from(history.get("24h") or [], used, NOW - 86400),
        "change_7d": _change_from(history.get("7d") or [], used, NOW - 7 * 86400),
        "ts": NOW, "_percent_raw": percent,
    }


def _change_from(points: List, used: int, since: int) -> Optional[int]:
    past = next((row for row in points if row[0] >= since), None)
    if past is None and points:
        past = points[0]
    return None if not past else used - int(past[1])


def build_report(empty: bool = False) -> Dict:
    report = json.loads(json.dumps(_load("reclaim_report.json")))
    if empty:
        report["leftovers"]["items"] = []
        report["junk"] = []
        report["files"] = []
        report["duplicates"] = []
    return report


def build_scan() -> Dict:
    tree = _load("directories.json")
    return {"ts": int(tree["ts"]), "total": int(tree["total"])}


def dir_listing(path: str, limit: int = TOP_N) -> Optional[Dict]:
    node = _find_node(_load("directories.json")["root"], path)
    if node is None:
        return None
    children = node.get("children") or {}
    ranked = sorted(children.items(), key=lambda kv: kv[1].get("bytes") or 0, reverse=True)
    shown, rest_rows = ranked[:limit], ranked[limit:]
    child_bytes = sum(int(ch.get("bytes") or 0) for _, ch in ranked)
    listing_path = path.strip("/")
    directories = []
    for name, child in shown:
        child_path = name if not listing_path else listing_path + "/" + name
        directories.append({
            "name": name, "path": child_path,
            "bytes": int(child.get("bytes") or 0),
            "freeable": child.get("freeable"),
            "expandable": bool(child.get("children")),
        })
    return {
        "path": listing_path, "bytes": int(node.get("bytes") or 0),
        "freeable": node.get("freeable"), "directories": directories,
        "loose": max(int(node.get("bytes") or 0) - child_bytes, 0),
        "rest": {"count": len(rest_rows),
                 "bytes": sum(int(ch.get("bytes") or 0) for _, ch in rest_rows)},
    }


def _find_node(root: Dict, path: str) -> Optional[Dict]:
    node = root
    path = (path or "").strip("/")
    if not path:
        return node
    for part in path.split("/"):
        children = node.get("children") or {}
        if part not in children:
            return None
        node = children[part]
    return node


def directories_payload(path: str = "") -> Dict:
    tree = _load("directories.json")
    path = (path or "").strip("/")
    listing = dir_listing(path)
    if listing is None and path:
        listing = dir_listing("")
    return {
        "scan": {
            "ts": int(tree["ts"]), "root": tree.get("root_path") or "/home/preview",
            "total": int(tree["total"]), "duration": tree.get("duration") or 1.0,
            "listing": listing,
        },
        "enabled": True, "scanning": False, "error": None, "interval": 21600,
    }


def history_payload(rng: str) -> Dict:
    if rng not in ("24h", "7d", "30d", "1y"):
        rng = "7d"
    return {"range": rng, "points": list((_load("quota.json").get("history") or {}).get(rng) or [])}


def page_data(state: str = "ready") -> Dict:
    items = build_items()
    oversized = build_oversized(items)
    empty = state == "empty"
    quota = build_quota()
    percent = quota.pop("_percent_raw")
    return {
        "now": NOW, "quota_raw": quota, "percent_raw": percent,
        "items": [] if empty else [public_item(it) for it in items],
        "oversized": [] if empty else oversized,
        "summary": build_summary(items, oversized, empty=empty),
        "report": build_report(empty=empty),
        "scan": build_scan(),
    }


def format_size(value: Optional[int]) -> str:
    if value is None:
        return "–"
    n = abs(int(value))
    sign = "-" if int(value) < 0 else ""
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    idx, amount = 0, float(n)
    while amount >= 1024 and idx < len(units) - 1:
        amount /= 1024.0
        idx += 1
    unit = units[idx]
    if unit in ("TB", "PB"):
        text = ("%.2f" % amount).rstrip("0").rstrip(".")
    elif unit == "B" or amount >= 100:
        text = "%.0f" % amount
    else:
        text = "%.1f" % amount
        if text.endswith(".0"):
            text = text[:-2]
    return "%s%s %s" % (sign, text, unit)


def format_ago(ts: Optional[int], now: int = NOW) -> str:
    if ts is None:
        return "never"
    days = max(0, now - int(ts)) // 86400
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 7:
        return "%d days ago" % days
    if days < 60:
        weeks = max(1, days // 7)
        return "1 week ago" if weeks == 1 else "%d weeks ago" % weeks
    months = _months_between(int(ts), now) or 1
    if months < 24:
        return "1 month ago" if months == 1 else "%d months ago" % months
    years = months // 12
    return "1 year ago" if years == 1 else "%d years ago" % years


def _months_between(ts: int, now: int) -> int:
    start = datetime.fromtimestamp(ts, tz=timezone.utc)
    end = datetime.fromtimestamp(now, tz=timezone.utc)
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(months, 0)


def format_day(ts: Optional[int]) -> str:
    if ts is None:
        return "–"
    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    return "%d %s" % (dt.day, dt.strftime("%b %Y"))
