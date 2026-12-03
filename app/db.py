"""SQLite connection management, schema initialization, and curated health-tip seeding."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import Settings

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

DEFAULT_HEALTH_TIPS: list[tuple[str, str, str, str, str]] = [
    (
        "hydration-morning-anchor",
        "hydration",
        "Front-Load 500 mL Before Briefing Prep",
        "Drink two glasses of water before your first coffee or press briefing check. Mild overnight dehydration drops focus and reaction speed before midday.",
        "low_water",
    ),
    (
        "hydration-field-bottle",
        "hydration",
        "Keep a 500 mL Sip Cadence at Events",
        "During press conferences or media walkthroughs, aim for 250 mL every hour rather than chugging late at night.",
        "low_water",
    ),
    (
        "hydration-electrolyte-balance",
        "hydration",
        "Pair High-Caffeine Days With Extra Water",
        "Every cup of espresso during launch week deserves an equal glass of water to keep voice clarity and stamina steady.",
        "low_water",
    ),
    (
        "meal-never-skip-lunch",
        "meal_prep",
        "Never Trade Lunch for an Inbox Sprint",
        "A skipped midday meal causes a 3 PM cortisol and sugar crash right when crisis or media calls peak. Keep a 10-minute balanced plate non-negotiable.",
        "skipped_lunch",
    ),
    (
        "meal-protein-breakfast",
        "meal_prep",
        "Anchor Breakfast With 25g+ Protein",
        "Eggs, Greek yogurt, tofu scramble, or oats with nuts stabilize blood glucose for 4+ hours of press drafting.",
        "skipped_breakfast",
    ),
    (
        "meal-field-snack-kit",
        "meal_prep",
        "Pack an Emergency Field Snack Kit",
        "Carry roasted almonds, pumpkin seeds, or a low-sugar protein bar in your media bag so delayed schedules never force ultra-processed fast food.",
        "no_snacks",
    ),
    (
        "meal-plate-ratio",
        "meal_prep",
        "Use the 50/25/25 Field Plate Rule",
        "Aim for half greens/vegetables, one-quarter lean protein, and one-quarter complex carbs (quinoa, brown rice, sweet potato) for sustained mental clarity.",
        "always",
    ),
    (
        "eye-20-20-20",
        "eye_strain",
        "Apply the 20-20-20 Screen Reset",
        "Every 20 minutes of editing copy or cropping assets, look 20 feet away for 20 seconds to relax ciliary eye muscles and cut headaches.",
        "low_screen_breaks",
    ),
    (
        "eye-blink-cadence",
        "eye_strain",
        "Conscious Blinking During Live Coverage",
        "Staring at live feeds cuts blink rate in half. Do 5 slow, full blinks each time you switch tabs or publish a draft.",
        "low_screen_breaks",
    ),
    (
        "posture-neck-reset",
        "posture",
        "60-Second Scapular & Chin-Tuck Reset",
        "Between calls, pull shoulders back and down, gently tuck your chin for 5 breaths, and stand for at least 2 minutes.",
        "low_steps",
    ),
    (
        "posture-laptop-elevation",
        "posture",
        "Keep Camera & Screen at Eye Level",
        "Elevate your laptop on a stand or stack of books during long drafting blocks to avoid cervical neck strain.",
        "always",
    ),
    (
        "energy-post-meal-walk",
        "energy",
        "Take a 10-Minute Walk After Lunch",
        "A brisk 10-minute walk immediately after eating blunts post-meal drowsiness and adds ~1,000 effortless steps.",
        "low_steps",
    ),
    (
        "energy-box-breathing",
        "energy",
        "4-4-4-4 Box Breathing Before Live Statements",
        "Inhale 4s, hold 4s, exhale 4s, hold 4s for four rounds to down-regulate adrenaline before going on-record.",
        "high_stress",
    ),
    (
        "energy-caffeine-cutoff",
        "sleep",
        "Enforce an 8-Hour Pre-Sleep Caffeine Cutoff",
        "Cut caffeine at least 8 hours before target bedtime so deep-sleep architecture recovers cleanly after high-tempo campaign days.",
        "low_sleep",
    ),
    (
        "sleep-wind-down",
        "sleep",
        "Use a 20-Minute Screen-Free Wind-Down",
        "Dim overhead lights and switch off work notifications 20 minutes before bed; jot tomorrow's top 3 tasks in your vault before cloaking.",
        "low_sleep",
    ),
    (
        "sleep-recovery-nap",
        "sleep",
        "Cap Tactical Recovery Naps at 20 Minutes",
        "After early-morning press calls, a 15–20 minute power nap restores alertness without sleep inertia.",
        "low_sleep",
    ),
    (
        "meal-hydration-foods",
        "hydration",
        "Add Water-Rich Greens to Dinner",
        "Cucumber, spinach, tomatoes, and citrus boost cellular hydration alongside electrolytes after long outdoor events.",
        "always",
    ),
    (
        "energy-micro-mobility",
        "energy",
        "Two-Minute Mobility Every 90 Minutes",
        "Set a gentle cadence for thoracic twists and calf raises every 90 minutes to keep circulation sharp.",
        "low_steps",
    ),
]


def get_connection(db_path: Path) -> sqlite3.Connection:
    """Open a configured SQLite connection with WAL and Row factory."""
    conn = sqlite3.connect(str(db_path), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db(settings: Settings) -> None:
    """Initialize schema, default owner row, migrations, and curated health tips."""
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = get_connection(settings.db_path)
    try:
        conn.executescript(schema_sql)
        _ensure_column(conn, "owner_config", "require_dual_factor", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "owner_config", "wipe_offline_on_cloak", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "decoy_challenges", "actor_ip_hash", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "decoy_challenges", "ua_hash", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "decoy_challenges", "failed_rounds", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "preauth_tokens", "actor_ip_hash", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "preauth_tokens", "ua_hash", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "calendar_events", "recurrence_rule", "TEXT NOT NULL DEFAULT 'none'")
        conn.execute(
            """
            INSERT OR IGNORE INTO owner_config (id, idle_timeout_sec, cloak_on_hide)
            VALUES (1, ?, ?)
            """,
            (settings.IDLE_TIMEOUT_SECONDS, 1 if settings.CLOAK_ON_TAB_HIDE else 0),
        )
        for slug, category, title, body, trigger_rule in DEFAULT_HEALTH_TIPS:
            conn.execute(
                """
                INSERT OR IGNORE INTO health_tips (slug, category, title, body, trigger_rule)
                VALUES (?, ?, ?, ?, ?)
                """,
                (slug, category, title, body, trigger_rule),
            )
        conn.commit()
    finally:
        conn.close()


@contextmanager
def db_session(settings: Settings) -> Iterator[sqlite3.Connection]:
    """Context manager yielding an auto-closing SQLite connection."""
    conn = get_connection(settings.db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
