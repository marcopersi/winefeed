import axios from "axios";

// Senior-review finding: no request had a timeout, so a hung backend (e.g.
// the external drive holding the DB asleep) left the UI stuck forever with
// no feedback. axios.get (not an axios.create() instance) stays the call
// site so existing tests that mock axios.get directly keep working.
const TIMEOUT_MS = 8000;

// Phase 1 "Fundament": the backend's endpoints now live under a versioned
// /v1 prefix (see api/main.py) so a future breaking contract change can run
// /v1 and /v2 side by side. The UI is the only consumer (see
// docs/data-api-security-plan.md's D3), so this is a straight cutover, not
// an alias.
const API_BASE = "/v1";

export function searchWines(query, n = 20) {
  return axios.get(`${API_BASE}/search`, {
    params: { q: query, n },
    timeout: TIMEOUT_MS,
  });
}

// Backlog Ticket 2 "Turnstile" (2026-12-26): a caller whose /search
// session-gate budget is exhausted (api/turnstile.py) gets a 428 with
// `{"detail": {"code": "turnstile_required", "site_key": ...}}` instead
// of results -- SearchPanel.jsx renders the widget using that site_key
// and, once solved, posts the token here. A successful call resets the
// backend's own window (see turnstile.py's `clear`), not a permanent
// bypass -- SearchPanel.jsx simply retries the same search afterward.
export function verifyTurnstile(token) {
  return axios.post(
    `${API_BASE}/turnstile/verify`,
    { token },
    {
      timeout: TIMEOUT_MS,
    },
  );
}

export function fetchPrices(wineId, vintage) {
  return axios.get(`${API_BASE}/wines/${wineId}/prices`, {
    params: vintage == null ? {} : { vintage },
    timeout: TIMEOUT_MS,
  });
}

// Stufe 4.3 (docs/data-api-security-plan.md): the backend tiers this
// response by who's asking -- "lot" (admin) returns raw `prices`,
// anything else ("week"/"quarter") returns `aggregated_prices`, never
// both. Normalizing both shapes into one point shape here, instead of
// branching in every chart component, means PriceChart.jsx/
// ForecastChart.jsx need almost no changes: they already treat a point
// as `{lot_date, price, currency, provider, location}` today, and an
// aggregated point just adds `low`/`high`/`n_obs`/`period_label` (used
// by the tooltip, see PriceChart.jsx's HistoryTooltipBody) while
// leaving provider/location `null` -- already handled today, since a
// real lot can have a null provider/location too.
export function normalizePricePoints(data) {
  if (data.granularity === "lot") {
    return data.prices;
  }
  return data.aggregated_prices.map((a) => ({
    lot_date: a.period_start,
    period_label: a.period_label,
    price: a.median_price,
    currency: a.currency,
    provider: null,
    location: null,
    low: a.low,
    high: a.high,
    n_obs: a.n_obs,
  }));
}

export function fetchVintages(wineId) {
  return axios.get(`${API_BASE}/wines/${wineId}/vintages`, {
    timeout: TIMEOUT_MS,
  });
}

export function fetchForecast(wineId, vintage) {
  return axios.get(`${API_BASE}/wines/${wineId}/forecast`, {
    params: vintage == null ? {} : { vintage },
    timeout: TIMEOUT_MS,
  });
}

export function fetchTopWines(n = 10) {
  return axios.get(`${API_BASE}/wines/top`, {
    params: { n },
    timeout: TIMEOUT_MS,
  });
}

export function fetchStats() {
  return axios.get(`${API_BASE}/stats`, {
    timeout: TIMEOUT_MS,
  });
}

