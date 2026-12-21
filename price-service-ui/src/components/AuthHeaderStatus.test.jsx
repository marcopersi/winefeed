import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AuthHeaderStatus from "./AuthHeaderStatus.jsx";

vi.mock("axios");

function renderHeader() {
  return render(
    <MemoryRouter initialEntries={["/profile"]}>
      <AuthProvider>
        <AuthHeaderStatus />
        <Routes>
          <Route path="/search" element={<p>search page</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.resetAllMocks();
});

describe("AuthHeaderStatus", () => {
  it("shows login and register as prominent buttons when logged out", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    renderHeader();

    const loginLink = await screen.findByRole("link", { name: "Log in" });
    const registerLink = await screen.findByRole("link", { name: "Register" });
    expect(loginLink).toHaveAttribute("href", "/login");
    expect(loginLink.className).toContain("app-auth-link--outline");
    expect(registerLink).toHaveAttribute("href", "/register");
    expect(registerLink.className).toContain("app-auth-link--primary");
  });

  it("stays logged in and doesn't navigate when the logout request fails", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    axios.post.mockRejectedValue(new Error("network error"));

    renderHeader();
    await screen.findByText("a@b.com");

    fireEvent.click(screen.getByRole("button", { name: /log out/i }));

    // Give the rejected logout() a tick to settle, then assert nothing
    // about the logged-in state changed (AuthContext.jsx only flips to
    // logged-out once the server request actually succeeds).
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    expect(screen.getByText("a@b.com")).toBeInTheDocument();
    expect(screen.queryByText("search page")).not.toBeInTheDocument();
  });

  it("shows an Admin menu for an admin user, with all 5 nav links once opened", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "admin@b.com",
        role: "admin",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    renderHeader();
    await screen.findByText("admin@b.com");

    const trigger = screen.getByRole("button", { name: "Admin" });
    expect(
      screen.queryByRole("menuitem", { name: "User management" }),
    ).not.toBeInTheDocument();

    fireEvent.click(trigger);

    expect(
      screen.getByRole("menuitem", { name: "User management" }),
    ).toHaveAttribute("href", "/admin/users");
    expect(
      screen.getByRole("menuitem", { name: "Search log" }),
    ).toHaveAttribute("href", "/admin/search-log");
    expect(screen.getByRole("menuitem", { name: "Audit log" })).toHaveAttribute(
      "href",
      "/admin/audit-log",
    );
    expect(screen.getByRole("menuitem", { name: "Dashboard" })).toHaveAttribute(
      "href",
      "/admin/dashboard",
    );
    expect(
      screen.getByRole("menuitem", { name: "Catalog scanner" }),
    ).toHaveAttribute("href", "/admin/catalog-scans");
  });

  it("does not show the Admin menu for a plain user", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    renderHeader();
    await screen.findByText("a@b.com");
    expect(
      screen.queryByRole("button", { name: "Admin" }),
    ).not.toBeInTheDocument();
  });
});
