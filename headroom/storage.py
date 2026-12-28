"""SQLite persistence for quota readings, library snapshots and directory scans."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    ts    INTEGER NOT NULL,
    used  INTEGER NOT NULL,
    total INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS readings_ts ON readings(ts);

CREATE TABLE IF NOT EXISTS dir_scan (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    ts       INTEGER NOT NULL,
    root     TEXT NOT NULL,
    total    INTEGER NOT NULL,
    duration REAL NOT NULL
);
-- Every directory from the latest scan. path is relative to the scan root
-- ("" is the root itself); nchild counts the sub-directories recorded for it.
-- freeable is what deleting the folder would give back (hard links counted).
CREATE TABLE IF NOT EXISTS dir_tree (
    path     TEXT PRIMARY KEY,
    parent   TEXT,
    bytes    INTEGER NOT NULL,
    nchild   INTEGER NOT NULL,
    freeable INTEGER
);
CREATE INDEX IF NOT EXISTS dir_tree_parent ON dir_tree(parent, bytes DESC);

-- The "what could be freed" report from the latest scan, as JSON.
CREATE TABLE IF NOT EXISTS reclaim (
    id   INTEGER PRIMARY KEY CHECK (id = 1),
    json TEXT NOT NULL
);

-- Hourly library split: quota used/total plus Radarr and Sonarr sizes.
-- other is used - movies - tv, clamped at zero. Estimates are never stored.
CREATE TABLE IF NOT EXISTS library_hourly (
    ts     INTEGER PRIMARY KEY,
    used   INTEGER NOT NULL,
    total  INTEGER NOT NULL,
    movies INTEGER NOT NULL,
    tv     INTEGER NOT NULL,
    other  INTEGER NOT NULL
);

-- One row per UTC day after hourly rows pass 30 days. The values are the
-- last hourly snapshot of that day. Daily rows are kept indefinitely.
CREATE TABLE IF NOT EXISTS library_daily (
    day    INTEGER PRIMARY KEY,
    ts     INTEGER NOT NULL,
    used   INTEGER NOT NULL,
    total  INTEGER NOT NULL,
    movies INTEGER NOT NULL,
    tv     INTEGER NOT NULL,
    other  INTEGER NOT NULL
);
"""

