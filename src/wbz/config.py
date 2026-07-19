from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml


DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "database": ".wbz/state.db",
    "worktree_root": ".wbz-worktrees",
    "runtime": {
        "max_parallel_tasks": 1,
        "max_attempts": 3,
        "max_agent_specs_per_day": 1,
        "agent_factory_enabled": True,
        "idle_self_improvement": False,
        "capacity_retry_seconds": 900,
    },
    "policy": {
        "auto_complete_risk": ["low"],
        "review_risk": ["medium"],
        "human_required_risk": ["high"],
        "max_changed_files_low": 5,
        "max_changed_lines_low": 300,
        "allowed_paths": ["**"],
        "forbidden_paths": [
            ".git",
            ".github/workflows",
            ".env",
            "CONSTITUTION.md",
            "src/wbz/policy.py",
        ],
    },
    "models": {
        "builder": "claude",
        "reviewer": "codex",
        "planner": "codex",
        "timeout_seconds": 900,
        "claude_max_turns": 12,
    },
    "collaboration": {
        "auto_invite_enabled": False,
        "allowed_repositories": [],
        "permission": "pull",
        "max_invites_per_day": 3,
        "require_public_repository": True,
    },
    "checks": [],
}


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def validate_config(config: dict[str, Any]) -> None:
    if config.get("version") != 1:
        raise ValueError("wbz.yaml version must be 1")
    runtime = config["runtime"]
    if int(runtime["max_parallel_tasks"]) != 1:
        raise ValueError("WBZ v0.1 supports exactly one parallel task")
    if int(runtime["max_attempts"]) < 1:
        raise ValueError("runtime.max_attempts must be at least 1")
    if runtime.get("idle_self_improvement") is not False:
        raise ValueError("idle self-improvement is forbidden in WBZ v0.1")

    policy = config["policy"]
    categories = (
        set(policy["auto_complete_risk"])
        | set(policy["review_risk"])
        | set(policy["human_required_risk"])
    )
    if categories != {"low", "medium", "high"}:
        raise ValueError("policy must route low, medium, and high risk")

    for check in config.get("checks", []):
        if not check.get("name") or not isinstance(check.get("command"), list):
            raise ValueError("each check requires a name and command list")

    collaboration = config["collaboration"]
    if collaboration["permission"] != "pull":
        raise ValueError("automatic collaborator invitations must use pull permission")
    repositories = collaboration["allowed_repositories"]
    if not isinstance(repositories, list) or not all(
        isinstance(item, str) and item.count("/") == 1 for item in repositories
    ):
        raise ValueError("collaboration.allowed_repositories must contain owner/name strings")
    if collaboration["auto_invite_enabled"] and not repositories:
        raise ValueError("automatic collaborator invitations require an allowlisted repository")
    if int(collaboration["max_invites_per_day"]) < 1:
        raise ValueError("collaboration.max_invites_per_day must be at least 1")
    if collaboration["require_public_repository"] is not True:
        raise ValueError("automatic collaborator invitations are limited to public repositories")


def load_config(path: str | Path | None = None) -> tuple[dict[str, Any], Path]:
    config_path = Path(path or "wbz.yaml").resolve()
    override: dict[str, Any] = {}
    if config_path.exists():
        parsed = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if parsed is not None and not isinstance(parsed, dict):
            raise ValueError("wbz.yaml must contain a mapping")
        override = parsed or {}
    config = _merge(DEFAULT_CONFIG, override)
    validate_config(config)
    return config, config_path


def resolve_runtime_paths(config: dict[str, Any], config_path: Path) -> dict[str, Path]:
    root = config_path.parent
    return {
        "root": root,
        "database": (root / config["database"]).resolve(),
        "worktree_root": (root / config["worktree_root"]).resolve(),
    }


def write_default_config(path: str | Path) -> Path:
    destination = Path(path).resolve()
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        yaml.safe_dump(DEFAULT_CONFIG, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return destination
