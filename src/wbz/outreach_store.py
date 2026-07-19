from __future__ import annotations

import uuid
from typing import Any

from .db import Database
from .models import utc_now


OUTREACH_SCHEMA = """
CREATE TABLE IF NOT EXISTS outreach_contacts (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    email_key TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    status TEXT NOT NULL,
    initial_message_ref TEXT NOT NULL UNIQUE,
    initial_sent_at TEXT NOT NULL,
    follow_up_count INTEGER NOT NULL DEFAULT 0,
    last_sent_at TEXT NOT NULL,
    next_due_at TEXT,
    reply_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outreach_messages (
    id TEXT PRIMARY KEY,
    contact_id TEXT NOT NULL REFERENCES outreach_contacts(id),
    kind TEXT NOT NULL,
    message_ref TEXT NOT NULL UNIQUE,
    sent_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_outreach_due
ON outreach_contacts(status, next_due_at);

CREATE INDEX IF NOT EXISTS idx_outreach_messages_sent
ON outreach_messages(kind, sent_at);
"""


class OutreachStore:
    """SQLite persistence for outreach; contains no cadence decisions."""

    def __init__(self, database: Database):
        self.database = database
        with self.database.connect() as connection:
            connection.executescript(OUTREACH_SCHEMA)

    def get_contact(self, contact_id: str) -> dict[str, Any]:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM outreach_contacts WHERE id=?", (contact_id,)
            ).fetchone()
        if row is None:
            raise KeyError(contact_id)
        return dict(row)

    def find_by_email_key(self, email_key: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM outreach_contacts WHERE email_key=?", (email_key,)
            ).fetchone()
        return dict(row) if row else None

    def list_contacts(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM outreach_contacts ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_due(
        self, due_at: str, max_follow_ups: int, limit: int
    ) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT * FROM outreach_contacts
                   WHERE status='active'
                     AND next_due_at IS NOT NULL
                     AND next_due_at<=?
                     AND follow_up_count<?
                   ORDER BY next_due_at ASC, created_at ASC
                   LIMIT ?""",
                (due_at, max_follow_ups, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def register(
        self,
        *,
        email: str,
        email_key: str,
        display_name: str,
        status: str,
        initial_message_ref: str,
        initial_sent_at: str,
        next_due_at: str | None,
    ) -> dict[str, Any]:
        contact_id = uuid.uuid4().hex
        now = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """INSERT INTO outreach_contacts(
                       id, email, email_key, display_name, status,
                       initial_message_ref, initial_sent_at, last_sent_at,
                       next_due_at, created_at, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    contact_id,
                    email,
                    email_key,
                    display_name,
                    status,
                    initial_message_ref,
                    initial_sent_at,
                    initial_sent_at,
                    next_due_at,
                    now,
                    now,
                ),
            )
            connection.execute(
                """INSERT INTO outreach_messages(
                       id, contact_id, kind, message_ref, sent_at
                   ) VALUES(?,?,?,?,?)""",
                (uuid.uuid4().hex, contact_id, "initial", initial_message_ref, initial_sent_at),
            )
        return self.get_contact(contact_id)

    def message_owner(self, message_ref: str) -> str | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT contact_id FROM outreach_messages WHERE message_ref=?",
                (message_ref,),
            ).fetchone()
        return str(row["contact_id"]) if row else None

    def follow_ups_sent_between(self, start: str, end: str) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT COUNT(*) AS count FROM outreach_messages
                   WHERE kind='follow_up' AND sent_at>=? AND sent_at<?""",
                (start, end),
            ).fetchone()
        return int(row["count"])

    def record_follow_up(
        self,
        *,
        contact_id: str,
        message_ref: str,
        sent_at: str,
        follow_up_count: int,
        status: str,
        next_due_at: str | None,
    ) -> dict[str, Any]:
        with self.database.transaction() as connection:
            connection.execute(
                """INSERT INTO outreach_messages(
                       id, contact_id, kind, message_ref, sent_at
                   ) VALUES(?,?,?,?,?)""",
                (uuid.uuid4().hex, contact_id, "follow_up", message_ref, sent_at),
            )
            connection.execute(
                """UPDATE outreach_contacts
                   SET follow_up_count=?, status=?, last_sent_at=?,
                       next_due_at=?, updated_at=?
                   WHERE id=?""",
                (
                    follow_up_count,
                    status,
                    sent_at,
                    next_due_at,
                    utc_now(),
                    contact_id,
                ),
            )
        return self.get_contact(contact_id)

    def stop(
        self, contact_id: str, status: str, reply_ref: str | None
    ) -> dict[str, Any]:
        with self.database.transaction() as connection:
            result = connection.execute(
                """UPDATE outreach_contacts
                   SET status=?, next_due_at=NULL, reply_ref=?, updated_at=?
                   WHERE id=?""",
                (status, reply_ref, utc_now(), contact_id),
            )
            if result.rowcount != 1:
                raise KeyError(contact_id)
        return self.get_contact(contact_id)
