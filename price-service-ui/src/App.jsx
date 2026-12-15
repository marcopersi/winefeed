import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import LanguageSwitcher from "./components/LanguageSwitcher.jsx";
import SearchPanel from "./components/SearchPanel.jsx";
import Tabs from "./components/Tabs.jsx";
import TopWinesPanel from "./components/TopWinesPanel.jsx";

function App() {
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

  function openWineFromLeaderboard(wine) {
    setSelectedWine(wine);
    navigate("/search");
  }

  return (
    <div className="app-shell">
      <header className="app-header">
        <div>
          <p className="app-eyebrow">Winefeed</p>
          <h1 className="app-title">{t("app.title")}</h1>
        </div>
        <LanguageSwitcher />
      </header>

      <Tabs
        tabs={TABS}
        activeId={activeTab}
        onChange={(id) => navigate(`/${id}`)}
      />

      <Routes>
        <Route path="/" element={<Navigate to="/search" replace />} />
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
        <Route path="*" element={<Navigate to="/search" replace />} />
      </Routes>
    </div>
  );
}

export default App;
