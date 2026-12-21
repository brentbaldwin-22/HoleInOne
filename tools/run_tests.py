#!/usr/bin/env python3
"""GolfReelz test runner: fast, targeted, changed-files, slow and full modes.

    python3 tools/run_tests.py fast               # everything except the slow tier
    python3 tools/run_tests.py changed [--build]  # tests that reference files you changed
    python3 tools/run_tests.py targeted green_rest ball_at   # name substrings
    python3 tools/run_tests.py slow               # only the slow tier
    python3 tools/run_tests.py full               # fast + slow (release checkpoints)
    python3 tools/run_tests.py list changed       # show what would run, run nothing

Options: -j N (default 4), --timeout S (default 600), --since REF (changed mode).

PARALLELISM. Tests are independent processes, run N at a time on the dev box's
four cores. SERIAL tests write to the real uploads/ tree (shared files) and run
alone after the parallel batch. Production single-core limits are not touched:
this runner sets no affinity and imports no production CPU config, and the
*_bench.py render benchmarks are never collected -- run those alone, on one
core (taskset -c 0), never beside anything else.

KNOWN FAILURES live in tools/known_failures.json with a failing-line count and
an expiry date. A known test failing the same way is reported but does not fail
the run; failing MORE than recorded, passing again (stale entry), or passing the
expiry date fails the run. New failures always fail it.
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
KNOWN_FILE = TOOLS / "known_failures.json"
TIMINGS_FILE = TOOLS / ".test_timings.json"      # git-ignored; local timing cache

# >10 s each (measured 4-wide, 2026-12): 17 tests = ~70% of a full sweep.
SLOW = {
    "audio_lead_front",
    "ball_at_rest",
    "ball_vanish",
    "chain_extend",
    "copycap",
    "green_rest",
    "greencrawl",
    "greendescent",
    "hole_fill",
    "landing_frame",
    "pi_signal_compare",
    "pi_swingfind",
    "produce_end_to_end",
    "rest_source",
    "segment_audio",
    "swing_listener",
    "swing_select",
}
# Write shared files under the real uploads/ tree (cam_8.jpg etc.): never overlap.
SERIAL = {
    "cut_angle_why", "find_verify_only", "flow_filters", "flow_source_present",
    "flowcut_mirror", "green_book_persists", "produce_report_kept",
    "production_flow", "rig_heat_keep", "tracerless_cut",
}
BIG_MATCH = 40   # a changed file referenced by this many tests is shared code


def discover():
    out = []
    for p in sorted(TOOLS.glob("*_test.py")) + sorted(TOOLS.glob("*_test.mjs")):
        out.append(p)
    return out


def name(p):
    return re.sub(r"_test\.(py|mjs)$", "", p.name)


def changed_files(since):
    cmds = [["git", "diff", "--name-only", since or "HEAD"],
            ["git", "ls-files", "--others", "--exclude-standard"]]
    files = set()
    for c in cmds:
        r = subprocess.run(c, cwd=ROOT, capture_output=True, text=True)
        files.update(x for x in r.stdout.split("\n") if x)
    return sorted(files)


def tests_for_changes(files, tests):
    """Tests whose source mentions a changed file's path or module name."""
    text = {t: t.read_text(errors="replace") for t in tests}
    hit, unmatched, shared = set(), [], []
    for f in files:
        if f.startswith("tools/") and f.endswith(("_test.py", "_test.mjs")):
            if (ROOT / f).exists():
                hit.add(ROOT / f)
            continue
        if not f.endswith((".py", ".js", ".jsx", ".mjs")):
            continue
        stem = Path(f).stem
        pat = re.compile(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(stem))
        m = {t for t, s in text.items() if f in s or pat.search(s)}
        # a test never counts as covering a path just for living next to it
        if len(m) >= BIG_MATCH:
            shared.append((f, len(m)))
        if m:
            hit |= m
        else:
            unmatched.append(f)
    return sorted(hit), unmatched, shared


def load_json(p, default):
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def fail_lines(out):
    return len([l for l in out.splitlines() if re.search(r"\bFAIL\b", l)])


def run_one(path, timeout):
    exe = ["node", str(path)] if path.suffix == ".mjs" else [sys.executable, str(path)]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    t0 = time.monotonic()
    try:
        r = subprocess.run(exe, cwd=ROOT, env=env, capture_output=True,
                           text=True, timeout=timeout)
        rc, out = r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as e:
        rc, out = 124, "TIMEOUT after %ss\n%s" % (timeout, e.stdout or "")
    return {"name": name(path), "rc": rc, "sec": time.monotonic() - t0,
            "fails": fail_lines(out), "out": out}


FLAKY_DIR = TOOLS / ".flaky"                      # git-ignored; first-attempt output


def run_with_retry(path, timeout, known):
    """One retry for an unknown failure. A pass on retry is reported as FLAKY,
    never silently green; a real regression fails both attempts."""
    r = run_one(path, timeout)
    if r["rc"] == 0 or r["name"] in known:
        return r
    again = run_one(path, timeout)
    if again["rc"] == 0:
        try:
            FLAKY_DIR.mkdir(exist_ok=True)
            (FLAKY_DIR / (r["name"] + ".txt")).write_text(r["out"])
        except OSError:
            pass
        again["flaky"] = True
        again["sec"] += r["sec"]
        return again
    return r


