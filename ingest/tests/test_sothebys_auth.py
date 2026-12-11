import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from ingest.sothebys_auth import _attempt_login, login


def _fake_camoufox_modules(camoufox_cls):
    """camoufox is a heavy optional dependency, not installed in CI
    (see sothebys_auth.py's own lazy import and ingest.yml's comment) --
    inject stub modules via sys.modules instead of requiring the real
    package just to patch an attribute on it."""
    sync_api = types.ModuleType("camoufox.sync_api")
    sync_api.Camoufox = camoufox_cls
    camoufox = types.ModuleType("camoufox")
    camoufox.sync_api = sync_api
    return {"camoufox": camoufox, "camoufox.sync_api": sync_api}


class FakeLocator:
    def __init__(self, click_log, name):
        self._click_log = click_log
        self._name = name

    @property
    def first(self):
        return self

    def click(self):
        self._click_log.append(self._name)


class FakePage:
    """Minimal stand-in for a Playwright page, covering only what
    _attempt_login touches."""

    def __init__(self, password_wait_outcomes, cookies_sequence):
        self.click_log = []
        self.filled = {}
        self._password_wait_outcomes = list(password_wait_outcomes)
        self._cookies_sequence = list(cookies_sequence)
        self.context = MagicMock()
        self.context.cookies.side_effect = (
            lambda: self._cookies_sequence.pop(0)
            if self._cookies_sequence else [])

    def goto(self, url, timeout=None):
        del url, timeout

    def wait_for_selector(self, selector, timeout=None):
        del timeout
        if selector == 'input[name="username"]':
            return
        if selector == 'input[name="password"]':
            outcome = self._password_wait_outcomes.pop(0)
            if outcome is not None:
                raise outcome
            return
        raise AssertionError(f"unexpected selector: {selector}")

    def fill(self, selector, value):
        self.filled[selector] = value

    def locator(self, selector):
        return FakeLocator(self.click_log, selector)

    def screenshot(self, path=None):
        pass

    def content(self):
        return "<html></html>"


class TestAttemptLogin(unittest.TestCase):
    def test_single_click_succeeds_without_a_second_click(self):
        page = FakePage(password_wait_outcomes=[None, None],
                        cookies_sequence=[[{"name": "globid",
                                           "value": "abc"}]])
        with patch("ingest.sothebys_auth.time.sleep"):
            result = _attempt_login(page, "user", "pwd")
        self.assertEqual(result, "abc")
        # Exactly one submit click for username -- the password field
        # appeared on the first wait, so no fallback second click.
        self.assertEqual(page.click_log.count('button[type="submit"]'), 2)

    def test_clicks_submit_again_when_password_field_is_slow_to_appear(self):
        # Confirmed real, live (2026-12-11): the site now needs a second
        # click on the same submit button before the password field
        # shows up at all -- the first wait_for_selector times out.
        page = FakePage(
            password_wait_outcomes=[TimeoutError("still on username"), None],
            cookies_sequence=[[{"name": "globid", "value": "xyz"}]])
        with patch("ingest.sothebys_auth.time.sleep"):
            result = _attempt_login(page, "user", "pwd")
        self.assertEqual(result, "xyz")
        # Username submit + fallback submit + password submit = 3 clicks.
        self.assertEqual(page.click_log.count('button[type="submit"]'), 3)

    def test_returns_none_when_password_field_never_appears(self):
        page = FakePage(
            password_wait_outcomes=[TimeoutError("x"), TimeoutError("y")],
            cookies_sequence=[])
        with patch("ingest.sothebys_auth.time.sleep"):
            result = _attempt_login(page, "user", "pwd")
        self.assertIsNone(result)

    def test_returns_none_when_the_globid_cookie_never_shows_up(self):
        page = FakePage(password_wait_outcomes=[None, None],
                        cookies_sequence=[])
        with patch("ingest.sothebys_auth.time.sleep"):
            result = _attempt_login(page, "user", "pwd")
        self.assertIsNone(result)


class TestLogin(unittest.TestCase):
    def test_retries_on_exception_and_does_not_propagate_it(self):
        # Review finding (code-review this PR): an exception from
        # _attempt_login used to propagate straight out of login(),
        # skipping every remaining retry attempt.
        mock_camoufox = MagicMock()
        mock_camoufox.return_value.__enter__.return_value.new_page \
            .return_value = MagicMock()
        with patch("ingest.sothebys_auth.time.sleep"), \
             patch.dict(sys.modules, _fake_camoufox_modules(mock_camoufox)), \
             patch("ingest.sothebys_auth._attempt_login",
                   side_effect=[RuntimeError("boom"), "globid-value"]):
            result = login("user", "pwd")
        self.assertEqual(result, "globid-value")

    def test_returns_none_after_exhausting_all_attempts(self):
        mock_camoufox = MagicMock()
        mock_camoufox.return_value.__enter__.return_value.new_page \
            .return_value = MagicMock()
        with patch("ingest.sothebys_auth.time.sleep"), \
             patch.dict(sys.modules, _fake_camoufox_modules(mock_camoufox)), \
             patch("ingest.sothebys_auth._attempt_login", return_value=None):
            result = login("user", "pwd")
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
