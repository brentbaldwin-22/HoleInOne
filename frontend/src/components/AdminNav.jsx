/**
 * THE OPERATOR CONSOLE'S NAV, IN ONE PLACE.
 *
 * It was copy-pasted into nineteen pages and the copies drifted. The
 * Dashboard carried twelve links; every other page carried nine. So
 * Claims, Reviews and Swing Audit existed, worked, and were reachable
 * from exactly one page in the console -- which is how a prize claim
 * could sit unanswered behind a page nobody could find their way to.
 *
 * One list, one component, rendered identically everywhere. The active
 * item is DERIVED FROM THE URL rather than hand-marked per page: a page
 * that marks its own link is a page that can be added without being
 * added to anyone else, and that is precisely what drifted.
 *
 * `children` render between Player ID and Sign out, for the one page
 * that needs to show where it sits inside a flow.
 */
import { Link, useLocation } from "react-router-dom";
import PlayerIdLink from "./PlayerIdLink.jsx";
import { ADMIN_PW_STORAGE } from "../adminAuth.js";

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

export default function AdminNav({ children }) {
  const { pathname } = useLocation();
  return (
    <div className="nav">
      {ITEMS.map(([to, label]) => (
        <Link key={to} to={to} className={pathname === to ? "active" : undefined}>
          {label}
        </Link>
      ))}
      <PlayerIdLink />
      {children}
      <button
        className="ghost"
        onClick={() => {
          localStorage.removeItem(ADMIN_PW_STORAGE);
          window.location.reload();
        }}
        style={{ marginLeft: "auto" }}
      >
        Sign out
      </button>
    </div>
  );
}
