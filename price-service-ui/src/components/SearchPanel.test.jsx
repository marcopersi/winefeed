import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { afterEach, describe, expect, it, vi } from "vitest";
import SearchPanel from "./SearchPanel.jsx";

vi.mock("axios");
// Stand-in for the real widget (which loads Cloudflare's own script --
// not something jsdom can meaningfully exercise): exposes a plain
// button that calls `onVerify` with a fixed token, so the turnstile-
// gate tests below can drive SearchPanel's own handling end-to-end
// without needing the real Cloudflare script or window.turnstile.
// TurnstileWidget.jsx has its own dedicated unit tests for the real
// Cloudflare-script wiring.
vi.mock("./TurnstileWidget.jsx", () => ({
  default: ({ onVerify }) => (
    <button onClick={() => onVerify("fake-turnstile-token")}>
      solve-turnstile
    </button>
  ),
}));

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const WINE_A = {
  wine_id: 1,
  canonical_name: "Wine A",
  producer: null,
  region: null,
};
const WINE_B = {
  wine_id: 2,
  canonical_name: "Wine B",
  producer: null,
  region: null,
};

afterEach(() => {
  vi.resetAllMocks();
  // The forecast on/off toggle persists via localStorage (by design --
  // it's a user-level preference, not per-wine) -- clear it so one
  // test's toggle click can't leak into the next.
  localStorage.clear();
});

