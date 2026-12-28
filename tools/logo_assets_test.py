#!/usr/bin/env python3
"""THE LOCKUPS KEEP THEIR TRANSPARENT GROUND.

The four themed logos are RGBA, and the transparency is not a detail:
it is the "white" around the letters. The page shows through it, which
is what makes a black first word readable on the cream site.

Resetting the wordmark through `Image.open(p).convert("RGB")` dropped
the alpha and composited the ground onto BLACK. Every themed logo
became a dark slab with an invisible "TEE" in it, and nothing failed
-- the files were valid PNGs of the wrong picture.

    python3 tools/logo_assets_test.py
"""
import pathlib
import sys

import numpy as np
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
PUB = ROOT / "frontend/public"
THEMED = ("ember", "fairway", "sky", "sunset")
FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}"
          f"  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


print("\n1. every themed lockup still has a transparent ground")
for n in THEMED:
    p = PUB / "logos" / f"{n}.png"
    im = Image.open(p)
    check(f"{n}.png is RGBA", im.mode == "RGBA", im.mode)
    if im.mode != "RGBA":
        continue
    al = np.asarray(im)[..., 3]
    clear = (al < 16).mean()
    # The originals sit at 23-30% clear. Anything near zero means the
    # ground was flattened onto a colour.
    check(f"{n}.png has a real transparent area",
          0.10 <= clear <= 0.60, f"{clear:.0%} clear")

print("\n2. the marks, which never carried a name, are untouched")
for n in THEMED:
    p = PUB / "logos" / f"{n}-mark.png"
    check(f"{n}-mark.png is still RGBA", Image.open(p).mode == "RGBA")

print("\n3. the wordmark reads on the cream page")
CREAM = np.array([248, 244, 236])
for n in THEMED:
    im = Image.open(PUB / "logos" / f"{n}.png").convert("RGBA")
    a = np.asarray(im).astype(int)
    h = a.shape[0]
    band = a[int(h * 0.78):]            # the wordmark sits at the foot
    lit = band[..., 3] > 128
    rgb = band[..., :3]
    dark = lit & (rgb.max(2) < 70)
    check(f"{n}.png has dark letters for the first word",
          dark.sum() > 400, f"{int(dark.sum())} px")
    # composited on cream those letters must stay dark, not vanish
    al = (band[..., 3:4] / 255.0)
    flat = rgb * al + CREAM * (1 - al)
    check(f"...and they survive compositing on cream",
          flat[dark].max(1).mean() < 90,
          f"mean lum {flat[dark].mean():.0f}")

print("\n4. the main lockup is opaque, as it always was")
main = PUB / "teevision-logo.png"
check("teevision-logo.png exists", main.exists())
if main.exists():
    im = Image.open(main)
    check("it is RGB on its own pale ground", im.mode == "RGB", im.mode)
    a = np.asarray(im.convert("RGB")).astype(int)
    check("its ground is the site's cream, not black",
          a[2, 2].min() > 200, f"rgb{tuple(a[2, 2])}")
    # The Forest & Gold wordmark is centred on its plate, with the arc
    # above it, so look at the whole file rather than a bottom strip.
    check("its lettering is dark on that ground",
          (a.max(2) < 70).sum() > 2000,
          f"{int((a.max(2) < 70).sum())} px")

print("\n5. the email footer logo is opaque, so dark mode cannot eat it")
# A mail client in dark mode composites a transparent PNG onto its own
# near-black body, and the wordmark is dark green. If this file ever
# goes back to RGBA the footer silently disappears for every reader on
# dark mode -- no error, just a gap where the sign-off was.
mail = PUB / "tv" / "teevision-email-logo.png"
check("teevision-email-logo.png exists", mail.exists())
if mail.exists():
    im = Image.open(mail)
    check("it has no alpha channel", im.mode == "RGB", im.mode)
    a = np.asarray(im.convert("RGB")).astype(int)
    check("its plate is the brand linen, not black",
          a[2, 2].min() > 200, f"rgb{tuple(a[2, 2])}")
    check("the wordmark is dark against it",
          (a.max(2) < 90).sum() > 2000, f"{int((a.max(2) < 90).sum())} px")

print("\n6. the old name is gone from the asset tree")
check("no golfreelz-logo.png remains",
      not (PUB / "golfreelz-logo.png").exists())
check("nothing still points at it",
      not any("golfreelz-logo" in p.read_text(encoding="utf-8", errors="ignore")
              for p in list((ROOT / "backend/app").rglob("*.py"))
              + list((ROOT / "frontend/src").rglob("*.js*"))))

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
