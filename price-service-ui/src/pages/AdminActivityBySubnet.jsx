import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { useForceLogout } from "../auth/useForceLogout.js";
import { fetchActivityBySubnet } from "../lib/api.js";
import { formatTimestamp } from "../lib/adminFormat.js";

const WINDOW_OPTIONS_HOURS = [24, 24 * 7, 24 * 14];

// Backlog Ticket 4 (Monitoring): a per-subnet rollup of search_log +
// tarpit_hits, own page/route like AdminTarpitLog.jsx -- different
// question than that page's raw event list ("who got throttled, in
// order") is "which subnet is generating the most traffic/getting
// throttled the most, right now". `subnet` is a /24 or /48, never a
// single real visitor -- see auth_db.activity_by_subnet's own
// docstring.
export default function AdminActivityBySubnet() {
  const { t, i18n } = useTranslation();
  const { user, loading } = useAuth();
  const [hours, setHours] = useState(24);
  const [entries, setEntries] = useState([]);
  const [totalSubnets, setTotalSubnets] = useState(0);
  const [loadError, setLoadError] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const handleSessionDead = useForceLogout();
  // Guards against an older, slower request's response overwriting a
  // newer one's state (e.g. the admin switches the window dropdown
  // twice in quick succession and the responses arrive out of order).
  const latestRequestIdRef = useRef(0);

  const load = useCallback(
    async (windowHours) => {
      const requestId = ++latestRequestIdRef.current;
      setLoadError(false);
      setIsLoading(true);
      try {
        const resp = await fetchActivityBySubnet(windowHours);
        if (requestId !== latestRequestIdRef.current) return;
        setEntries(resp.data.entries);
        setTotalSubnets(resp.data.total_subnets);
      } catch (err) {
        if (requestId !== latestRequestIdRef.current) return;
        const status = err.response?.status;
        if (status === 401 || status === 403) {
          await handleSessionDead();
          return;
        }
        // Clear stale data from a previous, successful window so the
        // error banner never renders alongside a table that no longer
        // matches the dropdown's current selection.
        setLoadError(true);
        setEntries([]);
        setTotalSubnets(0);
      } finally {
        if (requestId === latestRequestIdRef.current) setIsLoading(false);
      }
    },
    [handleSessionDead],
  );

  useEffect(() => {
    if (user?.role === "admin") load(hours);
  }, [user, hours, load]);

  return (
    <AdminGate user={user} loading={loading}>
      <div className="admin-users">
        <h2 className="auth-title">{t("admin.activityBySubnet.title")}</h2>
        <p className="profile-meta">{t("admin.activityBySubnet.note")}</p>
        <div className="admin-catalog-scan-field">
          <label htmlFor="activity-window">
            {t("admin.activityBySubnet.windowLabel")}
          </label>
          <select
            id="activity-window"
            value={hours}
            onChange={(e) => setHours(Number(e.target.value))}
          >
            {WINDOW_OPTIONS_HOURS.map((h) => (
              <option key={h} value={h}>
                {t("admin.activityBySubnet.windowOption", { count: h / 24 })}
              </option>
            ))}
          </select>
        </div>
        {loadError && (
          <p className="auth-error">{t("admin.errors.loadFailed")}</p>
        )}
        {!loadError && isLoading && entries.length === 0 && (
          <p className="profile-meta">{t("admin.activityBySubnet.loading")}</p>
        )}
        {!loadError && !isLoading && entries.length === 0 && (
          <p className="profile-meta">{t("admin.activityBySubnet.empty")}</p>
        )}
        {entries.length > 0 && (
          <>
            <table className="admin-users-table">
              <thead>
                <tr>
                  <th>{t("admin.activityBySubnet.columns.subnet")}</th>
                  <th>{t("admin.activityBySubnet.columns.searchCount")}</th>
                  <th>{t("admin.activityBySubnet.columns.tarpitHitCount")}</th>
                  <th>
                    {t("admin.activityBySubnet.columns.tarpitDelayTotal")}
                  </th>
                  <th>{t("admin.activityBySubnet.columns.lastSeen")}</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((e) => (
                  <tr key={e.subnet}>
                    <td>{e.subnet}</td>
                    <td>{e.search_count}</td>
                    <td>{e.tarpit_hit_count}</td>
                    <td>{e.tarpit_delay_total.toFixed(1)}</td>
                    <td>{formatTimestamp(e.last_seen, i18n.language)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {totalSubnets > entries.length && (
              <p className="profile-meta">
                {t("admin.activityBySubnet.moreNotShown", {
                  count: totalSubnets - entries.length,
                })}
              </p>
            )}
          </>
        )}
      </div>
    </AdminGate>
  );
}
