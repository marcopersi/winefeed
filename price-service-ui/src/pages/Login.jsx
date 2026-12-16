import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";

export default function Login() {
  const { t } = useTranslation();
  const { login } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await login(email, password);
      navigate("/profile");
    } catch (err) {
      if (err.response?.status === 403) {
        // A locked account: distinct from "wrong email or password" --
        // the password may well have been correct, and the generic
        // message would send the user into a pointless retry loop.
        setError(t("auth.errors.accountLocked"));
      } else if (err.response?.status === 401) {
        // Same generic message for "unknown email" and "wrong password" --
        // matches the backend's own non-enumerating 401 (see api/auth.py).
        setError(t("auth.errors.invalidCredentials"));
      } else {
        // A network error, timeout, or 503 (e.g. auth_db.with_conn's own
        // error path) has no `response.status` of 401/403 at all -- telling
        // the user their password is wrong here would be actively false
        // and send them into a pointless retry loop with a correct
        // password, instead of a transient-error message.
        setError(t("auth.errors.generic"));
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form className="auth-form" onSubmit={handleSubmit}>
      <h2 className="auth-title">{t("auth.login")}</h2>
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
          required
        />
      </label>
      {error && <p className="auth-error">{error}</p>}
      <button type="submit" className="auth-submit" disabled={submitting}>
        {t("auth.loginButton")}
      </button>
      <p className="auth-switch">
        {t("auth.noAccountYet")}{" "}
        <Link to="/register">{t("auth.register")}</Link>
      </p>
    </form>
  );
}
