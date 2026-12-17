import { useCallback, useEffect, useState } from "react";
import { useForceLogout } from "../auth/useForceLogout.js";

// Shared by AdminSearchLog.jsx/AdminAuditLog.jsx (Phase 3c): both pages
// are a paginated, admin-only GET under /v1/admin/*-log with the exact
// same load/offset/total/error/forced-logout plumbing -- only the fetch
// function and the table's columns differ, so only those stay in each
// page.
export function usePaginatedAdminLog(fetchPage, pageSize, user) {
  const [rows, setRows] = useState([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [loadError, setLoadError] = useState(false);
  const handleSessionDead = useForceLogout();

  const load = useCallback(
    async (nextOffset) => {
      setLoadError(false);
      try {
        const resp = await fetchPage(pageSize, nextOffset);
        setRows(resp.data.results);
        setTotal(resp.data.total);
        setOffset(nextOffset);
      } catch (err) {
        const status = err.response?.status;
        if (status === 401 || status === 403) {
          await handleSessionDead();
        } else {
          setLoadError(true);
        }
      }
    },
    [fetchPage, pageSize, handleSessionDead],
  );

  useEffect(() => {
    if (user?.role === "admin") load(0);
    // Deliberately only on mount/role change, not on `load` itself --
    // Prev/Next call load() directly with an explicit offset.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user]);

  return { rows, total, offset, loadError, load };
}
