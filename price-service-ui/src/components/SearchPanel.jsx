import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  fetchForecast,
  fetchPrices,
  fetchVintages,
  normalizePricePoints,
  searchWines,
  verifyTurnstile,
} from "../lib/api.js";
import ForecastChart from "./ForecastChart.jsx";
import PriceChart, { vintageSeriesColor } from "./PriceChart.jsx";
import TurnstileWidget from "./TurnstileWidget.jsx";

// Matches PriceChart.jsx's SERIES_COLOR_VARS length -- a 5th chip would
// reuse the 1st color and look like the same line, not a genuinely
// additional one.
const MAX_SELECTED_VINTAGES = 4;

// Persisted across sessions (not per-wine) -- a user who doesn't want
// forecasts sets that once, not once per wine they look up.
const FORECAST_ENABLED_KEY = "winefeed.forecastEnabled";

function loadForecastEnabled() {
  try {
    return localStorage.getItem(FORECAST_ENABLED_KEY) !== "false";
  } catch {
    // Private-browsing/storage-disabled: default to on, same as a first
    // visit with no stored preference at all.
    return true;
  }
}

function SearchIcon() {
  return (
    <svg
      className="search-icon"
      width="18"
      height="18"
      viewBox="0 0 18 18"
      fill="none"
      aria-hidden="true"
    >
      <circle cx="8" cy="8" r="6" stroke="currentColor" strokeWidth="1.6" />
      <path
        d="M16 16L12.8 12.8"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

export default function SearchPanel({ selectedWine, onSelectWine }) {
  const { t } = useTranslation();
  // Both horizons are wired up: the backend (price_forecasts /
  // calibrate.py) already serves each density_class its own
  // forecast/INSUFFICIENT_DATA decision per horizon, and ForecastChart's
  // own INSUFFICIENT_DATA handling already renders that correctly either
  // way -- so no UI-side gate is needed to keep "next" hidden for the
  // classes it still doesn't cover. "next" used to be hidden entirely
  // here because it failed its held-out coverage band in EVERY density
  // class; as of the 2026-11-22 review-fix recalibration it passes for
  // "10+" (see docs/forecast-calibration-report.md), so it is now shown
  // too -- listed second (not first) since "12m" covers every density
  // class and "next" still only covers one of the five, so the horizon
  // that actually has an estimate for most wines leads. `tick` is the
  // chart's own x-axis category label for that horizon's point.
  // ForecastChart looks up its own prose (tooltip/extrapolation/missing
  // sentences) by `key` under `forecast.horizon.<key>.*` directly -- no
  // `label` field here, since a bare noun-phrase label can't be spliced
  // into a grammatical DE/IT/FR sentence (e.g. "für {label}" needs an
  // article the label doesn't carry). Lives inside the component (not a
  // module-level constant) since `tick` needs t(). Memoized on `t` alone
  // (react-i18next's `t` reference itself changes on language change,
  // verified empirically -- see App.jsx's TABS) -- a fresh array per
  // render would defeat any reference-identity memoization added
  // downstream later (review finding).
  const FORECAST_HORIZONS = useMemo(
    () => [
      { key: "12m", tick: t("forecast.horizon.12m.tick") },
      { key: "next", tick: t("forecast.horizon.next.tick") },
    ],
    [t],
  );
  const [query, setQuery] = useState(selectedWine?.canonical_name ?? "");
  const [results, setResults] = useState([]);
  const [searchError, setSearchError] = useState(false);
  // Backlog Ticket 2 "Turnstile" (2026-12-26): set once api/turnstile.py
  // answers /search with 428 (anonymous session-gate budget exhausted)
  // -- `{ siteKey }` while the widget is showing, `null` otherwise. The
  // search effect below checks this BEFORE firing (not just on error):
  // a Turnstile token is single-use, so a caller must stop generating
  // more /search calls the instant it's gated, not keep retrying with
  // the same exhausted budget until the user happens to solve it.
  const [turnstileChallenge, setTurnstileChallenge] = useState(null);
  // `advisor()` finding (2026-12-26): a failed POST /turnstile/verify
  // (wrong/expired token, 429, or a fail-closed 503) must NOT leave the
  // real Cloudflare widget on screen -- it already shows its own
  // "Success" state for the token it just spent, so re-displaying it
  // unchanged would look fine while being unusable (that exact token
  // can never clear the gate again). `turnstileError` true means
  // "show the retry control, not the widget" below; `handleTurnstile
  // Retry` is the only thing that un-sets it and remounts a fresh
  // widget (via TurnstileWidget's `key`) -- never automatic, see that
  // component's own docstring on why an auto-retry loop is a real risk
  // here (a Managed widget can re-solve with no user interaction at
  // all).
  const [turnstileError, setTurnstileError] = useState(false);
  const [turnstileRetryKey, setTurnstileRetryKey] = useState(0);
  const [vintages, setVintages] = useState([]);
  // selectedVintages: the vintage(s) the USER picked via the chips, an
  // additive/multi-select filter (empty = "let the backend default" --
  // the dropdown's old single-pick behavior, unchanged). resolvedVintage:
  // the vintage the backend actually used for the DEFAULT-pick prices
  // response (only meaningful while selectedVintages is empty). Kept
  // separate (review finding, carried over from the single-select
  // dropdown this replaces) so that adopting the backend's default into
  // state doesn't itself change the prices-fetch effect's dependency and
  // fire a second, redundant request for the series already on screen.
  const [selectedVintages, setSelectedVintages] = useState([]);
  const [resolvedVintage, setResolvedVintage] = useState(null);
  // Keyed by vintage -- api/routes.py's /prices never mixes two
  // vintages into one series (a vintage is a genuinely different
  // product), so overlaying more than one chip's worth of history means
  // fetching and keeping each vintage's own array, never merging them.
  const [pricesByVintage, setPricesByVintage] = useState({});
  // Stufe 4.3: same for every vintage in one fetch cycle (it depends on
  // who's asking, not on which vintage) -- kept so the UI can show an
  // honest "this chart is aggregated, not your exact lot" note instead
  // of silently serving coarser data with no explanation.
  const [pricesGranularity, setPricesGranularity] = useState("lot");
  const [pricesError, setPricesError] = useState(false);
  // Review finding: clearing prices for an in-flight request (wine
  // switch or vintage switch) left PriceChart's own "No price history
  // found for this wine yet" empty-state showing while a request was
  // merely pending, not actually empty -- misleading for as long as the
  // request takes (up to the full axios timeout on a slow backend).
  // Tracked here instead so that state can be told apart from "actually
  // empty".
  const [pricesLoading, setPricesLoading] = useState(!!selectedWine);
  // The chips' active set: the user's own pick(s) once made, otherwise
  // whatever the backend resolved for the open default series. Sorted
  // ascending so its order always matches PriceChart's own line/legend
  // order (and so a chip's color index -- vintageSeriesColor() --
  // matches the line it toggles).
  const activeVintages = useMemo(() => {
    if (selectedVintages.length > 0) {
      return [...selectedVintages].sort((a, b) => a - b);
    }
    return resolvedVintage != null ? [resolvedVintage] : [];
  }, [selectedVintages, resolvedVintage]);
  // A forecast is per (wine, ONE vintage) by design (api/routes.py) --
  // with more than one vintage overlaid on the price chart there is no
  // single series left to forecast from, so it's skipped outright
  // rather than silently picking one of the selected vintages for the
  // user.
  const forecastSkippedForMultipleVintages = selectedVintages.length > 1;
  const forecastVintage =
    selectedVintages.length === 1 ? selectedVintages[0] : null;
  // Keyed by horizon ("next"/"12m", FORECAST_HORIZONS' own keys) --
  // one request (`fetchForecast`) returns both, so one loading/error
  // pair below covers both charts.
  const [forecasts, setForecasts] = useState({});
  const [forecastLoading, setForecastLoading] = useState(!!selectedWine);
  // Kept apart from `forecasts[key] === undefined` (review finding):
  // that also means "the backend itself returned INSUFFICIENT_DATA", a
  // real answer ForecastChart should show as-is, not the same request-
  // failed state as a timeout/503 that never got an answer at all.
  const [forecastError, setForecastError] = useState(false);
  // "network": axios never got a response at all (timeout/offline/CORS --
  // retrying might help). "server": the backend answered with an error
  // status (retrying won't help until the backend itself is fixed). Told
  // apart so the message says which -- the live-site complaint behind
  // this whole PR was exactly "it just says 'couldn't load', no reason".
  const [forecastErrorKind, setForecastErrorKind] = useState(null);
  // User-level, persisted across wines/sessions (not reset on wine
  // change below) -- someone who doesn't want forecasts says so once.
  const [forecastEnabled, setForecastEnabled] = useState(loadForecastEnabled);

  function toggleForecastEnabled() {
    setForecastEnabled((prev) => {
      const next = !prev;
      if (next) {
        // Turning it back on: the previous (disabled) render already
        // committed `forecastLoading: false` -- without setting it here
        // too, the very next render would briefly show ForecastChart's
        // own "not enough data" empty state (forecasts is still {} from
        // being disabled) before the effect below gets a chance to set
        // `forecastLoading: true` itself.
        setForecastLoading(true);
      }
      try {
        localStorage.setItem(FORECAST_ENABLED_KEY, String(next));
      } catch {
        // Private-browsing/storage-disabled: the toggle still works for
        // the rest of this session, it just won't persist.
      }
      return next;
    });
  }

  // Resets `turnstileChallenge` on success, which is what makes the
  // search effect above replay the user's still-current query (same
  // `query`/`selectedWine` it already depends on, just a cleared gate
  // now) -- no separate "retry" state needed for the success path. A
  // verify-call failure (wrong/expired token, 429, a fail-closed 503)
  // sets `turnstileError` instead -- the render below swaps the
  // (now-spent, "Success"-looking) widget for an explicit retry
  // control rather than leaving it on screen unusable (see
  // `turnstileError`'s own declaration above).
  async function handleTurnstileVerified(token) {
    try {
      await verifyTurnstile(token);
      setTurnstileError(false);
      setTurnstileChallenge(null);
    } catch (error) {
      console.error("turnstile verify error:", error);
      setTurnstileError(true);
    }
  }

  // The only thing that remounts TurnstileWidget after an error (its
  // `key` prop below) -- user-initiated on purpose, never automatic
  // (see `turnstileError`'s own declaration above for why).
  function handleTurnstileRetry() {
    setTurnstileError(false);
    setTurnstileRetryKey((key) => key + 1);
  }

  // Cross-tab navigation: the leaderboard can hand us a wine to open here.
  useEffect(() => {
    if (selectedWine) {
      setQuery(selectedWine.canonical_name);
      setResults([]);
    }
  }, [selectedWine]);

  useEffect(() => {
    if (query.length < 2 || query === selectedWine?.canonical_name) {
      setResults([]);
      setSearchError(false);
      return undefined;
    }
    // Gated (Backlog Ticket 2 "Turnstile"): stop firing more /search
    // calls entirely until the widget clears `turnstileChallenge` --
    // retrying against an already-exhausted budget would just 428
    // again, and SearchPanel.jsx's own debounce fires on every settled
    // keystroke regardless. `turnstileChallenge` is a dependency below
    // specifically so clearing it re-runs this effect and replays the
    // query the user was last typing, with no extra state needed.
    if (turnstileChallenge) {
      return undefined;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        const resp = await searchWines(query, 20);
        if (!cancelled) {
          setResults(resp.data.results);
          setSearchError(false);
        }
      } catch (error) {
        console.error("search error:", error);
        if (cancelled) {
          return;
        }
        const detail = error.response?.data?.detail;
        if (error.response?.status === 428 &&
            detail?.code === "turnstile_required") {
          // `/code-review high` finding (2026-12-26): without this, an
          // earlier query's results stayed on screen underneath the
          // gate -- every other error branch here clears `results`
          // first, this one didn't.
          setResults([]);
          setTurnstileChallenge({ siteKey: detail.site_key });
          return;
        }
        setResults([]);
        setSearchError(true);
      }
    }, 300);
    // `cancelled` (not just clearTimeout) matters once the timer has
    // already fired: without it, a slower in-flight request for an
    // earlier keystroke could still resolve after a faster later one and
    // overwrite its results with stale data (senior-review finding).
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [query, selectedWine, turnstileChallenge]);

  // Reset immediately on every wine change -- including to a *different*
  // wine, not just to none -- so a slow or failed fetch below can't leave
  // the previous wine's chart on screen under the new wine's heading
  // (senior-review finding). This runs during render, not in an effect:
  // an effect-based reset still lets the prices-fetch effect below read
  // the stale `selectedVintages` from the previous wine in the same
  // render pass (effects run in declaration order against one render's
  // closed-over state), firing one wrong-vintage request for the new
  // wine before a later render corrects it (confirmed in review).
  // Adjusting state during render -- React's documented pattern for
  // "reset state when a prop changes" -- re-renders synchronously before
  // any effect sees the old value, so no wrong request is ever sent.
  const [resetForWineId, setResetForWineId] = useState(
    selectedWine?.wine_id ?? null,
  );
  if ((selectedWine?.wine_id ?? null) !== resetForWineId) {
    setResetForWineId(selectedWine?.wine_id ?? null);
    setPricesByVintage({});
    setPricesError(false);
    setPricesLoading(!!selectedWine);
    setVintages([]);
    setSelectedVintages([]);
    setResolvedVintage(null);
    setForecasts({});
    setForecastLoading(!!selectedWine);
  }

  useEffect(() => {
    if (!selectedWine) {
      return undefined;
    }
    let cancelled = false;
    (async () => {
      try {
        const resp = await fetchVintages(selectedWine.wine_id);
        if (!cancelled) {
          setVintages(resp.data.vintages ?? []);
        }
      } catch (error) {
        console.error("vintages error:", error);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectedWine]);

  useEffect(() => {
    if (!selectedWine) {
      return undefined;
    }
    let cancelled = false;
    setPricesLoading(true);
    (async () => {
      try {
        if (selectedVintages.length === 0) {
          const resp = await fetchPrices(selectedWine.wine_id, null);
          if (cancelled) {
            return;
          }
          // The backend defaults to the most-traded vintage when none is
          // requested; record it as `resolvedVintage` (not into
          // `selectedVintages`) so the chips show it as active without
          // this same effect re-firing a redundant second request for
          // the series that was just successfully loaded (review
          // finding, carried over from the single-select dropdown).
          const vintage = resp.data.vintage ?? null;
          setPricesByVintage(
            vintage == null
              ? {}
              : { [vintage]: normalizePricePoints(resp.data) },
          );
          setPricesGranularity(resp.data.granularity);
          setResolvedVintage(vintage);
        } else {
          // Additive/multi-select: one request per chip, each kept as
          // its own series -- never merged into one line (see
          // PriceChart.jsx's mergeSeriesByDate).
          const entries = await Promise.all(
            selectedVintages.map((vintage) =>
              fetchPrices(selectedWine.wine_id, vintage).then((resp) => [
                vintage,
                normalizePricePoints(resp.data),
                resp.data.granularity,
              ]),
            ),
          );
          if (cancelled) {
            return;
          }
          setPricesByVintage(
            Object.fromEntries(entries.map(([v, points]) => [v, points])),
          );
          if (entries.length > 0) {
            setPricesGranularity(entries[0][2]);
          }
        }
        setPricesError(false);
      } catch (error) {
        console.error("prices error:", error);
        if (!cancelled) {
          setPricesByVintage({});
          setPricesError(true);
        }
      } finally {
        if (!cancelled) {
          setPricesLoading(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectedWine, selectedVintages]);

  useEffect(() => {
    if (
      !selectedWine ||
      forecastSkippedForMultipleVintages ||
      !forecastEnabled
    ) {
      // Not "loading forever" -- there is deliberately nothing to fetch:
      // either no wine is open yet, more than one vintage is selected
      // (no single series left to forecast from), or the user switched
      // the forecast toggle off.
      setForecasts({});
      setForecastError(false);
      setForecastErrorKind(null);
      setForecastLoading(false);
      return undefined;
    }
    let cancelled = false;
    setForecastLoading(true);
    (async () => {
      try {
        const resp = await fetchForecast(selectedWine.wine_id, forecastVintage);
        if (!cancelled) {
          setForecasts(resp.data.forecasts ?? {});
          setForecastError(false);
          setForecastErrorKind(null);
        }
      } catch (error) {
        console.error("forecast error:", error);
        if (!cancelled) {
          setForecasts({});
          setForecastError(true);
          // `error.response` only exists once the server actually
          // answered (with an error status) -- its absence means axios
          // never got a response at all (timeout/offline/CORS), a
          // different failure with a different likely fix.
          setForecastErrorKind(error.response ? "server" : "network");
        }
      } finally {
        if (!cancelled) {
          setForecastLoading(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [
    selectedWine,
    forecastVintage,
    forecastSkippedForMultipleVintages,
    forecastEnabled,
  ]);

  function toggleVintage(vintage) {
    // Built from `activeVintages` (what's actually showing right now,
    // including the backend-resolved default), not `selectedVintages`
    // (what the user explicitly picked so far) -- review finding: toggling
    // a second chip while still on the implicit default dropped that
    // default vintage entirely instead of adding to it, since
    // `selectedVintages` itself was still empty at that point.
    const next = activeVintages.includes(vintage)
      ? activeVintages.filter((v) => v !== vintage)
      : activeVintages.length >= MAX_SELECTED_VINTAGES
        ? activeVintages // at the color/legend cap -- ignore the click
        : [...activeVintages, vintage];
    if (next === activeVintages) {
      return;
    }
    // Never let the chips go to zero: `forecastVintage`/`forecastSkipped
    // ForMultipleVintages` (the forecast effect's real deps) both land on
    // the same value whether `selectedVintages` is `[]` the first time or
    // `[]` again now, so the effect wouldn't rerun and `forecastLoading`
    // (set true below) would never be cleared -- review finding, a forecast
    // stuck on "loading" forever. Deselecting the only active chip is a
    // no-op instead: there must always be exactly one implicit or explicit
    // vintage showing.
    if (next.length === 0) {
      return;
    }
    // Cleared here, not in an effect: otherwise the old series (or a
    // stale error) stays on screen -- looking current -- for as long as
    // the new selection's request is in flight (review finding, carried
    // over from the single-select dropdown this replaces). `pricesLoading`
    // set here too (not left to the effect) so the UI shows "loading",
    // never a one-frame "no price history" flash, the instant a chip is
    // toggled.
    setPricesByVintage({});
    setPricesError(false);
    setPricesLoading(true);
    setForecasts({});
    setForecastError(false);
    setForecastLoading(true);
    setSelectedVintages(next);
  }

  function selectResult(result) {
    onSelectWine(result);
    setResults([]);
  }

  const priceSeries = activeVintages.map((vintage) => ({
    vintage,
    prices: pricesByVintage[vintage] ?? [],
  }));
  const totalPrices = priceSeries.reduce((n, s) => n + s.prices.length, 0);

  return (
    <div>
      <div className="search-field">
        <SearchIcon />
        <input
          type="text"
          className="search-input"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            if (selectedWine) {
              onSelectWine(null);
            }
          }}
          placeholder={t("search.placeholder")}
          autoFocus
          aria-label={t("search.ariaLabel")}
          maxLength={200}
        />
      </div>

      {turnstileChallenge ? (
        <div className="turnstile-gate">
          <p className="empty-note">{t("search.turnstile.prompt")}</p>
          {turnstileError ? (
            <>
              <p className="empty-note">{t("search.turnstile.error")}</p>
              <button type="button" onClick={handleTurnstileRetry}>
                {t("search.turnstile.retry")}
              </button>
            </>
          ) : (
            <TurnstileWidget
              key={turnstileRetryKey}
              siteKey={turnstileChallenge.siteKey}
              onVerify={handleTurnstileVerified}
              onError={() => setTurnstileError(true)}
            />
          )}
        </div>
      ) : (
        searchError && (
          <p className="empty-note">{t("search.unavailable")}</p>
        )
      )}

      {results.length > 0 && (
        <ul className="search-results">
          {results.map((r) => (
            <li
              key={r.wine_id}
              className="search-result"
              tabIndex={0}
              onClick={() => selectResult(r)}
              onKeyDown={(e) => e.key === "Enter" && selectResult(r)}
            >
              <span>
                <span className="search-result-name">{r.canonical_name}</span>
                {r.producer && (
                  <span className="search-result-meta">— {r.producer}</span>
                )}
                {r.region && (
                  <span className="search-result-meta">({r.region})</span>
                )}
              </span>
              <span className="search-result-count">
                {t("common.lots", { count: r.lot_count })}
              </span>
            </li>
          ))}
        </ul>
      )}

      {selectedWine && (
        <div className="wine-detail">
          <h2 className="wine-detail-heading">{selectedWine.canonical_name}</h2>
          <p className="wine-detail-sub">
            {[selectedWine.producer, selectedWine.region]
              .filter(Boolean)
              .join(" · ") || t("wineDetail.defaultSubtitle")}
          </p>

          {/* Chips, not a single-select dropdown -- additive/multi-select
              (user decision, 2026-12-21 UI pass): clicking more than one
              overlays each vintage as its own line on the chart below
              (PriceChart.jsx), never merged into one series. */}
          {vintages.length > 1 && (
            <div className="vintage-picker">
              <span className="vintage-picker-label" id="vintage-picker-label">
                {t("vintage.label")}
              </span>
              <div
                className="vintage-chip-row"
                role="group"
                aria-labelledby="vintage-picker-label"
              >
                {vintages.map((v) => {
                  const colorIndex = activeVintages.indexOf(v.vintage);
                  const active = colorIndex !== -1;
                  return (
                    <button
                      key={v.vintage}
                      type="button"
                      className="vintage-chip"
                      aria-pressed={active}
                      style={
                        active
                          ? /** @type {import("react").CSSProperties} */ ({
                              "--chip-color": vintageSeriesColor(colorIndex),
                            })
                          : undefined
                      }
                      onClick={() => toggleVintage(v.vintage)}
                    >
                      {v.vintage} ({v.lot_count})
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {pricesLoading ? (
            <p className="empty-note">{t("prices.loading")}</p>
          ) : pricesError ? (
            <p className="empty-note">{t("prices.error")}</p>
          ) : (
            <>
              <PriceChart series={priceSeries} />
              {totalPrices > 0 && pricesGranularity !== "lot" && (
                <p className="prices-granularity-note">
                  {t(`prices.granularityNote.${pricesGranularity}`)}
                </p>
              )}
            </>
          )}

          <div className="forecast-toggle">
            <input
              type="checkbox"
              id="forecast-toggle-switch"
              className="forecast-toggle-switch"
              checked={forecastEnabled}
              onChange={toggleForecastEnabled}
            />
            <label htmlFor="forecast-toggle-switch">
              {t("forecast.toggleLabel")}
            </label>
          </div>

          {forecastEnabled &&
            !pricesLoading &&
            !pricesError &&
            (forecastSkippedForMultipleVintages ? (
              <p className="empty-note">{t("forecast.multipleVintagesNote")}</p>
            ) : (
              totalPrices > 0 &&
              !forecastLoading && (
                <ForecastChart
                  prices={
                    pricesByVintage[forecastVintage ?? resolvedVintage] ?? []
                  }
                  horizons={FORECAST_HORIZONS.map((h) => ({
                    ...h,
                    forecast: forecasts[h.key],
                  }))}
                  error={forecastError}
                  errorKind={forecastErrorKind}
                />
              )
            ))}
        </div>
      )}
    </div>
  );
}
