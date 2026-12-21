import { ChevronDown } from "lucide-react";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { FLAGS_BY_LANGUAGE } from "./flags/Flags.jsx";
import { useDropdown } from "../hooks/useDropdown.js";

// Each button's label is hardcoded in the TARGET language regardless of
// the currently active UI language -- the standard pattern for language
// switchers (a French speaker looking for the German option should be
// able to find "Deutsch" even while the page is in French).
const LANGUAGES = [
  { code: "de", name: "Deutsch" },
  { code: "en", name: "English" },
  { code: "fr", name: "Français" },
  { code: "it", name: "Italiano" },
];

export default function LanguageSwitcher() {
  const { t, i18n } = useTranslation();
  const { open, close, toggle, containerRef, triggerRef } = useDropdown();
  const current =
    LANGUAGES.find((lang) => lang.code === i18n.resolvedLanguage) ??
    LANGUAGES[1];
  const CurrentFlag = FLAGS_BY_LANGUAGE[current.code];

  // Re-focuses the just-selected option's flag isn't needed -- selecting
  // closes the menu and returns focus to the trigger, which already
  // shows the new choice.
  useEffect(() => {
    if (!open) return;
    const firstOption = containerRef.current?.querySelector(
      '[role="option"][aria-selected="true"]',
    );
    firstOption?.focus();
  }, [open, containerRef]);

  function selectLanguage(code) {
    i18n.changeLanguage(code);
    close();
    triggerRef.current?.focus();
  }

  return (
    <div className="app-lang-switcher" ref={containerRef}>
      <button
        ref={triggerRef}
        type="button"
        className="app-lang-trigger"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={t("languageSwitcher.triggerLabel", {
          language: current.name,
        })}
        onClick={toggle}
      >
        <CurrentFlag />
        <span className="app-lang-code">{current.code.toUpperCase()}</span>
        <ChevronDown size={14} aria-hidden="true" />
      </button>
      {open && (
        <ul
          className="app-lang-menu"
          role="listbox"
          aria-label={t("languageSwitcher.groupLabel")}
        >
          {LANGUAGES.map((lang) => {
            const Flag = FLAGS_BY_LANGUAGE[lang.code];
            const selected = lang.code === current.code;
            return (
              <li key={lang.code} role="presentation">
                <button
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className="app-lang-option"
                  onClick={() => selectLanguage(lang.code)}
                >
                  <Flag />
                  <span>{lang.name}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
