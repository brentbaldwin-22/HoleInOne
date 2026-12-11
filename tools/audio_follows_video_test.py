#!/usr/bin/env python3
"""The sound is cut to the same holes the picture was.

"we occasionally have some video frames drop (the jumpiness). with
this solution, when we lose video frames, the audio will end up
lagging more behind. is that the case with solution B as well? Is
there anyway to keep them in synch if the video is losing frames?"

Yes it was, for both, and here is why. The two halves were each made
correct on their own and they disagreed with each other:

  THE AUDIO RING FILLS ITS HOLES. `AudioRing.read` says so at length
  -- "FILL THE HOLES, DO NOT CLOSE THEM" -- and proves it on a
  fixture whose samples encode their own position. A span of audio is
  always as long as the wall clock says.

  THE VIDEO CONCAT CLOSES ITS HOLES. That is the whole reason
  `wall_offset` exists: "a clip with four seconds gone at file offset
  3 reaches its own second 3 a full seven seconds after it started."

So after a hole of N seconds the sound runs N behind the picture and
stays there, growing at every further hole. No `audio_delay_seconds`
can follow that: it is applied once, at the start.

The clip's own gap map is already carried to the mux, so nothing new
has to be measured -- delete from the sound exactly what the picture
deleted.

    python3 tools/audio_follows_video_test.py
"""
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))

from agent.copycap import drop_gaps, wall_offset  # noqa: E402
from agent.audiocap import gap_align_wav  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


# ── A RECORDING THAT SAYS WHERE EVERY SAMPLE CAME FROM ────────────
#
# The same trick the audio ring's own proof uses: each sample encodes
# the wall second it was recorded at, so "what does the clip play at
# file time t" has a checkable answer.
SR = 1000           # samples/sec, one channel, 16-bit
BPS = SR * 2


def wall_pcm(seconds):
    out = bytearray()
    for i in range(int(seconds * SR)):
        # tenths of a second, as a 16-bit value
        out += int(round(i * 10.0 / SR)).to_bytes(2, "little")
    return bytes(out)


def at(pcm, file_sec):
    """The wall second the sample at `file_sec` was recorded at."""
    i = int(file_sec * SR) * 2
    if i + 2 > len(pcm):
        return None
    return int.from_bytes(pcm[i:i + 2], "little") / 10.0


GAPS = [[3.0, 4.0], [9.0, 1.0]]
AUDIO = wall_pcm(20)
PROBES = (1.0, 2.9, 3.0, 5.0, 8.9, 9.0, 12.0)

# ── THE BUG, PINNED ───────────────────────────────────────────────
#
# A test for the fix is worth nothing if it also passes on the bug.
_worst = max(abs(wall_offset(t, GAPS) - at(AUDIO, t)) for t in PROBES)
ok_("wall-true audio really does drift against a gapped video",
    _worst >= 4.9,
    "worst miss %.1fs; if this stops being true the fix below is not "
    "being measured against anything" % _worst)
ok_("...and the drift GROWS at the second hole, it is not an offset",
    abs(wall_offset(12.0, GAPS) - at(AUDIO, 12.0))
    > abs(wall_offset(5.0, GAPS) - at(AUDIO, 5.0)) + 0.9,
    "4.0s out at the first hole and 5.0s after the second is why no "
    "single delay can fix it")

# ── THE FIX ───────────────────────────────────────────────────────
FIXED = drop_gaps(AUDIO, GAPS, BPS)
_bad = [(t, wall_offset(t, GAPS), at(FIXED, t)) for t in PROBES
        if at(FIXED, t) is None
        or abs(at(FIXED, t) - wall_offset(t, GAPS)) > 0.05]
ok_("every probe lands on the wall second the picture is showing",
    not _bad, _bad)
ok_("...and the clip is shorter by exactly what was missing",
    abs((len(AUDIO) - len(FIXED)) / float(BPS) - 5.0) < 0.01,
    "%.3fs removed, want 5.0" % ((len(AUDIO) - len(FIXED)) / float(BPS)))

