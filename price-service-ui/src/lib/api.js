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

export function fetchPrices(wineId, vintage) {
  return axios.get(`${API_BASE}/wines/${wineId}/prices`, {
    params: vintage == null ? {} : { vintage },
    timeout: TIMEOUT_MS,
  });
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

// Phase 3d "Admin-Dashboard/Import-Trigger": admin-only, same
// session-cookie auth as the rest of /v1/admin/*.
export function fetchDashboard() {
  return axios.get(`${API_BASE}/admin/dashboard`, {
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
