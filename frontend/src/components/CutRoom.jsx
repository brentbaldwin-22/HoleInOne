import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "../api.js";
import { zoneName } from "../zones.js";

/*
 * CUTTING ONE RECORDING: THE MACHINE'S PASS AND THE OPERATOR'S.
 *
 * The audio cutter listens for a strike and takes four seconds before
 * it and eight after. It is right most of the time and wrong in two
 * ways that each cost a clip: a swing it never heard, and a noise it
 * mistook for one. Both are answered here, on one screen -- the pass
 * runs the moment this opens, every cut it makes is listed beside the
 * video with the frame it heard, and the operator watches the same
 * recording and adds the ones it missed or throws away the ones it
 * imagined.
 *
 * THE PASS STARTS ON ITS OWN. An operator who opened this has already
 * decided this recording needs cutting; a button that asks them to
 * say so again is a button that can be forgotten, and a recording
 * that sits uncut looks identical to one with no swings in it.
 *
 * THE CUT DOES NOT BLOCK THE WATCHING. A frame-accurate cut re-encodes
 * and takes a few seconds, and the swings in a three-minute recording
 * do not politely wait that long. So a press records the mark
 * immediately, the video never stops, and the cut lands behind it.
 *
 * WHERE THE CLIP BEGINS, NOT WHERE THE STRIKE IS. "Start clip" is
 * literal: thirteen seconds forward from the press. That is a
 * different statement from the cutter's peak, and this says so rather
 * than quietly centring the mark the way the cutter would.
 */

const CLIP_SEC = 13;

/* How far back a press lands, because a human reacts after they see
 * it. Tuned to nothing -- it is zero -- and kept as a named constant
 * so that "my clips all start half a second late" has somewhere
 * obvious to be fixed rather than being hunted through the handler. */
const REACTION_LEAD_SEC = 0;

/* How often the pass is asked whether it has finished. */
const POLL_MS = 1500;

export function fmtClock(sec) {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return "—";
  const s = Math.max(0, Number(sec));
  const m = Math.floor(s / 60);
  const r = s - m * 60;
  return `${m}:${String(Math.floor(r)).padStart(2, "0")}`
    + `.${String(Math.floor((r % 1) * 10))}`;
}

/*
 * ONE CUT, WHOEVER MADE IT. The cutter's own and the operator's land
 * in the same list and the same stage: a cut is "a swing-sized piece
 * of the recording", and how the piece was chosen is what `detector`
 * says. Showing them apart would invite the question of which list a
 * swing is in, which is never a useful thing to wonder.
 */
function CutRow({ cut, onDelete, busy, onOpen }) {
  const heard = cut.peak_time_sec;
  const made = cut.detector === "manual";
  return (
    <div className="card tight" style={{ margin: 0 }}>
      <div className="row" style={{ justifyContent: "space-between",
                                    gap: 6, alignItems: "baseline" }}>
        <b className="small">swing {(cut.idx ?? 0) + 1}</b>
        <span className="pill small">{made ? "by hand" : "heard"}</span>
      </div>
      <div className="tiny muted" style={{ marginTop: 2 }}>
        {/* THE FRAME, NOT ONLY THE SECOND. Every number downstream --
            the impact the produce anchors on, the window the wizard
            opens -- is a frame, and "33.48s" cannot be checked
            against any of them without doing arithmetic by hand. */}
        {heard != null && (
          <>strike at {fmtClock(heard)}
            {cut.impact_frame != null && <> · <b>f{cut.impact_frame}</b></>}
            <br /></>
        )}
        {cut.start_sec != null && (
          <>{fmtClock(cut.start_sec)} → {fmtClock(cut.end_sec)}
            {cut.duration_sec != null && ` · ${cut.duration_sec}s`}</>
        )}
        {cut.fps != null && <> · {cut.fps}fps</>}
      </div>
      <div className="row" style={{ gap: 8, marginTop: 4, flexWrap: "wrap" }}>
        {cut.tee_url
          ? <button type="button" className="btn ghost small"
                    style={{ width: "auto" }}
                    onClick={() => onOpen(cut.tee_url, `swing ${
                      (cut.idx ?? 0) + 1} — tee`)}>tee angle</button>
          : <span className="tiny muted">no tee angle</span>}
        {cut.green_url
          ? <button type="button" className="btn ghost small"
                    style={{ width: "auto" }}
                    onClick={() => onOpen(cut.green_url, `swing ${
                      (cut.idx ?? 0) + 1} — green`)}>green angle</button>
          : <span className="tiny muted">no green angle</span>}
      </div>
      {/* ── AND THE WAY BACK ────────────────────────────────────────
          A cut the machine imagined -- a car door, a practice swing --
          is the other half of why this screen exists, and leaving it
          to be deleted from another page would mean watching the
          recording twice. Refused once a draft has been produced from
          it: that draft would be left pointing at a swing that no
          longer exists, which reads as provenance and is not. */}
      <button type="button" className="btn ghost danger small"
              style={{ width: "100%", marginTop: 4 }}
              disabled={busy || !!cut.produced}
              title={cut.produced
                ? "a draft has been produced from this swing — send that "
                  + "back first"
                : "delete this cut and its two angle files; the recording "
                  + "itself is untouched"}
              onClick={() => onDelete(cut)}>
        {busy ? "removing…" : "delete this cut"}
      </button>
    </div>
  );
}

