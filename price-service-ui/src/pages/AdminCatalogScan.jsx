import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { AdminGate } from "../auth/AdminGate.jsx";
import { useAuth } from "../auth/AuthContext.jsx";
import { useForceLogout } from "../auth/useForceLogout.js";
import {
  deleteCatalogScan,
  fetchCatalogFromUrl,
  fetchCatalogScans,
  uploadCatalogCsv,
  uploadCatalogFile,
} from "../lib/api.js";
import { formatTimestamp } from "../lib/adminFormat.js";

// Wave 1 houses only (api/catalog_sources/weinauktion.py's BASE_URLS resp.
// api/catalog_sources/denzauktionen.py's FILE_PARSERS) -- any other house
// name 400s server-side, so the dropdown never offers one that can't work.
const FETCH_HOUSES = ["steinfels", "weinboerse"];
const FILE_HOUSES = ["denzauktionen"];

// A 422's `detail` is a plain string for every HTTPException this backend
// raises by hand (and names the offending CSV row, worth showing
// verbatim) but a LIST of {loc, msg, type} objects for a Pydantic
// validation error (e.g. a malformed body) -- rendering that list
// directly as a React child crashes ("Objects are not valid as a React
// child"), so this always resolves to a single displayable string.
function describeError(err, fallback) {
  const detail = err.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return fallback;
}

const EMPTY_FETCH_FORM = {
  house: FETCH_HOUSES[0],
  auctionUrlOrId: "",
  auctionTitle: "",
  auctionDate: "",
  premiumRatePercent: "",
  label: "",
};
const EMPTY_FILE_FORM = {
  house: FILE_HOUSES[0],
  auctionTitle: "",
  auctionDate: "",
  premiumRatePercent: "",
  label: "",
  file: null,
};
const EMPTY_CSV_FORM = {
  houseName: "",
  auctionTitle: "",
  auctionDate: "",
  premiumRatePercent: "",
  label: "",
  file: null,
};

