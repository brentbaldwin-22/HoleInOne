"""File-time is not wall-time once the ring drops a segment.

#2057, THE GREEN CUT THAT RAN AHEAD OF THE SHOT. The golfer struck
the ball 4 seconds into a 12-second tee cut -- exactly where
FLOW_CUT_PRE_SEC puts it -- and 9 seconds into the matching 12-second
green cut. The green clip was five seconds early, so the ball was
still in the air when it ended. It was not always five, and it was
not always wrong, which read from the outside as "the green cuts are
inconsistent".

The cut is placed by `green = tee - delta`. That is right only while
both files' clocks run with wall time, and the stream-copy ring breaks
exactly that: it concatenates one-second segments, so a segment it
never wrote leaves no trace and the file runs contiguously over the
hole. Five seconds dropped from the tee file before the strike makes
every later tee-file second name an instant five seconds later than
the arithmetic believes -- and the green cut lands five seconds early.

These tests pin the conversion, and above all they pin that a CLEAN
pair of recordings still gets precisely the old arithmetic, since
that is the overwhelmingly common case and the one a regression here
would quietly ruin.

python3 tools/timeline_gap_test.py
"""
import sys
sys.path.insert(0, "backend")

from app.services.timeline import (  # noqa: E402
    file_at, map_across, parse_gaps, total_missing, wall_at,
)

failed = []


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        failed.append(label)


def near(label, got, want, tol=1e-6):
    ok = abs(got - want) <= tol
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r want %r"
                          % (got, want)))
    if not ok:
        failed.append(label)


print(__doc__.strip().splitlines()[0])

print("\n1. a clean recording gets exactly the old arithmetic")
# THE NON-REGRESSION. Every shot on a healthy rig goes through here.
for gaps in (None, []):
    what = "no map" if gaps is None else "measured clean"
    near("wall_at is the identity (%s)" % what, wall_at(37.5, gaps), 37.5)
    near("file_at is the identity (%s)" % what, file_at(37.5, gaps)[0], 37.5)
    check("...and nothing is reported missing (%s)" % what,
          file_at(37.5, gaps)[1], False)
    near("map_across is tee - delta (%s)" % what,
         map_across(40.0, 11.0, gaps, gaps)[0], 29.0)

print("\n2. a hole moves everything after it, and only after it")
G = [[10.0, 5.0]]                      # 5s gone just before file second 10
near("before the hole, file-time is still wall-time", wall_at(9.9, G), 9.9)
near("the first frame after it is 5s later than it looks",
     wall_at(10.0, G), 15.0)
near("...and so is everything beyond", wall_at(30.0, G), 35.0)
near("total missing is reported", total_missing(G), 5.0)

print("\n3. the inverse, including the footage that does not exist")
near("an instant before the hole maps straight back", file_at(9.9, G)[0], 9.9)
near("an instant after it is shifted back", file_at(35.0, G)[0], 30.0)
check("...and is not flagged as missing", file_at(35.0, G)[1], False)
# INSIDE THE HOLE there is no frame. Saying so is the whole point.
check("an instant inside the hole is flagged", file_at(12.0, G)[1], True)
near("...and clamps to the first frame that exists",
     file_at(12.0, G)[0], 10.0)

print("\n4. round trip")
for f in (0.0, 5.0, 9.99, 10.0, 25.0, 100.0):
    near("file -> wall -> file is identity at %.2fs" % f,
         file_at(wall_at(f, G), G)[0], f)

print("\n5. #2057: five seconds dropped from the tee before the strike")
# delta 0: the two cameras rolled together. Strike at tee file 30.
TEE, GREEN, DELTA, STRIKE = [[10.0, 5.0]], [], 0.0, 30.0
near("the strike is really 35s after the tee file started",
     wall_at(STRIKE, TEE), 35.0)
near("the old arithmetic puts it at green 30 -- five seconds early",
     STRIKE - DELTA, 30.0)
near("the conversion puts it at green 35, where it happened",
     map_across(STRIKE, DELTA, TEE, GREEN)[0], 35.0)
# And the cut window built around it lands the strike back at
# FLOW_CUT_PRE_SEC, which is the symptom the operator actually sees.
_a = map_across(STRIKE - 4.0, DELTA, TEE, GREEN)[0]
near("so the strike sits 4s into the green cut again",
     map_across(STRIKE, DELTA, TEE, GREEN)[0] - _a, 4.0)

print("\n6. holes on the green side too, and on both")
near("a green hole shifts the answer the other way",
     map_across(30.0, 0.0, [], [[10.0, 5.0]])[0], 25.0)
# EQUAL HOLES CANCEL. Both cameras dropped the same five seconds, so
# the old arithmetic was accidentally right -- which is why this was
# intermittent rather than constant.
near("equal holes on both cameras cancel out",
     map_across(30.0, 0.0, [[10.0, 5.0]], [[10.0, 5.0]])[0], 30.0)
near("a real delta still applies on top",
     map_across(30.0, 11.0, [[10.0, 5.0]], [])[0], 24.0)

print("\n7. a bad map is refused whole, never repaired in part")
check("a clean map survives", parse_gaps("[[10, 5]]"), [[10.0, 5.0]])
check("an empty map stays an empty map (measured clean)",
      parse_gaps("[]"), [])
check("nothing sent reads as unmeasured", parse_gaps(None), None)
check("an empty string reads as unmeasured", parse_gaps(""), None)
check("unparseable json is refused", parse_gaps("{nope"), None)
check("a non-list is refused", parse_gaps('{"a": 1}'), None)
check("a bad entry refuses the WHOLE map", parse_gaps("[[1,2],[3]]"), None)
check("a non-number refuses it", parse_gaps('[[1,"x"]]'), None)
check("a negative offset refuses it", parse_gaps("[[-1,2]]"), None)
check("a zero-length hole refuses it", parse_gaps("[[1,0]]"), None)
check("out-of-order entries refuse it", parse_gaps("[[9,1],[2,1]]"), None)
# NaN fails every comparison, so a naive bounds check lets it through
# and it poisons every number downstream.
check("NaN refuses it", parse_gaps([[float("nan"), 1.0]]), None)
check("a list of lists is accepted as-is", parse_gaps([[2, 3]]), [[2.0, 3.0]])

print("\n%d FAILED" % len(failed) if failed else "\nall ok")
sys.exit(1 if failed else 0)
