import { useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "./AuthContext.jsx";

// Shared by any page whose 401 (session expired/revoked) or 403
// (account locked mid-session) handling means "this session can't do
// anything else here either way" -- Profile.jsx's password-change flow
// and AdminUsers.jsx's list-load/lock/delete flows all hit the same
// get_current_user checks (api/auth.py) and must react identically,
// instead of each re-implementing the same try/catch/navigate.
export function useForceLogout() {
  const { logout, clearSession } = useAuth();
  const navigate = useNavigate();
  return useCallback(async () => {
    // Best-effort: logout()'s own POST can itself fail (e.g. the same
    // network issue that just surfaced as this 401/403) -- the
    // navigation away from a known-unusable session must happen
    // regardless, so this doesn't re-throw into the caller. clearSession()
    // forces the local `user` state to clear even then, since this
    // response already proves the session can't be used server-side
    // independently of whether this logout POST itself succeeds --
    // otherwise AuthHeaderStatus etc. would keep rendering the stale
    // user as logged in after the redirect.
    try {
      await logout();
    } catch {
      clearSession();
    }
    navigate("/login", { replace: true });
  }, [logout, clearSession, navigate]);
}
