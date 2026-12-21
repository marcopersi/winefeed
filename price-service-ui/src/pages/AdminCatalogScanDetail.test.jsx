import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AdminCatalogScanDetail from "./AdminCatalogScanDetail.jsx";

vi.mock("axios");

const ADMIN_ME = {
  email: "admin@b.com",
  role: "admin",
  created_at: "2026-01-01T00:00:00Z",
  mfa_enabled: true,
};
const PLAIN_ME = { ...ADMIN_ME, role: "user" };

const SCAN = {
  id: "scan-1",
  uploaded_at: "2026-11-01T00:00:00Z",
  label: "Test scan",
  house_name: "steinfels",
  source: "fetch",
  auction_title: "Herbstauktion",
  auction_date: "2026-11-01",
  premium_rate: 0.2,
  row_count: 3,
  skipped_count: 0,
  matched_count: 1,
  needs_review_count: 1,
};

const RANKED_LOT = {
  id: 1,
  lot_no: "1",
  producer_raw: "Chateau X",
  wine_raw: "Chateau X 2015",
  region_raw: null,
  vintage: 2015,
  quantity: 6,
  estimate_low: 100,
  estimate_high: 150,
  currency: "CHF",
  bottle_size_raw: "75cl",
  bottle_size_dl: 7.5,
  description: null,
  mixed_lot: false,
  status: "matched",
  stable_key: "chateau-x-2015",
  candidates: [],
  confirmed_at: "2026-11-02T00:00:00Z",
  canonical_name: "Chateau X",
  matched_producer: "Chateau X",
  matched_region: null,
  flags: [],
  undervalued_score: 0.35,
  estimate_high_eur_per_bottle: 25,
  median_eur: 38,
  p25_eur: 30,
  p75_eur: 45,
  n_obs: 12,
  latest_observation_date: "2026-06-01",
};

const REVIEW_LOT = {
  id: 2,
  lot_no: "2",
  producer_raw: "Dom Y",
  wine_raw: "Dom Y Cuvee 2018",
  region_raw: null,
  vintage: 2018,
  quantity: 1,
  estimate_low: 50,
  estimate_high: 80,
  currency: "EUR",
  bottle_size_raw: "75cl",
  bottle_size_dl: 7.5,
  description: "<b>Great lot</b><br>Condition: good",
  mixed_lot: false,
  status: "needs_review",
  stable_key: null,
  candidates: [
    {
      stable_key: "dom-y-2018",
      canonical_name: "Dom Y",
      producer: "Dom Y",
      region: "Burgundy",
      score: 92,
    },
  ],
  confirmed_at: null,
  canonical_name: null,
  matched_producer: null,
  matched_region: null,
  flags: [],
  undervalued_score: null,
  estimate_high_eur_per_bottle: null,
  median_eur: null,
  p25_eur: null,
  p75_eur: null,
  n_obs: null,
  latest_observation_date: null,
};

function detailPayload(overrides = {}) {
  return {
    scan: SCAN,
    ranked: [RANKED_LOT],
    unscored: [],
    review: [REVIEW_LOT],
    ...overrides,
  };
}

function mockGet({ me, detail }) {
  axios.get.mockImplementation((url) => {
    if (url.includes("/admin/catalog-scans/scan-1")) {
      return Promise.resolve({ data: detail });
    }
    return me
      ? Promise.resolve({ data: me })
      : Promise.reject({ response: { status: 401 } });
  });
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/admin/catalog-scans/scan-1"]}>
      <AuthProvider>
        <Routes>
          <Route
            path="/admin/catalog-scans/:scanId"
            element={<AdminCatalogScanDetail />}
          />
          <Route path="/admin/catalog-scans" element={<p>scan list page</p>} />
          <Route path="/login" element={<p>login page</p>} />
          <Route path="/search" element={<p>search page</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.resetAllMocks();
});

