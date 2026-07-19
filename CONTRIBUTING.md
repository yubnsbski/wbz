# Contributing to WBZ

WBZ is built in public. Reviews that challenge assumptions, identify missing evidence,
or simplify the control plane are especially valuable.

## Ways to review

- Open a **design review** issue for architecture, governance, or policy concerns.
- Open a **bug report** with a minimal reproduction and observed audit evidence.
- Review a pull request for correctness, security, simplicity, or test quality.
- Propose a schema change with migration and compatibility notes.

Security vulnerabilities should follow [SECURITY.md](SECURITY.md), not a public issue.

## Local setup

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
.venv\Scripts\python -m compileall -q src tests
```

The deterministic demo does not call Claude or Codex:

```powershell
.venv\Scripts\wbz --config wbz.yaml demo
```

## Review checklist

Every change should answer these questions:

1. What bounded problem does this solve?
2. Which authority, path, model, or state transition changes?
3. What deterministic evidence proves the behavior?
4. Can the change be rolled back?
5. Can a generated AgentSpec weaken its own evaluation or permissions?
6. Does the change add an unbounded retry, idle loop, or network side effect?
7. Are failure and capacity states recoverable after restart?

## Pull requests

- Keep changes small and independently reviewable.
- Add or update tests for every control-plane behavior.
- Do not add API keys, model calls, or paid services to CI.
- Do not enable push, merge, deploy, secrets access, or `danger-full-access`.
- Preserve unknown-field rejection in public schemas.
- Include migration notes for state or schema changes.

Builder and reviewer responsibilities must remain separated. A component that creates a
change must not be the sole component that approves it.

## Decision order

When principles conflict, prefer:

```text
Human sovereignty → safety → reversibility → evidence → purpose → efficiency → speed
```
