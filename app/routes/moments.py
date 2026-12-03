"""Live Field Moment Capture & Idempotent Offline Queue Sync routes."""

from __future__ import annotations

import base64
import json
import secrets
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.db import db_session
from app.services.media_engine import apply_image_recipe, validate_and_strip_image

router = APIRouter()


class MomentCreateRequest(BaseModel):
    client_uuid: str = Field(..., min_length=6, max_length=100)
    title: str = Field(default="Field Moment", max_length=160)
    note: str = Field(default="", max_length=4000)
    tags: List[str] = Field(default_factory=list)
    apply_watermark: bool = False
    captured_at: str = Field(default="")
    image_data_url: Optional[str] = None


def _decode_data_url(data_url: str) -> bytes:
    if "," not in data_url:
        raise ValueError("Invalid image data URL")
    _, b64_part = data_url.split(",", 1)
    return base64.b64decode(b64_part)


def _serialize_moment(row) -> dict:
    item = dict(row)
    item["tags"] = json.loads(item.pop("tags_json", "[]"))
    item["media_url"] = f"/api/vault/media/{item['media_id']}/file" if item.get("media_id") else None
    return item


@router.get("/api/vault/moments")
def list_moments(request: Request) -> JSONResponse:
    """List synced field moments."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        rows = conn.execute(
            "SELECT * FROM field_moments ORDER BY captured_at DESC, id DESC"
        ).fetchall()
    return JSONResponse({"items": [_serialize_moment(r) for r in rows]})


@router.post("/api/vault/moments")
def create_or_sync_moment(request: Request, payload: MomentCreateRequest) -> JSONResponse:
    """Save live or offline-queued camera moment idempotently by client_uuid."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        existing = conn.execute(
            "SELECT * FROM field_moments WHERE client_uuid = ?",
            (payload.client_uuid,),
        ).fetchone()
        if existing is not None:
            return JSONResponse({"item": _serialize_moment(existing), "deduplicated": True})

        media_id: Optional[int] = None
        if payload.image_data_url:
            try:
                raw = _decode_data_url(payload.image_data_url)
                token = secrets.token_hex(12)
                orig_path = settings.moments_dir / f"{token}_orig.png"
                edited_path = settings.moments_dir / f"{token}_edit.png"
                validate_and_strip_image(raw, orig_path)
                owner = conn.execute("SELECT watermark_text FROM owner_config WHERE id = 1").fetchone()
                wm_text = owner["watermark_text"] if owner else "AEGIS-PR // FIELD"
                recipe = {"watermark_enabled": payload.apply_watermark, "watermark_text": wm_text}
                w, h, size = apply_image_recipe(orig_path, edited_path, recipe)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid moment image: {exc}")

            cur_m = conn.execute(
                """
                INSERT INTO media_assets (
                    title, original_filename, original_path, edited_path,
                    mime_type, width, height, size_bytes, caption, recipe_json, source_type
                )
                VALUES (?, ?, ?, ?, 'image/png', ?, ?, ?, ?, ?, 'field_camera')
                """,
                (
                    payload.title[:160],
                    f"moment_{token}.png",
                    str(orig_path),
                    str(edited_path),
                    w,
                    h,
                    size,
                    payload.note[:500],
                    json.dumps(recipe),
                ),
            )
            media_id = cur_m.lastrowid

        captured_at = payload.captured_at or conn.execute("SELECT datetime('now')").fetchone()[0]
        tags = [t.strip() for t in payload.tags if t.strip()][:15]
        cur = conn.execute(
            """
            INSERT INTO field_moments (client_uuid, title, note, tags_json, media_id, watermarked, captured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.client_uuid,
                payload.title[:160],
                payload.note,
                json.dumps(tags),
                media_id,
                1 if payload.apply_watermark else 0,
                captured_at,
            ),
        )
        row = conn.execute("SELECT * FROM field_moments WHERE id = ?", (cur.lastrowid,)).fetchone()
    return JSONResponse({"item": _serialize_moment(row), "deduplicated": False}, status_code=201)


@router.delete("/api/vault/moments/{moment_id}")
def delete_moment(request: Request, moment_id: int) -> JSONResponse:
    """Delete a field moment record."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        cur = conn.execute("DELETE FROM field_moments WHERE id = ?", (moment_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Moment not found")
    return JSONResponse({"status": "deleted"})
