import subprocess
from pathlib import Path

from wbz.worktree import WorktreeManager


def git(repository: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={repository}", *args],
        cwd=repository,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_diff_includes_untracked_file_with_spaces(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    git(repository, "init", "-b", "main")
    git(repository, "config", "user.name", "WBZ Test")
    git(repository, "config", "user.email", "test@wbz.local")
    (repository / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "-m", "initial")

    manager = WorktreeManager(tmp_path / "worktrees")
    worktree = manager.create(repository, "space-path-test")
    (worktree.path / "review notes.txt").write_text("evidence\n", encoding="utf-8")

    diff = manager.diff(worktree.path)

    assert "+++ b/review notes.txt" in diff
    assert "evidence" in diff
