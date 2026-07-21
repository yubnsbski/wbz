import json
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from wbz.config import DEFAULT_CONFIG
from wbz.db import Database
from wbz.orchestrator import Orchestrator
from wbz.outreach import OutreachPolicy, OutreachScheduler
from wbz.server import create_server
from wbz.worktree import WorktreeManager


def test_loopback_api_exposes_status_and_controls(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    outreach = OutreachScheduler(
        database,
        OutreachPolicy(
            enabled=True,
            max_follow_ups=2,
            follow_up_delays_days=(7, 21),
            daily_send_cap=3,
        ),
    )
    contact = outreach.register_contact(
        email="reviewer@example.com",
        display_name="Independent Reviewer",
        initial_message_ref="gmail-message:initial",
        initial_sent_at="2026-01-01T09:00:00Z",
    )
    claimed = outreach.claim_follow_up(
        str(contact["id"]), "2026-01-08T09:00:00Z"
    )
    orchestrator = Orchestrator(
        DEFAULT_CONFIG, database, WorktreeManager(tmp_path / "worktrees"), adapters={}
    )
    server = create_server(database, orchestrator, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urlopen(base + "/api/v1/health", timeout=5) as response:
            health = json.loads(response.read())
        assert health == {"status": "ok", "control_mode": "running"}

        with urlopen(base + "/api/v1/status", timeout=5) as response:
            status = json.loads(response.read())
        assert status["outreach_contacts"][0]["id"] == contact["id"]
        assert status["outreach_contacts"][0]["status"] == "attempting"
        assert status["outreach_dispatches"][0]["id"] == claimed["dispatch"]["id"]
        assert status["outreach_dispatches"][0]["status"] == "attempting"

        request = Request(
            base + "/api/v1/control",
            data=json.dumps({"action": "pause"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            changed = json.loads(response.read())
        assert changed == {"mode": "paused"}
        assert database.get_control_mode() == "paused"

        with urlopen(base + "/", timeout=5) as response:
            page = response.read().decode()
            csp = response.headers["Content-Security-Policy"]
        assert "WBZ CONTROL ROOM" in page
        assert 'src="/static/app.js"' in page
        assert "script-src 'self'" in csp

        with urlopen(base + "/static/app.js", timeout=5) as response:
            script = response.read().decode()
        assert "failure_patterns" in script
        assert "/api/v1/control" in script
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_non_loopback_bind_is_rejected(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    orchestrator = Orchestrator(
        DEFAULT_CONFIG, database, WorktreeManager(tmp_path / "worktrees"), adapters={}
    )
    try:
        create_server(database, orchestrator, "0.0.0.0", 0)
    except ValueError as error:
        assert "loopback" in str(error)
    else:
        raise AssertionError("non-loopback server was accepted")


def test_cross_site_and_non_json_writes_are_rejected(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    orchestrator = Orchestrator(
        DEFAULT_CONFIG, database, WorktreeManager(tmp_path / "worktrees"), adapters={}
    )
    server = create_server(database, orchestrator, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/api/v1/control"
    try:
        external = Request(
            url,
            data=b'{"action":"stop"}',
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
            method="POST",
        )
        try:
            urlopen(external, timeout=5)
        except HTTPError as error:
            assert error.code == 403
        else:
            raise AssertionError("external Origin was accepted")

        non_json = Request(
            url,
            data=b'{"action":"stop"}',
            headers={"Content-Type": "text/plain"},
            method="POST",
        )
        try:
            urlopen(non_json, timeout=5)
        except HTTPError as error:
            assert error.code == 415
        else:
            raise AssertionError("non-JSON write was accepted")
        assert database.get_control_mode() == "running"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
