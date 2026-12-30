import { useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api } from "../api.js";
import AuthSplit, { AuthField } from "../components/AuthSplit.jsx";
import useAuth from "../hooks/useAuth.js";

export default function ResetPassword() {
  const loc = useLocation();
  const nav = useNavigate();
  const { adopt } = useAuth();
  const token = new URLSearchParams(loc.search).get("token") || "";
  const [pw, setPw] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function submit(e) {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      const res = await api.resetPassword(token, pw);
      adopt(res.token, res.user);   // signed straight in
      nav("/me", { replace: true });
    } catch (er) {
      let m = String(er.message || er).replace(/^\d+:\s*/, "");
      try { m = JSON.parse(m).detail || m; } catch { /* plain text */ }
      setError(m);
    } finally { setBusy(false); }
  }

  const footer = <p className="tv-auth-alt"><Link to="/forgot-password">Need a new link?</Link></p>;
  if (!token) {
    return (
      <AuthSplit image="meadow" eyebrow="Account" title="Link not valid"
                 subtitle="This page needs the link from your reset email." footer={footer}>
        <Link className="tv-auth-btn" to="/forgot-password" style={{ textAlign: "center", textDecoration: "none" }}>Send me a new link</Link>
      </AuthSplit>
    );
  }
  return (
    <AuthSplit image="meadow" eyebrow="Account" title="Choose a new password"
               subtitle="Pick something at least 8 characters long."
               onSubmit={submit} error={error} footer={footer}>
      <AuthField label="New password" type="password" required minLength={8} value={pw}
                 onChange={(e) => setPw(e.target.value)} autoComplete="new-password" autoFocus />
      <button className="tv-auth-btn" disabled={busy || pw.length < 8}>{busy ? "Saving…" : "Save and log in"}</button>
    </AuthSplit>
  );
}
