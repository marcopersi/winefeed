import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AdminUsers from "./AdminUsers.jsx";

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

const USERS = [
  {
    id: 1,
    email: "admin@b.com",
    role: "admin",
    is_locked: false,
    is_deleted: false,
    created_at: "2026-01-01T00:00:00Z",
    has_active_session: true,
    is_online: true,
    last_seen_at: "2026-01-10T00:00:00Z",
  },
  {
    id: 2,
    email: "plain@b.com",
    role: "user",
    is_locked: false,
    is_deleted: false,
    created_at: "2026-01-02T00:00:00Z",
    has_active_session: false,
    is_online: false,
    last_seen_at: null,
  },
  {
    id: 3,
    email: "third@b.com",
    role: "user",
    is_locked: false,
    is_deleted: false,
    created_at: "2026-01-03T00:00:00Z",
    has_active_session: false,
    is_online: false,
    last_seen_at: null,
  },
];

// axios.get serves two different endpoints here (AuthContext's own
// fetchMe probe AND AdminUsers' fetchAdminUsers call) -- route by URL
// instead of a single blanket mockResolvedValue.
function mockGet({ me, users, usersError }) {
  axios.get.mockImplementation((url) => {
    if (url.includes("/admin/users")) {
      return usersError
        ? Promise.reject(usersError)
        : Promise.resolve({ data: users });
    }
    return me
      ? Promise.resolve({ data: me })
      : Promise.reject({ response: { status: 401 } });
  });
}

