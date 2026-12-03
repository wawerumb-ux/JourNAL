"""Zero-dependency FIDO2 / WebAuthn server implementation using cbor2 + cryptography."""

from __future__ import annotations

import hashlib
import json
import secrets
import struct
from typing import Any, Dict, List, Tuple

import cbor2
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from app.config import b64u_decode, b64u_encode


def build_registration_options(
    rp_id: str,
    rp_name: str,
    existing_credential_ids: List[str],
) -> Tuple[Dict[str, Any], str]:
    """Construct PublicKeyCredentialCreationOptions and base64url challenge."""
    challenge_bytes = secrets.token_bytes(32)
    challenge_b64 = b64u_encode(challenge_bytes)
    user_id_b64 = b64u_encode(b"aegis-pr-owner-01")

    options = {
        "publicKey": {
            "rp": {"name": rp_name, "id": rp_id},
            "user": {
                "id": user_id_b64,
                "name": "pr-officer@aegis.local",
                "displayName": "PR Officer",
            },
            "challenge": challenge_b64,
            "pubKeyCredParams": [
                {"type": "public-key", "alg": -7},   # ES256
                {"type": "public-key", "alg": -257}, # RS256
            ],
            "timeout": 60000,
            "attestation": "none",
            "authenticatorSelection": {
                "residentKey": "preferred",
                "userVerification": "preferred",
            },
            "excludeCredentials": [
                {"type": "public-key", "id": cid} for cid in existing_credential_ids
            ],
        }
    }
    return options, challenge_b64


def build_authentication_options(
    rp_id: str,
    credential_ids: List[str],
) -> Tuple[Dict[str, Any], str]:
    """Construct PublicKeyCredentialRequestOptions and base64url challenge."""
    challenge_b64 = b64u_encode(secrets.token_bytes(32))
    options = {
        "publicKey": {
            "challenge": challenge_b64,
            "timeout": 60000,
            "rpId": rp_id,
            "userVerification": "preferred",
            "allowCredentials": [
                {"type": "public-key", "id": cid} for cid in credential_ids
            ],
        }
    }
    return options, challenge_b64


def _cose_to_public_key(cose_map: Dict[Any, Any]):
    """Convert a COSE_Key dictionary into a cryptography public key object."""
    kty = cose_map.get(1)
    if kty == 2:  # EC2
        crv = cose_map.get(-1)
        if crv != 1:
            raise ValueError(f"Unsupported EC curve: {crv}")
        x = int.from_bytes(cose_map[-2], "big")
        y = int.from_bytes(cose_map[-3], "big")
        return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key(), -7
    if kty == 3:  # RSA
        n = int.from_bytes(cose_map[-1], "big")
        e = int.from_bytes(cose_map[-2], "big")
        return rsa.RSAPublicNumbers(e, n).public_key(), -257
    raise ValueError(f"Unsupported COSE key type: {kty}")


def _verify_client_data(
    client_data_b64: str,
    expected_type: str,
    expected_challenge: str,
    expected_origins: List[str],
) -> bytes:
    """Validate clientDataJSON and return raw JSON bytes."""
    raw = b64u_decode(client_data_b64)
    data = json.loads(raw.decode("utf-8"))
    if data.get("type") != expected_type:
        raise ValueError("Invalid WebAuthn clientData type")
    if data.get("challenge") != expected_challenge:
        raise ValueError("WebAuthn challenge mismatch")
    origin = data.get("origin", "")
    if origin not in expected_origins:
        raise ValueError(f"Untrusted WebAuthn origin: {origin}")
    return raw


def _verify_rp_id_hash(auth_data: bytes, rp_id: str) -> None:
    if len(auth_data) < 37:
        raise ValueError("Truncated authenticatorData")
    expected_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    if auth_data[:32] != expected_hash:
        raise ValueError("RP ID hash mismatch")


def verify_registration_response(
    payload: Dict[str, Any],
    expected_challenge: str,
    expected_origins: List[str],
    expected_rp_id: str,
) -> Tuple[str, bytes, int]:
    """Verify WebAuthn registration response; returns (credential_id_b64u, public_key_cbor, sign_count)."""
    resp = payload.get("response") or {}
    _verify_client_data(
        resp["clientDataJSON"],
        "webauthn.create",
        expected_challenge,
        expected_origins,
    )
    att_obj = cbor2.loads(b64u_decode(resp["attestationObject"]))
    auth_data: bytes = att_obj["authData"]
    _verify_rp_id_hash(auth_data, expected_rp_id)

    flags = auth_data[32]
    if not (flags & 0x01):  # UP
        raise ValueError("User Presence flag not set")
    if not (flags & 0x40):  # AT
        raise ValueError("Attested credential data missing")

    sign_count = struct.unpack(">I", auth_data[33:37])[0]
    offset = 37 + 16  # skip 16-byte AAGUID
    cred_id_len = struct.unpack(">H", auth_data[offset : offset + 2])[0]
    offset += 2
    cred_id = auth_data[offset : offset + cred_id_len]
    offset += cred_id_len
    pub_cbor_bytes = auth_data[offset:]
    cose_map = cbor2.loads(pub_cbor_bytes)
    _cose_to_public_key(cose_map)  # validate supported key type

    return b64u_encode(cred_id), pub_cbor_bytes, sign_count


def verify_authentication_response(
    payload: Dict[str, Any],
    public_key_cbor: bytes,
    stored_sign_count: int,
    expected_challenge: str,
    expected_origins: List[str],
    expected_rp_id: str,
) -> int:
    """Verify WebAuthn assertion signature and return updated sign_count."""
    resp = payload.get("response") or {}
    client_data_raw = _verify_client_data(
        resp["clientDataJSON"],
        "webauthn.get",
        expected_challenge,
        expected_origins,
    )
    auth_data = b64u_decode(resp["authenticatorData"])
    _verify_rp_id_hash(auth_data, expected_rp_id)

    flags = auth_data[32]
    if not (flags & 0x01):
        raise ValueError("User Presence flag not set")

    new_sign_count = struct.unpack(">I", auth_data[33:37])[0]
    if stored_sign_count > 0 and new_sign_count <= stored_sign_count:
        raise ValueError("Authenticator signCount regression detected")

    cose_map = cbor2.loads(public_key_cbor)
    pub_key, alg = _cose_to_public_key(cose_map)
    client_data_hash = hashlib.sha256(client_data_raw).digest()
    signed_data = auth_data + client_data_hash
    signature = b64u_decode(resp["signature"])

    try:
        if alg == -7:
            pub_key.verify(signature, signed_data, ec.ECDSA(hashes.SHA256()))
        elif alg == -257:
            pub_key.verify(signature, signed_data, padding.PKCS1v15(), hashes.SHA256())
        else:
            raise ValueError("Unsupported signature algorithm")
    except InvalidSignature as exc:
        raise ValueError("Invalid WebAuthn signature") from exc

    return new_sign_count
