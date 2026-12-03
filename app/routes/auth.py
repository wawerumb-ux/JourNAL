"""Authentication endpoints (Pre-Auth WebAuthn/PIN + Authenticated Security Management)."""

from __future__ import annotations

import json
import secrets
from typing import Any, Dict, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.db import db_session
from app.routes.decoy import PREAUTH_COOKIE_NAME, SESSION_COOKIE_NAME
from app.services.auth import (
    check_rate_limit,
    consume_preauth,
    create_session,
    get_valid_preauth,
    hash_pin,
    record_auth_failure,
    reset_rate_limit,
    revoke_session,
    verify_pin,
)
from app.services.security import get_client_ip, hash_ip, log_audit
from app.services.webauthn import (
    build_authentication_options,
    build_registration_options,
    verify_authentication_response,
    verify_registration_response,
)

router = APIRouter()


class PinVerifyRequest(BaseModel):
    pin: str = Field(..., min_length=4, max_length=64)


class PinUpdateRequest(BaseModel):
    current_pin: str = Field(..., min_length=4, max_length=64)
    new_pin: str = Field(..., min_length=6, max_length=64)


class SecurityPrefsRequest(BaseModel):
    cloak_on_hide: Optional[bool] = None
    idle_timeout_sec: Optional[int] = Field(default=None, ge=60, le=7200)
    watermark_text: Optional[str] = Field(default=None, max_length=80)


class WebAuthnRegisterVerifyRequest(BaseModel):
    device_name: str = Field(default="Passkey / Biometric Device", max_length=80)
    credential: Dict[str, Any]


def _issue_session_response(
    raw_session: str,
    csrf_token: str,
    secure_cookies: bool,
    auth_method: str,
) -> JSONResponse:
    resp = JSONResponse(
        {
            "status": "authenticated",
            "auth_method": auth_method,
            "csrf_token": csrf_token,
        }
    )
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_session,
        max_age=43200,
        httponly=True,
        samesite="strict",
        secure=secure_cookies,
        path="/",
    )
    resp.delete_cookie(key=PREAUTH_COOKIE_NAME, path="/")
    return resp


@router.post("/auth/pin/verify")
def verify_pin_unlock(request: Request, payload: PinVerifyRequest) -> JSONResponse:
    """Authenticate owner PIN using single-use Pre-Auth cookie."""
    settings = request.app.state.settings
    ip_hash = hash_ip(get_client_ip(request), settings.SESSION_SECRET)
    scope = f"pin:{ip_hash}"

    with db_session(settings) as conn:
        preauth = get_valid_preauth(conn, request.cookies.get(PREAUTH_COOKIE_NAME))
        if preauth is None:
            return JSONResponse({"detail": "Pre-auth token expired or missing."}, status_code=401)

        wait_sec = check_rate_limit(conn, scope)
        if wait_sec > 0:
            return JSONResponse(
                {"detail": f"Rate limited. Retry in {wait_sec}s."},
                status_code=429,
            )

        owner = conn.execute("SELECT pin_hash FROM owner_config WHERE id = 1").fetchone()
        if not owner or not owner["pin_hash"]:
            return JSONResponse(
                {"detail": "Owner PIN not provisioned. Run setup-owner CLI."},
                status_code=400,
            )

        if not verify_pin(payload.pin, owner["pin_hash"]):
            lock_sec = record_auth_failure(conn, scope)
            log_audit(conn, "pin_login_failed", ip_hash, f"lock_sec={lock_sec}")
            msg = f"Invalid PIN. Locked for {lock_sec}s." if lock_sec else "Invalid PIN."
            return JSONResponse({"detail": msg}, status_code=401)

        reset_rate_limit(conn, scope)
        consume_preauth(conn, preauth["token_hash"])
        raw_session, csrf = create_session(conn, settings, "pin")
        log_audit(conn, "vault_unlocked", ip_hash, "method=pin")

    return _issue_session_response(raw_session, csrf, settings.SECURE_COOKIES, "pin")


