"""Load the library from fixtures or from Tautulli, Sonarr and Radarr.

Live reads are cached for a few minutes. The scoring model still sees the
same shapes the fixtures use.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import match
from .config import Config
from .preview import model
from .radarr import Radarr
from .servarr import ServiceError
from .sonarr import Sonarr
from .tautulli import Tautulli
from . import transmission

_LOCK = threading.Lock()
_CACHE = {"at": 0.0, "payloads": None, "index": None, "error": None}  # type: Dict[str, Any]


class LibraryError(RuntimeError):
    def __init__(self, service: str, message: str):
        self.service = service
        super().__init__(message)


def source_of(cfg: Config) -> str:
    if cfg.library_source in ("live", "fixture"):
        return cfg.library_source
    if cfg.tautulli_url and cfg.tautulli_api_key and cfg.sonarr_url and cfg.sonarr_api_key \
            and cfg.radarr_url and cfg.radarr_api_key:
        return "live"
    return "fixture"


def invalidate() -> None:
    with _LOCK:
        _CACHE["at"] = 0.0
        _CACHE["payloads"] = None
        _CACHE["index"] = None
        _CACHE["error"] = None
    model.clear_runtime()


def activate(cfg: Config, store=None) -> str:
    """Point the view model at fixtures or at a fresh live snapshot.

    Raises LibraryError when live mode cannot read a required service.
    """
    mode = source_of(cfg)
    if mode == "fixture":
        model.clear_runtime()
        model.use_runtime(None, None)
        return mode
    payloads, index = snapshot(cfg, store)
    model.use_runtime(payloads, int(time.time()))
    return mode


def snapshot(cfg: Config, store=None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    now = time.time()
    with _LOCK:
        if _CACHE["payloads"] is not None and now - _CACHE["at"] < cfg.library_cache_seconds:
            return _CACHE["payloads"], _CACHE["index"]
    try:
        payloads, index = _fetch(cfg, store)
    except ServiceError as exc:
        raise LibraryError(exc.service, str(exc)) from None
    with _LOCK:
        _CACHE["at"] = time.time()
        _CACHE["payloads"] = payloads
        _CACHE["index"] = index
        _CACHE["error"] = None
    return payloads, index


def cached_index(cfg: Config, store=None) -> Dict[str, Any]:
    _payloads, index = snapshot(cfg, store)
    return index


def _wrap(rows: List[Dict]) -> Dict:
    return {"response": {"result": "success", "data": {"data": rows,
            "recordsFiltered": len(rows), "recordsTotal": len(rows)}}}


def _fetch(cfg: Config, store=None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    tautulli = Tautulli(cfg.tautulli_url, cfg.tautulli_api_key)
    sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
    radarr = Radarr(cfg.radarr_url, cfg.radarr_api_key)

    libraries = tautulli.libraries()
    movies_media = []  # type: List[Dict]
    shows_media = []  # type: List[Dict]
    seasons_media = []  # type: List[Dict]
    for lib in libraries:
        kind = str(lib.get("section_type") or "")
        section = lib.get("section_id")
        if kind == "movie":
            movies_media.extend(tautulli.library_media(section))
        elif kind == "show":
            shows_media.extend(tautulli.library_media(section))
            try:
                seasons_media.extend(tautulli.library_media(section, media_type="season"))
            except ServiceError:
                seasons_media = []

    history = tautulli.history()
    users = tautulli.users()
    movies = radarr.movies()
    try:
        movie_files = radarr.movie_files()
    except ServiceError:
        movie_files = []
    files_by_movie = {}
    for item in movie_files:
        if item.get("movieId") is not None:
            files_by_movie[int(item["movieId"])] = item
    for movie in movies:
        if not movie.get("movieFile") and movie.get("id") in files_by_movie:
            movie["movieFile"] = files_by_movie[int(movie["id"])]
        if movie.get("movieFile") and not movie.get("hasFile"):
            movie["hasFile"] = True

    series = sonarr.series()
    episode_files = {}  # type: Dict[int, List[Dict]]
    for show in series:
        episode_files[int(show["id"])] = sonarr.episode_files(int(show["id"]))

    movie_meta = {}
    show_meta = {}
    for row in movies_media:
        key = str(row.get("rating_key") or "")
        if key:
            movie_meta[key] = tautulli.metadata(key)
    for row in shows_media:
        key = str(row.get("rating_key") or "")
        if key:
            show_meta[key] = tautulli.metadata(key)

    movie_by_id = match._index_ids(movies, {"tmdb": "tmdbId", "imdb": "imdbId"})
    movie_by_path = match.movie_paths(movies)
    show_by_id = match._index_ids(series, {"tvdb": "tvdbId", "imdb": "imdbId", "tmdb": "tmdbId"})
    show_by_path = match.show_paths(series)

    plex_for_movie = {}  # type: Dict[int, Dict]
    for row in movies_media:
        key = str(row.get("rating_key") or "")
        meta = movie_meta.get(key) or {}
        hit = match.match_movie(meta, movies, movie_by_id, movie_by_path)
        if hit is None:
            # Title is not used for the match itself; path and GUID are.
            continue
        plex_for_movie[int(hit["id"])] = row
        hit["_plex_key"] = key
        hit["_thumb"] = meta.get("thumb") or ""

    plex_for_show = {}  # type: Dict[int, Dict]
    for row in shows_media:
        key = str(row.get("rating_key") or "")
        meta = show_meta.get(key) or {}
        hit = match.match_show(meta, series, show_by_id, show_by_path)
        if hit is None:
            continue
        plex_for_show[int(hit["id"])] = row
        hit["_plex_key"] = key
        hit["_thumb"] = meta.get("thumb") or ""

    # Point history and media rows at the manager title so the existing
    # title join still lines up when Plex and the manager disagree.
    movie_title = {}
    for movie in movies:
        plex = plex_for_movie.get(int(movie["id"]))
        if plex:
            movie_title[str(plex.get("rating_key"))] = (movie.get("title"), movie.get("year"))
    show_title = {}
    for show in series:
        plex = plex_for_show.get(int(show["id"]))
        if plex:
            show_title[str(plex.get("rating_key"))] = show.get("title")

    aligned_movies = []
    for row in movies_media:
        item = dict(row)
        mapped = movie_title.get(str(row.get("rating_key")))
        if mapped:
            item["title"], item["year"] = mapped[0], mapped[1]
        aligned_movies.append(item)
    aligned_shows = []
    for row in shows_media:
        item = dict(row)
        mapped = show_title.get(str(row.get("rating_key")))
        if mapped:
            item["title"] = mapped
        aligned_shows.append(item)
    aligned_history = []
    for row in history:
        item = dict(row)
        if item.get("media_type") == "movie":
            mapped = movie_title.get(str(item.get("rating_key")))
            if mapped:
                item["title"], item["year"] = mapped[0], mapped[1]
        elif item.get("media_type") == "episode":
            mapped = show_title.get(str(item.get("grandparent_rating_key")))
            if mapped:
                item["grandparent_title"] = mapped
        aligned_history.append(item)

    season_quality = {}
    for show in series:
        by_season = {}  # type: Dict[int, Dict]
        for episode in episode_files.get(int(show["id"])) or []:
            number = int(episode.get("seasonNumber") or 0)
            if number and number not in by_season:
                by_season[number] = episode
        for number, episode in by_season.items():
            quality = ((episode.get("quality") or {}).get("quality")) or {}
            media_info = episode.get("mediaInfo") or {}
            res = model.resolution_label(quality.get("resolution") or media_info.get("resolution"))
            season_quality["season-%s-%s" % (show["id"], number)] = {
                "quality": model.quality_label(quality, res),
                "codec": str(media_info.get("videoCodec") or "").upper(),
                "resolution": res,
            }

    torrents, torrent_rows = _torrent_flags(cfg, movies, series, episode_files)
    quota = _quota(store, movies, series)
    payloads = {
        "radarr_movies.json": movies,
        "sonarr_series.json": series,
        "get_library_media_info_movies.json": _wrap(aligned_movies),
        "get_library_media_info_shows.json": _wrap(aligned_shows),
        "get_library_media_info_seasons.json": _wrap(seasons_media),
        "get_history.json": _wrap(aligned_history),
        "get_users_table.json": _wrap(users),
        "get_libraries.json": {"response": {"result": "success", "data": libraries}},
        "torrents.json": torrents,
        "preview_flags.json": {"kept": [], "no_poster": [], "season_quality": season_quality},
        "quota.json": quota,
        "reclaim_report.json": {
            "leftovers": {"enabled": False, "error": None, "items": [], "torrents": 0},
            "junk": [], "files": [], "duplicates": [],
        },
        "directories.json": {"ts": int(time.time()), "total": 0, "root_path": "",
                             "root": {"bytes": 0, "children": {}}},
    }
    index = {
        "movies": {int(m["id"]): m for m in movies},
        "series": {int(s["id"]): s for s in series},
        "episode_files": episode_files,
        "torrents": torrent_rows,
        "thumbs": {},
    }
    for movie in movies:
        if movie.get("_thumb"):
            index["thumbs"]["movie-%s" % movie["id"]] = movie["_thumb"]
    for show in series:
        if show.get("_thumb"):
            index["thumbs"]["show-%s" % show["id"]] = show["_thumb"]
    return payloads, index


def _quota(store, movies: List[Dict], series: List[Dict]) -> Dict:
    reading = store.latest_reading() if store is not None else None
    used = int(reading["used"]) if reading else 0
    total = int(reading["total"]) if reading else 0
    movie_bytes = 0
    for movie in movies:
        if movie.get("hasFile"):
            movie_bytes += int((movie.get("movieFile") or {}).get("size") or movie.get("sizeOnDisk") or 0)
    tv_bytes = 0
    for show in series:
        for season in show.get("seasons") or []:
            tv_bytes += int((season.get("statistics") or {}).get("sizeOnDisk") or 0)
    other = max(used - movie_bytes - tv_bytes, 0)
    history = {"7d": [], "30d": [], "90d": [], "1y": []}
    if store is not None and reading:
        now = int(time.time())
        spans = {"7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400, "1y": 365 * 86400}
        for key, span in spans.items():
            history[key] = [[ts, 0, 0, used_at, total_at]
                            for ts, used_at, total_at in store.history(now - span)]
    return {
        "used": used, "total": total,
        "other_bytes": other, "junk_bytes": 0,
        "history": history,
    }


def _torrent_client(cfg: Config) -> Optional[transmission.Client]:
    if not cfg.tr_enabled:
        return None
    url = cfg.tr_url or transmission.detect_url()
    if not url:
        return None
    return transmission.Client(url, cfg.tr_username, cfg.tr_password)


def _torrent_flags(cfg: Config, movies: List[Dict], series: List[Dict],
                   episode_files: Dict[int, List[Dict]]) -> Tuple[List[str], List[Dict]]:
    client = _torrent_client(cfg)
    if client is None:
        return [], []
    try:
        rows = transmission.list_torrents(client)
    except transmission.TransmissionError:
        return [], []
    flags = []
    for movie in movies:
        paths = _movie_paths(movie)
        if _paths_hit(paths, rows):
            flags.append("movie-%s" % movie["id"])
    for show in series:
        for episode in episode_files.get(int(show["id"])) or []:
            number = int(episode.get("seasonNumber") or 0)
            path = match.norm_path(episode.get("path") or "")
            if number and path and _paths_hit([path], rows):
                flag = "season-%s-%s" % (show["id"], number)
                if flag not in flags:
                    flags.append(flag)
    return flags, rows


def _movie_paths(movie: Dict) -> List[str]:
    paths = []
    folder = match.norm_path(movie.get("path") or "")
    if folder:
        paths.append(folder)
    file_path = match.norm_path(((movie.get("movieFile") or {}).get("path")) or "")
    if file_path:
        paths.append(file_path)
    return paths


def _paths_hit(paths: List[str], torrents: List[Dict]) -> bool:
    wanted = [match.norm_path(p) for p in paths if p]
    for torrent in torrents:
        owned = torrent.get("paths") or []
        for path in wanted:
            for other in owned:
                if path == other or path.startswith(other + os.sep) or other.startswith(path + os.sep):
                    return True
    return False


def keeps_path(cfg: Config) -> str:
    return os.path.join(cfg.data_dir, "keeps.json")


def load_keeps(cfg: Config) -> Optional[List[str]]:
    path = keeps_path(cfg)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if isinstance(data, list):
        return [str(item) for item in data]
    return None


def save_keeps(cfg: Config, ids: List[str]) -> None:
    os.makedirs(cfg.data_dir, exist_ok=True)
    path = keeps_path(cfg)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(sorted(set(ids)), fh)
    os.replace(tmp, path)


def apply_keeps(entries: List[Dict], kept: Optional[List[str]]) -> None:
    if kept is None:
        return
    wanted = set(kept)
    for entry in entries:
        entry["kept"] = entry["id"] in wanted
