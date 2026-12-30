"""Plan and carry out a library removal.

A plan is a dry run: it names the Radarr, Sonarr and Transmission actions
without changing anything. Execute repeats that plan against the services.
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("headroom.removal")
from typing import Any, Dict, List, Optional

import os

from . import library, localdb, match, plex, space, transmission
from .config import Config
from .preview import model
from .radarr import Radarr
from .servarr import ServiceError
from .sonarr import Sonarr


class RemovalError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        self.status = status
        super().__init__(message)


def _entries() -> Dict[str, Dict]:
    rows = {entry["id"]: entry for entry in model.library_entries()}
    saved_look = (model.page_data().get("look") or {})
    built_look = model.build_look(list(rows.values()))
    dup_items = list(((saved_look.get("duplicates") or {}).get("items") or []))
    dup_items.extend(((built_look.get("duplicates") or {}).get("items") or []))
    for item in dup_items:
        ident = str(item.get("id") or "")
        if not ident or ident in rows:
            continue
        rows[ident] = {
            "id": ident, "kind": "movie", "title": item.get("title") or "Copy",
            "bytes": int(item.get("bytes") or 0),
            "files": list(item.get("files") or ([item.get("path")] if item.get("path") else [])),
            "manager": "Plex", "kept": False, "media": item.get("media") or "",
            "kept_path": item.get("kept_path") or "",
            "kept_label": item.get("kept_label") or "",
        }
    return rows


def _season_map(entry: Dict) -> Dict[str, Dict]:
    return {season["id"]: season for season in entry.get("seasons") or []}


def normalise_selection(raw: Any) -> List[Dict]:
    if not isinstance(raw, list) or not raw:
        raise RemovalError("Select at least one item")
    out = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("id"):
            raise RemovalError("Each item needs an id")
        seasons = item.get("seasons") or []
        if seasons and not isinstance(seasons, list):
            raise RemovalError("seasons must be a list")
        out.append({"id": str(item["id"]), "seasons": [str(s) for s in seasons]})
    return out


def plan(cfg: Config, selection: List[Dict], store=None) -> Dict:
    entries = _entries()
    library.apply_keeps(list(entries.values()), library.load_keeps(cfg) or [])
    items = []
    bytes_total = 0
    actions = []
    for chosen in selection:
        entry = entries.get(chosen["id"])
        if entry is None:
            raise RemovalError("Unknown item %s" % chosen["id"])
        if entry.get("kept"):
            raise RemovalError("%s is on the keep list" % entry["title"])
        if entry["kind"] == "show" and str(entry["id"]).startswith(("plex-show-", "disk-show-")):
            files = [str(path) for path in (entry.get("files") or []) if path]
            items.append({
                "id": entry["id"], "kind": "movie", "title": entry["title"],
                "bytes": entry["bytes"], "seasons": [],
                "whole": True, "torrent": False, "files": files,
                "section_id": "", "media": "tv",
            })
            bytes_total += int(entry["bytes"])
            actions.append({
                "service": "Plex",
                "action": "delete files",
                "title": entry["title"],
                "detail": "Delete from disk and refresh Plex.",
            })
        elif entry["kind"] == "movie" and (
                entry.get("manager") == "Plex" or str(entry["id"]).startswith(("plex-", "disk-", "copy-", "tvcopy-"))):
            files = _plex_files(entry, store)
            items.append({
                "id": entry["id"], "kind": "movie", "title": entry["title"],
                "bytes": entry["bytes"], "seasons": [],
                "whole": True, "torrent": False, "files": files,
                "section_id": entry.get("section_id") or "",
                "kept_path": entry.get("kept_path") or "",
                "kept_label": entry.get("kept_label") or "",
            })
            bytes_total += int(entry["bytes"])
            actions.append({
                "service": "Plex",
                "action": "delete files",
                "title": entry["title"],
                "detail": "Delete from disk and refresh Plex.",
            })
        elif entry["kind"] == "movie":
            items.append({
                "id": entry["id"], "kind": "movie", "title": entry["title"],
                "bytes": entry["bytes"], "seasons": [],
                "whole": True, "torrent": bool(entry.get("torrent")),
            })
            bytes_total += int(entry["bytes"])
            actions.append({
                "service": "Radarr",
                "action": "delete movie",
                "title": entry["title"],
                "detail": "Remove from Radarr and delete the file. Radarr won’t add this movie again automatically.",
            })
        elif entry["kind"] == "show":
            seasons = _season_map(entry)
            wanted = chosen["seasons"] or [s["id"] for s in entry.get("seasons") or [] if s.get("default")]
            picked = []
            for season_id in wanted:
                season = seasons.get(season_id)
                if season is None:
                    raise RemovalError("Unknown season %s" % season_id)
                picked.append(season)
            if not picked:
                raise RemovalError("Select at least one season of %s" % entry["title"])
            whole = len(picked) == len(seasons) and len(seasons) > 0
            size = sum(int(s["bytes"]) for s in picked)
            items.append({
                "id": entry["id"], "kind": "show", "title": entry["title"],
                "bytes": size, "whole": whole,
                "seasons": [{"id": s["id"], "number": s["number"], "bytes": s["bytes"],
                             "role": s.get("role")} for s in picked],
                "torrent": any(s.get("torrent") for s in picked),
            })
            bytes_total += size
            if whole:
                actions.append({
                    "service": "Sonarr",
                    "action": "delete series",
                    "title": entry["title"],
                    "detail": "Remove from Sonarr and delete all episodes. Sonarr won’t add this show again automatically.",
                })
            else:
                numbers = ", ".join(str(s["number"]) for s in picked)
                actions.append({
                    "service": "Sonarr",
                    "action": "delete seasons",
                    "title": entry["title"],
                    "detail": "Delete the selected episodes and stop Sonarr from downloading them again. Other seasons stay as they are.",
                })
        else:
            raise RemovalError("Unknown item %s" % chosen["id"])

    torrent_ids = _torrent_ids(cfg, items, store)
    if torrent_ids:
        actions.append({
            "service": "Transmission",
            "action": "remove torrents",
            "title": "",
            "detail": "Remove %d torrent%s and their downloaded files from Transmission." % (
                len(torrent_ids), "" if len(torrent_ids) == 1 else "s"),
        })
    return {
        "items": items,
        "bytes": bytes_total,
        "count": len(items),
        "actions": actions,
        "torrents": torrent_ids,
        "fixture": library.source_of(cfg) == "fixture",
    }


def _sync_after_delete(cfg: Config, store) -> None:
    try:
        library.sync(cfg, store, full=False, force=True)
    except Exception:
        pass


def execute(cfg: Config, selection: List[Dict], store=None) -> Dict:
    planned = plan(cfg, selection, store)
    if library.source_of(cfg) == "fixture":
        _FIXTURE_REMOVED.update(item["id"] for item in planned["items"])
        for item in planned["items"]:
            for season in item.get("seasons") or []:
                _FIXTURE_REMOVED.add(season["id"])
        return {"ok": True, "bytes": planned["bytes"], "count": planned["count"],
                "deleted": [item["id"] for item in planned["items"]],
                "results": [{"id": item["id"], "title": item["title"], "ok": True}
                            for item in planned["items"]],
                "fixture": True}

    radarr = Radarr(cfg.radarr_url, cfg.radarr_api_key)
    sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
    index = library.cached_index(cfg, store)
    done = []
    results = []
    freed = 0
    for item in planned["items"]:
        try:
            if item["kind"] == "movie" and str(item["id"]).startswith(("plex-", "disk-", "copy-", "tvcopy-")):
                _delete_plex_movie(cfg, store, item)
            elif item["kind"] == "movie":
                movie_id = int(item["id"].split("-", 1)[1])
                radarr.delete_movie(movie_id)
            elif item["whole"] and str(item["id"]).startswith(("plex-show-", "disk-show-")):
                _delete_plex_movie(cfg, store, item)
            elif item["whole"]:
                series_id = int(item["id"].split("-", 1)[1])
                sonarr.delete_series(series_id)
            else:
                series_id = int(item["id"].split("-", 1)[1])
                _delete_seasons(sonarr, index, series_id, item["seasons"])
            done.append(item["id"])
            freed += int(item["bytes"])
            results.append({"id": item["id"], "title": item["title"], "ok": True})
        except (ServiceError, RemovalError) as exc:
            results.append({"id": item["id"], "title": item["title"], "ok": False,
                            "error": str(exc)})
    if planned["torrents"] and done:
        try:
            client = library._torrent_client(cfg)
            if client is None:
                raise RemovalError("Transmission is not configured, so the torrent was left in place", 502)
            transmission.remove_torrents(client, planned["torrents"], delete_data=True)
        except (transmission.TransmissionError, RemovalError) as exc:
            results.append({"id": "", "title": "Transmission", "ok": False, "error": str(exc)})
    library.invalidate()
    if store is not None:
        threading.Thread(target=_sync_after_delete, args=(cfg, store),
                         name="library-after-delete", daemon=True).start()
    failed = [row for row in results if not row["ok"]]
    return {"ok": not failed, "bytes": freed, "count": len(done),
            "deleted": done, "results": results, "fixture": False}


def _plex_files(entry: Dict, store=None) -> List[str]:
    files = [str(path) for path in (entry.get("files") or []) if path]
    roots = _movie_roots(store)
    if str(entry.get("id") or "").startswith("tvcopy-") or entry.get("media") == "tv":
        roots = roots + _tv_roots(store)
    if not files:
        raise RemovalError("%s is listed, but its files are outside the library folders" % entry["title"])
    # Sample data has no library roots. Live deletes still refuse a path outside them.
    if not roots:
        if model._RUNTIME.get("live"):
            raise RemovalError("%s is listed, but its files are outside the library folders" % entry["title"])
        return files
    if not space.paths_under(files, roots):
        raise RemovalError("%s is listed, but its files are outside the library folders" % entry["title"])
    return files


def _movie_roots(store) -> List[str]:
    state = store.library_state() if store is not None else None
    space_view = ((state or {}).get("payloads") or {}).get("space.json") or {}
    roots = ((space_view.get("roots") or {}).get("movies") or [])
    return [str(root) for root in roots if root]


def _tv_roots(store) -> List[str]:
    state = store.library_state() if store is not None else None
    space_view = ((state or {}).get("payloads") or {}).get("space.json") or {}
    roots = ((space_view.get("roots") or {}).get("tv") or [])
    return [str(root) for root in roots if root]


def _delete_plex_movie(cfg: Config, store, item: Dict) -> None:
    roots = _movie_roots(store)
    if str(item.get("id") or "").startswith(("tvcopy-", "plex-show-", "disk-show-")) or item.get("media") == "tv":
        roots = roots + _tv_roots(store)
    for path in item.get("files") or []:
        real = os.path.realpath(path)
        if not space.paths_under([real], roots):
            raise RemovalError("Refusing to delete a file outside the movie folders", 409)
        if os.path.isfile(real):
            os.remove(real)
        folder = os.path.dirname(real)
        # Never remove a Movies root, even when the last loose file in it is gone.
        roots_real = {os.path.realpath(root) for root in roots}
        if (folder not in roots_real and space.paths_under([folder], roots)
                and os.path.isdir(folder) and not os.listdir(folder)):
            os.rmdir(folder)
    db_path = localdb.detect_plex(cfg.plex_db_path) or ""
    token = plex.token_near_db(db_path)
    section = str(item.get("section_id") or "")
    if cfg.plex_url and token and section:
        plex.refresh_section(cfg.plex_url, token, section)


def _delete_seasons(sonarr: Sonarr, index: Dict, series_id: int, seasons: List[Dict]) -> None:
    series = sonarr.series_one(series_id)
    wanted = {int(season["number"]) for season in seasons}
    changed = False
    for season in series.get("seasons") or []:
        number = int(season.get("seasonNumber") or 0)
        if number in wanted and season.get("monitored"):
            season["monitored"] = False
            changed = True
    if changed:
        sonarr.update_series(series)
    files = _episode_files(sonarr, series_id)
    for episode in files:
        if int(episode.get("seasonNumber") or 0) in wanted and episode.get("id") is not None:
            sonarr.delete_episode_file(int(episode["id"]))


def _torrent_ids(cfg: Config, items: List[Dict], store=None) -> List[int]:
    if library.source_of(cfg) == "fixture" or not cfg.tr_enabled:
        return []
    try:
        index = library.cached_index(cfg, store)
    except library.LibraryError:
        return []
    torrents = index.get("torrents") or []
    paths = []
    hashes = set()
    for item in items:
        if item["kind"] == "movie" and str(item["id"]).startswith(("plex-", "disk-", "copy-", "tvcopy-")):
            paths.extend(item.get("files") or [])
        elif item["kind"] == "movie":
            movie = (index.get("movies") or {}).get(int(item["id"].split("-", 1)[1])) or {}
            paths.extend(library._movie_paths(movie))
            info = ((movie.get("movieFile") or {}).get("downloadId")
                    or movie.get("downloadId") or "")
            if info:
                hashes.add(str(info).lower())
        else:
            series_id = int(item["id"].split("-", 1)[1])
            wanted = {int(season["number"]) for season in item.get("seasons") or []}
            sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
            for episode in _episode_files(sonarr, series_id):
                if int(episode.get("seasonNumber") or 0) in wanted:
                    path = match.norm_path(episode.get("path") or "")
                    if path:
                        paths.append(path)
    found = []
    for torrent in torrents:
        hit = torrent.get("hash") and torrent["hash"] in hashes
        if not hit:
            hit = library._paths_hit(paths, [torrent])
        if hit and torrent.get("id") is not None and torrent["id"] not in found:
            found.append(int(torrent["id"]))
    return found


_EPISODE_CACHE = {}  # type: Dict[int, tuple]


def _episode_files(sonarr: Sonarr, series_id: int) -> List[Dict]:
    cached = _EPISODE_CACHE.get(int(series_id))
    if cached and time.time() - cached[0] < 120:
        return cached[1]
    files = sonarr.episode_files(int(series_id))
    _EPISODE_CACHE[int(series_id)] = (time.time(), files)
    return files


_FIXTURE_REMOVED = set()  # type: set


def _partial_index(cfg: Config, store=None) -> Dict[str, Dict]:
    if library.source_of(cfg) == "live" and store is not None:
        payloads = (store.library_state() or {}).get("payloads") or {}
        stored = payloads.get("look.json") or {}
        items = list(stored.get("incomplete") or [])
        if not items:
            view = (store.library_meta() or {}).get("view") or {}
            items = list(((view.get("look") or {}).get("incomplete") or {}).get("items") or [])
    else:
        model_look = model.build_look()
        items = list((model_look.get("incomplete") or {}).get("items") or [])
    return {str(item.get("id")): item for item in items if item.get("id")}


def plan_partials(cfg: Config, raw_ids: Any, store=None) -> Dict:
    if not isinstance(raw_ids, list) or not raw_ids:
        raise RemovalError("Select at least one file")
    index = _partial_index(cfg, store)
    items = []
    total = 0
    for raw in raw_ids:
        item = index.get(str(raw))
        if item is None or str(raw) in _FIXTURE_REMOVED:
            raise RemovalError("Unknown leftover file")
        items.append({
            "id": item["id"], "name": item.get("name") or item.get("path"),
            "path": item.get("path") or "", "bytes": int(item.get("bytes") or 0),
        })
        total += int(item.get("bytes") or 0)
    return {
        "items": items, "bytes": total, "count": len(items),
        "actions": [{"service": "Files", "action": "delete",
                     "detail": "Delete leftover partial downloads. Active torrents are left alone."}],
        "fixture": library.source_of(cfg) == "fixture",
    }


def delete_partials(cfg: Config, raw_ids: Any, store=None) -> Dict:
    planned = plan_partials(cfg, raw_ids, store)
    if library.source_of(cfg) == "fixture":
        _FIXTURE_REMOVED.update(item["id"] for item in planned["items"])
        return {"ok": True, "bytes": planned["bytes"], "count": planned["count"], "fixture": True}
    roots = _partial_roots(cfg)
    active = library._active_download_paths(cfg)
    deleted = []
    for item in planned["items"]:
        path = os.path.realpath(item["path"])
        name = os.path.basename(path).lower()
        if not (name.endswith(".part") or name.endswith(".cyberducksegment")):
            raise RemovalError("Refusing to delete a file that is not a partial download", 409)
        if not roots or not any(space.paths_under([path], [root]) for root in roots):
            raise RemovalError("Refusing to delete a file outside the download folders", 409)
        if library._path_claimed(path, active):
            raise RemovalError("%s is still downloading" % item["name"], 409)
        if os.path.isfile(path):
            os.remove(path)
        deleted.append(item["id"])
    library.invalidate()
    if store is not None:
        threading.Thread(target=_sync_after_delete, args=(cfg, store),
                         name="library-after-delete", daemon=True).start()
    return {"ok": True, "bytes": planned["bytes"], "count": len(deleted), "fixture": False}


def _partial_roots(cfg: Config) -> List[str]:
    scan = os.path.expanduser(cfg.scan_path or "")
    roots = list(space.download_roots(scan))
    if scan and os.path.isdir(scan) and scan not in roots:
        roots.append(scan)
    return roots


def fixture_removed() -> set:
    return set(_FIXTURE_REMOVED)


def reset_fixture_removed() -> None:
    _FIXTURE_REMOVED.clear()
