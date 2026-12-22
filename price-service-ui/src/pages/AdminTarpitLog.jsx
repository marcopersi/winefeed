import { useTranslation } from "react-i18next";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { fetchTarpitLog } from "../lib/api.js";
import { formatTimestamp } from "../lib/adminFormat.js";
import { usePaginatedAdminLog } from "../lib/usePaginatedAdminLog.js";

const PAGE_SIZE = 50;

// Stufe 3.5 "Teergrube"/Backlog-Ticket 4 (Monitoring): admin-only view
// of who got throttled, where, how long -- same page-level pattern as
// AdminSearchLog.jsx (own page/route, not a tab: different audience/
// purpose from account management).
export default function AdminTarpitLog() {
  const { t, i18n } = useTranslation();
  const { user, loading } = useAuth();
  const { rows, total, offset, loadError, load } = usePaginatedAdminLog(
    fetchTarpitLog,
    PAGE_SIZE,
    user,
  );

  return (
    <AdminGate user={user} loading={loading}>
      <div className="admin-users">
        <h2 className="auth-title">{t("admin.tarpitLog.title")}</h2>
        {loadError && (
          <p className="auth-error">{t("admin.errors.loadFailed")}</p>
        )}
        <table className="admin-users-table">
          <thead>
            <tr>
              <th>{t("admin.tarpitLog.columns.hitAt")}</th>
              <th>{t("admin.tarpitLog.columns.endpoint")}</th>
              <th>{t("admin.tarpitLog.columns.delaySeconds")}</th>
              <th>{t("admin.tarpitLog.columns.ip")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{formatTimestamp(r.hit_at, i18n.language)}</td>
                <td>{r.endpoint}</td>
                <td>{r.delay_seconds}</td>
                <td>{r.ip_masked ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="admin-pagination">
          <button
            type="button"
            className="admin-action-button"
            disabled={offset === 0}
            onClick={() => load(Math.max(0, offset - PAGE_SIZE))}
          >
            {t("admin.pagination.prev")}
          </button>
          <span className="profile-meta">
            {t("admin.pagination.summary", {
              from: total === 0 ? 0 : offset + 1,
              to: Math.min(offset + PAGE_SIZE, total),
              total,
            })}
          </span>
          <button
            type="button"
            className="admin-action-button"
            disabled={offset + PAGE_SIZE >= total}
            onClick={() => load(offset + PAGE_SIZE)}
          >
            {t("admin.pagination.next")}
          </button>
        </div>
      </div>
    </AdminGate>
  );
}
