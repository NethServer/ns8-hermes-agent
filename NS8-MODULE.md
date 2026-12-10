# NS8 module lifecycle

The module runs a Hermes gateway and dashboard for each started agent. NS8 actions manage configuration, user systemd units supervise rootless Podman containers, and Traefik publishes the optional shared dashboard. For installation and operator commands, see the [operator guide](README.md).

## Installation

The module image requests account-consumer, Traefik route-admin, and node port-admin permissions and one TCP port for the shared auth listener. The image labels and the three component images are declared in [build-images.sh](build-images.sh). The [Hermes wrapper](containers/hermes/Containerfile) selects the upstream image and builds the dashboard assets.

At installation, `create-module` requires Podman 5.1 or later for per-agent volume subpath mounts. It records the timezone, creates the private state directories and shared secrets file, and discovers the node's smarthost settings. The instance stays idle until configured. [Installation action](imageroot/actions/create-module/)

## Configuration and service reconciliation

**The submitted `agents` array is the complete desired list.** Omitting an existing ID removes its pod, generated files, secrets, and home directory from the shared volume. To keep the agent and its data, include its ID with `status: stop`. [Removal helper](imageroot/bin/remove-agent-state)

1. `configure-module` validates the request and existing metadata before changing state. A virtual host with any configured agents requires a resolvable NS8 user domain and a distinct domain user for each agent, including stopped agents. The Settings selectors use `list-user-domains` and `list-domain-users`. [Input schema](imageroot/actions/configure-module/validate-input.json)
2. The action saves the shared settings, updates the domain binding, removes deleted agents, and writes the desired agent metadata. It refreshes SMTP settings and generates the runtime files described below.
3. For each submitted agent, a preparation container creates its numbered home in the shared volume if needed. A new home starts with the `NethServer/agents` tap in `skills/.hub/taps.json`. Existing and restored homes retain their tap choices. A seed container mounts that subdirectory at `/opt/data` and creates missing `SOUL.md` and `.env` files from the module templates. Reconfiguring preserves edits to existing regular files, including when an agent's name or role changes. [Seed step](imageroot/actions/configure-module/75seed-agent-home)
4. The action reloads systemd, reconciles the shared Traefik route, and applies the desired service states. For a started agent it enables both Hermes and the socket relay. It restarts the pair if either is inactive or the agent's startup inputs changed. A stopped agent's units are disabled and its pod is removed. [Configure action](imageroot/actions/configure-module/)

The module records hashes of the startup inputs in `runtime-fingerprints.json`. Agent inputs include metadata, generated public and secret env files, image references, and timezone. The shared auth service has its own inputs, including the registry and listener port. An edit inside an agent's Hermes home does not change these hashes. Restart that agent explicitly when a Hermes setting requires a restart. [Fingerprint definitions](imageroot/pypkg/hermes_agent_state.py)

`get-configuration` returns desired statuses, shared settings, supported roles, the agent limit, and any invalid metadata directories. If `invalid_agents` is nonempty, configuration fails with `agent_state_invalid` before an incomplete list can delete data. `get-agent-runtime` separately reports whether each primary Hermes unit is active. [Configuration output](imageroot/actions/get-configuration/validate-output.json) · [Runtime action](imageroot/actions/get-agent-runtime/10read)

## State and credentials

Paths below are relative to the module state directory except for the Podman volume.

| Location | Purpose |
| --- | --- |
| `environment` | Non-secret module and core settings, including timezone, virtual host, user domain, images, and allocated port. |
| `agents/<id>/metadata.json` | Desired agent configuration. |
| `agents/<id>/agent.env` | Generated public settings for one agent, including identity, timezone, and applicable SMTP or domain settings. |
| `secrets/shared.env` | Shared SMTP password when configured and the auth proxy's session-signing secret. |
| `secrets/<id>.env` | Private runtime settings for one Hermes container, including its API key, native browser sign-in credential and applicable SMTP password. |
| `authproxy.env`, `authproxy_secrets.env`, `authproxy/agents.json` | Generated auth settings, private credentials, and the mapping from assigned users to agent sockets. LDAP connection details and bind credentials go only to the shared auth runtime. |
| `hermes-agents-home` | Shared named volume. Each live Hermes container sees only its own subdirectory at `/opt/data`. Maintenance containers can mount the full volume at `/opt/agents`. |

