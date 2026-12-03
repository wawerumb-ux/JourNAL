"""Real Headless Chromium CDP End-to-End Test: 502 Decoy -> Opposite-Match + Retake -> PIN -> Workspace -> Esc×2 Cloak."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
import websockets

from app.config import load_and_bootstrap_settings
from app.db import db_session
from app.main import create_app
from app.services.auth import hash_pin

TEST_PIN = "AegisChromium#2026"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e_vault")
    port = _free_port()
    env_file = tmp / ".env"
    env_file.write_text(
        f"STORAGE_DIR={tmp / 'vault'}\n"
        f"RP_ID=127.0.0.1\n"
        f"RP_ORIGINS=http://127.0.0.1:{port},http://localhost:{port}\n"
        f"SECURE_COOKIES=false\n",
        encoding="utf-8",
    )
    os.environ["STORAGE_DIR"] = str(tmp / "vault")
    settings = load_and_bootstrap_settings(env_file=env_file)
    app = create_app(settings=settings)
    with db_session(settings) as conn:
        conn.execute("UPDATE owner_config SET pin_hash = ? WHERE id = 1", (hash_pin(TEST_PIN),))

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "Uvicorn test server failed to start"

    yield f"http://127.0.0.1:{port}", settings, tmp

    server.should_exit = True
    thread.join(timeout=5)


class CDPClient:
    """Minimal Chrome DevTools Protocol client over websockets."""

    def __init__(self, ws):
        self.ws = ws
        self.seq = 0
        self.events = []

    async def call(self, method: str, params: dict | None = None):
        self.seq += 1
        cmd_id = self.seq
        await self.ws.send(json.dumps({"id": cmd_id, "method": method, "params": params or {}}))
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=15.0)
            msg = json.loads(raw)
            if msg.get("id") == cmd_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error {method}: {msg['error']}")
                return msg.get("result", {})
            self.events.append(msg)

    async def eval_js(self, expr: str):
        res = await self.call(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    async def wait_for(self, js_predicate: str, timeout: float = 8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            val = await self.eval_js(js_predicate)
            if val:
                return val
            await asyncio.sleep(0.1)
        raise TimeoutError(f"Timed out waiting for: {js_predicate}")


async def _run_browser_e2e(base_url: str, settings, profile_dir: Path):
    import os

    cdp_port = _free_port()
    env = os.environ.copy()
    env["XDG_CONFIG_HOME"] = str(profile_dir.parent / "xdg_cfg")
    env["XDG_CACHE_HOME"] = str(profile_dir.parent / "xdg_cache")
    proc = subprocess.Popen(
        [
            "/usr/bin/chromium",
            "--headless",
            "--no-sandbox",
            "--no-zygote",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-crash-reporter",
            "--remote-allow-origins=*",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={profile_dir}",
            "about:blank",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ws_url = None
        for _ in range(100):
            try:
                r = httpx.get(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1.0)
                targets = [t for t in r.json() if t.get("type") == "page"]
                if targets:
                    ws_url = targets[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                await asyncio.sleep(0.1)
        assert ws_url, "Chromium CDP target did not start"

        async with websockets.connect(ws_url, max_size=10 * 1024 * 1024) as ws:
            cdp = CDPClient(ws)
            await cdp.call("Page.enable")
            await cdp.call("Runtime.enable")
            await cdp.call("Network.enable")

            # 1. Navigate to base_url and inspect HTTP 502 decoy
            await cdp.call("Page.navigate", {"url": base_url})
            await cdp.wait_for("document.querySelectorAll('#tile-grid button').length === 36")

            doc_responses = [
                e["params"]["response"]
                for e in cdp.events
                if e.get("method") == "Network.responseReceived"
                and e["params"]["response"]["url"].rstrip("/") == base_url.rstrip("/")
            ]
            assert doc_responses and doc_responses[0]["status"] == 502

            html = await cdp.eval_js("document.documentElement.outerHTML")
            assert "502 — Bad Gateway" in html
            assert "Press &amp; Copy Studio" not in html

            api_probe = await cdp.eval_js("(async () => (await fetch('/api/vault/health/system')).status)()")
            assert api_probe == 502

            # 2. Extract challengeId and opposite tiles
            cid = await cdp.eval_js(
                """(() => {
                    const img = document.querySelector('#tile-grid img');
                    const m = img.src.match(/\\/decoy\\/tile\\/([^/]+)\\//);
                    return m ? decodeURIComponent(m[1]) : null;
                })()"""
            )
            assert cid
            with db_session(settings) as conn:
                row = conn.execute("SELECT target_slots_json FROM decoy_challenges WHERE id = ?", (cid,)).fetchone()
                targets = set(json.loads(row["target_slots_json"]))
            opposite = sorted(set(range(36)) - targets)

            # 3. Click opposite tiles -> Verify -> banner -> Retake
            for slot in opposite:
                await cdp.eval_js(f"document.querySelector('#tile-grid button[data-slot=\"{slot}\"]').click()")
            await cdp.eval_js("document.getElementById('btn-verify').click()")
            await cdp.wait_for("document.getElementById('error-banner').classList.contains('show')")

            await cdp.eval_js("document.getElementById('btn-retake').click()")
            await cdp.wait_for("Boolean(document.getElementById('pin-unlock-form'))")

            # 4. Unlock via Owner PIN
            await cdp.eval_js(f"document.getElementById('pin-input').value = {json.dumps(TEST_PIN)};")
            await cdp.eval_js("document.getElementById('pin-unlock-form').dispatchEvent(new Event('submit', {cancelable: true, bubbles: true}))")
            await cdp.wait_for("document.body?.dataset?.aegisReady === '1'")
            assert await cdp.eval_js("document.getElementById('view-title')?.textContent") == "Command Overview"

            # 5. Create a Press Release in Press & Copy Studio
            await cdp.eval_js("document.querySelector('.nav-btn[data-view=\"contents\"]').click()")
            await cdp.wait_for("Boolean(document.getElementById('c-title'))")
            await cdp.eval_js("document.getElementById('c-title').value = 'Chromium E2E Release';")
            await cdp.eval_js("document.getElementById('c-body').value = '## Live Browser Verified';")
            await cdp.eval_js("document.getElementById('btn-save-content').click()")
            await cdp.wait_for("document.getElementById('contents-list')?.textContent.includes('Chromium E2E Release')")

            # 6. Dual Health Hub: water + meal + System Diagnostics
            await cdp.eval_js("document.querySelector('.nav-btn[data-view=\"health\"]').click()")
            await cdp.wait_for("Boolean(document.getElementById('btn-water-250'))")
            await cdp.eval_js("document.getElementById('btn-water-250').click()")
            await cdp.wait_for("document.getElementById('health-tab-body')?.textContent.includes('250 /')")
            await cdp.eval_js("document.getElementById('meal-title').value = 'Avocado quinoa bowl';")
            await cdp.eval_js("document.querySelector('#meal-form button[type=\"submit\"]').click()")
            try:
                await cdp.wait_for("document.getElementById('meals-list')?.textContent.includes('Avocado quinoa bowl')")
            except TimeoutError:
                dbg = await cdp.eval_js("({meals: document.getElementById('meals-list')?.innerHTML, toasts: document.getElementById('toast-stack')?.innerHTML, net: navigator.onLine})")
                raise AssertionError(f"Meal did not appear: {dbg}")

            await cdp.eval_js("document.getElementById('tab-system').click()")
            await cdp.wait_for("document.getElementById('health-tab-body')?.textContent.includes('SQLite Integrity')")

            # 7. Trigger Panic Cloak via Esc twice
            for _ in range(2):
                await cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
                await cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
                await asyncio.sleep(0.08)

            await cdp.wait_for("Boolean(document.getElementById('tile-grid'))")
            cloaked_html = await cdp.eval_js("document.documentElement.outerHTML")
            assert "502 — Bad Gateway" in cloaked_html

            post_probe = await cdp.eval_js("(async () => (await fetch('/api/vault/contents')).status)()")
            assert post_probe == 502
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_full_browser_stealth_escape_workspace_and_panic_cloak(live_server):
    base_url, settings, tmp_dir = live_server
    asyncio.run(_run_browser_e2e(base_url, settings, tmp_dir / "chromium_profile"))
