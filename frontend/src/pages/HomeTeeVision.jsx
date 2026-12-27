import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import useAuth from "../hooks/useAuth.js";
import Footer from "../components/Footer.jsx";
import { asset } from "../design.js";

/**
 * THE HOME PAGE IN THE APPROVED "FOREST & GOLD" DESIGN.
 *
 * Visual layer only. Everything on it is the app's own data and
 * routes:
 *   - courses        api.listPublicCourses()  → each card goes to the
 *                    existing registration page /r/<qr_token>
 *   - price          api.stripeConfig().price_cents (the same number
 *                    checkout charges)
 *   - sample video   api.listShowcase() slot 1 — a real produced clip,
 *                    chosen in the admin under Home videos
 *   - account        useAuth(): /login, /signup, /me
 *   - ace terms      /legal/rules and /contests (the existing pages)
 * No registration, payment or contest logic lives here.
 */

function money(cents) {
  if (!Number.isFinite(cents)) return null;
  const d = cents / 100;
  return `$${Number.isInteger(d) ? d : d.toFixed(2)}`;
}

function CameraIcon() {
  return (
    <svg viewBox="0 0 32 32" width="34" height="34" fill="none"
         stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <circle cx="16" cy="16" r="10.5" />
      <circle cx="16" cy="16" r="4.5" />
      <path d="M16 3.5v3M16 25.5v3M3.5 16h3M25.5 16h3" strokeLinecap="round" />
    </svg>
  );
}
function ArcIcon() {
  return (
    <svg viewBox="0 0 32 32" width="34" height="34" fill="none"
         stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d="M3 25C9 8 20 5 27 8" strokeLinecap="round" />
      <circle cx="27.5" cy="8.5" r="2.6" fill="currentColor" stroke="none" />
    </svg>
  );
}
function FlagIcon() {
  return (
    <svg viewBox="0 0 32 32" width="34" height="34" fill="none"
         stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d="M9 28V4" strokeLinecap="round" />
      <path d="M9 5h14l-3 5 3 5H9" strokeLinejoin="round" />
      <ellipse cx="9" cy="28" rx="5" ry="1.6" />
    </svg>
  );
}