describe("SearchPanel wine switching", () => {
  it("clears the previous wine's chart instead of showing it under the new heading", async () => {
    const pendingPricesA = deferred();
    const pendingPricesB = deferred();
    axios.get.mockImplementation((url) => {
      if (url === "/v1/wines/1/vintages" || url === "/v1/wines/2/vintages") {
        return Promise.resolve({ data: { vintages: [] } });
      }
      if (url === "/v1/wines/1/prices") {
        return pendingPricesA.promise;
      }
      if (url === "/v1/wines/2/prices") {
        return pendingPricesB.promise;
      }
      return Promise.resolve({ data: { results: [] } });
    });

    const { rerender } = render(
      <SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />,
    );
    // Wine A's /prices fetch hasn't resolved yet -- a loading state, not
    // an "empty" or stale one, must be shown (second-review-pass finding:
    // the empty-state message used to show here too, misleadingly).
    await screen.findByText(/loading price history/i);

    pendingPricesA.resolve({
      data: {
        vintage: 2015,
        granularity: "lot",
        prices: [{ lot_date: "2015-01-01", price: 100, currency: "EUR" }],
      },
    });
    await waitFor(() =>
      expect(
        screen.queryByText(/loading price history/i),
      ).not.toBeInTheDocument(),
    );

    rerender(<SearchPanel selectedWine={WINE_B} onSelectWine={() => {}} />);

    // Wine B's /prices fetch hasn't resolved yet -- the panel must show a
    // loading state, not leftover data from Wine A (senior-review
    // finding).
    expect(screen.getByText(/loading price history/i)).toBeInTheDocument();

    pendingPricesB.resolve({
      data: {
        vintage: 2018,
        granularity: "lot",
        prices: [{ lot_date: "2018-01-01", price: 200, currency: "EUR" }],
      },
    });
    await waitFor(() =>
      expect(
        screen.queryByText(/loading price history/i),
      ).not.toBeInTheDocument(),
    );
  });

  it("shows an error note instead of stale data when the price fetch fails", async () => {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({ data: { vintages: [] } });
      }
      if (url === "/v1/wines/1/prices") {
        return Promise.reject(new Error("network error"));
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    expect(
      await screen.findByText(/couldn't load the price history/i),
    ).toBeInTheDocument();
  });

  it("never requests the new wine's prices with the previous wine's picked vintage", async () => {
    // Senior-review finding, reproduced live: resetting vintage state in
    // an effect (instead of during render) let the prices-fetch effect
    // still read the old wine's stale vintage on the very first render
    // after switching wines. A backend-*adopted* default vintage can no
    // longer leak this way (it lands only in `resolvedVintage`, never
    // sent as a request param, per the selectedVintages/resolvedVintage
    // split -- second-review-pass finding: a version of this test that
    // never drives the chips can't exercise that leak at all, since the
    // only way `selectedVintages` becomes non-empty is a user pick), so
    // this test clicks a chip itself to reproduce the real risk.
    axios.get.mockImplementation((url, config) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({
          data: {
            vintages: [
              { vintage: 2015, lot_count: 3 },
              { vintage: 2010, lot_count: 1 },
            ],
          },
        });
      }
      if (url === "/v1/wines/2/vintages") {
        return Promise.resolve({ data: { vintages: [] } });
      }
      if (url === "/v1/wines/1/prices") {
        const vintage = config.params.vintage ?? 2015;
        return Promise.resolve({
          data: { vintage, granularity: "lot", prices: [] },
        });
      }
      if (url === "/v1/wines/2/prices") {
        return Promise.resolve({
          data: { vintage: 2018, granularity: "lot", prices: [] },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    const { rerender } = render(
      <SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />,
    );
    const chip2010 = await screen.findByRole("button", { name: "2010 (1)" });
    fireEvent.click(chip2010);
    await waitFor(() =>
      expect(axios.get).toHaveBeenCalledWith(
        "/v1/wines/1/prices",
        expect.objectContaining({ params: { vintage: 2010 } }),
      ),
    );

    rerender(<SearchPanel selectedWine={WINE_B} onSelectWine={() => {}} />);
    await waitFor(() =>
      expect(axios.get).toHaveBeenCalledWith(
        "/v1/wines/2/prices",
        expect.objectContaining({ params: {} }),
      ),
    );

    const wineBPriceCalls = axios.get.mock.calls.filter(
      ([url]) => url === "/v1/wines/2/prices",
    );
    for (const [, config] of wineBPriceCalls) {
      expect(config.params.vintage).not.toBe(2010);
    }
  });
});

describe("SearchPanel search", () => {
  it("shows a visible error note when the search request fails", async () => {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        return Promise.reject(new Error("network error"));
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    fireEvent.change(screen.getByPlaceholderText(/search for a wine/i), {
      target: { value: "margaux" },
    });

    expect(
      await screen.findByText(/search is unavailable/i),
    ).toBeInTheDocument();
  });

  it("caps the search input at the same length the backend enforces (200 chars)", () => {
    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    expect(screen.getByPlaceholderText(/search for a wine/i)).toHaveAttribute(
      "maxLength",
      "200",
    );
  });

  it("does not let a slower, earlier keystroke's response overwrite a newer one", async () => {
    const slowFirst = deferred();
    const fastSecond = deferred();
    axios.get.mockImplementation((url, config) => {
      if (url === "/v1/search" && config.params.q === "ab") {
        return slowFirst.promise;
      }
      if (url === "/v1/search" && config.params.q === "abc") {
        return fastSecond.promise;
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    const input = screen.getByPlaceholderText(/search for a wine/i);

    fireEvent.change(input, { target: { value: "ab" } });
    await new Promise((r) => setTimeout(r, 310));
    fireEvent.change(input, { target: { value: "abc" } });
    await new Promise((r) => setTimeout(r, 310));

    // Resolve the newer ("abc") request first, then the stale ("ab") one.
    fastSecond.resolve({
      data: {
        results: [{ wine_id: 1, canonical_name: "ABC Wine", lot_count: 1 }],
      },
    });
    await screen.findByText("ABC Wine");

    slowFirst.resolve({
      data: {
        results: [{ wine_id: 2, canonical_name: "AB Wine", lot_count: 1 }],
      },
    });
    // Give the stale promise's .then a chance to run (and be ignored).
    await new Promise((r) => setTimeout(r, 0));

    expect(screen.getByText("ABC Wine")).toBeInTheDocument();
    expect(screen.queryByText("AB Wine")).not.toBeInTheDocument();
  });
});

describe("SearchPanel vintage picker", () => {
  it("offers vintage chips and refetches prices for the chosen vintage", async () => {
    axios.get.mockImplementation((url, config) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({
          data: {
            vintages: [
              { vintage: 2015, lot_count: 5 },
              { vintage: 2010, lot_count: 2 },
            ],
          },
        });
      }
      if (url === "/v1/wines/1/prices") {
        const vintage = config.params.vintage ?? 2015;
        return Promise.resolve({
          data: {
            vintage,
            granularity: "lot",
            prices: [
              { lot_date: "2020-01-01", price: vintage, currency: "EUR" },
            ],
          },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    const chip2015 = await screen.findByRole("button", { name: "2015 (5)" });
    const chip2010 = screen.getByRole("button", { name: "2010 (2)" });
    // The backend-resolved default (2015) shows as active without any
    // explicit pick, the other chip does not.
    await waitFor(() =>
      expect(chip2015).toHaveAttribute("aria-pressed", "true"),
    );
    expect(chip2010).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(chip2010);

    await waitFor(() =>
      expect(axios.get).toHaveBeenCalledWith(
        "/v1/wines/1/prices",
        expect.objectContaining({
          params: expect.objectContaining({ vintage: 2010 }),
        }),
      ),
    );
  });

  it("adds to the backend-resolved default instead of replacing it on the first click (additive, review finding)", async () => {
    axios.get.mockImplementation((url, config) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({
          data: {
            vintages: [
              { vintage: 2015, lot_count: 5 },
              { vintage: 2010, lot_count: 2 },
            ],
          },
        });
      }
      if (url === "/v1/wines/1/prices") {
        // The backend resolves 2015 as the default when no vintage is
        // requested at all -- exactly the state before any explicit
        // chip click.
        const vintage = config.params.vintage ?? 2015;
        return Promise.resolve({
          data: {
            vintage,
            granularity: "lot",
            prices: [
              { lot_date: "2020-01-01", price: vintage, currency: "EUR" },
            ],
          },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    const chip2015 = await screen.findByRole("button", { name: "2015 (5)" });
    const chip2010 = screen.getByRole("button", { name: "2010 (2)" });
    // 2015 is already active via the backend default, with no explicit
    // click yet.
    await waitFor(() =>
      expect(chip2015).toHaveAttribute("aria-pressed", "true"),
    );
    expect(chip2010).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(chip2010);

    // Both must end up active -- a version that toggled from the empty
    // `selectedVintages` instead of the displayed `activeVintages` would
    // drop 2015 here instead of adding 2010 to it.
    await waitFor(() => {
      expect(chip2015).toHaveAttribute("aria-pressed", "true");
      expect(chip2010).toHaveAttribute("aria-pressed", "true");
    });
  });

  it("deselecting the only active chip (clicking the default again) is a no-op, not a stuck forecast (review finding)", async () => {
    axios.get.mockImplementation((url, config) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({
          data: {
            vintages: [
              { vintage: 2015, lot_count: 5 },
              { vintage: 2010, lot_count: 2 },
            ],
          },
        });
      }
      if (url === "/v1/wines/1/prices") {
        const vintage = config.params.vintage ?? 2015;
        return Promise.resolve({
          data: {
            vintage,
            granularity: "lot",
            prices: [
              { lot_date: "2020-01-01", price: vintage, currency: "EUR" },
            ],
          },
        });
      }
      if (url === "/v1/wines/1/forecast") {
        return Promise.resolve({
          data: {
            forecasts: {
              "12m": { flags: null, median: 120 },
              next: { flags: "INSUFFICIENT_DATA", median: null },
            },
          },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    const chip2015 = await screen.findByRole("button", { name: "2015 (5)" });
    await waitFor(() =>
      expect(chip2015).toHaveAttribute("aria-pressed", "true"),
    );
    await waitFor(() =>
      expect(
        document.querySelector(".chart-card.forecast-chart"),
      ).toBeInTheDocument(),
    );

    // Clicking the only active chip -- which is only implicitly active via
    // the backend-resolved default, with no explicit pick yet -- would, in
    // a version that let `selectedVintages`/`activeVintages` go to `[]`,
    // leave `forecastLoading` stuck `true` forever: `forecastVintage` is
    // `null` both before and after (0 or >1 explicit picks both map to
    // `null`), so the forecast effect's deps never change and never clear
    // it. Must be a no-op instead.
    fireEvent.click(chip2015);

    expect(chip2015).toHaveAttribute("aria-pressed", "true");
    await waitFor(() =>
      expect(
        document.querySelector(".chart-card.forecast-chart"),
      ).toBeInTheDocument(),
    );
  });

  it("overlays more than one vintage's own line when multiple chips are clicked", async () => {
    axios.get.mockImplementation((url, config) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({
          data: {
            vintages: [
              { vintage: 2015, lot_count: 5 },
              { vintage: 2010, lot_count: 2 },
            ],
          },
        });
      }
      if (url === "/v1/wines/1/prices") {
        const vintage = config.params.vintage;
        return Promise.resolve({
          data: {
            vintage,
            granularity: "lot",
            prices: [
              { lot_date: "2020-01-01", price: vintage, currency: "EUR" },
            ],
          },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    const chip2015 = await screen.findByRole("button", { name: "2015 (5)" });
    const chip2010 = screen.getByRole("button", { name: "2010 (2)" });
    fireEvent.click(chip2015);
    fireEvent.click(chip2010);

    await waitFor(() => {
      expect(chip2015).toHaveAttribute("aria-pressed", "true");
      expect(chip2010).toHaveAttribute("aria-pressed", "true");
    });
    expect(document.querySelector(".price-chart-legend")).toBeInTheDocument();
    // No single vintage left to forecast from -- the forecast card is
    // replaced with an explanatory note instead of silently picking one.
    expect(
      await screen.findByText(/select exactly one vintage/i),
    ).toBeInTheDocument();
  });

  it("hides the picker when there is only one vintage", async () => {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({
          data: { vintages: [{ vintage: 2015, lot_count: 5 }] },
        });
      }
      if (url === "/v1/wines/1/prices") {
        return Promise.resolve({
          data: { vintage: 2015, granularity: "lot", prices: [] },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    await screen.findByText(/no price history/i);
    expect(
      screen.queryByRole("group", { name: /vintage/i }),
    ).not.toBeInTheDocument();
  });

  it("shows a network-specific load-failure note, not 'not enough data', when the forecast request gets no response", async () => {
    // Review finding: a failed/timed-out forecast request used to set
    // `forecast` to null, which ForecastChart renders identically to a
    // real INSUFFICIENT_DATA answer -- telling the user their wine
    // lacks data when the service simply failed to load it.
    axios.get.mockImplementation((url) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({ data: { vintages: [] } });
      }
      if (url === "/v1/wines/1/prices") {
        return Promise.resolve({
          data: {
            vintage: 2015,
            granularity: "lot",
            prices: [{ lot_date: "2015-01-01", price: 100, currency: "EUR" }],
          },
        });
      }
      if (url === "/v1/wines/1/forecast") {
        return Promise.reject(new Error("network error"));
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    expect(
      await screen.findByText(/check your connection/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/not enough data/i)).not.toBeInTheDocument();
  });

  it("shows a server-specific load-failure note when the forecast request gets an error status back", async () => {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({ data: { vintages: [] } });
      }
      if (url === "/v1/wines/1/prices") {
        return Promise.resolve({
          data: {
            vintage: 2015,
            granularity: "lot",
            prices: [{ lot_date: "2015-01-01", price: 100, currency: "EUR" }],
          },
        });
      }
      if (url === "/v1/wines/1/forecast") {
        const error = new Error("server error");
        error.response = { status: 503 };
        return Promise.reject(error);
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    expect(await screen.findByText(/reported an error/i)).toBeInTheDocument();
    expect(screen.queryByText(/not enough data/i)).not.toBeInTheDocument();
  });

  it("plots the 12-month estimate and names next-sale as still missing, in one chart", async () => {
    // "next" used to be hidden entirely (every density class failed its
    // held-out coverage band); the backend now serves it a real
    // forecast/INSUFFICIENT_DATA decision per density class just like
    // "12m". Both now render through ONE ForecastChart (review finding,
    // 2026-11-23: one chart per horizon repeated the same price-history
    // line once per horizon).
    axios.get.mockImplementation((url) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({ data: { vintages: [] } });
      }
      if (url === "/v1/wines/1/prices") {
        return Promise.resolve({
          data: {
            vintage: 2015,
            granularity: "lot",
            prices: [{ lot_date: "2015-01-01", price: 100, currency: "EUR" }],
          },
        });
      }
      if (url === "/v1/wines/1/forecast") {
        return Promise.resolve({
          data: {
            forecasts: {
              next: { flags: "INSUFFICIENT_DATA", median: null },
              "12m": {
                flags: null,
                median: 120,
                q025: 80,
                q10: 95,
                q25: 105,
                q75: 135,
                q90: 145,
                q975: 160,
              },
            },
          },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    expect(
      await screen.findByText(/not enough data yet for a next-sale estimate/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/not investment advice/i)).toBeInTheDocument();
    // One merged forecast card (PriceChart's own .chart-card is separate).
    expect(document.querySelectorAll(".chart-card.forecast-chart").length).toBe(
      1,
    );
  });
});

describe("SearchPanel forecast toggle", () => {
  function mockWineOneWithForecast() {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/wines/1/vintages") {
        return Promise.resolve({ data: { vintages: [] } });
      }
      if (url === "/v1/wines/1/prices") {
        return Promise.resolve({
          data: {
            vintage: 2015,
            granularity: "lot",
            prices: [{ lot_date: "2015-01-01", price: 100, currency: "EUR" }],
          },
        });
      }
      if (url === "/v1/wines/1/forecast") {
        return Promise.resolve({
          data: {
            forecasts: {
              "12m": { flags: null, median: 120 },
              next: { flags: "INSUFFICIENT_DATA", median: null },
            },
          },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });
  }

  it("is on by default and switching it off skips the forecast fetch and hides the card", async () => {
    mockWineOneWithForecast();
    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);

    const toggle = await screen.findByLabelText(/show price forecast/i);
    expect(toggle).toBeChecked();
    await waitFor(() =>
      expect(axios.get).toHaveBeenCalledWith(
        "/v1/wines/1/forecast",
        expect.anything(),
      ),
    );
    expect(
      document.querySelector(".chart-card.forecast-chart"),
    ).toBeInTheDocument();

    axios.get.mockClear();
    fireEvent.click(toggle);

    expect(toggle).not.toBeChecked();
    await waitFor(() =>
      expect(
        document.querySelector(".chart-card.forecast-chart"),
      ).not.toBeInTheDocument(),
    );
    expect(axios.get).not.toHaveBeenCalledWith(
      "/v1/wines/1/forecast",
      expect.anything(),
    );
  });

  it("remembers the toggle across SearchPanel instances (persisted, not per-wine)", async () => {
    mockWineOneWithForecast();
    const { unmount } = render(
      <SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />,
    );
    const toggle = await screen.findByLabelText(/show price forecast/i);
    fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    unmount();

    render(<SearchPanel selectedWine={WINE_A} onSelectWine={() => {}} />);
    expect(
      await screen.findByLabelText(/show price forecast/i),
    ).not.toBeChecked();
  });
});

describe("SearchPanel turnstile gate", () => {
  function turnstileRequiredError(siteKey = "0xTESTSITEKEY") {
    return Object.assign(new Error("428"), {
      response: {
        status: 428,
        data: { detail: { code: "turnstile_required", site_key: siteKey } },
      },
    });
  }

  it("shows the widget instead of a generic error on a 428", async () => {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        return Promise.reject(turnstileRequiredError());
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    fireEvent.change(screen.getByPlaceholderText(/search for a wine/i), {
      target: { value: "margaux" },
    });

    expect(
      await screen.findByText(/confirm you're not a bot/i),
    ).toBeInTheDocument();
    expect(screen.getByText("solve-turnstile")).toBeInTheDocument();
    expect(
      screen.queryByText(/search is unavailable/i),
    ).not.toBeInTheDocument();
  });

  it("clears a previous query's stale results once gated", async () => {
    // `/code-review high` finding (2026-12-26): an earlier query's
    // results must not keep showing underneath the gate.
    let callCount = 0;
    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        callCount += 1;
        if (callCount === 1) {
          return Promise.resolve({
            data: {
              results: [
                { wine_id: 1, canonical_name: "Mont Wine", lot_count: 1 },
              ],
            },
          });
        }
        return Promise.reject(turnstileRequiredError());
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    const input = screen.getByPlaceholderText(/search for a wine/i);
    fireEvent.change(input, { target: { value: "Mont" } });
    await screen.findByText("Mont Wine");

    fireEvent.change(input, { target: { value: "Montr" } });
    await screen.findByText("solve-turnstile");

    expect(screen.queryByText("Mont Wine")).not.toBeInTheDocument();
  });

  it("stops firing more /search calls while gated", async () => {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        return Promise.reject(turnstileRequiredError());
      }
      return Promise.resolve({ data: { results: [] } });
    });

    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    const input = screen.getByPlaceholderText(/search for a wine/i);
    fireEvent.change(input, { target: { value: "margaux" } });
    await screen.findByText("solve-turnstile");

    const callsWhileGated = axios.get.mock.calls.filter(
      ([url]) => url === "/v1/search",
    ).length;
    // Typing more while gated must not fire any further /search calls --
    // the debounce effect below bails out as long as the gate is up.
    fireEvent.change(input, { target: { value: "margaux2" } });
    await new Promise((r) => setTimeout(r, 310));
    expect(
      axios.get.mock.calls.filter(([url]) => url === "/v1/search").length,
    ).toBe(callsWhileGated);
  });

  it("resumes the search once the widget is solved and verification succeeds", async () => {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        return Promise.reject(turnstileRequiredError());
      }
      return Promise.resolve({ data: { results: [] } });
    });
    axios.post.mockResolvedValue({ data: { cleared: true } });

    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    fireEvent.change(screen.getByPlaceholderText(/search for a wine/i), {
      target: { value: "margaux" },
    });
    await screen.findByText("solve-turnstile");

    // Once cleared, the retried /search call succeeds for real.
    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        return Promise.resolve({
          data: {
            results: [
              { wine_id: 9, canonical_name: "Margaux Wine", lot_count: 3 },
            ],
          },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    fireEvent.click(screen.getByText("solve-turnstile"));

    expect(await screen.findByText("Margaux Wine")).toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledWith(
      "/v1/turnstile/verify",
      { token: "fake-turnstile-token" },
      expect.anything(),
    );
    expect(screen.queryByText("solve-turnstile")).not.toBeInTheDocument();
  });

  it("replaces the (now-spent) widget with a retry control when verification itself fails", async () => {
    // `advisor()` finding (2026-12-26): a failed verify must not leave
    // the real Cloudflare widget on screen -- it already shows its own
    // "Success" UI for the token it just spent, which that token can
    // never actually clear the gate with again.
    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        return Promise.reject(turnstileRequiredError());
      }
      return Promise.resolve({ data: { results: [] } });
    });
    axios.post.mockRejectedValue(
      Object.assign(new Error("400"), { response: { status: 400 } }),
    );

    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    fireEvent.change(screen.getByPlaceholderText(/search for a wine/i), {
      target: { value: "margaux" },
    });
    await screen.findByText("solve-turnstile");

    fireEvent.click(screen.getByText("solve-turnstile"));

    expect(
      await screen.findByText(/confirmation didn't work/i),
    ).toBeInTheDocument();
    // The spent widget is gone -- only an explicit retry control remains.
    expect(screen.queryByText("solve-turnstile")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /try again/i }),
    ).toBeInTheDocument();
  });

  it("remounts a fresh widget only after the user clicks retry, and can then resume the search", async () => {
    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        return Promise.reject(turnstileRequiredError());
      }
      return Promise.resolve({ data: { results: [] } });
    });
    axios.post
      .mockRejectedValueOnce(
        Object.assign(new Error("400"), { response: { status: 400 } }),
      )
      .mockResolvedValueOnce({ data: { cleared: true } });

    render(<SearchPanel selectedWine={null} onSelectWine={() => {}} />);
    fireEvent.change(screen.getByPlaceholderText(/search for a wine/i), {
      target: { value: "margaux" },
    });
    await screen.findByText("solve-turnstile");
    fireEvent.click(screen.getByText("solve-turnstile"));
    await screen.findByRole("button", { name: /try again/i });

    axios.get.mockImplementation((url) => {
      if (url === "/v1/search") {
        return Promise.resolve({
          data: {
            results: [
              { wine_id: 9, canonical_name: "Margaux Wine", lot_count: 3 },
            ],
          },
        });
      }
      return Promise.resolve({ data: { results: [] } });
    });

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    // Retry shows a fresh widget, not the search results directly.
    await screen.findByText("solve-turnstile");
    fireEvent.click(screen.getByText("solve-turnstile"));

    expect(await screen.findByText("Margaux Wine")).toBeInTheDocument();
  });
});
