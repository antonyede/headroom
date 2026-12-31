"""Recover background swaps whose downloads disappeared without being imported."""

import copy
import re
import time

from . import stalls
from .servarr import ServiceError


def history(cfg, item_id):
    c = stalls.client_for(cfg, item_id)
    if item_id.startswith("movie-"):
        data = c.get("/api/v3/history/movie", {"movieId": int(item_id.split("-")[1])})
    else:
        _, sid, season = item_id.split("-")
        data = c.get("/api/v3/history/series", {"seriesId": int(sid), "seasonNumber": int(season)})
    if isinstance(data, dict):
        data = data.get("records")
    if not isinstance(data, list):
        raise ServiceError("Headroom", "The manager returned an invalid download history.")
    return data


def _event(h):
    return str(h.get("eventType") or "").lower()


def _matches(h, track):
    did = str(track.get("download_id") or "").lower()
    hid = str(h.get("downloadId") or "").lower()
    if did:
        return hid == did
    return any(stalls.same_title(h.get("sourceTitle"), t)
               for t in [track.get("title")] + list(track.get("tried_titles") or [])[-1:])


def _hash_guids(track):
    out = []
    for g in track.get("tried_guids") or []:
        m = re.search(r"btih:([a-z0-9]+)", str(g), re.I)
        if m:
            out.append(m.group(1).lower())
    return out


