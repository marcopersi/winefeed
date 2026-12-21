import { CalendarRange, ScrollText, Wine } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { fetchStats } from "../lib/api.js";

// Pulls the year out of an ISO date string ("2003-01-15" -> "2003") by
// slicing, not `new Date(...).getFullYear()` -- the latter parses in the
// browser's local timezone, which can shift a date near midnight UTC
// into the previous/next year depending on where the visitor is.
function yearOf(isoDate) {
  return isoDate?.slice(0, 4) ?? null;
}

// The /v1/stats precompute step (data/build_stats.py) may not have run
// yet against a given deploy of the DB -- this is a marketing teaser,
// not a core feature, so it disappears quietly on any failure (missing
// endpoint, timeout, malformed data) rather than showing an error chip.
export default function StatsChips() {
  const { t, i18n } = useTranslation();
  const [stats, setStats] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetchStats()
      .then((res) => {
        if (!cancelled) setStats(res.data);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (failed || !stats) return null;

  const numberFormat = new Intl.NumberFormat(i18n.language);
  const fromYear = yearOf(stats.earliest_price_date);
  const toYear = yearOf(stats.latest_price_date);

  return (
    <ul className="stats-chips">
      <li className="stats-chip">
        <Wine className="stats-chip-icon" size={20} aria-hidden="true" />
        <span className="stats-chip-value">
          {numberFormat.format(stats.wine_count)}
        </span>
        <span className="stats-chip-label">{t("stats.wineCount")}</span>
      </li>
      <li className="stats-chip">
        <ScrollText className="stats-chip-icon" size={20} aria-hidden="true" />
        <span className="stats-chip-value">
          {numberFormat.format(stats.price_record_count)}
        </span>
        <span className="stats-chip-label">{t("stats.priceRecordCount")}</span>
      </li>
      {fromYear && toYear && (
        <li className="stats-chip">
          <CalendarRange
            className="stats-chip-icon"
            size={20}
            aria-hidden="true"
          />
          <span className="stats-chip-value">
            {fromYear}–{toYear}
          </span>
          <span className="stats-chip-label">{t("stats.period")}</span>
        </li>
      )}
    </ul>
  );
}
