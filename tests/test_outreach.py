from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wbz.db import Database
from wbz.outreach import (
    DailySendCapReached,
    FollowUpNotDue,
    OutreachDisabled,
    OutreachError,
    OutreachPolicy,
    OutreachScheduler,
)


INITIAL_SENT_AT = datetime(2026, 1, 1, 9, tzinfo=UTC)
FIRST_DUE_AT = "2026-01-08T09:00:00Z"
SECOND_DUE_AT = "2026-01-22T09:00:00Z"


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


def claim(
    outreach: OutreachScheduler,
    contact_id: object,
    claimed_at: str = FIRST_DUE_AT,
) -> dict[str, object]:
    result = outreach.claim_follow_up(str(contact_id), claimed_at)
    return result["dispatch"]


def test_follow_ups_use_bounded_offsets_from_the_initial_message(
    tmp_path: Path,
) -> None:
    outreach = scheduler(tmp_path)
    contact = register(outreach)

    assert outreach.due_contacts("2026-01-08T08:59:59+00:00") == []
    assert [item["id"] for item in outreach.due_contacts(FIRST_DUE_AT)] == [
        contact["id"]
    ]

    first_dispatch = claim(outreach, contact["id"])
    assert outreach.due_contacts(FIRST_DUE_AT) == []
    first = outreach.record_follow_up(
        str(first_dispatch["id"]),
        "gmail-message:follow-up-1",
        FIRST_DUE_AT,
    )
    assert first["follow_up_count"] == 1
    assert first["next_due_at"] == "2026-01-22T09:00:00+00:00"

    second_dispatch = claim(outreach, contact["id"], SECOND_DUE_AT)
    second = outreach.record_follow_up(
        str(second_dispatch["id"]),
        "gmail-message:follow-up-2",
        SECOND_DUE_AT,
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

    reply = outreach.record_reply(str(replied["id"]), "gmail-message:reply")
    stopped = outreach.opt_out(str(opted_out["id"]), "gmail-message:opt-out")

    assert reply["status"] == "replied"
    assert reply["next_due_at"] is None
    assert stopped["status"] == "opted_out"
    assert stopped["next_due_at"] is None
    assert outreach.due_contacts("2026-12-31T00:00:00Z") == []


def test_disabled_policy_and_daily_cap_prevent_claims(tmp_path: Path) -> None:
    disabled = scheduler(tmp_path / "disabled", enabled=False)
    disabled_contact = register(disabled)
    with pytest.raises(OutreachDisabled):
        disabled.due_contacts(FIRST_DUE_AT)
    with pytest.raises(OutreachDisabled):
        disabled.claim_follow_up(str(disabled_contact["id"]), FIRST_DUE_AT)

    capped = scheduler(tmp_path / "capped", daily_send_cap=1)
    first = register(capped)
    second = register(
        capped,
        email="second@example.com",
        message_ref="gmail-message:second-initial",
    )
    assert len(capped.due_contacts(FIRST_DUE_AT)) == 1

    claim(capped, first["id"])

    assert capped.due_contacts("2026-01-08T10:00:00Z") == []
    with pytest.raises(DailySendCapReached):
        capped.claim_follow_up(str(second["id"]), "2026-01-08T10:00:00Z")


def test_early_and_duplicate_delivery_records_are_safe(tmp_path: Path) -> None:
    outreach = scheduler(tmp_path)
    contact = register(outreach)
    with pytest.raises(FollowUpNotDue):
        outreach.claim_follow_up(
            str(contact["id"]),
            "2026-01-07T09:00:00Z",
        )

    first_dispatch = claim(outreach, contact["id"])
    with pytest.raises(OutreachError, match="cannot predate"):
        outreach.record_follow_up(
            str(first_dispatch["id"]),
            "gmail-message:predates-claim",
            "2026-01-08T08:59:59Z",
        )
    first = outreach.record_follow_up(
        str(first_dispatch["id"]),
        "gmail-message:follow-up-1",
        FIRST_DUE_AT,
    )
    duplicate = outreach.record_follow_up(
        str(first_dispatch["id"]),
        "gmail-message:follow-up-1",
        "2026-02-01T09:00:00Z",
    )
    assert duplicate["follow_up_count"] == first["follow_up_count"] == 1

    second_dispatch = claim(outreach, contact["id"], SECOND_DUE_AT)
    with pytest.raises(OutreachError, match="another dispatch"):
        outreach.record_follow_up(
            str(second_dispatch["id"]),
            "gmail-message:follow-up-1",
            SECOND_DUE_AT,
        )


def test_interrupted_claim_requires_review_after_restart(tmp_path: Path) -> None:
    database_path = tmp_path / "state.db"
    first_scheduler = OutreachScheduler(Database(database_path), policy())
    contact = register(first_scheduler)
    dispatch = claim(first_scheduler, contact["id"])

    reopened = OutreachScheduler(Database(database_path), policy())
    assert reopened.due_contacts("2026-01-09T09:00:00Z") == []
    assert reopened.recover_interrupted_follow_ups() == [dispatch["id"]]

    recovered_contact = reopened.store.get_contact(str(contact["id"]))
    recovered_dispatch = reopened.store.get_dispatch(str(dispatch["id"]))
    assert recovered_contact["status"] == "review_required"
    assert recovered_contact["next_due_at"] is None
    assert recovered_dispatch["status"] == "interrupted"
    assert reopened.due_contacts("2026-12-31T00:00:00Z") == []
    assert any(
        event["event_type"] == "outreach.follow_up_interrupted"
        for event in reopened.database.list_audit_events()
    )


def test_concurrent_workers_cannot_claim_the_same_contact(tmp_path: Path) -> None:
    database_path = tmp_path / "state.db"
    first_worker = OutreachScheduler(Database(database_path), policy())
    second_worker = OutreachScheduler(Database(database_path), policy())
    contact = register(first_worker)

    def attempt(worker: OutreachScheduler) -> object:
        try:
            return worker.claim_follow_up(str(contact["id"]), FIRST_DUE_AT)
        except OutreachError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(attempt, (first_worker, second_worker)))

    assert sum(isinstance(outcome, dict) for outcome in outcomes) == 1
    assert sum(isinstance(outcome, OutreachError) for outcome in outcomes) == 1
    assert len(first_worker.list_dispatches()) == 1
    assert first_worker.store.get_contact(str(contact["id"]))["status"] == "attempting"


