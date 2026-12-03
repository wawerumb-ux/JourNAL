"""Background asyncio reminder & scheduled-post dispatcher ($0 self-hosted)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from app.config import Settings
from app.db import db_session
from app.services.meta_graph import dispatch_scheduled_meta_posts
from app.services.webpush import send_webpush_notification


def _parse_iso_utc(raw: str) -> Optional[datetime]:
    """Parse ISO-8601 datetime string into timezone-aware UTC datetime."""
    if not raw:
        return None
    clean = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


async def process_due_jobs_once(settings: Settings) -> int:
    """Evaluate due calendar reminders and scheduled Meta posts once; returns notifications sent."""
    now = datetime.now(timezone.utc)
    sent_count = 0

    with db_session(settings) as conn:
        events = conn.execute(
            """
            SELECT * FROM calendar_events
            WHERE reminder_sent = 0 AND reminder_minutes >= 0
            """
        ).fetchall()
        subs = [dict(r) for r in conn.execute("SELECT * FROM push_subscriptions").fetchall()]

        due_events = []
        for ev in events:
            starts = _parse_iso_utc(ev["starts_at"])
            if starts is None:
                continue
            trigger_at = starts - timedelta(minutes=int(ev["reminder_minutes"]))
            if now >= trigger_at:
                due_events.append(dict(ev))
                conn.execute(
                    "UPDATE calendar_events SET reminder_sent = 1 WHERE id = ?",
                    (ev["id"],),
                )
                conn.execute(
                    """
                    INSERT INTO in_app_notifications (title, body, kind, event_id)
                    VALUES (?, ?, 'reminder', ?)
                    """,
                    (
                        f"Upcoming: {ev['title']}",
                        f"{ev['category'].replace('_', ' ').title()} at {ev['starts_at']}"
                        + (f" ({ev['location']})" if ev["location"] else ""),
                        ev["id"],
                    ),
                )
                sent_count += 1

    # Dispatch external Web Push & optional ntfy.sh outside DB lock
    for ev in due_events:
        title = f"AEGIS Reminder: {ev['title']}"
        body = f"{ev['starts_at']} — {ev['location'] or ev['category']}"
        for sub in subs:
            try:
                status = await send_webpush_notification(settings, sub, title, body)
                if status in (404, 410):
                    with db_session(settings) as conn:
                        conn.execute("DELETE FROM push_subscriptions WHERE id = ?", (sub["id"],))
            except Exception:
                pass

        if settings.NTFY_TOPIC_URL:
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    await client.post(
                        settings.NTFY_TOPIC_URL,
                        content=body.encode("utf-8"),
                        headers={"Title": title},
                    )
            except Exception:
                pass

    await dispatch_scheduled_meta_posts(settings)
    return sent_count


async def scheduler_loop(settings: Settings, stop_event: asyncio.Event) -> None:
    """Periodic 30s background worker stopped cleanly on server shutdown."""
    while not stop_event.is_set():
        try:
            await process_due_jobs_once(settings)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=30.0)
        except asyncio.TimeoutError:
            continue
