import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import i18n from "./i18n/index.js";
import App from "./App.jsx";

describe("App", () => {
  it("renders title and search input", () => {
    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );
    expect(screen.getByText(/wine price search/i)).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText(/search for a wine/i),
    ).toBeInTheDocument();
  });

  describe("language switching", () => {
    afterEach(() => {
      i18n.changeLanguage("en");
    });

    it("re-renders every translated string when the flag is clicked, with no reload", () => {
      render(
        <MemoryRouter>
          <App />
        </MemoryRouter>,
      );

      fireEvent.click(
        screen.getByRole("button", { name: /auf deutsch wechseln/i }),
      );

      expect(screen.getByText("Weinpreis-Suche")).toBeInTheDocument();
      expect(screen.getByPlaceholderText("Wein suchen…")).toBeInTheDocument();
      expect(screen.getByRole("tab", { name: "Suche" })).toBeInTheDocument();
      expect(
        screen.getByRole("tab", { name: "Meiste Preisdaten" }),
      ).toBeInTheDocument();
    });
  });
});
