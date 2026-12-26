import { useEffect, useLayoutEffect, useRef } from "react";

// `?render=explicit` (Cloudflare's own client-side-rendering docs):
// required for calling `turnstile.render()` ourselves on a plain
// container -- our `<div>` below deliberately carries no `cf-turnstile`
// class, so without this the script's default implicit mode would
// never render it (nothing to auto-scan for) even though `render()`
// itself is still exposed either way.
const SCRIPT_SRC =
  "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
// Module-level, not component state: Cloudflare's script attaches
// `window.turnstile` as a global side effect, shared by every mount of
// this component across the whole page -- without this guard, a second
// gate within the same session (the budget this widget clears can run
// out again later, see turnstile.py's own docstring) would try to
// inject a duplicate <script> tag instead of reusing the one already
// loaded.
let scriptLoadingPromise = null;

// `window.turnstile` is Cloudflare's own global, not something
// @types/* describes -- a single typed accessor instead of an
// `any`-cast at every call site below (tsc's checkJs, AGENTS.md).
function getTurnstile() {
  return /** @type {any} */ (window).turnstile;
}

/** @returns {Promise<void>} */
function loadTurnstileScript() {
  if (getTurnstile()) {
    return Promise.resolve();
  }
  if (!scriptLoadingPromise) {
    scriptLoadingPromise = /** @type {Promise<void>} */ (
      new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = SCRIPT_SRC;
        script.async = true;
        script.defer = true;
        script.onload = () => resolve();
        script.onerror = () => {
          // Without this, a failed load (offline, an ad/tracker
          // blocker, ...) would wedge `scriptLoadingPromise` on a
          // rejected promise forever -- a later remount (SearchPanel's
          // retry button bumps this component's `key`) would reuse
          // that same rejected promise and fail immediately every
          // time, even once the network/blocker issue is gone.
          scriptLoadingPromise = null;
          reject(new Error("failed to load the Turnstile script"));
        };
        document.head.appendChild(script);
      })
    );
  }
  return scriptLoadingPromise;
}

// Renders Cloudflare's Turnstile challenge for `siteKey` (the PUBLIC
// key api/turnstile.py's 428 response hands back -- see
// SearchPanel.jsx's own gate handling; never the secret key, which
// never leaves the server). Calls `onVerify(token)` once solved,
// `onError()` on a load failure, a widget-reported error, or token
// expiry. This component never retries on its own -- `advisor()`
// finding: an automatic re-render here could loop a Managed widget
// that re-solves without any user interaction straight into
// turnstile.VERIFY's own 5-per-minute bucket. SearchPanel.jsx instead
// shows an explicit "try again" control on `onError` that remounts
// this component via a changed `key`, so a retry always needs a
// user action first.
export default function TurnstileWidget({ siteKey, onVerify, onError }) {
  const containerRef = useRef(null);
  const widgetIdRef = useRef(null);
  // Refs, not effect dependencies: re-running the render effect below
  // on every `onVerify`/`onError` identity change would tear down and
  // re-mount the widget on every parent re-render, discarding any
  // solve already in progress. Kept current via `useLayoutEffect`
  // (CI lint finding, `react-hooks/refs`, 2026-12-26: writing a ref
  // during render itself, not inside an effect, is no longer allowed
  // -- a future React Compiler optimization could skip a render
  // entirely, making that write unsafe to rely on) so the widget's
  // callbacks (registered once per `siteKey`) always invoke the
  // latest closure, not a stale one from the first render.
  const onVerifyRef = useRef(onVerify);
  const onErrorRef = useRef(onError);
  useLayoutEffect(() => {
    onVerifyRef.current = onVerify;
    onErrorRef.current = onError;
  });

  useEffect(() => {
    let cancelled = false;
    loadTurnstileScript()
      .then(() => {
        if (cancelled || !containerRef.current) {
          return;
        }
        widgetIdRef.current = getTurnstile().render(containerRef.current, {
          sitekey: siteKey,
          callback: (token) => onVerifyRef.current(token),
          "error-callback": () => onErrorRef.current?.(),
          "expired-callback": () => onErrorRef.current?.(),
        });
      })
      .catch(() => {
        if (!cancelled) {
          onErrorRef.current?.();
        }
      });
    return () => {
      cancelled = true;
      if (widgetIdRef.current != null && getTurnstile()) {
        try {
          // `/code-review high` nit (2026-12-26): Cloudflare's own
          // `remove()` can throw for a widget id it already considers
          // invalidated (e.g. one that auto-expired while idle) --
          // this is best-effort teardown, never worth breaking the
          // unmount over.
          getTurnstile().remove(widgetIdRef.current);
        } catch {
          // Ignored -- see comment above.
        }
      }
    };
  }, [siteKey]);

  return <div ref={containerRef} className="turnstile-widget" />;
}
