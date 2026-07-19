import copy
import json
from pathlib import Path

import pytest

from wbz.collaborators import (
    CollaboratorPolicyError,
    CommandResult,
    GitHubCollaboratorInviter,
)
from wbz.config import DEFAULT_CONFIG
from wbz.db import Database


class FakeRunner:
    def __init__(self, *results: CommandResult):
        self.results = list(results)
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, arguments: list[str], input_text: str | None) -> CommandResult:
        self.calls.append((arguments, input_text))
        if not self.results:
            raise AssertionError(f"unexpected command: {arguments}")
        return self.results.pop(0)


def collaboration_config(**overrides: object) -> dict:
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["collaboration"].update(
        {
            "auto_invite_enabled": True,
            "allowed_repositories": ["yubnsbski/wbz"],
            **overrides,
        }
    )
    return config


def test_disabled_invitation_is_blocked_before_github(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    runner = FakeRunner()
    inviter = GitHubCollaboratorInviter(DEFAULT_CONFIG, database, runner)

    with pytest.raises(CollaboratorPolicyError, match="disabled"):
        inviter.invite("yubnsbski/wbz", "octocat", "gmail-message:disabled1")

    assert runner.calls == []
    assert database.list_audit_events()[0]["event_type"] == "collaborator.invite_blocked"


def test_explicit_consent_invites_with_pull_permission_and_audits(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    runner = FakeRunner(
        CommandResult(0, json.dumps({"private": False})),
        CommandResult(0, json.dumps({"id": 4201})),
    )
    inviter = GitHubCollaboratorInviter(collaboration_config(), database, runner)

    result = inviter.invite("yubnsbski/wbz", "octocat", "gmail-message:abc123")

    assert result["status"] == "invited"
    assert result["permission"] == "pull"
    assert result["github_invitation_id"] == "4201"
    assert runner.calls[1][0] == [
        "gh",
        "api",
        "--method",
        "PUT",
        "repos/yubnsbski/wbz/collaborators/octocat",
        "--input",
        "-",
    ]
    assert json.loads(runner.calls[1][1] or "{}") == {"permission": "pull"}
    event = database.list_audit_events()[0]
    assert event["event_type"] == "collaborator.invited"
    assert event["payload"]["consent_evidence"] == "gmail-message:abc123"


def test_consent_reference_is_required(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    runner = FakeRunner()
    inviter = GitHubCollaboratorInviter(collaboration_config(), database, runner)

    with pytest.raises(CollaboratorPolicyError, match="consent evidence"):
        inviter.invite("yubnsbski/wbz", "octocat", "  ")

    assert runner.calls == []


def test_private_repository_is_blocked_before_invitation(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    runner = FakeRunner(CommandResult(0, json.dumps({"private": True})))
    inviter = GitHubCollaboratorInviter(collaboration_config(), database, runner)

    with pytest.raises(CollaboratorPolicyError, match="public repositories"):
        inviter.invite(
            "yubnsbski/wbz",
            "octocat",
            "https://github.com/yubnsbski/wbz/issues/1#issuecomment-42",
        )

    assert len(runner.calls) == 1
    assert "--method" not in runner.calls[0][0]


def test_completed_invitation_is_idempotent(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    runner = FakeRunner(
        CommandResult(0, json.dumps({"private": False})),
        CommandResult(0, json.dumps({"id": 4201})),
    )
    inviter = GitHubCollaboratorInviter(collaboration_config(), database, runner)

    first = inviter.invite("yubnsbski/wbz", "octocat", "gmail-message:first1")
    second = inviter.invite("yubnsbski/wbz", "octocat", "gmail-message:second2")

    assert first["id"] == second["id"]
    assert len(runner.calls) == 2
    assert len(database.list_collaborator_invitations()) == 1
    assert database.list_audit_events()[0]["event_type"] == "collaborator.invite_reused"


def test_daily_limit_blocks_a_second_user(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    runner = FakeRunner(
        CommandResult(0, json.dumps({"private": False})),
        CommandResult(0, json.dumps({"id": 4201})),
    )
    inviter = GitHubCollaboratorInviter(
        collaboration_config(max_invites_per_day=1), database, runner
    )
    inviter.invite("yubnsbski/wbz", "octocat", "gmail-message:first1")

    with pytest.raises(CollaboratorPolicyError, match="daily invitation limit"):
        inviter.invite("yubnsbski/wbz", "hubot", "gmail-message:second2")

    assert len(runner.calls) == 2


def test_failed_attempt_still_consumes_daily_limit(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    runner = FakeRunner(
        CommandResult(0, json.dumps({"private": False})),
        CommandResult(1, stderr="invitation rejected"),
    )
    inviter = GitHubCollaboratorInviter(
        collaboration_config(max_invites_per_day=1), database, runner
    )

    with pytest.raises(RuntimeError, match="invitation rejected"):
        inviter.invite("yubnsbski/wbz", "octocat", "gmail-message:first1")
    with pytest.raises(CollaboratorPolicyError, match="daily invitation limit"):
        inviter.invite("yubnsbski/wbz", "hubot", "gmail-message:second2")

    assert len(runner.calls) == 2
    assert database.list_collaborator_invitations()[0]["status"] == "failed"
    event_types = [event["event_type"] for event in database.list_audit_events()]
    assert "collaborator.invite_failed" in event_types
    assert "collaborator.invite_blocked" in event_types


def test_failed_invitation_cannot_retry_same_user_automatically(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    runner = FakeRunner(
        CommandResult(0, json.dumps({"private": False})),
        CommandResult(1, stderr="invitation rejected"),
    )
    inviter = GitHubCollaboratorInviter(collaboration_config(), database, runner)

    with pytest.raises(RuntimeError, match="invitation rejected"):
        inviter.invite("yubnsbski/wbz", "octocat", "gmail-message:first1")
    with pytest.raises(CollaboratorPolicyError, match="human review"):
        inviter.invite("yubnsbski/wbz", "octocat", "gmail-message:second2")

    assert len(runner.calls) == 2
