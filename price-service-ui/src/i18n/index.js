import i18n from "i18next";
import LanguageDetector from "i18next-browser-languagedetector";
import { initReactI18next } from "react-i18next";

import de from "./locales/de.json";
import en from "./locales/en.json";
import fr from "./locales/fr.json";
import it from "./locales/it.json";

i18n
  .use(LanguageDetector)
  .use(initReactI18next)
  .init({
    resources: {
      en: { translation: en },
      de: { translation: de },
      it: { translation: it },
      fr: { translation: fr },
    },
    fallbackLng: "en",
    supportedLngs: ["en", "de", "it", "fr"],
    detection: {
      // localStorage checked first so a user's explicit prior choice
      // (via LanguageSwitcher) wins over the browser's language on a
      // return visit.
      order: ["localStorage", "navigator"],
      caches: ["localStorage"],
      lookupLocalStorage: "winefeed_lang",
    },
    interpolation: {
      escapeValue: false, // React already escapes.
    },
  });

// Keeps <html lang="..."> in sync -- index.html's static lang="en" is only
// correct until the first language change/detection.
function syncHtmlLang() {
  document.documentElement.lang = i18n.language;
}
syncHtmlLang();
i18n.on("languageChanged", syncHtmlLang);

export default i18n;
