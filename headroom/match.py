"""Match Plex items to Sonarr and Radarr by external id, then by path."""

from __future__ import annotations

import os
import re
from typing import Dict, Iterable, List, Optional, Tuple

_GUID = re.compile(r"^(imdb|tmdb|tvdb)://([^/?]+)", re.I)


def norm_path(path: str) -> str:
    if not path:
        return ""
    return os.path.normpath(path).rstrip("/")


def parse_guid(value: str) -> Optional[Tuple[str, str]]:
    text = str(value or "").strip()
    match = _GUID.match(text)
    if not match:
        return None
    kind, ident = match.group(1).lower(), match.group(2)
    if kind == "imdb" and not ident.startswith("tt"):
        ident = "tt" + ident
    return kind, ident.lower() if kind == "imdb" else ident


def guids_from_metadata(meta: Dict) -> Dict[str, str]:
    found = {}  # type: Dict[str, str]
    values = []  # type: List[str]
    if meta.get("guid"):
        values.append(str(meta["guid"]))
    for item in meta.get("guids") or []:
        if isinstance(item, dict):
            values.append(str(item.get("id") or item.get("guid") or ""))
        else:
            values.append(str(item))
    for value in values:
        parsed = parse_guid(value)
        if parsed:
            found[parsed[0]] = parsed[1]
    return found


def metadata_paths(meta: Dict) -> List[str]:
    paths = []
    for media in meta.get("media_info") or meta.get("media") or []:
        if not isinstance(media, dict):
            continue
        for part in media.get("parts") or []:
            if isinstance(part, dict) and part.get("file"):
                paths.append(norm_path(part["file"]))
        if media.get("file"):
            paths.append(norm_path(media["file"]))
    if meta.get("file"):
        paths.append(norm_path(str(meta["file"])))
    return paths


def _index_ids(rows: Iterable[Dict], fields: Dict[str, str]) -> Dict[Tuple[str, str], Dict]:
    index = {}
    for row in rows:
        for kind, field in fields.items():
            value = row.get(field)
            if value in (None, "", 0, "0"):
                continue
            ident = str(value)
            if kind == "imdb" and not ident.startswith("tt"):
                ident = "tt" + ident
            index[(kind, ident.lower() if kind == "imdb" else ident)] = row
    return index


def match_movie(meta: Dict, movies: List[Dict], by_id: Optional[Dict] = None,
                by_path: Optional[Dict[str, Dict]] = None) -> Optional[Dict]:
    by_id = by_id or _index_ids(movies, {"tmdb": "tmdbId", "imdb": "imdbId"})
    for kind, ident in guids_from_metadata(meta).items():
        hit = by_id.get((kind, ident))
        if hit is not None:
            return hit
    by_path = by_path or movie_paths(movies)
    for path in metadata_paths(meta):
        hit = by_path.get(path) or by_path.get(os.path.dirname(path))
        if hit is not None:
            return hit
    return None


def match_show(meta: Dict, series: List[Dict], by_id: Optional[Dict] = None,
               by_path: Optional[Dict[str, Dict]] = None) -> Optional[Dict]:
    by_id = by_id or _index_ids(series, {"tvdb": "tvdbId", "imdb": "imdbId", "tmdb": "tmdbId"})
    for kind, ident in guids_from_metadata(meta).items():
        hit = by_id.get((kind, ident))
        if hit is not None:
            return hit
    by_path = by_path or show_paths(series)
    for path in metadata_paths(meta):
        hit = by_path.get(path)
        if hit is not None:
            return hit
        parent = os.path.dirname(path)
        hit = by_path.get(parent) or by_path.get(os.path.dirname(parent))
        if hit is not None:
            return hit
    return None


def movie_paths(movies: List[Dict]) -> Dict[str, Dict]:
    index = {}
    for movie in movies:
        folder = norm_path(movie.get("path") or "")
        if folder:
            index[folder] = movie
        file_path = norm_path(((movie.get("movieFile") or {}).get("path")) or "")
        if file_path:
            index[file_path] = movie
    return index


def show_paths(series: List[Dict]) -> Dict[str, Dict]:
    index = {}
    for show in series:
        folder = norm_path(show.get("path") or "")
        if folder:
            index[folder] = show
    return index
