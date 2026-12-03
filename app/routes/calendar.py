"""Calendar Tracker, Event-to-Asset Linking, Web Push Subscriptions & SSE Notifications."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.db import db_session
from app.services.scheduler import process_due_jobs_once

router = APIRouter()


class CalendarEventCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    category: str = Field(default="press_conference")
    starts_at: str = Field(..., min_length=10, max_length=64)
    ends_at: Optional[str] = None
    location: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=4000)
    checklist: List[Dict[str, Any]] = Field(default_factory=list)
    reminder_minutes: int = Field(default=15, ge=-1, le=10080)
    linked_content_id: Optional[int] = None
    linked_media_id: Optional[int] = None
    linked_document_id: Optional[int] = None


class CalendarEventUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    category: Optional[str] = None
    starts_at: Optional[str] = None
    ends_at: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None
    checklist: Optional[List[Dict[str, Any]]] = None
    reminder_minutes: Optional[int] = Field(default=None, ge=-1, le=10080)
    linked_content_id: Optional[int] = None
    linked_media_id: Optional[int] = None
    linked_document_id: Optional[int] = None


class PushSubscriptionPayload(BaseModel):
    endpoint: str = Field(..., min_length=10)
    keys: Dict[str, str]


def _serialize_event(row) -> dict:
    ev = dict(row)
    ev["checklist"] = json.loads(ev.pop("checklist_json", "[]"))
    return ev


@router.get("/api/vault/calendar/events")
def list_events(
    request: Request,
    start: Optional[str] = Query(default=None),
    end: Optional[str] = Query(default=None),
) -> JSONResponse:
    """List calendar events optionally filtered by ISO start/end range."""
    settings = request.app.state.settings
    clauses = ["1=1"]
    params: list = []
    if start:
        clauses.append("starts_at >= ?")
        params.append(start)
    if end:
        clauses.append("starts_at <= ?")
        params.append(end)
    with db_session(settings) as conn:
        rows = conn.execute(
            f"SELECT * FROM calendar_events WHERE {' AND '.join(clauses)} ORDER BY starts_at ASC",
            params,
        ).fetchall()
    return JSONResponse({"items": [_serialize_event(r) for r in rows]})


@router.post("/api/vault/calendar/events")
def create_event(request: Request, payload: CalendarEventCreate) -> JSONResponse:
    """Create a calendar event linked to PR contents, media, documents, or health routines."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        cur = conn.execute(
            """
            INSERT INTO calendar_events (
                title, category, starts_at, ends_at, location, description,
                checklist_json, reminder_minutes, linked_content_id, linked_media_id, linked_document_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.title.strip(),
                payload.category,
                payload.starts_at,
                payload.ends_at,
                payload.location,
                payload.description,
                json.dumps(payload.checklist),
                payload.reminder_minutes,
                payload.linked_content_id,
                payload.linked_media_id,
                payload.linked_document_id,
            ),
        )
        row = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (cur.lastrowid,)).fetchone()
    return JSONResponse({"item": _serialize_event(row)}, status_code=201)


@router.put("/api/vault/calendar/events/{event_id}")
def update_event(request: Request, event_id: int, payload: CalendarEventUpdate) -> JSONResponse:
    """Update calendar event or checklist state."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        existing = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="Event not found")
        reset_reminder = (
            payload.starts_at is not None and payload.starts_at != existing["starts_at"]
        ) or (
            payload.reminder_minutes is not None and payload.reminder_minutes != existing["reminder_minutes"]
        )
        conn.execute(
            """
            UPDATE calendar_events
            SET title = ?, category = ?, starts_at = ?, ends_at = ?, location = ?, description = ?,
                checklist_json = ?, reminder_minutes = ?,
                reminder_sent = CASE WHEN ? THEN 0 ELSE reminder_sent END,
                linked_content_id = ?, linked_media_id = ?, linked_document_id = ?,
                updated_at = datetime('now')
            WHERE id = ?
            """,
            (
                payload.title if payload.title is not None else existing["title"],
                payload.category if payload.category is not None else existing["category"],
                payload.starts_at if payload.starts_at is not None else existing["starts_at"],
                payload.ends_at if payload.ends_at is not None else existing["ends_at"],
                payload.location if payload.location is not None else existing["location"],
                payload.description if payload.description is not None else existing["description"],
                json.dumps(payload.checklist) if payload.checklist is not None else existing["checklist_json"],
                payload.reminder_minutes if payload.reminder_minutes is not None else existing["reminder_minutes"],
                1 if reset_reminder else 0,
                payload.linked_content_id if payload.linked_content_id is not None else existing["linked_content_id"],
                payload.linked_media_id if payload.linked_media_id is not None else existing["linked_media_id"],
                payload.linked_document_id if payload.linked_document_id is not None else existing["linked_document_id"],
                event_id,
            ),
        )
        row = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
    return JSONResponse({"item": _serialize_event(row)})


