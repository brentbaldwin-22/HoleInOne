/**
 * THE TEEVISION "FOREST & GOLD" REDESIGN SWITCH.
 *
 * One place decides whether a visitor sees the new look, so rolling it
 * back is a one-line change:
 *
 *     TEEVISION_DEFAULT = false
 *
 * A visitor can also pick for themselves, which is how staging is
 * reviewed side by side:
 *
 *     /?design=teevision   the new look (remembered in this browser)
 *     /?design=classic     the previous look (remembered in this browser)
 *
 * It is purely visual. Nothing here touches routes, the API, auth,
 * payment or any backend behaviour.
 *
 * STAFF PAGES NEVER GET IT. /admin and /operator keep the look they
 * have, so the console is not restyled by a marketing redesign.
 */
import { useLocation } from "react-router-dom";

export const TEEVISION_DEFAULT = true;

const KEY = "teevision.design";

function isStaffPath(pathname) {
  return pathname.startsWith("/admin") || pathname.startsWith("/operator");
}

/** The visitor's choice, falling back to the default. Never throws. */
export function teevisionChoice() {
  try {
    const q = new URLSearchParams(window.location.search).get("design");
    if (q === "teevision" || q === "classic") {
      localStorage.setItem(KEY, q);
    }
    const saved = localStorage.getItem(KEY);
    if (saved === "teevision") return true;
    if (saved === "classic") return false;
  } catch {
    /* blocked storage: the default stands */
  }
  return TEEVISION_DEFAULT;
}

/** Is the new look in force on this path? */
export function teevisionOn(pathname) {
  return teevisionChoice() && !isStaffPath(pathname || "/");
}

/** Stamp <html data-design=…> so the stylesheet can follow. */
export function applyDesign(pathname) {
  document.documentElement.setAttribute(
    "data-design",
    teevisionOn(pathname) ? "teevision" : "classic",
  );
}

/** React hook form of teevisionOn for the current route. */
export default function useTeevision() {
  const { pathname } = useLocation();
  return teevisionOn(pathname);
}

/** A file under public/, correct whatever base path the build uses. */
export function asset(path) {
  return `${import.meta.env.BASE_URL}${path.replace(/^\//, "")}`;
}
