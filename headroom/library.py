"""Sync the library into SQLite, then serve pages from that cache.

The hourly job reads movie and series lists plus one history page.
Library metadata refreshes when the UI is opened and stale, at the daily
reconcile hour, or on Refresh now. Page requests never call the services.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import localdb, match, servarr, transmission
from .config import Config
from .preview import model
from .radarr import Radarr
from .servarr import ServiceError
from . import snapshots
from .snapshots import movie_bytes as radarr_bytes, split_other, tv_bytes as sonarr_bytes
from .sonarr import Sonarr
from .tautulli import Tautulli, _history_key

log = logging.getLogger("headroom.library")

_LOCK = threading.Lock()
_RUNNING = False
_INDEX = {"at": 0, "index": None}  # type: Dict[str, Any]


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
        _INDEX["at"] = 0
        _INDEX["index"] = None
    model.clear_runtime()


def activate(cfg: Config, store=None) -> str:
    """Point the view model at fixtures or at the last stored library.

    Never contacts Tautulli, Sonarr or Radarr.
    """
    mode = source_of(cfg)
    if mode == "fixture":
        model.clear_runtime()
        model.use_runtime(None, None)
        return mode
    payloads = load_payloads(store)
    model.use_runtime(payloads, int(time.time()))
    return mode


def load_payloads(store) -> Dict[str, Any]:
    state = store.library_state() if store is not None else None
    if state and state.get("payloads"):
        return state["payloads"]
    if state and state.get("error"):
        raise LibraryError("Library", state["error"])
    raise LibraryError("Library", "The library has not been synced yet.")


def snapshot(cfg: Config, store=None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    payloads = load_payloads(store)
    return payloads, cached_index(cfg, store)


def cached_index(cfg: Config, store=None) -> Dict[str, Any]:
    state = store.library_state() if store is not None else None
    if not state or state.get("movies") is None:
        raise LibraryError("Library", (state or {}).get("error") or "The library has not been synced yet.")
    movies = state["movies"] or []
    series = state["series"] or []
    thumbs = {}
    payloads = state.get("payloads") or {}
    for movie in movies:
        if movie.get("_thumb"):
            thumbs["movie-%s" % movie["id"]] = movie["_thumb"]
    for show in series:
        if show.get("_thumb"):
            thumbs["show-%s" % show["id"]] = show["_thumb"]
    index = {
        "movies": {int(m["id"]): m for m in movies},
        "series": {int(s["id"]): s for s in series},
        "episode_files": {},
        "torrents": (payloads.get("_torrents") or []),
        "thumbs": thumbs,
    }
    return index


def sync_status(cfg: Config, store) -> Dict[str, Any]:
    if source_of(cfg) != "live" or store is None:
        return {"live": False, "label": "", "tip": "", "can_refresh": False, "synced_at": None,
                "history_incomplete": False}
    state = store.library_state() or {}
    synced = state.get("synced_at")
    label = "Not synced yet" if not synced else "Synced %s" % model.format_ago(int(synced))
    bits = []
    if state.get("kind"):
        bits.append("%s sync" % state["kind"])
    if state.get("calls") is not None:
        bits.append("%s calls" % state["calls"])
    if state.get("duration") is not None:
        bits.append("%.1fs" % float(state["duration"]))
    if state.get("error"):
        bits.append(state["error"])
    if state.get("history_source"):
        bits.append("History from %s." % state["history_source"])
    if state.get("plex_source"):
        bits.append("Paths from %s." % state["plex_source"])
    bits.append(
        "Hourly snapshot. Library refresh when this page is opened and the last "
        "refresh is older than %d min. Full reconcile at %s." % (
            max(1, cfg.library_ui_seconds // 60), cfg.library_reconcile_at))
    refresh_at = int(state.get("refresh_at") or 0)
    can = (time.time() - refresh_at) >= cfg.library_refresh_seconds and not _RUNNING
    return {
        "live": True, "label": label, "tip": " ".join(bits),
        "can_refresh": can, "synced_at": synced, "error": state.get("error"),
        "calls": state.get("calls"), "duration": state.get("duration"),
        "history_incomplete": False,
    }


def due(cfg: Config, store, now: Optional[int] = None) -> bool:
    return hourly_due(cfg, store, now)


def hourly_due(cfg: Config, store, now: Optional[int] = None) -> bool:
    stamp = int(now if now is not None else time.time())
    state = store.library_state() or {}
    if state.get("next_at") and stamp < int(state["next_at"]) and state.get("error"):
        return False
    if not state.get("hourly_at"):
        return True
    return stamp - int(state["hourly_at"]) >= cfg.library_hourly_seconds


def daily_due(cfg: Config, store, now: Optional[int] = None) -> bool:
    stamp = int(now if now is not None else time.time())
    local = time.localtime(stamp)
    today = time.strftime("%Y-%m-%d", local)
    state = store.library_state() or {}
    if state.get("daily_day") == today:
        return False
    hour, minute = [int(part) for part in cfg.library_reconcile_at.split(":")]
    return (local.tm_hour, local.tm_min) >= (hour, minute)


def maybe_ui_refresh(cfg: Config, store) -> None:
    """Start a background library refresh if the cached copy is stale. Never blocks the page."""
    if source_of(cfg) != "live" or store is None or _RUNNING:
        return
    state = store.library_state() or {}
    if state.get("error") and state.get("next_at") and time.time() < int(state["next_at"]):
        return
    library_at = state.get("library_at")
    stale = (not library_at) or (time.time() - int(library_at) >= cfg.library_ui_seconds)
    if state.get("payloads") and not stale and not state.get("dirty"):
        return
    if not state.get("payloads") and not stale and state.get("error"):
        return
    threading.Thread(target=_ui_job, args=(cfg, store), name="library-ui", daemon=True).start()


def _ui_job(cfg: Config, store) -> None:
    try:
        sync(cfg, store, full=False)
    except Exception:
        log.exception("Library refresh after opening the UI failed")


def request_refresh(cfg: Config, store) -> Dict[str, Any]:
    state = store.library_state() or {}
    last = int(state.get("refresh_at") or 0)
    wait = cfg.library_refresh_seconds - (time.time() - last)
    if wait > 0:
        raise LibraryError("Library", "Refresh is limited to once a minute. Try again in %d seconds." % int(wait + 0.5))
    if _RUNNING:
        raise LibraryError("Library", "A library sync is already running.")
    store.save_library_state(refresh_at=int(time.time()))
    threading.Thread(target=_refresh_job, args=(cfg, store), name="library-refresh", daemon=True).start()
    return {"ok": True, "started": True}


def _refresh_job(cfg: Config, store) -> None:
    try:
        sync(cfg, store, full=False, force=True)
    except Exception:
        log.exception("Manual library refresh failed")


def _marks(movies: List[Dict], series: List[Dict], store) -> Dict[str, Any]:
    rows = store.history_rows() if store is not None else []
    latest = _history_key(rows[0]) if rows else ""
    return {
        "movie_count": len(movies),
        "movie_bytes": sum(int(movie.get("sizeOnDisk") or 0) for movie in movies),
        "series_count": len(series),
        "series_bytes": sonarr_bytes(series),
        "history_latest": latest,
    }


def _unchanged(state: Dict, movies: List[Dict], series: List[Dict], latest: str) -> bool:
    marks = _marks(movies, series, None)
    return (
        state.get("movie_count") == marks["movie_count"]
        and state.get("movie_bytes") == marks["movie_bytes"]
        and state.get("series_count") == marks["series_count"]
        and state.get("series_bytes") == marks["series_bytes"]
        and (state.get("history_latest") or "") == latest
    )


def hourly(cfg: Config, store, now: Optional[int] = None) -> Dict[str, Any]:
    """Movie list and series list, plus history when the API is the source. Then the snapshot."""
    global _RUNNING
    if source_of(cfg) != "live":
        return {"ok": True, "calls": 0, "duration": 0, "kind": "fixture"}
    with _LOCK:
        if _RUNNING:
            return {"ok": False, "calls": 0, "duration": 0, "kind": "busy"}
        _RUNNING = True
    started = time.time()
    servarr.begin_count()
    state = store.library_state() or {}
    try:
        movies = Radarr(cfg.radarr_url, cfg.radarr_api_key).movies()
        series = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key).series()
        tautulli = Tautulli(cfg.tautulli_url, cfg.tautulli_api_key)
        page, history_done = _pull_history(cfg, store, tautulli, incremental_only=bool(state.get("history_complete")))
        latest = ""
        rows_now = store.history_rows()
        if rows_now:
            latest = _history_key(rows_now[0])
        payloads = state.get("payloads")
        movies_media = _payload_rows(payloads, "get_library_media_info_movies.json")
        shows_media = _payload_rows(payloads, "get_library_media_info_shows.json")
        meta_before = servarr.call_count()
        if movies_media or shows_media:
            payloads, movies, series = _assemble(
                cfg, store, tautulli, movies, series, movies_media, shows_media,
                _payload_rows(payloads, "get_users_table.json"),
                ((payloads or {}).get("get_libraries.json") or {}).get("response", {}).get("data") or [],
                history_done,
                (payloads or {}).get("torrents.json"),
                (payloads or {}).get("_torrents"),
            )
            state["payloads"] = payloads
        elif page and payloads and payloads.get("get_history.json"):
            payloads = dict(payloads)
            payloads["get_history.json"] = _wrap(store.history_rows())
            flags = dict(payloads.get("preview_flags.json") or {})
            flags["history_incomplete"] = False
            payloads["preview_flags.json"] = flags
            state["payloads"] = payloads
        meta_calls = servarr.call_count() - meta_before
        unchanged = (
            bool(state.get("movies") is not None)
            and _unchanged(state, movies, series, latest)
            and not page
            and meta_calls == 0
        )
        stamp = int(now if now is not None else time.time())
        if unchanged:
            snapshots.capture(cfg, store, stamp, movies=movies, series=series)
            calls = servarr.call_count()
            duration = time.time() - started
            store.save_library_state(
                hourly_at=stamp, kind="hourly", calls=calls,
                duration=round(duration, 2), error=None, failures=0, next_at=None,
            )
            log.info("Hourly job finished in %.1fs with %d calls; library unchanged", duration, calls)
            return {"ok": True, "calls": calls, "duration": duration, "kind": "hourly", "unchanged": True}
        marks = _marks(movies, series, store)
        snapshots.capture(cfg, store, stamp, movies=movies, series=series)
        calls = servarr.call_count()
        duration = time.time() - started
        store.save_library_state(
            payloads=state.get("payloads"), movies=movies, series=series,
            hourly_at=stamp, kind="hourly",
            calls=calls, duration=round(duration, 2), error=None, failures=0,
            next_at=None, dirty="library",
            history_complete=1 if history_done else 0,
            **marks
        )
        log.info("Hourly job finished in %.1fs with %d calls", duration, calls)
        return {"ok": True, "calls": calls, "duration": duration, "kind": "hourly", "unchanged": False}
    except ServiceError as exc:
        duration = time.time() - started
        calls = servarr.call_count()
        failures = int(state.get("failures") or 0) + 1
        backoff = min(cfg.library_hourly_seconds, 60 * (2 ** min(failures, 4)))
        store.save_library_state(
            error=str(exc), failures=failures, calls=calls,
            duration=round(duration, 2), next_at=int(time.time()) + backoff, kind="hourly",
        )
        log.warning("Hourly job failed after %d calls in %.1fs: %s", calls, duration, exc)
        raise LibraryError(exc.service, str(exc)) from None
    finally:
        with _LOCK:
            _RUNNING = False


def mark_dirty(store, reason: str) -> None:
    store.save_library_state(dirty=reason)


def targeted(cfg: Config, store, source: str) -> Dict[str, Any]:
    """Small sync after a webhook: one list, or one history page."""
    global _RUNNING
    if source_of(cfg) != "live":
        return {"ok": True, "calls": 0, "kind": "fixture"}
    with _LOCK:
        if _RUNNING:
            store.save_library_state(dirty=source)
            return {"ok": False, "calls": 0, "kind": "busy"}
        _RUNNING = True
    started = time.time()
    servarr.begin_count()
    try:
        state = store.library_state() or {}
        movies = list(state.get("movies") or [])
        series = list(state.get("series") or [])
        if source == "radarr":
            movies = Radarr(cfg.radarr_url, cfg.radarr_api_key).movies()
        elif source == "sonarr":
            series = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key).series()
        else:
            known = store.history_ids()
            page = Tautulli(cfg.tautulli_url, cfg.tautulli_api_key).history(known or None, max_pages=1)
            if page:
                store.add_history(page)
        marks = _marks(movies, series, store)
        calls = servarr.call_count()
        duration = time.time() - started
        store.save_library_state(
            movies=movies or state.get("movies"), series=series or state.get("series"),
            dirty="library", kind="webhook", calls=calls, duration=round(duration, 2),
            **marks
        )
        log.info("Webhook %s sync finished in %.1fs with %d calls", source, duration, calls)
        return {"ok": True, "calls": calls, "duration": duration, "kind": "webhook"}
    except ServiceError as exc:
        calls = servarr.call_count()
        log.warning("Webhook %s sync failed after %d calls: %s", source, calls, exc)
        store.save_library_state(dirty=source, error=str(exc), calls=calls, kind="webhook")
        raise LibraryError(exc.service, str(exc)) from None
    finally:
        with _LOCK:
            _RUNNING = False


def sync(cfg: Config, store, full: Optional[bool] = None, force: bool = False) -> Dict[str, Any]:
    """Fetch services sequentially and store the library. Returns call count and duration."""
    global _RUNNING
    if source_of(cfg) != "live":
        return {"ok": True, "calls": 0, "duration": 0, "kind": "fixture"}
    with _LOCK:
        if _RUNNING:
            return {"ok": False, "calls": 0, "duration": 0, "kind": "busy"}
        _RUNNING = True
    started = time.time()
    servarr.begin_count()
    state = store.library_state() or {}
    if full is None:
        full = False
    kind = "full" if full else "library"
    try:
        payloads, movies, series = _sync(cfg, store, full)
        duration = time.time() - started
        calls = servarr.call_count()
        now = int(time.time())
        marks = _marks(movies, series, store)
        store.save_library_state(
            payloads=payloads, movies=movies, series=series, synced_at=now,
            library_at=now, full_at=now if full else state.get("full_at"),
            daily_day=time.strftime("%Y-%m-%d") if full else state.get("daily_day"),
            kind=kind, calls=calls, duration=round(duration, 2), error=None,
            failures=0, next_at=None, dirty=None, **marks
        )
        invalidate()
        log.info("Library %s sync finished in %.1fs with %d calls", kind, duration, calls)
        return {"ok": True, "calls": calls, "duration": duration, "kind": kind}
    except ServiceError as exc:
        duration = time.time() - started
        calls = servarr.call_count()
        failures = int(state.get("failures") or 0) + 1
        backoff = min(cfg.library_hourly_seconds, 60 * (2 ** min(failures, 4)))
        store.save_library_state(
            error=str(exc), failures=failures, calls=calls,
            duration=round(duration, 2), next_at=int(time.time()) + backoff, kind=kind,
        )
        log.warning("Library %s sync failed after %d calls in %.1fs: %s",
                    kind, calls, duration, exc)
        raise LibraryError(exc.service, str(exc)) from None
    finally:
        with _LOCK:
            _RUNNING = False


def _sync(cfg: Config, store, full: bool) -> Tuple[Dict[str, Any], List[Dict], List[Dict]]:
    tautulli = Tautulli(cfg.tautulli_url, cfg.tautulli_api_key)
    sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
    radarr = Radarr(cfg.radarr_url, cfg.radarr_api_key)

    movies = radarr.movies()
    for movie in movies:
        if movie.get("movieFile") and not movie.get("hasFile"):
            movie["hasFile"] = True
    series = sonarr.series()

    libraries = tautulli.libraries()
    movies_media = []  # type: List[Dict]
    shows_media = []  # type: List[Dict]
    for lib in libraries:
        kind = str(lib.get("section_type") or "")
        section = lib.get("section_id")
        if kind == "movie":
            movies_media.extend(tautulli.library_media(section))
        elif kind == "show":
            shows_media.extend(tautulli.library_media(section))

    users = _load_users(cfg, tautulli)
    movies_media, shows_media, plex_source = _enrich_from_plex(cfg, movies_media, shows_media)
    _fresh, history_done = _pull_history(cfg, store, tautulli, incremental_only=bool((store.library_state() or {}).get("history_complete")))
    store.save_library_state(plex_source=plex_source)
    torrents, torrent_rows = _torrent_flags(cfg, movies, series)
    return _assemble(cfg, store, tautulli, movies, series, movies_media, shows_media,
                     users, libraries, history_done, torrents, torrent_rows)


def _payload_rows(payloads, name: str) -> List[Dict]:
    if not payloads:
        return []
    data = ((payloads.get(name) or {}).get("response") or {}).get("data") or {}
    if isinstance(data, list):
        return list(data)
    return list(data.get("data") or [])


def _assemble(cfg, store, tautulli, movies, series, movies_media, shows_media,
              users, libraries, history_done, torrents=None, torrent_rows=None):
    mappings = cfg.library_path_map
    history = store.history_rows()
    budget = {"left": cfg.library_metadata_budget}
    movie_by_id = match._index_ids(movies, {"tmdb": "tmdbId", "imdb": "imdbId"})
    movie_by_path = match.movie_paths(movies)
    show_by_id = match._index_ids(series, {"tvdb": "tvdbId", "imdb": "imdbId", "tmdb": "tmdbId"})
    show_by_path = match.show_paths(series)

    plex_for_movie = {}
    for row in movies_media:
        hit, thumb = _match_row(store, tautulli, row, "movie", movies, movie_by_id,
                                movie_by_path, mappings, budget, cfg)
        if hit is None:
            continue
        plex_for_movie[int(hit["id"])] = row
        hit["_plex_key"] = str(row.get("rating_key") or "")
        hit["_thumb"] = thumb

    plex_for_show = {}
    for row in shows_media:
        hit, thumb = _match_row(store, tautulli, row, "show", series, show_by_id,
                                show_by_path, mappings, budget, cfg)
        if hit is None:
            continue
        plex_for_show[int(hit["id"])] = row
        hit["_plex_key"] = str(row.get("rating_key") or "")
        hit["_thumb"] = thumb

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
        show_media = plex_for_show.get(int(show["id"])) or {}
        res = model.resolution_label(show_media.get("video_resolution"))
        for season in show.get("seasons") or []:
            number = int(season.get("seasonNumber") or 0)
            if not number:
                continue
            season_quality["season-%s-%s" % (show["id"], number)] = {
                "quality": ("WEB-DL %s" % res) if res else "",
                "codec": str(show_media.get("video_codec") or "").upper(),
                "resolution": res,
            }

    if torrents is None or torrent_rows is None:
        torrents, torrent_rows = _torrent_flags(cfg, movies, series)
    quota = _quota(store, movies, series)
    payloads = {
        "radarr_movies.json": movies,
        "sonarr_series.json": series,
        "get_library_media_info_movies.json": _wrap(aligned_movies),
        "get_library_media_info_shows.json": _wrap(aligned_shows),
        "get_library_media_info_seasons.json": _wrap([]),
        "get_history.json": _wrap(aligned_history),
        "get_users_table.json": _wrap(users),
        "get_libraries.json": {"response": {"result": "success", "data": libraries}},
        "torrents.json": torrents,
        "_torrents": torrent_rows,
        "preview_flags.json": {"kept": [], "no_poster": [], "season_quality": season_quality,
                               "history_incomplete": False},
        "quota.json": quota,
        "reclaim_report.json": {
            "leftovers": {"enabled": False, "error": None, "items": [], "torrents": 0},
            "junk": [], "files": [], "duplicates": [],
        },
        "directories.json": {"ts": int(time.time()), "total": 0, "root_path": "",
                             "root": {"bytes": 0, "children": {}}},
    }
    return payloads, movies, series


def _match_row(store, tautulli, row, kind, items, by_id, by_path, mappings, budget, cfg):
    key = str(row.get("rating_key") or "")
    stamp = str(row.get("updated_at") or row.get("added_at") or "")
    cached = store.plex_meta(key) if key else None
    title_hit, ambiguous = match.match_title_year(row.get("title") or "", row.get("year"), items)
    paths = _row_paths(row)
    cached_meta = cached.get("meta") if cached else None
    if cached_meta and not cached_meta.get("missing"):
        paths = paths or match.metadata_paths(cached_meta)
    path_hit = (match.match_movie_path(paths, by_path, mappings) if kind == "movie"
                else match.match_show_path(paths, by_path, mappings))
    hit = title_hit or path_hit
    meta = cached_meta if cached_meta and not cached_meta.get("missing") else None
    if row.get("guids"):
        meta = dict(meta or {})
        meta["guids"] = list(row.get("guids") or [])
        for guid_kind, ident in match.guids_from_metadata(meta).items():
            guid_hit = by_id.get((guid_kind, ident))
            if guid_hit is not None:
                hit = guid_hit
                ambiguous = False
                break
    need_meta = hit is None or ambiguous
    if need_meta and key and _metadata_due(cached, cfg):
        if budget["left"] > 0:
            budget["left"] -= 1
            fetched = tautulli.metadata(key)
            if fetched is None:
                retry = int(time.time()) + cfg.library_metadata_retry_days * 86400
                store.save_plex_meta(key, stamp, row.get("thumb") or "",
                                     {"missing": True, "retry_at": retry})
            else:
                meta = fetched
                store.save_plex_meta(key, stamp, fetched.get("thumb") or row.get("thumb") or "", fetched)
                paths = paths or match.metadata_paths(fetched)
                path_hit = path_hit or (match.match_movie_path(paths, by_path, mappings) if kind == "movie"
                                        else match.match_show_path(paths, by_path, mappings))
    guid_hit = None
    if meta:
        for guid_kind, ident in match.guids_from_metadata(meta).items():
            guid_hit = by_id.get((guid_kind, ident))
            if guid_hit is not None:
                break
    if guid_hit is not None and (hit is None or ambiguous or (path_hit is not None and path_hit is not guid_hit)):
        hit = guid_hit
    elif hit is None:
        hit = path_hit or guid_hit
    thumb = ""
    if meta:
        thumb = meta.get("thumb") or ""
    if not thumb and cached:
        thumb = cached.get("thumb") or ""
    if not thumb:
        thumb = row.get("thumb") or ""
    return hit, thumb


def _metadata_due(cached, cfg) -> bool:
    if not cached or not cached.get("meta"):
        return True
    meta = cached["meta"]
    if meta.get("missing"):
        return int(time.time()) >= int(meta.get("retry_at") or 0)
    return False


def _pull_history(cfg, store, tautulli, incremental_only: bool) -> Tuple[List[Dict], bool]:
    """Load history from the local Tautulli database, or from the API at night."""
    local_rows, local_done = _pull_local_history(cfg, store)
    if local_done:
        return local_rows, True
    state = store.library_state() or {}
    if state.get("history_complete") or incremental_only:
        known = store.history_ids()
        rows = tautulli.history(known or None, max_pages=1, length=cfg.library_history_page_size)
        if rows:
            store.add_history(rows)
        store.save_library_state(history_source="Tautulli API", history_complete=1)
        return rows, True
    if not _in_history_window(cfg):
        store.save_library_state(history_source="Tautulli media rows")
        return [], False
    cursor = int(state.get("history_cursor") or 0)
    fetched = []
    complete = False
    page_size = cfg.library_history_backfill_size
    for _ in range(cfg.library_history_pages):
        chunk, total = tautulli.history_page_total(cursor, page_size)
        if chunk:
            store.add_history(chunk)
            fetched.extend(chunk)
        cursor += len(chunk)
        if not chunk or (total and cursor >= total) or len(chunk) < page_size:
            complete = True
            break
    store.save_library_state(
        history_cursor=cursor, history_complete=1 if complete else 0,
        history_source="Tautulli API",
    )
    return fetched, complete


def _pull_local_history(cfg, store) -> Tuple[List[Dict], bool]:
    path = localdb.detect_tautulli(cfg.tautulli_db_path)
    if not path:
        return [], False
    state = store.library_state() or {}
    after = int(state.get("history_max_id") or 0)
    try:
        rows, highest = localdb.read_tautulli_history(path, after)
    except localdb.LocalDbError as exc:
        log.warning("Tautulli database unavailable, using the API: %s", exc)
        return [], False
    if rows:
        store.add_history(rows)
    store.save_library_state(
        history_max_id=highest, history_complete=1, history_source="Tautulli database",
    )
    return rows, True


def _in_history_window(cfg, now: Optional[int] = None) -> bool:
    stamp = time.localtime(now if now is not None else time.time())
    current = stamp.tm_hour * 60 + stamp.tm_min
    start = _clock_minutes(cfg.library_history_window_start)
    end = _clock_minutes(cfg.library_history_window_end)
    if start == end:
        return True
    if start < end:
        return start <= current < end
    return current >= start or current < end


def _clock_minutes(value: str) -> int:
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def _load_users(cfg, tautulli) -> List[Dict]:
    path = localdb.detect_tautulli(cfg.tautulli_db_path)
    if path:
        try:
            rows = localdb.read_tautulli_users(path)
            if rows:
                return rows
        except localdb.LocalDbError as exc:
            log.warning("Tautulli users database unavailable, using the API: %s", exc)
    return tautulli.users()


def _enrich_from_plex(cfg, movies_media, shows_media):
    path = localdb.detect_plex(cfg.plex_db_path)
    if not path:
        return movies_media, shows_media, "Tautulli media rows"
    try:
        items = localdb.read_plex_items(path)
    except localdb.LocalDbError as exc:
        log.warning("Plex database unavailable, matching by title and year: %s", exc)
        return movies_media, shows_media, "title and year"
    movies_media = [localdb.enrich_media_row(row, items) for row in movies_media]
    shows_media = [localdb.enrich_media_row(row, items) for row in shows_media]
    return movies_media, shows_media, "Plex database"


def load_item_history(cfg, store, rating_key: str, show: bool = False) -> List[Dict]:
    """Return cached plays for one title, reading locally or from the API on demand."""
    cached = store.item_history(str(rating_key)) if store is not None else None
    if cached and cached.get("rows") is not None:
        return list(cached["rows"])
    rows = [row for row in (store.history_rows() if store is not None else [])
            if str(row.get("grandparent_rating_key") if show else row.get("rating_key") or "") == str(rating_key)]
    if rows:
        store.save_item_history(str(rating_key), rows)
        return rows
    path = localdb.detect_tautulli(cfg.tautulli_db_path)
    if path:
        try:
            local_rows, _highest = localdb.read_tautulli_history(path, 0)
            rows = [row for row in local_rows
                    if str(row.get("grandparent_rating_key") if show else row.get("rating_key") or "") == str(rating_key)]
            store.save_item_history(str(rating_key), rows)
            return rows
        except localdb.LocalDbError as exc:
            log.warning("Tautulli database unavailable for item history: %s", exc)
    tautulli = Tautulli(cfg.tautulli_url, cfg.tautulli_api_key)
    rows = tautulli.history_for(rating_key, show=show)
    if store is not None:
        store.add_history(rows)
        store.save_item_history(str(rating_key), rows)
    return rows


def _row_paths(row: Dict) -> List[str]:
    paths = []
    if row.get("file"):
        paths.append(str(row["file"]))
    for path in row.get("files") or []:
        paths.append(str(path))
    paths.extend(match.metadata_paths(row))
    return paths


def _wrap(rows: List[Dict]) -> Dict:
    return {"response": {"result": "success", "data": {"data": rows,
            "recordsFiltered": len(rows), "recordsTotal": len(rows)}}}


def _quota(store, movies: List[Dict], series: List[Dict]) -> Dict:
    reading = store.latest_reading() if store is not None else None
    used = int(reading["used"]) if reading else 0
    total = int(reading["total"]) if reading else 0
    movie_bytes = radarr_bytes(movies)
    tv_bytes = sonarr_bytes(series)
    other = split_other(used, movie_bytes, tv_bytes)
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


def _torrent_flags(cfg: Config, movies: List[Dict], series: List[Dict]) -> Tuple[List[str], List[Dict]]:
    client = _torrent_client(cfg)
    if client is None:
        return [], []
    try:
        rows = transmission.list_torrents(client)
    except transmission.TransmissionError:
        return [], []
    flags = []
    for movie in movies:
        if _paths_hit(_movie_paths(movie), rows):
            flags.append("movie-%s" % movie["id"])
    for show in series:
        folder = match.norm_path(show.get("path") or "")
        if not folder or not _paths_hit([folder], rows):
            continue
        for season in show.get("seasons") or []:
            number = int(season.get("seasonNumber") or 0)
            if number:
                flags.append("season-%s-%s" % (show["id"], number))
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


def poster_bytes(cfg: Config, store, entry_id: str) -> Optional[Tuple[bytes, str]]:
    """Return a cached poster, fetching Tautulli only on a cache miss."""
    folder = os.path.join(cfg.data_dir, "posters")
    os.makedirs(folder, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in entry_id)
    body_path = os.path.join(folder, safe + ".img")
    type_path = os.path.join(folder, safe + ".type")
    if os.path.isfile(body_path):
        with open(body_path, "rb") as fh:
            body = fh.read()
        content_type = "image/jpeg"
        if os.path.isfile(type_path):
            with open(type_path, encoding="utf-8") as fh:
                content_type = fh.read().strip() or content_type
        return body, content_type
    try:
        index = cached_index(cfg, store)
    except LibraryError:
        return None
    thumb = (index.get("thumbs") or {}).get(entry_id)
    if not thumb and entry_id.startswith("season-"):
        thumb = (index.get("thumbs") or {}).get("show-" + entry_id.split("-")[1])
    if not thumb:
        return None
    body, content_type = Tautulli(cfg.tautulli_url, cfg.tautulli_api_key).poster(thumb)
    with open(body_path, "wb") as fh:
        fh.write(body)
    with open(type_path, "w", encoding="utf-8") as fh:
        fh.write(content_type)
    return body, content_type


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
