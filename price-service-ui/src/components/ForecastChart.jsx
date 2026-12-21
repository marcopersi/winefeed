import { useTranslation } from "react-i18next";
import {
  CartesianGrid,
  ComposedChart,
  ErrorBar,
  Line,
  ResponsiveContainer,
  Scatter,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  HistoryTooltipBody,
  formatDate,
  useRevealOnData,
} from "./PriceChart.jsx";

function fmtPrice(value, locale) {
  return value == null
    ? "–"
    : value.toLocaleString(locale, { maximumFractionDigits: 0 });
}

function ForecastTooltip({ active = false, payload = [] } = {}) {
  const { t, i18n } = useTranslation();
  if (!active || !payload || !payload.length) {
    return null;
  }
  const point = payload[0].payload;
  if (point.isForecast) {
    return (
      <div className="chart-tooltip">
        <p className="chart-tooltip-date">
          {t(`forecast.horizon.${point.horizonKey}.tooltip`)}
        </p>
        <p className="chart-tooltip-value">
          <span
            className="chart-tooltip-swatch forecast-swatch"
            aria-hidden="true"
          />
          {fmtPrice(point.median, i18n.language)}{" "}
          {t("forecast.tooltipPriceSuffix")}
        </p>
        <p className="chart-tooltip-provider">
          50%: {fmtPrice(point.q25, i18n.language)}–
          {fmtPrice(point.q75, i18n.language)} · 80%:{" "}
          {fmtPrice(point.q10, i18n.language)}–
          {fmtPrice(point.q90, i18n.language)} · 95%:{" "}
          {fmtPrice(point.q025, i18n.language)}–
          {fmtPrice(point.q975, i18n.language)}
        </p>
      </div>
    );
  }
  return (
    <div className="chart-tooltip">
      <HistoryTooltipBody point={point} />
    </div>
  );
}

