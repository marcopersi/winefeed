import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PriceChart, { formatDate } from "./PriceChart.jsx";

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

describe("PriceChart", () => {
  it("shows an empty note when there is no price history", () => {
    render(<PriceChart prices={[]} />);
    expect(
      screen.getByText(/no price history found for this wine yet/i),
    ).toBeInTheDocument();
  });
});
