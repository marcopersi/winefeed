import {
  Bug,
  ChevronDown,
  FileSearch,
  LayoutDashboard,
  ListChecks,
  LogOut,
  Network,
  ScanLine,
  ShieldCheck,
  Timer,
  User,
  Users,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";
import { useDropdown } from "../hooks/useDropdown.js";

export default function AuthHeaderStatus() {
  const { t } = useTranslation();
  const { user, loading, logout } = useAuth();
  const navigate = useNavigate();
  const {
    open: adminMenuOpen,
    close: closeAdminMenu,
    toggle: toggleAdminMenu,
    containerRef: adminMenuRef,
    triggerRef: adminMenuTriggerRef,
  } = useDropdown();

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
        <div className="app-admin-menu" ref={adminMenuRef}>
          <button
            ref={adminMenuTriggerRef}
            type="button"
            className="app-auth-link app-admin-trigger"
            aria-haspopup="menu"
            aria-expanded={adminMenuOpen}
            onClick={toggleAdminMenu}
          >
            <ShieldCheck size={15} aria-hidden="true" />
            {t("admin.menuLabel")}
            <ChevronDown size={14} aria-hidden="true" />
          </button>
          {adminMenuOpen && (
            <ul className="app-admin-dropdown" role="menu">
              <li role="presentation">
                <Link
                  to="/admin/users"
                  role="menuitem"
                  className="app-admin-dropdown-link"
                  onClick={closeAdminMenu}
                >
                  <Users size={15} aria-hidden="true" />
                  {t("admin.title")}
                </Link>
              </li>
              <li role="presentation">
                <Link
                  to="/admin/search-log"
                  role="menuitem"
                  className="app-admin-dropdown-link"
                  onClick={closeAdminMenu}
                >
                  <FileSearch size={15} aria-hidden="true" />
                  {t("admin.searchLog.navLabel")}
                </Link>
              </li>
              <li role="presentation">
                <Link
                  to="/admin/tarpit-log"
                  role="menuitem"
                  className="app-admin-dropdown-link"
                  onClick={closeAdminMenu}
                >
                  <Timer size={15} aria-hidden="true" />
                  {t("admin.tarpitLog.navLabel")}
                </Link>
              </li>
              <li role="presentation">
                <Link
                  to="/admin/honeypot-log"
                  role="menuitem"
                  className="app-admin-dropdown-link"
                  onClick={closeAdminMenu}
                >
                  <Bug size={15} aria-hidden="true" />
                  {t("admin.honeypotLog.navLabel")}
                </Link>
              </li>
              <li role="presentation">
                <Link
                  to="/admin/activity-by-subnet"
                  role="menuitem"
                  className="app-admin-dropdown-link"
                  onClick={closeAdminMenu}
                >
                  <Network size={15} aria-hidden="true" />
                  {t("admin.activityBySubnet.navLabel")}
                </Link>
              </li>
              <li role="presentation">
                <Link
                  to="/admin/audit-log"
                  role="menuitem"
                  className="app-admin-dropdown-link"
                  onClick={closeAdminMenu}
                >
                  <ListChecks size={15} aria-hidden="true" />
                  {t("admin.auditLog.navLabel")}
                </Link>
              </li>
              <li role="presentation">
                <Link
                  to="/admin/dashboard"
                  role="menuitem"
                  className="app-admin-dropdown-link"
                  onClick={closeAdminMenu}
                >
                  <LayoutDashboard size={15} aria-hidden="true" />
                  {t("admin.dashboard.navLabel")}
                </Link>
              </li>
              <li role="presentation">
                <Link
                  to="/admin/catalog-scans"
                  role="menuitem"
                  className="app-admin-dropdown-link"
                  onClick={closeAdminMenu}
                >
                  <ScanLine size={15} aria-hidden="true" />
                  {t("admin.catalogScan.navLabel")}
                </Link>
              </li>
            </ul>
          )}
        </div>
      )}
      <Link to="/profile" className="app-auth-link app-auth-link--profile">
        <User size={15} aria-hidden="true" />
        {user.email}
      </Link>
      <button
        type="button"
        className="app-auth-link"
        onClick={handleLogout}
        title={t("auth.logout")}
        aria-label={t("auth.logout")}
      >
        <LogOut size={15} aria-hidden="true" />
      </button>
    </div>
  );
}
