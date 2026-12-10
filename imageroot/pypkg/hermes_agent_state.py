import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path

ENVIRONMENT_FILE = Path("environment")
SECRETS_DIR = Path("secrets")
SHARED_SECRETS_ENVFILE = SECRETS_DIR / "shared.env"
AUTHPROXY_ENVFILE = Path("authproxy.env")
AUTHPROXY_SECRETS_ENVFILE = Path("authproxy_secrets.env")
# Mounted as a directory into hermes-auth so atomic replacements of the
# registry are visible to the running proxy (a single-file bind mount pins
# the old inode).
AUTHPROXY_DIR = Path("authproxy")
AUTHPROXY_AGENTS_FILE = AUTHPROXY_DIR / "agents.json"
LEGACY_AUTHPROXY_AGENTS_FILE = Path("authproxy_agents.json")
AGENTS_DIR = Path("agents")
AGENTS_HOME_VOLUME = "hermes-agents-home"
AGENTS_HOME_MOUNT_DIR = "/opt/agents"
HERMES_RUNTIME_HOME = "/opt/data"
AGENT_DASHBOARD_SOCKETS_DIR = Path("dashboard-sockets")
AUTHPROXY_SOCKET_MOUNT_DIR = "/sockets"
AGENT_PUBLIC_ENVFILE = "agent.env"
AGENT_MANAGED_CONFIG = Path("managed") / "config.yaml"
AGENT_MANAGED_ENVFILE = Path("managed") / ".env"
# Derived, never backed up: records what each running unit was last started
# with so configure-module can leave unchanged agents alone.
RUNTIME_FINGERPRINTS_FILE = Path("runtime-fingerprints.json")
AGENT_RUNTIME_ENV_KEYS = ("HERMES_AGENT_HERMES_IMAGE", "HERMES_AGENT_SOCKET_IMAGE", "TIMEZONE")
AUTH_RUNTIME_ENV_KEYS = ("HERMES_AGENT_AUTH_IMAGE", "TCP_PORT", "TIMEZONE")
SOUL_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates" / "SOUL"
MAX_AGENTS = 30

ALLOWED_ROLES = (
    "default",
    "developer",
    "marketing",
    "sales",
    "customer_support",
    "social_media_manager",
    "business_consultant",
    "researcher",
)
ALLOWED_STATUSES = ("start", "stop")
NAME_PATTERN = re.compile(r"^[A-Za-z ]+$")
AGENT_DIR_PATTERN = re.compile(r"^\d+$")
AGENT_SECRETS_ENVFILE_PATTERN = re.compile(r"^(\d+)\.env$")
AGENT_SECRET_KEY = "HERMES_AGENT_SECRET"
API_SERVER_SECRET_KEY = "API_SERVER_KEY"
AUTH_SESSION_SECRET_KEY = "HERMES_AUTH_SESSION_SECRET"
SMTP_PUBLIC_KEYS = (
    "SMTP_ENABLED",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USERNAME",
    "SMTP_ENCRYPTION",
    "SMTP_TLSVERIFY",
)
SMTP_SECRET_KEY = "SMTP_PASSWORD"
TIMEZONE_ENV = "TIMEZONE"
TIMEZONE_DEFAULT = "UTC"
TCP_PORT_ENV = "TCP_PORT"
BASE_VIRTUALHOST_ENV = "BASE_VIRTUALHOST"
BASE_VIRTUALHOST_PREVIOUS_ENV = "_HERMES_BASE_VIRTUALHOST_PREVIOUS"
LETS_ENCRYPT_ENV = "LETS_ENCRYPT"
LETS_ENCRYPT_PREVIOUS_ENV = "_HERMES_LETS_ENCRYPT_PREVIOUS"
USER_DOMAIN_ENV = "USER_DOMAIN"
AGENT_ALLOWED_USER_ENV = "AGENT_ALLOWED_USER"
DASHBOARD_PORT = 9119
BASE_VIRTUALHOST_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?:(?!-)[A-Za-z0-9-]{1,63}(?<!-)\.)+(?!-)[A-Za-z0-9-]{1,63}(?<!-)$"
)


def env_to_bool(value):
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def bool_to_env(value):
    return "true" if value else "false"


def ensure_private_directory(path):
    directory_path = Path(path)

    if directory_path in {Path("."), Path("/")}:
        return directory_path

    # Walk each path segment without following symlinks so secrets and metadata
    # are never written through attacker-controlled filesystem indirections.
    current_path = Path(directory_path.anchor) if directory_path.is_absolute() else Path(".")
    path_parts = directory_path.parts[1:] if directory_path.is_absolute() else directory_path.parts

    for part in path_parts:
        current_path = current_path / part
        try:
            directory_stat = current_path.lstat()
        except FileNotFoundError:
            current_path.mkdir(mode=0o700)
            continue

        if stat.S_ISLNK(directory_stat.st_mode) or not stat.S_ISDIR(directory_stat.st_mode):
            raise ValueError(f"unsafe directory path: {current_path}")

    os.chmod(directory_path, 0o700)
    return directory_path


