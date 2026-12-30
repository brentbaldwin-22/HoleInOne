import { Link, useLocation } from "react-router-dom";
import TvHeader from "./TvHeader.jsx";
import { pageBand, adminBand } from "../pageBands.js";
import BackLink from "./BackLink.jsx";
import GolferMenu from "./GolferMenu.jsx";
import useAuth from "../hooks/useAuth.js";
import useSiteTheme from "../hooks/useSiteTheme.js";
import { logoUrl } from "../theme.js";
import useTeevision, { asset } from "../design.js";

// The logo comes in one colourway per direction (blue/cyan, sunset red,
// green/lime), and the site wears whichever an admin picked in /admin —
// so the mark here follows the theme rather than being a fixed file.
// Each PNG is the full lockup: golfer silhouette AND the TeeVision
// THE FULL LOCKUP, not the mark. The mark is the banded block on
// its own and carries no name, so a header built on it said
// nothing — this one has TEEVISION set under the block.

export function Brand({ subtitle, hideAccount }) {
  const { user, logout } = useAuth();
  const theme = useSiteTheme();
  // Forest & Gold: the serif TeeVision wordmark (forest lettering, for
  // the light ground every page except the home hero sits on).
  const tv = useTeevision();
  const { pathname } = useLocation();
  // Customer-facing pages wear the photograph header; the staff consoles
  // keep their working header.
  const band = tv ? pageBand(pathname) : null;
  const staff = tv ? adminBand(pathname) : null;
  if (staff) {
    return (
      <div className="tv tv-page">
        <div className="tv-adminhero"
             style={{ "--band": `url(${asset(`tv/photo-${staff.image}.webp`)})`,
                      "--band-sm": `url(${asset(`tv/photo-${staff.image}-960.webp`)})` }}>
          {/* Shown only when there is no sidebar to carry the logo (sign-in). */}
          <Link to="/" className="tv-adminhero-logo" aria-label="TeeVision home">
            <img src={asset("tv/teevision-wordmark-ivory.png")} alt="" width="1200" height="376" />
          </Link>
          <h1>{staff.title}</h1>
          <p className="tv-adminhero-sub">{staff.sub}</p>
        </div>
        <BackLink />
      </div>
    );
  }
  if (band) {
    return (
      <div className="tv tv-page">
        <div className="tv-hero tv-pagehero"
             style={{ "--band": `url(${asset(`tv/photo-${band.image}.webp`)})`,
                      "--band-sm": `url(${asset(`tv/photo-${band.image}-960.webp`)})` }}>
          <TvHeader />
          <div className="tv-hero-content">
            <p className="tv-eyebrow">{subtitle || band.eyebrow}</p>
            {band.title && <h1>{band.title}</h1>}
          </div>
        </div>
        <BackLink />
      </div>
    );
  }
  return (
    <>
    <div className="brand" style={{ justifyContent: "space-between", width: "100%" }}>
      <div className="brand-left">
      <GolferMenu />
      <Link
        to="/"
        style={{ display: "flex", alignItems: "center", gap: 14, textDecoration: "none", color: "inherit" }}
      >
        {tv ? (
          <img
            src={asset("tv/teevision-wordmark.png")}
            alt="TeeVision"
            className="tv-logo"
            width="1200"
            height="376"
          />
        ) : (
          <img
            src={logoUrl(theme.direction)}
            alt="TeeVision"
            style={{ height: 62, width: "auto", display: "block" }}
          />
        )}
        {subtitle && <div className="tag">{subtitle}</div>}
      </Link>
      </div>
      {!hideAccount && (
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          {user ? (
            <>
              <Link to="/me" className="btn secondary small" style={{ width: "auto" }}>
                {user.name || user.email.split("@")[0]}
              </Link>
              <button className="ghost small" onClick={logout} style={{ width: "auto" }}>
                Sign out
              </button>
            </>
          ) : (
            <>
              <Link to="/login" className="btn ghost small" style={{ width: "auto" }}>Log in</Link>
              <Link to="/signup" className="btn small" style={{ width: "auto" }}>Sign up</Link>
            </>
          )}
        </div>
      )}
    </div>
    {/* Under the header rather than in it: the brand row is the logo and
        the account controls, and a third thing wedged between them moves
        the logo on every page. */}
    <BackLink />
    </>
  );
}

