import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";
import { formatDate } from "../components/PriceChart.jsx";
import { updatePassword } from "../lib/api.js";

export default function Profile() {
  const { t, i18n } = useTranslation();
  const { user, loading, logout } = useAuth();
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
      // current password. 401 = get_current_user's own check (session
      // expired/revoked) ran first, before update_me's password check
      // even executed -- a materially different situation that must not
      // be told to the user as "wrong password" (api/auth.py's
      // update_me).
      if (err.response?.status === 400) {
        setStatus({
          kind: "error",
          message: t("auth.errors.wrongCurrentPassword"),
        });
      } else if (err.response?.status === 401) {
        navigatedAway = true;
        // Best-effort: logout()'s own POST can itself fail (e.g. the
        // same network issue that just surfaced as this 401) -- the
        // navigation away from a known-stale session must happen
        // regardless, so this doesn't re-throw into the outer catch.
        try {
          await logout();
        } catch {
          // already navigating away below
        }
        navigate("/login", { replace: true });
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
            // UX hint only -- see Register.jsx's identical note.
            maxLength={72}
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
