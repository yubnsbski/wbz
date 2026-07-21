from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from .models import AdapterResult, AgentSpec
from .registry import package_schema


ERROR_PATTERNS = {
    "capacity": re.compile(r"rate.?limit|usage.?limit|quota|capacity|too many requests", re.I),
    "auth": re.compile(r"unauthorized|authentication|not logged in|invalid token|forbidden", re.I),
    "policy": re.compile(r"permission denied|sandbox|not allowed|policy", re.I),
}


def classify_error(text: str, timed_out: bool = False) -> str:
    if timed_out:
        return "timeout"
    for label, pattern in ERROR_PATTERNS.items():
        if pattern.search(text):
            return label
    return "unknown"


def _resolve_command(name: str) -> str | None:
    direct = shutil.which(name)
    if direct:
        return direct
    if os.name == "nt":
        roaming = Path(os.environ.get("APPDATA", "")) / "npm"
        for suffix in (".cmd", ".ps1", ".exe"):
            candidate = roaming / f"{name}{suffix}"
            if candidate.exists():
                return str(candidate)
    return None


def _command_prefix(executable: str) -> list[str]:
    path = Path(executable)
    if path.suffix.lower() == ".ps1":
        return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", executable]
    return [executable]


def _run(
    command: list[str], cwd: Path, timeout_seconds: int
) -> tuple[subprocess.CompletedProcess[str] | None, bool, str]:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
            encoding="utf-8",
            errors="replace",
        )
        return result, False, ""
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
        stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
        return None, True, stdout + "\n" + stderr


def _probe_output(
    result: subprocess.CompletedProcess[str] | None,
    timed_out: bool,
    captured: str,
) -> str:
    if timed_out or result is None:
        return captured.strip()
    return (result.stdout or result.stderr).strip()


def _probe_version(executable: str, name: str) -> tuple[bool, str]:
    result, timed_out, captured = _run(
        [*_command_prefix(executable), "--version"], Path.cwd(), 15
    )
    available = bool(result and result.returncode == 0)
    detail = _probe_output(result, timed_out, captured)
    if not available and not detail:
        detail = f"{name} version probe failed"
    return available, detail


def _redacted_auth_method(value: Any) -> str:
    if not isinstance(value, str):
        return "logged in"
    normalized = value.casefold()
    known = {
        "claude.ai": "claude.ai",
        "console": "Console",
        "api key": "API key",
        "oauth": "OAuth",
        "bedrock": "Bedrock",
        "vertex": "Vertex AI",
        "foundry": "Microsoft Foundry",
    }
    return known.get(normalized, "logged in")


class ModelAdapter(ABC):
    name: str

    @abstractmethod
    def invoke(
        self,
        prompt: str,
        worktree: Path,
        spec: AgentSpec,
        output_schema: Path | None = None,
    ) -> AdapterResult:
        raise NotImplementedError

    @abstractmethod
    def probe(self) -> dict[str, Any]:
        raise NotImplementedError


