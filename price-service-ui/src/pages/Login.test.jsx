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
});