def test_failed_delivery_stops_automatic_retries(tmp_path: Path) -> None:
    outreach = scheduler(tmp_path)
    contact = register(outreach)
    dispatch = claim(outreach, contact["id"])

    failed = outreach.fail_follow_up(
        str(dispatch["id"]), "delivery outcome could not be confirmed"
    )

    assert failed["status"] == "review_required"
    assert failed["next_due_at"] is None
    assert outreach.store.get_dispatch(str(dispatch["id"]))["status"] == "failed"
    assert outreach.due_contacts("2026-12-31T00:00:00Z") == []


def test_reply_during_delivery_cancels_the_claim(tmp_path: Path) -> None:
    outreach = scheduler(tmp_path)
    contact = register(outreach)
    dispatch = claim(outreach, contact["id"])

    replied = outreach.record_reply(str(contact["id"]), "gmail-message:reply")

    assert replied["status"] == "replied"
    assert outreach.store.get_dispatch(str(dispatch["id"]))["status"] == "cancelled"
    with pytest.raises(OutreachError, match="not attempting"):
        outreach.record_follow_up(
            str(dispatch["id"]),
            "gmail-message:late-follow-up",
            FIRST_DUE_AT,
        )


def test_cadence_and_audit_events_survive_restart(tmp_path: Path) -> None:
    database_path = tmp_path / "state.db"
    first_scheduler = OutreachScheduler(Database(database_path), policy())
    contact = register(first_scheduler)

    reopened = OutreachScheduler(Database(database_path), policy())
    due = reopened.due_contacts(FIRST_DUE_AT)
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
