import { render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import Hero from "./Hero.jsx";

vi.mock("axios");

afterEach(() => {
  vi.resetAllMocks();
});

describe("Hero", () => {
  it("renders the marketing claim and a CTA linking to /search", () => {
    axios.get.mockRejectedValue({ response: { status: 404 } });

    render(
      <MemoryRouter>
        <Hero />
      </MemoryRouter>,
    );

    expect(
      screen.getByText(/historical fine wine auction prices/i),
    ).toBeInTheDocument();
    const cta = screen.getByRole("link", { name: /search wine prices/i });
    expect(cta).toHaveAttribute("href", "/search");
  });

  it("shows the stats chips once /v1/stats resolves", async () => {
    axios.get.mockResolvedValue({
      data: {
        wine_count: 317502,
        price_record_count: 5491466,
        earliest_price_date: "2003-01-15",
        latest_price_date: "2026-12-20",
      },
    });

    render(
      <MemoryRouter>
        <Hero />
      </MemoryRouter>,
    );

    expect(await screen.findByText("317,502")).toBeInTheDocument();
  });
});
