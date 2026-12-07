"""Is a camera pair's clock offset systematically wrong?

WHAT ALREADY EXISTS, so this is not reinventing it. Each Pi reports
its NTP offset and half its round trip when it uploads, and
`_d3_green_delta_sec` subtracts the difference from the raw stamp
gap. That IS the clock both rigs agree on, and it is why a corrected
delta's source ends in "+clock".

WHY THAT IS NOT ALWAYS ENOUGH. The correction fixes the rigs'
disagreement about what time it is. It cannot fix a stamp that does
not mean what the pipeline thinks it means -- a rig whose first frame
lands two seconds after it reports recording began is not
mis-clocked, it is mis-reporting, and NTP has nothing to say about
it. On #2076 the delta was clock-corrected and still sat 2.91s away
from the offset two hand-marked strikes implied.

THE TWO LOOK IDENTICAL ON ONE RECORDING and completely different
across many. NTP noise is random and averages to nothing; a stamp
that means the wrong thing is a constant and does not. So this
gathers every recording from one camera pair where BOTH an offset
measured by hand and a clocked one exist, and reports the spread.

A consistent bias is a rig to fix, and in the meantime a number that
can be applied. Noise around zero means the clocks are fine and a
single bad recording was something else.

IT CORRECTS NOTHING BY ITSELF. It reports. Applying a learned offset
to recordings nobody checked is exactly the kind of plausible
automatic adjustment that hides the fault it is compensating for,
and this project has spent enough time on measurements that quietly
answered the wrong question.
"""

from __future__ import annotations

import logging
import statistics

log = logging.getLogger("golfreelz.clock_skew")

#: Below this a disagreement is not worth calling a bias: it is
#: inside what frame quantisation and ordinary NTP noise produce.
NOISE_SEC = 0.25


def clocked_delta(ev) -> "tuple[float, float] | None":
    """(delta, error budget) from this event's stamps alone.

    DELIBERATELY NOT `_d3_green_delta_sec`. That function prefers a
    hand-measured offset when one exists, which is precisely the
    number being compared against here -- asking it would compare
    the measurement with itself and report perfect agreement on
    every recording anybody had checked.
    """
    _t, _g = (getattr(ev, "tee_recording_started_at", None),
              getattr(ev, "green_recording_started_at", None))
    if _t is None or _g is None:
        return None
    _d = (_g - _t).total_seconds()
    _to = getattr(ev, "tee_clock_offset_sec", None)
    _go = getattr(ev, "green_clock_offset_sec", None)
    _budget = 0.0
    # BOTH SIDES OR NEITHER, as the produce does: correcting one
    # clock and not the other moves the delta by that clock's whole
    # offset, which is worse than leaving it alone.
    if _to is not None and _go is not None:
        _d -= (float(_go) - float(_to))
        _budget = (float(getattr(ev, "tee_clock_error_sec", None) or 0.0)
                   + float(getattr(ev, "green_clock_error_sec", None) or 0.0))
    return _d, _budget


def measured_delta(row) -> "float | None":
    """The offset two hand-marked strikes imply, or None.

    `green_impact_frame` is written only when an operator marked the
    strike in BOTH views, so its presence is what makes the stored
    offset independent of the clocks rather than derived from them.
    """
    _em = getattr(row, "edit_metrics", None) or {}
    if _em.get("green_impact_frame") is None:
        return None
    try:
        return float(_em["tee_green_delta_sec"])
    except (KeyError, TypeError, ValueError):
        return None


def pair_skew(db, tee_camera_id, green_camera_id, limit: int = 300) -> dict:
    """How far this pair's clocked offset sits from its measured one.

    Never raises: it is a report.
    """
    from ..models import CameraEvent, LongVideoUpload

    out = {"tee_camera_id": tee_camera_id,
           "green_camera_id": green_camera_id,
           "n_checked": 0, "rows": [], "verdict": None}
    try:
        _evs = (db.query(CameraEvent)
                .filter(CameraEvent.tee_camera_id == tee_camera_id,
                        CameraEvent.green_camera_id == green_camera_id)
                .order_by(CameraEvent.id.desc())
                .limit(int(limit)).all())
        _diffs, _budgets = [], []
        for _ev in _evs:
            _c = clocked_delta(_ev)
            if _c is None:
                continue
            _row = (db.query(LongVideoUpload)
                    .filter(LongVideoUpload.camera_event_id == _ev.id)
                    .first())
            if _row is None:
                continue
            _m = measured_delta(_row)
            if _m is None:
                continue
            _d = round(_c[0] - _m, 3)
            _diffs.append(_d)
            _budgets.append(_c[1])
            out["rows"].append({
                "upload_id": _row.id, "event_id": _ev.id,
                "clocked_sec": round(_c[0], 3),
                "measured_sec": round(_m, 3),
                "disagreement_sec": _d,
                "clock_error_budget_sec": round(_c[1], 3),
            })
        out["n_checked"] = len(_diffs)
        if not _diffs:
            out["verdict"] = (
                "nothing to compare: no recording from this pair has a "
                "strike marked in both views, so nothing independent has "
                "ever checked these clocks")
            return out
        _med = round(statistics.median(_diffs), 3)
        _spread = (round(statistics.pstdev(_diffs), 3)
                   if len(_diffs) > 1 else 0.0)
        _budget = round(statistics.median(_budgets), 3) if _budgets else 0.0
        out.update({
            "median_sec": _med, "spread_sec": _spread,
            "median_clock_error_budget_sec": _budget,
            "min_sec": min(_diffs), "max_sec": max(_diffs),
        })
        # ── WHAT THE NUMBERS MEAN, SAID RATHER THAN IMPLIED ───────
        #
        # A bias well outside the rigs' own error bars is not NTP
        # noise and will not average away: it is a stamp that does
        # not mean what the pipeline reads it as.
        if abs(_med) <= max(NOISE_SEC, _budget):
            out["verdict"] = (
                "the clocks look sound: the clocked offset sits within "
                "%.2fs of the measured one across %d recording(s), which "
                "is inside what NTP noise and frame rounding produce"
                % (abs(_med), len(_diffs)))
        elif _spread <= max(NOISE_SEC, abs(_med) * 0.5):
            out["verdict"] = (
                "SYSTEMATIC: this pair's clocked offset is consistently "
                "%.2fs %s than the offset marked strikes measure, over %d "
                "recording(s) with a spread of only %.2fs. That is not "
                "noise -- it is the same error every time, which means a "
                "stamp is not the instant it is read as. Fix the rig; "
                "until then this number is the correction."
                % (abs(_med), "later" if _med > 0 else "earlier",
                   len(_diffs), _spread))
        else:
            out["verdict"] = (
                "UNSTABLE: the disagreement averages %.2fs but swings by "
                "%.2fs across %d recording(s), so there is no single "
                "number to correct with. A clock that drifts, or stamps "
                "that mean different things on different runs."
                % (_med, _spread, len(_diffs)))
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("clock skew report failed for pair %s/%s: %s",
                    tee_camera_id, green_camera_id, exc)
        out["error"] = str(exc)
        return out
