"""Meta Graph API OAuth, encrypted token management, and post staging/publishing routes."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from app.db import db_session
from app.services.meta_graph import (
    build_oauth_dialog_url,
    exchange_oauth_code_and_store,
    is_meta_configured,
    publish_meta_post,
    sync_meta_engagement,
    verify_oauth_state,
)
from app.services.security import apply_security_headers, encrypt_secret

router = APIRouter()


class ManualMetaConnection(BaseModel):
    platform: Literal["facebook", "instagram"] = "facebook"
    account_id: str = Field(..., min_length=2, max_length=120)
    account_name: str = Field(..., min_length=1, max_length=160)
    access_token: str = Field(..., min_length=8)
    expires_in_days: int = Field(default=60, ge=1, le=365)


class OAuthExchangePayload(BaseModel):
    code: str = Field(..., min_length=4)
    state: str = Field(..., min_length=8)


class MetaPostCreate(BaseModel):
    platform: Literal["facebook", "instagram"] = "facebook"
    connection_id: Optional[int] = None
    caption: str = Field(..., min_length=1, max_length=5000)
    media_id: Optional[int] = None
    content_id: Optional[int] = None
    scheduled_at: Optional[str] = None
    status: Literal["staged", "scheduled"] = "staged"


@router.get("/api/vault/meta/status")
def meta_status(request: Request) -> JSONResponse:
    """Return Meta Graph configuration state and non-secret connection summaries."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        rows = conn.execute(
            "SELECT id, platform, account_id, account_name, token_expires_at, created_at FROM meta_connections ORDER BY id DESC"
        ).fetchall()
    return JSONResponse(
        {
            "configured": is_meta_configured(settings),
            "mode": "live" if is_meta_configured(settings) else "staging",
            "redirect_uri": settings.META_REDIRECT_URI,
            "connections": [dict(r) for r in rows],
        }
    )


@router.get("/api/vault/meta/oauth/start")
def meta_oauth_start(request: Request) -> JSONResponse:
    """Return Meta OAuth URL when credentials exist, or graceful staging info."""
    settings = request.app.state.settings
    if not is_meta_configured(settings):
        raise HTTPException(
            status_code=400,
            detail="META_APP_ID / META_APP_SECRET not configured in .env — Staging Mode active.",
        )
    return JSONResponse({"auth_url": build_oauth_dialog_url(settings)})


@router.get("/oauth/meta/callback")
def meta_oauth_callback_relay(
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
) -> HTMLResponse:
    """Relay OAuth query params into URL hash so SameSite=Strict session handles exchange."""
    if not code or not state:
        resp = HTMLResponse("<script>window.location.replace('/');</script>")
        apply_security_headers(resp.headers)
        return resp
    safe_code = json.dumps(code)
    safe_state = json.dumps(state)
    html = f"""<!DOCTYPE html><html><head><meta name="robots" content="noindex, nofollow"/></head>
    <body><script>
      window.location.replace("/#meta_code=" + encodeURIComponent({safe_code}) + "&meta_state=" + encodeURIComponent({safe_state}));
    </script></body></html>"""
    resp = HTMLResponse(html)
    apply_security_headers(resp.headers)
    return resp


@router.post("/api/vault/meta/oauth/exchange")
async def meta_oauth_exchange(request: Request, payload: OAuthExchangePayload) -> JSONResponse:
    """Exchange OAuth code from authenticated session."""
    settings = request.app.state.settings
    if not verify_oauth_state(payload.state, settings.SESSION_SECRET):
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    try:
        saved = await exchange_oauth_code_and_store(settings, payload.code)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Meta OAuth exchange failed: {exc}")
    return JSONResponse({"connected": saved})


@router.post("/api/vault/meta/connections/manual")
def add_manual_meta_connection(request: Request, payload: ManualMetaConnection) -> JSONResponse:
    """Store an encrypted Meta Page/IG token directly (e.g. Meta Graph Explorer / System User)."""
    settings = request.app.state.settings
    ct, nonce = encrypt_secret(payload.access_token.strip(), settings.META_ENCRYPTION_KEY)
    expires_iso = (datetime.now(timezone.utc) + timedelta(days=payload.expires_in_days)).isoformat()
    with db_session(settings) as conn:
        conn.execute(
            """
            INSERT INTO meta_connections (platform, account_id, account_name, encrypted_token, token_nonce, token_expires_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(platform, account_id) DO UPDATE SET
                account_name = excluded.account_name,
                encrypted_token = excluded.encrypted_token,
                token_nonce = excluded.token_nonce,
                token_expires_at = excluded.token_expires_at,
                updated_at = datetime('now')
            """,
            (payload.platform, payload.account_id.strip(), payload.account_name.strip(), ct, nonce, expires_iso),
        )
    return JSONResponse({"status": "connected"}, status_code=201)


@router.delete("/api/vault/meta/connections/{conn_id}")
def delete_meta_connection(request: Request, conn_id: int) -> JSONResponse:
    """Disconnect a stored Meta account."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        conn.execute("DELETE FROM meta_connections WHERE id = ?", (conn_id,))
    return JSONResponse({"status": "deleted"})


@router.get("/api/vault/meta/posts")
def list_meta_posts(request: Request) -> JSONResponse:
    """List staged, scheduled, and published Meta social posts."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        rows = conn.execute("SELECT * FROM meta_posts ORDER BY id DESC").fetchall()
    items = []
    for r in rows:
        item = dict(r)
        item["engagement"] = json.loads(item.pop("engagement_json", "{}"))
        items.append(item)
    return JSONResponse({"items": items})


@router.post("/api/vault/meta/posts")
def create_meta_post(request: Request, payload: MetaPostCreate) -> JSONResponse:
    """Stage or schedule a social post linked to vault media/content."""
    settings = request.app.state.settings
    status = "scheduled" if (payload.scheduled_at and payload.status == "scheduled") else "staged"
    with db_session(settings) as conn:
        cur = conn.execute(
            """
            INSERT INTO meta_posts (platform, connection_id, caption, media_id, content_id, scheduled_at, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.platform,
                payload.connection_id,
                payload.caption,
                payload.media_id,
                payload.content_id,
                payload.scheduled_at,
                status,
            ),
        )
        row = conn.execute("SELECT * FROM meta_posts WHERE id = ?", (cur.lastrowid,)).fetchone()
    item = dict(row)
    item["engagement"] = json.loads(item.pop("engagement_json", "{}"))
    return JSONResponse({"item": item}, status_code=201)


@router.post("/api/vault/meta/posts/{post_id}/publish")
async def publish_post_now(request: Request, post_id: int) -> JSONResponse:
    """Publish staged post immediately via Meta Graph API (or keep staged if unconfigured)."""
    result = await publish_meta_post(request.app.state.settings, post_id)
    return JSONResponse(result)


@router.post("/api/vault/meta/posts/{post_id}/sync")
async def sync_post_metrics(request: Request, post_id: int) -> JSONResponse:
    """Sync post engagement metrics."""
    try:
        out = await sync_meta_engagement(request.app.state.settings, post_id)
        return JSONResponse(out)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.delete("/api/vault/meta/posts/{post_id}")
def delete_meta_post(request: Request, post_id: int) -> JSONResponse:
    """Delete staged or scheduled post."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        conn.execute("DELETE FROM meta_posts WHERE id = ?", (post_id,))
    return JSONResponse({"status": "deleted"})
