from datetime import UTC, datetime
from pathlib import Path

import pytest

from wbz.db import Database
from wbz.outreach import (
    DailySendCapReached,
    FollowUpNotDue,
    OutreachDisabled,
    OutreachPolicy,
    OutreachScheduler,
)


INITIAL_SENT_AT = datetime(2026, 1, 1, 9, tzinfo=UTC)


def policy(
    *, enabled: bool = True, daily_send_cap: int = 3
) -> OutreachPolicy:
    return OutreachPolicy(
        enabled=enabled,
        max_follow_ups=2,
        follow_up_delays_days=(7, 21),
        daily_send_cap=daily_send_cap,
    )


def scheduler(
    tmp_path: Path, *, enabled: bool = True, daily_send_cap: int = 3
) -> OutreachScheduler:
    database = Database(tmp_path / "state.db")
    return OutreachScheduler(
        database,
        policy(enabled=enabled, daily_send_cap=daily_send_cap),
    )


def register(
    outreach: OutreachScheduler,
    *,
    email: str = "reviewer@example.com",
    message_ref: str = "gmail-message:initial",
) -> dict[str, object]:
    return outreach.register_contact(
        email=email,
        display_name="Independent Reviewer",
        initial_message_ref=message_ref,
        initial_sent_at=INITIAL_SENT_AT,
    )


def test_follow_ups_use_bounded_offsets_from_the_initial_message(
    tmp_path: Path,
) -> None:
    outreach = scheduler(tmp_path)
    contact = register(outreach)

    assert outreach.due_contacts("2026-01-08T08:59:59+00:00") == []
    assert [item["id"] for item in outreach.due_contacts("2026-01-08T09:00:00Z")] == [
        contact["id"]
    ]

    first = outreach.record_follow_up(
        str(contact["id"]),
        "gmail-message:follow-up-1",
        "2026-01-08T09:00:00Z",
    )
    assert first["follow_up_count"] == 1
    assert first["next_due_at"] == "2026-01-22T09:00:00+00:00"

    second = outreach.record_follow_up(
        str(contact["id"]),
        "gmail-message:follow-up-2",
        "2026-01-22T09:00:00Z",
    )
    assert second["follow_up_count"] == 2
    assert second["status"] == "exhausted"
    assert second["next_due_at"] is None
    assert outreach.due_contacts("2026-12-31T00:00:00Z") == []


def test_reply_and_opt_out_stop_future_follow_ups(tmp_path: Path) -> None:
    outreach = scheduler(tmp_path)
    replied = register(outreach)
    opted_out = register(
        outreach,
        email="other@example.com",
        message_ref="gmail-message:other-initial",
    )

    reply = outreach.record_reply(
        str(replied["id"]), "gmail-message:reply"
    )
    stopped = outreach.opt_out(
        str(opted_out["id"]), "gmail-message:opt-out"
    )

    assert reply["status"] == "replied"
    assert reply["next_due_at"] is None
    assert stopped["status"] == "opted_out"
    assert stopped["next_due_at"] is None
    assert outreach.due_contacts("2026-12-31T00:00:00Z") == []


def test_disabled_policy_and_daily_cap_prevent_dispatch(tmp_path: Path) -> None:
    disabled = scheduler(tmp_path / "disabled", enabled=False)
    register(disabled)
    with pytest.raises(OutreachDisabled):
        disabled.due_contacts("2026-01-08T09:00:00Z")

    capped = scheduler(tmp_path / "capped", daily_send_cap=1)
    first = register(capped)
    second = register(
        capped,
        email="second@example.com",
        message_ref="gmail-message:second-initial",
    )
    due = capped.due_contacts("2026-01-08T09:00:00Z")
    assert len(due) == 1
    capped.record_follow_up(
        str(first["id"]),
        "gmail-message:first-follow-up",
        "2026-01-08T09:00:00Z",
    )
    assert capped.due_contacts("2026-01-08T10:00:00Z") == []
    with pytest.raises(DailySendCapReached):
        capped.record_follow_up(
            str(second["id"]),
            "gmail-message:second-follow-up",
            "2026-01-08T10:00:00Z",
        )


def test_early_and_duplicate_follow_up_records_are_safe(tmp_path: Path) -> None:
    outreach = scheduler(tmp_path)
    contact = register(outreach)
    with pytest.raises(FollowUpNotDue):
        outreach.record_follow_up(
            str(contact["id"]),
            "gmail-message:too-early",
            "2026-01-07T09:00:00Z",
        )

    first = outreach.record_follow_up(
        str(contact["id"]),
        "gmail-message:follow-up-1",
        "2026-01-08T09:00:00Z",
    )
    duplicate = outreach.record_follow_up(
        str(contact["id"]),
        "gmail-message:follow-up-1",
        "2026-02-01T09:00:00Z",
    )
    assert duplicate["follow_up_count"] == first["follow_up_count"] == 1


def test_cadence_and_audit_events_survive_restart(tmp_path: Path) -> None:
    database_path = tmp_path / "state.db"
    first_scheduler = OutreachScheduler(Database(database_path), policy())
    contact = register(first_scheduler)

    reopened = OutreachScheduler(Database(database_path), policy())
    due = reopened.due_contacts("2026-01-08T09:00:00Z")
    assert [item["id"] for item in due] == [contact["id"]]
    assert any(
        event["event_type"] == "outreach.contact_registered"
        for event in reopened.database.list_audit_events()
    )


def test_zero_follow_up_policy_exhausts_contact_immediately(tmp_path: Path) -> None:
    no_follow_ups = OutreachScheduler(
        Database(tmp_path / "state.db"),
        OutreachPolicy(
            enabled=True,
            max_follow_ups=0,
            follow_up_delays_days=(),
            daily_send_cap=1,
        ),
    )
    contact = register(no_follow_ups)

    assert contact["status"] == "exhausted"
    assert contact["next_due_at"] is None
    assert no_follow_ups.due_contacts("2026-12-31T00:00:00Z") == []
