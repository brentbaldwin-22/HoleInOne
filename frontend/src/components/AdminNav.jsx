/**
 * THE OPERATOR CONSOLE'S NAV, IN ONE PLACE.
 *
 * One list, one component, rendered identically everywhere. The active
 * item is DERIVED FROM THE URL rather than hand-marked per page: a page
 * that marks its own link is a page that can be added without being
 * added to anyone else, and that is precisely what drifted before this
 * was extracted (Claims, Reviews and Swing Audit were reachable from one
 * page only).
 *
 * In the Forest & Gold design it is the left sidebar. Mounting it is
 * what turns the sidebar layout on (<html data-shell="admin">), so a
 * page that renders no nav -- the sign-in screen, or Production Flow
 * shown inside Player ID's viewer -- keeps the plain full-width layout.
 *
 * `children` render between Player ID and Sign out, for the one page
 * that needs to show where it sits inside a flow.
 */
import { useEffect } from "react";
import { Link, useLocation } from "react-router-dom";
import PlayerIdLink from "./PlayerIdLink.jsx";
import SidebarToggle, { useSidebarMenu } from "./SidebarToggle.jsx";
import { ADMIN_PW_STORAGE } from "../adminAuth.js";
import useTeevision, { asset } from "../design.js";

const ITEMS = [
  ["/admin", "Dashboard"],
  ["/admin/participants", "Players"],
  ["/admin/claims", "Claims"],
  ["/admin/reviews", "Reviews"],
  ["/admin/courses", "Courses"],
  ["/admin/upload-videos", "Upload"],
  ["/admin/production", "Production"],
  ["/admin/production-flow", "Production Flow"],
  ["/admin/produced-clips", "Produced Clips"],
  ["/admin/broadcast-clips", "Broadcast"],
  ["/admin/cameras", "Cameras"],
  ["/admin/swing-audit", "Swing Audit"],
];

const P = { fill: "none", stroke: "currentColor", strokeWidth: 1.6,
            strokeLinecap: "round", strokeLinejoin: "round" };
const ICONS = {
  "/admin": <path d="M3 11l9-7 9 7M5 10v10h5v-6h4v6h5V10" />,
  "/admin/participants": <><circle cx="12" cy="8" r="4" /><path d="M4 21c1-5 15-5 16 0" /></>,
  "/admin/claims": <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6zM9 12l2 2 4-4" />,
  "/admin/reviews": <path d="M4 5h16v11H9l-5 4z" />,
  "/admin/courses": <path d="M7 21V3M7 4h11l-3 4 3 4H7" />,
  "/admin/upload-videos": <path d="M12 16V4M7 9l5-5 5 5M4 20h16" />,
  "/admin/production": <path d="M12 3l9 5-9 5-9-5zM3 13l9 5 9-5M3 17l9 5 9-5" />,
  "/admin/production-flow": <path d="M7 4l13 8-13 8z" />,
  "/admin/produced-clips": <><rect x="3" y="5" width="18" height="14" rx="1" /><path d="M7 5v14M17 5v14M3 10h4M3 14h4M17 10h4M17 14h4" /></>,
  "/admin/broadcast-clips": <><circle cx="12" cy="12" r="2" /><path d="M7.5 7.5a6 6 0 000 9M16.5 7.5a6 6 0 010 9M4.5 4.5a10 10 0 000 15M19.5 4.5a10 10 0 010 15" /></>,
  "/admin/cameras": <><circle cx="10" cy="10" r="6" /><path d="M14.5 14.5L20 20M10 7v6M7 10h6" /></>,
  "/admin/swing-audit": <path d="M3 12h4l3-8 4 16 3-8h4" />,
  "/admin/identify": <><rect x="3" y="5" width="18" height="14" rx="2" /><circle cx="9" cy="11" r="2" /><path d="M6 16c.5-2 5.5-2 6 0M14 10h4M14 14h4" /></>,
};
const icon = (key) => (
  <svg className="sb-ico" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" {...P}>
    {ICONS[key]}
  </svg>
);

export default function AdminNav({ children }) {
  const { pathname } = useLocation();
  const [menuOpen, setMenuOpen] = useSidebarMenu();
  const tv = useTeevision();

  useEffect(() => {
    if (!tv) return undefined;
    document.documentElement.setAttribute("data-shell", "admin");
    return () => document.documentElement.removeAttribute("data-shell");
  }, [tv]);

  const signOut = () => {
    localStorage.removeItem(ADMIN_PW_STORAGE);
    // To the sign-in screen itself, not a reload of this page with its
    // header still on it.
    window.location.assign("/admin");
  };

  if (tv) {
    return (
      <aside className={`tv-sidebar${menuOpen ? " open" : ""}`} aria-label="Operator console">
        <Link to="/" className="tv-sidebar-logo" aria-label="TeeVision home">
          <img src={asset("tv/teevision-wordmark-ivory.png")} alt="TeeVision"
               width="1200" height="376" />
          <span>Operator Console</span>
        </Link>
        <SidebarToggle open={menuOpen} setOpen={setMenuOpen} />
        <nav className="tv-sidebar-nav">
          {ITEMS.map(([to, label]) => (
            <Link key={to} to={to}
                  className={pathname === to ? "active" : undefined}>
              {icon(to)}{label}
            </Link>
          ))}
          <PlayerIdLink icon={icon("/admin/identify")} active={pathname === "/admin/identify"} />
          {children}
        </nav>
        <button type="button" className="tv-sidebar-out" onClick={signOut}>
          <svg className="sb-ico" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" {...P}>
            <path d="M10 4H5v16h5M14 8l5 4-5 4M19 12H9" />
          </svg>
          Sign out
        </button>
      </aside>
    );
  }

  return (
    <div className="nav">
      {ITEMS.map(([to, label]) => (
        <Link key={to} to={to} className={pathname === to ? "active" : undefined}>
          {label}
        </Link>
      ))}
      <PlayerIdLink />
      {children}
      <button className="ghost" onClick={signOut} style={{ marginLeft: "auto" }}>
        Sign out
      </button>
    </div>
  );
}
