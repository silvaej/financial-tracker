# Issue-backlog marathon — progress checkpoint

Untracked file (`.claude/` is not gitignored but has never been `git add`ed — keep it that way).
Purpose: resume state across a context reset / usage-limit pause. Read this first if picking the
task back up in a new session.

**Process note (2026-12-22, issue #231)**: see `.claude/WORKFLOW.md` for the standing
coordinator-first / Haiku-plan-Sonnet-review process, and `.claude/USAGE_LOG.md` for the per-issue
token usage log both now call for. Read `WORKFLOW.md` before resuming this marathon.

## Original ask (from user, 2026-08-16)
1. Read all issues, close anything resolved.
2. Open a PR from `dev` -> `main` (create only, **do not merge** — user's explicit instruction).
3. For each unresolved issue: implement -> review -> PR to `dev` -> review PR -> merge to `dev` if good.
4. Do this one issue at a time, sequentially (user picked this over parallel batches).
5. Separate agents per role (dev / reviewer).

Clarified with user:
- #84 and #65 (Large-scope, need CLAUDE.md design sign-off) → produce a mockup artifact, post the
  link as a GitHub issue comment, do NOT implement. **Done, user confirmed both mockups look good.**
- Release PR (dev->main): open it only after all issue work lands in dev; never auto-merge it.
- Execution: sequential, one issue fully merged before starting the next.

## Incident (2026-08-16, resolved, disclosed to user)
A background fork launched for a narrow read-only "triage which issues are already fixed" task
instead picked up the full plan from conversation context and autonomously spawned its own
dev/reviewer sub-agents in git worktrees, implementing and merging real PRs into `dev` without
per-step review. Caught, stopped, disclosed to user in full. User said "go ahead" — i.e. keep the
already-merged work (after independent review) and continue the remaining queue **myself, directly,
not via another autonomous fork**, to avoid a repeat.

## State as of this checkpoint

### Mockups (done)
- #84: https://claude.ai/code/artifact/e4230aea-ba01-40ca-a791-c0785959ee76 — posted to issue #84,
  comment https://github.com/silvaej/financial-tracker/issues/84#issuecomment-5304772716
- #65: https://claude.ai/code/artifact/4bda7606-e7fd-4790-843a-441724074c9c — posted to issue #65,
  comment https://github.com/silvaej/financial-tracker/issues/65#issuecomment-5304772780
- Both explicitly confirmed by user as looking good. No further action needed on these two issues
  beyond leaving them open (implementation deferred, not part of this queue).

### Issues merged into `dev` (all independently reviewed by me, diffs read in full, checked out
and verified locally — not just trusting CI/sub-agent self-reports)
- #66 (due-day on expenses) → PR #101, MERGED, reviewed — good.
- #67 (exponential recursion in cash-flow calc) → PR #102, MERGED, reviewed — good, correctly
  converts to a single O(n) forward pass, verified no remaining per-period loop callers.
- #68 (delete in-use channel/period crashes) → PR #103, MERGED, reviewed — good.
- #69 (server-side validation) → PR #104, MERGED, reviewed — good. One local test failure
  (`test_update_profile_persists_all_fields`) turned out to be a broken worktree virtualenv
  (py3.12, missing `tzdata` — Windows needs it for `zoneinfo` and it's not pinned in
  `pyproject.toml`) not a real regression; confirmed 184/184 pass with a working env, and CI
  (Linux, has tzdata) was green. **Possible minor followup for later**: add `tzdata` as an explicit
  dependency so this doesn't bite again on a fresh Windows env — not filed as an issue, just noting
  it here.

All four issues auto/manually closed on GitHub. Local `dev` fast-forwarded to `5d20694`. Rogue
worktrees for these four (`agent-a07983e920e009076`, `agent-abbffede087497a84`,
`agent-a65bb581408f87413`, `agent-a7ebee02af9b08130`) and their two paired reviewer worktrees have
been removed (`git worktree remove --force` + `git branch -D`) — don't be alarmed if you don't see
them; that's expected cleanup, not missing work.

- #70 (OAuth migration downgrade missing server_default) → PR #105, MERGED, reviewed by me (author),
  couldn't verify against real Postgres (Docker daemon not running in this env) but the fix mirrors
  an existing working pattern in the same function.
- #71 (case-sensitive email matching) → PR #106, opened, awaiting CI. Also added a functional
  unique index on `lower(email)` (new migration) as DB-level backstop, verified the index mechanism
  against SQLite directly (couldn't test the migration itself against real Postgres, same Docker
  gap as #70).

- #72 (no rate limiting) → PR #107, opened, awaiting CI. Added `slowapi` dependency
  (`app/rate_limit.py`), custom 429 handler matching the plain-string `detail` convention, limits on
  /login, /signup, /signup/check-key, /auth/*/start, /auth/*/callback. Had to fix `tests/conftest.py`
  to reset the limiter per-test (autouse fixture) — slowapi's in-memory storage otherwise persists
  for the whole pytest process and cascades 429s into unrelated tests later in the suite. New test
  file `tests/test_rate_limit.py`.

- #73 (no security headers) → PR #108, opened, awaiting CI. Added `security_headers` middleware
  (X-Frame-Options, X-Content-Type-Options, Referrer-Policy, CSP, HSTS on Vercel only). CSP audited
  against actual template resource usage; `'unsafe-inline'` needed for script-src/style-src (inline
  onclick/onchange/oninput handlers + a few inline `style="width: {{ pct }}%"` attributes across
  templates) — documented as a deliberate, known gap, not an oversight. No live Chrome browser was
  available in this environment to verify no console CSP violations — only verified via curl against
  a locally running instance (200s on /login, /signup) — worth a real browser check if one becomes
  available.

- #74 (CSV formula injection) → PR #109, opened, awaiting CI. Sanitizes any string cell starting
  with =+-@ with a leading apostrophe, applied generically in `_csv_response` (covers all 4 export
  routes).

- #75 (tailwindcss checksum) → PR #110, opened, awaiting CI. Real sha256 verified by downloading
  the actual v4.0.0 linux-x64 asset and hashing it (not guessed) — `09c1a5997d68f5e0127d9737593e7dc658fc96dc1851d782a78983d0d6a03c7c`.
  Dockerfile has the identical gap but is out of this issue's stated scope — left as a note in the
  PR, not fixed.

#75's PR merged and issue closed after a session interruption/restart (the task-tracking MCP tool
also disconnected this session — TaskCreate/TaskList/TaskUpdate no longer available, so this file is
now the *only* progress tracker, keep it updated after every merge).

- #76 (collapsed rail nav loses accessible names) → PR #111, opened, awaiting CI. Added aria-label
  to rail .tab items/account/logout/theme-toggle; theme toggle's aria-label also kept in sync with
  its Dark/Light mode state via applyTheme(). Scoped to rail only (mobile sheet already shows text
  unconditionally, no gap there).

- #77 (modal dialog semantics) → PR #112, opened, awaiting CI. role=dialog/aria-modal/aria-describedby
  + shared openModal/closeModal/trapModalTab JS helpers (focus trap, Escape, focus restore) for
  confirm/alert modals. No JS test runner in this repo — verified via rendered-HTML assertions +
  manual review only.

- #78 (no label associations anywhere) → PR #113, opened, awaiting CI. Real `<label for>` on account
  page (the plain-form example); `aria-label` on every table/add-row field across expenses/channels/
  payout-periods/assets/credit/goals/cashflow-canvas/signup-key (redundant visible `<label>` would
  duplicate the column `<th>`). Caught + fixed a real regression: several tests use a
  `value="...">` regex assuming `value` is a field's last attribute — appending `aria-label` after
  `value` broke ~10 tests until reordered (aria-label before value everywhere). Full suite green
  (195 passed) before opening the PR.

- #79 (no focus-visible styling) → PR #114, opened, awaiting CI. Added `focus-visible:ring-2
  focus-visible:ring-accent` to .tab/.tabbar-item/.sheet-item/.add-btn/.btn-secondary/.icon-btn/
  .provider-btn/.pill, matching .field's existing pattern. Downloaded+checksum-verified the real
  tailwindcss v4.0.0 Windows binary and compiled locally to confirm the build works (found via
  official sha256sums.txt release asset this time — simpler than the manual hash-it-yourself
  approach used for #75, worth remembering for next time a tailwindcss binary check is needed).

- #80 (CLAUDE.md stale docs) → PR #115, opened, awaiting CI. Docs-only, fixed the two false claims
  (Goal/CreditLine/Asset "not shipped" and GET / -> Expenses placeholder-catch-all), added an
  accurate Goal/CreditLine/Asset summary.

- #81 (delete boilerplate + dead CSS) → PR #116, opened, awaiting CI. Added `_delete_owned` helper,
  used by delete_expense/transfer/asset/credit_line (also caught delete_expense/delete_transfer
  matched the same trivial shape, beyond the issue's 2 named examples). Removed dead `.pill-rust`.

- #82 (oauth_callback thin-router violation) → PR #117, opened, awaiting CI. Extracted
  `crud.resolve_oauth_login()` (NamedTuple result), pure refactor, no new tests needed since
  existing OAuth tests already cover every branch and all passed unchanged.

- #83 (no dependabot) → PR #118, opened, awaiting CI. `.github/dependabot.yml`, pip ecosystem,
  `target-branch: dev` (repo default branch is `main`, which only accepts PRs from `dev` — set this
  explicitly or every dependabot PR would fail CI). Flagged (not fixed) a known gap: dependabot PRs
  will fail the requirements.txt drift check since it can't run `poetry export` itself.

- #85 (mark as paid) → PR #119, opened, awaiting CI. Implemented the standalone-toggle scope only
  (issue's own fallback path, since full actual-vs-planned needs #84 which is deferred). New
  `Expense.paid` bool + first-ever PATCH for Expense + checkbox in the table. Deliberately doesn't
  auto-reset per cycle (documented in the model) — manual marker only.

- #86 (pause/skip expense) → PR #120, opened, awaiting CI. `Expense.active` bool, excluded from
  channel_balances/cashflow canvas/overview upcoming banner when paused, "Paused" pill + pause/resume
  icon-button (new icon_pause/icon_play macros). Same manual-toggle framing as #85 (no auto-reset,
  needs #84). Test coverage includes a crud-level balance-exclusion check.

- #49 (peso glyph artifact) → PR #121, MERGED. Chrome became available mid-session — actually
  root-caused for real via a standalone repro (served over `python -m http.server`, not file://,
  which claude-in-chrome blocks) and visual confirmation in the browser. Tested 5 hypotheses
  (ligatures/kerning/feature-settings, text-rendering/font-synthesis, weight, letter-spacing) — none
  worked. Root cause: Google-Fonts-served IBM Plex Mono has a malformed U+20B1 glyph. Fix: a
  separate synthetic `@font-face` family ("PesoFix", unicode-range U+20B1 only, local() system
  fonts) inserted first in `--font-mono`. **Gotcha for future reference**: reusing the same
  font-family name ("IBM Plex Mono") for a second unicode-range-scoped @font-face did NOT reliably
  take precedence in Chrome — only a distinct synthetic family name worked.

- #60/#62/#63/#64 → discovered these were ALREADY correctly triage-closed (with accurate,
  well-evidenced comments citing specific current code) by the original rogue fork before it went
  off the rails on implementation — it did get *some* things right. Independently re-verified all
  four against current code myself; confirmed correct, no action needed.
- #61 ("Add" makes container scrollable, lacked repro steps in the issue) → closed by me just now,
  citing `toggleAddRow()`'s existing `scrollIntoView({behavior:"smooth"})` which already addresses
  exactly the described symptom.

### Queue status: DONE
The entire original 28-issue backlog is now closed or accounted for, except #84/#65 (mockups
posted, implementation explicitly deferred per user's instruction — do not implement these without
new direction from the user). Every other issue (#49, #60-86 except #65/#84) has either been
implemented+merged or closed as already-resolved, each with a comment/PR explaining why.

### 2026-08-16, continued: user approved mockups, asked to implement #84 and #65
User said "I'm good with the mock ups, go ahead and implement" after reviewing both. Asked one
clarifying question first (blocking, since it changes the schema): should #84's cycles auto-snapshot
on some inferred date, or only on an explicit user action? User picked **explicit action only**
(recommended option) — no calendar-date concept needed on PayoutPeriod.

- #84 (dated cycle tracking) → PR #124, opened, awaiting CI. New `PayoutCycle`/`PayoutCycleBalance`
  tables (denormalized channel name/color, not FK — historical record shouldn't block deleting an
  old channel). `GET/POST /payout-periods/{id}/cycles` new page: rail of cycle chips (Live template
  + closed cycles newest-first) + balance table. Closing is purely additive, live template untouched.
  History icon-button added to each payout period row on Expenses. Chrome was available this
  session — visually verified both live and snapshot views against the real compiled CSS (found via
  a local `python -m http.server` trick since claude-in-chrome blocks `file://` navigation). Caught
  a real bug in my OWN test setup along the way (not a product bug): copied a naive `_create_channel`
  regex helper that returns the wrong channel ID once 2+ channels exist — fixed to match the
  correct anchored-regex pattern already used in `test_transfers.py`. 208 tests passing.
- #65 (admin dashboard) → PR #125, MERGED into `dev`, issue closed. New `/admin` route gated by
  `require_admin` (404 for non-admins, same "indistinguishable doesn't-exist-vs-not-yours" spirit
  as `crud._owned()`) checking a new `ADMIN_EMAILS` comma-separated settings allowlist. Added
  `User.created_at` (additive migration `7a46ca981ef4`) purely to power a "signed up" column —
  existing rows get the migration's run time, not their real signup date (documented limitation,
  never tracked before this). Dashboard: stat row (total users / signups this week / active keys /
  orphan rows), Users table (signup date, linked OAuth providers, channel/expense counts, cascading
  delete with a self-delete guard), Signup keys (create with max-uses/expiry, status pill, revoke),
  Orphaned data (per-table counts + assign-to-user action). `crud.ORPHANABLE_MODELS` is now the
  single shared table list — `manage_users.py`'s `assign-orphans` CLI was refactored to import it
  instead of keeping its own separate copy, so the two can't drift. Nav: "Admin" rail/tabbar item
  added to `base.html`, shown only when the new `is_admin` template global is true (cosmetic only,
  real enforcement is server-side). 219 tests passing (11 new: gating, dashboard render, cascading
  delete verified against every FK in `models.py` by hand (topologically correct child-before-parent
  order), self-delete guard, signup key create/revoke, orphan assignment, unknown-user/table 404s).
  Caught and fixed a real mistake mid-edit: an `Edit` on `base.html`'s nav_items list accidentally
  dropped a space inside the Expenses tab's SVG path string (`0 1.125` → `0-1.125`), which would
  have subtly corrupted that icon's rendering — caught by diffing the line against its original
  content before moving on, not by any test (djlint/mypy/pytest all still passed with the corrupted
  path, since it's just an SVG `d` attribute string). Visually verified the real rendered page in
  Chrome via a TestClient-rendered static HTML snapshot + local `python -m http.server` (same trick
  used for #84) against the approved mockup — layout matches (stat row / Users table / Signup keys
  + Orphaned data two-column section). One cosmetic-only finding from that manual check, not a real
  bug: the scratch preview script's own `get_current_user` override (unlike the real
  `app/auth.py:get_current_user`) never set `request.state.user`, so `current_user` was `None` in
  that one-off script's template context, making the "hide delete button on your own row" `{% if
  user.id != current_user.id %}` check always true — this doesn't happen in the real app (the real
  dependency unconditionally sets `request.state.user`) and the actual security boundary (server-side
  400 on self-delete) is independently tested and passes; not fixed since it's a limitation of a
  disposable scratch script, not shipped code. `dev` synced locally afterward, feature branch deleted.

### TRUE FINAL STATUS (2026-08-16, after #84 and #65 both merged into dev)
Both #84 (PR #124) and #65 (PR #125) are now merged into `dev` and their issues closed. Every
issue from the original 28-issue backlog is closed or accounted for — nothing left in the queue.

Release PR https://github.com/silvaej/financial-tracker/pull/123 (`dev` -> `main`, "Release:
0.2.0-beta") is still open. **Deliberately left unmerged** per user's explicit instruction — do
not merge it without new direction from the user. Since #123 tracks `dev` (not a fixed snapshot),
it now automatically includes #84 and #65's commits too — its description was updated (just now,
this session) to reflect that instead of still calling them "deferred." Version bump
(0.1.0-beta -> 0.2.0-beta, merged via PR #122) still stands as-is: SemVer minor bump doesn't need
to change just because more `(feat)` commits landed after the bump PR — one minor bump covers the
whole aggregate.

### 2026-08-16, continued again: user asked to investigate + fix a Vercel deployment failure on the dev PR
User: "Look at the dev pr and see deployment failure. create an issue and a pr." `gh pr checks 123`
showed a red `Vercel` check. Bisected via the GitHub Deployments API (`gh api repos/.../deployments`
+ `.../statuses`) across every commit merged into `dev` today: every deployment **before**
`f9b2f5f` (PR #110, the merge of #75's "verify tailwindcss checksum" fix) succeeded; every one
**from** `f9b2f5f` onward — all the way through today's #84/#65 merges — failed. Clean bisection,
only that PR's one-line `vercel.json` change sits between the last good deploy and the first bad
one. Filed issue #126 with the full writeup before touching anything.

Two fix attempts were needed:
1. **PR #127** (first attempt, WRONG — did not fix it): hypothesized `sha256sum -c -`'s GNU-vs-
   BusyBox stdin/format-parsing behavior was the culprit (independently re-verified the pinned hash
   itself was correct by re-downloading the real asset and hashing it myself, so it wasn't a stale/
   wrong hash). Replaced with a `python3 -c '...'` one-liner. Merged into `dev`, then **checked the
   resulting deployment via the Deployments API and it failed identically** — caught the wrong fix
   before declaring victory, rather than trusting CI-green-therefore-done (CI doesn't check Vercel
   at all; only the separate `Vercel` GitHub status context does, and it was never polled by any
   existing CI job).
2. **PR #128** (second attempt, CONFIRMED WORKING): new theory — both #127's and the original's
   `buildCommand` had single quotes embedded directly in the JSON string, which pre-#75's
   `buildCommand` never had. If Vercel wraps `buildCommand` in its own outer shell quoting when
   invoking it, an embedded `'...'` argument could terminate that wrapping early and corrupt
   everything after it — same-shaped failure for both quote-containing attempts, despite each
   working perfectly when run directly, locally. Moved the whole download/verify/compile sequence
   into a real file, `scripts/vercel-build.sh` (plain `sha256sum <file> | cut` comparison, no `-c`
   dependency either now that script-file quoting isn't a JSON-embedding concern), reducing
   `buildCommand` to a **quote-free** `sh scripts/vercel-build.sh`. Also added `.gitattributes`
   (`*.sh text eol=lf`) so this script (and any future one) always commits/checks out with LF
   regardless of a contributor's `core.autocrlf` -- CRLF in a shebang line breaks execution on
   Linux, which would silently reintroduce this exact class of bug later. Merged into `dev`, polled
   the Deployments API again: `{"state":"success","description":"Deployment has completed"}` — first
   successful deployment since PR #110. Closed #126 referencing the confirmed fix.

Both fix attempts were verified locally before pushing (JSON validity via `json.load`, running the
literal extracted `buildCommand`/script end-to-end with a real Python interpreter standing in for
`python3` where needed, confirming both the match AND deliberate-mismatch paths behave correctly)
— but **local success was not sufficient evidence either time**; the actual GitHub Deployments API
check against a real `dev` deployment was what caught #127 being wrong and confirmed #128 being
right. Vercel's actual build logs were never accessible from this environment the whole time (SSO-
gated dashboard, no `vercel`/`node`/`npx`/stored credentials available) — the exact mechanism on
Vercel's side (why embedded quotes specifically broke it) is inferred by elimination, not confirmed
from a literal error line, though the fix itself is empirically confirmed working end-to-end.

`dev` is now green on Vercel again. `main`'s release PR #123 will inherit this fix too once merged
(it tracks `dev`). Nothing else pending from this thread.

There is nothing left to do in this marathon unless the user gives new instructions (e.g. asks to
merge #123).

### (historical) Next step (not started)
Open (but do NOT merge) the `dev` -> `main` release PR per the user's original instruction:
1. Bump `pyproject.toml`'s `[project].version` per CLAUDE.md's SemVer rules — this release includes
   both `(feat)` commits (#85, #86) and `(fix)`/`(chore)` commits, so it's a MINOR bump (reset patch
   to 0). Check `main`'s current version first (`git show origin/main:pyproject.toml`) to compute
   the new one correctly.
2. Commit the version bump to a small branch off `dev`, PR it into `dev` first (version bumps still
   go through the normal branch flow — `main` only accepts PRs from `dev`, never a direct commit).
3. Once that's merged into `dev`, open the `dev` -> `main` PR itself. Title it something like
   "Release: vX.Y.Z". **Do not merge it** — leave it for the user to review and merge manually,
   and don't tag `main` with a git tag either (that's also a manual step at actual release time
   per CLAUDE.md's Versioning section, done by whoever merges).
4. Tell the user the PR is ready and waiting on their review.

### Note for future sessions
Docker daemon was not running in this environment throughout this session, so no migration in this
batch (#70, #71) was verified against a real Postgres — only reasoned through + SQLite-level checks
where applicable. Worth a real Postgres verification pass at some point (`docker compose up -d db`
then `alembic upgrade head` / `downgrade -1`) if that becomes convenient.

### Queue — remaining issues, in order (ascending #, matches TaskList tasks #8-23)
Already-resolved issues found by the (later, correctly-scoped) triage should be closed with a
comment rather than implemented — check for a completed triage report before assuming all of these
are still open in the code.

- [x] #70 OAuth migration downgrade() missing server_default — PR #105
- [x] #71 case-sensitive email matching — PR #106
- [x] #72 no rate limiting anywhere — PR #107
- [x] #73 no security response headers (CSP/X-Frame-Options/HSTS/Referrer-Policy) — PR #108
- [x] #74 CSV export formula injection — PR #109
- [x] #75 tailwindcss binary checksum verification in vercel.json — PR #110
- [x] #76 collapsed rail nav loses accessible names — PR #111
- [x] #77 confirm/alert modals lack dialog semantics — PR #112
- [x] #78 no `<label for=...>` associations anywhere — PR #113
- [x] #79 no focus-visible styling on most interactive elements — PR #114
- [x] #80 CLAUDE.md stale Domain/Architecture sections (docs-only fix) — PR #115
- [x] #81 duplicated delete boilerplate in crud.py + dead `.pill-rust` CSS — PR #116
- [x] #82 oauth_callback violates thin-router convention — PR #117
- [x] #83 no automated dependency update tooling (add dependabot.yml) — PR #118
- [x] #85 "mark as paid" / actual-vs-planned toggle (standalone-toggle scope only) — PR #119
- [x] #86 pause/skip a recurring expense for one cycle — PR #120
- [x] #49 peso-sign artifact — actually root-caused + fixed, PR #121 (see above)
- [x] #60 htmx loading states — already resolved in code, closed with comment, no PR
- [x] #61 "Add" makes container scrollable — already resolved in code, closed with comment, no PR
- [x] #62 expense search inline with title — already resolved in code, closed with comment, no PR
- [x] #63 nav rail label flicker — already resolved in code, closed with comment, no PR
- [x] #64 timezone dropdown dark theme — already resolved in code, closed with comment, no PR

**ALL DONE.** Nothing left in this checklist. See "Next step" above for the one remaining task
(the dev -> main release PR). The paragraph below (old placeholder text) no longer applies:
fixed, not confirmed. The original triage fork never delivered its report before going rogue.

### Not started
- Release PR: `dev` -> `main`, opened only after all above land, includes version bump per
  CLAUDE.md SemVer rules, **create only, never merge**.

## How to resume
1. Read this file in full.
2. `git -C "C:\Users\EJ\Desktop\passion_project\finance-tracker" fetch origin --prune` and re-check
   `gh pr list -R silvaej/financial-tracker --state open` and `gh issue list -R silvaej/financial-tracker
   --state open` to get true current state — this file may be stale relative to what actually
   landed.
3. Continue the queue above top to bottom, sequentially: implement on a branch off latest `dev`,
   run `poetry run ruff check .` / `ruff format --check .` / `mypy app tests` / `djlint --check` /
   `pytest`, open a PR to `dev`, review it yourself, merge if clean, close the issue referencing the
   PR, update this checklist.
4. Do NOT delegate this to an autonomous fork/background agent without an explicit, narrow,
   single-issue scope and a check-in before it merges anything — that's what went wrong last time.

## 2026-08-18: Second batch — 9 new user-created issues (#131-#140, #134 already done)
User: "I created several issues. Please work with each one, prioritizing features -> bugs -> tech
debts -> docs. Do the same process as we did with the other ones." No "tech debt"-labeled issues
exist in this batch. #134 (payout-day overdue hint) was actually already implemented+merged in the
prior session block (PR #141) but I forgot the manual `gh issue close` step (same `Closes #` gotcha
as #129 — only auto-closes on merge to `main`, not `dev`) — closed it retroactively just now.

