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
    const cta = screen.getByRole("link", { name: /let.s go/i });
    expect(cta).toHaveAttribute("href", "/search");
  });

  it("renders the About section with real descriptive content (Backlog Ticket 5)", () => {
    axios.get.mockRejectedValue({ response: { status: 404 } });

    render(
      <MemoryRouter>
        <Hero />
      </MemoryRouter>,
    );

    expect(
      screen.getByRole("heading", { name: /what finewineprice does/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/median price and a low-high range/i),
    ).toBeInTheDocument();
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
