# NS8 module lifecycle

The module runs a Hermes gateway and dashboard for each started agent. NS8 actions manage configuration, user systemd units supervise rootless Podman containers, and Traefik publishes the optional shared dashboard. For installation and operator commands, see the [operator guide](README.md).

## Installation

The module image requests account-consumer, IdP client registration, Traefik route-admin and node port-admin permissions and one TCP port for the shared auth listener. The image labels and the three component images are declared in [build-images.sh](build-images.sh). The [Hermes wrapper](containers/hermes/Containerfile) selects the upstream image and uses its prebuilt dashboard assets.

At installation, `create-module` requires Podman 5.1 or later for per-agent volume subpath mounts. It records the timezone, creates the private state directories and shared secrets file, and discovers the node's smarthost settings. The instance stays idle until configured. [Installation action](imageroot/actions/create-module/)

## Configuration and service reconciliation

**The submitted `agents` array is the complete desired list.** Omitting an existing ID removes its pod, generated files, secrets, and home directory from the shared volume. To keep the agent and its data, include its ID with `status: stop`. [Removal helper](imageroot/bin/remove-agent-state)

1. A single per-module lock covers validation through activation. `configure-module` validates the request and existing metadata before changing state. A virtual host with any configured agents requires a resolvable NS8 user domain and a distinct domain user for each agent, including stopped agents. The Settings selectors use `list-user-domains`, `list-domain-users` and `list-oidc-providers`. The module resolves each owner’s immutable directory UUID, registers the confidential client for the selected realm and checks its credentials over verified HTTPS. A link to an existing identity survives a same-name account recreation until an administrator explicitly reassigns it. [Input schema](imageroot/actions/configure-module/validate-input.json)
2. The action renders and syntax-checks the candidate Apache configuration. If access policy changes, it stops the shared gateway synchronously before writing metadata, restarting agents or switching routes. The action saves the shared settings, updates the domain binding, removes deleted agents, and writes the desired agent metadata. It refreshes SMTP settings and generates the runtime files described below.
3. For each submitted agent, a preparation container creates its numbered home in the shared volume if needed. A new home starts with the `NethServer/agents` tap in `skills/.hub/taps.json`. Existing and restored homes retain their tap choices. A seed container mounts that subdirectory at `/opt/data` and creates missing `SOUL.md` and `.env` files from the module templates. Reconfiguring preserves edits to existing regular files, including when an agent's name or role changes. [Seed step](imageroot/configure/steps/75seed-agent-home)
4. The action reloads systemd, reconciles the shared Traefik route, and applies the desired service states. For a started agent it enables both Hermes and the socket relay. It restarts the pair if either is inactive or the agent's startup inputs changed. A stopped agent's units are disabled and its pod is removed. [Configure action](imageroot/actions/configure-module/)

The module records hashes of the startup inputs in `runtime-fingerprints.json`. Agent inputs include metadata, generated public and secret env files, image references, and timezone. The shared auth service has its own inputs, including owner policy, trust bundle, network options, image and listener port. An edit inside an agent's Hermes home does not change these hashes. Restart that agent explicitly when a Hermes setting requires a restart. [Fingerprint definitions](imageroot/pypkg/hermes_agent_state.py)

`get-configuration` returns desired statuses, shared settings, supported roles, the agent limit, the selected IdP, dashboard setup status and any invalid metadata directories. If `invalid_agents` is nonempty, configuration fails with `agent_state_invalid` before an incomplete list can delete data. `get-agent-runtime` separately reports whether each primary Hermes unit is active. [Configuration output](imageroot/actions/get-configuration/validate-output.json) · [Runtime action](imageroot/actions/get-agent-runtime/10read)

## State and credentials

Paths below are relative to the module state directory except for the Podman volume.

| Location | Purpose |
| --- | --- |
| `environment` | Non-secret module and core settings, including timezone, virtual host, user domain, images, and allocated port. |
| `agents/<id>/metadata.json` | Desired state and assignments, including owner UUID and domain when bound. |
| `agents/<id>/agent.env` | Generated public settings for one agent, including identity, timezone, and applicable SMTP or domain settings. |
| `secrets/shared.env` | Persistent shared secrets, including the SMTP password when configured. |
| `secrets/<id>.env` | Private runtime settings for one Hermes container, including its unique API server key and applicable SMTP password. |
| `gateway/` | Generated mode-0600 gateway policy, OIDC client secret, session key, trust bundle and per-agent deployment env files. The gateway gets its policy and CA bundle. Each agent receives only its own deployment credential. |
| `hermes-agents-home` | Shared named volume. Each live Hermes container sees only its own subdirectory at `/opt/data`. Maintenance containers can mount the full volume at `/opt/agents`. |

