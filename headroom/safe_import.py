"""Import a completed replacement first; remove the old library file only after confirmation."""

import logging
import os
import re
import time

from .servarr import ServiceError

log = logging.getLogger("headroom.imports")
TIMEOUT = 30 * 60


def R():
    from . import replace
    return replace


def client(cfg, item_id):
    r = R()
    if item_id.startswith("movie-"):
        return r.Radarr(cfg.radarr_url, cfg.radarr_api_key)
    return r.Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)


def movie_candidates(radarr, movie_id, folder, library_folder=""):
    """Radarr can return the existing library file when folder and movieId name a single file."""
    r = R()
    found = radarr.manual_import(folder, movie_id) or []
    filtered = r._download_imports(found, folder, library_folder)
    if filtered:
        return found, filtered
    getter = getattr(radarr, "get", None)
    if getter is None:
        return found, filtered
    download_ids = []
    try:
        for q in radarr.queue() or []:
            if int(q.get("movieId") or 0) == movie_id and os.path.normpath(r._output_folder(q) or ".") == os.path.normpath(folder):
                if q.get("downloadId"):
                    download_ids.append(str(q["downloadId"]))
    except ServiceError:
        raise
    queries = [{"downloadId": d, "movieId": movie_id, "folder": folder, "filterExistingFiles": "false"}
               for d in dict.fromkeys(download_ids)]
    queries.append({"folder": folder, "filterExistingFiles": "false"})
    for query in queries:
        rows = getter("/api/v3/manualimport", query) or []
        rows = [x for x in rows if x.get("path")]
        filtered = r._download_imports(rows, folder, library_folder)
        if filtered:
            return rows, filtered
    return found, []


def _reasons(row):
    out = []
    for rejection in row.get("rejections") or []:
        out.append(str(rejection.get("reason") or "") if isinstance(rejection, dict) else str(rejection or ""))
    return out


def _allowed(reason):
    r = R()
    low = reason.lower()
    return bool(r._UPGRADE_REJECTION.search(reason)) or "upgrade" in low or "equal" in low