def check(cfg, store, item_id, job):
    """Add vanished attempts to the stall queue. Returns True if recovery was dispatched."""
    r = stalls._r()
    if job.get("state") != "downloading" or job.get("import_pending"):
        return False
    now = time.time()
    grace = float(getattr(cfg, "stall_missing_minutes", 30)) * 60
    started = float(job.get("grabbed_at") or job.get("at") or 0)
    if not started:
        # Give an undated legacy job a full grace period.
        job["at"] = int(now)
        store.save_replace_job(item_id, job)
        return False

    rows = r._queue_rows(cfg, item_id)
    if item_id.startswith("movie-"):
        queued_movie = stalls._movie_rows(job, rows)
        if queued_movie:
            changed = job.pop("missing_since", None) is not None
            # Avoid writing every poll; the timestamp is only a lower bound for absence.
            last = float(job.get("last_queued_at") or 0)
            if changed or now - last >= 300:
                job["last_queued_at"] = now
                store.save_replace_job(item_id, job)
            return False

    downloads = copy.deepcopy(job.get("downloads") or {})
    if item_id.startswith("season-"):
        changed = False
        for q in rows:
            key = stalls._key(item_id, q)
            tr = downloads.get(key)
            if tr is not None and tr.get("missing_since"):
                tr.pop("missing_since", None)
                changed = True
        # Remember episodes that are currently present, including the first sighting.
        for q in rows:
            key = stalls._key(item_id, q)
            if key not in downloads:
                downloads[key] = stalls._initial(cfg, item_id, job, q, now)
                changed = True
            tr = downloads[key]
            if now - float(tr.get("last_queued_at") or 0) >= 300:
                tr["last_queued_at"] = now
                changed = True
        if changed:
            job["downloads"] = downloads
            store.save_replace_job(item_id, job)

    if now < started + grace and not downloads:
        return False
    latest_possible = [float(t.get("grabbed_at") or started) for t in downloads.values()]
    if downloads and all(now < t + grace for t in latest_possible):
        return False

    # Legacy jobs have never been observed by this version until a check runs.
    if not downloads and now - started < grace:
        return False

    try:
        records = history(cfg, item_id)
    except ServiceError as exc:
        stalls.log.warning("Could not check history for missing download %s: %s", item_id, exc)
        return False

    original = float(job.get("at") or started)
    records = [h for h in records if stalls._timestamp(h.get("date")) >= original - 120]
    episodes = {}
    if item_id.startswith("season-"):
        _, sid, season = item_id.split("-")
        sonarr = stalls.client_for(cfg, item_id)
        episodes = {str(e["id"]): e for e in sonarr.episodes(int(sid))
                    if e.get("id") is not None and str(e.get("seasonNumber")) == str(int(season))}
        records = [h for h in records if not h.get("episodeId") or str(h["episodeId"]) in episodes]
        grabs = sorted([h for h in records if _event(h) == "grabbed"],
                       key=lambda h: stalls._timestamp(h.get("date")))
        for h in grabs:
            if not h.get("episodeId"):
                continue
            key = "episode-%s" % h["episodeId"]
            if key not in downloads:
                row = {"episodeId": h["episodeId"], "title": h.get("sourceTitle"),
                       "downloadId": h.get("downloadId"), "id": None}
                tr = stalls._initial(cfg, item_id, job, row, now)
                data = h.get("data") or {}
                if data.get("guid"):
                    tr["tried_guids"] = list(dict.fromkeys(tr["tried_guids"] + [str(data["guid"])]))
                tr["grabbed_at"] = max(tr["grabbed_at"], stalls._timestamp(h.get("date")))
                downloads[key] = tr
        for ep in job.get("episode_releases") or []:
            if ep.get("episode_id") is None:
                continue
            key = "episode-%s" % ep["episode_id"]
            if key not in downloads:
                downloads[key] = stalls._initial(
                    cfg, item_id, job, {"episodeId": ep["episode_id"], "title": ep.get("title")}, now)
    elif "movie" not in downloads:
        downloads["movie"] = stalls._initial(cfg, item_id, job, {}, now)

    if not downloads:
        return False

    pending = []
    imported_all = True
    changed = job.get("downloads") != downloads
    for key, tr in downloads.items():
        if tr.get("gave_up"):
            continue
        eid = key.split("-", 1)[1] if key.startswith("episode-") else None

        def relevant(h):
            if eid is not None:
                return str(h.get("episodeId") or "") == eid
            return key == "movie" or not h.get("episodeId")

        attempt_start = float(tr.get("grabbed_at") or started)
        own = [h for h in records if relevant(h) and stalls._timestamp(h.get("date")) >= attempt_start - 120]
        grabs = [h for h in own if _event(h) == "grabbed"]
        removed = {str(x).lower() for x in job.get("removed_downloads") or []}
        grabs = [h for h in grabs if str(h.get("downloadId") or "").lower() not in removed or not h.get("downloadId")]
        grab = None
        if tr.get("download_id"):
            grab = next((h for h in reversed(grabs) if _matches(h, tr)), None)
        else:
            hashes = _hash_guids(tr)
            grab = next((h for h in reversed(grabs)
                         if _matches(h, tr) or str(h.get("downloadId") or "").lower() in hashes), None)
            if grab is None and tr.get("awaiting_download"):
                # The replacement may have been recorded under a different release title.
                candidates = [h for h in grabs if stalls._timestamp(h.get("date")) >= attempt_start - 5]
                if len({str(h.get("downloadId") or h.get("id")) for h in candidates}) == 1:
                    grab = candidates[-1]
            if grab is None and not tr.get("replaced") and len(
                    {str(h.get("downloadId") or h.get("id")) for h in grabs}) == 1:
                grab = grabs[-1]
        if grab:
            tr["download_id"] = str(grab.get("downloadId") or tr.get("download_id") or "")
            if grab.get("sourceTitle"):
                tr["tried_titles"] = list(dict.fromkeys(list(tr.get("tried_titles") or []) + [str(grab["sourceTitle"])]))
            data = grab.get("data") or {}
            if data.get("guid"):
                tr["tried_guids"] = list(dict.fromkeys(list(tr.get("tried_guids") or []) + [str(data["guid"])]))
            attempt_start = max(attempt_start, stalls._timestamp(grab.get("date")))

        did = str(tr.get("download_id") or "").lower()
        imported = [
            h for h in own
            if _event(h) in ("downloadfolderimported", "downloadimported", "moviefileimported")
            and (not did or not h.get("downloadId") or str(h.get("downloadId")).lower() == did
                 or stalls._timestamp(h.get("date")) >= attempt_start)
        ]
        if imported:
            continue
        imported_all = False

        if item_id.startswith("movie-"):
            present = bool(stalls._movie_rows(job, rows))
        else:
            present = any(
                stalls._key(item_id, q) == key or
                (key == "season") or
                (did and str(q.get("downloadId") or "").lower() == did)
                for q in rows)
        if present:
            continue

        last_seen = float(tr.get("last_queued_at") or 0)
        if key == "movie":
            last_seen = max(last_seen, float(job.get("last_queued_at") or 0))
        if now < max(attempt_start, last_seen) + grace:
            continue

        titles = [str(t) for t in tr.get("tried_titles") or [] if t]
        guids = [str(g) for g in tr.get("tried_guids") or [] if g]
        tried = job.setdefault("tried", {"guids": [], "titles": [], "download_ids": []})
        tried["guids"] = list(dict.fromkeys(list(tried.get("guids") or []) + guids))
        tried["titles"] = list(dict.fromkeys(list(tried.get("titles") or []) + titles))
        if did:
            tried["download_ids"] = list(dict.fromkeys(list(tried.get("download_ids") or []) + [did]))
        attempt = int(tr.get("attempt") or 1)
        item = {
            "keys": [key], "queue_ids": [], "download_id": str(tr.get("download_id") or ""),
            "output_path": "", "stage": "search", "attempt": attempt,
            "next_attempt": attempt + 1, "episode_id": int(eid) if eid else None,
            "tried_guids": guids, "tried_titles": titles, "vanished": True,
            "progress": {},
        }
        if eid and eid in episodes:
            item["episode_files"] = {eid: episodes[eid].get("episodeFileId")}
        pending.append(item)
        tr["vanished"] = True

    if job.get("downloads") != downloads:
        job["downloads"] = downloads
        changed = True

    if not pending:
        if changed:
            store.save_replace_job(item_id, job)
        # An import may have removed the queue item while the library view lagged.
        if imported_all and item_id.startswith("season-") and downloads:
            current = int(job.get("current_bytes") or 0)
            size = r._current_bytes(cfg, item_id)
            if current and size and size < current:
                job.update(state="grabbed", new_bytes=size, saved_bytes=current - size,
                           message="Swapped · saved %s" % r._size_text(current - size), notified=False)
                store.save_replace_job(item_id, job)
                r.library.invalidate()
                r.library.mark_dirty(store, "library")
                return True
        return False

    for item in pending:
        did = item.get("download_id")
        if did:
            removed = job.setdefault("removed_downloads", [])
            if did not in removed:
                removed.append(did)
    if item_id.startswith("season-"):
        # Retry individual episodes even when the original download was a season pack.
        if all(p.get("episode_id") is not None for p in pending):
            job["individual_episodes"] = True
    job["stall_pending"] = pending
    job["message"] = "The download disappeared without importing. Looking for another release."
    store.save_replace_job(item_id, job)
    stalls.dispatch(cfg, store, item_id)
    return True
