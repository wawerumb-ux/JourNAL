"""Dual Health Hub routes: Personal Habits/Meals/Tips + System & Vault Diagnostics."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import List, Literal, Optional

import psutil
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from app.db import db_session
from app.services.health_tips import compute_habit_streaks, get_contextual_tips

router = APIRouter()

SERVER_START_TS = time.time()


class MealCreate(BaseModel):
    client_uuid: Optional[str] = Field(default=None, max_length=100)
    meal_date: str = Field(..., min_length=10, max_length=10)
    slot: Literal["breakfast", "lunch", "dinner", "snack"]
    title: str = Field(..., min_length=1, max_length=200)
    status: Literal["planned", "logged"] = "logged"
    balance_tags: List[str] = Field(default_factory=list)
    portion_note: str = Field(default="", max_length=500)
    media_id: Optional[int] = None


class MealUpdate(BaseModel):
    slot: Optional[Literal["breakfast", "lunch", "dinner", "snack"]] = None
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    status: Optional[Literal["planned", "logged"]] = None
    balance_tags: Optional[List[str]] = None
    portion_note: Optional[str] = None
    media_id: Optional[int] = None


class HabitUpsert(BaseModel):
    water_ml: Optional[int] = Field(default=None, ge=0, le=10000)
    water_delta_ml: Optional[int] = Field(default=None, ge=-5000, le=5000)
    water_goal_ml: Optional[int] = Field(default=None, ge=500, le=8000)
    sleep_hours: Optional[float] = Field(default=None, ge=0, le=24)
    steps: Optional[int] = Field(default=None, ge=0, le=100000)
    screen_breaks: Optional[int] = Field(default=None, ge=0, le=100)
    energy_level: Optional[int] = Field(default=None, ge=1, le=5)
    stress_level: Optional[int] = Field(default=None, ge=1, le=5)
    notes: Optional[str] = Field(default=None, max_length=1000)


class CustomTipCreate(BaseModel):
    category: str = Field(default="energy", max_length=40)
    title: str = Field(..., min_length=2, max_length=160)
    body: str = Field(..., min_length=4, max_length=1000)


class HealthReminderPlanRequest(BaseModel):
    target_date: Optional[str] = None
    include_hydration: bool = True
    include_meals: bool = True


def _serialize_meal(row) -> dict:
    item = dict(row)
    item["balance_tags"] = json.loads(item.pop("balance_tags_json", "[]"))
    item["media_url"] = f"/api/vault/media/{item['media_id']}/file" if item.get("media_id") else None
    return item


# --- Tab A: Personal Health Habits, Meals & Tips ---

@router.get("/api/vault/health/meals")
def list_meals(
    request: Request,
    date_str: Optional[str] = Query(default=None, alias="date"),
    start: Optional[str] = Query(default=None),
    end: Optional[str] = Query(default=None),
) -> JSONResponse:
    """List meals by day or weekly planner range."""
    settings = request.app.state.settings
    clauses = ["1=1"]
    params: list = []
    if date_str:
        clauses.append("meal_date = ?")
        params.append(date_str)
    if start:
        clauses.append("meal_date >= ?")
        params.append(start)
    if end:
        clauses.append("meal_date <= ?")
        params.append(end)

    with db_session(settings) as conn:
        rows = conn.execute(
            f"SELECT * FROM health_meals WHERE {' AND '.join(clauses)} ORDER BY meal_date ASC, CASE slot WHEN 'breakfast' THEN 1 WHEN 'lunch' THEN 2 WHEN 'dinner' THEN 3 ELSE 4 END, id DESC",
            params,
        ).fetchall()
    return JSONResponse({"items": [_serialize_meal(r) for r in rows]})


@router.post("/api/vault/health/meals")
def create_meal(request: Request, payload: MealCreate) -> JSONResponse:
    """Create or idempotently sync a meal/snack entry."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        if payload.client_uuid:
            existing = conn.execute(
                "SELECT * FROM health_meals WHERE client_uuid = ?",
                (payload.client_uuid,),
            ).fetchone()
            if existing is not None:
                return JSONResponse({"item": _serialize_meal(existing), "deduplicated": True})

        tags = [t.strip() for t in payload.balance_tags if t.strip()][:12]
        cur = conn.execute(
            """
            INSERT INTO health_meals (client_uuid, meal_date, slot, title, status, balance_tags_json, portion_note, media_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.client_uuid,
                payload.meal_date,
                payload.slot,
                payload.title.strip(),
                payload.status,
                json.dumps(tags),
                payload.portion_note.strip(),
                payload.media_id,
            ),
        )
        row = conn.execute("SELECT * FROM health_meals WHERE id = ?", (cur.lastrowid,)).fetchone()
    return JSONResponse({"item": _serialize_meal(row)}, status_code=201)


@router.put("/api/vault/health/meals/{meal_id}")
def update_meal(request: Request, meal_id: int, payload: MealUpdate) -> JSONResponse:
    """Update meal status (planned -> logged), tags, or details."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        existing = conn.execute("SELECT * FROM health_meals WHERE id = ?", (meal_id,)).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="Meal entry not found")
        conn.execute(
            """
            UPDATE health_meals
            SET slot = ?, title = ?, status = ?, balance_tags_json = ?, portion_note = ?, media_id = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (
                payload.slot or existing["slot"],
                payload.title.strip() if payload.title is not None else existing["title"],
                payload.status or existing["status"],
                json.dumps(payload.balance_tags) if payload.balance_tags is not None else existing["balance_tags_json"],
                payload.portion_note if payload.portion_note is not None else existing["portion_note"],
                payload.media_id if payload.media_id is not None else existing["media_id"],
                meal_id,
            ),
        )
        row = conn.execute("SELECT * FROM health_meals WHERE id = ?", (meal_id,)).fetchone()
    return JSONResponse({"item": _serialize_meal(row)})


@router.delete("/api/vault/health/meals/{meal_id}")
def delete_meal(request: Request, meal_id: int) -> JSONResponse:
    """Delete a meal log or planned entry."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        cur = conn.execute("DELETE FROM health_meals WHERE id = ?", (meal_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Meal not found")
    return JSONResponse({"status": "deleted"})


@router.get("/api/vault/health/habits")
def get_habits_summary(request: Request, days: int = Query(default=14, ge=1, le=90)) -> JSONResponse:
    """Return today's habit entry, multi-day history, averages, and streaks."""
    today = date.today()
    start_date = (today - timedelta(days=days - 1)).isoformat()
    settings = request.app.state.settings
    with db_session(settings) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO health_habits (habit_date) VALUES (?)",
            (today.isoformat(),),
        )
        today_row = conn.execute(
            "SELECT * FROM health_habits WHERE habit_date = ?",
            (today.isoformat(),),
        ).fetchone()
        history = conn.execute(
            "SELECT * FROM health_habits WHERE habit_date >= ? ORDER BY habit_date ASC",
            (start_date,),
        ).fetchall()
        streaks = compute_habit_streaks(conn, today)

    hist_list = [dict(r) for r in history]
    avg_water = round(sum(r["water_ml"] for r in hist_list) / len(hist_list), 0) if hist_list else 0
    avg_sleep = round(sum(float(r["sleep_hours"]) for r in hist_list) / len(hist_list), 1) if hist_list else 0.0
    avg_steps = round(sum(r["steps"] for r in hist_list) / len(hist_list), 0) if hist_list else 0
    return JSONResponse(
        {
            "today": dict(today_row),
            "history": hist_list,
            "streaks": streaks,
            "averages": {
                "water_ml": avg_water,
                "sleep_hours": avg_sleep,
                "steps": avg_steps,
            },
        }
    )