@router.post("/auth/webauthn/options")
def webauthn_login_options(request: Request) -> JSONResponse:
    """Generate WebAuthn authentication challenge for pre-authenticated owner."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        preauth = get_valid_preauth(conn, request.cookies.get(PREAUTH_COOKIE_NAME))
        if preauth is None:
            return JSONResponse({"detail": "Pre-auth token expired or missing."}, status_code=401)
        creds = conn.execute("SELECT credential_id FROM webauthn_credentials").fetchall()
        if not creds:
            return JSONResponse({"detail": "No passkey enrolled yet."}, status_code=400)
        rp_id = request.url.hostname or settings.RP_ID
        options, challenge = build_authentication_options(rp_id, [c["credential_id"] for c in creds])
        conn.execute(
            "UPDATE preauth_tokens SET webauthn_challenge = ? WHERE token_hash = ?",
            (challenge, preauth["token_hash"]),
        )
    return JSONResponse(options)


@router.post("/auth/webauthn/verify")
def webauthn_login_verify(request: Request, payload: Dict[str, Any]) -> JSONResponse:
    """Verify WebAuthn biometric assertion and establish authenticated session."""
    settings = request.app.state.settings
    ip_hash = hash_ip(get_client_ip(request), settings.SESSION_SECRET)

    with db_session(settings) as conn:
        preauth = get_valid_preauth(conn, request.cookies.get(PREAUTH_COOKIE_NAME))
        if preauth is None or not preauth["webauthn_challenge"]:
            return JSONResponse({"detail": "WebAuthn pre-auth challenge missing or expired."}, status_code=401)

        cred_id = payload.get("id") or payload.get("rawId")
        cred_row = conn.execute(
            "SELECT * FROM webauthn_credentials WHERE credential_id = ?",
            (cred_id,),
        ).fetchone()
        if cred_row is None:
            log_audit(conn, "webauthn_unknown_cred", ip_hash, str(cred_id)[:64])
            return JSONResponse({"detail": "Unrecognized passkey credential."}, status_code=401)

        rp_id = request.url.hostname or settings.RP_ID
        origins = list(dict.fromkeys(settings.rp_origins_list + [f"{request.url.scheme}://{request.headers.get('host', '')}"]))
        try:
            new_count = verify_authentication_response(
                payload=payload,
                public_key_cbor=bytes(cred_row["public_key_cbor"]),
                stored_sign_count=int(cred_row["sign_count"]),
                expected_challenge=preauth["webauthn_challenge"],
                expected_origins=origins,
                expected_rp_id=rp_id,
            )
        except Exception as exc:
            log_audit(conn, "webauthn_login_failed", ip_hash, str(exc))
            return JSONResponse({"detail": f"Passkey verification failed: {exc}"}, status_code=401)

        conn.execute(
            "UPDATE webauthn_credentials SET sign_count = ?, last_used_at = datetime('now') WHERE id = ?",
            (new_count, cred_row["id"]),
        )
        consume_preauth(conn, preauth["token_hash"])
        raw_session, csrf = create_session(conn, settings, "webauthn")
        log_audit(conn, "vault_unlocked", ip_hash, f"method=webauthn cred_id={cred_row['id']}")

    return _issue_session_response(raw_session, csrf, settings.SECURE_COOKIES, "webauthn")


# --- Authenticated Vault Security Endpoints (/api/vault/auth/*) ---

@router.get("/api/vault/auth/status")
def vault_auth_status(request: Request) -> JSONResponse:
    """Return owner security config & enrolled WebAuthn credentials."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        owner = conn.execute(
            "SELECT owner_label, pin_updated_at, cloak_on_hide, idle_timeout_sec, watermark_text FROM owner_config WHERE id = 1"
        ).fetchone()
        creds = conn.execute(
            "SELECT id, credential_id, device_name, sign_count, created_at, last_used_at FROM webauthn_credentials ORDER BY id DESC"
        ).fetchall()
    return JSONResponse(
        {
            "session": {
                "auth_method": request.state.session["auth_method"],
                "csrf_token": request.state.session["csrf_token"],
            },
            "owner": dict(owner) if owner else {},
            "credentials": [dict(c) for c in creds],
            "vapid_public_key": settings.VAPID_PUBLIC_KEY,
        }
    )


