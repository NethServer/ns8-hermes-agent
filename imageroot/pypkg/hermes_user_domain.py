import importlib
import sys

USER_DOMAIN_ENV = "USER_DOMAIN"


def normalize_user_domain(value):
    return (value or "").strip().lower()


def normalize_allowed_user(value):
    return (value or "").strip()


def auth_required(base_virtualhost, agents):
    return bool((base_virtualhost or "").strip()) and bool(agents)


def _ldapproxy_client():
    ldapproxy_module = sys.modules.get("agent.ldapproxy")
    if ldapproxy_module is None:
        ldapproxy_module = importlib.import_module("agent.ldapproxy")

    return ldapproxy_module.Ldapproxy()


def _ldapclient_factory():
    ldapclient_module = sys.modules.get("agent.ldapclient")
    if ldapclient_module is None:
        ldapclient_module = importlib.import_module("agent.ldapclient")

    return ldapclient_module.Ldapclient


def list_user_domains():
    return sorted(_ldapproxy_client().get_domains_list())


def get_domain_details(user_domain):
    normalized_domain = normalize_user_domain(user_domain)
    if not normalized_domain:
        return None

    return _ldapproxy_client().get_domain(normalized_domain)


def list_domain_users(user_domain, extra_info=True):
    domain_details = get_domain_details(user_domain)
    if domain_details is None:
        raise ValueError(f"user domain not found: {user_domain}")

    users = _ldapclient_factory().factory(**domain_details).list_users(extra_info=extra_info)
    return sorted(users, key=lambda record: record["user"])


def list_domain_usernames(user_domain):
    return {record["user"] for record in list_domain_users(user_domain, extra_info=False)}