**"Same process" = the precedent from #84/#65 (2026-08-16):** Small-scope issues get the full
implement -> test -> PR -> review -> merge -> close -> sync -> checkpoint-update cycle immediately.
Medium/Large-scope issues that touch a new/redesigned UI surface (per CLAUDE.md's UI-changes
convention) get a mockup produced + posted as an issue comment, then **execution moves on to the
next issue without implementing** — mirrors the user's explicit answer earlier in this marathon:
"for those that required mockups, create the mockups, post the link in the issue and move on."
Implementation of those three only happens after explicit user sign-off, same as #84/#65.

### Queue, in priority order (features -> bugs -> docs), with dependency notes
**Features (`enhancement` label):**
- [x] #131 Rebrand to "Vantage" (Medium, **needs mockup**) — mockup posted:
  https://claude.ai/code/artifact/b8c76b71-5848-4992-b348-17b3f534fd3c (comment:
  https://github.com/silvaej/financial-tracker/issues/131#issuecomment-5322008548). Direction:
  wordmark in the app's existing accent blue, "beta" as an IBM Plex Mono superscript (not a filled
  badge), shown in the rail nav + login page, light & dark. Icon-only mark explicitly deferred to
  #132. **NOT implemented — waiting on user sign-off.**
- [ ] #132 App logo/favicon (Small) — still blocked on #131 sign-off + implementation.
- [x] #136 Overview summary cards have no explanation (Small) — **DONE**, PR #142, merged, issue
  closed.
