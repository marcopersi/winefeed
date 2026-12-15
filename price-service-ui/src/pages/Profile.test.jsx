import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import Profile from "./Profile.jsx";

vi.mock("axios");

function renderProfile() {
  return render(
    <MemoryRouter initialEntries={["/profile"]}>
      <AuthProvider>
        <Routes>
          <Route path="/profile" element={<Profile />} />
          <Route path="/login" element={<p>login page</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.resetAllMocks();
});

describe("Profile", () => {
  it("redirects to /login when there is no session", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    renderProfile();
    await screen.findByText("login page");
  });

  it("shows the logged-in user's email and role", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "admin@b.com",
        role: "admin",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    renderProfile();
    await screen.findByText("admin@b.com");
    // "Admin · Member since ..." is one concatenated text node (no
    // separate element wraps the role alone) -- match the whole line.
    expect(document.querySelector(".profile-meta").textContent).toMatch(
      /^Admin/,
    );
  });

  it("changes the password and shows a success message", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    axios.patch.mockResolvedValue({ data: {} });

    renderProfile();
    await screen.findByText("a@b.com");

    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "oldpassword123" },
    });
    fireEvent.change(screen.getByLabelText(/new password/i), {
      target: { value: "newpassword456" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    await screen.findByText(/password changed/i);
    expect(axios.patch).toHaveBeenCalledWith(
      "/v1/auth/me",
      { current_password: "oldpassword123", new_password: "newpassword456" },
      expect.objectContaining({ withCredentials: true }),
    );
  });

  it("shows an error when the current password is wrong (400)", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    axios.patch.mockRejectedValue({ response: { status: 400 } });

    renderProfile();
    await screen.findByText("a@b.com");

    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "wrong" },
    });
    fireEvent.change(screen.getByLabelText(/new password/i), {
      target: { value: "newpassword456" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    await waitFor(() =>
      expect(
        screen.getByText(/current password is incorrect/i),
      ).toBeInTheDocument(),
    );
  });

  it("logs out and redirects to /login on a 401 (session expired mid-form)", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    axios.patch.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockResolvedValue({ data: {} });

    renderProfile();
    await screen.findByText("a@b.com");

    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "whatever" },
    });
    fireEvent.change(screen.getByLabelText(/new password/i), {
      target: { value: "newpassword456" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    // Must not be misreported as "current password is incorrect" -- the
    // session check in get_current_user ran first, before that comparison
    // even happened (api/auth.py's update_me).
    await screen.findByText("login page");
    expect(
      screen.queryByText(/current password is incorrect/i),
    ).not.toBeInTheDocument();
  });
});
