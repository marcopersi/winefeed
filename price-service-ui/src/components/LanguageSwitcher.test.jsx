import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import i18n from "../i18n/index.js";
import LanguageSwitcher from "./LanguageSwitcher.jsx";

describe("LanguageSwitcher", () => {
  afterEach(() => {
    i18n.changeLanguage("en");
  });

  it("changes the active language and <html lang> together on click", async () => {
    render(<LanguageSwitcher />);

    fireEvent.click(
      screen.getByRole("button", { name: /auf deutsch wechseln/i }),
    );

    expect(i18n.language).toBe("de");
    await screen.findByRole("button", {
      name: /auf deutsch wechseln/i,
      pressed: true,
    });
    expect(document.documentElement.lang).toBe("de");
  });
});
