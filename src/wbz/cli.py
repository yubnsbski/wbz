from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .adapters import build_adapters
from .config import load_config, resolve_runtime_paths, write_default_config
from .db import Database
from .models import utc_now
from .orchestrator import Orchestrator
from .outreach import OutreachDisabled, OutreachPolicy, OutreachScheduler
from .server import serve
from .worktree import WorktreeManager


def runtime(config_path: str) -> tuple[dict[str, Any], Database, Orchestrator]:
    config, resolved_config = load_config(config_path)
    paths = resolve_runtime_paths(config, resolved_config)
    database = Database(paths["database"])
    orchestrator = Orchestrator(
        config,
        database,
        WorktreeManager(paths["worktree_root"]),
        build_adapters(config),
    )
    return config, database, orchestrator


def outreach_runtime(config_path: str) -> OutreachScheduler:
    config, resolved_config = load_config(config_path)
    paths = resolve_runtime_paths(config, resolved_config)
    database = Database(paths["database"])
    return OutreachScheduler(database, OutreachPolicy.from_config(config))


def print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def cmd_init(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    if not config_path.exists():
        write_default_config(config_path)
    config, resolved = load_config(config_path)
    paths = resolve_runtime_paths(config, resolved)
    Database(paths["database"])
    WorktreeManager(paths["worktree_root"])
    print_json(
        {
            "config": str(config_path),
            "database": str(paths["database"]),
            "worktree_root": str(paths["worktree_root"]),
        }
    )
    return 0


def _git_probe() -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["git", "--version"],
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
            encoding="utf-8",
            errors="replace",
        )
        return {"available": result.returncode == 0, "detail": (result.stdout or result.stderr).strip()}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"available": False, "detail": str(error)}


def cmd_doctor(args: argparse.Namespace) -> int:
    config, database, orchestrator = runtime(args.config)
    report = {
        "python": {"available": True, "detail": sys.version.split()[0]},
        "git": _git_probe(),
        "claude": orchestrator.adapters["claude"].probe(),
        "codex": orchestrator.adapters["codex"].probe(),
        "database": {"available": database.path.exists(), "detail": str(database.path)},
        "policy": {
            "max_attempts": config["runtime"]["max_attempts"],
            "idle_self_improvement": config["runtime"]["idle_self_improvement"],
            "parallel_tasks": config["runtime"]["max_parallel_tasks"],
        },
    }
    report["ready"] = all(
        report[name]["available"] for name in ("python", "git", "claude", "codex", "database")
    )
    print_json(report)
    return 0 if report["ready"] else 1


def cmd_submit(args: argparse.Namespace) -> int:
    _, _, orchestrator = runtime(args.config)
    print_json(orchestrator.submit(args.goal, args.repository))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    config, database, orchestrator = runtime(args.config)
    recovered = database.recover_interrupted_tasks()
    if recovered:
        print_json({"recovered_tasks": recovered})
    recovered_dispatches = OutreachScheduler(
        database, OutreachPolicy.from_config(config)
    ).recover_interrupted_follow_ups()
    if recovered_dispatches:
        print_json({"recovered_dispatches": recovered_dispatches})
    if args.fake:
        orchestrator.use_fake_adapters()
    while True:
        result = orchestrator.run_once()
        if result is not None:
            print_json(result)
        if args.once:
            return 0
        if database.get_control_mode() == "stopped":
            return 0
        time.sleep(max(0.2, args.poll_seconds))


def cmd_status(args: argparse.Namespace) -> int:
    _, _, orchestrator = runtime(args.config)
    print_json(orchestrator.dashboard_snapshot())
    return 0


def cmd_control(args: argparse.Namespace) -> int:
    _, database, _ = runtime(args.config)
    mapping = {"pause": "paused", "resume": "running", "stop": "stopped"}
    database.set_control_mode(mapping[args.command])
    print_json({"mode": mapping[args.command]})
    return 0


def cmd_rollback(args: argparse.Namespace) -> int:
    _, _, orchestrator = runtime(args.config)
    print_json(orchestrator.rollback_task(args.task_id))
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    _, _, orchestrator = runtime(args.config)
    print_json(orchestrator.release_task(args.task_id))
    return 0


def cmd_goal(args: argparse.Namespace) -> int:
    _, database, _ = runtime(args.config)
    print_json(database.update_goal(args.goal_id, args.statement))
    return 0


