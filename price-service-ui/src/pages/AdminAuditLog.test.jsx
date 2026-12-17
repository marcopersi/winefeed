import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AdminAuditLog from "./AdminAuditLog.jsx";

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

function row(id, action) {
  return {
    id,
    actor_user_id: 1,
    actor_email: "admin@b.com",
    action,
    target_user_id: 2,
    target_email: "plain@b.com",
    occurred_at: "2026-01-10T12:00:00Z",
    ip: "198.51.100.7",
  };
}

function mockGet({ me, page }) {
  axios.get.mockImplementation((url) => {
    if (url.includes("/admin/audit-log")) {
      return Promise.resolve({ data: page });
    }
    return me
      ? Promise.resolve({ data: me })
      : Promise.reject({ response: { status: 401 } });
  });
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/admin/audit-log"]}>
      <AuthProvider>
        <Routes>
          <Route path="/admin/audit-log" element={<AdminAuditLog />} />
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

describe("AdminAuditLog", () => {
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

  it("lists audit-log rows with the full (unmasked) IP and a translated action label", async () => {
    mockGet({
      me: ADMIN_ME,
      page: { results: [row(1, "lock")], total: 1 },
    });
    renderPage();
    await screen.findByText("Locked");
    expect(screen.getByText("198.51.100.7")).toBeInTheDocument();
    expect(screen.getByText("admin@b.com")).toBeInTheDocument();
    expect(screen.getByText("plain@b.com")).toBeInTheDocument();
  });

  it("paginates with Prev/Next", async () => {
    mockGet({
      me: ADMIN_ME,
      page: { results: [row(1, "lock")], total: 120 },
    });
    renderPage();
    await screen.findByText("Locked");

    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/audit-log")) {
        return Promise.resolve({
          data: { results: [row(2, "delete")], total: 120 },
        });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    fireEvent.click(screen.getByRole("button", { name: /next/i }));
    await screen.findByText("Deleted");

    expect(axios.get).toHaveBeenCalledWith(
      "/v1/admin/audit-log",
      expect.objectContaining({ params: { limit: 50, offset: 50 } }),
    );
  });
});