# Before 1.1 only the top level was stored, in dir_sizes. Drop it and the old
# scan header so a fresh multi-level scan runs shortly after upgrading.
MIGRATE = """
DROP TABLE IF EXISTS dir_sizes;
DELETE FROM dir_scan;
"""


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            legacy = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                "AND name='dir_sizes'").fetchone()
            db.executescript(SCHEMA)
            if legacy:
                db.executescript(MIGRATE)
            cols = [r[1] for r in db.execute("PRAGMA table_info(dir_tree)")]
            if "freeable" not in cols:
                # 1.1 scans have no freeable figures: rescan soon after upgrading.
                db.execute("ALTER TABLE dir_tree ADD COLUMN freeable INTEGER")
                db.execute("DELETE FROM dir_scan")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=15)
        try:
            yield db
            db.commit()
        finally:
            db.close()

    # -- readings -----------------------------------------------------------

    def add_reading(self, used: int, total: int, ts: Optional[int] = None) -> None:
        with self._lock, self._connect() as db:
            db.execute("INSERT INTO readings (ts, used, total) VALUES (?, ?, ?)",
                       (int(ts or time.time()), used, total))

    def latest_reading(self) -> Optional[Dict]:
        with self._connect() as db:
            row = db.execute(
                "SELECT ts, used, total FROM readings ORDER BY ts DESC LIMIT 1"
            ).fetchone()
        return {"ts": row[0], "used": row[1], "total": row[2]} if row else None

    def reading_near(self, ts: int) -> Optional[Dict]:
        """The first reading at or after `ts` (used for change-over-time)."""
        with self._connect() as db:
            row = db.execute(
                "SELECT ts, used, total FROM readings WHERE ts >= ? ORDER BY ts LIMIT 1",
                (ts,),
            ).fetchone()
        return {"ts": row[0], "used": row[1], "total": row[2]} if row else None

    def history(self, since: int, max_points: int = 400) -> List[Tuple[int, int, int]]:
        """Readings since `since`, bucketed so at most ~max_points are returned.

        Each bucket keeps its peak usage, so short spikes stay visible.
        """
        now = int(time.time())
        with self._connect() as db:
            first = db.execute("SELECT MIN(ts) FROM readings WHERE ts >= ?",
                               (since,)).fetchone()[0]
            if first is None:
                return []
            bucket = max(1, (now - first) // max_points + 1)
            rows = db.execute(
                "SELECT MAX(ts), MAX(used), MAX(total) FROM readings WHERE ts >= ? "
                "GROUP BY ts / ? ORDER BY 1",
                (since, bucket),
            ).fetchall()
        return [tuple(r) for r in rows]

    def prune(self, retention_days: int) -> int:
        cutoff = int(time.time()) - retention_days * 86400
        with self._lock, self._connect() as db:
            return db.execute("DELETE FROM readings WHERE ts < ?", (cutoff,)).rowcount

    def reading_at_or_before(self, ts: int) -> Optional[Dict]:
        with self._connect() as db:
            row = db.execute(
                "SELECT ts, used, total FROM readings WHERE ts <= ? ORDER BY ts DESC LIMIT 1",
                (int(ts),),
            ).fetchone()
        return {"ts": row[0], "used": row[1], "total": row[2]} if row else None

    # -- library snapshots --------------------------------------------------

    def add_library_hourly(self, ts: int, used: int, total: int,
                           movies: int, tv: int, other: int) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO library_hourly "
                "(ts, used, total, movies, tv, other) VALUES (?, ?, ?, ?, ?, ?)",
                (int(ts), int(used), int(total), int(movies), int(tv), int(other)),
            )

    def latest_library_hourly(self) -> Optional[Dict]:
        with self._connect() as db:
            row = db.execute(
                "SELECT ts, used, total, movies, tv, other FROM library_hourly "
                "ORDER BY ts DESC LIMIT 1"
            ).fetchone()
        return _library_row(row) if row else None

    def library_hourly_since(self, since: int) -> List[Dict]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT ts, used, total, movies, tv, other FROM library_hourly "
                "WHERE ts >= ? ORDER BY ts",
                (int(since),),
            ).fetchall()
        return [_library_row(row) for row in rows]

    def library_daily_since(self, since: int) -> List[Dict]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT ts, used, total, movies, tv, other, day FROM library_daily "
                "WHERE day >= ? ORDER BY day",
                (int(since),),
            ).fetchall()
        out = []
        for row in rows:
            item = _library_row(row)
            item["day"] = row[6]
            out.append(item)
        return out

    def first_library_ts(self) -> Optional[int]:
        with self._connect() as db:
            hourly = db.execute("SELECT MIN(ts) FROM library_hourly").fetchone()[0]
            daily = db.execute("SELECT MIN(ts) FROM library_daily").fetchone()[0]
        stamps = [int(value) for value in (hourly, daily) if value is not None]
        return min(stamps) if stamps else None

    def library_hourly_days_before(self, day_start: int) -> List[int]:
        """UTC midnights that still have hourly rows and start before `day_start`."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT DISTINCT ts - (ts % 86400) FROM library_hourly "
                "WHERE ts < ? ORDER BY 1",
                (int(day_start),),
            ).fetchall()
        return [int(row[0]) for row in rows]

    def rollup_library_day(self, day: int) -> Optional[Dict]:
        """Replace one UTC day's hourly rows with that day's last snapshot."""
        start = int(day)
        end = start + 86400
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT ts, used, total, movies, tv, other FROM library_hourly "
                "WHERE ts >= ? AND ts < ? ORDER BY ts DESC LIMIT 1",
                (start, end),
            ).fetchone()
            if not row:
                return None
            db.execute(
                "INSERT OR REPLACE INTO library_daily "
                "(day, ts, used, total, movies, tv, other) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (start, row[0], row[1], row[2], row[3], row[4], row[5]),
            )
            db.execute("DELETE FROM library_hourly WHERE ts >= ? AND ts < ?", (start, end))
        item = _library_row(row)
        item["day"] = start
        return item

    # -- directory scans ----------------------------------------------------

    def save_scan(self, root: str, total: int, entries: List[Tuple],
                  duration: float, freeable: Optional[int] = None,
                  report: Optional[Dict] = None) -> None:
        """Replace the stored scan.

        `entries` are (relative path, bytes) or (relative path, bytes,
        freeable bytes). `report` is the reclaim report shown on the page.
        """
        rows = {"": [None, total, 0, freeable]}
        for entry in entries:
            path, size = entry[0], entry[1]
            rows[path] = [path.rpartition("/")[0], size, 0,
                          entry[2] if len(entry) > 2 else None]
        for path, row in rows.items():
            if row[0] is not None and row[0] in rows:
                rows[row[0]][2] += 1
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM dir_tree")
            db.executemany(
                "INSERT INTO dir_tree (path, parent, bytes, nchild, freeable) "
                "VALUES (?, ?, ?, ?, ?)",
                ((p, r[0], r[1], r[2], r[3]) for p, r in rows.items()),
            )
            db.execute("DELETE FROM reclaim")
            if report is not None:
                db.execute("INSERT INTO reclaim (id, json) VALUES (1, ?)",
                           (json.dumps(report),))
            db.execute(
                "INSERT OR REPLACE INTO dir_scan (id, ts, root, total, duration) "
                "VALUES (1, ?, ?, ?, ?)",
                (int(time.time()), root, total, duration),
            )

    def scan_info(self) -> Optional[Dict]:
        with self._connect() as db:
            head = db.execute("SELECT ts, root, total, duration FROM dir_scan").fetchone()
        if not head:
            return None
        return {"ts": head[0], "root": head[1], "total": head[2],
                "duration": round(head[3], 1)}

    def reclaim_report(self) -> Optional[Dict]:
        with self._connect() as db:
            row = db.execute("SELECT json FROM reclaim").fetchone()
        return json.loads(row[0]) if row else None

    def dir_listing(self, path: str, limit: int) -> Optional[Dict]:
        """The largest sub-directories of `path` (relative to the scan root).

        Returns None if `path` wasn't recorded by the latest scan. Space not
        accounted for by sub-directories is reported as `loose` (files
        directly in `path`); sub-directories beyond `limit` are summed into
        `rest`.
        """
        with self._connect() as db:
            node = db.execute("SELECT bytes, nchild, freeable FROM dir_tree WHERE path = ?",
                              (path,)).fetchone()
            if not node:
                return None
            rows = db.execute(
                "SELECT path, bytes, nchild, freeable FROM dir_tree WHERE parent = ? "
                "ORDER BY bytes DESC LIMIT ?", (path, limit),
            ).fetchall()
            count, child_bytes = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM dir_tree WHERE parent = ?",
                (path,),
            ).fetchone()
        shown = sum(r[1] for r in rows)
        return {
            "path": path,
            "bytes": node[0],
            "freeable": node[2],
            "directories": [
                {"name": p.rpartition("/")[2], "path": p, "bytes": b,
                 "freeable": f, "expandable": n > 0}
                for p, b, n, f in rows
            ],
            "loose": max(node[0] - child_bytes, 0),
            "rest": {"count": count - len(rows), "bytes": child_bytes - shown},
        }


def _library_row(row) -> Dict:
    return {
        "ts": int(row[0]), "used": int(row[1]), "total": int(row[2]),
        "movies": int(row[3]), "tv": int(row[4]), "other": int(row[5]),
    }
