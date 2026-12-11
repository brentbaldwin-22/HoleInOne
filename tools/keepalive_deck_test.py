"""A clip stays alive while anybody is on the tee deck.

#2099, 8 Dec. A 49-second recording that opens with a golfer who has
already hit and ends with golfers still standing on the tee. Two
separate faults, and the zones were only half of it.

THE TAIL. The keep-alive asked `_in_roi(stance, self.roi, ...)` --
the TRIGGER zones. Those are drawn tight on purpose: one box per tee,
never a rectangle spanning both, because a span also holds the path
between them and somebody walking it is a recording nobody asked for.
That tightness then decided when a clip ENDED, which nobody chose. A
golfer steps a pace right to let his partner play, leaves every zone,
and twelve seconds later the clip ends with four people in frame. On
#2099 the second swing landed four seconds after the last in-zone
sighting and only made the clip because the fuse had not burned down.

This file had already drawn the same distinction for CONFIDENCE --
strict to start, lenient to keep alive, because the shape a golfer
makes over the ball is the one YOLO scores lowest on. Nobody carried
it across to geometry. And the DECODE path's keep-alive has never
tested the ROI at all (`if stance is not None`), so the copy engine --
which is every rig here -- was the strict one by accident.

THE HEAD was `record_delay_seconds`: a sleep between the trigger and
the recording, on the reasoning that nobody tees off immediately.
True of a player who walks up; false of a group already standing
there, whose first player can be over the ball when the dwell is met.
It doubled as `not_before`, so it trimmed the clip's reach backwards
as well -- discarding seconds that are already on disk in the segment
ring.

WHAT IS PINNED. That the deck is the union of the zones plus a pace,
clamped so a bad height reading cannot turn it into "anybody in
frame"; that a player on the deck holds the clip open; that the
SIGHTING list stays strict, because it answers "which tee was he
standing on" and the audio trigger cuts on the answer; and that
starting a clip is unchanged.

    python3 tools/keepalive_deck_test.py
"""
import ast
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))

from agent import tee  # noqa: E402

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
print()

# Two tees, drawn the way the docstring on `_in_roi` says to: one box
# each, with the path between them deliberately outside both.
ZONES = {"boxes": [{"x": 500, "y": 600, "w": 200, "h": 120},
                   {"x": 900, "y": 600, "w": 200, "h": 120}]}

# ── 1. the deck is the union, plus a pace ────────────────────────────
deck = tee.deck_roi(ZONES, height_px=160.0, frame_w=1920)
ok_("the deck spans both tees", deck is not None
    and deck["x"] <= 500 and deck["x"] + deck["w"] >= 1100,
    str(deck))
ok_("...including the path between them, which no zone holds",
    tee.tee_roi.contains((800, 650), deck)
    and not tee.tee_roi.contains((800, 650), ZONES))
ok_("...and a pace outside the far edge",
    tee.tee_roi.contains((1160, 650), deck),
    "80px is half a 160px body: the pace a golfer steps aside")
ok_("...but not the next county",
    not tee.tee_roi.contains((1600, 650), deck))
ok_("no zones means no deck, so the strict test is not second-guessed",
    tee.deck_roi({"boxes": []}) is None
    and tee.deck_roi(None) is None)

# ── 2. the pad is clamped ────────────────────────────────────────────
_narrow = tee.deck_roi(ZONES, height_px=0.0, frame_w=1920)
_wide = tee.deck_roi(ZONES, height_px=4000.0, frame_w=1920)
_pad_narrow = ZONES["boxes"][0]["x"] - _narrow["x"]
_pad_wide = ZONES["boxes"][0]["x"] - _wide["x"]
ok_("a missing height still gives some slack",
    _pad_narrow >= 1920 * tee.KEEPALIVE_PAD_MIN_FRAC - 1, _pad_narrow)
ok_("test_a_mad_height_cannot_become_anybody_in_frame",
    _pad_wide <= 1920 * tee.KEEPALIVE_PAD_MAX_FRAC + 1,
    "%s px of pad from a 4000px person" % _pad_wide)
ok_("...and the ceiling really is below the frame",
    _wide["w"] < 1920, _wide["w"])
_nof = tee.deck_roi(ZONES, height_px=0.0, frame_w=0)
ok_("an unknown frame width falls back to pixels, not to zero",
    ZONES["boxes"][0]["x"] - _nof["x"] >= 20)
# ZERO MEANS OFF. The rails floor the pad at 2% of the frame, so
# without a short-circuit a setting that reads as "no" would still
# give a padded union -- which is worse than not having the setting.
ok_("a pad of zero turns the deck off rather than flooring it",
    tee.deck_roi(ZONES, height_px=160.0, frame_w=1920, bodies=0.0) is None,
    str(tee.deck_roi(ZONES, 160.0, 1920, 0.0)))

# ── 3. the policy, driven ────────────────────────────────────────────
ON_TEE = (600, 700)        # inside zone 1
ON_DECK = (800, 700)       # between the tees: on the deck, no zone
OFF = (1700, 300)          # nowhere near either


