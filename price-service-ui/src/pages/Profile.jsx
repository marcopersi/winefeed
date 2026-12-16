import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";
import { formatDate } from "../components/PriceChart.jsx";
import { updatePassword } from "../lib/api.js";

export default function Profile() {
  const { t, i18n } = useTranslation();
  const { user, loading, logout, clearSession } = useAuth();
  const navigate = useNavigate();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [status, setStatus] = useState(null); // { kind: "success" | "error", message }
  const [submitting, setSubmitting] = useState(false);

  // Not yet resolved whether there's a session at all -- render nothing
  // rather than bounce to /login first and flash back once fetchMe()
  // resolves.
  if (loading) return null;
  if (!user) return <Navigate to="/login" replace />;

  async function handleSubmit(e) {
    e.preventDefault();
    setStatus(null);
    setSubmitting(true);
    let navigatedAway = false;
    try {
      await updatePassword(currentPassword, newPassword);
      setStatus({ kind: "success", message: t("auth.passwordChanged") });
      setCurrentPassword("");
      setNewPassword("");
    } catch (err) {
      // 400 = authenticated, account not locked, but that wasn't the
      // current password. 401 = get_current_user's own session check
      // (expired/revoked) ran first, before update_me's password check
      // even executed. 403 = get_current_user's OTHER check -- the
      // account was locked after this session cookie was issued (e.g. an
      // admin action mid-session). Both 401 and 403 mean this session
      // can't do anything else here either way, so both get the same
      // forced-logout treatment instead of "wrong password" (api/auth.py's
      // update_me / get_current_user).
      if (err.response?.status === 400) {
        setStatus({
          kind: "error",
          message: t("auth.errors.wrongCurrentPassword"),
        });
      } else if (err.response?.status === 401 || err.response?.status === 403) {
        navigatedAway = true;
        // Best-effort: logout()'s own POST can itself fail (e.g. the
        // same network issue that just surfaced as this 401/403) -- the
        // navigation away from a known-unusable session must happen
        // regardless, so this doesn't re-throw into the outer catch.
        // clearSession() forces the local `user` state to clear even
        // then, since this response already proves the session can't be
        // used server-side independently of whether this logout POST
        // itself succeeds -- otherwise AuthHeaderStatus etc. would keep
        // rendering the stale user as logged in after the redirect.
        try {
          await logout();
        } catch {
          clearSession();
        }
        navigate("/login", { replace: true });
      } else if (err.response?.status === 422) {
        // Backend validation on the NEW password (api/schemas.py: 8-72
        // bytes, NUL byte) -- without this branch a password just over
        // 72 bytes fell into the generic "try again" message, which a
        // retry can never fix (removing the old maxLength={72} stopped
        // truncating it, but left this gap). Profile's form has no email
        // field, so this needs its own password-only wording instead of
        // Register.jsx's combined "email and password" message.
        setStatus({
          kind: "error",
          message: t("auth.errors.invalidPassword"),
        });
      } else {
        setStatus({ kind: "error", message: t("auth.errors.generic") });
      }
    } finally {
      if (!navigatedAway) setSubmitting(false);
    }
  }

  return (
    <div className="auth-form">
      <h2 className="auth-title">{t("auth.profile")}</h2>
      <p className="profile-email">{user.email}</p>
      <p className="profile-meta">
        {t(`auth.role.${user.role}`)} ·{" "}
        {t("auth.memberSince", {
          date: formatDate(user.created_at, i18n.language),
        })}
      </p>

      <form onSubmit={handleSubmit}>
        <label className="auth-field">
          <span>{t("auth.currentPassword")}</span>
          <input
            type="password"
            className="search-input"
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
            required
          />
        </label>
        <label className="auth-field">
          <span>{t("auth.newPassword")}</span>
          <input
            type="password"
            className="search-input"
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            minLength={8}
            // No maxLength -- see Register.jsx's identical note on why
            // that would silently truncate instead of surfacing the
            // backend's 422.
            required
          />
        </label>
        {status && (
          <p
            className={status.kind === "error" ? "auth-error" : "auth-success"}
          >
            {status.message}
          </p>
        )}
        <button type="submit" className="auth-submit" disabled={submitting}>
          {t("auth.saveButton")}
        </button>
      </form>
    </div>
  );
}