// Phase 2 "Auth-Fundament": the backend identifies a request via an
// HttpOnly session cookie (docs/data-api-security-plan.md D3), not a
// bearer token the JS layer could read/attach itself -- `withCredentials`
// is what makes the browser send that cookie along, and accept the
// Set-Cookie response from register/login.
export function register(email, password, tosAccepted) {
  return axios.post(
    `${API_BASE}/auth/register`,
    { email, password, tos_accepted: tosAccepted },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

export function login(email, password) {
  return axios.post(
    `${API_BASE}/auth/login`,
    { email, password },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

export function logout() {
  return axios.post(`${API_BASE}/auth/logout`, null, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

export function fetchMe() {
  return axios.get(`${API_BASE}/auth/me`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

export function updatePassword(currentPassword, newPassword) {
  return axios.patch(
    `${API_BASE}/auth/me`,
    { current_password: currentPassword, new_password: newPassword },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

// Public, unauthenticated -- no withCredentials needed, unlike the rest of
// /auth/*: a prospective user reads this *before* registering.
export function fetchTos() {
  return axios.get(`${API_BASE}/auth/tos`, { timeout: TIMEOUT_MS });
}

// Phase 3a "Admin-Fundament": admin-only, same session-cookie auth as the
// rest of /auth/* (withCredentials), enforced server-side by
// require_admin on the whole /v1/admin router.
export function fetchAdminUsers() {
  return axios.get(`${API_BASE}/admin/users`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

// A single PATCH, not a lockUser()/unlockUser() pair -- mirrors
// api/admin.py's one route for both directions (PATCH is always
// CORS-preflighted, which a body-less POST would not be).
export function setUserLocked(userId, locked) {
  return axios.patch(
    `${API_BASE}/admin/users/${userId}`,
    { is_locked: locked },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

export function deleteUser(userId) {
  return axios.delete(`${API_BASE}/admin/users/${userId}`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

// Phase 3b "MFA/TOTP": login()'s second step for an MFA-enabled account --
// `pendingToken` comes from login()'s mfa_required response body, not a
// cookie (no session exists yet at that point).
export function verifyMfaLogin(pendingToken, code) {
  return axios.post(
    `${API_BASE}/auth/mfa/verify`,
    { pending_token: pendingToken, code },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

export function enrollMfaStart(currentPassword) {
  return axios.post(
    `${API_BASE}/auth/mfa/enroll/start`,
    { current_password: currentPassword },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

export function enrollMfaVerify(code) {
  return axios.post(
    `${API_BASE}/auth/mfa/enroll/verify`,
    { code },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

export function disableMfa(currentPassword, code) {
  return axios.post(
    `${API_BASE}/auth/mfa/disable`,
    { current_password: currentPassword, code },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

export function regenerateBackupCodes(code) {
  return axios.post(
    `${API_BASE}/auth/mfa/backup-codes/regenerate`,
    { code },
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

// Phase 3c "Search-Log/Aktivitätshistorie/Admin-Aktions-Log": admin-only,
// same session-cookie auth as the rest of /v1/admin/*.
export function fetchUserSessions(userId) {
  return axios.get(`${API_BASE}/admin/users/${userId}/sessions`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

export function fetchSearchLog(limit = 50, offset = 0) {
  return axios.get(`${API_BASE}/admin/search-log`, {
    params: { limit, offset },
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

export function fetchAuditLog(limit = 50, offset = 0) {
  return axios.get(`${API_BASE}/admin/audit-log`, {
    params: { limit, offset },
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

// Stufe 3.5 "Teergrube"/Backlog-Ticket 4 (Monitoring): who got
// throttled, where, how long.
export function fetchTarpitLog(limit = 50, offset = 0) {
  return axios.get(`${API_BASE}/admin/tarpit-log`, {
    params: { limit, offset },
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

// Backlog Ticket 2 "Honeypots" (2026-12-24): who hit the invisible
// bait link, where, when.
export function fetchHoneypotLog(limit = 50, offset = 0) {
  return axios.get(`${API_BASE}/admin/honeypot-log`, {
    params: { limit, offset },
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

// Backlog Ticket 4 (Monitoring): search_log + tarpit_hits rolled up
// per subnet over a time window -- see AdminActivityBySubnet.jsx.
export function fetchActivityBySubnet(hours = 24, topN = 50) {
  return axios.get(`${API_BASE}/admin/activity-by-subnet`, {
    params: { hours, top_n: topN },
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

// Phase 3d "Admin-Dashboard/Import-Trigger": admin-only, same
// session-cookie auth as the rest of /v1/admin/*.
export function fetchDashboard() {
  return axios.get(`${API_BASE}/admin/dashboard`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

// Backlog Ticket 7 "Live-Besucherzähler" (2026-12-23): separate, cheap
// endpoint from fetchDashboard above -- meant to be polled every few
// seconds for a "live" feel, unlike the dashboard's own real DB counts.
export function fetchActiveVisitors() {
  return axios.get(`${API_BASE}/admin/active-visitors`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

// DELIBERATE CSRF defense, not dead code -- do not "simplify" this away.
// The server decides what it dispatches (always ingest.yml@master), so
// this body carries no information the backend reads; it exists purely
// to make axios set a `Content-Type: application/json` header, which is
// NOT a CORS "simple" content type. Unlike admin.py's PATCH/DELETE
// routes (always browser-preflighted by HTTP method alone), a body-less
// POST here would skip the preflight entirely and rely on SameSite=Lax
// alone -- the one exception among /v1/admin/*'s write endpoints to the
// "CORS allowlist + SameSite=Lax together" convention documented in
// docs/data-api-security-plan.md's STRIDE row for this endpoint.
// Replacing this with `axios.post(url, null, ...)` or `axios.post(url)`
// would silently drop that preflight.
const _FORCE_PREFLIGHT_BODY = {};

export function triggerImport() {
  // A longer timeout than the module default, since this round-trips to
  // the GitHub Actions API, not just the local auth DB.
  return axios.post(`${API_BASE}/admin/import/trigger`, _FORCE_PREFLIGHT_BODY, {
    timeout: 15000,
    withCredentials: true,
  });
}

// ---------------------------------------------------------------------
// Phase 4a "Katalog-Scanner"
// ---------------------------------------------------------------------

// A real catalog fetch (api/catalog_scan.py) can take 60-100+ seconds
// end to end (confirmed against the real Steinfels API: ~85s for a
// 3045-lot auction, cold) -- every other call in this file talks only
// to the local auth/price DB and keeps the short module default.
const CATALOG_SCAN_INGEST_TIMEOUT_MS = 300000;

// Trailing slash matters: FastAPI 307-redirects a GET without it, which
// the Vite dev-proxy does not reliably follow the same way a browser
// hitting the real deployed origin would -- always call the exact path
// the router registers (api/catalog_scan.py: `@router.get("/")`).
export function fetchCatalogScans() {
  return axios.get(`${API_BASE}/admin/catalog-scans/`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

export function fetchCatalogScan(scanId) {
  return axios.get(`${API_BASE}/admin/catalog-scans/${scanId}`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

export function deleteCatalogScan(scanId) {
  return axios.delete(`${API_BASE}/admin/catalog-scans/${scanId}`, {
    timeout: TIMEOUT_MS,
    withCredentials: true,
  });
}

export function patchCatalogScanLot(scanId, lotId, body) {
  return axios.patch(
    `${API_BASE}/admin/catalog-scans/${scanId}/lots/${lotId}`,
    body,
    { timeout: TIMEOUT_MS, withCredentials: true },
  );
}

// body: { house, auction_url_or_id, auction_title, auction_date,
// premium_rate, label? } -- field names match CatalogScanFetchRequest
// (api/schemas.py) verbatim, this is sent as a plain JSON body.
export function fetchCatalogFromUrl(body) {
  return axios.post(`${API_BASE}/admin/catalog-scans/fetch`, body, {
    timeout: CATALOG_SCAN_INGEST_TIMEOUT_MS,
    withCredentials: true,
  });
}

export function uploadCatalogFile({
  house,
  premiumRate,
  auctionTitle,
  auctionDate,
  label,
  file,
}) {
  const form = new FormData();
  form.append("house", house);
  form.append("premium_rate", premiumRate);
  form.append("auction_title", auctionTitle);
  form.append("auction_date", auctionDate);
  if (label) form.append("label", label);
  form.append("file", file);
  // No explicit Content-Type here -- the browser must set the
  // multipart boundary itself from the FormData instance. Setting
  // "multipart/form-data" manually would omit that boundary and the
  // server could not parse the body at all.
  //
  // DELIBERATE CSRF defense, not dead code -- unlike triggerImport's
  // _FORCE_PREFLIGHT_BODY above, the server (catalog_scan.py's
  // upload_catalog_file) ACTUALLY CHECKS this header's value, and
  // rejects its absence with 400. That check -- not this line -- is
  // what makes the defense real: a forged request is never built with
  // this file's code, so a header only WE add protects nothing by
  // itself (a header-less or custom-value request from an attacker's
  // own script would sail through a check that only lived here). With
  // the server-side check in place, a request missing the header (a
  // plain cross-site <form>, which cannot set custom headers at all,
  // or a hostile fetch()/XHR that doesn't bother) is refused outright;
  // a request that DOES include it becomes CORS non-simple, so the
  // browser preflights it, and the CORS origin allowlist (main.py)
  // then blocks the actual request for any disallowed origin --
  // including a same-SITE-but-different-origin one that SameSite=Lax
  // alone would not stop.
  return axios.post(`${API_BASE}/admin/catalog-scans/upload-file`, form, {
    timeout: CATALOG_SCAN_INGEST_TIMEOUT_MS,
    withCredentials: true,
    headers: { "X-Requested-With": "XMLHttpRequest" },
  });
}

// api/catalog_scan.py's CSV fallback takes house/auction_title/
// auction_date/premium_rate/label as QUERY params (not JSON, not form
// fields) and the CSV text itself as a raw text/csv body -- matches
// csv_upload.py's own convention (a raw text/csv body deliberately
// forces a CORS preflight, the same CSRF defense admin.py's PATCH
// endpoints rely on, see csv_upload.py's own module docstring).
export function uploadCatalogCsv({
  houseName,
  premiumRate,
  auctionTitle,
  auctionDate,
  label,
  csvText,
}) {
  return axios.post(`${API_BASE}/admin/catalog-scans/upload`, csvText, {
    params: {
      house_name: houseName,
      auction_title: auctionTitle,
      auction_date: auctionDate,
      premium_rate: premiumRate,
      ...(label ? { label } : {}),
    },
    headers: { "Content-Type": "text/csv" },
    timeout: CATALOG_SCAN_INGEST_TIMEOUT_MS,
    withCredentials: true,
  });
}
