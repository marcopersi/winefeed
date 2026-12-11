"""Sothebys login via camoufox (solves the Cloudflare Turnstile challenge).

Standard Playwright/patchright keep ``navigator.webdriver`` and the automation
fingerprint, which Cloudflare Turnstile detects. ``camoufox`` runs a patched
Firefox with a humanized fingerprint, so the invisible Turnstile widget on the
Auth0 universal-login page resolves automatically.

Returns the ``globid`` cookie value (a JWT, ~10h lifetime) for use with the
regular ``curl_cffi`` session.
"""
import os
import sys
import time

AUTH_URL = ("https://www.sothebys.com/api/auth0login"
            "?lang=en&fromHeader=Y&locale=en")

PASSWORD_TIMEOUT_MS = 120000
_LOGIN_ATTEMPTS = 3


def login(user, password, headless=True):
    """Log in and return the ``globid`` cookie value, or None on failure.

    Retries the whole attempt (a fresh browser each time) rather than
    failing on the first one, the same convention every other
    Cloudflare-fronted fetcher in this codebase already uses for
    `page.goto`/`wait_for_selector` -- a transient network hiccup or
    Turnstile delay on any one attempt shouldn't be fatal when a plain
    retry is cheap. Unlike those other fetchers, this isn't backed by a
    *specific* observed live flake here (the one apparent failure during
    this file's own testing turned out to be a test-harness credentials
    bug, not a real site/Turnstile issue -- see git history), so treat
    this as defensive consistency, not a confirmed-necessary fix.
    """
    # Lazy import: camoufox is a heavy optional dependency (not on CI).
    from camoufox.sync_api import Camoufox

    for attempt in range(_LOGIN_ATTEMPTS):
        try:
            with Camoufox(headless=headless, humanize=True) as browser:
                page = browser.new_page()
                globid = _attempt_login(page, user, password)
                if globid:
                    return globid
        except Exception as exc:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            # Review finding: this used to propagate straight out of
            # login(), skipping every remaining attempt -- defeating the
            # retry loop itself. Printed (not swallowed) so a future
            # debugging session isn't blind to why an attempt failed,
            # same spirit as the Copilot review on PR #185 (winefields)
            # that asked for the underlying exception to stay visible.
            print(f"sothebys login attempt {attempt + 1}/{_LOGIN_ATTEMPTS} "
                  f"raised: {exc!r}", file=sys.stderr)
        if attempt < _LOGIN_ATTEMPTS - 1:
            time.sleep(5)
    return None


def _attempt_login(page, user, password):
    page.goto(AUTH_URL, timeout=60000)
    page.wait_for_selector('input[name="username"]', timeout=30000)
    page.fill('input[name="username"]', user)
    page.locator('button[type="submit"]').first.click()
    # Confirmed real, live (2026-12-11): the login page now validates
    # the email format inline on this first click (shows a "Success!"
    # message) without navigating at all -- it takes a SECOND click on
    # the same button to actually submit and move to the password
    # step. The old single-click flow hung here until the full
    # PASSWORD_TIMEOUT_MS timeout, every time, with no error at all
    # about why. A short-ish wait first keeps this working unchanged if
    # a future deploy reverts to single-click -- kept well above a
    # couple seconds (review finding) so a merely slow single-click
    # transition (this file's own docstring already notes Cloudflare
    # can visibly challenge a datacenter IP) doesn't get mistaken for
    # "needs a second click" and fire a spurious extra one mid-flow.
    try:
        page.wait_for_selector('input[name="password"]', timeout=15000)
    except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
        page.locator('button[type="submit"]').first.click()
    # The invisible Turnstile resolves automatically, then the password
    # field appears. On a datacenter IP Cloudflare may present a visible
    # challenge, which can take longer (or fail).
    try:
        page.wait_for_selector('input[name="password"]',
                               timeout=PASSWORD_TIMEOUT_MS)
    except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
        _dump_debug(page, "password_field_timeout")
        return None
    page.fill('input[name="password"]', password)
    page.locator('button[type="submit"]').first.click()
    for _ in range(20):
        time.sleep(2)
        globid = next((c for c in page.context.cookies()
                       if c["name"] == "globid"), None)
        if globid:
            return globid["value"]
    _dump_debug(page, "globid_cookie_missing")
    return None


def _dump_debug(page, label="login"):
    path = os.environ.get("SOTHEBYS_DEBUG_DIR")
    if not path:
        return
    os.makedirs(path, exist_ok=True)
    try:
        page.screenshot(path=os.path.join(path, f"{label}.png"))
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(os.path.join(path, f"{label}.html"), "w",
                  encoding="utf-8") as fh:
            fh.write(page.content())
    except Exception:  # noqa: BLE001
        pass
