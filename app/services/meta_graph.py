"""Zero-cost Meta Graph API integration with AES-256-GCM encrypted token storage."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import httpx

from app.config import Settings
from app.db import db_session
from app.services.security import decrypt_secret, encrypt_secret

GRAPH_BASE = "https://graph.facebook.com/v21.0"


def is_meta_configured(settings: Settings) -> bool:
    """Return True when Meta App ID and Secret are configured in .env."""
    return bool(settings.META_APP_ID.strip() and settings.META_APP_SECRET.strip())


def sign_oauth_state(secret: str) -> str:
    """Create HMAC-signed OAuth state token valid for 10 minutes."""
    nonce = secrets.token_urlsafe(12)
    ts = str(int(time.time()))
    msg = f"{nonce}.{ts}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:24]
    return f"{nonce}.{ts}.{sig}"


def verify_oauth_state(state: str, secret: str) -> bool:
    """Verify OAuth state HMAC and 10-minute expiry."""
    parts = state.split(".")
    if len(parts) != 3:
        return False
    nonce, ts_str, sig = parts
    try:
        ts = int(ts_str)
    except ValueError:
        return False
    if abs(int(time.time()) - ts) > 600:
        return False
    expected = hmac.new(secret.encode("utf-8"), f"{nonce}.{ts_str}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return hmac.compare_digest(sig, expected)


def build_oauth_dialog_url(settings: Settings) -> str:
    """Build Meta OAuth 2.0 authorization URL."""
    state = sign_oauth_state(settings.SESSION_SECRET)
    params = urlencode(
        {
            "client_id": settings.META_APP_ID,
            "redirect_uri": settings.META_REDIRECT_URI,
            "state": state,
            "scope": "pages_show_list,pages_manage_posts,pages_read_engagement,instagram_basic,instagram_content_publish",
            "response_type": "code",
        }
    )
    return f"https://www.facebook.com/v21.0/dialog/oauth?{params}"


async def exchange_oauth_code_and_store(settings: Settings, code: str) -> List[Dict[str, Any]]:
    """Exchange OAuth code for long-lived Page & IG tokens encrypted at rest."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        tok_res = await client.get(
            f"{GRAPH_BASE}/oauth/access_token",
            params={
                "client_id": settings.META_APP_ID,
                "client_secret": settings.META_APP_SECRET,
                "redirect_uri": settings.META_REDIRECT_URI,
                "code": code,
            },
        )
        tok_res.raise_for_status()
        short_token = tok_res.json()["access_token"]

        ll_res = await client.get(
            f"{GRAPH_BASE}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": settings.META_APP_ID,
                "client_secret": settings.META_APP_SECRET,
                "fb_exchange_token": short_token,
            },
        )
        ll_data = ll_res.json() if ll_res.status_code == 200 else {"access_token": short_token, "expires_in": 5184000}
        user_token = ll_data["access_token"]
        expires_in = int(ll_data.get("expires_in", 5184000))
        expires_iso = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()

        acct_res = await client.get(
            f"{GRAPH_BASE}/me/accounts",
            params={
                "fields": "id,name,access_token,instagram_business_account{id,username}",
                "access_token": user_token,
            },
        )
        acct_res.raise_for_status()
        pages = acct_res.json().get("data", [])

    saved: List[Dict[str, Any]] = []
    with db_session(settings) as conn:
        for page in pages:
            page_token = page.get("access_token") or user_token
            ct, nonce = encrypt_secret(page_token, settings.META_ENCRYPTION_KEY)
            conn.execute(
                """
                INSERT INTO meta_connections (platform, account_id, account_name, encrypted_token, token_nonce, token_expires_at, updated_at)
                VALUES ('facebook', ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(platform, account_id) DO UPDATE SET
                    account_name = excluded.account_name,
                    encrypted_token = excluded.encrypted_token,
                    token_nonce = excluded.token_nonce,
                    token_expires_at = excluded.token_expires_at,
                    updated_at = datetime('now')
                """,
                (page["id"], page.get("name", "Facebook Page"), ct, nonce, expires_iso),
            )
            saved.append({"platform": "facebook", "account_id": page["id"], "account_name": page.get("name")})

            ig = page.get("instagram_business_account")
            if ig and ig.get("id"):
                ig_ct, ig_nonce = encrypt_secret(page_token, settings.META_ENCRYPTION_KEY)
                ig_name = f"@{ig.get('username', ig['id'])}"
                conn.execute(
                    """
                    INSERT INTO meta_connections (platform, account_id, account_name, encrypted_token, token_nonce, token_expires_at, updated_at)
                    VALUES ('instagram', ?, ?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(platform, account_id) DO UPDATE SET
                        account_name = excluded.account_name,
                        encrypted_token = excluded.encrypted_token,
                        token_nonce = excluded.token_nonce,
                        token_expires_at = excluded.token_expires_at,
                        updated_at = datetime('now')
                    """,
                    (ig["id"], ig_name, ig_ct, ig_nonce, expires_iso),
                )
                saved.append({"platform": "instagram", "account_id": ig["id"], "account_name": ig_name})
    return saved


