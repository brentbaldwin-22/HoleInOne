# Handoff (2026-12-21)

Start a fresh session with: *"Read CLAUDE.md and docs/DEVELOPMENT.md, then docs/HANDOFF.md.
Follow the testing policy; run `python3 tools/run_tests.py changed` after changes."*

## State
- `main` is current and deployed (backend + frontend). All work is committed and pushed.
- Test baseline: 348 passing (`full`, 8 min), 5 known failures (tracked in `tools/known_failures.json`).
- New: `tools/run_tests.py` (fast / targeted / changed / slow / full), `docs/DEVELOPMENT.md`,
  testing policy and working style in `CLAUDE.md`.

## Pending, in order
1. Redo hole 8 green calibration with the book overlay (page persists per camera).
2. Re-produce one swing: confirm the TO HOLE stake height and the distance plate.
3. Pi loss-watch fix needs `update.sh` on both rigs (try Tailscale; nobody on site).
4. Decide on the recording-loss alert (offered, not built).
5. Known failures expire 2027-02-04: fix or re-justify them.

## Notes
- Pushes to `main` only. `pi-agent/` changes do not ship on push.
- The owner's email is private; never send it to outside services.
