import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";
import { verifyMfaLogin } from "../lib/api.js";

export default function Login() {
  const { t } = useTranslation();
  const { login, completeMfaLogin } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  // Phase 3b "MFA/TOTP": set once login() reports mfa_required -- while
  // this holds a value, the form below renders the second (code-entry)
  // step instead of the email/password step.
  const [pendingToken, setPendingToken] = useState(null);
  const [code, setCode] = useState("");

  async function handleSubmit(e) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const result = await login(email, password);
      if (result.mfa_required) {
        setPendingToken(result.pending_token);
      } else {
        navigate("/profile");
      }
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

  async function handleMfaSubmit(e) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const resp = await verifyMfaLogin(pendingToken, code);
      completeMfaLogin(resp.data);
      navigate("/profile");
    } catch (err) {
      if (err.response?.status === 401) {
        // One generic message for all THREE of these -- a wrong code, an
        // expired pending_token, and a used-up backup code all end up as
        // 401 from api/auth.py's verify_mfa_login, with nothing here
        // worth distinguishing for the user.
        setError(t("mfa.errors.invalidCode"));
      } else {
        // A network error/timeout/5xx has no `response.status` of 401 at
        // all -- telling the user their code was wrong here would be
        // actively false (same reasoning as handleSubmit's own generic
        // branch above).
        setError(t("auth.errors.generic"));
      }
    } finally {
      setSubmitting(false);
    }
  }

  function cancelMfaStep() {
    // Lets a user recover without a full page reload if the 5-minute
    // pending_token (MFA_PENDING_TTL_SECONDS, api/auth.py) expires while
    // they're still on this step, or they just want to re-enter their
    // password -- there was previously no way back from here at all.
    setPendingToken(null);
    setCode("");
    setError(null);
  }

  if (pendingToken) {
    return (
      <form className="auth-form" onSubmit={handleMfaSubmit}>
        <h2 className="auth-title">{t("mfa.loginTitle")}</h2>
        <label className="auth-field">
          <span>{t("mfa.codeOrBackupLabel")}</span>
          <input
            type="text"
            className="search-input"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            autoFocus
            required
          />
        </label>
        {error && <p className="auth-error">{error}</p>}
        <button type="submit" className="auth-submit" disabled={submitting}>
          {t("mfa.confirmButton")}
        </button>{" "}
        <button type="button" className="auth-submit" onClick={cancelMfaStep}>
          {t("mfa.cancelButton")}
        </button>
      </form>
    );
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
