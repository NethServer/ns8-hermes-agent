#!/usr/bin/env python3

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from html import escape
from http.cookiejar import CookieJar, DefaultCookiePolicy
from urllib.parse import parse_qs, quote, urlsplit, urlunsplit

import aiohttp
import httpx
import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from itsdangerous import BadSignature, BadTimeSignature, URLSafeTimedSerializer
from ldap3 import NONE, Connection, Server
from ldap3.core.exceptions import LDAPException, LDAPInvalidCredentialsResult
from ldap3.utils.conv import escape_filter_chars
from starlette.background import BackgroundTask

SESSION_COOKIE = "hermes_dashboard_session"
SESSION_TTL_SECONDS = 8 * 60 * 60
LOGIN_PATH = "/login"
LOGOUT_PATH = "/logout"
DASHBOARD_PREFIX = "/dashboard"
NATIVE_LOGOUT_PATH = "/auth/logout"
TARGET_PATH_PATTERN = re.compile(r"^/hermes-(\d+)/?$")
DASHBOARD_CHUNK = re.compile(r"^/assets/[A-Za-z0-9_.-]+\.(?:css|js)$")
AUTHENTICATED_USER_HEADER = "X-Hermes-Authenticated-User"
HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
WEBSOCKET_HANDSHAKE_HEADERS = {
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-protocol",
    "origin",
}
LOGGER = logging.getLogger("hermes.authproxy")
# Failed form logins per client address and per username inside a sliding
# window; the next attempt above the limit is rejected before touching LDAP.
LOGIN_MAX_FAILURES = 5
LOGIN_FAILURE_WINDOW_SECONDS = 60
LOGIN_THROTTLE_MAX_KEYS = 10000


@dataclass(frozen=True)
class AgentRecord:
    agent_id: int
    agent_name: str
    allowed_user: str
    status: str
    upstream_url: str = ""
    upstream_socket: str = ""
    webapp_socket: str = ""
    webapp_url: str = ""

    @property
    def display_name(self):
        return self.agent_name or f"Agent {self.agent_id}"

    @property
    def upstream_origin(self):
        if self.upstream_url:
            return self.upstream_url.rstrip("/")
        return f"http://agent-{self.agent_id}"

    @property
    def has_upstream(self):
        return bool(self.upstream_url or self.upstream_socket)


@dataclass(frozen=True)
class RuntimeConfig:
    user_domain: str
    ldap_host: str
    ldap_port: int
    ldap_base_dn: str
    ldap_schema: str
    ldap_bind_dn: str
    ldap_bind_password: str
    session_secret: str
    agents_by_id: dict
    agents_by_user: dict


@dataclass
class BrowserSession:
    username: str
    agent_id: int
    user_domain: str
    expires: float
    interfaces: dict = field(default_factory=dict)
    sockets: set = field(default_factory=set)
    closed: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class HermesSession:
    cookies: httpx.Cookies = field(default_factory=lambda: httpx.Cookies())
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    signed_in: bool = False
    generation: int = 0


class DiscardCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False


def pooled_http_client(**kwargs):
    return httpx.AsyncClient(timeout=60.0, follow_redirects=False, cookies=CookieJar(policy=DiscardCookies()), **kwargs)


def env(name, default=""):
    return (os.getenv(name, default) or "").strip()


def env_flag(name, default=False):
    value = env(name)
    if not value:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def env_int(name, default):
    value = env(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


class LoginThrottle:
    """Sliding-window failure counter for the form login.

    Keys are opaque strings (``ip:<addr>`` and ``user:<name>``). Once a key has
    ``max_failures`` failures inside ``window_seconds`` further attempts are
    refused until the oldest failure ages out. State is process-local, which is
    enough to blunt credential stuffing against a single proxy container.
    """

    def __init__(
        self, max_failures=LOGIN_MAX_FAILURES, window_seconds=LOGIN_FAILURE_WINDOW_SECONDS, clock=time.monotonic
    ):
        self.max_failures = max(1, int(max_failures))
        self.window_seconds = max(1, int(window_seconds))
        self.clock = clock
        self._failures = {}

    def _prune(self, key, now):
        failures = self._failures.get(key)
        if failures is None:
            return None
        cutoff = now - self.window_seconds
        while failures and failures[0] <= cutoff:
            failures.popleft()
        if not failures:
            self._failures.pop(key, None)
            return None
        return failures

    def retry_after(self, keys):
        now = self.clock()
        longest_wait = 0
        for key in keys:
            failures = self._prune(key, now)
            if failures is not None and len(failures) >= self.max_failures:
                wait = int(failures[0] + self.window_seconds - now) + 1
                longest_wait = max(longest_wait, wait)
        return longest_wait

    def record_failure(self, keys):
        now = self.clock()
        for key in keys:
            failures = self._prune(key, now)
            if failures is None:
                if len(self._failures) >= LOGIN_THROTTLE_MAX_KEYS:
                    # Drop the stalest bucket so a flood of distinct keys cannot
                    # grow memory without bound.
                    oldest_key = min(self._failures, key=lambda item: self._failures[item][-1])
                    self._failures.pop(oldest_key, None)
                failures = self._failures.setdefault(key, deque())
            failures.append(now)

    def clear(self, keys):
        for key in keys:
            self._failures.pop(key, None)


LOGIN_THROTTLE = LoginThrottle(
    max_failures=env_int("AUTH_PROXY_LOGIN_MAX_FAILURES", LOGIN_MAX_FAILURES),
    window_seconds=env_int("AUTH_PROXY_LOGIN_WINDOW_SECONDS", LOGIN_FAILURE_WINDOW_SECONDS),
)


def login_throttle_keys(request, username):
    keys = [f"ip:{client_host(request)}"]
    if username:
        keys.append(f"user:{username.lower()}")
    return keys


def configure_logging():
    if LOGGER.handlers:
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    LOGGER.addHandler(handler)
    LOGGER.propagate = False

    level_name = env("AUTH_PROXY_LOG_LEVEL", "INFO").upper()
    LOGGER.setLevel(getattr(logging, level_name, logging.INFO))


configure_logging()


DEFAULT_AGENT_REGISTRY = "/app/authproxy/agents.json"


def load_agent_registry(path):
    registry_path = path or DEFAULT_AGENT_REGISTRY

    try:
        with open(registry_path, encoding="utf-8") as registry_file:
            payload = json.load(registry_file)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}, {}

    agents_by_id = {}
    agents_by_user = {}
    for raw_agent in payload.get("agents", []):
        try:
            agent_record = AgentRecord(
                agent_id=int(raw_agent["id"]),
                agent_name=str(raw_agent.get("name") or "").strip(),
                allowed_user=str(raw_agent["allowed_user"]).strip(),
                status=str(raw_agent.get("status") or "").strip().lower(),
                upstream_url=str(raw_agent.get("upstream_url") or "").rstrip("/"),
                upstream_socket=str(raw_agent.get("upstream_socket") or "").strip(),
                webapp_socket=str(raw_agent.get("webapp_socket") or "").strip(),
            )
        except (KeyError, TypeError, ValueError):
            continue

        if not agent_record.allowed_user or not agent_record.has_upstream:
            continue
        if any(
            socket and not socket.startswith("/")
            for socket in (agent_record.upstream_socket, agent_record.webapp_socket)
        ):
            continue
        if agent_record.allowed_user in agents_by_user:
            return {}, {}

        agents_by_id[agent_record.agent_id] = agent_record
        agents_by_user[agent_record.allowed_user] = agent_record

    return agents_by_id, agents_by_user


