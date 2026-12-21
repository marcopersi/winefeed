import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate, useParams, Link } from "react-router-dom";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { useForceLogout } from "../auth/useForceLogout.js";
import {
  deleteCatalogScan,
  fetchCatalogScan,
  patchCatalogScanLot,
  searchWines,
} from "../lib/api.js";

const PAGE_SIZE = 50;

function describeError(err, fallback) {
  const detail = err.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return fallback;
}

// lot.description comes straight from a third-party house API, never
// through our own sanitizer -- a plain string-replace tag strip (no
// DOM parsing of it) means there is no element for a browser to ever
// load/execute, regardless of what the raw markup contains.
function stripHtml(html) {
  if (!html) return "";
  return html
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<[^>]+>/g, "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, "&");
}

function pageOf(items, page) {
  return items.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
}

function Pager({ page, setPage, total, t }) {
  if (total <= PAGE_SIZE) return null;
  const from = page * PAGE_SIZE + 1;
  const to = Math.min((page + 1) * PAGE_SIZE, total);
  return (
    <div className="admin-pagination">
      <button
        type="button"
        className="admin-action-button"
        disabled={page === 0}
        onClick={() => setPage((p) => Math.max(0, p - 1))}
      >
        {t("admin.pagination.prev")}
      </button>
      <span className="profile-meta">
        {t("admin.pagination.summary", { from, to, total })}
      </span>
      <button
        type="button"
        className="admin-action-button"
        disabled={to >= total}
        onClick={() => setPage((p) => p + 1)}
      >
        {t("admin.pagination.next")}
      </button>
    </div>
  );
}

