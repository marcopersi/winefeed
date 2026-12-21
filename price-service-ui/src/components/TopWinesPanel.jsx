import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { fetchTopWines } from "../lib/api.js";

export default function TopWinesPanel({ onSelectWine }) {
  const { t } = useTranslation();
  const [wines, setWines] = useState(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const resp = await fetchTopWines(10);
        if (!cancelled) {
          setWines(resp.data.results);
        }
      } catch (err) {
        console.error("top wines error:", err);
        if (!cancelled) {
          setError(true);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  if (error) {
    return <p className="empty-note">{t("top.error")}</p>;
  }
  if (wines === null) {
    return null;
  }
  if (wines.length === 0) {
    return <p className="empty-note">{t("top.empty")}</p>;
  }

  const maxCount = wines[0].lot_count;

  return (
    <div>
      <p className="wine-detail-sub" style={{ marginBottom: 16 }}>
        {t("top.intro")}
      </p>
      <ul className="leaderboard">
        {wines.map((w, i) => (
          <li
            key={w.wine_id}
            className="leaderboard-row"
            style={
              /** @type {import("react").CSSProperties} */ ({
                "--row-delay": `${i * 30}ms`,
              })
            }
            tabIndex={0}
            onClick={() => onSelectWine(w)}
            onKeyDown={(e) => e.key === "Enter" && onSelectWine(w)}
          >
            <span className="leaderboard-rank">{i + 1}</span>
            <span className="leaderboard-main">
              <div className="leaderboard-name">
                {w.canonical_name}
                {w.producer && (
                  <span className="search-result-meta">— {w.producer}</span>
                )}
              </div>
              <div className="leaderboard-meta">{w.region || " "}</div>
              <div className="leaderboard-bar-track">
                <div
                  className="leaderboard-bar-fill"
                  style={{ width: `${(w.lot_count / maxCount) * 100}%` }}
                />
              </div>
            </span>
            <span className="leaderboard-count">
              {w.lot_count}
              <span className="leaderboard-count-label">
                {t("common.lotsWord", { count: w.lot_count })}
              </span>
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
