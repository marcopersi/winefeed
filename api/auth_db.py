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

# Phase 3b "MFA/TOTP": lockout threshold/duration for repeated wrong
# TOTP/backup codes -- shared across EVERY endpoint that checks one
# (enroll/verify, disable, backup-codes/regenerate, login's second-step
# verify) via attempt_totp_verification below. A per-endpoint counter
# would let an attacker dodge the lockout by switching endpoints.
TOTP_LOCKOUT_THRESHOLD = 5
TOTP_LOCKOUT_SECONDS = 5 * 60

# Phase 3c "Search-Log/Aktivitätshistorie/Admin-Aktions-Log" (docs/
# data-api-security-plan.md Stufe 5, Phase-3c-Scope -- see that
# section's own Gate-G0 note for why this is narrower than 5.3's full
# vision): shared retention for all three new tables below, pruned once
# at API startup (main.py), not on a cron -- today's traffic doesn't
# justify a scheduled job.
LOG_RETENTION_DAYS = 90
# A search query logged beyond this length is truncated before INSERT,
# independent of routes.py's own Query(max_length=...) on the request
# parameter itself -- defense at the point of writing to the DB, not
# only at the point of accepting the request.
MAX_LOGGED_SEARCH_QUERY_LENGTH = 200

# Phase 3d "Admin-Dashboard/Import-Trigger": a second manual trigger
# within this window of the last one is rejected (429) rather than
# dispatched -- protects CI minutes and the scraping targets themselves
# from a double-click or impatient repeat click, not from a determined
# attacker (that's require_admin + the totp_enabled check in api/admin.py).
IMPORT_TRIGGER_COOLDOWN_SECONDS = 10 * 60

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
    tos_accepted_at TEXT NOT NULL,
    totp_secret TEXT,
    totp_pending_secret TEXT,
    totp_enabled INTEGER NOT NULL DEFAULT 0,
    totp_failed_attempts INTEGER NOT NULL DEFAULT 0,
    totp_locked_until TEXT,
    totp_last_used_step INTEGER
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
CREATE TABLE IF NOT EXISTS mfa_backup_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    code_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_mfa_backup_codes_user_id ON mfa_backup_codes(user_id);
CREATE TABLE IF NOT EXISTS search_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id),
    query TEXT NOT NULL,
    result_count INTEGER NOT NULL,
    searched_at TEXT NOT NULL,
    ip_masked TEXT
);
CREATE INDEX IF NOT EXISTS idx_search_log_searched_at ON search_log(searched_at);
CREATE TABLE IF NOT EXISTS session_activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_activity_user_id ON session_activity(user_id);
CREATE INDEX IF NOT EXISTS idx_session_activity_seen_at ON session_activity(seen_at);
CREATE TABLE IF NOT EXISTS admin_action_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id INTEGER NOT NULL REFERENCES users(id),
    actor_email TEXT,
    action TEXT NOT NULL,
    target_user_id INTEGER REFERENCES users(id),
    target_email TEXT,
    occurred_at TEXT NOT NULL,
    ip TEXT
);
CREATE INDEX IF NOT EXISTS idx_admin_action_log_occurred_at ON admin_action_log(occurred_at);
CREATE TABLE IF NOT EXISTS import_triggers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    triggered_at TEXT NOT NULL,
    -- NULL until the dispatch attempt resolves; "dispatched" (GitHub
    -- accepted it), "ambiguous" (GitHub never answered, or answered
    -- with a 5xx that doesn't prove nothing was queued -- see
    -- api/admin.py's trigger_import). A definitive rejection (GitHub
    -- answered with a 4xx) deletes the row instead via
    -- release_import_trigger_cooldown, so "outcome" never needs a
    -- "rejected" value of its own.
    outcome TEXT
);
CREATE INDEX IF NOT EXISTS idx_import_triggers_triggered_at ON import_triggers(triggered_at);
CREATE TABLE IF NOT EXISTS catalog_scans (
    id            TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    uploaded_at   TEXT NOT NULL,
    label         TEXT NOT NULL,
    house_name    TEXT NOT NULL,
    source        TEXT NOT NULL CHECK(source IN ('fetch', 'file', 'csv')),
    auction_title TEXT NOT NULL,
    auction_date  TEXT NOT NULL,
    premium_rate  REAL NOT NULL,
    row_count     INTEGER NOT NULL,
    -- Rows the parser recognized as a real catalog lot line but still
    -- couldn't fully parse (see catalog_sources.denzauktionen.
    -- parse_catalog_pdf's own skipped_count) -- never silently dropped
    -- from the admin's view, even though they never became a
    -- catalog_scan_lots row at all.
    skipped_count INTEGER NOT NULL DEFAULT 0,
    -- Cheap, denormalized counters for the list view -- kept in sync on
    -- every insert/PATCH (see update_catalog_scan_lot), never computed
    -- live from catalog_scan_lots on every GET / (a per-scan live
    -- COUNT(*) on the list endpoint would mean one extra query per row
    -- shown).
    matched_count INTEGER NOT NULL,
    needs_review_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_catalog_scans_user_id ON catalog_scans(user_id);
CREATE TABLE IF NOT EXISTS catalog_scan_lots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id         TEXT NOT NULL REFERENCES catalog_scans(id),
    lot_no          TEXT NOT NULL,
    -- Nullable, unlike the plan doc's first draft of this table:
    -- a real mixed lot (catalog_sources' own contract) legitimately has
    -- producer=wine=None, and weinauktion's live API can plausibly
    -- return a null quantity/estimate/currency for a single lot without
    -- that being a reason to fail the WHOLE scan (review finding --
    -- NOT NULL here would turn one such row into an IntegrityError,
    -- which auth_db.with_conn turns into a 503 for the entire upload).
    producer_raw    TEXT,
    wine_raw        TEXT,
    region_raw      TEXT,
    vintage         INTEGER,
    quantity        INTEGER,
    estimate_low    REAL,
    estimate_high   REAL,
    currency        TEXT,
    bottle_size_raw TEXT,
    bottle_size_dl  REAL,
    description     TEXT,
    mixed_lot       INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL CHECK(status IN
                      ('needs_review', 'matched', 'rejected')),
    -- NEVER wine_id -- see wine_match.resolve_stable_key's own
    -- docstring for why this is the only value a PATCH confirm/rematch
    -- may accept, and why it's re-verified live against the current
    -- wines table on every GET rather than trusted at face value here.
    stable_key      TEXT,
    -- Top-N suggest_wines() candidates as of the last (re)match, JSON
    -- ([{"stable_key", "canonical_name", "producer", "region", "score"}, ...]) --
    -- only ever read back for display while status='needs_review'.
    candidates_json TEXT,
    confirmed_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_catalog_scan_lots_scan_id ON catalog_scan_lots(scan_id);
CREATE TABLE IF NOT EXISTS tarpit_hits (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_masked     TEXT,
    endpoint      TEXT NOT NULL,
    delay_seconds REAL NOT NULL,
    hit_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tarpit_hits_hit_at ON tarpit_hits(hit_at);
CREATE TABLE IF NOT EXISTS honeypot_hits (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_masked TEXT,
    path      TEXT NOT NULL,
    hit_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_honeypot_hits_hit_at ON honeypot_hits(hit_at);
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
            or "totp_secret" not in user_cols
            or "totp_pending_secret" not in user_cols
            or "totp_enabled" not in user_cols
            or "totp_failed_attempts" not in user_cols
            or "totp_locked_until" not in user_cols
            or "totp_last_used_step" not in user_cols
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
        if "totp_secret" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT")
        if "totp_pending_secret" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN totp_pending_secret TEXT")
        if "totp_enabled" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0")
        if "totp_failed_attempts" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN totp_failed_attempts INTEGER NOT NULL DEFAULT 0")
        if "totp_locked_until" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN totp_locked_until TEXT")
        if "totp_last_used_step" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN totp_last_used_step INTEGER")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _conn(busy_timeout_ms=5000):
    # Autocommit (isolation_level=None): a single statement commits
    # immediately; a multi-statement operation that needs atomicity (e.g.
    # create_user's duplicate-email/first-admin check) wraps itself in an
    # explicit BEGIN IMMEDIATE/COMMIT instead of relying on this module's
    # own implicit transaction handling. busy_timeout lets a writer that
    # loses the BEGIN IMMEDIATE race wait instead of failing immediately
    # -- the default favors correctness (wait out a brief admin-action
    # transaction) for every normal caller. with_conn's own
    # busy_timeout_ms parameter lets a best-effort caller (record_search,
    # the only one not behind an authenticated/rare admin action) pick a
    # much shorter wait instead, see its own docstring.
    conn = sqlite3.connect(AUTH_DB_PATH, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
    conn.executescript(_SCHEMA)
    migrate_schema(conn)
    return conn


def with_conn(fn, busy_timeout_ms=5000):
    """Open one connection, run ``fn(conn)``, always close. DB-level
    failures become a clean 503, mirroring db.py's with_conn for the
    read-only price DB -- a caller that needs a specific sqlite3.Error
    (e.g. create_user's IntegrityError) must catch it itself inside
    ``fn``, before it reaches this blanket handler.

    ``busy_timeout_ms`` (Phase 3c): this is the only writer touching
    AUTH_DB_PATH from a PUBLIC, unauthenticated request path --
    routes.py's search() calls record_search here on every /v1/search
    hit. The default 5000ms wait (right, for an authenticated request
    that can afford to wait out a brief admin-action transaction) would
    otherwise make a single contended admin lock/delete/login stall the
    public search endpoint for up to 5 seconds even though the write
    itself is already wrapped in a try/except that tolerates it simply
    failing -- "never break search" has to mean "never slow it down
    either". A short timeout here fails fast (an immediate
    sqlite3.Error the caller already swallows) instead of blocking."""
    try:
        conn = _conn(busy_timeout_ms)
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


def record_session_activity(conn, session_id, user_id):
    """Append-only "seen at" row for Phase 3c's real multi-point activity
    history -- unlike sessions.last_seen_at (one column, overwritten by
    touch_last_seen every throttle window), this keeps every such tick
    as its own row, so "who was online when" survives the whole life of
    a session, not just its single most recent touch. Called from the
    SAME throttled call site as touch_last_seen (api/auth.py's
    get_current_user, gated by the same is_last_seen_stale() check) so
    this table's growth is bounded exactly like that existing
    mechanism -- not a new, unbounded per-request write.

    That Python-level staleness check alone is NOT enough to prevent
    duplicates: several concurrent requests on the same stale session
    (e.g. a burst right as a session wakes up) all read the same stale
    session row before any of them writes, so all of them pass the
    check and would all insert their own row -- an unconditional INSERT
    has no second guard the way touch_last_seen's own UPDATE does (its
    WHERE clause makes a second, near-simultaneous UPDATE a no-op). The
    `WHERE NOT EXISTS` below is the INSERT-statement equivalent of that
    same guard: it's a single statement, so SQLite's own write lock
    serializes concurrent callers against each other, and only the
    first to actually commit sees no existing fresh row -- every
    following one (even one whose own Python-level check already
    passed) finds the one just inserted and becomes a no-op."""
    cutoff = _iso(time.time() - TOUCH_LAST_SEEN_THROTTLE_SECONDS)
    conn.execute(
        "INSERT INTO session_activity (session_id, user_id, seen_at)"
        " SELECT ?, ?, ? WHERE NOT EXISTS ("
        "  SELECT 1 FROM session_activity"
        "  WHERE session_id = ? AND seen_at >= ?)",
        (session_id, user_id, _now(), session_id, cutoff))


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


def set_locked(conn, user_id, locked, actor_user_id, ip):
    """Lock/unlock a user account -- see _get_lockable_user_or_raise for
    the shared guard checks. BEGIN IMMEDIATE: the guard checks + UPDATE +
    (when locking) session-revoke + the admin_action_log entry below
    must all be atomic, not separate autocommit statements -- an admin
    action that "happened" without its own log entry would be a real
    audit gap, unlike e.g. search_log's best-effort logging (Phase 3c,
    docs/data-api-security-plan.md Stufe 5)."""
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
        record_admin_action(
            conn, actor_user_id, "lock" if locked else "unlock", user_id,
            user["email"], ip=ip)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return list_users(conn, user_id=user_id)


def soft_delete_user(conn, user_id, password_hash, actor_user_id, ip):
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
    role=='admin'/already-deleted guard checks, shared with set_locked.
    ``actor_user_id``/``ip`` (Phase 3c) are written to admin_action_log
    in the SAME transaction as the delete itself -- see set_locked's
    own docstring for why this one isn't best-effort."""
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
        # user["email"] is the REAL address, read above before the
        # UPDATE just overwrote it with placeholder_email -- the audit
        # row must show what was actually deleted, not the anonymized
        # value this same transaction just wrote.
        record_admin_action(conn, actor_user_id, "delete", user_id, user["email"], ip=ip)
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


def attempt_totp_verification(conn, user_id, verify_fn, on_success=None):
    """Shared, ATOMIC lockout check-and-record for EVERY endpoint that
    checks a TOTP/backup code (enroll/verify, disable, backup-codes/
    regenerate, login's second-step verify) -- a per-endpoint counter
    would let an attacker dodge the lockout by switching endpoints.

    The lockout read, the actual code verification (``verify_fn``,
    which may itself write -- e.g. the anti-replay step/backup-code
    consumption below -- and MUST re-read whatever secret it checks
    fresh from ``conn`` itself rather than trust an already-fetched
    user dict, see totp.py), the optional ``on_success`` callback (DB
    work that must only happen once the code is proven valid, e.g.
    promoting a pending secret to active -- see mfa.py's enroll_verify),
    and the failed-attempt write all happen inside ONE ``BEGIN
    IMMEDIATE`` transaction. A previous version checked the lockout and
    recorded the result in two SEPARATE transactions, with the actual
    verification unlocked in between -- a burst of parallel requests
    could all pass the (not-yet-updated) lockout check before any of
    them recorded a failure, giving an attacker roughly "thread-count"
    guesses per lockout window instead of TOTP_LOCKOUT_THRESHOLD.
    Serializing the whole attempt removes that window: only one request
    per user can be inside this function at a time, so every attempt
    genuinely counts -- and, since nothing else can write to this row
    while the BEGIN IMMEDIATE lock is held, ``on_success`` is guaranteed
    to see the exact same secret value ``verify_fn`` just checked.

    Returns ``"success"``, ``"locked"`` (verify_fn was never called --
    a locked-out caller must not get another free guess), or ``"failed"``.
    """
    now_epoch = time.time()
    now_iso = _iso(now_epoch)
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT totp_locked_until, totp_failed_attempts FROM users WHERE id = ?",
            (user_id,)).fetchone()
        locked_until = row["totp_locked_until"] if row else None
        if locked_until is not None and locked_until > now_iso:
            conn.execute("COMMIT")
            return "locked"
        # A lock that has since expired starts the counter fresh -- otherwise
        # a single wrong guess right after expiry would re-lock immediately.
        attempts = (row["totp_failed_attempts"] or 0) if row else 0
        if locked_until is not None and locked_until <= now_iso:
            attempts = 0
        if verify_fn(conn, now_epoch):
            conn.execute(
                "UPDATE users SET totp_failed_attempts = 0, totp_locked_until = NULL"
                " WHERE id = ?", (user_id,))
            if on_success is not None:
                on_success(conn)
            conn.execute("COMMIT")
            return "success"
        attempts += 1
        new_locked_until = (
            _iso(now_epoch + TOTP_LOCKOUT_SECONDS)
            if attempts >= TOTP_LOCKOUT_THRESHOLD else None)
        conn.execute(
            "UPDATE users SET totp_failed_attempts = ?, totp_locked_until = ?"
            " WHERE id = ?", (attempts, new_locked_until, user_id))
        conn.execute("COMMIT")
        return "failed"
    except Exception:
        conn.execute("ROLLBACK")
        raise


def record_totp_step_if_new(conn, user_id, step):
    """Anti-replay for a LIVE (non-backup) TOTP code: a code is valid
    for more than one step (see totp.py's offset window), so accepting
    it once is not enough to prevent a second, later replay of the same
    intercepted/shoulder-surfed code. Returns False (and does not
    advance the stored step) if ``step`` is not strictly newer than the
    last accepted one. Always called from within attempt_totp_verification's
    own BEGIN IMMEDIATE above -- no transaction of its own here (SQLite
    does not support nested transactions), which is exactly what makes
    the lockout-plus-anti-replay check atomic as a whole."""
    row = conn.execute(
        "SELECT totp_last_used_step FROM users WHERE id = ?", (user_id,)).fetchone()
    last_step = row["totp_last_used_step"] if row else None
    if last_step is not None and step <= last_step:
        return False
    conn.execute(
        "UPDATE users SET totp_last_used_step = ? WHERE id = ?", (step, user_id))
    return True


def start_totp_enrollment(conn, user_id, pending_secret):
    """Store a new, not-yet-verified TOTP secret for ``user_id`` --
    overwrites only totp_pending_secret, NEVER the active totp_secret, so
    repeatedly calling this (e.g. restarting enrollment after closing the
    browser mid-flow) can never touch an already-active MFA setup. Raises
    409 if MFA is already enabled: re-enrollment must go through
    disable_totp() first -- otherwise a hijacked session could silently
    swap in its own secret and bypass disable()'s own password+code
    guard, taking over MFA instead of merely failing to add it."""
    user = get_user_by_id(conn, user_id)
    if user["totp_enabled"]:
        raise HTTPException(409, "MFA is already enabled -- disable it before re-enrolling")
    conn.execute(
        "UPDATE users SET totp_pending_secret = ? WHERE id = ?", (pending_secret, user_id))


def complete_totp_enrollment(conn, user_id, backup_code_hashes, keep_session_id):
    """Promote the pending secret to active, store the backup-code
    hashes, and revoke every OTHER session for this user -- a session
    hijacked BEFORE MFA was set up would otherwise keep working with
    full admin rights for up to SESSION_TTL_SECONDS (7 days) even after
    MFA is turned on; this closes that window the moment enrollment
    succeeds.

    Always called as attempt_totp_verification's ``on_success`` callback
    -- no transaction of its own here (SQLite does not support nested
    transactions). This is deliberate, not just for atomicity between
    these three writes: it's what guarantees the secret promoted to
    ``totp_secret`` here is the EXACT SAME value totp.py's verify_fn
    just checked the submitted code against, with no writer able to
    sneak in a different totp_pending_secret in between (closes a real
    TOCTOU an earlier version had, see docs/data-api-security-plan.md
    Section 2.5 / the §7 review log).

    Deliberately does NOT reset totp_last_used_step: the pending secret
    becomes the active secret, so the step that was just accepted to
    *verify* enrollment must stay blocked for the active secret too --
    resetting it here would let that same code (still inside pyotp's
    verification window) be replayed immediately against a login's
    second step."""
    now = _now()
    conn.execute(
        "UPDATE users SET totp_secret = totp_pending_secret, totp_pending_secret = NULL,"
        " totp_enabled = 1, totp_failed_attempts = 0, totp_locked_until = NULL"
        " WHERE id = ?", (user_id,))
    conn.executemany(
        "INSERT INTO mfa_backup_codes (user_id, code_hash, created_at) VALUES (?, ?, ?)",
        [(user_id, h, now) for h in backup_code_hashes])
    revoke_other_sessions(conn, user_id, keep_session_id)


def disable_totp(conn, user_id):
    """Turn MFA off and discard every backup code -- a disabled-then-
    re-enrolled account must never be able to reuse an old backup code
    from a previous enrollment."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE users SET totp_secret = NULL, totp_pending_secret = NULL,"
            " totp_enabled = 0, totp_failed_attempts = 0, totp_locked_until = NULL,"
            " totp_last_used_step = NULL WHERE id = ?", (user_id,))
        conn.execute("DELETE FROM mfa_backup_codes WHERE user_id = ?", (user_id,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def replace_backup_codes(conn, user_id, code_hashes):
    now = _now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM mfa_backup_codes WHERE user_id = ?", (user_id,))
        conn.executemany(
            "INSERT INTO mfa_backup_codes (user_id, code_hash, created_at) VALUES (?, ?, ?)",
            [(user_id, h, now) for h in code_hashes])
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def consume_backup_code(conn, user_id, code_hash):
    """Atomically mark one unused backup code as used. The ``rowcount``
    check (not a preceding SELECT) is what actually prevents a TOCTOU
    double-spend if two requests race to redeem the same code -- only
    the one whose UPDATE actually matched a still-unused row succeeds."""
    cur = conn.execute(
        "UPDATE mfa_backup_codes SET used_at = ? WHERE user_id = ? AND code_hash = ?"
        " AND used_at IS NULL", (_now(), user_id, code_hash))
    return cur.rowcount == 1


# -- Phase 3c "Search-Log/Aktivitätshistorie/Admin-Aktions-Log" -------------


def mask_ip(ip):
    """Mask the last octet (IPv4) or last ~80 bits/5 groups (IPv6) of a
    client IP for search_log -- the search endpoint is anonymous and
    high-volume, a full IP there would be disproportionate (docs/data-
    api-security-plan.md Stufe 5's retention/IP decision; contrast
    record_admin_action below, which keeps the full IP on purpose).
    Returns None unchanged if no IP is available at all (e.g. a test
    client with no real connecting address)."""
    if not ip:
        return None
    # IPv4-mapped IPv6 ("::ffff:203.0.113.42", what a dual-stack socket
    # reports for an IPv4 client) must be masked as IPv4, not IPv6 --
    # split(":") on it gives an empty first group (the "::" elision),
    # so the generic IPv6 loop below would break immediately and every
    # such address would mask to the SAME "::" bucket, merging any
    # number of distinct real clients into one (found by `/code-review
    # high` on PR #244's activity_by_subnet, the first feature to
    # actually aggregate many real clients by this value, rather than
    # just display it per-row like search-log/tarpit-log do).
    if ip.lower().startswith("::ffff:") and "." in ip.rsplit(":", 1)[-1]:
        return mask_ip(ip.rsplit(":", 1)[-1])
    if ":" in ip:
        # IPv6: keep only the first 3 of 8 groups (48 bits), masking the
        # rest. A shortened "::" address (e.g. "2001:db8::1") produces
        # an empty group at the point of the elision when split on ":"
        # -- stop there instead of blindly taking the first 3 elements,
        # which would otherwise carry that empty group through and
        # produce a malformed "x:y:::" (three colons).
        kept = []
        for group in ip.split(":"):
            if group == "" or len(kept) == 3:
                break
            kept.append(group)
        return ":".join(kept) + "::"
    parts = ip.split(".")
    if len(parts) == 4:
        return ".".join(parts[:3]) + ".0"
    return ip


def record_search(conn, user_id, query, result_count, ip):
    """Best-effort search-log row for routes.py's /v1/search -- caller
    wraps this in try/except, same convention as get_current_user's
    touch_last_seen call: logging must never break the search itself.
    ``query`` is truncated here independent of routes.py's own
    Query(max_length=...) on the request parameter -- a second,
    DB-layer bound rather than trusting the API layer alone."""
    conn.execute(
        "INSERT INTO search_log (user_id, query, result_count, searched_at, ip_masked)"
        " VALUES (?, ?, ?, ?, ?)",
        (user_id, query[:MAX_LOGGED_SEARCH_QUERY_LENGTH], result_count,
         _now(), mask_ip(ip)))


def list_search_log(conn, limit, offset):
    """Newest first. Returns (rows, total) -- total is the full count
    ignoring limit/offset, for the admin UI's pagination controls."""
    rows = conn.execute(
        "SELECT id, user_id, query, result_count, searched_at, ip_masked"
        " FROM search_log ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset)).fetchall()
    total = conn.execute("SELECT COUNT(*) AS n FROM search_log").fetchone()["n"]
    return rows, total


def record_tarpit_hit(conn, ip, endpoint, delay_seconds):
    """Best-effort log row for routes.py's apply_tarpit dependency (see
    tarpit.py Stufe 3.5) -- same convention as record_search above:
    caller wraps this in try/except, logging must never affect the
    delay/response it is recording. Only called when delay_seconds > 0
    (a caller still under the free threshold never shows up here)."""
    conn.execute(
        "INSERT INTO tarpit_hits (ip_masked, endpoint, delay_seconds, hit_at)"
        " VALUES (?, ?, ?, ?)",
        (mask_ip(ip), endpoint, delay_seconds, _now()))


def list_tarpit_hits(conn, limit, offset):
    """Newest first. Returns (rows, total), same pagination convention
    as list_search_log above."""
    rows = conn.execute(
        "SELECT id, ip_masked, endpoint, delay_seconds, hit_at"
        " FROM tarpit_hits ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset)).fetchall()
    total = conn.execute("SELECT COUNT(*) AS n FROM tarpit_hits").fetchone()["n"]
    return rows, total


def record_honeypot_hit(conn, ip, path):
    """Best-effort log row for honeypot.py's wines_export bait route
    (Backlog Ticket 2 "Honeypots") -- same convention as
    record_tarpit_hit above: caller wraps this in try/except, logging
    must never affect the response. Unlike record_tarpit_hit, called
    on EVERY hit, not only past some threshold -- there is no
    legitimate threshold here, any hit is already the signal."""
    conn.execute(
        "INSERT INTO honeypot_hits (ip_masked, path, hit_at)"
        " VALUES (?, ?, ?)",
        (mask_ip(ip), path, _now()))


def list_honeypot_hits(conn, limit, offset):
    """Newest first. Returns (rows, total), same pagination convention
    as list_tarpit_hits above."""
    rows = conn.execute(
        "SELECT id, ip_masked, path, hit_at"
        " FROM honeypot_hits ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset)).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM honeypot_hits").fetchone()["n"]
    return rows, total


def activity_by_subnet(conn, hours, now=None):
    """Backlog Ticket 4 ("Auswertung"): per-subnet rollup of search_log
    + tarpit_hits over the last `hours`, sorted by tarpit hits first
    (strongest "this is suspicious" signal), then by search volume,
    then by recency -- NOT a time-ordered list. Grouped
    by ip_masked -- already a /24 (IPv4) or /48 (IPv6) *subnet*, never a
    single real address (see mask_ip above) -- so one row can represent
    many people behind the same NAT/ISP block, not one visitor; this is
    deliberately named/returned as "subnet", not "ip", to avoid
    repeating the per-IP-as-identity overclaim Backlog Ticket 7's own
    review caught (visitor_tracker.py's "Known, accepted limitation").

    Counts only ADMITTED requests: a request apply_rate_limit rejects
    outright with 429 (Stufe 3.1/3.2, PR #242) never reaches search_log
    or tarpit_hits at all, so a hard-429'd flood shows as far fewer
    rows than it actually sent. These two tables answer "how much
    traffic got through", not "how much traffic was attempted" --
    logging every rejected request too was considered and rejected,
    see docs/backlog.md's Ticket 4 entry.

    `now` is injectable for tests (same convention as visitor_tracker.
    py's `record`/`count_active`) -- defaults to the real wall clock.
    Two GROUP BY queries, not a UNION'd one: the two tables don't share
    a row shape (tarpit_hits has no user_id/query column), and merging
    two already-aggregated, small result sets in Python is simpler than
    forcing SQLite to UNION two full-table scans before grouping."""
    since = _iso((time.time() if now is None else now) - hours * 3600)
    search_rows = conn.execute(
        "SELECT ip_masked, COUNT(*) AS n, MAX(searched_at) AS last_seen"
        " FROM search_log WHERE ip_masked IS NOT NULL AND searched_at >= ?"
        " GROUP BY ip_masked", (since,)).fetchall()
    tarpit_rows = conn.execute(
        "SELECT ip_masked, COUNT(*) AS n, SUM(delay_seconds) AS delay_total,"
        " MAX(hit_at) AS last_seen FROM tarpit_hits"
        " WHERE ip_masked IS NOT NULL AND hit_at >= ? GROUP BY ip_masked",
        (since,)).fetchall()

    by_subnet = {}

    def _entry(ip_masked):
        return by_subnet.setdefault(ip_masked, {
            "subnet": ip_masked, "search_count": 0, "tarpit_hit_count": 0,
            "tarpit_delay_total": 0.0, "last_seen": None,
        })

    def _bump_last_seen(entry, candidate):
        if candidate is not None and (
                entry["last_seen"] is None or candidate > entry["last_seen"]):
            entry["last_seen"] = candidate

    for row in search_rows:
        entry = _entry(row["ip_masked"])
        entry["search_count"] = row["n"]
        _bump_last_seen(entry, row["last_seen"])
    for row in tarpit_rows:
        entry = _entry(row["ip_masked"])
        entry["tarpit_hit_count"] = row["n"]
        entry["tarpit_delay_total"] = row["delay_total"] or 0.0
        _bump_last_seen(entry, row["last_seen"])

    return sorted(
        by_subnet.values(),
        key=lambda e: (e["tarpit_hit_count"], e["search_count"], e["last_seen"]),
        reverse=True)


def record_admin_action(conn, actor_user_id, action, target_user_id, target_email, *, ip):
    """Always called from WITHIN set_locked's/soft_delete_user's own
    BEGIN IMMEDIATE -- unlike record_search above, an admin action that
    "happened" without a corresponding log entry would be a real audit
    gap (the whole point of this table), not a tolerable best-effort
    miss. ``ip`` is stored in full here, deliberately unlike
    search_log's masked IP -- see mask_ip's own docstring for why the
    two differ.

    ``target_email`` must be the email the CALLER already read BEFORE
    any mutation in this same transaction, not looked up here: for a
    "delete" action, soft_delete_user overwrites users.email with the
    anonymized placeholder before this function ever runs, so reading
    it fresh here would snapshot the placeholder, not the real address
    the action was actually taken against. actor_email is looked up
    fresh here instead, since the admin's own row is never the one
    being mutated by this call (the 409 admin-protection guard in
    _get_lockable_user_or_raise makes an admin targeting themselves
    impossible). Both emails are stored as a point-in-time snapshot,
    not joined against the live users table when read back -- a LEFT
    JOIN at read time would retroactively rewrite target_email for
    EVERY past action against a user the moment that user is later
    soft-deleted, defeating the log's own purpose of showing who did
    what to whom at the time it happened."""
    actor = get_user_by_id(conn, actor_user_id)
    conn.execute(
        "INSERT INTO admin_action_log (actor_user_id, actor_email, action,"
        " target_user_id, target_email, occurred_at, ip)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (actor_user_id, actor["email"] if actor else None, action, target_user_id,
         target_email, _now(), ip))


def list_admin_action_log(conn, limit, offset):
    """Newest first. Returns (rows, total), same pagination shape as
    list_search_log above. actor_email/target_email are read directly
    from this table, NOT joined against the live users table -- see
    record_admin_action's own docstring for why a live join would
    retroactively rewrite a past action's target_email the moment that
    user is later soft-deleted."""
    rows = conn.execute(
        "SELECT id, actor_user_id, actor_email, action, target_user_id,"
        " target_email, occurred_at, ip"
        " FROM admin_action_log ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset)).fetchall()
    total = conn.execute("SELECT COUNT(*) AS n FROM admin_action_log").fetchone()["n"]
    return rows, total


MAX_ACTIVITY_PER_SESSION = 20


def list_user_sessions(conn, user_id):
    """Every session row for ``user_id`` (newest first) plus, per
    session, the most recent MAX_ACTIVITY_PER_SESSION session_activity
    timestamps recorded for it (chronological order) -- together these
    are what actually answers "who was online when" (session rows alone
    only have created_at/last_seen_at/revoked_at, see this phase's own
    Gate-G0 note on why that's not enough at a 7-day session TTL).
    Filters session_activity by ``user_id`` directly (that column is
    already stored there for exactly this) rather than an IN(...) over
    this call's own session ids -- avoids building a variable-length
    placeholder list for what would otherwise look like dynamic SQL
    construction.

    The cap matters because a continuously active session can otherwise
    accumulate one row per throttled minute for up to LOG_RETENTION_DAYS
    (90) days -- tens of thousands of timestamps, which the admin UI has
    no use rendering in full. The SQL window function below keeps that
    bound at the database layer rather than fetching everything and
    truncating in Python.

    Returns (sessions, activity_by_session) where activity_by_session
    is a dict of session_id -> list[seen_at timestamps]; a session with
    no recorded activity maps to an empty list, never a missing key."""
    sessions = conn.execute(
        "SELECT id, created_at, expires_at, revoked_at, user_agent, ip"
        " FROM sessions WHERE user_id = ? ORDER BY created_at DESC",
        (user_id,)).fetchall()
    activity_by_session = {s["id"]: [] for s in sessions}
    activity_rows = conn.execute(
        "SELECT session_id, seen_at FROM ("
        "  SELECT session_id, seen_at,"
        "         ROW_NUMBER() OVER ("
        "           PARTITION BY session_id ORDER BY seen_at DESC) AS rn"
        "  FROM session_activity WHERE user_id = ?"
        ") WHERE rn <= ? ORDER BY seen_at",
        (user_id, MAX_ACTIVITY_PER_SESSION)).fetchall()
    for r in activity_rows:
        activity_by_session.setdefault(r["session_id"], []).append(r["seen_at"])
    return sessions, activity_by_session


def prune_old_logs(conn):
    """Delete search_log/session_activity/admin_action_log/tarpit_hits
    rows older than LOG_RETENTION_DAYS. Called once at API startup
    (main.py's lifespan handler), not on a cron -- today's traffic
    doesn't justify a scheduled job, and session_activity's growth is
    already bounded by touch_last_seen's own throttle (see
    record_session_activity).

    tarpit_hits was added later (Stufe 3.5) and missed this function
    at the time -- found while building Backlog Ticket 4's activity-
    by-subnet rollup (2026-12-23), which reads tarpit_hits and would
    otherwise scan an ever-growing table forever. honeypot_hits
    (Backlog Ticket 2 "Honeypots", 2026-12-24) was added WITH this
    function already covering it, learning from that miss."""
    cutoff = _iso(time.time() - LOG_RETENTION_DAYS * 24 * 3600)
    conn.execute("DELETE FROM search_log WHERE searched_at < ?", (cutoff,))
    conn.execute("DELETE FROM session_activity WHERE seen_at < ?", (cutoff,))
    conn.execute("DELETE FROM admin_action_log WHERE occurred_at < ?", (cutoff,))
    conn.execute("DELETE FROM tarpit_hits WHERE hit_at < ?", (cutoff,))
    conn.execute("DELETE FROM honeypot_hits WHERE hit_at < ?", (cutoff,))


# -- Phase 3d "Admin-Dashboard/Import-Trigger" ------------------------------


def record_import_trigger_if_not_cooling_down(conn, user_id):
    """Atomically check-and-record within ONE BEGIN IMMEDIATE -- a double
    click (or two admins) must not both pass the "no recent trigger"
    check before either commits; only the first reserves the slot.
    Returns ``(trigger_id, triggered_at)`` on success, or ``None`` if
    still within the cooldown (caller must then raise 429, never call
    GitHub).

    Deliberately NOT rolled back here if the GitHub dispatch that
    follows then fails with an AMBIGUOUS (transport-level) error: the
    attempt itself is what the cooldown rate-limits in that case, since
    it's unknown whether GitHub actually received it. A caller that gets
    back a DEFINITIVE failure (GitHub responded, nothing was dispatched
    -- e.g. a bad token) should call release_import_trigger_cooldown
    below instead of leaving an admin to wait out the full cooldown just
    to retry after fixing a misconfiguration."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        cutoff = _iso(time.time() - IMPORT_TRIGGER_COOLDOWN_SECONDS)
        recent = conn.execute(
            "SELECT 1 FROM import_triggers WHERE triggered_at >= ? LIMIT 1",
            (cutoff,)).fetchone()
        if recent is not None:
            conn.execute("ROLLBACK")
            return None
        now = _now()
        cur = conn.execute(
            "INSERT INTO import_triggers (user_id, triggered_at) VALUES (?, ?)",
            (user_id, now))
        conn.execute("COMMIT")
        return cur.lastrowid, now
    except Exception:
        conn.execute("ROLLBACK")
        raise


def release_import_trigger_cooldown(conn, trigger_id):
    """Undo one record_import_trigger_if_not_cooling_down reservation by
    its row id (not by triggered_at: two admins could in principle
    share the same second-precision timestamp) -- see that function's
    own docstring for when this is and isn't appropriate to call. The
    row is deleted outright (not just marked) since a GitHub-rejected
    dispatch never happened at all -- there's nothing for the dashboard
    to show about it, unlike mark_import_trigger_outcome's "ambiguous"
    below, which deliberately keeps the row visible."""
    conn.execute("DELETE FROM import_triggers WHERE id = ?", (trigger_id,))


def mark_import_trigger_outcome(conn, trigger_id, outcome):
    """Record how a RESERVED trigger (one that record_import_trigger_
    if_not_cooling_down didn't block) actually turned out --
    ``"dispatched"`` (GitHub accepted it) or ``"ambiguous"`` (GitHub
    never answered, or answered with a 5xx that doesn't prove nothing
    was queued). Never called for a definitive rejection -- that path
    uses release_import_trigger_cooldown above instead, so this
    column's own NULL (the insert's initial value) only persists if
    this very UPDATE itself never lands -- either the process crashed
    between reservation and this call, or admin.py's own best-effort
    wrapper (_finalize_trigger_best_effort) caught a failure here (e.g.
    the auth DB momentarily contended) and swallowed it, including
    after an otherwise-successful dispatch. Both are accepted,
    unresolved edge cases the dashboard treats the same as
    "ambiguous"."""
    conn.execute(
        "UPDATE import_triggers SET outcome = ? WHERE id = ?", (outcome, trigger_id))


def get_last_import_trigger(conn):
    """Most recent manual import trigger, joined against the LIVE users
    table for the admin's current email -- unlike record_admin_action's
    point-in-time snapshot above, a live join is safe here: the only
    possible actor is an admin account, and those can never be
    soft-deleted (the 409 guard on role=='admin' in
    _get_lockable_user_or_raise), so there's no later-deleted case to
    guard against the way there is for admin_action_log's targets."""
    return conn.execute(
        "SELECT it.triggered_at, it.outcome, u.email FROM import_triggers it"
        " JOIN users u ON u.id = it.user_id"
        " ORDER BY it.id DESC LIMIT 1").fetchone()


# -- Phase 4a "Katalog-Scanner" ---------------------------------------------


def insert_catalog_scan(conn, *, scan_id, user_id, label, house_name,
                         source, auction_title, auction_date, premium_rate,
                         skipped_count, lots):
    """``lots``: a list of dicts, each already shaped exactly like
    catalog_scan_lots' own columns (lot_no/producer_raw/wine_raw/
    region_raw/vintage/quantity/estimate_low/estimate_high/currency/
    bottle_size_raw/bottle_size_dl/description/mixed_lot/
    candidates_json) -- api/catalog_scan.py builds this shape (including
    running wine_match.suggest_wines per row for candidates_json) BEFORE
    calling this function, never inside this BEGIN IMMEDIATE: that
    matching work is real CPU time (hundreds of ms per row over a
    multi-thousand-lot catalog, confirmed real against a live 3045-lot
    auction), and holding this table's write lock for the whole scan
    would stall every other writer touching this same auth DB file for
    just as long -- the same reasoning as soft_delete_user's own
    BEGIN-IMMEDIATE-comes-after-the-CPU-work docstring.

    Every inserted row starts 'needs_review' -- see wine_match.
    suggest_wines' own docstring for why nothing is ever auto-matched,
    even a literal 100 score. Returns ``scan_id`` unchanged."""
    now = _now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO catalog_scans (id, user_id, uploaded_at, label,"
            " house_name, source, auction_title, auction_date,"
            " premium_rate, row_count, skipped_count, matched_count,"
            " needs_review_count)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (scan_id, user_id, now, label, house_name, source,
             auction_title, auction_date, premium_rate, len(lots),
             skipped_count, len(lots)))
        conn.executemany(
            "INSERT INTO catalog_scan_lots (scan_id, lot_no, producer_raw,"
            " wine_raw, region_raw, vintage, quantity, estimate_low,"
            " estimate_high, currency, bottle_size_raw, bottle_size_dl,"
            " description, mixed_lot, status, candidates_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " 'needs_review', ?)",
            [(scan_id, lot["lot_no"], lot["producer_raw"], lot["wine_raw"],
              lot["region_raw"], lot["vintage"], lot["quantity"],
              lot["estimate_low"], lot["estimate_high"], lot["currency"],
              lot["bottle_size_raw"], lot["bottle_size_dl"],
              lot["description"], 1 if lot["mixed_lot"] else 0,
              lot["candidates_json"])
             for lot in lots])
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return scan_id


def list_catalog_scans(conn, user_id):
    """Own scans only, newest first -- ``user_id`` is always a bound
    WHERE parameter (never a path the caller could omit), same isolation
    discipline as get_catalog_scan/list_catalog_scan_lots below."""
    return conn.execute(
        "SELECT * FROM catalog_scans WHERE user_id = ? ORDER BY uploaded_at DESC",
        (user_id,)).fetchall()


def get_catalog_scan(conn, scan_id, user_id):
    """Returns None for a scan that doesn't exist OR belongs to a
    different user -- both cases must produce the same 404 at the API
    layer, never a 403 that would confirm to a non-owner that a given
    scan_id exists at all (same "no oracle" principle as every other
    per-user resource in this file)."""
    return conn.execute(
        "SELECT * FROM catalog_scans WHERE id = ? AND user_id = ?",
        (scan_id, user_id)).fetchone()


def list_catalog_scan_lots(conn, scan_id, user_id):
    """Every lot of one scan -- the join against catalog_scans (not a
    bare ``WHERE scan_id = ?``) is what enforces per-user isolation
    here, since catalog_scan_lots itself carries no user_id column of
    its own. Returns an empty list for a scan_id that isn't real or
    isn't this user's, exactly like get_catalog_scan -- callers that
    need to distinguish "no such scan" from "scan has no lots" should
    call get_catalog_scan first (see api/catalog_scan.py)."""
    return conn.execute(
        "SELECT l.* FROM catalog_scan_lots l"
        " JOIN catalog_scans s ON s.id = l.scan_id"
        " WHERE s.id = ? AND s.user_id = ? ORDER BY l.id",
        (scan_id, user_id)).fetchall()


def get_catalog_scan_lot(conn, scan_id, user_id, lot_id):
    """One lot, isolation-checked the same way as list_catalog_scan_lots
    above. Returns None if the scan/lot doesn't exist or isn't this
    user's, or if ``lot_id`` belongs to a DIFFERENT scan than
    ``scan_id`` (the AND l.scan_id = ? clause) -- a client that owns
    scan A must not be able to PATCH a lot_id it guessed from scan B,
    even one of its own."""
    return conn.execute(
        "SELECT l.* FROM catalog_scan_lots l"
        " JOIN catalog_scans s ON s.id = l.scan_id"
        " WHERE s.id = ? AND s.user_id = ? AND l.id = ? AND l.scan_id = ?",
        (scan_id, user_id, lot_id, scan_id)).fetchone()


def delete_catalog_scan(conn, scan_id, user_id):
    """Deletes the scan and all its lots. Returns True if a scan was
    actually deleted, False if it didn't exist or wasn't this user's
    (caller must treat False as a 404). BEGIN IMMEDIATE: the ownership
    check and both deletes must be atomic, not three separate autocommit
    statements that could race a concurrent delete of the same scan."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        scan = get_catalog_scan(conn, scan_id, user_id)
        if scan is None:
            conn.execute("ROLLBACK")
            return False
        conn.execute(
            "DELETE FROM catalog_scan_lots WHERE scan_id = ?", (scan_id,))
        conn.execute("DELETE FROM catalog_scans WHERE id = ?", (scan_id,))
        conn.execute("COMMIT")
        return True
    except Exception:
        conn.execute("ROLLBACK")
        raise


def update_catalog_scan_lot(conn, *, scan_id, user_id, lot_id, status,
                             stable_key=None, candidates_json=None,
                             producer_raw=None, wine_raw=None,
                             region_raw=None):
    """Apply a PATCH confirm/reject/rematch to one lot and recompute
    catalog_scans' matched_count/needs_review_count in the SAME
    transaction (see that table's own comment -- these are cheap,
    denormalized counters for the list view, never a live COUNT(*) on
    every GET /). Returns the updated row, or None if the lot/scan
    doesn't belong to ``user_id`` (caller must treat that as 404 --
    same no-oracle principle as get_catalog_scan).

    ``producer_raw``/``wine_raw``/``region_raw`` are only ever non-None
    for a 'rematch' PATCH (the admin typed corrected free text) --
    COALESCE keeps the stored value unchanged for confirm/reject, which
    never touch the raw text. ``confirmed_at`` is set to now() only when
    ``status == 'matched'``, and cleared (NULL) otherwise -- a lot that
    was once confirmed and is later rejected/rematched must not keep
    showing a stale "confirmed at" timestamp for a match that no longer
    holds."""
    now = _now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        lot = get_catalog_scan_lot(conn, scan_id, user_id, lot_id)
        if lot is None:
            conn.execute("ROLLBACK")
            return None
        conn.execute(
            "UPDATE catalog_scan_lots SET status = ?, stable_key = ?,"
            " candidates_json = COALESCE(?, candidates_json),"
            " producer_raw = COALESCE(?, producer_raw),"
            " wine_raw = COALESCE(?, wine_raw),"
            " region_raw = COALESCE(?, region_raw),"
            " confirmed_at = CASE WHEN ? = 'matched' THEN ? ELSE NULL END"
            " WHERE id = ?",
            (status, stable_key, candidates_json, producer_raw, wine_raw,
             region_raw, status, now, lot_id))
        conn.execute(
            "UPDATE catalog_scans SET"
            " matched_count = (SELECT COUNT(*) FROM catalog_scan_lots"
            "   WHERE scan_id = ? AND status = 'matched'),"
            " needs_review_count = (SELECT COUNT(*) FROM catalog_scan_lots"
            "   WHERE scan_id = ? AND status = 'needs_review')"
            " WHERE id = ?",
            (scan_id, scan_id, scan_id))
        conn.execute("COMMIT")
        return get_catalog_scan_lot(conn, scan_id, user_id, lot_id)
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _now():
    return _iso(time.time())


def _iso(epoch_seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch_seconds))