@router.put("/api/vault/health/habits/{habit_date}")
def upsert_habit(request: Request, habit_date: str, payload: HabitUpsert) -> JSONResponse:
    """Log or increment daily hydration, sleep, steps, screen breaks, and stress/energy."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        conn.execute("INSERT OR IGNORE INTO health_habits (habit_date) VALUES (?)", (habit_date,))
        cur = conn.execute("SELECT * FROM health_habits WHERE habit_date = ?", (habit_date,)).fetchone()
        water = int(cur["water_ml"])
        if payload.water_ml is not None:
            water = payload.water_ml
        elif payload.water_delta_ml is not None:
            water = max(0, min(10000, water + payload.water_delta_ml))

        conn.execute(
            """
            UPDATE health_habits
            SET water_ml = ?,
                water_goal_ml = ?,
                sleep_hours = ?,
                steps = ?,
                screen_breaks = ?,
                energy_level = ?,
                stress_level = ?,
                notes = ?,
                updated_at = datetime('now')
            WHERE habit_date = ?
            """,
            (
                water,
                payload.water_goal_ml if payload.water_goal_ml is not None else cur["water_goal_ml"],
                payload.sleep_hours if payload.sleep_hours is not None else cur["sleep_hours"],
                payload.steps if payload.steps is not None else cur["steps"],
                payload.screen_breaks if payload.screen_breaks is not None else cur["screen_breaks"],
                payload.energy_level if payload.energy_level is not None else cur["energy_level"],
                payload.stress_level if payload.stress_level is not None else cur["stress_level"],
                payload.notes if payload.notes is not None else cur["notes"],
                habit_date,
            ),
        )
        updated = conn.execute("SELECT * FROM health_habits WHERE habit_date = ?", (habit_date,)).fetchone()
        streaks = compute_habit_streaks(conn, date.today())
    return JSONResponse({"habit": dict(updated), "streaks": streaks})


@router.post("/api/vault/health/habits/schedule-reminders")
def schedule_health_reminders(request: Request, payload: HealthReminderPlanRequest) -> JSONResponse:
    """Schedule hydration & balanced meal check-in reminders inside the Calendar Reminder Engine."""
    day_str = payload.target_date or date.today().isoformat()
    created_ids: List[int] = []
    plan = []
    if payload.include_hydration:
        plan.extend([
            (f"{day_str}T10:30:00Z", "Hydration Check — 500 mL", "Quick water & 20-20-20 eye break"),
            (f"{day_str}T15:30:00Z", "Afternoon Hydration & Posture Reset", "Drink 500 mL and stand for 2 minutes"),
        ])
    if payload.include_meals:
        plan.extend([
            (f"{day_str}T12:30:00Z", "Balanced Lunch Break", "Step away from inbox for protein + greens"),
            (f"{day_str}T18:30:00Z", "Evening Meal & Wind-Down Check", "Log dinner and hydration target"),
        ])

    settings = request.app.state.settings
    with db_session(settings) as conn:
        for starts_at, title, desc in plan:
            cur = conn.execute(
                """
                INSERT INTO calendar_events (title, category, starts_at, description, reminder_minutes)
                VALUES (?, 'health_routine', ?, ?, 5)
                """,
                (title, starts_at, desc),
            )
            created_ids.append(cur.lastrowid)
    return JSONResponse({"created_event_ids": created_ids}, status_code=201)


@router.get("/api/vault/health/tips")
def list_health_tips(
    request: Request,
    date_str: Optional[str] = Query(default=None, alias="date"),
    category: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
) -> JSONResponse:
    """Return contextual personalized tips plus searchable health tip library."""
    target_date = date_str or date.today().isoformat()
    settings = request.app.state.settings
    clauses = ["1=1"]
    params: list = []
    if category:
        clauses.append("category = ?")
        params.append(category)
    if q:
        clauses.append("(title LIKE ? OR body LIKE ?)")
        like = f"%{q.strip()}%"
        params.extend([like, like])

    with db_session(settings) as conn:
        contextual = get_contextual_tips(conn, target_date)
        library = conn.execute(
            f"SELECT * FROM health_tips WHERE {' AND '.join(clauses)} ORDER BY is_bookmarked DESC, is_custom DESC, id ASC",
            params,
        ).fetchall()
    return JSONResponse(
        {
            "contextual": contextual,
            "library": [dict(r) for r in library],
        }
    )


@router.post("/api/vault/health/tips")
def create_custom_tip(request: Request, payload: CustomTipCreate) -> JSONResponse:
    """Add a custom personal health tip to the local SQLite library."""
    slug = f"custom-{int(time.time() * 1000)}"
    settings = request.app.state.settings
    with db_session(settings) as conn:
        cur = conn.execute(
            """
            INSERT INTO health_tips (slug, category, title, body, trigger_rule, is_bookmarked, is_custom)
            VALUES (?, ?, ?, ?, 'always', 1, 1)
            """,
            (slug, payload.category, payload.title.strip(), payload.body.strip()),
        )
        row = conn.execute("SELECT * FROM health_tips WHERE id = ?", (cur.lastrowid,)).fetchone()
    return JSONResponse({"tip": dict(row)}, status_code=201)


@router.post("/api/vault/health/tips/{tip_id}/bookmark")
def toggle_tip_bookmark(request: Request, tip_id: int) -> JSONResponse:
    """Toggle bookmark state on a health tip."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute("SELECT is_bookmarked FROM health_tips WHERE id = ?", (tip_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Tip not found")
        new_val = 0 if row["is_bookmarked"] else 1
        conn.execute("UPDATE health_tips SET is_bookmarked = ? WHERE id = ?", (new_val, tip_id))
    return JSONResponse({"is_bookmarked": bool(new_val)})