def load_config():
    ldap_port = int(env("LDAP_PORT", "389") or "389")
    agents_by_id, agents_by_user = load_agent_registry(env("AUTH_PROXY_AGENT_REGISTRY", DEFAULT_AGENT_REGISTRY))
    return RuntimeConfig(
        user_domain=env("USER_DOMAIN").lower(),
        ldap_host=env("LDAP_HOST"),
        ldap_port=ldap_port,
        ldap_base_dn=env("LDAP_BASE_DN"),
        ldap_schema=env("LDAP_SCHEMA").lower(),
        ldap_bind_dn=env("LDAP_BIND_DN"),
        ldap_bind_password=env("LDAP_BIND_PASSWORD"),
        session_secret=env("HERMES_AUTH_SESSION_SECRET"),
        agents_by_id=agents_by_id,
        agents_by_user=agents_by_user,
    )


def configuration_complete(config):
    required_values = (
        config.user_domain,
        config.ldap_host,
        config.ldap_base_dn,
        config.session_secret,
    )
    return all(required_values) and bool(config.agents_by_id)


def session_serializer(config):
    return URLSafeTimedSerializer(config.session_secret, salt="hermes-dashboard-auth")


def client_host(request):
    client = getattr(request, "client", None)
    return getattr(client, "host", "-") or "-"


def log_auth_event(event, request, agent_id="", username="", auth_method="", detail=""):
    parts = [
        f"event={event}",
        f"agent_id={agent_id or '-'}",
        f"method={getattr(request, 'method', '-')}",
        f"path={getattr(getattr(request, 'url', None), 'path', '-')}",
        f"remote={client_host(request)}",
    ]
    if username:
        parts.append(f"user={username}")
    if auth_method:
        parts.append(f"auth_method={auth_method}")
    if detail:
        parts.append(f"detail={detail}")
    LOGGER.info(" ".join(parts))


def debug_enabled():
    return env_flag("DEBUG") or env_flag("AUTH_PROXY_DEBUG")


def log_debug_event(event, request, agent_id="", detail=""):
    if not debug_enabled():
        return
    log_auth_event(event, request, agent_id=agent_id, detail=detail)


def user_search_filter(username, schema):
    escaped_username = escape_filter_chars(username)
    if "ad" in schema:
        attributes = ("sAMAccountName", "userPrincipalName", "uid")
    else:
        attributes = ("uid", "cn", "mail")

    filters = tuple(f"({attribute}={escaped_username})" for attribute in attributes)
    return f"(|{''.join(filters)})"


def ldap_server(config):
    # get_info=NONE: the schema/DSA info fetch is a wasted round trip on every
    # login; the search and bind below do not need it.
    return Server(config.ldap_host, port=config.ldap_port, use_ssl=config.ldap_port == 636, get_info=NONE)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.client = pooled_http_client()
    app.state.uds_clients = {}
    app.state.ws_clients = {}
    app.state.ws_uds_clients = {}
    app.state.browser_sessions = {}
    reaper = asyncio.create_task(expire_browser_sessions(app))
    try:
        yield
    finally:
        reaper.cancel()
        await asyncio.gather(reaper, return_exceptions=True)
        for client in app.state.uds_clients.values():
            await client.aclose()
        for client in app.state.ws_clients.values():
            await client.close()
        for client in app.state.ws_uds_clients.values():
            await client.close()
        await app.state.client.aclose()


def lookup_user_dn(username, config):
    bind_user = config.ldap_bind_dn or None
    bind_password = config.ldap_bind_password or None
    connection = Connection(
        ldap_server(config),
        user=bind_user,
        password=bind_password,
        auto_bind=True,
    )

    with connection:
        if not connection.search(
            search_base=config.ldap_base_dn,
            search_filter=user_search_filter(username, config.ldap_schema),
            attributes=[],
            size_limit=2,
        ):
            return None

        if len(connection.entries) != 1:
            return None

        return connection.entries[0].entry_dn


def authenticate_credentials(username, password, config):
    """Return True when the password binds as the looked-up user.

    Raises LDAPException when the directory cannot be reached or searched, so
    the caller can report an outage instead of a wrong password. Invalid
    credentials (including a locked account) are a plain False.
    """
    if not username or not password:
        return False

    user_dn = lookup_user_dn(username, config)
    if not user_dn:
        return False

    try:
        with Connection(
            ldap_server(config),
            user=user_dn,
            password=password,
            auto_bind=True,
            raise_exceptions=True,
        ):
            return True
    except LDAPInvalidCredentialsResult:
        return False


def target_agent_id(path):
    match = TARGET_PATH_PATTERN.fullmatch(path or "/")
    if match is None:
        return None
    return int(match.group(1))


def normalized_path(path):
    value = path or "/"
    if not value.startswith("/"):
        value = f"/{value}"
    return value


def request_path(request):
    return normalized_path(request.url.path)


def normalize_next_path(candidate, fallback="/"):
    """Only ever redirect to a same-origin path.

    Browsers turn ``/\\evil.example`` into a scheme-relative URL, and control
    characters could split headers, so anything that is not a plain absolute
    path on this host falls back to ``fallback``.
    """
    raw_value = str(candidate or fallback)
    if "\\" in raw_value or any(ord(char) < 32 or ord(char) == 127 for char in raw_value):
        return fallback
    parsed = urlsplit(raw_value)
    if parsed.scheme or parsed.netloc or raw_value.startswith("//"):
        return fallback
    value = normalized_path(raw_value)
    if value in {LOGIN_PATH, LOGOUT_PATH}:
        return fallback
    if normalized_path(parsed.path) == DASHBOARD_PREFIX + LOGIN_PATH:
        return DASHBOARD_PREFIX + "/"
    if target_agent_id(value) is not None:
        return fallback
    return value


