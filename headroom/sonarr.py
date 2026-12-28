"""Sonarr v4 client. Sonarr v4 still serves the v3 API under /api/v3."""

from __future__ import annotations

from typing import Any, Dict, List

from .servarr import ArrClient


class Sonarr(ArrClient):
    def __init__(self, url: str, api_key: str, timeout: float = 20):
        super().__init__("Sonarr", url, api_key, timeout)

    def series(self) -> List[Dict]:
        return list(self.get("/api/v3/series", {"includeSeasonImages": "true"}) or [])

    def poster(self, series_id: int, filename: str = "poster-500.jpg") -> tuple:
        return self.get_bytes("/api/v3/mediacover/%d/%s" % (int(series_id), filename))

    def series_one(self, series_id: int) -> Dict:
        return dict(self.get("/api/v3/series/%d" % int(series_id)) or {})

    def episode_files(self, series_id: int) -> List[Dict]:
        return list(self.get("/api/v3/episodefile", {"seriesId": int(series_id)}) or [])

    def update_series(self, series: Dict) -> Any:
        return self.put("/api/v3/series/%d" % int(series["id"]), series)

    def delete_episode_file(self, file_id: int) -> Any:
        return self.delete("/api/v3/episodefile/%d" % int(file_id))

    def delete_series(self, series_id: int) -> Any:
        return self.delete("/api/v3/series/%d" % int(series_id), {
            "deleteFiles": "true",
            "addImportListExclusion": "true",
        })
