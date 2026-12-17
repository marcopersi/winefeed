"""MFA/TOTP enrollment and management for admin accounts (Phase 3b
"MFA/TOTP", docs/data-api-security-plan.md Section 2.5).

The login-time verification step (POST /v1/auth/mfa/verify) lives in
auth.py instead of here: it runs BEFORE a session exists, so it cannot
sit behind this router's require_admin dependency (nothing to check
yet). Everything in this module manages an already-logged-in admin's
own MFA settings, so require_admin is the right gate here.
"""
import pyotp
from fastapi import APIRouter, Depends, HTTPException

import auth_db
import totp as totp_lib
from auth import _verify_password, require_admin  # pylint: disable=protected-access
from schemas import (
    DisableMfaRequest, MfaBackupCodesResponse, MfaEnrollStartRequest,
    MfaEnrollStartResponse, MfaVerifyCodeRequest,
)

# dependencies=[Depends(require_admin)] on the ROUTER, same convention as
# admin.py -- every route below is admin-only by construction, not by a
# forgettable per-route Depends().
router = APIRouter(prefix="/v1/auth/mfa", dependencies=[Depends(require_admin)])


def _raise_unless_success(result):
    # A wrong code (422) must be distinguishable from a dead/expired
    # session (401/403, raised earlier by require_admin itself) --
    # otherwise MfaSettings.jsx can't tell "your code was wrong" from
    # "you got logged out" and would show the wrong message for the
    # latter instead of forcing a re-login. Locked-out (429) is kept
    # distinct too, so a correct code during a lockout doesn't read as
    # "invalid" for the full 5 minutes.
    if result == "locked":
        raise HTTPException(429, "too many failed attempts -- try again later")
    if result != "success":
        raise HTTPException(422, "invalid or expired code")


def _require_current_password(current_user, current_password):
    # Shared by enroll/start and disable -- both require re-proving the
    # account password (not just a valid session) before touching MFA
    # state, see each call site's own comment for why.
    if not _verify_password(current_password, current_user["password_hash"]):
        raise HTTPException(400, "current password is incorrect")


@router.post("/enroll/start", response_model=MfaEnrollStartResponse)
def enroll_start(body: MfaEnrollStartRequest, current_user=Depends(require_admin)):
    # Current password required to even START enrollment -- without this,
    # a hijacked session could silently swap in a NEW pending secret and
    # then "finish" its own enrollment, taking over MFA instead of merely
    # failing to add it.
    _require_current_password(current_user, body.current_password)
    secret = pyotp.random_base32()

    def run(conn):
        # Raises 409 if MFA is already enabled -- see
        # auth_db.start_totp_enrollment's own docstring.
        auth_db.start_totp_enrollment(conn, current_user["id"], secret)

    auth_db.with_conn(run)
    uri = pyotp.TOTP(secret).provisioning_uri(
        name=current_user["email"], issuer_name="Winefeed")
    return MfaEnrollStartResponse(secret=secret, otpauth_uri=uri)


@router.post("/enroll/verify", response_model=MfaBackupCodesResponse)
def enroll_verify(body: MfaVerifyCodeRequest, current_user=Depends(require_admin)):
    def run(conn):
        codes, hashes = totp_lib.generate_backup_codes()

        def on_success(conn):
            # Runs inside the SAME atomic transaction as the code check
            # above (attempt_totp_verification's on_success hook) -- see
            # auth_db.complete_totp_enrollment's own docstring for why
            # that matters: it's what guarantees the secret promoted to
            # active here is the exact value just verified, with no
            # writer able to swap in a different pending secret in
            # between (closes a real TOCTOU an earlier version had).
            auth_db.complete_totp_enrollment(
                conn, current_user["id"], hashes, current_user["_session_id"])

        result = totp_lib.verify_pending_code(
            conn, current_user["id"], body.code, on_success=on_success)
        _raise_unless_success(result)
        return codes

    codes = auth_db.with_conn(run)
    return MfaBackupCodesResponse(backup_codes=codes)


@router.post("/disable", status_code=204)
def disable(body: DisableMfaRequest, current_user=Depends(require_admin)):
    _require_current_password(current_user, body.current_password)

    def run(conn):
        user = auth_db.get_user_by_id(conn, current_user["id"])
        if not user["totp_enabled"]:
            raise HTTPException(409, "MFA is not enabled")
        _raise_unless_success(totp_lib.verify_active_code(conn, current_user["id"], body.code))
        auth_db.disable_totp(conn, current_user["id"])

    auth_db.with_conn(run)


@router.post("/backup-codes/regenerate", response_model=MfaBackupCodesResponse)
def regenerate_backup_codes(body: MfaVerifyCodeRequest, current_user=Depends(require_admin)):
    def run(conn):
        user = auth_db.get_user_by_id(conn, current_user["id"])
        if not user["totp_enabled"]:
            raise HTTPException(409, "MFA is not enabled")
        _raise_unless_success(totp_lib.verify_active_code(conn, current_user["id"], body.code))
        codes, hashes = totp_lib.generate_backup_codes()
        auth_db.replace_backup_codes(conn, current_user["id"], hashes)
        return codes

    codes = auth_db.with_conn(run)
    return MfaBackupCodesResponse(backup_codes=codes)
