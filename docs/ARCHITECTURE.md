# WBZ v0.1 architecture

WBZ separates deterministic authority from exchangeable model intelligence.

```text
Human-on-the-loop
  │ observe · pause · redirect · release · rollback
  ▼
Control plane
  SQLite state machine · policy · audit · capability registry · Agent Factory
  │
  ├── Claude Code: bounded implementation and repair
  ├── Codex: planning, diagnosis, and independent review
  └── Local tools: Git worktree, tests, lint, type checks
```

## State machine

```text
queued → planning → executing → verifying → reviewing → completed
   │          │           │           │           │
   └──────────┴───────────┴───────────┴───────────┤
          waiting_capacity · waiting_human · quarantined · failed · cancelled
```

Interrupted active states recover to `queued` with an explicit audit event. Retry and
capacity decisions remain outside the models.

## Sparse Agent Factory

Agent creation is event-driven, never idle:

```text
repeated verified failure
  → eligibility and daily-limit check
  → AgentSpec proposal
  → schema and permission policy
  → independent spec review
  → trial assignment in isolated worktree
  → deterministic evaluation
  → independent result review
  → promote to verified Capability or quarantine
```

Agent instances are disposable. AgentSpec, evidence, failure patterns, reviews, and
verified Capability records persist.

## Trust boundaries

- Models propose actions; the control plane owns state transitions.
- Tests and policy outrank model confidence.
- Builder and reviewer have separate prompts and runs.
- A generated spec cannot replace built-ins or weaken required stop conditions.
- External GitHub mutations are outside the v0.1 runtime.

## Outreach cadence

External outreach is modeled as a small state machine, separate from message delivery:

```text
active -> attempting -> active
                   `-> exhausted
                   `-> review_required  (failure or interruption)
active/attempting -> replied
active/attempting -> opted_out
```

The scheduler calculates due contacts from persisted timestamps and policy. It cannot
send messages. Before external delivery, it atomically creates a dispatch reservation
and consumes one slot from the persisted daily cap. Delivery adapters then record an
opaque message reference after confirmed success. A failed or interrupted dispatch
moves the contact to `review_required`, preventing automatic retries with an uncertain
delivery outcome. Fixed offsets, replies, opt-outs, reservations, and outcomes survive
restart and are exposed in the audit snapshot.

See [THREAT_MODEL.md](THREAT_MODEL.md) for abuse cases and residual risk.
