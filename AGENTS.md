# WBZ repository guidance

- Use Python 3.12 or newer.
- Install development dependencies with `python -m pip install -e ".[dev]"`.
- Run `python -m pytest` before proposing changes.
- Keep the kernel deterministic; model output must never perform state transitions directly.
- New external side effects require a policy rule, an audit event, and a test.
- Do not add API-key based services to the default runtime.
- Keep the dashboard functional without a frontend build step.
