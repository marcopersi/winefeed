import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Link,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { AuthProvider } from "./auth/AuthContext.jsx";
import AuthHeaderStatus from "./components/AuthHeaderStatus.jsx";
import BrandMark from "./components/BrandMark.jsx";
import LanguageSwitcher from "./components/LanguageSwitcher.jsx";
import SearchPanel from "./components/SearchPanel.jsx";
import Tabs from "./components/Tabs.jsx";
import TopWinesPanel from "./components/TopWinesPanel.jsx";
import AdminActivityBySubnet from "./pages/AdminActivityBySubnet.jsx";
import AdminAuditLog from "./pages/AdminAuditLog.jsx";
import AdminCatalogScan from "./pages/AdminCatalogScan.jsx";
import AdminCatalogScanDetail from "./pages/AdminCatalogScanDetail.jsx";
import AdminDashboard from "./pages/AdminDashboard.jsx";
import AdminHoneypotLog from "./pages/AdminHoneypotLog.jsx";
import AdminSearchLog from "./pages/AdminSearchLog.jsx";
import AdminTarpitLog from "./pages/AdminTarpitLog.jsx";
import AdminUsers from "./pages/AdminUsers.jsx";
import Hero from "./pages/Hero.jsx";
import Login from "./pages/Login.jsx";
import Profile from "./pages/Profile.jsx";
import Register from "./pages/Register.jsx";
import TermsOfService from "./pages/TermsOfService.jsx";

function App() {
  return (
    <AuthProvider>
      <AppShell />
    </AuthProvider>
  );
}

function AppShell() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const [selectedWine, setSelectedWine] = useState(null);

  // TABS lives inside the component (not a module-level constant) since
  // its labels need t(). Matches each tab's id to a route path 1:1, so
  // the tab bar and the router agree on what "active" means. Memoized on
  // `t` alone (react-i18next's `t` reference itself changes on language
  // change, verified empirically -- i18n.language would be a redundant
  // dep), not rebuilt on every render -- Tabs.jsx's indicator effect
  // depends on this array by reference, so a new array per render (e.g.
  // from setSelectedWine, unrelated to tabs/language) was re-triggering
  // its getBoundingClientRect()/setIndicator() work for no reason
  // (review finding).
  const TABS = useMemo(
    () => [
      { id: "search", label: t("tabs.search") },
      { id: "top", label: t("tabs.top") },
    ],
    [t],
  );
  const activeTab = location.pathname.startsWith("/top") ? "top" : "search";
  // /login, /register, /profile aren't a third tab -- they're account
  // management, not a wine-browsing view -- so the search/top tab bar
  // (which has no "active" state that would make sense there) is hidden
  // on those routes instead of misleadingly showing "Search" as active.
  const isAccountRoute =
    [
      "/login",
      "/register",
      "/profile",
      "/tos",
      "/admin/users",
      "/admin/search-log",
      "/admin/tarpit-log",
      "/admin/honeypot-log",
      "/admin/activity-by-subnet",
      "/admin/audit-log",
      "/admin/dashboard",
      "/admin/catalog-scans",
    ].includes(location.pathname) ||
    location.pathname.startsWith("/admin/catalog-scans/");
  // "/" is the marketing landing page (Hero), not a wine-browsing view
  // either -- same reasoning as isAccountRoute above, it gets no tab bar.
  // It also supplies its own, larger headline (Hero.jsx's h2), so the
  // generic app-title h1 would just be duplicate text above it.
  const isHeroRoute = location.pathname === "/";

  function openWineFromLeaderboard(wine) {
    setSelectedWine(wine);
    navigate("/search");
  }

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="app-brand">
          <Link
            to="/"
            className={
              isHeroRoute ? "app-eyebrow app-eyebrow--hero" : "app-eyebrow"
            }
          >
            <BrandMark size={isHeroRoute ? 26 : 22} />
            <span>FineWinePrice</span>
          </Link>
          {!isHeroRoute && <h1 className="app-title">{t("app.title")}</h1>}
        </div>
        <div className="app-header-controls">
          <LanguageSwitcher />
          <AuthHeaderStatus />
        </div>
      </header>

      {!isAccountRoute && !isHeroRoute && (
        <Tabs
          tabs={TABS}
          activeId={activeTab}
          onChange={(id) => navigate(`/${id}`)}
        />
      )}

      <Routes>
        <Route path="/" element={<Hero />} />
        <Route
          path="/search"
          element={
            <div
              role="tabpanel"
              id="tabpanel-search"
              aria-labelledby="tab-search"
              className="tab-panel"
            >
              <SearchPanel
                selectedWine={selectedWine}
                onSelectWine={setSelectedWine}
              />
            </div>
          }
        />
        <Route
          path="/top"
          element={
            <div
              role="tabpanel"
              id="tabpanel-top"
              aria-labelledby="tab-top"
              className="tab-panel"
            >
              <TopWinesPanel onSelectWine={openWineFromLeaderboard} />
            </div>
          }
        />
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        <Route path="/profile" element={<Profile />} />
        <Route path="/tos" element={<TermsOfService />} />
        <Route path="/admin/users" element={<AdminUsers />} />
        <Route path="/admin/search-log" element={<AdminSearchLog />} />
        <Route path="/admin/tarpit-log" element={<AdminTarpitLog />} />
        <Route path="/admin/honeypot-log" element={<AdminHoneypotLog />} />
        <Route
          path="/admin/activity-by-subnet"
          element={<AdminActivityBySubnet />}
        />
        <Route path="/admin/audit-log" element={<AdminAuditLog />} />
        <Route path="/admin/dashboard" element={<AdminDashboard />} />
        <Route path="/admin/catalog-scans" element={<AdminCatalogScan />} />
        <Route
          path="/admin/catalog-scans/:scanId"
          element={<AdminCatalogScanDetail />}
        />
        <Route path="*" element={<Navigate to="/search" replace />} />
      </Routes>
    </div>
  );
}

export default App;