class _Frame:
    shape = (1080, 1920, 3)


class _Buf:
    def snapshot(self):
        return [(self.clock, _Frame())]


class _Det:
    """Returns a stance at the scripted place, or None."""

    def __init__(self, where):
        self.where = where

    def detect(self, _frame, conf_override=None, area_override=None):
        return self.where


class _Runner:
    def __init__(self, pad=tee.KEEPALIVE_PAD_BODIES):
        self.buffer = _Buf()
        self._roi_lock = threading.Lock()
        self.roi = ZONES
        self._person_seen_at = []
        self._last_height = 160.0
        self.body_frac = 0.0
        self.keepalive_conf = 0.2
        self.keepalive_pad_bodies = pad
        # AND THE SIZE FLOOR THE KEEP-ALIVE USES. The confidence
        # override was being undone by `min_box_area_frac`, which
        # never got one; now both gates take one.
        self.keepalive_area_frac = 0.0
        self._zone_of = tee.TeeAgent._zone_of.__get__(self)


def drive(where, *, seconds=20.0, timeout=12.0, period=0.5, pad=None):
    """Hold a person at `where` and report when the clip ended."""
    r = _Runner() if pad is None else _Runner(pad)
    stop = tee.TeeAgent._copy_stop_policy(
        r, _Det(where), timeout, period)
    base = time.time()
    t = 0.0
    while t < seconds:
        r.buffer.clock = base + t
        why = stop(base + t)
        if why:
            return t, why, r, stop.stats
        t += period
    return None, None, r, stop.stats


_at, _why, _r, _st = drive(ON_TEE)
ok_("a player on a tee holds the clip open", _why is None, _why)
ok_("...and is recorded as a sighting", len(_r._person_seen_at) > 0)
ok_("...attributed to the zone he is standing on",
    _r._person_seen_at[0][1] is not None, _r._person_seen_at[0])

_at, _why, _r, _st = drive(ON_DECK)
ok_("test_a_player_on_the_deck_holds_the_clip_open",
    _why is None,
    "ended at %ss (%s) — this is #2099" % (_at, _why))
ok_("...counted as on the deck rather than on a tee",
    _st["on_deck"] > 0 and _st["in_roi"] == 0,
    "in_roi=%s on_deck=%s" % (_st["in_roi"], _st["on_deck"]))
ok_("...and NOT recorded as a sighting",
    _r._person_seen_at == [],
    "a sighting with no tee to its name is how a struck ball gets "
    "attributed to a tee nobody was on")

_at, _why, _r, _st = drive(OFF, seconds=30.0)
ok_("somebody nowhere near the tee does not hold it open",
    _why == "no_person", _why)
ok_("...ending it at the timeout, not before",
    _at is not None and 11.0 <= _at <= 13.5, _at)
ok_("...and recorded as nothing", _r._person_seen_at == [])

_at, _why, _r, _st = drive(None, seconds=30.0)
ok_("nobody at all ends it too", _why == "no_person", _why)

_at, _why, _r, _st = drive(ON_DECK, seconds=30.0, pad=0.0)
ok_("a zero pad restores the old behaviour exactly",
    _why == "no_person", _why)