function renderAdminUsers() {
  return render(
    <MemoryRouter initialEntries={["/admin/users"]}>
      <AuthProvider>
        <Routes>
          <Route path="/admin/users" element={<AdminUsers />} />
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

describe("AdminUsers", () => {
  it("redirects to /login when there is no session", async () => {
    mockGet({ me: null });
    renderAdminUsers();
    await screen.findByText("login page");
  });

  it("redirects to /search for a non-admin user", async () => {
    mockGet({ me: PLAIN_ME });
    renderAdminUsers();
    await screen.findByText("search page");
  });

  it("lists users with their logged-in/online status and last-seen date and time", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    renderAdminUsers();
    await screen.findByText("admin@b.com");
    expect(screen.getByText("plain@b.com")).toBeInTheDocument();

    const adminRow = screen.getByText("admin@b.com").closest("tr");
    expect(adminRow).toHaveTextContent("Yes"); // has_active_session
    // last_seen_at is a full timestamp -- "when" needs the time, not
    // just the day (a bare date can't tell two sessions on the same day
    // apart). Intl formats "10:00" as "10:00 AM"/"10:00"/"10.00" etc.
    // depending on locale -- just assert a time separator is present,
    // not the exact locale-dependent string. Also assert the UTC zone
    // label is shown (timeZoneName: "short" in formatLastSeen) so an
    // admin never misreads it as their own local time, and so a
    // regression dropping that option silently fails here.
    expect(adminRow.textContent).toMatch(/2026.*\d{1,2}[:.]\d{2}.*UTC/);

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    expect(plainRow).toHaveTextContent("No");
    expect(plainRow).toHaveTextContent("Never");
  });

  it("shows no lock/delete buttons on the admin row", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    renderAdminUsers();
    await screen.findByText("admin@b.com");
    const adminRow = screen.getByText("admin@b.com").closest("tr");
    expect(adminRow).not.toHaveTextContent("Lock");
    expect(adminRow).not.toHaveTextContent("Delete");
  });

  it("shows an error when the user list fails to load", async () => {
    mockGet({ me: ADMIN_ME, usersError: new Error("network error") });
    renderAdminUsers();
    await screen.findByText(/couldn't load the user list/i);
  });

  it("locks a user on click", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    axios.patch.mockResolvedValue({
      data: { ...USERS[1], is_locked: true },
    });
    renderAdminUsers();
    await screen.findByText("plain@b.com");

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    fireEvent.click(within(plainRow).getByRole("button", { name: /^lock$/i }));

    await waitFor(() => expect(plainRow).toHaveTextContent("Locked"));
    expect(axios.patch).toHaveBeenCalledWith(
      "/v1/admin/users/2",
      { is_locked: true },
      expect.objectContaining({ withCredentials: true }),
    );
  });

  it("does not call the delete API on a single click -- requires a second confirm click", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    axios.delete.mockResolvedValue({ data: {} });
    renderAdminUsers();
    await screen.findByText("plain@b.com");

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    fireEvent.click(
      within(plainRow).getByRole("button", { name: /^delete$/i }),
    );

    // Armed, but not yet confirmed -- the API must not have been called.
    await screen.findByText(/cannot be undone/i);
    expect(axios.delete).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /yes, delete/i }));
    await waitFor(() =>
      expect(axios.delete).toHaveBeenCalledWith(
        "/v1/admin/users/2",
        expect.objectContaining({ withCredentials: true }),
      ),
    );
  });

  it("cancelling the delete confirmation leaves the user untouched", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    renderAdminUsers();
    await screen.findByText("plain@b.com");

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    fireEvent.click(
      within(plainRow).getByRole("button", { name: /^delete$/i }),
    );
    await screen.findByText(/cannot be undone/i);

    fireEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(screen.queryByText(/cannot be undone/i)).not.toBeInTheDocument();
    expect(axios.delete).not.toHaveBeenCalled();
  });

  it("logs out and redirects to /login when the user list fails to load with a 401 (session expired)", async () => {
    mockGet({ me: ADMIN_ME, usersError: { response: { status: 401 } } });
    axios.post.mockResolvedValue({ data: {} });
    renderAdminUsers();
    await screen.findByText("login page");
    // Not the generic "couldn't load" message -- a retry could never fix
    // an expired session either way (same reasoning as Profile.jsx's own
    // 401/403 branch).
    expect(
      screen.queryByText(/couldn't load the user list/i),
    ).not.toBeInTheDocument();
  });

  it("logs out and redirects to /login when a lock action gets 403 (account locked mid-session)", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    axios.patch.mockRejectedValue({ response: { status: 403 } });
    axios.post.mockResolvedValue({ data: {} });
    renderAdminUsers();
    await screen.findByText("plain@b.com");

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    fireEvent.click(within(plainRow).getByRole("button", { name: /^lock$/i }));

    await screen.findByText("login page");
  });

  it("reloads the list (instead of a generic error) when a lock action returns 409 (row became stale)", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    axios.patch.mockRejectedValue({ response: { status: 409 } });
    renderAdminUsers();
    await screen.findByText("plain@b.com");
    const callsBefore = axios.get.mock.calls.filter((c) =>
      c[0].includes("/admin/users"),
    ).length;

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    fireEvent.click(within(plainRow).getByRole("button", { name: /^lock$/i }));

    await waitFor(() => {
      const callsAfter = axios.get.mock.calls.filter((c) =>
        c[0].includes("/admin/users"),
      ).length;
      expect(callsAfter).toBeGreaterThan(callsBefore);
    });
    expect(
      screen.queryByText(/something went wrong|try again/i),
    ).not.toBeInTheDocument();
  });

  it("starting an action on one row does not re-enable another row's buttons mid-flight", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    let resolvePlainPatch;
    axios.patch.mockImplementation((url) => {
      if (url === "/v1/admin/users/2") {
        return new Promise((resolve) => {
          resolvePlainPatch = () =>
            resolve({ data: { ...USERS[1], is_locked: true } });
        });
      }
      return Promise.resolve({ data: { ...USERS[2], is_locked: true } });
    });
    renderAdminUsers();
    await screen.findByText("plain@b.com");

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    const thirdRow = screen.getByText("third@b.com").closest("tr");
    const plainLockButton = within(plainRow).getByRole("button", {
      name: /^lock$/i,
    });
    fireEvent.click(plainLockButton);
    // Still in flight -- its own row's button must be disabled.
    expect(plainLockButton).toBeDisabled();

    fireEvent.click(within(thirdRow).getByRole("button", { name: /^lock$/i }));
    await waitFor(() => expect(thirdRow).toHaveTextContent("Locked"));

    // A single shared "pending id" (instead of a set, one per row) would
    // have cleared plain@b.com's disabled state the moment third@b.com's
    // own action started, even though plain@b.com's PATCH never resolved.
    expect(plainLockButton).toBeDisabled();

    resolvePlainPatch();
    await waitFor(() => expect(plainRow).toHaveTextContent("Locked"));
  });

  it("shows a user's session/activity history on demand (Phase 3c)", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    axios.get.mockImplementation((url) => {
      if (url === "/v1/admin/users/2/sessions") {
        return Promise.resolve({
          data: {
            sessions: [
              {
                id: "s1",
                created_at: "2026-01-02T00:00:00Z",
                revoked_at: null,
                user_agent: "curl/8.7.1",
                ip: "127.0.0.1",
                activity: ["2026-01-02T01:00:00Z", "2026-01-02T02:00:00Z"],
              },
            ],
          },
        });
      }
      if (url.includes("/admin/users")) {
        return Promise.resolve({ data: USERS });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    renderAdminUsers();
    await screen.findByText("plain@b.com");

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    fireEvent.click(within(plainRow).getByRole("button", { name: /history/i }));

    await screen.findByText("curl/8.7.1");
    expect(axios.get).toHaveBeenCalledWith(
      "/v1/admin/users/2/sessions",
      expect.objectContaining({ withCredentials: true }),
    );

    // Toggling again hides it without a second request.
    fireEvent.click(
      within(plainRow).getByRole("button", { name: /hide history/i }),
    );
    expect(screen.queryByText("curl/8.7.1")).not.toBeInTheDocument();
  });

  it("a slow-resolving history fetch for one row never overwrites a later row's history", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    let resolvePlainSessions;
    axios.get.mockImplementation((url) => {
      if (url === "/v1/admin/users/2/sessions") {
        return new Promise((resolve) => {
          resolvePlainSessions = () =>
            resolve({
              data: {
                sessions: [
                  {
                    id: "slow",
                    created_at: "2026-01-02T00:00:00Z",
                    revoked_at: null,
                    user_agent: "slow-row-agent",
                    ip: "127.0.0.1",
                    activity: [],
                  },
                ],
              },
            });
        });
      }
      if (url === "/v1/admin/users/3/sessions") {
        return Promise.resolve({
          data: {
            sessions: [
              {
                id: "fast",
                created_at: "2026-01-03T00:00:00Z",
                revoked_at: null,
                user_agent: "fast-row-agent",
                ip: "127.0.0.2",
                activity: [],
              },
            ],
          },
        });
      }
      if (url.includes("/admin/users")) {
        return Promise.resolve({ data: USERS });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    renderAdminUsers();
    await screen.findByText("plain@b.com");

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    const thirdRow = screen.getByText("third@b.com").closest("tr");

    // Open the slow row first (its fetch never resolves yet), then
    // switch to the fast row before the slow one comes back.
    fireEvent.click(within(plainRow).getByRole("button", { name: /history/i }));
    fireEvent.click(within(thirdRow).getByRole("button", { name: /history/i }));

    await screen.findByText("fast-row-agent");

    // The slow row's response arrives late -- it must be discarded, not
    // overwrite the now-displayed fast row.
    resolvePlainSessions();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByText("fast-row-agent")).toBeInTheDocument();
    expect(screen.queryByText("slow-row-agent")).not.toBeInTheDocument();
  });

  it("logs out and redirects to /login when loading history gets 401", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    axios.get.mockImplementation((url) => {
      if (url === "/v1/admin/users/2/sessions") {
        return Promise.reject({ response: { status: 401 } });
      }
      if (url.includes("/admin/users")) {
        return Promise.resolve({ data: USERS });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    axios.post.mockResolvedValue({ data: {} });
    renderAdminUsers();
    await screen.findByText("plain@b.com");

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    fireEvent.click(within(plainRow).getByRole("button", { name: /history/i }));

    await screen.findByText("login page");
  });

  it("reloads the list when a delete confirmation returns 404 (row already gone)", async () => {
    mockGet({ me: ADMIN_ME, users: USERS });
    axios.delete.mockRejectedValue({ response: { status: 404 } });
    renderAdminUsers();
    await screen.findByText("plain@b.com");
    const callsBefore = axios.get.mock.calls.filter((c) =>
      c[0].includes("/admin/users"),
    ).length;

    const plainRow = screen.getByText("plain@b.com").closest("tr");
    fireEvent.click(
      within(plainRow).getByRole("button", { name: /^delete$/i }),
    );
    await screen.findByText(/cannot be undone/i);
    fireEvent.click(screen.getByRole("button", { name: /yes, delete/i }));

    await waitFor(() => {
      const callsAfter = axios.get.mock.calls.filter((c) =>
        c[0].includes("/admin/users"),
      ).length;
      expect(callsAfter).toBeGreaterThan(callsBefore);
    });
  });
});
