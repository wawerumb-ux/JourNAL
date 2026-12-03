"""Authentication, Argon2id PIN hashing, rate-limiting, and session management."""

from __future__ import annotations

import secrets
import sqlite3
from typing import Optional, Tuple

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.config import Settings
from app.services.security import now_ts, sha256_hex

_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)


def hash_pin(pin: str) -> str:
    """Hash owner PIN using Argon2id."""
    return _hasher.hash(pin)


def verify_pin(pin: str, pin_hash: str) -> bool:
    """Constant-time Argon2id PIN verification."""
    try:
        return _hasher.verify(pin_hash, pin)
    except (VerifyMismatchError, Exception):
        return False


def check_rate_limit(conn: sqlite3.Connection, scope: str) -> int:
    """Return remaining lockout seconds (0 if allowed)."""
    row = conn.execute(
        "SELECT locked_until FROM auth_rate_limits WHERE scope = ?",
        (scope,),
    ).fetchone()
    if row is None:
        return 0
    remaining = int(row["locked_until"]) - now_ts()
    return max(0, remaining)


def record_auth_failure(conn: sqlite3.Connection, scope: str) -> int:
    """Increment failure count and apply exponential backoff; returns new lockout seconds."""
    row = conn.execute(
        "SELECT failed_attempts FROM auth_rate_limits WHERE scope = ?",
        (scope,),
    ).fetchone()
    attempts = (int(row["failed_attempts"]) if row else 0) + 1
    lock_sec = 0
    if attempts >= 3:
        lock_sec = min(3600, 2 ** (attempts - 2))
    locked_until = now_ts() + lock_sec
    conn.execute(
        """
        INSERT INTO auth_rate_limits (scope, failed_attempts, locked_until, updated_at)
        VALUES (?, ?, ?, datetime('now'))
        ON CONFLICT(scope) DO UPDATE SET
            failed_attempts = excluded.failed_attempts,
            locked_until = excluded.locked_until,
            updated_at = datetime('now')
        """,
        (scope, attempts, locked_until),
    )
    return lock_sec


def reset_rate_limit(conn: sqlite3.Connection, scope: str) -> None:
    """Reset failed attempts after successful unlock."""
    conn.execute("DELETE FROM auth_rate_limits WHERE scope = ?", (scope,))


def get_valid_preauth(conn: sqlite3.Connection, raw_preauth: Optional[str]) -> Optional[sqlite3.Row]:
    """Fetch active, unconsumed, non-expired pre-auth token row."""
    if not raw_preauth:
        return None
    row = conn.execute(
        """
        SELECT * FROM preauth_tokens
        WHERE token_hash = ? AND consumed = 0 AND expires_at >= ?
        """,
        (sha256_hex(raw_preauth), now_ts()),
    ).fetchone()
    return row


def consume_preauth(conn: sqlite3.Connection, token_hash: str) -> None:
    """Mark pre-auth token as single-use consumed."""
    conn.execute("UPDATE preauth_tokens SET consumed = 1 WHERE token_hash = ?", (token_hash,))


def create_session(
    conn: sqlite3.Connection,
    settings: Settings,
    auth_method: str,
) -> Tuple[str, str]:
    """Create a new authenticated session; returns (raw_session_token, csrf_token)."""
    session_id = secrets.token_urlsafe(16)
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    now = now_ts()
    # Absolute max session lifetime: 12 hours (idle timeout enforced separately)
    expires_at = now + 43200
    conn.execute(
        """
        INSERT INTO sessions (id, token_hash, csrf_token, auth_method, expires_at, last_activity_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (session_id, sha256_hex(raw_token), csrf_token, auth_method, expires_at, now),
    )
    return raw_token, csrf_token


def revoke_session(conn: sqlite3.Connection, raw_token: Optional[str]) -> None:
    """Immediately invalidate a session token."""
    if not raw_token:
        return
    conn.execute("UPDATE sessions SET revoked = 1 WHERE token_hash = ?", (sha256_hex(raw_token),))


def ensure_dev_session(conn: sqlite3.Connection, settings: Settings) -> Tuple[str, str, sqlite3.Row]:
    """Create or reuse a dev bypass session (only for STEALTH_DISABLED mode)."""
    row = conn.execute(
        """
        SELECT s.*, oc.idle_timeout_sec
        FROM sessions s
        JOIN owner_config oc ON oc.id = 1
        WHERE s.revoked = 0 AND s.auth_method = 'dev_bypass'
        ORDER BY s.last_activity_at DESC
        LIMIT 1
        """,
    ).fetchone()
    now = now_ts()
    if row is not None and int(row["expires_at"]) > now:
        conn.execute("UPDATE sessions SET last_activity_at = ? WHERE id = ?", (now, row["id"]))
        raw_token = secrets.token_urlsafe(32)
        conn.execute("UPDATE sessions SET token_hash = ? WHERE id = ?", (sha256_hex(raw_token), row["id"]))
        refreshed = conn.execute(
            """
            SELECT s.*, oc.idle_timeout_sec
            FROM sessions s JOIN owner_config oc ON oc.id = 1
            WHERE s.id = ?
            """,
            (row["id"],),
        ).fetchone()
        return raw_token, refreshed["csrf_token"], refreshed

    raw_token, csrf = create_session(conn, settings, "dev_bypass")
    session = conn.execute(
        """
        SELECT s.*, oc.idle_timeout_sec
        FROM sessions s JOIN owner_config oc ON oc.id = 1
        WHERE s.token_hash = ?
        """,
        (sha256_hex(raw_token),),
    ).fetchone()
    return raw_token, csrf, session