# ── 4. starting a clip is untouched ──────────────────────────────────
src = (ROOT / "pi-agent" / "agent" / "tee.py").read_text()
tree = ast.parse(src)
_fn = {n.name: n for n in ast.walk(tree)
       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
ok_("the deck is only ever asked about by the keep-alive",
    sum(1 for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and getattr(n.func, "id", None) == "deck_roi") == 1,
    "the trigger must keep asking the zones and nothing else")
_pol = _fn.get("_copy_stop_policy")
ok_("...which is where the one call is",
    _pol is not None and any(
        isinstance(n, ast.Call) and getattr(n.func, "id", None) == "deck_roi"
        for n in ast.walk(_pol)))

# ── 4b. BOTH detector gates take the keep-alive's leniency ───────────
#
# `conf_override` was added when the keep-alive needed to be lenient
# about a golfer bent over the ball. The SIZE floor got no such
# treatment, so half the leniency was undone by a gate nobody thought
# of as one: a detection accepted at 0.2 confidence, then dropped for
# being 2300 square pixels against a 2488 floor. Nothing in the clip
# or the log distinguishes that from nobody being there.
_det_src = src[src.index("class YoloPersonDetector"):
               src.index("class MotionFallbackDetector")]
ok_("the detector's size floor takes an override",
    "area_override" in _det_src)
ok_("...and the floor it compares against is the overridden one",
    "min_area_px = area_frac * (w * h)" in _det_src,
    "reading self.min_box_area_frac here ignores the override")
ok_("...with the trigger's own value as the default",
    "area_frac = (self.min_box_area_frac if area_override is None" in _det_src)
# ── BOTH KEEP-ALIVES PASS IT, ASKED PER SITE ─────────────────────
#
# This counted call sites and wanted exactly two, which is a fact
# about the file's shape rather than about the leniency reaching the
# detector. The copy engine grew a SECOND call -- a single-person
# fallback for the detectors that have no `detect_all` -- and the
# count read that as the override having gone missing.
#
# What has to be true is that neither keep-alive asks the detector
# anything without both overrides. Asked that way, an added fallback
# is fine and a fallback that FORGETS one is still caught.
def _detect_calls(node):
    """Every detector.detect/detect_all call in a function."""
    return [n for n in ast.walk(node)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr in ("detect", "detect_all")]


def _kw(call):
    return {k.arg: ast.unparse(k.value) for k in call.keywords}


_copy_calls = _detect_calls(_pol) if _pol else []
ok_("the copy engine's keep-alive asks the detector at all",
    len(_copy_calls) >= 1)
# The LAST call in each try/except chain is the bare fallback for
# detectors that take no overrides at all; that one is allowed to pass
# nothing, and the earlier ones are not.
_lenient = [c for c in _copy_calls if _kw(c)]
ok_("...and every call that passes overrides passes BOTH",
    _lenient and all(
        _kw(c).get("conf_override") == "self.keepalive_conf"
        and _kw(c).get("area_override") == "self.keepalive_area_frac"
        for c in _lenient),
    "half the leniency is undone by the gate nobody thinks of as one: "
    "%r" % ([_kw(c) for c in _lenient],))
ok_("...and it is not ONLY the bare fallback",
    len(_lenient) >= 1 and len(_lenient) >= len(_copy_calls) - 1)
ok_("the decode loop's keep-alive passes both too",
    src.count("area_override=self.keepalive_area_frac")
    == src.count("conf_override=self.keepalive_conf")
    and src.count("conf_override=self.keepalive_conf") >= 2,
    "conf=%d area=%d" % (src.count("conf_override=self.keepalive_conf"),
                         src.count("area_override=self.keepalive_area_frac")))
ok_("the keep-alive floor defaults to a fraction of the trigger's",
    "KEEPALIVE_AREA_RATIO" in src and 0 < tee.KEEPALIVE_AREA_RATIO < 1,
    str(tee.KEEPALIVE_AREA_RATIO))
ok_("...and not to zero, which a noise box would ride to the length cap",
    tee.KEEPALIVE_AREA_RATIO > 0)

# ── 4c. THE KEYS THE DETECTOR ACTUALLY READS ─────────────────────────
#
# `detect_width` was the only one the example config documented and it
# is read by the FALLBACK detectors alone. The one that runs is YOLO,
# which reads `input_size` -- so an operator who raised `detect_width`
# to see further changed nothing, with nothing in the log to say so.
_build = src[src.index("def _build_detector"):
             src.index("def _on_lens_command")]
for _k in ("input_size", "conf_threshold", "iou_threshold",
           "min_box_area_frac"):
    ok_("YOLO is configured from %s" % _k,
        'det_cfg.get("%s"' % _k in _build)
ok_("test_detect_width_is_not_what_yolo_reads",
    'det_cfg.get("detect_width"' not in _build,
    "if this ever becomes true the config comment is wrong")
_cfg = (ROOT / "pi-agent" / "config.example.yaml").read_text()
for _k in ("input_size", "conf_threshold", "min_box_area_frac",
           "keepalive_conf_threshold"):
    ok_("the example config documents %s" % _k, "\n  %s:" % _k in _cfg)
ok_("...and says detect_width is the fallbacks'",
    "FALLBACKS" in _cfg and "detect_width" in _cfg)

# ── 5. the tee no longer holds before recording ──────────────────────
ok_("test_the_hold_is_gone",
    "_not_before = time.time() + self.record_delay" not in src,
    "the sleep is the ten seconds the first golfer was lost in")
ok_("...and nothing sleeps the record delay away",
    "holding %.0fs before recording" not in src)
ok_("...while the setting is still read, to say it is ignored",
    'cfg.get("record_delay_seconds"' in src
    and "no longer " in src and "honoured on a tee" in src)
# ── 5b. AND NEITHER DOES THE GREEN ──────────────────────────────────
#
# Its hold was right for the same reason as the tee's, and it worked
# because BOTH halves held: they started together and the pair lined
# up. Dropping only the tee's left them fifteen seconds apart -- the
# tee opening at trigger-5s and the green at trigger+5s -- which
# reads as a green short of footage it never lost, and leaves a group
# that hits straight away landing about three seconds inside the
# green's window. The asymmetry was the fault, not either number.
_green = (ROOT / "pi-agent" / "agent" / "green.py").read_text()
ok_("test_the_green_does_not_hold_either",
    "_not_before = time.time() + self.record_delay" not in _green,
    "the tee and the green have to start together or the pair drifts")
ok_("...and nothing sleeps it away there",
    "holding %.0fs before recording" not in _green)
ok_("...while the setting is still read, to say it is ignored",
    'cfg.get("record_delay_seconds"' in _green
    and "no longer " in _green and "honoured on a green" in _green)
ok_("the green still stops on the tee's signal and its own cap",
    "max_clip_seconds" in _green and "_record_and_upload" in _green)

print()
print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
