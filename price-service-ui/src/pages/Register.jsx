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
      if (err.accountCreatedButLoginFailed) {
        // AuthContext's register() marks this: the account was actually
        // created, only the immediate auto-login failed. Retrying this
        // form would just get a confusing 409 "already exists" -- point
        // at the login page instead.
        setError(t("auth.errors.registeredButLoginFailed"));
      } else if (err.response?.status === 409) {
        // email already registered (api/auth.py's register()).
        setError(t("auth.errors.emailTaken"));
      } else if (err.response?.status === 422) {
        // Backend validation (api/schemas.py: email format, password 8-72
        // bytes, NUL byte, ToS not accepted) -- without this branch a
        // password just over 72 bytes fell into the generic "try again"
        // message, which a retry can never fix (removing the old
        // maxLength={72} stopped truncating it, but left this gap).
        setError(t("auth.errors.invalidInput"));
      } else {
        // Any other failure (network, timeout, 5xx, ...) gets the
        // generic message rather than echoing a raw backend error string.
        setError(t("auth.errors.generic"));
      }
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
          // No maxLength here on purpose: it would silently truncate a
          // typed/pasted password at the browser level (no warning), so
          // the account gets created from a different password than the
          // user believes they set -- the next login then fails against
          // the full, untruncated string with no recovery flow. The
          // backend's 422 (api/schemas.py's MAX_PASSWORD_BYTES) is the
          // real boundary; over-length now surfaces the specific
          // invalidInput message above instead of truncating.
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
