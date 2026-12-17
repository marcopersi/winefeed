import { act, fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "./AuthContext.jsx";

vi.mock("axios");

function Probe() {
  const { user, loading, login, completeMfaLogin } = useAuth();
  return (
    <>
      {loading ? (
        <p>loading</p>
      ) : (
        <p>{user ? `logged in as ${user.email}` : "logged out"}</p>
      )}
      <button onClick={() => login("a@b.com", "password123")}>do-login</button>
      <button
        onClick={() =>
          completeMfaLogin({
            email: "a@b.com",
            role: "admin",
            created_at: "2026-01-01T00:00:00Z",
            mfa_enabled: true,
          })
        }
      >
        do-complete-mfa-login
      </button>
    </>
  );
}

function renderProbe() {
  return render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  );
}

afterEach(() => {
  vi.resetAllMocks();
  vi.useRealTimers();
});

describe("AuthProvider mount probe", () => {
  it("treats a 401 as a definitive logged-out state, with no retry", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    renderProbe();

    await screen.findByText("logged out");
    // A single call -- a 401 is conclusive, must not trigger the retry
    // meant for inconclusive (network/5xx) failures.
    expect(axios.get).toHaveBeenCalledTimes(1);
  });

  it("retries once on a network/5xx failure instead of permanently showing logged-out", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    // First call: no `response` at all, same shape as a real network
    // error/timeout. Second call (the retry): succeeds, proving a
    // transient blip doesn't permanently log out a user with a valid
    // session cookie (retroactive PR #201 review finding).
    axios.get
      .mockRejectedValueOnce(new Error("network error"))
      .mockResolvedValueOnce({
        data: {
          email: "a@b.com",
          role: "user",
          created_at: "2026-01-01T00:00:00Z",
        },
      });

    renderProbe();
    await screen.findByText("loading");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    await screen.findByText("logged in as a@b.com");
    expect(axios.get).toHaveBeenCalledTimes(2);
  });

  it("gives up and shows logged-out if the retry also fails", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    axios.get.mockRejectedValue(new Error("network error"));

    renderProbe();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    await screen.findByText("logged out");
    expect(axios.get).toHaveBeenCalledTimes(2);
  });

  it("treats a 403 (locked account) as conclusive too, with no retry", async () => {
    axios.get.mockRejectedValue({ response: { status: 403 } });
    renderProbe();

    await screen.findByText("logged out");
    // Only a genuinely inconclusive failure (no response, or 5xx)
    // should wait and retry -- a locked account's 403 is a real,
    // conclusive answer and must not be delayed by a second.
    expect(axios.get).toHaveBeenCalledTimes(1);
  });

  it("doesn't get stuck on 'loading' forever when login() wins a race against a rejecting mount-probe", async () => {
    // Deferred promise: full manual control over exactly when the mount
    // probe's GET /v1/auth/me settles, so login() can be made to resolve
    // *while it's still pending* -- the regression this guards against
    // (retroactive PR #201 review finding) returned early on this exact
    // race without ever calling setLoading(false), leaving the app
    // stuck rendering nothing/"loading" forever.
    let rejectProbe;
    const probePromise = new Promise((_resolve, reject) => {
      rejectProbe = reject;
    });
    axios.get.mockReturnValue(probePromise);
    axios.post.mockResolvedValue({
      data: {
        email: "a@b.com",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
    });

    renderProbe();
    await screen.findByText("loading");

    // login() resolves while the mount probe is still pending -- Probe
    // keeps showing "loading" regardless (that's `loading`'s own
    // meaning: the initial probe hasn't settled yet, same as the real
    // AuthHeaderStatus/Profile `if (loading) return null` gating).
    await act(async () => {
      fireEvent.click(screen.getByText("do-login"));
    });
    screen.getByText("loading");

    // The still-pending mount probe now rejects -- moot (login() already
    // resolved auth state), but must still clear `loading`, not leave
    // the page stuck forever, and must not overwrite the user login()
    // already set.
    await act(async () => {
      rejectProbe(new Error("network error"));
      await probePromise.catch(() => {});
    });

    await screen.findByText("logged in as a@b.com");
    expect(screen.queryByText("loading")).not.toBeInTheDocument();
  });

  it("login() does not set a user when the account requires MFA (Phase 3b)", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    axios.post.mockResolvedValue({
      data: { mfa_required: true, pending_token: "tok" },
    });

    renderProbe();
    await screen.findByText("logged out");

    await act(async () => {
      fireEvent.click(screen.getByText("do-login"));
    });

    // Still logged out -- no session was created server-side either, so
    // setting `user` here would be a lie the real app can't back up.
    await screen.findByText("logged out");
  });

  it("completeMfaLogin() sets the user, mirroring login()'s own non-MFA success", async () => {
    axios.get.mockRejectedValue({ response: { status: 401 } });
    renderProbe();
    await screen.findByText("logged out");

    await act(async () => {
      fireEvent.click(screen.getByText("do-complete-mfa-login"));
    });

    await screen.findByText("logged in as a@b.com");
  });
});
