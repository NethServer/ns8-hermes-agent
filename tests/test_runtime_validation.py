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
CONFIGURE_MODULE_ACTION_DIR = ROOT / "imageroot" / "configure" / "steps"
DESTROY_MODULE_ACTION_DIR = ROOT / "imageroot" / "actions" / "destroy-module"
RESTORE_MODULE_ACTION_DIR = ROOT / "imageroot" / "actions" / "restore-module"
UPDATE_MODULE_SCRIPT_DIR = ROOT / "imageroot" / "upgrade"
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
        self.assertNotIn("HERMES_DASHBOARD_INSECURE", service_template)
        self.assertIn("gateway run", service_template)
        self.assertNotIn("seed-agent-home", service_template)

        self.assertIn("Description=Hermes OIDC dashboard gateway", auth_template)
        self.assertIn("--name hermes-auth", auth_template)
        self.assertIn("--network=slirp4netns:allow_host_loopback=true", auth_template)
        self.assertIn("--publish 127.0.0.1:${TCP_PORT}:9119", auth_template)
        self.assertIn("install -d -m 0770 %S/state/dashboard-sockets", auth_template)
        self.assertIn("gateway/gateway.conf:/etc/hermes/gateway.conf:ro,Z", auth_template)
        self.assertIn("--volume %S/state/dashboard-sockets:/sockets:ro,z", auth_template)
        self.assertIn("--userns=keep-id:uid=33,gid=33", auth_template)
        self.assertNotIn("authproxy_secrets.env", auth_template)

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
        self.assertIn("--env HERMES_AGENT_ID=%i", socket_template)
        self.assertIn("--cap-drop=ALL", socket_template)
        self.assertNotIn("ExecStartPost=/bin/sh -c", socket_template)

    def test_hermes_containerfile_uses_expected_base_image(self):
        containerfile = HERMES_CONTAINERFILE_PATH.read_text(encoding="utf-8")

        self.assertEqual(
            containerfile.splitlines()[0],
            "FROM docker.io/nousresearch/hermes-agent:v0.23.6"
            "@sha256:0baca7f8fc79c3cac0b06d3537e8d2e98b5ee1283f2d7d73a763d42cabfa579b",
        )
        pip_install = 'pip --python "$HERMES_PYTHON" install --no-cache-dir'
        self.assertIn(pip_install, containerfile)
        pip_block = containerfile.split(pip_install, 1)[1].split("\n    &&", 1)[0]
        for package in pip_block.replace("\\", " ").split():
            self.assertRegex(package, r"^[A-Za-z0-9_.-]+==[0-9][A-Za-z0-9_.]*$", f"unpinned pip package: {package}")
        self.assertIn("npm install -g --prefix /usr/local @qwen-code/qwen-code@0.29.0", containerfile)
        self.assertNotIn("USER hermes", containerfile)
        self.assertIn("USER root", containerfile)
        self.assertFalse(
            any(line.lstrip().startswith(("ENTRYPOINT", "ENV PATH")) for line in containerfile.splitlines()),
            "the wrapper must inherit the upstream entrypoint and PATH",
        )
        self.assertIn("COPY --chmod=0644 favicon.ico /opt/hermes/hermes_cli/web_dist/favicon.ico", containerfile)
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

        self.assertIn("libapache2-mod-auth-openidc", containerfile)
        self.assertNotIn("authproxy.py", containerfile)

    def test_socket_containerfile_installs_relay_runtime(self):
        containerfile = SOCKET_CONTAINERFILE_PATH.read_text(encoding="utf-8")

        self.assertIn("FROM docker.io/library/debian:13-slim@sha256:", containerfile)
        self.assertIn('org.opencontainers.image.title="hermes-agent-socket"', containerfile)
        self.assertIn("USER haproxy:0", containerfile)
        self.assertIn('"/usr/sbin/haproxy"', containerfile)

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
        self.assertIn("ns8_dashboard_fixture.py", kickstart)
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
            self.assertEqual(
                set(agent_secrets),
                {
                    "API_SERVER_KEY",
                    "HERMES_AGENT_SECRET",
                    "SMTP_PASSWORD",
                },
            )
            self.assertEqual(shared_secrets["SMTP_PASSWORD"], "secret-pass")
            self.assertFalse(Path("authproxy_secrets.env").exists())
            self.assertTrue((Path("agents") / "1" / "agent.env").is_file())
            self.assertTrue((self.state.SECRETS_DIR / "1.env").is_file())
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
            self.assertFalse(Path("authproxy_secrets.env").exists())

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
            self.assertEqual(set(agent_secrets), {"API_SERVER_KEY", "HERMES_AGENT_SECRET", "SMTP_PASSWORD"})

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

    def test_update_reconciles_through_locked_configure_action(self):
        with mock.patch("os.execl") as execute:
            runpy.run_path(str(UPDATE_RESTART_SCRIPT_PATH), run_name="__main__")
        apply = ROOT / "imageroot" / "actions" / "configure-module" / "09apply"
        execute.assert_called_once_with(apply, str(apply), "--upgrade")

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
                tempfile.TemporaryDirectory() as isolated_state,
                working_directory(isolated_state),
                mock.patch("hermes_identity.read_pending_identity", return_value={"idp": "", "issuer": ""}),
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
            self.assertEqual(set(agent_secrets), {"API_SERVER_KEY", "HERMES_AGENT_SECRET", "SMTP_PASSWORD"})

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
                    command_list.pop(0), ["systemctl", "--user", "disable", "--now", "hermes-auth.service"]
                )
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
        # Step 17 stages the checked config before step 95 activates it.
        self.state.write_private_textfile(Path("gateway/candidate.conf"), Path("gateway/gateway.conf").read_text())
        self.state.write_private_textfile(Path("gateway/candidate-network.env"), "")
        self.state.write_private_textfile(Path("gateway/candidate-ca.pem"), "fixture")
        active_units = set(active_units or [])
        commands = []

        def run_side_effect(command, **kwargs):
            commands.append(command)
            if command[:4] == ["systemctl", "--user", "is-active", "--quiet"]:
                return types.SimpleNamespace(returncode=0 if command[4] in active_units else 3)
            return types.SimpleNamespace(returncode=0)

        with (
            stubbed_agent_module(unset_env=mock.Mock()),
            mock.patch("gateway_lifecycle.wait_for_backends"),
            mock.patch("gateway_lifecycle.wait_for_gateway"),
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
            self.state.write_private_textfile(Path("gateway/gateway.conf"), "first")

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
            self.state.write_private_textfile(Path("gateway/gateway.conf"), "second")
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

                staged = {
                    "host": "agents.example.org",
                    "domain": "example.org",
                    "issuer": "https://id.example.org/realms/example.org",
                    "idp": "test-provider",
                    "client_id": "hermes-agent1",
                    "client_secret": "fixture",
                    "prune_callbacks": False,
                    "agents": [
                        dict(
                            json.loads(request)["agents"][0],
                            owner_uuid="ab610f26-88a2-11ee-8178-5557bb395b44",
                            owner_domain="example.org",
                        )
                    ],
                }
                with (
                    mock.patch("hermes_identity.stage_identity", return_value=staged),
                    mock.patch("gateway_lifecycle.wait_for_backends"),
                    mock.patch("gateway_lifecycle.wait_for_gateway"),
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
                            "HERMES_AGENT_AUTH_IMAGE": "test/gateway",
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

    def test_restore_reconciles_through_locked_configure_action(self):
        with (
            stubbed_agent_module(),
            mock.patch("sys.stdin", io.StringIO('{"environment":{}, "replace":true}')),
            mock.patch("os.execl") as execute,
        ):
            runpy.run_path(str(RESTORE_CONFIGURE_PATH), run_name="__main__")
        apply = ROOT / "imageroot" / "actions" / "configure-module" / "09apply"
        execute.assert_called_once_with(apply, str(apply), "--restore")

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
        agent_tasks_stub.run = mock.Mock(
            side_effect=[
                {"exit_code": 0, "output": [{"instance": "hermes-agent1-hermes-auth", "host": "agents.test"}]},
                {"exit_code": 0},
            ]
        )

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
                            self.state.BASE_VIRTUALHOST_ENV: "agents.test",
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
                            action="list-routes",
                            data={"expand_list": True},
                        ),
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
                    "idp": "",
                    "dashboard_status": "setup-required",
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
            self.assertFalse(Path("gateway/gateway.conf").exists())
            self.assertIn("ignoring agents/2", stderr.getvalue())

    def test_validation_constants_match_schemas_and_ui_fallbacks(self):
        """Roles, the name pattern and the agent limit are defined once in
        hermes_agent_state; every copy (both JSON schemas and the UI fallback
        list) must stay identical or the UI can silently drop agents."""
        import re

        input_schema = json.loads(
            (ROOT / "imageroot" / "actions" / "configure-module" / "validate-input.json").read_text(encoding="utf-8")
        )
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

    def test_remove_agent_state_removes_dashboard_socket_on_success(self):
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
            with (
                mock.patch("sys.stdin", io.StringIO(json.dumps({"user_domain": "Example.ORG"}))),
                mock.patch("hermes_identity.read_pending_identity", return_value={"prune_callbacks": False}),
            ):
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
