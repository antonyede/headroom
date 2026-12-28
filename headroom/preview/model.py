"""Join preview fixtures into the design-preview view model."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

NOW = int(datetime(2026, 12, 27, 19, 0, tzinfo=timezone.utc).timestamp())
GiB = 1024 ** 3
DAY = 86400

TYPICAL_BITRATE_MBPS = {
    "480p": 4.0, "576p": 5.0, "720p": 6.0, "1080p": 8.0, "2160p": 22.0,
}
OVERSIZED_RATIO = 2.0
OVERSIZED_MIN_SAVINGS = 5 * GiB
GRACE_DAYS = 60
ACTIVE_DAYS = 365
INACTIVE_DAYS = 182
ABANDON_DAYS = 90
SUGGEST_AT = 0.50
PLAN_CAP_GB = 2000
FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
_CACHE = {}  # type: Dict[str, Any]

DEFAULT_LINKS = {
    "radarr_url": "https://radarr.example",
    "sonarr_url": "https://sonarr.example",
    "plex_url": "https://plex.example",
    "plex_server_id": "preview",
    "tautulli_url": "https://tautulli.example",
    "transmission_url": "https://transmission.example",
}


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


def _rating_value(ratings: Any) -> Optional[float]:
    if not isinstance(ratings, dict):
        return None
    for key in ("value",):
        if ratings.get(key) not in (None, ""):
            return float(ratings[key])
    for key in ("tmdb", "imdb", "tvdb"):
        block = ratings.get(key)
        if isinstance(block, dict) and block.get("value") not in (None, ""):
            return float(block["value"])
    return None


def _complete(row: Dict) -> bool:
    status = str(row.get("watched_status") or "")
    if status == "1":
        return True
    try:
        return float(row.get("percent_complete") or 0) >= 90
    except (TypeError, ValueError):
        return False


def _inactive_names() -> set:
    names = set()
    for row in _rows("get_users_table.json"):
        seen = parse_ts(row.get("last_seen"))
        name = row.get("friendly_name") or row.get("username") or ""
        if name and (seen is None or seen < NOW - INACTIVE_DAYS * DAY):
            names.add(name)
    return names


def _seed_info(item_id: str) -> Optional[Dict]:
    raw = (_load("seeding.json") or {}).get(item_id)
    if not raw:
        return None
    required = int(raw.get("required_days") or 0)
    seeded = int(raw.get("seeded_days") or 0)
    left = max(required - seeded, 0)
    return {
        "tracker": raw.get("tracker") or "",
        "required_days": required,
        "seeded_days": seeded,
        "days_left": left,
        "held": required > 0 and seeded < required,
    }


def _viewer_rows(plays: List[Dict], inactive: set, kind: str,
                 episode_limit: Optional[int] = None) -> Tuple[Optional[int], int, List[Dict], bool]:
    viewers_map = {}  # type: Dict[str, Dict]
    episodes = {}  # type: Dict[str, set]
    last = None  # type: Optional[int]
    completed = False
    for row in plays:
        name = row.get("friendly_name") or row.get("user") or ""
        ts = parse_ts(row.get("date"))
        if not name or ts is None:
            continue
        last = ts if last is None else max(last, ts)
        slot = viewers_map.setdefault(name, {"plays": 0, "last_watched_ts": ts})
        slot["plays"] += 1
        slot["last_watched_ts"] = max(slot["last_watched_ts"], ts)
        if _complete(row):
            completed = True
        if kind == "season" and row.get("media_index") not in (None, ""):
            episodes.setdefault(name, set()).add(str(row["media_index"]))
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
            "inactive": name in inactive,
        })
    viewers.sort(key=lambda v: (-v["plays"], v["name"]))
    return last, len(plays), viewers, completed


def _favourite(plays: int, viewers: List[Dict], rewatched: bool) -> bool:
    return plays >= 2 or len(viewers) >= 2 or rewatched


def _never_unlikelihood(rating: Optional[float], added_ts: int) -> float:
    """Unwatched titles age in. Low ratings cross first, high ratings later."""
    age = max(0, (NOW - int(added_ts)) // DAY)
    if rating is not None and rating <= 5.5:
        # At the end of the 60-day grace this is already at the suggest line.
        value = 0.50 + max(0, age - GRACE_DAYS) / 500.0
    elif rating is not None and rating >= 7.5:
        # Crosses the suggest line at about 18 months.
        value = age / 1096.0
    else:
        # Mid-rated and unrated copies cross a few months after the grace.
        value = age / 300.0
    return min(0.95, value)


def _watched_unlikelihood(days: int, favourite: bool, watched_once: bool) -> float:
    if favourite:
        # Kept longer: reaches the suggest line at about two years.
        return min(0.84, days / 1460.0)
    if watched_once:
        return min(0.96, 0.20 + days / 400.0)
    return min(0.80, 0.15 + days / 500.0)


def _unlikelihood(never: bool, rating: Optional[float], last_ts: Optional[int],
                  added_ts: int, plays: int, viewers: List[Dict],
                  favourite: bool, completed_once: bool, inactive_only: bool,
                  abandoned: bool) -> float:
    if abandoned:
        value = 0.90
    elif never:
        value = _never_unlikelihood(rating, added_ts)
    else:
        days = max(0, (NOW - int(last_ts or NOW)) // DAY)
        watched_once = completed_once or (plays == 1 and len(viewers) == 1)
        value = _watched_unlikelihood(days, favourite, watched_once and not favourite)
    if inactive_only and not never:
        value = max(value, 0.86)
    return round(min(1.0, max(0.0, value)), 4)


def _season_unlikelihood(season: Dict, rating: Optional[float],
                        show_favourite: bool = False) -> float:
    viewers = season.get("viewers") or []
    favourite = show_favourite or bool(season.get("_favourite"))
    if season.get("last_watched_ts") is None:
        if favourite:
            days = max(0, (NOW - int(season["added_ts"])) // DAY)
            return _watched_unlikelihood(days, True, False)
        return _never_unlikelihood(rating, season["added_ts"])
    days = max(0, (NOW - int(season["last_watched_ts"])) // DAY)
    watched_once = (not favourite) and len(viewers) == 1
    value = _watched_unlikelihood(days, favourite, watched_once)
    if viewers and all(v.get("inactive") for v in viewers):
        value = max(value, 0.86)
    return value


def _show_unlikelihood(seasons: List[Dict], rating: Optional[float], never: bool,
                       abandoned: bool, inactive_only: bool,
                       fallback: float, show_favourite: bool = False) -> float:
    if abandoned:
        return 0.90
    if never:
        added = min([s["added_ts"] for s in seasons] or [NOW])
        return round(_never_unlikelihood(rating, added), 4)
    past = [s for s in seasons if s.get("default")]
    if not past:
        value = fallback
    else:
        # The default action deletes past seasons, so rank from those.
        value = min(_season_unlikelihood(s, rating, show_favourite) for s in past)
    if inactive_only:
        value = max(value, 0.86)
    return round(min(1.0, max(0.0, value)), 4)


def _day_phrase(ts: Optional[int]) -> str:
    if ts is None:
        return "an unknown date"
    return format_day(ts)


def build_library() -> Dict:
    inactive = _inactive_names()
    flags = _load("preview_flags.json")
    kept = set(flags.get("kept") or [])
    no_poster = set(flags.get("no_poster") or [])
    season_quality = flags.get("season_quality") or {}
    history = _rows("get_history.json")

    movie_plays = {}  # type: Dict[str, List[Dict]]
    show_plays = {}  # type: Dict[str, List[Dict]]
    season_plays = {}  # type: Dict[str, List[Dict]]
    for row in history:
        if row.get("media_type") == "movie":
            key = _norm(row.get("title") or "") + "|" + str(row.get("year") or "")
            movie_plays.setdefault(key, []).append(row)
        elif row.get("media_type") == "episode":
            show = _norm(row.get("grandparent_title") or "")
            show_plays.setdefault(show, []).append(row)
            season_plays.setdefault(show + "|" + str(row.get("parent_media_index") or ""), []).append(row)

    movie_media = {_norm(r["title"]) + "|" + str(r.get("year") or ""): r
                   for r in _rows("get_library_media_info_movies.json")}
    show_media = {_norm(r["title"]): r for r in _rows("get_library_media_info_shows.json")}
    show_key_title = {str(r["rating_key"]): r["title"]
                      for r in _rows("get_library_media_info_shows.json")}
    season_media = {}
    for row in _rows("get_library_media_info_seasons.json"):
        show = show_key_title.get(str(row.get("parent_rating_key") or ""), "")
        season_media[_norm(show) + "|" + str(row.get("media_index") or "")] = row

    entries = []
    oversized_src = []

    for movie in _load("radarr_movies.json"):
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
        plays = movie_plays.get(key) or []
        last, play_count, viewers, completed = _viewer_rows(plays, inactive, "movie")
        added = parse_ts(media.get("added_at")) or parse_ts(movie.get("added")) or NOW
        size = int(file_info.get("size") or movie.get("sizeOnDisk") or 0)
        runtime = int(movie.get("runtime") or 0)
        rating = _rating_value(movie.get("ratings"))
        never = last is None
        favourite = _favourite(play_count, viewers, False)
        inactive_only = bool(viewers) and all(v["inactive"] for v in viewers)
        completed_once = completed and play_count == 1 and len(viewers) == 1
        unlikely = _unlikelihood(never, rating, last, added, play_count, viewers,
                                 favourite, completed_once, inactive_only, False)
        seed = _seed_info(item_id)
        held = bool(seed and seed["held"])
        grace = added > NOW - GRACE_DAYS * DAY
        is_kept = item_id in kept
        deletable = not held
        suggested = deletable and (not grace) and unlikely >= SUGGEST_AT
        if held:
            status = "held"
        elif suggested:
            status = "suggested"
        else:
            status = "later"
        reclaim = size if deletable else 0
        rank_bytes = 0 if held else size
        entry = {
            "id": item_id, "kind": "movie", "title": movie["title"],
            "year": int(movie.get("year") or 0), "bytes": size,
            "reclaim_bytes": reclaim if status != "held" else 0,
            "score": int(rank_bytes * unlikely),
            "unlikelihood": unlikely, "status": status, "kept": is_kept,
            "summary": "", "why": [], "badges": [],
            "rating": rating, "never": never, "last_watched_ts": last,
            "added_ts": added, "viewers": viewers, "seeding": seed,
            "manager": "Radarr", "monitored": bool(movie.get("monitored")),
            "quality": quality_label(quality, res),
            "codec": str(media_info.get("videoCodec") or media.get("video_codec") or "").upper(),
            "path": home_path(movie.get("path") or ""), "episodes": None,
            "poster_key": None if item_id in no_poster else item_id,
            "links_src": {
                "tmdb": movie.get("tmdbId"),
                "rating_key": media.get("rating_key"),
                "torrent": seed is not None,
            },
            "_runtime_min": runtime, "_resolution": res,
            "_plays": play_count, "_favourite": favourite,
            "_inactive_only": inactive_only, "_grace": grace,
            "_completed_once": completed_once,
        }
        entry["summary"] = _movie_summary(entry)
        entry["why"] = _movie_why(entry)
        entry["badges"] = _badges(entry, favourite, inactive_only, False, False, grace)
        entries.append(entry)
        oversized_src.append(entry)

    for series in _load("sonarr_series.json"):
        show_id = "show-%s" % series["id"]
        title = series["title"]
        plays = show_plays.get(_norm(title)) or []
        last, play_count, viewers, _completed = _viewer_rows(plays, inactive, "show")
        # Show viewer episode counts are filled after seasons are built.
        rating = _rating_value(series.get("ratings"))
        show_status = "continuing" if series.get("status") == "continuing" else "ended"
        media_show = show_media.get(_norm(title)) or {}
        added_show = parse_ts(media_show.get("added_at")) or parse_ts(series.get("added")) or NOW
        never = last is None
        rewatched = _show_rewatched(plays)
        favourite = len(viewers) >= 2 or rewatched
        inactive_only = bool(viewers) and all(v["inactive"] for v in viewers)
        abandoned = False  # decided after on-disk episode counts are known
        active_viewers = _active_viewers(plays, inactive)
        seasons = []
        runtime = int(series.get("runtime") or 0)
        for season in series.get("seasons") or []:
            stats = season.get("statistics") or {}
            files = int(stats.get("episodeFileCount") or 0)
            size = int(stats.get("sizeOnDisk") or 0)
            number = int(season.get("seasonNumber") or 0)
            if number <= 0 or files <= 0 or size <= 0:
                continue
            season_id = "season-%s-%s" % (series["id"], number)
            media = season_media.get(_norm(title) + "|" + str(number)) or {}
            qinfo = season_quality.get(season_id) or {}
            res = resolution_label(qinfo.get("resolution") or media.get("video_resolution"))
            s_plays = season_plays.get(_norm(title) + "|" + str(number)) or []
            s_last, s_count, s_viewers, _s_done = _viewer_rows(
                s_plays, inactive, "season", files)
            added = parse_ts(media.get("added_at")) or added_show
            airing = bool(stats.get("nextAiring")) or (
                stats.get("episodeCount") is not None
                and stats.get("totalEpisodeCount") is not None
                and int(stats.get("episodeCount")) < int(stats.get("totalEpisodeCount")))
            seasons.append({
                "id": season_id, "number": number, "bytes": size, "episodes": files,
                "role": "past", "weight": 1.0, "selectable": True, "default": False,
                "seeding": _seed_info(season_id),
                "note": "", "viewers": s_viewers, "last_watched_ts": s_last,
                "added_ts": added,
                "quality": qinfo.get("quality") or ("WEB-DL %s" % res),
                "_airing": airing, "_plays": s_count, "_resolution": res,
                "_runtime_min": runtime * files,
                "_favourite": len(s_viewers) >= 2 or _show_rewatched(s_plays),
                "_never": s_last is None,
                "_once": s_last is not None and len(s_viewers) == 1 and not _show_rewatched(s_plays),
            })

        on_disk_episodes = sum(s["episodes"] for s in seasons)
        abandoned = _abandoned(plays, last, on_disk_episodes)
        _assign_roles(seasons, plays, active_viewers, abandoned, never,
                      show_status, inactive_only)
        is_kept = show_id in kept
        grace_show = False
        for season in seasons:
            held = bool(season["seeding"] and season["seeding"]["held"])
            grace = season["added_ts"] > NOW - GRACE_DAYS * DAY
            grace_show = grace_show or grace
            season["selectable"] = not held
            season["default"] = (
                season["role"] == "past" and season["weight"] >= 1
                and season["selectable"] and not grace
            )
            season["note"] = _season_note(season, active_viewers)
            oversized_src.append({
                "id": season["id"], "kind": "season", "title": title,
                "subtitle": "Season %d" % season["number"],
                "year": int(series.get("year") or 0), "bytes": season["bytes"],
                "quality": season["quality"],
                "never": season["_never"], "_plays": season["_plays"],
                "_once": season["_once"],
                "_favourite": season["_favourite"] or favourite,
                "viewers": season["viewers"],
                "poster_key": None if show_id in no_poster else show_id,
                "links_src": {
                    "slug": series.get("titleSlug"),
                    "rating_key": media_show.get("rating_key"),
                    "torrent": season["seeding"] is not None,
                },
                "_runtime_min": season["_runtime_min"],
                "_resolution": season["_resolution"],
                "summary": "",
                "codec": (season_quality.get(season["id"]) or {}).get("codec") or "",
                "episodes": season["episodes"],
                "last_watched_ts": season["last_watched_ts"],
            })

        fallback = _unlikelihood(
            never, rating, last, added_show, play_count, viewers, favourite,
            False, inactive_only, abandoned)
        unlikely = _show_unlikelihood(
            seasons, rating, never, abandoned, inactive_only, fallback, favourite)
        default_bytes = sum(s["bytes"] for s in seasons if s["default"])
        deletable_bytes = sum(s["bytes"] for s in seasons if s["selectable"])
        rank_bytes = sum(int(s["bytes"] * s["weight"]) for s in seasons if s["selectable"])
        any_hold = any(s["seeding"] and s["seeding"]["held"] for s in seasons)
        all_blocked = bool(seasons) and deletable_bytes == 0
        if all_blocked and any_hold:
            status = "held"
        elif default_bytes > 0 and unlikely >= SUGGEST_AT:
            status = "suggested"
        elif default_bytes == 0 and deletable_bytes > 0:
            status = "protected"
        else:
            status = "later"
        # A show whose only past seasons are inside the 60-day grace is later.
        if status == "suggested" and default_bytes == 0:
            status = "later"
        if default_bytes > 0:
            reclaim = default_bytes
        elif deletable_bytes > 0 and status != "held":
            reclaim = deletable_bytes
        else:
            reclaim = 0
        seed_summary = _show_seed_summary(seasons)
        entry = {
            "id": show_id, "kind": "show", "title": title,
            "year": int(series.get("year") or 0),
            "bytes": sum(s["bytes"] for s in seasons),
            "reclaim_bytes": reclaim,
            "score": int(rank_bytes * unlikely),
            "unlikelihood": unlikely, "status": status, "kept": is_kept,
            "summary": "", "why": [], "badges": [],
            "rating": rating, "never": never, "last_watched_ts": last,
            "added_ts": min([s["added_ts"] for s in seasons] or [added_show]),
            "viewers": _show_viewers(seasons, viewers),
            "seeding": seed_summary,
            "manager": "Sonarr", "monitored": bool(series.get("monitored")),
            "quality": seasons[0]["quality"] if seasons else "",
            "codec": "",
            "path": home_path(series.get("path") or ""),
            "episodes": sum(s["episodes"] for s in seasons),
            "poster_key": None if show_id in no_poster else show_id,
            "links_src": {
                "slug": series.get("titleSlug"),
                "rating_key": media_show.get("rating_key"),
                "torrent": any(s["seeding"] for s in seasons),
            },
            "show_status": show_status,
            "seasons": [_public_season(s) for s in seasons],
            "_favourite": favourite, "_inactive_only": inactive_only,
            "_abandoned": abandoned, "_grace": grace_show,
            "_airing": any(s["_airing"] for s in seasons),
            "_active": [v["name"] for v in active_viewers],
            "_active_when": _active_when(plays, active_viewers),
            "_keeper": _keeper(active_viewers, seasons),
            "_plays": play_count,
        }
        entry["summary"] = _show_summary(entry)
        entry["why"] = _show_why(entry)
        entry["badges"] = _badges(entry, favourite, inactive_only, abandoned,
                                  entry["_airing"], grace_show)
        entries.append(entry)

    entries.sort(key=lambda e: (-e["score"], e["title"]))
    return {"entries": entries, "oversized_src": oversized_src}


def _show_rewatched(plays: List[Dict]) -> bool:
    seen = {}  # type: Dict[str, set]
    for row in plays:
        name = row.get("friendly_name") or row.get("user") or ""
        key = "%s|%s" % (row.get("parent_media_index"), row.get("media_index"))
        bucket = seen.setdefault(name, set())
        if key in bucket:
            return True
        bucket.add(key)
    return False


def _abandoned(plays: List[Dict], last: Optional[int], on_disk_episodes: int) -> bool:
    if not plays or last is None:
        return False
    if last > NOW - ABANDON_DAYS * DAY:
        return False
    episodes = set()
    for row in plays:
        episodes.add("%s|%s" % (row.get("parent_media_index"), row.get("media_index")))
    if on_disk_episodes and len(episodes) >= on_disk_episodes:
        return False
    return 0 < len(episodes) <= 3


def _active_when(plays: List[Dict], active: List[Dict]) -> Dict[str, int]:
    names = {v["name"] for v in active}
    latest = {}  # type: Dict[str, int]
    for row in plays:
        name = row.get("friendly_name") or row.get("user") or ""
        ts = parse_ts(row.get("date"))
        if name in names and ts is not None:
            latest[name] = max(latest.get(name, 0), ts)
    return latest


def _active_viewers(plays: List[Dict], inactive: set) -> List[Dict]:
    latest = {}  # type: Dict[str, Dict]
    for row in plays:
        name = row.get("friendly_name") or row.get("user") or ""
        ts = parse_ts(row.get("date")) or 0
        if not name or name in inactive:
            continue
        if ts < NOW - ACTIVE_DAYS * DAY:
            continue
        try:
            season = int(row.get("parent_media_index"))
            episode = int(row.get("media_index"))
        except (TypeError, ValueError):
            continue
        slot = latest.get(name)
        if slot is None or (season, episode, ts) >= (slot["season"], slot["episode"], slot["ts"]):
            latest[name] = {
                "name": name, "season": season, "episode": episode, "ts": ts,
                "complete": _complete(row),
            }
    # Highest season each active viewer reached, and whether that season looks finished
    # is decided later against episode counts.
    out = []
    by_user_season = {}  # type: Dict[str, Dict[int, set]]
    completed = {}  # type: Dict[str, Dict[int, set]]
    for row in plays:
        name = row.get("friendly_name") or row.get("user") or ""
        if name not in latest:
            continue
        try:
            season = int(row.get("parent_media_index"))
            episode = int(row.get("media_index"))
        except (TypeError, ValueError):
            continue
        by_user_season.setdefault(name, {}).setdefault(season, set()).add(episode)
        if _complete(row):
            completed.setdefault(name, {}).setdefault(season, set()).add(episode)
    for name, slot in latest.items():
        out.append({
            "name": name, "season": slot["season"],
            "episodes": by_user_season.get(name, {}).get(slot["season"], set()),
            "completed": completed.get(name, {}).get(slot["season"], set()),
        })
    return out


def _keeper(active: List[Dict], seasons: List[Dict]) -> Optional[Dict]:
    """The active viewer whose place is furthest back keeps the current season."""
    if not active or not seasons:
        return None
    counts = {s["number"]: s["episodes"] for s in seasons}
    on_disk = set(counts)
    chosen = None
    for viewer in active:
        finished = (counts.get(viewer["season"], 0) > 0
                    and len(viewer["completed"]) >= counts.get(viewer["season"], 0))
        unfinished = (len(viewer["episodes"]) < counts.get(viewer["season"], 10 ** 6)
                      or not finished)
        current = viewer["season"] if unfinished else viewer["season"] + 1
        if chosen is None or current < chosen["current"]:
            chosen = {"name": viewer["name"], "current": current}
    if chosen is None:
        return None
    if not any(number >= chosen["current"] for number in on_disk):
        return None
    return chosen


def _assign_roles(seasons: List[Dict], plays: List[Dict], active: List[Dict],
                  abandoned: bool, never: bool, show_status: str,
                  inactive_only: bool) -> None:
    if not seasons:
        return
    numbers = [s["number"] for s in seasons]
    last_play = None
    for row in plays:
        ts = parse_ts(row.get("date"))
        if ts is not None:
            last_play = ts if last_play is None else max(last_play, ts)
    idle = last_play is None or last_play < NOW - ACTIVE_DAYS * DAY
    lapsed = (show_status == "ended" and idle) or abandoned or never or inactive_only

    if lapsed or not active:
        if show_status == "continuing" and idle and not never and not abandoned and not inactive_only:
            # Continuing and idle: keep a current/future band, weighted down.
            furthest = 0
            finished_furthest = True
            counts = {s["number"]: s["episodes"] for s in seasons}
            reached = {}  # type: Dict[int, set]
            for row in plays:
                try:
                    season = int(row.get("parent_media_index"))
                    episode = int(row.get("media_index"))
                except (TypeError, ValueError):
                    continue
                reached.setdefault(season, set()).add(episode)
                furthest = max(furthest, season)
            if furthest:
                finished_furthest = len(reached.get(furthest) or []) >= counts.get(furthest, 0)
            current = furthest if furthest and not finished_furthest else furthest + 1
            for season in seasons:
                if season["number"] < current:
                    season["role"], season["weight"] = "past", 1.0
                elif season["number"] == current:
                    season["role"], season["weight"] = "current", 0.25
                else:
                    season["role"], season["weight"] = "future", 0.25
            return
        for season in seasons:
            season["role"], season["weight"] = "past", 1.0
        return

    currents = []
    counts = {s["number"]: s["episodes"] for s in seasons}
    for viewer in active:
        finished = len(viewer["completed"]) >= counts.get(viewer["season"], 0) and counts.get(viewer["season"], 0) > 0
        # Unfinished if the viewer has not completed every episode of that season.
        unfinished = len(viewer["episodes"]) < counts.get(viewer["season"], 10 ** 6) or not finished
        current = viewer["season"] if unfinished else viewer["season"] + 1
        currents.append(current)
    low, high = min(currents), max(currents)
    for season in seasons:
        if season["number"] < low:
            season["role"], season["weight"] = "past", 1.0
        elif season["number"] > high:
            season["role"], season["weight"] = "future", 0.0
        else:
            season["role"], season["weight"] = "current", 0.0
        if season["_airing"] and season["role"] == "past":
            season["role"], season["weight"] = "current", 0.0
    # If the next season is not on disk, seasons stay past only when they are
    # before every active viewer's current number. Nothing else to do.
    _ = numbers


def _season_note(season: Dict, active: List[Dict]) -> str:
    seed = season.get("seeding")
    if seed and seed["held"]:
        return "Seeding on %s, %d days left" % (seed["tracker"], seed["days_left"])
    if season["role"] == "current":
        names = [v["name"] for v in active if v["season"] == season["number"]
                 or v["season"] + 1 == season["number"]]
        if season["_airing"]:
            return "Still airing"
        if names:
            return "%s is here" % names[0]
        if season["weight"] < 1:
            return "Current season, kept while the show is quiet"
        return "Current season"
    if season["role"] == "future":
        return "Later season"
    if season["last_watched_ts"] is None:
        return "Past: never watched"
    return "Past: everyone is done with it"


def _public_season(season: Dict) -> Dict:
    return {k: v for k, v in season.items() if not k.startswith("_")}


def _show_viewers(seasons: List[Dict], fallback: List[Dict]) -> List[Dict]:
    merged = {}  # type: Dict[str, Dict]
    for season in seasons:
        for viewer in season["viewers"]:
            slot = merged.get(viewer["name"])
            if slot is None:
                merged[viewer["name"]] = dict(viewer)
                merged[viewer["name"]]["episodes"] = viewer["episodes"] or 0
            else:
                slot["plays"] += viewer["plays"]
                slot["episodes"] = (slot["episodes"] or 0) + (viewer["episodes"] or 0)
                slot["last_watched_ts"] = max(slot["last_watched_ts"], viewer["last_watched_ts"])
    if not merged:
        return fallback
    viewers = list(merged.values())
    viewers.sort(key=lambda v: (-v["plays"], v["name"]))
    return viewers


def _show_seed_summary(seasons: List[Dict]) -> Optional[Dict]:
    holds = [s["seeding"] for s in seasons if s.get("seeding")]
    if not holds:
        return None
    held = [h for h in holds if h["held"]]
    pick = max(held or holds, key=lambda h: h["days_left"])
    return dict(pick)


def _badges(entry: Dict, favourite: bool, inactive_only: bool, abandoned: bool,
            airing: bool, grace: bool) -> List[Dict]:
    badges = []
    if favourite and not inactive_only:
        badges.append({"key": "favourite", "label": "Favourite"})
    if abandoned:
        badges.append({"key": "abandoned", "label": "Abandoned"})
    if inactive_only:
        badges.append({"key": "inactive", "label": "Inactive viewer"})
    rating = entry.get("rating")
    if entry.get("never") and rating is not None and rating <= 5.5:
        badges.append({"key": "low_rated", "label": "Low rated"})
    if entry.get("never") and rating is not None and rating >= 7.5:
        badges.append({"key": "high_rated", "label": "Well rated"})
    if entry.get("seeding"):
        badges.append({"key": "seeding", "label": "Seeding"})
    if grace:
        badges.append({"key": "new", "label": "Recently added"})
    if entry.get("never"):
        badges.append({"key": "never", "label": "Never watched"})
    elif entry.get("_completed_once") or (
            entry.get("kind") == "movie" and entry.get("_plays") == 1):
        badges.append({"key": "watched_once", "label": "Watched once"})
    if airing:
        badges.append({"key": "airing", "label": "Airing"})
    return badges


def _movie_summary(entry: Dict) -> str:
    if entry["status"] == "held" and entry.get("seeding"):
        return "Seeding on %s, %d days left" % (
            entry["seeding"]["tracker"], entry["seeding"]["days_left"])
    if entry["never"]:
        if entry.get("rating") is not None:
            return "Never watched, rated %.1f" % entry["rating"]
        return "Never watched"
    if entry.get("_plays") == 1:
        return "Watched once, %s" % format_ago(entry["last_watched_ts"])
    names = ", ".join(v["name"] for v in entry["viewers"][:2])
    return "Watched by %s, %s" % (names, format_ago(entry["last_watched_ts"]))


def _show_summary(entry: Dict) -> str:
    past = [s for s in entry["seasons"] if s["default"]]
    if entry["status"] == "held":
        return "Seeding holds every season that could be removed"
    if entry["kept"]:
        return "On the keep list"
    if entry.get("_abandoned"):
        return "Abandoned after a few episodes"
    if entry["never"]:
        if entry.get("rating") is not None:
            return "Never watched, rated %.1f" % entry["rating"]
        return "Never watched"
    if past:
        watched = [s["last_watched_ts"] for s in past if s["last_watched_ts"]]
        when = max(watched) if watched else None
        label = "past season" if len(past) == 1 else "past seasons"
        if when is None:
            return "%d %s, never watched" % (len(past), label)
        return "%d %s, last watched %s" % (len(past), label, format_ago(when))
    if entry["never"]:
        return "Never watched, rated %.1f" % entry["rating"] if entry.get("rating") else "Never watched"
    return "No past seasons to clean up"


def _movie_why(entry: Dict) -> List[str]:
    lines = []
    if entry["never"]:
        lines.append("Nobody has played %s." % entry["title"])
        if entry.get("rating") is not None and entry["rating"] <= 5.5:
            lines.append("It is rated %.1f and was added on %s, so an unwatched copy comes up soon after the settling period." % (
                entry["rating"], _day_phrase(entry["added_ts"])))
        elif entry.get("rating") is not None and entry["rating"] >= 7.5:
            lines.append("It is rated %.1f and was added on %s, so an unwatched copy waits much longer before it is suggested." % (
                entry["rating"], _day_phrase(entry["added_ts"])))
        else:
            lines.append("It was added on %s, and an unwatched copy of this rating comes up after a few months." % (
                _day_phrase(entry["added_ts"])))
    elif entry.get("_plays") == 1 and entry["viewers"]:
        lines.append("%s watched it once, finishing on %s." % (
            entry["viewers"][0]["name"], _day_phrase(entry["last_watched_ts"])))
    elif entry["viewers"]:
        names = [v["name"] for v in entry["viewers"][:2]]
        if len(names) == 1:
            lines.append("%s has played it, most recently on %s." % (
                names[0], _day_phrase(entry["last_watched_ts"])))
        else:
            lines.append("%s have played it, most recently on %s." % (
                " and ".join(names), _day_phrase(entry["last_watched_ts"])))
    if entry.get("_favourite") and not entry.get("_inactive_only"):
        lines.append("It is a favourite, so it is kept longer than something watched once, and only comes up after a much longer quiet spell.")
    if entry.get("_inactive_only"):
        lines.append("The only person who watched it has not used Plex for more than six months.")
    if entry.get("_grace"):
        lines.append("It was added on %s, inside the 60-day settling period." % _day_phrase(entry["added_ts"]))
    if entry["status"] == "held" and entry.get("seeding"):
        lines.append("It is still inside the seed time for %s, with %d days left." % (
            entry["seeding"]["tracker"], entry["seeding"]["days_left"]))
    if entry["kept"]:
        lines.append("It is on the keep list.")
    if entry["status"] == "suggested":
        lines.append("The space it uses and the low chance of another watch put it on the suggested list.")
    elif entry["status"] == "later" and not entry["kept"] and not entry.get("_grace"):
        lines.append("It can still be removed, but it is more likely to be watched again.")
    return lines[:4] if len(lines) >= 2 else (lines + ["This is sample library data."])[:4]


def _show_why(entry: Dict) -> List[str]:
    lines = []
    past = [s for s in entry["seasons"] if s["default"]]
    past_label = "past season" if len(past) == 1 else "past seasons"
    if entry["never"]:
        lines.append("Nobody has played %s, so every season on disk can be cleaned up." % entry["title"])
        if entry.get("rating") is not None and entry["rating"] <= 5.5:
            lines.append("It is rated %.1f, so the unwatched seasons come up sooner." % entry["rating"])
        elif entry.get("rating") is not None and entry["rating"] >= 7.5:
            lines.append("It is rated %.1f, so the unwatched seasons wait longer." % entry["rating"])
    elif entry.get("_abandoned"):
        who = entry["viewers"][0]["name"] if entry["viewers"] else "Someone"
        lines.append("%s watched only a few episodes and stopped on %s, so the whole show is a candidate." % (
            who, _day_phrase(entry["last_watched_ts"])))
    elif entry.get("_keeper"):
        name = entry["_keeper"]["name"]
        when = (entry.get("_active_when") or {}).get(name) or entry["last_watched_ts"]
        lines.append("%s last watched it on %s, so the current and later seasons stay." % (
            name, _day_phrase(when)))
    elif entry.get("_active"):
        name = entry["_active"][0]
        when = (entry.get("_active_when") or {}).get(name) or entry["last_watched_ts"]
        lines.append("%s last watched it on %s." % (name, _day_phrase(when)))
    elif entry["last_watched_ts"]:
        lines.append("The last play was on %s." % _day_phrase(entry["last_watched_ts"]))
    if past and entry.get("_active"):
        watched = [s["last_watched_ts"] for s in past if s["last_watched_ts"]]
        if watched:
            lines.append("The default clean-up would remove %d %s, last watched on %s." % (
                len(past), past_label, _day_phrase(max(watched))))
        else:
            lines.append("The default clean-up would remove %d %s that nobody has watched." % (
                len(past), past_label))
    elif past and not entry["never"] and not entry.get("_abandoned"):
        lines.append("%d %s can be removed by the default clean-up." % (
            len(past), past_label))
    if entry.get("show_status") == "continuing" and not entry.get("_active") and not entry["never"] and not entry.get("_abandoned"):
        lines.append("The show is still continuing, and nobody has watched it for a year, so later seasons are only weighted lightly.")
    if entry.get("show_status") == "ended" and not entry.get("_active") and not entry["never"] and not entry.get("_abandoned"):
        lines.append("The show has ended and nobody has watched it for a year, so earlier protection has lapsed.")
    if entry.get("_inactive_only"):
        lines.append("The only people who watched it have not used Plex for more than six months.")
    held = [s for s in entry["seasons"] if s.get("seeding") and s["seeding"]["held"]]
    if held:
        lines.append("Season %d is still seeding on %s, with %d days left." % (
            held[0]["number"], held[0]["seeding"]["tracker"], held[0]["seeding"]["days_left"]))
    if entry["kept"]:
        lines.append("The show is on the keep list, so it is left out of suggestions until it is unkept.")
    elif entry["status"] == "suggested":
        lines.append("The space those seasons free, and the low chance they will be watched again, put the show on the suggested list.")
    elif entry["status"] == "later":
        lines.append("It can still be removed, but the past seasons are recent enough, or familiar enough, that another watch is still likely.")
    if len(lines) < 2:
        lines.append("The ranking uses the space the default clean-up would free and how likely those seasons are to be watched again.")
    return lines[:4]


def public_entry(entry: Dict) -> Dict:
    skip = {"links_src", "poster_key"}
    return {k: v for k, v in entry.items() if not k.startswith("_") and k not in skip}


def build_oversized(library: Optional[Dict] = None) -> List[Dict]:
    if library is None:
        library = build_library()
    out = []
    for item in library["oversized_src"]:
        if item.get("_favourite"):
            continue
        if item.get("kind") == "season":
            if not item.get("never") and not item.get("_once"):
                continue
        else:
            plays = int(item.get("_plays") or 0)
            if not item.get("never") and plays != 1:
                continue
        if item.get("kind") == "season" and len(item.get("viewers") or []) > 1:
            continue
        runtime = int(item["_runtime_min"])
        resolution = item["_resolution"]
        typical = typical_bytes(runtime, resolution)
        size = int(item["bytes"])
        savings = size - typical
        if typical > 0 and size >= OVERSIZED_RATIO * typical and savings >= OVERSIZED_MIN_SAVINGS:
            row = {
                "id": item["id"], "kind": item["kind"], "title": item["title"],
                "subtitle": item.get("subtitle") or str(item.get("year") or ""),
                "year": item.get("year"), "bytes": size,
                "quality": item.get("quality"), "never": item.get("never"),
                "typical_bytes": typical, "ratio": round(size / float(typical), 2),
                "savings_bytes": savings, "resolution": resolution,
                "bitrate_mbps": bitrate_mbps(size, runtime), "runtime_min": runtime,
                "poster_key": item.get("poster_key"),
                "links_src": item.get("links_src") or {},
                "summary": _oversized_summary(item, savings),
                "codec": item.get("codec") or "",
                "episodes": item.get("episodes"),
                "last_watched_ts": item.get("last_watched_ts"),
                "viewers": item.get("viewers") or [],
            }
            out.append(row)
    out.sort(key=lambda it: it["savings_bytes"], reverse=True)
    return out


def _oversized_summary(item: Dict, savings: int) -> str:
    if item.get("never"):
        watch = "Never watched"
    else:
        watch = "Watched once"
    return "%s, about %s over a typical copy" % (watch, format_size(savings))


def build_summary(entries: Optional[List[Dict]] = None,
                  oversized: Optional[List[Dict]] = None,
                  empty: bool = False) -> Dict:
    if entries is None:
        entries = build_library()["entries"]
    if oversized is None:
        oversized = build_oversized()
    quota = _load("quota.json")
    movies = sum(e["bytes"] for e in entries if e["kind"] == "movie")
    tv = sum(e["bytes"] for e in entries if e["kind"] == "show")
    suggested = [e for e in entries if e["status"] == "suggested" and not e.get("kept")]
    never = [e for e in suggested if e["never"]]
    held = [e for e in entries if e["status"] == "held"]
    summary = {
        "suggested_bytes": sum(e["reclaim_bytes"] for e in suggested),
        "suggested_count": len(suggested),
        "never_bytes": sum(e["reclaim_bytes"] for e in never),
        "never_count": len(never),
        "held_bytes": sum(e["bytes"] for e in held),
        "held_count": len(held),
        "oversized_bytes": sum(it["savings_bytes"] for it in oversized),
        "oversized_count": len(oversized),
        "categories": [
            {"key": "movies", "label": "Movies", "bytes": movies,
             "count": sum(1 for e in entries if e["kind"] == "movie")},
            {"key": "tv", "label": "TV Shows", "bytes": tv,
             "count": sum(len(e.get("seasons") or []) for e in entries if e["kind"] == "show")},
            {"key": "other", "label": "Downloads & other",
             "bytes": int(quota["other_bytes"]), "count": None},
            {"key": "junk", "label": "Junk & caches",
             "bytes": int(quota["junk_bytes"]), "count": None},
        ],
        "junk_bytes": int(quota["junk_bytes"]),
    }
    if empty:
        for key in ("suggested_bytes", "suggested_count", "never_bytes", "never_count",
                    "held_bytes", "held_count", "oversized_bytes", "oversized_count"):
            summary[key] = 0
    return summary


def build_tree(entries: Optional[List[Dict]] = None) -> Dict:
    if entries is None:
        entries = build_library()["entries"]
    quota = build_quota()
    movies = [e for e in entries if e["kind"] == "movie"]
    shows = [e for e in entries if e["kind"] == "show"]
    summary = build_summary(entries, [])
    cats = {c["key"]: c["bytes"] for c in summary["categories"]}
    return {
        "name": "Used", "bytes": quota["used"], "total": quota["total"],
        "free": quota["free"],
        "children": [
            {"key": "movies", "name": "Movies", "bytes": cats["movies"],
             "children": [{"id": e["id"], "name": e["title"], "bytes": e["bytes"]}
                          for e in sorted(movies, key=lambda e: -e["bytes"])]},
            {"key": "tv", "name": "TV Shows", "bytes": cats["tv"],
             "children": [{
                 "id": e["id"], "name": e["title"], "bytes": e["bytes"],
                 "children": [{"id": s["id"], "name": "Season %d" % s["number"],
                               "bytes": s["bytes"]} for s in e["seasons"]],
             } for e in sorted(shows, key=lambda e: -e["bytes"])]},
            {"key": "other", "name": "Downloads & torrents", "bytes": cats["other"]},
            {"key": "junk", "name": "Junk & caches", "bytes": cats["junk"]},
        ],
    }


def plan(target_bytes: int, exclude_ids: Optional[List[str]] = None,
         entries: Optional[List[Dict]] = None,
         keep_ids: Optional[List[str]] = None) -> Dict:
    exclude = set(exclude_ids or [])
    if entries is None:
        entries = build_library()["entries"]
    if keep_ids is None:
        kept = {e["id"] for e in entries if e.get("kept")}
    else:
        kept = set(keep_ids)
    candidates = [e for e in entries
                  if e["status"] == "suggested" and e["id"] not in exclude
                  and e["id"] not in kept and e["reclaim_bytes"] > 0]
    candidates.sort(key=lambda e: (-e["score"], e["id"]))
    available = sum(e["reclaim_bytes"] for e in candidates)
    picked = []
    total = 0
    for entry in candidates:
        if total >= target_bytes:
            break
        picked.append(entry)
        total += entry["reclaim_bytes"]
    # Drop the lowest-scoring picks that are not needed to still meet the target.
    for entry in sorted(picked, key=lambda e: (e["score"], e["id"])):
        if total - entry["reclaim_bytes"] >= target_bytes:
            picked.remove(entry)
            total -= entry["reclaim_bytes"]
    picked.sort(key=lambda e: (-e["score"], e["id"]))
    return {
        "target_bytes": target_bytes,
        "picked": [e["id"] for e in picked],
        "bytes": total,
        "met": total >= target_bytes,
        "available_bytes": available,
    }


def _id_list(value: Optional[str]) -> List[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def parse_plan_args(target_gb: Optional[str], exclude: Optional[str],
                    keep: Optional[str] = None, keep_present: bool = False
                    ) -> Tuple[Optional[int], Optional[List[str]], Optional[List[str]], Optional[str]]:
    if target_gb is None or str(target_gb).strip() == "":
        return None, None, None, "target_gb is required"
    try:
        value = float(str(target_gb).strip())
    except ValueError:
        return None, None, None, "target_gb must be a positive number"
    if value <= 0 or value > PLAN_CAP_GB:
        return None, None, None, "target_gb must be between 0 and %d" % PLAN_CAP_GB
    keep_ids = _id_list(keep) if keep_present else None
    return int(value * GiB), _id_list(exclude), keep_ids, None


def link_settings(cfg: Any = None) -> Dict[str, str]:
    links = dict(DEFAULT_LINKS)
    if cfg is None:
        return links
    for key in DEFAULT_LINKS:
        value = getattr(cfg, key, "") or ""
        if value:
            links[key] = value.rstrip("/")
    return links


def entry_links(entry: Dict, links: Dict[str, str]) -> List[Dict]:
    src = entry.get("links_src") or {}
    out = []
    if entry.get("kind") == "movie" and src.get("tmdb"):
        out.append({"app": "radarr", "label": "Radarr",
                    "url": "%s/movie/%s" % (links["radarr_url"], src["tmdb"])})
    if entry.get("kind") in ("show", "season") and src.get("slug"):
        out.append({"app": "sonarr", "label": "Sonarr",
                    "url": "%s/series/%s" % (links["sonarr_url"], src["slug"])})
    if src.get("rating_key"):
        out.append({
            "app": "plex", "label": "Plex",
            "url": "%s/web/index.html#!/server/%s/details?key=%%2Flibrary%%2Fmetadata%%2F%s" % (
                links["plex_url"], links["plex_server_id"], src["rating_key"]),
        })
        out.append({"app": "tautulli", "label": "Tautulli",
                    "url": "%s/info?rating_key=%s" % (links["tautulli_url"], src["rating_key"])})
    if src.get("torrent"):
        base = links["transmission_url"].rstrip("/")
        if not base.endswith("/transmission/web"):
            base = base + "/transmission/web/"
        out.append({"app": "transmission", "label": "Transmission", "url": base})
    return out


def decorate(entries: List[Dict], oversized: List[Dict], links: Dict[str, str],
             poster_for) -> Tuple[List[Dict], List[Dict]]:
    public = []
    for entry in entries:
        row = public_entry(entry)
        key = entry.get("poster_key")
        row["poster_url"] = poster_for(key) if key else None
        row["links"] = entry_links(entry, links)
        public.append(row)
    over = []
    for item in oversized:
        row = {k: v for k, v in item.items() if k not in ("poster_key", "links_src")}
        key = item.get("poster_key")
        row["poster_url"] = poster_for(key) if key else None
        kind = "show" if str(item["id"]).startswith("season-") else item["kind"]
        fake = {"kind": kind, "links_src": item.get("links_src") or {}}
        row["links"] = entry_links(fake, links)
        over.append(row)
    return public, over


def build_quota() -> Dict:
    quota = _load("quota.json")
    used, total = int(quota["used"]), int(quota["total"])
    history = quota.get("history") or {}
    percent = used / total * 100 if total else None
    points = history.get("7d") or []
    used_now = used
    return {
        "used": used, "total": total, "free": max(total - used, 0),
        "percent": round(percent, 1) if percent is not None else 0.0,
        "change_24h": _change_from(points, used_now, NOW - 86400),
        "change_7d": _change_from(points, used_now, NOW - 7 * 86400),
        "ts": NOW, "_percent_raw": percent,
    }


def _point_used(row: List) -> int:
    if len(row) >= 5:
        return int(row[1]) + int(row[2]) + int(row[3])
    return int(row[1])


def _change_from(points: List, used: int, since: int) -> Optional[int]:
    past = next((row for row in points if row[0] >= since), None)
    if past is None and points:
        past = points[0]
    return None if not past else used - _point_used(past)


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


def dir_listing(path: str, limit: int = 15) -> Optional[Dict]:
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
    if rng not in ("7d", "30d", "90d", "1y"):
        rng = "90d"
    return {"range": rng, "points": list((_load("quota.json").get("history") or {}).get(rng) or [])}


def page_data(state: str = "ready") -> Dict:
    library = build_library()
    oversized = build_oversized(library)
    empty = state == "empty"
    quota = build_quota()
    percent = quota.pop("_percent_raw")
    entries = [] if empty else library["entries"]
    over = [] if empty else oversized
    return {
        "now": NOW, "quota_raw": quota, "percent_raw": percent,
        "entries": entries,
        "oversized": over,
        "summary": build_summary(library["entries"], oversized, empty=empty),
        "tree": build_tree(library["entries"]) if not empty else {
            "name": "Used", "bytes": quota["used"], "total": quota["total"],
            "free": quota["free"], "children": [],
        },
        "report": build_report(empty=empty),
        "scan": build_scan(),
    }


def art_spec(entry_id: str) -> Optional[Dict]:
    library = build_library()
    for entry in library["entries"]:
        if entry["id"] == entry_id or any(s["id"] == entry_id for s in entry.get("seasons") or []):
            hue = user_hue(entry["title"]) % 360
            variant = sum(ord(ch) for ch in entry_id) % 4
            return {"title": entry["title"], "year": entry["year"],
                    "hue": hue, "variant": variant, "kind": entry["kind"]}
    return None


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
