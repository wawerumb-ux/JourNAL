"""Stealth 502 decoy facade and opposite-match + Retake escape gate."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import List, Literal, Optional

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from app.db import db_session
from app.services.auth import ensure_dev_session
from app.services.decoy_tiles import GRID_SIZE, TOTAL_SLOTS, create_decoy_challenge, render_tile_jpeg, render_tile_svg
from app.services.security import (
    apply_security_headers,
    get_client_ip,
    hash_ip,
    log_audit,
    now_ts,
    sha256_hex,
    validate_session_cookie,
)

router = APIRouter()

SESSION_COOKIE_NAME = "aegis_session"
PREAUTH_COOKIE_NAME = "aegis_preauth"


class DecoyVerifyPayload(BaseModel):
    challenge_id: str = Field(..., min_length=8, max_length=128)
    selected: List[int] = Field(default_factory=list)
    action: Literal["verify", "retry", "retake"] = "verify"



@router.post("/decoy/next")
def next_decoy_challenge(request: Request) -> JSONResponse:
    """Provide a fresh decoy challenge without exiting the loop.
    Used by the front‑end "Next" button after a successful verification.
    """
    settings = request.app.state.settings
    with db_session(settings) as conn:
        new_cid, new_prompt = create_decoy_challenge(conn)
        return JSONResponse(
            {"status": "next", "challenge_id": new_cid, "prompt_label": new_prompt},
            headers={"X-Robots-Tag": "noindex, nofollow"},
        )



def _render_unlock_fragment(has_webauthn: bool, pin_configured: bool) -> str:
    """Minimal pre-auth gate fragment returned ONLY after opposite-match + Retake."""
    bio_block = (
        '<button type="button" id="btn-webauthn-login" class="btn btn-primary" '
        'style="width:100%;margin-bottom:10px;padding:10px;">Unlock With Biometric Passkey</button>'
        if has_webauthn
        else '<div style="font-size:12px;color:#6b7280;margin-bottom:10px;">No passkey enrolled yet — unlock with PIN to enroll biometric passkey.</div>'
    )
    pin_block = (
        """
        <form id="pin-unlock-form">
          <input type="password" id="pin-input" class="pin-input" placeholder="Enter Vault PIN" autocomplete="current-password" required />
          <div style="display:flex;gap:8px;">
            <button type="submit" class="btn btn-primary" style="flex:1;">Unlock Vault</button>
            <button type="button" id="btn-abort-cloak" class="btn">Cloak</button>
          </div>
        </form>
        """
        if pin_configured
        else '<div style="font-size:13px;color:#b91c1c;">Owner PIN not provisioned yet. Run <code>python3 -m app.cli setup-owner</code> in terminal.</div>'
    )
    return f"""
    <div class="challenge-box pin-box">
      <h2>Identity Verification</h2>
      <p>Diagnostic clearance verified. Authenticate to initialize session.</p>
      <div id="unlock-err" class="err-txt"></div>
      {bio_block}
      {pin_block}
    </div>
    """


def _preauth_unlock_response(
    conn: sqlite3.Connection,
    settings: "Settings",
    row: sqlite3.Row,
    ip_hash: str,
) -> JSONResponse:
    """Issue single-use pre-auth unlock AFTER Opposite-Match + Retake escape."""
    conn.execute("UPDATE decoy_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
    raw_preauth = secrets.token_urlsafe(32)
    conn.execute(
        """
        INSERT INTO preauth_tokens (token_hash, challenge_id, webauthn_challenge, expires_at)
        VALUES (?, ?, NULL, ?)
        """,
        (sha256_hex(raw_preauth), row["id"], now_ts() + 120),
    )
    has_webauthn = bool(
        conn.execute("SELECT COUNT(*) AS c FROM webauthn_credentials").fetchone()["c"]
    )
    owner_row = conn.execute(
        "SELECT pin_hash, owner_label FROM owner_config WHERE id = 1"
    ).fetchone()
    pin_configured = bool(owner_row and owner_row["pin_hash"])
    owner_label = (owner_row and owner_row["owner_label"]) or "PR Officer"
    resp = JSONResponse(
        {
            "status": "preauth_ready",
            "login_url": "/auth/login",
            "has_webauthn": has_webauthn,
            "owner_label": owner_label,
            "unlock_html": _render_unlock_fragment(has_webauthn, pin_configured),
        },
        headers={"X-Robots-Tag": "noindex, nofollow"},
    )
    resp.set_cookie(
        key=PREAUTH_COOKIE_NAME,
        value=raw_preauth,
        httponly=True,
        samesite="strict",
        secure=settings.SECURE_COOKIES,
        path="/",
    )
    return resp


def render_decoy_html(challenge_id: str, prompt_label: str) -> str:
    """Render Google-style bot verification flow screens."""
    ray_id = secrets.token_hex(8)
    safe_prompt = prompt_label.replace("<", "&lt;").replace(">", "&gt;")
    safe_cid = challenge_id.replace('"', "")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="robots" content="noindex, nofollow" />
  <title>Verify You&apos;re Human</title>
  <style>
    :root {{
      --bg: #f4f5f7;
      --card: #ffffff;
      --border: #d8dee6;
      --text: #1f2937;
      --muted: #6b7280;
      --accent: #1a73e8;
      --danger: #b91c1c;
      --danger-bg: #fef2f2;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      display: flex;
      min-height: 100vh;
      align-items: center;
      justify-content: center;
      padding: 20px;
    }}
    .screen {{ width: 100%; max-width: 720px; background: var(--card); border: 1px solid var(--border); border-radius: 6px; box-shadow: 0 2px 10px rgba(0,0,0,.04); overflow: hidden; }}
    .card {{ padding: 32px 24px; text-align: center; }}
    .card h2 {{ font-size: 20px; font-weight: 600; margin: 0 0 10px; }}
    .card p {{ font-size: 14px; color: var(--muted); margin: 0 0 20px; line-height: 1.5; }}
    .btn {{ border: 1px solid #d1d5db; background: #fff; color: #374151; padding: 10px 18px; border-radius: 4px; font-size: 14px; font-weight: 600; cursor: pointer; }}
    .btn-primary {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
    .spinner {{ width: 40px; height: 40px; border: 4px solid #e5e7eb; border-top-color: var(--accent); border-radius: 50%; margin: 20px auto; animation: spin 0.9s linear infinite; }}
    @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
    .checkmark {{ width: 48px; height: 48px; margin: 0 auto 12px; border-radius: 50%; background: #1e8e3e; color: #fff; font-size: 26px; line-height: 48px; text-align: center; }}
    #screen-2 .challenge-box {{ max-width: 344px; margin: 0 auto; border: 1px solid #d1d5db; border-radius: 4px; background: #fff; overflow: hidden; }}
    .ch-top {{ background: var(--accent); color: #fff; padding: 14px 16px; }}
    .ch-top small {{ display: block; font-size: 12px; opacity: .9; }}
    .ch-top strong {{ font-size: 18px; }}
    .grid {{ display: grid; grid-template-columns: repeat(6, 1fr); gap: 4px; padding: 6px; background: #f3f4f6; }}
    .tile {{ position: relative; border: 2px solid transparent; padding: 0; margin: 0; background: #fff; cursor: pointer; aspect-ratio: 1 / 1; overflow: hidden; transition: transform .08s ease; }}
    .tile img {{ width: 100%; height: 100%; display: block; pointer-events: none; }}
    .tile.selected {{ border-color: var(--accent); transform: scale(.93); }}
    .tile.selected::after {{ content: "✓"; position: absolute; top: 4px; left: 4px; width: 20px; height: 20px; border-radius: 50%; background: var(--accent); color: #fff; font-size: 12px; line-height: 20px; text-align: center; font-weight: 700; }}
    .banner {{ display: none; margin: 8px; padding: 10px 12px; border: 1px solid #fecaca; background: var(--danger-bg); color: var(--danger); font-size: 13px; border-radius: 4px; }}
    .banner.show {{ display: block; }}
    .actions {{ display: flex; justify-content: space-between; align-items: center; padding: 10px 12px; border-top: 1px solid #e5e7eb; gap: 8px; }}
    .btn {{ border: 1px solid #d1d5db; background: #fff; color: #374151; padding: 7px 14px; border-radius: 4px; font-size: 13px; font-weight: 600; cursor: pointer; }}
    .btn-primary {{ background: var(--accent); border-color: var(--accent); color: #fff; margin-left: auto; }}
    .hdr {{ padding: 16px; background: #fff; border-bottom: 1px solid var(--border); }}
    .hdr .code {{ font-size: 12px; color: var(--muted); font-family: ui-monospace, monospace; margin-bottom: 8px; }}
    .hdr h1 {{ font-size: 18px; margin: 0 0 6px; font-weight: 600; }}
    .hdr .sub {{ font-size: 13px; color: var(--muted); line-height: 1.5; margin: 0; }}
    .main {{ padding: 16px; }}
    .diag {{ display: flex; gap: 18px; flex-wrap: wrap; font-size: 12px; color: var(--muted); margin-bottom: 12px; }}
    .msg {{ margin-top: 12px; font-size: 13px; color: var(--muted); min-height: 18px; }}
    .ftr {{ padding: 12px 24px; border-top: 1px solid var(--border); font-size: 12px; color: var(--muted); display: flex; justify-content: space-between; background: #fafbfc; }}
    .personal {{ padding: 32px 24px; }}
    .personal h2 {{ font-size: 22px; margin: 0 0 6px; }}
    .personal .role {{ font-size: 14px; color: var(--muted); margin-bottom: 18px; }}
    .personal .field {{ margin-bottom: 10px; font-size: 14px; }}
  </style>
</head>
<body>
  <div id="screen-1">
    <div class="screen">
      <div class="card">
        <h2>Confirm you&apos;re a person</h2>
        <p>Tap below to confirm you are human.</p>
        <button id="person-check-btn" class="btn btn-primary">Confirm</button>
        <div id="person-spinner" class="spinner" style="display:none;"></div>
        <div id="person-checkmark" class="checkmark" style="display:none;">✓</div>
        <div id="person-msg" class="msg" style="margin-top:12px;font-size:13px;color:var(--muted);min-height:18px;"></div>
      </div>
    </div>
  </div>
  <div id="screen-2" class="screen" style="display:none;">
    <div class="hdr">
      <div class="code">HTTP 502 — Bad Gateway</div>
      <h1>Upstream Diagnostic Check Timed Out</h1>
      <p class="sub">The origin node did not complete the handshake within the gateway window. Complete visual diagnostic verification to re-test upstream availability.</p>
    </div>
    <div class="main">
      <div class="diag">
        <span><strong>Status:</strong> 502 Gateway Timeout</span>
        <span><strong>Ray ID:</strong> {ray_id}</span>
        <span><strong>Edge:</strong> local-node-01</span>
      </div>
      <div id="gate-host">
        <div class="challenge-box">
          <div class="ch-top">
            <small>Select all squares with</small>
            <strong id="prompt-label">{safe_prompt}</strong>
          </div>
          <div class="grid" id="tile-grid"></div>
          <div class="banner" id="error-banner">
            <div id="banner-msg">Please try again.</div>
            <div style="margin-top:8px;display:flex;gap:8px;">
              <button type="button" class="btn" id="btn-retry">Retry</button>
            </div>
          </div>
          <div class="actions">
            <span style="font-size:11px;color:#6b7280;">Gateway Challenge</span>
            <div style="display:flex;gap:8px;align-items:center;">
              <button type="button" class="btn" id="btn-retake" style="display:none;">Retake</button>
              <button type="button" class="btn btn-primary" id="btn-verify">Verify</button>
            </div>
          </div>
        </div>
      </div>
    </div>
    <div class="ftr">
      <span>Gateway Diagnostic Node</span>
      <span>nginx/edge-proxy</span>
    </div>
  </div>
  <div id="screen-3" class="screen" style="display:none;">
    <div class="main">
      <div id="unlock-host"></div>
    </div>
  </div>
  <div id="screen-4" class="screen personal" style="display:none;">
    <div class="personal">
      <h2 id="personal-name">Person</h2>
      <div class="role" id="personal-role">Role</div>
      <div class="field"><strong>Contact:</strong> <span id="personal-contact">Contact</span></div>
    </div>
  </div>
  <script>
    let challengeId = "{safe_cid}";
    let selected = new Set();
    const grid = document.getElementById("tile-grid");
    const promptEl = document.getElementById("prompt-label");
    const bannerEl = document.getElementById("error-banner");
    const bannerMsg = document.getElementById("banner-msg");
    let wrongSubmitted = false;
    function renderGrid() {{
      selected.clear();
      grid.innerHTML = "";
      for (let i = 0; i < 36; i++) {{
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "tile";
        btn.dataset.slot = i;
        btn.style.aspectRatio = "1 / 1";
        btn.style.border = "2px solid transparent";
        btn.style.overflow = "hidden";
        btn.style.cursor = "pointer";
        const img = document.createElement("img");
        img.src = "/decoy/tile/" + encodeURIComponent(challengeId) + "/" + i;
        img.alt = "challenge tile";
        img.style.width = "100%";
        img.style.height = "100%";
        img.style.display = "block";
        img.style.pointerEvents = "none";
        btn.appendChild(img);
        btn.addEventListener("click", function () {{
          selected.add(i);
          btn.classList.add("selected");
        }});
        grid.appendChild(btn);
      }}
    }}
    function showScreen(id) {{
      ["screen-1", "screen-2", "screen-3", "screen-4"].forEach(function (s) {{
        document.getElementById(s).style.display = "none";
      }});
      document.getElementById(id).style.display = "block";
    }}
    document.getElementById("person-check-btn").addEventListener("click", function () {{
      const btn = document.getElementById("person-check-btn");
      const spinner = document.getElementById("person-spinner");
      const check = document.getElementById("person-checkmark");
      const msg = document.getElementById("person-msg");
      btn.disabled = true;
      spinner.style.display = "block";
      check.style.display = "none";
      setTimeout(function () {{
        spinner.style.display = "none";
        check.style.display = "block";
        msg.textContent = "Human confirmed";
        setTimeout(function () {{
          wrongSubmitted = false;
          refreshRetakeVisibility();
          showScreen("screen-2");
          renderGrid();
        }}, 400);
      }}, 1000);
    }});
    const verifyBtn = document.getElementById("btn-verify");
    const retakeBtn = document.getElementById("btn-retake");
    function refreshRetakeVisibility() {{
      retakeBtn.style.display = wrongSubmitted ? "block" : "none";
    }}
    function enterPersonalPage(data) {{
      const label = (data && data.owner_label) || "PR Officer";
      document.getElementById("personal-name").textContent = label;
      document.getElementById("personal-role").textContent = "PR Officer // Ops";
      document.getElementById("personal-contact").textContent = "ops@prvault.local";
      showScreen("screen-4");
    }}
    function enterUnlock(data) {{
      const host = document.getElementById("unlock-host");
      if (host) {{
        host.innerHTML = data.unlock_html || "";
        const pinForm = host.querySelector("form#pin-unlock-form");
        if (pinForm) {{
          pinForm.addEventListener("submit", async function (ev) {{
            ev.preventDefault();
            const pinInput = host.querySelector("#pin-input");
            const pin = pinInput ? pinInput.value : "";
            const errEl = host.querySelector("#unlock-err");
            let res;
            try {{
              res = await fetch("/auth/pin/verify", {{
                method: "POST",
                headers: {{ "Content-Type": "application/json" }},
                credentials: "same-origin",
                body: JSON.stringify({{ pin: pin }})
              }});
            }} catch (_e) {{
              if (errEl) {{ errEl.textContent = "Network error"; }}
              return;
            }}
            const unlockData = await res.json();
            if (res.ok && unlockData.status === "authenticated") {{
              window.location.href = "/";
            }} else {{
              if (errEl) {{ errEl.textContent = unlockData.detail || "Invalid PIN"; }}
            }}
          }});
        }}
      }}
      showScreen("screen-3");
    }}
    verifyBtn.addEventListener("click", async function () {{
      const res = await fetch("/decoy/verify", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        credentials: "same-origin",
        body: JSON.stringify({{ challenge_id: challengeId, selected: Array.from(selected), action: "verify" }})
      }});
      const data = await res.json();
      if (data.status === "preauth_ready") {{
        enterUnlock(data);
        return;
      }}
      if (data.status === "wrong") {{
        wrongSubmitted = true;
        bannerMsg.textContent = data.message || "Please try again.";
        bannerEl.classList.add("show");
      }}
    }});
    document.getElementById("btn-retry").addEventListener("click", async function () {{
      const res = await fetch("/decoy/verify", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        credentials: "same-origin",
        body: JSON.stringify({{ challenge_id: challengeId, selected: [], action: "retry" }})
      }});
      const data = await res.json();
      if (data.challenge_id) {{
        challengeId = data.challenge_id;
        promptEl.textContent = data.prompt_label;
        bannerEl.classList.remove("show");
        wrongSubmitted = false;
        renderGrid();
      }}
    }});
    document.getElementById("btn-retake").addEventListener("click", async function () {{
      const res = await fetch("/decoy/verify", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        credentials: "same-origin",
        body: JSON.stringify({{ challenge_id: challengeId, selected: [], action: "retake" }})
      }});
      const data = await res.json();
      if (data.status === "preauth_ready") {{
        enterUnlock(data);
        return;
      }}
      if (data.challenge_id) {{
        challengeId = data.challenge_id;
        promptEl.textContent = data.prompt_label;
        bannerEl.classList.remove("show");
        wrongSubmitted = false;
        renderGrid();
      }}
    }});
    const personalNameEl = document.getElementById("personal-name");
    let lpStart = 0;
    personalNameEl.addEventListener("pointerdown", function () {{
      lpStart = Date.now();
    }});
    personalNameEl.addEventListener("pointerup", function () {{
      const dur = Date.now() - lpStart;
      if (dur >= 1500) {{
        window.openVault();
      }}
      lpStart = 0;
    }});
    window.openVault = function () {{
      // TODO: open vault session
    }};
    renderGrid();
  </script>
</body>
</html>"""