# ── THINGS IT MUST NOT DO ─────────────────────────────────────────
ok_("a clean run is returned untouched",
    drop_gaps(AUDIO, [], BPS) is AUDIO
    and drop_gaps(AUDIO, None, BPS) is AUDIO,
    "most clips have no holes and must not be rewritten")
ok_("a zero-length hole takes nothing out",
    drop_gaps(AUDIO, [[3.0, 0.0]], BPS) == AUDIO)
ok_("holes are applied in order however they arrive",
    drop_gaps(AUDIO, [[9.0, 1.0], [3.0, 4.0]], BPS) == FIXED,
    "an unsorted map must not cut in the wrong places")
ok_("a hole past the end cannot make it longer",
    len(drop_gaps(AUDIO, [[500.0, 2.0]], BPS)) <= len(AUDIO))
ok_("a hole longer than what is left cannot go negative",
    len(drop_gaps(AUDIO, [[1.0, 999.0]], BPS)) <= len(AUDIO))
ok_("every result is a whole number of samples",
    all(len(drop_gaps(AUDIO, g, BPS)) % 2 == 0 for g in
        ([[1.0005, 0.0003]], [[2.3331, 1.7779]], GAPS)),
    "half a sample at the join makes every later one half of two")

# ── AND THROUGH THE REAL WAV PATH ─────────────────────────────────
#
# The separate recorder starts at the TRIGGER, not at the clip's
# first frame, and used to be lined up by handing the mux a delay.
# The lead becomes real silence so the holes can come out after it.
with tempfile.TemporaryDirectory() as _d:
    _src = Path(_d) / "in.wav"
    _dst = Path(_d) / "out.wav"
    with wave.open(str(_src), "wb") as _w:
        _w.setnchannels(1)
        _w.setsampwidth(2)
        _w.setframerate(SR)
        _w.writeframes(wall_pcm(14))      # recorder started 6s in
    _got = gap_align_wav(_src, _dst, GAPS, lead_seconds=6.0)
    ok_("the WAV path writes an aligned file", _got is not None)
    if _got:
        with wave.open(str(_dst), "rb") as _w:
            ok_("...keeping the rate and channels it was given",
                _w.getframerate() == SR and _w.getnchannels() == 1
                and _w.getsampwidth() == 2)
            _pcm = _w.readframes(_w.getnframes())
        # 6s of silence, then the recording, less the 5s of holes.
        ok_("...with the lead written as silence, not as a delay",
            _pcm[:2] == b"\x00\x00",
            "a delay is applied once and cannot survive a hole")
        ok_("...and the holes taken out of it",
            abs(len(_pcm) / float(BPS) - (6.0 + 14.0 - 5.0)) < 0.01,
            "%.2fs, want %.2f" % (len(_pcm) / float(BPS), 15.0))
    _bad2 = gap_align_wav(Path(_d) / "nope.wav", _dst, GAPS)
    ok_("a WAV it cannot read is refused, not guessed at",
        _bad2 is None,
        "the caller falls back to the delay and keeps the sound")

# ── AND BOTH PRODUCERS ASK ────────────────────────────────────────
ENG = (ROOT / "pi-agent" / "agent" / "copyengine.py").read_text()
ok_("the ring path is handed the video's holes",
    'gaps=res.get("gaps")' in ENG, "else delay=0 means nothing past "
    "the first hole")
ok_("the recorder path is too",
    "gap_align_wav(wav, _aligned, _gaps, _delay)" in ENG)
ok_("...and muxes at zero once it is aligned",
    "wav, _delay = _aligned, 0.0" in ENG)
ok_("...and falls back to the old delay if alignment fails",
    "_aligned = None" in ENG and "audio_delay_seconds=_delay" in ENG,
    "a clip with drifting sound beats a silent one")

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
