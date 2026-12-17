import { useEffect, useState } from "react";
import QRCode from "qrcode";
import { useTranslation } from "react-i18next";
import { useForceLogout } from "../auth/useForceLogout.js";
import {
  disableMfa,
  enrollMfaStart,
  enrollMfaVerify,
  regenerateBackupCodes,
} from "../lib/api.js";

// Phase 3b "MFA/TOTP": admin-only self-service MFA management, embedded
// in Profile.jsx. `mode` drives which of the small forms below is shown;
// `backupCodes` (once set) takes over the whole view until acknowledged,
// since those codes are shown exactly once and must not be lost behind
// a stray re-render.
export default function MfaSettings({ user, onMfaChanged }) {
  const { t } = useTranslation();
  const handleSessionDead = useForceLogout();
  const [mode, setMode] = useState("idle");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [secret, setSecret] = useState(null);
  const [otpauthUri, setOtpauthUri] = useState(null);
  const [qrDataUrl, setQrDataUrl] = useState(null);
  const [qrFailed, setQrFailed] = useState(false);
  const [backupCodes, setBackupCodes] = useState(null);
  const [status, setStatus] = useState(null);
  const [notice, setNotice] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!otpauthUri) {
      setQrDataUrl(null);
      setQrFailed(false);
      return;
    }
    let cancelled = false;
    QRCode.toDataURL(otpauthUri)
      .then((url) => {
        if (!cancelled) setQrDataUrl(url);
      })
      .catch(() => {
        // The secret text below still lets enrollment finish -- a failed
        // QR render (e.g. an environment without the canvas encoder this
        // library needs in the browser) must not be a dead end.
        if (!cancelled) setQrFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [otpauthUri]);

  function resetToIdle() {
    setMode("idle");
    setPassword("");
    setCode("");
    setSecret(null);
    setOtpauthUri(null);
    setStatus(null);
  }

  // Opens one of the small forms below -- always clears any leftover
  // notice from a previous action, so e.g. "disabled" doesn't linger on
  // screen once the admin starts re-enrolling.
  function openMode(nextMode) {
    setNotice(null);
    setMode(nextMode);
  }

  // 401/403 here means THIS admin's own session died mid-flow (expired,
  // revoked, or -- for enroll/disable/regenerate -- revoked by the very
  // enrollment this form just completed in another tab) -- same
  // "force logout" handling as AdminUsers.jsx, not a code/password error
  // message that a retry could never fix. Returns true if it handled the
  // error (caller should stop), false if the caller must still show its
  // own message.
  async function handleSessionDeadOrReturnFalse(err) {
    const status = err.response?.status;
    if (status === 401 || status === 403) {
      await handleSessionDead();
      return true;
    }
    return false;
  }

  // A wrong code is 422 and a lockout is 429 on every require_admin-gated
  // endpoint here (api/mfa.py) -- kept distinct from 401/403 (session
  // death, handled above) and from each other (a correct code during a
  // lockout must not read as "invalid"). The 409 meaning depends on which
  // form is open: enroll/start's 409 is "already enabled", disable's and
  // regenerate's 409 is "not enabled" (the account's MFA state changed
  // since this view loaded, e.g. disabled from another tab).
  function errorMessage(err, { notEnabledOn409 = false } = {}) {
    const status = err.response?.status;
    if (status === 400) return t("mfa.errors.wrongPassword");
    if (status === 422) return t("mfa.errors.invalidCode");
    if (status === 429) return t("mfa.errors.lockedOut");
    if (status === 409) {
      return notEnabledOn409
        ? t("mfa.errors.notEnabled")
        : t("mfa.errors.alreadyEnabled");
    }
    return t("auth.errors.generic");
  }

  async function handleEnrollStart(e) {
    e.preventDefault();
    setStatus(null);
    setSubmitting(true);
    try {
      const resp = await enrollMfaStart(password);
      setSecret(resp.data.secret);
      setOtpauthUri(resp.data.otpauth_uri);
      setPassword("");
      setMode("enroll-code");
    } catch (err) {
      if (!(await handleSessionDeadOrReturnFalse(err))) {
        setStatus({ kind: "error", message: errorMessage(err) });
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleEnrollVerify(e) {
    e.preventDefault();
    setStatus(null);
    setSubmitting(true);
    try {
      const resp = await enrollMfaVerify(code);
      resetToIdle();
      setBackupCodes(resp.data.backup_codes);
      await onMfaChanged();
    } catch (err) {
      if (!(await handleSessionDeadOrReturnFalse(err))) {
        setStatus({ kind: "error", message: errorMessage(err) });
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDisable(e) {
    e.preventDefault();
    setStatus(null);
    setSubmitting(true);
    try {
      await disableMfa(password, code);
      resetToIdle();
      // Disabling is the one action here with no other on-screen feedback
      // of its own (enroll/verify shows backup codes, regenerate shows new
      // ones) -- without this, the only sign anything happened is the
      // enable/disable button silently swapping back, easy to miss.
      setNotice(t("mfa.disabled"));
      await onMfaChanged();
    } catch (err) {
      if (!(await handleSessionDeadOrReturnFalse(err))) {
        setStatus({
          kind: "error",
          message: errorMessage(err, { notEnabledOn409: true }),
        });
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleRegenerate(e) {
    e.preventDefault();
    setStatus(null);
    setSubmitting(true);
    try {
      const resp = await regenerateBackupCodes(code);
      resetToIdle();
      setBackupCodes(resp.data.backup_codes);
    } catch (err) {
      if (!(await handleSessionDeadOrReturnFalse(err))) {
        setStatus({
          kind: "error",
          message: errorMessage(err, { notEnabledOn409: true }),
        });
      }
    } finally {
      setSubmitting(false);
    }
  }

  if (backupCodes) {
    return (
      <div className="mfa-settings">
        <h3 className="auth-title">{t("mfa.title")}</h3>
        <p>{t("mfa.backupCodesIntro")}</p>
        <ul className="mfa-backup-codes">
          {backupCodes.map((backupCode) => (
            <li key={backupCode}>{backupCode}</li>
          ))}
        </ul>
        <button
          type="button"
          className="auth-submit"
          onClick={() => setBackupCodes(null)}
        >
          {t("mfa.backupCodesAck")}
        </button>
      </div>
    );
  }

  return (
    <div className="mfa-settings">
      <h3 className="auth-title">{t("mfa.title")}</h3>
      {mode === "idle" && notice && <p className="auth-success">{notice}</p>}

      {mode === "idle" && user.mfa_enabled && (
        <div>
          <p className="profile-meta">{t("mfa.enabled")}</p>
          <button
            type="button"
            className="auth-submit"
            onClick={() => openMode("disable")}
          >
            {t("mfa.disableButton")}
          </button>{" "}
          <button
            type="button"
            className="auth-submit"
            onClick={() => openMode("regenerate")}
          >
            {t("mfa.regenerateButton")}
          </button>
        </div>
      )}

      {mode === "idle" && !user.mfa_enabled && (
        <div>
          <p className="profile-meta">{t("mfa.disabledHint")}</p>
          <button
            type="button"
            className="auth-submit"
            onClick={() => openMode("enroll-password")}
          >
            {t("mfa.enableButton")}
          </button>
        </div>
      )}

      {mode === "enroll-password" && (
        <form onSubmit={handleEnrollStart}>
          <label className="auth-field">
            <span>{t("auth.currentPassword")}</span>
            <input
              type="password"
              className="search-input"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </label>
          {status && <p className="auth-error">{status.message}</p>}
          <div>
            <button type="submit" className="auth-submit" disabled={submitting}>
              {t("mfa.continueButton")}
            </button>{" "}
            <button type="button" className="auth-submit" onClick={resetToIdle}>
              {t("mfa.cancelButton")}
            </button>
          </div>
        </form>
      )}

      {mode === "enroll-code" && (
        <form onSubmit={handleEnrollVerify}>
          {qrDataUrl && (
            <img src={qrDataUrl} alt={t("mfa.qrAlt")} className="mfa-qr" />
          )}
          {qrFailed && <p className="auth-error">{t("mfa.qrFailed")}</p>}
          <p className="mfa-secret">{secret}</p>
          <label className="auth-field">
            <span>{t("mfa.codeLabel")}</span>
            <input
              type="text"
              inputMode="numeric"
              className="search-input"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              required
            />
          </label>
          {status && <p className="auth-error">{status.message}</p>}
          <div>
            <button type="submit" className="auth-submit" disabled={submitting}>
              {t("mfa.confirmButton")}
            </button>{" "}
            <button type="button" className="auth-submit" onClick={resetToIdle}>
              {t("mfa.cancelButton")}
            </button>
          </div>
        </form>
      )}

      {mode === "disable" && (
        <form onSubmit={handleDisable}>
          <label className="auth-field">
            <span>{t("auth.currentPassword")}</span>
            <input
              type="password"
              className="search-input"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </label>
          <label className="auth-field">
            <span>{t("mfa.codeOrBackupLabel")}</span>
            <input
              type="text"
              className="search-input"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              required
            />
          </label>
          {status && <p className="auth-error">{status.message}</p>}
          <div>
            <button type="submit" className="auth-submit" disabled={submitting}>
              {t("mfa.disableButton")}
            </button>{" "}
            <button type="button" className="auth-submit" onClick={resetToIdle}>
              {t("mfa.cancelButton")}
            </button>
          </div>
        </form>
      )}

      {mode === "regenerate" && (
        <form onSubmit={handleRegenerate}>
          <label className="auth-field">
            <span>{t("mfa.codeOrBackupLabel")}</span>
            <input
              type="text"
              className="search-input"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              required
            />
          </label>
          {status && <p className="auth-error">{status.message}</p>}
          <div>
            <button type="submit" className="auth-submit" disabled={submitting}>
              {t("mfa.regenerateButton")}
            </button>{" "}
            <button type="button" className="auth-submit" onClick={resetToIdle}>
              {t("mfa.cancelButton")}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
