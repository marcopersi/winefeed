"""Shared TOTP/backup-code verification helpers for Phase 3b MFA --
pure functions with no FastAPI dependency, imported by both auth.py
(the login-time /mfa/verify step, before any session exists) and mfa.py
(the enrollment/management endpoints), so the lockout + anti-replay
logic lives in exactly one place instead of being duplicated.
"""
import hashlib
import hmac
import secrets
import string

import pyotp

import auth_db

BACKUP_CODE_COUNT = 10
BACKUP_CODE_LENGTH = 10
_BACKUP_CODE_ALPHABET = string.ascii_uppercase + string.digits
_TOTP_STEP_SECONDS = 30
# pyotp's own `verify(..., valid_window=1)` accepts a code across a
# +-1 step window but doesn't report WHICH step actually matched --
# without that, the anti-replay check below would always record
# "now"'s step even when an adjacent step's code was the one accepted,
# letting that same code be replayed once more at the step it was
# actually generated for. Trying each offset explicitly tells us
# exactly which step to block.
_VERIFY_WINDOW_OFFSETS = (-1, 0, 1)


def hash_backup_code(code):
    # sha256, not bcrypt: a backup code is a short-lived, single-use,
    # high-entropy random string, not a human-chosen password -- there's
    # no offline-guessing risk a slow hash would defend against here.
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _normalize_code(code):
    # Strips ALL whitespace, including an authenticator app's/user's own
    # mid-string grouping (e.g. "123 456") -- not just leading/trailing.
    return "".join(code.split())


def _normalize_backup_code(code):
    return _normalize_code(code).upper()


def generate_backup_codes():
    """Returns ``(plaintext_codes, hashes)`` -- the plaintext codes are
    returned to the caller exactly once (the enroll/verify or
    regenerate response) and never stored; only the hashes are
    persisted."""
    codes = [
        "".join(secrets.choice(_BACKUP_CODE_ALPHABET) for _ in range(BACKUP_CODE_LENGTH))
        for _ in range(BACKUP_CODE_COUNT)
    ]
    return codes, [hash_backup_code(c) for c in codes]


def _verify_live_totp(conn, user_id, secret, code, now_epoch):
    if not secret:
        return False
    # Encode to bytes before compare_digest: a submitted code can
    # contain arbitrary Unicode (e.g. full-width digits), and
    # hmac.compare_digest raises TypeError -- not just "not equal" --
    # for two str arguments where either has a non-ASCII character.
    # That would surface as an uncaught 500 AND, because the exception
    # fires before auth_db.attempt_totp_verification's own failed-
    # attempt bookkeeping runs, let non-ASCII input bypass the lockout
    # counter entirely. Comparing bytes never raises regardless of
    # content.
    normalized = _normalize_code(code).encode("utf-8")
    totp = pyotp.TOTP(secret)
    step_now = int(now_epoch // _TOTP_STEP_SECONDS)
    for offset in _VERIFY_WINDOW_OFFSETS:
        expected = totp.at(now_epoch, counter_offset=offset).encode("utf-8")
        if hmac.compare_digest(expected, normalized):
            # Record (and anti-replay-check) the STEP THAT ACTUALLY
            # MATCHED, not step_now -- a code matched at offset -1 is
            # the previous step's code; recording step_now instead
            # would let it be replayed once more at step_now + 1.
            return auth_db.record_totp_step_if_new(conn, user_id, step_now + offset)
    return False


def verify_pending_code(conn, user_id, code, on_success=None):
    """Check ``code`` against the user's not-yet-active
    totp_pending_secret (POST /enroll/verify only) -- no backup-code
    fallback, since backup codes don't exist until enrollment
    succeeds. Takes a bare ``user_id``, not an already-fetched user
    dict: the secret is re-read fresh from ``conn`` INSIDE
    attempt_totp_verification's own transaction (see below), not
    trusted from a value fetched before that transaction opened -- a
    previous version captured totp_pending_secret in a plain SELECT
    beforehand, so a concurrent enroll/start call could swap in a
    different pending secret between that read and this check, letting
    enrollment complete with a secret nobody actually proved possession
    of (real TOCTOU, closed here). Returns "success"/"locked"/"failed",
    see auth_db.attempt_totp_verification."""
    def verify_fn(conn, now_epoch):
        current = auth_db.get_user_by_id(conn, user_id)
        if current is None:
            return False
        return _verify_live_totp(conn, user_id, current["totp_pending_secret"], code, now_epoch)

    return auth_db.attempt_totp_verification(conn, user_id, verify_fn, on_success=on_success)


def verify_active_code(conn, user_id, code):
    """Check ``code`` against the user's ACTIVE totp_secret OR a
    matching unused backup code -- used everywhere MFA is already
    enabled (login's /mfa/verify, /disable, /backup-codes/regenerate).
    Takes a bare ``user_id`` for the same reason as verify_pending_code
    above -- the secret is re-read fresh inside the atomic transaction,
    never trusted from an already-fetched user dict. Returns
    "success"/"locked"/"failed", see auth_db.attempt_totp_verification."""
    def verify_fn(conn, now_epoch):
        current = auth_db.get_user_by_id(conn, user_id)
        if current is None:
            return False
        if _verify_live_totp(conn, user_id, current["totp_secret"], code, now_epoch):
            return True
        backup_hash = hash_backup_code(_normalize_backup_code(code))
        return auth_db.consume_backup_code(conn, user_id, backup_hash)

    return auth_db.attempt_totp_verification(conn, user_id, verify_fn)
