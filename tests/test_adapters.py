import json
import subprocess
from pathlib import Path
from typing import Any

import wbz.adapters as adapters
from wbz.adapters import ClaudeAdapter, CodexAdapter, classify_error
from wbz.registry import built_in_spec, package_schema


FIXTURES = Path(__file__).with_name("fixtures")


def test_error_classes_cover_capacity_auth_and_timeout() -> None:
    assert classify_error("usage limit reached") == "capacity"
    assert classify_error("not logged in") == "auth"
    assert classify_error("", timed_out=True) == "timeout"


def test_claude_recorded_envelope_contract(monkeypatch: Any, tmp_path: Path) -> None:
    recorded = (FIXTURES / "claude-success.json").read_text(encoding="utf-8")

    def fake_run(command: list[str], cwd: Path, timeout: int) -> tuple[Any, bool, str]:
        return subprocess.CompletedProcess(command, 0, recorded, ""), False, ""

    monkeypatch.setattr(adapters, "_run", fake_run)
    adapter = ClaudeAdapter()
    adapter.executable = "claude"
    result = adapter.invoke("repair", tmp_path, built_in_spec("builder", []))

    assert result.ok is True
    assert result.payload["changed"] is True
    assert result.payload["evidence"] == ["target check passed"]


def test_codex_recorded_review_contract(monkeypatch: Any, tmp_path: Path) -> None:
    recorded = json.loads((FIXTURES / "codex-review.json").read_text(encoding="utf-8"))

    def fake_run(command: list[str], cwd: Path, timeout: int) -> tuple[Any, bool, str]:
        output = Path(command[command.index("-o") + 1])
        output.write_text(json.dumps(recorded), encoding="utf-8")
        events = json.dumps({"type": "item.completed", "item": {"type": "agent_message"}})
        return subprocess.CompletedProcess(command, 0, events, ""), False, ""

    monkeypatch.setattr(adapters, "_run", fake_run)
    adapter = CodexAdapter()
    adapter.executable = "codex"
    result = adapter.invoke(
        "review",
        tmp_path,
        built_in_spec("reviewer", []),
        package_schema("review-v0.1.json"),
    )

    assert result.ok is True
    assert result.payload["decision"] == "pass"
    assert result.events[0]["type"] == "item.completed"
