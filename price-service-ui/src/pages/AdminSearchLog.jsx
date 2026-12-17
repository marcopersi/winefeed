import { useTranslation } from "react-i18next";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { fetchSearchLog } from "../lib/api.js";
import { formatTimestamp } from "../lib/adminFormat.js";
import { usePaginatedAdminLog } from "../lib/usePaginatedAdminLog.js";

const PAGE_SIZE = 50;

// Phase 3c "Search-Log" (docs/data-api-security-plan.md Stufe 5):
// admin-only view of /v1/search's best-effort log -- same page-level
// gating pattern as AdminUsers.jsx (role check, forced logout on a dead
// session), but its own page/route rather than a tab on AdminUsers.jsx:
// different audience/purpose (abuse detection vs. account management).
export default function AdminSearchLog() {
  const { t, i18n } = useTranslation();
  const { user, loading } = useAuth();
  const { rows, total, offset, loadError, load } = usePaginatedAdminLog(
    fetchSearchLog,
    PAGE_SIZE,
    user,
  );

  return (
    <AdminGate user={user} loading={loading}>
      <div className="admin-users">
        <h2 className="auth-title">{t("admin.searchLog.title")}</h2>
        {loadError && (
          <p className="auth-error">{t("admin.errors.loadFailed")}</p>
        )}
        <table className="admin-users-table">
          <thead>
            <tr>
              <th>{t("admin.searchLog.columns.searchedAt")}</th>
              <th>{t("admin.searchLog.columns.query")}</th>
              <th>{t("admin.searchLog.columns.resultCount")}</th>
              <th>{t("admin.searchLog.columns.ip")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{formatTimestamp(r.searched_at, i18n.language)}</td>
                <td>{r.query}</td>
                <td>{r.result_count}</td>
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
