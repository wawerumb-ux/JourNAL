"""Zero-cost Owner Provisioning, Recovery & Diagnostics CLI (`python3 -m app.cli`)."""

from __future__ import annotations

import argparse
import getpass
import sys

from app.config import load_and_bootstrap_settings
from app.db import db_session, init_db
from app.services.auth import hash_pin


def cmd_setup_owner(args: argparse.Namespace) -> int:
    """Interactive setup/reset of owner PIN, rate-limit lockouts, and passkeys."""
    settings = load_and_bootstrap_settings()
    init_db(settings)

    print("=== Project AEGIS-PR — Owner Setup & Recovery ===")
    print(f"Vault DB : {settings.db_path}")
    print(f"VAPID Key: {settings.VAPID_PUBLIC_KEY[:20]}...")

    pin = args.pin
    if not pin:
        pin1 = getpass.getpass("Enter new Owner Vault PIN (min 6 chars): ")
        pin2 = getpass.getpass("Confirm Owner Vault PIN: ")
        if pin1 != pin2:
            print("Error: PINs do not match.", file=sys.stderr)
            return 1
        pin = pin1

    if len(pin) < 6:
        print("Error: PIN must be at least 6 characters.", file=sys.stderr)
        return 1

    with db_session(settings) as conn:
        conn.execute(
            """
            UPDATE owner_config
            SET pin_hash = ?, pin_updated_at = datetime('now'), updated_at = datetime('now')
            WHERE id = 1
            """,
            (hash_pin(pin),),
        )
        conn.execute("DELETE FROM auth_rate_limits")
        if args.reset_passkeys:
            conn.execute("DELETE FROM webauthn_credentials")
            print("Cleared all enrolled WebAuthn passkeys.")
        cred_count = conn.execute("SELECT COUNT(*) FROM webauthn_credentials").fetchone()[0]

    print(f"Owner PIN provisioned successfully. Enrolled passkeys: {cred_count}")
    print("Start server: python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8443")
    return 0


def cmd_diagnostics(_args: argparse.Namespace) -> int:
    """Print quick vault health and security diagnostics."""
    settings = load_and_bootstrap_settings()
    init_db(settings)
    with db_session(settings) as conn:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        owner = conn.execute("SELECT pin_hash, pin_updated_at FROM owner_config WHERE id = 1").fetchone()
        creds = conn.execute("SELECT COUNT(*) FROM webauthn_credentials").fetchone()[0]
        contents = conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0]
        meals = conn.execute("SELECT COUNT(*) FROM health_meals").fetchone()[0]
    print(f"SQLite Integrity : {integrity}")
    print(f"Owner PIN Set    : {bool(owner and owner['pin_hash'])} (updated: {owner['pin_updated_at'] if owner else None})")
    print(f"WebAuthn Keys    : {creds}")
    print(f"PR Contents      : {contents}")
    print(f"Logged Meals     : {meals}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python3 -m app.cli", description="AEGIS-PR Owner CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    setup_p = sub.add_parser("setup-owner", help="Provision or reset owner PIN and clear lockouts")
    setup_p.add_argument("--pin", help="Non-interactive PIN (optional; prompts securely if omitted)")
    setup_p.add_argument("--reset-passkeys", action="store_true", help="Remove all enrolled WebAuthn passkeys")
    setup_p.set_defaults(func=cmd_setup_owner)

    diag_p = sub.add_parser("diagnostics", help="Inspect SQLite integrity and vault readiness")
    diag_p.set_defaults(func=cmd_diagnostics)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
