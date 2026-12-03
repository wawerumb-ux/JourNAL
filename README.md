# Project AEGIS-PR — Zero-Cost Stealth PR Command Center & Dual Health Hub

A single-owner, **$0/month**, self-contained Stealth Public Relations Command Center built with Python 3.14, FastAPI, SQLite, Pillow, WebAuthn FIDO2, RFC 8291/8292 Web Push, IndexedDB offline sync, and Native ES Modules (zero paid SaaS, zero external CDNs).

## Quick Start ($0 Local Execution)

1. **Provision Owner PIN & Generate Cryptographic Secrets:**
   ```bash
   python3 -m app.cli setup-owner
   ```
   *(Or `make setup-owner`)* — auto-creates `.env` with `SESSION_SECRET`, `META_ENCRYPTION_KEY`, `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY`, and initializes `storage/vault/db/aegis_vault.sqlite`.

2. **Start the Server:**
   ```bash
   python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8443
   ```
   *(Or `make run`)*

3. **Open in Browser:**
   Visit `http://127.0.0.1:8443` (browsers treat `127.0.0.1` / `localhost` as a Secure Context for WebAuthn, `getUserMedia` camera, Service Workers, and Web Push).

## Stealth Escape Sequence
1. Initial load presents an **HTTP 502 Bad Gateway** diagnostic page with a 3×3 image challenge.
2. Selecting the *actual* matching tiles or random tiles loops `"You are wrong — Retry / Retake"` indefinitely.
3. **Owner Escape:**
   - Select the **opposite** tiles (every tile *except* the prompted object) and click **Verify**.
   - The decoy displays `"You are wrong — Retry / Retake"`.
   - Click **Retake** (clicking **Retry** resets back to a decoy grid for cover) to reveal the **Biometric Passkey / PIN** unlock gate.
4. Press `Esc` twice, `Ctrl+Shift+X`, switch tabs (if `cloak_on_hide` is enabled), or click **PANIC CLOAK** to wipe in-memory state, invalidate the session, and revert to the `502` decoy.

## Testing & Verification
```bash
python3 -m pytest -v
```

## Optional $0 Integrations
- **Meta Graph API (Facebook Pages & Instagram Business):** Add `META_APP_ID` and `META_APP_SECRET` to `.env`, or add a Graph Explorer token encrypted at rest inside the **Meta Social Bridge** tab. Without credentials, Staging Mode remains fully operational.
- **ntfy.sh Push Mirror:** Set `NTFY_TOPIC_URL=https://ntfy.sh/<your-private-topic>` in `.env` to mirror calendar & health reminders to your phone at $0.
- **Docker ($0 Container Deploy):** `docker build -t aegis-pr . && docker run -p 8443:8443 -v $(pwd)/storage:/app/storage aegis-pr`
