import { Navigate } from "react-router-dom";

// Shared by every admin-only page (AdminUsers.jsx, AdminSearchLog.jsx,
// AdminAuditLog.jsx): identical three-way branch on auth state. `user`/
// `loading` still come from each page's own useAuth() call, not from
// here -- a page's useEffect (to kick off its initial load) depends on
// `user` too and must run before any early return, per the Rules of
// Hooks, so this only replaces the trailing redirect logic, not the
// hook call itself.
export function AdminGate({ user, loading, children }) {
  // Not yet resolved whether there's a session at all -- render nothing
  // rather than bounce to /login first and flash back once fetchMe()
  // resolves.
  if (loading) return null;
  if (!user) return <Navigate to="/login" replace />;
  // No dedicated "forbidden" page -- bounce a non-admin back to /search,
  // same as the server's own plain 403 with no UI counterpart
  // (api/auth.py's require_admin).
  if (user.role !== "admin") return <Navigate to="/search" replace />;
  return children;
}
