import copy
import subprocess
import sys
from pathlib import Path
from typing import Any

from wbz.adapters import FakeAdapter, ModelAdapter
from wbz.config import DEFAULT_CONFIG
from wbz.db import Database
from wbz.factory import AgentFactory, assess_candidate
from wbz.models import AdapterResult, AgentSpec
from wbz.orchestrator import Orchestrator
from wbz.worktree import WorktreeManager


def candidate(config: dict[str, Any], **changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "repair_python_assertions",
        "template": "repair",
        "purpose": "Repair repeated Python assertion failures with the smallest reversible patch.",
        "inputs": ["goal", "failure_signature", "repository_state"],
        "outputs": ["patch", "evidence"],
        "allowed_paths": ["**"],
        "tools": {
            "allow": ["repo.read", "repo.patch", "test.run"],
            "deny": ["network", "git.push", "production.deploy", "secrets.read"],
        },
        "evaluation_commands": [
            list(check["command"]) for check in config.get("checks", [])
        ],
        "stop_conditions": [
            "same_failure_twice",
            "permission_required",
            "max_attempts_reached",
            "no_measurable_progress",
        ],
        "risk": "medium",
        "ttl": "persistent",
    }
    payload.update(changes)
    return payload


def test_candidate_policy_detects_permission_expansion() -> None:
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["checks"] = [{"name": "test", "command": ["python", "-m", "pytest"]}]
    safe = assess_candidate(candidate(config), config)
    expanded_payload = candidate(config)
    expanded_payload["tools"]["allow"].append("network")
    expanded = assess_candidate(expanded_payload, config)

    assert safe.permission_expansion is False
    assert expanded.permission_expansion is True
    assert "tool permission expansion requested" in expanded.reasons


def test_factory_registers_only_repeated_evaluable_reviewed_gap(tmp_path: Path) -> None:
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["checks"] = [{"name": "test", "command": ["python", "-m", "pytest"]}]
    database = Database(tmp_path / "state.db")
    goal = database.create_goal("repair repeated assertions", str(tmp_path))
    task = database.create_task(goal["id"], "repair repeated assertions", str(tmp_path))
    database.increment_attempts(task["id"])
    database.increment_attempts(task["id"])
    task = database.get_task(task["id"])

    def response(worktree: Path, prompt: str, spec: Any) -> dict[str, Any]:
        if spec.template == "planner":
            return candidate(config)
        return {
            "decision": "pass",
            "critical_issues": [],
            "evidence": ["least privilege preserved", "evaluation is reproducible"],
            "required_actions": [],
            "residual_risks": [],
        }

    adapter = FakeAdapter(callback=response)
    factory = AgentFactory(config, database, adapter, adapter)
    outcome = factory.create(task, "assertion failed", 2, tmp_path)

    assert outcome["action"] == "trial_assigned"
    assert database.get_task_agent_spec(task["id"])["id"] == "repair_python_assertions"
    assert database.get_task_agent_spec(task["id"])["status"] == "trial"
    assert database.find_capability("repair_python_assertions") is None
    assert database.generated_agent_specs_since("2000-01-01T00:00:00+00:00") == 1


def test_factory_is_ineligible_without_deterministic_evaluation(tmp_path: Path) -> None:
    config = copy.deepcopy(DEFAULT_CONFIG)
    database = Database(tmp_path / "state.db")
    goal = database.create_goal("ambiguous work", str(tmp_path))
    task = database.create_task(goal["id"], "ambiguous work", str(tmp_path))
    database.increment_attempts(task["id"])
    database.increment_attempts(task["id"])
    task = database.get_task(task["id"])
    adapter = FakeAdapter()
    factory = AgentFactory(config, database, adapter, adapter)

    eligibility = factory.eligibility(task, 2)

    assert eligibility.eligible is False
    assert "no deterministic evaluation commands are configured" in eligibility.reasons


class AdaptiveFactoryAdapter(ModelAdapter):
    name = "adaptive"

    def __init__(self, config: dict[str, Any]):
        self.config = config

    def probe(self) -> dict[str, Any]:
        return {"available": True, "authenticated": True, "detail": "test adapter"}

    def invoke(
        self,
        prompt: str,
        worktree: Path,
        spec: AgentSpec,
        output_schema: Path | None = None,
    ) -> AdapterResult:
        if spec.template == "planner":
            return AdapterResult(provider=self.name, ok=True, payload=candidate(self.config))
        if spec.template == "reviewer":
            return AdapterResult(
                provider=self.name,
                ok=True,
                payload={
                    "decision": "pass",
                    "critical_issues": [],
                    "evidence": ["independent evidence passed"],
                    "required_actions": [],
                    "residual_risks": [],
                },
            )
        if spec.id == "repair_python_assertions":
            source = worktree / "calculator.py"
            source.write_text(
                source.read_text(encoding="utf-8").replace("a - b", "a + b"),
                encoding="utf-8",
            )
        return AdapterResult(
            provider=self.name,
            ok=True,
            payload={"summary": "bounded attempt", "changed": True, "evidence": ["fixture"]},
        )


def _git(repository: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={repository}", *args],
        cwd=repository,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_repeated_gap_creates_trial_then_promotes_only_after_sandbox_review(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "target"
    repository.mkdir()
    (repository / "calculator.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    _git(repository, "init", "-b", "main")
    _git(repository, "config", "user.name", "WBZ Test")
    _git(repository, "config", "user.email", "test@wbz.local")
    _git(repository, "add", ".")
    _git(repository, "commit", "-m", "failing calculator")

    config = copy.deepcopy(DEFAULT_CONFIG)
    config["models"] = {
        **config["models"],
        "builder": "adaptive",
        "planner": "adaptive",
        "reviewer": "adaptive",
    }
    config["checks"] = [
        {
            "name": "calculator",
            "command": [
                sys.executable,
                "-c",
                "import calculator; raise SystemExit(0 if calculator.add(2, 3) == 5 else 1)",
            ],
        }
    ]
    database = Database(tmp_path / "state.db")
    adapter = AdaptiveFactoryAdapter(config)
    orchestrator = Orchestrator(
        config,
        database,
        WorktreeManager(tmp_path / "worktrees"),
        adapters={"adaptive": adapter},
    )
    submitted = orchestrator.submit("Repair repeated calculator failure", repository)

    first = orchestrator.run_once()
    second = orchestrator.run_once()
    assigned = database.get_task_agent_spec(submitted["task"]["id"])
    third = orchestrator.run_once()

    assert first is not None and first["state"] == "queued"
    assert second is not None and second["state"] == "queued"
    assert assigned is not None and assigned["status"] == "trial"
    assert third is not None and third["state"] == "completed"
    promoted = database.get_task_agent_spec(submitted["task"]["id"])
    assert promoted is not None and promoted["status"] == "verified"
    capability = database.find_capability("repair_python_assertions")
    assert capability is not None and capability["success_count"] == 1
    assert "a - b" in (repository / "calculator.py").read_text(encoding="utf-8")
    event_types = {event["event_type"] for event in database.list_audit_events()}
    assert "agent_factory.trial_assigned" in event_types
    assert "agent_spec.promoted" in event_types
