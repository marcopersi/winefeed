import { TrendingUp } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import StatsChips from "../components/StatsChips.jsx";

export default function Hero() {
  const { t } = useTranslation();

  return (
    <div className="hero">
      <div className="hero-banner">
        <div className="hero-banner-inner">
          <h1 className="hero-claim">{t("hero.claim")}</h1>
          <p className="hero-subline">{t("hero.subline")}</p>
          <Link to="/search" className="hero-cta">
            {t("hero.cta")}
          </Link>
          {/* Fixed-height slot: StatsChips renders null until /v1/stats
              resolves (or forever, if it fails) -- without a reserved
              height the banner would visibly resize once the chips pop
              in. */}
          <div className="stats-chips-slot">
            <StatsChips />
          </div>
        </div>
      </div>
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
      {/* Backlog Ticket 5 "SEO/LLM-Optimierung": real, substantive
          content beyond the search box itself -- a crawler/AI answer
          engine that renders this page (one that doesn't is served
          index.html's own <noscript> block instead, see its comment)
          gets something to actually cite. */}
      <section className="hero-about">
        <h2>{t("hero.about.title")}</h2>
        <p>{t("hero.about.p1")}</p>
        <p>{t("hero.about.p2")}</p>
        <p>{t("hero.about.p3")}</p>
      </section>
    </div>
  );
}
