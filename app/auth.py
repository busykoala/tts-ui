"""Password sessions and the small public surface of the application."""

import hashlib
import hmac
import os
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from html import escape
from urllib.parse import parse_qs, urlsplit

from fastapi import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

PUBLIC_ASSETS = {
    "/static/style.css",
    "/static/fonts/ibm-plex-sans-latin.woff2",
    "/static/fonts/source-serif-4-latin.woff2",
}
PUBLIC_PATHS = PUBLIC_ASSETS | {"/login", "/source", "/healthz", "/readyz"}


@dataclass(frozen=True)
class AuthConfig:
    password: str
    signing_key: str
    origin: str
    secure: bool
    source_url: str

    @classmethod
    def from_env(cls):
        password = os.environ.get("PASSWORD", "")
        secret = os.environ.get("SESSION_SECRET", "")
        if not password or len(secret) < 32:
            raise RuntimeError(
                "Set PASSWORD and a SESSION_SECRET of at least 32 characters"
            )
        origin = os.getenv("APP_ORIGIN", "http://127.0.0.1:8765").rstrip("/")
        parsed = urlsplit(origin)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
        ):
            raise RuntimeError("APP_ORIGIN must be an HTTP(S) origin without a path")
        revision = os.getenv("APP_REVISION", "main")
        if not re.fullmatch(r"[a-f0-9]{40}|main", revision):
            raise RuntimeError("APP_REVISION must be a commit SHA")
        return cls(
            password,
            hmac.new(secret.encode(), password.encode(), hashlib.sha256).hexdigest(),
            origin,
            parsed.scheme == "https",
            f"https://github.com/busykoala/tts-ui/tree/{revision}",
        )


class LoginLimiter:
    """Bounded, process-local counters; the deployment intentionally has one worker."""

    def __init__(self):
        self.clients = OrderedDict()
        self.failures = deque(maxlen=100)

    def retry_after(self, client: str) -> int:
        now = time.monotonic()
        for failures in (self.failures, *self.clients.values()):
            while failures and failures[0] <= now - 300:
                failures.popleft()
        self.clients = OrderedDict((k, v) for k, v in self.clients.items() if v)
        failures = self.clients.get(client, ())
        until = []
        if len(failures) >= 10:
            until.append(failures[0] + 300)
        if len(self.failures) >= 100:
            until.append(self.failures[0] + 300)
        return max(1, int(max(until) - now) + 1) if until else 0

    def fail(self, client: str):
        now = time.monotonic()
        self.failures.append(now)
        self.clients.setdefault(client, deque(maxlen=10)).append(now)
        self.clients.move_to_end(client)
        while len(self.clients) > 1000:
            self.clients.popitem(last=False)


class AccessMiddleware:
    def __init__(self, app, config: AuthConfig):
        self.app, self.config = app, config

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        path = request.url.path
        response = None
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.headers.get("origin") != self.config.origin:
                response = JSONResponse({"detail": "Ungültiger Anfrageursprung."}, 403)
        if (
            response is None
            and path not in PUBLIC_PATHS
            and not request.session.get("authenticated")
        ):
            if path.startswith("/api/"):
                response = JSONResponse({"detail": "Bitte erneut anmelden."}, 401)
            else:
                response = RedirectResponse("/login", status_code=303)

        async def secure_send(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"referrer-policy", b"same-origin"),
                        (
                            b"content-security-policy",
                            b"default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; media-src 'self' blob:; connect-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
                        ),
                        (
                            b"permissions-policy",
                            b"camera=(), microphone=(), geolocation=()",
                        ),
                    ]
                )
                if path not in PUBLIC_ASSETS:
                    headers = [
                        (k, v) for k, v in headers if k.lower() != b"cache-control"
                    ]
                    headers.append((b"cache-control", b"private, no-store"))
                if self.config.secure:
                    headers.append((b"strict-transport-security", b"max-age=31536000"))
                message["headers"] = headers
            await send(message)

        await (response if response is not None else self.app)(
            scope, receive, secure_send
        )


def login_page(template: str, error: str = "", status: int = 200, retry: int = 0):
    page = template.replace("{{ERROR}}", escape(error)).replace(
        "{{ERROR_HIDDEN}}", "" if error else "hidden"
    )
    return HTMLResponse(
        page, status_code=status, headers={"Retry-After": str(retry)} if retry else None
    )


async def login(
    request: Request, config: AuthConfig, limiter: LoginLimiter, template: str
):
    client = request.client.host if request.client else "unknown"
    retry = limiter.retry_after(client)
    if retry:
        return login_page(
            template,
            "Zu viele Versuche. Bitte in einigen Minuten erneut versuchen.",
            429,
            retry,
        )
    if (
        request.headers.get("content-type", "").split(";")[0]
        != "application/x-www-form-urlencoded"
    ):
        return login_page(template, "Bitte das Anmeldeformular verwenden.", 400)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 4096:
            limiter.fail(client)
            return login_page(template, "Das Passwort stimmt nicht.", 401)
    try:
        password = parse_qs(body.decode(), max_num_fields=2).get("password", [""])[0]
    except (UnicodeError, ValueError):
        return login_page(template, "Bitte das Anmeldeformular verwenden.", 400)
    if not hmac.compare_digest(password.encode(), config.password.encode()):
        limiter.fail(client)
        return login_page(template, "Das Passwort stimmt nicht.", 401)
    request.session.clear()
    request.session["authenticated"] = True
    return RedirectResponse("/", status_code=303)
