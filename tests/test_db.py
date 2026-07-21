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
    completed_run_id = database.start_run(task["id"], 1, "planner", "fake")
    database.finish_run(completed_run_id, "completed", {"summary": "done"})
    run_id = database.start_run(task["id"], 1, "builder", "fake")

    spec = built_in_spec("builder", [])
    database.ensure_agent_spec(spec.to_dict())
    first = database.ensure_capability(spec.id, "builder", ["first registration"])
    second = database.ensure_capability(spec.id, "builder", ["reused registration"])

    assert first["id"] == second["id"]
    assert len(database.list_capabilities()) == 1
    assert database.find_capability("builder")["evidence"] == ["reused registration"]
    assert database.recover_interrupted_tasks() == [task["id"]]
    assert database.get_task(task["id"])["state"] == "queued"
    runs = {run["id"]: run for run in database.list_runs()}
    run = runs[run_id]
    assert run["id"] == run_id
    assert run["status"] == "interrupted"
    assert run["ended_at"] is not None
    assert run["error_class"] == "interrupted"
    assert run["output"] == {"reason": "process interrupted before run completed"}
    recovered = next(
        event
        for event in database.list_audit_events()
        if event["event_type"] == "task.recovered"
    )
    assert recovered["payload"]["interrupted_runs"] == [run_id]
    assert runs[completed_run_id]["status"] == "completed"
    assert runs[completed_run_id]["output"] == {"summary": "done"}

    assert database.recover_interrupted_tasks() == []
    assert {run["id"]: run for run in database.list_runs()}[run_id]["status"] == "interrupted"
