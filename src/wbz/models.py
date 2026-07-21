from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class TaskState(StrEnum):
    QUEUED = "queued"
    PLANNING = "planning"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    REVIEWING = "reviewing"
    COMPLETED = "completed"
    WAITING_CAPACITY = "waiting_capacity"
    WAITING_HUMAN = "waiting_human"
    QUARANTINED = "quarantined"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATES = {
    TaskState.COMPLETED,
    TaskState.QUARANTINED,
    TaskState.FAILED,
    TaskState.CANCELLED,
}


ALLOWED_TRANSITIONS: dict[TaskState, set[TaskState]] = {
    TaskState.QUEUED: {TaskState.PLANNING, TaskState.CANCELLED},
    TaskState.PLANNING: {
        TaskState.EXECUTING,
        TaskState.WAITING_CAPACITY,
        TaskState.WAITING_HUMAN,
        TaskState.FAILED,
        TaskState.CANCELLED,
    },
    TaskState.EXECUTING: {
        TaskState.VERIFYING,
        TaskState.WAITING_CAPACITY,
        TaskState.WAITING_HUMAN,
        TaskState.QUARANTINED,
        TaskState.FAILED,
        TaskState.CANCELLED,
    },
    TaskState.VERIFYING: {
        TaskState.REVIEWING,
        TaskState.COMPLETED,
        TaskState.QUEUED,
        TaskState.WAITING_HUMAN,
        TaskState.QUARANTINED,
        TaskState.FAILED,
        TaskState.CANCELLED,
    },
    TaskState.REVIEWING: {
        TaskState.COMPLETED,
        TaskState.QUEUED,
        TaskState.WAITING_CAPACITY,
        TaskState.WAITING_HUMAN,
        TaskState.QUARANTINED,
        TaskState.FAILED,
        TaskState.CANCELLED,
    },
    TaskState.WAITING_CAPACITY: {TaskState.QUEUED, TaskState.CANCELLED},
    TaskState.WAITING_HUMAN: {TaskState.QUEUED, TaskState.CANCELLED},
    TaskState.QUARANTINED: {TaskState.QUEUED, TaskState.CANCELLED},
    TaskState.COMPLETED: set(),
    TaskState.FAILED: {TaskState.QUEUED, TaskState.CANCELLED},
    TaskState.CANCELLED: set(),
}


def assert_transition(current: TaskState | str, target: TaskState | str) -> None:
    current_state = TaskState(current)
    target_state = TaskState(target)
    if target_state not in ALLOWED_TRANSITIONS[current_state]:
        raise ValueError(f"invalid task transition: {current_state} -> {target_state}")


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ReviewDecision(StrEnum):
    PASS = "pass"
    REVISE = "revise"
    BLOCK = "block"


@dataclass(slots=True)
class AgentSpec:
    id: str
    template: str
    purpose: str
    inputs: list[str]
    outputs: list[str]
    allowed_paths: list[str]
    tools: dict[str, list[str]]
    evaluation_commands: list[list[str]]
    stop_conditions: list[str]
    risk: str
    ttl: str = "single_task"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CheckResult:
    name: str
    command: list[str]
    passed: bool
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AdapterResult:
    provider: str
    ok: bool
    payload: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    error_class: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PolicyDecision:
    risk: RiskLevel
    reasons: list[str]
    changed_files: list[str]
    changed_lines: int
    forbidden_matches: list[str]
    outside_allowed_paths: list[str]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["risk"] = self.risk.value
        return data


@dataclass(slots=True)
class ReviewResult:
    decision: ReviewDecision
    critical_issues: list[str]
    evidence: list[str]
    required_actions: list[str]
    residual_risks: list[str]

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ReviewResult":
        return cls(
            decision=ReviewDecision(payload["decision"]),
            critical_issues=list(payload.get("critical_issues", [])),
            evidence=list(payload.get("evidence", [])),
            required_actions=list(payload.get("required_actions", [])),
            residual_risks=list(payload.get("residual_risks", [])),
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["decision"] = self.decision.value
        return data
