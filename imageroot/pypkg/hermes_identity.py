"""Resolve a published dashboard's NS8 identity before changing its routing policy."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from hermes_agent_state import BASE_VIRTUALHOST_PATTERN, read_agent_state_report, read_jsonfile, write_jsonfile
from hermes_user_domain import auth_required, get_domain_details, normalize_user_domain

IDP_ENV = "HERMES_IDP_UUID"
ISSUER_ENV = "HERMES_OIDC_ISSUER"
PENDING_FILE = Path("gateway-identity.pending.json")


class IdentityError(ValueError):
    def __init__(self, field, code):
        super().__init__(code)
        self.field = field
        self.code = code


def oidc_providers():
    import agent

    services = agent.list_service_providers(agent.redis_connect(use_replica=True), "oidc", "http")
    providers = []
    for service in services:
        prefix = service.get("issuer_url_prefix", "")
        try:
            url = urlsplit(prefix)
            provider_uuid = str(UUID(service["module_uuid"]))
        except (ValueError, KeyError, TypeError):
            continue
        if (
            url.scheme != "https"
            or not BASE_VIRTUALHOST_PATTERN.fullmatch(url.hostname or "")
            or url.netloc != url.hostname
            or not re.fullmatch(r"/[A-Za-z0-9._/-]*/", url.path)
            or ".." in url.path
            or url.query
            or url.fragment
            or not re.fullmatch(r"idp[1-9][0-9]*", service.get("module_id", ""))
        ):
            continue
        providers.append(
            {
                "uuid": provider_uuid,
                "host": url.hostname,
                "prefix": prefix,
                "module_id": service["module_id"],
                "node": str(service.get("node", "")),
            }
        )
    return sorted(providers, key=lambda p: (p["host"], p["module_id"]))


def select_provider(providers, requested):
    matches = [p for p in providers if not requested or p["uuid"] == requested]
    if not matches:
        raise IdentityError("idp", "identity_provider_unavailable")
    if len(matches) != 1:
        raise IdentityError("idp", "identity_provider_required")
    return matches[0]


def directory_owner(client, schema, user, field):
    attribute = "objectGUID" if schema == "ad" else "entryUUID"
    try:
        attrs = client.get_user_entry(user, lextra_attributes=[attribute])["attributes"]
        raw = attrs[attribute]
        if isinstance(raw, list):
            (raw,) = raw
        if schema == "ad" and isinstance(raw, bytes):
            owner = UUID(bytes_le=raw)
        else:
            owner = UUID(raw.decode("ascii") if isinstance(raw, bytes) else str(raw))
        locked = bool(attrs.get("pwdAccountLockedTime")) or int(attrs.get("userAccountControl", 0) or 0) & 2
    except Exception:
        raise IdentityError(field, "owner_identity_unavailable") from None
    if locked:
        raise IdentityError(field, "owner_account_locked")
    return str(owner)


def assigned_agents(agents, previous, domain, details, publishing, confirm_legacy=False):
    previous_by_id = {a["id"]: a for a in previous}
    owned = set()
    client = None
    records = []
    for index, submitted in enumerate(agents):
        record = {k: submitted[k] for k in ("id", "name", "role", "status")}
        record["name"] = record["name"].strip()
        record["allowed_user"] = user = (submitted.get("allowed_user") or "").strip()
        old = previous_by_id.get(record["id"], {})
        same_assignment = old.get("allowed_user") == user and (old.get("owner_domain") == domain or not publishing)
        key = old.get("owner_uuid") if same_assignment else None
        if publishing:
            if client is None:
                from agent.ldapclient import Ldapclient

                client = Ldapclient.factory(**details)
            field = f"agents[{index}].allowed_user"
            current = directory_owner(client, details["schema"], user, field)
            same_name = old.get("allowed_user") == user
            unverified = same_name and not old.get("owner_uuid") and not confirm_legacy
            domain_changed = same_name and old.get("owner_uuid") and old.get("owner_domain") != domain
            if (unverified or domain_changed or (key and key != current)) and not submitted.get(
                "reassign_owner", False
            ):
                raise IdentityError(field, "owner_identity_changed")
            if current in owned:
                raise IdentityError(field, "agent_allowed_user_duplicated")
            owned.add(current)
            key = current
        if key:
            record.update(owner_uuid=key, owner_domain=domain if publishing else old["owner_domain"])
        records.append(record)
    return sorted(records, key=lambda r: r["id"])


def check_client_ready(settings, secret):
    # register-client preserves an administrator's disabled flag. Introspection
    # accepts an unknown token from a working confidential client and answers
    # inactive. Send the credential in the TLS request body, never in argv.
    command = [
        "curl",
        "--disable",
        "--silent",
        "--fail",
        "--max-time",
        "10",
        "--proto",
        "=https",
        "--noproxy",
        "*",
        "--data-binary",
        "@-",
    ]
    host = settings["idp_loopback_host"]
    if host:
        command.extend(["--resolve", f"{host}:443:127.0.0.1"])
    command.append(settings["issuer"] + "/protocol/openid-connect/token/introspect")
    body = urlencode(
        {
            "client_id": settings["client_id"],
            "client_secret": secret,
            "token": "ns8-dashboard-readiness",
        }
    )
    result = subprocess.run(command, input=body, capture_output=True, text=True)
    try:
        active = json.loads(result.stdout)["active"] if result.returncode == 0 else None
    except (ValueError, KeyError, TypeError):
        active = None
    if active is not False:
        raise IdentityError("idp", "oidc_client_unavailable")


def register_client(settings, hosts):
    import agent.tasks

    hosts = sorted(set(hosts))
    response = agent.tasks.run(
        agent_id="module/" + settings["provider_id"],
        action="register-client",
        data={
            "domain": settings["domain"],
            "redirect_uris": [f"https://{host}/oidc/callback" for host in hosts],
            "post_logout_redirect_uris": [f"https://{host}/signed-out" for host in hosts],
            "web_origins": [],
        },
    )
    result = response.get("output")
    if response.get("exit_code") != 0 or not isinstance(result, dict):
        raise IdentityError("idp", "oidc_client_registration_failed")
    if (
        result.get("client_id") != settings["client_id"]
        or result.get("issuer") != settings["issuer"]
        or result.get("realm") != settings["domain"]
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", result.get("client_secret") or "")
    ):
        raise IdentityError("idp", "oidc_client_registration_invalid")
    check_client_ready(settings, result["client_secret"])
    return result["client_secret"]


def stage_identity(request, *, confirm_legacy=False):
    import agent

    host = request.get("base_virtualhost", os.getenv("BASE_VIRTUALHOST", "")).strip().lower()
    domain = normalize_user_domain(request.get("user_domain", os.getenv("USER_DOMAIN", "")))
    idp = request.get("idp", os.getenv(IDP_ENV, ""))
    agents = request["agents"]
    publishing = auth_required(host, agents)
    report = read_agent_state_report(include_identity=True)
    if report["invalid"]:
        raise IdentityError("agents", "agent_state_invalid")
    details = get_domain_details(domain) if publishing and domain else None
    if publishing and not details:
        raise IdentityError("user_domain", "user_domain_invalid")
    staged = {
        "host": host,
        "domain": domain,
        "idp": idp,
        "provider_id": "",
        "issuer": "",
        "client_id": "",
        "client_secret": "",
        "idp_loopback_host": "",
        "prune_callbacks": False,
        "agents": assigned_agents(agents, report["agents"], domain, details, publishing, confirm_legacy),
    }
    if not publishing:
        return staged
    provider = select_provider(oidc_providers(), idp)
    staged.update(
        idp=provider["uuid"],
        provider_id=provider["module_id"],
        issuer=provider["prefix"] + domain,
        client_id=os.environ["MODULE_ID"],
    )
    if provider["node"] and provider["node"] == os.getenv("NODE_ID"):
        staged["idp_loopback_host"] = provider["host"]
    # register-client requires a domain binding. Keep the old binding and its
    # callback alive until the old gateway has closed its connections.
    rdb = agent.redis_connect()
    bound = agent.get_bound_domain_list(rdb)
    added = domain not in bound
    if added and not agent.bind_user_domains(sorted({*bound, domain})):
        raise IdentityError("user_domain", "user_domain_binding_failed")
    old_host = os.getenv("BASE_VIRTUALHOST", "").strip().lower()
    hosts = [host]
    if os.getenv(ISSUER_ENV) == staged["issuer"] and old_host and old_host != host:
        if not BASE_VIRTUALHOST_PATTERN.fullmatch(old_host):
            raise IdentityError("base_virtualhost", "base_virtualhost_invalid")
        hosts.append(old_host)
        staged["prune_callbacks"] = True
    try:
        staged["client_secret"] = register_client(staged, hosts)
    except Exception:
        if added:
            agent.bind_user_domains(bound)
        raise
    return staged


def write_pending_identity(identity):
    # A previous failed task can leave this file. Bind it to the current
    # task so its secrets and policy cannot be reused by an unrelated retry.
    write_jsonfile(PENDING_FILE, {"task": os.getenv("AGENT_TASK_ID"), "identity": identity})


def read_pending_identity():
    staged = read_jsonfile(PENDING_FILE)
    if not isinstance(staged, dict) or staged.get("task") != os.getenv("AGENT_TASK_ID"):
        raise ValueError("the identity for this configuration task has not been staged")
    return staged["identity"]


def clear_generated_gateway():
    """Never start a restored or cloned gateway with another installation's sessions."""
    if Path("gateway").exists():
        shutil.rmtree("gateway")
    PENDING_FILE.unlink(missing_ok=True)