describe("AdminCatalogScanDetail", () => {
  it("redirects to /login when there is no session", async () => {
    mockGet({ me: null, detail: detailPayload() });
    renderPage();
    await screen.findByText("login page");
  });

  it("redirects to /search for a non-admin user", async () => {
    mockGet({ me: PLAIN_ME, detail: detailPayload() });
    renderPage();
    await screen.findByText("search page");
  });

  it("shows ranked lots with a score and review lots with candidates", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    renderPage();
    await screen.findByText("Chateau X");
    expect(screen.getByText("35%")).toBeInTheDocument();
    expect(screen.getByText("Dom Y Cuvee 2018")).toBeInTheDocument();
  });

  it("strips HTML from a lot's description instead of rendering it raw", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    renderPage();
    await screen.findByText("Dom Y Cuvee 2018");
    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[1]);
    expect(screen.getByText(/Great lot/)).toBeInTheDocument();
    expect(document.querySelector("b")).not.toBeInTheDocument();
  });

  it("confirms a suggested candidate and reloads the detail", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    axios.patch.mockResolvedValue({ data: {} });
    renderPage();
    await screen.findByText("Dom Y Cuvee 2018");

    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[1]);
    fireEvent.click(screen.getByRole("button", { name: /^confirm$/i }));

    await vi.waitFor(() =>
      expect(axios.patch).toHaveBeenCalledWith(
        "/v1/admin/catalog-scans/scan-1/lots/2",
        { action: "confirm", stable_key: "dom-y-2018" },
        expect.objectContaining({ withCredentials: true }),
      ),
    );
  });

  it("rejects a lot", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    axios.patch.mockResolvedValue({ data: {} });
    renderPage();
    await screen.findByText("Dom Y Cuvee 2018");

    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[1]);
    fireEvent.click(screen.getByRole("button", { name: /^reject$/i }));

    await vi.waitFor(() =>
      expect(axios.patch).toHaveBeenCalledWith(
        "/v1/admin/catalog-scans/scan-1/lots/2",
        { action: "reject" },
        expect.objectContaining({ withCredentials: true }),
      ),
    );
  });

  it("rematches a lot, sending null (not an empty string) for an untouched blank field", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    axios.patch.mockResolvedValue({ data: {} });
    renderPage();
    await screen.findByText("Dom Y Cuvee 2018");

    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[1]);
    fireEvent.click(screen.getByRole("button", { name: /correct the text/i }));
    fireEvent.click(screen.getByRole("button", { name: /search again/i }));

    await vi.waitFor(() =>
      expect(axios.patch).toHaveBeenCalledWith(
        "/v1/admin/catalog-scans/scan-1/lots/2",
        {
          action: "rematch",
          producer_raw: "Dom Y",
          wine_raw: "Dom Y Cuvee 2018",
          region_raw: null,
        },
        expect.objectContaining({ withCredentials: true }),
      ),
    );
  });

  it("rematches a lot, sending an explicit empty string for a field cleared from real text", async () => {
    // Copilot review finding: converting every blank rematch input to
    // null (the previous fix for the OPPOSITE bug) silently discarded
    // an intentional clear of a previously-populated field, since the
    // server treats null as "leave this field alone".
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    axios.patch.mockResolvedValue({ data: {} });
    renderPage();
    await screen.findByText("Dom Y Cuvee 2018");

    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[1]);
    fireEvent.click(screen.getByRole("button", { name: /correct the text/i }));
    fireEvent.change(screen.getByLabelText("Producer"), {
      target: { value: "" },
    });
    fireEvent.click(screen.getByRole("button", { name: /search again/i }));

    await vi.waitFor(() =>
      expect(axios.patch).toHaveBeenCalledWith(
        "/v1/admin/catalog-scans/scan-1/lots/2",
        {
          action: "rematch",
          producer_raw: "",
          wine_raw: "Dom Y Cuvee 2018",
          region_raw: null,
        },
        expect.objectContaining({ withCredentials: true }),
      ),
    );
  });

  it("searches manually and unwraps the /search response's results array", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/catalog-scans/scan-1")) {
        return Promise.resolve({ data: detailPayload() });
      }
      if (url.includes("/search")) {
        return Promise.resolve({
          data: {
            results: [
              {
                wine_id: 9,
                stable_key: "dom-y-2018",
                canonical_name: "Dom Y",
                producer: "Dom Y",
                region: "Burgundy",
                lot_count: 5,
              },
            ],
          },
        });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    renderPage();
    await screen.findByText("Dom Y Cuvee 2018");

    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[1]);
    fireEvent.click(screen.getByRole("button", { name: /search manually/i }));
    fireEvent.click(screen.getByRole("button", { name: /^search$/i }));

    await screen.findByRole("button", { name: /use this/i });
  });

  it("logs out on a 401 from the manual search", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/catalog-scans/scan-1")) {
        return Promise.resolve({ data: detailPayload() });
      }
      if (url.includes("/search")) {
        return Promise.reject({ response: { status: 401 } });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    renderPage();
    await screen.findByText("Dom Y Cuvee 2018");

    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[1]);
    fireEvent.click(screen.getByRole("button", { name: /search manually/i }));
    fireEvent.click(screen.getByRole("button", { name: /^search$/i }));

    await screen.findByText("login page");
  });

  it("deletes the scan after confirmation and navigates back to the list", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    axios.delete.mockResolvedValue({});
    renderPage();
    await screen.findByText("Chateau X");

    fireEvent.click(screen.getByRole("button", { name: /delete scan/i }));
    fireEvent.click(screen.getByRole("button", { name: /yes, delete/i }));

    await screen.findByText("scan list page");
    expect(axios.delete).toHaveBeenCalledWith(
      "/v1/admin/catalog-scans/scan-1",
      expect.objectContaining({ withCredentials: true }),
    );
  });

  it("falls back to a formatted bottle size when bottle_size_raw is null (Denz)", async () => {
    // Copilot review finding: catalog_sources/denzauktionen.py never
    // fills bottle_size_raw (it resolves bottle_size_dl itself), so
    // every Denz lot showed a blank "—" here without this fallback.
    const denzLot = {
      ...RANKED_LOT,
      id: 3,
      lot_no: "3",
      bottle_size_raw: null,
      bottle_size_dl: 7.5,
    };
    mockGet({ me: ADMIN_ME, detail: detailPayload({ ranked: [denzLot] }) });
    renderPage();
    await screen.findByText("Chateau X");
    expect(screen.getByText("750 ml")).toBeInTheDocument();
  });

  it("shows a partial-import warning (dropped rows) for a file-sourced scan", async () => {
    mockGet({
      me: ADMIN_ME,
      detail: detailPayload({
        scan: {
          ...SCAN,
          source: "file",
          house_name: "denzauktionen",
          skipped_count: 4,
        },
      }),
    });
    renderPage();
    await screen.findByText("Chateau X");
    expect(screen.getByText(/4.*skipped during import/i)).toBeInTheDocument();
  });

  it("shows an unknown-quantity warning (no rows dropped) for a fetch-sourced scan", async () => {
    // Copilot review finding: fetch_open_lots (api/catalog_sources/
    // weinauktion.py) never drops a row -- skipped_count there counts
    // lots it KEPT with an unrecognized quantity, not omitted rows
    // with an unreadable price. The old single wording claimed the
    // latter for every source.
    mockGet({
      me: ADMIN_ME,
      detail: detailPayload({
        scan: { ...SCAN, source: "fetch", skipped_count: 4 },
      }),
    });
    renderPage();
    await screen.findByText("Chateau X");
    expect(screen.getByText(/4.*unknown quantity/i)).toBeInTheDocument();
    expect(screen.queryByText(/price unreadable/i)).not.toBeInTheDocument();
  });

  it("does not show a partial-import warning when nothing was skipped", async () => {
    mockGet({ me: ADMIN_ME, detail: detailPayload() });
    renderPage();
    await screen.findByText("Chateau X");
    expect(
      screen.queryByText(/skipped during import/i),
    ).not.toBeInTheDocument();
  });

  it("clamps the review page back after the last lot on a page is actioned", async () => {
    // Copilot review finding: rejecting the only lot on page 2 shrinks
    // total to 50 (exactly PAGE_SIZE) on the next load() without ever
    // resetting reviewPage away from 1 -- pageOf() then returns no
    // rows for page 2, and Pager hides itself once total <= PAGE_SIZE,
    // stranding the admin on an empty page with no "prev" button.
    const manyReviewLots = Array.from({ length: 51 }, (_, i) => ({
      ...REVIEW_LOT,
      id: 100 + i,
      lot_no: String(100 + i),
      wine_raw: `Review Wine ${100 + i}`,
      candidates: [],
    }));
    let currentReview = manyReviewLots;
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/catalog-scans/scan-1")) {
        return Promise.resolve({
          data: detailPayload({ ranked: [], review: currentReview }),
        });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    axios.patch.mockImplementation(() => {
      currentReview = currentReview.slice(0, 50);
      return Promise.resolve({ data: {} });
    });
    renderPage();
    await screen.findByText("Review Wine 100");

    fireEvent.click(screen.getByRole("button", { name: /next/i }));
    await screen.findByText("Review Wine 150");

    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[0]);
    fireEvent.click(screen.getByRole("button", { name: /^reject$/i }));

    await vi.waitFor(() => expect(axios.patch).toHaveBeenCalled());
    // Clamped back onto the (now last) page -- the first lot must be
    // visible again, not an empty table.
    await screen.findByText("Review Wine 100");
  });

  it("does not jump pages if a bucket grows back after being clamped", async () => {
    // Code-review finding on the fix above: clamping only the value
    // handed to Pager (not the underlying reviewPage state itself)
    // would leave a stale, unclamped page index sitting around -- if
    // the bucket later grew back past a page boundary (e.g. a rematch
    // moves a lot back into review), the next render could recompute a
    // different clamped page than the one the admin was already
    // looking at, moving them without asking. Clamping the state
    // itself in load() means once settled on page 0, it stays there.
    const lots51 = Array.from({ length: 51 }, (_, i) => ({
      ...REVIEW_LOT,
      id: 100 + i,
      lot_no: String(100 + i),
      wine_raw: `Review Wine ${100 + i}`,
      candidates: [],
    }));
    let currentReview = lots51;
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/catalog-scans/scan-1")) {
        return Promise.resolve({
          data: detailPayload({ ranked: [], review: currentReview }),
        });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    axios.patch.mockImplementation(() => {
      currentReview = lots51.slice(0, 50); // shrink to 50 (one page)
      return Promise.resolve({ data: {} });
    });
    renderPage();
    await screen.findByText("Review Wine 100");
    fireEvent.click(screen.getByRole("button", { name: /next/i }));
    await screen.findByText("Review Wine 150");
    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[0]);
    fireEvent.click(screen.getByRole("button", { name: /^reject$/i }));
    await vi.waitFor(() => expect(axios.patch).toHaveBeenCalled());
    await screen.findByText("Review Wine 100");

    // Now the bucket grows back to 51 on a later load -- the admin,
    // already settled on page 0, must stay there, not jump to page 1.
    // "Review Wine 100" is already on screen before this reload lands,
    // so asserting its presence alone would pass trivially without
    // ever waiting for the reload to land; wait instead for something
    // the reload (and ONLY the reload) produces -- Pager reappearing,
    // hidden until total > PAGE_SIZE again -- then check page 0's
    // content, not page 1's (the last lot, id 150, only exists on
    // page 1 and must stay out of view if the clamp holds).
    currentReview = lots51;
    axios.patch.mockImplementation(() => Promise.resolve({ data: {} }));
    fireEvent.click(screen.getAllByRole("button", { name: "Actions" })[0]);
    fireEvent.click(screen.getByRole("button", { name: /^reject$/i }));
    await vi.waitFor(() => expect(axios.patch).toHaveBeenCalledTimes(2));
    await screen.findByRole("button", { name: /next/i });
    expect(screen.getByText("Review Wine 100")).toBeInTheDocument();
    expect(screen.queryByText("Review Wine 150")).not.toBeInTheDocument();
  });
});
