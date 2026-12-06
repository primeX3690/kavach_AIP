"""Time-series storage of positions and events. SQLite (WAL) for single-node/edge/dev;
TimescaleHistory adapter for production (hypertable on ts)."""
from __future__ import annotations

import json
import math
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Tuple

BBox = Tuple[float, float, float, float]       # min_lat, min_lon, max_lat, max_lon


def history_key(track: Dict[str, Any]) -> str:
    ids = track.get("identifiers") or {}
    return ids.get("mmsi") or ids.get("icao") or track["track_id"]


class TrackHistory:
    def __init__(self, path: str = ":memory:", min_interval_s: float = 1.0):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self.min_interval_s = min_interval_s
        self._last: Dict[str, float] = {}
        with self._lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS positions(ts REAL NOT NULL, key TEXT NOT NULL, track_id TEXT, lat REAL, lon REAL,
                speed REAL, domain TEXT, cls TEXT, status TEXT, classification TEXT, sensors TEXT);
            CREATE INDEX IF NOT EXISTS ix_pos_key_ts ON positions(key, ts);
            CREATE INDEX IF NOT EXISTS ix_pos_ts ON positions(ts);
            CREATE TABLE IF NOT EXISTS events(ts REAL NOT NULL, event_id TEXT PRIMARY KEY, type TEXT, severity TEXT,
                summary TEXT, entity_ids TEXT, details TEXT);
            CREATE INDEX IF NOT EXISTS ix_ev_ts ON events(ts);""")

    def record(self, track: Dict[str, Any]) -> bool:
        key = history_key(track)
        ts = float(track["last_ts"])
        if ts - self._last.get(key, -1e18) < self.min_interval_s:
            return False
        self._last[key] = ts
        speed = math.hypot(track.get("vel_n_mps", 0.0), track.get("vel_e_mps", 0.0))
        with self._lock:
            self.db.execute("INSERT INTO positions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (ts, key, track["track_id"], track["lat"], track["lon"], speed, track.get("domain"), track.get("cls"),
                             track.get("status"), track.get("classification"), json.dumps(track.get("sensors", []))))
            self.db.commit()
        return True

    def record_event(self, ev: Dict[str, Any]) -> None:
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?,?)",
                            (ev["ts"], ev["event_id"], ev["type"], ev["severity"], ev["summary"],
                             json.dumps(ev.get("entity_ids", [])), json.dumps(ev.get("details", {}))))
            self.db.commit()

    def since(self, key: str, since_ts: float, limit: int = 5000) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.db.execute("SELECT ts,lat,lon,speed,status FROM positions WHERE key=? AND ts>=? ORDER BY ts LIMIT ?",
                                   (key, since_ts, limit)).fetchall()
        return [{"ts": r[0], "lat": r[1], "lon": r[2], "speed": r[3], "status": r[4]} for r in rows]

    def window(self, since_ts: float, until_ts: float, bbox: Optional[BBox] = None, limit: int = 20000) -> List[Dict[str, Any]]:
        q, p = "SELECT ts,key,lat,lon,domain,cls,status FROM positions WHERE ts>=? AND ts<=?", [since_ts, until_ts]
        if bbox:
            q += " AND lat>=? AND lon>=? AND lat<=? AND lon<=?"; p += list(bbox)
        with self._lock:
            rows = self.db.execute(q + " ORDER BY ts LIMIT ?", p + [limit]).fetchall()
        return [dict(zip(("ts", "key", "lat", "lon", "domain", "cls", "status"), r)) for r in rows]

    def events_since(self, since_ts: float, type: Optional[str] = None, severity: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        q, p = "SELECT ts,event_id,type,severity,summary,entity_ids,details FROM events WHERE ts>=?", [since_ts]
        if type:
            q += " AND type=?"; p.append(type)
        if severity:
            q += " AND severity=?"; p.append(severity)
        with self._lock:
            rows = self.db.execute(q + " ORDER BY ts DESC LIMIT ?", p + [limit]).fetchall()
        return [{"ts": r[0], "event_id": r[1], "type": r[2], "severity": r[3], "summary": r[4],
                 "entity_ids": json.loads(r[5]), "details": json.loads(r[6])} for r in rows]

    def prune(self, older_than_ts: float) -> int:
        with self._lock:
            n = self.db.execute("DELETE FROM positions WHERE ts<?", (older_than_ts,)).rowcount
            self.db.commit()
        return n

    def count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM positions").fetchone()[0]


class TimescaleHistory:
    """Production adapter (pip install psycopg[binary]); same interface as TrackHistory.
    NOTE: DDL below is the reference schema; adapter not exercised offline."""
    DDL = """CREATE TABLE IF NOT EXISTS positions(ts TIMESTAMPTZ NOT NULL, key TEXT NOT NULL, track_id TEXT, lat DOUBLE PRECISION,
      lon DOUBLE PRECISION, speed DOUBLE PRECISION, domain TEXT, cls TEXT, status TEXT, classification TEXT, sensors JSONB);
      SELECT create_hypertable('positions','ts',if_not_exists=>TRUE);
      SELECT add_retention_policy('positions', INTERVAL '90 days', if_not_exists=>TRUE);"""

    def __init__(self, dsn: str):
        import psycopg  # type: ignore
        self.conn = psycopg.connect(dsn, autocommit=True)
        self.conn.execute(self.DDL)

    def record(self, track):  # pragma: no cover
        raise NotImplementedError("implement with INSERT ... to_timestamp(%s) once validated against a live TimescaleDB")
