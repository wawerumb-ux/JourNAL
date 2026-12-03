"""Tests for REQ-003: Argon2id PIN, Rate Limiting, WebAuthn FIDO2, CSRF & Panic Cloak."""

from __future__ import annotations

import hashlib
import json
import struct

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app.config import b64u_decode, b64u_encode
from tests.conftest import TEST_PIN, perform_stealth_unlock


def _build_fake_authenticator_registration(options: dict, origin: str = "http://testserver"):
    pk = options["publicKey"]
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_nums = priv.public_key().public_numbers()
    cose_key = cbor2.dumps(
        {
            1: 2,  # EC2
            3: -7,  # ES256
            -1: 1,  # P-256
            -2: pub_nums.x.to_bytes(32, "big"),
            -3: pub_nums.y.to_bytes(32, "big"),
        }
    )
    cred_id = b"test-fido2-cred-id-01"
    rp_hash = hashlib.sha256(pk["rp"]["id"].encode("utf-8")).digest()
    flags = bytes([0x41])  # UP + AT
    sign_count = struct.pack(">I", 1)
    aaguid = b"\x00" * 16
    cred_len = struct.pack(">H", len(cred_id))
    auth_data = rp_hash + flags + sign_count + aaguid + cred_len + cred_id + cose_key
    att_obj = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
    client_data = json.dumps(
        {"type": "webauthn.create", "challenge": pk["challenge"], "origin": origin}
    ).encode("utf-8")
    payload = {
        "id": b64u_encode(cred_id),
        "rawId": b64u_encode(cred_id),
        "type": "public-key",
        "response": {
            "attestationObject": b64u_encode(att_obj),
            "clientDataJSON": b64u_encode(client_data),
        },
    }
    return priv, cred_id, payload


def _build_fake_authenticator_assertion(priv, cred_id: bytes, options: dict, sign_count_val: int, origin: str = "http://testserver"):
    pk = options["publicKey"]
    rp_hash = hashlib.sha256(pk["rpId"].encode("utf-8")).digest()
    auth_data = rp_hash + bytes([0x05]) + struct.pack(">I", sign_count_val)
    client_data = json.dumps(
        {"type": "webauthn.get", "challenge": pk["challenge"], "origin": origin}
    ).encode("utf-8")
    signed = auth_data + hashlib.sha256(client_data).digest()
    sig = priv.sign(signed, ec.ECDSA(hashes.SHA256()))
    return {
        "id": b64u_encode(cred_id),
        "rawId": b64u_encode(cred_id),
        "type": "public-key",
        "response": {
            "authenticatorData": b64u_encode(auth_data),
            "clientDataJSON": b64u_encode(client_data),
            "signature": b64u_encode(sig),
        },
    }


def test_pin_backoff_csrf_and_panic_cloak(client):
    # First obtain preauth via escape gate
    from tests.test_stealth_gate import _extract_challenge_and_targets

    cid, _, opp = _extract_challenge_and_targets(client, client.get("/").text)
    client.post("/decoy/verify", json={"challenge_id": cid, "selected": opp, "action": "verify"})
    client.post("/decoy/verify", json={"challenge_id": cid, "selected": [], "action": "retake"})

    # 3 wrong PIN attempts trigger exponential backoff
    for _ in range(3):
        bad = client.post("/auth/pin/verify", json={"pin": "000000"})
        assert bad.status_code == 401
    limited = client.post("/auth/pin/verify", json={"pin": TEST_PIN})
    assert limited.status_code == 429

    # Clear rate limit via DB and verify valid unlock
    from app.db import db_session

    with db_session(client.app_settings) as conn:
        conn.execute("DELETE FROM auth_rate_limits")

    ok = client.post("/auth/pin/verify", json={"pin": TEST_PIN})
    assert ok.status_code == 200
    csrf = ok.json()["csrf_token"]

    # Shell and protected assets load once authenticated
    assert client.get("/").status_code == 200
    assert "AEGIS-PR // Command Center" in client.get("/").text
    assert client.get("/vault-assets/app.js").status_code == 200

    # State-changing request without CSRF fails with 403
    no_csrf = client.post("/api/vault/contents", json={"title": "Test", "body_markdown": "hi"})
    assert no_csrf.status_code == 403

    # Panic cloak invalidates session immediately
    cloak = client.post("/api/vault/auth/cloak", headers={"X-CSRF-Token": csrf})
    assert cloak.status_code == 200
    assert client.get("/api/vault/health/system").status_code == 502
    assert client.get("/").status_code == 502


def test_webauthn_fido2_enrollment_and_biometric_login(client):
    _, csrf = perform_stealth_unlock(client)

    reg_opts = client.post("/api/vault/auth/webauthn/register/options", headers={"X-CSRF-Token": csrf}).json()
    priv, cred_id, reg_payload = _build_fake_authenticator_registration(reg_opts)
    reg_ver = client.post(
        "/api/vault/auth/webauthn/register/verify",
        headers={"X-CSRF-Token": csrf},
        json={"device_name": "Test YubiKey", "credential": reg_payload},
    )
    assert reg_ver.status_code == 200
    assert reg_ver.json()["status"] == "enrolled"

    # Cloak back to 502 decoy
    client.post("/api/vault/auth/cloak", headers={"X-CSRF-Token": csrf})
    assert client.get("/").status_code == 502

    # Escape gate -> WebAuthn biometric login
    from tests.test_stealth_gate import _extract_challenge_and_targets

    cid, _, opp = _extract_challenge_and_targets(client, client.get("/").text)
    client.post("/decoy/verify", json={"challenge_id": cid, "selected": opp, "action": "verify"})
    retake = client.post("/decoy/verify", json={"challenge_id": cid, "selected": [], "action": "retake"})
    assert retake.json()["has_webauthn"] is True

    auth_opts = client.post("/auth/webauthn/options").json()
    assertion = _build_fake_authenticator_assertion(priv, cred_id, auth_opts, sign_count_val=2)
    ver = client.post("/auth/webauthn/verify", json=assertion)
    assert ver.status_code == 200
    assert ver.json()["auth_method"] == "webauthn"
    assert client.get("/api/vault/auth/status").status_code == 200
