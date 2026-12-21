import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";

export default function AuthHeaderStatus() {
  const { t } = useTranslation();
  const { user, loading, logout } = useAuth();
  const navigate = useNavigate();

  // Nothing to show yet while the initial /auth/me check is in flight --
  // showing "Log in" for a split second on an already-authenticated
  // return visit would just flash and disappear.
  if (loading) return null;

  if (!user) {
    return (
      <div className="app-auth-status">
        <Link to="/login" className="app-auth-link app-auth-link--outline">
          {t("auth.login")}
        </Link>
        <Link to="/register" className="app-auth-link app-auth-link--primary">
          {t("auth.register")}
        </Link>
      </div>
    );
  }

  async function handleLogout() {
    try {
      await logout();
      navigate("/search");
    } catch {
      // logout() only rethrows when the server request itself failed
      // (e.g. a network blip) -- local state stays "logged in" (see
      // AuthContext.jsx), so staying on the current page here is
      // correct: navigating to /search would otherwise show a user as
      // logged in who just clicked "Log out" and got no feedback at all.
    }
  }

  return (
    <div className="app-auth-status">
      {user.role === "admin" && (
        <>
          <Link to="/admin/users" className="app-auth-link">
            {t("admin.navLabel")}
          </Link>
          <Link to="/admin/search-log" className="app-auth-link">
            {t("admin.searchLog.navLabel")}
          </Link>
          <Link to="/admin/audit-log" className="app-auth-link">
            {t("admin.auditLog.navLabel")}
          </Link>
          <Link to="/admin/dashboard" className="app-auth-link">
            {t("admin.dashboard.navLabel")}
          </Link>
          <Link to="/admin/catalog-scans" className="app-auth-link">
            {t("admin.catalogScan.navLabel")}
          </Link>
        </>
      )}
      <Link to="/profile" className="app-auth-link">
        {user.email}
      </Link>
      <button type="button" className="app-auth-link" onClick={handleLogout}>
        {t("auth.logout")}
      </button>
    </div>
  );
}
