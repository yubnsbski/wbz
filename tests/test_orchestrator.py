import copy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from wbz.config import DEFAULT_CONFIG
from wbz.adapters import ModelAdapter
from wbz.db import Database
from wbz.models import AdapterResult, AgentSpec
from wbz.orchestrator import Orchestrator
from wbz.worktree import WorktreeManager


class FailingAdapter(ModelAdapter):
    name = "failing"

    def __init__(self, error_class: str):
        self.error_class = error_class

    def probe(self) -> dict[str, Any]:
        return {"available": True, "authenticated": True, "detail": "test adapter"}

    def invoke(
        self,
        prompt: str,
        worktree: Path,
        spec: AgentSpec,
        output_schema: Path | None = None,
    ) -> AdapterResult:
        return AdapterResult(
            provider=self.name,
            ok=False,
            stderr=f"simulated {self.error_class} error",
            error_class=self.error_class,
        )


def git(repository: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={repository}", *args],
        cwd=repository,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def create_target(tmp_path: Path) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    (repo / "calculator.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (repo / "test_calculator.py").write_text(
        "import unittest\nfrom calculator import add\n\n"
        "class TestCalculator(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n",
        encoding="utf-8",
    )
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "WBZ Test")
    git(repo, "config", "user.email", "test@wbz.local")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "failing fixture")
    return repo


def test_vertical_slice_is_isolated_reviewed_and_audited(tmp_path: Path) -> None:
    target = create_target(tmp_path)
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["checks"] = [
        {"name": "unit", "command": [sys.executable, "-m", "unittest", "-q"]}
    ]
    config["policy"]["max_changed_files_low"] = 0
    database = Database(tmp_path / "state.db")
    orchestrator = Orchestrator(
        config, database, WorktreeManager(tmp_path / "worktrees")
    )

    def fake(worktree: Path, prompt: str, spec: Any) -> dict[str, Any]:
        if spec.template == "reviewer":
            return {
                "decision": "pass",
                "critical_issues": [],
                "evidence": ["unit test passed"],
                "required_actions": [],
                "residual_risks": [],
            }
        source = worktree / "calculator.py"
        source.write_text(
            source.read_text(encoding="utf-8").replace("a - b", "a + b"),
            encoding="utf-8",
        )
        return {"summary": "fixed addition", "changed": True, "evidence": ["patch"]}

    orchestrator.use_fake_adapters(fake)
    submitted = orchestrator.submit("Repair calculator addition", target)
    completed = orchestrator.run_once()

    assert completed is not None
    assert completed["state"] == "completed"
    assert completed["risk"] == "medium"
    assert "a - b" in (target / "calculator.py").read_text(encoding="utf-8")
    worktree = Path(completed["worktree_path"])
    assert "a + b" in (worktree / "calculator.py").read_text(encoding="utf-8")
    events = database.list_audit_events()
    policy_event = next(event for event in events if event["event_type"] == "policy.evaluated")
    assert policy_event["payload"]["changed_files"] == ["calculator.py"]
    assert any(event["event_type"] == "verification.completed" for event in events)
    assert any(event["event_type"] == "review.recorded" for event in events)

    rolled_back = orchestrator.rollback_task(submitted["task"]["id"])
    assert not worktree.exists()
    assert rolled_back["state"] == "completed"
    assert rolled_back["worktree_path"] is None
    assert rolled_back["branch_name"] is None


