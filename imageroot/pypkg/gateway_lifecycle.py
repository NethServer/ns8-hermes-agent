"""Publish only a checked gateway configuration; revoke before changing agent state."""

import fcntl
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import time
from pathlib import Path

from hermes_gateway import render_gateway

from hermes_agent_state import GATEWAY_CONFIG, ensure_private_directory, write_private_textfile

GATEWAY_DIR = GATEWAY_CONFIG.parent
CANDIDATE = GATEWAY_DIR / "candidate.conf"
NETWORK = GATEWAY_DIR / "network.env"
NEXT_NETWORK = GATEWAY_DIR / "candidate-network.env"
TRUST = GATEWAY_DIR / "ca.pem"
NEXT_TRUST = GATEWAY_DIR / "candidate-ca.pem"
UNIT = "hermes-auth.service"


def runtime_file(name):
    # Core can replace the module state directory during restore or clone.
    # This directory belongs to the module's systemd user and survives both.
    return Path(os.getenv("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / f"hermes-{name}"


def recovery_in_progress():
    marker = runtime_file("recovery-task")
    if not marker.exists():
        return False
    task = marker.read_text().strip()
    if task == os.environ["AGENT_TASK_ID"]:
        return False
    import agent

    redis = agent.redis_connect(privileged=True)
    prefix = f"task/{os.environ['AGENT_ID']}/{task}"
    # A cancelled/finished task has an exit code; if the agent crashed its
    # context expires. Never let a stale marker permanently disable recovery.
    return bool(redis.exists(f"{prefix}/context") and not redis.exists(f"{prefix}/exit_code"))


def begin_recovery(*, close=True):
    with runtime_file("configure.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if recovery_in_progress():
            raise RuntimeError("another dashboard recovery task is active")
        runtime_file("recovery-task").write_text(os.environ["AGENT_TASK_ID"])
        if close:
            close_gateway()


def close_gateway():
    # Removing the condition file also prevents a restart or reboot from
    # reopening the old policy after a partially applied configuration.
    GATEWAY_CONFIG.unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "disable", "--now", UNIT], check=True)


def session_key():
    key = GATEWAY_DIR / "session.key"
    if not key.exists():
        write_private_textfile(key, secrets.token_hex(32))
    return key.read_text().strip()


def dashboard_credentials(settings):
    records = []
    for record in settings["agents"]:
        agent_id = record["id"]
        # Podman ignores comments in env-files. Retain the credential only for
        # this installed agent and owner. Removing the file revokes it on ID reuse.
        binding = f"# dashboard owner {settings['issuer']} {record['owner_uuid']}"
        path = GATEWAY_DIR / "agents" / f"{agent_id}.env"
        lines = path.read_text().splitlines() if path.exists() else []
        token = ""
        if lines and lines[0] == binding:
            token = next(
                (
                    line.removeprefix("HERMES_DASHBOARD_SESSION_TOKEN=")
                    for line in lines
                    if line.startswith("HERMES_DASHBOARD_SESSION_TOKEN=")
                ),
                "",
            )
        if not re.fullmatch(r"[a-f0-9]{64}", token):
            token = secrets.token_hex(32)
        records.append(dict(record, dashboard_token=token, binding=binding))
    return records


def stage_gateway(settings):
    ensure_private_directory(GATEWAY_DIR)
    records = settings["agents"]
    if not settings["host"] or not records:
        close_gateway()
        for record in records:
            write_private_textfile(GATEWAY_DIR / "agents" / f"{record['id']}.env", "")
        return
    records = dashboard_credentials(settings)
    config = render_gateway(
        settings["host"],
        settings["issuer"],
        settings["client_id"],
        settings["client_secret"],
        session_key(),
        records,
    )
    write_private_textfile(CANDIDATE, config)
    host = settings.get("idp_loopback_host", "")
    option = f"--add-host={host}:10.0.2.2" if host else ""
    network = f"GATEWAY_HOST_OPTION={option}\n"
    write_private_textfile(NEXT_NETWORK, network)
    ca_file = ssl.get_default_verify_paths().cafile
    if not ca_file:
        raise ValueError("the node has no trusted CA bundle for dashboard OIDC")
    trust = Path(ca_file).read_text()
    write_private_textfile(NEXT_TRUST, trust)
    command = [
        "podman",
        "run",
        "--rm",
        "--network=none",
        "--userns=keep-id:uid=33,gid=33",
        "--volume",
        f"{CANDIDATE.resolve()}:/etc/hermes/gateway.conf:ro,Z",
        os.environ["HERMES_AGENT_AUTH_IMAGE"],
        "apache2",
        "-t",
    ]
    # Syntax diagnostics can quote an entire directive, including its secret.
    if subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        raise ValueError("dashboard gateway configuration check failed")
    if (
        not GATEWAY_CONFIG.exists()
        or GATEWAY_CONFIG.read_text() != config
        or not NETWORK.exists()
        or NETWORK.read_text() != network
        or not TRUST.exists()
        or TRUST.read_text() != trust
    ):
        close_gateway()

    for record in records:
        agent_id = record["id"]
        write_private_textfile(
            GATEWAY_DIR / "agents" / f"{agent_id}.env",
            f"{record['binding']}\n"
            f"HERMES_DASHBOARD_PUBLIC_URL=https://{settings['host']}/hermes-{agent_id}\n"
            f"HERMES_DASHBOARD_SESSION_TOKEN={record['dashboard_token']}\n",
        )


def activate_gateway():
    if CANDIDATE.exists() and NEXT_NETWORK.exists() and NEXT_TRUST.exists():
        os.replace(NEXT_TRUST, TRUST)
        os.replace(NEXT_NETWORK, NETWORK)
        os.replace(CANDIDATE, GATEWAY_CONFIG)
    else:
        raise ValueError("validated dashboard configuration is missing")


def discard_candidate():
    CANDIDATE.unlink(missing_ok=True)
    NEXT_NETWORK.unlink(missing_ok=True)
    NEXT_TRUST.unlink(missing_ok=True)


def remove_legacy_gateway_files():
    for name in ("authproxy.env", "authproxy_secrets.env", "authproxy/agents.json", "authproxy_agents.json"):
        Path(name).unlink(missing_ok=True)


def wait_until_ready(check, description, timeout):
    deadline = time.monotonic() + timeout
    while True:
        try:
            if check():
                return
        except (OSError, http.client.HTTPException):
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{description} did not become ready")
        time.sleep(0.5)


def backend_ready(agent_id):
    private_env = GATEWAY_DIR / "agents" / f"{agent_id}.env"
    token = dict(line.split("=", 1) for line in private_env.read_text().splitlines() if not line.startswith("#"))[
        "HERMES_DASHBOARD_SESSION_TOKEN"
    ]
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(2)
        sock.connect(f"dashboard-sockets/agent-{agent_id}.sock")
        connection = http.client.HTTPConnection("127.0.0.1", 9120, timeout=2)
        connection.sock = sock
        try:
            connection.request("GET", "/api/auth/me", headers={"X-Hermes-Session-Token": token})
            response = connection.getresponse()
            if response.status != 200:
                return False
            try:
                identity = json.loads(response.read(4096))
            except ValueError:
                return False
            return isinstance(identity, dict) and identity.get("provider") == "session-token"
        finally:
            connection.close()


def wait_for_backends(agents):
    pending = {record["id"] for record in agents if record["status"] == "start"}

    def check():
        for agent_id in sorted(pending):
            try:
                if backend_ready(agent_id):
                    pending.remove(agent_id)
            except (OSError, http.client.HTTPException):
                continue
        return not pending

    wait_until_ready(check, "started Hermes dashboards", 120)


def wait_for_gateway():
    def check():
        connection = http.client.HTTPConnection("127.0.0.1", int(os.environ["TCP_PORT"]), timeout=2)
        try:
            connection.request("GET", "/health")
            response = connection.getresponse()
            return response.status == 200 and response.read(64).strip() == b'{"status":"ok"}'
        finally:
            connection.close()

    wait_until_ready(check, "OIDC dashboard gateway", 30)
