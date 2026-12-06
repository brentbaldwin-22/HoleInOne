"""How much CPU this container actually has, and telling OpenCV about it.

WHY THIS EXISTS. `os.cpu_count()` reports the HOST's cores, not the
share this container is allowed to use. On a throttled deployment those
two numbers can be wildly different -- eight cores visible, one core's
worth of quota -- and OpenCV believes the first one. It then runs every
`cv2` operation across eight threads that are collectively descheduled
whenever they exceed the quota, so a decode spends its time being
throttled and context-switched rather than decoding.

The effect is worst on exactly the work the produce does: long runs of
per-frame OpenCV calls, which is a thread pool started and stopped
thousands of times. Matching the pool to the real quota is not a
micro-optimisation on a box like that; it is the difference between
using the CPU you have and thrashing it.

On an unthrottled machine the quota is unlimited, this reads the real
core count, and nothing changes.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("golfreelz.cpu")


def cgroup_quota() -> float | None:
    """CPU cores this container may use, or None when unlimited/unknown.

    Both cgroup layouts, because which one a host uses is not something
    the application gets to choose:
      v2  /sys/fs/cgroup/cpu.max      -> "<quota> <period>" or "max ..."
      v1  cpu.cfs_quota_us / cpu.cfs_period_us, quota -1 when unlimited
    """
    try:
        p2 = Path("/sys/fs/cgroup/cpu.max")
        if p2.exists():
            parts = p2.read_text().split()
            if len(parts) >= 2 and parts[0] != "max":
                q, per = float(parts[0]), float(parts[1])
                if q > 0 and per > 0:
                    return q / per
            return None
        pq = Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
        pp = Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
        if pq.exists() and pp.exists():
            q, per = float(pq.read_text().strip()), float(pp.read_text().strip())
            if q > 0 and per > 0:
                return q / per
    except (OSError, ValueError) as exc:
        log.debug("could not read the cgroup CPU quota: %s", exc)
    return None


def throttle_stat() -> dict | None:
    """How much this container has been held off the CPU, so far.

    THE NUMBER THAT EXPLAINS A SLOW ENCODE THAT IS NOT SLOW CODE.
    A container over its quota is not descheduled fairly across the
    period -- it is stopped dead until the next one. ffmpeg then
    reports a perfectly ordinary frame rate for the time it was
    allowed to run, while the wall clock says something else
    entirely, and nothing in a timing breakdown distinguishes that
    from work that simply took longer.

    Counters are cumulative since the container started, so a
    measurement is two reads and a subtraction -- see `throttled_since`.

      v2  /sys/fs/cgroup/cpu.stat   nr_periods / nr_throttled /
                                    throttled_usec
      v1  cpu.stat under cpu/       nr_throttled / throttled_time (ns)

    Returns None where neither exists, which is most development
    machines and is not an error.
    """
    try:
        p2 = Path("/sys/fs/cgroup/cpu.stat")
        if p2.exists():
            _d = {}
            for line in p2.read_text().splitlines():
                _k, _, _v = line.partition(" ")
                try:
                    _d[_k] = int(_v)
                except ValueError:
                    continue
            if "throttled_usec" in _d or "nr_throttled" in _d:
                return {"nr_periods": _d.get("nr_periods"),
                        "nr_throttled": _d.get("nr_throttled"),
                        "throttled_sec": round(
                            _d.get("throttled_usec", 0) / 1e6, 3)}
        p1 = Path("/sys/fs/cgroup/cpu/cpu.stat")
        if p1.exists():
            _d = {}
            for line in p1.read_text().splitlines():
                _k, _, _v = line.partition(" ")
                try:
                    _d[_k] = int(_v)
                except ValueError:
                    continue
            if "throttled_time" in _d or "nr_throttled" in _d:
                return {"nr_periods": _d.get("nr_periods"),
                        "nr_throttled": _d.get("nr_throttled"),
                        "throttled_sec": round(
                            _d.get("throttled_time", 0) / 1e9, 3)}
    except (OSError, ValueError) as exc:
        log.debug("could not read the cgroup throttle stats: %s", exc)
    return None


def throttled_since(before, wall_sec=None) -> dict | None:
    """What was thrown away between `before` and now.

    `before` is an earlier `throttle_stat()`. Returns the delta, and
    -- when told how long the stretch was on the wall clock -- what
    share of it was spent stopped. None when the counters are not
    available at either end, because a missing measurement must not
    read as a measured zero.
    """
    now = throttle_stat()
    if not before or not now:
        return None
    _sec = round(max(0.0, (now.get("throttled_sec") or 0.0)
                     - (before.get("throttled_sec") or 0.0)), 3)
    _n = max(0, (now.get("nr_throttled") or 0)
             - (before.get("nr_throttled") or 0))
    out = {"throttled_sec": _sec, "nr_throttled": _n,
           "periods": max(0, (now.get("nr_periods") or 0)
                          - (before.get("nr_periods") or 0))}
    if wall_sec and wall_sec > 0:
        out["throttled_pct"] = round(100.0 * _sec / float(wall_sec), 1)
    return out


def effective_cpus() -> int:
    """Cores this process can actually use, at least 1.

    The smaller of the quota and the visible core count -- a quota above
    the core count does not conjure cores, and a core count above the
    quota is the lie this module exists to stop believing.
    """
    host = os.cpu_count() or 1
    q = cgroup_quota()
    if q is None:
        return max(1, host)
    return max(1, min(host, int(q)))


def describe() -> dict:
    """What the machine is, for a timing report to carry.

    Reported rather than only logged, because "why is production six
    times slower than dev on the same video" is answerable from two
    timing tables side by side ONLY if each one says what it ran on.
    """
    out = {
        "host_cpus": os.cpu_count(),
        "cgroup_quota_cpus": cgroup_quota(),
        "effective_cpus": effective_cpus(),
        "cv2_threads": None,
    }
    try:
        import cv2  # type: ignore

        out["cv2_threads"] = cv2.getNumThreads()
    except Exception as exc:  # noqa: BLE001
        log.debug("cv2 thread count unavailable: %s", exc)
    return out


def tune_opencv() -> dict:
    """Point OpenCV's thread pool at the quota. Safe to call twice."""
    info = describe()
    want = info["effective_cpus"]
    try:
        import cv2  # type: ignore

        before = cv2.getNumThreads()
        if before != want:
            cv2.setNumThreads(want)
            info["cv2_threads"] = cv2.getNumThreads()
            log.info(
                "opencv threads %s -> %s (host reports %s core(s), cgroup "
                "allows %s)", before, info["cv2_threads"], info["host_cpus"],
                info["cgroup_quota_cpus"],
            )
        else:
            log.info("opencv threads already %s (host %s, quota %s)",
                     before, info["host_cpus"], info["cgroup_quota_cpus"])
    except Exception as exc:  # noqa: BLE001
        log.warning("could not tune opencv threads: %s", exc)
    return info
