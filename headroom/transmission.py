"""Talk to Transmission's RPC interface.

`session-get` and `torrent-get` are used to find leftover downloads.
`torrent-remove` is used only when a library removal asks for the matching
torrent to go with the files.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

SETTINGS_CANDIDATES = (
    "~/.config/transmission-daemon/settings.json",
    "~/.config/transmission/settings.json",
)


class TransmissionError(RuntimeError):
    pass


def detect_url(candidates=SETTINGS_CANDIDATES) -> Optional[str]:
    """Build the RPC URL from Transmission's own settings.json, if found."""
    for cand in candidates:
        path = os.path.expanduser(cand)
        try:
            with open(path, encoding="utf-8") as fh:
                settings = json.load(fh)
        except (OSError, ValueError):
            continue
        port = settings.get("rpc-port")
        if not port:
            continue
        bind = settings.get("rpc-bind-address") or "127.0.0.1"
        if bind in ("0.0.0.0", "::", ""):
            bind = "127.0.0.1"
        base = "/" + (settings.get("rpc-url") or "/transmission/").strip("/") + "/"
        return "http://%s:%d%srpc" % (bind, int(port), base)
    return None


class Client:
    def __init__(self, url: str, username: str = "", password: str = "",
                 timeout: float = 30):
        self.url = url
        self.timeout = timeout
        self.session_id = ""
        self.auth = None
        if username or password:
            token = base64.b64encode(("%s:%s" % (username, password)).encode()).decode()
            self.auth = "Basic " + token

    def call(self, method: str, arguments: Optional[Dict] = None) -> Dict:
        body = json.dumps({"method": method, "arguments": arguments or {}}).encode()
        # The first request (and any after a daemon restart) is answered with
        # 409 and a session id to repeat the request with.
        for _ in range(2):
            req = urllib.request.Request(self.url, data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("X-Transmission-Session-Id", self.session_id)
            if self.auth:
                req.add_header("Authorization", self.auth)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.load(resp)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 409 and exc.headers.get("X-Transmission-Session-Id"):
                    self.session_id = exc.headers["X-Transmission-Session-Id"]
                    continue
                if exc.code == 401:
                    raise TransmissionError("Transmission rejected the username or password")
                raise TransmissionError("Transmission returned HTTP %d" % exc.code)
            except (urllib.error.URLError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                raise TransmissionError("Could not reach Transmission at %s: %s"
                                        % (self.url, reason))
            except ValueError:
                raise TransmissionError("Transmission sent a reply that is not JSON")
        else:
            raise TransmissionError("Transmission kept rejecting the session id")
        if data.get("result") != "success":
            raise TransmissionError("Transmission: %s" % data.get("result"))
        return data.get("arguments") or {}


def _norm(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


@dataclass
class Snapshot:
    """What Transmission owns, as absolute real paths."""
    torrents: int = 0
    claimed: Set[str] = field(default_factory=set)       # top-level data paths
    download_dirs: Set[str] = field(default_factory=set)  # where to look for leftovers


def snapshot(client: Client, extra_dirs: List[str] = ()) -> Snapshot:
    session = client.call("session-get", {"fields": [
        "download-dir", "incomplete-dir", "incomplete-dir-enabled"]})
    torrents = client.call("torrent-get", {"fields": ["name", "downloadDir"]})
    torrents = torrents.get("torrents") or []

    snap = Snapshot(torrents=len(torrents))
    incomplete = None
    if session.get("incomplete-dir-enabled") and session.get("incomplete-dir"):
        incomplete = _norm(session["incomplete-dir"])
        snap.download_dirs.add(incomplete)
    if session.get("download-dir"):
        snap.download_dirs.add(_norm(session["download-dir"]))
    for d in extra_dirs:
        snap.download_dirs.add(_norm(d))

    for t in torrents:
        name, ddir = t.get("name"), t.get("downloadDir")
        if not name or not ddir:
            continue
        ddir = _norm(ddir)
        snap.download_dirs.add(ddir)
        for base in filter(None, (ddir, incomplete)):
            # Incomplete files carry a .part suffix when rename-partial-files is on.
            snap.claimed.add(os.path.join(base, name))
            snap.claimed.add(os.path.join(base, name + ".part"))
    return snap


def list_torrents(client: Client) -> List[Dict]:
    """Torrents with the paths and hash used to match a library file."""
    data = client.call("torrent-get", {"fields": [
        "id", "hashString", "name", "downloadDir", "files"]})
    out = []
    for torrent in data.get("torrents") or []:
        folder = _norm(torrent.get("downloadDir") or "")
        paths = []
        name = torrent.get("name") or ""
        if folder and name:
            paths.append(os.path.join(folder, name))
        for item in torrent.get("files") or []:
            rel = item.get("name") or ""
            if folder and rel:
                paths.append(_norm(os.path.join(folder, rel)))
        out.append({
            "id": torrent.get("id"),
            "hash": (torrent.get("hashString") or "").lower(),
            "name": name,
            "paths": paths,
        })
    return out


def remove_torrents(client: Client, ids: List[int], delete_data: bool = True) -> None:
    """Remove torrents and, by default, their local data."""
    if not ids:
        return
    client.call("torrent-remove", {"ids": list(ids), "delete-local-data": bool(delete_data)})


def _folder_title(name: str) -> str:
    from . import match
    text = match.norm_title(name)
    return re.sub(r"\s+(?:19|20)\d{2}$", "", text).strip()


def _absolute(path: str, root: str = "") -> str:
    text = str(path or "")
    if not text:
        return ""
    if root and not os.path.isabs(text):
        text = os.path.join(root, text)
    return os.path.realpath(text)


def without_library(items: List[Dict], guard: Optional[Dict] = None,
                    root: str = "") -> List[Dict]:
    """Drop leftovers that are library content or a hardlink of library files.

    Library content includes Sonarr and Radarr paths, Plex section roots, and
    file paths Plex knows about. A download stays listed when its files are
    not in the library, even if it shares a title with a library item.
    `root` is the scan root. Cached reports store leftover paths relative to
    that root, while library paths are absolute.
    """
    if guard is None:
        return items
    if not (guard.get("paths") or guard.get("inodes")):
        return list(items)
    paths = [_absolute(path) for path in guard.get("paths") or [] if path]
    inodes = set(guard.get("inodes") or [])
    kept = []
    for item in items:
        path = _absolute(item.get("path") or "", root)
        if any(path == lib or path.startswith(lib + os.sep) for lib in paths if lib):
            continue
        if _shares_inode(path, inodes):
            continue
        kept.append(item)
    return kept


def _shares_inode(path: str, inodes: set) -> bool:
    """True when this file, or every file in this folder, is a library inode."""
    if not inodes or not path or not os.path.exists(path):
        return False
    if os.path.isdir(path):
        targets = []
        for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
            for name in filenames:
                targets.append(os.path.join(dirpath, name))
        if not targets:
            return False
        for target in targets:
            try:
                info = os.stat(target, follow_symlinks=False)
            except OSError:
                return False
            if (info.st_dev, info.st_ino) not in inodes:
                return False
        return True
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return True
    return (info.st_dev, info.st_ino) in inodes


def find_leftovers(entries: Dict[str, List], snap: Snapshot,
                   before: float) -> List[Dict]:
    """Entries of the download folders that no torrent owns.

    `entries` maps a download folder to [name, is_dir, bytes, freeable, mtime]
    rows, as produced by the scanner. An entry is kept if it is a torrent's
    data, contains another download folder or torrent, or changed after
    `before` (the moment the torrent list was read), so a torrent added
    during the scan is not reported.
    """
    keep = set(snap.claimed)
    for p in list(snap.claimed) + list(snap.download_dirs):
        parent = os.path.dirname(p)
        while parent and parent not in keep:
            keep.add(parent)
            if parent == os.path.dirname(parent):
                break
            parent = os.path.dirname(parent)
    out = []
    for folder, rows in entries.items():
        base = _norm(folder)
        for name, is_dir, size, freeable, mtime in rows:
            path = os.path.join(base, name)
            if path in keep or path in snap.download_dirs or mtime >= before:
                continue
            out.append({"path": path, "is_dir": is_dir, "bytes": size or 0,
                        "freeable": freeable or 0, "mtime": int(mtime)})
    out.sort(key=lambda x: x["bytes"], reverse=True)
    return out
