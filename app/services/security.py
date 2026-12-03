"""Shared cryptographic, hashing, audit logging, and sanitization helpers."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import time
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import Settings, b64u_decode, b64u_encode


def sha256_hex(raw: str) -> str:
    """Return hex SHA-256 digest of UTF-8 string."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_ip(ip: Optional[str], secret: str) -> str:
    """HMAC-hash client IP for privacy-preserving audit logs."""
    if not ip:
        return "unknown"
    return hmac.new(secret.encode("utf-8"), ip.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def log_audit(conn: sqlite3.Connection, event_type: str, ip_hash: str, detail: str = "") -> None:
    """Insert an entry into security_audit_log."""
    conn.execute(
        """
        INSERT INTO security_audit_log (event_type, actor_ip_hash, detail)
        VALUES (?, ?, ?)
        """,
        (event_type, ip_hash, detail[:500]),
    )


def encrypt_secret(plaintext: str, key_b64: str) -> tuple[str, str]:
    """Encrypt plaintext using AES-256-GCM; returns (ciphertext_b64u, nonce_b64u)."""
    key = b64u_decode(key_b64)
    if len(key) != 32:
        key = hashlib.sha256(key).digest()
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return b64u_encode(ct), b64u_encode(nonce)


def decrypt_secret(ciphertext_b64: str, nonce_b64: str, key_b64: str) -> str:
    """Decrypt AES-256-GCM payload."""
    key = b64u_decode(key_b64)
    if len(key) != 32:
        key = hashlib.sha256(key).digest()
    ct = b64u_decode(ciphertext_b64)
    nonce = b64u_decode(nonce_b64)
    pt = AESGCM(key).decrypt(nonce, ct, None)
    return pt.decode("utf-8")


def now_ts() -> int:
    """Current UNIX epoch seconds."""
    return int(time.time())


def apply_security_headers(headers: dict[str, str] | object) -> None:
    """Attach mandatory stealth & anti-indexing headers."""
    headers["X-Robots-Tag"] = "noindex, nofollow"
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "no-referrer"
    headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    headers["Pragma"] = "no-cache"


def get_client_ip(request) -> str:
    """Extract client IP safely for rate-limit scoping."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "127.0.0.1"


def validate_session_cookie(
    conn: sqlite3.Connection,
    settings: Settings,
    raw_token: Optional[str],
    touch: bool = True,
) -> Optional[sqlite3.Row]:
    """Validate active session token, idle timeout, and expiration."""
    if not raw_token:
        return None
    token_hash = sha256_hex(raw_token)
    now = now_ts()
    row = conn.execute(
        """
        SELECT s.*, oc.idle_timeout_sec
        FROM sessions s
        JOIN owner_config oc ON oc.id = 1
        WHERE s.token_hash = ? AND s.revoked = 0
        """,
        (token_hash,),
    ).fetchone()
    if row is None:
        return None
    idle_limit = int(row["idle_timeout_sec"] or settings.IDLE_TIMEOUT_SECONDS)
    if row["expires_at"] < now or (now - row["last_activity_at"]) > idle_limit:
        conn.execute("UPDATE sessions SET revoked = 1 WHERE id = ?", (row["id"],))
        return None
    if touch:
        conn.execute("UPDATE sessions SET last_activity_at = ? WHERE id = ?", (now, row["id"]))
    return row
