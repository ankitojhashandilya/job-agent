"""Durable discovery runs and per-posting work states, separate from the cache."""

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from config import PROJECT_DIR

STATE_PATH = PROJECT_DIR / "discovery_state.sqlite3"


def job_key(url: str) -> str:
    parts = urlsplit(url)
    # Preserve vacancy query parameters; only remove known tracking metadata.
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
        and key.lower() not in {"trackingid", "refid", "ebp", "alternatechannel", "isjobsearch"}
    ]
    canonical = urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower().removeprefix("www."),
            parts.path.rstrip("/"),
            urlencode(sorted(query)),
            "",
        )
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def payload_hash(job: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            {key: job.get(key, "") for key in ("title", "company", "location", "description")},
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


class DiscoveryState:
    def __init__(self, path: Path | None = None):
        self.path = path or STATE_PATH

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            with connection:
                connection.executescript("""
                    CREATE TABLE IF NOT EXISTS runs (
                        id TEXT PRIMARY KEY, signature TEXT, created REAL, updated REAL,
                        state TEXT, usage TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS jobs (
                        run_id TEXT, key TEXT, position INTEGER, payload TEXT, hash TEXT,
                        state TEXT, result TEXT, error TEXT, updated REAL,
                        PRIMARY KEY(run_id, key)
                    );
                    CREATE TABLE IF NOT EXISTS feedback (
                        key TEXT PRIMARY KEY, url TEXT, decision TEXT, reason TEXT, updated REAL
                    );
                """)
                yield connection
        finally:
            connection.close()

    def begin(self, signature: str) -> tuple[str, bool]:
        now = time.time()
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE signature=? AND state IN "
                "('running','interrupted','partial','failed','budget_exhausted') "
                "AND updated>? ORDER BY updated DESC LIMIT 1",
                (signature, now - 6 * 3600),
            ).fetchone()
            if row:
                run_id = row["id"]
                connection.execute(
                    "UPDATE jobs SET state='queued' WHERE run_id=? AND state='scoring'", (run_id,)
                )
                connection.execute(
                    "UPDATE runs SET state='running',updated=?,error='' WHERE id=?", (now, run_id)
                )
                return run_id, True
            run_id = uuid.uuid4().hex
            connection.execute(
                "INSERT INTO runs(id,signature,created,updated,state) VALUES(?,?,?,?,?)",
                (run_id, signature, now, now, "running"),
            )
            return run_id, False

    def upsert(self, run_id: str, job: dict, state: str = "queued", reason: str = "") -> str:
        key, fingerprint, now = job_key(job["url"]), payload_hash(job), time.time()
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM jobs WHERE run_id=? AND key=?", (run_id, key)
            ).fetchone()
            if row and row["hash"] == fingerprint and row["state"] == "ranked":
                return key
            position = (
                row["position"]
                if row
                else connection.execute(
                    "SELECT COUNT(*) FROM jobs WHERE run_id=?", (run_id,)
                ).fetchone()[0]
            )
            connection.execute(
                "INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    key,
                    position,
                    json.dumps(job, ensure_ascii=False),
                    fingerprint,
                    state,
                    None,
                    reason[:500],
                    now,
                ),
            )
            connection.execute("UPDATE runs SET updated=? WHERE id=?", (now, run_id))
        return key

    def transition(self, run_id: str, key: str, state: str, *, result=None, error="") -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE jobs SET state=?,result=?,error=?,updated=? WHERE run_id=? AND key=?",
                (
                    state,
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    error[:500],
                    time.time(),
                    run_id,
                    key,
                ),
            )

    def items(self, run_id: str) -> list[dict]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM jobs WHERE run_id=? ORDER BY position", (run_id,)
            ).fetchall()
        return [
            {
                **dict(row),
                "payload": json.loads(row["payload"]),
                "result": json.loads(row["result"]) if row["result"] else None,
            }
            for row in rows
        ]

    def finish(self, run_id: str, state: str, usage: dict, error="") -> None:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            prior = connection.execute("SELECT usage FROM runs WHERE id=?", (run_id,)).fetchone()
            previous_usage = json.loads(prior[0]) if prior else {}
            # Worker reservations and the checkpoint writer can race; counters
            # must only increase regardless of which snapshot arrives last.
            usage = {
                **previous_usage,
                **{key: max(value, previous_usage.get(key, 0)) for key, value in usage.items()},
            }
            connection.execute(
                "UPDATE runs SET state=?,usage=?,error=?,updated=? WHERE id=?",
                (state, json.dumps(usage), error[:500], time.time(), run_id),
            )

    def report(self, run_id: str | None = None) -> dict:
        with self.connect() as connection:
            run = connection.execute(
                "SELECT * FROM runs WHERE id=?"
                if run_id
                else "SELECT * FROM runs ORDER BY updated DESC LIMIT 1",
                (run_id,) if run_id else (),
            ).fetchone()
            if run is None:
                return {"state": "idle", "counts": {}, "usage": {}}
            counts = connection.execute(
                "SELECT state,COUNT(*) FROM jobs WHERE run_id=? GROUP BY state", (run["id"],)
            ).fetchall()
        return {
            "run_id": run["id"],
            "state": run["state"],
            "updated_at": run["updated"],
            "counts": {row[0]: row[1] for row in counts},
            "usage": json.loads(run["usage"]),
            "error": run["error"],
        }

    def add_feedback(self, url: str, decision: str, reason: str = "") -> None:
        if decision not in {"shortlist", "reject", "reset"}:
            raise ValueError("Feedback decision must be shortlist, reject, or reset.")
        with self.connect() as connection:
            if decision == "reset":
                connection.execute("DELETE FROM feedback WHERE key=?", (job_key(url),))
            else:
                connection.execute(
                    "INSERT OR REPLACE INTO feedback VALUES(?,?,?,?,?)",
                    (job_key(url), url, decision, reason[:1000], time.time()),
                )

    def feedback(self) -> dict[str, dict]:
        with self.connect() as connection:
            return {row["key"]: dict(row) for row in connection.execute("SELECT * FROM feedback")}
