## What changed

<!-- Describe the bounded change. -->

## Why

<!-- Explain the problem and why this is the smallest useful solution. -->

## Authority and risk

- [ ] No new external side effect or permission
- [ ] No evaluation, stop-condition, or policy weakening
- [ ] Any state/schema migration is documented
- [ ] Rollback remains possible

## Evidence

- [ ] Tests added or updated
- [ ] `python -m pytest` passes
- [ ] `python -m compileall -q src tests` passes
- [ ] Builder and reviewer remain independent

## Reviewer focus

<!-- Name assumptions or boundaries reviewers should try to falsify. -->
