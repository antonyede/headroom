"""Search for a smaller release and grab it, then remove the current file.

Radarr and Sonarr will not import a smaller file while the current one is
still on disk, because they treat that as a downgrade. The current file and
its torrent are removed only after the grab succeeds. The title stays
monitored. There is no undo.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from . import library, transmission
from .config import Config
from .preview import model
from .radarr import Radarr
from .servarr import ServiceError
from .sonarr import Sonarr

# A candidate must be clearly smaller, and not a big resolution drop.
MIN_SAVE_RATIO = 0.15
_QUEUE_GAP = 15
_queue_checked = {"at": 0.0}


class ReplaceError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        self.status = status
        super().__init__(message)


def _entry(item_id: str) -> Dict[str, Any]:
    for entry in model.library_entries():
        if entry.get("id") == item_id:
            return entry
        for season in entry.get("seasons") or []:
            if season.get("id") == item_id:
                row = dict(entry)
                row["season"] = season
                row["id"] = item_id
                row["kind"] = "season"
                row["bytes"] = season.get("bytes") or 0
                row["codec"] = season.get("codec") or entry.get("codec") or ""
                row["quality"] = season.get("quality") or ""
                return row
    raise ReplaceError("Unknown title.", 404)


def _resolution_rank(text: Any) -> int:
    label = model.resolution_label(text) or str(text or "")
    if "2160" in label or "4k" in label.lower():
        return 2160
    if "1080" in label:
        return 1080
    if "720" in label:
        return 720
    if "480" in label or "576" in label:
        return 480
    return 0


def _codec_ok(release: Dict, want_efficient: bool) -> bool:
    if not want_efficient:
        return True
    family = model.codec_family(
        release.get("videoCodec")
        or ((release.get("quality") or {}).get("quality") or {}).get("name")
        or release.get("title")
    )
    title = str(release.get("title") or "").lower()
    if family in ("HEVC", "AV1"):
        return True
    return any(token in title for token in ("x265", "hevc", "h265", "h.265", "av1"))


def _candidate(release: Dict, current_bytes: int, current_res: int) -> Optional[Dict]:
    size = int(release.get("size") or 0)
    if size <= 0 or current_bytes <= 0:
        return None
    if size > current_bytes * (1.0 - MIN_SAVE_RATIO):
        return None
    quality = ((release.get("quality") or {}).get("quality")) or {}
    res = _resolution_rank(quality.get("resolution") or release.get("qualityName") or release.get("title"))
    if current_res and res and res < current_res and not (current_res >= 2160 and res >= 1080):
        return None
    codec = model.codec_family(release.get("videoCodec") or release.get("title"))
    return {
        "guid": release.get("guid"),
        "indexer_id": release.get("indexerId"),
        "indexer": release.get("indexer") or "",
        "title": release.get("title") or "",
        "bytes": size,
        "saved_bytes": current_bytes - size,
        "codec": codec if codec != "Other" else (release.get("videoCodec") or ""),
        "resolution": model.resolution_label(quality.get("resolution")) or "",
        "seeders": int(release.get("seeders") or 0),
        "quality": quality.get("name") or "",
    }


def _rank(rows: List[Dict]) -> List[Dict]:
    rows.sort(key=lambda row: (-int(row["saved_bytes"]), -int(row["seeders"]), row["bytes"]))
    if rows:
        rows[0]["recommended"] = True
    return rows


def search(cfg: Config, item_id: str, efficient: bool = False) -> Dict[str, Any]:
    entry = _entry(item_id)
    if str(item_id).startswith("plex-"):
        return {
            "id": item_id,
            "title": entry.get("title"),
            "plex_only": True,
            "can_add": bool(_tmdb_id(entry)),
            "message": "Replace needs this film in Radarr. Add it, then search again.",
            "releases": [],
        }
    current = int(entry.get("bytes") or 0)
    current_res = _resolution_rank(entry.get("quality") or entry.get("_resolution"))
    if library.source_of(cfg) != "live":
        releases = _fixture_releases(current, efficient)
        return {"id": item_id, "title": entry.get("title"), "releases": releases, "plex_only": False}
    try:
        raw = _search_live(cfg, entry)
    except ServiceError as exc:
        raise ReplaceError(str(exc), 502) from None
    found = []
    for release in raw:
        if release.get("rejected"):
            continue
        if not _codec_ok(release, efficient):
            continue
        row = _candidate(release, current, current_res)
        if row and row.get("guid") and row.get("indexer_id") is not None:
            found.append(row)
    return {
        "id": item_id,
        "title": entry.get("title"),
        "releases": _rank(found)[:12],
        "plex_only": False,
        "current_bytes": current,
    }


def _search_live(cfg: Config, entry: Dict) -> List[Dict]:
    item_id = str(entry.get("id") or "")
    if item_id.startswith("movie-"):
        radarr = Radarr(cfg.radarr_url, cfg.radarr_api_key, timeout=90)
        return radarr.releases(int(item_id.split("-", 1)[1]))
    if item_id.startswith("season-"):
        _prefix, series_id, season = item_id.split("-")
        sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key, timeout=90)
        return sonarr.releases(series_id=int(series_id), season_number=int(season))
    raise ReplaceError("This item cannot be replaced.")


def grab(cfg: Config, store, item_id: str, guid: str, indexer_id: int) -> Dict[str, Any]:
    entry = _entry(item_id)
    if str(item_id).startswith("plex-"):
        raise ReplaceError("Add this film to Radarr before replacing it.")
    if library.source_of(cfg) != "live":
        if store is not None:
            store.save_replace_job(item_id, {"state": "pending", "title": entry.get("title"), "at": int(time.time())})
        return {"ok": True, "pending": True, "fixture": True,
                "message": "The current file is removed after the grab. The new file is not here yet."}
    try:
        if item_id.startswith("movie-"):
            Radarr(cfg.radarr_url, cfg.radarr_api_key).grab(guid, indexer_id)
        else:
            Sonarr(cfg.sonarr_url, cfg.sonarr_api_key).grab(guid, indexer_id)
    except ServiceError as exc:
        raise ReplaceError("The grab failed, so the current file was left in place. %s" % exc, 502) from None
    try:
        _remove_current(cfg, store, entry)
    except (ServiceError, transmission.TransmissionError, ReplaceError) as exc:
        if store is not None:
            store.save_replace_job(item_id, {
                "state": "pending", "title": entry.get("title"), "at": int(time.time()),
                "warning": "Grabbed, but the current file could not be removed: %s" % exc,
            })
        raise ReplaceError(
            "The release was grabbed, but the current file is still there. %s" % exc, 502) from None
    if store is not None:
        store.save_replace_job(item_id, {"state": "pending", "title": entry.get("title"), "at": int(time.time())})
    return {
        "ok": True,
        "pending": True,
        "message": "Grabbed. The current file is gone, and the title stays monitored. "
                   "There will be a gap until the smaller file finishes downloading.",
    }


def _remove_current(cfg: Config, store, entry: Dict) -> None:
    item_id = str(entry.get("id") or "")
    paths = []
    if item_id.startswith("movie-"):
        radarr = Radarr(cfg.radarr_url, cfg.radarr_api_key)
        movie = radarr.movie(int(item_id.split("-", 1)[1]))
        movie_file = movie.get("movieFile") or {}
        file_id = movie_file.get("id")
        if not file_id:
            raise ReplaceError("Radarr has no movie file to remove.")
        if movie_file.get("path"):
            paths.append(movie_file.get("path"))
        radarr.delete_movie_file(int(file_id))
        if not movie.get("monitored"):
            movie["monitored"] = True
            radarr_put = getattr(radarr, "put", None)
            if radarr_put:
                radarr.put("/api/v3/movie/%d" % int(movie["id"]), movie)
    elif item_id.startswith("season-"):
        _prefix, series_id, season = item_id.split("-")
        sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
        files = sonarr.episode_files(int(series_id))
        episodes = {int(ep["id"]): ep for ep in sonarr.episodes(int(series_id)) if ep.get("id")}
        removed = 0
        for episode_file in files:
            season_no = episode_file.get("seasonNumber")
            if season_no is None:
                linked = episodes.get(int(episode_file.get("episodeId") or 0)) or {}
                season_no = linked.get("seasonNumber")
            if int(season_no or -1) != int(season):
                continue
            if episode_file.get("path"):
                paths.append(episode_file.get("path"))
            sonarr.delete_episode_file(int(episode_file["id"]))
            removed += 1
        if not removed:
            raise ReplaceError("Sonarr has no episode files for that season.")
    _remove_torrents(cfg, paths)


def _remove_torrents(cfg: Config, paths: List[str]) -> None:
    if not cfg.tr_enabled or not paths:
        return
    client = library._torrent_client(cfg)
    if client is None:
        return
    torrents = transmission.list_torrents(client)
    ids = []
    for torrent in torrents:
        torrent_paths = [str(path).lower() for path in (torrent.get("paths") or [])]
        name = str(torrent.get("name") or "").lower()
        if any(
            path and (path.lower() in torrent_paths or any(path.lower().endswith(item) or item.endswith(path.lower()) for item in torrent_paths)
                      or (name and name in path.lower()))
            for path in paths
        ):
            ids.append(int(torrent["id"]))
    if ids:
        transmission.remove_torrents(client, ids, delete_data=True)


def add_to_radarr(cfg: Config, item_id: str) -> Dict[str, Any]:
    entry = _entry(item_id)
    if not str(item_id).startswith("plex-"):
        raise ReplaceError("That title is already managed.")
    tmdb = _tmdb_id(entry)
    if not tmdb:
        raise ReplaceError("This film has no TMDB id, so it cannot be added automatically.")
    if library.source_of(cfg) != "live":
        return {"ok": True, "fixture": True, "message": "Added to Radarr in this sample. Search again to replace it."}
    radarr = Radarr(cfg.radarr_url, cfg.radarr_api_key)
    folders = radarr.root_folders()
    profiles = radarr.quality_profiles()
    if not folders or not profiles:
        raise ReplaceError("Radarr has no root folder or quality profile.")
    path = entry.get("path") or ""
    folder = folders[0]
    for candidate in folders:
        root = str(candidate.get("path") or "")
        if root and path.startswith(root):
            folder = candidate
            break
    try:
        radarr.add_movie({
            "title": entry.get("title"),
            "tmdbId": int(tmdb),
            "year": int(entry.get("year") or 0),
            "qualityProfileId": int(profiles[0]["id"]),
            "rootFolderPath": folder.get("path"),
            "monitored": True,
            "minimumAvailability": "released",
            "addOptions": {"searchForMovie": False},
        })
    except ServiceError as exc:
        raise ReplaceError(str(exc), 502) from None
    library.invalidate()
    return {"ok": True, "message": "Added to Radarr and left monitored. Search again to pick a smaller file."}


def status(cfg: Config, store) -> Dict[str, Any]:
    jobs = store.replace_jobs() if store is not None else {}
    if not jobs:
        return {"jobs": {}}
    now = time.time()
    if library.source_of(cfg) == "live" and now - _queue_checked["at"] >= _QUEUE_GAP:
        _queue_checked["at"] = now
        _refresh_jobs(cfg, store, jobs)
        jobs = store.replace_jobs()
    return {"jobs": jobs}


def _refresh_jobs(cfg: Config, store, jobs: Dict[str, Dict]) -> None:
    pending = [item_id for item_id, job in jobs.items() if job.get("state") == "pending"]
    if not pending:
        return
    queued = set()
    try:
        if cfg.radarr_url:
            for row in Radarr(cfg.radarr_url, cfg.radarr_api_key).queue():
                movie_id = row.get("movieId")
                if movie_id:
                    queued.add("movie-%s" % movie_id)
        if cfg.sonarr_url:
            for row in Sonarr(cfg.sonarr_url, cfg.sonarr_api_key).queue():
                series_id = row.get("seriesId")
                season = row.get("seasonNumber")
                if series_id and season:
                    queued.add("season-%s-%s" % (series_id, season))
    except ServiceError:
        return
    for item_id in pending:
        if item_id in queued:
            continue
        job = dict(jobs[item_id])
        # Still pending until a later library sync sees the new file. Leave the
        # row marked so the page can say the download is no longer queued.
        if int(time.time()) - int(job.get("at") or 0) > 120:
            job["state"] = "waiting"
            store.save_replace_job(item_id, job)


def _tmdb_id(entry: Dict) -> Optional[str]:
    for guid in (entry.get("links_src") or {}).get("guids") or entry.get("guids") or []:
        text = str(guid)
        if "tmdb" in text:
            digits = "".join(ch for ch in text if ch.isdigit())
            if digits:
                return digits
    return None


def _fixture_releases(current: int, efficient: bool) -> List[Dict]:
    current = current or 20 * 1024 ** 3
    rows = [
        {"guid": "fix-hevc", "indexer_id": 1, "indexer": "Sample", "title": "Smaller HEVC",
         "bytes": int(current * 0.45), "saved_bytes": int(current * 0.55),
         "codec": "HEVC", "resolution": "1080p", "seeders": 42, "quality": "WEBDL-1080p"},
        {"guid": "fix-av1", "indexer_id": 1, "indexer": "Sample", "title": "Smaller AV1",
         "bytes": int(current * 0.38), "saved_bytes": int(current * 0.62),
         "codec": "AV1", "resolution": "1080p", "seeders": 8, "quality": "WEBDL-1080p"},
        {"guid": "fix-h264", "indexer_id": 2, "indexer": "Sample", "title": "Smaller H.264",
         "bytes": int(current * 0.7), "saved_bytes": int(current * 0.3),
         "codec": "H.264", "resolution": "1080p", "seeders": 20, "quality": "WEBDL-1080p"},
    ]
    if efficient:
        rows = [row for row in rows if row["codec"] in ("HEVC", "AV1")]
    return _rank(rows)
