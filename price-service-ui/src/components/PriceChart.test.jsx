import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PriceChart, {
  formatDate,
  mergeSeriesByDate,
  vintageSeriesColor,
} from "./PriceChart.jsx";

describe("formatDate", () => {
  it("formats an ISO date in the given locale (defaults to en)", () => {
    expect(formatDate("2020-06-15")).toBe("Jun 15, 2020");
  });

  it("follows the active UI language (user decision: charts localize)", () => {
    expect(formatDate("2026-12-14", "de")).toBe("14. Dez. 2026");
    expect(formatDate("2026-12-14", "it")).toBe("14 dic 2026");
    expect(formatDate("2026-12-14", "fr")).toBe("14 déc. 2026");
  });

  it("returns unparseable input unchanged instead of guessing", () => {
    expect(formatDate("not-a-date")).toBe("not-a-date");
  });

  it("passes through empty input", () => {
    expect(formatDate("")).toBe("");
  });
});

describe("vintageSeriesColor", () => {
  it("cycles through the series color variables by index", () => {
    expect(vintageSeriesColor(0)).toBe("var(--series-1)");
    expect(vintageSeriesColor(1)).toBe("var(--series-2)");
    expect(vintageSeriesColor(2)).toBe("var(--series-3)");
    expect(vintageSeriesColor(3)).toBe("var(--series-4)");
    expect(vintageSeriesColor(4)).toBe("var(--series-1)");
  });
});

describe("mergeSeriesByDate", () => {
  it("keeps every lot, not just the last one per date (no silent data loss)", () => {
    // A first version keyed rows by date alone, so a second lot of the
    // same vintage on the same sale date silently overwrote the first
    // -- real, routine auction data (more than one lot per sale date is
    // common), not an edge case.
    const rows = mergeSeriesByDate([
      {
        vintage: 2018,
        prices: [
          { lot_date: "2018-05-01", price: 80, currency: "EUR" },
          { lot_date: "2018-05-01", price: 95, currency: "EUR" },
        ],
      },
      {
        vintage: 2020,
        prices: [{ lot_date: "2020-01-01", price: 100, currency: "EUR" }],
      },
    ]);
    expect(rows).toHaveLength(3);
    const prices2018 = rows
      .filter((r) => r.price_2018 !== undefined)
      .map((r) => r.price_2018);
    expect(prices2018.sort()).toEqual([80, 95]);
  });

  it("sorts rows chronologically across vintages", () => {
    const rows = mergeSeriesByDate([
      { vintage: 2020, prices: [{ lot_date: "2020-06-01", price: 100 }] },
      { vintage: 2018, prices: [{ lot_date: "2018-01-01", price: 80 }] },
    ]);
    expect(rows.map((r) => r.lot_date)).toEqual(["2018-01-01", "2020-06-01"]);
  });
});

describe("PriceChart", () => {
  it("shows an empty note when there is no price history", () => {
    render(<PriceChart series={[]} />);
    expect(
      screen.getByText(/no price history found for this wine yet/i),
    ).toBeInTheDocument();
  });

  it("shows an empty note when every selected vintage has no prices", () => {
    render(
      <PriceChart
        series={[
          { vintage: 2018, prices: [] },
          { vintage: 2020, prices: [] },
        ]}
      />,
    );
    expect(
      screen.getByText(/no price history found for this wine yet/i),
    ).toBeInTheDocument();
  });

  it("renders a single line, no legend, for one vintage (unchanged common case)", () => {
    const { container } = render(
      <PriceChart
        series={[
          {
            vintage: 2020,
            prices: [{ lot_date: "2020-01-01", price: 100, currency: "EUR" }],
          },
        ]}
      />,
    );
    expect(container.querySelector(".price-chart-legend")).toBeNull();
    expect(container.querySelector(".chart-card")).toBeTruthy();
  });

  it("overlays one line per vintage with a legend when more than one is selected", () => {
    const { container } = render(
      <PriceChart
        series={[
          {
            vintage: 2018,
            prices: [{ lot_date: "2018-05-01", price: 80, currency: "EUR" }],
          },
          {
            vintage: 2020,
            prices: [{ lot_date: "2020-01-01", price: 100, currency: "EUR" }],
          },
        ]}
      />,
    );
    const legend = container.querySelector(".price-chart-legend");
    expect(legend).toBeTruthy();
    expect(legend.textContent).toContain("2018");
    expect(legend.textContent).toContain("2020");
  });
});
