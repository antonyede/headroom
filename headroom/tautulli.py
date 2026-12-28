"""Tautulli API v2 client. The API key is sent as the apikey query parameter."""

from __future__ import annotations

import urllib.parse
from typing import Any, Dict, List, Optional

from .servarr import ServiceError, request_bytes, request_json

PAGE = 500


class Tautulli:
    def __init__(self, url: str, api_key: str, timeout: float = 20):
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def cmd(self, command: str, **params: Any) -> Any:
        query = {"apikey": self.api_key, "cmd": command}
        for key, value in params.items():
            if value is not None:
                query[key] = value
        url = self.url + "/api/v2?" + urllib.parse.urlencode(query)
        payload = request_json("Tautulli", url, timeout=self.timeout,
                               secrets=(self.api_key,))
        response = (payload or {}).get("response") or {}
        if response.get("result") != "success":
            message = response.get("message") or "Tautulli request failed"
            raise ServiceError("Tautulli", "Tautulli: %s" % message)
        return response.get("data")

    def libraries(self) -> List[Dict]:
        data = self.cmd("get_libraries")
        return list(data or [])

    def library_media(self, section_id: Any, media_type: Optional[str] = None) -> List[Dict]:
        rows = []  # type: List[Dict]
        start = 0
        while True:
            data = self.cmd(
                "get_library_media_info",
                section_id=section_id,
                start=start,
                length=PAGE,
                media_type=media_type,
            ) or {}
            chunk = list(data.get("data") or [])
            rows.extend(chunk)
            total = int(data.get("recordsFiltered") or data.get("recordsTotal") or 0)
            start += len(chunk)
            if not chunk or (total and start >= total) or len(chunk) < PAGE:
                break
        return rows

    def history(self, known_ids: Optional[set] = None, max_pages: Optional[int] = None) -> List[Dict]:
        """Newest plays first. Stop at the first row already stored, unless known_ids is None."""
        rows = []  # type: List[Dict]
        start = 0
        pages = 0
        while True:
            data = self.cmd(
                "get_history",
                start=start,
                length=PAGE,
                grouping=0,
                order_column="date",
                order_dir="desc",
            ) or {}
            chunk = list(data.get("data") or [])
            stop = False
            for row in chunk:
                if known_ids is not None and _history_key(row) in known_ids:
                    stop = True
                    break
                rows.append(row)
            total = int(data.get("recordsFiltered") or data.get("recordsTotal") or 0)
            start += len(chunk)
            pages += 1
            if stop or not chunk or (total and start >= total) or len(chunk) < PAGE:
                break
            if max_pages is not None and pages >= max_pages:
                break
        return rows

    def users(self) -> List[Dict]:
        data = self.cmd("get_users")
        if isinstance(data, dict):
            data = data.get("data") or []
        rows = list(data or [])
        if rows and all(row.get("last_seen") in (None, "") for row in rows):
            table = self.cmd("get_users_table", length=PAGE) or {}
            if isinstance(table, dict):
                rows = list(table.get("data") or rows)
        return rows

    def metadata(self, rating_key: Any) -> Dict:
        data = self.cmd("get_metadata", rating_key=rating_key)
        return dict(data or {})

    def poster(self, img: str, width: int = 300, height: int = 450) -> tuple:
        query = urllib.parse.urlencode({
            "apikey": self.api_key,
            "cmd": "pms_image_proxy",
            "img": img,
            "width": width,
            "height": height,
        })
        url = self.url + "/api/v2?" + query
        return request_bytes("Tautulli", url, timeout=self.timeout,
                             secrets=(self.api_key,))


def _history_key(row: Dict) -> str:
    if row.get("id") not in (None, ""):
        return "id:%s" % row["id"]
    if row.get("row_id") not in (None, ""):
        return "row:%s" % row["row_id"]
    return "d:%s:%s:%s" % (row.get("date") or 0, row.get("rating_key") or "",
                           row.get("user") or row.get("friendly_name") or "")