function LotActionsPanel({
  lot,
  t,
  onConfirm,
  onReject,
  onRematch,
  pending,
  onSessionDead,
}) {
  const [rematchOpen, setRematchOpen] = useState(false);
  const [rematchFields, setRematchFields] = useState({
    producer_raw: lot.producer_raw || "",
    wine_raw: lot.wine_raw || "",
    region_raw: lot.region_raw || "",
  });
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState(
    `${lot.producer_raw || ""} ${lot.wine_raw || ""}`.trim(),
  );
  const [searchResults, setSearchResults] = useState(null);
  const [searching, setSearching] = useState(false);

  async function handleSearch(e) {
    e.preventDefault();
    setSearching(true);
    try {
      const resp = await searchWines(searchQuery);
      setSearchResults(resp.data.results);
    } catch (err) {
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        await onSessionDead();
      } else {
        setSearchResults([]);
      }
    } finally {
      setSearching(false);
    }
  }

  return (
    <div className="admin-catalog-scan-lot-actions">
      <div className="admin-catalog-scan-field">
        <label>{t("admin.catalogScan.detail.candidatesTitle")}</label>
        {lot.candidates.length === 0 ? (
          <p className="profile-meta">
            {t("admin.catalogScan.detail.noCandidates")}
          </p>
        ) : (
          <ul className="admin-catalog-scan-candidates">
            {lot.candidates.map((c) => (
              <li key={c.stable_key} className="admin-catalog-scan-candidate">
                <span>
                  {c.canonical_name}
                  {c.producer ? ` — ${c.producer}` : ""}
                  {c.region ? ` (${c.region})` : ""} · {c.score.toFixed(0)}
                </span>
                <button
                  type="button"
                  className="admin-action-button"
                  disabled={pending}
                  onClick={() => onConfirm(c.stable_key)}
                >
                  {t("admin.catalogScan.detail.confirmButton")}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <button
        type="button"
        className="admin-action-button admin-action-danger"
        disabled={pending}
        onClick={onReject}
      >
        {t("admin.catalogScan.detail.rejectButton")}
      </button>{" "}
      <button
        type="button"
        className="admin-action-button"
        onClick={() => setRematchOpen((o) => !o)}
      >
        {t("admin.catalogScan.detail.rematchToggle")}
      </button>{" "}
      <button
        type="button"
        className="admin-action-button"
        onClick={() => setSearchOpen((o) => !o)}
      >
        {t("admin.catalogScan.detail.searchToggle")}
      </button>
      {rematchOpen && (
        <div className="admin-catalog-scan-rematch-fields">
          <input
            type="text"
            aria-label={t("admin.catalogScan.detail.rematchProducerLabel")}
            placeholder={t("admin.catalogScan.detail.rematchProducerLabel")}
            value={rematchFields.producer_raw}
            onChange={(e) =>
              setRematchFields((f) => ({ ...f, producer_raw: e.target.value }))
            }
          />
          <input
            type="text"
            aria-label={t("admin.catalogScan.detail.rematchWineLabel")}
            placeholder={t("admin.catalogScan.detail.rematchWineLabel")}
            value={rematchFields.wine_raw}
            onChange={(e) =>
              setRematchFields((f) => ({ ...f, wine_raw: e.target.value }))
            }
          />
          <input
            type="text"
            aria-label={t("admin.catalogScan.detail.rematchRegionLabel")}
            placeholder={t("admin.catalogScan.detail.rematchRegionLabel")}
            value={rematchFields.region_raw}
            onChange={(e) =>
              setRematchFields((f) => ({ ...f, region_raw: e.target.value }))
            }
          />
          <button
            type="button"
            className="admin-action-button"
            disabled={pending}
            onClick={() => onRematch(rematchFields)}
          >
            {t("admin.catalogScan.detail.rematchSubmit")}
          </button>
          <button
            type="button"
            className="admin-action-button"
            onClick={() => setRematchOpen(false)}
          >
            {t("admin.catalogScan.detail.rematchCancel")}
          </button>
        </div>
      )}
      {searchOpen && (
        <form
          className="admin-catalog-scan-rematch-fields"
          onSubmit={handleSearch}
        >
          <input
            type="text"
            placeholder={t("admin.catalogScan.detail.searchPlaceholder")}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          <button
            type="submit"
            className="admin-action-button"
            disabled={searching}
          >
            {t("admin.catalogScan.detail.searchButton")}
          </button>
          {searchResults !== null && (
            <ul className="admin-catalog-scan-candidates">
              {searchResults.length === 0 ? (
                <li>{t("admin.catalogScan.detail.searchNoResults")}</li>
              ) : (
                searchResults.map((w) => (
                  <li
                    key={w.stable_key}
                    className="admin-catalog-scan-candidate"
                  >
                    <span>
                      {w.canonical_name}
                      {w.producer ? ` — ${w.producer}` : ""}
                    </span>
                    <button
                      type="button"
                      className="admin-action-button"
                      disabled={pending}
                      onClick={() => onConfirm(w.stable_key)}
                    >
                      {t("admin.catalogScan.detail.useThisButton")}
                    </button>
                  </li>
                ))
              )}
            </ul>
          )}
        </form>
      )}
    </div>
  );
}

function LotRow({
  lot,
  t,
  expanded,
  onToggle,
  pending,
  onConfirm,
  onReject,
  onRematch,
  showScore,
  onSessionDead,
}) {
  return (
    <>
      <tr>
        <td>{lot.lot_no}</td>
        <td>
          {lot.canonical_name ||
            lot.wine_raw ||
            (lot.mixed_lot ? t("admin.catalogScan.detail.mixedLot") : "—")}
        </td>
        <td>{lot.vintage ?? "NV"}</td>
        <td>{lot.quantity ?? "?"}</td>
        <td>
          {lot.estimate_low ?? "?"}–{lot.estimate_high ?? "?"} {lot.currency}
        </td>
        <td>{lot.bottle_size_raw || "—"}</td>
        {showScore && (
          <td
            className={
              lot.undervalued_score > 0
                ? "admin-catalog-scan-score-positive"
                : "admin-catalog-scan-score-negative"
            }
          >
            {lot.undervalued_score != null
              ? `${Math.round(lot.undervalued_score * 100)}%`
              : "—"}
          </td>
        )}
        <td>
          {t(`admin.catalogScan.detail.statusLabels.${lot.status}`)}
          {lot.flags.map((flag) => (
            <span key={flag} className="admin-flag-badge">
              {t(`admin.catalogScan.detail.flags.${flag}`, {
                n: lot.n_obs,
              })}
            </span>
          ))}
        </td>
        <td>
          <button
            type="button"
            className="admin-action-button"
            onClick={onToggle}
          >
            {t("admin.catalogScan.detail.columns.actions")}
          </button>
        </td>
      </tr>
      {expanded && (
        <tr>
          <td colSpan={showScore ? 8 : 7}>
            {lot.description && (
              <p className="profile-meta">{stripHtml(lot.description)}</p>
            )}
            <LotActionsPanel
              lot={lot}
              t={t}
              pending={pending}
              onConfirm={onConfirm}
              onReject={onReject}
              onRematch={onRematch}
              onSessionDead={onSessionDead}
            />
          </td>
        </tr>
      )}
    </>
  );
}

function LotSection({
  title,
  lots,
  emptyKey,
  page,
  setPage,
  t,
  showScore,
  expandedLotId,
  setExpandedLotId,
  pendingLotIds,
  onConfirm,
  onReject,
  onRematch,
  onSessionDead,
}) {
  if (lots.length === 0) {
    return (
      <section>
        <h3>{title}</h3>
        <p className="profile-meta">{t(emptyKey)}</p>
      </section>
    );
  }
  return (
    <section>
      <h3>{title}</h3>
      <table className="admin-users-table">
        <thead>
          <tr>
            <th>{t("admin.catalogScan.detail.columns.lot")}</th>
            <th>{t("admin.catalogScan.detail.columns.wine")}</th>
            <th>{t("admin.catalogScan.detail.columns.vintage")}</th>
            <th>{t("admin.catalogScan.detail.columns.quantity")}</th>
            <th>{t("admin.catalogScan.detail.columns.estimate")}</th>
            <th>{t("admin.catalogScan.detail.columns.bottleSize")}</th>
            {showScore && (
              <th>{t("admin.catalogScan.detail.columns.score")}</th>
            )}
            <th>{t("admin.catalogScan.detail.columns.status")}</th>
            <th>{t("admin.catalogScan.detail.columns.actions")}</th>
          </tr>
        </thead>
        <tbody>
          {pageOf(lots, page).map((lot) => (
            <LotRow
              key={lot.id}
              lot={lot}
              t={t}
              showScore={showScore}
              expanded={expandedLotId === lot.id}
              onToggle={() =>
                setExpandedLotId((id) => (id === lot.id ? null : lot.id))
              }
              pending={pendingLotIds.has(lot.id)}
              onConfirm={(stableKey) => onConfirm(lot.id, stableKey)}
              onReject={() => onReject(lot.id)}
              onRematch={(fields) => onRematch(lot.id, fields)}
              onSessionDead={onSessionDead}
            />
          ))}
        </tbody>
      </table>
      <Pager page={page} setPage={setPage} total={lots.length} t={t} />
    </section>
  );
}

export default function AdminCatalogScanDetail() {
  const { t } = useTranslation();
  const { scanId } = useParams();
  const { user, loading } = useAuth();
  const navigate = useNavigate();
  const handleSessionDead = useForceLogout();

  const [detail, setDetail] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [pendingLotIds, setPendingLotIds] = useState(() => new Set());
  const [deletePending, setDeletePending] = useState(false);
  const [confirmDeleteScan, setConfirmDeleteScan] = useState(false);
  const [actionError, setActionError] = useState(null);
  const [expandedLotId, setExpandedLotId] = useState(null);
  const [rankedPage, setRankedPage] = useState(0);
  const [unscoredPage, setUnscoredPage] = useState(0);
  const [reviewPage, setReviewPage] = useState(0);

  const requestIdRef = useRef(0);

  const load = useCallback(async () => {
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    try {
      const resp = await fetchCatalogScan(scanId);
      if (requestId !== requestIdRef.current) return;
      setDetail(resp.data);
      setLoadError(false);
    } catch (err) {
      if (requestId !== requestIdRef.current) return;
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        await handleSessionDead();
      } else {
        setLoadError(true);
      }
    }
  }, [scanId, handleSessionDead]);

  useEffect(() => {
    if (user?.role === "admin") load();
  }, [user, load]);

  function addPendingLot(id) {
    setPendingLotIds((prev) => new Set(prev).add(id));
  }
  function removePendingLot(id) {
    setPendingLotIds((prev) => {
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  }

  async function doPatch(lotId, body) {
    setActionError(null);
    addPendingLot(lotId);
    try {
      await patchCatalogScanLot(scanId, lotId, body);
      setExpandedLotId(null);
      await load();
    } catch (err) {
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        await handleSessionDead();
      } else if (status === 404) {
        await load();
      } else {
        setActionError(
          describeError(err, t("admin.catalogScan.errors.actionFailed")),
        );
      }
    } finally {
      removePendingLot(lotId);
    }
  }

  function handleConfirm(lotId, stableKey) {
    doPatch(lotId, { action: "confirm", stable_key: stableKey });
  }
  function handleReject(lotId) {
    doPatch(lotId, { action: "reject" });
  }
  function handleRematch(lotId, fields) {
    // LotActionsPanel pre-fills these three fields from the lot's
    // current values, substituting "" for a null one so the <input>
    // has a defined value -- sending that "" back verbatim would
    // overwrite a field the admin never touched with an empty string
    // instead of leaving it null, unlike every other null-capable raw
    // field on this row.
    const normalized = Object.fromEntries(
      Object.entries(fields).map(([key, value]) => [key, value || null]),
    );
    doPatch(lotId, { action: "rematch", ...normalized });
  }

  async function handleDeleteScan() {
    setDeletePending(true);
    setActionError(null);
    try {
      await deleteCatalogScan(scanId);
      navigate("/admin/catalog-scans");
    } catch (err) {
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        await handleSessionDead();
      } else if (status === 404) {
        navigate("/admin/catalog-scans");
      } else {
        setActionError(t("admin.catalogScan.errors.actionFailed"));
        setDeletePending(false);
      }
    }
  }

  return (
    <AdminGate user={user} loading={loading}>
      <div className="admin-catalog-scan">
        <Link to="/admin/catalog-scans">
          {t("admin.catalogScan.detail.backLink")}
        </Link>
        {loadError && (
          <p className="auth-error">
            {t("admin.catalogScan.errors.loadFailed")}
          </p>
        )}
        {actionError && <p className="auth-error">{actionError}</p>}
        {detail && (
          <>
            <h2 className="auth-title">
              {detail.scan.label} — {detail.scan.house_name}
            </h2>
            <p className="profile-meta">
              {detail.scan.auction_title} ({detail.scan.auction_date})
            </p>
            {confirmDeleteScan ? (
              <p>
                {t("admin.catalogScan.detail.confirmDeleteScan")}{" "}
                <button
                  type="button"
                  className="admin-action-button admin-action-danger"
                  disabled={deletePending}
                  onClick={handleDeleteScan}
                >
                  {t("admin.catalogScan.list.confirmDeleteButton")}
                </button>{" "}
                <button
                  type="button"
                  className="admin-action-button"
                  onClick={() => setConfirmDeleteScan(false)}
                >
                  {t("admin.catalogScan.list.cancelButton")}
                </button>
              </p>
            ) : (
              <button
                type="button"
                className="admin-action-button admin-action-danger"
                onClick={() => setConfirmDeleteScan(true)}
              >
                {t("admin.catalogScan.detail.deleteScanButton")}
              </button>
            )}

            <LotSection
              title={t("admin.catalogScan.detail.sections.ranked")}
              lots={detail.ranked}
              emptyKey="admin.catalogScan.detail.empty.ranked"
              page={rankedPage}
              setPage={setRankedPage}
              t={t}
              showScore
              expandedLotId={expandedLotId}
              setExpandedLotId={setExpandedLotId}
              pendingLotIds={pendingLotIds}
              onConfirm={handleConfirm}
              onReject={handleReject}
              onRematch={handleRematch}
              onSessionDead={handleSessionDead}
            />
            <LotSection
              title={t("admin.catalogScan.detail.sections.unscored")}
              lots={detail.unscored}
              emptyKey="admin.catalogScan.detail.empty.unscored"
              page={unscoredPage}
              setPage={setUnscoredPage}
              t={t}
              showScore={false}
              expandedLotId={expandedLotId}
              setExpandedLotId={setExpandedLotId}
              pendingLotIds={pendingLotIds}
              onConfirm={handleConfirm}
              onReject={handleReject}
              onRematch={handleRematch}
              onSessionDead={handleSessionDead}
            />
            <LotSection
              title={t("admin.catalogScan.detail.sections.review")}
              lots={detail.review}
              emptyKey="admin.catalogScan.detail.empty.review"
              page={reviewPage}
              setPage={setReviewPage}
              t={t}
              showScore={false}
              expandedLotId={expandedLotId}
              setExpandedLotId={setExpandedLotId}
              pendingLotIds={pendingLotIds}
              onConfirm={handleConfirm}
              onReject={handleReject}
              onRematch={handleRematch}
              onSessionDead={handleSessionDead}
            />
          </>
        )}
      </div>
    </AdminGate>
  );
}
