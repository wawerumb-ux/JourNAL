"""Tests for REQ-009: Dual Health Hub (Personal Habits/Meals/Tips + System Diagnostics & Backup)."""

from __future__ import annotations

import io
import sqlite3
import zipfile
from datetime import date

from tests.conftest import perform_stealth_unlock


def test_personal_health_meals_habits_streaks_and_contextual_tips(client):
    _, csrf = perform_stealth_unlock(client)
    h = {"X-CSRF-Token": csrf}
    today = date.today().isoformat()

    # Log a meal & verify weekly/daily query
    meal = client.post(
        "/api/vault/health/meals",
        headers=h,
        json={
            "client_uuid": "meal-uuid-1",
            "meal_date": today,
            "slot": "breakfast",
            "title": "Oats + berries + walnuts",
            "status": "logged",
            "balance_tags": ["Complex Carbs", "Protein"],
        },
    )
    assert meal.status_code == 201
    meals = client.get(f"/api/vault/health/meals?date={today}").json()["items"]
    assert len(meals) == 1

    # Low water / skipped lunch should surface contextual tips
    tips = client.get(f"/api/vault/health/tips?date={today}").json()
    assert len(tips["contextual"]) >= 4
    rules = {t["trigger_rule"] for t in tips["contextual"]}
    assert "low_water" in rules or "skipped_lunch" in rules

    # Increment hydration & log habits
    upd = client.put(
        f"/api/vault/health/habits/{today}",
        headers=h,
        json={"water_delta_ml": 2200, "sleep_hours": 7.5, "steps": 6200, "screen_breaks": 4},
    )
    assert upd.status_code == 200
    assert upd.json()["habit"]["water_ml"] == 2200
    assert upd.json()["streaks"]["hydration_streak"] >= 1
    assert upd.json()["streaks"]["sleep_streak"] >= 1

    # Bookmark & create custom tip
    tip_id = tips["library"][0]["id"]
    bm = client.post(f"/api/vault/health/tips/{tip_id}/bookmark", headers=h)
    assert bm.json()["is_bookmarked"] is True

    custom = client.post(
        "/api/vault/health/tips",
        headers=h,
        json={"category": "energy", "title": "Press Room Stretch", "body": "Roll shoulders between interviews."},
    )
    assert custom.status_code == 201

    # Schedule hydration/meal reminders into Calendar
    rem = client.post("/api/vault/health/habits/schedule-reminders", headers=h, json={"target_date": today})
    assert rem.status_code == 201
    assert len(rem.json()["created_event_ids"]) == 4


def test_system_diagnostics_and_zip_vault_backup(client):
    _, csrf = perform_stealth_unlock(client)

    diag = client.get("/api/vault/health/system")
    assert diag.status_code == 200
    data = diag.json()
    assert data["sqlite"]["integrity_check"] == "ok"
    assert data["security"]["pin_configured"] is True
    assert data["security"]["vapid_ready"] is True
    assert data["runtime"]["process_rss_mb"] > 0

    backup = client.get("/api/vault/health/backup")
    assert backup.status_code == 200
    assert backup.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(backup.content)) as zf:
        names = zf.namelist()
        assert "db/aegis_vault.sqlite" in names
        # Verify backed up SQLite DB integrity
        tmp_db = client.app_settings.backups_dir / "verify_bkp.sqlite"
        tmp_db.write_bytes(zf.read("db/aegis_vault.sqlite"))
        conn = sqlite3.connect(str(tmp_db))
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        conn.close()
