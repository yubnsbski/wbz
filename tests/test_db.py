from pathlib import Path

from wbz.db import Database
from wbz.models import TaskState
from wbz.registry import built_in_spec


def test_state_and_audit_survive_restart(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    database = Database(path)
    goal = database.create_goal("prove persistence", str(tmp_path))
    task = database.create_task(goal["id"], "persist a task", str(tmp_path))
    database.transition(task["id"], TaskState.PLANNING, "test")
    database.set_control_mode("paused")

    reopened = Database(path)
    assert reopened.get_task(task["id"])["state"] == "planning"
    assert reopened.get_control_mode() == "paused"
    events = reopened.list_audit_events()
    assert any(event["event_type"] == "task.transition" for event in events)
    assert any(event["event_type"] == "control.changed" for event in events)


def test_interrupted_work_and_capabilities_recover_without_duplication(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    goal = database.create_goal("recover", str(tmp_path))
    task = database.create_task(goal["id"], "interrupted task", str(tmp_path))
    database.transition(task["id"], TaskState.PLANNING, "test")

    spec = built_in_spec("builder", [])
    database.ensure_agent_spec(spec.to_dict())
    first = database.ensure_capability(spec.id, "builder", ["first registration"])
    second = database.ensure_capability(spec.id, "builder", ["reused registration"])

    assert first["id"] == second["id"]
    assert len(database.list_capabilities()) == 1
    assert database.find_capability("builder")["evidence"] == ["reused registration"]
    assert database.recover_interrupted_tasks() == [task["id"]]
    assert database.get_task(task["id"])["state"] == "queued"
    assert any(
        event["event_type"] == "task.recovered"
        for event in database.list_audit_events()
    )
