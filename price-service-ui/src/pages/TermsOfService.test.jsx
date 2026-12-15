import { render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import TermsOfService from "./TermsOfService.jsx";

vi.mock("axios");

afterEach(() => {
  vi.resetAllMocks();
});

describe("TermsOfService", () => {
  it("fetches and renders the ToS text (no credentials needed)", async () => {
    axios.get.mockResolvedValue({
      data: { version: "0.2", content: "Clause text here." },
    });

    render(
      <MemoryRouter>
        <TermsOfService />
      </MemoryRouter>,
    );

    await screen.findByText("Clause text here.");
    expect(axios.get).toHaveBeenCalledWith(
      "/v1/auth/tos",
      expect.not.objectContaining({ withCredentials: true }),
    );
  });

  it("shows a generic error if the fetch fails", async () => {
    axios.get.mockRejectedValue(new Error("network error"));

    render(
      <MemoryRouter>
        <TermsOfService />
      </MemoryRouter>,
    );

    await screen.findByText(/something went wrong/i);
  });
});
