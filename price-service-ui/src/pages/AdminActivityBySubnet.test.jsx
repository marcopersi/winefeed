import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AdminActivityBySubnet from "./AdminActivityBySubnet.jsx";

vi.mock("axios");

const ADMIN_ME = {
  email: "admin@b.com",
  role: "admin",
  created_at: "2026-01-01T00:00:00Z",
};
const PLAIN_ME = {
  email: "plain@b.com",
  role: "user",
  created_at: "2026-01-01T00:00:00Z",
};

function entry(subnet, searchCount, tarpitHitCount) {
  return {
    subnet,
    search_count: searchCount,
    tarpit_hit_count: tarpitHitCount,
    tarpit_delay_total: 3.5,
    last_seen: "2026-01-10T12:00:00Z",
  };
}

function mockGet({ me, body }) {
  axios.get.mockImplementation((url) => {
    if (url.includes("/admin/activity-by-subnet")) {
      return Promise.resolve({ data: body });
    }
    return me
      ? Promise.resolve({ data: me })
      : Promise.reject({ response: { status: 401 } });
  });
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/admin/activity-by-subnet"]}>
      <AuthProvider>
        <Routes>
          <Route
            path="/admin/activity-by-subnet"
            element={<AdminActivityBySubnet />}
          />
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

describe("AdminActivityBySubnet", () => {
  it("redirects to /login when there is no session", async () => {
    mockGet({
      me: null,
      body: { window_hours: 24, total_subnets: 0, entries: [] },
    });
    renderPage();
    await screen.findByText("login page");
  });

  it("redirects to /search for a non-admin user", async () => {
    mockGet({
      me: PLAIN_ME,
      body: { window_hours: 24, total_subnets: 0, entries: [] },
    });
    renderPage();
    await screen.findByText("search page");
  });

  it("shows an empty state when nothing was recorded", async () => {
    mockGet({
      me: ADMIN_ME,
      body: { window_hours: 24, total_subnets: 0, entries: [] },
    });
    renderPage();
    await screen.findByText(/no activity recorded/i);
  });

  it("lists subnet rows sorted by the backend, with totals", async () => {
    mockGet({
      me: ADMIN_ME,
      body: {
        window_hours: 24,
        total_subnets: 1,
        entries: [entry("203.0.113.0", 5, 2)],
      },
    });
    renderPage();
    await screen.findByText("203.0.113.0");
    expect(screen.getByText("5")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();
    expect(screen.getByText("3.5")).toBeInTheDocument();
  });

  it("shows a 'more not shown' note when total exceeds the shown rows", async () => {
    mockGet({
      me: ADMIN_ME,
      body: {
        window_hours: 24,
        total_subnets: 3,
        entries: [entry("203.0.113.0", 5, 2)],
      },
    });
    renderPage();
    await screen.findByText("203.0.113.0");
    expect(screen.getByText(/2 more subnets not shown/i)).toBeInTheDocument();
  });

  it("re-fetches with the selected window when the dropdown changes", async () => {
    mockGet({
      me: ADMIN_ME,
      body: {
        window_hours: 24,
        total_subnets: 1,
        entries: [entry("203.0.113.0", 1, 0)],
      },
    });
    renderPage();
    await screen.findByText("203.0.113.0");

    mockGet({
      me: ADMIN_ME,
      body: {
        window_hours: 168,
        total_subnets: 1,
        entries: [entry("198.51.100.0", 9, 0)],
      },
    });
    fireEvent.change(screen.getByLabelText(/time window/i), {
      target: { value: "168" },
    });

    await screen.findByText("198.51.100.0");
    expect(axios.get).toHaveBeenCalledWith(
      "/v1/admin/activity-by-subnet",
      expect.objectContaining({ params: { hours: 168, top_n: 50 } }),
    );
  });

  it("logs out and redirects to /login on a 401 while loading", async () => {
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/activity-by-subnet")) {
        return Promise.reject({ response: { status: 401 } });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    axios.post.mockResolvedValue({ data: {} });
    renderPage();
    await screen.findByText("login page");
  });

  it("clears stale rows when a refetch after a successful load fails", async () => {
    mockGet({
      me: ADMIN_ME,
      body: {
        window_hours: 24,
        total_subnets: 1,
        entries: [entry("203.0.113.0", 1, 0)],
      },
    });
    renderPage();
    await screen.findByText("203.0.113.0");

    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/activity-by-subnet")) {
        return Promise.reject(new Error("boom"));
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    fireEvent.change(screen.getByLabelText(/time window/i), {
      target: { value: "168" },
    });

    await screen.findByText(/couldn't load/i);
    expect(screen.queryByText("203.0.113.0")).not.toBeInTheDocument();
  });

  it("shows a generic error on a non-auth failure", async () => {
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/activity-by-subnet")) {
        return Promise.reject(new Error("boom"));
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    renderPage();
    await screen.findByText(/couldn't load/i);
  });
});