def write_private_textfile(path, content, mode=0o600):
    file_path = Path(path)
    parent_path = file_path.parent
    temp_path = None
    file_descriptor = None

    if parent_path != Path("."):
        ensure_private_directory(parent_path)

    try:
        file_stat = file_path.lstat()
    except FileNotFoundError:
        file_stat = None

    # Replace existing files atomically, but reject symlinks and special files
    # so private state cannot be redirected outside the managed tree.
    if file_stat is not None and (stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode)):
        raise ValueError(f"unsafe file path: {file_path}")

    try:
        file_descriptor, temp_path = tempfile.mkstemp(prefix=f".{file_path.name}.", dir=parent_path)
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as temp_file:
            file_descriptor = None
            temp_file.write(content)
            temp_file.flush()
            os.fsync(temp_file.fileno())

        os.chmod(temp_path, mode)
        os.replace(temp_path, file_path)
    except Exception:
        if file_descriptor is not None:
            os.close(file_descriptor)
        if temp_path is not None and os.path.exists(temp_path):
            os.remove(temp_path)
        raise


def read_jsonfile(path):
    file_path = Path(path)
    if not file_path.exists():
        return None

    return json.loads(file_path.read_text(encoding="utf-8"))


def write_jsonfile(path, data):
    file_path = Path(path)
    write_private_textfile(file_path, f"{json.dumps(data, indent=2)}\n")


def shared_route_instance_name(module_id=None, shared_environment=None):
    if shared_environment is None:
        shared_environment = os.environ

    module_value = module_id or shared_environment.get("MODULE_ID") or os.getenv("MODULE_ID")
    if not module_value:
        raise ValueError("MODULE_ID is required to derive route instance names")

    return f"{module_value}-hermes-auth"


def agent_dashboard_socket_name(agent_id):
    if not isinstance(agent_id, int) or agent_id < 1 or agent_id > MAX_AGENTS:
        raise ValueError(f"agent id must be between 1 and {MAX_AGENTS}")

    return f"agent-{agent_id}.sock"


def agent_dashboard_socket_path(agent_id, socket_dir=AUTHPROXY_SOCKET_MOUNT_DIR):
    return str(Path(socket_dir) / agent_dashboard_socket_name(agent_id))


def agent_webapp_socket_path(agent_id, socket_dir=AUTHPROXY_SOCKET_MOUNT_DIR):
    # Keep the dashboard socket name stable for upgrades; the Webapp listener
    # gets its own socket because it has a separate upstream port and auth gate.
    if not isinstance(agent_id, int) or agent_id < 1 or agent_id > MAX_AGENTS:
        raise ValueError(f"agent id must be between 1 and {MAX_AGENTS}")

    return str(Path(socket_dir) / f"agent-{agent_id}-webapp.sock")


def read_agent_state_report():
    """Read every agents/<id>/metadata.json and separate valid from broken ones.

    Returns ``{"agents": [...], "invalid": [{"directory": "7", "error": "..."}]}``.
    One corrupt or tampered file must not take every other agent down with it,
    so callers that only need the healthy set use this and log the rest.
    """

    def validate_agent_metadata(agent_data, index):
        # Metadata is written per agent on disk, so validate every record here
        # before the action layer turns it into systemd, route, or env changes.
        extra_fields = sorted(set(agent_data) - {"id", "name", "role", "status", "allowed_user"})
        if extra_fields:
            raise ValueError(f"agent at index {index} has unexpected fields: {', '.join(extra_fields)}")

        agent_id = agent_data.get("id")
        if not isinstance(agent_id, int) or agent_id < 1 or agent_id > MAX_AGENTS:
            raise ValueError(f"agent at index {index} has an invalid id")

        raw_name = agent_data.get("name")
        if not isinstance(raw_name, str):
            raise ValueError(f"agent at index {index} has an invalid name")

        name = raw_name.strip()
        if not name or not NAME_PATTERN.fullmatch(name):
            raise ValueError(f"agent at index {index} has an invalid name")

        role = agent_data.get("role")
        if role not in ALLOWED_ROLES:
            raise ValueError(f"agent at index {index} has an invalid role")

        status = agent_data.get("status")
        if status not in ALLOWED_STATUSES:
            raise ValueError(f"agent at index {index} has an invalid status")

        raw_allowed_user = agent_data.get("allowed_user", "")
        if raw_allowed_user is None:
            raw_allowed_user = ""
        if not isinstance(raw_allowed_user, str):
            raise ValueError(f"agent at index {index} has an invalid allowed_user")

        allowed_user = raw_allowed_user.strip()

        return {
            "id": agent_id,
            "name": name,
            "role": role,
            "status": status,
            "allowed_user": allowed_user,
        }

    agents = []
    invalid = []
    if not AGENTS_DIR.exists():
        return {"agents": agents, "invalid": invalid}

    for path in sorted(
        AGENTS_DIR.iterdir(),
        key=lambda item: (0, int(item.name)) if AGENT_DIR_PATTERN.fullmatch(item.name) else (1, item.name),
    ):
        if not path.is_dir() or not AGENT_DIR_PATTERN.fullmatch(path.name):
            continue

        try:
            metadata = read_jsonfile(path / "metadata.json")
            if metadata is None:
                continue
            if not isinstance(metadata, dict):
                raise ValueError(f"agent at index {len(agents)} metadata is not an object")
            agent_data = validate_agent_metadata(metadata, len(agents))
            if str(agent_data["id"]) != path.name:
                raise ValueError(
                    f"agent at index {len(agents)} id {agent_data['id']} does not match directory {path.name}"
                )
        except (ValueError, OSError) as error:
            invalid.append({"directory": path.name, "error": str(error)})
            continue

        agents.append(agent_data)

    return {"agents": sorted(agents, key=lambda agent_data: agent_data["id"]), "invalid": invalid}


