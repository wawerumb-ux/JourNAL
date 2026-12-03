"""Tests for REQ-004..REQ-007: Contents, Media, Docs, Moments, Calendar, Web Push & Meta."""

from __future__ import annotations

import asyncio
import base64
import io
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from docx import Document as DocxDocument
from PIL import Image

from app.config import b64u_encode
from app.services.scheduler import process_due_jobs_once
from app.services.security import decrypt_secret, encrypt_secret
from app.services.webpush import build_vapid_jwt, encrypt_webpush_payload
from tests.conftest import perform_stealth_unlock


def _make_png_bytes(w=120, h=80, color=(20, 120, 220)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_docx_bytes(text: str) -> bytes:
    doc = DocxDocument()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_contents_xss_sanitization_and_version_restore(client):
    _, csrf = perform_stealth_unlock(client)
    h = {"X-CSRF-Token": csrf}

    created = client.post(
        "/api/vault/contents",
        headers=h,
        json={
            "title": "Launch Statement",
            "category": "press_release",
            "status": "Draft",
            "tags": ["keynote", "launch"],
            "body_markdown": "# Headline\n<script>alert('xss')</script>\nInitial draft text.",
        },
    )
    assert created.status_code == 201
    item = created.json()["item"]
    assert "<script>" not in item["body_html"]

    updated = client.put(
        f"/api/vault/contents/{item['id']}",
        headers=h,
        json={"status": "Approved", "body_markdown": "Revised press copy v2."},
    )
    assert updated.json()["item"]["version"] == 2

    versions = client.get(f"/api/vault/contents/{item['id']}/versions").json()["versions"]
    assert len(versions) == 2
    v1_id = [v["id"] for v in versions if v["version"] == 1][0]

    restored = client.post(f"/api/vault/contents/{item['id']}/restore/{v1_id}", headers=h)
    assert restored.json()["item"]["version"] == 3
    assert "Initial draft text." in restored.json()["item"]["body_markdown"]


def test_media_magic_byte_validation_pillow_transform_and_docs(client):
    _, csrf = perform_stealth_unlock(client)
    h = {"X-CSRF-Token": csrf}

    # Spoofed executable disguised as PNG must be rejected
    bad_up = client.post(
        "/api/vault/media",
        headers=h,
        files={"file": ("evil.png", b"MZ\x90\x00not-an-image", "image/png")},
    )
    assert bad_up.status_code == 400

    # Valid PNG upload + 1:1 crop + watermark transform
    up = client.post(
        "/api/vault/media",
        headers=h,
        files={"file": ("stage.png", _make_png_bytes(160, 80), "image/png")},
        data={"title": "Stage Banner", "alt_text": "Main stage"},
    )
    assert up.status_code == 201
    mid = up.json()["item"]["id"]

    tr = client.post(
        f"/api/vault/media/{mid}/transform",
        headers=h,
        json={"aspect_ratio": "1:1", "brightness": 1.2, "contrast": 1.1, "watermark_enabled": True},
    )
    assert tr.status_code == 200
    assert tr.json()["item"]["width"] == tr.json()["item"]["height"] == 80

    stream = client.get(f"/api/vault/media/{mid}/file")
    assert stream.status_code == 200
    assert stream.headers["content-type"] == "image/png"

    # DOCX upload + text extraction
    docx_res = client.post(
        "/api/vault/documents",
        headers=h,
        files={"file": ("briefing.docx", _make_docx_bytes("Confidential PR Media Briefing 2026"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"title": "Q4 Briefing", "category": "briefing"},
    )
    assert docx_res.status_code == 201
    assert "Confidential PR Media Briefing" in docx_res.json()["item"]["preview_text"]


def test_field_moments_idempotency_calendar_webpush_and_meta_staging(client):
    _, csrf = perform_stealth_unlock(client)
    h = {"X-CSRF-Token": csrf}

    # Field moment with base64 camera snapshot & idempotency
    png_b64 = base64.b64encode(_make_png_bytes(90, 90)).decode("ascii")
    payload = {
        "client_uuid": "offline-uuid-12345",
        "title": "Venue Check",
        "note": "Stage lighting verified",
        "tags": ["venue"],
        "apply_watermark": True,
        "captured_at": "2026-11-24T12:00:00Z",
        "image_data_url": f"data:image/png;base64,{png_b64}",
    }
    m1 = client.post("/api/vault/moments", headers=h, json=payload)
    assert m1.status_code == 201
    assert m1.json()["deduplicated"] is False
    m2 = client.post("/api/vault/moments", headers=h, json=payload)
    assert m2.status_code == 200
    assert m2.json()["deduplicated"] is True

    # Calendar event due right now triggers reminder notification
    past_iso = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    ev = client.post(
        "/api/vault/calendar/events",
        headers=h,
        json={"title": "Embargo Lift", "category": "embargo", "starts_at": past_iso, "reminder_minutes": 10},
    )
    assert ev.status_code == 201

    dispatched = asyncio.run(process_due_jobs_once(client.app_settings))
    assert dispatched >= 1
    notifs = client.get("/api/vault/notifications").json()["items"]
    assert any("Embargo Lift" in n["title"] for n in notifs)

    # RFC 8291 Web Push payload encryption & VAPID JWT check
    ua_priv = ec.generate_private_key(ec.SECP256R1())
    ua_pub_b64 = b64u_encode(ua_priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
    ua_auth_b64 = b64u_encode(b"0123456789abcdef")
    encrypted = encrypt_webpush_payload(b'{"title":"Test"}', ua_pub_b64, ua_auth_b64)
    assert len(encrypted) > 86
    jwt_tok = build_vapid_jwt("https://push.example.com/sub/123", "mailto:test@localhost", client.app_settings.VAPID_PRIVATE_KEY)
    assert len(jwt_tok.split(".")) == 3

    # Meta staging mode & AES-256-GCM token encryption
    status = client.get("/api/vault/meta/status").json()
    assert status["mode"] == "staging"
    ct, nonce = encrypt_secret("EAAG_test_secret_token", client.app_settings.META_ENCRYPTION_KEY)
    assert decrypt_secret(ct, nonce, client.app_settings.META_ENCRYPTION_KEY) == "EAAG_test_secret_token"
    post = client.post("/api/vault/meta/posts", headers=h, json={"caption": "Staged press update", "platform": "facebook"})
    assert post.status_code == 201
    pub = client.post(f"/api/vault/meta/posts/{post.json()['item']['id']}/publish", headers=h)
    assert pub.json()["status"] == "staged"
