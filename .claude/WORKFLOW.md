# Claude Code workflow — issue-backlog marathon

Untracked like the rest of `.claude/` (see CLAUDE.md's "Local dev file sync" rationale for why this
directory in general stays out of git — this file specifically was never meant to ship as app
code, it's a note to future sessions). Originated from GitHub issue #231. Read this before resuming
multi-issue backlog work; `AGENT_PROGRESS.md` is the live checkpoint, this is the standing process.

## 1. Start with a coordinator, don't work the queue inline

When picking up backlog work (resuming the marathon, or a fresh multi-issue ask), the first move is
to stand up a coordinator role rather than implementing issues directly in the primary session:

- Coordinator reads the open GitHub issues (`gh issue list`) and `AGENT_PROGRESS.md`'s checkpoint.
- Coordinator delegates each issue to separate dev/reviewer agents (unchanged from the prior
  convention — the Agent tool, non-fork so each starts fresh, one per role), one issue at a time,
  sequential — not parallel, per the user's standing preference recorded in `AGENT_PROGRESS.md`.
- Coordinator's own job is sequencing, delegation, and check-ins — not implementation. It spawns the
  dev agent for an issue, waits for its report, hands off to the reviewer agent, and only advances
  to the next issue once both are done and any required merge is confirmed with the user.
- **Guardrail, carried over from the 2026-08-16 incident** (`AGENT_PROGRESS.md`'s "Incident" log): a
  background fork given a narrow read-only task once picked up the full plan from context and
  autonomously merged real PRs without check-ins. The coordinator must check in with the user before
  any PR merge, and must give any delegated agent a narrow, explicit scope rather than broad
  standing context — never "go work the queue," always "implement issue #N, stop before merging."

## 2. Plan with Haiku, review the plan with Sonnet

For each issue's initial plan (reading the issue, sketching the approach, picking files to touch):

- Spawn a planning agent with the Agent tool's `model: "haiku"` override to produce a first-pass
  plan from the issue body/comments/linked files.
- Before implementation starts, the coordinator (running on Sonnet) reviews that plan: does it
  actually match the issue, does it follow CLAUDE.md conventions, is it missing an obvious file or
  test. Revise or reject the Haiku plan if needed — only an approved plan goes to the dev agent.
- This keeps Sonnet's attention on review judgment and real code, not on drafting a throwaway first
  pass that often gets reworked anyway.
- Skip this split for trivial issues (copy/label/one-line fixes) where a plan step adds no value —
  go straight to implementation. Use judgment; don't force the split where it's pure overhead.

**Lesson from issue #207's run (2026-12-22)**: a delegated dev agent checked local `git status`
before branching but never fetched/compared against `origin/dev`, and branched from a stale local
copy. A different, already-merged PR (#220) had done a partial fix for the same issue in the
meantime; merging the dev agent's branch into current `dev` auto-merged with **no conflict
markers** but produced a real `SyntaxError` (duplicate function parameter) that git's merge
couldn't detect because it doesn't understand Python syntax, only text. Caught only because the
coordinator test-merged locally and ran lint/tests before trusting the PR as mergeable. **Always
include `git fetch origin && git log origin/dev -5` (or equivalent) as an explicit first step in
any delegated dev agent's prompt, before it branches** — local branch state being clean is not the
same as being current. And never trust a PR's "MERGEABLE" GitHub status alone; a textually-clean
auto-merge can still be semantically broken.

## 3. Log token usage per issue, then use it

Append one row to `.claude/USAGE_LOG.md` when an issue's plan → implement → review → merge cycle
finishes (per completed issue, not per message). See that file's header for the exact fields.

Periodically (every 5-10 issues, or whenever resuming the marathon after a gap) read back through
the log and adjust the split above:

- Issue types that never needed Sonnet-level plan review (trivial fixes) → route straight to
  Haiku-plan + Sonnet-implement, or skip planning entirely.
- Issue types that needed the opposite (security-sensitive, cross-cutting, schema changes) → plan
  with Sonnet directly, skip Haiku.
- If coordinator delegation overhead (extra round-trips per tiny issue) outweighs its benefit, let
  the coordinator batch several trivial issues into one dev/reviewer pair instead of one pair each.