def execute(tests, jobs, timeout):
    known = load_json(KNOWN_FILE, {})
    timings = load_json(TIMINGS_FILE, {})
    par = [t for t in tests if name(t) not in SERIAL]
    ser = [t for t in tests if name(t) in SERIAL]
    par.sort(key=lambda t: -timings.get(name(t), 5))      # longest first packs best
    results = []
    t0 = time.monotonic()
    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        results += list(ex.map(lambda t: run_with_retry(t, timeout, known), par))
    results += [run_with_retry(t, timeout, known) for t in ser]
    for r in results:
        timings[r["name"]] = round(r["sec"], 1)
    try:
        TIMINGS_FILE.write_text(json.dumps(timings, indent=0, sort_keys=True))
    except OSError:
        pass
    return results, time.monotonic() - t0


def classify(results):
    known = load_json(KNOWN_FILE, {})
    today = dt.date.today().isoformat()
    new, known_hit, stale, expired = [], [], [], []
    for r in results:
        k = known.get(r["name"])
        if r["rc"] == 0:
            if k:
                stale.append(r["name"])
            continue
        if not k:
            new.append(r)
        elif today > k.get("expires", "9999"):
            expired.append(r)
        elif r["fails"] > k.get("fail_lines", 0) or r["rc"] == 124:
            r["why"] = "more failures than recorded (%d > %d)" % (
                r["fails"], k.get("fail_lines", 0))
            new.append(r)
        else:
            known_hit.append(r)
    return new, known_hit, stale, expired, known


def report(results, wall, mode, jobs):
    new, known_hit, stale, expired, known = classify(results)
    n = len(results)
    cpu = sum(r["sec"] for r in results)
    print("\n%s: %d tests in %.0fs wall (%.0fs of test time, -j%d)"
          % (mode, n, wall, cpu, jobs))
    slow = sorted(results, key=lambda r: -r["sec"])[:5]
    print("slowest: " + ", ".join("%s %.0fs" % (r["name"], r["sec"]) for r in slow))
    promo = [r["name"] for r in results
             if r["sec"] > 15 and r["name"] not in SLOW]
    if promo:
        print("consider adding to SLOW: " + ", ".join(promo))
    flaky = [r["name"] for r in results if r.get("flaky")]
    if flaky:
        print("FLAKY (failed, then passed on retry; first output in "
              "tools/.flaky/): " + ", ".join(flaky))
    for r in new:
        print("\nNEW FAILURE  %s  (rc=%s, %d FAIL lines)%s" % (
            r["name"], r["rc"], r["fails"], "  " + r.get("why", "")))
        print("    " + "\n    ".join(r["out"].strip().splitlines()[-12:]))
    for r in expired:
        print("EXPIRED known failure (fix it or re-justify): %s" % r["name"])
    for nm in stale:
        print("STALE known failure now passes: remove %s from known_failures.json" % nm)
    if known_hit:
        print("known failures (unchanged): " + ", ".join(
            "%s[%s]" % (r["name"], known[r["name"]]["reason"][:40]) for r in known_hit))
    bad = new or expired or stale
    print("\n%s" % ("FAILED: %d new, %d expired, %d stale" % (
        len(new), len(expired), len(stale)) if bad else
        "OK (%d passing, %d known failing)" % (n - len(known_hit), len(known_hit))))
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=["fast", "changed", "targeted", "slow", "full", "list"])
    ap.add_argument("names", nargs="*", help="targeted: substrings; list: a mode")
    ap.add_argument("-j", "--jobs", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--since", default=None, help="changed: diff against this ref")
    ap.add_argument("--build", action="store_true",
                    help="changed: run the frontend build if frontend/ changed")
    a = ap.parse_args()

    only_list = a.mode == "list"
    mode = (a.names[0] if only_list and a.names else a.mode) if only_list else a.mode
    names = a.names[1:] if only_list else a.names
    allt = discover()

    if mode == "fast":
        tests = [t for t in allt if name(t) not in SLOW]
    elif mode == "slow":
        tests = [t for t in allt if name(t) in SLOW]
    elif mode == "full":
        tests = allt
    elif mode == "targeted":
        if not names:
            sys.exit("targeted: give at least one name substring")
        tests = [t for t in allt if any(s in name(t) for s in names)]
    elif mode == "changed":
        files = changed_files(a.since)
        tests, unmatched, shared = tests_for_changes(files, allt)
        fe = [f for f in files if f.startswith("frontend/")]
        print("changed files: %d  ->  %d tests" % (len(files), len(tests)))
        for f, k in shared:
            print("  shared code: %s is referenced by %d tests -- consider 'full'" % (f, k))
        if unmatched:
            print("  no test references: " + ", ".join(unmatched))
        if fe and not a.build and not only_list:
            print("  frontend changed: also run  cd frontend && npm run build  (or --build)")
        if fe and a.build and not only_list:
            r = subprocess.run(["npm", "run", "build"], cwd=ROOT / "frontend",
                               capture_output=True, text=True)
            ok = r.returncode == 0
            print("  frontend build: %s" % ("ok" if ok else "FAILED\n" + r.stdout[-1500:]))
            if not ok:
                return 1
    else:
        tests = []
    if only_list:
        for t in tests:
            print("%-40s %s%s" % (name(t), "slow " if name(t) in SLOW else "",
                                  "serial" if name(t) in SERIAL else ""))
        print("%d tests" % len(tests))
        return 0
    if not tests:
        print("no tests selected")
        return 0
    results, wall = execute(tests, a.jobs, a.timeout)
    return report(results, wall, mode, a.jobs)


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)   # `| head` must not traceback
    sys.exit(main() or 0)
