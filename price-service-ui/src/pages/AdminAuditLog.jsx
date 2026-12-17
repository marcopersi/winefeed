import { useTranslation } from "react-i18next";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { fetchAuditLog } from "../lib/api.js";
import { formatTimestamp } from "../lib/adminFormat.js";
import { usePaginatedAdminLog } from "../lib/usePaginatedAdminLog.js";

const PAGE_SIZE = 50;

// Phase 3c "Admin-Aktions-Log" (docs/data-api-security-plan.md Stufe 5):
// who locked/unlocked/deleted which account and when -- separate page
// from AdminSearchLog.jsx, different audience/purpose (accountability
// for admin actions vs. abuse detection on anonymous search traffic).
export default function AdminAuditLog() {
  const { t, i18n } = useTranslation();
  const { user, loading } = useAuth();
  const { rows, total, offset, loadError, load } = usePaginatedAdminLog(
    fetchAuditLog,
    PAGE_SIZE,
    user,
  );

  return (
    <AdminGate user={user} loading={loading}>
      <div className="admin-users">
        <h2 className="auth-title">{t("admin.auditLog.title")}</h2>
        {loadError && (
          <p className="auth-error">{t("admin.errors.loadFailed")}</p>
        )}
        <table className="admin-users-table">
          <thead>
            <tr>
              <th>{t("admin.auditLog.columns.occurredAt")}</th>
              <th>{t("admin.auditLog.columns.actor")}</th>
              <th>{t("admin.auditLog.columns.action")}</th>
              <th>{t("admin.auditLog.columns.target")}</th>
              <th>{t("admin.auditLog.columns.ip")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{formatTimestamp(r.occurred_at, i18n.language)}</td>
                <td>{r.actor_email ?? r.actor_user_id}</td>
                <td>{t(`admin.auditLog.actions.${r.action}`)}</td>
                <td>{r.target_email ?? r.target_user_id}</td>
                <td>{r.ip ?? "—"}</td>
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
