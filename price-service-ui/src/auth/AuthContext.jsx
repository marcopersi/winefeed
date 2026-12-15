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
    api
      .fetchMe()
      .then((resp) => {
        if (!cancelled && !authResolvedRef.current) setUser(resp.data);
      })
      .catch(() => {
        // No session yet, or an expired/invalid one -- both just mean
        // "not logged in," never a surfaced error on initial load.
        if (!cancelled && !authResolvedRef.current) setUser(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const login = useCallback(async (email, password) => {
    const resp = await api.login(email, password);
    authResolvedRef.current = true;
    setUser(resp.data);
    return resp.data;
  }, []);

  // Registration logs the account straight in (one submit, not a
  // register-then-separately-log-in round trip) -- the backend already
  // requires the same credentials to succeed at both.
  const register = useCallback(
    async (email, password, tosAccepted) => {
      await api.register(email, password, tosAccepted);
      return login(email, password);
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
    // known dead) catch it themselves.
    authResolvedRef.current = true;
    await api.logout();
    setUser(null);
  }, []);

  const value = useMemo(
    () => ({ user, loading, login, register, logout }),
    [user, loading, login, register, logout],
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
