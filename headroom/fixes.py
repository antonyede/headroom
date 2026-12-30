"""Find movie files that Plex or Radarr has lost, and put them back.

Detection uses the library snapshot saved by the last sync. Radarr manual-import
lookups happen only when someone fixes an item. These flows never delete a file.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from typing import Any, Dict, List, Optional
from . import localdb, match, plex, transmission
from .config import Config
from .radarr import Radarr
from .servarr import ServiceError
from .sonarr import Sonarr

GROUPS = (
    ("missing_plex", "Missing in Plex"),
    ("missing_radarr", "Untracked files"),
    ("not_in_radarr", "Not managed"),
)
GROUP_LABEL = dict(GROUPS)
GROUP_HELP = {
    "missing_plex": "The file is on disk, but Plex has no item for it. Fix asks Plex to scan that folder. The next sync checks that Plex sees the file.",
    "missing_radarr": "Radarr or Sonarr has this title, and the file on disk is not in that app. Fix imports the existing file. A torrent is removed and the file is kept.",
    "not_in_radarr": "The file is on disk, and Radarr or Sonarr has no entry for it. Fix adds it without searching for a download, then imports the existing file.",
}

_JOB_LOCK = threading.Lock()
_JOB: Dict[str, Any] = {"running": False}


def catalog_rows(plex_items) -> List[Dict[str, Any]]:
    rows = []
    for item in (plex_items or {}).values():
        if item.get("metadata_type") not in (1, "1"):
            continue
        files = localdb.present_files([path for path in (item.get("files") or []) if path])
        if not files:
            continue
        size = localdb.existing_bytes(files)
        if size is None:
            size = int(item.get("size") or 0)
        rows.append({
            "rating_key": str(item.get("rating_key") or ""),
            "title": item.get("title") or "Untitled",
            "year": item.get("year") or 0,
            "files": files,
            "size": size,
            "guids": list(item.get("guids") or []),
            "guid": item.get("guid") or "",
            "section_id": str(item.get("library_section_id") or ""),
            "plex_deleted": bool(item.get("plex_deleted")),
            "added_at": item.get("added_at"),
            "thumb": "/library/metadata/%s/thumb" % item.get("rating_key"),
        })
    return rows


def detect(payloads: Dict[str, Any], mappings=None) -> Dict[str, Any]:
    """Group movie files that Plex or Radarr is missing. No service calls."""
    movies = list(payloads.get("radarr_movies.json") or [])
    catalog = list(payloads.get("plex_catalog.json") or [])
    torrents = list(payloads.get("_torrents") or [])
    copies = {
        match.norm_path(path)
        for row in (payloads.get("movie_copies.json") or [])
        for path in (row.get("files") or [])
    }
    live_paths = set()
    deleted_files = []
    for item in catalog:
        paths = [_mapped(path, mappings) for path in item.get("files") or []]
        if item.get("plex_deleted"):
            for path in paths:
                deleted_files.append((path, item))
            continue
        live_paths.update(paths)

    radarr_paths = set()
    for movie in movies:
        path = match.norm_path(((movie.get("movieFile") or {}).get("path")) or "")
        if path and movie.get("radarrHasFile", movie.get("hasFile")):
            radarr_paths.add(path)

    items = []
    seen = set()

    def add(item):
        path = match.norm_path(item.get("path") or "")
        if not path or path in seen or path in copies:
            return
        seen.add(path)
        items.append(item)

    for path, plex_item in deleted_files:
        if not _present(path):
            continue
        add(_row(
            "missing_plex", path, _row_bytes(path, plex_item.get("files")),
            plex_item.get("title"), plex_item.get("year"),
            section_id=plex_item.get("section_id"),
            rating_key=plex_item.get("rating_key"),
            guids=plex_item.get("guids"),
            problem="Plex marked this film deleted, but the file is still on disk.",
            action="Scan %s in Plex." % _folder_label(path),
            torrents=torrents,
        ))

    for row in payloads.get("plex_movies.json") or []:
        if not row.get("disk_only"):
            continue
        path = match.norm_path(((row.get("files") or [""])[0]) or "")
        if not path or path in live_paths or not _present(path):
            continue
        add(_row(
            "missing_plex", path, _row_bytes(path, row.get("files")),
            row.get("title"), row.get("year"),
            section_id=row.get("section_id") or _movie_section(catalog),
            problem="The file is on disk, and Plex has no item for it.",
            action="Scan %s in Plex." % _folder_label(path),
            torrents=torrents,
        ))

    for movie in movies:
        if movie.get("radarrHasFile", _radarr_had_file(movie)):
            continue
        hits = _files_for_movie(movie, catalog, payloads.get("plex_movies.json") or [], mappings)
        if not hits:
            continue
        path, plex_item, confidence, candidates = hits[0]
        if path in seen or path in radarr_paths:
            continue
        warning = ""
        ambiguous = False
        if candidates > 1:
            warning = "More than one file could belong to this Radarr movie."
            ambiguous = True
        elif confidence == "title":
            warning = "Matched by title only. Check this is the right film."
            ambiguous = True
        folder = _movie_folder(movie)
        action = "Import into Radarr and move to %s." % (folder or "the movie folder")
        if _torrent_ids(path, torrents):
            action = "Remove the torrent and keep the file, then " + action[0].lower() + action[1:]
        group = "missing_plex" if path not in live_paths else "missing_radarr"
        if group == "missing_plex":
            problem = "Radarr has no file, and Plex is not pointing at the file on disk."
            action = "Scan %s in Plex." % _folder_label(path)
        else:
            problem = "Radarr has this movie with no file, and the file is on disk."
        add(_row(
            group, path, _row_bytes(path, (plex_item or {}).get("files")),
            movie.get("title") or (plex_item or {}).get("title"),
            movie.get("year") or (plex_item or {}).get("year"),
            section_id=(plex_item or {}).get("section_id") or (plex_item or {}).get("library_section_id"),
            rating_key=(plex_item or {}).get("rating_key"),
            guids=(plex_item or {}).get("guids"),
            radarr_id=movie.get("id"),
            problem=problem, action=action, warning=warning, ambiguous=ambiguous,
            torrents=torrents, dest=folder,
        ))

    matched_keys = set()
    for movie in movies:
        for item in catalog:
            if item.get("plex_deleted"):
                continue
            if _same_film(movie, item, mappings):
                matched_keys.add(str(item.get("rating_key") or ""))

    for item in catalog:
        if item.get("plex_deleted"):
            continue
        key = str(item.get("rating_key") or "")
        if key and key in matched_keys:
            continue
        path = _mapped((item.get("files") or [""])[0], mappings)
        if not path or path not in live_paths or not _present(path):
            continue
        if path in radarr_paths or path in seen:
            continue
        ids = match.guids_from_metadata(item)
        warning = ""
        ambiguous = False
        if not ids.get("tmdb"):
            warning = "Plex has no TMDb id for this film, so Radarr cannot add it safely."
            ambiguous = True
        title_hits = [
            movie for movie in movies
            if match.norm_title(movie.get("title") or "") == match.norm_title(item.get("title") or "")
        ]
        if title_hits and not any(_same_film(movie, item, mappings) for movie in title_hits):
            warning = "A Radarr movie has a similar title. Check this is a different film."
            ambiguous = True
        folder = "Movies/%s (%s)" % (item.get("title") or "Title", item.get("year") or "")
        folder = folder.replace(" ()", "")
        action = "Add it to Radarr, then import and move to %s." % folder
        if _torrent_ids(path, torrents):
            action = "Remove the torrent and keep the file, then " + action[0].lower() + action[1:]
        add(_row(
            "not_in_radarr", path, _row_bytes(path, item.get("files")),
            item.get("title"), item.get("year"),
            section_id=item.get("section_id"),
            rating_key=key, guids=item.get("guids"),
            tmdb_id=ids.get("tmdb"),
            problem="Plex has this film, and Radarr does not.",
            action=action, warning=warning, ambiguous=ambiguous,
            torrents=torrents, dest=folder,
        ))

    _detect_tv(payloads, mappings, items, seen, torrents)
    _stamp_rows(items, payloads)
    groups = []
    for key, label in GROUPS:
        rows = [item for item in items if item["group"] == key]
        rows.sort(key=lambda item: (-int(item.get("bytes") or 0), item.get("title") or ""))
        groups.append({
            "key": key,
            "label": label,
            "help": GROUP_HELP[key],
            "count": len(rows),
            "bytes": sum(int(item.get("bytes") or 0) for item in rows),
            "items": rows,
        })
    return {
        "count": len(items),
        "fixable": sum(1 for item in items if item.get("selectable")),
        "bytes": sum(int(item.get("bytes") or 0) for item in items),
        "groups": groups,
    }


def fixture_fixes() -> Dict[str, Any]:
    """Sample rows for the fixture screens. Live mode never uses these."""
    samples = [
        ("missing_plex", "fix-odyssey", "The Odyssey", 2026, "/home/preview/files/Movies/The.Odyssey.2026.mkv", 18_400_000_000,
         "Plex marked this film deleted, but the file is still on disk.", "Scan Movies in Plex.", "", False),
        ("missing_plex", "fix-predator", "Predator: Badlands", 2025, "/home/preview/files/Movies/Predator.Badlands.2025.mkv", 14_200_000_000,
         "Plex marked this film deleted, but the file is still on disk.", "Scan Movies in Plex.", "", False),
        ("missing_plex", "fix-hail", "Project Hail Mary", 2026, "/home/preview/files/Movies/Project.Hail.Mary.2026.mkv", 16_800_000_000,
         "The file is on disk, and Plex has no item for it.", "Scan Movies in Plex.", "", False),
        ("missing_radarr", "fix-hunger", "The Hunger Games: Sunrise on the Reaping", 2026,
         "/home/preview/files/Movies/The Hunger Games Sunrise on the Reaping (2026)/sunrise.mkv", 12_600_000_000,
         "Radarr has this movie with no file, and the file is on disk.",
         "Import into Radarr and move to Movies/The Hunger Games: Sunrise on the Reaping (2026)/.", "", False),
        ("missing_radarr", "fix-me-before", "Me Before You", 2016,
         "/home/preview/files/Movies/Me Before You (2016)/me-before-you.mkv", 8_100_000_000,
         "Radarr has this movie with no file, and the file is on disk.",
         "Remove the torrent and keep the file, then import into Radarr and move to Movies/Me Before You (2016)/.",
         "", False),
        ("not_in_radarr", "fix-plex-only", "Harbor Lights", 2021,
         "/home/preview/files/Movies/Harbor Lights (2021)/harbor-lights.mkv", 9_400_000_000,
         "Plex has this film, and Radarr does not.",
         "Add it to Radarr, then import and move to Movies/Harbor Lights (2021)/.", "", False),
        ("missing_plex", "fix-south-park", "South Park", 1997,
         "/home/preview/files/TV/South Park/Season 27/South.Park.S27E06.mkv", 650_000_000,
         "The episode file is on disk, and Plex has no item for it.", "Scan TV/South Park/Season 27 in Plex.", "", False),
        ("missing_radarr", "fix-untracked-ep", "South Park", 1997,
         "/home/preview/files/TV/South Park/Season 27/South.Park.S27E06.mkv", 650_000_000,
         "The episode file is on disk, and Sonarr does not track it.", "Import the file into Sonarr.", "", False),
        ("not_in_radarr", "fix-solar", "Solar System", 2024,
         "/home/preview/files/TV/Solar System", 8_460_000_000,
         "This show folder is on disk, and Sonarr does not have it.",
         "Add it to Sonarr, then rescan the existing files.", "", False),
        ("not_in_radarr", "fix-ambiguous", "The Return", 2024,
         "/home/preview/files/Movies/The.Return.2024.mkv", 7_200_000_000,
         "Plex has this film, and Radarr does not.",
         "Add it to Radarr, then import and move to Movies/The Return (2024)/.",
         "Matched by title only. Check this is the right film.", True),
    ]
    items = []
    for group, item_id, title, year, path, size, problem, action, warning, ambiguous in samples:
        items.append({
            "id": item_id, "group": group, "title": title, "year": year,
            "path": path, "path_label": middle_path(path), "bytes": size,
            "problem": problem, "action": action, "warning": warning,
            "ambiguous": ambiguous, "selectable": not ambiguous,
            "poster_id": item_id, "section_id": "1",
            "media": "tv" if "/TV/" in path else "movie",
            "app": "Plex" if group == "missing_plex" else ("Sonarr" if "/TV/" in path else "Radarr"),
            "torrent": "torrent" in action.lower() or "Remove the torrent" in action,
            "added_ts": 1_704_067_200, "last_watched_ts": None if ambiguous or group != "missing_radarr" else 1_735_689_600,
        })
    groups = []
    for key, label in GROUPS:
        rows = [item for item in items if item["group"] == key]
        groups.append({
            "key": key, "label": label, "help": GROUP_HELP[key], "count": len(rows),
            "bytes": sum(item["bytes"] for item in rows), "items": rows,
        })
    return {
        "count": len(items),
        "fixable": sum(1 for item in items if item.get("selectable")),
        "bytes": sum(item["bytes"] for item in items),
        "groups": groups,
    }


def _stamp_rows(items, payloads) -> None:
    from .preview.model import parse_ts
    catalog = {str(item.get("rating_key") or ""): item for item in payloads.get("plex_catalog.json") or []}
    watch = ((payloads.get("plex_watch.json") or {}).get("items") or {})
    disk = {}
    for row in payloads.get("plex_movies.json") or []:
        path = match.norm_path(((row.get("files") or [""])[0]) or "")
        if path:
            disk[path] = row
    for item in items:
        source = catalog.get(str(item.get("rating_key") or "")) or disk.get(item.get("path") or "") or {}
        item["added_ts"] = parse_ts(source.get("added_at"))
        seen = watch.get(str(item.get("rating_key") or "")) or {}
        item["last_watched_ts"] = parse_ts(seen.get("last_viewed_at"))


def middle_path(path: str, keep: int = 16) -> str:
    text = str(path or "")
    if len(text) <= keep * 2 + 1:
        return text
    return text[:keep] + "…" + text[-keep:]


def job_status() -> Dict[str, Any]:
    with _JOB_LOCK:
        return dict(_JOB)


def start_job(cfg: Config, store, items: List[Dict[str, Any]], fixture: bool = False) -> Dict[str, Any]:
    with _JOB_LOCK:
        if _JOB.get("running"):
            raise RuntimeError("A fix is already running.")
        _JOB.clear()
        _JOB.update({
            "running": True,
            "total": len(items),
            "done": 0,
            "current": "",
            "results": [],
        })
    thread = threading.Thread(
        target=_run_job, args=(cfg, store, list(items), fixture),
        name="headroom-library-fixes", daemon=True)
    thread.start()
    return job_status()


def _run_job(cfg, store, items, fixture):
    try:
        os.nice(19)
    except OSError:
        pass
    results = []
    for index, item in enumerate(items):
        with _JOB_LOCK:
            _JOB["current"] = item.get("title") or item.get("id")
        if fixture:
            result = _result(item, "Fixed", "Sample data. Nothing was changed.")
        else:
            try:
                result = apply_fix(cfg, store, item)
            except Exception as exc:
                result = _result(item, "Failed", str(exc))
        results.append(result)
        if store is not None:
            store.add_fix_log(result)
        with _JOB_LOCK:
            _JOB["done"] = index + 1
            _JOB["results"] = list(results)
        if index + 1 < len(items):
            time.sleep(0.4)
    with _JOB_LOCK:
        _JOB["running"] = False
        _JOB["current"] = ""
    if not fixture and store is not None:
        try:
            from . import library
            library.mark_dirty(store, "fixes")
        except Exception:
            pass


def apply_fix(cfg: Config, store, item: Dict[str, Any]) -> Dict[str, Any]:
    path = match.norm_path(item.get("path") or "")
    if item.get("media") == "tv":
        return _apply_tv(cfg, item, path)
    if not path or not os.path.isfile(path):
        return _result(item, "Failed", "The file is no longer on disk.")
    group = item.get("group")
    if group == "missing_plex":
        _scan_plex(cfg, item.get("section_id"), os.path.dirname(path))
        return _result(item, "Needs attention", "Plex scan requested. The next sync checks that Plex sees the file.")
    if group == "missing_radarr":
        return _import_existing(cfg, item, path, int(item.get("radarr_id") or 0))
    if group == "not_in_radarr":
        movie_id = _add_movie(cfg, item)
        item = dict(item)
        item["radarr_id"] = movie_id
        return _import_existing(cfg, item, path, movie_id)
    return _result(item, "Failed", "Unknown fix.")


def _detect_tv(payloads, mappings, items, seen, torrents) -> None:
    inventory = payloads.get("tv_files.json") or {}
    files = list(inventory.get("files") or [])
    if not files:
        return
    plex_paths = {match.norm_path(path) for path in (inventory.get("plex_paths") or []) if path}
    sonarr_paths = set()
    sonarr_paths_by_series: Dict[int, set] = {}
    for row in (payloads.get("sonarr_files.json") or []):
        norm = match.norm_path(row.get("path") or "")
        if not norm:
            continue
        sonarr_paths.add(norm)
        if row.get("series_id") is not None:
            sonarr_paths_by_series.setdefault(int(row["series_id"]), set()).add(norm)
    episode_cache = payloads.get("sonarr_episodes.json") or {}
    series = list(payloads.get("sonarr_series.json") or [])
    series_by_id = {int(row["id"]): row for row in series if row.get("id") is not None}
    shows = {match.norm_path(row.get("folder") or ""): row for row in (inventory.get("shows") or [])}

    def add(item):
        path = match.norm_path(item.get("path") or "")
        if not path or path in seen:
            return
        seen.add(path)
        items.append(item)

    for show in inventory.get("shows") or []:
        if show.get("managed"):
            continue
        folder = match.norm_path(show.get("folder") or "")
        if not folder or not os.path.isdir(folder):
            continue
        size = localdb.existing_bytes([row.get("path") for row in show.get("files") or []])
        if not size:
            continue
        tvdb = _tvdb_id(show)
        warning = ""
        ambiguous = False
        if not tvdb:
            warning = "Matched by title only. Check this is the right show."
            ambiguous = True
        row = _row(
            "not_in_radarr", folder, size, show.get("title"), show.get("year"),
            "This show folder is on disk, and Sonarr does not have it.",
            "Add it to Sonarr, then rescan the existing files.",
            torrents, warning=warning, ambiguous=ambiguous,
            section_id=_tv_section(payloads), rating_key=show.get("rating_key"),
            guids=show.get("guids"),
        )
        row["media"] = "tv"
        row["app"] = "Sonarr"
        row["tvdb_id"] = tvdb
        row["folder"] = folder
        add(row)

    for item in files:
        path = match.norm_path(item.get("path") or "")
        if not path or not os.path.isfile(path):
            continue
        folder = match.norm_path(item.get("folder") or "")
        show = shows.get(folder) or {}
        series_row = series_by_id.get(int(show.get("series_id") or 0)) if show.get("series_id") else None
        meta_missing = False
        if series_row:
            sid = int(series_row.get("id") or 0)
            stats = series_row.get("statistics") or {}
            claims_files = int(stats.get("episodeFileCount") or 0) > 0 or int(stats.get("sizeOnDisk") or 0) > 0
            has_tracked = bool(sonarr_paths_by_series.get(sid))
            if (claims_files and not has_tracked) or (bool(episode_cache) and str(sid) not in episode_cache):
                meta_missing = True
        if series_row and not meta_missing and path not in sonarr_paths:
            row = _row(
                "missing_radarr", path, _size(path),
                show.get("title") or series_row.get("title"),
                show.get("year") or series_row.get("year"),
                "The episode file is on disk, and Sonarr does not track it.",
                "Import the file into Sonarr.",
                torrents, section_id=_tv_section(payloads),
                rating_key=show.get("rating_key"),
            )
            row["media"] = "tv"
            row["app"] = "Sonarr"
            row["series_id"] = series_row.get("id")
            add(row)
            continue
        if path not in plex_paths:
            row = _row(
                "missing_plex", path, _size(path),
                show.get("title") or os.path.basename(folder),
                show.get("year"),
                "The episode file is on disk, and Plex has no item for it.",
                "Scan %s in Plex." % _folder_label(path),
                torrents, section_id=_tv_section(payloads),
                rating_key=show.get("rating_key"),
            )
            row["media"] = "tv"
            row["app"] = "Plex"
            if series_row:
                row["series_id"] = series_row.get("id")
            add(row)


def _tvdb_id(show) -> str:
    if show.get("tvdb"):
        return str(show.get("tvdb"))
    for guid in list(show.get("guids") or []) + [show.get("guid") or ""]:
        text = str(guid or "")
        if "tvdb://" in text:
            return text.split("tvdb://", 1)[1].split("?")[0].strip("/")
        if text.startswith("tvdb:"):
            return text.split(":", 1)[1]
    return ""


def _tv_section(payloads) -> str:
    inventory = payloads.get("tv_files.json") or {}
    for show in inventory.get("shows") or []:
        if show.get("section_id"):
            return str(show.get("section_id"))
    return ""


def _apply_tv(cfg, item, path) -> Dict[str, Any]:
    group = item.get("group")
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if group == "missing_plex":
        if not os.path.isfile(path):
            return _result(item, "Failed", "The file is no longer on disk.")
        _scan_plex(cfg, item.get("section_id"), folder)
        return _result(item, "Needs attention", "Plex scan requested. The next sync checks that Plex sees the file.")
    if group == "missing_radarr":
        return _import_episode(cfg, item, path)
    if group == "not_in_radarr":
        series_id = _add_series(cfg, item)
        sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
        sonarr.rescan(series_id)
        if item.get("section_id"):
            _scan_plex(cfg, item.get("section_id"), folder)
        return _result(item, "Needs attention", "Sonarr rescan requested. The next sync checks that Sonarr sees the files.")
    return _result(item, "Failed", "Unknown fix.")


def _import_episode(cfg, item, path) -> Dict[str, Any]:
    series_id = int(item.get("series_id") or 0)
    if series_id <= 0:
        return _result(item, "Needs attention", "No Sonarr series is selected for this file.")
    if not os.path.isfile(path):
        return _result(item, "Failed", "The file is no longer on disk.")
    sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
    folder = os.path.dirname(path)
    candidates = sonarr.manual_import(folder, series_id)
    chosen = _pick_candidate(candidates, path)
    if chosen is None:
        return _result(item, "Needs attention", "Sonarr has no matching episode for this file.")
    episodes = chosen.get("episodes") or []
    if not episodes:
        return _result(item, "Needs attention", "Sonarr has no matching episode for this file.")
    rejections = chosen.get("rejections") or []
    if rejections:
        reason = rejections[0].get("reason") if isinstance(rejections[0], dict) else str(rejections[0])
        return _result(item, "Needs attention", reason or "Sonarr rejected this file.")
    _drop_torrent_keep_file(cfg, path)
    sonarr.manual_import_files([{
        "path": chosen.get("path") or path,
        "seriesId": series_id,
        "episodeIds": [int(ep.get("id")) for ep in episodes if ep.get("id") is not None],
        "quality": chosen.get("quality"),
        "languages": chosen.get("languages") or [],
        "releaseGroup": chosen.get("releaseGroup") or "",
        "downloadId": chosen.get("downloadId") or "",
        "indexerFlags": chosen.get("indexerFlags") or 0,
    }])
    return _result(item, "Needs attention", "The import was sent. The next sync checks that Sonarr sees the file.")


def _add_series(cfg, item) -> int:
    sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
    tvdb = str(item.get("tvdb_id") or "")
    hits = []
    if tvdb:
        hits = sonarr.lookup("tvdb:%s" % tvdb)
    if not hits:
        hits = sonarr.lookup(str(item.get("title") or ""))
    if not hits:
        raise RuntimeError("Sonarr could not look up this show.")
    if not tvdb and len(hits) > 1:
        raise RuntimeError("More than one Sonarr show matches this title.")
    lookup = hits[0]
    tvdb_found = str(lookup.get("tvdbId") or "")
    existing = [row for row in sonarr.series() if str(row.get("tvdbId") or "") == tvdb_found]
    if existing:
        return int(existing[0]["id"])
    body = dict(lookup)
    body["qualityProfileId"] = _sonarr_profile(sonarr)
    body["rootFolderPath"] = _sonarr_root(cfg, sonarr)
    body["seasonFolder"] = True
    body["monitored"] = False
    body["addOptions"] = {
        "monitor": "none",
        "searchForMissingEpisodes": False,
        "searchForCutoffUnmetEpisodes": False,
    }
    added = sonarr.add_series(body)
    series_id = int(added.get("id") or 0)
    if series_id <= 0:
        raise RuntimeError("Sonarr did not add the series.")
    return series_id


def _sonarr_profile(sonarr: Sonarr) -> int:
    counts: Dict[int, int] = {}
    for show in sonarr.series():
        ident = int(show.get("qualityProfileId") or 0)
        if ident:
            counts[ident] = counts.get(ident, 0) + 1
    if counts:
        return max(counts, key=counts.get)
    profiles = sonarr.quality_profiles()
    if profiles:
        return int(profiles[0]["id"])
    raise RuntimeError("Sonarr has no quality profile.")


def _sonarr_root(cfg, sonarr: Sonarr) -> str:
    folders = sonarr.root_folders()
    counts: Dict[str, int] = {}
    for show in sonarr.series():
        path = str(show.get("rootFolderPath") or "") or os.path.dirname(str(show.get("path") or ""))
        if path:
            counts[path] = counts.get(path, 0) + 1
    if counts:
        return max(counts, key=counts.get)
    if folders:
        return str(folders[0].get("path") or "")
    raise RuntimeError("Sonarr has no root folder.")


def _radarr_root_paths(radarr: Radarr) -> set:
    if not hasattr(radarr, "root_folders"):
        return set()
    try:
        rows = radarr.root_folders() or []
    except ServiceError:
        return set()
    return {match.norm_path(row.get("path") or "") for row in rows if isinstance(row, dict) and row.get("path")}


def _fallback_movie_candidate(path: str) -> Dict[str, Any]:
    lower = os.path.basename(path).lower()
    if "2160p" in lower or "4k" in lower:
        quality = {"id": 19, "name": "Bluray-2160p", "source": "bluray", "resolution": 2160}
    elif "1080p" in lower:
        quality = {"id": 7, "name": "Bluray-1080p", "source": "bluray", "resolution": 1080}
    elif "720p" in lower:
        quality = {"id": 6, "name": "Bluray-720p", "source": "bluray", "resolution": 720}
    else:
        quality = {"id": 0, "name": "Unknown", "source": "unknown", "resolution": 0}
    return {
        "path": path,
        "quality": {"quality": quality, "revision": {"version": 1, "real": 0}},
        "languages": [{"id": 1, "name": "English"}],
        "releaseGroup": "",
        "downloadId": "",
        "indexerFlags": 0,
        "rejections": [],
    }


def _import_existing(cfg, item, path, movie_id: int) -> Dict[str, Any]:
    if movie_id <= 0:
        return _result(item, "Needs attention", "No Radarr movie is selected for this file.")
    radarr = Radarr(cfg.radarr_url, cfg.radarr_api_key)
    folder = match.norm_path(os.path.dirname(path))
    roots = _radarr_root_paths(radarr)
    chosen = None
    if folder in roots:
        # Loose file in a shared Movies root: avoid scanning the entire root folder.
        try:
            candidates = radarr.manual_import(path)
            chosen = _pick_candidate(candidates, path)
        except ServiceError:
            chosen = None
        if chosen is None:
            chosen = _fallback_movie_candidate(path)
    else:
        candidates = radarr.manual_import(folder)
        chosen = _pick_candidate(candidates, path)
        if chosen is None:
            candidates = radarr.manual_import(path)
            chosen = _pick_candidate(candidates, path)
    if chosen is None:
        return _result(item, "Needs attention", "Radarr did not offer this file for import.")
    rejections = chosen.get("rejections") or []
    if rejections:
        reason = rejections[0].get("reason") if isinstance(rejections[0], dict) else str(rejections[0])
        return _result(item, "Needs attention", reason or "Radarr rejected this file.")
    _drop_torrent_keep_file(cfg, path)
    radarr.manual_import_files([_import_body(chosen, movie_id)])
    movie = radarr.movie(movie_id)
    new_path = ((movie.get("movieFile") or {}).get("path")) or ""
    old_dir = os.path.dirname(path)
    new_dir = os.path.dirname(new_path) if new_path else (movie.get("path") or "")
    if item.get("section_id"):
        _scan_plex(cfg, item.get("section_id"), old_dir)
        if new_dir and match.norm_path(new_dir) != match.norm_path(old_dir):
            _scan_plex(cfg, item.get("section_id"), new_dir)
    if movie.get("hasFile"):
        return _result(item, "Fixed", "Radarr has the file.")
    return _result(item, "Needs attention", "The import was sent, and Radarr does not show a file yet.")


def _add_movie(cfg, item) -> int:
    tmdb = str(item.get("tmdb_id") or "")
    if not tmdb:
        raise RuntimeError("This film has no TMDb id.")
    radarr = Radarr(cfg.radarr_url, cfg.radarr_api_key)
    existing = [movie for movie in radarr.movies() if str(movie.get("tmdbId") or "") == tmdb]
    if existing:
        return int(existing[0]["id"])
    lookup = radarr.lookup_tmdb(tmdb)
    if not lookup:
        raise RuntimeError("Radarr could not look up this film.")
    profile = _quality_profile(cfg, radarr)
    root = _root_folder(cfg, radarr)
    body = dict(lookup)
    body["qualityProfileId"] = profile
    body["rootFolderPath"] = root
    body["monitored"] = True
    body["addOptions"] = {"searchForMovie": False, "monitor": "movieOnly"}
    added = radarr.add_movie(body)
    movie_id = int(added.get("id") or 0)
    if movie_id <= 0:
        raise RuntimeError("Radarr did not add the movie.")
    return movie_id


def _quality_profile(cfg, radarr: Radarr) -> int:
    wanted = str(getattr(cfg, "radarr_quality_profile", "") or "").strip()
    profiles = radarr.quality_profiles()
    if wanted:
        for profile in profiles:
            if str(profile.get("id")) == wanted or str(profile.get("name") or "") == wanted:
                return int(profile["id"])
    movies = radarr.movies()
    counts: Dict[int, int] = {}
    for movie in movies:
        ident = int(movie.get("qualityProfileId") or 0)
        if ident:
            counts[ident] = counts.get(ident, 0) + 1
    if counts:
        return max(counts, key=counts.get)
    if profiles:
        return int(profiles[0]["id"])
    raise RuntimeError("Radarr has no quality profile.")


def _root_folder(cfg, radarr: Radarr) -> str:
    wanted = str(getattr(cfg, "radarr_root_folder", "") or "").strip()
    folders = radarr.root_folders()
    if wanted:
        return wanted
    movies = radarr.movies()
    counts: Dict[str, int] = {}
    for movie in movies:
        path = str(movie.get("rootFolderPath") or "")
        if not path:
            folder = os.path.dirname(str(movie.get("path") or ""))
            path = folder
        if path:
            counts[path] = counts.get(path, 0) + 1
    if counts:
        return max(counts, key=counts.get)
    if folders:
        return str(folders[0].get("path") or "")
    raise RuntimeError("Radarr has no root folder.")


def _drop_torrent_keep_file(cfg, path: str) -> None:
    from .library import _torrent_client
    client = _torrent_client(cfg)
    if client is None:
        return
    try:
        rows = transmission.list_torrents(client)
    except transmission.TransmissionError as exc:
        raise RuntimeError("Could not check Transmission before moving the file.") from exc
    ids = []
    target = match.norm_path(path)
    for torrent in rows:
        for claimed in torrent.get("paths") or []:
            claimed = match.norm_path(claimed)
            if target == claimed or target.startswith(claimed + os.sep) or claimed.startswith(target + os.sep):
                ids.append(int(torrent["id"]))
                break
    if ids:
        transmission.remove_torrents(client, ids, delete_data=False)
    if not os.path.isfile(path):
        raise RuntimeError("The file disappeared after the torrent was removed.")


def _scan_plex(cfg, section_id, folder: str) -> None:
    url, token = plex_access(cfg)
    if not url or not token or not section_id or not folder:
        raise RuntimeError("Plex scan needs the server address, token, and library section.")
    plex.refresh_section(url, token, str(section_id), folder)


def plex_access(cfg: Config) -> tuple:
    url = str(getattr(cfg, "plex_server_url", "") or "").strip()
    if not url:
        linked = str(cfg.plex_url or "").strip()
        if linked and "app.plex.tv" not in linked:
            url = linked
    token = str(getattr(cfg, "plex_token", "") or "").strip()
    if not token:
        db_path = localdb.detect_plex(cfg.plex_db_path) or ""
        token = plex.token_near_db(db_path)
    return url.rstrip("/"), token


def _pick_candidate(candidates, path: str) -> Optional[Dict]:
    target = match.norm_path(path)
    hits = [row for row in candidates or [] if match.norm_path(row.get("path") or "") == target]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        return None
    return None


def _import_body(candidate: Dict, movie_id: int) -> Dict[str, Any]:
    return {
        "path": candidate.get("path"),
        "movieId": int(movie_id),
        "quality": candidate.get("quality"),
        "languages": candidate.get("languages") or [],
        "releaseGroup": candidate.get("releaseGroup") or "",
        "downloadId": candidate.get("downloadId") or "",
        "indexerFlags": candidate.get("indexerFlags") or 0,
    }


def _result(item, status, detail) -> Dict[str, Any]:
    return {
        "id": item.get("id"),
        "title": item.get("title"),
        "status": status,
        "detail": detail,
        "path": item.get("path"),
        "group": item.get("group"),
        "ts": int(time.time()),
    }


def _row(group, path, size, title, year, problem, action, torrents, warning="",
         ambiguous=False, section_id="", rating_key="", guids=None, radarr_id=None,
         tmdb_id=None, dest="") -> Dict[str, Any]:
    path = match.norm_path(path)
    return {
        "id": "fix-%s-%s" % (group, hashlib.sha1(path.encode("utf-8")).hexdigest()[:16]),
        "group": group,
        "title": title or os.path.basename(path),
        "year": int(year or 0) if str(year or "").isdigit() or isinstance(year, int) else 0,
        "path": path,
        "path_label": middle_path(path),
        "bytes": int(size or 0),
        "problem": problem,
        "action": action,
        "warning": warning,
        "ambiguous": bool(ambiguous),
        "selectable": not ambiguous,
        "section_id": str(section_id or ""),
        "rating_key": str(rating_key or ""),
        "guids": list(guids or []),
        "radarr_id": radarr_id,
        "tmdb_id": tmdb_id,
        "dest": dest,
        "torrent": bool(_torrent_ids(path, torrents)),
        "poster_id": (("movie-%s" % radarr_id) if radarr_id else (("plex-%s" % rating_key) if rating_key else "")),
        "media": "movie",
        "app": "Plex" if group == "missing_plex" else "Radarr",
        "added_ts": None,
        "last_watched_ts": None,
    }


def _files_for_movie(movie, catalog, untracked, mappings):
    hits = []
    for item in catalog:
        paths = [_mapped(path, mappings) for path in item.get("files") or []]
        paths = [path for path in paths if path and _present(path)]
        if not paths:
            continue
        confidence = _match_confidence(movie, item, mappings)
        if confidence:
            hits.append((paths[0], item, confidence))
    if not hits:
        for row in untracked:
            paths = [match.norm_path(path) for path in (row.get("files") or []) if path]
            paths = [path for path in paths if _present(path)]
            if not paths:
                continue
            if _match_confidence(movie, row, mappings):
                hits.append((paths[0], row, "title"))
    if not hits:
        return []
    best = hits[0]
    return [(best[0], best[1], best[2], len(hits))]


def _same_film(movie, item, mappings) -> bool:
    return bool(_match_confidence(movie, item, mappings))


def _match_confidence(movie, item, mappings) -> str:
    movie_ids = set()
    if movie.get("tmdbId"):
        movie_ids.add("tmdb:%s" % movie.get("tmdbId"))
    if movie.get("imdbId"):
        movie_ids.add("imdb:%s" % str(movie.get("imdbId")).lower())
    item_ids = {"%s:%s" % (kind, ident) for kind, ident in match.guids_from_metadata(item).items()}
    if movie_ids & item_ids:
        return "id"
    movie_path = match.norm_path(((movie.get("movieFile") or {}).get("path")) or "")
    folder = match.norm_path(movie.get("path") or "")
    for path in item.get("files") or []:
        mapped = _mapped(path, mappings)
        if movie_path and mapped == movie_path:
            return "path"
        if folder and mapped.startswith(folder + os.sep):
            return "path"
    title = match.norm_title(movie.get("title") or "")
    other = match.norm_title(item.get("title") or "")
    if title and title == other:
        if movie.get("year") in (None, "", 0, "0") or item.get("year") in (None, "", 0, "0"):
            return "title"
        if _years_close(movie.get("year"), item.get("year")):
            return "title-year"
        return "title"
    return ""


def _years_close(left, right) -> bool:
    if left in (None, "", 0, "0") or right in (None, "", 0, "0"):
        return False
    try:
        return abs(int(left) - int(right)) <= 1
    except (TypeError, ValueError):
        return False


def _radarr_had_file(movie) -> bool:
    if "radarrHasFile" in movie:
        return bool(movie.get("radarrHasFile"))
    return bool(movie.get("hasFile"))


def _mapped(path, mappings) -> str:
    return match.norm_path(match.rewrite_path(path, mappings) if mappings else path)


def _present(path: str) -> bool:
    return bool(path) and os.path.isfile(path)


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _row_bytes(path: str, files=None) -> int:
    """Size from files that exist on disk now. Old Plex versions are ignored."""
    paths = [match.norm_path(item) for item in (files or []) if item]
    if path and match.norm_path(path) not in paths:
        paths.append(match.norm_path(path))
    sized = localdb.existing_bytes(paths)
    if sized is not None:
        return sized
    return _size(path)


def _movie_section(catalog) -> str:
    counts: Dict[str, int] = {}
    for item in catalog or []:
        section = str(item.get("section_id") or "")
        if section:
            counts[section] = counts.get(section, 0) + 1
    if not counts:
        return ""
    return max(counts, key=counts.get)


def _folder_label(path: str) -> str:
    folder = os.path.basename(os.path.dirname(path)) or "the folder"
    return folder


def _movie_folder(movie) -> str:
    path = str(movie.get("path") or "")
    if not path:
        return ""
    parts = path.rstrip("/").split("/")
    if len(parts) >= 2:
        return "/".join(parts[-2:]) + "/"
    return parts[-1] + "/"


def _torrent_ids(path, torrents) -> List[int]:
    found = []
    target = match.norm_path(path)
    for torrent in torrents or []:
        for claimed in torrent.get("paths") or []:
            claimed = match.norm_path(claimed)
            if target == claimed or target.startswith(claimed + os.sep) or claimed == os.path.dirname(target):
                if torrent.get("id") is not None:
                    found.append(int(torrent["id"]))
                break
    return found


def confirm_summary(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    grouped = []
    order = []
    titles_for = {}
    for item in items:
        action = str(item.get("action") or "").strip()
        title = str(item.get("title") or "Item")
        if action not in titles_for:
            titles_for[action] = []
            order.append(action)
        if title not in titles_for[action]:
            titles_for[action].append(title)
    for action in order:
        titles = titles_for[action]
        if not action:
            grouped.extend(titles)
        elif len(titles) == 1:
            grouped.append("%s: %s" % (titles[0], action))
        else:
            grouped.append("%s — %s" % (action.rstrip("."), ", ".join(titles)))
    return {
        "count": len(items),
        "bytes": sum(int(item.get("bytes") or 0) for item in items),
        "actions": grouped,
        "undo": "These fixes cannot be undone. No files are deleted.",
    }
