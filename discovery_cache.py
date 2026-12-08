"""Local, expiring checkpoints for descriptions and semantic analysis."""

import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from config import PROJECT_DIR

CACHE_PATH = PROJECT_DIR / "discovery_cache.sqlite3"


@contextmanager
def discovery_lock():
    """Reject overlapping runs; the OS releases the lock after a crash."""
    with Path(str(CACHE_PATH) + ".lock").open("a+b") as file:
        if file.tell() == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError(
                "Another discovery run is active. Wait for it or cancel it before retrying."
            ) from error
        try:
            yield
        finally:
            file.seek(0)
            if os.name == "nt":
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)


class DiscoveryCache:
    def __init__(self, path: Path | None = None):
        self.path = path or CACHE_PATH

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            with connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS entries (namespace TEXT, key TEXT, "
                    "updated REAL, value TEXT, PRIMARY KEY(namespace, key))"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS archive (namespace TEXT, key TEXT, digest TEXT, "
                    "value TEXT, created REAL, last_seen REAL, hits INTEGER DEFAULT 0, "
                    "PRIMARY KEY(namespace,key,digest))"
                )
                yield connection
        finally:
            connection.close()

    def get(self, namespace: str, key: str, max_age_s: float | None) -> dict | None:
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT updated, value FROM entries WHERE namespace=? AND key=?",
                    (namespace, key),
                ).fetchone()
                if row is None and max_age_s is None:
                    row = connection.execute(
                        "SELECT last_seen,value FROM archive WHERE namespace=? AND key=? "
                        "ORDER BY last_seen DESC LIMIT 1",
                        (namespace, key),
                    ).fetchone()
                if row and (max_age_s is None or 0 <= time.time() - row[0] <= max_age_s):
                    value = json.loads(row[1])
                    if isinstance(value, dict):
                        # Import pre-archive cache entries lazily, preserving old analyses too.
                        self._archive(connection, namespace, key, value)
                        digest = self._digest(value)
                        connection.execute(
                            "UPDATE archive SET hits=hits+1 "
                            "WHERE namespace=? AND key=? AND digest=?",
                            (namespace, key, digest),
                        )
                        return value
        except (OSError, sqlite3.Error, ValueError):
            pass  # Cache failures must not prevent a fresh search or score.
        return None

    def put(self, namespace: str, key: str, value: dict) -> None:
        try:
            with self._connect() as connection:
                prior = connection.execute(
                    "SELECT value FROM entries WHERE namespace=? AND key=?",
                    (namespace, key),
                ).fetchone()
                if prior:
                    try:
                        self._archive(connection, namespace, key, json.loads(prior[0]))
                    except ValueError:
                        pass
                self._archive(connection, namespace, key, value)
                connection.execute(
                    "INSERT OR REPLACE INTO entries VALUES (?, ?, ?, ?)",
                    (namespace, key, time.time(), json.dumps(value)),
                )
        except (OSError, sqlite3.Error, TypeError):
            pass

    @staticmethod
    def _digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def _archive(self, connection, namespace, key, value):
        now = time.time()
        connection.execute(
            "INSERT INTO archive(namespace,key,digest,value,created,last_seen) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(namespace,key,digest) DO UPDATE SET last_seen=excluded.last_seen",
            (namespace, key, self._digest(value), json.dumps(value), now, now),
        )

    def stats(self):
        with self._connect() as connection:
            return {
                row[0]: {"versions": row[1], "reuses": row[2]}
                for row in connection.execute(
                    "SELECT namespace,COUNT(*),SUM(hits) FROM archive GROUP BY namespace"
                )
            }

    def import_legacy(self):
        """Backfill still-existing cache entries without model calls or export changes."""
        with self._connect() as connection:
            for namespace, key, value in connection.execute(
                "SELECT namespace,key,value FROM entries"
            ).fetchall():
                try:
                    self._archive(connection, namespace, key, json.loads(value))
                except (ValueError, TypeError):
                    continue
