from __future__ import annotations

import fnmatch
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from .gitstatus import parse_porcelain_v1_z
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


def _matches_any(path: str, patterns: list[str]) -> bool:
    return any(_matches(path, pattern) for pattern in patterns)


def inspect_changes(
    worktree: str | Path,
    policy: dict[str, Any],
    *,
    agent_allowed_paths: list[str] | None = None,
) -> PolicyDecision:
    root = Path(worktree).resolve()
    status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status.returncode != 0:
        raise RuntimeError(status.stderr.strip() or "unable to inspect git status")

    entries = parse_porcelain_v1_z(status.stdout)
    changed_files = [entry.path for entry in entries]
    changed_files.extend(
        entry.original_path for entry in entries if entry.original_path is not None
    )
    untracked = [entry.path for entry in entries if entry.untracked]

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
    policy_allowed_paths = [str(pattern) for pattern in policy.get("allowed_paths", [])]
    agent_boundary = (
        [str(pattern) for pattern in agent_allowed_paths]
        if agent_allowed_paths is not None
        else ["**"]
    )
    outside_allowed_paths = sorted(
        path
        for path in changed_files
        if not _matches_any(path, policy_allowed_paths)
        or not _matches_any(path, agent_boundary)
    )

    reasons: list[str] = []
    if forbidden_matches:
        reasons.append("forbidden path changed")
    if outside_allowed_paths:
        reasons.append("changed path is outside the allowed boundary")
    if forbidden_matches or outside_allowed_paths:
        risk = RiskLevel.HIGH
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
        outside_allowed_paths=outside_allowed_paths,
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
