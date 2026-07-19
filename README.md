# WBZ

**A sparse agent foundry where AI executes and reviews while humans govern.**

WBZ is a local-first control plane for bounded autonomous software work. It creates an
isolated Git worktree for each task, invokes a builder only when useful, verifies the
result with deterministic checks, and escalates only exceptions and high-risk changes.

> Status: v0.1 is an early vertical-slice implementation. It does not push, open pull
> requests, merge, deploy, read secrets, or run cloud models in CI.

## WABI philosophy

- **Work with limits** — finite retries, capacity-aware pauses, and one task at a time.
- **Act autonomously** — proceed inside explicit boundaries without routine approvals.
- **Build with evidence** — tests, policy results, diffs, and audit events precede trust.
- **Improve through iteration** — preserve validated capabilities, not agent personas.

The full invariants are in [CONSTITUTION.md](CONSTITUTION.md).

## Review in public

WBZ welcomes independent review. Start with the
[architecture](docs/ARCHITECTURE.md), [threat model](docs/THREAT_MODEL.md), and
[contribution guide](CONTRIBUTING.md). Use a design-review issue to challenge a policy
or architecture decision. Report vulnerabilities through [SECURITY.md](SECURITY.md),
not a public exploit description.

## Vertical slice

```text
Goal → isolated worktree → Builder → deterministic checks → Policy
                                                       ├─ low: complete
                                                       ├─ medium: independent review
                                                       └─ high: wait for human
```

State is persisted in SQLite. A restart resumes from the recorded task state. Model
capacity errors become `waiting_capacity`; unsafe or unverifiable changes become
`waiting_human` or `quarantined`.

## Requirements

- Python 3.12+
- Git
- Claude Code authenticated for normal implementation
- Codex CLI authenticated for independent review and diagnosis

No API key or additional paid cloud service is required by WBZ itself.

## Quick start

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
Copy-Item wbz.example.yaml wbz.yaml
.venv\Scripts\wbz --config wbz.yaml init
.venv\Scripts\wbz --config wbz.yaml doctor
```

Run the deterministic, zero-cost demo:

```powershell
.venv\Scripts\wbz --config wbz.yaml demo
```

To keep that populated demo open in the dashboard, run `wbz demo --serve`.

Open the local audit dashboard:

```powershell
.venv\Scripts\wbz --config wbz.yaml serve
```

Then visit `http://127.0.0.1:8765`.

## Operate a repository

Configure allowed checks and policy boundaries in `wbz.yaml`, then submit a bounded goal:

```powershell
wbz --config wbz.yaml submit --repository C:\path\to\repo --goal "Repair the failing parser test"
wbz --config wbz.yaml run --once
wbz --config wbz.yaml status
```

Human controls are deliberately small:

```text
pause · resume · stop · rollback · change goal · release quarantine
```

The v0.1 CLI and localhost API implement all six controls. Use `wbz goal` to change a
top-level goal and `wbz release` to return a quarantined task to the bounded queue.

## Safety boundaries

- Each task runs in `.wbz-worktrees`, never in the source checkout.
- Model tools are constrained; Codex review is read-only.
- Protected paths immediately route to human review.
- Builder and reviewer receive separate contexts.
- Empty-time self-improvement is forbidden.
- Retries and agent-spec creation are bounded by policy.
- Collaborator invitations require explicit opt-in evidence and are fixed to `pull` access.
- The dashboard binds only to loopback.
- Code publication mutations remain outside the v0.1 runtime.

Treat the worktree sandbox as one defense layer, not a security boundary for hostile
code. Review repository checks before running WBZ against untrusted projects.

## Public interfaces

```text
wbz init       initialize SQLite state and worktree storage
wbz doctor     inspect Python, Git, Claude, Codex, and policy readiness
wbz submit     create a goal and queued task
wbz run        execute the sparse loop
wbz status     print the audit snapshot
wbz serve      run the localhost dashboard
wbz pause      stop scheduling new work
wbz resume     resume scheduling
wbz stop       stop the control plane
wbz rollback   discard an isolated task worktree
wbz release    release a quarantined task after human review
wbz goal       change a top-level goal statement
wbz collaborator invite  invite an opted-in contributor with pull-only access
wbz collaborator list    inspect collaborator invitation evidence and outcomes
wbz demo       run an offline deterministic vertical slice
```

## Consent-gated collaborators

WBZ can automatically send a GitHub collaborator invitation after another intake
process has confirmed an explicit opt-in. The automation is deliberately narrow:

- the public repository must be allowlisted;
- an opaque consent evidence reference is mandatory;
- GitHub permission is always sent explicitly as `pull`;
- write, maintain, and admin access cannot be configured;
- invitations are rate-limited, idempotent, and audited.

Enable it for a specific public repository in `wbz.yaml`:

```yaml
collaboration:
  auto_invite_enabled: true
  allowed_repositories:
    - yubnsbski/wbz
  permission: pull
  max_invites_per_day: 3
  require_public_repository: true
```

Then an inbox monitor or another bounded automation may run:

```powershell
wbz collaborator invite `
  --repository yubnsbski/wbz `
  --username octocat `
  --consent-evidence "gmail-message:opaque-id"
```

Store only a `gmail-message:` reference or public GitHub issue/discussion URL as
evidence; do not copy private email content into the WBZ audit log. Failed or interrupted
invitations are never retried automatically. GitHub documents the collaborator endpoint and its
permission levels in the
[REST API documentation](https://docs.github.com/en/rest/collaborators/collaborators).

Published schemas live under [`schemas/`](schemas/). Unknown AgentSpec and review
fields are rejected.

## Development

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\python -m compileall -q src
```

GitHub Actions runs only the deterministic test suite. Claude, Codex, tokens, and API
keys are intentionally absent from CI.

## License

MIT
