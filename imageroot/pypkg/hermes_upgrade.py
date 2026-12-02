"""Attest the legacy owner map without modifying legacy agent metadata or its running proxy."""

import os
from pathlib import Path

from hermes_identity import IDP_ENV, ISSUER_ENV, stage_identity

from hermes_agent_state import read_agents_from_state, read_jsonfile, write_jsonfile

PREPARATION = Path("secrets/dashboard-prepared.json")


def desired_configuration():
    return {
        "base_virtualhost": os.getenv("BASE_VIRTUALHOST", "").strip().lower(),
        "user_domain": os.getenv("USER_DOMAIN", "").strip().lower(),
        "agents": read_agents_from_state(),
    }


def snapshot(staged):
    return {
        "version": 1,
        "host": staged["host"],
        "domain": staged["domain"],
        "idp": staged["idp"],
        "issuer": staged["issuer"],
        "owners": {str(a["id"]): {"user": a["allowed_user"], "uuid": a["owner_uuid"]} for a in staged["agents"]},
    }


def prepare_dashboard(idp):
    request = desired_configuration()
    if not request["base_virtualhost"] or not request["agents"]:
        PREPARATION.unlink(missing_ok=True)
        return {"published": False}
    if idp:
        request["idp"] = idp
    confirmed = snapshot(stage_identity(request, confirm_legacy=True))
    write_jsonfile(PREPARATION, confirmed)
    return {"published": True, **confirmed}


def verify_preparation():
    request = desired_configuration()
    if not request["base_virtualhost"] or not request["agents"]:
        return None
    prepared = read_jsonfile(PREPARATION)
    if not isinstance(prepared, dict) or not prepared.get("idp"):
        raise ValueError("published dashboards need the prepare-dashboard action on the preparatory release")
    request["idp"] = prepared["idp"]
    if snapshot(stage_identity(request, confirm_legacy=True)) != prepared:
        raise ValueError("dashboard identities changed since preparation; review the owners and prepare again")
    return prepared


def import_preparation(prepared):
    """Call only after verification, with old gateway workers stopped."""
    import agent

    agent.set_env(IDP_ENV, prepared["idp"])
    agent.set_env(ISSUER_ENV, prepared["issuer"])
    for record in read_agents_from_state():
        owner = prepared["owners"][str(record["id"])]
        record.update(owner_uuid=owner["uuid"], owner_domain=prepared["domain"])
        write_jsonfile(Path("agents") / str(record["id"]) / "metadata.json", record)


def upgrade_configuration():
    """Called under the configure lock, after closing the old gateway."""
    from gateway_lifecycle import close_gateway

    from hermes_agent_state import read_agent_state_report

    close_gateway()
    request = desired_configuration()
    if request["base_virtualhost"] and request["agents"]:
        records = read_agent_state_report(include_identity=True)["agents"]
        if any(not a.get("owner_uuid") for a in records):
            prepared = verify_preparation()
            import_preparation(prepared)
            request["idp"] = prepared["idp"]
        elif PREPARATION.exists():
            # A previous cutover can have imported metadata but stopped before
            # every service was reconciled. Use the same reviewed IdP on retry.
            prepared = verify_preparation()
            request["idp"] = prepared["idp"]
    return request
