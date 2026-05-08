"""
Uptime Sentinel - database.py
Manages the SQLite database:
  - check_logs  : raw time-series of every check result
  - service_status : current live state of each service
Provides query helpers used by the dashboard and CLI.
"""

import logging
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("sentinel.database")


# ─── Schema ───────────────────────────────────────────────────────────────────

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;          -- safe for concurrent reads
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS check_logs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    service_name     TEXT    NOT NULL,
    service_type     TEXT    NOT NULL,
    target           TEXT    NOT NULL,
    status           TEXT    NOT NULL,          -- 'UP' | 'DOWN'
    response_time_ms REAL,                       -- NULL on hard failure
    status_code      INTEGER,                    -- HTTP only
    error_message    TEXT,
    checked_at       TEXT    NOT NULL            -- ISO-8601 UTC
);

CREATE INDEX IF NOT EXISTS idx_check_logs_service_time
    ON check_logs (service_name, checked_at DESC);

CREATE TABLE IF NOT EXISTS service_status (
    service_name     TEXT    PRIMARY KEY,
    current_status   TEXT    NOT NULL DEFAULT 'UNKNOWN',
    last_updated     TEXT    NOT NULL
);
"""


# ─── Database class ───────────────────────────────────────────────────────────

class Database:
    """
    Thread-safe SQLite wrapper.
    Uses a threading.Lock so multiple monitor threads can call insert safely.
    All datetimes are stored as ISO-8601 UTC strings.
    """

    def __init__(self, db_path: str = "uptime_sentinel.db"):
        self._db_path = db_path
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        self._connect()
        self._apply_schema()
        logger.info("Database ready at: %s", db_path)

    # ── Connection ─────────────────────────────────────────────────────────

    def _connect(self):
        """Open a persistent connection with row_factory for named columns."""
        self._conn = sqlite3.connect(
            self._db_path,
            check_same_thread=False,  # we guard with a lock
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        self._conn.row_factory = sqlite3.Row

    def _apply_schema(self):
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self):
        """Flush and close the connection gracefully."""
        if self._conn:
            with self._lock:
                self._conn.commit()
                self._conn.close()
            logger.info("Database connection closed.")

    # ── Write operations ───────────────────────────────────────────────────

    def insert_check_log(self, result) -> int:
        """
        Persist a single CheckResult to check_logs.
        Returns the new row id.
        """
        sql = """
            INSERT INTO check_logs
                (service_name, service_type, target, status,
                 response_time_ms, status_code, error_message, checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """
        checked_at_str = result.checked_at.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")
        params = (
            result.service_name,
            result.service_type.value if hasattr(result.service_type, "value") else str(result.service_type),
            result.target,
            result.status.value if hasattr(result.status, "value") else str(result.status),
            result.response_time_ms,
            result.status_code,
            result.error_message,
            checked_at_str,
        )
        with self._lock:
            cursor = self._conn.execute(sql, params)
            self._conn.commit()
            return cursor.lastrowid

    def update_service_status(self, service_name: str, status) -> None:
        """
        Upsert the current status of a service.
        This is the single-row 'current status' table used by the dashboard.
        """
        status_str = status.value if hasattr(status, "value") else str(status)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        sql = """
            INSERT INTO service_status (service_name, current_status, last_updated)
            VALUES (?, ?, ?)
            ON CONFLICT(service_name) DO UPDATE SET
                current_status = excluded.current_status,
                last_updated   = excluded.last_updated
        """
        with self._lock:
            self._conn.execute(sql, (service_name, status_str, now))
            self._conn.commit()

    # ── Read operations ────────────────────────────────────────────────────

    def get_recent_logs(
        self, service_name: Optional[str] = None, limit: int = 100
    ) -> list[dict]:
        """
        Fetch recent check log rows, optionally filtered by service name.
        Returns a list of dicts (newest first).
        """
        if service_name:
            sql = """
                SELECT * FROM check_logs
                WHERE service_name = ?
                ORDER BY checked_at DESC
                LIMIT ?
            """
            params = (service_name, limit)
        else:
            sql = """
                SELECT * FROM check_logs
                ORDER BY checked_at DESC
                LIMIT ?
            """
            params = (limit,)

        with self._lock:
            cursor = self._conn.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]

    def get_service_statuses(self) -> list[dict]:
        """Return current status for every service in service_status table."""
        sql = "SELECT * FROM service_status ORDER BY service_name"
        with self._lock:
            cursor = self._conn.execute(sql)
            return [dict(row) for row in cursor.fetchall()]

    def get_uptime_stats(self, service_name: str, hours: int = 24) -> dict:
        """
        Calculate uptime percentage over the last N hours.
        Returns a dict with total checks, up count, down count, and uptime_pct.
        """
        sql = """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'UP' THEN 1 ELSE 0 END) AS up_count,
                SUM(CASE WHEN status = 'DOWN' THEN 1 ELSE 0 END) AS down_count
            FROM check_logs
            WHERE service_name = ?
              AND datetime(checked_at) >= datetime('now', ?)
        """
        interval = f"-{hours} hours"
        with self._lock:
            row = self._conn.execute(sql, (service_name, interval)).fetchone()

        if not row or row["total"] == 0:
            return {"total": 0, "up_count": 0, "down_count": 0, "uptime_pct": None}

        up_pct = round((row["up_count"] / row["total"]) * 100, 2)
        return {
            "total": row["total"],
            "up_count": row["up_count"],
            "down_count": row["down_count"],
            "uptime_pct": up_pct,
        }

    def get_avg_response_time(self, service_name: str, hours: int = 1) -> Optional[float]:
        """Return average response_time_ms for a service over the last N hours."""
        sql = """
            SELECT AVG(response_time_ms) AS avg_rt
            FROM check_logs
            WHERE service_name = ?
              AND response_time_ms IS NOT NULL
              AND datetime(checked_at) >= datetime('now', ?)
        """
        interval = f"-{hours} hours"
        with self._lock:
            row = self._conn.execute(sql, (service_name, interval)).fetchone()
        if row and row["avg_rt"] is not None:
            return round(row["avg_rt"], 2)
        return None

    def get_response_time_series(
        self, service_name: str, hours: int = 6, limit: int = 200
    ) -> list[dict]:
        """
        Return a time-ordered list of {checked_at, response_time_ms} for charting.
        """
        sql = """
            SELECT checked_at, response_time_ms
            FROM check_logs
            WHERE service_name = ?
              AND response_time_ms IS NOT NULL
              AND datetime(checked_at) >= datetime('now', ?)
            ORDER BY checked_at ASC
            LIMIT ?
        """
        interval = f"-{hours} hours"
        with self._lock:
            cursor = self._conn.execute(sql, (service_name, interval, limit))
            return [dict(row) for row in cursor.fetchall()]

    def get_incident_history(self, service_name: str, limit: int = 20) -> list[dict]:
        """
        Return rows where status = DOWN for a given service (newest first).
        Useful for building an incident timeline.
        """
        sql = """
            SELECT checked_at, error_message, response_time_ms, status_code
            FROM check_logs
            WHERE service_name = ?
              AND status = 'DOWN'
            ORDER BY checked_at DESC
            LIMIT ?
        """
        with self._lock:
            cursor = self._conn.execute(sql, (service_name, limit))
            return [dict(row) for row in cursor.fetchall()]
