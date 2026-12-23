import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { useForceLogout } from "../auth/useForceLogout.js";
import {
  fetchActiveVisitors,
  fetchDashboard,
  triggerImport,
} from "../lib/api.js";
import { formatTimestamp } from "../lib/adminFormat.js";

// Backlog Ticket 7 "Live-Besucherzähler" (2026-12-23): polled far more
// often than the rest of this page (which only loads once on mount) --
// deliberately a plain number of ms, not derived from the backend's
// window_seconds, since polling cadence and the counting window are
// two independent choices.
const ACTIVE_VISITORS_POLL_MS = 20000;

// Maps the trigger endpoint's distinct failure status codes (api/admin.py's
// trigger_import) to a specific, actionable message each -- a single
// generic "that failed" would hide e.g. "already triggered recently" (429)
// behind the same text as "the server isn't configured for this" (500),
// even though an admin would react to each very differently.
function triggerErrorKey(status) {
  if (status === 403) return "admin.dashboard.mfaRequired";
  if (status === 429) return "admin.dashboard.errors.cooldown";
  if (status === 500) return "admin.dashboard.errors.notConfigured";
  if (status === 502) return "admin.dashboard.errors.dispatchFailed";
  return "admin.dashboard.errors.generic";
}

export default function AdminDashboard() {
  const { t, i18n } = useTranslation();
  const { user, loading } = useAuth();
  const [dashboard, setDashboard] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [triggering, setTriggering] = useState(false);
  const [triggerMessage, setTriggerMessage] = useState(null);
  const [triggerError, setTriggerError] = useState(null);
  const [activeVisitors, setActiveVisitors] = useState(null);
  const [visitorsWindowSeconds, setVisitorsWindowSeconds] = useState(null);
  const handleSessionDead = useForceLogout();
  // load() and loadActiveVisitors() below each independently detect a
  // dead session and call handleSessionDead() -- without this guard, a
  // session expiring while both the page's own load and an in-flight
  // 20s poll tick are in the air would fire it TWICE (two POST /auth/
  // logout calls, two navigate("/login") calls). A plain ref, not
  // state: this must never itself trigger a re-render.
  const sessionDeadHandledRef = useRef(false);

  const load = useCallback(async () => {
    setLoadError(false);
    try {
      const resp = await fetchDashboard();
      setDashboard(resp.data);
    } catch (err) {
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        if (!sessionDeadHandledRef.current) {
          sessionDeadHandledRef.current = true;
          await handleSessionDead();
        }
      } else {
        setLoadError(true);
      }
    }
  }, [handleSessionDead]);

  // Deliberately its own try/catch, separate from load() above: a
  // transient failure of this one small, frequently-polled tile must
  // never blank/error out the rest of the (much less often reloaded)
  // dashboard -- on anything but 401/403 it just leaves the last known
  // value showing instead of setting a loadError-style flag.
  const loadActiveVisitors = useCallback(async () => {
    try {
      const resp = await fetchActiveVisitors();
      setActiveVisitors(resp.data.count);
      setVisitorsWindowSeconds(resp.data.window_seconds);
    } catch (err) {
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        if (!sessionDeadHandledRef.current) {
          sessionDeadHandledRef.current = true;
          await handleSessionDead();
        }
      }
    }
  }, [handleSessionDead]);

  useEffect(() => {
    if (user?.role !== "admin") return undefined;
    loadActiveVisitors();
    const intervalId = setInterval(loadActiveVisitors, ACTIVE_VISITORS_POLL_MS);
    return () => clearInterval(intervalId);
  }, [user, loadActiveVisitors]);

  useEffect(() => {
    if (user?.role === "admin") load();
  }, [user, load]);

  async function handleTrigger() {
    setTriggerMessage(null);
    setTriggerError(null);
    setTriggering(true);
    try {
      await triggerImport();
      setTriggerMessage(t("admin.dashboard.triggerSuccess"));
      load();
    } catch (err) {
      const status = err.response?.status;
      if (status === 401) {
        await handleSessionDead();
        return;
      }
      setTriggerError(t(triggerErrorKey(status)));
    } finally {
      setTriggering(false);
    }
  }

  return (
    <AdminGate user={user} loading={loading}>
      <div className="admin-users">
        <h2 className="auth-title">{t("admin.dashboard.title")}</h2>
        {loadError && (
          <p className="auth-error">{t("admin.errors.loadFailed")}</p>
        )}

        {/* Its own section, independent of `dashboard` above (different
            endpoint, different poll cadence, own failure handling) -- a
            failed dashboard load must not hide this, and vice versa. */}
        <section className="admin-dashboard-section">
          <h3>{t("admin.dashboard.activeVisitors.title")}</h3>
          {activeVisitors === null ? (
            <p className="profile-meta">
              {t("admin.dashboard.activeVisitors.loading")}
            </p>
          ) : (
            <span className="admin-dashboard-stat-value">{activeVisitors}</span>
          )}
          {visitorsWindowSeconds !== null && (
            <p className="profile-meta">
              {t("admin.dashboard.activeVisitors.windowNote", {
                count: Math.round(visitorsWindowSeconds / 60),
              })}
            </p>
          )}
        </section>

        {dashboard && (
          <>
            <div className="admin-dashboard-counts">
              {["wines", "lots", "auctions", "providers"].map((key) => (
                <div key={key} className="admin-dashboard-stat">
                  <span className="admin-dashboard-stat-value">
                    {dashboard.counts[key]}
                  </span>
                  <span className="admin-dashboard-stat-label">
                    {t(`admin.dashboard.counts.${key}`)}
                  </span>
                </div>
              ))}
            </div>

            <section className="admin-dashboard-section">
              <h3>{t("admin.dashboard.lastBuild.title")}</h3>
              <p className="profile-meta">
                {t("admin.dashboard.lastBuild.hint")}
              </p>
              {dashboard.last_build ? (
                <>
                  <ul className="admin-dashboard-fact-list">
                    {/* Raw strings, not formatTimestamp: data/build_db.py
                        writes these via Python's bare datetime.now()
                        .isoformat() -- naive LOCAL time on whatever
                        machine ran the build, no "Z"/offset at all.
                        formatTimestamp's Date parsing would read that as
                        the *browser's* local time and then relabel it
                        "UTC", silently shifting it by the difference
                        between the two -- worse than showing the exact
                        string the build itself recorded. */}
                    <li>
                      {t("admin.dashboard.lastBuild.started")}:{" "}
                      {dashboard.last_build.started_at}
                    </li>
                    <li>
                      {t("admin.dashboard.lastBuild.completed")}:{" "}
                      {dashboard.last_build.completed_at ?? t("admin.no")}
                    </li>
                    <li>
                      {t("admin.dashboard.lastBuild.status")}:{" "}
                      {dashboard.last_build.status}
                    </li>
                  </ul>
                  <p className="profile-meta">
                    {t("admin.dashboard.lastBuild.timeNote")}
                  </p>
                </>
              ) : (
                <p className="profile-meta">
                  {t("admin.dashboard.lastBuild.none")}
                </p>
              )}
              <p className="profile-meta">
                {t("admin.dashboard.lastBuild.deployNote")}
              </p>
            </section>

            <section className="admin-dashboard-section">
              <h3>{t("admin.dashboard.nextRun.title")}</h3>
              <p>
                {formatTimestamp(dashboard.next_scheduled_run, i18n.language)}
              </p>
              <p className="profile-meta">
                {t("admin.dashboard.nextRun.note")}
              </p>
            </section>

            <section className="admin-dashboard-section">
              <h3>{t("admin.dashboard.lastTrigger.title")}</h3>
              {dashboard.last_manual_trigger ? (
                <>
                  <p>
                    {t("admin.dashboard.lastTrigger.by", {
                      email: dashboard.last_manual_trigger.triggered_by_email,
                      date: formatTimestamp(
                        dashboard.last_manual_trigger.triggered_at,
                        i18n.language,
                      ),
                    })}
                  </p>
                  {/* outcome is "dispatched" only once the backend has
                      confirmed GitHub actually accepted the dispatch --
                      "ambiguous"/null (a timeout, a 5xx, or a crash
                      between reserving the slot and recording the
                      result) must not be shown as if it were a
                      confirmed success. */}
                  {dashboard.last_manual_trigger.outcome !== "dispatched" && (
                    <p className="auth-error">
                      {t("admin.dashboard.lastTrigger.unconfirmed")}
                    </p>
                  )}
                </>
              ) : (
                <p className="profile-meta">
                  {t("admin.dashboard.lastTrigger.none")}
                </p>
              )}

              {/* Optional chaining, not a bare `user.mfa_enabled`: a 401
                  during handleTrigger below clears `user` via
                  handleSessionDead()'s clearSession() before the
                  /login navigation actually lands, re-rendering this
                  component once more with `user === null` while
                  `dashboard` (and this whole block) is still set. */}
              {user?.mfa_enabled ? (
                <>
                  <button
                    type="button"
                    className="admin-action-button"
                    disabled={triggering}
                    onClick={handleTrigger}
                  >
                    {triggering
                      ? t("admin.dashboard.triggering")
                      : t("admin.dashboard.triggerButton")}
                  </button>
                  {triggerMessage && (
                    <p className="profile-meta">{triggerMessage}</p>
                  )}
                  {triggerError && <p className="auth-error">{triggerError}</p>}
                </>
              ) : (
                <p className="auth-error">{t("admin.dashboard.mfaRequired")}</p>
              )}
            </section>
          </>
        )}
      </div>
    </AdminGate>
  );
}