def session_payload(username, agent_record, config):
    return {
        "allowed_user": username,
        "user_domain": config.user_domain,
        "agent_id": agent_record.agent_id,
    }


def read_session(request, config):
    cookie_value = request.cookies.get(SESSION_COOKIE)
    if not cookie_value or not config.session_secret:
        return None

    browser = None
    if env("AUTH_PROXY_PUBLIC_HOST"):
        browser = request.app.state.browser_sessions.get(cookie_value)
        if browser is None or browser.expires <= time.monotonic():
            return None
        payload = {"user_domain": browser.user_domain, "allowed_user": browser.username, "agent_id": browser.agent_id}
    else:
        try:
            payload = session_serializer(config).loads(cookie_value, max_age=SESSION_TTL_SECONDS)
        except (BadSignature, BadTimeSignature):
            return None

    if payload.get("user_domain") != config.user_domain:
        return None

    username = payload.get("allowed_user")
    agent_record = config.agents_by_id.get(payload.get("agent_id"))
    if agent_record is None or agent_record.allowed_user != username or agent_record.status != "start":
        return None

    return {
        "username": username,
        "agent": agent_record,
        **({"browser": browser} if browser is not None else {}),
    }


def find_assigned_agent(config, username):
    return config.agents_by_user.get((username or "").strip())


def login_target_agent(config, username, explicit_agent_id=None):
    agent_record = find_assigned_agent(config, username)
    if agent_record is None:
        return None
    if explicit_agent_id is not None and agent_record.agent_id != explicit_agent_id:
        return None
    if agent_record.status != "start":
        return None
    return agent_record


def configuration_required_response():
    html = """<!doctype html>
<html lang=\"en\">
  <head>
    <meta charset=\"utf-8\" />
    <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
    <title>Hermes dashboard access requires configuration</title>
    <style>
      body {
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        padding: 2rem;
        background: #f4efe5;
        color: #1f2933;
        font-family: \"IBM Plex Sans\", sans-serif;
      }
      main {
        max-width: 40rem;
        background: rgba(255, 255, 255, 0.88);
        border: 1px solid rgba(31, 41, 51, 0.12);
        border-radius: 1rem;
        padding: 2rem;
        box-shadow: 0 1.5rem 3rem rgba(31, 41, 51, 0.12);
      }
      h1 { margin-top: 0; font-size: 1.75rem; }
      p { line-height: 1.6; }
      code { font-family: \"IBM Plex Mono\", monospace; }
    </style>
  </head>
  <body>
    <main>
      <h1>Dashboard access is not configured</h1>
      <p>The shared auth service is published, but dashboard authentication is still missing required settings.</p>
      <p>Select a shared <code>user_domain</code> and one unique <code>allowed_user</code> per agent in the module settings, then save the configuration to enable access.</p>
    </main>
  </body>
</html>
"""
    return HTMLResponse(html, status_code=503, headers={"Cache-Control": "no-store"})


def login_form_response(
    config,
    request,
    error_message="",
    username="",
    explicit_agent_id=None,
    next_path="/",
    status_code=None,
    extra_headers=None,
):
    target_record = config.agents_by_id.get(explicit_agent_id) if explicit_agent_id is not None else None
    title = target_record.display_name if target_record is not None else "Hermes dashboard login"
    heading = (
        f"Sign in to {target_record.display_name}" if target_record is not None else "Sign in to your Hermes dashboard"
    )
    helper = (
        f"Authenticate to access {target_record.display_name}."
        if target_record is not None
        else "Authenticate with your assigned account to access the dashboard routed to your session."
    )
    error_html = f'<p class="error">{escape(error_message)}</p>' if error_message else ""
    action_path = request_path(request) if explicit_agent_id is not None else LOGIN_PATH
    html = f"""<!doctype html>
<html lang=\"en\">
  <head>
    <meta charset=\"utf-8\" />
    <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
    <title>{escape(title)}</title>
    <style>
      body {{
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        padding: 2rem;
        background:
          radial-gradient(circle at top left, rgba(207, 177, 135, 0.28), transparent 34%),
          linear-gradient(145deg, #efe6d7 0%, #f8f4ed 48%, #e4ddd0 100%);
        color: #1f2933;
        font-family: \"IBM Plex Sans\", sans-serif;
      }}
      main {{
        width: min(100%, 28rem);
        background: rgba(255, 255, 255, 0.92);
        border: 1px solid rgba(31, 41, 51, 0.12);
        border-radius: 1.25rem;
        padding: 2rem;
        box-shadow: 0 1.5rem 3rem rgba(31, 41, 51, 0.12);
      }}
      h1 {{ margin: 0 0 0.75rem; font-size: 1.75rem; }}
      p {{ line-height: 1.6; margin: 0 0 1rem; }}
      label {{ display: block; margin-top: 1rem; font-weight: 600; }}
      input {{
        width: 100%;
        box-sizing: border-box;
        margin-top: 0.35rem;
        padding: 0.8rem 0.95rem;
        border-radius: 0.75rem;
        border: 1px solid rgba(31, 41, 51, 0.18);
        font: inherit;
      }}
      button {{
        margin-top: 1.25rem;
        width: 100%;
        padding: 0.9rem 1rem;
        border: 0;
        border-radius: 999px;
        background: #205493;
        color: #fff;
        font: inherit;
        font-weight: 600;
        cursor: pointer;
      }}
      .error {{
        margin-top: 1rem;
        padding: 0.85rem 1rem;
        border-radius: 0.75rem;
        background: rgba(176, 18, 18, 0.08);
        color: #7f1d1d;
      }}
      .meta {{ color: #52606d; font-size: 0.95rem; }}
    </style>
  </head>
  <body>
    <main>
      <h1>{escape(heading)}</h1>
      <p>{escape(helper)}</p>
      {error_html}
      <form method=\"post\" action=\"{escape(action_path)}\">
        <input type=\"hidden\" name=\"next\" value=\"{escape(next_path)}\" />
        <label for=\"username\">Username</label>
        <input id=\"username\" name=\"username\" type=\"text\" autocomplete=\"username\" value=\"{escape(username)}\" required />
        <label for=\"password\">Password</label>
        <input id=\"password\" name=\"password\" type=\"password\" autocomplete=\"current-password\" required />
        <button type=\"submit\">Sign in</button>
      </form>
      <p class=\"meta\">Requests are routed to the dashboard assigned to the authenticated session.</p>
    </main>
  </body>
</html>
"""
    if status_code is None:
        status_code = 401 if error_message else 200
    headers = {"Cache-Control": "no-store"}
    if extra_headers:
        headers.update(extra_headers)
    return HTMLResponse(html, status_code=status_code, headers=headers)


