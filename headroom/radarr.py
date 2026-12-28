"""Radarr 7 client. Radarr 7 still serves the v3 API under /api/v3."""

from __future__ import annotations

from typing import Any, Dict, List

from .servarr import ArrClient


class Radarr(ArrClient):
    def __init__(self, url: str, api_key: str, timeout: float = 20):
        super().__init__("Radarr", url, api_key, timeout)

    def movies(self) -> List[Dict]:
        return list(self.get("/api/v3/movie") or [])

    def collections(self) -> List[Dict]:
        return list(self.get("/api/v3/collection") or [])

    def poster(self, movie_id: int, filename: str = "poster-500.jpg") -> tuple:
        return self.get_bytes("/api/v3/mediacover/%d/%s" % (int(movie_id), filename))

    def movie_files(self) -> List[Dict]:
        return list(self.get("/api/v3/moviefile") or [])

    def delete_movie(self, movie_id: int) -> Any:
        return self.delete("/api/v3/movie/%d" % int(movie_id), {
            "deleteFiles": "true",
            "addImportExclusion": "true",
        })