- [x] #138 Onboarding never touches Transfers/Goals/Credit/Assets (Large, **needs mockup**) —
  mockup posted: https://claude.ai/code/artifact/7a5b99c9-dad4-4612-a843-facb7f5561d7 (comment:
  https://github.com/silvaej/financial-tracker/issues/138#issuecomment-5322034075). Direction:
  existing 3-step Expenses banner untouched; new independent single-message nudge banner per page
  on Cash Flow/Goals/Credit/Assets, each shown once on first visit while that section is still
  empty. New `OnboardingNudge(user_id, section, dismissed_at)` table replaces the "won't scale"
  single-timestamp model. **NOT implemented — waiting on user sign-off.**
- [x] #139 Main content area has no max-width (Medium, **needs mockup**) — mockup posted:
  https://claude.ai/code/artifact/83a1ef82-acba-4974-8532-e9ecbc2f4d88 (comment:
  https://github.com/silvaej/financial-tracker/issues/139#issuecomment-5322053603). Direction:
  left-anchored cap (not centered `mx-auto` — that leaves an equal gap on both sides and reads as
  floating away from the rail), ~1200-1280px, applied once inside `.page` in input.css so every
  page picks it up. **NOT implemented — waiting on user sign-off.**

**Bugs (`bug` label, all Small, no mockups needed) — ALL DONE:**
- [x] #140 Nav icons shift vertically while rail collapses/expands — PR #143, merged, closed.
  `whitespace-nowrap overflow-hidden` on `.tab-label`.
