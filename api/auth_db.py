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
import hashlib
import logging
import os
import sqlite3
import time
import uuid

from fastapi import HTTPException

AUTH_DB_PATH = os.environ.get(
    "AUTH_DB_PATH", os.path.join(os.path.dirname(__file__), "app_auth.sqlite"))

# Phase 3a "Admin-Fundament": touch_last_seen only writes once per this
# many seconds per session -- exposed so api/auth.py's get_current_user
# can skip the call (and its UPDATE, which takes SQLite's write lock even
# when it matches zero rows) entirely on the ~59/60 no-op path, instead
# of always calling touch_last_seen and relying on ITS OWN WHERE clause
# to turn the write into a no-op.
TOUCH_LAST_SEEN_THROTTLE_SECONDS = 60

# A user is "online" if last_seen_at (updated best-effort by
# touch_last_seen, throttled as above) falls within this window --
# deliberately much longer than that throttle so a normal pause between
# requests doesn't flicker someone to "offline".
ONLINE_WINDOW_SECONDS = 5 * 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user', 'admin')),
    created_at TEXT NOT NULL,
    is_locked INTEGER NOT NULL DEFAULT 0,
    is_deleted INTEGER NOT NULL DEFAULT 0,
    email_hash_at_deletion TEXT,
    tos_version TEXT NOT NULL,
    tos_accepted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    last_seen_at TEXT,
    user_agent TEXT,
    ip TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);