def status_page_response(session_data, current_path):
    agent_record = session_data["agent"]
    helper = "Your session will proxy dashboard requests on this host to the assigned agent."
    current_target = target_agent_id(current_path)
    if current_target is not None and current_target != agent_record.agent_id:
        helper = f"Your active session is assigned to {agent_record.display_name}; this page only manages that session."
    html = f"""<!doctype html>
<html lang=\"en\">
  <head>
    <meta charset=\"utf-8\" />
    <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
    <title>{escape(agent_record.display_name)} session</title>
    <style>
      body {{
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        padding: 2rem;
        background: linear-gradient(160deg, #f3efe8 0%, #e8e0d2 100%);
        color: #1f2933;
        font-family: \"IBM Plex Sans\", sans-serif;
      }}
      main {{
        width: min(100%, 28rem);
        background: rgba(255, 255, 255, 0.92);
        border: 1px solid rgba(31, 41, 51, 0.12);
        border-radius: 1.25rem;
        padding: 2rem;
        box-shadow: 0 1.5rem 3rem rgba(31, 41, 51, 0.12);
      }}
      h1 {{ margin-top: 0; font-size: 1.7rem; }}
      p {{ line-height: 1.6; }}
      .actions {{ display: flex; gap: 0.75rem; margin-top: 1.5rem; }}
      a, button {{
        flex: 1 1 auto;
        text-align: center;
        padding: 0.9rem 1rem;
        border-radius: 999px;
        font: inherit;
        font-weight: 600;
        text-decoration: none;
      }}
      a {{ background: #205493; color: #fff; }}
      button {{ border: 0; background: #9f2d20; color: #fff; cursor: pointer; }}
      form {{ flex: 1 1 auto; margin: 0; }}
      code {{ font-family: \"IBM Plex Mono\", monospace; }}
    </style>
  </head>
  <body>
    <main>
      <h1>Signed in to {escape(agent_record.display_name)}</h1>
      <p>Authenticated as <code>{escape(session_data["username"])}</code>.</p>
      <p>{escape(helper)}</p>
      <div class=\"actions\">
        <a href=\"/\">Open webapp</a>
        <a href=\"/dashboard/\">Open dashboard</a>
        <form method=\"post\" action=\"{LOGOUT_PATH}\">
          <input type=\"hidden\" name=\"return_to\" value=\"{escape(current_path)}\" />
          <button type=\"submit\">Log out</button>
        </form>
      </div>
    </main>
  </body>
</html>
"""
    return HTMLResponse(html, status_code=200, headers={"Cache-Control": "no-store"})


def unauthorized_response():
    return PlainTextResponse(
        "Dashboard authentication required.",
        status_code=401,
        headers={"Cache-Control": "no-store"},
    )


def upstream_unavailable_response():
    return PlainTextResponse(
        "Assigned dashboard is temporarily unavailable.",
        status_code=502,
        headers={"Cache-Control": "no-store"},
    )


async def parse_form_body(request):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        return {}

    try:
        decoded_body = (await request.body()).decode("utf-8")
    except UnicodeDecodeError:
        return {}

    return {key: values[-1] if values else "" for key, values in parse_qs(decoded_body, keep_blank_values=True).items()}


def request_next_path(request):
    path = request_path(request)
    if request.url.query:
        return f"{path}?{request.url.query}"
    return path


def upstream_headers(request, authenticated_username=""):
    forwarded_headers = {}
    for name, value in request.headers.items():
        lower_name = name.lower()
        if lower_name in HOP_BY_HOP_HEADERS or lower_name in {"host", "content-length"}:
            continue
        if lower_name == "cookie":
            continue
        if lower_name == AUTHENTICATED_USER_HEADER.lower():
            continue
        forwarded_headers[name] = value

    filtered_cookies = [f"{name}={value}" for name, value in request.cookies.items() if name != SESSION_COOKIE]
    if filtered_cookies:
        forwarded_headers["Cookie"] = "; ".join(filtered_cookies)

    if authenticated_username:
        forwarded_headers[AUTHENTICATED_USER_HEADER] = authenticated_username

    forwarded_headers["Host"] = "127.0.0.1:9120"
    forwarded_headers["X-Forwarded-Proto"] = request.headers.get("x-forwarded-proto", "http")
    forwarded_headers["X-Forwarded-Host"] = request.headers.get("x-forwarded-host", request.headers.get("host", ""))
    forwarded_headers["X-Forwarded-For"] = client_host(request)
    return forwarded_headers


def upstream_websocket_headers(request, authenticated_username=""):
    forwarded_headers = {}
    for name, value in request.headers.items():
        lower_name = name.lower()
        if (
            lower_name in HOP_BY_HOP_HEADERS
            or lower_name in WEBSOCKET_HANDSHAKE_HEADERS
            or lower_name in {"host", "authorization", AUTHENTICATED_USER_HEADER.lower()}
        ):
            continue
        if lower_name == "cookie":
            continue
        forwarded_headers[name] = value

    filtered_cookies = [f"{name}={value}" for name, value in request.cookies.items() if name != SESSION_COOKIE]
    if filtered_cookies:
        forwarded_headers["Cookie"] = "; ".join(filtered_cookies)

    if authenticated_username:
        forwarded_headers[AUTHENTICATED_USER_HEADER] = authenticated_username

    forwarded_headers["Host"] = "127.0.0.1:9120"
    forwarded_headers["X-Forwarded-Proto"] = request.headers.get("x-forwarded-proto", "http")
    forwarded_headers["X-Forwarded-Host"] = request.headers.get("x-forwarded-host", request.headers.get("host", ""))
    forwarded_headers["X-Forwarded-For"] = client_host(request)
    return forwarded_headers


def requested_websocket_subprotocols(request):
    header_value = request.headers.get("sec-websocket-protocol", "")
    return [candidate.strip() for candidate in header_value.split(",") if candidate.strip()]


def response_headers(upstream_response, upstream_base_url, native=False):
    headers = {}
    for name, value in upstream_response.headers.items():
        lower_name = name.lower()
        if lower_name in HOP_BY_HOP_HEADERS or lower_name == "content-length":
            continue
        if native and lower_name in {"set-cookie", "cache-control", "service-worker-allowed"}:
            continue
        if lower_name == "location" and value.startswith(upstream_base_url):
            rewritten = value[len(upstream_base_url) :]
            headers[name] = rewritten or "/"
            continue
        headers[name] = value
    return headers


