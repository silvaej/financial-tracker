# Token usage log — issue-backlog marathon

Untracked, like the rest of `.claude/`. Append-only: add one row per issue when that issue's full
cycle (plan → implement → review → merge) completes — not per message, not per session. See
`.claude/WORKFLOW.md` for how this log is meant to be reviewed and acted on. Originated from GitHub
issue #231.

Token counts are best-effort (read off the session's own running total / `/cost` if available, or
estimated) — precision doesn't matter, the point is spotting patterns across many issues, not
auditing any single one.

| Issue | Plan model | Implement model | Review model | Approx tokens (in / out) | Notes |
|---|---|---|---|---|---|
| #207 | Haiku (~62k) | Sonnet dev agent (~122k) | Sonnet reviewer agent (~89k) | ~273k across 3 delegated agents, + substantial additional coordinator (Sonnet, this session) time on independent verification | First real run of the coordinator workflow. Haiku's plan was solid and didn't need rework. Dev agent's cost was inflated by a real problem (branched off stale local `dev`, collided with already-merged PR #220) that the coordinator had to catch and fix directly rather than re-delegating — see `WORKFLOW.md`'s "Lesson from issue #207's run". Reviewer agent's cost was inflated by actually running the full verification suite (pytest/mypy/djlint/ruff + a live migration against Docker Postgres) rather than just reading the diff — worth keeping, it's what caught that the resolution was correct, but note this as a cost driver for future estimates. Net: coordinator delegation + the stale-branch incident cost meaningfully more than just implementing this one small issue directly would have — but surfaced a lesson (always fetch origin/dev before branching) that should prevent the same overhead on future issues. |
