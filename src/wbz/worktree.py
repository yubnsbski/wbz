from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .gitstatus import parse_porcelain_v1_z


@dataclass(slots=True)
class Worktree:
    path: Path
    branch: str
    repository: Path


class WorktreeManager:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _git(repository: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-c", f"safe.directory={repository}", *args],
            cwd=repository,
            text=True,
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
        )

    def repository_root(self, repository: str | Path) -> Path:
        candidate = Path(repository).resolve()
        result = self._git(candidate, "rev-parse", "--show-toplevel")
        if result.returncode != 0:
            raise ValueError(f"not a git repository: {candidate}")
        return Path(result.stdout.strip()).resolve()

    def create(self, repository: str | Path, task_id: str) -> Worktree:
        repo = self.repository_root(repository)
        branch = f"wbz/task-{task_id[:12]}"
        destination = (self.root / f"{repo.name}-{task_id[:12]}").resolve()
        if self.root not in destination.parents:
            raise ValueError("worktree path escaped configured root")
        if destination.exists():
            raise FileExistsError(destination)
        result = self._git(repo, "worktree", "add", "-b", branch, str(destination), "HEAD")
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip())
        return Worktree(path=destination, branch=branch, repository=repo)

    def diff(self, worktree: str | Path) -> str:
        root = Path(worktree).resolve()
        result = self._git(root, "diff", "--no-ext-diff", "--binary", "HEAD")
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())
        status = self._git(
            root, "status", "--porcelain=v1", "-z", "--untracked-files=all"
        )
        if status.returncode != 0:
            raise RuntimeError(status.stderr.strip() or "unable to inspect git status")
        untracked_content: list[str] = []
        for entry in parse_porcelain_v1_z(status.stdout):
            if not entry.untracked:
                continue
            relative = entry.path
            target = (root / relative).resolve()
            if root in target.parents and target.is_file():
                try:
                    content = target.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    content = "<binary or unreadable>"
                untracked_content.append(f"\n--- /dev/null\n+++ b/{relative}\n{content}")
        return result.stdout + "".join(untracked_content)

    def rollback(self, worktree: str | Path, repository: str | Path) -> None:
        target = Path(worktree).resolve()
        if self.root not in target.parents:
            raise ValueError("refusing to remove worktree outside configured root")
        source = self.repository_root(repository)
        result = self._git(source, "worktree", "remove", "--force", str(target))
        if result.returncode != 0 and target.exists():
            raise RuntimeError(result.stderr.strip() or "unable to remove worktree")

    def cleanup_orphan(self, target: str | Path) -> None:
        path = Path(target).resolve()
        if self.root not in path.parents:
            raise ValueError("refusing to remove path outside configured root")
        if path.exists():
            shutil.rmtree(path)
