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
  const { i18n } = useTranslation();
  return (
    <>
      <p className="chart-tooltip-date">
        {formatDate(point.lot_date, i18n.language)}
      </p>
      <p className="chart-tooltip-value">
        <span className="chart-tooltip-swatch" aria-hidden="true" />
        {point.price.toLocaleString(i18n.language, {
          maximumFractionDigits: 0,
        })}{" "}
        {point.currency}
      </p>
      <p className="chart-tooltip-provider">
        {[point.provider, point.location].filter(Boolean).join(" · ")}
      </p>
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

export default function PriceChart({ prices }) {
  const { t, i18n } = useTranslation();
  const hasData = prices.length > 0;
  const visible = useRevealOnData(hasData);

  if (!hasData) {
    return <p className="empty-note">{t("chart.priceEmpty")}</p>;
  }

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
