import { useTranslation } from "react-i18next";

// Emoji flags, not an icon package -- zero bundle cost, consistent with
// this project's existing "no UI component library" posture. Windows 10
// lacks native color flag emoji (renders as a placeholder box), so every
// button also carries a visible text fallback -- the switcher stays
// usable even where the emoji glyph itself doesn't render.
//
// Each button's aria-label is hardcoded in the TARGET language regardless
// of the currently active UI language -- the standard pattern for
// language switchers (a French speaker looking for the German button
// should be able to find "Auf Deutsch wechseln" even while the page is
// in French).
const LANGUAGES = [
  { code: "de", flag: "🇩🇪", text: "DE", ariaLabel: "Auf Deutsch wechseln" },
  { code: "it", flag: "🇮🇹", text: "IT", ariaLabel: "Passa all'italiano" },
  { code: "en", flag: "🇬🇧", text: "EN", ariaLabel: "Switch to English" },
  { code: "fr", flag: "🇫🇷", text: "FR", ariaLabel: "Passer au français" },
];

export default function LanguageSwitcher() {
  const { t, i18n } = useTranslation();

  return (
    <div
      className="app-lang-switcher"
      role="group"
      aria-label={t("languageSwitcher.groupLabel")}
    >
      {LANGUAGES.map((lang) => (
        <button
          key={lang.code}
          type="button"
          className="app-lang-button"
          aria-label={lang.ariaLabel}
          aria-pressed={i18n.resolvedLanguage === lang.code}
          title={lang.ariaLabel}
          onClick={() => i18n.changeLanguage(lang.code)}
        >
          <span aria-hidden="true">{lang.flag}</span>
          <span className="app-lang-text">{lang.text}</span>
        </button>
      ))}
    </div>
  );
}
