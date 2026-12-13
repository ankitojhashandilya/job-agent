"""Learn bounded field-recovery preferences from verified browser outcomes.

No candidate values, page text, selectors, or model-generated browser commands
are retained. Learning can only reorder direct, wait and scroll strategies.
"""

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

from config import PROJECT_DIR

EXPERIENCE_PATH = PROJECT_DIR / "agent_experience.sqlite3"
STRATEGIES = ("direct", "wait", "scroll")
POLICY_VERSION = 1


def action_key(snapshot, command):
    if command.action.value not in {"fill_field", "select_option"}:
        return None
    target = next((f for f in snapshot.fields if f.id == command.target), None)
    if target is None:
        return None

    def normalize(text):
        return " ".join(text.casefold().split())

    url = urlsplit(snapshot.url)
    # Tenant/board plus form shape prevents borrowing unrelated site strategies.
    scope = url.hostname, url.path.split("/")[1:2]
    shape = sorted((normalize(f.label), f.field_type, f.required) for f in snapshot.fields)
    return hashlib.sha256(
        json.dumps(
            [
                POLICY_VERSION,
                scope,
                snapshot.page_type,
                shape,
                command.action.value,
                normalize(target.label),
                target.field_type,
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def outcome(before, after, command, executed, observed):
    if not observed:
        return "unknown"
    field = next((f for f in after.fields if f.id == command.target), None)
    prior = next((f for f in before.fields if f.id == command.target), None)
    if executed and (
        not field or not prior or (field.label, field.field_type) != (prior.label, prior.field_type)
    ):
        return "unknown"
    accepted = {str(command.value).strip()}
    if prior and command.action.value == "select_option":
        for option in prior.options:
            if (option.get("label") or option.get("text")) == command.value:
                accepted.add(str(option.get("value", "")).strip())
    if (
        executed
        and field
        and not field.invalid
        and str(field.value).strip() in accepted
    ):
        return "success"
    return "failure"


class Experience:
    @contextmanager
    def connect(self):
        connection = sqlite3.connect(EXPERIENCE_PATH, timeout=5)
        try:
            with connection:
                connection.executescript("""
                    CREATE TABLE IF NOT EXISTS strategies (
                        key TEXT, strategy TEXT, successes INTEGER DEFAULT 0,
                        failures INTEGER DEFAULT 0, PRIMARY KEY(key,strategy)
                    );
                    CREATE TABLE IF NOT EXISTS events (
                        key TEXT, strategy TEXT, outcome TEXT, created REAL
                    );
                """)
                yield connection
        finally:
            connection.close()

    def choose(self, key, tried):
        candidates = [s for s in STRATEGIES if s not in tried]
        if not candidates:
            return None
        try:
            with self.connect() as connection:
                rows = {
                    r[0]: (r[1], r[2])
                    for r in connection.execute(
                        "SELECT strategy,successes,failures FROM strategies WHERE key=?",
                        (key,),
                    )
                }

            def rank(strategy):
                successes, failures = rows.get(strategy, (0, 0))
                return (
                    -(successes > failures),
                    -(successes / max(1, successes + failures)),
                    failures,
                    STRATEGIES.index(strategy),
                )

            return min(candidates, key=rank)
        except (OSError, sqlite3.Error):
            return candidates[0]

    def record(self, key, strategy, result):
        if strategy not in STRATEGIES or result not in {"success", "failure", "unknown"}:
            raise ValueError("Unsupported recovery observation")
        try:
            with self.connect() as connection:
                connection.execute(
                    "INSERT INTO events VALUES(?,?,?,?)", (key, strategy, result, time.time())
                )
                connection.execute(
                    "INSERT INTO strategies VALUES(?,?,?,?) "
                    "ON CONFLICT(key,strategy) DO UPDATE SET "
                    "successes=successes+excluded.successes,failures=failures+excluded.failures",
                    (key, strategy, int(result == "success"), int(result == "failure")),
                )
        except (OSError, sqlite3.Error):
            pass  # Unavailable learning must not break the established browser flow.

    def stats(self):
        with self.connect() as connection:
            return {
                "outcomes": dict(
                    connection.execute("SELECT outcome,COUNT(*) FROM events GROUP BY outcome")
                ),
                "patterns": connection.execute(
                    "SELECT COUNT(DISTINCT key) FROM strategies"
                ).fetchone()[0],
            }
