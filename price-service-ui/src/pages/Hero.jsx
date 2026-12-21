import { TrendingUp } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import StatsChips from "../components/StatsChips.jsx";

export default function Hero() {
  const { t } = useTranslation();

  return (
    <div className="hero">
      <h1 className="hero-claim">{t("hero.claim")}</h1>
      <p className="hero-subline">{t("hero.subline")}</p>
      <Link to="/search" className="hero-cta">
        {t("hero.cta")}
      </Link>
      <StatsChips />
      {/* TODO(analytics): once per-wine performance/volatility is computed
          (separate data feature, tracked elsewhere), replace this
          placeholder with the actual "best historical performance" card
          the product brief calls for. Deliberately left as a visible,
          labeled gap rather than omitted outright, so the layout doesn't
          need to be reworked when that data lands. */}
      <div className="hero-placeholder">
        <span className="hero-placeholder-badge">{t("hero.comingSoon")}</span>
        <TrendingUp size={20} aria-hidden="true" />
        <p>{t("hero.performancePlaceholder")}</p>
      </div>
    </div>
  );
}