export default function AdminCatalogScan() {
  const { t, i18n } = useTranslation();
  const { user, loading } = useAuth();
  const navigate = useNavigate();
  const handleSessionDead = useForceLogout();

  const [scans, setScans] = useState([]);
  const [listError, setListError] = useState(false);
  const [pendingIds, setPendingIds] = useState(() => new Set());
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);
  const [actionError, setActionError] = useState(null);

  const [fetchForm, setFetchForm] = useState(EMPTY_FETCH_FORM);
  const [fileForm, setFileForm] = useState(EMPTY_FILE_FORM);
  const [csvForm, setCsvForm] = useState(EMPTY_CSV_FORM);
  // Which of the three forms is mid-request, if any -- null means none.
  // A string ("fetch"/"file"/"csv"), not three booleans, so the other
  // two forms can be disabled too (a second ingestion racing the first
  // would double the load against the same wine-index cache for no
  // benefit) without juggling three separate disabled conditions.
  const [submitting, setSubmitting] = useState(null);
  const [submitError, setSubmitError] = useState(null);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  const load = useCallback(async () => {
    setListError(false);
    try {
      const resp = await fetchCatalogScans();
      setScans(resp.data.scans);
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

  // Ticks once a second only while a request is in flight -- the only
  // feedback a 60-100+ second ingestion gets (no server-sent progress
  // exists, see api/catalog_scan.py's own module docstring), matching
  // this codebase's house style of plain text over a new widget.
  useEffect(() => {
    if (!submitting) {
      setElapsedSeconds(0);
      return undefined;
    }
    const startedAt = Date.now();
    const id = setInterval(() => {
      setElapsedSeconds(Math.round((Date.now() - startedAt) / 1000));
    }, 1000);
    return () => clearInterval(id);
  }, [submitting]);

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

  async function handleDeleteConfirmed(scanId) {
    setActionError(null);
    addPending(scanId);
    try {
      await deleteCatalogScan(scanId);
      setConfirmDeleteId(null);
      load();
    } catch (err) {
      const status = err.response?.status;
      if (status === 401 || status === 403) {
        await handleSessionDead();
      } else if (status === 404) {
        load();
      } else {
        setActionError(t("admin.catalogScan.errors.actionFailed"));
      }
    } finally {
      removePending(scanId);
    }
  }

  // Shared by all three forms: a timeout/network error (no err.response
  // at all) does NOT mean the scan failed -- the server may well still
  // be working (there is no cancellation, and no dedup on the write
  // side either, see auth_db.insert_catalog_scan), so retrying blind
  // could create a second, duplicate scan for the same auction.
  // Reloading the list instead lets the admin see whether it actually
  // landed before deciding to retry.
  async function handleSubmitError(err, kind) {
    const status = err.response?.status;
    if (status === 401 || status === 403) {
      await handleSessionDead();
      return;
    }
    if (status === undefined) {
      load();
      setSubmitError(t("admin.catalogScan.forms.timeoutNote"));
      return;
    }
    setSubmitError(
      describeError(err, t(`admin.catalogScan.errors.${kind}Failed`)),
    );
  }

  async function handleFetchSubmit(e) {
    e.preventDefault();
    setSubmitError(null);
    setSubmitting("fetch");
    try {
      const resp = await fetchCatalogFromUrl({
        house: fetchForm.house,
        auction_url_or_id: fetchForm.auctionUrlOrId,
        auction_title: fetchForm.auctionTitle,
        auction_date: fetchForm.auctionDate,
        premium_rate: Number(fetchForm.premiumRatePercent) / 100,
        label: fetchForm.label || undefined,
      });
      setFetchForm(EMPTY_FETCH_FORM);
      navigate(`/admin/catalog-scans/${resp.data.scan.id}`);
    } catch (err) {
      await handleSubmitError(err, "start");
    } finally {
      setSubmitting(null);
    }
  }

  async function handleFileSubmit(e) {
    e.preventDefault();
    setSubmitError(null);
    setSubmitting("file");
    try {
      const resp = await uploadCatalogFile({
        house: fileForm.house,
        premiumRate: Number(fileForm.premiumRatePercent) / 100,
        auctionTitle: fileForm.auctionTitle,
        auctionDate: fileForm.auctionDate,
        label: fileForm.label || undefined,
        file: fileForm.file,
      });
      setFileForm(EMPTY_FILE_FORM);
      navigate(`/admin/catalog-scans/${resp.data.scan.id}`);
    } catch (err) {
      await handleSubmitError(err, "start");
    } finally {
      setSubmitting(null);
    }
  }

  async function handleCsvSubmit(e) {
    e.preventDefault();
    setSubmitError(null);
    setSubmitting("csv");
    try {
      const csvText = await csvForm.file.text();
      const resp = await uploadCatalogCsv({
        houseName: csvForm.houseName,
        premiumRate: Number(csvForm.premiumRatePercent) / 100,
        auctionTitle: csvForm.auctionTitle,
        auctionDate: csvForm.auctionDate,
        label: csvForm.label || undefined,
        csvText,
      });
      setCsvForm(EMPTY_CSV_FORM);
      navigate(`/admin/catalog-scans/${resp.data.scan.id}`);
    } catch (err) {
      await handleSubmitError(err, "start");
    } finally {
      setSubmitting(null);
    }
  }

  const anySubmitting = submitting !== null;

  return (
    <AdminGate user={user} loading={loading}>
      <div className="admin-catalog-scan">
        <h2 className="auth-title">{t("admin.catalogScan.title")}</h2>
        <p className="admin-catalog-scan-intro">
          {t("admin.catalogScan.intro")}
        </p>

        <div className="admin-catalog-scan-forms">
          <form
            className="admin-catalog-scan-form"
            onSubmit={handleFetchSubmit}
          >
            <h3>{t("admin.catalogScan.forms.fetchTitle")}</h3>
            <p className="admin-catalog-scan-form-hint">
              {t("admin.catalogScan.forms.fetchHint")}
            </p>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-fetch-house">
                {t("admin.catalogScan.forms.houseLabel")}
              </label>
              <select
                id="cs-fetch-house"
                value={fetchForm.house}
                disabled={anySubmitting}
                onChange={(e) =>
                  setFetchForm((f) => ({ ...f, house: e.target.value }))
                }
              >
                {FETCH_HOUSES.map((house) => (
                  <option key={house} value={house}>
                    {house}
                  </option>
                ))}
              </select>
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-fetch-auction">
                {t("admin.catalogScan.forms.auctionIdLabel")}
              </label>
              <input
                id="cs-fetch-auction"
                type="text"
                required
                disabled={anySubmitting}
                value={fetchForm.auctionUrlOrId}
                onChange={(e) =>
                  setFetchForm((f) => ({
                    ...f,
                    auctionUrlOrId: e.target.value,
                  }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-fetch-title">
                {t("admin.catalogScan.forms.auctionTitleLabel")}
              </label>
              <input
                id="cs-fetch-title"
                type="text"
                required
                disabled={anySubmitting}
                value={fetchForm.auctionTitle}
                onChange={(e) =>
                  setFetchForm((f) => ({ ...f, auctionTitle: e.target.value }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-fetch-date">
                {t("admin.catalogScan.forms.auctionDateLabel")}
              </label>
              <input
                id="cs-fetch-date"
                type="date"
                required
                disabled={anySubmitting}
                value={fetchForm.auctionDate}
                onChange={(e) =>
                  setFetchForm((f) => ({ ...f, auctionDate: e.target.value }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-fetch-premium">
                {t("admin.catalogScan.forms.premiumRateLabel")}
              </label>
              <input
                id="cs-fetch-premium"
                type="number"
                min="0"
                max="100"
                step="0.1"
                required
                disabled={anySubmitting}
                value={fetchForm.premiumRatePercent}
                onChange={(e) =>
                  setFetchForm((f) => ({
                    ...f,
                    premiumRatePercent: e.target.value,
                  }))
                }
              />
              <span className="admin-catalog-scan-form-hint">
                {t("admin.catalogScan.forms.premiumRateHint")}
              </span>
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-fetch-label">
                {t("admin.catalogScan.forms.labelLabel")}
              </label>
              <input
                id="cs-fetch-label"
                type="text"
                disabled={anySubmitting}
                value={fetchForm.label}
                onChange={(e) =>
                  setFetchForm((f) => ({ ...f, label: e.target.value }))
                }
              />
            </div>
            <button
              type="submit"
              className="admin-action-button"
              disabled={anySubmitting}
            >
              {submitting === "fetch"
                ? t("admin.catalogScan.forms.submitting", {
                    elapsed: elapsedSeconds,
                  })
                : t("admin.catalogScan.forms.submitButton")}
            </button>
          </form>

          <form className="admin-catalog-scan-form" onSubmit={handleFileSubmit}>
            <h3>{t("admin.catalogScan.forms.fileTitle")}</h3>
            <p className="admin-catalog-scan-form-hint">
              {t("admin.catalogScan.forms.fileHint")}
            </p>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-file-house">
                {t("admin.catalogScan.forms.houseLabel")}
              </label>
              <select
                id="cs-file-house"
                value={fileForm.house}
                disabled={anySubmitting}
                onChange={(e) =>
                  setFileForm((f) => ({ ...f, house: e.target.value }))
                }
              >
                {FILE_HOUSES.map((house) => (
                  <option key={house} value={house}>
                    {house}
                  </option>
                ))}
              </select>
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-file-input">
                {t("admin.catalogScan.forms.fileLabel")}
              </label>
              <input
                id="cs-file-input"
                type="file"
                accept="application/pdf"
                required
                disabled={anySubmitting}
                onChange={(e) =>
                  setFileForm((f) => ({
                    ...f,
                    file: e.target.files[0] ?? null,
                  }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-file-title">
                {t("admin.catalogScan.forms.auctionTitleLabel")}
              </label>
              <input
                id="cs-file-title"
                type="text"
                required
                disabled={anySubmitting}
                value={fileForm.auctionTitle}
                onChange={(e) =>
                  setFileForm((f) => ({ ...f, auctionTitle: e.target.value }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-file-date">
                {t("admin.catalogScan.forms.auctionDateLabel")}
              </label>
              <input
                id="cs-file-date"
                type="date"
                required
                disabled={anySubmitting}
                value={fileForm.auctionDate}
                onChange={(e) =>
                  setFileForm((f) => ({ ...f, auctionDate: e.target.value }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-file-premium">
                {t("admin.catalogScan.forms.premiumRateLabel")}
              </label>
              <input
                id="cs-file-premium"
                type="number"
                min="0"
                max="100"
                step="0.1"
                required
                disabled={anySubmitting}
                value={fileForm.premiumRatePercent}
                onChange={(e) =>
                  setFileForm((f) => ({
                    ...f,
                    premiumRatePercent: e.target.value,
                  }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-file-label">
                {t("admin.catalogScan.forms.labelLabel")}
              </label>
              <input
                id="cs-file-label"
                type="text"
                disabled={anySubmitting}
                value={fileForm.label}
                onChange={(e) =>
                  setFileForm((f) => ({ ...f, label: e.target.value }))
                }
              />
            </div>
            <button
              type="submit"
              className="admin-action-button"
              disabled={anySubmitting}
            >
              {submitting === "file"
                ? t("admin.catalogScan.forms.submitting", {
                    elapsed: elapsedSeconds,
                  })
                : t("admin.catalogScan.forms.submitButton")}
            </button>
          </form>

          <form className="admin-catalog-scan-form" onSubmit={handleCsvSubmit}>
            <h3>{t("admin.catalogScan.forms.csvTitle")}</h3>
            <p className="admin-catalog-scan-form-hint">
              {t("admin.catalogScan.forms.csvHint")}
            </p>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-csv-house">
                {t("admin.catalogScan.forms.houseNameLabel")}
              </label>
              <input
                id="cs-csv-house"
                type="text"
                required
                disabled={anySubmitting}
                value={csvForm.houseName}
                onChange={(e) =>
                  setCsvForm((f) => ({ ...f, houseName: e.target.value }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-csv-input">
                {t("admin.catalogScan.forms.fileLabel")}
              </label>
              <input
                id="cs-csv-input"
                type="file"
                accept=".csv,text/csv"
                required
                disabled={anySubmitting}
                onChange={(e) =>
                  setCsvForm((f) => ({
                    ...f,
                    file: e.target.files[0] ?? null,
                  }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-csv-title">
                {t("admin.catalogScan.forms.auctionTitleLabel")}
              </label>
              <input
                id="cs-csv-title"
                type="text"
                required
                disabled={anySubmitting}
                value={csvForm.auctionTitle}
                onChange={(e) =>
                  setCsvForm((f) => ({ ...f, auctionTitle: e.target.value }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-csv-date">
                {t("admin.catalogScan.forms.auctionDateLabel")}
              </label>
              <input
                id="cs-csv-date"
                type="date"
                required
                disabled={anySubmitting}
                value={csvForm.auctionDate}
                onChange={(e) =>
                  setCsvForm((f) => ({ ...f, auctionDate: e.target.value }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-csv-premium">
                {t("admin.catalogScan.forms.premiumRateLabel")}
              </label>
              <input
                id="cs-csv-premium"
                type="number"
                min="0"
                max="100"
                step="0.1"
                required
                disabled={anySubmitting}
                value={csvForm.premiumRatePercent}
                onChange={(e) =>
                  setCsvForm((f) => ({
                    ...f,
                    premiumRatePercent: e.target.value,
                  }))
                }
              />
            </div>
            <div className="admin-catalog-scan-field">
              <label htmlFor="cs-csv-label">
                {t("admin.catalogScan.forms.labelLabel")}
              </label>
              <input
                id="cs-csv-label"
                type="text"
                disabled={anySubmitting}
                value={csvForm.label}
                onChange={(e) =>
                  setCsvForm((f) => ({ ...f, label: e.target.value }))
                }
              />
            </div>
            <button
              type="submit"
              className="admin-action-button"
              disabled={anySubmitting}
            >
              {submitting === "csv"
                ? t("admin.catalogScan.forms.submitting", {
                    elapsed: elapsedSeconds,
                  })
                : t("admin.catalogScan.forms.submitButton")}
            </button>
          </form>
        </div>

        {submitError && <p className="auth-error">{submitError}</p>}

        <h3>{t("admin.catalogScan.list.title")}</h3>
        {listError && (
          <p className="auth-error">
            {t("admin.catalogScan.errors.loadFailed")}
          </p>
        )}
        {actionError && <p className="auth-error">{actionError}</p>}
        {scans.length === 0 && !listError ? (
          <p className="profile-meta">{t("admin.catalogScan.list.empty")}</p>
        ) : (
          <table className="admin-users-table">
            <thead>
              <tr>
                <th>{t("admin.catalogScan.list.columns.label")}</th>
                <th>{t("admin.catalogScan.list.columns.house")}</th>
                <th>{t("admin.catalogScan.list.columns.source")}</th>
                <th>{t("admin.catalogScan.list.columns.auction")}</th>
                <th>{t("admin.catalogScan.list.columns.rowCount")}</th>
                <th>{t("admin.catalogScan.list.columns.matched")}</th>
                <th>{t("admin.catalogScan.list.columns.needsReview")}</th>
                <th>{t("admin.catalogScan.list.columns.uploadedAt")}</th>
                <th>{t("admin.catalogScan.list.columns.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {scans.map((scan) => (
                <tr key={scan.id}>
                  <td>{scan.label}</td>
                  <td>{scan.house_name}</td>
                  <td>
                    {t(`admin.catalogScan.list.sourceLabels.${scan.source}`)}
                  </td>
                  <td>
                    {scan.auction_title} ({scan.auction_date})
                  </td>
                  <td>{scan.row_count}</td>
                  <td>{scan.matched_count}</td>
                  <td>{scan.needs_review_count}</td>
                  <td>{formatTimestamp(scan.uploaded_at, i18n.language)}</td>
                  <td className="admin-user-actions">
                    <button
                      type="button"
                      className="admin-action-button"
                      onClick={() =>
                        navigate(`/admin/catalog-scans/${scan.id}`)
                      }
                    >
                      {t("admin.catalogScan.list.viewButton")}
                    </button>
                    {confirmDeleteId === scan.id ? (
                      <>
                        <span className="admin-confirm-text">
                          {t("admin.catalogScan.list.confirmDelete")}
                        </span>
                        <button
                          type="button"
                          className="admin-action-button admin-action-danger"
                          disabled={pendingIds.has(scan.id)}
                          onClick={() => handleDeleteConfirmed(scan.id)}
                        >
                          {t("admin.catalogScan.list.confirmDeleteButton")}
                        </button>
                        <button
                          type="button"
                          className="admin-action-button"
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          {t("admin.catalogScan.list.cancelButton")}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="admin-action-button admin-action-danger"
                        disabled={pendingIds.has(scan.id)}
                        onClick={() => setConfirmDeleteId(scan.id)}
                      >
                        {t("admin.catalogScan.list.deleteButton")}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </AdminGate>
  );
}
