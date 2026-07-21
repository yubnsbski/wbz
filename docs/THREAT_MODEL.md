# WBZ v0.1 threat model

## Protected assets

- source repository outside task worktrees;
- WBZ policy, constitution, state, and audit evidence;
- user credentials and secrets;
- human control over goals, boundaries, and irreversible actions;
- finite Claude, Codex, CPU, storage, and attention capacity.

## Primary threats and controls

| Threat | v0.1 control | Residual risk |
|---|---|---|
| Model modifies unrelated files | isolated worktree, changed-path policy, rollback | allowed repository tests can still be dangerous |
| Infinite repair loop | maximum attempts, repeated-failure signature, quarantine | a bounded attempt may still be expensive |
| Agent proliferation | repeated-gap gate, deterministic evaluation requirement, daily limit | failure signatures may overgeneralize |
| Self-approval | separate builder/reviewer runs, deterministic checks, trial promotion | models may share incorrect assumptions |
| Evaluation weakening | generated commands must equal repository policy | repository owner can configure weak checks |
| Permission escalation | fixed tool ceiling, required denies, human wait | CLI sandbox is not OS virtualization |
| Capacity exhaustion | `waiting_capacity` with delayed retry | provider reset time may be unavailable |
| Authentication loss | `waiting_human` and high-risk event | CLI error text may change |
| Restart during execution | active-state recovery and persisted worktree | interruption can leave partial task changes |
| localhost cross-site control | Host, Origin, Fetch Metadata, JSON checks, CSP | trusted local processes can still call the API |
| Silent external publication | no push/PR/merge/deploy runtime tools | human or another process can publish worktrees |
| Duplicate or excessive outreach | disabled by default, atomic pre-send claim, persisted daily cap, two-message ceiling, reply and opt-out suppression | a separate sender could bypass WBZ entirely |
| Unknown delivery result | failure/interruption moves the contact to `review_required`; no automatic retry | a human may still misclassify the external result |

## Explicit non-goals

WBZ v0.1 does not claim to safely execute hostile code, provide kernel-level isolation,
prove model intent, or replace human responsibility for high-impact decisions.

## Review questions

- Can any model change its own evaluator, policy, or tool ceiling?
- Can any failure path bypass the attempt limit?
- Can data leave the machine without an explicit human-owned action?
- Is every promoted Capability backed by reproducible evidence?
- Can every repository change be identified and discarded?
