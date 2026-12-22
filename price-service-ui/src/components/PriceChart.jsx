import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

// "2020-06-15" -> "14. Dez. 2026"-style, in the given locale (follows the
// active UI language, per the user's own decision for this phase) via
// Intl.DateTimeFormat; unparseable input (e.g. a forecast tick label like
// "+12 months", not a date at all) is shown as-is rather than guessed at.
export function formatDate(isoDate, locale = "en") {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(isoDate || "");
  if (!m) {
    return isoDate;
  }
  const date = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
  return new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(date);
}

// Shared with ForecastChart.jsx, whose fan chart plots the same kind of
// historical point alongside its own forecast marker -- keeps the one
// real auction point's tooltip looking identical in both charts instead
// of two markups that can quietly drift apart.
export function HistoryTooltipBody({ point }) {
  const { t, i18n } = useTranslation();
  // Stufe 4.3: an aggregated point (anonymous/registered tier, see
  // lib/api.js's normalizePricePoints) carries period_label/low/high/
  // n_obs instead of an exact lot_date/provider/location -- shown as
  // "median (range), period, n lots" instead of silently rendering the
  // bucket's median as if it were one real sale.
  const isAggregated = point.period_label != null;
  return (
    <>
      <p className="chart-tooltip-date">
        {isAggregated
          ? point.period_label
          : formatDate(point.lot_date, i18n.language)}
      </p>
      <p className="chart-tooltip-value">
        <span className="chart-tooltip-swatch" aria-hidden="true" />
        {point.price.toLocaleString(i18n.language, {
          maximumFractionDigits: 0,
        })}{" "}
        {point.currency}
      </p>
      {isAggregated ? (
        <p className="chart-tooltip-provider">
          {t("chart.aggregatedRange", {
            low: point.low.toLocaleString(i18n.language, {
              maximumFractionDigits: 0,
            }),
            high: point.high.toLocaleString(i18n.language, {
              maximumFractionDigits: 0,
            }),
            currency: point.currency,
            // Composed via common.lots (own plural rules), not a bare
            // {{n}} -- "1 Lose" would be grammatically wrong (see its
            // existing _one/_other usage in SearchPanel.jsx).
            lots: t("common.lots", { count: point.n_obs }),
          })}
        </p>
      ) : (
        <p className="chart-tooltip-provider">
          {[point.provider, point.location].filter(Boolean).join(" · ")}
        </p>
      )}
    </>
  );
}

function ChartTooltip({ active = false, payload = [] } = {}) {
  if (!active || !payload || !payload.length) {
    return null;
  }
  return (
    <div className="chart-tooltip">
      <HistoryTooltipBody point={payload[0].payload} />
    </div>
  );
}

// Fades/slides the chart in once its data has actually arrived, instead of
// popping into place the instant the fetch resolves.
export function useRevealOnData(hasData) {
  const [visible, setVisible] = useState(false);
  const frame = useRef(null);

  useEffect(() => {
    if (!hasData) {
      setVisible(false);
      return undefined;
    }
    setVisible(false);
    frame.current = requestAnimationFrame(() => {
      frame.current = requestAnimationFrame(() => setVisible(true));
    });
    return () => cancelAnimationFrame(frame.current);
  }, [hasData]);

  return visible;
}

// Cycled by index when more than one vintage is overlaid on the same
// chart (the vintage chips above the chart allow an additive, multi-
// select pick) -- index 0 always maps to --series-1, so the common
// single-vintage case keeps its original color unchanged. Exported so
// SearchPanel.jsx can color a chip to match the line it toggles.
const SERIES_COLOR_VARS = [
  "var(--series-1)",
  "var(--series-2)",
  "var(--series-3)",
  "var(--series-4)",
];
export function vintageSeriesColor(index) {
  return SERIES_COLOR_VARS[index % SERIES_COLOR_VARS.length];
}

// One shared x-axis ("lot_date") across every selected vintage's own,
// never-mixed line (api/routes.py's /prices docstring: a vintage is a
// genuinely different product, mixing two into one series was a past
// bug) -- one row per actual lot (never collapsed onto one row per
// date: auction data regularly has more than one lot of the same
// vintage on the same sale date, and a first version of this function
// that keyed rows by date alone silently dropped every but the last of
// those). Each row carries only its own vintage's key, `undefined` for
// every other selected vintage, so Recharts' `connectNulls` skips the
// gap instead of drawing a line through zero.
export function mergeSeriesByDate(series) {
  const rows = [];
  for (const { vintage, prices } of series) {
    for (const p of prices) {
      rows.push({
        lot_date: p.lot_date,
        [`price_${vintage}`]: p.price,
        [`point_${vintage}`]: p,
      });
    }
  }
  return rows.sort((a, b) =>
    a.lot_date < b.lot_date ? -1 : a.lot_date > b.lot_date ? 1 : 0,
  );
}

