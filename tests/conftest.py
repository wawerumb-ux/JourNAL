"""Pytest fixtures providing isolated temp-vault FastAPI app & authenticated clients."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Tuple

import pytest
from fastapi.testclient import TestClient

from app.config import load_and_bootstrap_settings
from app.db import db_session
from app.main import create_app
from app.services.auth import hash_pin

TEST_PIN = "AegisVault#2026"


@pytest.fixture()
def isolated_env(tmp_path: Path):
    """Create isolated Settings + initialized SQLite vault + provisioned owner PIN."""
    env_file = tmp_path / ".env"
    storage_dir = tmp_path / "vault"
    env_file.write_text(
        f"STORAGE_DIR={storage_dir}\n"
        f"RP_ID=testserver\n"
        f"RP_ORIGINS=http://testserver,http://127.0.0.1:8443,http://localhost:8443\n"
        f"SECURE_COOKIES=false\n",
        encoding="utf-8",
    )
    os.environ["STORAGE_DIR"] = str(storage_dir)
    settings = load_and_bootstrap_settings(env_file=env_file)
    app = create_app(settings=settings)
    with db_session(settings) as conn:
        conn.execute("UPDATE owner_config SET pin_hash = ? WHERE id = 1", (hash_pin(TEST_PIN),))
    return settings, app


@pytest.fixture()
def client(isolated_env):
    settings, app = isolated_env
    with TestClient(app) as c:
        c.app_settings = settings
        yield c


def perform_stealth_unlock(client: TestClient, pin: str = TEST_PIN) -> Tuple[TestClient, str]:
    """Execute real opposite-match + Retake + PIN unlock on TestClient; returns (client, csrf_token)."""
    res = client.get("/")
    assert res.status_code == 502
    match = re.search(r'let challengeId = "([^"]+)"', res.text)
    assert match, "Challenge ID missing from 502 decoy"
    cid = match.group(1)

    with db_session(client.app_settings) as conn:
        row = conn.execute("SELECT target_slots_json FROM decoy_challenges WHERE id = ?", (cid,)).fetchone()
        target = set(json.loads(row["target_slots_json"]))
    opposite = sorted(set(range(36)) - target)

    v1 = client.post("/decoy/verify", json={"challenge_id": cid, "selected": opposite, "action": "verify"})
    assert v1.status_code == 200
    assert v1.json()["status"] == "wrong"

    v2 = client.post("/decoy/verify", json={"challenge_id": cid, "selected": [], "action": "retake"})
    assert v2.status_code == 200
    assert v2.json()["status"] == "preauth_ready"

    auth_res = client.post("/auth/pin/verify", json={"pin": pin})
    assert auth_res.status_code == 200
    csrf = auth_res.json()["csrf_token"]
    return client, csrf