// Kept for backward compatibility with any code that imports FlagIcon
// directly. The header now uses the full PNG logo (see Brand above).
export function FlagIcon({ size = 20 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M7 4v17" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <path d="M7 4l11 3.2L7 10.4" fill="currentColor" />
      <circle cx="7" cy="21" r="1.8" fill="currentColor" />
    </svg>
  );
}

export function Icon({ name, size = 20 }) {
  const paths = {
    camera: (
      <>
        <path d="M4 7a2 2 0 0 1 2-2h2l1.5-2h5L16 5h2a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
        <circle cx="12" cy="13" r="3.5" stroke="currentColor" strokeWidth="1.6" />
      </>
    ),
    check: <path d="M5 12.5l4.2 4.2L19 7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />,
    download: (
      <>
        <path d="M12 4v12m0 0l-4-4m4 4l4-4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M5 20h14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
      </>
    ),
    share: (
      <>
        <circle cx="6" cy="12" r="2.6" stroke="currentColor" strokeWidth="1.6" />
        <circle cx="18" cy="6" r="2.6" stroke="currentColor" strokeWidth="1.6" />
        <circle cx="18" cy="18" r="2.6" stroke="currentColor" strokeWidth="1.6" />
        <path d="M8.3 10.8l7.4-3.6M8.3 13.2l7.4 3.6" stroke="currentColor" strokeWidth="1.6" />
      </>
    ),
    flag: (
      <>
        <path d="M6 3v18" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        <path d="M6 4h11l-2 3 2 3H6" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
      </>
    ),
    qr: (
      <>
        <path d="M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4z" stroke="currentColor" strokeWidth="1.6" />
        <path d="M14 14h2v2h-2zM18 14h2v2h-2zM14 18h2v2h-2zM18 18h2v2h-2z" fill="currentColor" />
      </>
    ),
    chart: (
      <>
        <path d="M4 20V8m6 12V4m6 16v-8m6 8V12" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
      </>
    ),
    dollar: (
      <>
        <path d="M12 3v18" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        <path d="M16 7.5C16 6.1 14 5 12 5s-4 1-4 3 2 2.5 4 3 4 1 4 3-2 3-4 3-4-1.1-4-2.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
      </>
    ),
    users: (
      <>
        <circle cx="9" cy="9" r="3" stroke="currentColor" strokeWidth="1.6" />
        <path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        <circle cx="17" cy="8" r="2.5" stroke="currentColor" strokeWidth="1.6" />
        <path d="M21 19c0-2.6-2-4.5-4.5-4.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
      </>
    ),
    sparkle: <path d="M12 3l1.8 5.4L19 10l-5.2 1.6L12 17l-1.8-5.4L5 10l5.2-1.6L12 3z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />,
    clock: (
      <>
        <circle cx="12" cy="12" r="8" stroke="currentColor" strokeWidth="1.6" />
        <path d="M12 8v4l2.5 2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
      </>
    ),
    lock: (
      <>
        <rect x="5" y="11" width="14" height="9" rx="2" stroke="currentColor" strokeWidth="1.6" />
        <path d="M8 11V8a4 4 0 0 1 8 0v3" stroke="currentColor" strokeWidth="1.6" />
      </>
    ),
    retake: (
      <>
        <path d="M4 12a8 8 0 0 1 14-5.3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        <path d="M18 3v4h-4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M20 12a8 8 0 0 1-14 5.3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        <path d="M6 21v-4h4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      </>
    ),
    flip: (
      <>
        <path d="M12 4v16" stroke="currentColor" strokeWidth="1.6" strokeDasharray="2 3" />
        <path d="M4 8l-2 2 2 2M4 10h6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M20 16l2-2-2-2M20 14h-6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      </>
    ),
    capture: (
      <>
        <circle cx="12" cy="12" r="8" stroke="currentColor" strokeWidth="1.6" />
        <circle cx="12" cy="12" r="4" fill="currentColor" />
      </>
    ),
  };
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      {paths[name]}
    </svg>
  );
}
