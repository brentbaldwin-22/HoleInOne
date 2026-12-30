import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, setOperatorToken } from "../api.js";
import AuthSplit, { AuthField, AuthSelect } from "../components/AuthSplit.jsx";

/**
 * Per-course operator login. Each course's pro shop gets a password
 * (set by the system admin) and a scoped dashboard that only shows
 * their course's stats.
 */
export default function OperatorLogin() {
  const nav = useNavigate();
  const [courses, setCourses] = useState([]);
  const [courseToken, setCourseToken] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    api.listPublicCourses().then((cs) => setCourses(cs)).catch(() => setCourses([]));
  }, []);

  async function submit(e) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const res = await api.operatorLogin({ course_token: courseToken, password });
      setOperatorToken(res.token);
      nav("/operator", { replace: true });
    } catch (e) {
      setError(e.message.replace(/^\d+:\s*/, ""));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthSplit image="links" eyebrow="Course operator portal" title="Operator sign in"
               subtitle="Pro shops and course managers only."
               onSubmit={submit} error={error}
               footer={(
                 <p className="tv-auth-alt">
                   Need a password? <a href="mailto:contact@teevision.golf">Contact TeeVision</a>
                   <br />
                   <Link to="/admin">Looking for the system console? Admin login →</Link>
                 </p>
               )}>
      <AuthSelect label="Course" required value={courseToken}
                  onChange={(e) => setCourseToken(e.target.value)} autoFocus>
        <option value="">Select your course…</option>
        {courses.map((c) => (
          <option key={c.id} value={c.qr_token}>{c.name}</option>
        ))}
      </AuthSelect>
      <AuthField label="Password" type="password" required value={password}
                 onChange={(e) => setPassword(e.target.value)}
                 placeholder="Enter password" autoComplete="current-password" />
      <button className="tv-auth-btn" disabled={submitting || !courseToken || !password}>
        {submitting ? "Signing in…" : "Sign in to operator portal"}
      </button>
    </AuthSplit>
  );
}