class ClaudeAdapter(ModelAdapter):
    name = "claude"

    def __init__(self, timeout_seconds: int = 900, max_turns: int = 12):
        self.timeout_seconds = timeout_seconds
        self.max_turns = max_turns
        self.executable = _resolve_command("claude")

    def probe(self) -> dict[str, Any]:
        if not self.executable:
            return {
                "available": False,
                "authenticated": False,
                "detail": "claude CLI not found",
                "auth_detail": "not checked",
            }
        available, version_detail = _probe_version(self.executable, "claude")
        if not available:
            return {
                "available": False,
                "authenticated": False,
                "detail": version_detail or "claude version probe failed",
                "auth_detail": "not checked",
            }

        auth, auth_timed_out, auth_captured = _run(
            [*_command_prefix(self.executable), "auth", "status", "--json"],
            Path.cwd(),
            15,
        )
        authenticated: bool | None = None
        auth_detail = "authentication status unavailable"
        if auth and auth.returncode == 0:
            try:
                status = json.loads(auth.stdout)
            except json.JSONDecodeError:
                auth_detail = "authentication status was not valid JSON"
            else:
                if not isinstance(status, dict):
                    auth_detail = "authentication status had an unexpected shape"
                else:
                    logged_in = status.get("loggedIn")
                    authenticated = (
                        logged_in if isinstance(logged_in, bool) else None
                    )
                    auth_detail = (
                        _redacted_auth_method(status.get("authMethod"))
                        if authenticated
                        else "not logged in"
                        if authenticated is False
                        else "authentication status omitted loggedIn"
                    )
        elif auth:
            authenticated = False
            auth_output = _probe_output(auth, auth_timed_out, auth_captured)
            auth_detail = (
                "not logged in"
                if "not logged in" in auth_output.casefold()
                else "authentication status command failed"
            )
        elif auth_timed_out:
            auth_detail = "authentication status probe timed out"
        return {
            "available": True,
            "authenticated": authenticated,
            "detail": version_detail,
            "auth_detail": auth_detail,
        }

    @staticmethod
    def _allowed_tools(spec: AgentSpec) -> str:
        tools: list[str] = []
        allowed = set(spec.tools.get("allow", []))
        if "repo.read" in allowed:
            tools.extend(["Read", "Glob", "Grep"])
        if "repo.patch" in allowed:
            tools.extend(["Edit", "Write"])
        if "test.run" in allowed:
            tools.append("Bash")
        return ",".join(dict.fromkeys(tools))

    def invoke(
        self,
        prompt: str,
        worktree: Path,
        spec: AgentSpec,
        output_schema: Path | None = None,
    ) -> AdapterResult:
        if not self.executable:
            return AdapterResult(provider=self.name, ok=False, error_class="unavailable", stderr="claude CLI not found")
        schema = output_schema or package_schema("agent-run-v0.1.json")
        command = [
            *_command_prefix(self.executable),
            "-p",
            prompt,
            "--output-format",
            "json",
            "--json-schema",
            schema.read_text(encoding="utf-8"),
            "--max-turns",
            str(self.max_turns),
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            self._allowed_tools(spec),
            "--no-session-persistence",
        ]
        result, timed_out, captured = _run(command, worktree, self.timeout_seconds)
        if timed_out or result is None:
            return AdapterResult(provider=self.name, ok=False, error_class="timeout", stderr=captured)
        payload: dict[str, Any] = {}
        if result.stdout.strip():
            try:
                envelope = json.loads(result.stdout)
                payload = envelope.get("structured_output") or envelope
            except json.JSONDecodeError:
                payload = {"raw": result.stdout}
        ok = result.returncode == 0
        if ok:
            try:
                schema_payload = json.loads(schema.read_text(encoding="utf-8"))
                Draft202012Validator(schema_payload).validate(payload)
            except (OSError, json.JSONDecodeError, ValidationError) as error:
                return AdapterResult(
                    provider=self.name,
                    ok=False,
                    payload=payload,
                    stdout=result.stdout,
                    stderr=str(error),
                    exit_code=result.returncode,
                    error_class="contract",
                )
        return AdapterResult(
            provider=self.name,
            ok=ok,
            payload=payload,
            stdout=result.stdout,
            stderr=result.stderr,
            exit_code=result.returncode,
            error_class=None if ok else classify_error(result.stderr + result.stdout),
        )


