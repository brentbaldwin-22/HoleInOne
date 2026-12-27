"""Which tracer to draw, and what it is made of.

TWO LOOKS, ONE GEOMETRY. The flight path, the smoothing, the reveal
schedule and where the line breaks are decided elsewhere and are not
style's business. This file decides only what gets painted along a
path that has already been worked out.

    glow        a screened Gaussian halo, a coloured core and a pale
                inner highlight: three strokes and a blur.
    broadcast   one filled ribbon that tapers from the launch to the
                tip, straight alpha, nothing underneath it.

WHY THERE IS A SECOND ONE. The glow costs 12.90s of a 23.61s render
on one core -- 54.6% of a produce -- because a screen blend has to
leave yuv, and leaving yuv is most of what an overlay costs. A
tapered ribbon is one alpha layer: the same compositor the core
already uses, no blur, no second pipe, no colour-space round trip.
Televised coverage draws it this way too, which is the other half of
the argument.

COLOURS ARE BGR, because every array in `ai_tracer` is an OpenCV
array and ffmpeg reads them as `bgra` with no swap.

WIDTHS ARE IN PIXELS AT 1080 AND SCALE WITH THE FRAME. A ribbon
specified in pixels would be a different line at a different height,
and the rigs are not guaranteed to stay at 1080 forever.
"""

from __future__ import annotations

import os

# #FF5722 and #258AFF, as BGR triples.
ORANGE_BGR = (34, 87, 255)
BLUE_BGR = (255, 138, 37)
# TeeVision gold, #C4A570 (the site's --accent), as BGR.
GOLD_BGR = (112, 165, 196)

#: Every style, by the name `GR_TRACER_STYLE` takes.
STYLES: dict[str, dict] = {
    # ── KEPT, CONFIGURABLE, AND NO LONGER THE DEFAULT ─────────────
    #
    # Still selectable with GR_TRACER_STYLE=glow and still rendered
    # by both paths. It is not being optimised further: the screen
    # blend costs 12.90s of a 23.61s render and the only way to make
    # it cheaper is to stop screening, which is what the broadcast
    # style is.
    "glow": {
        "kind": "glow",
        "label": "glowing (legacy style)",
    },
    # ── THE BROADCAST LOOK ────────────────────────────────────────
    #
    # `w0`/`w1` are the ribbon's width in pixels at 1080p, at the
    # launch and at the tip. `opacity` is the whole line's alpha.
    # `fade_frac` is how much of the line fades in from the launch
    # and `fade_floor` how faint it starts: televised tracers are
    # not a hard-edged bar sprouting from the clubface.
    "broadcast-orange": {
        "kind": "broadcast",
        "label": "broadcast, orange-red",
        "bgr": ORANGE_BGR,
        "w0": 15.0, "w1": 2.5,
        "opacity": 0.90,
        "fade_frac": 0.22, "fade_floor": 0.10,
    },
    "broadcast-gold": {
        "kind": "broadcast",
        "label": "broadcast, TeeVision gold",
        "bgr": GOLD_BGR,
        "w0": 15.0, "w1": 2.5,
        "opacity": 0.90,
        "fade_frac": 0.22, "fade_floor": 0.10,
    },
    "broadcast-blue": {
        "kind": "broadcast",
        "label": "broadcast, TeeVision blue",
        "bgr": BLUE_BGR,
        "w0": 15.0, "w1": 2.5,
        "opacity": 0.90,
        "fade_frac": 0.22, "fade_floor": 0.10,
    },
}

#: WHAT THE CLIPS LOOK LIKE unless a deployment says otherwise.
#:
#: Chosen on the pictures, not on the clock: the owner compared all
#: three on real footage and picked this one. That it is also 57.9%
#: faster than the glow -- 9.79s against 23.28s on one core, one
#: alpha layer against a screen blend and a Gaussian -- is why the
#: question was asked, not why it was answered.
DEFAULT = "broadcast-gold"


def names() -> list[str]:
    return list(STYLES)


def get(name=None) -> dict:
    """One style by name, falling back to the default.

    NEVER RAISES, and that is deliberate: this is read from an
    environment variable on a server somebody else configures, and a
    typo in it should produce the tracer we have always drawn rather
    than no clip at all.
    """
    _s = STYLES.get(str(name or "").strip().lower())
    if _s is None:
        _s = STYLES[DEFAULT]
    return dict(_s, name=next(k for k, v in STYLES.items() if v is _s)
                if _s in STYLES.values() else DEFAULT)


def current() -> dict:
    """The style this deployment draws, from `GR_TRACER_STYLE`."""
    return get(os.environ.get("GR_TRACER_STYLE", DEFAULT))


def scaled(style: dict, height: int) -> tuple[float, float]:
    """(start, end) ribbon half-widths in pixels for this frame."""
    _k = max(0.25, float(height) / 1080.0)
    return (max(1.0, float(style.get("w0", 15.0)) * _k) / 2.0,
            max(0.5, float(style.get("w1", 2.5)) * _k) / 2.0)
