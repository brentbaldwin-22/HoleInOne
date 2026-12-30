/**
 * The course operator portal's sidebar: the console's look, with the one
 * place a course manager can go. Mounting it turns the sidebar layout on
 * (<html data-shell="admin">), as AdminNav does for staff.
 */
import { useEffect } from "react";
import { Link } from "react-router-dom";
import { asset } from "../design.js";
import SidebarToggle, { useSidebarMenu } from "./SidebarToggle.jsx";

const P = { fill: "none", stroke: "currentColor", strokeWidth: 1.6,
            strokeLinecap: "round", strokeLinejoin: "round" };

export default function OperatorNav({ courseName, onSignOut }) {
  const [menuOpen, setMenuOpen] = useSidebarMenu();
  useEffect(() => {
    document.documentElement.setAttribute("data-shell", "admin");
    return () => document.documentElement.removeAttribute("data-shell");
  }, []);
  return (
    <aside className={`tv-sidebar${menuOpen ? " open" : ""}`} aria-label="Course operator portal">
      <Link to="/" className="tv-sidebar-logo" aria-label="TeeVision home">
        <img src={asset("tv/teevision-wordmark-ivory.png")} alt="TeeVision"
             width="1200" height="376" />
        <span>Operator Portal</span>
      </Link>
      <SidebarToggle open={menuOpen} setOpen={setMenuOpen} />
      <nav className="tv-sidebar-nav">
        <Link to="/operator" className="active">
          <svg className="sb-ico" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" {...P}>
            <path d="M3 11l9-7 9 7M5 10v10h5v-6h4v6h5V10" />
          </svg>
          Dashboard
        </Link>
      </nav>
      <div className="tv-sidebar-foot">
        {courseName && (
          <div className="tv-sidebar-who">
            <svg className="sb-ico" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" {...P}>
              <path d="M7 21V3M7 4h11l-3 4 3 4H7" />
            </svg>
            <span>Course</span>
            <small>{courseName}</small>
          </div>
        )}
        <button type="button" className="tv-sidebar-out" onClick={onSignOut}>
          <svg className="sb-ico" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" {...P}>
            <path d="M10 4H5v16h5M14 8l5 4-5 4M19 12H9" />
          </svg>
          Sign out
        </button>
      </div>
    </aside>
  );
}
