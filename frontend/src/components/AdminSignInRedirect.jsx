import { Navigate, useLocation } from "react-router-dom";

/** A signed-out visitor on any console page goes to the one sign-in
 *  screen, and comes back to the page they asked for afterwards. */
export default function AdminSignInRedirect() {
  const { pathname, search } = useLocation();
  return <Navigate to={`/admin?next=${encodeURIComponent(pathname + search)}`} replace />;
}