class CodexAdapter(ModelAdapter):
    name = "codex"

    def __init__(self, timeout_seconds: int = 900, sandbox: str = "read-only"):
        self.timeout_seconds = timeout_seconds
        self.sandbox = sandbox
        self.executable = _resolve_command("codex")

    def probe(self) -> dict[str, Any]:
        if not self.executable:
            return {
                "available": False,
                "authenticated": False,
                "detail": "codex CLI not found",
                "auth_detail": "not checked",
            }
        available, version_detail = _probe_version(self.executable, "codex")
        if not available:
            return {
                "available": False,
                "authenticated": False,
                "detail": version_detail or "codex version probe failed",
                "auth_detail": "not checked",
            }

        auth, auth_timed_out, auth_captured = _run(
            [*_command_prefix(self.executable), "login", "status"], Path.cwd(), 15
        )
        auth_output = _probe_output(auth, auth_timed_out, auth_captured)
        authenticated = bool(
            auth
            and auth.returncode == 0
            and auth_output.casefold().startswith("logged in")
        )
        if authenticated:
            normalized = auth_output.casefold()
            if "chatgpt" in normalized:
                auth_detail = "ChatGPT"
            elif "api key" in normalized:
                auth_detail = "API key"
            elif "agent identity" in normalized:
                auth_detail = "agent identity"
            else:
                auth_detail = "logged in"
        elif auth_timed_out:
            auth_detail = "authentication status probe timed out"
        else:
            auth_detail = (
                "not logged in"
                if "not logged in" in auth_output.casefold()
                else "authentication status command failed"
            )
        return {
            "available": True,
            "authenticated": authenticated,
            "detail": version_detail,
            "auth_detail": auth_detail,
        }

    def invoke(
        self,
        prompt: str,
        worktree: Path,
        spec: AgentSpec,
        output_schema: Path | None = None,
    ) -> AdapterResult:
        if not self.executable:
            return AdapterResult(provider=self.name, ok=False, error_class="unavailable", stderr="codex CLI not found")
        schema = output_schema or package_schema("agent-run-v0.1.json")
        with tempfile.TemporaryDirectory(prefix="wbz-codex-") as temp_dir:
            output_path = Path(temp_dir) / "last-message.json"
            command = [
                *_command_prefix(self.executable),
                "exec",
                "--ephemeral",
                "--json",
                "--sandbox",
                self.sandbox,
                "--output-schema",
                str(schema),
                "-o",
                str(output_path),
                prompt,
            ]
            result, timed_out, captured = _run(command, worktree, self.timeout_seconds)
            if timed_out or result is None:
                return AdapterResult(provider=self.name, ok=False, error_class="timeout", stderr=captured)
            events: list[dict[str, Any]] = []
            for line in result.stdout.splitlines():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    events.append({"type": "raw", "text": line})
            payload: dict[str, Any] = {}
            if output_path.exists():
                try:
                    payload = json.loads(output_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    payload = {"raw": output_path.read_text(encoding="utf-8")}
            ok = result.returncode == 0
            if ok:
                try:
                    schema_payload = json.loads(schema.read_text(encoding="utf-8"))
                    Draft202012Validator(schema_payload).validate(payload)
                except (OSError, json.JSONDecodeError, ValidationError) as error:
                    return AdapterResult(
                        provider=self.name,
                        ok=False,
                        payload=payload,
                        events=events,
                        stdout=result.stdout,
                        stderr=str(error),
                        exit_code=result.returncode,
                        error_class="contract",
                    )
            return AdapterResult(
                provider=self.name,
                ok=ok,
                payload=payload,
                events=events,
                stdout=result.stdout,
                stderr=result.stderr,
                exit_code=result.returncode,
                error_class=None if ok else classify_error(result.stderr + result.stdout),
            )


class FakeAdapter(ModelAdapter):
    """Deterministic adapter used for offline demos and tests."""

    name = "fake"

    def __init__(self, payload: dict[str, Any] | None = None, callback: Any = None):
        self.payload = payload or {
            "summary": "fake adapter completed",
            "changed": False,
            "evidence": ["deterministic fake response"],
        }
        self.callback = callback

    def probe(self) -> dict[str, Any]:
        return {"available": True, "authenticated": True, "detail": "offline deterministic adapter"}

    def invoke(
        self,
        prompt: str,
        worktree: Path,
        spec: AgentSpec,
        output_schema: Path | None = None,
    ) -> AdapterResult:
        payload = dict(self.payload)
        if self.callback is not None:
            callback_payload = self.callback(worktree, prompt, spec)
            if callback_payload is not None:
                payload = dict(callback_payload)
        return AdapterResult(provider=self.name, ok=True, payload=payload)


def build_adapters(config: dict[str, Any]) -> dict[str, ModelAdapter]:
    models = config["models"]
    timeout = int(models["timeout_seconds"])
    return {
        "claude": ClaudeAdapter(timeout, int(models["claude_max_turns"])),
        "codex": CodexAdapter(timeout, "read-only"),
        "codex-builder": CodexAdapter(timeout, "workspace-write"),
        "fake": FakeAdapter(),
    }
