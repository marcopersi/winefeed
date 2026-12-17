import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import MfaSettings from "./MfaSettings.jsx";

vi.mock("axios");

// useForceLogout() (called unconditionally by MfaSettings for its 401/403
// handling) needs both an AuthProvider (useAuth()) and a Router
// (useNavigate()) in the tree, like AdminUsers.test.jsx/Profile.test.jsx.
function renderSettings(user, onMfaChanged = vi.fn()) {
  render(
    <MemoryRouter initialEntries={["/profile"]}>
      <AuthProvider>
        <Routes>
          <Route
            path="/profile"
            element={<MfaSettings user={user} onMfaChanged={onMfaChanged} />}
          />
          <Route path="/login" element={<p>login page</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
  return onMfaChanged;
}

afterEach(() => {
  vi.resetAllMocks();
});

describe("MfaSettings", () => {
  it("shows the enable button when MFA is not enabled", () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    renderSettings({ mfa_enabled: false });
    expect(
      screen.getByRole("button", { name: /enable two-factor/i }),
    ).toBeInTheDocument();
  });

  it("shows disable/regenerate buttons when MFA is already enabled", () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    renderSettings({ mfa_enabled: true });
    expect(
      screen.getByRole("button", { name: /disable two-factor/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /new backup codes/i }),
    ).toBeInTheDocument();
  });

  it("enroll flow: password -> QR/secret -> code -> backup codes shown once, onMfaChanged called", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post
      .mockResolvedValueOnce({
        data: { secret: "ABC123SECRET", otpauth_uri: "otpauth://totp/x" },
      })
      .mockResolvedValueOnce({
        data: { backup_codes: ["AAAA111111", "BBBB222222"] },
      });
    const onMfaChanged = renderSettings({ mfa_enabled: false });

    fireEvent.click(screen.getByRole("button", { name: /enable two-factor/i }));
    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "password123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));

    await screen.findByText("ABC123SECRET");
    expect(axios.post).toHaveBeenCalledWith(
      "/v1/auth/mfa/enroll/start",
      { current_password: "password123" },
      expect.objectContaining({ withCredentials: true }),
    );

    fireEvent.change(screen.getByLabelText(/6-digit code/i), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^confirm$/i }));

    await screen.findByText("AAAA111111");
    expect(screen.getByText("BBBB222222")).toBeInTheDocument();
    await waitFor(() => expect(onMfaChanged).toHaveBeenCalled());
  });

  it("enroll/start shows a wrong-password error and stays on the password step", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockRejectedValue({ response: { status: 400 } });
    renderSettings({ mfa_enabled: false });

    fireEvent.click(screen.getByRole("button", { name: /enable two-factor/i }));
    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "wrong" },
    });
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));

    await screen.findByText(/current password is incorrect/i);
    expect(screen.queryByLabelText(/6-digit code/i)).not.toBeInTheDocument();
  });

  it("enroll/start can be cancelled back to idle", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    renderSettings({ mfa_enabled: false });

    fireEvent.click(screen.getByRole("button", { name: /enable two-factor/i }));
    await screen.findByLabelText(/current password/i);
    fireEvent.click(screen.getByRole("button", { name: /cancel/i }));

    expect(
      screen.getByRole("button", { name: /enable two-factor/i }),
    ).toBeInTheDocument();
  });

  it("enroll/verify with a wrong code shows an invalid-code message (422)", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post
      .mockResolvedValueOnce({
        data: { secret: "ABC123SECRET", otpauth_uri: "otpauth://totp/x" },
      })
      .mockRejectedValueOnce({ response: { status: 422 } });
    renderSettings({ mfa_enabled: false });

    fireEvent.click(screen.getByRole("button", { name: /enable two-factor/i }));
    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "password123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));
    await screen.findByText("ABC123SECRET");

    fireEvent.change(screen.getByLabelText(/6-digit code/i), {
      target: { value: "000000" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^confirm$/i }));

    await screen.findByText(/invalid or expired code/i);
  });

  it("a 401/403 on enroll/verify forces a logout instead of showing a code error", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post
      .mockResolvedValueOnce({
        data: { secret: "ABC123SECRET", otpauth_uri: "otpauth://totp/x" },
      })
      .mockRejectedValueOnce({ response: { status: 401 } }) // enroll/verify: session died
      .mockResolvedValue({}); // logout()'s own POST
    renderSettings({ mfa_enabled: false });

    fireEvent.click(screen.getByRole("button", { name: /enable two-factor/i }));
    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "password123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));
    await screen.findByText("ABC123SECRET");

    fireEvent.change(screen.getByLabelText(/6-digit code/i), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^confirm$/i }));

    await screen.findByText("login page");
    expect(
      screen.queryByText(/invalid or expired code/i),
    ).not.toBeInTheDocument();
  });

  it("disable flow calls the API with both password and code, then refreshes", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockResolvedValue({ status: 204 });
    const onMfaChanged = renderSettings({ mfa_enabled: true });

    fireEvent.click(
      screen.getByRole("button", { name: /disable two-factor/i }),
    );
    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "password123" },
    });
    fireEvent.change(screen.getByLabelText(/code or backup code/i), {
      target: { value: "123456" },
    });
    fireEvent.click(
      screen.getAllByRole("button", { name: /disable two-factor/i })[0],
    );

    await waitFor(() =>
      expect(axios.post).toHaveBeenCalledWith(
        "/v1/auth/mfa/disable",
        { current_password: "password123", code: "123456" },
        expect.objectContaining({ withCredentials: true }),
      ),
    );
    await waitFor(() => expect(onMfaChanged).toHaveBeenCalled());
    // The only feedback that anything happened besides the button
    // swapping back -- easy to miss otherwise.
    await screen.findByText(/has been disabled/i);
  });

  it("disable with a 409 shows 'not enabled', distinct from enroll/start's 'already enabled'", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockRejectedValue({ response: { status: 409 } });
    renderSettings({ mfa_enabled: true });

    fireEvent.click(
      screen.getByRole("button", { name: /disable two-factor/i }),
    );
    fireEvent.change(screen.getByLabelText(/current password/i), {
      target: { value: "password123" },
    });
    fireEvent.change(screen.getByLabelText(/code or backup code/i), {
      target: { value: "123456" },
    });
    fireEvent.click(
      screen.getAllByRole("button", { name: /disable two-factor/i })[0],
    );

    await screen.findByText(/not enabled/i);
    expect(screen.queryByText(/already enabled/i)).not.toBeInTheDocument();
  });

  it("a 429 while locked out shows a distinct 'too many attempts' message", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockRejectedValue({ response: { status: 429 } });
    renderSettings({ mfa_enabled: true });

    fireEvent.click(screen.getByRole("button", { name: /new backup codes/i }));
    fireEvent.change(screen.getByLabelText(/code or backup code/i), {
      target: { value: "123456" },
    });
    fireEvent.click(
      screen.getAllByRole("button", { name: /new backup codes/i })[0],
    );

    await screen.findByText(/too many failed attempts/i);
  });

  it("regenerate flow shows the new codes once and does not call onMfaChanged", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockResolvedValue({
      data: { backup_codes: ["CCCC333333"] },
    });
    const onMfaChanged = renderSettings({ mfa_enabled: true });

    fireEvent.click(screen.getByRole("button", { name: /new backup codes/i }));
    fireEvent.change(screen.getByLabelText(/code or backup code/i), {
      target: { value: "123456" },
    });
    fireEvent.click(
      screen.getAllByRole("button", { name: /new backup codes/i })[0],
    );

    await screen.findByText("CCCC333333");
    // Regenerating codes doesn't change mfa_enabled -- no need to refetch
    // the user, unlike enroll/disable.
    expect(onMfaChanged).not.toHaveBeenCalled();
  });
});
