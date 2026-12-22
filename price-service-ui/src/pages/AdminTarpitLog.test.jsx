import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AdminTarpitLog from "./AdminTarpitLog.jsx";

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

function row(id, endpoint, delaySeconds) {
  return {
    id,
    ip_masked: "203.0.113.0",
    endpoint,
    delay_seconds: delaySeconds,
    hit_at: "2026-01-10T12:00:00Z",
  };
}

function mockGet({ me, page }) {
  axios.get.mockImplementation((url) => {
    if (url.includes("/admin/tarpit-log")) {
      return Promise.resolve({ data: page });
    }
    return me
      ? Promise.resolve({ data: me })
      : Promise.reject({ response: { status: 401 } });
  });
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/admin/tarpit-log"]}>
      <AuthProvider>
        <Routes>
          <Route path="/admin/tarpit-log" element={<AdminTarpitLog />} />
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

describe("AdminTarpitLog", () => {
  it("redirects to /login when there is no session", async () => {
    mockGet({ me: null, page: { results: [], total: 0 } });
    renderPage();
    await screen.findByText("login page");
  });

  it("redirects to /search for a non-admin user", async () => {
    mockGet({ me: PLAIN_ME, page: { results: [], total: 0 } });
    renderPage();
    await screen.findByText("search page");
  });

  it("lists tarpit-log rows with masked IP and delay", async () => {
    mockGet({
      me: ADMIN_ME,
      page: { results: [row(1, "/v1/search", 2.5)], total: 1 },
    });
    renderPage();
    await screen.findByText("/v1/search");
    expect(screen.getByText("2.5")).toBeInTheDocument();
    expect(screen.getByText("203.0.113.0")).toBeInTheDocument();
  });

  it("paginates with Prev/Next", async () => {
    mockGet({
      me: ADMIN_ME,
      page: { results: [row(1, "/v1/search", 0.5)], total: 120 },
    });
    renderPage();
    await screen.findByText("/v1/search");

    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/tarpit-log")) {
        return Promise.resolve({
          data: { results: [row(2, "/v1/wines/1/prices", 1.0)], total: 120 },
        });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    fireEvent.click(screen.getByRole("button", { name: /next/i }));
    await screen.findByText("/v1/wines/1/prices");

    expect(axios.get).toHaveBeenCalledWith(
      "/v1/admin/tarpit-log",
      expect.objectContaining({ params: { limit: 50, offset: 50 } }),
    );
  });

  it("logs out and redirects to /login on a 401 while loading", async () => {
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/tarpit-log")) {
        return Promise.reject({ response: { status: 401 } });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    axios.post.mockResolvedValue({ data: {} });
    renderPage();
    await screen.findByText("login page");
  });

  it("shows a generic error on a non-auth failure", async () => {
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/tarpit-log")) {
        return Promise.reject(new Error("boom"));
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    renderPage();
    await screen.findByText(/couldn't load/i);
  });
});
