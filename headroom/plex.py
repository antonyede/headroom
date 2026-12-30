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
