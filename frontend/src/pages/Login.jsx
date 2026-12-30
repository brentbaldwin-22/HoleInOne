import { useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api } from "../api.js";
import AuthSplit, { AuthField } from "../components/AuthSplit.jsx";
import useAuth from "../hooks/useAuth.js";

export default function Login() {
  const { adopt } = useAuth();
  const nav = useNavigate();
  const loc = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const res = await api.login({ email, password });
      adopt(res.token, res.user);
      const next = new URLSearchParams(loc.search).get("next") || "/me";
      nav(next, { replace: true });
    } catch (e) {
      setError(e.message.replace(/^\d+:\s*/, ""));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthSplit image="pond" eyebrow="Welcome back" title="Log in"
               subtitle="See your rounds and relive every shot."
               onSubmit={submit} error={error}
               footer={(
                 <p className="tv-auth-alt">
                   New here? <Link to="/signup">Create an account</Link>
                 </p>
               )}>
      <AuthField label="Email" type="email" required value={email}
                 onChange={(e) => setEmail(e.target.value)}
                 placeholder="Enter your email" autoComplete="email" autoFocus />
      <AuthField label="Password" type="password" required value={password}
                 onChange={(e) => setPassword(e.target.value)}
                 placeholder="Enter your password" autoComplete="current-password" />
      <p className="tv-auth-alt" style={{ margin: "-4px 0 14px", textAlign: "right" }}>
        <Link to={`/forgot-password${email ? `?email=${encodeURIComponent(email)}` : ""}`}>Forgot password?</Link>
      </p>
      <button className="tv-auth-btn" disabled={submitting || !email || !password}>
        {submitting ? "Signing in…" : "Log in"}
      </button>
    </AuthSplit>
  );
}