def test_rollback_cancels_incomplete_task_and_prevents_release(tmp_path: Path) -> None:
    target = create_target(tmp_path)
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["checks"] = [
        {"name": "unit", "command": [sys.executable, "-c", "raise SystemExit(0)"]}
    ]
    config["policy"]["forbidden_paths"] = [
        *config["policy"]["forbidden_paths"],
        "calculator.py",
    ]
    database = Database(tmp_path / "state.db")
    orchestrator = Orchestrator(
        config,
        database,
        WorktreeManager(tmp_path / "worktrees"),
    )

    def fake(worktree: Path, prompt: str, spec: Any) -> dict[str, Any]:
        source = worktree / "calculator.py"
        source.write_text(
            source.read_text(encoding="utf-8").replace("a - b", "a + b"),
            encoding="utf-8",
        )
        return {"summary": "candidate patch", "changed": True, "evidence": ["diff"]}

    orchestrator.use_fake_adapters(fake)
    submitted = orchestrator.submit("Repair a protected file", target)
    waiting = orchestrator.run_once()

    assert waiting is not None and waiting["state"] == "waiting_human"
    worktree = Path(waiting["worktree_path"])
    rolled_back = orchestrator.rollback_task(submitted["task"]["id"])

    assert rolled_back["state"] == "cancelled"
    assert rolled_back["worktree_path"] is None
    assert rolled_back["branch_name"] is None
    assert not worktree.exists()
    with pytest.raises(ValueError, match="only waiting_human or quarantined"):
        orchestrator.release_task(submitted["task"]["id"])


def test_rollback_rejects_active_task_without_removing_worktree(tmp_path: Path) -> None:
    target = create_target(tmp_path)
    database = Database(tmp_path / "state.db")
    worktrees = WorktreeManager(tmp_path / "worktrees")
    orchestrator = Orchestrator(DEFAULT_CONFIG, database, worktrees)
    submitted = orchestrator.submit("Active task", target)
    task_id = submitted["task"]["id"]
    created = worktrees.create(target, task_id)
    database.transition(
        task_id,
        "planning",
        "test",
        worktree_path=str(created.path),
        branch_name=created.branch,
    )

    try:
        with pytest.raises(ValueError, match="actively running"):
            orchestrator.rollback_task(task_id)
        assert created.path.exists()
        assert database.get_task(task_id)["state"] == "planning"
    finally:
        worktrees.rollback(created.path, target)


def test_capacity_failure_waits_without_spinning(tmp_path: Path) -> None:
    target = create_target(tmp_path)
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["models"]["builder"] = "failing"
    database = Database(tmp_path / "state.db")
    orchestrator = Orchestrator(
        config,
        database,
        WorktreeManager(tmp_path / "worktrees"),
        adapters={"failing": FailingAdapter("capacity")},
    )
    submitted = orchestrator.submit("Wait when capacity is exhausted", target)

    result = orchestrator.run_once()

    assert result is not None
    assert result["state"] == "waiting_capacity"
    assert result["available_at"] is not None
    assert result["attempts"] == 1
    assert database.next_runnable_task() is None
    assert database.get_task(submitted["task"]["id"])["state"] == "waiting_capacity"


def test_auth_failure_requires_human_and_records_risk(tmp_path: Path) -> None:
    target = create_target(tmp_path)
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["models"]["builder"] = "failing"
    database = Database(tmp_path / "state.db")
    orchestrator = Orchestrator(
        config,
        database,
        WorktreeManager(tmp_path / "worktrees"),
        adapters={"failing": FailingAdapter("auth")},
    )
    orchestrator.submit("Stop on expired authentication", target)

    result = orchestrator.run_once()

    assert result is not None
    assert result["state"] == "waiting_human"
    risks = database.list_risk_events()
    assert risks[0]["level"] == "high"
    assert risks[0]["code"] == "model.auth"


def test_identical_check_failure_is_quarantined_on_second_attempt(tmp_path: Path) -> None:
    target = create_target(tmp_path)
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["runtime"]["agent_factory_enabled"] = False
    config["checks"] = [
        {
            "name": "always-fails",
            "command": [sys.executable, "-c", "raise SystemExit(1)"],
        }
    ]
    database = Database(tmp_path / "state.db")
    orchestrator = Orchestrator(
        config, database, WorktreeManager(tmp_path / "worktrees")
    )
    orchestrator.use_fake_adapters()
    orchestrator.submit("Quarantine repeated failures", target)

    first = orchestrator.run_once()
    second = orchestrator.run_once()

    assert first is not None and first["state"] == "queued"
    assert second is not None and second["state"] == "quarantined"
    assert second["attempts"] == 2
