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

CREATE TABLE IF NOT EXISTS outreach_dispatches (
    id TEXT PRIMARY KEY,
    contact_id TEXT NOT NULL REFERENCES outreach_contacts(id),
    follow_up_number INTEGER NOT NULL,
    status TEXT NOT NULL,
    claimed_at TEXT NOT NULL,
    resolved_at TEXT,
    message_ref TEXT UNIQUE,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_outreach_due
ON outreach_contacts(status, next_due_at);

CREATE INDEX IF NOT EXISTS idx_outreach_messages_sent
ON outreach_messages(kind, sent_at);

CREATE INDEX IF NOT EXISTS idx_outreach_dispatches_claimed
ON outreach_dispatches(claimed_at, status);
"""


class StoreClaimRejected(RuntimeError):
    """An atomic dispatch claim did not satisfy its persisted preconditions."""


class StoreDailyCapReached(StoreClaimRejected):
    """The persisted daily dispatch allowance has been consumed."""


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

    def get_dispatch(self, dispatch_id: str) -> dict[str, Any]:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM outreach_dispatches WHERE id=?", (dispatch_id,)
            ).fetchone()
        if row is None:
            raise KeyError(dispatch_id)
        return dict(row)

    def list_dispatches(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT * FROM outreach_dispatches
                   ORDER BY claimed_at DESC LIMIT ?""",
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

    def dispatches_claimed_between(self, start: str, end: str) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT COUNT(*) AS count FROM outreach_dispatches
                   WHERE claimed_at>=? AND claimed_at<?""",
                (start, end),
            ).fetchone()
        return int(row["count"])

    def claim_follow_up(
        self,
        *,
        contact_id: str,
        claimed_at: str,
        day_start: str,
        day_end: str,
        max_follow_ups: int,
        daily_send_cap: int,
    ) -> dict[str, dict[str, Any]]:
        dispatch_id = uuid.uuid4().hex
        with self.database.transaction() as connection:
            contact = connection.execute(
                "SELECT * FROM outreach_contacts WHERE id=?", (contact_id,)
            ).fetchone()
            if contact is None:
                raise KeyError(contact_id)
            if contact["status"] != "active":
                raise StoreClaimRejected(f"contact is not active: {contact['status']}")
            if contact["next_due_at"] is None or contact["next_due_at"] > claimed_at:
                raise StoreClaimRejected("follow-up is not due")
            if int(contact["follow_up_count"]) >= max_follow_ups:
                raise StoreClaimRejected("follow-up limit reached")

            claimed_today = connection.execute(
                """SELECT COUNT(*) AS count FROM outreach_dispatches
                   WHERE claimed_at>=? AND claimed_at<?""",
                (day_start, day_end),
            ).fetchone()["count"]
            if int(claimed_today) >= daily_send_cap:
                raise StoreDailyCapReached("daily follow-up cap reached")

            follow_up_number = int(contact["follow_up_count"]) + 1
            connection.execute(
                """INSERT INTO outreach_dispatches(
                       id, contact_id, follow_up_number, status, claimed_at
                   ) VALUES(?,?,?,?,?)""",
                (dispatch_id, contact_id, follow_up_number, "attempting", claimed_at),
            )
            connection.execute(
                """UPDATE outreach_contacts
                   SET status='attempting', updated_at=? WHERE id=?""",
                (utc_now(), contact_id),
            )
            updated_contact = connection.execute(
                "SELECT * FROM outreach_contacts WHERE id=?", (contact_id,)
            ).fetchone()
            dispatch = connection.execute(
                "SELECT * FROM outreach_dispatches WHERE id=?", (dispatch_id,)
            ).fetchone()
        return {"contact": dict(updated_contact), "dispatch": dict(dispatch)}

    def complete_follow_up(
        self,
        *,
        dispatch_id: str,
        message_ref: str,
        sent_at: str,
        status: str,
        next_due_at: str | None,
    ) -> dict[str, Any]:
        with self.database.transaction() as connection:
            dispatch = connection.execute(
                "SELECT * FROM outreach_dispatches WHERE id=?", (dispatch_id,)
            ).fetchone()
            if dispatch is None:
                raise KeyError(dispatch_id)
            contact_id = str(dispatch["contact_id"])
            if dispatch["status"] == "sent":
                if dispatch["message_ref"] != message_ref:
                    raise StoreClaimRejected(
                        "dispatch is already associated with another message"
                    )
                contact = connection.execute(
                    "SELECT * FROM outreach_contacts WHERE id=?", (contact_id,)
                ).fetchone()
                return dict(contact)
            if dispatch["status"] != "attempting":
                raise StoreClaimRejected(
                    f"dispatch is not attempting: {dispatch['status']}"
                )
            owner = connection.execute(
                "SELECT contact_id FROM outreach_messages WHERE message_ref=?",
                (message_ref,),
            ).fetchone()
            if owner is not None:
                raise StoreClaimRejected(
                    "message reference is already associated with another dispatch"
                )

            connection.execute(
                """INSERT INTO outreach_messages(
                       id, contact_id, kind, message_ref, sent_at
                   ) VALUES(?,?,?,?,?)""",
                (uuid.uuid4().hex, contact_id, "follow_up", message_ref, sent_at),
            )
            connection.execute(
                """UPDATE outreach_dispatches
                   SET status='sent', resolved_at=?, message_ref=? WHERE id=?""",
                (sent_at, message_ref, dispatch_id),
            )
            connection.execute(
                """UPDATE outreach_contacts
                   SET follow_up_count=?, status=?, last_sent_at=?,
                       next_due_at=?, updated_at=?
                   WHERE id=?""",
                (
                    int(dispatch["follow_up_number"]),
                    status,
                    sent_at,
                    next_due_at,
                    utc_now(),
                    contact_id,
                ),
            )
        return self.get_contact(contact_id)

    def fail_follow_up(self, dispatch_id: str, error: str) -> dict[str, Any]:
        with self.database.transaction() as connection:
            dispatch = connection.execute(
                "SELECT * FROM outreach_dispatches WHERE id=?", (dispatch_id,)
            ).fetchone()
            if dispatch is None:
                raise KeyError(dispatch_id)
            if dispatch["status"] != "attempting":
                raise StoreClaimRejected(
                    f"dispatch is not attempting: {dispatch['status']}"
                )
            now = utc_now()
            connection.execute(
                """UPDATE outreach_dispatches
                   SET status='failed', resolved_at=?, error=? WHERE id=?""",
                (now, error, dispatch_id),
            )
            connection.execute(
                """UPDATE outreach_contacts
                   SET status='review_required', next_due_at=NULL, updated_at=?
                   WHERE id=?""",
                (now, dispatch["contact_id"]),
            )
        return self.get_contact(str(dispatch["contact_id"]))

    def recover_interrupted(self) -> list[str]:
        with self.database.transaction() as connection:
            dispatches = connection.execute(
                """SELECT * FROM outreach_dispatches
                   WHERE status='attempting' ORDER BY claimed_at"""
            ).fetchall()
            now = utc_now()
            for dispatch in dispatches:
                connection.execute(
                    """UPDATE outreach_dispatches
                       SET status='interrupted', resolved_at=?,
                           error='delivery result unknown after interruption'
                       WHERE id=?""",
                    (now, dispatch["id"]),
                )
                connection.execute(
                    """UPDATE outreach_contacts
                       SET status='review_required', next_due_at=NULL, updated_at=?
                       WHERE id=? AND status='attempting'""",
                    (now, dispatch["contact_id"]),
                )
        return [str(dispatch["id"]) for dispatch in dispatches]

    def stop(
        self, contact_id: str, status: str, reply_ref: str | None
    ) -> dict[str, Any]:
        with self.database.transaction() as connection:
            now = utc_now()
            connection.execute(
                """UPDATE outreach_dispatches
                   SET status='cancelled', resolved_at=?,
                       error='contact replied or opted out during dispatch'
                   WHERE contact_id=? AND status='attempting'""",
                (now, contact_id),
            )
            result = connection.execute(
                """UPDATE outreach_contacts
                   SET status=?, next_due_at=NULL, reply_ref=?, updated_at=?
                   WHERE id=?""",
                (status, reply_ref, now, contact_id),
            )
            if result.rowcount != 1:
                raise KeyError(contact_id)
        return self.get_contact(contact_id)
