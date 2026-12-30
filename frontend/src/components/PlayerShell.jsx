/**
 * THE GOLFER'S CONSOLE FRAME: the same sidebar + photograph title band as
 * the operator console, with the golfer's own sections, a Play Now button
 * that cannot be missed, and Profile / Sign out at the foot of the sidebar.
 * Mounting it turns the sidebar layout on (<html data-shell="admin">).
 */
import { useEffect } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import useAuth from "../hooks/useAuth.js";
import { asset } from "../design.js";
import SidebarToggle, { useSidebarMenu } from "./SidebarToggle.jsx";

const P = { fill: "none", stroke: "currentColor", strokeWidth: 1.6,
            strokeLinecap: "round", strokeLinejoin: "round" };
const ICONS = {
  dashboard: <path d="M3 11l9-7 9 7M5 10v10h5v-6h4v6h5V10" />,
  clips: <><rect x="3" y="5" width="18" height="14" rx="1" /><path d="M10 9l5 3-5 3z" /></>,
  courses: <path d="M7 21V3M7 4h11l-3 4 3 4H7" />,
  stats: <path d="M4 20V10M10 20V4M16 20v-8M22 20H2" />,
  buddies: <><circle cx="9" cy="8" r="3.5" /><circle cx="17" cy="9" r="2.5" /><path d="M2 20c.5-4.5 13.5-4.5 14 0M16 14c3-.5 5.5 1 6 4" /></>,
  swing: <path d="M3 12h4l3-8 4 16 3-8h4" />,
  profile: <><circle cx="12" cy="8" r="4" /><path d="M4 21c1-5 15-5 16 0" /></>,
  out: <path d="M10 4H5v16h5M14 8l5 4-5 4M19 12H9" />,
};
const ico = (k) => (
  <svg className="sb-ico" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" {...P}>
    {ICONS[k]}
  </svg>
);

export const PLAYER_ITEMS = [
  ["/me", "Dashboard", "dashboard"],
  ["/me/clips", "Video Clips", "clips"],
  ["/me/courses", "Courses", "courses"],
  ["/me/stats", "Statistics", "stats"],
  ["/me/buddies", "Golf Buddies", "buddies"],
  ["/me/swing", "Swing Analysis", "swing"],
];

export default function PlayerShell({ title, sub, image = "marsh", playTo = "/me/courses", children }) {
  const { user, loading, logout } = useAuth();
  const { pathname } = useLocation();
  const nav = useNavigate();
  const [menuOpen, setMenuOpen] = useSidebarMenu();

  useEffect(() => {
    document.documentElement.setAttribute("data-shell", "admin");
    return () => document.documentElement.removeAttribute("data-shell");
  }, []);
  useEffect(() => {
    if (!loading && !user) {
      nav(`/login?next=${encodeURIComponent(pathname)}`, { replace: true });
    }
  }, [loading, user, pathname, nav]);

  const signOut = () => { logout(); nav("/", { replace: true }); };
  const first = user ? (user.name || user.email.split("@")[0]) : "";

  return (
    <div className="wrap wide">
      <aside className={`tv-sidebar${menuOpen ? " open" : ""}`} aria-label="Player console">
        <Link to="/" className="tv-sidebar-logo" aria-label="TeeVision home">
          <img src={asset("tv/teevision-wordmark-ivory.png")} alt="TeeVision"
               width="1200" height="376" />
          <span>Player Console</span>
        </Link>
        <SidebarToggle open={menuOpen} setOpen={setMenuOpen} />
        <nav className="tv-sidebar-nav">
          {PLAYER_ITEMS.map(([to, label, k]) => (
            <Link key={to} to={to} className={pathname === to || (to !== "/me" && pathname.startsWith(to + "/")) ? "active" : undefined}>
              {ico(k)}{label}
            </Link>
          ))}
        </nav>
        <div className="tv-sidebar-foot">
          <Link to="/me/profile" className={pathname === "/me/profile" ? "active" : undefined}>
            {ico("profile")}Profile{first ? <small>{first}</small> : null}
          </Link>
          <button type="button" className="tv-sidebar-out" onClick={signOut}>
            {ico("out")}Sign out
          </button>
        </div>
      </aside>

      <div className="tv tv-page">
        <div className="tv-adminhero"
             style={{ "--band": `url(${asset(`tv/photo-${image}.webp`)})`,
                      "--band-sm": `url(${asset(`tv/photo-${image}-960.webp`)})` }}>
          <h1>{title}</h1>
          {sub && <p className="tv-adminhero-sub">{sub}</p>}
          <Link to={playTo} className="tv-playnow">
            <span aria-hidden="true">▶</span> Play now
          </Link>
        </div>
      </div>

      {children}
    </div>
  );
}
