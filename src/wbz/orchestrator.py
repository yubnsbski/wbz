from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .adapters import FakeAdapter, ModelAdapter, build_adapters
from .db import Database
from .factory import AgentFactory
from .models import AgentSpec, CheckResult, ReviewDecision, ReviewResult, TaskState
from .policy import inspect_changes, route_for_risk
from .registry import built_in_spec, package_schema, validate_review
from .worktree import WorktreeManager


class Orchestrator:
    def __init__(
        self,
        config: dict[str, Any],
        database: Database,
        worktrees: WorktreeManager,
        adapters: dict[str, ModelAdapter] | None = None,
    ):
        self.config = config
        self.database = database
        self.worktrees = worktrees
        self.adapters = adapters or build_adapters(config)

    def submit(self, statement: str, repository: str | Path) -> dict[str, Any]:
        repository_path = self.worktrees.repository_root(repository)
        goal = self.database.create_goal(statement, str(repository_path))
        task = self.database.create_task(goal["id"], statement, str(repository_path))
        return {"goal": goal, "task": task}

    def _adapter(self, role: str) -> ModelAdapter:
        provider = self.config["models"][role]
        if provider == "codex" and role == "builder":
            provider = "codex-builder"
        try:
            return self.adapters[provider]
        except KeyError as error:
            raise ValueError(f"unknown {role} adapter: {provider}") from error

    def _run_checks(self, worktree: Path) -> list[CheckResult]:
        results: list[CheckResult] = []
        for check in self.config.get("checks", []):
            command = [str(value) for value in check["command"]]
            if command and command[0].lower() in {"python", "python3", "py"}:
                command[0] = sys.executable
            started = time.monotonic()
            try:
                completed = subprocess.run(
                    command,
                    cwd=worktree,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=int(check.get("timeout_seconds", 300)),
                    encoding="utf-8",
                    errors="replace",
                )
            except subprocess.TimeoutExpired as error:
                stdout = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
                stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
                results.append(
                    CheckResult(
                        name=check["name"],
                        command=command,
                        passed=False,
                        exit_code=124,
                        stdout=stdout[-12000:],
                        stderr=(stderr + "\ncheck timed out")[-12000:],
                        duration_seconds=round(time.monotonic() - started, 3),
                    )
                )
                continue
            results.append(
                CheckResult(
                    name=check["name"],
                    command=command,
                    passed=completed.returncode == 0,
                    exit_code=completed.returncode,
                    stdout=completed.stdout[-12000:],
                    stderr=completed.stderr[-12000:],
                    duration_seconds=round(time.monotonic() - started, 3),
                )
            )
        return results

    @staticmethod
    def _failure_signature(checks: list[CheckResult]) -> str:
        failures = [
            {"name": check.name, "exit_code": check.exit_code, "stderr": check.stderr[-2000:]}
            for check in checks
            if not check.passed
        ]
        return json.dumps(failures, sort_keys=True)

    def _builder_prompt(self, task: dict[str, Any], spec: AgentSpec) -> str:
        agent_contract = json.dumps(spec.to_dict(), ensure_ascii=False, indent=2)
        return f"""You are the WBZ builder for one bounded task.

Goal: {task['title']}

Assigned AgentSpec:
{agent_contract}

Rules:
- Work only inside the current Git worktree.
- Make the smallest change that satisfies the goal.
- Do not push, deploy, access secrets, or use the network.
- Run the repository's configured checks when useful.
- Do not edit WBZ policy, audit data, or the constitution.
- Stop when the task is verifiable or when permission is required.

Return the required structured result with a concise summary, whether files changed,
and concrete evidence. The control plane decides success; you do not.
"""

    def _review_prompt(
        self,
        task: dict[str, Any],
        diff: str,
        checks: list[CheckResult],
        policy: dict[str, Any],
    ) -> str:
        evidence = json.dumps([check.to_dict() for check in checks], indent=2)
        policy_json = json.dumps(policy, indent=2)
        return f"""You are an independent WBZ reviewer. You did not create this change.

Goal:
{task['title']}

Policy decision:
{policy_json}

Deterministic check evidence:
{evidence}

Repository diff:
{diff[:50000]}

Attempt to falsify correctness, safety, simplicity, and scope. Do not modify files.
Return only the required structured review. Use pass, revise, or block.
"""

    def _retry_or_quarantine(self, task: dict[str, Any], signature: str, actor: str) -> dict[str, Any]:
        attempts = int(task["attempts"])
        max_attempts = int(self.config["runtime"]["max_attempts"])
        repeated = bool(task.get("last_error") and task["last_error"] == signature)
        pattern = self.database.record_failure_pattern(task["id"], signature)
        if repeated and attempts >= 2 and attempts < max_attempts:
            factory = AgentFactory(
                self.config,
                self.database,
                self._adapter("planner"),
                self._adapter("reviewer"),
            )
            outcome = factory.create(
                task,
                signature,
                int(pattern["occurrences"]),
                Path(task["worktree_path"]),
            )
            if outcome["action"] == "trial_assigned":
                return self.database.transition(
                    task["id"],
                    TaskState.QUEUED,
                    "factory",
                    outcome,
                    last_error=signature,
                )
            if outcome["action"] == "waiting_human":
                return self.database.transition(
                    task["id"],
                    TaskState.WAITING_HUMAN,
                    "factory",
                    outcome,
                    last_error=signature,
                )
        if attempts >= max_attempts or (repeated and attempts >= 2):
            return self.database.transition(
                task["id"],
                TaskState.QUARANTINED,
                actor,
                {
                    "reason": "retry bound reached",
                    "repeated": repeated,
                    "failure_occurrences": pattern["occurrences"],
                },
                last_error=signature,
            )
        return self.database.transition(
            task["id"],
            TaskState.QUEUED,
            actor,
            {"reason": "bounded retry"},
            last_error=signature,
        )

    def _handle_adapter_failure(
        self, task: dict[str, Any], result: Any, role: str
    ) -> dict[str, Any]:
        state = TaskState(task["state"])
        if result.error_class == "capacity":
            retry_at = datetime.now(UTC) + timedelta(
                seconds=int(self.config["runtime"]["capacity_retry_seconds"])
            )
            return self.database.transition(
                task["id"],
                TaskState.WAITING_CAPACITY,
                result.provider,
                {"role": role, "error_class": result.error_class},
                available_at=retry_at.isoformat(),
                last_error=result.stderr[-4000:],
            )
        if result.error_class in {"auth", "policy", "unavailable"}:
            self.database.add_risk_event(
                task["id"], "high", f"model.{result.error_class}", {"role": role}
            )
            return self.database.transition(
                task["id"],
                TaskState.WAITING_HUMAN,
                result.provider,
                {"role": role, "error_class": result.error_class},
                last_error=result.stderr[-4000:],
            )
        if state == TaskState.EXECUTING:
            self.database.transition(
                task["id"], TaskState.FAILED, result.provider, {"role": role}
            )
        elif state == TaskState.REVIEWING:
            self.database.transition(
                task["id"], TaskState.FAILED, result.provider, {"role": role}
            )
        failed = self.database.get_task(task["id"])
        return self._retry_or_quarantine(failed, result.stderr[-4000:] or "adapter failure", result.provider)

    def run_once(self) -> dict[str, Any] | None:
        if self.database.get_control_mode() != "running":
            return None
        task = self.database.next_runnable_task()
        if task is None:
            return None
        if task["state"] == TaskState.WAITING_CAPACITY.value:
            task = self.database.transition(task["id"], TaskState.QUEUED, "scheduler")

        task = self.database.transition(task["id"], TaskState.PLANNING, "control-plane")
        attempts = self.database.increment_attempts(task["id"])
        assigned = self.database.get_task_agent_spec(task["id"])
        trial_spec = bool(assigned and assigned["status"] == "trial")
        if assigned is not None:
            spec = AgentSpec(**assigned["spec"])
            template = spec.template
            capability_name = spec.id
        else:
            template = "repair" if attempts > 1 else "builder"
            spec = built_in_spec(template, self.config.get("checks", []))
            capability_name = template
            self.database.ensure_agent_spec(spec.to_dict(), status="verified")
            capability = self.database.find_capability(template)
            if capability is None:
                self.database.ensure_capability(
                    spec.id,
                    template,
                    ["built-in AgentSpec v0.1", "schema validated"],
                )
                self.database.audit(
                    task["id"],
                    "capability.registered",
                    "registry",
                    {"name": template, "agent_spec_id": spec.id},
                )
            else:
                self.database.audit(
                    task["id"],
                    "capability.reused",
                    "registry",
                    {"name": template, "agent_spec_id": capability["agent_spec_id"]},
                )

        if task.get("worktree_path"):
            worktree = Path(task["worktree_path"])
            branch = task["branch_name"]
        else:
            created = self.worktrees.create(task["repository_path"], task["id"])
            worktree = created.path
            branch = created.branch

        builder = self._adapter("builder")
        task = self.database.transition(
            task["id"],
            TaskState.EXECUTING,
            "control-plane",
            {"template": template},
            attempts=attempts,
            worktree_path=str(worktree),
            branch_name=branch,
            adapter=builder.name,
        )
        run_id = self.database.start_run(task["id"], attempts, template, builder.name)
        result = builder.invoke(self._builder_prompt(task, spec), worktree, spec)
        self.database.finish_run(
            run_id,
            "completed" if result.ok else "failed",
            result.to_dict(),
            result.error_class,
        )
        if not result.ok:
            return self._handle_adapter_failure(task, result, template)

        task = self.database.transition(task["id"], TaskState.VERIFYING, "control-plane")
        checks = self._run_checks(worktree)
        self.database.audit(
            task["id"], "verification.completed", "evaluator", {"checks": [c.to_dict() for c in checks]}
        )
        if any(not check.passed for check in checks):
            signature = self._failure_signature(checks)
            return self._retry_or_quarantine(task, signature, "evaluator")

        decision = inspect_changes(worktree, self.config["policy"])
        self.database.audit(task["id"], "policy.evaluated", "policy", decision.to_dict())
        route = route_for_risk(decision.risk, self.config["policy"])
        if trial_spec and route == "auto":
            route = "review"
            self.database.audit(
                task["id"],
                "agent_spec.trial_requires_review",
                "policy",
                {"agent_spec_id": spec.id},
            )
        if route == "human":
            self.database.add_risk_event(
                task["id"], decision.risk.value, "change.requires_human", decision.to_dict()
            )
            return self.database.transition(
                task["id"],
                TaskState.WAITING_HUMAN,
                "policy",
                decision.to_dict(),
                risk=decision.risk.value,
            )
        if route == "auto":
            self.database.record_capability_outcome(capability_name, True)
            return self.database.transition(
                task["id"],
                TaskState.COMPLETED,
                "evaluator",
                {"checks": [c.name for c in checks], "policy": decision.to_dict()},
                risk=decision.risk.value,
            )

        task = self.database.transition(
            task["id"],
            TaskState.REVIEWING,
            "policy",
            decision.to_dict(),
            risk=decision.risk.value,
        )
        reviewer = self._adapter("reviewer")
        review_spec = built_in_spec("reviewer", self.config.get("checks", []))
        self.database.ensure_agent_spec(review_spec.to_dict(), status="verified")
        if self.database.find_capability("reviewer") is None:
            self.database.ensure_capability(
                review_spec.id,
                "reviewer",
                ["built-in AgentSpec v0.1", "independent context"],
            )
        review_run = self.database.start_run(task["id"], attempts, "reviewer", reviewer.name)
        review_result = reviewer.invoke(
            self._review_prompt(
                task,
                self.worktrees.diff(worktree),
                checks,
                decision.to_dict(),
            ),
            worktree,
            review_spec,
            package_schema("review-v0.1.json"),
        )
        self.database.finish_run(
            review_run,
            "completed" if review_result.ok else "failed",
            review_result.to_dict(),
            review_result.error_class,
        )
        if not review_result.ok:
            return self._handle_adapter_failure(task, review_result, "reviewer")
        validate_review(review_result.payload)
        review = ReviewResult.from_dict(review_result.payload)
        self.database.add_review(task["id"], reviewer.name, review.to_dict())
        if review.decision == ReviewDecision.PASS:
            if trial_spec:
                self.database.ensure_agent_spec(spec.to_dict(), status="verified")
                self.database.ensure_capability(
                    spec.id,
                    spec.id,
                    [
                        "repeated failure pattern",
                        "sandbox evaluation passed",
                        "independent result review passed",
                    ],
                )
                self.database.audit(
                    task["id"],
                    "agent_spec.promoted",
                    "registry",
                    {"agent_spec_id": spec.id},
                )
            self.database.record_capability_outcome(capability_name, True)
            return self.database.transition(task["id"], TaskState.COMPLETED, reviewer.name)
        if review.decision == ReviewDecision.BLOCK:
            self.database.add_risk_event(
                task["id"], "high", "review.blocked", review.to_dict()
            )
            return self.database.transition(
                task["id"], TaskState.WAITING_HUMAN, reviewer.name, review.to_dict()
            )
        return self._retry_or_quarantine(task, json.dumps(review.to_dict(), sort_keys=True), reviewer.name)

    def rollback_task(self, task_id: str) -> dict[str, Any]:
        task = self.database.get_task(task_id)
        if not task.get("worktree_path"):
            raise ValueError("task has no worktree")
        state = TaskState(task["state"])
        active_states = {
            TaskState.PLANNING,
            TaskState.EXECUTING,
            TaskState.VERIFYING,
            TaskState.REVIEWING,
        }
        if state in active_states:
            raise ValueError("cannot roll back a task while it is actively running")

        worktree_path = task["worktree_path"]
        if state not in {TaskState.COMPLETED, TaskState.CANCELLED}:
            task = self.database.transition(
                task_id,
                TaskState.CANCELLED,
                "human",
                {"reason": "rollback requested"},
            )

        self.worktrees.rollback(worktree_path, task["repository_path"])
        task = self.database.clear_task_worktree(task_id)
        self.database.audit(
            task_id,
            "task.rolled_back",
            "human",
            {"worktree": worktree_path, "state": task["state"]},
        )
        return task

    def release_task(self, task_id: str) -> dict[str, Any]:
        task = self.database.get_task(task_id)
        if task["state"] not in {
            TaskState.WAITING_HUMAN.value,
            TaskState.QUARANTINED.value,
        }:
            raise ValueError("only waiting_human or quarantined tasks can be released")
        return self.database.transition(
            task_id,
            TaskState.QUEUED,
            "human",
            {"reason": "human released task"},
            available_at=None,
        )

    def dashboard_snapshot(self) -> dict[str, Any]:
        snapshot = self.database.dashboard_snapshot()
        for task in snapshot["tasks"]:
            path_value = task.get("worktree_path")
            task["rollback_available"] = bool(path_value and Path(path_value).exists())
            task["diff"] = ""
            if task["rollback_available"]:
                try:
                    task["diff"] = self.worktrees.diff(path_value)[:50000]
                except (OSError, RuntimeError, ValueError) as error:
                    task["diff_error"] = str(error)
        return snapshot

    def use_fake_adapters(self, callback: Any = None) -> None:
        self.adapters["fake"] = FakeAdapter(callback=callback)
        self.config["models"]["builder"] = "fake"
        self.config["models"]["reviewer"] = "fake"
