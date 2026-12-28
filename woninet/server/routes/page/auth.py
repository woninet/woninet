"""Login, logout and the report of user activity."""

from logging import getLogger
from urllib.parse import parse_qs

from anyio import to_thread
from fastapi import APIRouter, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from woninet.auth.passwords import hash_password, needs_rehash, verify_password
from woninet.auth.throttle import LoginThrottle
from woninet.server.dependencies import get_static_path
from woninet.server.security import (
    LOGIN_PATH,
    AuthSettings,
    browser_cookie_name,
    find_user,
    session_cookie_name,
    session_token,
)

router = APIRouter(tags=["auth"])
templates = Jinja2Templates(directory=get_static_path()[0])
core_logger = getLogger("core")

# Far above a valid user name and password, so only abuse reaches it.
MAX_FORM_BYTES = 4096
MAX_USERNAME_LENGTH = 64
# Further logins are turned away instead of piling up.
MAX_WAITING_LOGINS = 16
BROWSER_COOKIE_SECONDS = 180 * 24 * 3600


def login_page(
    request: Request, error: str | None = None, status_code: int = 200
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": error},
        status_code=status_code,
    )


async def read_credentials(request: Request) -> tuple[str, str] | None:
    """Read the form without ever buffering more than `MAX_FORM_BYTES`."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            return None
    fields = parse_qs(body.decode("utf-8", errors="replace"))
    username = fields.get("username", [""])[0].strip()
    password = fields.get("password", [""])[0]
    if not password or not 0 < len(username) <= MAX_USERNAME_LENGTH:
        return None
    return username, password


def find_account(auth: AuthSettings, username: str, browser_token: str):
    """Return the account and, if this browser has used it before, its key."""
    found = auth.store.get_credentials(username)
    if found is None:
        return None, None
    return found, auth.store.known_browser_key(found[0].id, browser_token)


def log_in(auth: AuthSettings, found, password: str) -> tuple[str, str] | None:
    """Return new session and browser tokens if the password is correct."""
    user, password_hash = found if found else (None, None)
    if not verify_password(password_hash, password):
        return None
    if needs_rehash(password_hash):
        new_hash = hash_password(password)
        auth.store.update_password_hash(user.id, password_hash, new_hash)
        password_hash = new_hash
    auth.store.delete_expired_sessions(auth.idle_seconds, auth.max_seconds)
    token = auth.store.create_session(user.id, password_hash)
    if token is None:
        return None
    return token, auth.store.add_known_browser(user.id)


def set_cookie(
    response: Response, request: Request, name: str, value: str, max_age: int
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=request.url.scheme == "https",
        httponly=True,
        samesite="strict",
    )


@router.get(LOGIN_PATH, response_class=HTMLResponse)
async def show_login(request: Request):
    auth = getattr(request.app.state, "auth", None)
    if auth and await find_user(request, auth, LOGIN_PATH):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return login_page(request)


@router.post(LOGIN_PATH)
async def submit_login(request: Request):
    auth = getattr(request.app.state, "auth", None)
    if auth is None:
        return login_page(request, "Login is not available.", 503)

    credentials = await read_credentials(request)
    if credentials is None:
        return login_page(request, "Enter your user name and password.", 400)

    username, password = credentials
    client = request.client.host if request.client else "unknown"
    throttle: LoginThrottle = request.app.state.login_throttle

    if auth.login_limiter.statistics().tasks_waiting >= MAX_WAITING_LOGINS:
        return login_page(request, "The server is busy. Try again shortly.", 503)

    browser_token = request.cookies.get(browser_cookie_name(request), "")
    found, browser_key = await run_in_threadpool(
        find_account, auth, username, browser_token
    )
    throttle_key = browser_key or client

    wait = throttle.start_attempt(
        throttle_key,
        username,
        known_account=found is not None,
        known_browser=browser_key is not None,
    )
    if wait:
        core_logger.security(f"Login throttled: user {username!r} from {client}.")
        response = login_page(
            request, f"Too many failed logins. Try again in {wait} seconds.", 429
        )
        response.headers["Retry-After"] = str(wait)
        return response

    tokens = await to_thread.run_sync(
        log_in, auth, found, password, limiter=auth.login_limiter
    )
    if tokens is None:
        core_logger.security(f"Failed login: user {username!r} from {client}.")
        return login_page(request, "Wrong user name or password.", 401)

    throttle.succeed(throttle_key, username)
    core_logger.info(f"Login: user {username!r} from {client}.")

    old_token = session_token(request)
    if old_token:
        await run_in_threadpool(auth.store.delete_session, old_token)
    if browser_token:
        await run_in_threadpool(auth.store.forget_browser, browser_token)

    # A fixed target, so the form cannot be used to redirect elsewhere.
    response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    session, browser = tokens
    set_cookie(
        response, request, session_cookie_name(request), session, auth.max_seconds
    )
    set_cookie(
        response,
        request,
        browser_cookie_name(request),
        browser,
        BROWSER_COOKIE_SECONDS,
    )
    return response


@router.post("/logout")
def log_out(request: Request):
    request.app.state.auth.store.delete_session(session_token(request))
    core_logger.info(f"Logout: user {request.state.user.username!r}.")
    response = RedirectResponse(LOGIN_PATH, status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        session_cookie_name(request),
        path="/",
        secure=request.url.scheme == "https",
        httponly=True,
        samesite="strict",
    )
    return response


@router.post("/api/auth/activity", status_code=status.HTTP_204_NO_CONTENT)
def report_activity():
    """Keep the session alive. The middleware has already restarted its idle time."""
    return Response(status_code=status.HTTP_204_NO_CONTENT)