# --- Tab B: System & Vault Diagnostics ---

def _dir_size_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                pass
    return total


@router.get("/api/vault/health/system")
def system_diagnostics(request: Request) -> JSONResponse:
    """Return zero-cost Node/Python runtime, SQLite integrity, vault storage, and security audit metrics."""
    settings = request.app.state.settings
    proc = psutil.Process(os.getpid())
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(settings.storage_path))

    with db_session(settings) as conn:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        owner = conn.execute("SELECT pin_hash, pin_updated_at FROM owner_config WHERE id = 1").fetchone()
        webauthn_count = conn.execute("SELECT COUNT(*) FROM webauthn_credentials").fetchone()[0]
        push_sub_count = conn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0]
        counts = {
            "contents": conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0],
            "media_assets": conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0],
            "documents": conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
            "field_moments": conn.execute("SELECT COUNT(*) FROM field_moments").fetchone()[0],
            "calendar_events": conn.execute("SELECT COUNT(*) FROM calendar_events").fetchone()[0],
            "health_meals": conn.execute("SELECT COUNT(*) FROM health_meals").fetchone()[0],
            "health_habits": conn.execute("SELECT COUNT(*) FROM health_habits").fetchone()[0],
            "meta_posts": conn.execute("SELECT COUNT(*) FROM meta_posts").fetchone()[0],
        }
        meta_conns = [
            dict(r)
            for r in conn.execute(
                "SELECT id, platform, account_name, token_expires_at FROM meta_connections"
            ).fetchall()
        ]
        audit_logs = [
            dict(r)
            for r in conn.execute(
                "SELECT id, event_type, actor_ip_hash, detail, created_at FROM security_audit_log ORDER BY id DESC LIMIT 20"
            ).fetchall()
        ]

    for mc in meta_conns:
        exp_raw = mc.get("token_expires_at")
        if exp_raw:
            try:
                exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
                mc["expires_in_days"] = max(0, (exp_dt - datetime.now(timezone.utc)).days)
            except ValueError:
                mc["expires_in_days"] = None
        else:
            mc["expires_in_days"] = None

    return JSONResponse(
        {
            "runtime": {
                "uptime_seconds": int(time.time() - SERVER_START_TS),
                "cpu_percent": psutil.cpu_percent(interval=0.05),
                "process_rss_mb": round(proc.memory_info().rss / (1024 * 1024), 2),
                "system_memory_percent": vm.percent,
                "system_memory_available_mb": round(vm.available / (1024 * 1024), 1),
            },
            "sqlite": {
                "integrity_check": integrity,
                "journal_mode": journal_mode,
                "db_size_bytes": settings.db_path.stat().st_size if settings.db_path.exists() else 0,
            },
            "storage": {
                "vault_bytes": _dir_size_bytes(settings.storage_path),
                "disk_free_gb": round(disk.free / (1024 ** 3), 2),
                "counts": counts,
            },
            "security": {
                "pin_configured": bool(owner and owner["pin_hash"]),
                "pin_updated_at": owner["pin_updated_at"] if owner else None,
                "webauthn_credentials": webauthn_count,
                "vapid_ready": bool(settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY),
                "push_subscriptions": push_sub_count,
                "meta_connections": meta_conns,
                "recent_audit_logs": audit_logs,
            },
        }
    )


