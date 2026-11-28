"""Access control for the web dashboard."""

import base64
import secrets
import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

DASHBOARD_USER = "admin"
MIN_PASSWORD_LENGTH = 12
MAX_FAILURES = 10
FAILURE_WINDOW_SECONDS = 60


class LoginThrottle:
    """Block a client address after repeated failed logins."""

    def __init__(self) -> None:
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def is_blocked(self, client: str) -> bool:
        failures = self._failures[client]
        cutoff = time.monotonic() - FAILURE_WINDOW_SECONDS
        while failures and failures[0] < cutoff:
            failures.popleft()
        return len(failures) >= MAX_FAILURES

    def record_failure(self, client: str) -> None:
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


def install_security(app: FastAPI) -> None:
    """Protect every route, including static files and API documentation."""
    app.state.login_throttle = LoginThrottle()

    @app.middleware("http")
    async def protect(request: Request, call_next):
        state = request.app.state
        # Fail closed: with no password configured, nothing is served.
        password = getattr(state, "dashboard_password", None)
        client = request.client.host if request.client else "unknown"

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

        return await call_next(request)