def recovered_configuration(publish=True):
    from hermes_agent_state import (
        BASE_VIRTUALHOST_ENV,
        LETS_ENCRYPT_ENV,
        USER_DOMAIN_ENV,
        env_to_bool,
        read_agents_from_state,
    )

    if not publish:
        import agent

        from hermes_agent_state import BASE_VIRTUALHOST_PREVIOUS_ENV, LETS_ENCRYPT_PREVIOUS_ENV

        # A non-replacing clone has never owned the source route/certificate.
        # Removing the copied host first also suppresses legacy TLS cleanup.
        copied = [BASE_VIRTUALHOST_ENV, BASE_VIRTUALHOST_PREVIOUS_ENV, LETS_ENCRYPT_ENV, LETS_ENCRYPT_PREVIOUS_ENV]
        agent.munset_env(copied)
        for key in copied:
            os.environ.pop(key, None)

    configure_request = {
        "base_virtualhost": (os.getenv(BASE_VIRTUALHOST_ENV) or "").strip().lower() if publish else "",
        "user_domain": (os.getenv(USER_DOMAIN_ENV) or "").strip().lower(),
        "lets_encrypt": publish and env_to_bool(os.getenv(LETS_ENCRYPT_ENV)),
        "agents": read_agents_from_state(),
    }

    if configure_request["base_virtualhost"] and configure_request["agents"]:
        from hermes_upgrade import PREPARATION, import_preparation, verify_preparation

        records = read_agent_state_report(include_identity=True)["agents"]
        if any(not a.get("owner_uuid") for a in records) and PREPARATION.exists():
            prepared = verify_preparation()
            import_preparation(prepared)
            configure_request["idp"] = prepared["idp"]
            return configure_request
        provider_uuid = os.getenv(IDP_ENV, "")
        issuer = os.getenv(ISSUER_ENV, "")
        if not provider_uuid or not issuer:
            raise ValueError("dashboard is closed: select an IdP and confirm restored agent owners in Settings")
        provider = select_provider(oidc_providers(), provider_uuid)
        if provider["prefix"] + configure_request["user_domain"] != issuer:
            raise ValueError("dashboard is closed: the restored issuer differs from the destination IdP")
        if any(not a.get("owner_uuid") or a.get("owner_domain") != configure_request["user_domain"] for a in records):
            raise ValueError("dashboard is closed: confirm restored agent owners in Settings")
        configure_request["idp"] = provider_uuid

    return configure_request
