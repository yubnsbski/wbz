from __future__ import annotations

import json
import hashlib
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .models import TaskState, assert_transition, utc_now


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS goals (
    id TEXT PRIMARY KEY,
    statement TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    goal_id TEXT NOT NULL REFERENCES goals(id),
    title TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    state TEXT NOT NULL,
    risk TEXT NOT NULL DEFAULT 'low',
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at TEXT,
    worktree_path TEXT,
    branch_name TEXT,
    last_error TEXT,
    adapter TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    attempt INTEGER NOT NULL,
    role TEXT NOT NULL,
    provider TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    output_json TEXT NOT NULL DEFAULT '{}',
    error_class TEXT
);

CREATE TABLE IF NOT EXISTS agent_specs (
    id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capabilities (
    id TEXT PRIMARY KEY,
    agent_spec_id TEXT NOT NULL REFERENCES agent_specs(id),
    name TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_agent_specs (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    agent_spec_id TEXT NOT NULL REFERENCES agent_specs(id),
    assigned_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS failure_patterns (
    id TEXT PRIMARY KEY,
    signature TEXT NOT NULL,
    occurrences INTEGER NOT NULL DEFAULT 1,
    last_task_id TEXT REFERENCES tasks(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    provider TEXT NOT NULL,
    decision TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS risk_events (
    id TEXT PRIMARY KEY,
    task_id TEXT REFERENCES tasks(id),
    level TEXT NOT NULL,
    code TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS collaborator_invitations (
    id TEXT PRIMARY KEY,
    repository TEXT NOT NULL,
    username TEXT NOT NULL,
    permission TEXT NOT NULL CHECK (permission = 'pull'),
    consent_evidence TEXT NOT NULL,
    status TEXT NOT NULL,
    github_invitation_id TEXT,
    error_detail TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(repository, username)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT REFERENCES tasks(id),
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS control_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    mode TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

INSERT OR IGNORE INTO control_state(singleton, mode, updated_at)
VALUES(1, 'running', CURRENT_TIMESTAMP);

CREATE INDEX IF NOT EXISTS idx_tasks_runnable ON tasks(state, available_at, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_task ON audit_events(task_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_failure_patterns_updated ON failure_patterns(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_collaborator_invitations_created
ON collaborator_invitations(created_at DESC);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA)

    def create_goal(self, statement: str, repository_path: str) -> dict[str, Any]:
        now = utc_now()
        goal_id = uuid.uuid4().hex
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO goals(id, statement, repository_path, created_at, updated_at) VALUES(?,?,?,?,?)",
                (goal_id, statement, str(Path(repository_path).resolve()), now, now),
            )
        self.audit(None, "goal.created", "human", {"goal_id": goal_id, "statement": statement})
        return self.get_goal(goal_id)

    def create_task(self, goal_id: str, title: str, repository_path: str) -> dict[str, Any]:
        now = utc_now()
        task_id = uuid.uuid4().hex
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO tasks(
                    id, goal_id, title, repository_path, state, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?)""",
                (
                    task_id,
                    goal_id,
                    title,
                    str(Path(repository_path).resolve()),
                    TaskState.QUEUED.value,
                    now,
                    now,
                ),
            )
        self.audit(task_id, "task.created", "control-plane", {"goal_id": goal_id, "title": title})
        return self.get_task(task_id)

    def get_goal(self, goal_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone()
        if row is None:
            raise KeyError(goal_id)
        return dict(row)

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        return dict(row)

    def list_goals(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM goals ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def list_tasks(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def list_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["output"] = json.loads(item.pop("output_json"))
            result.append(item)
        return result

    def list_reviews(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM reviews ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    def list_risk_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM risk_events ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.pop("details_json"))
            result.append(item)
        return result

    def ensure_agent_spec(
        self, spec: dict[str, Any], status: str = "verified"
    ) -> dict[str, Any]:
        now = utc_now()
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO agent_specs(id, status, spec_json, created_at, updated_at)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       status=excluded.status,
                       spec_json=excluded.spec_json,
                       updated_at=excluded.updated_at""",
                (spec["id"], status, json.dumps(spec), now, now),
            )
        return self.get_agent_spec(spec["id"])

    def get_agent_spec(self, spec_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM agent_specs WHERE id=?", (spec_id,)
            ).fetchone()
        if row is None:
            raise KeyError(spec_id)
        item = dict(row)
        item["spec"] = json.loads(item.pop("spec_json"))
        return item

    def ensure_capability(
        self, agent_spec_id: str, name: str, evidence: list[str]
    ) -> dict[str, Any]:
        now = utc_now()
        capability_id = f"capability:{name}"
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO capabilities(
                       id, agent_spec_id, name, evidence_json, created_at, updated_at
                   ) VALUES(?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       agent_spec_id=excluded.agent_spec_id,
                       evidence_json=excluded.evidence_json,
                       updated_at=excluded.updated_at""",
                (
                    capability_id,
                    agent_spec_id,
                    name,
                    json.dumps(evidence),
                    now,
                    now,
                ),
            )
        return self.get_capability(capability_id)

    def get_capability(self, capability_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM capabilities WHERE id=?", (capability_id,)
            ).fetchone()
        if row is None:
            raise KeyError(capability_id)
        item = dict(row)
        item["evidence"] = json.loads(item.pop("evidence_json"))
        return item

    def find_capability(self, name: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM capabilities WHERE name=? ORDER BY updated_at DESC LIMIT 1",
                (name,),
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["evidence"] = json.loads(item.pop("evidence_json"))
        return item

    def list_capabilities(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM capabilities ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["evidence"] = json.loads(item.pop("evidence_json"))
            result.append(item)
        return result

    def record_capability_outcome(self, name: str, succeeded: bool) -> None:
        field = "success_count" if succeeded else "failure_count"
        with self.transaction() as connection:
            connection.execute(
                f"UPDATE capabilities SET {field}={field}+1, updated_at=? WHERE name=?",
                (utc_now(), name),
            )

    def assign_task_agent_spec(self, task_id: str, agent_spec_id: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO task_agent_specs(task_id, agent_spec_id, assigned_at)
                   VALUES(?,?,?)
                   ON CONFLICT(task_id) DO UPDATE SET
                       agent_spec_id=excluded.agent_spec_id,
                       assigned_at=excluded.assigned_at""",
                (task_id, agent_spec_id, utc_now()),
            )
        self.audit(
            task_id,
            "agent_spec.assigned",
            "registry",
            {"agent_spec_id": agent_spec_id},
        )

    def get_task_agent_spec(self, task_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT agent_specs.*
                   FROM task_agent_specs
                   JOIN agent_specs ON agent_specs.id=task_agent_specs.agent_spec_id
                   WHERE task_agent_specs.task_id=?""",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["spec"] = json.loads(item.pop("spec_json"))
        return item

    def record_failure_pattern(self, task_id: str, signature: str) -> dict[str, Any]:
        pattern_id = hashlib.sha256(signature.encode("utf-8")).hexdigest()
        now = utc_now()
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO failure_patterns(
                       id, signature, occurrences, last_task_id, created_at, updated_at
                   ) VALUES(?,?,1,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       occurrences=failure_patterns.occurrences+1,
                       last_task_id=excluded.last_task_id,
                       updated_at=excluded.updated_at""",
                (pattern_id, signature, task_id, now, now),
            )
            row = connection.execute(
                "SELECT * FROM failure_patterns WHERE id=?", (pattern_id,)
            ).fetchone()
        return dict(row)

    def list_failure_patterns(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM failure_patterns ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def generated_agent_specs_since(self, since: str) -> int:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT COUNT(*) AS count FROM agent_specs
                   WHERE created_at>=? AND id NOT LIKE 'builtin_%'""",
                (since,),
            ).fetchone()
        return int(row["count"])

    def update_goal(self, goal_id: str, statement: str) -> dict[str, Any]:
        cleaned = statement.strip()
        if not cleaned:
            raise ValueError("goal statement cannot be empty")
        with self.transaction() as connection:
            result = connection.execute(
                "UPDATE goals SET statement=?, updated_at=? WHERE id=?",
                (cleaned, utc_now(), goal_id),
            )
            if result.rowcount != 1:
                raise KeyError(goal_id)
        self.audit(None, "goal.updated", "human", {"goal_id": goal_id, "statement": cleaned})
        return self.get_goal(goal_id)

    def recover_interrupted_tasks(self) -> list[str]:
        interrupted = {
            TaskState.PLANNING.value,
            TaskState.EXECUTING.value,
            TaskState.VERIFYING.value,
            TaskState.REVIEWING.value,
        }
        placeholders = ",".join("?" for _ in interrupted)
        with self.transaction() as connection:
            rows = connection.execute(
                f"SELECT id, state FROM tasks WHERE state IN ({placeholders})",
                tuple(sorted(interrupted)),
            ).fetchall()
            now = utc_now()
            for row in rows:
                connection.execute(
                    """UPDATE tasks
                       SET state='queued', last_error='interrupted process recovered', updated_at=?
                       WHERE id=?""",
                    (now, row["id"]),
                )
        for row in rows:
            self.audit(
                row["id"],
                "task.recovered",
                "control-plane",
                {"from": row["state"], "to": TaskState.QUEUED.value},
            )
        return [str(row["id"]) for row in rows]

    def next_runnable_task(self) -> dict[str, Any] | None:
        now = utc_now()
        with self.connect() as connection:
            row = connection.execute(
                """SELECT * FROM tasks
                   WHERE state='queued'
                      OR (state='waiting_capacity' AND available_at IS NOT NULL AND available_at <= ?)
                   ORDER BY created_at ASC LIMIT 1""",
                (now,),
            ).fetchone()
        return dict(row) if row else None

    def transition(
        self,
        task_id: str,
        target: TaskState | str,
        actor: str,
        payload: dict[str, Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        target_state = TaskState(target)
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            current = TaskState(row["state"])
            assert_transition(current, target_state)

            allowed_fields = {
                "risk",
                "available_at",
                "worktree_path",
                "branch_name",
                "last_error",
                "adapter",
                "attempts",
            }
            invalid = set(fields) - allowed_fields
            if invalid:
                raise ValueError(f"unsupported task fields: {sorted(invalid)}")
            updates = {"state": target_state.value, "updated_at": utc_now(), **fields}
            assignments = ", ".join(f"{key}=?" for key in updates)
            connection.execute(
                f"UPDATE tasks SET {assignments} WHERE id=?",
                (*updates.values(), task_id),
            )

        self.audit(
            task_id,
            "task.transition",
            actor,
            {"from": current.value, "to": target_state.value, **(payload or {})},
        )
        return self.get_task(task_id)

    def increment_attempts(self, task_id: str) -> int:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE tasks SET attempts=attempts+1, updated_at=? WHERE id=?",
                (utc_now(), task_id),
            )
            attempts = connection.execute(
                "SELECT attempts FROM tasks WHERE id=?", (task_id,)
            ).fetchone()["attempts"]
        return int(attempts)

    def start_run(self, task_id: str, attempt: int, role: str, provider: str) -> str:
        run_id = uuid.uuid4().hex
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO runs(id, task_id, attempt, role, provider, status, started_at)
                   VALUES(?,?,?,?,?,'running',?)""",
                (run_id, task_id, attempt, role, provider, utc_now()),
            )
        return run_id

    def finish_run(
        self,
        run_id: str,
        status: str,
        output: dict[str, Any],
        error_class: str | None = None,
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """UPDATE runs SET status=?, ended_at=?, output_json=?, error_class=?
                   WHERE id=?""",
                (status, utc_now(), json.dumps(output), error_class, run_id),
            )

    def add_review(self, task_id: str, provider: str, payload: dict[str, Any]) -> str:
        review_id = uuid.uuid4().hex
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO reviews(id, task_id, provider, decision, payload_json, created_at) VALUES(?,?,?,?,?,?)",
                (
                    review_id,
                    task_id,
                    provider,
                    payload["decision"],
                    json.dumps(payload),
                    utc_now(),
                ),
            )
        self.audit(task_id, "review.recorded", provider, payload)
        return review_id

    def add_risk_event(
        self, task_id: str | None, level: str, code: str, details: dict[str, Any]
    ) -> str:
        event_id = uuid.uuid4().hex
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO risk_events(id, task_id, level, code, details_json, created_at) VALUES(?,?,?,?,?,?)",
                (event_id, task_id, level, code, json.dumps(details), utc_now()),
            )
        self.audit(task_id, "risk.detected", "policy", {"level": level, "code": code, **details})
        return event_id

    def record_collaborator_invitation(
        self,
        repository: str,
        username: str,
        permission: str,
        consent_evidence: str,
        status: str,
        error_detail: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        invitation_id = uuid.uuid4().hex
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO collaborator_invitations(
                       id, repository, username, permission, consent_evidence, status,
                       error_detail, created_at, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(repository, username) DO UPDATE SET
                       consent_evidence=excluded.consent_evidence,
                       status=excluded.status,
                       error_detail=excluded.error_detail,
                       updated_at=excluded.updated_at""",
                (
                    invitation_id,
                    repository,
                    username,
                    permission,
                    consent_evidence,
                    status,
                    error_detail,
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT id FROM collaborator_invitations WHERE repository=? AND username=?",
                (repository, username),
            ).fetchone()
        return self.get_collaborator_invitation_by_id(str(row["id"]))

    def update_collaborator_invitation(
        self,
        invitation_id: str,
        status: str,
        github_invitation_id: str | None = None,
        error_detail: str | None = None,
    ) -> dict[str, Any]:
        with self.transaction() as connection:
            cursor = connection.execute(
                """UPDATE collaborator_invitations
                   SET status=?, github_invitation_id=?, error_detail=?, updated_at=?
                   WHERE id=?""",
                (status, github_invitation_id, error_detail, utc_now(), invitation_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(invitation_id)
        return self.get_collaborator_invitation_by_id(invitation_id)

    def get_collaborator_invitation(
        self, repository: str, username: str
    ) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT * FROM collaborator_invitations
                   WHERE repository=? AND username=?""",
                (repository, username),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_collaborator_invitation_by_id(self, invitation_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM collaborator_invitations WHERE id=?", (invitation_id,)
            ).fetchone()
        if row is None:
            raise KeyError(invitation_id)
        return dict(row)

    def list_collaborator_invitations(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT * FROM collaborator_invitations
                   ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def count_collaborator_invitations_today(self) -> int:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT COUNT(*) AS total FROM collaborator_invitations
                   WHERE substr(created_at, 1, 10) = substr(?, 1, 10)""",
                (utc_now(),),
            ).fetchone()
        return int(row["total"])

    def audit(
        self,
        task_id: str | None,
        event_type: str,
        actor: str,
        payload: dict[str, Any],
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO audit_events(task_id, event_type, actor, payload_json, created_at) VALUES(?,?,?,?,?)",
                (task_id, event_type, actor, json.dumps(payload), utc_now()),
            )

    def list_audit_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    def set_control_mode(self, mode: str, actor: str = "human") -> None:
        if mode not in {"running", "paused", "stopped"}:
            raise ValueError(mode)
        with self.transaction() as connection:
            connection.execute(
                "UPDATE control_state SET mode=?, updated_at=? WHERE singleton=1",
                (mode, utc_now()),
            )
        self.audit(None, "control.changed", actor, {"mode": mode})

    def get_control_mode(self) -> str:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT mode FROM control_state WHERE singleton=1"
            ).fetchone()
        return str(row["mode"])

    def dashboard_snapshot(self) -> dict[str, Any]:
        return {
            "control_mode": self.get_control_mode(),
            "goals": self.list_goals(),
            "tasks": self.list_tasks(),
            "runs": self.list_runs(),
            "reviews": self.list_reviews(),
            "risk_events": self.list_risk_events(),
            "capabilities": self.list_capabilities(),
            "failure_patterns": self.list_failure_patterns(),
            "collaborator_invitations": self.list_collaborator_invitations(),
            "events": self.list_audit_events(limit=50),
        }
