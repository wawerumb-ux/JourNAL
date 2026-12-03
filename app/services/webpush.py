"""Zero-cost RFC 8291 (aes128gcm) + RFC 8292 (VAPID) Web Push implementation."""

from __future__ import annotations

import json
import os
import struct
import time
from typing import Dict
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import Settings, b64u_decode, b64u_encode


def build_vapid_jwt(endpoint: str, subject: str, vapid_private_b64: str) -> str:
    """Create an ES256 VAPID JWT bound to the push endpoint origin."""
    parsed = urlparse(endpoint)
    aud = f"{parsed.scheme}://{parsed.netloc}"
    header = b64u_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
    claims = b64u_encode(
        json.dumps(
            {
                "aud": aud,
                "exp": int(time.time()) + 43200,
                "sub": subject,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{claims}".encode("ascii")

    priv_int = int.from_bytes(b64u_decode(vapid_private_b64), "big")
    priv_key = ec.derive_private_key(priv_int, ec.SECP256R1())
    der_sig = priv_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header}.{claims}.{b64u_encode(raw_sig)}"


def encrypt_webpush_payload(
    payload_bytes: bytes,
    p256dh_b64: str,
    auth_b64: str,
) -> bytes:
    """Encrypt Web Push payload per RFC 8291 (aes128gcm content-coding)."""
    ua_pub_bytes = b64u_decode(p256dh_b64)
    ua_auth = b64u_decode(auth_b64)
    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)

    as_priv = ec.generate_private_key(ec.SECP256R1())
    as_pub_bytes = as_priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    shared_secret = as_priv.exchange(ec.ECDH(), ua_pub)

    salt = os.urandom(16)
    key_info = b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=ua_auth,
        info=key_info,
    ).derive(shared_secret)

    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)

    plaintext = payload_bytes + b"\x02"
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext, None)
    header = salt + struct.pack(">I", 4096) + bytes([len(as_pub_bytes)]) + as_pub_bytes
    return header + ciphertext


async def send_webpush_notification(
    settings: Settings,
    subscription: Dict[str, str],
    title: str,
    body: str,
    url: str = "/",
) -> int:
    """Send an encrypted Web Push notification; returns HTTP status code."""
    payload = json.dumps({"title": title, "body": body, "url": url}).encode("utf-8")
    encrypted = encrypt_webpush_payload(payload, subscription["p256dh"], subscription["auth"])
    jwt_token = build_vapid_jwt(
        subscription["endpoint"],
        settings.VAPID_SUBJECT,
        settings.VAPID_PRIVATE_KEY,
    )
    headers = {
        "Authorization": f"vapid t={jwt_token}, k={settings.VAPID_PUBLIC_KEY}",
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": "86400",
    }
    async with httpx.AsyncClient(timeout=10.0) as client:
        res = await client.post(subscription["endpoint"], content=encrypted, headers=headers)
        return res.status_code
