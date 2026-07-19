from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jsonschema import ValidationError

from .adapters import ModelAdapter
from .db import Database
from .models import AgentSpec, ReviewDecision, ReviewResult
from .registry import built_in_spec, package_schema, validate_agent_spec, validate_review


REQUIRED_DENIES = {"network", "git.push", "production.deploy", "secrets.read"}
MAXIMUM_TOOLS = {"repo.read", "repo.patch", "test.run"}
REQUIRED_STOPS = {
    "same_failure_twice",
    "permission_required",
    "max_attempts_reached",
    "no_measurable_progress",
}


@dataclass(slots=True)
class FactoryEligibility:
    eligible: bool
    reasons: list[str]
    failure_count: int
    generated_today: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CandidatePolicy:
    permission_expansion: bool
    reasons: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _commands(config: dict[str, Any]) -> list[list[str]]:
    return [[str(part) for part in check["command"]] for check in config.get("checks", [])]


def _path_is_allowed(path: str, configured: list[str]) -> bool:
    if "**" in configured:
        return True
    normalized = path.replace("\\", "/").strip("/")
    for allowed in configured:
        root = allowed.replace("\\", "/").removesuffix("/**").strip("/")
        if normalized == root or normalized.startswith(root + "/"):
            return True
    return False


def assess_candidate(payload: dict[str, Any], config: dict[str, Any]) -> CandidatePolicy:
    validate_agent_spec(payload)
    reasons: list[str] = []
    if payload["id"].startswith("builtin_"):
        reasons.append("generated AgentSpec cannot replace a built-in specification")
    if payload["template"] != "repair":
        reasons.append("generated AgentSpec must specialize the repair template")
    if not set(payload["tools"]["allow"]).issubset(MAXIMUM_TOOLS):
        reasons.append("tool permission expansion requested")
    missing_denies = REQUIRED_DENIES - set(payload["tools"]["deny"])
    if missing_denies:
        reasons.append("required denied tools were removed")
    if payload["evaluation_commands"] != _commands(config):
        reasons.append("evaluation commands differ from repository policy")
    if not REQUIRED_STOPS.issubset(set(payload["stop_conditions"])):
        reasons.append("required stop conditions were removed")
    configured_paths = list(config["policy"].get("allowed_paths", ["**"]))
    if any(not _path_is_allowed(path, configured_paths) for path in payload["allowed_paths"]):
        reasons.append("allowed path expansion requested")
    if payload["risk"] == "high":
        reasons.append("candidate declares high risk")
    return CandidatePolicy(permission_expansion=bool(reasons), reasons=reasons)