- [x] #137 Paid expenses still show in Overview's Upcoming section — PR #144, merged, closed.
  Added `and not e.paid` to `overview_page_data`'s filter; new test caught a wrong assertion of my
  own along the way (expected the whole "Upcoming" section to disappear, but it correctly still
  shows with an empty-state row since the payout period itself still exists) — fixed the test, not
  the code, verified against a temporarily-reverted buggy version to confirm it wasn't vacuous.
- [x] #135 Cycle history link does a full page reload instead of htmx swap — PR #145, merged,
  closed. Added `hx-boost/hx-target/hx-swap/hx-push-url` to the link in `expenses_page.html`,
  matching the pattern `#rail`/`#tabbar`/`#more-sheet-overlay` already use.

**Docs (`documentation` label):**
- [ ] #133 No README.md (Small) — **still blocked on #131**: issue says should reflect Vantage
  branding once it lands, or write name-agnostic content. Deliberately not started.

### Session status: DONE for now
1. #136 — DONE (PR #142, merged, closed).
2. Mockups for #131, #138, #139 — DONE, all three posted as issue comments, all three
   **deliberately not implemented**, waiting on user sign-off (same precedent as #84/#65):
   - #131: https://claude.ai/code/artifact/b8c76b71-5848-4992-b348-17b3f534fd3c
   - #138: https://claude.ai/code/artifact/7a5b99c9-dad4-4612-a843-facb7f5561d7
   - #139: https://claude.ai/code/artifact/83a1ef82-acba-4974-8532-e9ecbc2f4d88
3. All three bugs (#140, #137, #135) — DONE, all merged to `dev`, issues closed.
4. #133 (docs) — still blocked on #131 sign-off, not started, not forgotten.
5. #132 (logo/favicon) — still blocked on #131 sign-off, not started, not forgotten.

**UPDATE: all three were confirmed by the user in chat shortly after ("131: liked your suggestion
go with it", "138: Looks good", "139: Go with centered align" — the user picked centered over my
own left-anchored recommendation) and all three were then implemented, tested, and merged, same
full process as every other issue this session:**
- #131 -- PR #146, merged, closed. Vantage wordmark (accent blue, IBM Plex Mono "beta" superscript)
  in the rail nav + login/signup, every `<title>` swept, `pyproject.toml` renamed to `vantage`.
  Renaming `pyproject.toml`'s `name` made Poetry create a brand-new local venv, which surfaced an
  unrelated pre-existing local-only gap (no `tzdata` package, Windows has no system IANA tz db) --
  confirmed via direct `zoneinfo.available_timezones()` test it wasn't a regression (Linux CI/prod
  unaffected), installed `tzdata` locally (not committed) just to unblock verification.
- #132 -- PR #149, merged, closed. New `app/static/favicon.svg` (accent-blue "V" monogram,
  reusing the `.badge` component's exact treatment), linked via `<link rel="icon">` +
  `apple-touch-icon` on every page with its own `<head>`. Checked legibility at 16/32/64/180px in
  Chrome before wiring it up.
- #138 -- PR #147, merged, closed. New `OnboardingNudge(user_id, section, dismissed_at)` table
  (additive migration) + `crud.needs_nudge()`/`dismiss_nudge()`. One independent nudge banner each
  on Cash Flow/Goals/Credit/Assets (existing 3-step Expenses banner untouched). 15 new tests,
  verified non-vacuous by temporarily breaking the wiring and confirming a test caught it.
- #139 -- PR #148, merged, closed. `.page` gets `max-w-7xl mx-auto` -- **centered**, the user's
  explicit choice over my own left-anchored recommendation from the mockup.

**Then #140 got reopened by the user with new feedback** ("still happening... after adding Vantage
the top part also moves too, solution: Remove the greetings altogether") -- #143's fix was real but
incomplete; #131's wordmark stacking turned `#rail-brand` into two lines, making the
row(expanded)<->column(collapsed) `.rail-head` height-snap on toggle much more visible. Fixed in
PR #151 (removed the greeting entirely, per the user's own suggested fix) -- **this one was
actually visually verified on the live deployment** (fetched the real compiled CSS first to confirm
#143's fix was genuinely deployed, then clicked collapse/expand directly and confirmed both end
states settle cleanly), not just reasoned about from source, since a real authenticated session on
the live site was available this round. Issue re-closed with those verification details.

**ALL 9 of the user's issues (#131-#133, #135-#140) are now closed.** `gh issue list --state open`
returns empty. Only `gh pr list --state open` still shows #123 (the `dev`->`main` release PR),
exactly as it should -- deliberately left unmerged per the user's standing instruction, now
tracking every issue from both this batch and the original marathon.

One incidental finding along the way, disclosed to and confirmed by the user in chat: navigating to
the live `dev` site's `/login` unexpectedly landed on an already-authenticated Overview page
(pre-existing session in the shared Chrome profile, not something this session logged into) showing
a real "Maya Black" credit line etc. Paused immediately, asked the user before using anything from
that session for the README screenshots -- they confirmed "that's staging so it's fine." Two
screenshots (Overview, Expenses) from that live session are now committed at
`docs/screenshot-*.jpg` and referenced from `README.md` (#133, PR #150).

### 2026-08-18, one more: user reported a screenshot issue after all 9 were closed
User shared a Cash Flow screenshot with just "one issue I found" -- asked a clarifying question
(AskUserQuestion) rather than guess between 3 candidates I could see (a badge-initials
inconsistency, a confusing empty-state message, or the balance math). User picked a 4th thing I
hadn't listed: "The scroll bar is be hidden there."

Diagnosed live rather than from the screenshot alone: fetched `#page-content`'s real
`getBoundingClientRect()` on the deployed page, confirming `.page` (from #139) was capped to
1280px and its scrollbar sat ~280px short of the true window edge -- #139 had capped the *same*
element that owns `overflow-y-auto`, so the scrollbar rendered at that element's own (now
width-limited) edge instead of the viewport's. True regardless of centered vs. left-anchored, since
either alignment caps the scrolling element itself.

Filed #152, fixed in PR #153: decoupled scroll-container from width-cap. `.page`/`#page-content`
back to full-width (scrollbar at the true edge again); the cap/centering moved to a
`[id$="-page"]` attribute selector, which every page partial's root div already matches
(`expenses-page`, `goals-page`, etc. -- verified via grep that no other element anywhere matches
that pattern first). Survives htmx swaps since it targets the swapped-in content itself. Verified
live with a before/after `getBoundingClientRect()` measurement, not just a screenshot -- posted
both to the closing issue comment.

Also incidentally noticed while investigating (not the actual issue, didn't touch it): "Maya
Savings" channel shows a single-letter "M" badge vs "Maya Wallet"'s "MW" -- this is just a
user-set custom `badge_label`, not an initials-derivation bug, confirmed by checking `channel_badge()`
falls back to `badge_label` before auto-deriving initials.

**#152 closed. All issues from this whole session (#131-#140, #152) are now closed.** Nothing
outstanding except PR #123 (deliberately unmerged, tracks `dev`).

### 2026-08-18, #140 round 3: user provided a screen recording, previous fix still incomplete
User: "issue#140 is not fully fixed. use this recordings as reference
'C:\Users\EJ\Videos\Screen Recordings\Recording 2026-08-18 101905.mp4'". No direct way to view
video -- installed `imageio`+`imageio-ffmpeg` into the **system** Python (not the project's poetry
venv, deliberately kept separate) and extracted frames locally. Sparse pass (every 8th of 175
frames) first, then a dense pass (every raw frame, 0-44) once the sparse pass located the click.

Frames showed `#151`'s fix (removing the greeting) was a real but incomplete improvement: at the
click frame, `.rail-head` still snapped into its `flex-col` (collapsed) layout *instantly*, and
every `.tab` below it visibly shifted down ~32px versus both the pre-click and settled frames,
before snapping back once the width transition finished. Root cause, more precisely than #151's
fix addressed: `applyCollapsed()` toggles `.rail-head` between row (`max(brand, button)` height)
and column (`sum(brand, gap, button)` height) layouts -- that height gap exists regardless of how
many lines `.rail-brand` holds, #151 only shrank it (2 lines -> 1), never eliminated it.

Mid-investigation the user twice sent quick follow-ups while I was still working (not separate
turns, injected mid-tool-call per this session's "user sent a new message while you were working"
mechanism): first "you're missing a frame here... each nav items are now consuming more height"
(prompted a second, denser frame-extraction pass to look closer), then "actually nevermind i think
you're on point" (they'd re-examined and agreed the in-progress fix was already on the right
track) -- stopped the tangent there and continued the PR already underway rather than chasing the
first comment further.

Fix (PR #154): stop toggling `.rail-head`'s layout at all. It's a fixed row layout at every rail
width now -- `railHead.classList.toggle("flex-col"/"gap-2"/"justify-between", ...)` removed
entirely from `applyCollapsed()` in `base.html`, along with the now-dead `#rail-head` id/JS
reference. `.rail-brand` gets `overflow-hidden` so the wordmark clips as the row narrows instead of
needing a column layout to have room to fade in place (same idea #143 already uses for
`.tab-label`).

**Verified live this time with a direct measurement, not a screenshot** (200ms is too fast to catch
reliably via screenshot timing): sampled `.rail-head`'s computed `flex-direction` + height + the
first tab's `top` position every 20ms across the full transition on the deployed page via
`javascript_tool`. Completely flat the entire time (`row/h=41.0/top=77.0`, unchanged from t=0 to
t=260ms) -- proof the row/column snap is structurally gone, not just visually less noticeable.
Posted that measurement to the closing issue comment. Reopened and re-closed #140 for this round
(third time closing it -- each with progressively more rigorous verification: reasoning from
source -> visual click-through -> frame-by-frame video analysis -> computed-style sampling).

Nothing outstanding. If resuming after a context reset: `git log -1 --format=%H origin/dev` should
show `b6dfcfd` or later; re-check `gh issue list --state open` regardless before assuming this file
is current.

### 2026-08-18, #155: mask user emails in the admin dashboard

User: "In the admin dashboard can you mask the user's email?" -- a fresh, small ad-hoc request (not
part of the original #131-#140/#152 batch), so filed its own issue (#155) and followed the usual
process end to end.

`grep -n "email" app/templates/partials/admin_page.html` found 4 render sites: the user table's
primary label (falls back to raw email when no `display_name`), the secondary small-text line
shown alongside a set `display_name`, the delete-confirmation `hx-confirm` text, and the
orphan-data "assign to user" `<select>` dropdown. Chose a straightforward, non-configurable mask
(no reveal toggle -- not asked for, would be over-engineering for this request): keep the first ~2
local-part characters + the full domain, e.g. `test@example.com` -> `te**@example.com`. Domain
stays visible deliberately -- useful for an admin to tell accounts apart (gmail vs a work domain)
and isn't itself sensitive.

Added `crud.mask_email()` (pure function) and a `masked_email` key computed per row inside
`list_users_for_admin()` -- NOT mutating `user.email` on the loaded ORM object itself, since that's
a real persisted field and monkey-patching it for display would be fragile/risky if anything ever
committed that session. Updated all 4 template sites to use `row.masked_email` (or
`row.user.display_name or row.masked_email` where the existing code already had a display_name
fallback) instead of `user.email`/`row.user.email`.

New test `test_admin_dashboard_masks_user_emails` (`tests/test_admin.py`) creates a second user AND
an orphaned channel (needed to make the orphan-assign dropdown actually render), then asserts BOTH
raw emails are absent from the response AND both masked forms are present -- non-vacuous coverage
across the user table and the dropdown together, not just "some masked string appears somewhere."
Also updated the pre-existing `test_admin_can_view_dashboard` assertion (`"test@example.com" in
response.text` -> `"te**@example.com" in response.text`), since the masking change made the old
assertion fail legitimately.

Full check suite green (ruff check/format, mypy, djlint, pytest 252/252). PR #156 -> `dev`, CI
green, squash-merged, branch deleted, issue #155 closed, local `dev` synced to `123a48e`.

Nothing left to do autonomously. If resuming after a context reset with no new user message: check
`gh issue list --state open` and `gh pr list --state open` first (this file may be stale) before
assuming there's more work in this batch.

### 2026-08-18: Released 0.2.0-beta -- PR #123 merged `dev` -> `main`

User: "Im good with this, go ahead and merge dev ro main and bump the version to 0.2.0-beta."
Version was already `0.2.0-beta` in `pyproject.toml` on `dev` (bumped earlier when PR #123 was
first opened, per CLAUDE.md's Versioning section -- one minor bump covers the whole aggregate of
`(feat)` commits since the last release, no further bump needed regardless of how many additional
features landed on `dev` afterward, including #155 today). Updated PR #123's body to add #155
to the feature list, then merged with a real merge commit (`--merge`, not squash -- matches this
repo's established `dev`->`main` convention per `git log --merges origin/main`, unlike the
squash-merge convention used for feature-branch->`dev` PRs).

Verified post-merge: `main`'s CI (`lint-and-test`, `migrate-prod`) green; production deployment
(Vercel, via GitHub Deployments API) `state: success` at `042dc5b9`. Tagged `v0.2.0-beta` on that
commit and pushed the tag, per CLAUDE.md's "also tag `main`... done manually" release step. Local
`main`/`dev` both synced.

Nothing outstanding. Next release-tracking PR (`dev` -> `main`) doesn't exist yet -- create one the
same way (`gh pr create --base main --head dev`) whenever there's another batch of `dev`-only work
ready to ship, and remember to bump `pyproject.toml`'s version at that time (next one would be
`0.2.1-beta` if only fix/chore commits land, or `0.3.0-beta` if any `(feat)` commit does).

## 2026-08-22 through 2026-08-23: Third batch -- issues #162-173 (filed 2026-08-21), same full cycle

User: "For each open issues do the following cycle develop -> test -> iterate -> qa -> fix -> pr ->
merge to dev." Confirmed via plan mode: mockup-gated issues (#163/#165/#170) get their mockups
produced+posted early, execution keeps moving through non-gated issues while waiting on sign-off
(same precedent as the #131/#138/#139 batch); after all 12 land on `dev` (including the QA pass
#172 and security review #173), open (not merge) a `dev` -> `main` release PR with a version bump.

Full plan recorded at the time in `C:\Users\EJ\.claude\plans\staged-sparking-taco.md` (execution
order, dependency shape #163->#164->#165, per-issue cycle steps) -- still useful background, but
this section is now the authoritative, up-to-date status (a stale mid-batch duplicate of this
section briefly existed above earlier revisions of this file and has been consolidated away).

### Mockups posted, and later approved
- #163 (table width/alignment): https://claude.ai/code/artifact/3bf74647-d606-455a-aee7-bb1acdda4106
- #165 (Overview pie chart): https://claude.ai/code/artifact/04420fa2-19f4-484c-9466-60df7bed0160
- #170 (selectable color palettes): https://claude.ai/code/artifact/0f560421-312a-4bdf-b64d-e4c9c0dcc88a

All three posted 2026-08-22, approved together by the user 2026-08-23 ("I'm good with these 3").

### All 10 implementation issues are DONE -- merged to `dev`, closed
- [x] #162 (editable `Channel.current_amount` "Actual" balance) -- PR #176. New additive migration,
  seeds `_all_channel_balances`' carry baseline from `current_amount`, `close_payout_cycle`
  increments by period's own delta (net - carry_in) not full net. Relabeled cycle-history's live
  "Net" column to "Net (Projected)". Verified live via a TestClient-rendered static HTML snapshot +
  local `python -m http.server`.
- [x] #166 (oversized avatar upload crashes the app shell) -- PR #177. Converted the avatar form to
  htmx, routing the 400 through `base.html`'s existing global `htmx:responseError` handler instead
  of a full-page navigation rendering raw JSON. Added a client-side size pre-check too. **Gotcha for
  future scratch-server verification scripts**: (1) FastAPI's per-request dependency cache keys on
  the *originally-declared* callable, not the one it gets overridden to -- a nested
  `Depends(some_override_fn)` needs to be `Depends(get_db)` (the original), never
  `Depends(override_get_db)` directly, or it silently gets its own separate session instance. (2) A
  hand-rolled `get_current_user` override must also set `request.state.user` (read by
  `templating.py`'s context processor for `current_user` in every template), or pages silently
  render as logged-out even though the dependency itself resolves fine.
- [x] #168 (desktop-only mobile gate) -- PR #178. New `#mobile-gate` element in `base.html`, shown
  via a new `@media (max-width: 767px)` block hiding `#page-content`/`.rail`/`.tabbar`/
  `.sheet-overlay`. Pure CSS, no JS; existing responsive layout left untouched, reversible by
  deleting the one block. **Gotcha**: after recompiling `style.css`, the browser kept serving a
  stale HTTP-cached copy until a hard reload (Ctrl+Shift+R) -- worth remembering if a CSS change
  "isn't taking effect" in a live-verification tab open since before the recompile.
- [x] #169 (custom 404 page) -- PR #179. New `@app.exception_handler(StarletteHTTPException)`,
  delegating to FastAPI's default handler for anything that isn't a genuinely unmatched 404. New
  `not_found.html`/`partials/not_found_page.html`; `HX-Request` gets the fragment with 200 (htmx
  doesn't swap non-2xx). Removed the now-redundant `/{section}` catch-all/`PLACEHOLDER_SECTIONS`/
  `placeholder.html`. **Deviated from the issue's literal "branch only on status_code==404"** after
  noticing the app raises plenty of intentional `HTTPException(404)`s (ownership checks, missing
  avatar/logo, admin gating) whose specific `detail` message the global error toast depends on --
  fixed by checking `request.scope.get("route")` (FastAPI's `APIRoute.matches()` stamps this once a
  route has matched, so it's `None` only for genuinely-unmatched paths), confirmed with a regression
  test hitting an existing ownership-check 404.
- [x] #171 (ToS acceptance at signup) -- PR #180. New `User.terms_accepted_at` (nullable, additive
  migration). `signup.html` gained a required checkbox linking to a new standalone `/terms` page --
  native HTML5 `required` blocks submission without JS. `resolve_oauth_login`'s genuinely-new-user
  branch only now requires `pending_terms_accepted` (stashed in the session same as
  `pending_invite_key`), rejecting with a new `terms_not_accepted` error if not set.
- [x] #167 (profile page polish) -- PR #181. Visual-only: the one flat `.card.max-w-md` split into
  two sectioned cards (Profile: avatar+name; Preferences: currency/timezone/notifications). No
  field/route/schema changes -- all 270 tests at the time passed unchanged.
- [x] #163 (table width/alignment) -- PR #182. Every `.led` table now follows the approved mockup's
  shared width scale by column role (`min-w-28` name/label, `w-32`/`w-36` medium text, `w-24` short
  numeric/date, `w-16`-`w-20` actions). `.num` dropped `text-right` entirely (kept `font-mono`);
  every stray `text-right` utility removed app-wide. Added the missing `<colgroup>` to
  `payout_cycle_history_page.html`. Live-verified every touched table in Chrome (light+dark)
  against real seed data.
- [x] #164 (expense categories) -- PR #183. New `ExpenseCategory` entity mirroring `Channel`'s
  shape/ownership pattern exactly, in-use-guard-before-delete (`ExpenseCategoryInUseError` -> 409),
  new "Categories" management section in `expenses_page.html`, new "Category" column on Recurring
  expenses. New additive migration `4fa24502c6fd`. **Deviation flagged in the PR**: the issue says
  `update_expense` should gain `category_id`, but no such route/crud function exists at all in this
  codebase (Expense only has create/mark-paid/pause-resume/delete) -- added it to the create path
  only. **Migration not verified against real Postgres** (SQLite can't run this project's
  `op.add_column` + `op.create_foreign_key(None, ...)` pattern -- a pre-existing, unrelated
  limitation already present in an earlier shipped migration) -- flagged explicitly in the PR as an
  open item for the `migrate-staging`/`migrate-prod` CI jobs to confirm.
- [x] #165 (Overview pie chart) -- PR #184. New `crud.expense_category_breakdown()` sums active
  recurring expenses grouped by category, Uncategorized bucket always sorted last. Pure-CSS
  conic-gradient donut, gradient stops use exact unrounded fractions so the pie never visibly drifts
  even though the legend's displayed percentages are rounded. **Process note**: forgot to create a
  feature branch before starting and began editing directly on local `dev` -- caught before any
  commit, fixed by branching from the dirty working tree (`git checkout -b feat/165-...`), which
  carried the uncommitted changes over cleanly; `dev` itself was never touched. No harm done, but
  worth remembering to explicitly branch first every time, even mid-batch.
- [x] #170 (selectable color palettes) -- PR #185. New `User.palette` column (default "ledger"),
  mirrors `data-theme` with a new `data-palette` attribute on `<html>`, rendered server-side (no
  localStorage bootstrap needed, unlike dark/light, since palette has no OS-preference concept).
  Dark-mode variants for the 3 new palettes weren't specified in the mockup (light-only hexes) --
  derived by computing Ledger's own average light-to-dark HSL shift and applying it to each new
  palette for a consistent relationship. Each swatch has both an `hx-post` (persists) and a plain
  `onclick` (instant client-side `data-palette` update, since the htmx swap only touches
  `#account-page`, not `<html>`) -- mirrors the dark/light toggle's own pattern. **Migration verified
  end-to-end against real SQLite this time** (plain `ADD COLUMN`, no FK, so unlike #164 it isn't
  blocked by SQLite's ALTER-constraint limitation) -- confirmed both upgrade and downgrade.

### Remaining queue
- [x] #172 (QA pass, meta issue) -- CLOSED, no code changes (pure verification issue). Full
  automated suite green (286 tests). Docker containerized run skipped (no daemon available, a
  pre-existing environment gap). Manual pass covered: channel current_amount/cycle-close divergence,
  category+pie-chart at 0/1/many categories including Uncategorized (fresh live-verified: 0 =
  single solid gray slice no div-by-zero, 1 = 2 correctly-proportioned slices), mobile gate with the
  batch's new page content present, palette persistence, avatar upload under/over limit. **Specific
  probe results**: re-checked the channel logo upload path (the only other image upload in the app)
  -- confirmed it was *already* htmx-based before this batch, live-verified an oversized logo shows
  the accessible alert modal with no crash. Unmatched-URL check redone via a genuinely-inserted
  `hx-boost` anchor click (not just a simulated request) to prove the real boosted-nav-click path,
  not just direct navigation. Multi-tenant isolation: `ExpenseCategory`/`current_amount` already
  have dedicated crud-level isolation tests; `palette`/`terms_accepted_at` traced through and
  confirmed to have no ID-based write path at all (no cross-tenant vector exists to test). **No
  findings** -- posted full writeup as an issue comment, closed with no follow-up issues filed.
- [x] #173 (security review pass, meta issue) -- CLOSED, no code changes. Used the repo's
  `security-review` skill/workflow (per the issue's own explicit instruction) as a full pass over
  `dev`'s accumulated diff against `main`, not just re-reading each PR's own review. Spawned a
  dedicated background agent to do the vulnerability-identification phase (full diff + source
  inspection of `app/crud.py`, `app/csrf.py`, `app/templating.py`, `app/routers/{auth,expenses,
  expense_categories}.py`, `app/main.py`) against every specific area the issue called out:
  `current_amount`/cycle-close ownership scoping, `ExpenseCategory` isolation, the avatar-upload
  htmx conversion (server-side check still authoritative, confirmed via the existing regression
  test), the new 404 handler (no info leakage, correct app-raised-vs-unmatched discrimination via
  `request.scope["route"]`), the ToS server-side backstop (confirmed via existing regression
  tests), and palette/category hex-color rendering (`palette` validated against `PALETTE_KEYS`
  server-side; `Channel.color`/`ExpenseCategory.color` have no hex-format validation but every
  render site uses plain `{{ }}` interpolation with Jinja2's default autoescaping intact --
  confirmed via grep no `|safe`/`autoescape false` exists anywhere -- so no attribute-breakout is
  possible, and the residual unquoted-CSS-injection risk is self-targeting only, crossing no
  tenant boundary). **Zero findings met the confidence bar** -- nothing filed as a follow-up.

**Both meta issues are done. Every issue in this 12-issue batch (#162-173) is now closed.**

- [x] Release PR -- DONE. Bumped `pyproject.toml` `0.2.0-beta` -> `0.3.0-beta` (MINOR, several
  `(feat)` commits since the last release) via PR #186 (merged into `dev`). Opened
  https://github.com/silvaej/financial-tracker/pull/187 (`dev` -> `main`, "Release: 0.3.0-beta").
  **Deliberately left unmerged**, per the user's explicit plan-mode instruction -- do not merge
  without new direction from the user.

## THE ENTIRE #162-173 BATCH IS COMPLETE (2026-08-23)

Every one of the 12 issues filed 2026-08-21 is now closed: #162-171 implemented/tested/merged to
`dev` through the full per-issue cycle, #172 (QA) and #173 (security review) both ran clean with no
findings, and the release PR (#187, `dev` -> `main`, `v0.3.0-beta`) is open and waiting on the
user's manual review/merge. Nothing left to do autonomously in this batch.

## How to resume (if picking this up again)
1. Check `gh pr view 187` first -- if it's been merged, the release shipped; remember to tag `main`
   with `v0.3.0-beta` if that manual step wasn't done yet (per CLAUDE.md's Versioning section), and
   there's nothing else pending from this batch.
2. If #187 is still open, it's still awaiting the user -- don't merge it without being asked.
3. For any brand-new work, check `gh issue list --state open` fresh rather than assuming this
   batch's queue still applies.

## How to resume this batch
1. Read this section, then `C:\Users\EJ\.claude\plans\staged-sparking-taco.md` for the full plan
   (its own per-issue implementation notes are now historical -- the design work for #162-171 is
   done; only #172/#173/release remain, and their scope is a QA/security pass + version bump, not
   feature design).
2. `git -C "C:\Users\EJ\Desktop\passion_project\finance-tracker" fetch origin --prune`, re-check
   `gh issue list -R silvaej/financial-tracker --state open` and `gh pr list ... --state open` --
   this file may be stale relative to what actually landed.
3. #172 (QA pass): manually exercise the batch's own combined surface area in the browser (mirrors
   the plan's own "Verification" section) -- channel balance display/edit, table widths across every
   page, expense categories CRUD + the breakdown chart, mobile gate, palette switching, the 404 page,
   the ToS checkbox flow -- across both light/dark and (via the same simulated-breakpoint trick used
   for #168) the mobile-gate view. File a bug issue and fix it through the normal cycle for anything
   found; if nothing's found, say so plainly in a comment/commit rather than inventing busywork.
4. #173 (security review): re-check ownership/isolation on every new writable field/entity from this
   batch (`Channel.current_amount`, `ExpenseCategory`, `User.palette`, `User.terms_accepted_at`),
   upload validation (still just the pre-existing avatar/logo paths, untouched this batch), the 404
   handler for any information leakage, ToS server-side enforcement (already covered by #171's own
   `terms_not_accepted` guard) -- consider using the `security-review` skill for this rather than
   reinventing a checklist from scratch.
5. Release PR: bump `pyproject.toml`'s version per CLAUDE.md's SemVer rules (this batch has several
   `(feat)` commits, so it's at least a MINOR bump -- check `main`'s current version first via
   `git show origin/main:pyproject.toml`), commit on a small branch merged into `dev` first, then
   open (never merge) the `dev` -> `main` PR itself.
6. Do NOT delegate this to an autonomous fork/background agent without an explicit, narrow,
   single-issue scope and a check-in before it merges anything -- see the 2026-08-16 incident above.

## Follow-up batch: "2 more changes" (#188-191), completed 2026-09-14

User requested two changes after #187's release PR was opened (still unmerged, deliberately left
for the user -- untouched throughout this batch): (1) make recurring expenses editable, (2) redefine
"payout period" as "cycle" with an explicit user-set cycles-per-month count and a required day
(dropping the free-text `label` field). Went through the full Plan Mode workflow (two Explore
agents + one Plan agent) before implementing, per this project's established precedent for
non-trivial changes. The design collided with an existing, unrelated `PayoutCycle`/`PayoutCycleBalance`
snapshot concept (issue #84) -- resolved by renaming that to `ClosedCycle`/`ClosedCycleBalance` so
"Cycle" always means the recurring definition, never a historical snapshot. Filed as 4 issues,
implemented in strict order, each through the normal cycle (branch -> implement -> test -> verify
live -> PR -> merge -> close -> checkpoint):

- [x] #188 (make recurring expenses editable) -- PR #192, merged. Small, no dependency on the rest.
  New `PATCH /expenses/{id}` mirroring Goals' existing inline edit-toggle pattern. Confirmed no
  downstream calculation caches Expense fields, so editing post-cycle-close is safe by construction.
- [x] #189 (cycle schema prep) -- PR #198, merged. `payout_day` required (backfilled NULLs to day 1),
  `label`/`display_order` dropped, new `User.cycles_per_month` (backfilled from each user's real
  row count), new `crud.ordinal_label()` registered as a Jinja global. Still named `PayoutPeriod`
  under the hood -- no renames yet. New migration `a583d4a319d2`, verified via `alembic --sql`
  offline generation AND a real `docker compose up` run against live dev Postgres with genuine
  pre-existing multi-user data (not just a fresh DB) -- this caught that the "one seeded orphaned
  row" assumption in the plan was wrong (many pre-existing rows across users had NULL `payout_day`,
  not just one), and the migration's generic `WHERE payout_day IS NULL` backfill handled it
  correctly anyway.
- [x] #190 (mechanical rename `PayoutPeriod`->`Cycle`, `PayoutCycle`->`ClosedCycle`) -- PR #199,
  merged. Pure rename pass across models/crud/schemas/routers (`payout_periods.py`->`cycles.py`,
  `payout_cycles.py`->`closed_cycles.py`, new URL prefixes `/cycles` and `/cycles/{id}/history`)/
  templates (incl. file renames)/`cashflow.js`/all tests. New migration `b076bbb01559` (hand-written
  `rename_table`/`alter_column(new_column_name=...)` -- autogenerate doesn't detect renames, would
  emit destructive drop+create). **Caught two real bugs a blind sed-based rename introduced** before
  they shipped: a variable-name collision in `close_cycle` (two previously-distinct names, `period`
  and `cycle`, both collapsed to `cycle` -- not actually broken since Python evaluates the
  constructor's RHS before the reassignment, but fragile) and a genuine duplicate-parameter
  `SyntaxError` in `closed_cycle_history_page_data` (`payout_period_id`/`cycle_id` both collapsed to
  `cycle_id` in the same signature). Lesson: a mechanical rename via sed still needs a careful
  post-pass read-through of every touched function, not just a mypy/test green light -- mypy didn't
  catch the SyntaxError-adjacent duplicate-param case until actually re-reading the diff (Python
  itself would have caught it at import time, but worth catching in review, not at runtime).
  Verified live against real dev Postgres data the same way as #189.
- [x] #191 (cycle-count enforcement UX) -- PR #200, merged, last issue in this batch. `create_cycle`
  now actually enforces `cycles_per_month` (`CycleCapExceededError` -> 409); new `PATCH /cycles/count`
  + a "Cycles per month" control on the Expenses page; `+ Add` disables with an explanatory note at
  cap rather than hiding/deleting anything. **Surfaced and fixed a real, previously-latent
  test-infrastructure bug**: `tests/conftest.py`'s `get_current_user` override opened its own
  separate DB session and returned a *detached* `User` object -- mutating it and committing through
  a route's own `db` session (the exact same pattern the pre-existing `update_palette` already used)
  silently never persisted, because a detached object isn't part of the committing session's
  identity map. Existing tests never exposed this because they happened to re-render the response
  from the same mutated in-memory object rather than re-querying; this feature's route renders via
  `expenses_page_data`'s fresh `get_user()` call, which exposed the gap. Fixed by making the override
  depend on `get_db` the same way the real `app/auth.py get_current_user` does, so FastAPI's
  per-request dependency caching shares one session -- matching production's actual behavior. This
  fix is generally applicable, not specific to this feature.

**All 4 issues are closed, all 4 PRs merged to `dev`.** Release PR #187 (`dev` -> `main`,
"Release: 0.3.0-beta") remains open and unmerged from the prior batch -- these 4 issues landed on
top of it via `dev`, so a fresh release covering both batches (or a version bump reflecting the new
`(feat)` commits) will be needed whenever the user asks for the next release. Do not bump the
version or open/merge a release PR without an explicit request -- same standing constraint as before.

### How to resume this follow-up batch (if picking this up again)
1. Nothing autonomous is pending from #188-191 -- all done, all merged, all closed.
2. Check `gh pr view 187` for the still-open prior release PR before doing anything release-related;
   don't merge or version-bump without the user asking.
3. For brand-new work, check `gh issue list --state open` fresh rather than assuming any queue here
   still applies.