def start(cfg, store, item_id, job, folder):
    """Submit one manual import and check immediately. Returns 'imported' or 'waiting'."""
    r = R()
    c = client(cfg, item_id)
    rows_queue = r._queue_rows(cfg, item_id)
    queue = next((q for q in rows_queue if r._output_folder(q) == folder), {})
    payload = []
    old = []
    if item_id.startswith("movie-"):
        mid = int(item_id.split("-")[1])
        movie = c.movie(mid)
        raw, found = movie_candidates(c, mid, folder, str(movie.get("path") or ""))
        if not found:
            return "waiting"
        chosen = found[0] if len(found) == 1 else max(found, key=lambda x: int(x.get("size") or 0))
        existing = movie.get("movieFile") or {}
        if existing:
            old.append({"id": existing.get("id"), "path": existing.get("path") or "",
                        "size": int(existing.get("size") or 0)})
        selected = [(chosen, [])]
        series = None
    else:
        _, sid, season = item_id.split("-")
        found = c.manual_import(folder, int(sid)) or []
        series = c.series_one(int(sid)) if hasattr(c, "series_one") else {}
        root = os.path.normpath(folder)
        filtered = []
        for row in found:
            path = str(row.get("path") or "")
            if not path:
                continue
            path = os.path.normpath(path)
            if path != root and not path.startswith(root.rstrip("/") + "/"):
                continue
            if re.search(r"(?:^|[._ -])(sample|trailer)(?:[._ -]|$)", os.path.basename(path), re.I):
                continue
            filtered.append(row)
        if not filtered:
            return "waiting"
        episodes = {int(e["id"]): e for e in c.episodes(int(sid)) if e.get("id") is not None}
        files = {int(f["id"]): f for f in c.episode_files(int(sid)) if f.get("id") is not None}
        selected = []
        wanted = []
        for row in filtered:
            ids = [int(e["id"]) for e in row.get("episodes") or [] if isinstance(e, dict) and e.get("id") is not None]
            if not ids:
                ids = [int(e) for e in row.get("episodeIds") or []]
            if not ids:
                raise r.ReplaceError("Sonarr could not match the download to episodes. The current files were left in place.")
            for eid in ids:
                ep = episodes.get(eid)
                if ep is None or int(ep.get("seasonNumber") if ep.get("seasonNumber") is not None else -1) != int(season):
                    raise r.ReplaceError("Sonarr matched the download to another season. The current files were left in place.")
            selected.append((row, ids))
            for eid in ids:
                fid = int(episodes[eid].get("episodeFileId") or 0)
                if fid and fid in files and not any(o["id"] == fid for o in old):
                    f = files[fid]
                    old.append({"id": fid, "path": f.get("path") or "", "size": int(f.get("size") or 0)})
                wanted.append(eid)

    sources = []
    for row, ids in selected:
        bad = [reason for reason in _reasons(row) if not _allowed(reason)]
        if bad:
            raise r.ReplaceError("The manager rejected the replacement: %s" % "; ".join(bad))
        path = str(row.get("path") or "")
        if not path:
            raise r.ReplaceError("The replacement file has no path. The current file was left in place.")
        if any(o.get("path") and os.path.normpath(o["path"]) == os.path.normpath(path) for o in old):
            raise r.ReplaceError("The replacement points to the current library file.")
        if os.path.exists(path) and os.path.isfile(path) and os.path.getsize(path) <= 0:
            raise r.ReplaceError("The replacement file is empty. The current file was left in place.")
        size = int(row.get("size") or 0)
        if os.path.isfile(path):
            size = os.path.getsize(path)
        current = int(job.get("current_bytes") or 0)
        if item_id.startswith("movie-") and current and size >= current:
            raise r.ReplaceError("The downloaded file is not smaller. The current file was left in place.")
        body = {k: row[k] for k in ("path", "folderName", "quality", "languages", "language",
                                    "releaseGroup", "indexerFlags", "downloadId") if k in row and row[k] is not None}
        if not body.get("downloadId"):
            matching = next((q for q in rows_queue if r._output_folder(q) == folder or
                             (item_id.startswith("season-") and r._output_folder(q) == folder)), queue)
            if matching.get("downloadId"):
                body["downloadId"] = matching["downloadId"]
        if item_id.startswith("movie-"):
            body["movieId"] = int(item_id.split("-")[1])
        else:
            body["seriesId"] = int(item_id.split("-")[1])
            body["episodeIds"] = ids
        payload.append(body)
        original = {}
        if item_id.startswith("season-"):
            original = {str(eid): int(episodes[eid].get("episodeFileId") or 0) for eid in ids}
        sources.append({"path": path, "size": size, "episodes": original})

    pending = {"folder": folder, "started": time.time(), "sources": sources, "old": old,
               "local": any(o.get("path") and os.path.isfile(o["path"]) for o in old)}
    job["import_pending"] = pending
    job.update(state="downloading", message="Importing the smaller download with ManualImport. The current file stays until the new file is confirmed.")
    store.save_replace_job(item_id, job)
    try:
        result = c.manual_import_files(payload)
    except ServiceError as exc:
        # A definite client error means the command was not accepted.
        if exc.status and 400 <= int(exc.status) < 500:
            job.pop("import_pending", None)
            store.save_replace_job(item_id, job)
        raise
    if isinstance(result, dict) and result.get("id") is not None:
        pending["command_id"] = result["id"]
        store.save_replace_job(item_id, job)
    return confirm(cfg, store, item_id, job)


def _file_ok(f, pending, source=None):
    if not f or not int(f.get("size") or 0):
        return False
    path = str(f.get("path") or "")
    if pending.get("local"):
        if not path or not os.path.isfile(path) or os.path.getsize(path) <= 0:
            return False
    return True


def _different(f, old_id, old_path):
    if not f:
        return False
    if old_id is not None and f.get("id") is not None and str(f.get("id")) == str(old_id):
        return False
    path = str(f.get("path") or "")
    if old_path and path and os.path.normpath(path) == os.path.normpath(old_path):
        # A replacement at the same path must be a different manager file.
        if old_id is None or f.get("id") is None:
            return False
    return True