/* A mark the operator has just made, before the server has answered.
   It is a separate thing from a cut ON PURPOSE: the press is what
   happened, the cut is what the server made of it, and only one of
   those two should be able to be lost. */
function PendingRow({ mark, onRetry }) {
  return (
    <div className="card tight" style={{ margin: 0 }}>
      <div className="small"><b>marked</b>{" "}
        <span className="muted">
          {fmtClock(mark.start)} → {fmtClock(mark.end)}
        </span>
      </div>
      {mark.state === "cutting" ? (
        <>
          <div className="tiny muted" style={{ marginTop: 2 }}>
            cutting both angles, frame-accurate…
          </div>
          <div className="shimmer" style={{ height: 3, marginTop: 6 }} />
        </>
      ) : (
        <div className="tiny err-text" style={{ marginTop: 2 }}>
          {mark.error || "the cut failed"}{" "}
          <button type="button" className="btn ghost small"
                  style={{ width: "auto" }}
                  onClick={() => onRetry(mark)}>try again</button>
        </div>
      )}
    </div>
  );
}

export default function CutRoom({ uploadId, adminPassword, onOpenVideo,
                                  onChanged }) {
  const [row, setRow] = useState(null);
  const [cuts, setCuts] = useState(null);
  const [marks, setMarks] = useState([]);
  const [err, setErr] = useState(null);
  const [note, setNote] = useState(null);
  const [running, setRunning] = useState(false);
  const [stage, setStage] = useState(null);
  const [deleting, setDeleting] = useState(0);
  const [now, setNow] = useState(0);
  const [dur, setDur] = useState(0);

  const video = useRef(null);
  /* THE COUNTER, NOT marks.length. Two presses in the same tick both
     read the same length and both call themselves clip 3. */
  const seq = useRef(0);
  const started = useRef(false);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  const loadCuts = useCallback(async () => {
    try {
      const got = await api.flowCuts(adminPassword, { uploadId, limit: 200 });
      if (!alive.current) return;
      // OLDEST FIRST. The list reads down the recording, which is the
      // order the operator is watching it in; the endpoint serves
      // newest-first because every other page shows a mix of
      // recordings and wants the latest work at the top.
      setCuts([...(got?.cuts || [])].sort(
        (a, b) => (a.start_sec ?? 0) - (b.start_sec ?? 0)));
      if (onChanged) onChanged();
    } catch (e) {
      if (alive.current) setErr(e.message);
    }
  }, [adminPassword, uploadId, onChanged]);

  useEffect(() => {
    let dead = false;
    api.flowRawOne(adminPassword, uploadId)
      .then((r) => { if (!dead) setRow(r); })
      .catch((e) => { if (!dead) setErr(e.message); });
    return () => { dead = true; };
  }, [adminPassword, uploadId]);

  /* ── THE PASS, WATCHED TO THE END ────────────────────────────────
     `flowStartCuts` returns the moment the job is queued, so the only
     way to know what it found is to keep asking. The columns behind
     this dialog are reloaded when it stops, because what it made is
     new to them too. */
  const watch = useCallback(() => {
    const tick = async () => {
      if (!alive.current) return;
      try {
        const st = await api.flowStatus(adminPassword, uploadId);
        if (!alive.current) return;
        setStage(st?.stage || null);
        if (st?.busy ?? st?.running) {
          setTimeout(tick, POLL_MS);
          return;
        }
        setRunning(false);
        setStage(null);
        await loadCuts();
      } catch {
        // A FAILED ASK IS NOT A FAILED PASS. The job is on the
        // server; stop watching rather than claiming it died.
        if (alive.current) { setRunning(false); setStage(null); }
      }
    };
    setTimeout(tick, 600);
  }, [adminPassword, uploadId, loadCuts]);

  /* ── IT STARTS ITSELF ────────────────────────────────────────────
     Opening this IS the instruction. But not over work that is
     already here: a re-cut deletes the machine's earlier cuts, and an
     operator who opened the dialog to add one swing by hand would
     lose the other four to a pass they never asked for. */
  useEffect(() => {
    if (started.current || cuts === null) return;
    started.current = true;
    if (cuts.length > 0) {
      setNote(`${cuts.length} cut${cuts.length === 1 ? "" : "s"} already `
              + "on this recording, so the listener was not run again — "
              + "“listen again” replaces them.");
      return;
    }
    runPass();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cuts]);

  useEffect(() => { loadCuts(); }, [loadCuts]);

  const runPass = useCallback(async () => {
    setErr(null);
    setNote(null);
    setRunning(true);
    setStage("starting the listener…");
    try {
      await api.flowStartCuts(adminPassword, uploadId);
      watch();
    } catch (e) {
      setRunning(false);
      setStage(null);
      setErr(e.message);
    }
  }, [adminPassword, uploadId, watch]);

  /* ── THE PRESS ───────────────────────────────────────────────────
     Records the mark and fires the cut, in that order, and never
     waits for the second before returning. */
  const cutHere = useCallback(() => {
    const v = video.current;
    if (!v) return;
    const at = Math.max(0, (v.currentTime || 0) - REACTION_LEAD_SEC);
    const total = v.duration || dur || 0;
    if (total && at >= total - 0.05) return;   // nothing left to cut
    seq.current += 1;
    const n = seq.current;
    setMarks((m) => [...m, {
      n, start: at,
      end: total ? Math.min(at + CLIP_SEC, total) : at + CLIP_SEC,
      state: "cutting", error: null,
    }]);
    api.flowManualCut(adminPassword, uploadId, at)
      .then(async () => {
        // THE MARK GOES WHEN THE CUT ARRIVES, not before: the list
        // below is the cuts, and a mark that vanished before its cut
        // appeared would be a swing that flickered out of existence.
        await loadCuts();
        if (alive.current) {
          setMarks((m) => m.filter((x) => x.n !== n));
        }
      })
      .catch((e) => {
        if (!alive.current) return;
        setMarks((m) => m.map((x) => (
          x.n === n ? { ...x, state: "failed", error: e.message } : x)));
      });
  }, [adminPassword, uploadId, dur, loadCuts]);

  const retry = useCallback((mark) => {
    setMarks((m) => m.map((x) => (
      x.n === mark.n ? { ...x, state: "cutting", error: null } : x)));
    api.flowManualCut(adminPassword, uploadId, mark.start)
      .then(async () => {
        await loadCuts();
        if (alive.current) setMarks((m) => m.filter((x) => x.n !== mark.n));
      })
      .catch((e) => {
        if (!alive.current) return;
        setMarks((m) => m.map((x) => (
          x.n === mark.n ? { ...x, state: "failed", error: e.message } : x)));
      });
  }, [adminPassword, uploadId, loadCuts]);

  const removeCut = useCallback(async (cut) => {
    setDeleting(cut.id);
    setErr(null);
    try {
      await api.flowDeleteCut(adminPassword, cut.id);
      await loadCuts();
    } catch (e) {
      setErr(`could not remove swing ${(cut.idx ?? 0) + 1}: ${e.message}`);
    } finally {
      if (alive.current) setDeleting(0);
    }
  }, [adminPassword, loadCuts]);

  /* SPACE CUTS, and does not also scroll the page or play/pause the
     video, which is what it would do left alone. Ignored while the
     focus is in a control that has its own use for it. */
  useEffect(() => {
    const onKey = (e) => {
      if (e.code !== "Space" && e.key !== " ") return;
      const t = e.target;
      const tag = (t?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select"
          || tag === "button" || t?.isContentEditable) return;
      e.preventDefault();
      cutHere();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cutHere]);

  const open = onOpenVideo || (() => {});
  const left = dur ? Math.max(0, dur - now) : null;

  return (
    <div style={{ display: "grid", gap: 12, minHeight: 0,
                  gridTemplateColumns: "minmax(320px, 2fr) minmax(260px, 1fr)",
                  alignItems: "start" }}>
      {/* ── THE TEE ANGLE, AND THE ONE BUTTON ───────────────────── */}
      <div>
        {row === null && !err && (
          <div className="shimmer" style={{ height: 300 }} />
        )}
        {row && !row.tee_url && (
          <div className="tiny muted" style={{ padding: 10 }}>
            This recording has no tee video — there is nothing to cut.
            {" "}Its source was most likely swept off the disk.
          </div>
        )}
        {row?.tee_url && (
          <>
            {/* NO `loop`. The end of the video is the signal that the
                recording has been gone through, and a video that
                quietly restarts destroys it. */}
            <video
              ref={video}
              src={row.tee_url}
              controls
              playsInline
              preload="auto"
              style={{ width: "100%", borderRadius: 6, background: "#000",
                       display: "block", maxHeight: "52vh" }}
              onLoadedMetadata={(e) => setDur(e.target.duration || 0)}
              onTimeUpdate={(e) => setNow(e.target.currentTime || 0)}
            />
            <button type="button" className="btn"
                    style={{ width: "100%", marginTop: 8,
                             padding: "12px 0", fontSize: "1.05rem" }}
                    onClick={cutHere}>
              Start clip here
            </button>
            <div className="tiny muted" style={{ marginTop: 6 }}>
              Cuts {CLIP_SEC} seconds forward from wherever the video is
              {" "}sitting — at {fmtClock(now)} that is {fmtClock(now)} →
              {" "}{fmtClock(dur ? Math.min(now + CLIP_SEC, dur)
                : now + CLIP_SEC)}. The space bar does the same thing,
              {" "}and the video keeps playing while each cut is made.
              {left !== null && (
                <> · {fmtClock(left)} left to watch</>
              )}
            </div>
          </>
        )}
      </div>

      {/* ── WHAT THIS RECORDING HAS BEEN CUT INTO ───────────────── */}
      <div style={{ display: "grid", gap: 8 }}>
        <div className="card tight">
          <div className="small">
            <b>Cuts</b>{" "}
            <span className="pill small">{cuts?.length ?? "…"}</span>
          </div>
          <div className="tiny muted" style={{ marginTop: 2 }}>
            {row?.duration_sec ? `${fmtClock(row.duration_sec)} long · ` : ""}
            {row?.trigger_zone == null ? "no tee box recorded"
              : zoneName(row.trigger_zone, row.trigger_zone_label)}
          </div>
          {running ? (
            <>
              <div className="tiny" style={{ marginTop: 6 }}>
                <b>Listening for strikes…</b>
                {stage && <span className="muted"> {stage}</span>}
              </div>
              <div className="shimmer" style={{ height: 3, marginTop: 6 }} />
            </>
          ) : (
            <button type="button" className="btn ghost small"
                    style={{ width: "100%", marginTop: 6 }}
                    title={"Run the listener over this recording again. It "
                           + "replaces the cuts it made last time; the ones "
                           + "marked by hand are left alone."}
                    onClick={runPass}>
              ↻ listen again
            </button>
          )}
        </div>

        {err && <div className="card err-text small">{err}</div>}
        {note && <div className="card tight tiny muted">{note}</div>}

        {marks.map((m) => (
          <PendingRow key={`mk-${m.n}`} mark={m} onRetry={retry} />
        ))}

        {cuts !== null && cuts.length === 0 && !running && (
          <div className="tiny muted" style={{ opacity: 0.6,
                                               padding: "4px 2px" }}>
            Nothing cut from this recording yet. Watch the tee angle and
            {" "}press Start clip at each swing, or run the listener again.
          </div>
        )}
        {(cuts || []).map((c) => (
          <CutRow key={c.id} cut={c} onDelete={removeCut}
                  busy={deleting === c.id} onOpen={open} />
        ))}
      </div>
    </div>
  );
}
