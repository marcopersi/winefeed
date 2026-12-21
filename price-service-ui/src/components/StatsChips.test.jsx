import { render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { afterEach, describe, expect, it, vi } from "vitest";
import StatsChips from "./StatsChips.jsx";

vi.mock("axios");

afterEach(() => {
  vi.resetAllMocks();
});

describe("StatsChips", () => {
  it("renders the formatted counts and the year range once /v1/stats resolves", async () => {
    axios.get.mockResolvedValue({
      data: {
        wine_count: 317502,
        price_record_count: 5491466,
        earliest_price_date: "2003-01-15",
        latest_price_date: "2026-12-20",
      },
    });

    render(<StatsChips />);

    expect(await screen.findByText("317,502")).toBeInTheDocument();
    expect(screen.getByText("5,491,466")).toBeInTheDocument();
    expect(screen.getByText("2003–2026")).toBeInTheDocument();
  });

  it("renders nothing if the endpoint fails (e.g. not deployed yet)", async () => {
    axios.get.mockRejectedValue({ response: { status: 404 } });

    const { container } = render(<StatsChips />);

    await waitFor(() => expect(axios.get).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
