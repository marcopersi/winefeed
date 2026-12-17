import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Navigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";
import { useForceLogout } from "../auth/useForceLogout.js";
import { deleteUser, fetchAdminUsers, setUserLocked } from "../lib/api.js";

// last_seen_at is a full timestamp (not just a date like Profile.jsx's
// created_at), so PriceChart.jsx's formatDate -- which deliberately drops
// the time -- isn't useful here: "who was online and roughly when" needs
// the time, not just the day. Rendered in UTC (not the admin's own local
// time, which Intl would pick by default without an explicit timeZone)
// so a timestamp reads the same for every admin regardless of where
// they are -- timeZoneName makes that explicit instead of silently
// showing "a" time with no zone label an admin could misread as local.
function formatLastSeen(isoDate, locale) {
  const date = new Date(isoDate);
  if (Number.isNaN(date.getTime())) return isoDate;
  return new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
    timeZoneName: "short",
  }).format(date);
}

export default function AdminUsers() {
  const { t, i18n } = useTranslation();
  const { user, loading } = useAuth();
  const [users, setUsers] = useState([]);
  const [listError, setListError] = useState(false);
  // User ids currently mid-request (lock/unlock/delete) -- disables
  // that row's buttons so a double-click can't fire the request twice.
  // A Set, not a single id: a single scalar would un-disable row A's
  // buttons the moment an action starts on row B, since both rows read
  // the same value.
  const [pendingIds, setPendingIds] = useState(() => new Set());
  // Delete is irreversible (overwrites the email) -- a single click must
  // only arm a confirmation step, never call the API directly.
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);
  const [actionError, setActionError] = useState(null);

  // 401 (session expired) / 403 (account locked mid-session) mean this
  // session can't do anything else here either -- same forced-logout
  // treatment as Profile.jsx's own 401/403 branch, not a generic error a
  // retry could ever fix.
  const handleSessionDead = useForceLogout();

  const load = useCallback(async () => {
    setListError(false);
    try {
      const resp = await fetchAdminUsers();
      setUsers(resp.data);
    } catch (err) {
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        await handleSessionDead();
      } else {
        setListError(true);
      }
    }
  }, [handleSessionDead]);

  useEffect(() => {
    if (user?.role === "admin") load();
  }, [user, load]);

  // Not yet resolved whether there's a session at all -- render nothing
  // rather than bounce to /login first and flash back once fetchMe()
  // resolves (same pattern as Profile.jsx).
  if (loading) return null;
  if (!user) return <Navigate to="/login" replace />;
  // No dedicated "forbidden" page -- bounce a non-admin back to /search,
  // same as the server's own plain 403 with no UI counterpart
  // (api/auth.py's require_admin).
  if (user.role !== "admin") return <Navigate to="/search" replace />;

  // Shared by both lock/unlock and delete: 401/403 mean THIS admin's own
  // session is dead (handled like load()'s own case above). 404/409 mean
  // the TARGET row is stale -- e.g. another admin already locked/deleted
  // it, or it's the one admin account -- reloading shows the current
  // state instead of leaving a now-wrong row on screen next to a generic
  // error message that a retry could never fix either way.
  async function handleActionError(err) {
    const status = err.response?.status;
    if (status === 401 || status === 403) {
      await handleSessionDead();
      return;
    }
    if (status === 404 || status === 409) {
      load();
      return;
    }
    setActionError(t("admin.errors.actionFailed"));
  }

  function addPending(id) {
    setPendingIds((prev) => new Set(prev).add(id));
  }

  function removePending(id) {
    setPendingIds((prev) => {
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  }

  async function handleToggleLock(target) {
    setActionError(null);
    addPending(target.id);
    try {
      const resp = await setUserLocked(target.id, !target.is_locked);
      setUsers((prev) => prev.map((u) => (u.id === target.id ? resp.data : u)));
    } catch (err) {
      await handleActionError(err);
    } finally {
      removePending(target.id);
    }
  }

  async function handleConfirmDelete(target) {
    setActionError(null);
    addPending(target.id);
    try {
      await deleteUser(target.id);
      setConfirmDeleteId(null);
      load();
    } catch (err) {
      await handleActionError(err);
    } finally {
      removePending(target.id);
    }
  }

  return (
    <div className="admin-users">
      <h2 className="auth-title">{t("admin.title")}</h2>
      {listError && (
        <p className="auth-error">{t("admin.errors.loadFailed")}</p>
      )}
      {actionError && <p className="auth-error">{actionError}</p>}
      <table className="admin-users-table">
        <thead>
          <tr>
            <th>{t("admin.columns.email")}</th>
            <th>{t("admin.columns.role")}</th>
            <th>{t("admin.columns.loggedIn")}</th>
            <th>{t("admin.columns.online")}</th>
            <th>{t("admin.columns.lastSeen")}</th>
            <th>{t("admin.columns.actions")}</th>
          </tr>
        </thead>
        <tbody>
          {users.map((u) => {
            // The server already rejects lock/delete on an admin row or
            // an already-deleted one (409) -- the UI doesn't need to
            // offer buttons it knows would fail either way.
            const actionsDisabled = u.role === "admin" || u.is_deleted;
            return (
              <tr
                key={u.id}
                className={
                  u.is_deleted
                    ? "admin-user-row admin-user-deleted"
                    : "admin-user-row"
                }
              >
                <td>{u.email}</td>
                <td>
                  {t(`auth.role.${u.role}`)}
                  {u.is_locked && !u.is_deleted && (
                    <span className="admin-badge admin-badge-locked">
                      {t("admin.badges.locked")}
                    </span>
                  )}
                  {u.is_deleted && (
                    <span className="admin-badge admin-badge-deleted">
                      {t("admin.badges.deleted")}
                    </span>
                  )}
                </td>
                <td>{u.has_active_session ? t("admin.yes") : t("admin.no")}</td>
                <td>{u.is_online ? t("admin.yes") : t("admin.no")}</td>
                <td>
                  {u.last_seen_at
                    ? formatLastSeen(u.last_seen_at, i18n.language)
                    : t("admin.neverSeen")}
                </td>
                <td className="admin-user-actions">
                  {actionsDisabled ? (
                    <span className="admin-no-actions">—</span>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="admin-action-button"
                        disabled={pendingIds.has(u.id)}
                        onClick={() => handleToggleLock(u)}
                      >
                        {u.is_locked
                          ? t("admin.unlockButton")
                          : t("admin.lockButton")}
                      </button>
                      {confirmDeleteId === u.id ? (
                        <>
                          <span className="admin-confirm-text">
                            {t("admin.confirmDelete")}
                          </span>
                          <button
                            type="button"
                            className="admin-action-button admin-action-danger"
                            disabled={pendingIds.has(u.id)}
                            onClick={() => handleConfirmDelete(u)}
                          >
                            {t("admin.confirmDeleteButton")}
                          </button>
                          <button
                            type="button"
                            className="admin-action-button"
                            onClick={() => setConfirmDeleteId(null)}
                          >
                            {t("admin.cancelButton")}
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="admin-action-button admin-action-danger"
                          disabled={pendingIds.has(u.id)}
                          onClick={() => setConfirmDeleteId(u.id)}
                        >
                          {t("admin.deleteButton")}
                        </button>
                      )}
                    </>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
