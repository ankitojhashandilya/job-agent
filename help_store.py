"""Local help IPC shared by job-agent and AI Assistant; standard library only."""

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class HelpStore:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                connection.executescript("""
                    CREATE TABLE IF NOT EXISTS requests (
                        id TEXT PRIMARY KEY, session TEXT, state TEXT, data TEXT,
                        response TEXT, created REAL, expires REAL
                    );
                    CREATE TABLE IF NOT EXISTS answers (
                        question TEXT, scope TEXT, value TEXT, updated REAL,
                        PRIMARY KEY(question,scope)
                    );
                """)
                yield connection
        finally:
            connection.close()

    def create(self, session, data, timeout=600):
        request_id = uuid.uuid4().hex
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO requests VALUES(?,?,?,?,?,?,?)",
                (
                    request_id,
                    session,
                    "pending",
                    json.dumps(data),
                    None,
                    time.time(),
                    time.time() + timeout,
                ),
            )
        return request_id

    def pending(self, session=None):
        with self.connect() as connection:
            connection.execute(
                "UPDATE requests SET state='expired',response=NULL "
                "WHERE state IN ('pending','answered') AND expires<?",
                (time.time(),),
            )
            rows = connection.execute(
                "SELECT id,data,expires FROM requests WHERE state='pending'"
                + (" AND session=?" if session else "")
                + " ORDER BY created",
                (session,) if session else (),
            ).fetchall()
        return [{"id": r["id"], **json.loads(r["data"]), "expires": r["expires"]} for r in rows]

    def reply(self, request_id, response):
        if not re.fullmatch(r"[a-f0-9]{32}", request_id):
            raise ValueError("Invalid help request")
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
            if not row or row["state"] != "pending" or row["expires"] <= time.time():
                raise ValueError("This help request has ended. Refresh the panel.")
            data = json.loads(row["data"])
            action = response.get("action")
            allowed = {"resume", "skip"}
            if data.get("can_answer"):
                allowed.add("answer")
            if data.get("kind") == "profile_share":
                allowed.add("approve")
            if action not in allowed:
                raise ValueError("This action is not available for the current question.")
            clean = {"action": action}
            if action == "answer":
                answer = response.get("answer")
                if (
                    not isinstance(answer, str)
                    or not answer.strip()
                    or len(answer) > 2000
                    or "\x00" in answer
                ):
                    raise ValueError("Enter an answer of 1–2000 characters.")
                choices = data.get("choices") or []
                if choices and answer not in choices:
                    raise ValueError("Choose one of the options shown on the page.")
                remember = response.get("remember", "once")
                if remember not in {"once", "employer", "all"}:
                    raise ValueError("Invalid answer scope")
                if remember != "once" and not data.get("can_remember"):
                    raise ValueError("Use this answer once; this question cannot be remembered.")
                clean.update(answer=answer.strip(), remember=remember)
            connection.execute(
                "UPDATE requests SET state='answered',response=? WHERE id=?",
                (json.dumps(clean), request_id),
            )

    def consume(self, request_id):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
            if not row or row["state"] in {"cancelled", "expired", "consumed"}:
                return {"action": "skip"}
            if row["expires"] <= time.time():
                connection.execute(
                    "UPDATE requests SET state='expired',response=NULL WHERE id=?", (request_id,)
                )
                return {"action": "skip"}
            if row["state"] != "answered":
                return None
            result = json.loads(row["response"])
            connection.execute(
                "UPDATE requests SET state='consumed',response=NULL WHERE id=?", (request_id,)
            )
            return result

    def cancel(self, session):
        with self.connect() as connection:
            connection.execute(
                "UPDATE requests SET state='cancelled',response=NULL "
                "WHERE session=? AND state IN ('pending','answered')",
                (session,),
            )

    def save_answer(self, question, scope, value):
        with self.connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO answers VALUES(?,?,?,?)",
                (question, scope, value, time.time()),
            )

    def lookup(self, question, scope):
        with self.connect() as connection:
            row = connection.execute(
                "SELECT value FROM answers WHERE question=? AND scope IN (?, '*') "
                "AND updated>? ORDER BY (scope=?) DESC LIMIT 1",
                (question, scope, time.time() - 30 * 86400, scope),
            ).fetchone()
        return row[0] if row else None
