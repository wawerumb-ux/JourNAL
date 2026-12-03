"""Configuration & zero-cost secret bootstrapping for Project AEGIS-PR."""

from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path
from typing import Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic_settings import BaseSettings, SettingsConfigDict


def b64u_encode(data: bytes) -> str:
    """Encode bytes as unpadded URL-safe base64."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(value: str) -> bytes:
    """Decode unpadded URL-safe base64 string."""
    pad = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + pad)


def generate_vapid_keypair() -> tuple[str, str]:
    """Generate a P-256 ECDSA keypair formatted for Web Push VAPID (pub, priv)."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    priv_bytes = private_key.private_numbers().private_value.to_bytes(32, "big")
    pub_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    return b64u_encode(pub_bytes), b64u_encode(priv_bytes)


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime settings loaded from environment and .env file."""

    model_config = SettingsConfigDict(
        env_file=os.environ.get("AEGIS_ENV_FILE", str(PROJECT_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_HOST: str = "127.0.0.1"
    APP_PORT: int = 8443
    APP_ENV: str = "development"
    RP_ID: str = "127.0.0.1"
    RP_NAME: str = "Aegis PR Vault"
    RP_ORIGINS: str = "http://127.0.0.1:8443,http://localhost:8443"
    STEALTH_DISABLED: bool = False

    SESSION_SECRET: str = ""
    META_ENCRYPTION_KEY: str = ""
    VAPID_PUBLIC_KEY: str = ""
    VAPID_PRIVATE_KEY: str = ""
    VAPID_SUBJECT: str = "mailto:pr-owner@localhost.localdomain"

    IDLE_TIMEOUT_SECONDS: int = 900
    CLOAK_ON_TAB_HIDE: bool = True
    SECURE_COOKIES: bool = False

    STORAGE_DIR: str = str(PROJECT_ROOT / "storage" / "vault")

    META_APP_ID: str = ""
    META_APP_SECRET: str = ""
    META_REDIRECT_URI: str = "http://127.0.0.1:8443/api/vault/meta/oauth/callback"

    NTFY_TOPIC_URL: str = ""

    @property
    def storage_path(self) -> Path:
        p = Path(self.STORAGE_DIR)
        if not p.is_absolute():
            p = (PROJECT_ROOT / p).resolve()
        return p

    @property
    def db_path(self) -> Path:
        return self.storage_path / "db" / "aegis_vault.sqlite"

    @property
    def media_dir(self) -> Path:
        return self.storage_path / "media"

    @property
    def docs_dir(self) -> Path:
        return self.storage_path / "docs"

    @property
    def moments_dir(self) -> Path:
        return self.storage_path / "moments"

    @property
    def backups_dir(self) -> Path:
        return self.storage_path / "backups"

    @property
    def rp_origins_list(self) -> list[str]:
        return [o.strip() for o in self.RP_ORIGINS.split(",") if o.strip()]


def ensure_vault_directories(settings: Settings) -> None:
    """Create private vault directory hierarchy with restrictive permissions."""
    for folder in (
        settings.storage_path,
        settings.storage_path / "db",
        settings.media_dir,
        settings.docs_dir,
        settings.moments_dir,
        settings.backups_dir,
    ):
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(folder, 0o700)
        except OSError:
            pass


def _write_or_update_env_file(env_path: Path, updates: dict[str, str]) -> None:
    """Merge auto-generated secrets into .env without clobbering user edits."""
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    elif (PROJECT_ROOT / ".env.example").exists():
        lines = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8").splitlines()

    seen: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key, _, val = line.partition("=")
        key_clean = key.strip()
        if key_clean in updates and not val.strip():
            new_lines.append(f"{key_clean}={updates[key_clean]}")
            seen.add(key_clean)
        else:
            if key_clean in updates:
                seen.add(key_clean)
            new_lines.append(line)

    for key, val in updates.items():
        if key not in seen:
            new_lines.append(f"{key}={val}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass


def load_and_bootstrap_settings(env_file: Optional[Path] = None) -> Settings:
    """Load Settings, auto-generating missing secrets into .env on first boot."""
    target_env = env_file or Path(os.environ.get("AEGIS_ENV_FILE", str(PROJECT_ROOT / ".env")))
    if env_file is not None:
        settings = Settings(_env_file=str(target_env))
    else:
        settings = Settings()

    generated: dict[str, str] = {}
    if not settings.SESSION_SECRET:
        settings.SESSION_SECRET = secrets.token_hex(32)
        generated["SESSION_SECRET"] = settings.SESSION_SECRET
    if not settings.META_ENCRYPTION_KEY:
        settings.META_ENCRYPTION_KEY = b64u_encode(secrets.token_bytes(32))
        generated["META_ENCRYPTION_KEY"] = settings.META_ENCRYPTION_KEY
    if not settings.VAPID_PUBLIC_KEY or not settings.VAPID_PRIVATE_KEY:
        pub, priv = generate_vapid_keypair()
        settings.VAPID_PUBLIC_KEY = pub
        settings.VAPID_PRIVATE_KEY = priv
        generated["VAPID_PUBLIC_KEY"] = pub
        generated["VAPID_PRIVATE_KEY"] = priv

    if generated:
        _write_or_update_env_file(target_env, generated)

    ensure_vault_directories(settings)
    return settings