def upstream_request_url(agent_record, request):
    upstream_url = f"{agent_record.upstream_origin}{request.url.path}"
    if request.url.query:
        upstream_url = f"{upstream_url}?{request.url.query}"
    return upstream_url


def websocket_upstream_url(agent_record, request):
    parsed = urlsplit(upstream_request_url(agent_record, request))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, parsed.fragment))


def interface_path(path):
    if path == DASHBOARD_PREFIX or path.startswith(DASHBOARD_PREFIX + "/"):
        return DASHBOARD_PREFIX, path[len(DASHBOARD_PREFIX) :] or "/"
    return "", path


def interface_target(agent_record, path):
    prefix, path = interface_path(path)
    if prefix:
        return agent_record, prefix, path
    return (
        replace(agent_record, upstream_socket=agent_record.webapp_socket, upstream_url=agent_record.webapp_url),
        "",
        path,
    )


def valid_public_request(request, websocket=False):
    host = env("AUTH_PROXY_PUBLIC_HOST")
    origin = request.headers.get("origin")
    path = request.url.path
    return (
        request.headers.get("host", "").lower() == host
        and (origin == f"https://{host}" or (origin is None and not websocket))
        and (websocket or request.method in {"GET", "HEAD"} or request.headers.get("sec-fetch-site") != "cross-site")
        and "\\" not in path
        and not {".", ".."}.intersection(path.split("/"))
    )


def native_headers(request, prefix, *, websocket=False):
    headers = upstream_websocket_headers(request) if websocket else upstream_headers(request)
    headers = {
        name: value
        for name, value in headers.items()
        if not name.lower().startswith("x-forwarded-")
        and name.lower() not in {"authorization", "cookie", "forwarded", "x-hermes-session-token"}
    }
    host = env("AUTH_PROXY_PUBLIC_HOST")
    headers.update({"Host": host, "X-Forwarded-Host": host, "X-Forwarded-Proto": "https"})
    if prefix:
        headers["X-Forwarded-Prefix"] = prefix
    if websocket:
        headers["Origin"] = f"https://{host}"
    return headers


def upstream_interface_url(target, path, query=""):
    return str(httpx.URL(target.upstream_origin).copy_with(path=path, query=query.encode("ascii") if query else None))


def public_cookie_request(method, prefix, path):
    return httpx.Request(method, f"https://{env('AUTH_PROXY_PUBLIC_HOST')}{prefix}{quote(path)}")


def store_native_cookies(native, response, public_request):
    native.cookies.extract_cookies(
        httpx.Response(response.status_code, headers=response.headers, request=public_request)
    )


async def native_sign_in(request, target, prefix, browser):
    if browser.closed.is_set():
        return None
    native = browser.interfaces.setdefault(prefix, HermesSession())
    async with native.lock:
        if browser.closed.is_set():
            return None
        if native.signed_in:
            return native
        password = env(f"AUTH_PROXY_AGENT_PASSWORD_{target.agent_id}")
        if not password or not target.has_upstream:
            return None
        path = "/auth/password-login"
        origin = f"https://{env('AUTH_PROXY_PUBLIC_HOST')}"
        headers = native_auth_headers(prefix, origin)
        response = await upstream_client_for_agent(request, target).post(
            upstream_interface_url(target, path),
            headers=headers,
            json={"provider": "basic", "username": "ns8", "password": password},
        )
        if response.status_code != 200 or not response.headers.get_list("set-cookie"):
            log_auth_event(
                "native_sign_in_failed", request, agent_id=str(target.agent_id), detail=str(response.status_code)
            )
            return None
        store_native_cookies(native, response, public_cookie_request("POST", prefix, path))
        native.signed_in = bool(native.cookies)
        if not native.signed_in:
            return None
        native.generation += 1
        return native


async def close_browser_session(browser):
    browser.expires = 0
    browser.closed.set()
    await asyncio.gather(*(socket.close(code=1008) for socket in list(browser.sockets)), return_exceptions=True)


async def stream_while_signed_in(browser, upstream_response):
    stopped = asyncio.create_task(browser.closed.wait())
    iterator = upstream_response.aiter_raw()
    try:
        while not browser.closed.is_set():
            reading = asyncio.create_task(anext(iterator))
            try:
                await asyncio.wait({reading, stopped}, return_when=asyncio.FIRST_COMPLETED)
                if browser.closed.is_set():
                    break
                yield reading.result()
            except StopAsyncIteration:
                break
            finally:
                reading.cancel()
                await asyncio.gather(reading, return_exceptions=True)
    finally:
        stopped.cancel()
        await asyncio.gather(stopped, return_exceptions=True)
        await upstream_response.aclose()


def native_auth_headers(prefix, origin):
    host = env("AUTH_PROXY_PUBLIC_HOST")
    headers = {
        "Host": host,
        "X-Forwarded-Host": host,
        "X-Forwarded-Proto": "https",
        "Origin": origin,
        "Sec-Fetch-Site": "same-origin",
    }
    if prefix:
        headers["X-Forwarded-Prefix"] = prefix
    return headers


async def expire_browser_sessions(app):
    while True:
        await asyncio.sleep(30)
        now = time.monotonic()
        config = load_config()
        for session_id, browser in list(app.state.browser_sessions.items()):
            owner = login_target_agent(config, browser.username, browser.agent_id)
            if browser.expires <= now or owner is None or config.user_domain != browser.user_domain:
                app.state.browser_sessions.pop(session_id, None)
                await close_browser_session(browser)


def upstream_client_for_agent(request, agent_record):
    if not agent_record.upstream_socket:
        return request.app.state.client

    uds_clients = getattr(request.app.state, "uds_clients", None)
    if uds_clients is None:
        uds_clients = {}
        request.app.state.uds_clients = uds_clients

    client = uds_clients.get(agent_record.upstream_socket)
    if client is None:
        client = pooled_http_client(transport=httpx.AsyncHTTPTransport(uds=agent_record.upstream_socket))
        uds_clients[agent_record.upstream_socket] = client

    return client


