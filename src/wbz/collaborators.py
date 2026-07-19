from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from typing import Any, Callable

from .db import Database


REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
USERNAME_PATTERN = re.compile(r"^(?!-)(?!.*--)[A-Za-z0-9-]{1,39}(?<!-)$")
CONSENT_EVIDENCE_PATTERN = re.compile(
    r"^(?:gmail-message:[A-Za-z0-9_-]{4,200}|"
    r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/"
    r"(?:issues|discussions)/[0-9]+(?:#issuecomment-[0-9]+)?)$"
)


@dataclass(frozen=True, slots=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


Runner = Callable[[list[str], str | None], CommandResult]


def subprocess_runner(arguments: list[str], input_text: str | None = None) -> CommandResult:
    result = subprocess.run(
        arguments,
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
        encoding="utf-8",
        errors="replace",
    )
    return CommandResult(result.returncode, result.stdout, result.stderr)


class CollaboratorPolicyError(ValueError):
    """Raised before an invitation when the bounded collaboration policy rejects it."""


class GitHubCollaboratorInviter:
    """Invite explicitly consenting contributors with GitHub's read-only role.

    The caller supplies an opaque reference to the consent evidence. WBZ intentionally
    stores the reference, not a copy of private correspondence.
    """

    def __init__(
        self,
        config: dict[str, Any],
        database: Database,
        runner: Runner = subprocess_runner,
    ) -> None:
        self.config = config["collaboration"]
        self.database = database
        self.runner = runner

    def invite(
        self,
        repository: str,
        username: str,
        consent_evidence: str,
    ) -> dict[str, Any]:
        repository = repository.strip()
        username = username.strip()
        consent_evidence = consent_evidence.strip()
        self._validate(repository, username, consent_evidence)

        existing = self.database.get_collaborator_invitation(repository, username)
        if existing:
            if existing["status"] in {"invited", "already_collaborator"}:
                self.database.audit(
                    None,
                    "collaborator.invite_reused",
                    "control-plane",
                    {
                        "repository": repository,
                        "username": username,
                        "permission": "pull",
                        "invitation_id": existing["id"],
                    },
                )
                return existing
            self._block(
                repository,
                username,
                "a prior invitation attempt requires human review before retry",
            )

        if self.database.count_collaborator_invitations_today() >= int(
            self.config["max_invites_per_day"]
        ):
            self._block(repository, username, "daily invitation limit reached")

        repository_result = self.runner(["gh", "api", f"repos/{repository}"], None)
        if repository_result.returncode != 0:
            self._fail(
                repository,
                username,
                consent_evidence,
                "repository_check_failed",
                repository_result.stderr or repository_result.stdout,
            )
        try:
            repository_payload = json.loads(repository_result.stdout)
        except json.JSONDecodeError as error:
            self._fail(
                repository,
                username,
                consent_evidence,
                "repository_response_invalid",
                str(error),
            )
        if self.config["require_public_repository"] and repository_payload.get("private") is not False:
            self._block(repository, username, "only public repositories may auto-invite")

        invitation = self.database.record_collaborator_invitation(
            repository,
            username,
            "pull",
            consent_evidence,
            "attempting",
        )
        result = self.runner(
            [
                "gh",
                "api",
                "--method",
                "PUT",
                f"repos/{repository}/collaborators/{username}",
                "--input",
                "-",
            ],
            json.dumps({"permission": "pull"}),
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()[:500]
            self.database.update_collaborator_invitation(
                invitation["id"], "failed", error_detail=detail
            )
            self.database.audit(
                None,
                "collaborator.invite_failed",
                "github",
                {
                    "repository": repository,
                    "username": username,
                    "permission": "pull",
                    "invitation_id": invitation["id"],
                    "error": detail,
                },
            )
            raise RuntimeError(detail or "GitHub collaborator invitation failed")

        github_invitation_id: str | None = None
        status = "already_collaborator"
        if result.stdout.strip():
            try:
                payload = json.loads(result.stdout)
            except json.JSONDecodeError as error:
                self.database.update_collaborator_invitation(
                    invitation["id"], "failed", error_detail=str(error)
                )
                self.database.audit(
                    None,
                    "collaborator.invite_failed",
                    "github",
                    {
                        "repository": repository,
                        "username": username,
                        "permission": "pull",
                        "invitation_id": invitation["id"],
                        "code": "invitation_response_invalid",
                        "error": str(error),
                    },
                )
                raise RuntimeError("GitHub returned an invalid invitation response") from error
            if payload.get("id") is not None:
                github_invitation_id = str(payload["id"])
                status = "invited"

        updated = self.database.update_collaborator_invitation(
            invitation["id"],
            status,
            github_invitation_id=github_invitation_id,
        )
        self.database.audit(
            None,
            "collaborator.invited",
            "github",
            {
                "repository": repository,
                "username": username,
                "permission": "pull",
                "status": status,
                "invitation_id": invitation["id"],
                "github_invitation_id": github_invitation_id,
                "consent_evidence": consent_evidence,
            },
        )
        return updated

    def _validate(self, repository: str, username: str, consent_evidence: str) -> None:
        if not self.config["auto_invite_enabled"]:
            self._block(repository, username, "automatic invitations are disabled")
        if not REPOSITORY_PATTERN.fullmatch(repository):
            self._block(repository, username, "repository must use owner/name format")
        if repository.casefold() not in {
            item.casefold() for item in self.config["allowed_repositories"]
        }:
            self._block(repository, username, "repository is not allowlisted")
        if not USERNAME_PATTERN.fullmatch(username):
            self._block(repository, username, "invalid GitHub username")
        if not CONSENT_EVIDENCE_PATTERN.fullmatch(consent_evidence):
            self._block(
                repository,
                username,
                "consent evidence must be a Gmail message reference or public GitHub opt-in URL",
            )
        if self.config["permission"] != "pull":
            self._block(repository, username, "automatic invitations are limited to pull permission")

    def _block(self, repository: str, username: str, reason: str) -> None:
        self.database.audit(
            None,
            "collaborator.invite_blocked",
            "policy",
            {"repository": repository, "username": username, "reason": reason},
        )
        raise CollaboratorPolicyError(reason)

    def _fail(
        self,
        repository: str,
        username: str,
        consent_evidence: str,
        code: str,
        detail: str,
    ) -> None:
        invitation = self.database.record_collaborator_invitation(
            repository,
            username,
            "pull",
            consent_evidence,
            "failed",
            error_detail=detail[:500],
        )
        self.database.audit(
            None,
            "collaborator.invite_failed",
            "github",
            {
                "repository": repository,
                "username": username,
                "permission": "pull",
                "invitation_id": invitation["id"],
                "code": code,
                "error": detail[:500],
            },
        )
        raise RuntimeError(detail or code)
