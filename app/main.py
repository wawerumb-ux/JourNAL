"""FastAPI application entrypoint for Project AEGIS-PR."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles

from fastapi.responses import FileResponse, JSONResponse, Response

from app.config import Settings, load_and_bootstrap_settings
from app.db import init_db
from app.middleware.stealth import StealthVaultMiddleware
from app.routes import auth, calendar, contents, decoy, documents, health, media, meta, moments
from app.services.scheduler import scheduler_loop

VAULT_ASSETS_DIR = Path(__file__).resolve().parent / "vault_assets"

ASSET_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Construct configured FastAPI app with stealth isolation and background scheduler."""
    cfg = settings or load_and_bootstrap_settings()
    init_db(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop_event = asyncio.Event()
        task = asyncio.create_task(scheduler_loop(cfg, stop_event))
        try:
            yield
        finally:
            stop_event.set()
            await task

    application = FastAPI(
        title="Gateway",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.state.settings = cfg
    application.state.vault_assets_dir = VAULT_ASSETS_DIR

    application.add_middleware(StealthVaultMiddleware)

    application.include_router(decoy.router)
    application.include_router(auth.router)
    application.include_router(contents.router)
    application.include_router(media.router)
    application.include_router(documents.router)
    application.include_router(moments.router)
    application.include_router(calendar.router)
    application.include_router(meta.router)
    application.include_router(health.router)

    @application.get("/vault-assets/{asset_name}")
    def serve_vault_asset(asset_name: str) -> FileResponse:
        """Serve authenticated-only frontend JS/CSS/SW assets."""
        target = (VAULT_ASSETS_DIR / asset_name).resolve()
        if target.parent != VAULT_ASSETS_DIR.resolve() or not target.is_file():
            raise HTTPException(status_code=404, detail="Asset not found")
        mime = ASSET_MIME.get(target.suffix.lower(), "application/octet-stream")
        headers = {}
        if asset_name == "sw.js":
            headers["Service-Worker-Allowed"] = "/vault-assets/"
        return FileResponse(path=str(target), media_type=mime, headers=headers)

    @application.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def catch_all_decoy(request: Request, full_path: str) -> Response:
        """Mask all unknown paths behind identical 502 gateway decoy."""
        settings = request.app.state.settings
        if settings.STEALTH_DISABLED:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return decoy.decoy_response_for_request(request, status_code=502)

    application.mount("/images", StaticFiles(directory="images"), name="images")

    return application


app = create_app()
