import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { useForceLogout } from "../auth/useForceLogout.js";
import {
  deleteUser,
  fetchAdminUsers,
  fetchUserSessions,
  setUserLocked,
} from "../lib/api.js";
import { formatTimestamp as formatLastSeen } from "../lib/adminFormat.js";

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
  // Phase 3c: which row's session/activity history is currently
  // expanded (at most one at a time, like confirmDeleteId above) --
  // null means none.
  const [historyUserId, setHistoryUserId] = useState(null);
  const [historySessions, setHistorySessions] = useState(null);
  const [historyError, setHistoryError] = useState(null);
  // Guards against a stale response: if row B is opened before row A's
  // fetch resolves, A's late response must not overwrite B's state --
  // only the request whose id still matches this ref is allowed to
  // apply its result.
  const historyRequestIdRef = useRef(null);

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

  // Toggle, not just open -- clicking the same row's button again
  // closes it, same convention as a disclosure widget.
  async function handleToggleHistory(target) {
    if (historyUserId === target.id) {
      setHistoryUserId(null);
      historyRequestIdRef.current = null;
      return;
    }
    historyRequestIdRef.current = target.id;
    setHistoryUserId(target.id);
    setHistorySessions(null);
    setHistoryError(null);
    try {
      const resp = await fetchUserSessions(target.id);
      if (historyRequestIdRef.current !== target.id) return;
      setHistorySessions(resp.data.sessions);
    } catch (err) {
      if (historyRequestIdRef.current !== target.id) return;
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        await handleSessionDead();
      } else {
        setHistoryError(t("admin.errors.actionFailed"));
      }
    }
  }

  return (
    <AdminGate user={user} loading={loading}>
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
                <Fragment key={u.id}>
                  <tr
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
                    <td>
                      {u.has_active_session ? t("admin.yes") : t("admin.no")}
                    </td>
                    <td>{u.is_online ? t("admin.yes") : t("admin.no")}</td>
                    <td>
                      {u.last_seen_at
                        ? formatLastSeen(u.last_seen_at, i18n.language)
                        : t("admin.neverSeen")}
                    </td>
                    <td className="admin-user-actions">
                      {/* History is read-only -- shown even for admin/deleted
                        rows, unlike lock/delete above which the server
                        would reject for those anyway. */}
                      <button
                        type="button"
                        className="admin-action-button"
                        onClick={() => handleToggleHistory(u)}
                      >
                        {historyUserId === u.id
                          ? t("admin.hideHistoryButton")
                          : t("admin.historyButton")}
                      </button>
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
                  {historyUserId === u.id && (
                    <tr className="admin-history-row">
                      <td colSpan={6}>
                        {historyError && (
                          <p className="auth-error">{historyError}</p>
                        )}
                        {!historyError && historySessions === null && (
                          <p className="profile-meta">{t("admin.loading")}</p>
                        )}
                        {!historyError && historySessions?.length === 0 && (
                          <p className="profile-meta">
                            {t("admin.noSessions")}
                          </p>
                        )}
                        {!historyError && historySessions?.length > 0 && (
                          <table className="admin-history-table">
                            <thead>
                              <tr>
                                <th>{t("admin.columns.sessionCreated")}</th>
                                <th>{t("admin.columns.sessionRevoked")}</th>
                                <th>{t("admin.columns.sessionIp")}</th>
                                <th>{t("admin.columns.sessionUserAgent")}</th>
                                <th>{t("admin.columns.sessionActivity")}</th>
                              </tr>
                            </thead>
                            <tbody>
                              {historySessions.map((s) => (
                                <tr key={s.id}>
                                  <td>
                                    {formatLastSeen(
                                      s.created_at,
                                      i18n.language,
                                    )}
                                  </td>
                                  <td>
                                    {s.revoked_at
                                      ? formatLastSeen(
                                          s.revoked_at,
                                          i18n.language,
                                        )
                                      : t("admin.no")}
                                  </td>
                                  <td>{s.ip ?? "—"}</td>
                                  <td>{s.user_agent ?? "—"}</td>
                                  <td>
                                    {s.activity.length === 0
                                      ? t("admin.noActivity")
                                      : t("admin.activitySummary", {
                                          count: s.activity.length,
                                          first: formatLastSeen(
                                            s.activity[0],
                                            i18n.language,
                                          ),
                                          last: formatLastSeen(
                                            s.activity[s.activity.length - 1],
                                            i18n.language,
                                          ),
                                        })}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </AdminGate>
  );
}
