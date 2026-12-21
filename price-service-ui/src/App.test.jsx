import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "./i18n/index.js";
import App from "./App.jsx";

vi.mock("axios");

describe("App", () => {
  beforeEach(() => {
    // Every render mounts AuthProvider, which fires GET /v1/auth/me on
    // mount -- default every test to "logged out" so SearchPanel/
    // TopWinesPanel (which call axios.get too, via the same mocked
    // module) don't receive an un-awaited `undefined` from an
    // unconfigured auto-mock.
    axios.get.mockRejectedValue({ response: { status: 401 } });
  });

  afterEach(() => {
    vi.resetAllMocks();
  });

  it("renders title and search input", () => {
    render(
      <MemoryRouter initialEntries={["/search"]}>
        <App />
      </MemoryRouter>,
    );
    expect(screen.getByText(/wine price search/i)).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText(/search for a wine/i),
    ).toBeInTheDocument();
  });

  it("renders the marketing hero at / instead of the search tabs", () => {
    render(
      <MemoryRouter initialEntries={["/"]}>
        <App />
      </MemoryRouter>,
    );
    expect(
      screen.getByText(/historical fine wine auction prices/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(screen.queryByText(/^wine price search$/i)).not.toBeInTheDocument();
  });

  describe("language switching", () => {
    afterEach(() => {
      i18n.changeLanguage("en");
    });

    it("re-renders every translated string when the flag is clicked, with no reload", () => {
      render(
        <MemoryRouter initialEntries={["/search"]}>
          <App />
        </MemoryRouter>,
      );

      fireEvent.click(screen.getByRole("button", { name: /english/i }));
      fireEvent.click(screen.getByRole("option", { name: "Deutsch" }));

      expect(screen.getByText("Weinpreis-Suche")).toBeInTheDocument();
      expect(screen.getByPlaceholderText("Wein suchen…")).toBeInTheDocument();
      expect(screen.getByRole("tab", { name: "Suche" })).toBeInTheDocument();
      expect(
        screen.getByRole("tab", { name: "Meiste Preisdaten" }),
      ).toBeInTheDocument();
    });
  });

  describe("auth header", () => {
    it("shows a Log in link when logged out, which opens the login form", async () => {
      render(
        <MemoryRouter>
          <App />
        </MemoryRouter>,
      );

      const loginLink = await screen.findByRole("link", { name: /log in/i });
      fireEvent.click(loginLink);

      expect(
        await screen.findByRole("heading", { name: /log in/i }),
      ).toBeInTheDocument();
      // The search/top tab bar doesn't apply to an account page.
      expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    });

    it("shows the user's email and a Log out control once a session exists", async () => {
      axios.get.mockResolvedValue({
        data: {
          email: "a@b.com",
          role: "user",
          created_at: "2026-01-01T00:00:00Z",
        },
      });

      render(
        <MemoryRouter>
          <App />
        </MemoryRouter>,
      );

      expect(await screen.findByText("a@b.com")).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: /log out/i }),
      ).toBeInTheDocument();
    });
  });
});
