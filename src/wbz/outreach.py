from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from .db import Database
from .models import utc_now
from .outreach_store import (
    OutreachStore,
    StoreClaimRejected,
    StoreDailyCapReached,
)


class OutreachStatus(StrEnum):
    ACTIVE = "active"
    ATTEMPTING = "attempting"
    REPLIED = "replied"
    OPTED_OUT = "opted_out"
    EXHAUSTED = "exhausted"
    REVIEW_REQUIRED = "review_required"


class OutreachError(RuntimeError):
    """Base error for a rejected outreach state change."""


class OutreachDisabled(OutreachError):
    """Raised when an automated cadence is disabled by policy."""


class FollowUpNotDue(OutreachError):
    """Raised when a follow-up is recorded before its due time."""


class DailySendCapReached(OutreachError):
    """Raised when the bounded daily follow-up allowance is exhausted."""


@dataclass(frozen=True, slots=True)
class OutreachPolicy:
    enabled: bool
    max_follow_ups: int
    follow_up_delays_days: tuple[int, ...]
    daily_send_cap: int

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "OutreachPolicy":
        section = config["outreach"]
        policy = cls(
            enabled=bool(section["enabled"]),
            max_follow_ups=int(section["max_follow_ups"]),
            follow_up_delays_days=tuple(
                int(delay) for delay in section["follow_up_delays_days"]
            ),
            daily_send_cap=int(section["daily_send_cap"]),
        )
        policy.validate()
        return policy

    def validate(self) -> None:
        if self.max_follow_ups < 0:
            raise ValueError("outreach.max_follow_ups cannot be negative")
        if len(self.follow_up_delays_days) != self.max_follow_ups:
            raise ValueError(
                "outreach.follow_up_delays_days must define one delay per follow-up"
            )
        if any(delay < 1 for delay in self.follow_up_delays_days):
            raise ValueError("outreach follow-up delays must be positive days")
        if tuple(sorted(set(self.follow_up_delays_days))) != self.follow_up_delays_days:
            raise ValueError("outreach follow-up delays must be strictly increasing")
        if self.daily_send_cap < 1:
            raise ValueError("outreach.daily_send_cap must be at least 1")


