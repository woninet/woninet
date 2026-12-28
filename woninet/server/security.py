"""Access control for the web dashboard."""

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from anyio import CapacityLimiter
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from woninet.auth.store import AuthStore, User

LOGIN_PATH = "/login"
# Everything the login page needs. All other paths require a session.
PUBLIC_PATHS = frozenset(
    {
        LOGIN_PATH,
        "/static/css/login.css",
        "/static/fonts/InterVariable.woff2",
        "/static/img/favicon.ico",
    }
)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

DEFAULT_IDLE_MINUTES = 30
# Each password check needs a lot of memory and CPU.
MAX_PARALLEL_LOGINS = 2
DEFAULT_MAX_HOURS = 12


@dataclass(frozen=True)
class AuthSettings:
    """The account database and how long a login lasts."""

    store: AuthStore
    idle_seconds: int = DEFAULT_IDLE_MINUTES * 60
    max_seconds: int = DEFAULT_MAX_HOURS * 3600
    # Logins wait here without occupying the threads that other requests use.
    login_limiter: CapacityLimiter = field(
        default_factory=lambda: CapacityLimiter(MAX_PARALLEL_LOGINS)
    )


def session_cookie_name(request: Request) -> str:
    """Return the cookie name. Over TLS the browser pins it to this host."""
    prefix = "__Host-" if request.url.scheme == "https" else ""
    return f"{prefix}woninet_session"


def browser_cookie_name(request: Request) -> str:
    """Return the name of the cookie that marks a known browser."""
    prefix = "__Host-" if request.url.scheme == "https" else ""
    return f"{prefix}woninet_browser"


def session_token(request: Request) -> str:
    """Return the session token of a request, or an empty string."""
    return request.cookies.get(session_cookie_name(request), "")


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
    # Pages and data must not stay readable from the cache after logout.
    if not path.startswith("/static/"):
        headers["Cache-Control"] = "no-store"
    return headers


def is_user_activity(method: str, path: str) -> bool:
    """
    Return whether a request shows that someone is using the dashboard.

    The pages poll the API with GET requests, which must not keep an unattended
    tab logged in. Opening a page and changing something count. `activity.js`
    reports mouse and keyboard use with a POST request.
    """
    if method not in SAFE_METHODS:
        return True
    return not path.startswith(("/api/", "/static/"))


async def find_user(request: Request, auth: AuthSettings, path: str) -> User | None:
    """Return the logged-in user of a request."""
    token = session_token(request)
    if not token:
        return None
    return await run_in_threadpool(
        auth.store.get_session_user,
        token,
        auth.idle_seconds,
        auth.max_seconds,
        is_user_activity(request.method, path),
    )


def require_login(request: Request, path: str) -> JSONResponse | RedirectResponse:
    """Send a browser to the login page and answer other clients with 401."""
    wants_page = "text/html" in request.headers.get("accept", "")
    if request.method == "GET" and wants_page and not path.startswith("/api/"):
        return RedirectResponse(LOGIN_PATH, status_code=303)
    return JSONResponse({"detail": "Authentication required"}, status_code=401)


def install_security(app: FastAPI) -> None:
    """Protect every route, including static files and API documentation."""

    async def check(request: Request, call_next):
        state = request.app.state
        # The routed path. `request.url.path` also depends on the Host header.
        path = request.scope["path"]
        allowed_hosts = getattr(state, "allowed_hosts", LOOPBACK_HOSTS)

        # Rejecting unknown host names defeats DNS rebinding.
        if host_name(request.headers.get("host", "")) not in allowed_hosts:
            return JSONResponse({"detail": "Unknown host"}, status_code=400)

        # Checked for the login form too, so another site cannot log a browser in.
        if request.method not in SAFE_METHODS and is_cross_origin(request):
            return JSONResponse({"detail": "Cross-origin request"}, status_code=403)

        request.state.user = None
        if path not in PUBLIC_PATHS:
            # Fail closed: without an account database, nothing is served.
            auth = getattr(state, "auth", None)
            user = await find_user(request, auth, path) if auth else None
            if user is None:
                return require_login(request, path)
            request.state.user = user

        return await call_next(request)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        response = await check(request, call_next)
        response.headers.update(security_headers(request.scope["path"]))
        return response