def upstream_websocket_client_for_agent(request, agent_record):
    if not agent_record.upstream_socket:
        ws_clients = getattr(request.app.state, "ws_clients", None)
        if ws_clients is None:
            ws_clients = {}
            request.app.state.ws_clients = ws_clients
        client = ws_clients.get(agent_record.upstream_origin)
        if client is None:
            client = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
            ws_clients[agent_record.upstream_origin] = client
        return client

    ws_uds_clients = getattr(request.app.state, "ws_uds_clients", None)
    if ws_uds_clients is None:
        ws_uds_clients = {}
        request.app.state.ws_uds_clients = ws_uds_clients

    client = ws_uds_clients.get(agent_record.upstream_socket)
    if client is None:
        client = aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(path=agent_record.upstream_socket), cookie_jar=aiohttp.DummyCookieJar()
        )
        ws_uds_clients[agent_record.upstream_socket] = client
    return client


async def open_upstream_response(upstream_client, method, url, headers, content):
    """Send the request and return the response with its body still open."""
    upstream_request = upstream_client.build_request(method, url, headers=headers, content=content)
    return await upstream_client.send(upstream_request, stream=True)


def native_login_redirect(response, prefix):
    if response.status_code not in {302, 303, 307, 308}:
        return False
    location = response.headers.get("location", "")
    return location.partition("?")[0] == prefix + LOGIN_PATH


async def proxy_to_agent(
    agent_record, request, authenticated_username="", browser=None, dashboard_chunk=False, retry_login=True
):
    upstream_url = upstream_request_url(agent_record, request)
    assigned_agent = agent_record
    safe_request = request.method in {"GET", "HEAD"}
    fallback_to_dashboard = False
    if browser is not None:
        path = request.url.path
        if dashboard_chunk:
            path = DASHBOARD_PREFIX + path
        agent_record, prefix, path = interface_target(agent_record, path)
        upstream_url = upstream_interface_url(agent_record, path, request.url.query)
        # Some dashboard chunks use absolute URLs even under /dashboard.
        fallback_to_dashboard = (
            not prefix and safe_request and DASHBOARD_PREFIX in browser.interfaces and DASHBOARD_CHUNK.fullmatch(path)
        )
    upstream_client = upstream_client_for_agent(request, agent_record)

    log_debug_event(
        "proxy_forward",
        request,
        agent_id=str(agent_record.agent_id),
        detail="forwarding upstream",
    )

    try:
        body = await request.body()
        if browser is None:
            headers = upstream_headers(request, authenticated_username=authenticated_username)
        else:
            native = await native_sign_in(request, agent_record, prefix, browser)
            if browser.expires <= time.monotonic() or read_session(request, load_config()) is None:
                return unauthorized_response()
            if native is None:
                if fallback_to_dashboard:
                    return await proxy_to_agent(assigned_agent, request, browser=browser, dashboard_chunk=True)
                return upstream_unavailable_response()
            generation = native.generation
            public_request = public_cookie_request(request.method, prefix, path)
            native.cookies.set_cookie_header(public_request)
            headers = native_headers(request, prefix)
            if "cookie" in public_request.headers:
                headers["Cookie"] = public_request.headers["cookie"]
        upstream_response = await open_upstream_response(
            upstream_client,
            request.method,
            upstream_url,
            headers,
            body,
        )
    except httpx.RequestError as exc:
        log_auth_event(
            "proxy_failed",
            request,
            agent_id=str(agent_record.agent_id),
            detail=exc.__class__.__name__,
        )
        if fallback_to_dashboard:
            return await proxy_to_agent(assigned_agent, request, browser=browser, dashboard_chunk=True)
        return upstream_unavailable_response()

    # Stream the body through instead of buffering it: dashboards use
    # server-sent events and file downloads that would otherwise stall until
    # the upstream closed the connection or the 60 s timeout hit.
    headers = response_headers(upstream_response, agent_record.upstream_origin, native=browser is not None)
    if browser is not None:
        login_redirect = native_login_redirect(upstream_response, prefix)
        if native.generation == generation:
            if login_redirect or upstream_response.status_code == 401:
                # Another request may already have signed in since these cookies were sent.
                native.signed_in = False
                native.cookies.clear()
            elif native.signed_in:
                store_native_cookies(native, upstream_response, public_request)
        if fallback_to_dashboard and upstream_response.status_code in {404, 502, 503, 504}:
            await upstream_response.aclose()
            return await proxy_to_agent(assigned_agent, request, browser=browser, dashboard_chunk=True)
        if login_redirect:
            await upstream_response.aclose()
            if safe_request and retry_login:
                return await proxy_to_agent(
                    assigned_agent, request, browser=browser, dashboard_chunk=dashboard_chunk, retry_login=False
                )
            return upstream_unavailable_response()
        headers["Cache-Control"] = "no-store"
    return StreamingResponse(
        upstream_response.aiter_raw() if browser is None else stream_while_signed_in(browser, upstream_response),
        status_code=upstream_response.status_code,
        headers=headers,
        background=BackgroundTask(upstream_response.aclose),
    )


