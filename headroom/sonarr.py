"""Sonarr v4 client. Sonarr v4 still serves the v3 API under /api/v3."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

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

    def releases(self, episode_id: Optional[int] = None, series_id: Optional[int] = None,
                 season_number: Optional[int] = None) -> List[Dict]:
        query = {}
        if episode_id is not None:
            query["episodeId"] = int(episode_id)
        if series_id is not None:
            query["seriesId"] = int(series_id)
        if season_number is not None:
            query["seasonNumber"] = int(season_number)
        return list(self.get("/api/v3/release", query) or [])

    def grab(self, guid: str, indexer_id: int) -> Any:
        return self.post("/api/v3/release", {"guid": guid, "indexerId": int(indexer_id)}, timeout=60)

    def episodes(self, series_id: int, include_file: bool = False) -> List[Dict]:
        query = {"seriesId": int(series_id)}
        if include_file:
            query["includeEpisodeFile"] = "true"
        return list(self.get("/api/v3/episode", query) or [])

    def queue(self) -> List[Dict]:
        data = self.get("/api/v3/queue", {"pageSize": 200}) or {}
        if isinstance(data, dict):
            return list(data.get("records") or [])
        return list(data or [])

    def delete_episode_file(self, file_id: int) -> Any:
        return self.delete("/api/v3/episodefile/%d" % int(file_id))

    def delete_series(self, series_id: int) -> Any:
        return self.delete("/api/v3/series/%d" % int(series_id), {
            "deleteFiles": "true",
            "addImportListExclusion": "true",
        })

    def lookup(self, term: str) -> List[Dict]:
        return list(self.get("/api/v3/series/lookup", {"term": term}) or [])

    def add_series(self, body: Dict) -> Dict:
        return dict(self.post("/api/v3/series", body) or {})

    def root_folders(self) -> List[Dict]:
        return list(self.get("/api/v3/rootfolder") or [])

    def quality_profiles(self) -> List[Dict]:
        return list(self.get("/api/v3/qualityprofile") or [])

    def downloaded_episodes_scan(self) -> Any:
        return self.post("/api/v3/command", {"name": "DownloadedEpisodesScan"}, timeout=60)

    def rescan(self, series_id: int) -> Any:
        return self.post("/api/v3/command", {"name": "RescanSeries", "seriesId": int(series_id)})

    def manual_import(self, folder: str, series_id: int) -> List[Dict]:
        return list(self.get("/api/v3/manualimport", {
            "folder": folder,
            "seriesId": int(series_id),
            "filterExistingFiles": "false",
        }) or [])

    def manual_import_files(self, files: List[Dict]) -> Any:
        return self.post("/api/v3/command", {
            "name": "ManualImport",
            "files": files,
            "importMode": "move",
        }, timeout=60)
