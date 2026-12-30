import { useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../api.js";
import AuthSplit, { AuthField } from "../components/AuthSplit.jsx";

export default function ForgotPassword() {
  const loc = useLocation();
  const [email, setEmail] = useState(new URLSearchParams(loc.search).get("email") || "");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function submit(e) {
    e.preventDefault();
    setBusy(true); setError(null);
    try { await api.forgotPassword(email.trim()); setSent(true); }
    catch (er) { setError(er.message.replace(/^\d+:\s*/, "")); }
    finally { setBusy(false); }
  }

  const footer = <p className="tv-auth-alt"><Link to="/login">Back to log in</Link></p>;
  if (sent) {
    return (
      <AuthSplit image="pond" eyebrow="Check your email" title="Link on its way"
                 subtitle={`If ${email} has a TeeVision account, a reset link is in its inbox now. It works for one hour.`}
                 footer={footer}>
        <p className="small muted">Nothing there after a few minutes? Check spam, or{" "}
          <button type="button" className="linklike" onClick={() => setSent(false)}>try again</button>.</p>
      </AuthSplit>
    );
  }
  return (
    <AuthSplit image="pond" eyebrow="Account" title="Reset your password"
               subtitle="Enter your email and we'll send you a link to choose a new password."
               onSubmit={submit} error={error} footer={footer}>
      <AuthField label="Email" type="email" required value={email}
                 onChange={(e) => setEmail(e.target.value)}
                 placeholder="Enter your email" autoComplete="email" autoFocus />
      <button className="tv-auth-btn" disabled={busy || !email}>{busy ? "Sending…" : "Send reset link"}</button>
    </AuthSplit>
  );
}
