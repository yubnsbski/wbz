import pytest

from wbz.models import TaskState, assert_transition


def test_happy_path_transitions_are_explicit() -> None:
    path = [
        TaskState.QUEUED,
        TaskState.PLANNING,
        TaskState.EXECUTING,
        TaskState.VERIFYING,
        TaskState.REVIEWING,
        TaskState.COMPLETED,
    ]
    for current, target in zip(path, path[1:]):
        assert_transition(current, target)


def test_completed_task_cannot_restart() -> None:
    with pytest.raises(ValueError, match="invalid task transition"):
        assert_transition(TaskState.COMPLETED, TaskState.QUEUED)
