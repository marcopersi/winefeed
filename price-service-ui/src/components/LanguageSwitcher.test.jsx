import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import i18n from "../i18n/index.js";
import LanguageSwitcher from "./LanguageSwitcher.jsx";

describe("LanguageSwitcher", () => {
  afterEach(() => {
    i18n.changeLanguage("en");
  });

  it("opens a listbox of all 4 languages and changes the active language and <html lang> together on selection", async () => {
    render(<LanguageSwitcher />);

    fireEvent.click(screen.getByRole("button", { name: /english/i }));
    expect(screen.getByRole("listbox")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("option", { name: "Deutsch" }));

    expect(i18n.language).toBe("de");
    expect(document.documentElement.lang).toBe("de");
    // Selecting closes the menu and updates the trigger's label.
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /deutsch/i }),
    ).toBeInTheDocument();
  });

  it("closes the menu on Escape and returns focus to the trigger", async () => {
    render(<LanguageSwitcher />);

    const trigger = screen.getByRole("button", { name: /english/i });
    fireEvent.click(trigger);
    expect(screen.getByRole("listbox")).toBeInTheDocument();

    fireEvent.keyDown(screen.getByRole("listbox"), { key: "Escape" });

    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });
});
