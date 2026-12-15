import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";

export default function Register() {
  const { t } = useTranslation();
  const { register } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [tosAccepted, setTosAccepted] = useState(false);
  const [error, setError] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await register(email, password, tosAccepted);
      navigate("/profile");
    } catch (err) {
      // 409 = email already registered (api/auth.py's register()); any
      // other failure (422 validation, network, ...) gets the generic
      // message rather than echoing a raw backend error string.
      setError(
        err.response?.status === 409
          ? t("auth.errors.emailTaken")
          : t("auth.errors.generic"),
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form className="auth-form" onSubmit={handleSubmit}>
      <h2 className="auth-title">{t("auth.register")}</h2>
      <label className="auth-field">
        <span>{t("auth.email")}</span>
        <input
          type="email"
          className="search-input"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          required
        />
      </label>
      <label className="auth-field">
        <span>{t("auth.password")}</span>
        <input
          type="password"
          className="search-input"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          minLength={8}
          // UX hint only, not the real boundary -- bcrypt's 72-byte limit
          // is bytes, not characters (api/schemas.py's MAX_PASSWORD_BYTES
          // enforces that), so a password with multi-byte characters can
          // still land at 422 even under this. Still catches the common
          // ASCII case before a round trip.
          maxLength={72}
          required
        />
      </label>
      <label className="auth-checkbox-field">
        <input
          type="checkbox"
          checked={tosAccepted}
          onChange={(e) => setTosAccepted(e.target.checked)}
          required
        />
        <span>
          {t("auth.tosAcceptPrefix")}{" "}
          <Link to="/tos" target="_blank" rel="noopener noreferrer">
            {t("auth.tosAcceptLinkText")}
          </Link>
        </span>
      </label>
      {error && <p className="auth-error">{error}</p>}
      <button type="submit" className="auth-submit" disabled={submitting}>
        {t("auth.registerButton")}
      </button>
      <p className="auth-switch">
        {t("auth.haveAccountAlready")}{" "}
        <Link to="/login">{t("auth.login")}</Link>
      </p>
    </form>
  );
}