A smarthost change refreshes shared SMTP settings and restarts active Hermes units. Saving the module configuration refreshes directory assignments, gateway trust and OIDC registration. [Runtime file generator](imageroot/bin/sync-agent-runtime) · [Smarthost event](imageroot/events/smarthost-changed/10reload_services)

## Dashboard routing

A configured virtual host plus at least one configured agent enables the route `<module_id>-hermes-auth`. Traefik terminates TLS and forwards to `127.0.0.1:${TCP_PORT}`. Apache handles the OIDC authorization code flow with PKCE at `/oidc/callback`. The module registers exact URLs and authorizes agent requests against the selected realm’s `ldap_uuid` claim. Each agent prefix has a distinct Apache upstream worker and Unix socket. [Gateway policy](imageroot/pypkg/hermes_gateway.py) · [Route reconciliation](imageroot/configure/steps/90reconcile-desired-routes)

The root redirects a signed-in owner to `/hermes-<id>/`. The gateway strips that prefix on the upstream path, sets `X-Forwarded-Prefix` and overwrites the backend credential after authorization. Hermes uses its public dashboard URL to build prefixed links and enable its native authentication gate. Apache owns the browser session. The upstream receives a per-agent session token and issues its own single-use WebSocket tickets. The agent API stays on pod loopback. [Systemd units](imageroot/systemd/user/)

The per-agent relay runs one unprivileged HAProxy process in the pod. It listens on the module-private Unix socket with mode 0660 and forwards to `127.0.0.1:9120`. It removes backend cookies and service-worker scope headers from ordinary HTTP responses and WebSocket upgrade responses. The gateway can still issue its own secure session cookie. [Relay configuration](containers/socket/haproxy.cfg)

The Hermes logout button finishes with a top-level OIDC logout. The provider returns the browser to `/signed-out`, and the old gateway session cannot open another request or WebSocket. A WebSocket already open at logout can continue until either endpoint closes it. Changes of dashboard ownership stop the gateway and close existing tunnels before activating the new policy. [Gateway lifecycle](imageroot/pypkg/gateway_lifecycle.py)

Check `get-configuration.dashboard_status` for publication intent and installed policy, `get-agent-runtime` for agent state and the journal for `hermes-auth.service` for gateway failures. A 403 after sign-in means the route did not authorize the request. A stopped agent returns 503 to its owner. A 502 indicates an unavailable backend. `/health` reports gateway process health. During configuration, the module also checks each started backend through its protected identity endpoint.

## Network exposure of agent pods

The pod allows host loopback access so agents can reach a smarthost on the same node. This also makes other node-loopback listeners reachable from model-directed tools. Account for that reachability when placing an agent on a node with sensitive local services. Agent containers run rootless, receive per-agent credentials, and publish dashboards only through the authenticated route. [Pod unit](imageroot/systemd/user/hermes-pod@.service)

## Backup and restore

The module's [backup inclusion file](imageroot/etc/state-include.conf) selects `state/agents`, `state/secrets`, and `volumes/hermes-agents-home`. The full agent state directory is included, so snapshots can contain generated `agent.env` files alongside metadata. Shared auth files, sockets, and restart fingerprints are outside these entries.

Restore and clone fence dashboard access before replacing data. Publication requires a matching issuer, provider UUID, realm and immutable owner assignments. Runtime policy, deployment keys and sessions are regenerated on the destination. A non-replacing clone starts unpublished. A non-replacing restore also stays unpublished if the source instance survives or its identity cannot be established. A restore after loss of the source may reclaim its hostname if the local Traefik route inventory confirms it is available. If route ownership cannot be checked, it stays unpublished. A recovered legacy published backup needs its preparation record or explicit owner confirmation. Check Settings for required setup. [Restore action](imageroot/actions/restore-module/) · [Clone action](imageroot/actions/clone-module/)

## Updates and removal

Install the preparatory release before upgrading a published instance. The major runs volume and secret migrations, repairs home ownership and performs the locked dashboard cutover. Its final action step verifies successful completion because core’s migration runner logs hook errors. [Preparatory release](upgrades/prepare/README.md) · [Update entry point](imageroot/update-module.d/) · [Ordered migrations](imageroot/upgrade/)

On uninstall, `destroy-module` removes the shared route, stops the services, removes the pods, and calls the removal helper for each known agent. The helper deletes that agent's subdirectory in the shared volume. [Destroy action](imageroot/actions/destroy-module/)

The [Robot lifecycle suite](tests/kickstart.robot) exercises installation, published and unpublished agents, login, stopping, deletion, and uninstall. The [runtime tests](tests/test_runtime_validation.py) and [signed OIDC gateway tests](tests/test_gateway.py) cover individual behaviors.
