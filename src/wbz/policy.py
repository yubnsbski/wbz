from __future__ import annotations

import fnmatch
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from .models import PolicyDecision, RiskLevel


def _git(worktree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", f"safe.directory={worktree}", *args],
        cwd=worktree,
        text=True,
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
    )


def _matches(path: str, pattern: str) -> bool:
    normalized = PurePosixPath(path.replace("\\", "/")).as_posix().lstrip("./")
    candidate = pattern.replace("\\", "/").lstrip("./").rstrip("/")
    return (
        normalized == candidate
        or normalized.startswith(candidate + "/")
        or fnmatch.fnmatch(normalized, candidate)
    )


def inspect_changes(worktree: str | Path, policy: dict[str, Any]) -> PolicyDecision:
    root = Path(worktree).resolve()
    status = _git(root, "status", "--porcelain=v1", "--untracked-files=all")
    if status.returncode != 0:
        raise RuntimeError(status.stderr.strip() or "unable to inspect git status")

    changed_files: list[str] = []
    untracked: list[str] = []
    for line in status.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        changed_files.append(path)
        if line.startswith("??"):
            untracked.append(path)

    numstat = _git(root, "diff", "--numstat", "HEAD")
    changed_lines = 0
    if numstat.returncode == 0:
        for line in numstat.stdout.splitlines():
            parts = line.split("\t", 2)
            if len(parts) >= 2:
                for value in parts[:2]:
                    if value.isdigit():
                        changed_lines += int(value)

    for relative in untracked:
        target = (root / relative).resolve()
        if target.is_file() and root in target.parents:
            try:
                changed_lines += len(target.read_text(encoding="utf-8").splitlines())
            except (UnicodeDecodeError, OSError):
                changed_lines += int(policy["max_changed_lines_low"]) + 1

    changed_files = sorted(set(changed_files))
    forbidden_matches = sorted(
        {
            path
            for path in changed_files
            for pattern in policy.get("forbidden_paths", [])
            if _matches(path, pattern)
        }
    )

    reasons: list[str] = []
    if forbidden_matches:
        risk = RiskLevel.HIGH
        reasons.append("forbidden path changed")
    elif (
        len(changed_files) > int(policy["max_changed_files_low"])
        or changed_lines > int(policy["max_changed_lines_low"])
    ):
        risk = RiskLevel.MEDIUM
        reasons.append("change exceeds low-risk size threshold")
    else:
        risk = RiskLevel.LOW
        reasons.append("change is within low-risk policy bounds")

    if not changed_files:
        reasons.append("no repository changes detected")

    return PolicyDecision(
        risk=risk,
        reasons=reasons,
        changed_files=changed_files,
        changed_lines=changed_lines,
        forbidden_matches=forbidden_matches,
    )


def route_for_risk(risk: RiskLevel | str, policy: dict[str, Any]) -> str:
    risk_value = RiskLevel(risk).value
    if risk_value in policy["human_required_risk"]:
        return "human"
    if risk_value in policy["review_risk"]:
        return "review"
    if risk_value in policy["auto_complete_risk"]:
        return "auto"
    raise ValueError(f"risk has no policy route: {risk_value}")
