import "@testing-library/jest-dom/vitest";
import { beforeEach } from "vitest";
import i18n from "./i18n/index.js";

// Pins the test locale to "en" regardless of the CI runner's own
// navigator/locale state or a prior test's language.changeLanguage() call
// (i18next persists to localStorage, which jsdom keeps across tests in
// the same file) -- otherwise assertions like getByText(/wine price
// search/i) would flake depending on run order/environment.
beforeEach(() => {
  i18n.changeLanguage("en");
});
