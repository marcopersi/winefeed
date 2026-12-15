import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import Register from "./Register.jsx";

vi.mock("axios");

function renderRegister() {
  return render(
    <MemoryRouter initialEntries={["/register"]}>
      <AuthProvider>
        <Routes>
          <Route path="/register" element={<Register />} />
          <Route path="/profile" element={<p>profile page</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.resetAllMocks();
});

function fillForm({
  email = "a@b.com",
  password = "password123",
  acceptTos = true,
} = {}) {
  fireEvent.change(screen.getByLabelText(/email/i), {
    target: { value: email },
  });
  fireEvent.change(screen.getByLabelText(/^password$/i), {
    target: { value: password },
  });
  if (acceptTos) {
    fireEvent.click(screen.getByRole("checkbox"));
  }
}

describe("Register", () => {
  it("links the ToS checkbox to the actual ToS text, not just a label", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    renderRegister();
    expect(
      screen.getByRole("link", { name: /terms of service/i }),
    ).toHaveAttribute("href", "/tos");
  });

  it("registers, logs in, and navigates to /profile", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post
      .mockResolvedValueOnce({ data: { email: "a@b.com", role: "user" } }) // register
      .mockResolvedValueOnce({
        data: {
          email: "a@b.com",
          role: "user",
          created_at: "2026-01-01T00:00:00Z",
        },
      }); // the auto-login that follows

    renderRegister();
    fillForm();
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => screen.getByText("profile page"));
    expect(axios.post).toHaveBeenNthCalledWith(
      1,
      "/v1/auth/register",
      { email: "a@b.com", password: "password123", tos_accepted: true },
      expect.objectContaining({ withCredentials: true }),
    );
  });

  it("the ToS checkbox is required before submission reaches the backend", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });

    renderRegister();
    fillForm({ acceptTos: false });
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));

    // Native HTML5 `required` blocks the submit handler -- no POST fires.
    expect(axios.post).not.toHaveBeenCalled();
  });

  it("shows a specific message when the email is already taken", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockRejectedValue({ response: { status: 409 } });

    renderRegister();
    fillForm();
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));

    await screen.findByText(/already exists/i);
  });
});