def decoy_response_for_request(request: Request, status_code: int = 502) -> HTMLResponse:
    """Create a fresh 502 decoy HTML response using app settings DB."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        cid, prompt_label = create_decoy_challenge(conn)
    resp = HTMLResponse(content=render_decoy_html(cid, prompt_label), status_code=status_code)
    apply_security_headers(resp.headers)
    return resp


@router.get("/")
def root_entry(request: Request) -> Response:
    """Serve 502 decoy if unauthenticated, or authenticated PR Command Center shell."""
    settings = request.app.state.settings
    raw_session = request.cookies.get(SESSION_COOKIE_NAME)
    with db_session(settings) as conn:
        session = validate_session_cookie(conn, settings, raw_session, touch=True)
        dev_cookie_token = None
        if session is None and settings.STEALTH_DISABLED:
            dev_cookie_token, _csrf, session = ensure_dev_session(conn, settings)
        if session is not None:
            shell_path = request.app.state.vault_assets_dir / "shell.html"
            html = shell_path.read_text(encoding="utf-8")
            html = html.replace("__CSRF_TOKEN__", session["csrf_token"])
            resp = HTMLResponse(content=html, status_code=200)
            if dev_cookie_token is not None:
                resp.set_cookie(
                    key=SESSION_COOKIE_NAME,
                    value=dev_cookie_token,
                    max_age=43200,
                    httponly=True,
                    samesite="strict",
                    secure=settings.SECURE_COOKIES,
                    path="/",
                )
            apply_security_headers(resp.headers)
            return resp
        cid, prompt_label = create_decoy_challenge(conn)

    resp = HTMLResponse(content=render_decoy_html(cid, prompt_label), status_code=502)
    apply_security_headers(resp.headers)
    return resp


@router.get("/decoy/tile/{challenge_id}/{slot}")
def get_decoy_tile(request: Request, challenge_id: str, slot: int) -> Response:
    """Render grid-overlay SVG decoy tile for active challenge."""
    if slot < 0 or slot >= TOTAL_SLOTS:
        return Response(status_code=404)
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute(
            "SELECT tile_map_json, expires_at FROM decoy_challenges WHERE id = ?",
            (challenge_id,),
        ).fetchone()
    if row is None or row["expires_at"] < now_ts():
        return Response(status_code=404)
    tile_map = json.loads(row["tile_map_json"])
    tile_meta = tile_map.get(str(slot))
    if not tile_meta:
        return Response(status_code=404)
    svg_bytes = render_tile_svg(tile_meta)
    resp = Response(content=svg_bytes, media_type="image/svg+xml")
    apply_security_headers(resp.headers)
    return resp



@router.post("/decoy/verify")
def verify_decoy_challenge(request: Request, payload: DecoyVerifyPayload) -> JSONResponse:
    """Verify decoy selections and enforce Opposite-Match + Retake escape gate."""
    settings = request.app.state.settings
    ip_hash = hash_ip(get_client_ip(request), settings.SESSION_SECRET)
    now = now_ts()

    with db_session(settings) as conn:
        row = conn.execute(
            "SELECT * FROM decoy_challenges WHERE id = ?",
            (payload.challenge_id,),
        ).fetchone()

        if row is None or row["consumed"] == 1 or row["expires_at"] < now:
            new_cid, new_prompt = create_decoy_challenge(conn)
            return JSONResponse(
                {"status": "reset", "challenge_id": new_cid, "prompt_label": new_prompt},
                headers={"X-Robots-Tag": "noindex, nofollow"},
            )

        if payload.action == "retry":
            conn.execute("UPDATE decoy_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
            new_cid, new_prompt = create_decoy_challenge(conn)
            return JSONResponse(
                {"status": "reset", "challenge_id": new_cid, "prompt_label": new_prompt},
                headers={"X-Robots-Tag": "noindex, nofollow"},
            )

        if payload.action == "retake":
            if row["opposite_verified"] == 1:
                return _preauth_unlock_response(conn, settings, row, ip_hash)
            else:
                conn.execute("UPDATE decoy_challenges SET consumed = 1 WHERE id = ?", (row["id"],))
                log_audit(conn, "decoy_retake_loop", ip_hash,
                           "Retake clicked without opposite match")
                new_cid, new_prompt = create_decoy_challenge(conn)
                return JSONResponse(
                    {"status": "reset",
                     "challenge_id": new_cid,
                     "prompt_label": new_prompt},
                    headers={"X-Robots-Tag": "noindex, nofollow"},
                )

        # action == "verify"
        target_slots = sorted(json.loads(row["target_slots_json"]))
        opposite_slots = sorted(set(range(TOTAL_SLOTS)) - set(target_slots))
        submitted = sorted({int(s) for s in payload.selected if 0 <= int(s) < TOTAL_SLOTS})

        if submitted == opposite_slots:
            conn.execute(
                "UPDATE decoy_challenges SET opposite_verified = 1, failed_rounds = 0, attempts = attempts + 1 WHERE id = ?",
                (row["id"],),
            )
            return JSONResponse(
                {
                    "status": "wrong",
                    "message": "You are wrong — Retry or Retake verification.",
                },
                headers={"X-Robots-Tag": "noindex, nofollow"},
            )
        else:
            conn.execute(
                "UPDATE decoy_challenges SET opposite_verified = 0, failed_rounds = failed_rounds + 1, attempts = attempts + 1 WHERE id = ?",
                (row["id"],),
            )
            log_audit(conn, "decoy_wrong_attempt", ip_hash, f"selected={submitted}")
            # Always show the identical error banner to preserve stealth!
            return JSONResponse(
                {
                    "status": "wrong",
                    "message": "You are wrong — Retry or Retake verification.",
                },
                headers={"X-Robots-Tag": "noindex, nofollow"},
            )
