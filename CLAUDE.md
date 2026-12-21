# GolfReelz — working notes

## Git

**Work directly on `main`. Do not create feature branches.** Commit and
push to `origin/main`. Render deploys `origin/main` automatically, so a
push IS the deploy and work parked on a side branch never reaches the
app at all.

There is no Replit sync and has not been for a while. An earlier
version of this file said the owner synced from Replit's Git panel;
that was the stated reason for the rule above and it is no longer
true. The rule itself is unchanged — only now it is Render reading the
branch rather than a person.

## What a push does and does not reach

**`backend/` and `frontend/` ship on the push.** Nothing else to do.

**`pi-agent/` does not.** That code runs on the two Raspberry Pis at
the course, and it only changes when somebody runs
`sudo /opt/golfreelz-agent/update.sh` on each rig. A fix to detection,
triggering, the keep-alive, the segment ring or anything else under
`pi-agent/` is not live just because it is pushed — say so when
handing one over, because the two halves of this repo deploy by
completely different routes and the difference is invisible from the
commit.

## Read first

`docs/DEVELOPMENT.md` is the architecture and working reference (stack,
key files, pipelines, decisions, known issues, unfinished work). Read it
instead of re-deriving the codebase. `docs/HANDOFF.md` is the current
session's starting note. Update DEVELOPMENT.md when architecture, a
decision, a known issue or unfinished work changes.

## Testing policy

Speed matters as much as stability. Verify in proportion to the change.
Runner: `python3 tools/run_tests.py <mode>` (4 cores, longest-first).

| Change | Do |
|---|---|
| Text, labels, colours, cosmetic | Inspect the diff. Build only if it touches compiled code. |
| Frontend | `cd frontend && npm run build`, plus the `.mjs` / Python test that names the file. No unrelated Python tests. |
| Backend | `run_tests.py changed` (or `targeted <names>`). Add a test only for new logic. |
| Rendering / tracer | One representative render check sized to the change. |
| Detection, calibration, other sensitive algorithms | Targeted regression tests for that module, plus its neighbours. |

- **Never run the full suite after a single change.** Run `full` at
  release checkpoints, after a batch of related changes, or when shared
  code changed (`admin.py` helpers, `models.py`, `config.py`, the
  tracer/one-pass core). `fast` skips the 17 slow tests; `slow` runs only them.
- Do not re-run tests that already passed unless later edits could affect
  them. No backout-verification loops by default; use one only when a
  silent wrong answer is plausible (calibration or measurement math).
- Do not hold a routine request open for an unrelated background sweep.
  Report targeted results as **verified** and any sweep as **pending**.
- Known failures are tracked in `tools/known_failures.json` (reason,
  failing-line count, expiry). The runner fails on new failures, on a
  known test failing more than recorded, on stale entries and on expiry.
- Render benchmarks (`tools/*_bench.py`) are single-core by design. Run
  them alone with `taskset -c 0`, never alongside other work or the runner.

## Working style

- Smallest reasonable change. No unrelated refactoring.
- Comments only for non-obvious logic, a line or two. No essays.
- Commit messages: a subject plus 1-3 lines. Completion summaries: short.
- If a routine change passes five minutes, find the bottleneck instead of
  adding more verification.
- Do not change detection algorithms, camera settings, resolution or frame
  rate unless asked. Never extend a tracer past its last measured point.
- Production rendering stays on one core; do not add parallelism to it.