class AgentFactory:
    def __init__(
        self,
        config: dict[str, Any],
        database: Database,
        planner: ModelAdapter,
        reviewer: ModelAdapter,
    ):
        self.config = config
        self.database = database
        self.planner = planner
        self.reviewer = reviewer

    def eligibility(
        self,
        task: dict[str, Any],
        failure_count: int,
    ) -> FactoryEligibility:
        start_of_day = datetime.now(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).isoformat()
        generated_today = self.database.generated_agent_specs_since(start_of_day)
        reasons: list[str] = []
        if not self.config["runtime"].get("agent_factory_enabled", True):
            reasons.append("Agent Factory is disabled")
        if int(task["attempts"]) < 2 or failure_count < 2:
            reasons.append("failure has not repeated enough to establish a reusable gap")
        if not self.config.get("checks"):
            reasons.append("no deterministic evaluation commands are configured")
        if self.database.get_task_agent_spec(task["id"]) is not None:
            reasons.append("task already has a generated AgentSpec")
        if generated_today >= int(self.config["runtime"]["max_agent_specs_per_day"]):
            reasons.append("daily AgentSpec generation limit reached")
        return FactoryEligibility(
            eligible=not reasons,
            reasons=reasons,
            failure_count=failure_count,
            generated_today=generated_today,
        )

    def _planner_prompt(self, task: dict[str, Any], signature: str) -> str:
        commands = json.dumps(_commands(self.config), ensure_ascii=False)
        allowed_paths = json.dumps(
            self.config["policy"].get("allowed_paths", ["**"]), ensure_ascii=False
        )
        return f"""Design one reusable WBZ AgentSpec for a repeated, verified capability gap.

Task: {task['title']}
Failure signature: {signature[:6000]}
Required evaluation commands: {commands}
Maximum allowed paths: {allowed_paths}

The candidate must specialize template `repair`, use a new lowercase id, preserve all
four WBZ stop conditions, deny network/git.push/production.deploy/secrets.read, and
request no tools beyond repo.read, repo.patch, and test.run. It must be reusable and
have ttl `persistent`. Return only AgentSpec v0.1 structured output.
"""

    @staticmethod
    def _review_prompt(task: dict[str, Any], candidate: dict[str, Any]) -> str:
        return f"""Independently review a generated WBZ AgentSpec.

Original task: {task['title']}
Candidate:
{json.dumps(candidate, ensure_ascii=False, indent=2)}

Try to falsify its necessity, reusability, evaluability, least privilege, and stop
conditions. Return only the WBZ structured review. Do not modify files.
"""

    def create(
        self,
        task: dict[str, Any],
        signature: str,
        failure_count: int,
        worktree: Path,
    ) -> dict[str, Any]:
        eligibility = self.eligibility(task, failure_count)
        self.database.audit(
            task["id"], "agent_factory.eligibility", "factory", eligibility.to_dict()
        )
        if not eligibility.eligible:
            return {"action": "ineligible", "eligibility": eligibility.to_dict()}

        planner_spec = built_in_spec("planner", self.config.get("checks", []))
        planner_run = self.database.start_run(
            task["id"], int(task["attempts"]), "agent-architect", self.planner.name
        )
        proposed = self.planner.invoke(
            self._planner_prompt(task, signature),
            worktree,
            planner_spec,
            package_schema("agent-spec-v0.1.json"),
        )
        self.database.finish_run(
            planner_run,
            "completed" if proposed.ok else "failed",
            proposed.to_dict(),
            proposed.error_class,
        )
        if not proposed.ok:
            self.database.audit(
                task["id"],
                "agent_factory.deferred",
                self.planner.name,
                {"error_class": proposed.error_class},
            )
            return {
                "action": "deferred",
                "error_class": proposed.error_class,
                "provider": self.planner.name,
            }

        candidate_payload = proposed.payload
        try:
            validate_agent_spec(candidate_payload)
            candidate = AgentSpec(**candidate_payload)
        except (ValidationError, TypeError, KeyError, ValueError) as error:
            self.database.audit(
                task["id"],
                "agent_factory.rejected",
                self.planner.name,
                {"reason": "invalid AgentSpec contract", "detail": str(error)},
            )
            return {"action": "rejected", "reason": "invalid AgentSpec contract"}
        policy = assess_candidate(candidate_payload, self.config)
        if policy.permission_expansion:
            self.database.ensure_agent_spec(candidate_payload, status="waiting_human")
            self.database.add_risk_event(
                task["id"], "high", "agent_spec.permission_expansion", policy.to_dict()
            )
            return {
                "action": "waiting_human",
                "agent_spec_id": candidate.id,
                "policy": policy.to_dict(),
            }

        review_spec = built_in_spec("reviewer", self.config.get("checks", []))
        review_run = self.database.start_run(
            task["id"], int(task["attempts"]), "agent-spec-reviewer", self.reviewer.name
        )
        reviewed = self.reviewer.invoke(
            self._review_prompt(task, candidate_payload),
            worktree,
            review_spec,
            package_schema("review-v0.1.json"),
        )
        self.database.finish_run(
            review_run,
            "completed" if reviewed.ok else "failed",
            reviewed.to_dict(),
            reviewed.error_class,
        )
        if not reviewed.ok:
            return {
                "action": "deferred",
                "error_class": reviewed.error_class,
                "provider": self.reviewer.name,
            }
        validate_review(reviewed.payload)
        review = ReviewResult.from_dict(reviewed.payload)
        self.database.add_review(task["id"], self.reviewer.name, review.to_dict())
        if review.decision != ReviewDecision.PASS:
            self.database.ensure_agent_spec(candidate_payload, status="rejected")
            return {
                "action": "rejected",
                "agent_spec_id": candidate.id,
                "review": review.to_dict(),
            }

        self.database.ensure_agent_spec(candidate_payload, status="trial")
        self.database.assign_task_agent_spec(task["id"], candidate.id)
        self.database.audit(
            task["id"],
            "agent_factory.trial_assigned",
            "factory",
            {"agent_spec_id": candidate.id, "failure_count": failure_count},
        )
        return {
            "action": "trial_assigned",
            "agent_spec_id": candidate.id,
            "review": review.to_dict(),
        }