async def publish_meta_post(settings: Settings, post_id: int) -> Dict[str, Any]:
    """Publish a staged/scheduled post to Meta Graph API or report clear staging state."""
    with db_session(settings) as conn:
        post = conn.execute("SELECT * FROM meta_posts WHERE id = ?", (post_id,)).fetchone()
        if post is None:
            raise ValueError("Post not found")
        conn_row = None
        if post["connection_id"]:
            conn_row = conn.execute("SELECT * FROM meta_connections WHERE id = ?", (post["connection_id"],)).fetchone()
        media_row = None
        if post["media_id"]:
            media_row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (post["media_id"],)).fetchone()

    if conn_row is None:
        with db_session(settings) as conn:
            conn.execute(
                "UPDATE meta_posts SET status = 'staged', last_error = 'No Meta account connected — kept in staging queue.', updated_at = datetime('now') WHERE id = ?",
                (post_id,),
            )
        return {"status": "staged", "detail": "No Meta account connected; post safely staged."}

    access_token = decrypt_secret(conn_row["encrypted_token"], conn_row["token_nonce"], settings.META_ENCRYPTION_KEY)

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            if conn_row["platform"] == "facebook":
                if media_row:
                    with open(media_row["edited_path"], "rb") as f:
                        res = await client.post(
                            f"{GRAPH_BASE}/{conn_row['account_id']}/photos",
                            data={"caption": post["caption"], "access_token": access_token},
                            files={"source": ("asset.png", f, "image/png")},
                        )
                else:
                    res = await client.post(
                        f"{GRAPH_BASE}/{conn_row['account_id']}/feed",
                        data={"message": post["caption"], "access_token": access_token},
                    )
                res.raise_for_status()
                remote_id = res.json().get("post_id") or res.json().get("id")
            else:
                # Instagram Graph API requires a publicly reachable image URL; if local-only, mark staged cleanly
                raise RuntimeError(
                    "Instagram Graph API requires a public HTTPS image_url; publish via public deployment URL or export asset."
                )
    except Exception as exc:
        with db_session(settings) as conn:
            conn.execute(
                "UPDATE meta_posts SET status = 'error', last_error = ?, updated_at = datetime('now') WHERE id = ?",
                (str(exc)[:400], post_id),
            )
        return {"status": "error", "detail": str(exc)}

    with db_session(settings) as conn:
        conn.execute(
            "UPDATE meta_posts SET status = 'published', remote_post_id = ?, last_error = '', updated_at = datetime('now') WHERE id = ?",
            (remote_id, post_id),
        )
    return {"status": "published", "remote_post_id": remote_id}


async def sync_meta_engagement(settings: Settings, post_id: int) -> Dict[str, Any]:
    """Fetch post likes/comments from Meta Graph API if published."""
    with db_session(settings) as conn:
        post = conn.execute("SELECT * FROM meta_posts WHERE id = ?", (post_id,)).fetchone()
        if not post or not post["remote_post_id"] or not post["connection_id"]:
            return {"engagement": json.loads(post["engagement_json"]) if post else {}}
        conn_row = conn.execute("SELECT * FROM meta_connections WHERE id = ?", (post["connection_id"],)).fetchone()
        if not conn_row:
            return {"engagement": {}}
        token = decrypt_secret(conn_row["encrypted_token"], conn_row["token_nonce"], settings.META_ENCRYPTION_KEY)
        remote_id = post["remote_post_id"]

    async with httpx.AsyncClient(timeout=12.0) as client:
        res = await client.get(
            f"{GRAPH_BASE}/{remote_id}",
            params={
                "fields": "likes.summary(true),comments.summary(true),shares",
                "access_token": token,
            },
        )
        res.raise_for_status()
        data = res.json()
    engagement = {
        "likes": data.get("likes", {}).get("summary", {}).get("total_count", 0),
        "comments": data.get("comments", {}).get("summary", {}).get("total_count", 0),
        "shares": data.get("shares", {}).get("count", 0),
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }
    with db_session(settings) as conn:
        conn.execute(
            "UPDATE meta_posts SET engagement_json = ?, updated_at = datetime('now') WHERE id = ?",
            (json.dumps(engagement), post_id),
        )
    return {"engagement": engagement}


async def dispatch_scheduled_meta_posts(settings: Settings) -> int:
    """Publish any due scheduled Meta posts."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with db_session(settings) as conn:
        due = conn.execute(
            """
            SELECT id FROM meta_posts
            WHERE status = 'scheduled' AND scheduled_at IS NOT NULL AND scheduled_at <= ?
            """,
            (now_iso,),
        ).fetchall()
    count = 0
    for row in due:
        await publish_meta_post(settings, row["id"])
        count += 1
    return count
