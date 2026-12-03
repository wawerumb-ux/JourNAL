"""Tests for REQ-001/REQ-002: 502 Stealth Decoy Isolation & Opposite-Match + Retake Gate."""

from __future__ import annotations

import json
import re

from app.db import db_session

LEAK_MARKERS = [
    "aegis",
    "press release",
    "meta_app",
    "health_meals",
    "dual health",
    "/api/vault",
    "/vault-assets",
    "panic cloak",
]


def _extract_challenge_and_targets(client, html: str):
    cid = re.search(r'let challengeId = "([^"]+)"', html).group(1)
    with db_session(client.app_settings) as conn:
        row = conn.execute("SELECT target_slots_json FROM decoy_challenges WHERE id = ?", (cid,)).fetchone()
        targets = sorted(json.loads(row["target_slots_json"]))
    opposite = sorted(set(range(36)) - set(targets))
    return cid, targets, opposite


def test_unauthenticated_probes_return_502_with_zero_leaks(client):
    probe_paths = [
        "/",
        "/api/vault/contents",
        "/api/vault/health/system",
        "/api/vault/health/meals",
        "/api/vault/calendar/events",
        "/vault-assets/shell.html",
        "/vault-assets/app.js",
        "/docs",
        "/openapi.json",
        "/admin",
    ]
    for path in probe_paths:
        res = client.get(path)
        assert res.status_code == 502, f"Expected 502 on {path}, got {res.status_code}"
        assert res.headers.get("x-robots-tag") == "noindex, nofollow"
        assert '<meta name="robots" content="noindex, nofollow"' in res.text
        lower = res.text.lower()
        for marker in LEAK_MARKERS:
            assert marker not in lower, f"Leaked '{marker}' on unauthenticated {path}"


def test_matching_selection_and_outsider_retake_loop_indefinitely(client):
    res = client.get("/")
    cid, targets, _ = _extract_challenge_and_targets(client, res.text)

    # Selecting the ACTUAL matching tiles must fail & stay in decoy loop
    r1 = client.post("/decoy/verify", json={"challenge_id": cid, "selected": targets, "action": "verify"})
    assert r1.status_code == 200
    assert r1.json()["status"] == "wrong"
    assert "aegis_preauth" not in client.cookies

    # Outsider clicking Retake after normal match resets to a fresh decoy grid
    r2 = client.post("/decoy/verify", json={"challenge_id": cid, "selected": [], "action": "retake"})
    assert r2.status_code == 200
    assert r2.json()["status"] == "reset"
    assert r2.json()["challenge_id"] != cid
    assert "aegis_preauth" not in client.cookies


def test_opposite_match_retry_keeps_cover_and_retake_unlocks_single_use(client):
    res = client.get("/")
    cid, _, opposite = _extract_challenge_and_targets(client, res.text)

    # Opposite selection still shows error banner
    v1 = client.post("/decoy/verify", json={"challenge_id": cid, "selected": opposite, "action": "verify"})
    assert v1.json()["status"] == "wrong"

    # Clicking Retry discards clearance and resets decoy grid (safe cover)
    retry = client.post("/decoy/verify", json={"challenge_id": cid, "selected": [], "action": "retry"})
    assert retry.json()["status"] == "reset"
    new_cid = retry.json()["challenge_id"]
    assert new_cid != cid

    # Extract opposite slots for new challenge and perform full Retake escape
    with db_session(client.app_settings) as conn:
        row = conn.execute("SELECT target_slots_json FROM decoy_challenges WHERE id = ?", (new_cid,)).fetchone()
        new_opp = sorted(set(range(36)) - set(json.loads(row["target_slots_json"])))

    v2 = client.post("/decoy/verify", json={"challenge_id": new_cid, "selected": new_opp, "action": "verify"})
    assert v2.json()["status"] == "wrong"

    retake = client.post("/decoy/verify", json={"challenge_id": new_cid, "selected": [], "action": "retake"})
    body = retake.json()
    assert body["status"] == "preauth_ready"
    assert "aegis_preauth" in retake.cookies

    # Reusing the same challenge_id for another Retake must fail (single-use)
    reuse = client.post("/decoy/verify", json={"challenge_id": new_cid, "selected": [], "action": "retake"})
    assert reuse.json()["status"] == "reset"

    # Decoy tile SVG renders cleanly
    tile = client.get(f"/decoy/tile/{reuse.json()['challenge_id']}/0")
    assert tile.status_code == 200
    assert "<svg" in tile.text
