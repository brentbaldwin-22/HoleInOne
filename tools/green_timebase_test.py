#!/usr/bin/env python3
"""THE CHAIN'S TIME BASE IS MEASURED, NOT GUESSED.

`green_track` carries GREEN-SOURCE frame numbers, so something has to
say where in the composite they land. That was `cut + 1.0s`, on the
reasoning that the cut is chosen one lead before the first plotted
point -- true only while the cut is CHOSEN. Once `_detect_cut_sec`
reads it off the picture the two are unrelated, and on clip 2280 the
chain was placed a full second after the comet had come and gone:
the crop sat frozen at 0.594 from the cut to 6.1 while the stroke
fell from 0.557 to 0.457 in front of it.

`green_cut_sec` ends it. The produce records the green-clock second
it cut the green segment from, so

    composite_second = cut + (frame / green_cut_fps - g0)

is exact for any clip. `end_at` -- hanging the chain from the last
frame the comet was SEEN -- is the fallback for clips produced before
that was written down, and the old constant the fallback's fallback.

    python3 tools/green_timebase_test.py
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "backend/app/routers/admin.py").read_text()
_ns: dict = {}
for _m in re.finditer(r"^([A-Z_][A-Z0-9_]*)\s*=\s*([-\d.]+)\s*$", SRC, re.M):
    _ns[_m.group(1)] = (float(_m.group(2)) if "." in _m.group(2)
                        else int(_m.group(2)))
for _fn in ("_green_cut_g0", "_green_track_waypoints"):
    _i = SRC.index(f"\ndef {_fn}(")
    exec(SRC[_i:SRC.index("\ndef ", _i + 1)], _ns)
chain_wp = _ns["_green_track_waypoints"]
read_g0 = _ns["_green_cut_g0"]
LEAD = _ns["D3_DESCENT_LEAD_SEC"]

CUT, FPS, W = 5.199, 60.0, 1920
FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}"
          f"  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


def chain(n=49, x0=0.557, x1=0.457, f0=4000):
    """A plotted descent in GREEN-CAMERA pixels."""
    return {"green_track": [
        {"frame": f0 + k, "x": (x0 + (x1 - x0) * k / (n - 1)) * W}
        for k in range(n)]}


SPAN = 48 / FPS          # 49 points at 60fps


print("\n1. end_at hangs the chain from its last point")
w = chain_wp(chain(), W, FPS, CUT, end_at=6.082)
check("the last waypoint lands exactly on end_at",
      abs(w[-1][0] - 6.082) < 1e-9, f"{w[-1][0]:.4f}")
check("the first follows one span earlier",
      abs(w[0][0] - (6.082 - SPAN)) < 1e-9, f"{w[0][0]:.4f}")
check("which is just after the cut, where the comet starts",
      CUT < w[0][0] < CUT + 0.15, f"{w[0][0]:.4f} vs cut {CUT}")

print("\n2. only the clock moves -- never the geometry")
a = chain_wp(chain(), W, FPS, CUT)
b = chain_wp(chain(), W, FPS, CUT, end_at=6.082)
check("every x is identical with and without end_at",
      [x for _, x in a] == [x for _, x in b])
check("so is the spacing between every pair",
      all(abs((b[i + 1][0] - b[i][0]) - (a[i + 1][0] - a[i][0])) < 1e-9
          for i in range(len(a) - 1)))
check("and the point count", len(a) == len(b) == 49)

print("\n3. the 2280 failure, as measured off the file")
# Comet on screen 5.25 -> 6.05. The old placement put the chain
# entirely AFTER it, which is why the crop froze.
old = chain_wp(chain(), W, FPS, CUT)
check("the guessed lead lands the chain after the comet is gone",
      old[0][0] > 6.05, f"chain starts {old[0][0]:.3f}s, comet ends 6.05")
new = chain_wp(chain(), W, FPS, CUT, end_at=6.082)
check("the measured end puts it ON the comet",
      abs(new[0][0] - 5.282) < 0.05 and abs(new[-1][0] - 6.082) < 1e-9,
      f"{new[0][0]:.3f} -> {new[-1][0]:.3f}")
check("...so the crop has a waypoint while the stroke is falling",
      any(5.3 <= t <= 6.0 for t, _ in new))
check("...which the old placement had none of",
      not any(5.3 <= t <= 6.0 for t, _ in old))

print("\n4. it never starts before the cut")
# A long chain (an operator who plotted the roll-out too) would
# otherwise be hung back into the tee half.
w = chain_wp(chain(), W, FPS, CUT, end_at=CUT + 0.1)
check("clamped to the cut", abs(w[0][0] - CUT) < 1e-9, f"{w[0][0]:.4f}")
check("times still increase after the clamp",
      all(b > a for a, b in zip([t for t, _ in w], [t for t, _ in w][1:])))
w = chain_wp(chain(), W, FPS, CUT, end_at=1.0)
check("an end_at before the cut entirely is still clamped",
      abs(w[0][0] - CUT) < 1e-9, f"{w[0][0]:.4f}")

print("\n5. without a measurement the old guess still stands")
w = chain_wp(chain(), W, FPS, CUT, end_at=None)
check(f"end_at None -> cut + {LEAD}s",
      abs(w[0][0] - (CUT + LEAD)) < 1e-9, f"{w[0][0]:.4f}")
w = chain_wp(chain(), W, FPS, CUT, lead_sec=0.25)
check("an explicit lead_sec is still honoured",
      abs(w[0][0] - (CUT + 0.25)) < 1e-9, f"{w[0][0]:.4f}")
check("end_at outranks lead_sec when both are given",
      abs(chain_wp(chain(), W, FPS, CUT, lead_sec=0.25,
                   end_at=6.082)[-1][0] - 6.082) < 1e-9)

print("\n6. the bad inputs it has to survive")
check("one point is not a path", chain_wp(
    {"green_track": [{"frame": 1, "x": 10}]}, W, FPS, CUT, end_at=6.0) is None)
check("no width, no answer",
      chain_wp(chain(), 0, FPS, CUT, end_at=6.0) is None)
check("no fps, no answer",
      chain_wp(chain(), W, 0, CUT, end_at=6.0) is None)
check("no cut, no answer",
      chain_wp(chain(), W, FPS, None, end_at=6.0) is None)
check("x is still clamped into frame",
      all(0.0 <= x <= 1.0 for _, x in
          chain_wp(chain(x0=-5.0, x1=9.0), W, FPS, CUT, end_at=6.0)))

print("\n7. both render paths hand it the measured end")
check("the produce path passes end_at from the picture scan",
      "end_at=(_seen[-1][0] if _seen else None)" in SRC)
check("the on-demand path does too",
      "end_at=(_seen2[-1][0] if _seen2" in SRC)
check("...and each binds its own scan first",
      SRC.count("_seen = _green_seen_waypoints(_gb)") == 1
      and SRC.count("_seen2 = _green_seen_waypoints(_gb)") == 1)

GF, F0 = 60.0, 1234


def recorded(lead=0.0, fps=GF, n=49):
    """A swing as the produce now leaves it: chain plus its own start."""
    c = chain(n=n)
    c["green_cut_sec"] = F0 / GF - lead
    c["green_cut_fps"] = fps
    return {**c, "green_track": [
        {"frame": F0 + k, "x": p["x"]}
        for k, p in enumerate(c["green_track"])]}


print("\n8. the RECORDED mapping, which needs no guess at all")
_sw = recorded()
_g0, _g0f = read_g0(_sw)
w = chain_wp(_sw, W, GF, CUT, g0=_g0, g0_fps=_g0f)
# _starts_drawn makes _g_lead zero, so g0 IS the chain's first frame
# and the comet is on screen from the cut. Measured: 5.25 -> 6.05.
check("a drawn arc opens AT the cut",
      abs(w[0][0] - CUT) < 1e-9, f"{w[0][0]:.4f}")
check("and runs the chain's own length from there",
      abs(w[-1][0] - (CUT + SPAN)) < 1e-9, f"{w[-1][0]:.4f}")
check("which is where the comet actually is",
      5.15 < w[0][0] < 5.35 and 5.95 < w[-1][0] < 6.15,
      f"{w[0][0]:.3f} -> {w[-1][0]:.3f} vs measured 5.25 -> 6.05")
check("a recorded one-second lead puts it a second in, not at the cut",
      abs(chain_wp(recorded(lead=1.0), W, GF, CUT,
                   g0=read_g0(recorded(lead=1.0))[0],
                   g0_fps=GF)[0][0] - (CUT + 1.0)) < 1e-9)
check("the green's OWN fps sets the spacing, not the composite's",
      abs(chain_wp(_sw, W, 30.0, CUT, g0=_g0, g0_fps=GF)[-1][0]
          - (CUT + SPAN)) < 1e-9,
      "48 frames at 60fps = 0.80s even when told 30")
check("only the clock moves -- the geometry is untouched",
      [x for _, x in w] == [x for _, x in chain_wp(_sw, W, GF, CUT)])

print("\n9. reading what the produce wrote")
check("both numbers come back", read_g0(recorded()) == (F0 / GF, GF))
check("a clip produced before this returns nothing",
      read_g0({"green_track": []}) == (None, None))
check("so does junk", read_g0({"green_cut_sec": "x"}) == (None, None))
check("a missing fps is not fatal -- the composite's stands in",
      read_g0({"green_cut_sec": 3.0}) == (3.0, None))
check("...and the builder accepts that",
      chain_wp(recorded(), W, GF, CUT, g0=F0 / GF, g0_fps=None) is not None)

print("\n10. the recorded number outranks every guess")
check("g0 beats end_at",
      abs(chain_wp(_sw, W, GF, CUT, g0=_g0, g0_fps=_g0f,
                   end_at=99.0)[0][0] - CUT) < 1e-9)
check("g0 beats lead_sec",
      abs(chain_wp(_sw, W, GF, CUT, g0=_g0, g0_fps=_g0f,
                   lead_sec=4.0)[0][0] - CUT) < 1e-9)
check("end_at still answers when g0 is absent",
      abs(chain_wp(chain(), W, FPS, CUT, g0=None,
                   end_at=6.082)[-1][0] - 6.082) < 1e-9)

print("\n11. points before the cut belong to the tee half")
# Bending the tee's own path is the one thing worse than a late green.
_early = recorded(lead=-0.5)        # chain starts half a second pre-cut
w = chain_wp(_early, W, GF, CUT, g0=read_g0(_early)[0], g0_fps=GF)
check("nothing is handed over from before the cut",
      all(t >= CUT - 1e-9 for t, _ in w), f"first {w[0][0]:.4f}")
check("but the rest of the descent survives", 2 <= len(w) < 49, f"{len(w)}")
_all_early = recorded(lead=-9.0)    # the whole chain is pre-cut
w = chain_wp(_all_early, W, GF, CUT, g0=read_g0(_all_early)[0], g0_fps=GF,
             end_at=6.082)
check("a chain entirely before the cut falls back instead of vanishing",
      w is not None and abs(w[-1][0] - 6.082) < 1e-9)

print("\n12. the produce writes it down, and clips re-render")
check("the green cutover is saved against the swing",
      '_sw_rec["green_cut_sec"] = round(float(_g_start), 4)' in SRC)
check("...with the green file's own frame rate beside it",
      '"green_cut_fps"' in SRC and "probe_fps(green_path)" in SRC)
check("...only when there is a green half to cut",
      "if green_path is not None and _g_start is not None:" in SRC)
check("...and a failure to record is logged, not raised",
      "could not record \n                                \"the green cutover"
      in SRC or "could not record " in SRC)
check("both render paths read it",
      SRC.count("_green_cut_g0(") == 3, "1 def + 2 call sites")
check("the produce path passes it to the builder",
      "g0=_g0, g0_fps=_g0f," in SRC)
check("the on-demand path too", "g0=_g02, g0_fps=_g02f," in SRC)
# In that scope `_sw` is a frame WIDTH, not a swing -- the swing is
# `seg`. Reading the wrong local is a one-token slip.
# `_sw` there is the frame width; the produce path's `_sw` IS a
# swing, so this has to be judged per call site, not file-wide.
_od = SRC.index("_seen2 = _green_seen_waypoints(_gb)")
check("...off the SWING there, not the width sitting next to it",
      "_green_cut_g0(seg)" in SRC[_od:_od + 150],
      SRC[_od:_od + 150].split("\n")[1].strip())
check("and a non-dict is refused rather than raised",
      read_g0(1920.0) == (None, None) and read_g0(None) == (None, None))
_rev = (ROOT / "backend/app/services/produce_queue.py").read_text()
# Pinning today's string would make this fail on the next unrelated
# bump; what matters is that it left the value g0 shipped under.
check("RENDER_REV has moved past the build that had no g0",
      'RENDER_REV = "2026-12-24-replay-pace"' not in _rev
      and 'RENDER_REV = "2026-12-25-green-land-hold"' not in _rev,
      _rev[_rev.index("RENDER_REV ="):].split("\n")[0])
_fp = _rev.index("def fingerprint")
check("...and it still feeds the fingerprint, or the bump is inert",
      '"rev": RENDER_REV,' in _rev[_fp:],
      f"at char {_rev.index(chr(34) + 'rev' + chr(34)) - _fp} of fingerprint")

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