// A fan chart extends the SAME metric (this wine's price) into one or
// more estimates -- the lighter step of --series-1, never a new hue,
// with each point's own tick label (never color alone) to carry the
// "this one is uncertain" distinction. One card, one price-history
// line, however many horizons have real coverage for this wine's
// density class -- plotting each horizon as a SECOND chart (its own
// copy of the same history line) would repeat that line once per
// horizon for no reason (review finding, 2026-11-23: with "next" and
// "12m" both wired up, a dense wine showed the identical history line
// three times across PriceChart + two ForecastCharts).
//
// `horizons` is `[{ key, tick, forecast }]`, in display order;
// `forecast` is the backend's per-horizon answer (or ``null``/
// ``undefined`` while loading). Horizons whose `forecast.flags ===
// "INSUFFICIENT_DATA"` (or whose `forecast` is missing) are not
// plotted -- 3.6's own "that is the result, not an error" -- but are
// still named in a note below the chart, never silently dropped.
export default function ForecastChart({ prices, horizons, error, errorKind }) {
  const { t, i18n } = useTranslation();
  // "UNAVAILABLE" (api/routes.py's forecast()) means the `price_forecasts`
  // table itself doesn't exist on this deployment's DB yet -- a
  // deployment-state fact true of every horizon at once, not a per-wine
  // data question, so it gets its own message instead of being folded
  // into "not enough data for THIS wine" (misleading) or the generic
  // request-failed error (misleading the other way: retrying won't help).
  const unavailable = horizons.every(
    (h) => h.forecast?.flags === "UNAVAILABLE",
  );
  const available = horizons.filter(
    (h) =>
      h.forecast &&
      h.forecast.flags !== "INSUFFICIENT_DATA" &&
      h.forecast.flags !== "UNAVAILABLE",
  );
  const missing = horizons.filter(
    (h) => !available.includes(h) && h.forecast?.flags !== "UNAVAILABLE",
  );
  const hasAny = !error && !unavailable && available.length > 0;
  // Hook must run on every render (rules of hooks) -- the empty-state
  // early returns below happen after it, not before.
  const visible = useRevealOnData(hasAny);

  if (error) {
    // Told apart so the message says WHY, not just "couldn't load" --
    // "network" (axios never got a response: timeout/offline/CORS,
    // retrying may help) vs. "server" (the backend answered with an
    // error status, retrying won't help by itself). Falls back to the
    // old generic string when the caller doesn't know which (e.g. a
    // caller that only ever sets `error`, not `errorKind`).
    const key =
      errorKind === "network"
        ? "forecast.errorNetwork"
        : errorKind === "server"
          ? "forecast.errorServer"
          : "forecast.error";
    return <p className="empty-note">{t(key)}</p>;
  }
  if (unavailable) {
    return <p className="empty-note">{t("forecast.unavailable")}</p>;
  }
  if (!hasAny) {
    return <p className="empty-note">{t("forecast.empty")}</p>;
  }

  const history = prices.map((p) => ({ ...p, isForecast: false }));
  const forecastPoints = available.map((h) => ({
    lot_date: h.tick,
    isForecast: true,
    horizonKey: h.key,
    median: h.forecast.median,
    q025: h.forecast.q025,
    q10: h.forecast.q10,
    q25: h.forecast.q25,
    q75: h.forecast.q75,
    q90: h.forecast.q90,
    q975: h.forecast.q975,
    // forecastMedian/forecastRange are the Scatter+ErrorBar's own plot
    // fields, derived from median/q10/q90 above (the same values the
    // tooltip shows) -- if the plotted band ever changes to a
    // different interval (e.g. 95% instead of 80%), update both this
    // line and the tooltip's 80% row together, not just one.
    forecastMedian: h.forecast.median,
    forecastRange: [
      h.forecast.median - h.forecast.q10,
      h.forecast.q90 - h.forecast.median,
    ],
  }));
  const data = [...history, ...forecastPoints];
  const extrapolated = available.filter(
    (h) => h.forecast.flags === "EXTRAPOLATION",
  );

  return (
    <div className={`chart-card forecast-chart${visible ? " is-visible" : ""}`}>
      {extrapolated.map((h) => (
        <p className="forecast-flag-note" key={h.key}>
          {t(`forecast.horizon.${h.key}.extrapolationNote`)}
        </p>
      ))}
      <ResponsiveContainer width="100%" height={380}>
        <ComposedChart
          data={data}
          margin={{ top: 8, right: 24, bottom: 0, left: 0 }}
        >
          <CartesianGrid vertical={false} stroke="var(--gridline)" />
          <XAxis
            dataKey="lot_date"
            tickFormatter={(value) => formatDate(value, i18n.language)}
            tick={{ fill: "var(--text-muted)", fontSize: 12 }}
            axisLine={{ stroke: "var(--baseline)" }}
            tickLine={false}
          />
          <YAxis
            tick={{ fill: "var(--text-muted)", fontSize: 12 }}
            axisLine={false}
            tickLine={false}
            width={56}
          />
          <Tooltip
            content={<ForecastTooltip />}
            cursor={{ stroke: "var(--baseline)", strokeWidth: 1 }}
          />
          <Line
            type="monotone"
            dataKey="price"
            stroke="var(--series-1)"
            strokeWidth={2}
            dot={{
              r: 4,
              fill: "var(--series-1)",
              stroke: "var(--surface-1)",
              strokeWidth: 2,
            }}
            connectNulls={false}
            isAnimationActive={false}
          />
          <Scatter
            dataKey="forecastMedian"
            fill="var(--series-1-step-250)"
            shape="diamond"
            isAnimationActive={false}
          >
            <ErrorBar
              dataKey="forecastRange"
              width={8}
              strokeWidth={2}
              stroke="var(--series-1-step-250)"
            />
          </Scatter>
        </ComposedChart>
      </ResponsiveContainer>
      {/* At most one horizon can be missing here: with only 2 horizons
          total, `available.length > 0` (checked by `hasAny` above) already
          rules out both being missing -- so each gets its own full,
          grammatically correct sentence instead of being joined into one
          (German/Italian/French don't inflect cleanly from a label list). */}
      {missing.map((h) => (
        <p className="empty-note forecast-missing-note" key={h.key}>
          {t(`forecast.horizon.${h.key}.missingNote`)}
        </p>
      ))}
      <p className="forecast-disclaimer">{t("forecast.disclaimer")}</p>
    </div>
  );
}