"""


def migrate_schema(conn):
    """Add columns introduced after Phase 2 shipped (sessions.last_seen_at,
    users.is_deleted, users.email_hash_at_deletion) to an app_auth.sqlite
    that predates them. A freshly created file never needs this --
    _SCHEMA's own CREATE TABLE already includes them -- this only matters
    for a file that already exists from before this phase.

    Double-checked locking, not a BEGIN IMMEDIATE on every _conn() call:
    the first check below runs outside any transaction, so a connection
    that doesn't need to migrate never pays for a write lock. Only when a
    column really is missing does this acquire BEGIN IMMEDIATE and check
    again -- another connection may have migrated between the two checks
    -- before issuing ALTER TABLE.
    """
    def missing_columns():
        session_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
        user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        return (
            "last_seen_at" not in session_cols
            or "is_deleted" not in user_cols
            or "email_hash_at_deletion" not in user_cols
        )

    if not missing_columns():
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        session_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
        user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        if "last_seen_at" not in session_cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN last_seen_at TEXT")
        if "is_deleted" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0")
        if "email_hash_at_deletion" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN email_hash_at_deletion TEXT")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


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
    migrate_schema(conn)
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
    # last_seen_at starts at created_at, not NULL -- a session is "seen"
    # the moment it's created, it shouldn't need to wait for the first
    # touch_last_seen() tick to count as online.
    conn.execute(
        "INSERT INTO sessions (id, user_id, created_at, expires_at,"
        " last_seen_at, user_agent, ip) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (session_id, user_id, now, expires_at, now, user_agent, ip))
    return session_id, expires_at


def touch_last_seen(conn, session_id):
    """Best-effort "last seen" update, throttled to once per
    TOUCH_LAST_SEEN_THROTTLE_SECONDS per session via a single UPDATE (not
    read-then-write): once a session's last_seen_at is already fresh,
    this is a no-op write instead of an extra round trip. Callers
    (api/auth.py's get_current_user) wrap this in try/except Exception:
    pass -- it must never fail a request. get_current_user also checks
    the already-fetched session row's own last_seen_at BEFORE calling
    this at all, so the common case skips the UPDATE (and the write lock
    it takes, even to match zero rows) entirely instead of relying on
    this function's own WHERE clause to turn it into a no-op."""
    now = _now()
    cutoff = _iso(time.time() - TOUCH_LAST_SEEN_THROTTLE_SECONDS)
    conn.execute(
        "UPDATE sessions SET last_seen_at = ? WHERE id = ?"
        " AND (last_seen_at IS NULL OR last_seen_at < ?)",
        (now, session_id, cutoff))


def is_last_seen_stale(last_seen_at):
    """True if ``last_seen_at`` is NULL or older than
    TOUCH_LAST_SEEN_THROTTLE_SECONDS -- i.e. touch_last_seen's own WHERE
    clause would actually write something for it. Exposed so a caller
    that already has a session row in hand (api/auth.py's
    get_current_user, from its own get_active_session call just above)
    can skip calling touch_last_seen at all on the common up-to-date
    path, instead of always calling it and relying on ITS OWN WHERE
    clause to turn the write into a no-op -- that still takes SQLite's
    write lock to evaluate, even when it ends up matching zero rows."""
    if last_seen_at is None:
        return True
    return last_seen_at < _iso(time.time() - TOUCH_LAST_SEEN_THROTTLE_SECONDS)


def list_users(conn, user_id=None):
    """All users, including soft-deleted ones (is_deleted=1 rows stay
    visible so "deleted" is auditable in the admin UI instead of a user
    just vanishing from the list). Two distinct, deliberately separate
    signals (docs/data-api-security-plan.md 2.4): has_active_session =
    "eingeloggt" (a non-revoked, non-expired session exists -- can stay
    true for up to SESSION_TTL_SECONDS, 7 days) and is_online = "gerade
    online" (last_seen_at within ONLINE_WINDOW_SECONDS). With ``user_id``,
    returns that one row (or None) instead of the full list -- same query,
    used by set_locked/soft_delete_user to hand back the post-write view."""
    now = _now()
    online_cutoff = _iso(time.time() - ONLINE_WINDOW_SECONDS)
    # Static query text, no f-string/dynamic WHERE -- ``user_id`` is
    # always a bound parameter, filtered via "(? IS NULL OR ...)" rather
    # than conditionally splicing a WHERE clause into the SQL string
    # (CI's security-sast Semgrep scan flags dynamic SQL construction on
    # sight, even when -- as here -- nothing attacker-controlled ever
    # reaches the query text).
    rows = conn.execute("""
        SELECT
            u.id, u.email, u.role, u.is_locked, u.is_deleted, u.created_at,
            EXISTS(
                SELECT 1 FROM sessions s
                WHERE s.user_id = u.id AND s.revoked_at IS NULL AND s.expires_at > ?
            ) AS has_active_session,
            -- Deliberately NOT filtered by revoked_at, unlike
            -- has_active_session/is_online above: this answers "when was
            -- this account last active, ever" (docs/data-api-security-
            -- plan.md 2.4 names this the "MAX ueber alle Sessions"
            -- behaviour), independent of whether a session is still
            -- live -- not "when did its current session last touch".
            (SELECT MAX(last_seen_at) FROM sessions s WHERE s.user_id = u.id) AS last_seen_at,
            EXISTS(
                SELECT 1 FROM sessions s
                WHERE s.user_id = u.id AND s.revoked_at IS NULL AND s.expires_at > ?
                AND s.last_seen_at IS NOT NULL AND s.last_seen_at > ?
            ) AS is_online
        FROM users u
        WHERE (? IS NULL OR u.id = ?)
        ORDER BY u.id
    """, (now, now, online_cutoff, user_id, user_id)).fetchall()
    if user_id is None:
        return rows
    return rows[0] if rows else None


def _get_lockable_user_or_raise(conn, user_id, action):
    """Shared by set_locked and soft_delete_user, both of which call this
    right after their own BEGIN IMMEDIATE: loads the target row and
    applies the two guard checks both functions need. Returns None if
    the row doesn't exist (caller must ROLLBACK and return None itself --
    that's a clean 404, not an exception); raises HTTPException(409) for
    a role=='admin' target (today there's exactly one admin and no
    promotion endpoint, so a "not the last admin" count would always
    evaluate to "safe to proceed" on a fleet of one -- this categorical
    rule is the deliberately simpler, actually-correct-today replacement)
    or an already is_deleted=1 target (must not be half-reactivated via
    lock/unlock, and can't be deleted twice). ``action`` only varies the
    409 message text ("locked/unlocked" vs. "deleted")."""
    user = get_user_by_id(conn, user_id)
    if user is None:
        return None
    if user["role"] == "admin":
        raise HTTPException(409, f"admin accounts cannot be {action} via this API")
    if user["is_deleted"]:
        raise HTTPException(409, "account already deleted")
    return user


def set_locked(conn, user_id, locked):
    """Lock/unlock a user account -- see _get_lockable_user_or_raise for
    the shared guard checks. BEGIN IMMEDIATE: the guard checks + UPDATE +
    (when locking) session-revoke must be atomic, not separate autocommit
    statements."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        user = _get_lockable_user_or_raise(conn, user_id, "locked/unlocked")
        if user is None:
            conn.execute("ROLLBACK")
            return None
        conn.execute(
            "UPDATE users SET is_locked = ? WHERE id = ?", (1 if locked else 0, user_id))
        if locked:
            revoke_all_sessions(conn, user_id)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return list_users(conn, user_id=user_id)


def soft_delete_user(conn, user_id, password_hash):
    """Irreversibly anonymize an account: replaces its email with a
    non-registrable placeholder (``deleted-user-{id}@invalid`` -- no dot
    after ``@invalid``, so it can never collide with a future real
    registration, see schemas._EMAIL_RE) so the ORIGINAL email becomes
    immediately available for a fresh registration -- this is deliberately
    NOT an anti-abuse tool (use set_locked for that), it's "let a user
    leave". Also stores a sha256 hash of the original (lowercased) email --
    pseudonymized, not anonymized: unsalted, and email addresses have low
    entropy, so anyone with DB access could brute-force it back. Kept only
    for a hypothetical future legal need ("which email accepted ToS
    version X") and never exposed in AdminUserResponse. ``password_hash``
    is produced by the CALLER (api/admin.py), mirroring how auth.py's own
    register()/update_me() already hash in the API layer, never here --
    and critically, BEFORE this function's BEGIN IMMEDIATE below: bcrypt's
    hash() is CPU-bound (~100ms), and running it while holding the write
    lock would stall any other writer waiting on that same lock -- e.g. a
    stale-session touch_last_seen() UPDATE (api/auth.py's
    get_current_user, now skipped on the common up-to-date path via
    is_last_seen_stale(), but still a writer on the stale path) or an
    unrelated login()/register(). See _get_lockable_user_or_raise for the
    role=='admin'/already-deleted guard checks, shared with set_locked."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        user = _get_lockable_user_or_raise(conn, user_id, "deleted")
        if user is None:
            conn.execute("ROLLBACK")
            return None
        email_hash = hashlib.sha256(user["email"].lower().encode("utf-8")).hexdigest()
        placeholder_email = f"deleted-user-{user_id}@invalid"
        conn.execute(
            "UPDATE users SET email = ?, email_hash_at_deletion = ?,"
            " password_hash = ?, is_locked = 1, is_deleted = 1 WHERE id = ?",
            (placeholder_email, email_hash, password_hash, user_id))
        revoke_all_sessions(conn, user_id)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return list_users(conn, user_id=user_id)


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


def revoke_all_sessions(conn, user_id):
    """Revoke every active session for ``user_id`` -- unlike
    revoke_other_sessions above, there is no session to keep alive here:
    set_locked (on lock) and soft_delete_user both call this because the
    account itself just became unusable, not because of a password
    change on one specific session. A named, separate function (not the
    UPDATE inlined twice) so a test can monkeypatch it to prove the
    surrounding BEGIN IMMEDIATE/COMMIT in each caller actually rolls back
    the is_locked/is_deleted write too when this fails -- the same
    pattern as change_password_and_revoke_others' own rollback test."""
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        (_now(), user_id))


def _now():
    return _iso(time.time())


def _iso(epoch_seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch_seconds))