@router.get("/api/vault/health/backup")
def export_vault_backup(request: Request) -> FileResponse:
    """Create a consistent SQLite backup + vault files ZIP snapshot and stream download."""
    settings = request.app.state.settings
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    tmp_dir = Path(tempfile.mkdtemp(prefix="aegis_bkp_"))
    db_snap = tmp_dir / "aegis_vault.sqlite"
    zip_path = tmp_dir / f"aegis-vault-backup-{stamp}.zip"

    src_conn = sqlite3.connect(str(settings.db_path))
    dst_conn = sqlite3.connect(str(db_snap))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(db_snap, arcname="db/aegis_vault.sqlite")
        for sub_name, folder in (
            ("media", settings.media_dir),
            ("docs", settings.docs_dir),
            ("moments", settings.moments_dir),
        ):
            if folder.exists():
                for file_path in folder.rglob("*"):
                    if file_path.is_file():
                        zf.write(file_path, arcname=f"{sub_name}/{file_path.relative_to(folder)}")

    def _cleanup():
        db_snap.unlink(missing_ok=True)
        zip_path.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass

    return FileResponse(
        path=str(zip_path),
        media_type="application/zip",
        filename=f"aegis-vault-backup-{stamp}.zip",
        background=BackgroundTask(_cleanup),
    )
