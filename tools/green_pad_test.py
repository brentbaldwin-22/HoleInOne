"""The green cut is the derived one, so it is the one that gets slack.

The tee cut is made where the strike was HEARD -- an offset in the
tee file's own seconds -- so the shot sits at FLOW_CUT_PRE_SEC by
construction and the window needs no margin. The green cut is carried
across by the tee->green offset and the two files' hole maps, so it is
the half that can land in the wrong place, and when it does the ball
leaves frame or lands after the clip ends.

The conversion is the fix. This margin is what keeps a cut that still
lands wrong USABLE instead of lost -- which is the only thing that can
help the recordings already in the app, uploaded before the Pis
measured any hole map, where nothing can place the green cut exactly.

python3 tools/green_pad_test.py
"""
import sys

sys.path.insert(0, "backend")

from app.routers.production_flow import (  # noqa: E402
    FLOW_CUT_POST_SEC, FLOW_CUT_PRE_SEC, FLOW_GREEN_PAD_POST_SEC,
    FLOW_GREEN_PAD_PRE_SEC, _green_window,
)

failed = []


def near(label, got, want, tol=1e-6):
    ok = abs(got - want) <= tol
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r want %r"
                          % (got, want)))
    if not ok:
        failed.append(label)


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        failed.append(label)


class Row:
    """An upload with no camera event and no stamps: the assumed-zero
    path, which is also the one every pre-gap-map recording takes."""
    id = 4242
    camera_event_id = None
    edit_metrics: dict = {}
    green_filename = "g.mp4"


class DB:
    def get(self, *_a, **_k):
        return None


print(__doc__.strip().splitlines()[0])

row, db = Row(), DB()

print("\n1. the green window is wider than the tee's, on both sides")
_a, _b = 30.0 - FLOW_CUT_PRE_SEC, 30.0 + FLOW_CUT_POST_SEC   # a strike at 30
ga, gb, src = _green_window(db, row, _a, _b)
near("it opens earlier than the tee cut", _a - ga, FLOW_GREEN_PAD_PRE_SEC)
near("...and closes later", gb - _b, FLOW_GREEN_PAD_POST_SEC)
near("so the green clip is longer by the whole margin",
     (gb - ga) - (_b - _a), FLOW_GREEN_PAD_PRE_SEC + FLOW_GREEN_PAD_POST_SEC)
check("and it still says where the offset came from", src, "assumed_zero")

print("\n2. the tail is the bigger half, because landing late costs more")
# The strike is at the START of the green cut and the ball is in the
# air for the rest of it, so time after the window is worth more than
# time before it.
check("the margin after is larger than the margin before",
      FLOW_GREEN_PAD_POST_SEC > FLOW_GREEN_PAD_PRE_SEC)

print("\n3. it never runs off the front of the file")
# A strike near the very start of a recording: the pad must not ask
# ffmpeg for a negative seek.
ga2, gb2, _ = _green_window(db, row, 0.5, 12.5)
near("a cut at the head clamps to zero", ga2, 0.0)
check("...and does not go negative", ga2 >= 0.0)
near("the tail is unaffected by the clamp", gb2, 12.5 + FLOW_GREEN_PAD_POST_SEC)

print("\n4. the margin survives the paths that could not read anything")
# THE CUTS MOST LIKELY TO BE IN THE WRONG PLACE. A window that fell
# through to "unreadable" is the last one that should be cut tight.


class Exploding:
    id = 77
    green_filename = "g.mp4"

    @property
    def camera_event_id(self):
        raise RuntimeError("no event")

    @property
    def edit_metrics(self):
        raise RuntimeError("no metrics")


ga3, gb3, src3 = _green_window(db, Exploding(), 26.0, 38.0)
check("an unreadable offset still reports itself", src3, "unreadable")
near("...and is still given the head margin",
     26.0 - ga3, FLOW_GREEN_PAD_PRE_SEC)
near("...and the tail margin", gb3 - 38.0, FLOW_GREEN_PAD_POST_SEC)

print("\n%d FAILED" % len(failed) if failed else "\nall ok")
sys.exit(1 if failed else 0)
