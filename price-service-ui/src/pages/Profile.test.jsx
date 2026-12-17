import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "../auth/AuthContext.jsx";
import Profile from "./Profile.jsx";

vi.mock("axios");

// Stands in for AuthHeaderStatus (not rendered in this test tree) to
// observe whether AuthContext's `user` state actually cleared, not just
// whether Profile navigated away.
function UserProbe() {
  const { user } = useAuth();
  return (
    <p>{user ? `header shows ${user.email}` : "header shows logged out"}</p>
  );
}

function renderProfile() {
  return render(
    <MemoryRouter initialEntries={["/profile"]}>
      <AuthProvider>
        <UserProbe />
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

  it("shows a specific, actionable message on a 422 (new password fails backend validation)", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    // e.g. a new password over 72 bytes (api/schemas.py) -- without this
    // branch this fell into the generic "something went wrong" message,
    // which a retry can never fix (retroactive PR #201 review finding).
    axios.patch.mockRejectedValue({ response: { status: 422 } });

    renderProfile();
    await screen.findByText("a@b.com");

    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "oldpassword123" },
    });
    fireEvent.change(screen.getByLabelText(/new password/i), {
      target: { value: "newpassword456" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    // Profile has no email field -- must get its own password-only
    // wording, not Register.jsx's "email and password" message (code
    // review finding on the first version of this fix).
    await screen.findByText(/8 to 72 bytes/i);
    expect(screen.queryByText(/email address/i)).not.toBeInTheDocument();
  });

  it("logs out (not a generic error) when the account is locked mid-session (403)", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    // get_current_user's OTHER check (is_locked), distinct from the 401
    // session-expired case -- e.g. an admin locked the account after
    // this session's cookie was issued (code review finding: this used
    // to fall into the generic "something went wrong" message instead of
    // treating the session as unusable).
    axios.patch.mockRejectedValue({ response: { status: 403 } });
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

    await screen.findByText("login page");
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

  it("clears the local session even when the best-effort logout request itself fails", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    axios.patch.mockRejectedValue({ response: { status: 401 } });
    // The logout() call Profile.jsx fires on this 401 branch itself
    // fails (e.g. the same network issue) -- clearSession() must still
    // force the local `user` state to clear (retroactive PR #201 review
    // finding: it used to stay populated, so AuthHeaderStatus etc. kept
    // rendering the stale user as logged in after the redirect).
    axios.post.mockRejectedValue(new Error("network error"));

    renderProfile();
    await screen.findByText("a@b.com");
    await screen.findByText("header shows a@b.com");

    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "whatever" },
    });
    fireEvent.change(screen.getByLabelText(/new password/i), {
      target: { value: "newpassword456" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    await screen.findByText("login page");
    await screen.findByText("header shows logged out");
  });

  it("never truncates a long new password -- no maxLength on the field", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    renderProfile();
    await screen.findByText("a@b.com");
    expect(screen.getByLabelText(/new password/i)).not.toHaveAttribute(
      "maxLength",
    );
  });

  it("shows the MFA settings section for an admin", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "admin@b.com",
        role: "admin",
        created_at: "2026-01-01T00:00:00Z",
        mfa_enabled: false,
      },
    });
    renderProfile();
    await screen.findByText("admin@b.com");
    expect(
      screen.getByRole("button", { name: /enable two-factor/i }),
    ).toBeInTheDocument();
  });

  it("hides the MFA settings section for a non-admin user", async () => {
    axios.get.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
        mfa_enabled: false,
      },
    });
    renderProfile();
    await screen.findByText("a@b.com");
    expect(
      screen.queryByRole("button", { name: /enable two-factor/i }),
    ).not.toBeInTheDocument();
  });
});
