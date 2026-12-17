import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import Login from "./Login.jsx";

vi.mock("axios");

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={["/login"]}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/profile" element={<p>profile page</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.resetAllMocks();
});

describe("Login", () => {
  it("logs in and navigates to /profile on success", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } }); // initial /auth/me
    axios.post.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });

    renderLogin();
    fireEvent.change(screen.getByLabelText(/email/i), {
      target: { value: "a@b.com" },
    });
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "password123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /log in/i }));

    await waitFor(() => screen.getByText("profile page"));
    expect(axios.post).toHaveBeenCalledWith(
      "/v1/auth/login",
      { email: "a@b.com", password: "password123" },
      expect.objectContaining({ withCredentials: true }),
    );
  });

  it("shows an error message on invalid credentials, without navigating", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockRejectedValue({ response: { status: 401 } });

    renderLogin();
    fireEvent.change(screen.getByLabelText(/email/i), {
      target: { value: "a@b.com" },
    });
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "wrong-password" },
    });
    fireEvent.click(screen.getByRole("button", { name: /log in/i }));

    await screen.findByText(/invalid email or password/i);
    expect(screen.queryByText("profile page")).not.toBeInTheDocument();
  });

  it("shows a generic error (not 'invalid credentials') on a network/5xx failure", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    // No `response` at all -- a network error/timeout, same shape as a
    // real failed axios request with no server reply (retroactive
    // PR #201 review finding: this used to fall into the same branch as
    // a genuine 401, telling a user with a correct password that it was
    // wrong).
    axios.post.mockRejectedValue(new Error("network error"));

    renderLogin();
    fireEvent.change(screen.getByLabelText(/email/i), {
      target: { value: "a@b.com" },
    });
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "password123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /log in/i }));

    await screen.findByText(/something went wrong/i);
    expect(
      screen.queryByText(/invalid email or password/i),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("profile page")).not.toBeInTheDocument();
  });

  it("shows a distinct message for a locked account (403), without navigating", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockRejectedValue({ response: { status: 403 } });

    renderLogin();
    fireEvent.change(screen.getByLabelText(/email/i), {
      target: { value: "a@b.com" },
    });
    fireEvent.change(screen.getByLabelText(/^password$/i), {
      target: { value: "password123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /log in/i }));

    // Must not be shown as "invalid email or password" -- the password
    // may well have been correct (api/auth.py's login()).
    await screen.findByText(/locked/i);
    expect(
      screen.queryByText(/invalid email or password/i),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("profile page")).not.toBeInTheDocument();
  });

  describe("MFA second step (Phase 3b)", () => {
    it("shows a code-entry step instead of navigating when the account requires MFA", async () => {
      axios.get.mockRejectedValue({ response: { status: 401 } });
      axios.post.mockResolvedValueOnce({
        data: { mfa_required: true, pending_token: "pending-tok" },
      });

      renderLogin();
      fireEvent.change(screen.getByLabelText(/email/i), {
        target: { value: "admin@b.com" },
      });
      fireEvent.change(screen.getByLabelText(/^password$/i), {
        target: { value: "password123" },
      });
      fireEvent.click(screen.getByRole("button", { name: /log in/i }));

      await screen.findByText(/two-factor/i);
      expect(screen.queryByText("profile page")).not.toBeInTheDocument();
    });

    it("submits the code against /v1/auth/mfa/verify and navigates on success", async () => {
      axios.get.mockRejectedValue({ response: { status: 401 } });
      axios.post.mockResolvedValueOnce({
        data: { mfa_required: true, pending_token: "pending-tok" },
      });
      axios.post.mockResolvedValueOnce({
        data: {
          email: "admin@b.com",
          role: "admin",
          created_at: "2026-01-01T00:00:00Z",
          mfa_enabled: true,
        },
      });

      renderLogin();
      fireEvent.change(screen.getByLabelText(/email/i), {
        target: { value: "admin@b.com" },
      });
      fireEvent.change(screen.getByLabelText(/^password$/i), {
        target: { value: "password123" },
      });
      fireEvent.click(screen.getByRole("button", { name: /log in/i }));
      await screen.findByText(/two-factor/i);

      fireEvent.change(screen.getByLabelText(/code or backup code/i), {
        target: { value: "123456" },
      });
      fireEvent.click(screen.getByRole("button", { name: /confirm/i }));

      await waitFor(() => screen.getByText("profile page"));
      expect(axios.post).toHaveBeenCalledWith(
        "/v1/auth/mfa/verify",
        { pending_token: "pending-tok", code: "123456" },
        expect.objectContaining({ withCredentials: true }),
      );
    });

    it("shows an invalid-code error and does not navigate on a wrong code", async () => {
      axios.get.mockRejectedValue({ response: { status: 401 } });
      axios.post.mockResolvedValueOnce({
        data: { mfa_required: true, pending_token: "pending-tok" },
      });
      axios.post.mockRejectedValueOnce({ response: { status: 401 } });

      renderLogin();
      fireEvent.change(screen.getByLabelText(/email/i), {
        target: { value: "admin@b.com" },
      });
      fireEvent.change(screen.getByLabelText(/^password$/i), {
        target: { value: "password123" },
      });
      fireEvent.click(screen.getByRole("button", { name: /log in/i }));
      await screen.findByText(/two-factor/i);

      fireEvent.change(screen.getByLabelText(/code or backup code/i), {
        target: { value: "000000" },
      });
      fireEvent.click(screen.getByRole("button", { name: /confirm/i }));

      await screen.findByText(/invalid or expired code/i);
      expect(screen.queryByText("profile page")).not.toBeInTheDocument();
    });

    it("shows a generic error (not 'invalid code') on a network/5xx failure during the MFA step", async () => {
      axios.get.mockRejectedValue({ response: { status: 401 } });
      axios.post.mockResolvedValueOnce({
        data: { mfa_required: true, pending_token: "pending-tok" },
      });
      // No `response` at all -- same shape as a real network error/timeout
      // (same regression class as handleSubmit's own generic branch).
      axios.post.mockRejectedValueOnce(new Error("network error"));

      renderLogin();
      fireEvent.change(screen.getByLabelText(/email/i), {
        target: { value: "admin@b.com" },
      });
      fireEvent.change(screen.getByLabelText(/^password$/i), {
        target: { value: "password123" },
      });
      fireEvent.click(screen.getByRole("button", { name: /log in/i }));
      await screen.findByText(/two-factor/i);

      fireEvent.change(screen.getByLabelText(/code or backup code/i), {
        target: { value: "123456" },
      });
      fireEvent.click(screen.getByRole("button", { name: /confirm/i }));

      await screen.findByText(/something went wrong/i);
      expect(
        screen.queryByText(/invalid or expired code/i),
      ).not.toBeInTheDocument();
      expect(screen.queryByText("profile page")).not.toBeInTheDocument();
    });

    it("cancel on the code-entry step returns to the email/password form", async () => {
      axios.get.mockRejectedValue({ response: { status: 401 } });
      axios.post.mockResolvedValueOnce({
        data: { mfa_required: true, pending_token: "pending-tok" },
      });

      renderLogin();
      fireEvent.change(screen.getByLabelText(/email/i), {
        target: { value: "admin@b.com" },
      });
      fireEvent.change(screen.getByLabelText(/^password$/i), {
        target: { value: "password123" },
      });
      fireEvent.click(screen.getByRole("button", { name: /log in/i }));
      await screen.findByText(/two-factor/i);

      fireEvent.click(screen.getByRole("button", { name: /cancel/i }));

      // Back to the normal login form -- not stuck on a dead pending_token
      // with no way out except a full page reload.
      await screen.findByLabelText(/^password$/i);
      expect(screen.queryByText(/two-factor/i)).not.toBeInTheDocument();
    });
  });
});
