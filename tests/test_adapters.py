import json
import subprocess
from pathlib import Path
from typing import Any

import wbz.adapters as adapters
from wbz.adapters import ClaudeAdapter, CodexAdapter, classify_error
from wbz.cli import _doctor_ready
from wbz.registry import built_in_spec, package_schema


FIXTURES = Path(__file__).with_name("fixtures")


def test_error_classes_cover_capacity_auth_and_timeout() -> None:
    assert classify_error("usage limit reached") == "capacity"
    assert classify_error("not logged in") == "auth"
    assert classify_error("", timed_out=True) == "timeout"


def test_claude_probe_reports_auth_without_exposing_identity(
    monkeypatch: Any,
) -> None:
    secret_identity = "private-person@example.com"

    def fake_run(command: list[str], cwd: Path, timeout: int) -> tuple[Any, bool, str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, "2.1.0\n", ""), False, ""
        payload = {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "email": secret_identity,
            "orgId": "private-org-id",
        }
        return (
            subprocess.CompletedProcess(command, 0, json.dumps(payload), ""),
            False,
            "",
        )

    monkeypatch.setattr(adapters, "_run", fake_run)
    adapter = ClaudeAdapter()
    adapter.executable = "claude"

    report = adapter.probe()

    assert report == {
        "available": True,
        "authenticated": True,
        "detail": "2.1.0",
        "auth_detail": "claude.ai",
    }
    assert secret_identity not in json.dumps(report)


def test_codex_probe_distinguishes_logged_out_session(monkeypatch: Any) -> None:
    def fake_run(command: list[str], cwd: Path, timeout: int) -> tuple[Any, bool, str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, "codex 0.1\n", ""), False, ""
        return subprocess.CompletedProcess(command, 1, "", "Not logged in\n"), False, ""

    monkeypatch.setattr(adapters, "_run", fake_run)
    adapter = CodexAdapter()
    adapter.executable = "codex"

    report = adapter.probe()

    assert report["available"] is True
    assert report["authenticated"] is False
    assert report["auth_detail"] == "not logged in"


def test_codex_probe_redacts_logged_in_status(monkeypatch: Any) -> None:
    private_output = "Logged in using ChatGPT as private-person@example.com"

    def fake_run(command: list[str], cwd: Path, timeout: int) -> tuple[Any, bool, str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, "codex 0.1\n", ""), False, ""
        return subprocess.CompletedProcess(command, 0, private_output, ""), False, ""

    monkeypatch.setattr(adapters, "_run", fake_run)
    adapter = CodexAdapter()
    adapter.executable = "codex"

    report = adapter.probe()

    assert report["authenticated"] is True
    assert report["auth_detail"] == "ChatGPT"
    assert private_output not in json.dumps(report)


def test_claude_probe_rejects_unstructured_auth_status(monkeypatch: Any) -> None:
    def fake_run(command: list[str], cwd: Path, timeout: int) -> tuple[Any, bool, str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, "2.1.0\n", ""), False, ""
        return subprocess.CompletedProcess(command, 0, "not-json", ""), False, ""

    monkeypatch.setattr(adapters, "_run", fake_run)
    adapter = ClaudeAdapter()
    adapter.executable = "claude"

    report = adapter.probe()

    assert report["available"] is True
    assert report["authenticated"] is None
    assert report["auth_detail"] == "authentication status was not valid JSON"


def test_claude_probe_rejects_unexpected_json_shape(monkeypatch: Any) -> None:
    def fake_run(command: list[str], cwd: Path, timeout: int) -> tuple[Any, bool, str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, "2.1.0\n", ""), False, ""
        return subprocess.CompletedProcess(command, 0, "[]", ""), False, ""

    monkeypatch.setattr(adapters, "_run", fake_run)
    adapter = ClaudeAdapter()
    adapter.executable = "claude"

    report = adapter.probe()

    assert report["authenticated"] is None
    assert report["auth_detail"] == "authentication status had an unexpected shape"


def test_doctor_requires_both_model_sessions_to_be_authenticated() -> None:
    report = {
        "python": {"available": True},
        "git": {"available": True},
        "database": {"available": True},
        "claude": {"available": True, "authenticated": True},
        "codex": {"available": True, "authenticated": False},
    }

    assert _doctor_ready(report) is False
    report["codex"]["authenticated"] = True
    assert _doctor_ready(report) is True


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
