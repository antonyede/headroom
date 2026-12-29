"""Hardlink-aware folder totals for the storage breakdown.

Each inode is counted once. Library folders are measured before downloads,
so a file hardlinked from downloads into the library counts as library space.
"""

from __future__ import annotations

import os
import stat
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

Inode = Tuple[int, int]


def folder_bytes(path: str, seen: Optional[Set[Inode]] = None) -> int:
    """Return unique regular-file bytes under path, skipping seen inodes."""
    if seen is None:
        seen = set()
    if not path or not os.path.isdir(path):
        return 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames[:] = [
            name for name in dirnames
            if not os.path.islink(os.path.join(dirpath, name))
        ]
        for name in filenames:
            full = os.path.join(dirpath, name)
            try:
                info = os.lstat(full)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            key = (info.st_dev, info.st_ino)
            if key in seen:
                continue
            seen.add(key)
            total += _size(info)
    return total


def measure_categories(groups: Sequence[Tuple[str, Sequence[str]]]) -> Dict[str, int]:
    """Measure named folder groups in order, counting each inode once."""
    seen: Set[Inode] = set()
    out = {}
    for name, roots in groups:
        total = 0
        for root in roots:
            total += folder_bytes(root, seen)
        out[name] = total
    return out


def inode_map(roots: Iterable[str]) -> Dict[Inode, int]:
    """Map each unique inode under roots to its byte size."""
    found: Dict[Inode, int] = {}
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [
                name for name in dirnames
                if not os.path.islink(os.path.join(dirpath, name))
            ]
            for name in filenames:
                full = os.path.join(dirpath, name)
                try:
                    info = os.lstat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                key = (info.st_dev, info.st_ino)
                if key not in found:
                    found[key] = _size(info)
    return found


def paths_under(paths: Iterable[str], roots: Sequence[str]) -> bool:
    for path in paths:
        real = os.path.realpath(path) if path else ""
        for root in roots:
            base = os.path.realpath(root)
            if real == base or real.startswith(base + os.sep):
                return True
    return False


def _size(info: os.stat_result) -> int:
    blocks = getattr(info, "st_blocks", 0) or 0
    if blocks:
        return int(blocks) * 512
    return int(info.st_size or 0)


def download_roots(scan_path: str = "") -> List[str]:
    roots = []
    for candidate in (
        os.path.join(scan_path, "downloads") if scan_path else "",
        os.path.expanduser("~/downloads"),
        os.path.expanduser("~/Downloads"),
    ):
        if candidate and os.path.isdir(candidate) and candidate not in roots:
            roots.append(candidate)
    return roots
