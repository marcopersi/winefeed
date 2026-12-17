import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AdminSearchLog from "./AdminSearchLog.jsx";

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

function row(id, query) {
  return {
    id,
    user_id: null,
    query,
    result_count: 3,
    searched_at: "2026-01-10T12:00:00Z",
    ip_masked: "203.0.113.0",
  };
}

function mockGet({ me, page }) {
  axios.get.mockImplementation((url) => {
    if (url.includes("/admin/search-log")) {
      return Promise.resolve({ data: page });
    }
    return me
      ? Promise.resolve({ data: me })
      : Promise.reject({ response: { status: 401 } });
  });
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/admin/search-log"]}>
      <AuthProvider>
        <Routes>
          <Route path="/admin/search-log" element={<AdminSearchLog />} />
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

describe("AdminSearchLog", () => {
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

  it("lists search-log rows with masked IP", async () => {
    mockGet({
      me: ADMIN_ME,
      page: { results: [row(1, "Montrose")], total: 1 },
    });
    renderPage();
    await screen.findByText("Montrose");
    expect(screen.getByText("203.0.113.0")).toBeInTheDocument();
  });

  it("paginates with Prev/Next", async () => {
    mockGet({
      me: ADMIN_ME,
      page: { results: [row(1, "first")], total: 120 },
    });
    renderPage();
    await screen.findByText("first");

    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/search-log")) {
        return Promise.resolve({
          data: { results: [row(2, "second")], total: 120 },
        });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    fireEvent.click(screen.getByRole("button", { name: /next/i }));
    await screen.findByText("second");

    expect(axios.get).toHaveBeenCalledWith(
      "/v1/admin/search-log",
      expect.objectContaining({ params: { limit: 50, offset: 50 } }),
    );
  });

  it("logs out and redirects to /login on a 401 while loading", async () => {
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/search-log")) {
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
      if (url.includes("/admin/search-log")) {
        return Promise.reject(new Error("boom"));
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    renderPage();
    await screen.findByText(/couldn't load/i);
  });
});
