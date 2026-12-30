import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import useAuth from "../hooks/useAuth.js";
import { asset } from "../design.js";

/**
 * The transparent TeeVision header that sits over a photograph: the
 * wordmark, the three public sections, the account links and the
 * "Find your course" button, collapsing to a menu on a phone. One
 * component, so the home page and every inner page have the same one.
 * On the home page the sections scroll within it; elsewhere they go to it.
 */
export default function TvHeader({ home = false }) {
  const { user, logout } = useAuth();
  const [menu, setMenu] = useState(false);
  const accountName = user ? (user.name || user.email.split("@")[0]) : null;
  const sec = (id) => (home ? `#${id}` : `/#${id}`);
  const A = ({ id, children }) => (home
    ? <a href={sec(id)} onClick={() => setMenu(false)}>{children}</a>
    : <Link to={sec(id)} onClick={() => setMenu(false)}>{children}</Link>);

  useEffect(() => {
    if (!menu) return undefined;
    const onKey = (e) => { if (e.key === "Escape") setMenu(false); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [menu]);

  return (
    <header className="tv-header">
      <Link to="/" className="tv-wordmark" aria-label="TeeVision home">
        <img src={asset("tv/teevision-wordmark-ivory.png")} alt=""
             width="1200" height="376" />
      </Link>

      <nav className="tv-nav" aria-label="Primary">
        <A id="experience">The experience</A>
        <Link to="/courses">Courses</Link>
        <A id="ace">The $10k ace</A>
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
        <A id="experience">The experience</A>
        <Link to="/courses" onClick={() => setMenu(false)}>Courses</Link>
        <A id="ace">The $10k ace</A>
        <Link to="/courses" onClick={() => setMenu(false)}>Find your course</Link>
        <span className="tv-mobile-sep" aria-hidden="true" />
        {user ? (
          <>
            <Link to="/me" onClick={() => setMenu(false)}>
              My rounds &amp; clips{accountName ? ` · ${accountName}` : ""}
            </Link>
            <button type="button" className="tv-linkbtn"
                    onClick={() => { setMenu(false); logout(); }}>
              Sign out
            </button>
          </>
        ) : (
          <>
            <Link to="/login" onClick={() => setMenu(false)}>Log in</Link>
            <Link to="/signup" onClick={() => setMenu(false)}>Create an account</Link>
          </>
        )}
      </div>
    </header>
  );
}
