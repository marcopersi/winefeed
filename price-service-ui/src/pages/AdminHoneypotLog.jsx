import { useTranslation } from "react-i18next";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { fetchHoneypotLog } from "../lib/api.js";
import { formatTimestamp } from "../lib/adminFormat.js";
import { usePaginatedAdminLog } from "../lib/usePaginatedAdminLog.js";

const PAGE_SIZE = 50;

// Backlog Ticket 2 "Honeypots" (2026-12-24): admin-only view of who
// tripped the invisible bait link -- same page-level pattern as
// AdminTarpitLog.jsx, kept as its own page rather than folded into
// AdminActivityBySubnet.jsx (hits are rare/high-signal, a different
// severity than a tarpit soft-delay, see api/honeypot.py's own
// module docstring).
export default function AdminHoneypotLog() {
  const { t, i18n } = useTranslation();
  const { user, loading } = useAuth();
  const { rows, total, offset, loadError, load } = usePaginatedAdminLog(
    fetchHoneypotLog,
    PAGE_SIZE,
    user,
  );

  return (
    <AdminGate user={user} loading={loading}>
      <div className="admin-users">
        <h2 className="auth-title">{t("admin.honeypotLog.title")}</h2>
        {loadError && (
          <p className="auth-error">{t("admin.errors.loadFailed")}</p>
        )}
        <table className="admin-users-table">
          <thead>
            <tr>
              <th>{t("admin.honeypotLog.columns.hitAt")}</th>
              <th>{t("admin.honeypotLog.columns.path")}</th>
              <th>{t("admin.honeypotLog.columns.ip")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{formatTimestamp(r.hit_at, i18n.language)}</td>
                <td>{r.path}</td>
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