@router.post("/api/vault/auth/webauthn/register/options")
def webauthn_register_options(request: Request) -> JSONResponse:
    """Generate WebAuthn enrollment options inside authenticated session."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        creds = conn.execute("SELECT credential_id FROM webauthn_credentials").fetchall()
        rp_id = request.url.hostname or settings.RP_ID
        options, challenge = build_registration_options(
            rp_id=rp_id,
            rp_name=settings.RP_NAME,
            existing_credential_ids=[c["credential_id"] for c in creds],
        )
        # Store challenge keyed to session id
        conn.execute(
            """
            INSERT INTO preauth_tokens (token_hash, challenge_id, webauthn_challenge, expires_at)
            VALUES (?, ?, ?, strftime('%s','now') + 120)
            ON CONFLICT(token_hash) DO UPDATE SET
                webauthn_challenge = excluded.webauthn_challenge,
                consumed = 0,
                expires_at = excluded.expires_at
            """,
            (f"reg:{request.state.session['id']}", "register", challenge),
        )
    return JSONResponse(options)


@router.post("/api/vault/auth/webauthn/register/verify")
def webauthn_register_verify(request: Request, payload: WebAuthnRegisterVerifyRequest) -> JSONResponse:
    """Verify and save a new WebAuthn passkey/fingerprint credential."""
    settings = request.app.state.settings
    ip_hash = hash_ip(get_client_ip(request), settings.SESSION_SECRET)
    with db_session(settings) as conn:
        reg_row = conn.execute(
            """
            SELECT webauthn_challenge FROM preauth_tokens
            WHERE token_hash = ? AND consumed = 0 AND expires_at >= strftime('%s','now')
            """,
            (f"reg:{request.state.session['id']}",),
        ).fetchone()
        if not reg_row or not reg_row["webauthn_challenge"]:
            return JSONResponse({"detail": "Registration challenge expired."}, status_code=400)

        rp_id = request.url.hostname or settings.RP_ID
        origins = list(dict.fromkeys(settings.rp_origins_list + [f"{request.url.scheme}://{request.headers.get('host', '')}"]))
        try:
            cred_id, pub_cbor, sign_count = verify_registration_response(
                payload=payload.credential,
                expected_challenge=reg_row["webauthn_challenge"],
                expected_origins=origins,
                expected_rp_id=rp_id,
            )
        except Exception as exc:
            return JSONResponse({"detail": f"Passkey enrollment failed: {exc}"}, status_code=400)

        conn.execute(
            "UPDATE preauth_tokens SET consumed = 1 WHERE token_hash = ?",
            (f"reg:{request.state.session['id']}",),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO webauthn_credentials (credential_id, public_key_cbor, sign_count, device_name)
            VALUES (?, ?, ?, ?)
            """,
            (cred_id, pub_cbor, sign_count, payload.device_name),
        )
        log_audit(conn, "webauthn_enrolled", ip_hash, payload.device_name)

    return JSONResponse({"status": "enrolled", "credential_id": cred_id})


@router.delete("/api/vault/auth/webauthn/{cred_db_id}")
def delete_webauthn_credential(request: Request, cred_db_id: int) -> JSONResponse:
    """Remove an enrolled passkey."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        conn.execute("DELETE FROM webauthn_credentials WHERE id = ?", (cred_db_id,))
    return JSONResponse({"status": "deleted"})


@router.post("/api/vault/auth/pin/update")
def update_owner_pin(request: Request, payload: PinUpdateRequest) -> JSONResponse:
    """Change owner PIN from authenticated vault."""
    settings = request.app.state.settings
    ip_hash = hash_ip(get_client_ip(request), settings.SESSION_SECRET)
    with db_session(settings) as conn:
        owner = conn.execute("SELECT pin_hash FROM owner_config WHERE id = 1").fetchone()
        if owner and owner["pin_hash"] and not verify_pin(payload.current_pin, owner["pin_hash"]):
            return JSONResponse({"detail": "Current PIN incorrect."}, status_code=400)
        conn.execute(
            "UPDATE owner_config SET pin_hash = ?, pin_updated_at = datetime('now'), updated_at = datetime('now') WHERE id = 1",
            (hash_pin(payload.new_pin),),
        )
        log_audit(conn, "pin_updated", ip_hash, "Updated via vault settings")
    return JSONResponse({"status": "updated"})


@router.patch("/api/vault/auth/preferences")
def update_security_preferences(request: Request, payload: SecurityPrefsRequest) -> JSONResponse:
    """Update auto-cloak and watermark preferences."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        if payload.cloak_on_hide is not None:
            conn.execute(
                "UPDATE owner_config SET cloak_on_hide = ?, updated_at = datetime('now') WHERE id = 1",
                (1 if payload.cloak_on_hide else 0,),
            )
        if payload.idle_timeout_sec is not None:
            conn.execute(
                "UPDATE owner_config SET idle_timeout_sec = ?, updated_at = datetime('now') WHERE id = 1",
                (payload.idle_timeout_sec,),
            )
        if payload.watermark_text is not None:
            conn.execute(
                "UPDATE owner_config SET watermark_text = ?, updated_at = datetime('now') WHERE id = 1",
                (payload.watermark_text.strip() or "AEGIS-PR",),
            )
    return JSONResponse({"status": "saved"})


@router.post("/api/vault/auth/cloak")
@router.post("/api/vault/auth/logout")
def panic_cloak(request: Request) -> JSONResponse:
    """Immediately revoke session cookie and cloak back to 502 decoy."""
    settings = request.app.state.settings
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    ip_hash = hash_ip(get_client_ip(request), settings.SESSION_SECRET)
    with db_session(settings) as conn:
        revoke_session(conn, raw_token)
        log_audit(conn, "vault_cloaked", ip_hash, "Manual or auto-cloak executed")
    resp = JSONResponse({"status": "cloaked"})
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(PREAUTH_COOKIE_NAME, path="/")
    return resp
