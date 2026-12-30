import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api.js";
import AuthSplit, { AuthField } from "../components/AuthSplit.jsx";
import useAuth from "../hooks/useAuth.js";

export default function Signup() {
  const { adopt } = useAuth();
  const nav = useNavigate();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      if (password.length < 8) throw new Error("Password must be at least 8 characters.");
      const res = await api.signup({ email, password, name: name || null });
      adopt(res.token, res.user);
      nav("/me", { replace: true });
    } catch (e) {
      setError(e.message.replace(/^\d+:\s*/, ""));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthSplit image="meadow" eyebrow="Join TeeVision" title="Create your account"
               subtitle="Save your rounds and relive every shot."
               onSubmit={submit} error={error}
               footer={(
                 <p className="tv-auth-alt">
                   Already have an account? <Link to="/login">Log in</Link>
                 </p>
               )}>
      <AuthField label="Name (optional)" value={name}
                 onChange={(e) => setName(e.target.value)}
                 placeholder="Your name" autoComplete="name" autoFocus />
      <AuthField label="Email" type="email" required value={email}
                 onChange={(e) => setEmail(e.target.value)}
                 placeholder="Enter your email" autoComplete="email"
                 hint="Already registered for a round with this email? We'll link your past rounds." />
      <AuthField label="Password" type="password" required minLength={8} value={password}
                 onChange={(e) => setPassword(e.target.value)}
                 placeholder="At least 8 characters" autoComplete="new-password" />
      <button className="tv-auth-btn" disabled={submitting || !email || password.length < 8}>
        {submitting ? "Creating account…" : "Create account"}
      </button>
    </AuthSplit>
  );
}