@router.delete("/api/vault/calendar/events/{event_id}")
def delete_event(request: Request, event_id: int) -> JSONResponse:
    """Delete calendar event."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        cur = conn.execute("DELETE FROM calendar_events WHERE id = ?", (event_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Event not found")
    return JSONResponse({"status": "deleted"})


@router.post("/api/vault/notifications/subscribe")
def subscribe_push(request: Request, payload: PushSubscriptionPayload) -> JSONResponse:
    """Save browser Web Push subscription keys."""
    p256dh = payload.keys.get("p256dh", "")
    auth = payload.keys.get("auth", "")
    if not p256dh or not auth:
        raise HTTPException(status_code=400, detail="Missing Web Push encryption keys")
    settings = request.app.state.settings
    ua = request.headers.get("user-agent", "")[:250]
    with db_session(settings) as conn:
        conn.execute(
            """
            INSERT INTO push_subscriptions (endpoint, p256dh, auth, user_agent)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET p256dh = excluded.p256dh, auth = excluded.auth
            """,
            (payload.endpoint, p256dh, auth, ua),
        )
    return JSONResponse({"status": "subscribed"})


@router.get("/api/vault/notifications")
def list_notifications(request: Request) -> JSONResponse:
    """Return recent in-app reminder alerts."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        rows = conn.execute(
            "SELECT * FROM in_app_notifications ORDER BY id DESC LIMIT 30"
        ).fetchall()
    return JSONResponse({"items": [dict(r) for r in rows]})


@router.post("/api/vault/notifications/check")
async def trigger_reminder_check(request: Request) -> JSONResponse:
    """Manually run one due-reminder check cycle."""
    sent = await process_due_jobs_once(request.app.state.settings)
    return JSONResponse({"dispatched": sent})


@router.post("/api/vault/notifications/{notif_id}/read")
def mark_notification_read(request: Request, notif_id: int) -> JSONResponse:
    """Mark in-app notification read."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        conn.execute("UPDATE in_app_notifications SET is_read = 1 WHERE id = ?", (notif_id,))
    return JSONResponse({"status": "read"})


@router.get("/api/vault/notifications/stream")
async def stream_notifications(request: Request) -> StreamingResponse:
    """Server-Sent Events stream for real-time in-app toast & chime alerts."""
    settings = request.app.state.settings

    async def event_gen():
        last_seen_id = 0
        with db_session(settings) as conn:
            row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM in_app_notifications").fetchone()
            last_seen_id = int(row[0])
        ticks = 0
        while True:
            if await request.is_disconnected():
                break
            if ticks % 10 == 0:
                with db_session(settings) as conn:
                    rows = conn.execute(
                        "SELECT * FROM in_app_notifications WHERE id > ? AND is_read = 0 ORDER BY id ASC",
                        (last_seen_id,),
                    ).fetchall()
                for r in rows:
                    last_seen_id = int(r["id"])
                    yield f"data: {json.dumps(dict(r))}\n\n"
                yield ": keepalive\n\n"
            ticks += 1
            await asyncio.sleep(0.5)

    return StreamingResponse(event_gen(), media_type="text/event-stream")