def cmd_outreach_add(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    contact = scheduler.register_contact(
        email=args.email,
        display_name=args.name,
        initial_message_ref=args.message_ref,
        initial_sent_at=args.sent_at or utc_now(),
    )
    print_json(contact)
    return 0


def cmd_outreach_list(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    print_json(scheduler.list_contacts(limit=args.limit))
    return 0


def cmd_outreach_due(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    try:
        due = scheduler.due_contacts(args.at)
    except OutreachDisabled as error:
        print_json({"enabled": False, "due": [], "reason": str(error)})
        return 0
    print_json({"enabled": True, "due": due})
    return 0


def cmd_outreach_claim(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    print_json(scheduler.claim_follow_up(args.contact_id))
    return 0


def cmd_outreach_dispatches(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    print_json(scheduler.list_dispatches(limit=args.limit))
    return 0


def cmd_outreach_sent(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    print_json(
        scheduler.record_follow_up(
            args.dispatch_id,
            args.message_ref,
            sent_at=args.sent_at,
        )
    )
    return 0


def cmd_outreach_fail(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    print_json(scheduler.fail_follow_up(args.dispatch_id, args.reason))
    return 0


def cmd_outreach_recover(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    print_json({"recovered_dispatches": scheduler.recover_interrupted_follow_ups()})
    return 0


def cmd_outreach_reply(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    print_json(scheduler.record_reply(args.contact_id, args.message_ref))
    return 0


def cmd_outreach_opt_out(args: argparse.Namespace) -> int:
    scheduler = outreach_runtime(args.config)
    print_json(scheduler.opt_out(args.contact_id, args.evidence_ref))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    _, database, orchestrator = runtime(args.config)
    serve(database, orchestrator, args.host, args.port)
    return 0


def _run_git(repository: Path, *arguments: str) -> None:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={repository}", *arguments],
        cwd=repository,
        text=True,
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())


def cmd_demo(args: argparse.Namespace) -> int:
    config, config_path = load_config(args.config)
    config = copy.deepcopy(config)
    config["checks"] = [
        {"name": "unit", "command": [sys.executable, "-m", "unittest", "-q"]}
    ]
    config["policy"]["max_changed_files_low"] = 0
    config["models"]["builder"] = "fake"
    config["models"]["reviewer"] = "fake"

    demo_id = uuid.uuid4().hex[:8]
    demo_root = (config_path.parent / ".wbz" / f"demo-{demo_id}").resolve()
    repository = demo_root / "target"
    repository.mkdir(parents=True)
    (repository / "calculator.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (repository / "test_calculator.py").write_text(
        "import unittest\nfrom calculator import add\n\n"
        "class CalculatorTest(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
        "if __name__ == '__main__':\n    unittest.main()\n",
        encoding="utf-8",
    )
    _run_git(repository, "init", "-b", "main")
    _run_git(repository, "config", "user.name", "WBZ Demo")
    _run_git(repository, "config", "user.email", "demo@wbz.local")
    _run_git(repository, "add", ".")
    _run_git(repository, "commit", "-m", "demo: failing calculator")

    database = Database(demo_root / "state.db")
    orchestrator = Orchestrator(
        config,
        database,
        WorktreeManager(demo_root / "worktrees"),
        build_adapters(config),
    )

    def fake_callback(worktree: Path, prompt: str, spec: Any) -> dict[str, Any]:
        if spec.template == "reviewer":
            return {
                "decision": "pass",
                "critical_issues": [],
                "evidence": ["unit check passed", "change is bounded"],
                "required_actions": [],
                "residual_risks": [],
            }
        target = worktree / "calculator.py"
        target.write_text(
            target.read_text(encoding="utf-8").replace("return a - b", "return a + b"),
            encoding="utf-8",
        )
        return {
            "summary": "repaired calculator addition",
            "changed": True,
            "evidence": ["calculator.py updated"],
        }

    orchestrator.use_fake_adapters(fake_callback)
    submitted = orchestrator.submit("Repair the failing calculator addition test", repository)
    result = orchestrator.run_once()
    print_json(
        {
            "demo_root": str(demo_root),
            "submitted": submitted,
            "result": result,
            "snapshot": orchestrator.dashboard_snapshot(),
        }
    )
    if args.serve:
        serve(database, orchestrator, "127.0.0.1", args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wbz", description="WBZ Sparse Agent Foundry")
    parser.add_argument("--config", default="wbz.yaml", help="Path to wbz.yaml")
    commands = parser.add_subparsers(dest="command", required=True)

    init_parser = commands.add_parser("init", help="Initialize local WBZ state")
    init_parser.set_defaults(func=cmd_init)

    doctor_parser = commands.add_parser("doctor", help="Inspect runtime readiness")
    doctor_parser.set_defaults(func=cmd_doctor)

    submit_parser = commands.add_parser("submit", help="Submit a bounded goal")
    submit_parser.add_argument("--goal", required=True)
    submit_parser.add_argument("--repository", default=".")
    submit_parser.set_defaults(func=cmd_submit)

    run_parser = commands.add_parser("run", help="Run the sparse execution loop")
    run_parser.add_argument("--once", action="store_true")
    run_parser.add_argument("--fake", action="store_true", help="Use offline fake adapters")
    run_parser.add_argument("--poll-seconds", type=float, default=5.0)
    run_parser.set_defaults(func=cmd_run)

    status_parser = commands.add_parser("status", help="Print goals, tasks, and audit evidence")
    status_parser.set_defaults(func=cmd_status)

    for command in ("pause", "resume", "stop"):
        control = commands.add_parser(command, help=f"{command.title()} the control plane")
        control.set_defaults(func=cmd_control)

    rollback_parser = commands.add_parser("rollback", help="Discard an isolated task worktree")
    rollback_parser.add_argument("task_id")
    rollback_parser.set_defaults(func=cmd_rollback)

    release_parser = commands.add_parser("release", help="Release a quarantined task")
    release_parser.add_argument("task_id")
    release_parser.set_defaults(func=cmd_release)

    goal_parser = commands.add_parser("goal", help="Change a top-level goal statement")
    goal_parser.add_argument("goal_id")
    goal_parser.add_argument("--statement", required=True)
    goal_parser.set_defaults(func=cmd_goal)

    outreach_parser = commands.add_parser(
        "outreach", help="Manage a bounded, reply-suppressed follow-up cadence"
    )
    outreach_commands = outreach_parser.add_subparsers(
        dest="outreach_command", required=True
    )

    outreach_add = outreach_commands.add_parser(
        "add", help="Register a previously sent first message"
    )
    outreach_add.add_argument("--email", required=True)
    outreach_add.add_argument("--name", required=True)
    outreach_add.add_argument("--message-ref", required=True)
    outreach_add.add_argument("--sent-at", help="Timezone-aware ISO-8601 timestamp")
    outreach_add.set_defaults(func=cmd_outreach_add)

    outreach_list = outreach_commands.add_parser("list", help="List outreach contacts")
    outreach_list.add_argument("--limit", type=int, default=100)
    outreach_list.set_defaults(func=cmd_outreach_list)

    outreach_due = outreach_commands.add_parser(
        "due", help="List follow-ups currently allowed by policy"
    )
    outreach_due.add_argument("--at", help="Timezone-aware ISO-8601 timestamp")
    outreach_due.set_defaults(func=cmd_outreach_due)

    outreach_claim = outreach_commands.add_parser(
        "claim", help="Atomically reserve one due follow-up before delivery"
    )
    outreach_claim.add_argument("contact_id")
    outreach_claim.set_defaults(func=cmd_outreach_claim)

    outreach_dispatches = outreach_commands.add_parser(
        "dispatches", help="List delivery reservations and outcomes"
    )
    outreach_dispatches.add_argument("--limit", type=int, default=100)
    outreach_dispatches.set_defaults(func=cmd_outreach_dispatches)

    outreach_sent = outreach_commands.add_parser(
        "sent", help="Record a follow-up after a sender confirms delivery"
    )
    outreach_sent.add_argument("dispatch_id")
    outreach_sent.add_argument("--message-ref", required=True)
    outreach_sent.add_argument("--sent-at", help="Timezone-aware ISO-8601 timestamp")
    outreach_sent.set_defaults(func=cmd_outreach_sent)

    outreach_fail = outreach_commands.add_parser(
        "fail", help="Record an uncertain delivery and require human review"
    )
    outreach_fail.add_argument("dispatch_id")
    outreach_fail.add_argument("--reason", required=True)
    outreach_fail.set_defaults(func=cmd_outreach_fail)

    outreach_recover = outreach_commands.add_parser(
        "recover", help="Quarantine interrupted delivery reservations"
    )
    outreach_recover.set_defaults(func=cmd_outreach_recover)

    outreach_reply = outreach_commands.add_parser(
        "reply", help="Record a reply and stop all future follow-ups"
    )
    outreach_reply.add_argument("contact_id")
    outreach_reply.add_argument("--message-ref", required=True)
    outreach_reply.set_defaults(func=cmd_outreach_reply)

    outreach_opt_out = outreach_commands.add_parser(
        "opt-out", help="Stop all future follow-ups for a contact"
    )
    outreach_opt_out.add_argument("contact_id")
    outreach_opt_out.add_argument("--evidence-ref")
    outreach_opt_out.set_defaults(func=cmd_outreach_opt_out)

    serve_parser = commands.add_parser("serve", help="Serve the local audit dashboard")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.set_defaults(func=cmd_serve)

    demo_parser = commands.add_parser("demo", help="Run a zero-cost deterministic vertical slice")
    demo_parser.add_argument("--serve", action="store_true", help="Keep the demo dashboard running")
    demo_parser.add_argument("--port", type=int, default=8765)
    demo_parser.set_defaults(func=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"wbz: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