def confirm(cfg, store, item_id, job):
    """Return imported, waiting, or failed."""
    r = R()
    pending = job.get("import_pending")
    if not pending:
        return "waiting"
    c = client(cfg, item_id)
    confirmed = True
    new_files = []
    if item_id.startswith("movie-"):
        movie = c.movie(int(item_id.split("-")[1]))
        f = movie.get("movieFile") or {}
        old = pending["old"][0] if pending["old"] else {}
        confirmed = _different(f, old.get("id"), old.get("path")) and _file_ok(f, pending)
        current = int(job.get("current_bytes") or 0)
        if confirmed and current and int(f.get("size") or 0) >= current:
            confirmed = False
        if confirmed:
            new_files.append(f)
    else:
        sid = int(item_id.split("-")[1])
        episodes = {int(e["id"]): e for e in c.episodes(sid) if e.get("id") is not None}
        files = {int(f["id"]): f for f in c.episode_files(sid) if f.get("id") is not None}
        old_paths = {str(o["id"]): o.get("path") for o in pending["old"]}
        for source in pending["sources"]:
            for eid, original in source["episodes"].items():
                ep = episodes.get(int(eid)) or {}
                fid = int(ep.get("episodeFileId") or 0)
                f = files.get(fid)
                if not fid or not _different(f, original or None, old_paths.get(str(original))) or not _file_ok(f, pending):
                    confirmed = False
                else:
                    new_files.append(f)

    if not confirmed:
        status = ""
        if pending.get("command_id") is not None and hasattr(c, "get"):
            try:
                command = c.get("/api/v3/command/%d" % int(pending["command_id"])) or {}
                status = str(command.get("status") or "").lower()
            except (ServiceError, AssertionError):
                status = ""
            if status == "completed":
                pending.setdefault("command_finished", time.time())
        failed = status in ("failed", "aborted", "cancelled", "orphaned")
        finished = pending.get("command_finished")
        # The manager marks a command completed even when it skipped the file.
        if finished and time.time() - float(finished) >= 60:
            failed = True
        if time.time() - float(pending.get("started") or 0) >= TIMEOUT:
            failed = True
        if failed:
            job.pop("import_pending", None)
            count = int(job.get("safe_import_failures") or 0) + 1
            job["safe_import_failures"] = count
            if count >= 3:
                job.update(state="failed", message="The manual import could not be confirmed. Headroom did not remove the current file.")
                store.save_replace_job(item_id, job)
                return "failed"
            job.update(state="downloading", message="The manual import was not confirmed. The current file is still here; trying again.")
            store.save_replace_job(item_id, job)
            return "waiting"
        store.save_replace_job(item_id, job)
        return "waiting"

    # Only now remove any original files the manager has not already replaced.
    new_ids = {str(f.get("id")) for f in new_files}
    new_paths = {os.path.normpath(str(f.get("path"))) for f in new_files if f.get("path")}
    removed_paths = []
    if item_id.startswith("movie-"):
        mid = int(item_id.split("-")[1])
        remaining = None
        getter = getattr(c, "get", None)
        for old in pending["old"]:
            if old.get("id") is None or str(old["id"]) in new_ids:
                continue
            if old.get("path") and os.path.normpath(old["path"]) in new_paths:
                continue
            # Check disk first. If the old file is gone, Radarr already removed it.
            path = old.get("path") or ""
            present = bool(path and os.path.exists(path))
            if getter is not None:
                try:
                    listing = getter("/api/v3/moviefile", {"movieId": mid})
                    if isinstance(listing, list):
                        present = any(isinstance(x, dict) and str(x.get("id")) == str(old["id"]) for x in listing)
                except (ServiceError, AssertionError):
                    pass
            if present:
                c.delete_movie_file(int(old["id"]))
            if path:
                removed_paths.append(path)
    else:
        sid = int(item_id.split("-")[1])
        files = {int(f["id"]): f for f in c.episode_files(sid) if f.get("id") is not None}
        episodes = c.episodes(sid)
        in_use = {int(e.get("episodeFileId") or 0) for e in episodes}
        for old in pending["old"]:
            fid = int(old.get("id") or 0)
            path = old.get("path") or ""
            if not fid or str(fid) in new_ids or (path and os.path.normpath(path) in new_paths):
                continue
            if fid in in_use:
                continue
            if fid in files:
                c.delete_episode_file(fid)
            if path:
                removed_paths.append(path)

    # Preserve the existing torrent cleanup only after the new file is confirmed,
    # and never touch a torrent containing the replacement.
    if removed_paths and getattr(cfg, "tr_enabled", False):
        cleanup_old_torrents(cfg, removed_paths, pending, new_files)

    job.pop("import_pending", None)
    job.pop("safe_import_failures", None)
    if item_id.startswith("season-"):
        done = list(job.get("season_imports") or [])
        if pending["folder"] not in done:
            done.append(pending["folder"])
        job["season_imports"] = done
    store.save_replace_job(item_id, job)
    return "imported"


def cleanup_old_torrents(cfg, paths, pending, new_files):
    r = R()
    try:
        cl = r.library._torrent_client(cfg)
        if cl is None:
            return
        protected = {os.path.realpath(s["path"]) for s in pending["sources"]}
        protected.update(os.path.realpath(str(f["path"])) for f in new_files if f.get("path"))
        old = {os.path.realpath(p) for p in paths}
        ids = []
        for t in r.transmission.list_torrents(cl):
            tp = {os.path.realpath(p) for p in t.get("paths") or [] if p}
            if tp & old and not (tp & protected):
                ids.append(int(t["id"]))
        if ids:
            r.transmission.remove_torrents(cl, ids, delete_data=True)
    except Exception as exc:
        # The library replacement is confirmed; leftover torrents don't undo it.
        log.warning("Could not clean up the previous torrent after a confirmed import: %s", exc)
