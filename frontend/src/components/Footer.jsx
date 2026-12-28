import { Link } from "react-router-dom";
import useTeevision, { asset } from "../design.js";

// Forest & Gold footer: the forest wordmark on ivory, then the same
// links the footer has always carried plus the golfer-menu destinations
// the redesigned home page no longer shows in a menu.
function TeevisionFooter() {
  return (
    <footer className="tv-footer">
      <div className="tv-footer-top">
        <Link to="/" className="tv-footer-logo" aria-label="TeeVision home"
              onClick={() => window.scrollTo({ top: 0 })}>
          <img src={asset("tv/teevision-wordmark.png")} alt=""
               width="1200" height="376" />
        </Link>
        <span className="tv-footer-tag">
          Every par-3 shot, traced and delivered.
        </span>
        <a href="#top" className="tv-footer-up"
           onClick={(e) => {
             e.preventDefault();
             window.scrollTo({ top: 0, behavior: "smooth" });
           }}>
          Back to top
        </a>
      </div>
      <nav className="tv-footer-links" aria-label="Footer">
        <Link to="/courses">Find your course</Link>
        <Link to="/contests">Contests &amp; prizes</Link>
        <Link to="/watch">Live broadcast</Link>
        <Link to="/sample">Sample gallery</Link>
        <Link to="/legal/faq">FAQ</Link>
        <Link to="/legal/terms">Terms of Service</Link>
        <Link to="/legal/privacy">Privacy Policy</Link>
        <Link to="/legal/rules">Contest Rules</Link>
        <Link to="/operator/login">Course operator portal</Link>
        <Link to="/admin">Staff</Link>
        <a href="mailto:contact@teevision.golf">Contact</a>
      </nav>
      <div className="tv-footer-fine">
        © {new Date().getFullYear()} TeeVision. $10,000{" "}
        <Link to="/legal/rules">hole-in-one contest</Link>.
      </div>
    </footer>
  );
}

export default function Footer() {
  const tv = useTeevision();
  if (tv) return <TeevisionFooter />;
  return (
    <footer
      style={{
        marginTop: 40,
        paddingTop: 20,
        borderTop: "1px solid var(--border)",
        color: "var(--ink-soft)",
        fontSize: "0.82rem",
      }}
    >
      <div style={{ display: "flex", flexWrap: "wrap", gap: 18, justifyContent: "center" }}>
        <Link to="/legal/faq">FAQ</Link>
        <Link to="/legal/terms">Terms of Service</Link>
        <Link to="/legal/privacy">Privacy Policy</Link>
        <Link to="/legal/rules">Contest Rules</Link>
        <Link to="/operator/login">Course operator portal</Link>
        <a href="mailto:contact@teevision.golf">Contact</a>
      </div>
      <div style={{ textAlign: "center", marginTop: 12 }}>
        © {new Date().getFullYear()} TeeVision. $20 per round on the par-3 video
        system · $10,000 <Link to="/legal/rules">hole-in-one contest</Link>.
      </div>
    </footer>
  );
}