function MultiVintageTooltip({ active = false, payload = [], vintages }) {
  const { i18n } = useTranslation();
  if (!active || !payload || !payload.length) {
    return null;
  }
  // A row can carry a point for more than one of the selected vintages
  // (they can share a sale date) -- list every vintage that actually has
  // one here, not just whichever line Recharts put first in `payload`.
  const row = payload[0].payload;
  // Stufe 4.3: every vintage's point at this merged row shares the same
  // bucket (period_start is the merge key itself, see
  // mergeSeriesByDate), so any one of them has the right period_label.
  const periodLabel = vintages
    .map((v) => row[`point_${v}`]?.period_label)
    .find(Boolean);
  return (
    <div className="chart-tooltip">
      <p className="chart-tooltip-date">
        {periodLabel ?? formatDate(row.lot_date, i18n.language)}
      </p>
      {vintages.map((vintage, i) => {
        const point = row[`point_${vintage}`];
        if (!point) {
          return null;
        }
        return (
          <p className="chart-tooltip-value" key={vintage}>
            <span
              className="chart-tooltip-swatch"
              style={{ background: vintageSeriesColor(i) }}
              aria-hidden="true"
            />
            {vintage}:{" "}
            {point.price.toLocaleString(i18n.language, {
              maximumFractionDigits: 0,
            })}{" "}
            {point.currency}
          </p>
        );
      })}
    </div>
  );
}

// `series`: [{ vintage, prices }], in display order (SearchPanel.jsx
// sorts ascending by vintage) -- 0 or 1 entries render exactly as the
// original single-line chart always did (same markup/classes), so that
// still-overwhelmingly-common case is unchanged in look; 2+ overlay one
// line per vintage, each its own color + a legend, never merged into
// one undifferentiated series.
export default function PriceChart({ series }) {
  const { t, i18n } = useTranslation();
  const hasData = series.some((s) => s.prices.length > 0);
  const visible = useRevealOnData(hasData);

  if (!hasData) {
    return <p className="empty-note">{t("chart.priceEmpty")}</p>;
  }

  if (series.length <= 1) {
    const prices = series[0]?.prices ?? [];
    return (
      <div className={`chart-card${visible ? " is-visible" : ""}`}>
        <ResponsiveContainer width="100%" height={380}>
          <LineChart
            data={prices}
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
              content={<ChartTooltip />}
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
              activeDot={{
                r: 5,
                fill: "var(--series-1)",
                stroke: "var(--surface-1)",
                strokeWidth: 2,
              }}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    );
  }

  const vintages = series.map((s) => s.vintage);
  const data = mergeSeriesByDate(series);

  return (
    <div className={`chart-card${visible ? " is-visible" : ""}`}>
      <div className="price-chart-legend">
        {vintages.map((vintage, i) => (
          <span className="price-chart-legend-item" key={vintage}>
            <span
              className="price-chart-legend-swatch"
              style={
                /** @type {import("react").CSSProperties} */ ({
                  "--chip-color": vintageSeriesColor(i),
                })
              }
              aria-hidden="true"
            />
            {vintage}
          </span>
        ))}
      </div>
      <ResponsiveContainer width="100%" height={380}>
        <LineChart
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
            content={<MultiVintageTooltip vintages={vintages} />}
            cursor={{ stroke: "var(--baseline)", strokeWidth: 1 }}
          />
          {vintages.map((vintage, i) => (
            <Line
              key={vintage}
              type="monotone"
              dataKey={`price_${vintage}`}
              name={String(vintage)}
              stroke={vintageSeriesColor(i)}
              strokeWidth={2}
              dot={{
                r: 4,
                fill: vintageSeriesColor(i),
                stroke: "var(--surface-1)",
                strokeWidth: 2,
              }}
              activeDot={{
                r: 5,
                fill: vintageSeriesColor(i),
                stroke: "var(--surface-1)",
                strokeWidth: 2,
              }}
              connectNulls
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
