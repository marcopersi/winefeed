import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { fetchTos } from "../lib/api.js";

// Rendered as-is (plain preformatted markdown, not parsed to HTML) -- the
// document is German-only (the actual legal text's working language; see
// docs/tos-anti-scraping-clause.md's own header), so there's nothing to
// localize here beyond the page chrome around it.
export default function TermsOfService() {
  const { t } = useTranslation();
  const [state, setState] = useState(
    /** @type {{ status: string, content?: string }} */ ({
      status: "loading",
    }),
  );

  useEffect(() => {
    let cancelled = false;
    fetchTos()
      .then((resp) => {
        if (!cancelled) setState({ status: "ok", ...resp.data });
      })
      .catch(() => {
        if (!cancelled) setState({ status: "error" });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="auth-form tos-page">
      <h2 className="auth-title">{t("auth.tosPageTitle")}</h2>
      {state.status === "loading" && <p>{t("auth.tosLoading")}</p>}
      {state.status === "error" && (
        <p className="auth-error">{t("auth.errors.generic")}</p>
      )}
      {state.status === "ok" && (
        <pre className="tos-content">{state.content}</pre>
      )}
      <p className="auth-switch">
        <Link to="/register">{t("auth.register")}</Link>
      </p>
    </div>
  );
}
