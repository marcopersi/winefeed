import { describe, expect, it as test } from "vitest";
import de from "./locales/de.json";
import en from "./locales/en.json";
import fr from "./locales/fr.json";
import it from "./locales/it.json";

// Flattens nested keys ("forecast.horizon.12m.label") so a missing
// translation in any of the 4 locales fails CI loudly instead of
// silently falling back to the fallbackLng ("en").
function flattenKeys(obj, prefix = "") {
  return Object.entries(obj).flatMap(([key, value]) => {
    const path = prefix ? `${prefix}.${key}` : key;
    return typeof value === "object" && value !== null
      ? flattenKeys(value, path)
      : [path];
  });
}

describe("locale key parity", () => {
  const locales = { en, de, it, fr };
  const keysByLocale = Object.fromEntries(
    Object.entries(locales).map(([code, data]) => [
      code,
      flattenKeys(data).sort(),
    ]),
  );

  test("has the same translation keys in every locale", () => {
    const [first, ...rest] = Object.values(keysByLocale);
    for (const keys of rest) {
      expect(keys).toEqual(first);
    }
  });
});
