import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link, useParams } from "react-router-dom";
import { api, viewerId } from "../api.js";
import useAuth from "../hooks/useAuth.js";
import PlayerShell from "../components/PlayerShell.jsx";
import { playVideo } from "../components/VideoHost.jsx";
import { fmtDateTime } from "../time.js";
import { CourseList } from "./CoursePicker.jsx";

/*
 * THE GOLFER'S CONSOLE: /me and /me/<section>. One component, one frame
 * (PlayerShell), a section each. Everything shown is the golfer's own
 * data from the existing account endpoints.
 */

function useLoad(fn, deps = []) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    let alive = true;
    fn().then((d) => alive && setData(d)).catch((e) => alive && setError(e.message));
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return [data, error];
}

const Loading = () => <div className="card"><div className="shimmer" style={{ height: 120 }} /></div>;
const Fail = ({ msg }) => <div className="card err-text">{msg}</div>;
const flat = (buckets) => (buckets || []).flatMap((b) =>
  b.rounds.map((r) => ({ ...r, course: b.course })));

function Tile({ label, value, sub }) {
  return (
    <div className="stat">
      <div className="label">{label}</div>
      <div className="value">{value ?? "—"}</div>
      {sub && <div className="sub">{sub}</div>}
    </div>
  );
}

/* ---------------------------------------------------------------- Dashboard */
function Dashboard({ user }) {
  const [rounds, err] = useLoad(() => api.myRounds());
  const [prof] = useLoad(() => api.publicProfile(user.id), [user.id]);
  if (err) return <Fail msg={err} />;
  if (!rounds) return <Loading />;
  const all = flat(rounds).sort((a, b) => new Date(b.tee_time) - new Date(a.tee_time));
  const clips = all.reduce((n, r) => n + (r.clips?.assigned || 0), 0);
  const last = all[0];
  return (
    <>
      <div className="stat-grid">
        <Tile label="Rounds" value={all.length} sub={`${rounds.length} course${rounds.length === 1 ? "" : "s"}`} />
        <Tile label="Video clips" value={clips} sub="shots of yours" />
        <Tile label="Hole-in-ones" value={prof?.stats?.total_aces ?? 0} />
      </div>
      <div className="card">
        <h3 style={{ marginBottom: 10 }}>{last ? "Your latest round" : "Get started"}</h3>
        {last ? (
          <div className="inline" style={{ justifyContent: "space-between", width: "100%", flexWrap: "wrap", gap: 12 }}>
            <div>
              <b>{last.course.name}</b>
              <div className="small muted">{fmtDateTime(last.tee_time)} · {last.clips?.assigned || 0} clip{last.clips?.assigned === 1 ? "" : "s"}</div>
            </div>
            <Link to="/me/clips" className="btn small" style={{ width: "auto" }}>Watch your clips</Link>
          </div>
        ) : (
          <p className="muted">No rounds yet. Pick a course and your par-3 shots are filmed and delivered to you.</p>
        )}
      </div>
      {all.length > 1 && (
        <div className="card">
          <h3 style={{ marginBottom: 10 }}>Past rounds</h3>
          <table>
            <thead><tr><th>Course</th><th>Date</th><th>Clips</th><th></th></tr></thead>
            <tbody>
              {all.slice(0, 8).map((r) => (
                <tr key={r.participant_id}>
                  <td>{r.course.name}</td>
                  <td className="small">{fmtDateTime(r.tee_time)}</td>
                  <td>{r.clips?.assigned || 0}</td>
                  <td><Link to={`/g/${r.gallery_token}`}>Gallery</Link></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

/* --------------------------------------------------------------- Video clips */
function RoundClips({ round }) {
  const [d, err] = useLoad(() => api.myRoundClips(round.participant_id), [round.participant_id]);
  if (err) return <p className="err-text small">{err}</p>;
  if (!d) return <div className="shimmer" style={{ height: 60 }} />;
  if (!d.clips.length) return <p className="small muted">No clips for this round yet. They arrive after the round is processed.</p>;
  return (
    <div className="pc-grid">
      {d.clips.map((c) => {
        const url = c.tracer_url || c.source_url;
        return (
          <button key={c.id} type="button" className="pc-clip"
                  onClick={() => url && playVideo(url, `${round.course.name} — Hole ${c.hole_number}`)}>
            {c.thumbnail_url ? <img src={c.thumbnail_url} alt="" /> : <div style={{ aspectRatio: "16/9" }} />}
            <span>Hole {c.hole_number}{c.ball_in_cup ? " · hole-in-one" : ""}</span>
          </button>
        );
      })}
    </div>
  );
}
function Clips() {
  const [rounds, err] = useLoad(() => api.myRounds());
  const [open, setOpen] = useState(null);
  if (err) return <Fail msg={err} />;
  if (!rounds) return <Loading />;
  const all = flat(rounds).sort((a, b) => new Date(b.tee_time) - new Date(a.tee_time));
  if (!all.length) return <div className="card muted">No rounds yet. Hit Play now to get your first one on tape.</div>;
  return all.map((r, i) => (
    <div className="card" key={r.participant_id}>
      <div className="inline" style={{ justifyContent: "space-between", width: "100%", gap: 10, flexWrap: "wrap" }}>
        <div>
          <b>{r.course.name}</b>
          <div className="small muted">{fmtDateTime(r.tee_time)} · {r.clips?.assigned || 0} clip{r.clips?.assigned === 1 ? "" : "s"}</div>
        </div>
        <div className="inline" style={{ gap: 8 }}>
          <Link to={`/g/${r.gallery_token}`} className="btn secondary small" style={{ width: "auto" }}>Full gallery</Link>
          <button className="small" style={{ width: "auto" }}
                  onClick={() => setOpen(open === r.participant_id ? null : r.participant_id)}>
            {open === r.participant_id ? "Hide" : "Show clips"}
          </button>
        </div>
      </div>
      {(open === r.participant_id || (open === null && i === 0)) && (
        <div style={{ marginTop: 12 }}><RoundClips round={r} /></div>
      )}
    </div>
  ));
}

/* ------------------------------------------------------------------ Courses */
function Courses() {
  const [rounds, err] = useLoad(() => api.myRounds());
  const [all] = useLoad(() => api.listPublicCourses().catch(() => []));
  if (err) return <Fail msg={err} />;
  return (
    <>
      <div className="card">
        <h3 style={{ marginBottom: 4 }}>Where are you playing?</h3>
        <p className="small muted" style={{ marginBottom: 16 }}>Pick a course to see its highlights, contests and your swings there.</p>
        <CourseList courses={all} hrefFor={(c) => `/me/courses/${c.qr_token}`} />
      </div>
      {rounds && rounds.length > 0 && (
        <>
          <h3 style={{ margin: "26px 0 10px" }}>Where you've played</h3>
          <div className="grid">
            {rounds.map((b) => (
              <div className="card" key={b.course.id}>
                <h3 style={{ marginBottom: 2 }}>{b.course.name}</h3>
                <div className="small muted">{b.course.location}</div>
                <p style={{ margin: "10px 0 0" }}>
                  {b.rounds.length} round{b.rounds.length === 1 ? "" : "s"} · last played {fmtDateTime(b.rounds[0].tee_time)}
                </p>
              </div>
            ))}
          </div>
        </>
      )}
    </>
  );
}

/* --------------------------------------------------------------- Statistics */
function Stats({ user }) {
  const [rounds] = useLoad(() => api.myRounds());
  const [prof, err] = useLoad(() => api.publicProfile(user.id), [user.id]);
  if (err) return <Fail msg={err} />;
  if (!prof || !rounds) return <Loading />;
  const s = prof.stats;
  const clips = flat(rounds).reduce((n, r) => n + (r.clips?.assigned || 0), 0);
  return (
    <>
      <div className="stat-grid">
        <Tile label="Rounds played" value={s.total_rounds} />
        <Tile label="Courses" value={s.courses_played.length} sub={s.courses_played.join(", ")} />
        <Tile label="Video clips" value={clips} />
        <Tile label="Hole-in-ones" value={s.total_aces} />
        <Tile label="Closest to pin" value={s.closest_ctp_feet != null ? `${s.closest_ctp_feet} ft` : "—"} />
        <Tile label="Member since" value={prof.joined_at ? new Date(prof.joined_at).getFullYear() : "—"} />
      </div>
      <p className="small muted">
        Your public profile: <Link to={`/p/${user.id}`}>teevision.golf/p/{user.id}</Link>
      </p>
    </>
  );
}

/* ------------------------------------------------------------- Golf buddies */
function Buddies() {
  const [b, err] = useLoad(() => api.myBuddies());
  if (err) return <Fail msg={err} />;
  if (!b) return <Loading />;
  if (!b.length) return <div className="card muted">Nobody yet. Golfers booked into the same tee time as you show up here.</div>;
  return (
    <div className="card">
      <p className="small muted" style={{ marginTop: 0 }}>People booked into the same tee time as you.</p>
      <table>
        <thead><tr><th>Golfer</th><th>Rounds together</th><th>Where</th><th>Last</th></tr></thead>
        <tbody>
          {b.map((x, i) => (
            <tr key={i}>
              <td><b>{x.user_id ? <Link to={`/p/${x.user_id}`}>{x.name}</Link> : x.name}</b></td>
              <td>{x.times}</td>
              <td className="small">{x.courses.join(", ")}</td>
              <td className="small">{fmtDateTime(x.last_played)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ----------------------------------------------------------- Swing analysis */
const DIR = { better: ["Better", "sa-up"], worse: ["Worse", "sa-down"], same: ["No clear change", "sa-flat"], new: ["Measured", "sa-flat"] };

function AnalysisBody({ a, swing }) {
  const list = (title, items) => items?.length ? (
    <div className="sa-block"><h4>{title}</h4>
      <ul>{items.map((x, i) => <li key={i}>{x}</li>)}</ul></div>
  ) : null;
  const trend = [...(a.measured || []), ...(a.vs_before || [])];
  return (
    <>
      <p className="small muted" style={{ margin: "0 0 12px" }}>
        {swing.course} · Hole {swing.hole} · {fmtDateTime(swing.captured_at)}
        {a.tempo?.ratio ? <> · Tempo {a.tempo.ratio}:1 (tour average is about 3:1)</> : null}
      </p>
      {a.compared_with > 0 && trend.length > 0 && (
        <div className="sa-trend">
          <h4>Compared with your earlier swings</h4>
          {trend.map((t, i) => {
            const [label, cls] = DIR[t.direction] || DIR.same;
            return (
              <div key={i} className="sa-trend-row">
                <span className={`sa-chip ${cls}`}>{label}</span>
                <div><b>{t.topic}</b><div className="small muted">{t.note}</div></div>
              </div>
            );
          })}
        </div>
      )}
      {a.compared_with === 0 && (
        <p className="small muted sa-first">This is your first analysed swing. Later ones will be compared against it.</p>
      )}
      {a.stills?.length > 0 && (
        <div className="sa-stills">
          {a.stills.map((st) => (
            <figure key={st.label}>
              <img src={api.mediaUrl(st.url)} alt={`${st.label} position`} loading="lazy" />
              <figcaption><b>{st.label}</b>{a.still_notes?.[st.label] ? ` — ${a.still_notes[st.label]}` : ""}</figcaption>
            </figure>
          ))}
        </div>
      )}
      {String(a.summary || "").split(/\n\n+/).map((p, i) => <p key={i} style={{ margin: i ? "9px 0 0" : 0 }}>{p}</p>)}
      {list("What's working", a.good)}
      {list("What's costing you", a.costing)}
      {list("What to work on", a.improve)}
      <p className="small muted" style={{ margin: "16px 0 0" }}>
        Read from the tee camera behind you. Tempo and timing are measured from the video; the rest is
        what a coach can see from that angle. Saved to this swing{a.compared_with ? `, written with ${a.compared_with} earlier swing${a.compared_with === 1 ? "" : "s"} in view` : ""}.
      </p>
    </>
  );
}

const ADMIN_KEY = "golfreelz.adminPassword";
const TITLES = { good: "Working", costing: "Costing", improve: "Work on" };

/* TEMPORARY: Opus vs Sonnet on the same frames and prompt. Admin only; delete when decided. */
function ModelCompare({ swing }) {
  const [runs, setRuns] = useState(null);
  const [stills, setStills] = useState([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  let key = null;
  try { key = localStorage.getItem(ADMIN_KEY); } catch { /* no storage */ }
  if (!key) return null;
  async function go() {
    setBusy(true); setErr(null);
    try {
      const res = await api.compareSwingModels(swing.id, key);
      setRuns(res.runs); setStills(res.stills || []);
    }
    catch (e) {
      let m = String(e.message || e).replace(/^\d+:\s*/, "");
      try { m = JSON.parse(m).detail || m; } catch { /* plain */ }
      setErr(m);
    } finally { setBusy(false); }
  }
  return (
    <div className="sa-compare">
      <h4>Model comparison <span className="small muted">(temporary, admin only, not saved)</span></h4>
      {!runs && (
        <button type="button" className="small" style={{ width: "auto" }} onClick={go} disabled={busy}>
          {busy ? "Running both models… about a minute" : "Compare Opus vs Sonnet on this swing"}
        </button>
      )}
      {err && <p className="err-text small">{err}</p>}
      {runs && stills.length > 0 && (
        <div className="sa-stills">
          {stills.map((st) => (
            <figure key={st.label}>
              <img src={api.mediaUrl(st.url)} alt={`${st.label} position`} />
              <figcaption><b>{st.label}</b></figcaption>
            </figure>
          ))}
        </div>
      )}
      {runs && (
        <div className="sa-compare-grid">
          {runs.map((r) => (
            <div key={r.model} className="sa-compare-col">
              <h4>{r.model}</h4>
              <p className="small muted" style={{ margin: "0 0 8px" }}>
                {r.seconds}s · {r.usage ? `${r.usage.in} in / ${r.usage.out} out tokens` : "tokens n/a"}
                {r.cost_usd != null ? ` · ≈ $${r.cost_usd.toFixed(3)} (assumed list prices)` : ""}
              </p>
              {r.analysis?.ok ? (
                <>
                  {String(r.analysis.summary || "").split(/\n\n+/).map((p, i) => <p key={i} style={{ margin: i ? "8px 0 0" : 0 }}>{p}</p>)}
                  {["good", "costing", "improve"].map((k) => (r.analysis[k]?.length ? (
                    <div className="sa-block" key={k}><h4>{TITLES[k]}</h4>
                      <ul>{r.analysis[k].map((x, i) => <li key={i}>{x}</li>)}</ul></div>
                  ) : null))}
                  {r.analysis.still_notes && Object.keys(r.analysis.still_notes).length > 0 && (
                    <div className="sa-block"><h4>Stills</h4>
                      <ul>{Object.entries(r.analysis.still_notes).map(([k, v]) => <li key={k}><b>{k}:</b> {v}</li>)}</ul></div>
                  )}
                </>
              ) : <p className="err-text small">{r.analysis?.error || "No result"}</p>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function AnalysisWindow({ swing, onClose, onDone }) {
  const [a, setA] = useState(swing.analysis);
  const [err, setErr] = useState(null);
  const started = useRef(false);
  const old = a && (a.reader || 1) < 2;
  const noStills = a && !old && !(a.stills && a.stills.length);
  function run(force) {
    started.current = true;
    setErr(null);
    if (force) setA(null);
    api.analyseMySwing(swing.id, force)
      .then((r) => { setA(r); onDone(swing.id, r); })
      .catch((e) => {
        let m = String(e.message || e).replace(/^\d+:\s*/, "");
        try { m = JSON.parse(m).detail || m; } catch { /* plain text */ }
        setErr(m);
      });
  }
  useEffect(() => {
    if (a || started.current) return;
    run(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    const k = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return createPortal(
    <div className="sa-overlay" onClick={onClose}>
      <div className="sa-window sa-wide" role="dialog" aria-label="Swing analysis" onClick={(e) => e.stopPropagation()}>
        <div className="sa-head">
          <h3>Swing analysis</h3>
          <button type="button" className="ghost small" style={{ width: "auto" }} onClick={onClose}>Close</button>
        </div>
        <div className="sa-body">
          <ModelCompare swing={swing} />
          {a ? (
            <>
              {old && (
                <div className="sa-first" style={{ marginBottom: 14 }}>
                  <b>This analysis may be of the wrong person.</b> It was made before we got better at
                  finding you in the frame.{" "}
                  <button type="button" className="linklike" onClick={() => run(true)}>Analyze again</button>
                </div>
              )}
              {noStills && (
                <p className="small muted sa-first" style={{ marginBottom: 14 }}>
                  This analysis was made before we added still frames.{" "}
                  <button type="button" className="linklike" onClick={() => run(true)}>Analyze again</button>{" "}
                  to include them.
                </p>
              )}
              <AnalysisBody a={a} swing={swing} />
            </>
          ) : err ? (
            <>
              <p className="err-text">{err}</p>
              <button type="button" className="small" style={{ width: "auto" }} onClick={() => run(!!swing.redo)}>Try again</button>
            </>
          ) : (
            <>
              <div className="shimmer" style={{ height: 18, marginBottom: 10 }} />
              <div className="shimmer" style={{ height: 90, marginBottom: 10 }} />
              <p className="small muted">Reading your swing frame by frame. This takes about half a minute, and it only runs once for each swing.</p>
            </>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}

function Swing() {
  const [swings, err] = useLoad(() => api.mySwings());
  const [saved, setSaved] = useState({});
  const [open, setOpen] = useState(null);
  const onDone = useCallback((id, r) => setSaved((m) => ({ ...m, [id]: r })), []);
  if (err) return <Fail msg={err} />;
  if (!swings) return <Loading />;
  if (!swings.length) {
    return <div className="card muted">Your swings appear here after your first processed round, each with its own analysis.</div>;
  }
  const rows = swings.map((w) => ({ ...w, analysis: saved[w.id] || w.analysis }));
  const days = [];
  for (const w of rows) {
    const key = `${w.course} · ${new Date(w.tee_time).toLocaleDateString()}`;
    let g = days.find((d) => d.key === key);
    if (!g) days.push((g = { key, items: [] }));
    g.items.push(w);
  }
  const current = open && rows.find((w) => w.id === open);
  return (
    <>
      <p className="small muted" style={{ marginTop: 0 }}>
        Analyse any swing for a written read. Each analysis is saved with the swing, and later ones are
        compared with your earlier ones, so you can see what is improving and what isn't.
      </p>
      {days.map((d) => (
        <div className="card" key={d.key}>
          <h3 style={{ marginBottom: 12 }}>{d.key}</h3>
          <div className="pc-grid">
            {d.items.map((w) => (
              <div key={w.id} className="pc-swing">
                <button type="button" className="pc-clip"
                        onClick={() => w.video_url && playVideo(w.video_url, `${w.course} — Hole ${w.hole}`)}>
                  {w.thumbnail_url ? <img src={w.thumbnail_url} alt="" /> : <div style={{ aspectRatio: "16/9" }} />}
                  <span>Hole {w.hole}</span>
                </button>
                {w.can_analyse ? (
                  <button type="button" className="pc-analyse" onClick={() => setOpen(w.id)}>
                    {w.analysis ? "View analysis" : "Analyze swing"}
                  </button>
                ) : <div className="small muted" style={{ padding: "6px 2px" }}>No video to analyse</div>}
              </div>
            ))}
          </div>
        </div>
      ))}
      {current && <AnalysisWindow key={current.id} swing={current} onClose={() => setOpen(null)} onDone={onDone} />}
    </>
  );
}

function ForgotLink({ email }) {
  const [state, setState] = useState("idle");
  if (state === "sent") return <span>Reset link sent to {email}.</span>;
  return (
    <button type="button" className="linklike" disabled={state === "busy"}
            onClick={async () => { setState("busy"); try { await api.forgotPassword(email); setState("sent"); } catch { setState("idle"); } }}>
      Email me a reset link
    </button>
  );
}

/* ------------------------------------------------------------------ Profile */
function Profile({ user }) {
  const { refresh } = useAuth();
  const [name, setName] = useState(user.name || "");
  const [msg, setMsg] = useState(null);
  const [cur, setCur] = useState("");
  const [nw, setNw] = useState("");
  const [pwMsg, setPwMsg] = useState(null);
  const reg = user.last_registration || {};
  const clean = (e) => String(e.message || e).replace(/^\d+:\s*/, "").replace(/^\{"detail":"(.*)"\}$/, "$1");

  async function saveName(e) {
    e.preventDefault();
    setMsg(null);
    try { await api.updateMe({ name }); await refresh(); setMsg({ ok: "Saved." }); }
    catch (er) { setMsg({ err: clean(er) }); }
  }
  async function savePw(e) {
    e.preventDefault();
    setPwMsg(null);
    try {
      await api.changePassword({ current_password: cur, new_password: nw });
      setCur(""); setNw(""); setPwMsg({ ok: "Password changed." });
    } catch (er) { setPwMsg({ err: clean(er) }); }
  }
  return (
    <div className="grid">
      <form className="card" onSubmit={saveName}>
        <h3>Your details</h3>
        <div className="field"><label>Name</label>
          <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" /></div>
        <div className="field"><label>Email</label>
          <input value={user.email} readOnly />
          <div className="hint small muted">Your email is your sign-in, so it can't be changed here.</div></div>
        {reg.mobile && (
          <div className="field"><label>Mobile (from your last registration)</label>
            <input value={reg.mobile} readOnly /></div>
        )}
        {msg?.ok && <p className="small" style={{ color: "var(--ok)" }}>{msg.ok}</p>}
        {msg?.err && <p className="small err-text">{msg.err}</p>}
        <button>Save</button>
      </form>
      <form className="card" onSubmit={savePw}>
        <h3>Change password</h3>
        <div className="field"><label>Current password</label>
          <input type="password" value={cur} onChange={(e) => setCur(e.target.value)} autoComplete="current-password" required /></div>
        <div className="field"><label>New password</label>
          <input type="password" value={nw} onChange={(e) => setNw(e.target.value)} autoComplete="new-password" minLength={8} required />
          <div className="hint small muted">At least 8 characters.</div></div>
        <p className="small muted" style={{ margin: "0 0 10px" }}>Forgot it? <ForgotLink email={user.email} /></p>
        {pwMsg?.ok && <p className="small" style={{ color: "var(--ok)" }}>{pwMsg.ok}</p>}
        {pwMsg?.err && <p className="small err-text">{pwMsg.err}</p>}
        <button disabled={!cur || nw.length < 8}>Change password</button>
      </form>
    </div>
  );
}

/* ------------------------------------------------------------- One course */
const COURSE_PHOTOS = ["pines", "mountain", "links", "desert", "meadow", "pond", "cliffs", "marsh"];

function ClipTiles({ items, empty, label }) {
  if (!items) return <div className="shimmer" style={{ height: 90 }} />;
  if (!items.length) return <p className="small muted" style={{ margin: 0 }}>{empty}</p>;
  return (
    <div className="pc-grid">
      {items.map((c) => (
        <button key={c.clip_id || c.id} type="button" className="pc-clip"
                onClick={() => c.video_url && playVideo(c.video_url, label(c))}>
          {c.thumbnail_url ? <img src={c.thumbnail_url} alt="" /> : <div style={{ aspectRatio: "16/9" }} />}
          <span>{label(c)}</span>
        </button>
      ))}
    </div>
  );
}

function CourseSection({ title, sub, action, children }) {
  return (
    <div className="card">
      <div className="inline" style={{ justifyContent: "space-between", width: "100%", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
        <div><h3 style={{ margin: 0 }}>{title}</h3>{sub && <div className="small muted">{sub}</div>}</div>
        {action}
      </div>
      {children}
    </div>
  );
}

function CoursePage({ token }) {
  const [courses] = useLoad(() => api.listPublicCourses().catch(() => []));
  const [spot, serr] = useLoad(() => api.courseSpotlight(token), [token]);
  const [sotw] = useLoad(() => api.shotOfWeek(viewerId()).catch(() => null));
  const [swings] = useLoad(() => api.mySwings().catch(() => []));
  const course = (courses || []).find((c) => c.qr_token === token);
  const idx = Math.max(0, (courses || []).findIndex((c) => c.qr_token === token));
  const mine = course ? (swings || []).filter((w) => w.course === course.name) : null;
  const here = (sotw?.nominees || []).filter((n) => course && n.course === course.name);
  const when = (c) => `${c.golfer} · Hole ${c.hole}`;
  return (
    <PlayerShell title={course?.name || "Course"} sub={course?.location || " "}
                 image={COURSE_PHOTOS[idx % COURSE_PHOTOS.length]} playTo={`/r/${token}`}>
      {serr && <Fail msg={serr} />}

      <CourseSection title="Course highlights" sub="Shots our team picked out at this course.">
        <ClipTiles items={spot?.highlights} label={when}
                   empty="No highlights here yet. The best shots from this course will show up as they're hit." />
      </CourseSection>

      <CourseSection title="Weekly contests" sub="Decided by the shot or by a vote."
                     action={<Link to="/contests" className="btn secondary small" style={{ width: "auto" }}>All contests</Link>}>
        <div className="grid">
          <div>
            <h4 style={{ margin: "0 0 6px" }}>Closest to the pin today</h4>
            {!spot ? <div className="shimmer" style={{ height: 60 }} /> : spot.ctp_today.length === 0 ? (
              <p className="small muted" style={{ margin: 0 }}>No entries here today yet.</p>
            ) : (
              <table><tbody>
                {spot.ctp_today.map((c, i) => (
                  <tr key={c.clip_id}><td>{i + 1}</td><td>{c.golfer}</td><td>Hole {c.hole}</td><td><b>{c.distance_ft} ft</b></td></tr>
                ))}
              </tbody></table>
            )}
          </div>
          <div>
            <h4 style={{ margin: "0 0 6px" }}>Shot of the Week</h4>
            {!sotw ? <div className="shimmer" style={{ height: 60 }} /> : !sotw.open ? (
              <p className="small muted" style={{ margin: 0 }}>This week's shortlist isn't up yet.</p>
            ) : (
              <p className="small" style={{ margin: 0 }}>
                {here.length ? `${here.length} shot${here.length === 1 ? "" : "s"} from this course ${here.length === 1 ? "is" : "are"} on this week's shortlist. ` : "None from this course on this week's shortlist. "}
                Prize: {sotw.prize}. <Link to="/contests">Vote</Link>
              </p>
            )}
          </div>
        </div>
      </CourseSection>

      <CourseSection title="Hole-in-ones" sub="Every ace caught on camera at this course.">
        <ClipTiles items={spot?.aces} label={(c) => `${c.golfer} · Hole ${c.hole}`}
                   empty="No hole-in-ones here yet. Yours could be the first." />
      </CourseSection>

      <CourseSection title="My swings" sub="Your shots at this course."
                     action={<Link to="/me/swing" className="btn secondary small" style={{ width: "auto" }}>Swing analysis</Link>}>
        <ClipTiles items={mine && mine.slice(0, 8)} label={(c) => `Hole ${c.hole} · ${fmtDateTime(c.captured_at)}`}
                   empty="You haven't played this course with TeeVision yet." />
      </CourseSection>

      <div className="card" style={{ textAlign: "center", padding: 26 }}>
        <h3 style={{ margin: "0 0 4px" }}>Ready to play {course?.name || "here"}?</h3>
        <p className="small muted" style={{ margin: "0 0 16px" }}>Register your round and your par-3 shots are filmed and delivered to you.</p>
        <Link to={`/r/${token}`} className="tv-playnow tv-playnow-inline"><span aria-hidden="true">▶</span> Play now</Link>
      </div>
    </PlayerShell>
  );
}

const SECTIONS = {
  "": { title: "Dashboard", sub: "Your game at a glance.", image: "marsh", View: Dashboard },
  clips: { title: "Video clips", sub: "Every shot, on tape.", image: "meadow", View: Clips },
  courses: { title: "Courses", sub: "Find a course and start your round.", image: "mountain", View: Courses },
  stats: { title: "Statistics", sub: "The numbers behind the shots.", image: "desert", View: Stats },
  buddies: { title: "Golf buddies", sub: "Who you've played with.", image: "pond", View: Buddies },
  swing: { title: "Swing analysis", sub: "See your ball flight.", image: "links", View: Swing },
  profile: { title: "Profile", sub: "Your account.", image: "cliffs", View: Profile },
};

export default function PlayerConsole() {
  const { section = "", token } = useParams();
  const { user } = useAuth();
  if (token) return <CoursePage token={token} />;
  const sec = SECTIONS[section] || SECTIONS[""];
  const View = sec.View;
  return (
    <PlayerShell title={sec.title} sub={sec.sub} image={sec.image}>
      {user ? <View user={user} /> : <Loading />}
    </PlayerShell>
  );
}