async def proxy_websocket_to_agent(agent_record, websocket, authenticated_username="", browser=None):
    upstream_url = websocket_upstream_url(agent_record, websocket)
    if browser is not None:
        agent_record, prefix, path = interface_target(agent_record, websocket.url.path)
        upstream_url = upstream_interface_url(agent_record, path, websocket.url.query).replace("http", "ws", 1)
    upstream_client = upstream_websocket_client_for_agent(websocket, agent_record)
    requested_subprotocols = requested_websocket_subprotocols(websocket)

    log_debug_event(
        "ws_proxy_forward",
        websocket,
        agent_id=str(agent_record.agent_id),
        detail="forwarding upstream",
    )

    try:
        if browser is None:
            headers = upstream_websocket_headers(websocket, authenticated_username=authenticated_username)
        else:
            native = await native_sign_in(websocket, agent_record, prefix, browser)
            if native is None or browser.expires <= time.monotonic():
                await websocket.close(code=4401)
                return
            public_request = public_cookie_request("GET", prefix, path)
            native.cookies.set_cookie_header(public_request)
            headers = native_headers(websocket, prefix, websocket=True)
            if "cookie" in public_request.headers:
                headers["Cookie"] = public_request.headers["cookie"]
        upstream_ws = await upstream_client.ws_connect(
            upstream_url,
            headers=headers,
            protocols=requested_subprotocols,
            autoping=True,
            autoclose=True,
            max_msg_size=0,
        )
    except (aiohttp.ClientError, httpx.RequestError, OSError) as exc:
        log_auth_event(
            "ws_proxy_failed",
            websocket,
            agent_id=str(agent_record.agent_id),
            detail=exc.__class__.__name__,
        )
        await websocket.close(code=1011, reason="Assigned dashboard is temporarily unavailable.")
        return

    if browser is not None:
        if browser.expires <= time.monotonic():
            await upstream_ws.close()
            await websocket.close(code=4401)
            return
        browser.sockets.add(upstream_ws)
    selected_subprotocol = getattr(upstream_ws, "protocol", None) or None
    if selected_subprotocol:
        await websocket.accept(subprotocol=selected_subprotocol)
    else:
        await websocket.accept()

    async def client_to_upstream():
        try:
            while True:
                message = await websocket.receive()
                message_type = message.get("type")
                if message_type == "websocket.disconnect":
                    await upstream_ws.close()
                    return

                payload = message.get("bytes")
                if payload is not None:
                    await upstream_ws.send_bytes(payload)
                    continue

                payload = message.get("text")
                if payload is not None:
                    await upstream_ws.send_str(payload)
        except WebSocketDisconnect:
            await upstream_ws.close()

    async def upstream_to_client():
        async for message in upstream_ws:
            if message.type == aiohttp.WSMsgType.TEXT:
                await websocket.send_text(message.data)
                continue
            if message.type == aiohttp.WSMsgType.BINARY:
                await websocket.send_bytes(message.data)
                continue
            if message.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING}:
                await websocket.close(code=upstream_ws.close_code or 1000)
                return
            if message.type == aiohttp.WSMsgType.ERROR:
                raise message.data or RuntimeError("upstream websocket error")

        await websocket.close(code=upstream_ws.close_code or 1000)

    client_task = asyncio.create_task(client_to_upstream())
    upstream_task = asyncio.create_task(upstream_to_client())
    done, pending = await asyncio.wait({client_task, upstream_task}, return_when=asyncio.FIRST_COMPLETED)

    failure = None
    for task in done:
        try:
            await task
        except Exception as exc:
            failure = exc

    for task in pending:
        task.cancel()
    for task in pending:
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    await upstream_ws.close()
    if browser is not None:
        browser.sockets.discard(upstream_ws)

    if failure is not None:
        log_auth_event(
            "ws_proxy_failed",
            websocket,
            agent_id=str(agent_record.agent_id),
            detail=failure.__class__.__name__,
        )
        try:
            await websocket.close(code=1011, reason="Assigned dashboard is temporarily unavailable.")
        except Exception:
            pass


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
async def health():
    # Always 200 so unit/robot readiness probes see the process is up; the
    # payload says whether logins can currently succeed.
    config = load_config()
    return JSONResponse(
        {
            "status": "ok",
            "configured": configuration_complete(config),
            "agents": len(config.agents_by_id),
            "running_agents": sum(1 for record in config.agents_by_id.values() if record.status == "start"),
        }
    )


@app.get("/api/auth/me")
async def auth_me(request: Request):
    """Synthesise an identity object from the NS8 session cookie.

    The Hermes dashboard frontend calls /api/auth/me for auth-bound
    identity.  When the NS8 authproxy manages the session (not the
    Hermes-internal auth gate), this endpoint would return 401 upstream.
    Intercept it here and respond from the authproxy session state."""
    if env("AUTH_PROXY_PUBLIC_HOST"):
        return await proxy("api/auth/me", request)
    config = load_config()
    if not configuration_complete(config):
        return JSONResponse(
            {"detail": "dashboard is not configured"},
            status_code=503,
        )

    session_data = read_session(request, config)
    if session_data is None:
        return JSONResponse(
            {"detail": "Unauthorized"},
            status_code=401,
        )

    username = session_data["username"]
    return JSONResponse(
        {
            "user_id": username,
            "display_name": username,
        },
        status_code=200,
    )


@app.post(LOGOUT_PATH)
async def logout(request: Request):
    if env("AUTH_PROXY_PUBLIC_HOST"):
        if not valid_public_request(request):
            return unauthorized_response()
        await revoke_browser_session(request, load_config())
    form_data = await parse_form_body(request)
    response = RedirectResponse(
        normalize_next_path(form_data.get("return_to"), "/"),
        status_code=303,
    )
    response.delete_cookie(SESSION_COOKIE, path="/")
    if env("AUTH_PROXY_PUBLIC_HOST"):
        response.headers["Clear-Site-Data"] = '"cache", "storage"'
        response.headers["Cache-Control"] = "no-store"
    return response


async def revoke_browser_session(request, config):
    browser = request.app.state.browser_sessions.pop(request.cookies.get(SESSION_COOKIE), None)
    if browser is None:
        return
    await close_browser_session(browser)
    record = config.agents_by_id.get(browser.agent_id)
    if record is None or record.allowed_user != browser.username or config.user_domain != browser.user_domain:
        return
    for prefix, native in list(browser.interfaces.items()):
        target, _, _ = interface_target(record, prefix)
        logical = public_cookie_request("POST", prefix, NATIVE_LOGOUT_PATH)
        async with native.lock:
            native.cookies.set_cookie_header(logical)
            if not logical.headers.get("cookie") or not target.has_upstream:
                continue
            headers = native_auth_headers(prefix, f"https://{env('AUTH_PROXY_PUBLIC_HOST')}")
            headers["Cookie"] = logical.headers["cookie"]
            try:
                await upstream_client_for_agent(request, target).post(
                    upstream_interface_url(target, NATIVE_LOGOUT_PATH), headers=headers, timeout=5.0
                )
            except httpx.RequestError as exc:
                log_auth_event(
                    "native_logout_failed", request, agent_id=str(target.agent_id), detail=exc.__class__.__name__
                )


