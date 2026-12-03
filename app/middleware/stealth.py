"""Stealth gatekeeping middleware returning 502 decoy for unauthenticated vault/asset probes."""

from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.db import db_session
from app.routes.decoy import SESSION_COOKIE_NAME, decoy_response_for_request
from app.services.auth import ensure_dev_session
from app.services.security import apply_security_headers, validate_session_cookie

PROTECTED_PREFIXES = ("/api/vault", "/vault-assets", "/storage")
STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class StealthVaultMiddleware(BaseHTTPMiddleware):
    """Enforce session authentication on all vault & asset routes, masking unauthenticated probes as 502."""

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        settings = request.app.state.settings
        dev_cookie_token: str | None = None

        if any(path.startswith(prefix) for prefix in PROTECTED_PREFIXES):
            raw_session = request.cookies.get(SESSION_COOKIE_NAME)
            with db_session(settings) as conn:
                session = validate_session_cookie(conn, settings, raw_session, touch=True)
                if session is None and settings.STEALTH_DISABLED:
                    dev_cookie_token, _csrf, session = ensure_dev_session(conn, settings)

            if session is None:
                return decoy_response_for_request(request, status_code=502)

            if path.startswith("/api/vault") and request.method in STATE_CHANGING_METHODS:
                csrf_header = request.headers.get("x-csrf-token", "")
                if not csrf_header or csrf_header != session["csrf_token"]:
                    resp = JSONResponse({"detail": "Invalid CSRF token"}, status_code=403)
                    apply_security_headers(resp.headers)
                    return resp

            request.state.session = dict(session)

        response = await call_next(request)
        if dev_cookie_token is not None:
            response.set_cookie(
                key=SESSION_COOKIE_NAME,
                value=dev_cookie_token,
                max_age=43200,
                httponly=True,
                samesite="strict",
                secure=settings.SECURE_COOKIES,
                path="/",
            )
        apply_security_headers(response.headers)
        return response
