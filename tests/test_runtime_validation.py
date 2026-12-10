import asyncio
import importlib.util
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / "imageroot" / "pypkg" / "hermes_agent_state.py"
SYNC_PATH = ROOT / "imageroot" / "bin" / "sync-agent-runtime"
REMOVE_AGENT_STATE_PATH = ROOT / "imageroot" / "bin" / "remove-agent-state"
ENSURE_AGENT_HOME_OWNERSHIP_PATH = ROOT / "imageroot" / "bin" / "ensure-agent-home-ownership"
SERVICE_TEMPLATE_PATH = ROOT / "imageroot" / "systemd" / "user" / "hermes@.service"
AUTH_SERVICE_TEMPLATE_PATH = ROOT / "imageroot" / "systemd" / "user" / "hermes-auth.service"
POD_SERVICE_TEMPLATE_PATH = ROOT / "imageroot" / "systemd" / "user" / "hermes-pod@.service"
SOCKET_SERVICE_TEMPLATE_PATH = ROOT / "imageroot" / "systemd" / "user" / "hermes-socket@.service"
AUTH_CONTAINERFILE_PATH = ROOT / "containers" / "auth" / "Containerfile"
HERMES_CONTAINERFILE_PATH = ROOT / "containers" / "hermes" / "Containerfile"
SOCKET_CONTAINERFILE_PATH = ROOT / "containers" / "socket" / "Containerfile"
BUILD_IMAGES_PATH = ROOT / "build-images.sh"
BUILD_IMAGES_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "build-images.yml"
PUBLISH_IMAGES_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "publish-images.yml"
CREATE_TESTING_RELEASE_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "create-testing-release.yml"
TEST_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "test.yml"
RENOVATE_UI_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "test-ui-build-renovate.yml"
KICKSTART_PATH = ROOT / "tests" / "kickstart.robot"
CREATE_MODULE_ACTION_DIR = ROOT / "imageroot" / "actions" / "create-module"
CONFIGURE_MODULE_ACTION_DIR = ROOT / "imageroot" / "actions" / "configure-module"
DESTROY_MODULE_ACTION_DIR = ROOT / "imageroot" / "actions" / "destroy-module"
RESTORE_MODULE_ACTION_DIR = ROOT / "imageroot" / "actions" / "restore-module"
UPDATE_MODULE_SCRIPT_DIR = ROOT / "imageroot" / "update-module.d"
DISCOVER_SMARTHOST_PATH = ROOT / "imageroot" / "bin" / "discover-smarthost"
MIGRATE_SECRETS_DIR_SCRIPT_PATH = UPDATE_MODULE_SCRIPT_DIR / "20migrate-secrets-dir"
PERSIST_SHARED_ENV_PATH = CONFIGURE_MODULE_ACTION_DIR / "20persist-shared-env"
SEED_AGENT_HOME_ACTION_PATH = CONFIGURE_MODULE_ACTION_DIR / "75seed-agent-home"
RESTORE_COPY_ENV_PATH = RESTORE_MODULE_ACTION_DIR / "06copyenv"
RESTORE_CONFIGURE_PATH = RESTORE_MODULE_ACTION_DIR / "20configure"
STATE_INCLUDE_PATH = ROOT / "imageroot" / "etc" / "state-include.conf"
UPDATE_OWNERSHIP_SCRIPT_PATH = UPDATE_MODULE_SCRIPT_DIR / "30ensure-agent-home-ownership"
UPDATE_RESTART_SCRIPT_PATH = UPDATE_MODULE_SCRIPT_DIR / "80restart"
RECONCILE_DESIRED_ROUTES_PATH = CONFIGURE_MODULE_ACTION_DIR / "90reconcile-desired-routes"
RECONCILE_AGENT_SERVICES_PATH = CONFIGURE_MODULE_ACTION_DIR / "95reconcile-agent-services"
DESTROY_REMOVE_ROUTES_PATH = DESTROY_MODULE_ACTION_DIR / "10remove-routes"
GET_CONFIGURATION_PATH = ROOT / "imageroot" / "actions" / "get-configuration" / "20read"
GET_AGENT_RUNTIME_PATH = ROOT / "imageroot" / "actions" / "get-agent-runtime" / "10read"
SMARTHOST_CHANGED_EVENT_PATH = ROOT / "imageroot" / "events" / "smarthost-changed" / "10reload_services"
LIST_USER_DOMAINS_PATH = ROOT / "imageroot" / "actions" / "list-user-domains" / "10read"
LIST_DOMAIN_USERS_PATH = ROOT / "imageroot" / "actions" / "list-domain-users" / "10read"
AUTHPROXY_PATH = ROOT / "containers" / "auth" / "authproxy.py"