export default function HomeTeeVision() {
  const { user, logout } = useAuth();
  const [showcase, setShowcase] = useState(null);
  const [courses, setCourses] = useState(null);
  const [price, setPrice] = useState(null);
  const [menu, setMenu] = useState(false);
  // The showcase slot names a produced clip by URL; if that file has
  // since been removed the player would sit black. Fall back instead.
  const [videoBad, setVideoBad] = useState(false);
  const videoRef = useRef(null);

  useEffect(() => {
    api.listShowcase().then(setShowcase).catch(() => setShowcase([]));
    api.listPublicCourses().then(setCourses).catch(() => setCourses([]));
    api.stripeConfig()
      .then((c) => setPrice(money(c?.price_cents)))
      .catch(() => setPrice(null));
  }, []);

  // Escape closes the mobile menu, as it does the golfer menu.
  useEffect(() => {
    if (!menu) return undefined;
    const onKey = (e) => { if (e.key === "Escape") setMenu(false); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [menu]);

  const featured = (showcase || []).find((s) => s.position === 1 && s.source_url);
  const playable = featured && !videoBad;

  const watchSample = (e) => {
    e.preventDefault();
    setMenu(false);
    const reduce = window.matchMedia
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    document.getElementById("experience")
      ?.scrollIntoView({ behavior: reduce ? "auto" : "smooth" });
    const v = videoRef.current;
    if (v) setTimeout(() => { v.play().catch(() => {}); }, 500);
  };

  const accountName = user ? (user.name || user.email.split("@")[0]) : null;

  return (
    <div className="tv" id="top">
      <div className="tv-hero">
        <header className="tv-header">
          <Link to="/" className="tv-wordmark" aria-label="TeeVision home">
            <img src={asset("tv/teevision-wordmark-ivory.png")} alt=""
                 width="1200" height="348" />
          </Link>

          <nav className="tv-nav" aria-label="Primary">
            <a href="#experience">The experience</a>
            <a href="#courses">Courses</a>
            <a href="#ace">The $10k ace</a>
          </nav>

          <div className="tv-account">
            {user ? (
              <>
                <Link to="/me">{accountName}</Link>
                <button type="button" className="tv-linkbtn" onClick={logout}>
                  Sign out
                </button>
              </>
            ) : (
              <>
                <Link to="/login">Log in</Link>
                <Link to="/signup">Sign up</Link>
              </>
            )}
          </div>
          <Link to="/courses" className="tv-nav-book">Find your course</Link>

          <button type="button" className="tv-menu-btn"
                  aria-label={menu ? "Close menu" : "Open menu"}
                  aria-expanded={menu} aria-controls="tv-mobile-nav"
                  onClick={() => setMenu((v) => !v)}>
            <svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true">
              {menu
                ? <path d="M5 5l14 14M19 5L5 19" stroke="currentColor"
                        strokeWidth="2" strokeLinecap="round" />
                : <path d="M3 7h18M3 12h18M3 17h18" stroke="currentColor"
                        strokeWidth="2" strokeLinecap="round" />}
            </svg>
          </button>

          <div id="tv-mobile-nav" className={`tv-mobile-nav${menu ? " open" : ""}`}>
            <a href="#experience" onClick={() => setMenu(false)}>The experience</a>
            <a href="#courses" onClick={() => setMenu(false)}>Courses</a>
            <a href="#ace" onClick={() => setMenu(false)}>The $10k ace</a>
            <Link to="/courses">Find your course</Link>
            <span className="tv-mobile-sep" aria-hidden="true" />
            {user ? (
              <>
                <Link to="/me">My rounds &amp; clips{accountName ? ` · ${accountName}` : ""}</Link>
                <button type="button" className="tv-linkbtn"
                        onClick={() => { setMenu(false); logout(); }}>
                  Sign out
                </button>
              </>
            ) : (
              <>
                <Link to="/login">Log in</Link>
                <Link to="/signup">Create an account</Link>
              </>
            )}
          </div>
        </header>

        <div className="tv-hero-content">
          <p className="tv-eyebrow">The game, beautifully captured</p>
          <h1>Great shots deserve<br />to be <em>seen.</em></h1>
          <p className="tv-lead">
            From the moment you strike the ball to the moment it settles on
            the green. Relive every equipped par-3 shot, beautifully captured
            and delivered to you.
          </p>
          <div className="tv-actions">
            <Link to="/courses" className="tv-btn tv-btn-champagne">
              Find your course{price ? <span> · {price}</span> : null}
            </Link>
            <a href="#experience" className="tv-btn tv-btn-ghost"
               onClick={watchSample}>
              <span className="tv-play" aria-hidden="true">▶</span> Watch a sample
            </a>
          </div>
        </div>
      </div>

      <section className="tv-section" id="experience">
        <div className="tv-intro">
          <p className="tv-eyebrow tv-eyebrow-gold">The TeeVision experience</p>
          <h2>Every shot has a story.</h2>
          <p>Your swing. Your ball flight. Your moment.</p>
        </div>

        <div className="tv-replay">
          <div className="tv-video-frame">
            {showcase === null ? (
              <div className="tv-shimmer" />
            ) : playable ? (
              <>
                <video
                  ref={videoRef}
                  onError={() => setVideoBad(true)}
                  src={featured.source_url}
                  poster={featured.thumbnail_url || undefined}
                  controls
                  playsInline
                  preload="metadata"
                  aria-label={featured.title
                    ? `Sample replay: ${featured.title}` : "Sample replay"}
                />
                <span className="tv-video-label"><i /> Sample replay</span>
              </>
            ) : (
              <div className="tv-video-empty">
                <p>A sample replay is on its way.</p>
                <Link to="/sample">See a sample gallery</Link>
              </div>
            )}
          </div>
          {playable && (
            <div className="tv-video-meta">
              <span>{featured.title || "Par 3 · Tee to green"}</span>
              <span>{featured.caption || ""}</span>
            </div>
          )}
        </div>

        <div className="tv-process">
          <article>
            <span className="tv-icon"><CameraIcon /></span>
            <h3>The swing</h3>
            <p>One camera at the tee captures your shot.</p>
          </article>
          <article>
            <span className="tv-icon"><ArcIcon /></span>
            <h3>The flight</h3>
            <p>A broadcast-style tracer follows the ball.</p>
          </article>
          <article>
            <span className="tv-icon"><FlagIcon /></span>
            <h3>The finish</h3>
            <p>
              A second camera captures the green. Your clips arrive after
              the round.
            </p>
          </article>
        </div>
        <p className="tv-more">
          <Link to="/sample">See a full sample gallery →</Link>
        </p>
      </section>

      <section className="tv-ace" id="ace">
        <div className="tv-ace-copy">
          <p className="tv-eyebrow tv-eyebrow-champagne">The shot of a lifetime</p>
          <h2>One swing.<br /><em>$10,000.</em></h2>
          <p>
            Make a hole-in-one on any camera-equipped par 3 while you&apos;re
            registered, and we&apos;ll verify it on camera. There&apos;s no
            separate entry fee — eligibility comes with your round.
          </p>
          <div className="tv-actions">
            <Link to="/legal/rules" className="tv-btn tv-btn-ghost">
              How it works
            </Link>
            <Link to="/contests" className="tv-textlink">
              Contests &amp; prizes
            </Link>
          </div>
          <p className="tv-fine">Subject to the Official Rules.</p>
        </div>
        <div className="tv-ace-visual" aria-hidden="true">
          <svg viewBox="0 0 120 130" width="104" height="112" fill="none"
               stroke="currentColor" strokeWidth="2">
            <path d="M60 6v108" strokeLinecap="round" />
            <path d="M60 8l46 18-46 18" fill="currentColor" stroke="none" />
            <path d="M14 114c14 10 78 10 92 0" strokeLinecap="round" />
          </svg>
          <span>The ace</span>
        </div>
      </section>

      <section className="tv-section" id="courses">
        <div className="tv-course-heading">
          <div>
            <p className="tv-eyebrow tv-eyebrow-gold">Find your next round</p>
            <h2>On the course.</h2>
          </div>
          <p>Choose a participating course to capture your par-3 shots.</p>
        </div>

        {courses === null ? (
          <div className="tv-course-grid">
            <div className="tv-shimmer tv-course-skel" />
            <div className="tv-shimmer tv-course-skel" />
          </div>
        ) : courses.length === 0 ? (
          <p className="tv-empty">
            Courses are being added. Check back soon, or{" "}
            <a href="mailto:contact@teevision.golf">request an install</a>.
          </p>
        ) : (
          <div className="tv-course-grid">
            {courses.map((c) => (
              <article key={c.id} className="tv-course-card">
                <div className="tv-course-copy">
                  {c.location && <p className="tv-eyebrow tv-eyebrow-gold">{c.location}</p>}
                  <h3>{c.name}</h3>
                  <p className="tv-course-sub">Par-3 video experience</p>
                </div>
                <div className="tv-course-action">
                  {price && <strong>{price} <small>/ round</small></strong>}
                  <Link to={`/r/${c.qr_token}`} className="tv-btn tv-btn-forest">
                    Select course
                  </Link>
                </div>
              </article>
            ))}
          </div>
        )}
        {courses !== null && courses.length > 0 && (
          <p className="tv-more">
            Don&apos;t see your course?{" "}
            <a href="mailto:contact@teevision.golf">Request an install</a>
          </p>
        )}
      </section>

      <Footer />
    </div>
  );
}
