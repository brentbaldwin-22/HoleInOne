import { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";

/** Open/closed state for the phone dropdown; closes whenever the route changes. */
export function useSidebarMenu() {
  const [open, setOpen] = useState(false);
  const { pathname, search } = useLocation();
  useEffect(() => { setOpen(false); }, [pathname, search]);
  return [open, setOpen];
}

/** The menu button shown in the header bar on phones (hidden on wide screens by CSS). */
export default function SidebarToggle({ open, setOpen }) {
  return (
    <button type="button" className="tv-sidebar-toggle" aria-expanded={open}
            aria-label={open ? "Close menu" : "Open menu"} onClick={() => setOpen(!open)}>
      <svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true" fill="none"
           stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        {open ? <path d="M6 6l12 12M18 6L6 18" /> : <path d="M4 7h16M4 12h16M4 17h16" />}
      </svg>
      <span>Menu</span>
    </button>
  );
}
