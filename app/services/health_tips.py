"""Contextual Personal Health Tips recommendation & streak calculation engine."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any, Dict, List


def compute_habit_streaks(conn: sqlite3.Connection, ref_date: date) -> Dict[str, int]:
    """Compute consecutive-day streaks for hydration goal, sleep >=7h, and screen breaks."""
    rows = conn.execute(
        "SELECT * FROM health_habits WHERE habit_date <= ? ORDER BY habit_date DESC LIMIT 60",
        (ref_date.isoformat(),),
    ).fetchall()
    by_date = {r["habit_date"]: dict(r) for r in rows}

    def streak(predicate) -> int:
        count = 0
        cursor = ref_date
        for _ in range(60):
            rec = by_date.get(cursor.isoformat())
            if rec is None or not predicate(rec):
                break
            count += 1
            cursor -= timedelta(days=1)
        return count

    return {
        "hydration_streak": streak(lambda r: r["water_ml"] >= max(1000, int(r["water_goal_ml"] * 0.8))),
        "sleep_streak": streak(lambda r: float(r["sleep_hours"]) >= 7.0),
        "movement_streak": streak(lambda r: int(r["steps"]) >= 5000),
        "logging_streak": streak(lambda _r: True),
    }


def evaluate_contextual_triggers(conn: sqlite3.Connection, target_date: str) -> List[str]:
    """Inspect today's logged habits and meals to determine active wellness triggers."""
    triggers: List[str] = ["always"]
    habit = conn.execute("SELECT * FROM health_habits WHERE habit_date = ?", (target_date,)).fetchone()
    meals = conn.execute("SELECT slot, status FROM health_meals WHERE meal_date = ?", (target_date,)).fetchall()
    logged_slots = {m["slot"] for m in meals if m["status"] == "logged"}

    if habit is None:
        triggers.extend(["low_water", "low_screen_breaks", "low_steps"])
    else:
        if int(habit["water_ml"]) < int(habit["water_goal_ml"] * 0.6):
            triggers.append("low_water")
        if 0 < float(habit["sleep_hours"]) < 6.5:
            triggers.append("low_sleep")
        if int(habit["steps"]) < 4000:
            triggers.append("low_steps")
        if int(habit["screen_breaks"]) < 3:
            triggers.append("low_screen_breaks")
        if int(habit["stress_level"]) >= 4:
            triggers.append("high_stress")

    if "breakfast" not in logged_slots:
        triggers.append("skipped_breakfast")
    if "lunch" not in logged_slots:
        triggers.append("skipped_lunch")
    if "snack" not in logged_slots:
        triggers.append("no_snacks")

    return list(dict.fromkeys(triggers))


def get_contextual_tips(conn: sqlite3.Connection, target_date: str) -> List[Dict[str, Any]]:
    """Return prioritized actionable tips matched to today's triggers."""
    active_triggers = set(evaluate_contextual_triggers(conn, target_date))
    all_tips = [dict(r) for r in conn.execute("SELECT * FROM health_tips ORDER BY is_bookmarked DESC, id ASC").fetchall()]
    prioritized = [t for t in all_tips if t["trigger_rule"] in active_triggers and t["trigger_rule"] != "always"]
    if len(prioritized) < 4:
        for t in all_tips:
            if t not in prioritized:
                prioritized.append(t)
            if len(prioritized) >= 4:
                break
    return prioritized[:6]