def load_module(path, module_name):
    loader = SourceFileLoader(module_name, str(path))
    spec = importlib.util.spec_from_loader(module_name, loader)
    if spec is None:
        raise RuntimeError(f"failed to load module from {path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    loader.exec_module(module)
    return module


@contextmanager
def working_directory(path):
    current_directory = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(current_directory)


def write_envfile(path, env_data):
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(f"{key}={value}" for key, value in env_data.items())
    if content:
        content = f"{content}\n"
    file_path.write_text(content, encoding="utf-8")


def write_executable(path, content):
    file_path = Path(path)
    file_path.write_text(content, encoding="utf-8")
    file_path.chmod(0o755)


def read_envfile(path):
    file_path = Path(path)
    if not file_path.exists():
        return {}

    env_data = {}
    for raw_line in file_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in raw_line:
            continue
        key, value = raw_line.split("=", 1)
        env_data[key] = value
    return env_data


def strict_read_envfile(path):
    file_path = Path(path)
    with file_path.open("r", encoding="utf-8"):
        pass

    return read_envfile(file_path)


def action_steps(action_dir):
    return sorted(
        path
        for path in Path(action_dir).iterdir()
        if path.is_file() and len(path.name) >= 2 and path.name[:2].isdigit()
    )


def run_action(action_dir, stdin_payload="{}"):
    for step_path in action_steps(action_dir):
        with mock.patch("sys.stdin", io.StringIO(stdin_payload)):
            try:
                runpy.run_path(str(step_path), run_name="__main__")
            except SystemExit as exit_error:
                if exit_error.code not in (0, None):
                    raise


def set_env_side_effect(name, value):
    os.environ[name] = value
    env_data = read_envfile("environment")
    env_data[name] = value
    write_envfile("environment", env_data)


def unset_env_side_effect(name):
    os.environ.pop(name, None)
    env_path = Path("environment")
    env_data = read_envfile(env_path)
    if name not in env_data:
        return

    env_data.pop(name, None)
    if env_data:
        write_envfile(env_path, env_data)
    elif env_path.exists():
        env_path.unlink()


def emulate_remove_agent_state(command):
    original_argv = sys.argv[:]
    sys.argv[:] = [str(REMOVE_AGENT_STATE_PATH), *command[2:]]
    try:
        try:
            runpy.run_path(str(REMOVE_AGENT_STATE_PATH), run_name="__main__")
        except SystemExit as exit_error:
            if exit_error.code not in (0, None):
                raise
    finally:
        sys.argv[:] = original_argv

    return types.SimpleNamespace(returncode=0)


def persist_process_environment(path="environment"):
    env_data = read_envfile(path)
    for key in (
        "MODULE_ID",
        "TIMEZONE",
        "TCP_PORT",
        "BASE_VIRTUALHOST",
        "LETS_ENCRYPT",
    ):
        value = os.environ.get(key)
        if value is not None:
            env_data[key] = value

    if env_data:
        write_envfile(path, env_data)


def emulate_sync_agent_runtime(sync_module, command):
    agent_id = None
    if "--agent-id" in command:
        agent_id = int(command[command.index("--agent-id") + 1])

    persist_process_environment()

    with (
        mock.patch.object(sync_module.agent, "read_envfile", side_effect=read_envfile, create=True),
        mock.patch.object(
            sync_module.agent,
            "write_envfile",
            side_effect=write_envfile,
            create=True,
        ),
    ):
        sync_module.sync_agent_runtime_files(agent_id=agent_id)

    return types.SimpleNamespace(returncode=0)


@contextmanager
def stubbed_agent_module(**attributes):
    """Install a throwaway ``agent`` module (the NS8 core helper) for one test."""
    original_agent = sys.modules.get("agent")
    agent_stub = types.ModuleType("agent")
    for name, value in attributes.items():
        setattr(agent_stub, name, value)
    sys.modules["agent"] = agent_stub
    try:
        yield agent_stub
    finally:
        if original_agent is not None:
            sys.modules["agent"] = original_agent
        else:
            sys.modules.pop("agent", None)


def run_script(path, argv=None):
    original_argv = sys.argv[:]
    sys.argv[:] = [str(path), *(argv or [])]
    try:
        try:
            runpy.run_path(str(path), run_name="__main__")
        except SystemExit as exit_error:
            if exit_error.code not in (0, None):
                raise
    finally:
        sys.argv[:] = original_argv


@contextmanager
def mocked_ldap_modules(domains=None, users_by_domain=None):
    original_ldapproxy = sys.modules.get("agent.ldapproxy")
    original_ldapclient = sys.modules.get("agent.ldapclient")

    domains = domains or {}
    users_by_domain = users_by_domain or {}

    ldapproxy_module = types.ModuleType("agent.ldapproxy")
    ldapclient_module = types.ModuleType("agent.ldapclient")

    class FakeLdapproxy:
        def get_domains_list(self):
            return list(domains)

        def get_domain(self, domain):
            return domains.get(domain)

    class FakeLdapClientInstance:
        def __init__(self, records):
            self.records = records

        def list_users(self, extra_info=False):
            if extra_info:
                return [dict(record) for record in self.records]

            return [{"user": record["user"]} for record in self.records]

    class FakeLdapclient:
        @staticmethod
        def factory(**kwargs):
            user_domain = kwargs.get("domain_name")
            if user_domain is None:
                for domain_name, domain_data in domains.items():
                    if domain_data == kwargs:
                        user_domain = domain_name
                        break

            return FakeLdapClientInstance(users_by_domain.get(user_domain, []))

    ldapproxy_module.Ldapproxy = FakeLdapproxy
    ldapclient_module.Ldapclient = FakeLdapclient

    sys.modules["agent.ldapproxy"] = ldapproxy_module
    sys.modules["agent.ldapclient"] = ldapclient_module

    try:
        yield
    finally:
        if original_ldapproxy is not None:
            sys.modules["agent.ldapproxy"] = original_ldapproxy
        else:
            del sys.modules["agent.ldapproxy"]

        if original_ldapclient is not None:
            sys.modules["agent.ldapclient"] = original_ldapclient
        else:
            del sys.modules["agent.ldapclient"]


def run_seed_script(script, data_dir, agent_id, agent_name, agent_role):
    subprocess.run(
        ["/bin/sh", "-eu", "-c", script],
        check=True,
        env={
            **os.environ,
            "AGENT_ID": str(agent_id),
            "AGENT_NAME": agent_name,
            "AGENT_ROLE": agent_role,
            "HERMES_HOME": str(data_dir),
        },
    )


@contextmanager
def mocked_authproxy_dependencies():
    module_names = [
        "aiohttp",
        "fastapi",
        "fastapi.responses",
        "httpx",
        "itsdangerous",
        "ldap3",
        "ldap3.core",
        "ldap3.core.exceptions",
        "ldap3.utils",
        "ldap3.utils.conv",
        "starlette",
        "starlette.background",
        "uvicorn",
    ]
    original_modules = {name: sys.modules.get(name) for name in module_names}

    fastapi_module = types.ModuleType("fastapi")
    fastapi_responses_module = types.ModuleType("fastapi.responses")
    aiohttp_module = types.ModuleType("aiohttp")
    httpx_module = types.ModuleType("httpx")
    itsdangerous_module = types.ModuleType("itsdangerous")
    ldap3_module = types.ModuleType("ldap3")
    ldap3_core_module = types.ModuleType("ldap3.core")
    ldap3_core_exceptions_module = types.ModuleType("ldap3.core.exceptions")
    ldap3_utils_module = types.ModuleType("ldap3.utils")
    ldap3_utils_conv_module = types.ModuleType("ldap3.utils.conv")
    uvicorn_module = types.ModuleType("uvicorn")

    class FakeFastAPI:
        def __init__(self, *args, **kwargs):
            self.state = types.SimpleNamespace()
            self.lifespan = kwargs.get("lifespan")
            self.docs_url = kwargs.get("docs_url")
            self.redoc_url = kwargs.get("redoc_url")
            self.openapi_url = kwargs.get("openapi_url")

        def get(self, *_args, **_kwargs):
            def decorator(function):
                return function

            return decorator

        def post(self, *_args, **_kwargs):
            def decorator(function):
                return function

            return decorator

        def api_route(self, *_args, **_kwargs):
            def decorator(function):
                return function

            return decorator

        def websocket(self, *_args, **_kwargs):
            def decorator(function):
                return function

            return decorator

        def on_event(self, *_args, **_kwargs):
            raise AssertionError("authproxy should use FastAPI lifespan instead of on_event")

    class FakeResponse:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def set_cookie(self, *args, **kwargs):
            self.cookie_args = args
            self.cookie_kwargs = kwargs

        def delete_cookie(self, *args, **kwargs):
            self.delete_cookie_args = args
            self.delete_cookie_kwargs = kwargs

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        async def request(self, *args, **kwargs):
            raise NotImplementedError

        async def aclose(self):
            return None

    class FakeSerializer:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def dumps(self, payload):
            return json.dumps(payload)

        def loads(self, payload, max_age=None):
            del max_age
            return json.loads(payload)

    class FakeConnection:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            del exc_type, exc, tb
            return False

    class FakeRequestError(Exception):
        pass

    class FakeReadError(FakeRequestError):
        pass

    class FakeAsyncHTTPTransport:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    class FakeAiohttpClientError(Exception):
        pass

    class FakeUnixConnector:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs
            self.path = kwargs.get("path")

    class FakeClientSession:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        async def ws_connect(self, *args, **kwargs):
            raise NotImplementedError

        async def close(self):
            return None

    class FakeWebSocketDisconnect(Exception):
        pass

    def escape_filter_chars(value):
        return value.replace("\\", r"\5c").replace("*", r"\2a").replace("(", r"\28").replace(")", r"\29")

    fastapi_module.FastAPI = FakeFastAPI
    fastapi_module.Request = object
    fastapi_module.WebSocket = object
    fastapi_module.WebSocketDisconnect = FakeWebSocketDisconnect
    fastapi_responses_module.HTMLResponse = FakeResponse
    fastapi_responses_module.JSONResponse = FakeResponse
    fastapi_responses_module.PlainTextResponse = FakeResponse
    fastapi_responses_module.RedirectResponse = FakeResponse
    fastapi_responses_module.Response = FakeResponse
    fastapi_responses_module.StreamingResponse = FakeResponse
    starlette_module = types.ModuleType("starlette")
    starlette_background_module = types.ModuleType("starlette.background")

    class FakeBackgroundTask:
        def __init__(self, func, *args, **kwargs):
            self.func = func
            self.args = args
            self.kwargs = kwargs

    starlette_background_module.BackgroundTask = FakeBackgroundTask
    aiohttp_module.ClientError = FakeAiohttpClientError
    aiohttp_module.ClientSession = FakeClientSession
    aiohttp_module.UnixConnector = FakeUnixConnector
    aiohttp_module.WSMsgType = types.SimpleNamespace(
        TEXT="text", BINARY="binary", CLOSE="close", CLOSED="closed", CLOSING="closing", ERROR="error"
    )
    httpx_module.AsyncClient = FakeAsyncClient
    httpx_module.AsyncHTTPTransport = FakeAsyncHTTPTransport
    httpx_module.RequestError = FakeRequestError
    httpx_module.ReadError = FakeReadError
    itsdangerous_module.BadSignature = ValueError
    itsdangerous_module.BadTimeSignature = ValueError
    itsdangerous_module.URLSafeTimedSerializer = FakeSerializer
    ldap3_module.ALL = object()
    ldap3_module.NONE = object()
    ldap3_module.Connection = FakeConnection
    ldap3_module.Server = object
    ldap3_utils_conv_module.escape_filter_chars = escape_filter_chars

    class FakeLDAPException(Exception):
        pass

    class FakeLDAPInvalidCredentialsResult(FakeLDAPException):
        pass

    ldap3_core_exceptions_module.LDAPException = FakeLDAPException
    ldap3_core_exceptions_module.LDAPInvalidCredentialsResult = FakeLDAPInvalidCredentialsResult
    uvicorn_module.run = lambda *args, **kwargs: None

    sys.modules["aiohttp"] = aiohttp_module
    sys.modules["fastapi"] = fastapi_module
    sys.modules["fastapi.responses"] = fastapi_responses_module
    sys.modules["httpx"] = httpx_module
    sys.modules["itsdangerous"] = itsdangerous_module
    sys.modules["ldap3"] = ldap3_module
    sys.modules["ldap3.core"] = ldap3_core_module
    sys.modules["ldap3.core.exceptions"] = ldap3_core_exceptions_module
    sys.modules["ldap3.utils"] = ldap3_utils_module
    sys.modules["ldap3.utils.conv"] = ldap3_utils_conv_module
    sys.modules["starlette"] = starlette_module
    sys.modules["starlette.background"] = starlette_background_module
    sys.modules["uvicorn"] = uvicorn_module

    try:
        yield
    finally:
        for name, original_module in original_modules.items():
            if original_module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original_module


class HermesAuthProxyTest(unittest.TestCase):
    def load_authproxy(self):
        module_name = "authproxy_under_test"
        sys.modules.pop(module_name, None)
        with mocked_authproxy_dependencies():
            return load_module(AUTHPROXY_PATH, module_name)

    def runtime_config(self, authproxy, **overrides):
        agent_record = authproxy.AgentRecord(
            agent_id=1,
            agent_name="Agent One",
            allowed_user="alice",
            status="start",
            upstream_url="http://10.0.2.2:20002",
        )
        values = {
            "user_domain": "example.org",
            "ldap_host": "ldap.example.org",
            "ldap_port": 389,
            "ldap_base_dn": "dc=example,dc=org",
            "ldap_schema": "rfc2307",
            "ldap_bind_dn": "",
            "ldap_bind_password": "",
            "session_secret": "test-secret",
            "agents_by_id": {1: agent_record},
            "agents_by_user": {"alice": agent_record},
        }
        values.update(overrides)
        return authproxy.RuntimeConfig(**values)

    def socket_runtime_config(self, authproxy, **overrides):
        agent_record = authproxy.AgentRecord(
            agent_id=1,
            agent_name="Agent One",
            allowed_user="alice",
            status="start",
            upstream_socket="/sockets/agent-1.sock",
        )
        values = {
            "user_domain": "example.org",
            "ldap_host": "ldap.example.org",
            "ldap_port": 389,
            "ldap_base_dn": "dc=example,dc=org",
            "ldap_schema": "rfc2307",
            "ldap_bind_dn": "",
            "ldap_bind_password": "",
            "session_secret": "test-secret",
            "agents_by_id": {1: agent_record},
            "agents_by_user": {"alice": agent_record},
        }
        values.update(overrides)
        return authproxy.RuntimeConfig(**values)

    def make_request(self, client, headers=None, cookies=None, path="/", query="", method="GET", body=b""):
        class FakeRequest:
            def __init__(self):
                self.method = method
                self.headers = headers or {}
                self.cookies = cookies or {}
                self.url = types.SimpleNamespace(path=path, query=query)
                self.app = types.SimpleNamespace(state=types.SimpleNamespace(client=client))
                self.client = types.SimpleNamespace(host="198.51.100.42")
                self._body = body

            async def body(self):
                return self._body

        return FakeRequest()

    def make_websocket(self, headers=None, cookies=None, path="/api/pty", query="token=test&channel=abc"):
        class FakeWebSocket:
            def __init__(self):
                self.headers = headers or {}
                self.cookies = cookies or {}
                self.url = types.SimpleNamespace(path=path, query=query)
                self.app = types.SimpleNamespace(state=types.SimpleNamespace())
                self.client = types.SimpleNamespace(host="198.51.100.42")
                self.accepted = False
                self.closed = []
                self.sent_text = []
                self.sent_bytes = []
                self._incoming = []

            async def accept(self, subprotocol=None):
                self.accepted = True
                self.accepted_subprotocol = subprotocol

            async def close(self, code=1000, reason=None):
                self.closed.append({"code": code, "reason": reason})

            async def receive(self):
                if self._incoming:
                    return self._incoming.pop(0)
                return {"type": "websocket.disconnect"}

            async def send_text(self, value):
                self.sent_text.append(value)

            async def send_bytes(self, value):
                self.sent_bytes.append(value)

        return FakeWebSocket()

    def test_authproxy_uses_fastapi_lifespan(self):
        authproxy = self.load_authproxy()

        self.assertIsNotNone(authproxy.app.lifespan)

    def test_authproxy_disables_builtin_docs_so_slash_docs_is_proxied(self):
        authproxy = self.load_authproxy()

        self.assertIsNone(authproxy.app.docs_url, "built-in /docs must be disabled so requests are proxied to hermes")
        self.assertIsNone(authproxy.app.redoc_url, "built-in /redoc must be disabled")
        self.assertIsNone(authproxy.app.openapi_url, "built-in /openapi.json must be disabled")

    def test_user_search_filter_uses_schema_safe_attributes(self):
        authproxy = self.load_authproxy()

        self.assertEqual(
            authproxy.user_search_filter("alice", "rfc2307"),
            "(|(uid=alice)(cn=alice)(mail=alice))",
        )
        self.assertEqual(
            authproxy.user_search_filter("alice", "ad"),
            "(|(sAMAccountName=alice)(userPrincipalName=alice)(uid=alice))",
        )

    def test_user_search_filter_escapes_special_characters(self):
        authproxy = self.load_authproxy()

        self.assertEqual(
            authproxy.user_search_filter("ali*(ce)", "rfc2307"),
            "(|(uid=ali\\2a\\28ce\\29)(cn=ali\\2a\\28ce\\29)(mail=ali\\2a\\28ce\\29))",
        )

    def test_authenticate_credentials_returns_false_for_invalid_credentials(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        with (
            mock.patch.object(authproxy, "lookup_user_dn", return_value="uid=alice,dc=example,dc=org"),
            mock.patch.object(authproxy, "ldap_server", return_value=object()),
            mock.patch.object(
                authproxy,
                "Connection",
                side_effect=authproxy.LDAPInvalidCredentialsResult("invalid credentials"),
            ) as connection,
        ):
            authenticated = authproxy.authenticate_credentials("alice", "wrong", config)

        self.assertFalse(authenticated)
        self.assertTrue(connection.call_args.kwargs["raise_exceptions"])

    def test_authenticate_credentials_propagates_ldap_transport_errors(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        with (
            mock.patch.object(authproxy, "lookup_user_dn", return_value="uid=alice,dc=example,dc=org"),
            mock.patch.object(authproxy, "ldap_server", return_value=object()),
            mock.patch.object(authproxy, "Connection", side_effect=authproxy.LDAPException("connection refused")),
            self.assertRaises(authproxy.LDAPException),
        ):
            authproxy.authenticate_credentials("alice", "secret", config)

    def test_proxy_logs_successful_form_authentication(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        class FakeUpstreamClient:
            async def request(self, *args, **kwargs):
                raise AssertionError("login should not proxy to upstream")

        request = self.make_request(
            FakeUpstreamClient(),
            headers={"content-type": "application/x-www-form-urlencoded", "x-forwarded-proto": "https"},
            path="/login",
            method="POST",
            body=b"username=alice&password=secret&next=%2Ffoo",
        )

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy,
                "authenticate_credentials",
                return_value=True,
            ),
            mock.patch.object(authproxy.LOGGER, "info") as log_info,
        ):
            response = asyncio.run(authproxy.proxy("", request))

        self.assertEqual(response.kwargs["status_code"], 303)
        self.assertEqual(response.args[0], "/foo")
        self.assertEqual(response.cookie_kwargs["path"], "/")
        self.assertTrue(response.cookie_kwargs["secure"])
        logged_messages = [call.args[0] for call in log_info.call_args_list]
        self.assertEqual(len(logged_messages), 2)
        self.assertIn("event=auth_attempt", logged_messages[0])
        self.assertIn("auth_method=form", logged_messages[0])
        self.assertIn("user=alice", logged_messages[0])
        self.assertIn("event=auth_success", logged_messages[1])
        self.assertIn("auth_method=form", logged_messages[1])
        self.assertIn("user=alice", logged_messages[1])

    def test_proxy_logs_failed_authentication(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        class FakeUpstreamClient:
            async def request(self, *args, **kwargs):
                raise AssertionError("upstream should not be called when auth fails")

        request = self.make_request(
            FakeUpstreamClient(),
            headers={"content-type": "application/x-www-form-urlencoded"},
            path="/hermes-1",
            method="POST",
            body=b"username=alice&password=wrong&next=%2F",
        )

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy,
                "authenticate_credentials",
                return_value=False,
            ),
            mock.patch.object(authproxy.LOGGER, "info") as log_info,
        ):
            response = asyncio.run(authproxy.proxy("", request))

        self.assertEqual(response.kwargs["status_code"], 401)
        logged_messages = [call.args[0] for call in log_info.call_args_list]
        self.assertEqual(len(logged_messages), 2)
        self.assertIn("event=auth_attempt", logged_messages[0])
        self.assertIn("event=auth_failed", logged_messages[1])
        self.assertIn("detail=invalid_credentials_or_assignment", logged_messages[1])

    def test_login_throttle_blocks_after_max_failures_and_recovers(self):
        authproxy = self.load_authproxy()
        now = [1000.0]
        throttle = authproxy.LoginThrottle(max_failures=3, window_seconds=60, clock=lambda: now[0])
        keys = ["ip:198.51.100.42", "user:alice"]

        self.assertEqual(throttle.retry_after(keys), 0)
        for _ in range(3):
            throttle.record_failure(keys)
        self.assertGreater(throttle.retry_after(keys), 0)
        self.assertGreater(throttle.retry_after(["user:alice"]), 0, "per-user bucket must also lock")
        self.assertEqual(throttle.retry_after(["ip:203.0.113.9"]), 0, "other clients are unaffected")

        now[0] += 61
        self.assertEqual(throttle.retry_after(keys), 0, "failures age out of the window")

        throttle.record_failure(keys)
        throttle.clear(keys)
        self.assertEqual(throttle.retry_after(keys), 0)

    def test_proxy_rate_limits_repeated_failed_logins_before_ldap(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)
        authproxy.LOGIN_THROTTLE = authproxy.LoginThrottle(max_failures=2, window_seconds=60)

        class FakeUpstreamClient:
            async def request(self, *args, **kwargs):
                raise AssertionError("upstream should not be called when auth fails")

        def make_login_request():
            return self.make_request(
                FakeUpstreamClient(),
                headers={"content-type": "application/x-www-form-urlencoded"},
                path="/login",
                method="POST",
                body=b"username=alice&password=wrong&next=%2F",
            )

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy,
                "authenticate_credentials",
                return_value=False,
            ) as authenticate,
            mock.patch.object(authproxy.LOGGER, "info") as log_info,
        ):
            first = asyncio.run(authproxy.proxy("", make_login_request()))
            second = asyncio.run(authproxy.proxy("", make_login_request()))
            third = asyncio.run(authproxy.proxy("", make_login_request()))

        self.assertEqual(first.kwargs["status_code"], 401)
        self.assertEqual(second.kwargs["status_code"], 401)
        self.assertEqual(third.kwargs["status_code"], 429)
        self.assertIn("Retry-After", third.kwargs["headers"])
        self.assertEqual(authenticate.call_count, 2, "the throttled attempt must not reach LDAP")
        logged_messages = [call.args[0] for call in log_info.call_args_list]
        self.assertIn("detail=rate_limited", logged_messages[-1])
        self.assertIn("user=alice", logged_messages[-1])

    def test_proxy_verifies_password_even_for_unassigned_users(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        class FakeUpstreamClient:
            async def request(self, *args, **kwargs):
                raise AssertionError("upstream should not be called when auth fails")

        request = self.make_request(
            FakeUpstreamClient(),
            headers={"content-type": "application/x-www-form-urlencoded"},
            path="/login",
            method="POST",
            body=b"username=mallory&password=guess&next=%2F",
        )

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy,
                "authenticate_credentials",
                return_value=True,
            ) as authenticate,
            mock.patch.object(authproxy.LOGGER, "info"),
        ):
            response = asyncio.run(authproxy.proxy("", request))

        self.assertEqual(response.kwargs["status_code"], 401)
        authenticate.assert_called_once()

    def test_normalize_next_path_only_allows_same_origin_paths(self):
        authproxy = self.load_authproxy()
        cases = {
            "/dashboard?tab=1": "/dashboard?tab=1",
            "dashboard": "/dashboard",
            "": "/",
            None: "/",
            "//evil.example/x": "/",
            "/\\evil.example": "/",
            "/\\\\evil.example": "/",
            "https://evil.example/": "/",
            "javascript:alert(1)": "/",
            "/ok\r\nSet-Cookie: x=y": "/",
            "/login": "/",
            "/logout": "/",
            "/hermes-3/": "/",
        }
        for candidate, expected in cases.items():
            with self.subTest(candidate=candidate):
                self.assertEqual(authproxy.normalize_next_path(candidate), expected)

    def test_proxy_reports_ldap_outage_as_503_not_wrong_password(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        class FakeUpstreamClient:
            async def request(self, *args, **kwargs):
                raise AssertionError("upstream should not be called")

        request = self.make_request(
            FakeUpstreamClient(),
            headers={"content-type": "application/x-www-form-urlencoded"},
            path="/login",
            method="POST",
            body=b"username=alice&password=secret&next=%2F",
        )

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy,
                "authenticate_credentials",
                side_effect=authproxy.LDAPException("connection refused"),
            ),
            mock.patch.object(authproxy.LOGGER, "info") as log_info,
        ):
            response = asyncio.run(authproxy.proxy("", request))

        self.assertEqual(response.kwargs["status_code"], 503)
        self.assertIn("Retry-After", response.kwargs["headers"])
        self.assertIn("detail=ldap_unavailable", log_info.call_args_list[-1].args[0])
        # An outage must not count against the user's login throttle.
        self.assertEqual(authproxy.LOGIN_THROTTLE.retry_after(["user:alice"]), 0)

    def test_run_server_trusts_forwarded_headers_from_traefik(self):
        authproxy = self.load_authproxy()

        with (
            mock.patch.object(authproxy.uvicorn, "run") as uvicorn_run,
            mock.patch.dict(os.environ, {"AUTH_PROXY_PORT": "9119"}, clear=False),
        ):
            authproxy.run_server()

        uvicorn_run.assert_called_once()
        self.assertTrue(uvicorn_run.call_args.kwargs["proxy_headers"])
        self.assertEqual(uvicorn_run.call_args.kwargs["forwarded_allow_ips"], "*")
        self.assertEqual(uvicorn_run.call_args.kwargs["port"], 9119)

    def test_proxy_returns_502_when_upstream_read_fails(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        class FakeUpstreamClient:
            def build_request(self, *args, **kwargs):
                return types.SimpleNamespace(args=args, kwargs=kwargs)

            async def send(self, upstream_request, stream=False):
                del upstream_request, stream
                raise authproxy.httpx.ReadError("connection reset by peer")

        request = self.make_request(
            FakeUpstreamClient(),
            headers={"x-forwarded-proto": "https"},
            cookies={
                authproxy.SESSION_COOKIE: json.dumps(
                    {
                        "allowed_user": "alice",
                        "user_domain": config.user_domain,
                        "agent_id": 1,
                    }
                )
            },
            path="/",
            method="GET",
        )

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(authproxy.LOGGER, "info") as log_info,
        ):
            response = asyncio.run(authproxy.proxy("", request))

        self.assertEqual(response.kwargs["status_code"], 502)
        self.assertEqual(response.args[0], "Assigned dashboard is temporarily unavailable.")
        logged_messages = [call.args[0] for call in log_info.call_args_list]
        self.assertEqual(len(logged_messages), 2)
        self.assertIn("event=auth_success", logged_messages[0])
        self.assertIn("event=proxy_failed", logged_messages[1])
        self.assertIn("agent_id=1", logged_messages[1])
        self.assertIn("detail=FakeReadError", logged_messages[1])
        self.assertNotIn("connection reset by peer", logged_messages[1])

    def test_proxy_logs_received_and_forwarded_requests_when_debug_enabled(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        class FakeUpstreamResponse:
            def __init__(self):
                self.status_code = 200
                self.headers = {}

            async def aiter_raw(self):
                yield b"ok"

            async def aclose(self):
                return None

        class FakeUpstreamClient:
            def build_request(self, *args, **kwargs):
                return types.SimpleNamespace(args=args, kwargs=kwargs)

            async def send(self, upstream_request, stream=False):
                del upstream_request, stream
                return FakeUpstreamResponse()

        request = self.make_request(
            FakeUpstreamClient(),
            headers={"x-forwarded-proto": "https"},
            cookies={
                authproxy.SESSION_COOKIE: json.dumps(
                    {
                        "allowed_user": "alice",
                        "user_domain": config.user_domain,
                        "agent_id": 1,
                    }
                )
            },
            path="/api/status",
            query="verbose=1",
            method="GET",
        )

        with (
            mock.patch.dict(os.environ, {"DEBUG": "1"}, clear=False),
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(authproxy.LOGGER, "info") as log_info,
        ):
            response = asyncio.run(authproxy.proxy("api/status", request))

        self.assertEqual(response.kwargs["status_code"], 200)
        logged_messages = [call.args[0] for call in log_info.call_args_list]
        self.assertEqual(len(logged_messages), 3)
        self.assertIn("event=request_received", logged_messages[0])
        self.assertIn("path=/api/status", logged_messages[0])
        self.assertIn("event=auth_success", logged_messages[1])
        self.assertIn("event=proxy_forward", logged_messages[2])
        self.assertIn("agent_id=1", logged_messages[2])
        self.assertIn("path=/api/status", logged_messages[2])
        self.assertNotIn("verbose=1", logged_messages[2])

    def test_websocket_upstream_headers_strip_browser_handshake_and_session_cookie(self):
        authproxy = self.load_authproxy()
        websocket = self.make_websocket(
            headers={
                "host": "hermes.example.org",
                "origin": "https://hermes.example.org",
                "connection": "Upgrade",
                "upgrade": "websocket",
                "sec-websocket-key": "abc",
                "sec-websocket-version": "13",
                "authorization": "Bearer dashboard-token",
                "x-forwarded-proto": "https",
            },
            cookies={
                authproxy.SESSION_COOKIE: "session-cookie",
                "other": "keep-me",
            },
        )

        headers = authproxy.upstream_websocket_headers(websocket, authenticated_username="alice")

        self.assertNotIn("origin", {name.lower() for name in headers})
        self.assertNotIn("sec-websocket-key", {name.lower() for name in headers})
        self.assertNotIn("authorization", {name.lower() for name in headers})
        self.assertNotIn(authproxy.SESSION_COOKIE, headers.get("Cookie", ""))
        self.assertIn("other=keep-me", headers["Cookie"])
        self.assertEqual(headers[authproxy.AUTHENTICATED_USER_HEADER], "alice")
        self.assertEqual(headers["Host"], "127.0.0.1:9120")

    def test_websocket_upstream_url_converts_http_origin_to_ws(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)
        websocket = self.make_websocket(path="/api/events", query="channel=abc")

        self.assertEqual(
            authproxy.websocket_upstream_url(config.agents_by_id[1], websocket),
            "ws://10.0.2.2:20002/api/events?channel=abc",
        )

    def test_websocket_proxy_rejects_missing_session(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)
        websocket = self.make_websocket()

        with mock.patch.object(authproxy, "load_config", return_value=config):
            asyncio.run(authproxy.proxy_websocket("api/pty", websocket))

        self.assertEqual(websocket.closed[0]["code"], 4401)

    def test_websocket_proxy_tears_down_when_client_disconnects_while_upstream_idle(self):
        authproxy = self.load_authproxy()
        config = self.socket_runtime_config(authproxy)

        class IdleUpstreamWebSocket:
            def __init__(self):
                self.close_code = 1000
                self.closed = False
                self.never_yield = asyncio.Event()

            async def send_str(self, value):
                raise AssertionError("client disconnect should not send upstream data")

            async def send_bytes(self, value):
                raise AssertionError("client disconnect should not send upstream data")

            async def close(self):
                self.closed = True

            def __aiter__(self):
                async def iterator():
                    await self.never_yield.wait()
                    if False:
                        yield None

                return iterator()

        class FakeWsClient:
            def __init__(self):
                self.upstream_ws = IdleUpstreamWebSocket()

            async def ws_connect(self, *args, **kwargs):
                return self.upstream_ws

        fake_ws_client = FakeWsClient()
        websocket = self.make_websocket(
            cookies={
                authproxy.SESSION_COOKIE: json.dumps(
                    {
                        "allowed_user": "alice",
                        "user_domain": config.user_domain,
                        "agent_id": 1,
                    }
                )
            }
        )
        websocket._incoming = [{"type": "websocket.disconnect"}]

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy,
                "upstream_websocket_client_for_agent",
                return_value=fake_ws_client,
            ),
        ):
            asyncio.run(asyncio.wait_for(authproxy.proxy_websocket("api/pty", websocket), timeout=0.1))

        self.assertTrue(websocket.accepted)
        self.assertTrue(fake_ws_client.upstream_ws.closed)

    def test_websocket_proxy_tears_down_when_upstream_closes_while_client_idle(self):
        authproxy = self.load_authproxy()
        config = self.socket_runtime_config(authproxy)

        class ClosingUpstreamWebSocket:
            def __init__(self):
                self.close_code = 1001
                self.closed = False

            async def send_str(self, value):
                raise AssertionError("idle client should not send upstream data")

            async def send_bytes(self, value):
                raise AssertionError("idle client should not send upstream data")

            async def close(self):
                self.closed = True

            def __aiter__(self):
                async def iterator():
                    if False:
                        yield None

                return iterator()

        class FakeWsClient:
            def __init__(self):
                self.upstream_ws = ClosingUpstreamWebSocket()

            async def ws_connect(self, *args, **kwargs):
                return self.upstream_ws

        fake_ws_client = FakeWsClient()
        websocket = self.make_websocket(
            cookies={
                authproxy.SESSION_COOKIE: json.dumps(
                    {
                        "allowed_user": "alice",
                        "user_domain": config.user_domain,
                        "agent_id": 1,
                    }
                )
            }
        )
        client_receive_blocked = asyncio.Event()

        async def receive_forever():
            await client_receive_blocked.wait()
            return {"type": "websocket.disconnect"}

        websocket.receive = receive_forever

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy,
                "upstream_websocket_client_for_agent",
                return_value=fake_ws_client,
            ),
        ):
            asyncio.run(asyncio.wait_for(authproxy.proxy_websocket("api/events", websocket), timeout=0.1))

        self.assertTrue(websocket.accepted)
        self.assertEqual(websocket.closed[0]["code"], 1001)
        self.assertTrue(fake_ws_client.upstream_ws.closed)

    def test_websocket_proxy_rejects_reserved_paths(self):
        authproxy = self.load_authproxy()
        config = self.socket_runtime_config(authproxy)
        session_cookie = json.dumps(
            {
                "allowed_user": "alice",
                "user_domain": config.user_domain,
                "agent_id": 1,
            }
        )

        for path in [authproxy.LOGIN_PATH, authproxy.LOGOUT_PATH, "/health", "/hermes-1"]:
            websocket = self.make_websocket(path=path, cookies={authproxy.SESSION_COOKIE: session_cookie})

            with mock.patch.object(authproxy, "load_config", return_value=config):
                asyncio.run(authproxy.proxy_websocket(path.lstrip("/"), websocket))

            self.assertEqual(websocket.closed[0]["code"], 4404)

    def test_websocket_proxy_uses_unix_socket_upstream_when_configured(self):
        authproxy = self.load_authproxy()
        config = self.socket_runtime_config(authproxy)

        class FakeUpstreamWebSocket:
            def __init__(self):
                self.close_code = 1000
                self.protocol = "chat.v2"
                self.sent_text = []
                self.sent_bytes = []
                self._messages = [types.SimpleNamespace(type=authproxy.aiohttp.WSMsgType.TEXT, data="upstream-ready")]

            async def send_str(self, value):
                self.sent_text.append(value)

            async def send_bytes(self, value):
                self.sent_bytes.append(value)

            async def close(self):
                self.close_code = self.close_code or 1000

            def __aiter__(self):
                async def iterator():
                    for message in self._messages:
                        yield message

                return iterator()

        class FakeWsClient:
            def __init__(self):
                self.calls = []
                self.upstream_ws = FakeUpstreamWebSocket()

            async def ws_connect(self, *args, **kwargs):
                self.calls.append({"args": args, "kwargs": kwargs})
                return self.upstream_ws

        fake_ws_client = FakeWsClient()
        websocket = self.make_websocket(
            headers={
                "x-forwarded-proto": "https",
                "host": "agents.example.org",
                "sec-websocket-protocol": "chat.v1, chat.v2",
            },
            cookies={
                authproxy.SESSION_COOKIE: json.dumps(
                    {
                        "allowed_user": "alice",
                        "user_domain": config.user_domain,
                        "agent_id": 1,
                    }
                ),
                "other": "keep-me",
            },
        )
        websocket._incoming = [{"type": "websocket.receive", "text": "client-hello"}, {"type": "websocket.disconnect"}]

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy,
                "upstream_websocket_client_for_agent",
                return_value=fake_ws_client,
            ),
        ):
            asyncio.run(authproxy.proxy_websocket("api/pty", websocket))

        self.assertTrue(websocket.accepted)
        self.assertEqual(websocket.accepted_subprotocol, "chat.v2")
        self.assertEqual(websocket.sent_text, ["upstream-ready"])
        self.assertEqual(fake_ws_client.upstream_ws.sent_text, ["client-hello"])
        self.assertEqual(fake_ws_client.calls[0]["args"][0], "ws://agent-1/api/pty?token=test&channel=abc")
        self.assertEqual(fake_ws_client.calls[0]["kwargs"]["headers"]["Cookie"], "other=keep-me")
        self.assertEqual(fake_ws_client.calls[0]["kwargs"]["protocols"], ["chat.v1", "chat.v2"])
        self.assertEqual(
            fake_ws_client.calls[0]["kwargs"]["headers"][authproxy.AUTHENTICATED_USER_HEADER],
            "alice",
        )

    def test_load_agent_registry_accepts_unix_socket_upstreams(self):
        authproxy = self.load_authproxy()

        with tempfile.TemporaryDirectory() as temp_dir:
            registry_path = Path(temp_dir) / "authproxy_agents.json"
            registry_path.write_text(
                json.dumps(
                    {
                        "agents": [
                            {
                                "id": 1,
                                "name": "Agent One",
                                "allowed_user": "alice",
                                "status": "start",
                                "upstream_socket": "/sockets/agent-1.sock",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            agents_by_id, agents_by_user = authproxy.load_agent_registry(str(registry_path))

        self.assertEqual(agents_by_id[1].upstream_socket, "/sockets/agent-1.sock")
        self.assertEqual(agents_by_id[1].upstream_origin, "http://agent-1")
        self.assertEqual(agents_by_user["alice"].agent_id, 1)

    def test_proxy_uses_unix_socket_upstream_when_configured(self):
        authproxy = self.load_authproxy()
        config = self.socket_runtime_config(authproxy)

        class FakeUpstreamResponse:
            def __init__(self):
                self.status_code = 200
                self.headers = {"location": "http://agent-1/settings"}

            async def aiter_raw(self):
                yield b"ok"

            async def aclose(self):
                return None

        class FakeUdsClient:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.kwargs = kwargs
                self.calls = []

            def build_request(self, method, url, **kwargs):
                self.calls.append({"args": (method,), "kwargs": {"url": url, **kwargs}})
                return types.SimpleNamespace(method=method, url=url, **kwargs)

            async def send(self, upstream_request, stream=False):
                del upstream_request, stream
                return FakeUpstreamResponse()

            async def aclose(self):
                return None

        uds_clients = []

        def build_fake_client(*args, **kwargs):
            client = FakeUdsClient(*args, **kwargs)
            uds_clients.append(client)
            return client

        request = self.make_request(
            types.SimpleNamespace(),
            headers={"x-forwarded-proto": "https"},
            cookies={
                authproxy.SESSION_COOKIE: json.dumps(
                    {
                        "allowed_user": "alice",
                        "user_domain": config.user_domain,
                        "agent_id": 1,
                    }
                )
            },
            path="/api/status",
            query="verbose=1",
            method="GET",
        )

        with (
            mock.patch.object(authproxy, "load_config", return_value=config),
            mock.patch.object(
                authproxy.httpx,
                "AsyncClient",
                side_effect=build_fake_client,
            ),
            mock.patch.object(
                authproxy.httpx,
                "AsyncHTTPTransport",
                side_effect=lambda **kwargs: types.SimpleNamespace(**kwargs),
            ),
        ):
            response = asyncio.run(authproxy.proxy("api/status", request))

        self.assertEqual(response.kwargs["status_code"], 200)
        self.assertEqual(len(uds_clients), 1)
        self.assertEqual(uds_clients[0].kwargs["transport"].uds, "/sockets/agent-1.sock")
        self.assertEqual(uds_clients[0].calls[0]["kwargs"]["url"], "http://agent-1/api/status?verbose=1")
        self.assertEqual(response.kwargs["headers"]["location"], "/settings")

    def test_proxy_preserves_dashboard_authorization_and_sets_custom_user_header(self):
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        class FakeUpstreamResponse:
            def __init__(self):
                self.status_code = 200
                self.headers = {}

            async def aiter_raw(self):
                yield b"ok"

            async def aclose(self):
                return None

        class FakeUpstreamClient:
            def __init__(self):
                self.calls = []

            def build_request(self, method, url, **kwargs):
                self.calls.append({"args": (method,), "kwargs": {"url": url, **kwargs}})
                return types.SimpleNamespace(method=method, url=url, **kwargs)

            async def send(self, upstream_request, stream=False):
                del upstream_request, stream
                return FakeUpstreamResponse()

        upstream_client = FakeUpstreamClient()
        request = self.make_request(
            upstream_client,
            headers={
                "Authorization": "Bearer dashboard-token",
                authproxy.AUTHENTICATED_USER_HEADER: "spoofed-user",
                "host": "agents.example.org",
                "x-forwarded-proto": "https",
            },
            cookies={
                authproxy.SESSION_COOKIE: json.dumps(
                    {
                        "allowed_user": "alice",
                        "user_domain": config.user_domain,
                        "agent_id": 1,
                    }
                ),
                "dashboard_cookie": "session-cookie",
            },
            path="/api/status",
            method="GET",
        )

        with mock.patch.object(authproxy, "load_config", return_value=config):
            response = asyncio.run(authproxy.proxy("api/status", request))

        self.assertEqual(response.kwargs["status_code"], 200)
        self.assertEqual(len(upstream_client.calls), 1)
        upstream_headers = upstream_client.calls[0]["kwargs"]["headers"]
        self.assertEqual(upstream_headers["Authorization"], "Bearer dashboard-token")
        self.assertEqual(upstream_headers["Host"], "127.0.0.1:9120")
        self.assertEqual(upstream_headers[authproxy.AUTHENTICATED_USER_HEADER], "alice")
        self.assertEqual(upstream_headers["Cookie"], "dashboard_cookie=session-cookie")

    def test_auth_me_returns_identity_from_session(self):
        """GET /api/auth/me synthesises JSON response from NS8 session."""
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        request = self.make_request(
            None,
            headers={"x-forwarded-proto": "https"},
            cookies={
                authproxy.SESSION_COOKIE: json.dumps(
                    {
                        "allowed_user": "alice",
                        "user_domain": config.user_domain,
                        "agent_id": 1,
                    }
                )
            },
            path="/api/auth/me",
            method="GET",
        )

        with mock.patch.object(authproxy, "load_config", return_value=config):
            response = asyncio.run(authproxy.auth_me(request))

        self.assertEqual(response.kwargs["status_code"], 200)
        body = response.args[0]
        self.assertEqual(body["user_id"], "alice")
        self.assertEqual(body["display_name"], "alice")

    def test_auth_me_rejects_missing_session(self):
        """GET /api/auth/me returns 401 when dashboard session cookie is absent."""
        authproxy = self.load_authproxy()
        config = self.runtime_config(authproxy)

        request = self.make_request(
            None,
            headers={"x-forwarded-proto": "https"},
            cookies={},
            path="/api/auth/me",
            method="GET",
        )

        with mock.patch.object(authproxy, "load_config", return_value=config):
            response = asyncio.run(authproxy.auth_me(request))

        self.assertEqual(response.kwargs["status_code"], 401)


class HermesModuleStateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = load_module(STATE_PATH, "hermes_agent_state")
        original_agent = sys.modules.get("agent")
        if original_agent is None:
            agent_stub = types.ModuleType("agent")
            agent_stub.read_envfile = read_envfile
            agent_stub.write_envfile = write_envfile
            sys.modules["agent"] = agent_stub

        try:
            cls.sync = load_module(SYNC_PATH, "sync_agent_runtime_under_test")
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_read_agents_from_state_accepts_supported_roles(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            for index, role in enumerate(self.state.ALLOWED_ROLES, start=1):
                self.state.write_jsonfile(
                    Path("agents") / str(index) / "metadata.json",
                    {
                        "id": index,
                        "name": "Valid Name",
                        "role": role,
                        "status": "start",
                        "allowed_user": "",
                    },
                )

            agents = self.state.read_agents_from_state()

        self.assertEqual([agent_data["role"] for agent_data in agents], list(self.state.ALLOWED_ROLES))

    def test_read_agents_from_state_rejects_tampered_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.ensure_private_directory(self.state.AGENTS_DIR / "1")
            (self.state.AGENTS_DIR / "1" / "metadata.json").write_text(
                json.dumps(
                    {
                        "id": "../../outside",
                        "name": "Alice User",
                        "role": "developer",
                        "status": "start",
                        "allowed_user": "alice",
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "invalid id"):
                self.state.read_agents_from_state()

    def test_read_agents_from_state_rejects_unexpected_fields(self):
        with self.assertRaisesRegex(ValueError, "unexpected fields"):
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "1" / "metadata.json",
                    {
                        "id": 1,
                        "name": "Valid Name",
                        "role": "default",
                        "status": "start",
                        "use_default_gateway_for_llm": True,
                    },
                )
                self.state.read_agents_from_state()

    def test_read_agents_from_state_rejects_invalid_id(self):
        with self.assertRaisesRegex(ValueError, "invalid id"):
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "1" / "metadata.json",
                    {
                        "id": 0,
                        "name": "Valid Name",
                        "role": "default",
                        "status": "start",
                        "allowed_user": "",
                    },
                )
                self.state.read_agents_from_state()

    def test_read_agents_from_state_rejects_id_above_supported_limit(self):
        with self.assertRaisesRegex(ValueError, "invalid id"):
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "1" / "metadata.json",
                    {
                        "id": 31,
                        "name": "Valid Name",
                        "role": "default",
                        "status": "start",
                        "allowed_user": "",
                    },
                )
                self.state.read_agents_from_state()

    def test_read_agents_from_state_normalizes_missing_and_present_allowed_user(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {
                    "id": 1,
                    "name": "One Agent",
                    "role": "developer",
                    "status": "start",
                },
            )
            self.state.write_jsonfile(
                Path("agents") / "2" / "metadata.json",
                {
                    "id": 2,
                    "name": "Two Agent",
                    "role": "researcher",
                    "status": "stop",
                    "allowed_user": " alice ",
                },
            )

            agents = self.state.read_agents_from_state()

        self.assertEqual(agents[0]["allowed_user"], "")
        self.assertEqual(agents[1]["allowed_user"], "alice")

    def test_create_module_sets_timezone_and_initializes_state(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        sys.modules["agent"] = agent_stub

        try:
            with (
                tempfile.TemporaryDirectory() as temp_dir,
                working_directory(temp_dir),
                mock.patch.dict(
                    os.environ,
                    {"TIMEZONE": " Europe/Rome "},
                    clear=True,
                ),
                mock.patch("subprocess.run") as run_command,
            ):
                run_command.side_effect = [
                    subprocess.CompletedProcess(["podman", "version"], 0, stdout="5.1.2\n"),
                    subprocess.CompletedProcess(["runagent", "discover-smarthost"], 0),
                ]
                run_action(CREATE_MODULE_ACTION_DIR)
                self.assertTrue(Path(temp_dir, "agents").is_dir())
                self.assertTrue(Path(temp_dir, "secrets").is_dir())
                self.assertTrue(Path(temp_dir, "secrets", "shared.env").is_file())
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

        agent_stub.set_env.assert_called_once_with("TIMEZONE", "Europe/Rome")
        self.assertEqual(
            run_command.call_args_list[0],
            mock.call(
                ["podman", "version", "--format", "{{.Client.Version}}"], check=True, capture_output=True, text=True
            ),
        )
        self.assertEqual(run_command.call_args_list[1], mock.call(["runagent", "discover-smarthost"], check=True))

    def test_create_module_rejects_old_podman_before_initializing_state(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        sys.modules["agent"] = agent_stub

        try:
            with (
                tempfile.TemporaryDirectory() as temp_dir,
                working_directory(temp_dir),
                mock.patch.dict(
                    os.environ,
                    {"TIMEZONE": "UTC"},
                    clear=True,
                ),
                mock.patch("subprocess.run") as run_command,
            ):
                run_command.return_value = subprocess.CompletedProcess(
                    ["podman", "version"],
                    0,
                    stdout="4.3.1\n",
                )
                with self.assertRaisesRegex(RuntimeError, r"Podman 5\.1 or newer is required.*4\.3\.1"):
                    run_action(CREATE_MODULE_ACTION_DIR)

                self.assertFalse(Path(temp_dir, "agents").exists())
                self.assertFalse(Path(temp_dir, "secrets").exists())
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

        agent_stub.set_env.assert_not_called()
        run_command.assert_called_once_with(
            ["podman", "version", "--format", "{{.Client.Version}}"], check=True, capture_output=True, text=True
        )

    def test_create_module_rejects_symlinked_state_paths(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        sys.modules["agent"] = agent_stub

        try:
            with (
                tempfile.TemporaryDirectory() as temp_dir,
                working_directory(temp_dir),
                mock.patch.dict(
                    os.environ,
                    {"TIMEZONE": "UTC"},
                    clear=True,
                ),
                mock.patch("subprocess.run") as run_command,
            ):
                run_command.return_value = subprocess.CompletedProcess(
                    ["podman", "version"],
                    0,
                    stdout="5.1.2\n",
                )
                Path("target-dir").mkdir()
                os.symlink("target-dir", "agents")

                with self.assertRaisesRegex(ValueError, "unsafe directory path"):
                    run_action(CREATE_MODULE_ACTION_DIR)
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_shared_route_instance_name_preserves_contract(self):
        self.assertEqual(
            self.state.shared_route_instance_name(module_id="hermes-agent1"),
            "hermes-agent1-hermes-auth",
        )

    def test_service_templates_keep_runtime_contract(self):
        service_template = SERVICE_TEMPLATE_PATH.read_text(encoding="utf-8")
        auth_template = AUTH_SERVICE_TEMPLATE_PATH.read_text(encoding="utf-8")
        pod_template = POD_SERVICE_TEMPLATE_PATH.read_text(encoding="utf-8")
        socket_template = SOCKET_SERVICE_TEMPLATE_PATH.read_text(encoding="utf-8")

        self.assertIn("Restart=always", service_template)
        self.assertNotIn("Restart=on-failure", service_template)
        # Boot-time resilience: pre-start hooks depend on Redis/ldapproxy.
        for template in (service_template, auth_template, socket_template):
            self.assertIn("StartLimitIntervalSec=0", template)
            self.assertRegex(template, r"RestartSec=\d+")
        self.assertNotIn("EnvironmentFile=-%S/state/hosts", service_template)
        self.assertNotIn("$PODMAN_ADD_HOST_ARGS", service_template)
        self.assertNotIn("--restart=always", service_template)
        self.assertNotIn("hermes-auth@%i.service", service_template)
        self.assertIn("--pod hermes-pod-%i", service_template)
        self.assertIn("--name hermes-%i", service_template)
        self.assertIn("--mount type=volume,src=hermes-agents-home,dst=/opt/data,subpath=%i", service_template)
        self.assertNotIn("--volume %S/state/agents/%i/home:/opt/data:Z", service_template)
        self.assertIn("--env-file %S/state/agents/%i/agent.env", service_template)
        self.assertIn("--env-file %S/state/secrets/%i.env", service_template)
        self.assertIn("API_SERVER_ENABLED=true", service_template)
        self.assertIn("HERMES_DASHBOARD=true", service_template)
        self.assertIn("HERMES_DASHBOARD_HOST=127.0.0.1", service_template)
        self.assertIn("HERMES_DASHBOARD_PORT=9120", service_template)
        self.assertIn("HERMES_MANAGED_DIR=/etc/ns8-hermes", service_template)
        self.assertIn("/etc/ns8-hermes/config.yaml:ro,z", service_template)
        self.assertIn("gateway run", service_template)
        self.assertNotIn("seed-agent-home", service_template)

        self.assertIn("Description=Hermes shared auth proxy", auth_template)
        self.assertIn("--name hermes-auth", auth_template)
        self.assertIn("--network=slirp4netns:allow_host_loopback=true", auth_template)
        self.assertIn("--publish 127.0.0.1:${TCP_PORT}:9119", auth_template)
        self.assertIn("install -d -m 0770 %S/state/dashboard-sockets", auth_template)
        self.assertIn("EnvironmentFile=-%S/state/authproxy.env", auth_template)
        self.assertIn("--env-file %S/state/authproxy.env", auth_template)
        self.assertIn("--env-file %S/state/authproxy_secrets.env", auth_template)
        self.assertIn("AUTH_PROXY_AGENT_REGISTRY=/app/authproxy/agents.json", auth_template)
        self.assertIn("--volume %S/state/authproxy:/app/authproxy:ro,z", auth_template)
        self.assertNotIn("authproxy_agents.json", auth_template)
        self.assertIn("AUTH_PROXY_PORT=9119", auth_template)
        self.assertIn("--volume %S/state/dashboard-sockets:/sockets:z", auth_template)
        self.assertIn("${HERMES_AGENT_AUTH_IMAGE}", auth_template)
        self.assertIn("python /app/authproxy.py", auth_template)

        self.assertIn("Type=oneshot", pod_template)
        self.assertIn("RemainAfterExit=yes", pod_template)
        self.assertNotIn("hermes-auth@%i.service", pod_template)
        self.assertIn("--name hermes-pod-%i", pod_template)
        self.assertNotIn("--publish 127.0.0.1:${AGENT_DASHBOARD_HOST_PORT}:9120", pod_template)

        self.assertIn("Description=Hermes dashboard unix socket sidecar %i", socket_template)
        self.assertIn("Requires=hermes-pod@%i.service hermes@%i.service", socket_template)
        self.assertIn("PartOf=hermes@%i.service", socket_template)
        self.assertIn("SuccessExitStatus=143 SIGTERM", socket_template)
        self.assertIn("KillMode=mixed", socket_template)
        self.assertNotIn("KillMode=none", socket_template)
        self.assertIn("install -d -m 0770 %S/state/dashboard-sockets", socket_template)
        self.assertIn("--name hermes-socket-%i", socket_template)
        self.assertIn("--pod hermes-pod-%i", socket_template)
        self.assertIn("--volume %S/state/dashboard-sockets:/sockets:z", socket_template)
        self.assertIn("${HERMES_AGENT_SOCKET_IMAGE}", socket_template)
        self.assertIn("--env AGENT_ID=%i", socket_template)
        self.assertIn("agent-%i-webapp.sock", socket_template)
        self.assertIn("ExecStopPost=-/usr/bin/rm -f", socket_template)
        self.assertNotIn("ExecStartPost=/bin/sh -c", socket_template)

    def test_hermes_containerfile_uses_expected_base_image(self):
        containerfile = HERMES_CONTAINERFILE_PATH.read_text(encoding="utf-8")

        self.assertIn(
            "FROM docker.io/nousresearch/hermes-agent:v1.0.0@"
            "sha256:0e964bd756f03328d591d12e5457259fdc494f014defc800dfe36798f9d392a8",
            containerfile,
        )
        self.assertIn('prepare_tools(["pnpm"]', containerfile)
        self.assertIn("git apply /tmp/ocr-dependencies.patch", containerfile)
        self.assertIn("_record_selection", containerfile)
        self.assertIn("pytesseract==0.3.13", containerfile)
        self.assertIn("pdf2image==1.17.1", containerfile)
        self.assertIn("@qwen-code/qwen-code@0.29.0", containerfile)
        self.assertIn("/opt/hermes/hermes_cli/web_dist/index.html", containerfile)
        self.assertIn("/opt/hermes/apps/desktop/dist-webapp/index.html", containerfile)
        self.assertNotRegex(containerfile, r"(?m)^(ENTRYPOINT|ENV PATH=|USER hermes)")
        self.assertNotIn("npm run build", containerfile)
        self.assertNotIn("agent-browser", containerfile)

    def test_build_images_script_builds_hermes_from_its_own_context(self):
        build_script = BUILD_IMAGES_PATH.read_text(encoding="utf-8")

        self.assertIn('local containerfile_path="${3:-${context_dir}/Containerfile}"', build_script)
        self.assertIn('--file "${containerfile_path}"', build_script)
        # Never use the repository root as build context: it drags .git and
        # ui/node_modules into every buildah invocation.
        self.assertIn('build_component_image "hermes-agent-hermes" "containers/hermes"', build_script)
        self.assertNotIn('build_component_image "hermes-agent-hermes" "."', build_script)
        self.assertTrue((HERMES_CONTAINERFILE_PATH.parent / "favicon.ico").is_file())

    def test_auth_containerfile_installs_proxy_runtime(self):
        containerfile = AUTH_CONTAINERFILE_PATH.read_text(encoding="utf-8")

        self.assertIn("FROM docker.io/python:3.12-slim", containerfile)
        self.assertIn('org.opencontainers.image.title="hermes-agent-auth"', containerfile)
        self.assertIn("aiohttp==3.12.13", containerfile)
        self.assertIn("fastapi==0.115.12", containerfile)
        self.assertIn("ldap3==2.9.1", containerfile)
        self.assertIn("COPY authproxy.py /app/authproxy.py", containerfile)

    def test_socket_containerfile_installs_relay_runtime(self):
        containerfile = SOCKET_CONTAINERFILE_PATH.read_text(encoding="utf-8")

        self.assertIn("FROM docker.io/alpine:3.21", containerfile)
        self.assertIn('org.opencontainers.image.title="hermes-agent-socket"', containerfile)
        self.assertIn("apk add --no-cache haproxy", containerfile)
        self.assertIn('ENTRYPOINT ["/usr/local/bin/hermes-socket-relay"]', containerfile)

    def test_build_images_script_publishes_socket_image_and_one_tcp_port(self):
        build_script = BUILD_IMAGES_PATH.read_text(encoding="utf-8")

        self.assertIn('"${repobase}/hermes-agent-socket:${imagetag}"', build_script)
        self.assertIn('build_component_image "hermes-agent-socket" "containers/socket"', build_script)
        self.assertIn('--label="org.nethserver.tcp-ports-demand=1"', build_script)

    def test_build_images_workflow_publishes_release_tag_and_latest_alias_from_main(self):
        workflow = BUILD_IMAGES_WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn('imagetag="${IMAGETAG:-${GITHUB_REF_NAME}}"', workflow)
        self.assertIn('buildah push "${image}" "docker://${image}:${IMAGETAG}"', workflow)
        self.assertIn('if [[ "${IMAGETAG}" == "main" || "${IMAGETAG}" == "master" ]]; then', workflow)
        self.assertIn('buildah push "${image}" "docker://${image}:latest"', workflow)

    def test_publish_images_workflow_builds_from_release_tags(self):
        workflow = PUBLISH_IMAGES_WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("release:", workflow)
        self.assertIn("types: [published]", workflow)
        self.assertNotIn("  push:\n", workflow)
        self.assertIn("uses: ./.github/workflows/build-images.yml", workflow)
        self.assertIn("imagetag: ${{ github.event.release.tag_name || github.ref_name }}", workflow)

    def test_create_testing_release_workflow_uses_ns8_release_module_on_main_push(self):
        workflow = CREATE_TESTING_RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("push:", workflow)
        self.assertIn("branches: [main]", workflow)
        self.assertIn("NS8_MODULE_RELEASES_TOKEN", workflow)
        self.assertIn("gh extension install NethServer/gh-ns8-release-module", workflow)
        self.assertIn("gh ns8-release-module create --repo ${{ github.repository }} --testing", workflow)

    def test_ci_harness_supports_yarn4_and_current_ns8(self):
        for workflow_path in (TEST_WORKFLOW_PATH, RENOVATE_UI_WORKFLOW_PATH):
            workflow = workflow_path.read_text(encoding="utf-8")
            self.assertLess(workflow.index("corepack enable"), workflow.index("uses: actions/setup-node@v4"))

        kickstart = KICKSTART_PATH.read_text(encoding="utf-8")
        self.assertIn("runagent -m ${module_id} sh -lc", kickstart)
        self.assertNotIn("runuser -u", kickstart)
        self.assertIn(r"-w '\%{http_code}'", kickstart)
        self.assertNotIn("-w '%{http_code}'", kickstart)

    def test_smarthost_changed_event_restarts_active_primary_units(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            Path("agents/1").mkdir(parents=True)
            Path("agents/2").mkdir(parents=True)

            bin_dir = Path(temp_dir) / "bin"
            bin_dir.mkdir()
            command_log_path = Path(temp_dir) / "commands.log"

            write_executable(
                bin_dir / "runagent",
                '#!/bin/sh\nprintf \'runagent %s\\n\' "$*" >> "$TEST_LOG"\nexit 0\n',
            )
            write_executable(
                bin_dir / "systemctl",
                '#!/bin/sh\nprintf \'systemctl %s\\n\' "$*" >> "$TEST_LOG"\ncase "$*" in\n  "--user is-active --quiet hermes@1.service")\n    exit 0\n    ;;\n  "--user is-active --quiet hermes@2.service")\n    exit 3\n    ;;\n  "--user restart hermes@1.service")\n    exit 0\n    ;;\nesac\nexit 1\n',
            )

            subprocess.run(
                [str(SMARTHOST_CHANGED_EVENT_PATH)],
                check=True,
                env={
                    **os.environ,
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                    "TEST_LOG": str(command_log_path),
                },
            )

            logged_commands = command_log_path.read_text(encoding="utf-8").splitlines()

            self.assertEqual(
                logged_commands,
                [
                    "runagent discover-smarthost",
                    "systemctl --user is-active --quiet hermes@1.service",
                    "systemctl --user restart hermes@1.service",
                    "systemctl --user is-active --quiet hermes@2.service",
                ],
            )
            self.assertNotIn("hermes-agent@", command_log_path.read_text(encoding="utf-8"))

    def test_discover_smarthost_merges_password_into_shared_secrets(self):
        smarthost = {
            "enabled": True,
            "host": "smtp.example.org",
            "port": 587,
            "username": "mailer",
            "password": "smtp-secret",
            "encrypt_smtp": "starttls",
            "tls_verify": True,
        }
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            working_directory(temp_dir),
            stubbed_agent_module(
                redis_connect=mock.Mock(return_value="rdb"),
                get_smarthost_settings=mock.Mock(return_value=smarthost),
                mset_env=mock.Mock(),
                read_envfile=read_envfile,
                write_envfile=write_envfile,
            ) as agent_stub,
        ):
            write_envfile(self.state.SHARED_SECRETS_ENVFILE, {"HERMES_AUTH_SESSION_SECRET": "session"})

            run_script(DISCOVER_SMARTHOST_PATH)

            shared_secrets = read_envfile(self.state.SHARED_SECRETS_ENVFILE)
            self.assertEqual(shared_secrets["SMTP_PASSWORD"], "smtp-secret")
            self.assertEqual(shared_secrets["HERMES_AUTH_SESSION_SECRET"], "session")
            self.assertFalse(Path("secrets.env").exists(), "legacy secrets.env must not be written")
            self.assertEqual(oct(self.state.SECRETS_DIR.stat().st_mode & 0o777), "0o700")
            agent_stub.redis_connect.assert_called_once_with(use_replica=True)
            agent_stub.mset_env.assert_called_once_with(
                {
                    "SMTP_ENABLED": "1",
                    "SMTP_HOST": "smtp.example.org",
                    "SMTP_PORT": 587,
                    "SMTP_USERNAME": "mailer",
                    "SMTP_ENCRYPTION": "starttls",
                    "SMTP_TLSVERIFY": "1",
                }
            )

            # A cleared smarthost password must not linger in the secrets file.
            smarthost["password"] = ""
            run_script(DISCOVER_SMARTHOST_PATH)
            shared_secrets = read_envfile(self.state.SHARED_SECRETS_ENVFILE)
            self.assertNotIn("SMTP_PASSWORD", shared_secrets)
            self.assertEqual(shared_secrets["HERMES_AUTH_SESSION_SECRET"], "session")

    def test_migrate_secrets_dir_merges_legacy_shared_secrets(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            working_directory(temp_dir),
            stubbed_agent_module(
                read_envfile=read_envfile,
                write_envfile=write_envfile,
            ),
        ):
            write_envfile(Path("secrets.env"), {"SMTP_PASSWORD": "fresh-pass"})
            write_envfile(
                self.state.SHARED_SECRETS_ENVFILE, {"HERMES_AUTH_SESSION_SECRET": "session", "SMTP_PASSWORD": "stale"}
            )
            write_envfile(Path("agent_3_secrets.env"), {"HERMES_AGENT_SECRET": "three"})

            run_script(MIGRATE_SECRETS_DIR_SCRIPT_PATH)

            shared_secrets = read_envfile(self.state.SHARED_SECRETS_ENVFILE)
            self.assertEqual(shared_secrets, {"HERMES_AUTH_SESSION_SECRET": "session", "SMTP_PASSWORD": "fresh-pass"})
            self.assertFalse(Path("secrets.env").exists())
            self.assertEqual(read_envfile(self.state.SECRETS_DIR / "3.env"), {"HERMES_AGENT_SECRET": "three"})
            self.assertFalse(Path("agent_3_secrets.env").exists())

            # Re-running with nothing left to migrate is a no-op.
            run_script(MIGRATE_SECRETS_DIR_SCRIPT_PATH)
            self.assertEqual(read_envfile(self.state.SHARED_SECRETS_ENVFILE), shared_secrets)

    def test_write_private_textfile_rejects_symlink_target(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            agent_dir = Path("agents") / "5"
            agent_dir.mkdir(parents=True)
            target_path = agent_dir / "agent.env"
            Path("outside.env").write_text("SAFE=1\n", encoding="utf-8")
            os.symlink(Path(temp_dir) / "outside.env", target_path)

            with self.assertRaisesRegex(ValueError, "unsafe file path"):
                self.state.write_private_textfile(target_path, "AGENT_NAME=Blocked\n")

            self.assertEqual(Path("outside.env").read_text(encoding="utf-8"), "SAFE=1\n")

    def test_sync_agent_runtime_files_writes_public_env_and_secrets(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {
                    "id": 1,
                    "name": "Alice User",
                    "role": "developer",
                    "status": "start",
                    "allowed_user": "alice",
                },
            )
            write_envfile(
                self.state.ENVIRONMENT_FILE,
                {
                    "TIMEZONE": "UTC",
                    "BASE_VIRTUALHOST": "agents.example.org",
                    "USER_DOMAIN": "example.org",
                    "SMTP_ENABLED": "1",
                    "SMTP_HOST": "smtp.example.org",
                },
            )
            write_envfile(self.state.SHARED_SECRETS_ENVFILE, {"SMTP_PASSWORD": "secret-pass"})

            with (
                mocked_ldap_modules(
                    domains={
                        "example.org": {
                            "domain_name": "example.org",
                            "host": "127.0.0.1",
                            "port": 389,
                            "base_dn": "dc=example,dc=org",
                            "schema": "rfc2307",
                            "bind_dn": "cn=ldapservice,dc=example,dc=org",
                            "bind_password": "ldap-secret",
                        }
                    },
                    users_by_domain={"example.org": [{"user": "alice", "display_name": "Alice User", "locked": False}]},
                ),
                mock.patch.object(self.sync.agent, "read_envfile", side_effect=read_envfile, create=True),
                mock.patch.object(
                    self.sync.agent,
                    "write_envfile",
                    side_effect=write_envfile,
                    create=True,
                ),
            ):
                self.sync.sync_agent_runtime_files()

            public_env = read_envfile(Path("agents") / "1" / "agent.env")
            agent_secrets = read_envfile(self.state.SECRETS_DIR / "1.env")
            authproxy_env = read_envfile(Path("authproxy.env"))
            authproxy_secrets = read_envfile(Path("authproxy_secrets.env"))
            authproxy_agents = json.loads(self.state.AUTHPROXY_AGENTS_FILE.read_text(encoding="utf-8"))
            shared_secrets = read_envfile(self.state.SHARED_SECRETS_ENVFILE)

            self.assertEqual(public_env["AGENT_NAME"], "Alice User")
            self.assertEqual(public_env["AGENT_ROLE"], "developer")
            self.assertEqual(public_env["AGENT_ALLOWED_USER"], "alice")
            self.assertEqual(public_env["SMTP_HOST"], "smtp.example.org")
            self.assertEqual(public_env["USER_DOMAIN"], "example.org")
            # Agents must never learn how to reach the directory service.
            self.assertFalse([key for key in public_env if key.startswith("LDAP_")])
            self.assertFalse([key for key in agent_secrets if key.startswith("LDAP_")])
            self.assertEqual(
                set(public_env),
                {
                    "AGENT_ALLOWED_USER",
                    "AGENT_ID",
                    "AGENT_NAME",
                    "AGENT_ROLE",
                    "BASE_VIRTUALHOST",
                    "HERMES_DASHBOARD_HOST",
                    "HERMES_DASHBOARD_PORT",
                    "SMTP_ENABLED",
                    "SMTP_HOST",
                    "TIMEZONE",
                    "TZ",
                    "USER_DOMAIN",
                },
            )
            self.assertEqual(agent_secrets["SMTP_PASSWORD"], "secret-pass")
            self.assertTrue(agent_secrets["HERMES_AGENT_SECRET"])
            self.assertTrue(agent_secrets["API_SERVER_KEY"])
            self.assertGreaterEqual(len(agent_secrets["HERMES_DASHBOARD_BASIC_AUTH_PASSWORD"]), 32)
            self.assertGreaterEqual(len(agent_secrets["HERMES_DASHBOARD_BASIC_AUTH_SECRET"]), 32)
            self.assertNotEqual(
                agent_secrets["HERMES_DASHBOARD_BASIC_AUTH_PASSWORD"],
                agent_secrets["HERMES_DASHBOARD_BASIC_AUTH_SECRET"],
            )
            self.assertEqual(
                set(agent_secrets),
                {
                    "API_SERVER_KEY",
                    "HERMES_AGENT_SECRET",
                    "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD",
                    "HERMES_DASHBOARD_BASIC_AUTH_SECRET",
                    "SMTP_PASSWORD",
                },
            )
            self.assertEqual(authproxy_env["AUTH_PROXY_PUBLIC_HOST"], "agents.example.org")
            self.assertEqual(authproxy_env["USER_DOMAIN"], "example.org")
            self.assertEqual(authproxy_env["LDAP_HOST"], "10.0.2.2")
            self.assertEqual(authproxy_secrets["LDAP_BIND_DN"], "cn=ldapservice,dc=example,dc=org")
            self.assertTrue(authproxy_secrets["HERMES_AUTH_SESSION_SECRET"])
            self.assertNotEqual(
                authproxy_secrets["HERMES_AUTH_SESSION_SECRET"],
                agent_secrets["HERMES_DASHBOARD_BASIC_AUTH_SECRET"],
            )
            self.assertEqual(
                authproxy_secrets["AUTH_PROXY_AGENT_PASSWORD_1"],
                agent_secrets["HERMES_DASHBOARD_BASIC_AUTH_PASSWORD"],
            )
            self.assertEqual(
                authproxy_agents,
                {
                    "agents": [
                        {
                            "id": 1,
                            "name": "Alice User",
                            "allowed_user": "alice",
                            "status": "start",
                            "upstream_socket": "/sockets/agent-1.sock",
                            "webapp_socket": "/sockets/agent-1-webapp.sock",
                        }
                    ]
                },
            )
            self.assertEqual(shared_secrets["SMTP_PASSWORD"], "secret-pass")
            self.assertTrue(shared_secrets["HERMES_AUTH_SESSION_SECRET"])
            self.assertTrue((Path("agents") / "1" / "agent.env").is_file())
            self.assertTrue((self.state.SECRETS_DIR / "1.env").is_file())
            managed_config_path = Path("agents") / "1" / "managed" / "config.yaml"
            managed_config = json.loads(managed_config_path.read_text(encoding="utf-8"))
            self.assertEqual(managed_config["dashboard"]["public_url"], "https://agents.example.org/dashboard")
            self.assertEqual(managed_config["ns8_webapp"]["public_url"], "https://agents.example.org")
            self.assertNotIn("webapp", managed_config)
            self.assertEqual(managed_config_path.stat().st_mode & 0o777, 0o644)
            managed_env = read_envfile(managed_config_path.with_name(".env"))
            self.assertEqual(managed_env["HERMES_DASHBOARD_BASIC_AUTH_USERNAME"], "ns8")
            self.assertEqual(managed_env["HERMES_DASHBOARD_BASIC_AUTH_TTL_SECONDS"], "28800")
            for name in ("HERMES_DASHBOARD_BASIC_AUTH_PASSWORD", "HERMES_DASHBOARD_BASIC_AUTH_SECRET"):
                self.assertEqual(managed_env[name], agent_secrets[name])
            self.assertIn(":/etc/ns8-hermes/.env:ro,z", SERVICE_TEMPLATE_PATH.read_text(encoding="utf-8"))
            self.assertFalse((Path("agents") / "1" / "home").exists())

    def test_sync_agent_runtime_files_creates_missing_agent_secrets_envfile(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {
                    "id": 1,
                    "name": "Alice User",
                    "role": "developer",
                    "status": "start",
                    "allowed_user": "",
                },
            )
            write_envfile(
                self.state.ENVIRONMENT_FILE,
                {
                    "TIMEZONE": "UTC",
                    "SMTP_HOST": "smtp.example.org",
                },
            )
            write_envfile(self.state.SHARED_SECRETS_ENVFILE, {"SMTP_PASSWORD": "secret-pass"})

            with (
                mock.patch.object(
                    self.sync.agent,
                    "read_envfile",
                    side_effect=strict_read_envfile,
                    create=True,
                ),
                mock.patch.object(
                    self.sync.agent,
                    "write_envfile",
                    side_effect=write_envfile,
                    create=True,
                ),
            ):
                self.sync.sync_agent_runtime_files(agent_id=1)

            public_env = read_envfile(Path("agents") / "1" / "agent.env")
            agent_secrets = read_envfile(self.state.SECRETS_DIR / "1.env")

            self.assertEqual(public_env["AGENT_NAME"], "Alice User")
            self.assertEqual(agent_secrets["SMTP_PASSWORD"], "secret-pass")
            self.assertTrue(agent_secrets["HERMES_AGENT_SECRET"])
            self.assertTrue(agent_secrets["API_SERVER_KEY"])
            self.assertTrue(read_envfile(Path("authproxy_secrets.env"))["HERMES_AUTH_SESSION_SECRET"])

    def test_sync_agent_runtime_files_generates_unique_api_server_keys_per_agent(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            for agent_id, name in ((1, "Alice User"), (2, "Bob User")):
                self.state.write_jsonfile(
                    Path("agents") / str(agent_id) / "metadata.json",
                    {
                        "id": agent_id,
                        "name": name,
                        "role": "developer",
                        "status": "start",
                        "allowed_user": "",
                    },
                )

            write_envfile(self.state.ENVIRONMENT_FILE, {"TIMEZONE": "UTC"})
            write_envfile(self.state.SHARED_SECRETS_ENVFILE, {})

            with (
                mock.patch.object(
                    self.sync.agent,
                    "read_envfile",
                    side_effect=strict_read_envfile,
                    create=True,
                ),
                mock.patch.object(
                    self.sync.agent,
                    "write_envfile",
                    side_effect=write_envfile,
                    create=True,
                ),
            ):
                self.sync.sync_agent_runtime_files()

            first_agent_secrets = read_envfile(self.state.SECRETS_DIR / "1.env")
            second_agent_secrets = read_envfile(self.state.SECRETS_DIR / "2.env")

            self.assertTrue(first_agent_secrets["API_SERVER_KEY"])
            self.assertTrue(second_agent_secrets["API_SERVER_KEY"])
            self.assertNotEqual(first_agent_secrets["API_SERVER_KEY"], second_agent_secrets["API_SERVER_KEY"])

    def test_sync_agent_runtime_files_preserves_generated_agent_secret_on_rerun(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "3" / "metadata.json",
                {
                    "id": 3,
                    "name": "Carol Agent",
                    "role": "researcher",
                    "status": "start",
                    "allowed_user": "",
                },
            )
            write_envfile(
                self.state.ENVIRONMENT_FILE,
                {"TIMEZONE": "UTC"},
            )
            write_envfile(self.state.SHARED_SECRETS_ENVFILE, {"SMTP_PASSWORD": "old-pass"})

            with (
                mock.patch.object(
                    self.sync.agent,
                    "read_envfile",
                    side_effect=strict_read_envfile,
                    create=True,
                ),
                mock.patch.object(
                    self.sync.agent,
                    "write_envfile",
                    side_effect=write_envfile,
                    create=True,
                ),
            ):
                self.sync.sync_agent_runtime_files(agent_id=3)
                first_sync_secrets = read_envfile(self.state.SECRETS_DIR / "3.env")

                write_envfile(self.state.SHARED_SECRETS_ENVFILE, {"SMTP_PASSWORD": "new-pass"})
                self.sync.sync_agent_runtime_files(agent_id=3)

            agent_secrets = read_envfile(self.state.SECRETS_DIR / "3.env")
            self.assertEqual(agent_secrets["HERMES_AGENT_SECRET"], first_sync_secrets["HERMES_AGENT_SECRET"])
            self.assertEqual(agent_secrets["API_SERVER_KEY"], first_sync_secrets["API_SERVER_KEY"])
            self.assertEqual(agent_secrets["SMTP_PASSWORD"], "new-pass")
            self.assertEqual(
                set(agent_secrets),
                {
                    "API_SERVER_KEY",
                    "HERMES_AGENT_SECRET",
                    "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD",
                    "HERMES_DASHBOARD_BASIC_AUTH_SECRET",
                    "SMTP_PASSWORD",
                },
            )

    def test_seed_agent_home_action_uses_public_envfile_and_templates_mount(self):
        with mock.patch("sys.stdin", io.StringIO("{}")):
            seed_action = runpy.run_path(
                str(SEED_AGENT_HOME_ACTION_PATH),
                run_name="seed_agent_home_fixture",
            )

        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            write_envfile(
                Path("agents") / "1" / "agent.env",
                {
                    "AGENT_ID": "1",
                    "AGENT_NAME": "Seed Agent",
                    "AGENT_ROLE": "developer",
                },
            )

            request = json.dumps(
                {
                    "agents": [
                        {
                            "id": 1,
                            "name": "Seed Agent",
                            "role": "developer",
                            "status": "start",
                        }
                    ]
                }
            )

            with (
                mock.patch.dict(
                    os.environ,
                    {"HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test"},
                    clear=False,
                ),
                mock.patch("sys.stdin", io.StringIO(request)),
                mock.patch("subprocess.run") as run_command,
            ):
                runpy.run_path(str(SEED_AGENT_HOME_ACTION_PATH), run_name="__main__")

            self.assertEqual(run_command.call_count, 2)

            prepare_command = run_command.call_args_list[0].args[0]
            self.assertEqual(prepare_command[:2], ["podman", "run"])
            self.assertIn("--name", prepare_command)
            self.assertIn("hermes-agent-home-prepare-1", prepare_command)
            self.assertIn("--network=none", prepare_command)
            self.assertIn("--user", prepare_command)
            self.assertEqual(prepare_command[prepare_command.index("--user") + 1], "hermes")
            self.assertIn("--entrypoint", prepare_command)
            self.assertIn("/bin/sh", prepare_command)
            self.assertIn("--env", prepare_command)
            self.assertIn("AGENT_ID=1", prepare_command)
            self.assertIn("hermes-agents-home:/opt/agents:z", prepare_command)
            self.assertEqual(prepare_command[-2], "-c")
            self.assertEqual(prepare_command[-1], seed_action["PREPARE_HOME_SCRIPT"])

            command = run_command.call_args_list[1].args[0]
            self.assertEqual(command[:2], ["podman", "run"])
            self.assertIn("--name", command)
            self.assertIn("hermes-agent-seed-1", command)
            self.assertIn("--network=none", command)
            self.assertIn("--user", command)
            self.assertEqual(command[command.index("--user") + 1], "hermes")
            self.assertIn("--entrypoint", command)
            self.assertIn("/bin/sh", command)
            self.assertIn("--env-file", command)
            self.assertIn(str((Path(temp_dir) / "agents" / "1" / "agent.env").resolve()), command)
            self.assertNotIn(str((Path(temp_dir) / "secrets" / "1.env").resolve()), command)
            self.assertIn("HERMES_HOME=/opt/data", command)
            self.assertIn("type=volume,src=hermes-agents-home,dst=/opt/data,subpath=1", command)
            self.assertIn(f"{(ROOT / 'imageroot' / 'templates').resolve()}:/templates:ro,z", command)
            self.assertEqual(command[-2], "-c")
            self.assertEqual(command[-1], seed_action["SEED_SCRIPT"])
            self.assertEqual(run_command.call_args_list[0].kwargs, {"check": True})
            self.assertEqual(run_command.call_args_list[1].kwargs, {"check": True})

    def test_seed_agent_home_script_only_creates_missing_files(self):
        with mock.patch("sys.stdin", io.StringIO("{}")):
            seed_action = runpy.run_path(
                str(SEED_AGENT_HOME_ACTION_PATH),
                run_name="seed_agent_home_script_check",
            )

        seed_script = seed_action["SEED_SCRIPT"]

        self.assertIn('ensure_safe_target "${HERMES_HOME}/SOUL.md"', seed_script)
        self.assertIn('if [ ! -e "${HERMES_HOME}/SOUL.md" ]; then', seed_script)
        self.assertIn('ensure_safe_target "${HERMES_HOME}/.env"', seed_script)
        self.assertIn('if [ ! -e "${HERMES_HOME}/.env" ]; then', seed_script)

    def test_prepare_home_sets_default_tap_only_for_new_homes(self):
        action = runpy.run_path(str(SEED_AGENT_HOME_ACTION_PATH))
        with tempfile.TemporaryDirectory() as volume:
            script = action["PREPARE_HOME_SCRIPT"].replace("/opt/agents", volume)

            def prepare_home():
                subprocess.run(["/bin/sh", "-eu", "-c", script], check=True, env={**os.environ, "AGENT_ID": "1"})

            prepare_home()
            taps = Path(volume) / "1/skills/.hub/taps.json"
            self.assertEqual(json.loads(taps.read_text()), {"taps": [{"repo": "NethServer/agents", "path": "skills/"}]})

            custom = '{"taps":[{"repo":"example/skills","path":"skills/"}]}'
            taps.write_text(custom)
            prepare_home()
            self.assertEqual(taps.read_text(), custom)

            taps.unlink()
            prepare_home()
            self.assertFalse(taps.exists())

    def test_seed_agent_home_script_preserves_existing_files_on_rerun(self):
        with mock.patch("sys.stdin", io.StringIO("{}")):
            seed_action = runpy.run_path(
                str(SEED_AGENT_HOME_ACTION_PATH),
                run_name="seed_agent_home_script_execution",
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "opt-data"
            data_dir.mkdir()
            seed_script = seed_action["SEED_SCRIPT"].replace(
                "/templates",
                str((ROOT / "imageroot" / "templates").resolve()),
            )

            run_seed_script(
                seed_script,
                data_dir,
                agent_id=1,
                agent_name="Seed Agent",
                agent_role="developer",
            )

            self.assertIn("AGENT_NAME=Seed Agent", (data_dir / ".env").read_text(encoding="utf-8"))
            self.assertIn(
                "Your name is Seed Agent, you are an Hermes Agent that runs on NethServer8",
                (data_dir / "SOUL.md").read_text(encoding="utf-8"),
            )

            (data_dir / "SOUL.md").write_text("customized soul\n", encoding="utf-8")
            (data_dir / ".env").write_text("CUSTOM=true\n", encoding="utf-8")

            run_seed_script(
                seed_script,
                data_dir,
                agent_id=1,
                agent_name="Renamed Agent",
                agent_role="marketing",
            )

            self.assertEqual((data_dir / "SOUL.md").read_text(encoding="utf-8"), "customized soul\n")
            self.assertEqual((data_dir / ".env").read_text(encoding="utf-8"), "CUSTOM=true\n")

    def test_ensure_agent_home_ownership_uses_image_hermes_uid(self):
        with (
            mock.patch.dict(
                os.environ,
                {"HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test"},
                clear=False,
            ),
            mock.patch("sys.argv", [str(ENSURE_AGENT_HOME_OWNERSHIP_PATH), "--agent-id", "2"]),
            mock.patch("subprocess.run") as run_mock,
            self.assertRaises(SystemExit) as exit_context,
        ):
            runpy.run_path(str(ENSURE_AGENT_HOME_OWNERSHIP_PATH), run_name="__main__")

        self.assertEqual(exit_context.exception.code, 0)
        command = run_mock.call_args.args[0]
        self.assertIn("podman", command)
        self.assertIn("run", command)
        self.assertIn("--user", command)
        self.assertEqual(command[command.index("--user") + 1], "root")
        self.assertIn("--entrypoint", command)
        self.assertEqual(command[command.index("--entrypoint") + 1], "/bin/sh")
        self.assertIn("hermes-agents-home:/opt/agents:z", command)
        self.assertIn("AGENT_ID=2", command)
        self.assertIn("quay.io/example/hermes:test", command)
        ownership_script = command[-1]
        self.assertIn("id -u hermes", ownership_script)
        self.assertIn("id -g hermes", ownership_script)
        self.assertIn('chown "$uid:$gid" "$root_dir"', ownership_script)
        self.assertIn("chown -R", ownership_script)
        self.assertIn('root_dir="/opt/agents"', ownership_script)
        self.assertIn('agent_dir="${root_dir}/${AGENT_ID}"', ownership_script)
        self.assertNotIn("10000", ownership_script)
        self.assertNotIn("hermes update", ownership_script)

    def test_update_module_script_repairs_known_agent_home_ownership_before_restart(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {"id": 1, "name": "One", "role": "developer", "status": "start"},
            )
            self.state.ensure_private_directory(Path("agents") / "3")

            with mock.patch(
                "subprocess.run", side_effect=lambda *args, **kwargs: types.SimpleNamespace(returncode=0)
            ) as run_mock:
                runpy.run_path(str(UPDATE_OWNERSHIP_SCRIPT_PATH), run_name="__main__")

            logged_commands = [call.args[0] for call in run_mock.call_args_list]
            self.assertEqual(
                logged_commands,
                [
                    ["systemctl", "--user", "is-active", "--quiet", "hermes@1.service"],
                    ["systemctl", "--user", "stop", "hermes-socket@1.service"],
                    ["systemctl", "--user", "stop", "hermes@1.service"],
                    ["systemctl", "--user", "reset-failed", "hermes-socket@1.service"],
                    ["systemctl", "--user", "reset-failed", "hermes@1.service"],
                    ["runagent", "ensure-agent-home-ownership", "--agent-id", "1"],
                    ["systemctl", "--user", "is-active", "--quiet", "hermes@3.service"],
                    ["systemctl", "--user", "stop", "hermes-socket@3.service"],
                    ["systemctl", "--user", "stop", "hermes@3.service"],
                    ["systemctl", "--user", "reset-failed", "hermes-socket@3.service"],
                    ["systemctl", "--user", "reset-failed", "hermes@3.service"],
                    ["runagent", "ensure-agent-home-ownership", "--agent-id", "3"],
                ],
            )
            checked_indexes = {5, 11}
            for index, call in enumerate(run_mock.call_args_list):
                self.assertEqual(call.kwargs.get("check"), index in checked_indexes)

    def test_update_module_script_restarts_enabled_runtime_services(self):
        enabled_units = {
            "hermes@1.service": 0,
            "hermes-socket@1.service": 0,
            "hermes@3.service": 1,
            "hermes-socket@3.service": 0,
            "hermes-auth.service": 0,
        }

        def run_side_effect(*args, **kwargs):
            command = args[0]
            if command[:4] == ["systemctl", "--user", "is-enabled", "--quiet"]:
                return types.SimpleNamespace(returncode=enabled_units[command[4]])

            return types.SimpleNamespace(returncode=0)

        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {"id": 1, "name": "One", "role": "developer", "status": "start"},
            )
            self.state.ensure_private_directory(Path("agents") / "3")

            with mock.patch("subprocess.run", side_effect=run_side_effect) as run_mock:
                runpy.run_path(str(UPDATE_RESTART_SCRIPT_PATH), run_name="__main__")

        logged_commands = [call.args[0] for call in run_mock.call_args_list]
        self.assertEqual(
            logged_commands,
            [
                ["systemctl", "--user", "is-enabled", "--quiet", "hermes@1.service"],
                ["systemctl", "--user", "restart", "hermes@1.service"],
                ["systemctl", "--user", "is-enabled", "--quiet", "hermes-socket@1.service"],
                ["systemctl", "--user", "restart", "hermes-socket@1.service"],
                ["systemctl", "--user", "is-enabled", "--quiet", "hermes@3.service"],
                ["systemctl", "--user", "is-enabled", "--quiet", "hermes-socket@3.service"],
                ["systemctl", "--user", "restart", "hermes-socket@3.service"],
                ["systemctl", "--user", "is-enabled", "--quiet", "hermes-auth.service"],
                ["systemctl", "--user", "restart", "hermes-auth.service"],
            ],
        )
        for index, call in enumerate(run_mock.call_args_list):
            self.assertEqual(call.kwargs.get("check"), index in {1, 3, 6, 8})

    def test_seed_agent_home_action_requires_generated_public_envfile(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            request = json.dumps({"agents": [{"id": 1}]})
            stderr = io.StringIO()

            with (
                mock.patch.dict(
                    os.environ,
                    {"HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test"},
                    clear=False,
                ),
                mock.patch("sys.stdin", io.StringIO(request)),
                mock.patch("sys.stderr", stderr),
                self.assertRaisesRegex(
                    ValueError,
                    "agent env file not found",
                ),
            ):
                runpy.run_path(str(SEED_AGENT_HOME_ACTION_PATH), run_name="__main__")

            self.assertIn(
                "configure-module/75seed-agent-home failed: agent env file not found",
                stderr.getvalue(),
            )

    def test_create_module_podman_version_check_logs_requirement_failures(self):
        stderr = io.StringIO()

        with (
            mock.patch("sys.stdin", io.StringIO("{}")),
            mock.patch("sys.stderr", stderr),
            mock.patch(
                "subprocess.run",
                return_value=types.SimpleNamespace(stdout="5.0.0\n"),
            ),
            self.assertRaisesRegex(RuntimeError, "Podman 5.1 or newer"),
        ):
            runpy.run_path(str(CREATE_MODULE_ACTION_DIR / "05check-podman-version"), run_name="__main__")

        self.assertIn(
            "create-module/05check-podman-version failed: Podman 5.1 or newer is required by ns8-hermes-agent",
            stderr.getvalue(),
        )

    def test_persist_shared_env_tracks_previous_lets_encrypt_on_host_change(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        agent_stub.unset_env = mock.Mock(side_effect=unset_env_side_effect)
        sys.modules["agent"] = agent_stub

        try:
            request = json.dumps(
                {
                    "base_virtualhost": "new.example.org",
                    "lets_encrypt": True,
                    "agents": [],
                }
            )

            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "TIMEZONE": "UTC",
                        self.state.BASE_VIRTUALHOST_ENV: "old.example.org",
                        self.state.LETS_ENCRYPT_ENV: "true",
                    },
                    clear=False,
                ),
                mock.patch("sys.stdin", io.StringIO(request)),
            ):
                runpy.run_path(str(PERSIST_SHARED_ENV_PATH), run_name="__main__")

            self.assertIn(
                mock.call(self.state.BASE_VIRTUALHOST_PREVIOUS_ENV, "old.example.org"),
                agent_stub.set_env.call_args_list,
            )
            self.assertIn(
                mock.call(self.state.BASE_VIRTUALHOST_ENV, "new.example.org"),
                agent_stub.set_env.call_args_list,
            )
            self.assertIn(
                mock.call(self.state.LETS_ENCRYPT_PREVIOUS_ENV, "true"),
                agent_stub.set_env.call_args_list,
            )
            self.assertIn(
                mock.call(self.state.LETS_ENCRYPT_ENV, "true"),
                agent_stub.set_env.call_args_list,
            )
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_reconcile_desired_routes_cleans_up_previous_certificate_on_host_change(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.resolve_agent_id = mock.Mock(return_value="module/traefik1")
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "1" / "metadata.json",
                    {"id": 1, "name": "Route Agent", "role": "developer", "status": "start"},
                )

                request = json.dumps(
                    {
                        "base_virtualhost": "new.example.org",
                        "agents": [
                            {
                                "id": 1,
                                "name": "Route Agent",
                                "role": "developer",
                                "status": "start",
                            }
                        ],
                    }
                )

                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "MODULE_ID": "hermes-agent1",
                            "TCP_PORT": "20001",
                            self.state.BASE_VIRTUALHOST_ENV: "new.example.org",
                            self.state.BASE_VIRTUALHOST_PREVIOUS_ENV: "old.example.org",
                            self.state.LETS_ENCRYPT_ENV: "true",
                            self.state.LETS_ENCRYPT_PREVIOUS_ENV: "true",
                        },
                        clear=False,
                    ),
                    mock.patch("sys.stdin", io.StringIO(request)),
                ):
                    runpy.run_path(str(RECONCILE_DESIRED_ROUTES_PATH), run_name="__main__")

                self.assertEqual(
                    agent_tasks_stub.run.call_args_list,
                    [
                        mock.call(
                            agent_id="module/traefik1",
                            action="delete-route",
                            data={
                                "instance": "hermes-agent1-hermes-auth",
                                "lets_encrypt_cleanup": True,
                            },
                        ),
                        mock.call(
                            agent_id="module/traefik1",
                            action="set-route",
                            data={
                                "instance": "hermes-agent1-hermes-auth",
                                "url": "http://127.0.0.1:20001",
                                "host": "new.example.org",
                                "http2https": True,
                                "lets_encrypt": True,
                            },
                        ),
                    ],
                )
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_reconcile_desired_routes_cleans_up_when_disabling_lets_encrypt(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.resolve_agent_id = mock.Mock(return_value="module/traefik1")
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "1" / "metadata.json",
                    {"id": 1, "name": "Route Agent", "role": "developer", "status": "start"},
                )

                request = json.dumps(
                    {
                        "base_virtualhost": "agents.example.org",
                        "lets_encrypt": False,
                        "agents": [
                            {
                                "id": 1,
                                "name": "Route Agent",
                                "role": "developer",
                                "status": "start",
                            }
                        ],
                    }
                )

                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "MODULE_ID": "hermes-agent1",
                            "TCP_PORT": "20001",
                            self.state.BASE_VIRTUALHOST_ENV: "agents.example.org",
                            self.state.LETS_ENCRYPT_ENV: "false",
                            self.state.LETS_ENCRYPT_PREVIOUS_ENV: "true",
                        },
                        clear=False,
                    ),
                    mock.patch("sys.stdin", io.StringIO(request)),
                ):
                    runpy.run_path(str(RECONCILE_DESIRED_ROUTES_PATH), run_name="__main__")

                self.assertEqual(
                    agent_tasks_stub.run.call_args_list,
                    [
                        mock.call(
                            agent_id="module/traefik1",
                            action="set-route",
                            data={
                                "instance": "hermes-agent1-hermes-auth",
                                "url": "http://127.0.0.1:20001",
                                "host": "agents.example.org",
                                "http2https": True,
                                "lets_encrypt": False,
                                "lets_encrypt_cleanup": True,
                            },
                        ),
                    ],
                )
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_sync_agent_runtime_files_preserves_existing_agent_secret(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "3" / "metadata.json",
                {"id": 3, "name": "Carol Agent", "role": "researcher", "status": "start"},
            )
            write_envfile(
                self.state.ENVIRONMENT_FILE,
                {"TIMEZONE": "UTC"},
            )
            write_envfile(
                self.state.SECRETS_DIR / "3.env",
                {
                    "API_SERVER_KEY": "api-server-key",
                    "HERMES_AGENT_SECRET": "preserved",
                    "SMTP_PASSWORD": "old-pass",
                },
            )
            write_envfile(self.state.SHARED_SECRETS_ENVFILE, {"SMTP_PASSWORD": "new-pass"})

            with (
                mock.patch.object(self.sync.agent, "read_envfile", side_effect=read_envfile, create=True),
                mock.patch.object(
                    self.sync.agent,
                    "write_envfile",
                    side_effect=write_envfile,
                    create=True,
                ),
            ):
                self.sync.sync_agent_runtime_files(agent_id=3)

            agent_secrets = read_envfile(self.state.SECRETS_DIR / "3.env")
            self.assertEqual(agent_secrets["API_SERVER_KEY"], "api-server-key")
            self.assertEqual(agent_secrets["HERMES_AGENT_SECRET"], "preserved")
            self.assertEqual(agent_secrets["SMTP_PASSWORD"], "new-pass")
            self.assertEqual(
                set(agent_secrets),
                {
                    "API_SERVER_KEY",
                    "HERMES_AGENT_SECRET",
                    "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD",
                    "HERMES_DASHBOARD_BASIC_AUTH_SECRET",
                    "SMTP_PASSWORD",
                },
            )

    def test_configure_module_reconciles_removed_and_started_agents(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        agent_stub.unset_env = mock.Mock(side_effect=unset_env_side_effect)
        agent_stub.bind_user_domains = mock.Mock(return_value=True)
        agent_stub.resolve_agent_id = mock.Mock(return_value=None)
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "2" / "metadata.json",
                    {"id": 2, "name": "Old Agent", "role": "default", "status": "stop"},
                )
                write_envfile(Path("agents") / "2" / "agent.env", {"AGENT_NAME": "Old Agent"})
                write_envfile(
                    self.state.SECRETS_DIR / "2.env",
                    {"HERMES_AGENT_SECRET": "old-secret"},
                )

                def run_side_effect(command, **kwargs):
                    if command[:2] == ["runagent", "remove-agent-state"]:
                        return emulate_remove_agent_state(command)
                    if command[:2] == ["runagent", "sync-agent-runtime"]:
                        return emulate_sync_agent_runtime(self.sync, command)
                    return types.SimpleNamespace(returncode=0)

                request = json.dumps(
                    {
                        "user_domain": "",
                        "agents": [
                            {
                                "id": 1,
                                "name": "New Agent",
                                "role": "developer",
                                "status": "start",
                                "allowed_user": "",
                            }
                        ],
                    }
                )

                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "MODULE_ID": "hermes-agent1",
                            "TIMEZONE": "UTC",
                            "HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test",
                        },
                        clear=True,
                    ),
                    mock.patch("subprocess.run", side_effect=run_side_effect) as run_command,
                ):
                    run_action(CONFIGURE_MODULE_ACTION_DIR, request)

                self.assertEqual(
                    self.state.read_jsonfile(Path("agents") / "1" / "metadata.json"),
                    {
                        "id": 1,
                        "name": "New Agent",
                        "role": "developer",
                        "status": "start",
                        "allowed_user": "",
                    },
                )
                self.assertFalse((Path("agents") / "2").exists())
                self.assertFalse((self.state.SECRETS_DIR / "2.env").exists())
                agent_stub.set_env.assert_not_called()
                agent_stub.bind_user_domains.assert_called_once_with([])
                command_list = [call.args[0] for call in run_command.call_args_list]
                self.assertEqual(
                    command_list[:6],
                    [
                        ["systemctl", "--user", "disable", "--now", "hermes-socket@2.service"],
                        ["systemctl", "--user", "disable", "--now", "hermes@2.service"],
                        ["systemctl", "--user", "stop", "hermes-pod@2.service"],
                        ["podman", "pod", "rm", "--force", "hermes-pod-2"],
                        ["podman", "rm", "--force", "hermes-2"],
                        ["podman", "rm", "--force", "hermes-socket-2"],
                    ],
                )
                self.assertEqual(command_list[6], ["runagent", "remove-agent-state", "--agent-id", "2"])
                self.assertEqual(command_list[7], ["podman", "volume", "exists", "hermes-agents-home"])
                self.assertEqual(command_list[8][:2], ["podman", "run"])
                self.assertIn("hermes-agent-cleanup-2", command_list[8])
                self.assertIn(["runagent", "discover-smarthost"], command_list)
                self.assertIn(["runagent", "sync-agent-runtime"], command_list)
                self.assertIn(["systemctl", "--user", "daemon-reload"], command_list)
                self.assertIn(["systemctl", "--user", "enable", "hermes@1.service"], command_list)
                self.assertIn(["systemctl", "--user", "enable", "hermes-socket@1.service"], command_list)
                self.assertIn(["systemctl", "--user", "stop", "hermes-socket@1.service"], command_list)
                self.assertIn(["systemctl", "--user", "stop", "hermes@1.service"], command_list)
                self.assertIn(["systemctl", "--user", "start", "hermes-socket@1.service"], command_list)
                self.assertIn(["systemctl", "--user", "start", "hermes@1.service"], command_list)
                self.assertIn(["systemctl", "--user", "disable", "--now", "hermes-auth.service"], command_list)
                self.assertIn(["podman", "rm", "--force", "hermes-auth"], command_list)
                seed_commands = [
                    command
                    for command in command_list
                    if command[:2] == ["podman", "run"] and "hermes-agent-seed-1" in command
                ]
                self.assertEqual(len(seed_commands), 1)
                self.assertIn("hermes-agent-seed-1", seed_commands[0])
                self.assertIn(str((Path(temp_dir) / "agents" / "1" / "agent.env").resolve()), seed_commands[0])
                self.assertNotIn(str((Path(temp_dir) / "secrets" / "1.env").resolve()), seed_commands[0])
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def run_reconcile_agent_services(self, active_units=None):
        """Run step 95 once; returns the list of executed commands."""
        active_units = set(active_units or [])
        commands = []

        def run_side_effect(command, **kwargs):
            commands.append(command)
            if command[:4] == ["systemctl", "--user", "is-active", "--quiet"]:
                return types.SimpleNamespace(returncode=0 if command[4] in active_units else 3)
            return types.SimpleNamespace(returncode=0)

        with (
            stubbed_agent_module(unset_env=mock.Mock()),
            mock.patch("subprocess.run", side_effect=run_side_effect),
            mock.patch("sys.stdin", io.StringIO("{}")),
        ):
            runpy.run_path(str(RECONCILE_AGENT_SERVICES_PATH), run_name="__main__")

        return commands

    def test_reconcile_agent_services_restarts_only_changed_or_inactive_agents(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            working_directory(temp_dir),
            mock.patch.dict(
                os.environ,
                {
                    "MODULE_ID": "hermes-agent1",
                    "BASE_VIRTUALHOST": "agents.example.org",
                    "TCP_PORT": "20001",
                    "HERMES_AGENT_HERMES_IMAGE": "img:1",
                },
                clear=True,
            ),
        ):
            for agent_id, agent_name, allowed_user in ((1, "Agent One", "alice"), (2, "Agent Two", "bob")):
                self.state.write_jsonfile(
                    Path("agents") / str(agent_id) / "metadata.json",
                    {
                        "id": agent_id,
                        "name": agent_name,
                        "role": "default",
                        "status": "start",
                        "allowed_user": allowed_user,
                    },
                )
                write_envfile(Path("agents") / str(agent_id) / "agent.env", {"AGENT_ID": str(agent_id)})
                write_envfile(self.state.SECRETS_DIR / f"{agent_id}.env", {"API_SERVER_KEY": f"key{agent_id}"})
            write_envfile(Path("authproxy.env"), {"USER_DOMAIN": "example.org"})
            write_envfile(Path("authproxy_secrets.env"), {"HERMES_AUTH_SESSION_SECRET": "s"})
            self.state.write_jsonfile(self.state.AUTHPROXY_AGENTS_FILE, {"agents": []})

            all_units = {
                "hermes@1.service",
                "hermes-socket@1.service",
                "hermes@2.service",
                "hermes-socket@2.service",
                "hermes-auth.service",
            }

            # First run: nothing recorded yet, everything is (re)started.
            first = self.run_reconcile_agent_services(active_units=all_units)
            self.assertIn(["systemctl", "--user", "start", "hermes@1.service"], first)
            self.assertIn(["systemctl", "--user", "start", "hermes@2.service"], first)
            self.assertIn(["systemctl", "--user", "start", "hermes-auth.service"], first)
            fingerprints = self.state.read_jsonfile(self.state.RUNTIME_FINGERPRINTS_FILE)
            self.assertEqual(set(fingerprints["agents"]), {"1", "2"})
            self.assertTrue(fingerprints["auth"])

            # Second run with identical inputs and everything active: no restarts.
            second = self.run_reconcile_agent_services(active_units=all_units)
            self.assertNotIn(["systemctl", "--user", "stop", "hermes@1.service"], second)
            self.assertNotIn(["systemctl", "--user", "start", "hermes@1.service"], second)
            self.assertNotIn(["systemctl", "--user", "start", "hermes@2.service"], second)
            self.assertNotIn(["systemctl", "--user", "start", "hermes-auth.service"], second)
            self.assertIn(["systemctl", "--user", "enable", "hermes@1.service"], second)

            # Agent 2 changed its generated env: only agent 2 is bounced.
            write_envfile(Path("agents") / "2" / "agent.env", {"AGENT_ID": "2", "AGENT_NAME": "Renamed"})
            third = self.run_reconcile_agent_services(active_units=all_units)
            self.assertNotIn(["systemctl", "--user", "start", "hermes@1.service"], third)
            self.assertIn(["systemctl", "--user", "stop", "hermes@2.service"], third)
            self.assertIn(["systemctl", "--user", "start", "hermes@2.service"], third)
            self.assertNotIn(["systemctl", "--user", "start", "hermes-auth.service"], third)

            # Unchanged but not running (e.g. crashed unit): started again.
            fourth = self.run_reconcile_agent_services(active_units=all_units - {"hermes@1.service"})
            self.assertIn(["systemctl", "--user", "start", "hermes@1.service"], fourth)
            self.assertNotIn(["systemctl", "--user", "start", "hermes@2.service"], fourth)

            # Auth proxy inputs changed: only hermes-auth restarts.
            self.state.write_jsonfile(self.state.AUTHPROXY_AGENTS_FILE, {"agents": [{"id": 1}]})
            fifth = self.run_reconcile_agent_services(active_units=all_units)
            self.assertIn(["systemctl", "--user", "start", "hermes-auth.service"], fifth)
            self.assertNotIn(["systemctl", "--user", "start", "hermes@1.service"], fifth)

            # Stopping agent 1 drops its fingerprint and tears the runtime down.
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {"id": 1, "name": "Agent One", "role": "default", "status": "stop", "allowed_user": "alice"},
            )
            sixth = self.run_reconcile_agent_services(active_units=all_units)
            self.assertIn(["systemctl", "--user", "disable", "--now", "hermes@1.service"], sixth)
            self.assertEqual(set(self.state.read_jsonfile(self.state.RUNTIME_FINGERPRINTS_FILE)["agents"]), {"2"})

    def test_configure_module_sets_traefik_routes_for_dashboard(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        agent_stub.unset_env = mock.Mock(side_effect=unset_env_side_effect)
        agent_stub.bind_user_domains = mock.Mock(return_value=True)
        agent_stub.resolve_agent_id = mock.Mock(return_value="module/traefik1")
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                write_envfile(
                    self.state.ENVIRONMENT_FILE,
                    {
                        "MODULE_ID": "hermes-agent1",
                        "TIMEZONE": "UTC",
                        "TCP_PORT": "20001",
                    },
                )

                request = json.dumps(
                    {
                        "base_virtualhost": "agents.example.org",
                        "user_domain": "example.org",
                        "lets_encrypt": True,
                        "agents": [
                            {
                                "id": 1,
                                "name": "Route Agent",
                                "role": "developer",
                                "status": "start",
                                "allowed_user": "alice",
                            }
                        ],
                    }
                )

                with (
                    mocked_ldap_modules(
                        domains={
                            "example.org": {
                                "domain_name": "example.org",
                                "host": "127.0.0.1",
                                "port": 389,
                                "base_dn": "dc=example,dc=org",
                                "schema": "rfc2307",
                                "bind_dn": "cn=ldapservice,dc=example,dc=org",
                                "bind_password": "ldap-secret",
                            }
                        },
                        users_by_domain={
                            "example.org": [{"user": "alice", "display_name": "Alice User", "locked": False}]
                        },
                    ),
                    mock.patch.dict(
                        os.environ,
                        {
                            "MODULE_ID": "hermes-agent1",
                            "TIMEZONE": "UTC",
                            "TCP_PORT": "20001",
                            "HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test",
                        },
                        clear=False,
                    ),
                    mock.patch(
                        "subprocess.run",
                        side_effect=lambda command, **kwargs: (
                            emulate_sync_agent_runtime(self.sync, command)
                            if command[:2] == ["runagent", "sync-agent-runtime"]
                            else types.SimpleNamespace(returncode=0)
                        ),
                    ),
                ):
                    run_action(CONFIGURE_MODULE_ACTION_DIR, request)

                self.assertIn(mock.call("BASE_VIRTUALHOST", "agents.example.org"), agent_stub.set_env.call_args_list)
                self.assertIn(mock.call("USER_DOMAIN", "example.org"), agent_stub.set_env.call_args_list)
                self.assertIn(mock.call("LETS_ENCRYPT", "true"), agent_stub.set_env.call_args_list)
                agent_stub.bind_user_domains.assert_called_once_with(["example.org"])
                agent_stub.resolve_agent_id.assert_called_once_with("traefik@node")
                self.assertEqual(
                    agent_tasks_stub.run.call_args_list,
                    [
                        mock.call(
                            agent_id="module/traefik1",
                            action="set-route",
                            data={
                                "instance": "hermes-agent1-hermes-auth",
                                "url": "http://127.0.0.1:20001",
                                "host": "agents.example.org",
                                "http2https": True,
                                "lets_encrypt": True,
                            },
                        ),
                    ],
                )
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_configure_module_with_empty_virtualhost_does_not_require_traefik(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        agent_stub.unset_env = mock.Mock(side_effect=unset_env_side_effect)
        agent_stub.bind_user_domains = mock.Mock(return_value=True)
        agent_stub.resolve_agent_id = mock.Mock(return_value=None)
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                request = json.dumps(
                    {
                        "base_virtualhost": "",
                        "user_domain": "",
                        "agents": [
                            {
                                "id": 1,
                                "name": "Route Agent",
                                "role": "developer",
                                "status": "start",
                                "allowed_user": "",
                            }
                        ],
                    }
                )

                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "MODULE_ID": "hermes-agent1",
                            "TIMEZONE": "UTC",
                            "HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test",
                        },
                        clear=True,
                    ),
                    mock.patch(
                        "subprocess.run",
                        side_effect=lambda command, **kwargs: (
                            emulate_sync_agent_runtime(self.sync, command)
                            if command[:2] == ["runagent", "sync-agent-runtime"]
                            else types.SimpleNamespace(returncode=0)
                        ),
                    ),
                ):
                    run_action(CONFIGURE_MODULE_ACTION_DIR, request)

                agent_stub.resolve_agent_id.assert_called_once_with("traefik@node")
                agent_stub.bind_user_domains.assert_called_once_with([])
                agent_tasks_stub.run.assert_not_called()
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_configure_module_clearing_host_removes_routes_for_deleted_and_retained_agents(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        agent_stub.unset_env = mock.Mock(side_effect=unset_env_side_effect)
        agent_stub.bind_user_domains = mock.Mock(return_value=True)
        agent_stub.resolve_agent_id = mock.Mock(return_value="module/traefik1")
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "2" / "metadata.json",
                    {"id": 2, "name": "Old Agent", "role": "default", "status": "stop"},
                )
                write_envfile(Path("agents") / "2" / "agent.env", {"AGENT_NAME": "Old Agent"})
                write_envfile(
                    self.state.SECRETS_DIR / "2.env",
                    {"HERMES_AGENT_SECRET": "old-secret"},
                )

                def run_side_effect(command, **kwargs):
                    if command[:2] == ["runagent", "remove-agent-state"]:
                        return emulate_remove_agent_state(command)
                    if command[:2] == ["runagent", "sync-agent-runtime"]:
                        return emulate_sync_agent_runtime(self.sync, command)
                    return types.SimpleNamespace(returncode=0)

                request = json.dumps(
                    {
                        "base_virtualhost": "",
                        "user_domain": "",
                        "agents": [
                            {
                                "id": 1,
                                "name": "New Agent",
                                "role": "developer",
                                "status": "start",
                                "allowed_user": "",
                            }
                        ],
                    }
                )

                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "MODULE_ID": "hermes-agent1",
                            "TIMEZONE": "UTC",
                            "BASE_VIRTUALHOST": "agents.example.org",
                            "HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test",
                        },
                        clear=False,
                    ),
                    mock.patch("subprocess.run", side_effect=run_side_effect),
                ):
                    run_action(CONFIGURE_MODULE_ACTION_DIR, request)

                self.assertEqual(
                    agent_tasks_stub.run.call_args_list,
                    [
                        mock.call(
                            agent_id="module/traefik1",
                            action="delete-route",
                            data={
                                "instance": "hermes-agent1-hermes-auth",
                            },
                        ),
                    ],
                )
                agent_stub.bind_user_domains.assert_called_once_with([])
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_restore_copyenv_restores_only_allowlisted_shared_environment(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        agent_stub.unset_env = mock.Mock(side_effect=unset_env_side_effect)
        sys.modules["agent"] = agent_stub

        try:
            with (
                tempfile.TemporaryDirectory() as temp_dir,
                working_directory(temp_dir),
                mock.patch.dict(
                    os.environ,
                    {"TIMEZONE": "UTC"},
                    clear=True,
                ),
                mock.patch(
                    "sys.stdin",
                    io.StringIO(
                        json.dumps(
                            {
                                "environment": {
                                    "TIMEZONE": " Europe/Rome ",
                                    "BASE_VIRTUALHOST": " Agents.Example.ORG ",
                                    "USER_DOMAIN": " Example.Org ",
                                    "LETS_ENCRYPT": "TrUe",
                                    "HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:restored",
                                }
                            }
                        )
                    ),
                ),
            ):
                runpy.run_path(str(RESTORE_COPY_ENV_PATH), run_name="__main__")

                self.assertEqual(
                    read_envfile("environment"),
                    {
                        "TIMEZONE": "Europe/Rome",
                        "BASE_VIRTUALHOST": "agents.example.org",
                        "USER_DOMAIN": "example.org",
                        "LETS_ENCRYPT": "true",
                    },
                )
                self.assertNotIn(
                    mock.call("HERMES_AGENT_HERMES_IMAGE", "quay.io/example/hermes:restored"),
                    agent_stub.set_env.call_args_list,
                )
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_restore_copyenv_rejects_missing_environment(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        agent_stub.unset_env = mock.Mock(side_effect=unset_env_side_effect)
        sys.modules["agent"] = agent_stub

        try:
            stderr = io.StringIO()
            with (
                tempfile.TemporaryDirectory() as temp_dir,
                working_directory(temp_dir),
                mock.patch("sys.stdin", io.StringIO("{}")),
                mock.patch("sys.stderr", stderr),
                self.assertRaisesRegex(ValueError, "restore environment"),
            ):
                runpy.run_path(str(RESTORE_COPY_ENV_PATH), run_name="__main__")

            self.assertIn(
                "restore-module/06copyenv failed: restore environment is required",
                stderr.getvalue(),
            )
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_reconcile_desired_routes_logs_failed_route_updates(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 7, "error": "traefik unavailable"})

        agent_stub = types.ModuleType("agent")
        agent_stub.resolve_agent_id = mock.Mock(return_value="module/traefik1")
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "1" / "metadata.json",
                    {"id": 1, "name": "Route Agent", "role": "developer", "status": "start"},
                )
                stderr = io.StringIO()

                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "MODULE_ID": "hermes-agent1",
                            "TCP_PORT": "20001",
                            self.state.BASE_VIRTUALHOST_ENV: "agents.example.org",
                            self.state.LETS_ENCRYPT_ENV: "false",
                        },
                        clear=False,
                    ),
                    mock.patch(
                        "sys.stdin",
                        io.StringIO(
                            json.dumps(
                                {"agents": [{"id": 1, "name": "Route Agent", "role": "developer", "status": "start"}]}
                            )
                        ),
                    ),
                    mock.patch("sys.stderr", stderr),
                    self.assertRaisesRegex(
                        ValueError,
                        "set-route for shared route hermes-agent1-hermes-auth host agents.example.org failed with exit code 7",
                    ),
                ):
                    runpy.run_path(str(RECONCILE_DESIRED_ROUTES_PATH), run_name="__main__")

                self.assertIn(
                    'configure-module/90reconcile-desired-routes failed: set-route for shared route hermes-agent1-hermes-auth host agents.example.org failed with exit code 7 (error="traefik unavailable")',
                    stderr.getvalue(),
                )
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_restore_module_replays_configure_module_from_restored_state(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.set_env = mock.Mock(side_effect=set_env_side_effect)
        agent_stub.unset_env = mock.Mock(side_effect=unset_env_side_effect)
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with (
                tempfile.TemporaryDirectory() as temp_dir,
                working_directory(temp_dir),
                mock.patch.dict(
                    os.environ,
                    {"AGENT_ID": "module/hermes-agent15", "TIMEZONE": "UTC"},
                    clear=False,
                ),
            ):
                self.state.write_jsonfile(
                    Path("agents") / "1" / "metadata.json",
                    {
                        "id": 1,
                        "name": "Restored Agent",
                        "role": "developer",
                        "status": "start",
                        "allowed_user": "alice",
                    },
                )
                request = json.dumps(
                    {
                        "environment": {
                            "TIMEZONE": " Europe/Rome ",
                            "BASE_VIRTUALHOST": " Agents.Example.ORG ",
                            "USER_DOMAIN": " Example.Org ",
                            "LETS_ENCRYPT": "true",
                            "HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:restored",
                        }
                    }
                )

                run_action(RESTORE_MODULE_ACTION_DIR, request)

                self.assertEqual(
                    read_envfile("environment"),
                    {
                        "TIMEZONE": "Europe/Rome",
                        "BASE_VIRTUALHOST": "agents.example.org",
                        "USER_DOMAIN": "example.org",
                        "LETS_ENCRYPT": "true",
                    },
                )
                agent_tasks_stub.run.assert_called_once_with(
                    agent_id="module/hermes-agent15",
                    action="configure-module",
                    data={
                        "base_virtualhost": "agents.example.org",
                        "user_domain": "example.org",
                        "lets_encrypt": True,
                        "agents": [
                            {
                                "id": 1,
                                "name": "Restored Agent",
                                "role": "developer",
                                "status": "start",
                                "allowed_user": "alice",
                            }
                        ],
                    },
                )
                agent_stub.assert_exp.assert_called_once()
                self.assertEqual(agent_stub.assert_exp.call_args.args[0], True)
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_state_include_contains_only_canonical_restore_inputs(self):
        state_include = STATE_INCLUDE_PATH.read_text(encoding="utf-8").splitlines()

        self.assertEqual(
            state_include,
            [
                "state/agents",
                "state/secrets",
                "volumes/hermes-agents-home",
            ],
        )

    def test_destroy_module_removes_routes_and_runtime_for_known_agent_state(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.resolve_agent_id = mock.Mock(return_value="module/traefik1")
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                write_envfile(
                    self.state.SECRETS_DIR / "4.env",
                    {"HERMES_AGENT_SECRET": "persisted-secret"},
                )

                def run_side_effect(command, **kwargs):
                    if command[:2] == ["runagent", "remove-agent-state"]:
                        return emulate_remove_agent_state(command)
                    return types.SimpleNamespace(returncode=0)

                with (
                    mock.patch.dict(
                        os.environ,
                        {"MODULE_ID": "hermes-agent1", "HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test"},
                        clear=False,
                    ),
                    mock.patch(
                        "subprocess.run",
                        side_effect=run_side_effect,
                    ) as run_command,
                ):
                    run_action(DESTROY_MODULE_ACTION_DIR)

                agent_stub.resolve_agent_id.assert_called_once_with("traefik@node")
                self.assertEqual(
                    agent_tasks_stub.run.call_args_list,
                    [
                        mock.call(
                            agent_id="module/traefik1",
                            action="delete-route",
                            data={"instance": "hermes-agent1-hermes-auth"},
                        ),
                    ],
                )
                self.assertEqual(
                    run_command.call_args_list,
                    [
                        mock.call(
                            ["systemctl", "--user", "disable", "--now", "hermes-auth.service"],
                            check=False,
                        ),
                        mock.call(["podman", "rm", "--force", "hermes-auth"], check=False),
                        mock.call(
                            ["systemctl", "--user", "disable", "--now", "hermes-socket@4.service"],
                            check=False,
                        ),
                        mock.call(
                            ["systemctl", "--user", "disable", "--now", "hermes@4.service"],
                            check=False,
                        ),
                        mock.call(
                            ["systemctl", "--user", "stop", "hermes-pod@4.service"],
                            check=False,
                        ),
                        mock.call(["podman", "pod", "rm", "--force", "hermes-pod-4"], check=False),
                        mock.call(["podman", "rm", "--force", "hermes-4"], check=False),
                        mock.call(["podman", "rm", "--force", "hermes-socket-4"], check=False),
                        mock.call(["runagent", "remove-agent-state", "--agent-id", "4"], check=True),
                        mock.call(["podman", "volume", "exists", "hermes-agents-home"], check=False),
                        mock.call(
                            [
                                "podman",
                                "run",
                                "--rm",
                                "--replace",
                                "--name",
                                "hermes-agent-cleanup-4",
                                "--network=none",
                                "--user",
                                "root",
                                "--entrypoint",
                                "/bin/sh",
                                "--volume",
                                "hermes-agents-home:/opt/agents:z",
                                "quay.io/example/hermes:test",
                                "-c",
                                "rm -rf /opt/agents/4",
                            ],
                            check=True,
                        ),
                    ],
                )
                self.assertFalse((self.state.SECRETS_DIR / "4.env").exists())
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_destroy_remove_routes_cleans_certificate_once_when_lets_encrypt_enabled(self):
        original_agent = sys.modules.get("agent")
        original_agent_tasks = sys.modules.get("agent.tasks")
        agent_tasks_stub = types.ModuleType("agent.tasks")
        agent_tasks_stub.run = mock.Mock(return_value={"exit_code": 0})

        agent_stub = types.ModuleType("agent")
        agent_stub.resolve_agent_id = mock.Mock(return_value="module/traefik1")
        agent_stub.assert_exp = mock.Mock()
        agent_stub.tasks = agent_tasks_stub
        sys.modules["agent"] = agent_stub
        sys.modules["agent.tasks"] = agent_tasks_stub

        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.write_jsonfile(
                    Path("agents") / "1" / "metadata.json",
                    {"id": 1, "name": "One Agent", "role": "default", "status": "start"},
                )

                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "MODULE_ID": "hermes-agent1",
                            self.state.LETS_ENCRYPT_ENV: "true",
                        },
                        clear=False,
                    ),
                    mock.patch("sys.stdin", io.StringIO("{}")),
                ):
                    runpy.run_path(str(DESTROY_REMOVE_ROUTES_PATH), run_name="__main__")

                self.assertEqual(
                    agent_tasks_stub.run.call_args_list,
                    [
                        mock.call(
                            agent_id="module/traefik1",
                            action="delete-route",
                            data={
                                "instance": "hermes-agent1-hermes-auth",
                                "lets_encrypt_cleanup": True,
                            },
                        ),
                    ],
                )
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

            if original_agent_tasks is not None:
                sys.modules["agent.tasks"] = original_agent_tasks
            elif "agent.tasks" in sys.modules:
                del sys.modules["agent.tasks"]

    def test_get_configuration_returns_desired_state_only(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {
                    "id": 1,
                    "name": "Runtime Agent",
                    "role": "developer",
                    "status": "stop",
                    "allowed_user": "alice",
                },
            )
            stdout = io.StringIO()

            with (
                mock.patch.dict(
                    os.environ,
                    {
                        self.state.BASE_VIRTUALHOST_ENV: "agents.example.org",
                        self.state.USER_DOMAIN_ENV: "example.org",
                        self.state.LETS_ENCRYPT_ENV: "true",
                    },
                    clear=False,
                ),
                mock.patch("sys.stdout", stdout),
            ):
                runpy.run_path(str(GET_CONFIGURATION_PATH), run_name="__main__")

            self.assertEqual(
                json.loads(stdout.getvalue()),
                {
                    "base_virtualhost": "agents.example.org",
                    "user_domain": "example.org",
                    "lets_encrypt": True,
                    "agents": [
                        {
                            "id": 1,
                            "name": "Runtime Agent",
                            "role": "developer",
                            "status": "stop",
                            "allowed_user": "alice",
                        }
                    ],
                    "roles": list(self.state.ALLOWED_ROLES),
                    "max_agents": self.state.MAX_AGENTS,
                    "invalid_agents": [],
                },
            )

    def write_corrupt_agent_state(self):
        """agents/1 valid, agents/2 corrupt JSON, agents/3 id/directory mismatch."""
        self.state.write_jsonfile(
            Path("agents") / "1" / "metadata.json",
            {"id": 1, "name": "Healthy Agent", "role": "default", "status": "start", "allowed_user": "alice"},
        )
        self.state.ensure_private_directory(Path("agents") / "2")
        (Path("agents") / "2" / "metadata.json").write_text("{not json", encoding="utf-8")
        self.state.write_jsonfile(
            Path("agents") / "3" / "metadata.json",
            {"id": 9, "name": "Moved Agent", "role": "default", "status": "start", "allowed_user": "bob"},
        )

    def test_read_agent_state_report_isolates_broken_records(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.write_corrupt_agent_state()

            report = self.state.read_agent_state_report()
            self.assertEqual([agent_data["id"] for agent_data in report["agents"]], [1])
            self.assertEqual([entry["directory"] for entry in report["invalid"]], ["2", "3"])
            self.assertIn("does not match directory", report["invalid"][1]["error"])

            self.assertEqual([a["id"] for a in self.state.read_agents_from_state(strict=False)], [1])
            with self.assertRaisesRegex(ValueError, r"agents/2.*agents/3"):
                self.state.read_agents_from_state()

    def test_get_configuration_reports_invalid_agents_instead_of_failing(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.write_corrupt_agent_state()
            stdout = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch("sys.stdout", stdout),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                runpy.run_path(str(GET_CONFIGURATION_PATH), run_name="__main__")
            output = json.loads(stdout.getvalue())
            self.assertEqual([a["id"] for a in output["agents"]], [1])
            self.assertEqual([entry["directory"] for entry in output["invalid_agents"]], ["2", "3"])

    def test_configure_module_validation_refuses_to_run_over_corrupt_agent_state(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            working_directory(temp_dir),
            stubbed_agent_module(set_status=mock.Mock()) as agent_stub,
        ):
            self.write_corrupt_agent_state()
            stdout = io.StringIO()
            request = json.dumps({"agents": [{"id": 1, "name": "Healthy Agent", "role": "default", "status": "start"}]})
            with (
                mock.patch("sys.stdin", io.StringIO(request)),
                mock.patch("sys.stdout", stdout),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    runpy.run_path(str(CONFIGURE_MODULE_ACTION_DIR / "10validate-input"), run_name="__main__")
            self.assertEqual(raised.exception.code, 2)
            agent_stub.set_status.assert_called_once_with("validation-failed")
            self.assertEqual(json.loads(stdout.getvalue())[0]["error"], "agent_state_invalid")
            self.assertEqual(json.loads(stdout.getvalue())[0]["value"], ["2", "3"])

    def test_sync_agent_runtime_tolerates_corrupt_sibling_agent(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.write_corrupt_agent_state()
            write_envfile(self.state.ENVIRONMENT_FILE, {"TIMEZONE": "UTC"})
            with (
                mock.patch.object(self.sync.agent, "read_envfile", side_effect=read_envfile, create=True),
                mock.patch.object(self.sync.agent, "write_envfile", side_effect=write_envfile, create=True),
                mock.patch("sys.stderr", io.StringIO()) as stderr,
            ):
                self.sync.sync_agent_runtime_files(agent_id=1)
                self.sync.sync_agent_runtime_files()
            self.assertTrue((Path("agents") / "1" / "agent.env").is_file())
            self.assertFalse((Path("agents") / "3" / "agent.env").exists())
            registry = json.loads(self.state.AUTHPROXY_AGENTS_FILE.read_text(encoding="utf-8"))
            self.assertEqual([record["id"] for record in registry["agents"]], [1])
            self.assertIn("ignoring agents/2", stderr.getvalue())

    def test_validation_constants_match_schemas_and_ui_fallbacks(self):
        """Roles, the name pattern and the agent limit are defined once in
        hermes_agent_state; every copy (both JSON schemas and the UI fallback
        list) must stay identical or the UI can silently drop agents."""
        import re

        input_schema = json.loads((CONFIGURE_MODULE_ACTION_DIR / "validate-input.json").read_text(encoding="utf-8"))
        output_schema = json.loads((GET_CONFIGURATION_PATH.parent / "validate-output.json").read_text(encoding="utf-8"))
        roles = list(self.state.ALLOWED_ROLES)

        for schema_name, schema in (("validate-input.json", input_schema), ("validate-output.json", output_schema)):
            agent_schema = schema["properties"]["agents"]["items"]["properties"]
            self.assertEqual(agent_schema["role"]["enum"], roles, schema_name)
            self.assertEqual(list(agent_schema["status"]["enum"]), list(self.state.ALLOWED_STATUSES), schema_name)
            self.assertEqual(agent_schema["name"]["pattern"], self.state.NAME_PATTERN.pattern, schema_name)
            self.assertEqual(agent_schema["id"]["maximum"], self.state.MAX_AGENTS, schema_name)

        self.assertEqual(output_schema["properties"]["roles"]["items"]["enum"], roles)
        self.assertEqual(output_schema["properties"]["max_agents"]["const"], self.state.MAX_AGENTS)

        ui_helpers = (ROOT / "ui" / "src" / "lib" / "agents.js").read_text(encoding="utf-8")
        ui_roles_match = re.search(r"export const FALLBACK_ROLES = \[(.*?)\];", ui_helpers, re.DOTALL)
        self.assertIsNotNone(ui_roles_match, "ui/src/lib/agents.js must keep a FALLBACK_ROLES list")
        ui_roles = re.findall(r'"([a-z_]+)"', ui_roles_match.group(1))
        self.assertEqual(ui_roles, roles)
        self.assertIn(f"export const FALLBACK_MAX_AGENTS = {self.state.MAX_AGENTS};", ui_helpers)
        self.assertIn(f"export const AGENT_NAME_PATTERN = /{self.state.NAME_PATTERN.pattern}/;", ui_helpers)
        self.assertIn(self.state.BASE_VIRTUALHOST_PATTERN.pattern, ui_helpers)

    def test_get_agent_runtime_reports_actual_runtime_status(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {"id": 1, "name": "Runtime Agent", "role": "developer", "status": "stop"},
            )
            stdout = io.StringIO()

            with (
                mock.patch("sys.stdin", io.StringIO("{}")),
                mock.patch("sys.stdout", stdout),
                mock.patch(
                    "subprocess.run",
                    return_value=types.SimpleNamespace(returncode=0),
                ),
            ):
                runpy.run_path(str(GET_AGENT_RUNTIME_PATH), run_name="__main__")

            self.assertEqual(
                json.loads(stdout.getvalue()),
                {
                    "agents": [
                        {
                            "id": 1,
                            "runtime_status": "start",
                        }
                    ]
                },
            )

    def test_list_known_agent_ids_scans_metadata_and_generated_files(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.write_jsonfile(
                Path("agents") / "1" / "metadata.json",
                {
                    "id": 1,
                    "name": "One Agent",
                    "role": "default",
                    "status": "start",
                    "allowed_user": "",
                },
            )
            self.state.ensure_private_directory(Path("agents") / "2")
            write_envfile(self.state.SECRETS_DIR / "3.env", {"HERMES_AGENT_SECRET": "secret"})

            self.assertEqual(self.state.list_known_agent_ids(), [1, 2, 3])

    def test_list_known_agent_ids_ignores_out_of_range_entries(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            self.state.ensure_private_directory(Path("agents") / "31")
            write_envfile(self.state.SECRETS_DIR / "0.env", {"HERMES_AGENT_SECRET": "ignored"})

            self.assertEqual(self.state.list_known_agent_ids(), [])

    def test_remove_agent_state_rejects_out_of_range_agent_id(self):
        original_argv = sys.argv[:]
        try:
            sys.argv[:] = [str(REMOVE_AGENT_STATE_PATH), "--agent-id", "31"]
            with (
                self.assertRaises(SystemExit) as exit_error,
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
            ):
                runpy.run_path(str(REMOVE_AGENT_STATE_PATH), run_name="__main__")

            self.assertEqual(exit_error.exception.code, 2)
            self.assertIn("agent id must be between 1 and 30", stderr.getvalue())
        finally:
            sys.argv[:] = original_argv

    def test_remove_agent_state_keeps_state_when_volume_cleanup_fails(self):
        original_argv = sys.argv[:]
        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.ensure_private_directory(Path("agents") / "4")
                self.state.ensure_private_directory(self.state.AGENT_DASHBOARD_SOCKETS_DIR)
                write_envfile(Path("agents") / "4" / "agent.env", {"AGENT_NAME": "Four Agent"})
                write_envfile(self.state.SECRETS_DIR / "4.env", {"HERMES_AGENT_SECRET": "secret"})
                (self.state.AGENT_DASHBOARD_SOCKETS_DIR / "agent-4.sock").write_text("socket", encoding="utf-8")

                def run_side_effect(command, check=False, **kwargs):
                    if command == ["podman", "volume", "exists", "hermes-agents-home"]:
                        return types.SimpleNamespace(returncode=0)
                    if "hermes-agent-cleanup-4" in command:
                        raise subprocess.CalledProcessError(returncode=125, cmd=command)
                    return types.SimpleNamespace(returncode=0)

                sys.argv[:] = [str(REMOVE_AGENT_STATE_PATH), "--agent-id", "4"]
                with (
                    self.assertRaises(subprocess.CalledProcessError),
                    mock.patch(
                        "subprocess.run",
                        side_effect=run_side_effect,
                    ),
                    mock.patch.dict(
                        os.environ, {"HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test"}, clear=False
                    ),
                ):
                    runpy.run_path(str(REMOVE_AGENT_STATE_PATH), run_name="__main__")

                self.assertTrue((Path("agents") / "4" / "agent.env").exists())
                self.assertTrue((self.state.SECRETS_DIR / "4.env").exists())
                self.assertTrue((Path("agents") / "4").exists())
                self.assertTrue((self.state.AGENT_DASHBOARD_SOCKETS_DIR / "agent-4.sock").exists())
        finally:
            sys.argv[:] = original_argv

    def test_remove_agent_state_removes_both_sockets_on_success(self):
        original_argv = sys.argv[:]
        try:
            with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
                self.state.ensure_private_directory(Path("agents") / "4")
                self.state.ensure_private_directory(self.state.AGENT_DASHBOARD_SOCKETS_DIR)
                write_envfile(Path("agents") / "4" / "agent.env", {"AGENT_NAME": "Four Agent"})
                write_envfile(self.state.SECRETS_DIR / "4.env", {"HERMES_AGENT_SECRET": "secret"})
                (self.state.AGENT_DASHBOARD_SOCKETS_DIR / "agent-4.sock").write_text("socket", encoding="utf-8")
                (self.state.AGENT_DASHBOARD_SOCKETS_DIR / "agent-4-webapp.sock").write_text("socket", encoding="utf-8")

                def run_side_effect(command, check=False, **kwargs):
                    if command == ["podman", "volume", "exists", "hermes-agents-home"]:
                        return types.SimpleNamespace(returncode=1)
                    return types.SimpleNamespace(returncode=0)

                sys.argv[:] = [str(REMOVE_AGENT_STATE_PATH), "--agent-id", "4"]
                with (
                    mock.patch("subprocess.run", side_effect=run_side_effect),
                    mock.patch.dict(
                        os.environ, {"HERMES_AGENT_HERMES_IMAGE": "quay.io/example/hermes:test"}, clear=False
                    ),
                ):
                    with self.assertRaises(SystemExit) as exit_error:
                        runpy.run_path(str(REMOVE_AGENT_STATE_PATH), run_name="__main__")

                self.assertEqual(exit_error.exception.code, 0)

                self.assertFalse((Path("agents") / "4").exists())
                self.assertFalse((self.state.SECRETS_DIR / "4.env").exists())
                self.assertFalse((self.state.AGENT_DASHBOARD_SOCKETS_DIR / "agent-4.sock").exists())
                self.assertFalse((self.state.AGENT_DASHBOARD_SOCKETS_DIR / "agent-4-webapp.sock").exists())
        finally:
            sys.argv[:] = original_argv

    def test_configure_module_validation_rejects_non_ascii_names(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_status = mock.Mock()
        sys.modules["agent"] = agent_stub

        try:
            stdout = io.StringIO()
            with (
                mock.patch(
                    "sys.stdin",
                    io.StringIO(
                        json.dumps(
                            {
                                "agents": [
                                    {
                                        "id": 1,
                                        "name": "Jörg",
                                        "role": "developer",
                                        "status": "start",
                                    }
                                ]
                            }
                        )
                    ),
                ),
                mock.patch("sys.stdout", stdout),
                self.assertRaises(SystemExit) as exit_error,
            ):
                runpy.run_path(
                    str(CONFIGURE_MODULE_ACTION_DIR / "10validate-input"),
                    run_name="__main__",
                )

            self.assertEqual(exit_error.exception.code, 2)
            self.assertEqual(
                json.loads(stdout.getvalue()),
                [
                    {
                        "field": "agents[0].name",
                        "parameter": "agents",
                        "value": "J\u00f6rg",
                        "error": "agent_name_invalid",
                    }
                ],
            )
            agent_stub.set_status.assert_called_once_with("validation-failed")
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_configure_module_validation_rejects_non_boolean_lets_encrypt(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_status = mock.Mock()
        sys.modules["agent"] = agent_stub

        try:
            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                mock.patch(
                    "sys.stdin",
                    io.StringIO(json.dumps({"lets_encrypt": "yes", "agents": []})),
                ),
                mock.patch("sys.stdout", stdout),
                mock.patch("sys.stderr", stderr),
                self.assertRaises(SystemExit) as exit_error,
            ):
                runpy.run_path(
                    str(CONFIGURE_MODULE_ACTION_DIR / "10validate-input"),
                    run_name="__main__",
                )

            self.assertEqual(exit_error.exception.code, 2)
            self.assertEqual(
                json.loads(stdout.getvalue()),
                [
                    {
                        "field": "lets_encrypt",
                        "parameter": "lets_encrypt",
                        "value": "yes",
                        "error": "lets_encrypt_invalid",
                    }
                ],
            )
            self.assertIn(
                'configure-module validation failed for lets_encrypt: lets_encrypt_invalid (parameter=lets_encrypt, value="yes")',
                stderr.getvalue(),
            )
            agent_stub.set_status.assert_called_once_with("validation-failed")
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_configure_module_validation_requires_user_domain_and_allowed_user_for_published_dashboard(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_status = mock.Mock()
        sys.modules["agent"] = agent_stub

        try:
            stdout = io.StringIO()
            with (
                mock.patch(
                    "sys.stdin",
                    io.StringIO(
                        json.dumps(
                            {
                                "base_virtualhost": "agents.example.org",
                                "agents": [
                                    {
                                        "id": 1,
                                        "name": "Alice Agent",
                                        "role": "developer",
                                        "status": "start",
                                    }
                                ],
                            }
                        )
                    ),
                ),
                mock.patch("sys.stdout", stdout),
                self.assertRaises(SystemExit) as exit_error,
            ):
                runpy.run_path(
                    str(CONFIGURE_MODULE_ACTION_DIR / "10validate-input"),
                    run_name="__main__",
                )

            self.assertEqual(exit_error.exception.code, 2)
            self.assertEqual(
                json.loads(stdout.getvalue()),
                [
                    {
                        "field": "agents[0].allowed_user",
                        "parameter": "agents",
                        "value": None,
                        "error": "agent_allowed_user_required",
                    }
                ],
            )
            agent_stub.set_status.assert_called_once_with("validation-failed")
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_configure_module_validation_rejects_unknown_user_domain_user(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.set_status = mock.Mock()
        sys.modules["agent"] = agent_stub

        try:
            stdout = io.StringIO()
            with (
                mocked_ldap_modules(
                    domains={
                        "example.org": {
                            "domain_name": "example.org",
                            "host": "127.0.0.1",
                            "port": 389,
                            "base_dn": "dc=example,dc=org",
                            "schema": "rfc2307",
                            "bind_dn": "cn=ldapservice,dc=example,dc=org",
                            "bind_password": "ldap-secret",
                        }
                    },
                    users_by_domain={"example.org": [{"user": "alice", "display_name": "Alice User", "locked": False}]},
                ),
                mock.patch(
                    "sys.stdin",
                    io.StringIO(
                        json.dumps(
                            {
                                "base_virtualhost": "agents.example.org",
                                "user_domain": "example.org",
                                "agents": [
                                    {
                                        "id": 1,
                                        "name": "Alice Agent",
                                        "role": "developer",
                                        "status": "start",
                                        "allowed_user": "bob",
                                    }
                                ],
                            }
                        )
                    ),
                ),
                mock.patch("sys.stdout", stdout),
                self.assertRaises(SystemExit) as exit_error,
            ):
                runpy.run_path(
                    str(CONFIGURE_MODULE_ACTION_DIR / "10validate-input"),
                    run_name="__main__",
                )

            self.assertEqual(exit_error.exception.code, 2)
            self.assertEqual(
                json.loads(stdout.getvalue()),
                [
                    {
                        "field": "agents[0].allowed_user",
                        "parameter": "agents",
                        "value": "bob",
                        "error": "agent_allowed_user_invalid",
                    }
                ],
            )
            agent_stub.set_status.assert_called_once_with("validation-failed")
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_configure_user_domain_step_binds_selected_domain(self):
        original_agent = sys.modules.get("agent")
        agent_stub = types.ModuleType("agent")
        agent_stub.bind_user_domains = mock.Mock(return_value=True)
        sys.modules["agent"] = agent_stub

        try:
            with mock.patch("sys.stdin", io.StringIO(json.dumps({"user_domain": "Example.ORG"}))):
                runpy.run_path(
                    str(CONFIGURE_MODULE_ACTION_DIR / "25configure-user-domain"),
                    run_name="__main__",
                )

            agent_stub.bind_user_domains.assert_called_once_with(["example.org"])
        finally:
            if original_agent is not None:
                sys.modules["agent"] = original_agent
            else:
                del sys.modules["agent"]

    def test_list_user_domains_action_returns_sorted_domain_metadata(self):
        stdout = io.StringIO()
        with (
            mocked_ldap_modules(
                domains={
                    "b.example.org": {
                        "domain_name": "b.example.org",
                        "host": "127.0.0.1",
                        "port": 389,
                        "base_dn": "dc=b,dc=example,dc=org",
                        "schema": "ad",
                        "location": "internal",
                    },
                    "a.example.org": {
                        "domain_name": "a.example.org",
                        "host": "127.0.0.1",
                        "port": 389,
                        "base_dn": "dc=a,dc=example,dc=org",
                        "schema": "rfc2307",
                        "location": "external",
                    },
                }
            ),
            mock.patch("sys.stdin", io.StringIO("{}")),
            mock.patch("sys.stdout", stdout),
        ):
            runpy.run_path(str(LIST_USER_DOMAINS_PATH), run_name="__main__")

        self.assertEqual(
            json.loads(stdout.getvalue()),
            {
                "domains": [
                    {"name": "a.example.org", "schema": "rfc2307", "location": "external"},
                    {"name": "b.example.org", "schema": "ad", "location": "internal"},
                ]
            },
        )

    def test_list_domain_users_action_returns_sorted_users(self):
        stdout = io.StringIO()
        with (
            mocked_ldap_modules(
                domains={
                    "example.org": {
                        "domain_name": "example.org",
                        "host": "127.0.0.1",
                        "port": 389,
                        "base_dn": "dc=example,dc=org",
                        "schema": "rfc2307",
                        "bind_dn": "cn=ldapservice,dc=example,dc=org",
                        "bind_password": "ldap-secret",
                    }
                },
                users_by_domain={
                    "example.org": [
                        {"user": "zoe", "display_name": "Zoe Agent", "locked": False},
                        {"user": "alice", "display_name": "Alice Agent", "locked": True},
                    ]
                },
            ),
            mock.patch("sys.stdin", io.StringIO(json.dumps({"domain": "example.org"}))),
            mock.patch(
                "sys.stdout",
                stdout,
            ),
        ):
            runpy.run_path(str(LIST_DOMAIN_USERS_PATH), run_name="__main__")

        self.assertEqual(
            json.loads(stdout.getvalue()),
            {
                "users": [
                    {"user": "alice", "display_name": "Alice Agent", "locked": True},
                    {"user": "zoe", "display_name": "Zoe Agent", "locked": False},
                ]
            },
        )

    def test_sync_agent_runtime_files_requires_existing_agent(self):
        with tempfile.TemporaryDirectory() as temp_dir, working_directory(temp_dir):
            with (
                mock.patch.object(self.sync.agent, "read_envfile", side_effect=read_envfile, create=True),
                mock.patch.object(
                    self.sync.agent,
                    "write_envfile",
                    side_effect=write_envfile,
                    create=True,
                ),
                self.assertRaisesRegex(ValueError, "agent 99 not found"),
            ):
                self.sync.sync_agent_runtime_files(agent_id=99)
