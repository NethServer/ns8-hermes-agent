"""Generate the private Apache include. No request-time module code runs in the gateway."""

import base64
import json
import re
from uuid import UUID

from hermes_agent_state import BASE_VIRTUALHOST_PATTERN, MAX_AGENTS


def _agent_policy(record, host):
    number = record["id"]
    if type(number) is not int or not 1 <= number <= MAX_AGENTS:
        raise ValueError("invalid agent id")
    owner = str(UUID(record["owner_uuid"]))
    prefix = f"/hermes-{number}"
    # A different HTTP authority selects a separate Apache worker for every socket.
    # Host is set independently below for the upstream Hermes loopback host check.
    worker = f"http://127.0.0.1:{10000 + number}/"
    identity = {"user_id": owner, "display_name": record["allowed_user"], "provider": "NS8"}
    owner_json = base64.b64encode(json.dumps(identity).encode()).decode("ascii")

    rules = [
        f'<LocationMatch "^{prefix}(?:/|$)">',
        "    AuthType openid-connect",
        "    <RequireAll>",
        "        Require valid-user",
        f"        Require claim ldap_uuid~(?i)^{owner}$",
        f'''        Require expr "req('Origin') == '' || req('Origin') == 'https://{host}'"''',
        "    </RequireAll>",
        "    Options +FollowSymLinks",
        "    RewriteEngine On",
    ]
    if record["status"] == "stop":
        rules.extend(["    RewriteRule ^ - [R=503,END]", "</LocationMatch>"])
    elif record["status"] == "start":
        token = record.get("dashboard_token", "")
        if not re.fullmatch(r"[a-f0-9]{64}", token):
            raise ValueError("invalid private dashboard token")
        rules.extend(
            [
                f"    RewriteCond %{{REQUEST_URI}} ^{prefix}$",
                f"    RewriteRule ^ {prefix}/ [R=302,END]",
                f"    RewriteCond %{{REQUEST_URI}} ^{prefix}/auth/logout$",
                # Hermes posts here, then navigates the top-level browser to /login.
                # Preserve the ID token until that navigation starts RP-initiated logout.
                "    RewriteRule ^ - [R=204,END]",
                f"    SetEnv HERMES_OWNER_JSON {owner_json}",
                "    RequestHeader unset Cookie",
                "    RequestHeader unset Authorization",
                f"    RequestHeader set X-Hermes-Session-Token {token}",
                "    RequestHeader unset Proxy-Authorization",
                "    RequestHeader unset X-Hermes-Authenticated-User",
                "    RequestHeader set Host 127.0.0.1:9120",
                f"    RequestHeader set X-Forwarded-Prefix {prefix}",
                # Only same-origin requests pass the preceding authorization rule.
                '''    RequestHeader set Origin "http://127.0.0.1:9120" "expr=-n req('Origin')"''',
                "    Header onsuccess unset Set-Cookie",
                "    Header always unset Service-Worker-Allowed",
                "    Header onsuccess unset Service-Worker-Allowed",
                "</LocationMatch>",
                f'ProxyPass "{prefix}/" "unix:/sockets/agent-{number}.sock|{worker}" upgrade=websocket',
                f'ProxyPassReverse "{prefix}/" "{worker}"',
            ]
        )
    else:
        raise ValueError("invalid desired status")
    return owner, prefix, rules


def render_gateway(host, issuer, client_id, client_secret, session_secret, agents):
    """Render a complete gateway vhost for one module and its fixed owner assignments."""
    if not BASE_VIRTUALHOST_PATTERN.fullmatch(host):
        raise ValueError("invalid gateway hostname")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~-]+)*/?", issuer):
        raise ValueError("invalid OIDC issuer")
    # These opaque values occupy Apache directive arguments. Reject shell-like,
    # whitespace and interpolation syntax; do not emit their values on errors.
    if not all(re.fullmatch(r"[a-zA-Z0-9_~./+:=-]+", v or "") for v in (client_id, client_secret, session_secret)):
        raise ValueError("invalid OIDC client or credential")
    owners = {}
    routes = []
    for record in agents:
        owner, prefix, rules = _agent_policy(record, host)
        if owner in owners or prefix in owners.values():
            raise ValueError("duplicate agent or owner")
        owners[owner] = prefix
        routes.extend(rules)

    root_rules = []
    for owner, prefix in owners.items():
        root_rules.extend(
            [
                f"    RewriteCond %{{REMOTE_USER}} ^{owner}$ [NC]",
                "    RewriteCond %{REQUEST_URI} ^/(config)?$",
                f"    RewriteRule ^ {prefix}/%1 [R=302,END]",
            ]
        )

    return f"""<VirtualHost *:9119>
ServerName https://{host}:443
UseCanonicalName On
ProxyRequests Off
ProxyPreserveHost On
ProxyAddHeaders Off
RequestHeader unset Forwarded early
RequestHeader unset X-Forwarded-Host early
RequestHeader unset X-Forwarded-For early
RequestHeader unset X-Forwarded-Prefix early
RequestHeader set X-Forwarded-Proto https early

OIDCProviderIssuer {issuer}
OIDCProviderMetadataURL {issuer.rstrip("/")}/.well-known/openid-configuration
OIDCClientID {client_id}
OIDCClientSecret {client_secret}
OIDCCryptoPassphrase {session_secret}
OIDCRedirectURI https://{host}/oidc/callback
OIDCDefaultLoggedOutURL https://{host}/signed-out
OIDCResponseType code
OIDCPKCEMethod S256
OIDCRemoteUserClaim ldap_uuid
OIDCScope "openid profile"
OIDCCookie __Host-hermes-session
OIDCCookiePath /
OIDCCookieHTTPOnly On
OIDCCookieSameSite Lax
OIDCUnAutzAction 403
OIDCXForwardedHeaders X-Forwarded-Proto
OIDCSessionType server-cache
OIDCPassClaimsAs none
OIDCPassAccessToken Off
OIDCPassRefreshToken Off

<Location />
    AuthzSendForbiddenOnFailure On
    Require all denied
</Location>
<LocationMatch "^/oidc/callback$">
    AuthType openid-connect
    Require valid-user
</LocationMatch>
<LocationMatch "^/(?:config)?$">
    AuthType openid-connect
    Require valid-user
    Options +FollowSymLinks
    RewriteEngine On
{chr(10).join(root_rules)}
    RewriteRule ^ - [F,END]
</LocationMatch>

AliasMatch "^/health$" "/srv/hermes/health"
<LocationMatch "^/health$">
    Require all granted
    ForceType application/json
</LocationMatch>
AliasMatch "^/signed-out$" "/srv/hermes/signed-out.html"
RedirectMatch 303 "^/(?:login|hermes-[0-9]+/login)$" "https://{host}/oidc/callback?logout=https://{host}/signed-out"
AliasMatch "^/hermes-[0-9]+/api/auth/me$" "/srv/hermes/identity.shtml"
ProxyPassMatch "^/hermes-[0-9]+/(?:api/auth/me|auth/logout|login)$" "!"
{chr(10).join(routes)}
<LocationMatch "^/(?:signed-out|login|hermes-[0-9]+/login)$">
    Require all granted
    ForceType text/html
</LocationMatch>
</VirtualHost>
"""