def read_agents_from_state(strict=True):
    """Return the valid agents; with ``strict`` (default) raise if any record is broken."""
    report = read_agent_state_report()
    if strict and report["invalid"]:
        details = "; ".join(f"agents/{entry['directory']}: {entry['error']}" for entry in report["invalid"])
        raise ValueError(f"invalid agent metadata: {details}")
    return report["agents"]


def list_known_agent_ids():
    ids = set()

    def record_agent_id(raw_agent_id):
        agent_id = int(raw_agent_id)
        if 1 <= agent_id <= MAX_AGENTS:
            ids.add(agent_id)

    # Union metadata directories with secrets files so cleanup steps still see
    # IDs that were only partially removed by an earlier failed run.
    if AGENTS_DIR.exists():
        for path in AGENTS_DIR.iterdir():
            if path.is_dir() and AGENT_DIR_PATTERN.fullmatch(path.name):
                record_agent_id(path.name)

    if SECRETS_DIR.exists():
        for path in SECRETS_DIR.iterdir():
            match = AGENT_SECRETS_ENVFILE_PATTERN.fullmatch(path.name)
            if match:
                record_agent_id(match.group(1))

    return sorted(ids)


def _read_text_or_empty(path):
    file_path = Path(path)
    try:
        return file_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _fingerprint(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


def agent_runtime_fingerprint(agent_id, environment=None):
    """Hash of everything hermes@<id> and hermes-socket@<id> consume at start."""
    if environment is None:
        environment = os.environ

    agent_dir = AGENTS_DIR / str(agent_id)
    return _fingerprint(
        {
            "metadata": _read_text_or_empty(agent_dir / "metadata.json"),
            "public_env": _read_text_or_empty(agent_dir / AGENT_PUBLIC_ENVFILE),
            "secrets": _read_text_or_empty(SECRETS_DIR / f"{agent_id}.env"),
            "managed_config": _read_text_or_empty(agent_dir / AGENT_MANAGED_CONFIG),
            "managed_env": _read_text_or_empty(agent_dir / AGENT_MANAGED_ENVFILE),
            "environment": {key: environment.get(key, "") for key in AGENT_RUNTIME_ENV_KEYS},
        }
    )


def auth_runtime_fingerprint(environment=None):
    """Hash of everything hermes-auth.service consumes at start."""
    if environment is None:
        environment = os.environ

    return _fingerprint(
        {
            "env": _read_text_or_empty(AUTHPROXY_ENVFILE),
            "secrets": _read_text_or_empty(AUTHPROXY_SECRETS_ENVFILE),
            "agents": _read_text_or_empty(AUTHPROXY_AGENTS_FILE),
            "environment": {key: environment.get(key, "") for key in AUTH_RUNTIME_ENV_KEYS},
        }
    )


def read_runtime_fingerprints():
    try:
        data = read_jsonfile(RUNTIME_FINGERPRINTS_FILE)
    except (OSError, ValueError):
        data = None

    if not isinstance(data, dict):
        return {"agents": {}, "auth": ""}

    agents = data.get("agents")
    auth = data.get("auth")
    return {
        "agents": {str(key): str(value) for key, value in agents.items()} if isinstance(agents, dict) else {},
        "auth": auth if isinstance(auth, str) else "",
    }


def write_runtime_fingerprints(fingerprints):
    write_jsonfile(RUNTIME_FINGERPRINTS_FILE, fingerprints)
