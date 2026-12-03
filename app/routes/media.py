"""Authenticated Vault Media CRUD & Pillow Customization routes."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app.db import db_session
from app.services.media_engine import apply_image_recipe, validate_and_strip_image

router = APIRouter()


class MediaTransformRequest(BaseModel):
    aspect_ratio: Optional[str] = Field(default="free")
    crop: Optional[Dict[str, Any]] = None
    brightness: float = Field(default=1.0, ge=0.2, le=2.0)
    contrast: float = Field(default=1.0, ge=0.2, le=2.0)
    watermark_enabled: bool = False
    watermark_text: Optional[str] = Field(default=None, max_length=60)


class MediaMetaUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=160)
    alt_text: Optional[str] = Field(default=None, max_length=300)
    caption: Optional[str] = Field(default=None, max_length=2000)


def _serialize_media(row) -> dict:
    item = dict(row)
    item["recipe"] = json.loads(item.pop("recipe_json", "{}"))
    item.pop("original_path", None)
    item.pop("edited_path", None)
    item["url"] = f"/api/vault/media/{item['id']}/file"
    return item


@router.get("/api/vault/media")
def list_media(request: Request) -> JSONResponse:
    """List vault visual assets."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        rows = conn.execute("SELECT * FROM media_assets ORDER BY updated_at DESC, id DESC").fetchall()
    return JSONResponse({"items": [_serialize_media(r) for r in rows]})


@router.post("/api/vault/media")
async def upload_media(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    alt_text: str = Form(default=""),
    caption: str = Form(default=""),
    source_type: str = Form(default="upload"),
) -> JSONResponse:
    """Upload, validate magic bytes, strip EXIF, and store media inside private vault."""
    settings = request.app.state.settings
    raw = await file.read()
    token = secrets.token_hex(12)
    orig_name = Path(file.filename or "asset.png").name
    ext = Path(orig_name).suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        ext = ".png"

    orig_path = settings.media_dir / f"{token}_orig{ext}"
    edited_path = settings.media_dir / f"{token}_edit.png"
    try:
        w, h, mime, _ = validate_and_strip_image(raw, orig_path)
        size = apply_image_recipe(orig_path, edited_path, {})[2]
    except ValueError as exc:
        if orig_path.exists():
            orig_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc))

    clean_title = (title or Path(orig_name).stem or "Visual Asset")[:160]
    with db_session(settings) as conn:
        cur = conn.execute(
            """
            INSERT INTO media_assets (
                title, original_filename, original_path, edited_path,
                mime_type, width, height, size_bytes, alt_text, caption, source_type
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_title,
                orig_name,
                str(orig_path),
                str(edited_path),
                "image/png",
                w,
                h,
                size,
                alt_text[:300],
                caption[:2000],
                source_type[:40],
            ),
        )
        row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (cur.lastrowid,)).fetchone()
    return JSONResponse({"item": _serialize_media(row)}, status_code=201)


@router.post("/api/vault/media/{media_id}/transform")
def transform_media(request: Request, media_id: int, payload: MediaTransformRequest) -> JSONResponse:
    """Apply crop, aspect ratio, brightness/contrast, and watermark via Pillow."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (media_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Media asset not found")
        owner = conn.execute("SELECT watermark_text FROM owner_config WHERE id = 1").fetchone()
        wm_text = payload.watermark_text or (owner["watermark_text"] if owner else "AEGIS-PR")
        recipe = payload.model_dump()
        recipe["watermark_text"] = wm_text

        orig_path = Path(row["original_path"])
        edited_path = Path(row["edited_path"])
        w, h, size = apply_image_recipe(orig_path, edited_path, recipe)

        conn.execute(
            """
            UPDATE media_assets
            SET width = ?, height = ?, size_bytes = ?, recipe_json = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (w, h, size, json.dumps(recipe), media_id),
        )
        updated = conn.execute("SELECT * FROM media_assets WHERE id = ?", (media_id,)).fetchone()
    return JSONResponse({"item": _serialize_media(updated)})


@router.patch("/api/vault/media/{media_id}")
def update_media_metadata(request: Request, media_id: int, payload: MediaMetaUpdate) -> JSONResponse:
    """Update title, alt-text, or caption for a visual asset."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (media_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Media asset not found")
        conn.execute(
            """
            UPDATE media_assets
            SET title = ?, alt_text = ?, caption = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (
                payload.title if payload.title is not None else row["title"],
                payload.alt_text if payload.alt_text is not None else row["alt_text"],
                payload.caption if payload.caption is not None else row["caption"],
                media_id,
            ),
        )
        updated = conn.execute("SELECT * FROM media_assets WHERE id = ?", (media_id,)).fetchone()
    return JSONResponse({"item": _serialize_media(updated)})


@router.get("/api/vault/media/{media_id}/file")
def stream_media_file(
    request: Request,
    media_id: int,
    variant: str = Query(default="edited"),
) -> FileResponse:
    """Serve private vault media exclusively to authenticated sessions."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (media_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Media not found")
    target = Path(row["original_path"] if variant == "original" else row["edited_path"])
    if not target.exists():
        raise HTTPException(status_code=404, detail="File missing from vault")
    return FileResponse(path=str(target), media_type="image/png" if target.suffix == ".png" else row["mime_type"])


@router.delete("/api/vault/media/{media_id}")
def delete_media(request: Request, media_id: int) -> JSONResponse:
    """Delete media asset row and associated vault files."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (media_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Media not found")
        conn.execute("DELETE FROM media_assets WHERE id = ?", (media_id,))
    Path(row["original_path"]).unlink(missing_ok=True)
    Path(row["edited_path"]).unlink(missing_ok=True)
    return JSONResponse({"status": "deleted"})
