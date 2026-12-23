import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AdminDashboard from "./AdminDashboard.jsx";

vi.mock("axios");

const ADMIN_ME = {
  email: "admin@b.com",
  role: "admin",
  created_at: "2026-01-01T00:00:00Z",
  mfa_enabled: true,
};
const ADMIN_ME_NO_MFA = { ...ADMIN_ME, mfa_enabled: false };
const PLAIN_ME = {
  email: "plain@b.com",
  role: "user",
  created_at: "2026-01-01T00:00:00Z",
  mfa_enabled: false,
};

// api's real shape for these two fields (schemas.BuildInfo): naive/local,
// microsecond precision, no "Z" -- deliberately NOT the "...Z" shape
// next_scheduled_run/last_manual_trigger.triggered_at use below, so a
// regression back to formatting these as if they were UTC (re-adding
// formatTimestamp here) would be caught by the exact-string assertion in
// "shows the counts, last build and next scheduled run" below.
const DASHBOARD = {
  counts: { wines: 10, lots: 20, auctions: 3, providers: 2 },
  last_build: {
    id: "abc123",
    started_at: "2026-11-01T03:09:44.118873",
    completed_at: "2026-11-01T03:12:30.004511",
    status: "OK",
  },
  next_scheduled_run: "2026-12-01T00:00:00Z",
  last_manual_trigger: null,
};

// count: 5 -- deliberately not 10/20/3/2 (DASHBOARD's own counts
// above), so a test asserting on one of those exact numbers can't
// collide with this tile's own rendered value.
const DEFAULT_VISITORS = { count: 5, window_seconds: 300 };

function mockGet({ me, dashboard, visitors = DEFAULT_VISITORS }) {
  axios.get.mockImplementation((url) => {
    if (url.includes("/admin/dashboard")) {
      return Promise.resolve({ data: dashboard });
    }
    if (url.includes("/admin/active-visitors")) {
      return Promise.resolve({ data: visitors });
    }
    return me
      ? Promise.resolve({ data: me })
      : Promise.reject({ response: { status: 401 } });
  });
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/admin/dashboard"]}>
      <AuthProvider>
        <Routes>
          <Route path="/admin/dashboard" element={<AdminDashboard />} />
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

describe("AdminDashboard", () => {
  it("redirects to /login when there is no session", async () => {
    mockGet({ me: null, dashboard: DASHBOARD });
    renderPage();
    await screen.findByText("login page");
  });

  it("redirects to /search for a non-admin user", async () => {
    mockGet({ me: PLAIN_ME, dashboard: DASHBOARD });
    renderPage();
    await screen.findByText("search page");
  });

  it("shows the counts, last build and next scheduled run", async () => {
    mockGet({ me: ADMIN_ME, dashboard: DASHBOARD });
    renderPage();
    await screen.findByText("10");
    expect(screen.getByText("20")).toBeInTheDocument();
    expect(screen.getByText("3")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();
    expect(screen.getByText(/OK/)).toBeInTheDocument();
    // Verbatim, not reformatted: a regression back to passing these
    // through formatTimestamp (which would parse the no-timezone string
    // as browser-local and relabel it "UTC") must fail this exact match.
    expect(screen.getByText(/2026-11-01T03:09:44\.118873/)).toBeInTheDocument();
    expect(screen.getByText(/2026-11-01T03:12:30\.004511/)).toBeInTheDocument();
  });

  it("shows the live visitor count and its window", async () => {
    mockGet({
      me: ADMIN_ME,
      dashboard: DASHBOARD,
      visitors: { count: 7, window_seconds: 300 },
    });
    renderPage();
    await screen.findByText("7");
    expect(screen.getByText(/last 5 minutes/i)).toBeInTheDocument();
  });

  it("shows 'no build recorded yet' when last_build is null", async () => {
    mockGet({
      me: ADMIN_ME,
      dashboard: { ...DASHBOARD, last_build: null },
    });
    renderPage();
    await screen.findByText(/no build recorded yet/i);
  });

  it("shows the last manual trigger without a caveat when dispatched", async () => {
    mockGet({
      me: ADMIN_ME,
      dashboard: {
        ...DASHBOARD,
        last_manual_trigger: {
          triggered_at: "2026-12-01T00:00:00Z",
          triggered_by_email: "admin@b.com",
          outcome: "dispatched",
        },
      },
    });
    renderPage();
    await screen.findByText(/admin@b\.com/);
    expect(
      screen.queryByText(/outcome not confirmed/i),
    ).not.toBeInTheDocument();
  });

  it("shows an unconfirmed-outcome caveat for an ambiguous trigger", async () => {
    mockGet({
      me: ADMIN_ME,
      dashboard: {
        ...DASHBOARD,
        last_manual_trigger: {
          triggered_at: "2026-12-01T00:00:00Z",
          triggered_by_email: "admin@b.com",
          outcome: "ambiguous",
        },
      },
    });
    renderPage();
    await screen.findByText(/admin@b\.com/);
    expect(screen.getByText(/outcome not confirmed/i)).toBeInTheDocument();
  });

  it("hides the trigger button and explains why when MFA is not enabled", async () => {
    mockGet({ me: ADMIN_ME_NO_MFA, dashboard: DASHBOARD });
    renderPage();
    await screen.findByText(/enable two-factor authentication/i);
    expect(
      screen.queryByRole("button", { name: /trigger import now/i }),
    ).not.toBeInTheDocument();
  });

  it("triggers the import and shows a success message", async () => {
    mockGet({ me: ADMIN_ME, dashboard: DASHBOARD });
    axios.post.mockResolvedValue({
      data: { triggered_at: "2026-12-10T00:00:00Z" },
    });
    renderPage();
    const button = await screen.findByRole("button", {
      name: /trigger import now/i,
    });
    fireEvent.click(button);
    await screen.findByText(/import workflow triggered/i);
    expect(axios.post).toHaveBeenCalledWith(
      "/v1/admin/import/trigger",
      {},
      expect.objectContaining({ withCredentials: true }),
    );
  });

  it("shows the cooldown-specific message on a 429", async () => {
    mockGet({ me: ADMIN_ME, dashboard: DASHBOARD });
    axios.post.mockRejectedValue({ response: { status: 429 } });
    renderPage();
    const button = await screen.findByRole("button", {
      name: /trigger import now/i,
    });
    fireEvent.click(button);
    await screen.findByText(/already triggered recently/i);
  });

  it("logs out and redirects to /login on a 401 while triggering", async () => {
    mockGet({ me: ADMIN_ME, dashboard: DASHBOARD });
    axios.post.mockImplementation((url) => {
      if (url.includes("/import/trigger")) {
        return Promise.reject({ response: { status: 401 } });
      }
      return Promise.resolve({ data: {} });
    });
    renderPage();
    const button = await screen.findByRole("button", {
      name: /trigger import now/i,
    });
    fireEvent.click(button);
    await screen.findByText("login page");
  });
});
