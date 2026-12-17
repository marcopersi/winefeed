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

  it("shows the admin link for an admin user", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "admin@b.com",
        role: "admin",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    renderHeader();
    await screen.findByText("admin@b.com");
    expect(screen.getByRole("link", { name: "Admin" })).toBeInTheDocument();
  });

  it("does not show the admin link for a plain user", async () => {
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
      screen.queryByRole("link", { name: "Admin" }),
    ).not.toBeInTheDocument();
  });
});
