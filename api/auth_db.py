"""Identity DB access layer -- users/sessions, deliberately separate from
db.py's read-only market-data connection.

Phase 2 "Auth-Fundament" (docs/data-api-security-plan.md Stufe 2:
Identitaet). This is a writable SQLite file, never opened in the same
connection pool as the `mode=ro` price DB (db.py) -- mixing a writable
identity store into the read-only market-data file would risk corrupting
or lock-contending the DB that the whole ingest/forecast pipeline depends
on, for a concern (who's logged in) that has nothing to do with market
data.
"""
import logging
import os
import sqlite3
import time
import uuid

from fastapi import HTTPException

AUTH_DB_PATH = os.environ.get(
    "AUTH_DB_PATH", os.path.join(os.path.dirname(__file__), "app_auth.sqlite"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user', 'admin')),
    created_at TEXT NOT NULL,
    is_locked INTEGER NOT NULL DEFAULT 0,
    tos_version TEXT NOT NULL,
    tos_accepted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    user_agent TEXT,
    ip TEXT
);
"""


def _conn():
    # Autocommit (isolation_level=None): a single statement commits
    # immediately; a multi-statement operation that needs atomicity (e.g.
    # create_user's duplicate-email/first-admin check) wraps itself in an
    # explicit BEGIN IMMEDIATE/COMMIT instead of relying on this module's
    # own implicit transaction handling. busy_timeout lets a writer that
    # loses the BEGIN IMMEDIATE race wait instead of failing immediately.
    conn = sqlite3.connect(AUTH_DB_PATH, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(_SCHEMA)
    return conn


def with_conn(fn):
    """Open one connection, run ``fn(conn)``, always close. DB-level
    failures become a clean 503, mirroring db.py's with_conn for the
    read-only price DB -- a caller that needs a specific sqlite3.Error
    (e.g. create_user's IntegrityError) must catch it itself inside
    ``fn``, before it reaches this blanket handler."""
    try:
        conn = _conn()
    except sqlite3.Error:
        logging.exception("failed to open %s", AUTH_DB_PATH)
        raise HTTPException(503, "auth database unavailable") from None
    try:
        return fn(conn)
    except sqlite3.Error:
        logging.exception("auth query failed")
        raise HTTPException(503, "auth database query failed") from None
    finally:
        conn.close()


def create_user(email, password_hash, tos_version):
    """Insert a new user; the FIRST user ever registered becomes admin
    (no seed script/env var needed to bootstrap an admin account).
    Returns None if the email already exists. BEGIN IMMEDIATE serializes
    the duplicate-email and first-admin checks against a concurrent
    registration (both read-then-write decisions would otherwise race:
    two first-ever registrations could each see "0 users" and both
    become admin); the IntegrityError catch is kept as defense in depth
    regardless."""
    def run(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = conn.execute(
                "SELECT 1 FROM users WHERE email = ?", (email,)).fetchone()
            if existing is not None:
                conn.execute("ROLLBACK")
                return None
            is_first = conn.execute(
                "SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 0
            role = "admin" if is_first else "user"
            now = _now()
            cur = conn.execute(
                "INSERT INTO users (email, password_hash, role, created_at,"
                " tos_version, tos_accepted_at) VALUES (?, ?, ?, ?, ?, ?)",
                (email, password_hash, role, now, tos_version, now))
            user = get_user_by_id(conn, cur.lastrowid)
            conn.execute("COMMIT")
            return user
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return None
    return with_conn(run)


def get_user_by_email(conn, email):
    return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()


def get_user_by_id(conn, user_id):
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def update_password(conn, user_id, password_hash):
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (password_hash, user_id))


def change_password_and_revoke_others(conn, user_id, password_hash, keep_session_id):
    """Atomically update the password AND revoke every other session --
    as two separate autocommit statements (this module's connections run
    with isolation_level=None), a failure between them could commit the
    new password while a stolen cookie on another device stays live,
    the exact opposite of the intended security property. BEGIN IMMEDIATE
    mirrors create_user's own pattern for the same reason."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        update_password(conn, user_id, password_hash)
        revoke_other_sessions(conn, user_id, keep_session_id)
        conn.execute("COMMIT")
    except Exception:
        # Broader than sqlite3.Error on purpose: with_conn only maps
        # sqlite3.Error to a clean 503, so this ROLLBACK is the one place
        # that explicitly closes the transaction instead of leaving it to
        # with_conn's connection-close-on-exit to roll back implicitly --
        # cheap insurance against ANY failure between the two writes, not
        # just a database-level one.
        conn.execute("ROLLBACK")
        raise


def create_session(conn, user_id, ttl_seconds, user_agent, ip):
    session_id = str(uuid.uuid4())
    now = _now()
    expires_at = _iso(time.time() + ttl_seconds)
    conn.execute(
        "INSERT INTO sessions (id, user_id, created_at, expires_at,"
        " user_agent, ip) VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, user_id, now, expires_at, user_agent, ip))
    return session_id, expires_at


def get_active_session(conn, session_id):
    """A session that exists, isn't revoked, and hasn't expired -- all
    three checked here so callers never have to remember all three."""
    row = conn.execute(
        "SELECT * FROM sessions WHERE id = ? AND revoked_at IS NULL",
        (session_id,)).fetchone()
    if row is None or row["expires_at"] <= _now():
        return None
    return row


def revoke_session(conn, session_id):
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
        (_now(), session_id))


def revoke_other_sessions(conn, user_id, keep_session_id):
    """Revoke every active session for ``user_id`` except
    ``keep_session_id`` -- called after a password change so a stolen
    cookie on another device is kicked out immediately instead of
    surviving until its own TTL (the whole point of a server-side
    session row instead of trusting the JWT alone)."""
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND id != ?"
        " AND revoked_at IS NULL",
        (_now(), user_id, keep_session_id))


def _now():
    return _iso(time.time())


def _iso(epoch_seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch_seconds))