A smarthost change refreshes shared SMTP settings and restarts active Hermes units. If the bound domain's connection details change, saving the module configuration regenerates auth settings and reconciles the auth service. [Runtime file generator](imageroot/bin/sync-agent-runtime) · [Smarthost event](imageroot/events/smarthost-changed/10reload_services)

## Dashboard routing

A configured virtual host plus at least one configured agent enables the route `<module_id>-hermes-auth` and `hermes-auth.service`. Traefik terminates TLS and forwards to `127.0.0.1:${TCP_PORT}`. The shared auth container listens on port 9119, authenticates the user against LDAP and selects the assigned running agent. The root serves the webapp, `/dashboard/` serves the Hermes dashboard, and `/hermes-<id>/` serves the agent-specific login or session-status page. [Route reconciliation](imageroot/actions/configure-module/90reconcile-desired-routes)

Within `hermes-pod-<id>`, the relay connects the standalone dashboard on loopback port 9120 to `dashboard-sockets/agent-<id>.sock` and the default profile's webapp on a pod-local Unix socket to `dashboard-sockets/agent-<id>-webapp.sock`. Hermes loads the module's private browser sign-in credential from a read-only managed environment file after loading the agent home's `.env`. The proxy uses that credential to sign in to each interface and keeps the native cookies in the server-side LDAP session. It forwards dashboard requests with `X-Forwarded-Prefix: /dashboard`. A proxy restart requires a fresh login. [Systemd units](imageroot/systemd/user/) · [Auth proxy](containers/auth/authproxy.py)

For dashboard access failures, check the auth proxy's `auth_failed` and `proxy_failed` log entries. HTTP 429 indicates login throttling after repeated failures. For HTTP 503, check the proxy configuration and LDAP availability. HTTP 502 during forwarding indicates a dashboard connection failure. The proxy's `/health` endpoint reports registry counts. Its `running_agents` count reflects configured start states. Use `get-agent-runtime` for live service status.

## Network exposure of agent pods

The pod allows host loopback access so agents can reach a smarthost on the same node. This also makes other node-loopback listeners reachable from model-directed tools. Account for that reachability when placing an agent on a node with sensitive local services. Agent containers run rootless, receive per-agent credentials, and publish dashboards only through the authenticated route. [Pod unit](imageroot/systemd/user/hermes-pod@.service)

## Backup and restore

The module's [backup inclusion file](imageroot/etc/state-include.conf) selects `state/agents`, `state/secrets`, and `volumes/hermes-agents-home`. The full agent state directory is included, so snapshots can contain generated `agent.env` files alongside metadata. Shared auth files, sockets, and restart fingerprints are outside these entries.

Restore copies `TIMEZONE`, `BASE_VIRTUALHOST`, `USER_DOMAIN`, and `LETS_ENCRYPT` from the saved environment. If a user domain was saved, the destination must have that domain and any assigned usernames. Restore reads the recovered agent metadata and runs `configure-module` to rebind the domain, regenerate runtime files, and reconcile the route and services. Existing home files and per-agent keys are reused. [Restore action](imageroot/actions/restore-module/)

## Updates and removal

Update hooks migrate older volume and env-file layouts before repairing home ownership using the configured Hermes image's UID and GID. The final hook restarts enabled Hermes, socket, and auth units. [Update hooks](imageroot/update-module.d/)

On uninstall, `destroy-module` removes the shared route, stops the services, removes the pods, and calls the removal helper for each known agent. The helper deletes that agent's subdirectory in the shared volume. [Destroy action](imageroot/actions/destroy-module/)

The [Robot lifecycle suite](tests/kickstart.robot) exercises installation, published and unpublished agents, login, stopping, deletion, and uninstall. The [runtime tests](tests/test_runtime_validation.py) and [auth proxy HTTP tests](tests/test_authproxy_http.py) cover individual behaviors.
