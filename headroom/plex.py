"""Refresh a Plex library section after files are removed directly."""

from __future__ import annotations

import os
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Optional

from .servarr import ServiceError, request_bytes


def token_near_db(db_path: str) -> str:
    """Read PlexOnlineToken from Preferences.xml beside the library database."""
    if not db_path:
        return ""
    folder = os.path.dirname(os.path.abspath(db_path))
    # .../Plug-in Support/Databases/file.db -> Plex Media Server/Preferences.xml
    for _ in range(4):
        candidate = os.path.join(folder, "Preferences.xml")
        if os.path.isfile(candidate):
            return _token_from_prefs(candidate)
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return ""


def refresh_section(base_url: str, token: str, section_id: str, path: str = "") -> None:
    if not base_url or not token or not section_id:
        raise ServiceError("Plex", "Plex refresh needs a server address, token and section")
    url = base_url.rstrip("/") + "/library/sections/%s/refresh" % urllib.parse.quote(str(section_id))
    if path:
        url += "?" + urllib.parse.urlencode({"path": path})
    request_bytes("Plex", url, headers={"X-Plex-Token": token}, timeout=20, secrets=(token,))


def _token_from_prefs(path: str) -> str:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return ""
    return str(root.attrib.get("PlexOnlineToken") or "")
def section_has_file(base_url: str, token: str, section_id: str, path: str, title: str = "") -> Optional[bool]:
    """Return True if Plex reports a media Part matching path (or basename) in section_id."""
    if not base_url or not token or not section_id or not path:
        return False
    target = os.path.normcase(os.path.normpath(path))
    base = os.path.basename(target)
    queries = []
    if title:
        queries.append({"title": title})
    queries.append({})
    for query in queries:
        url = base_url.rstrip("/") + "/library/sections/%s/all" % urllib.parse.quote(str(section_id))
        if query:
            url += "?" + urllib.parse.urlencode(query)
        try:
            raw = request_bytes("Plex", url, headers={"X-Plex-Token": token}, timeout=15, secrets=(token,))
        except ServiceError:
            return None
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            continue
        for part in root.iter("Part"):
            part_file = part.attrib.get("file") or ""
            if not part_file:
                continue
            norm = os.path.normcase(os.path.normpath(part_file))
            if norm == target or (base and os.path.basename(norm) == base):
                return True
        # If title query returned items without matching, still check full section only if title was empty
        if query:
            return False
    return False
