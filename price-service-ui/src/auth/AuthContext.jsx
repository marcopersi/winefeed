import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import * as api from "../lib/api.js";

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  // Set as soon as login/register/logout resolves the session explicitly,
  // so the mount-effect's fetchMe() -- still in flight on a slow
  // connection -- doesn't later overwrite that with a stale result (e.g.
  // a user who logs in before the initial probe settles would otherwise
  // get silently logged back out once it does).
  const authResolvedRef = useRef(false);

  useEffect(() => {
    let cancelled = false;
    let retried = false;
    let retryTimer = null;

    function probe() {
      api
        .fetchMe()
        .then((resp) => {
          if (cancelled) return;
          if (!authResolvedRef.current) setUser(resp.data);
          setLoading(false);
        })
        .catch((err) => {
          if (cancelled) return;
          if (authResolvedRef.current) {
            // An explicit login()/register()/logout() already resolved
            // auth state while this probe was still in flight -- its
            // result is moot (don't touch `user`), but `loading` must
            // still clear here, since nothing else will: returning
            // early without this left `loading` stuck at `true` forever
            // whenever that race landed on a rejected probe.
            setLoading(false);
            return;
          }
          const status = err.response?.status;
          // Inconclusive = no response at all (network error/timeout) or
          // a 5xx (e.g. auth_db.with_conn's own 503 path) -- a valid
          // session cookie may still exist, so one bounded retry avoids
          // permanently showing a logged-in user as logged out until
          // their next full page reload. Any other status (401 = no
          // session, 403 = locked, ...) is conclusive and must not wait
          // a second before showing it.
          // Trade-off, accepted on purpose: this roughly doubles the
          // worst case `loading` stays true (two full request timeouts
          // -- lib/api.js's TIMEOUT_MS -- plus this delay, instead of
          // one) in exchange for not showing a validly logged-in user as
          // logged out on a single transient blip. Not shortened further
          // here since lib/api.js's TIMEOUT_MS is shared across every
          // request in the app, not just this probe.
          const inconclusive = status === undefined || status >= 500;
          if (inconclusive && !retried) {
            retried = true;
            retryTimer = setTimeout(probe, 1000);
            return;
          }
          setUser(null);
          setLoading(false);
        });
    }

    probe();
    return () => {
      cancelled = true;
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, []);

  const login = useCallback(async (email, password) => {
    const resp = await api.login(email, password);
    // Phase 3b "MFA/TOTP": an account with MFA enabled gets no session
    // here -- api/auth.py's login() deliberately withholds the cookie
    // until the second step (completeMfaLogin below) succeeds too, so
    // `user`/authResolvedRef must NOT be touched on this branch.
    if (resp.data.mfa_required) {
      return resp.data;
    }
    authResolvedRef.current = true;
    setUser(resp.data);
    return resp.data;
  }, []);

  // Called by Login.jsx once the MFA second step (api.verifyMfaLogin) has
  // actually succeeded -- mirrors login()'s own non-MFA success branch,
  // just fed from a different endpoint's response.
  const completeMfaLogin = useCallback((userData) => {
    authResolvedRef.current = true;
    setUser(userData);
  }, []);

  // Re-fetches the current user from the server and updates local state --
  // used after an MFA enrollment/disable change, which the server already
  // committed but which `user` (set at login/register time) doesn't yet
  // reflect.
  const refreshUser = useCallback(async () => {
    const resp = await api.fetchMe();
    setUser(resp.data);
  }, []);

  // Registration logs the account straight in (one submit, not a
  // register-then-separately-log-in round trip) -- the backend already
  // requires the same credentials to succeed at both.
  const register = useCallback(
    async (email, password, tosAccepted) => {
      await api.register(email, password, tosAccepted);
      try {
        return await login(email, password);
      } catch (err) {
        // The account now exists (the register() call above already
        // succeeded/committed) even though this immediate auto-login
        // failed (e.g. a transient network blip). Marking the error lets
        // Register.jsx tell the user to just log in instead of retrying
        // register with the same email, which would only get a
        // confusing 409 "already exists" with no hint why.
        err.accountCreatedButLoginFailed = true;
        throw err;
      }
    },
    [login],
  );

  const logout = useCallback(async () => {
    // Only flip to logged-out once the server has actually revoked the
    // session -- setting local state unconditionally would show "Log
    // in" while the HttpOnly cookie (and its server-side session row)
    // are still live, so a reload would just log the user back in. A
    // failed request rethrows; callers that want a best-effort logout
    // regardless (Profile.jsx's 401 branch, where the session is already
    // known dead) catch it themselves and fall back to clearSession().
    authResolvedRef.current = true;
    await api.logout();
    setUser(null);
  }, []);

  // For callers that already know -- independently of this specific
  // logout() call's own success/failure -- that the session is dead
  // server-side (e.g. Profile.jsx just got a 401 from a different
  // request). Clears local state unconditionally, unlike logout() above.
  const clearSession = useCallback(() => {
    authResolvedRef.current = true;
    setUser(null);
  }, []);

  const value = useMemo(
    () => ({
      user,
      loading,
      login,
      register,
      logout,
      clearSession,
      completeMfaLogin,
      refreshUser,
    }),
    [
      user,
      loading,
      login,
      register,
      logout,
      clearSession,
      completeMfaLogin,
      refreshUser,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (ctx === null) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return ctx;
}