def parse_timestamp(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("outreach timestamps must include a timezone")
    return parsed.astimezone(UTC)


def format_timestamp(value: datetime) -> str:
    return parse_timestamp(value).isoformat()


def normalize_email(value: str) -> tuple[str, str]:
    email = value.strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError("a valid email address is required")
    return email, email.casefold()


class OutreachScheduler:
    """A bounded follow-up cadence; it never sends a message itself."""

    def __init__(self, database: Database, policy: OutreachPolicy):
        self.database = database
        self.policy = policy
        self.store = OutreachStore(database)

    def register_contact(
        self,
        *,
        email: str,
        display_name: str,
        initial_message_ref: str,
        initial_sent_at: str | datetime,
    ) -> dict[str, Any]:
        cleaned_email, email_key = normalize_email(email)
        cleaned_name = display_name.strip()
        cleaned_ref = initial_message_ref.strip()
        if not cleaned_name:
            raise ValueError("display name is required")
        if not cleaned_ref:
            raise ValueError("initial message reference is required")

        existing = self.store.find_by_email_key(email_key)
        if existing:
            if existing["initial_message_ref"] == cleaned_ref:
                return existing
            raise OutreachError("the contact is already registered")

        sent_at = parse_timestamp(initial_sent_at)
        next_due_at = self._next_due(sent_at, follow_up_count=0)
        contact = self.store.register(
            email=cleaned_email,
            email_key=email_key,
            display_name=cleaned_name,
            status=(
                OutreachStatus.ACTIVE.value
                if next_due_at
                else OutreachStatus.EXHAUSTED.value
            ),
            initial_message_ref=cleaned_ref,
            initial_sent_at=format_timestamp(sent_at),
            next_due_at=format_timestamp(next_due_at) if next_due_at else None,
        )
        self.database.audit(
            None,
            "outreach.contact_registered",
            "human",
            {"contact_id": contact["id"], "display_name": cleaned_name},
        )
        return contact

    def due_contacts(self, at: str | datetime | None = None) -> list[dict[str, Any]]:
        if not self.policy.enabled:
            raise OutreachDisabled("outreach cadence is disabled by policy")
        now = parse_timestamp(at or utc_now())
        remaining = self.policy.daily_send_cap - self._dispatches_claimed_today(now)
        if remaining <= 0:
            return []
        return self.store.list_due(
            format_timestamp(now),
            max_follow_ups=self.policy.max_follow_ups,
            limit=remaining,
        )

    def list_contacts(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.store.list_contacts(limit=limit)

    def list_dispatches(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.store.list_dispatches(limit=limit)

    def claim_follow_up(
        self, contact_id: str, claimed_at: str | datetime | None = None
    ) -> dict[str, dict[str, Any]]:
        if not self.policy.enabled:
            raise OutreachDisabled("outreach cadence is disabled by policy")
        claimed = parse_timestamp(claimed_at or utc_now())
        day_start, day_end = self._utc_day_bounds(claimed)
        try:
            result = self.store.claim_follow_up(
                contact_id=contact_id,
                claimed_at=format_timestamp(claimed),
                day_start=format_timestamp(day_start),
                day_end=format_timestamp(day_end),
                max_follow_ups=self.policy.max_follow_ups,
                daily_send_cap=self.policy.daily_send_cap,
            )
        except StoreDailyCapReached as error:
            raise DailySendCapReached(str(error)) from error
        except StoreClaimRejected as error:
            if "not due" in str(error):
                raise FollowUpNotDue(str(error)) from error
            raise OutreachError(str(error)) from error

        dispatch = result["dispatch"]
        self.database.audit(
            None,
            "outreach.follow_up_claimed",
            "scheduler",
            {
                "contact_id": contact_id,
                "dispatch_id": dispatch["id"],
                "follow_up_number": dispatch["follow_up_number"],
            },
        )
        return result

    def record_follow_up(
        self,
        dispatch_id: str,
        message_ref: str,
        sent_at: str | datetime | None = None,
    ) -> dict[str, Any]:
        cleaned_ref = message_ref.strip()
        if not cleaned_ref:
            raise ValueError("message reference is required")

        dispatch = self.store.get_dispatch(dispatch_id)
        contact_id = str(dispatch["contact_id"])
        existing_owner = self.store.message_owner(cleaned_ref)
        if existing_owner:
            if (
                existing_owner == contact_id
                and dispatch["status"] == "sent"
                and dispatch["message_ref"] == cleaned_ref
            ):
                return self.store.get_contact(contact_id)
            raise OutreachError(
                "message reference is already associated with another dispatch"
            )

        contact = self.store.get_contact(contact_id)
        sent = parse_timestamp(sent_at or utc_now())
        if sent < parse_timestamp(dispatch["claimed_at"]):
            raise OutreachError("delivery timestamp cannot predate its dispatch claim")
        follow_up_count = int(dispatch["follow_up_number"])
        initial_sent = parse_timestamp(contact["initial_sent_at"])
        next_due = self._next_due(initial_sent, follow_up_count)
        status = OutreachStatus.ACTIVE if next_due else OutreachStatus.EXHAUSTED
        try:
            updated = self.store.complete_follow_up(
                dispatch_id=dispatch_id,
                message_ref=cleaned_ref,
                sent_at=format_timestamp(sent),
                status=status.value,
                next_due_at=format_timestamp(next_due) if next_due else None,
            )
        except StoreClaimRejected as error:
            raise OutreachError(str(error)) from error
        self.database.audit(
            None,
            "outreach.follow_up_recorded",
            "delivery",
            {
                "contact_id": contact_id,
                "dispatch_id": dispatch_id,
                "follow_up_count": follow_up_count,
                "status": status.value,
                "message_ref": cleaned_ref,
            },
        )
        return updated

    def fail_follow_up(self, dispatch_id: str, error: str) -> dict[str, Any]:
        cleaned_error = error.strip()
        if not cleaned_error:
            raise ValueError("failure reason is required")
        dispatch = self.store.get_dispatch(dispatch_id)
        try:
            updated = self.store.fail_follow_up(dispatch_id, cleaned_error)
        except StoreClaimRejected as failure:
            raise OutreachError(str(failure)) from failure
        self.database.audit(
            None,
            "outreach.follow_up_failed",
            "delivery",
            {
                "contact_id": dispatch["contact_id"],
                "dispatch_id": dispatch_id,
                "reason": cleaned_error,
                "status": OutreachStatus.REVIEW_REQUIRED.value,
            },
        )
        return updated

    def recover_interrupted_follow_ups(self) -> list[str]:
        dispatch_ids = self.store.recover_interrupted()
        for dispatch_id in dispatch_ids:
            self.database.audit(
                None,
                "outreach.follow_up_interrupted",
                "control-plane",
                {
                    "dispatch_id": dispatch_id,
                    "status": OutreachStatus.REVIEW_REQUIRED.value,
                },
            )
        return dispatch_ids

    def record_reply(self, contact_id: str, message_ref: str) -> dict[str, Any]:
        cleaned_ref = message_ref.strip()
        if not cleaned_ref:
            raise ValueError("reply message reference is required")
        updated = self.store.stop(
            contact_id, OutreachStatus.REPLIED.value, cleaned_ref
        )
        self.database.audit(
            None,
            "outreach.reply_recorded",
            "human",
            {"contact_id": contact_id, "message_ref": cleaned_ref},
        )
        return updated

    def opt_out(self, contact_id: str, evidence_ref: str | None = None) -> dict[str, Any]:
        cleaned_ref = evidence_ref.strip() if evidence_ref else None
        updated = self.store.stop(
            contact_id, OutreachStatus.OPTED_OUT.value, cleaned_ref
        )
        self.database.audit(
            None,
            "outreach.opted_out",
            "human",
            {"contact_id": contact_id, "evidence_ref": cleaned_ref},
        )
        return updated

    def _next_due(
        self, initial_sent_at: datetime, follow_up_count: int
    ) -> datetime | None:
        if follow_up_count >= self.policy.max_follow_ups:
            return None
        delay_days = self.policy.follow_up_delays_days[follow_up_count]
        return initial_sent_at + timedelta(days=delay_days)

    @staticmethod
    def _utc_day_bounds(at: datetime) -> tuple[datetime, datetime]:
        day_start = at.astimezone(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return day_start, day_start + timedelta(days=1)

    def _dispatches_claimed_today(self, at: datetime) -> int:
        day_start, day_end = self._utc_day_bounds(at)
        return self.store.dispatches_claimed_between(
            format_timestamp(day_start), format_timestamp(day_end)
        )
