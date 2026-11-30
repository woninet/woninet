"""Access control for the web dashboard."""

import base64
import secrets
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

DASHBOARD_USER = "admin"
MIN_PASSWORD_LENGTH = 12
MAX_FAILURES = 10
FAILURE_WINDOW_SECONDS = 60
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class LoginThrottle:
    """Block a client address after repeated failed logins."""

    def __init__(self) -> None:
        """Initialize the per-client failed-login history."""
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def is_blocked(self, client: str) -> bool:
        """Return whether a client has exceeded the failed-login limit."""
        failures = self._failures[client]
        cutoff = time.monotonic() - FAILURE_WINDOW_SECONDS
        while failures and failures[0] < cutoff:
            failures.popleft()
        return len(failures) >= MAX_FAILURES

    def record_failure(self, client: str) -> None:
        """Record a failed login for a client address."""
        self._failures[client].append(time.monotonic())


def is_authorized(header: str, password: str) -> bool:
    """Check an HTTP Basic `Authorization` header in constant time."""
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        supplied = base64.b64decode(encoded, validate=True)
    except ValueError:
        return False
    expected = f"{DASHBOARD_USER}:{password}".encode()
    return secrets.compare_digest(supplied, expected)


def host_name(host_header: str) -> str | None:
    """Return the host name of a `Host` header, without the port."""
    try:
        return urlsplit(f"//{host_header}").hostname
    except ValueError:
        return None


def is_cross_origin(request: Request) -> bool:
    """Return whether a browser sent this request from another site."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        return True
    origin = request.headers.get("origin")
    own_origin = f"{request.url.scheme}://{request.headers.get('host')}"
    return origin is not None and origin != own_origin


def security_headers(path: str) -> dict[str, str]:
    """Return the browser protection headers for a response."""
    # The bundled Swagger page at /docs relies on one inline script.
    script_src = "'self' 'unsafe-inline'" if path == "/docs" else "'self'"
    policy = (
        "default-src 'self'; "
        f"script-src {script_src}; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com "
        "https://cdnjs.cloudflare.com; "
        "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
        "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )
    headers = {
        "Content-Security-Policy": policy,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "same-origin",
    }
    if path.startswith("/api/"):
        headers["Cache-Control"] = "no-store"
    return headers


def install_security(app: FastAPI) -> None:
    """Protect every route, including static files and API documentation."""
    app.state.login_throttle = LoginThrottle()

    async def check(request: Request, call_next):
        state = request.app.state
        # Fail closed: with no password configured, nothing is served.
        password = getattr(state, "dashboard_password", None)
        client = request.client.host if request.client else "unknown"
        allowed_hosts = getattr(state, "allowed_hosts", LOOPBACK_HOSTS)

        # Rejecting unknown host names defeats DNS rebinding.
        if host_name(request.headers.get("host", "")) not in allowed_hosts:
            return JSONResponse({"detail": "Unknown host"}, status_code=400)

        if state.login_throttle.is_blocked(client):
            return JSONResponse({"detail": "Too many failed logins"}, status_code=429)

        header = request.headers.get("authorization", "")
        if not password or not is_authorized(header, password):
            if header:
                state.login_throttle.record_failure(client)
            return JSONResponse(
                {"detail": "Authentication required"},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="woninet", charset="UTF-8"'},
            )

        # Browsers attach saved credentials automatically, so also check origin.
        if request.method not in SAFE_METHODS and is_cross_origin(request):
            return JSONResponse({"detail": "Cross-origin request"}, status_code=403)

        return await call_next(request)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        response = await check(request, call_next)
        response.headers.update(security_headers(request.url.path))
        return response