@app.websocket("/{path:path}")
async def proxy_websocket(path: str, websocket: WebSocket):
    del path
    config = load_config()
    current_path = request_path(websocket)
    explicit_agent = target_agent_id(current_path)
    if env("AUTH_PROXY_PUBLIC_HOST") and not valid_public_request(websocket, websocket=True):
        await websocket.close(code=4403)
        return

    log_debug_event(
        "ws_request_received",
        websocket,
        agent_id=str(explicit_agent or ""),
    )

    if not configuration_complete(config):
        await websocket.close(code=4403, reason="configuration incomplete")
        return

    session_data = read_session(websocket, config)
    if session_data is None:
        log_auth_event(
            "auth_failed",
            websocket,
            auth_method="session",
            detail="missing_session",
        )
        await websocket.close(code=4401, reason="Dashboard authentication required.")
        return

    if explicit_agent is not None or current_path in {LOGIN_PATH, LOGOUT_PATH, "/health"}:
        await websocket.close(code=4404, reason="websocket path not routed")
        return

    log_auth_event(
        "auth_success",
        websocket,
        agent_id=str(session_data["agent"].agent_id),
        username=session_data["username"],
        auth_method="session",
    )
    await proxy_websocket_to_agent(
        session_data["agent"],
        websocket,
        authenticated_username=session_data["username"],
        browser=session_data.get("browser"),
    )


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def proxy(path: str, request: Request):
    del path
    config = load_config()
    current_path = request_path(request)
    explicit_agent = target_agent_id(current_path)
    public_host = env("AUTH_PROXY_PUBLIC_HOST")
    if public_host and not valid_public_request(request):
        return unauthorized_response()

    if public_host and current_path in {NATIVE_LOGOUT_PATH, DASHBOARD_PREFIX + NATIVE_LOGOUT_PATH}:
        return await logout(request) if request.method == "POST" else unauthorized_response()

    log_debug_event(
        "request_received",
        request,
        agent_id=str(explicit_agent or ""),
    )

    if not configuration_complete(config):
        return configuration_required_response()

    session_data = read_session(request, config)

    if request.method == "POST" and (current_path == LOGIN_PATH or explicit_agent is not None):
        form_data = await parse_form_body(request)
        username = (form_data.get("username") or "").strip()
        password = form_data.get("password") or ""
        next_path = normalize_next_path(form_data.get("next"), "/")

        log_auth_event(
            "auth_attempt",
            request,
            agent_id=str(explicit_agent or ""),
            username=username,
            auth_method="form",
        )

        throttle_keys = login_throttle_keys(request, username)
        retry_after = LOGIN_THROTTLE.retry_after(throttle_keys)
        if retry_after > 0:
            log_auth_event(
                "auth_failed",
                request,
                agent_id=str(explicit_agent or ""),
                username=username,
                auth_method="form",
                detail=f"rate_limited retry_after={retry_after}",
            )
            return login_form_response(
                config,
                request,
                error_message=f"Too many failed sign-in attempts. Try again in {retry_after} seconds.",
                username=username,
                explicit_agent_id=explicit_agent,
                next_path=next_path,
                status_code=429,
                extra_headers={"Retry-After": str(retry_after)},
            )

        target_record = login_target_agent(config, username, explicit_agent_id=explicit_agent)
        # Always verify the password, even for unassigned accounts, so response
        # timing does not reveal which usernames have a dashboard.
        try:
            authenticated = authenticate_credentials(username, password, config)
        except LDAPException as exc:
            log_auth_event(
                "auth_failed",
                request,
                agent_id=str(explicit_agent or ""),
                username=username,
                auth_method="form",
                detail=f"ldap_unavailable {exc.__class__.__name__}",
            )
            return login_form_response(
                config,
                request,
                error_message="The directory service is temporarily unavailable. Try again in a moment.",
                username=username,
                explicit_agent_id=explicit_agent,
                next_path=next_path,
                status_code=503,
                extra_headers={"Retry-After": "30"},
            )
        if target_record is None or not authenticated:
            LOGIN_THROTTLE.record_failure(throttle_keys)
            log_auth_event(
                "auth_failed",
                request,
                agent_id=str(explicit_agent or ""),
                username=username,
                auth_method="form",
                detail="invalid_credentials_or_assignment",
            )
            return login_form_response(
                config,
                request,
                error_message="Invalid credentials or no running dashboard is assigned to this account.",
                username=username,
                explicit_agent_id=explicit_agent,
                next_path=next_path,
            )

        LOGIN_THROTTLE.clear(throttle_keys)
        response = RedirectResponse(next_path, status_code=303)
        if public_host:
            await revoke_browser_session(request, config)
            session_id = secrets.token_urlsafe(32)
            request.app.state.browser_sessions[session_id] = BrowserSession(
                username, target_record.agent_id, config.user_domain, time.monotonic() + SESSION_TTL_SECONDS
            )
            response.headers["Clear-Site-Data"] = '"cache", "storage"'
        else:
            session_id = session_serializer(config).dumps(session_payload(username, target_record, config))
        response.set_cookie(
            SESSION_COOKIE,
            session_id,
            max_age=SESSION_TTL_SECONDS,
            path="/",
            httponly=True,
            samesite="lax",
            secure=bool(public_host) or request.headers.get("x-forwarded-proto", "http") == "https",
        )
        log_auth_event(
            "auth_success",
            request,
            agent_id=str(target_record.agent_id),
            username=username,
            auth_method="form",
        )
        return response

    if explicit_agent is not None:
        if session_data is not None:
            return status_page_response(session_data, current_path)
        return login_form_response(config, request, explicit_agent_id=explicit_agent, next_path="/")

    if current_path == LOGIN_PATH:
        if session_data is not None:
            return RedirectResponse("/", status_code=303)
        return login_form_response(
            config,
            request,
            next_path=normalize_next_path(request_next_path(request), "/"),
        )

    if public_host and current_path == DASHBOARD_PREFIX + LOGIN_PATH:
        if session_data is not None:
            return RedirectResponse(DASHBOARD_PREFIX + "/", status_code=303)
        return login_form_response(config, request, next_path=DASHBOARD_PREFIX + "/")

    if session_data is None:
        if request.method not in {"GET", "HEAD"} or (
            public_host
            and (current_path == "/notification-worker.js" or interface_path(current_path)[1].startswith("/api/"))
        ):
            log_auth_event(
                "auth_failed",
                request,
                auth_method="session",
                detail="missing_session",
            )
            return unauthorized_response()
        return login_form_response(
            config,
            request,
            next_path=normalize_next_path(request_next_path(request), "/"),
        )

    if public_host and request.url.path == DASHBOARD_PREFIX:
        suffix = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(DASHBOARD_PREFIX + "/" + suffix, status_code=308)
    if public_host:
        _, _, upstream_path = interface_target(session_data["agent"], request.url.path)
        if upstream_path.startswith("/auth/") or upstream_path.rstrip("/") == LOGIN_PATH:
            return unauthorized_response()

    log_auth_event(
        "auth_success",
        request,
        agent_id=str(session_data["agent"].agent_id),
        username=session_data["username"],
        auth_method="session",
    )
    return await proxy_to_agent(
        session_data["agent"],
        request,
        authenticated_username=session_data["username"],
        browser=session_data.get("browser"),
    )


def run_server():
    # The listener is published on the node loopback only and every request
    # arrives through Traefik, so trust X-Forwarded-For/-Proto from any peer.
    # Without this, request.client is the slirp4netns gateway address and the
    # audit log cannot tell clients apart.
    uvicorn.run(
        app,
        host=env("AUTH_PROXY_HOST", "0.0.0.0"),
        port=env_int("AUTH_PROXY_PORT", 9119),
        proxy_headers=True,
        forwarded_allow_ips="*",
        access_log=False,
    )


if __name__ == "__main__":
    run_server()
