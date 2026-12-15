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
