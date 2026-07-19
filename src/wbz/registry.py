from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .models import AgentSpec


def package_schema(name: str) -> Path:
    return Path(__file__).with_name("schemas") / name


def load_schema(name: str) -> dict[str, Any]:
    return json.loads(package_schema(name).read_text(encoding="utf-8"))


def validate_agent_spec(spec: AgentSpec | dict[str, Any]) -> None:
    payload = spec.to_dict() if isinstance(spec, AgentSpec) else spec
    Draft202012Validator(load_schema("agent-spec-v0.1.json")).validate(payload)


def validate_review(payload: dict[str, Any]) -> None:
    Draft202012Validator(load_schema("review-v0.1.json")).validate(payload)


def built_in_spec(template: str, checks: list[dict[str, Any]]) -> AgentSpec:
    commands = [list(check["command"]) for check in checks]
    common = {
        "inputs": ["goal", "repository_state", "policy"],
        "outputs": ["evidence", "result"],
        "allowed_paths": ["**"],
        "evaluation_commands": commands,
        "stop_conditions": [
            "same_failure_twice",
            "permission_required",
            "max_attempts_reached",
            "no_measurable_progress",
        ],
        "ttl": "single_task",
    }
    if template == "planner":
        spec = AgentSpec(
            id="builtin_planner",
            template="planner",
            purpose="Decompose a bounded goal into the smallest verifiable next task.",
            tools={"allow": ["repo.read"], "deny": ["repo.patch", "network", "git.push"]},
            risk="low",
            **common,
        )
    elif template == "builder":
        spec = AgentSpec(
            id="builtin_builder",
            template="builder",
            purpose="Implement one bounded task with a minimal reversible repository change.",
            tools={
                "allow": ["repo.read", "repo.patch", "test.run"],
                "deny": ["network", "git.push", "production.deploy", "secrets.read"],
            },
            risk="medium",
            **common,
        )
    elif template == "repair":
        spec = AgentSpec(
            id="builtin_repair",
            template="repair",
            purpose="Repair a verified failure without expanding the requested scope.",
            tools={
                "allow": ["repo.read", "repo.patch", "test.run"],
                "deny": ["network", "git.push", "production.deploy", "secrets.read"],
            },
            risk="medium",
            **common,
        )
    elif template == "reviewer":
        spec = AgentSpec(
            id="builtin_reviewer",
            template="reviewer",
            purpose="Independently falsify a proposed change using requirements and evidence.",
            tools={"allow": ["repo.read", "test.run"], "deny": ["repo.patch", "network", "git.push"]},
            risk="low",
            **common,
        )
    else:
        raise ValueError(f"unknown built-in AgentSpec template: {template}")
    validate_agent_spec(spec)
    return spec
