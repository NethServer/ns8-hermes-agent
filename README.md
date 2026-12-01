<p align="center">
  <img alt="ns8-hermes-agent logo" src="logo.png" />
</p>

# ns8-hermes-agent

`ns8-hermes-agent` is an NS8 module that manages one or more [Hermes Agent](https://hermes-agent.nousresearch.com/) runtimes.

<img width="1397" height="761" alt="image" src="https://github.com/user-attachments/assets/631c598a-9553-4a21-8ff5-f002568f0bbe" />

## Quickstart

Enable NethForge repository and install the module from Software Center 

From the UI, configure:

* a virtualhost for the agent dashboard like `hermes.example.com`
* select a user domain from the dropdown, which binds the module to that domain and populates the `allowed_user` selectors for each agent
* one or more agents with unique `allowed_user` values from the selected user domain

Configuration will create the agents and publish the dashboard at `https://hermes.example.com/` with per-agent authentication and routing.

From dashboard, you can setup a Telegram and everything else, but Dashboard is still early and setting it up from command line is a lot easier.

**Notes**:

* the module does not support multiple agents with the same `allowed_user` value.
* the current shared-volume runtime relies on Podman volume `subpath` mounts for both first-time seeding and the live `hermes@<id>` service. Older Podman releases without `subpath` support are not supported. In practice, Debian 12's stock Podman 4.3.x is too old and agent creation will fail with `subpath: invalid mount option`.
* the Dashboard Web UI is bundled into the Hermes wrapper image at build time. After the agent service starts, availability depends on the Hermes runtime booting, not on a fresh dashboard rebuild.
* after changing the configuration from dashboard, the agent service needs to be restarted to apply the new configuration. At the moment it can be done with the /restart command, but the first time you configure a messaging platform you need to restart the service from terminal with `systemctl --user restart hermes@<id>.service` or saving changes from NS8 ui
* Saving changes from the NS8 UI restarts only the agents whose generated runtime inputs changed (metadata, `agent.env`, `secrets/<id>.env`, images, timezone) or that are not running, plus the shared auth service when its own inputs changed. Unchanged running agents keep their sessions.
* If the selected NS8 user domain's connection details change outside this module, save the module configuration again from the NS8 UI to regenerate auth runtime files and restart the shared auth service.
* Agent pods can reach services published on the node loopback (`10.0.2.2` inside the pod). Agents run model-directed tools, so treat them as untrusted workloads; see "Network exposure of agent pods" in `NS8-MODULE.md` before publishing sensitive loopback services on the same node.


## Command line

Not mandatory for normal operation, but first configuration is a lot easier from the command line.

Configure LLM provider and messaging platform for agent #1:
```bash
runagent -m hermes-agent1 podman exec -it hermes-1 hermes setup
```

**Tip**: *If you have OpenAI ChatGPT Plus subscription, you can select OpenAI Codex, than authenticate with OAuth, and the agent will be able to use GPT-5.4 with a shared token that doesn't require per-agent OpenAI API keys.*


Accessing the agent #1 console:
```bash
runagent -m hermes-agent1 podman exec -it hermes-1 hermes
```

See [Hermes Agent documentation](https://hermes-agent.nousresearch.com/docs) for more details on the available commands and configuration options.

### Other useful commands:

Restart agent #1 from command line
```bash
runagent -m hermes-agent1 systemctl --user restart hermes@1
```

Accessing the agent #3 console:
```bash
runagent -m hermes-agent1 podman exec -it hermes-3 hermes
```

Configure Telegram or other messaging platform for agent #2:
```bash
runagent -m hermes-agent1 podman exec -it hermes-2 hermes gateway setup
```

## Repository guidelines

The current implementation is intentionally small:

- One dedicated Podman pod per configured agent.
- One configured agent maps directly to one metadata file, one generated Hermes env file, one generated Hermes secrets env file under `secrets/`, one per-agent subdir inside the shared `hermes-agents-home` volume, one primary `hermes@<id>.service`, one per-agent pod owner unit, one rootless Podman pod, and one rootless Hermes container that runs the dashboard and gateway together.
- A fresh install is idle until at least one agent is configured with `status: start`.
- `SOUL.md` and the default Hermes home `.env` are seeded exactly once per agent during `configure-module` by a one-shot Hermes container that mounts the shared home volume, the checked-in templates, and the generated public agent env file.
- The module supports at most 30 agents and reserves one TCP port for the shared auth listener.
- The module is now an NS8 account consumer and can bind one shared `user_domain` plus one per-agent `allowed_user` for published dashboard authentication.

The module follows the NS8 rootless model: actions converge desired state, user systemd units own long-running containers, and Traefik owns public HTTP(S) routing. It intentionally uses `secrets/shared.env` plus per-agent `secrets/<id>.env` files instead of one generic secret env file, because each Hermes runtime needs isolated private values.

## Current behavior

- `create-module` first checks that the installed Podman release supports volume `subpath` mounts, then seeds minimal module state in `environment`, `secrets/shared.env`, and `agents/`, records `TIMEZONE`, and discovers smarthost settings.
- `configure-module` validates the submitted agent list plus the shared dashboard virtualhost, optional shared `user_domain`, and optional `lets_encrypt` switch, binds the selected NS8 user domain when set, stores one metadata file per agent, generates per-agent runtime files plus shared auth runtime files, seeds first-time agent home content, reconciles the shared Traefik route, and enables or disables the corresponding `hermes@<id>.service` instances plus the shared `hermes-auth.service` when publishing is active.
- `get-configuration` returns the shared `base_virtualhost`, the shared `user_domain`, the shared `lets_encrypt` setting, and the configured agents with their persisted desired `status` plus `allowed_user`.
- `get-agent-runtime` returns live per-agent `runtime_status` derived from the current systemd service state.
- `destroy-module` stops agent services, removes agent pods and containers, stops the shared auth service, deletes the managed Traefik route, and deletes generated per-agent files plus per-agent Hermes home volumes.
- `discover-smarthost` merges shared SMTP settings into `environment` and `secrets/shared.env`.

## Backup and restore

The module declares its backup scope in `imageroot/etc/state-include.conf`:

```
state/agents
state/secrets
volumes/hermes-agents-home
```

NS8 core uses this file to include the agent metadata, the secrets directory, and the shared home volume in restic snapshots. Derived auth proxy files are intentionally excluded because they can be regenerated from the restored shared environment, agent metadata, and secrets.

The module does not own Redis service-discovery keys, so it does not need Redis dump/restore helper actions. It also does not publish direct public TCP/UDP firewall services; dashboard access remains behind Traefik and the loopback shared auth listener.

After a restore, `restore-module/06copyenv` restores only Hermes-managed shared keys from `request['environment']` (`TIMEZONE`, `BASE_VIRTUALHOST`, `USER_DOMAIN`, `LETS_ENCRYPT`). Then `restore-module/20configure` reads the restored `agents/` tree and reruns `configure-module` so the module rebinds the user domain, regenerates derived runtime files (`agents/<id>/agent.env`, `authproxy.*`), reconciles routes, and recreates the expected services without a manual reconfigure.

## Generated state

Module-wide files:

- `environment`
- `secrets/shared.env`
- `authproxy.env`
- `authproxy_secrets.env`
- `authproxy/agents.json`: agent registry for the auth proxy; the whole `authproxy/` directory is bind-mounted read-only into `hermes-auth`, so the atomic rewrite performed by `sync-agent-runtime` is picked up by the running proxy on its next request
- `dashboard-sockets/`
- `runtime-fingerprints.json`: hashes of the inputs each running unit was last started with; derived, not backed up, used by `configure-module` to skip restarts of unchanged agents

`environment` contains non-secret module state. Secret values belong in `secrets/shared.env`, per-agent `secrets/<id>.env`, or generated auth proxy secret files, and should not appear in task output or logs.

Per-agent files:

- `agents/<id>/metadata.json`
- `agents/<id>/agent.env`
- `secrets/<id>.env`, including a generated per-agent `API_SERVER_KEY` plus other private runtime values as needed

Shared Podman volume:

- `hermes-agents-home`, with one subdir per agent at `/opt/agents/<id>/`
- bootstrap-managed content inside each agent subdir includes the seeded `SOUL.md`, `.env`, and `config.yaml`, plus the runtime directory skeleton used by Hermes
- ownership is repaired with the Hermes image's own `hermes` UID/GID during updates, so image UID changes do not leave the volume unwritable before the enabled Hermes, socket, and shared auth services are restarted to pick up refreshed images

Operator-visible runtime names are `hermes-pod-<id>` for the pod, `hermes-<id>` for the per-agent Hermes container, `hermes-socket-<id>` for the per-agent socket relay container, `hermes-auth` for the shared auth proxy container, `hermes@.service` for the per-agent primary systemd unit, `hermes-socket@.service` for the per-agent socket sidecar unit, and `hermes-auth.service` for the shared auth unit. The active Traefik route instance is `<module_id>-hermes-auth`, and the shared Hermes home volume name is `hermes-agents-home`.

## Repository layout

- `imageroot/`: NS8 actions, helper scripts, templates, event handler, state helper module, and the user systemd units.
- `containers/`: the Hermes wrapper image sources, the dashboard auth proxy image, and the dashboard socket relay image.
- `ui/`: embedded Vue 2 admin UI.
- `tests/`: Robot Framework integration checks and focused Python unit tests.

See `STRUCTURE.md` for a file map.

## Build

Build the module image, auth proxy image, Hermes wrapper image, and socket relay image with:

```bash
bash build-images.sh
```

The Hermes wrapper image is built from `docker.io/nousresearch/hermes-agent:v0.23.5@sha256:bc79a80fc9cb97521f4380c5d5b2ad88e2469e50fc1d5027339bbb42cc206854`. It keeps the upstream dispatcher, s6 services, and PATH, including the `hermes` privilege-dropping shim. The dashboard is prebuilt upstream; the wrapper only installs the NethServer favicon into that bundle.

The wrapper installs `pytesseract==0.3.13` and `pdf2image==1.17.1` into Hermes's Python environment, with Tesseract and Poppler for OCR and PDF conversion. It adds both Python packages to Hermes's dependency lockfile so they remain available when Hermes rebuilds the environment to enable an extra. It keeps Hermes v0.23.5's declared versions of `ddgs`, `edge-tts`, and `lark-oapi`. It also includes Qwen Code 0.29.0 and uses Hermes's bundled `browser_exec` with managed Chromium.

The script uses:

- `REPOBASE`, default `ghcr.io/nethserver`
- `IMAGETAG`, default `latest`

GitHub Actions now follows the same NS8 release-versioning pattern used by `nethesis/ns8-nethvoice`:

- eligible pushes on `main` create a new testing release through `gh ns8-release-module create --testing` (workflow-only, test-only, and selected docs-only changes are ignored)
- every published GitHub release then builds and publishes the module images tagged with that release version; `workflow_dispatch` can also run the publish workflow manually
- the reusable `.github/workflows/build-images.yml` workflow keeps the same ref-name normalization and `latest` alias behavior as `ns8-nethvoice`
- testing-release creation requires the `NS8_MODULE_RELEASES_TOKEN` repository secret

## Install

Instantiate the module with:

```bash
add-module ghcr.io/nethserver/hermes-agent:latest 1
```

Example output:

```json
{"module_id": "hermes-agent1", "image_name": "hermes-agent", "image_url": "ghcr.io/nethserver/hermes-agent:latest"}
```

No agent is created during install.

## Configure

The `configure-module` payload accepts a shared `base_virtualhost`, an optional shared `user_domain`, an optional shared `lets_encrypt` boolean, and an `agents` array.

`base_virtualhost` is optional. When set, Traefik publishes one shared auth entrypoint on `https://<base_virtualhost>/`, and the shared auth service routes each authenticated session to its assigned running agent dashboard.
Submit an empty value to remove all managed dashboard routes.

`user_domain` is optional while dashboard publishing is disabled. When `base_virtualhost` is set and at least one agent exists, `user_domain` becomes required and must match an NS8 user domain visible through `agent.ldapproxy`.

`lets_encrypt` is optional. When `true`, Traefik requests a Let's Encrypt certificate for the shared dashboard host. The flag applies to the shared host, not to individual agents.
Changing the shared host, clearing it, or turning `lets_encrypt` off makes the module update or remove the managed routes and request any needed certificate cleanup on the Traefik side.

Each agent contains:

- `id`: integer starting from `1` and capped at `30`
- `name`: letters and spaces only
- `role`: one of `default`, `developer`, `marketing`, `sales`, `customer_support`, `social_media_manager`, `business_consultant`, or `researcher`
- `status`: `start` or `stop`
- `allowed_user`: bare username from the selected NS8 `user_domain`; required when `base_virtualhost` is set and at least one agent is published, and must be unique across the published agent set

Example:

```bash
api-cli run module/hermes-agent1/configure-module --data '{"base_virtualhost":"agents.example.org","user_domain":"example.org","lets_encrypt":true,"agents":[{"id":1,"name":"Foo Bar","role":"developer","status":"start","allowed_user":"alice"}]}'
```

That configuration will:

- store `agents/1/metadata.json`
- generate `agents/1/agent.env` and `secrets/1.env`
- bind the module to the selected NS8 user domain and validate `allowed_user` against that domain
- run a one-shot `podman run --entrypoint /bin/sh` seed step that mounts `hermes-agents-home:/opt/agents`, mounts the checked-in templates at `/templates`, and creates `/opt/agents/1/SOUL.md` plus `/opt/agents/1/.env` only when they do not already exist
- create or update the shared Traefik route for `https://agents.example.org/`
- enable and start `hermes@1.service`
- enable and start `hermes-socket@1.service`
- create one rootless Podman pod, `hermes-pod-1`, containing the Hermes container `hermes-1`, which binds the dashboard to `127.0.0.1:9120` and runs the gateway together, plus the relay container `hermes-socket-1`, which exposes `/sockets/agent-1.sock`
- enable and start the shared auth proxy service `hermes-auth.service` when publishing is active

Read the current configuration with:

```bash
api-cli run module/hermes-agent1/get-configuration --data '{}'
```

Example output:

```json
{"base_virtualhost": "agents.example.org", "user_domain": "example.org", "lets_encrypt": true, "agents": [{"id": 1, "name": "Foo Bar", "role": "developer", "status": "start", "allowed_user": "alice"}], "roles": ["default", "developer", "marketing", "sales", "customer_support", "social_media_manager", "business_consultant", "researcher"], "max_agents": 30, "invalid_agents": []}
```

`status` is the persisted desired state. `roles` and `max_agents` expose the validation constants so the UI never hardcodes them. `invalid_agents` lists `agents/<id>` directories whose `metadata.json` is corrupt or whose id does not match the directory; such agents are excluded from `agents`, the UI shows an error, and `configure-module` fails validation with `agent_state_invalid` until the directory is repaired or removed on the node, because saving without them would delete their state.

Read live runtime state with:

```bash
api-cli run module/hermes-agent1/get-agent-runtime --data '{}'
```

Example output:

```json
{"agents": [{"id": 1, "runtime_status": "start"}]}
```

`runtime_status` is derived from the actual systemd service state.

## Accessing the dashboard

If `base_virtualhost` is configured, `https://<base_virtualhost>/` is the primary shared entrypoint.
The shared auth service authenticates against the shared `user_domain`, maps the authenticated username to exactly one assigned running agent, and proxies the rest of that session's requests to the selected dashboard.
`https://<base_virtualhost>/hermes-N/` remains an auth-owned login or session-status page for agent `N`; it is no longer a Traefik path route to the dashboard itself.
The auth proxy logs `auth_attempt`, `auth_success`, `auth_failed`, and `proxy_failed` events to standard output for troubleshooting published dashboard access. The `remote=` field is the real client address taken from Traefik's `X-Forwarded-For` header.
Form logins are throttled: after 5 failures within 60 seconds for the same client address or the same username, further attempts get HTTP 429 with a `Retry-After` header and an `auth_failed detail=rate_limited` log line, without contacting LDAP. Tune the limits with `AUTH_PROXY_LOGIN_MAX_FAILURES` and `AUTH_PROXY_LOGIN_WINDOW_SECONDS` in `authproxy.env` if needed. When `DEBUG=1` or `AUTH_PROXY_DEBUG=1`, it also logs `request_received` for inbound requests and `proxy_forward` with the resolved upstream URL before forwarding. If the assigned dashboard upstream is temporarily unavailable, the proxy returns HTTP 502 instead of terminating the app. If LDAP itself cannot be reached during a login, the proxy answers HTTP 503 with `auth_failed detail=ldap_unavailable` and does not count the attempt against the login throttle. Post-login redirects only ever target a same-origin path. Responses are streamed through, so server-sent events and downloads work without buffering. `GET /health` always answers 200 and reports `configured`, `agents` and `running_agents` for troubleshooting.

## Runtime unit

The shipped user units are `imageroot/systemd/user/hermes@.service`, `imageroot/systemd/user/hermes-socket@.service`, `imageroot/systemd/user/hermes-auth.service`, and `imageroot/systemd/user/hermes-pod@.service`.

Each started agent runs:

- one primary `systemctl --user` service instance: `hermes@<id>.service`
- one per-agent socket relay service instance: `hermes-socket@<id>.service`
- one Podman pod: `hermes-pod-<id>`
- one Hermes container: `hermes-<id>`
- one socket relay container: `hermes-socket-<id>`
- one Podman-managed subdir at `/opt/agents/<id>/` inside the shared `hermes-agents-home` volume
- one per-agent dashboard socket at `%S/state/dashboard-sockets/agent-<id>.sock`, mounted into `hermes-auth` as `/sockets/agent-<id>.sock`

Shared publishing also runs:

- one shared Traefik route instance: `<module_id>-hermes-auth`
- one shared auth listener on `127.0.0.1:${TCP_PORT}` forwarded to auth proxy port `9119`
- one shared auth proxy service instance: `hermes-auth.service`
- one shared Hermes dashboard auth container: `hermes-auth`

Restart supervision is owned by the systemd user units; `hermes@<id>.service` uses `Restart=always` so in-agent `/restart` messages can cycle the gateway, while sidecar/auth services use failure-oriented restart policies. All three long-running units set `RestartSec` and `StartLimitIntervalSec=0` because their `ExecStartPre` hooks depend on the local Redis replica and ldapproxy, which may not be ready yet at node boot; without that, five quick failures would leave a unit permanently failed until an operator intervened. Podman pod and container launches do not set container-level restart policies.
The shipped services mount the shared `hermes-agents-home` volume twice: the whole volume at `/opt/agents` for maintenance flows and the per-agent subdir at `/opt/data` for the live Hermes home. Inside the running Hermes container, `HERMES_HOME` defaults to `/opt/data`.
Managed `SOUL.md` and home `.env` seeding runs before service start in `configure-module/75seed-agent-home`; later agent edits preserve existing files inside the volume.
The Hermes container reads `agents/<id>/agent.env` and `secrets/<id>.env`, including the generated per-agent `API_SERVER_KEY`, mounts the shared home volume, and runs `hermes gateway run` inside the pod. The per-agent socket sidecar relays that listener onto `%S/state/dashboard-sockets/agent-<id>.sock`. The shared auth proxy container reads `authproxy.env`, `authproxy_secrets.env`, and `authproxy/agents.json`, mounts `%S/state/dashboard-sockets:/sockets:z`, authenticates the shared route against LDAP, preserves the dashboard upstream `Authorization` header, injects a trusted `X-Hermes-Authenticated-User` header derived from the authenticated session username while ignoring any client-supplied value for that header, logs auth events to stdout, and proxies requests to the assigned per-agent `upstream_socket`.
If `base_virtualhost` is set, Traefik forwards `https://<base_virtualhost>/` directly to the shared auth proxy listener. No per-agent path route, `strip_prefix`, or `X-Forwarded-Prefix` header is required.

## UI development

The embedded UI lives in `ui/`.

For local UI work:

```bash
cd ui
yarn install
yarn serve
```

For a production bundle:

```bash
cd ui
yarn install
yarn build
```

The NS8 UI library and Carbon integration require Vue 2.7. The UI uses `@carbon/vue` 2.45.1, Carbon Components 10.59.2, and Carbon Icons 10.141.0, which fixes Vue 2.7 icon rendering. Vue CLI 5's ESLint plugin requires ESLint 7 or 8, so the UI uses ESLint 8.57.1 and Babel ESLint parser 7. The project uses the eslintrc configuration supported by `@vue/eslint-config-prettier` 9. Build with Node 26 LTS, Corepack 0.36.0, and Yarn 4.19.0. Run the UI unit tests with `yarn test:unit`.

## Testing

Unit tests need only the Python standard library and run in about a second:

```bash
python3 -m unittest discover -s tests -v
```

`tests/test_authproxy_http.py` additionally drives the real FastAPI application through `fastapi.testclient` against a local HTTP upstream (login cookie flags, redirect sanitising, session tampering and expiry, identity header injection, 502/503 paths, websocket rejection). It is skipped unless the pinned dependencies are installed:

```bash
python3 -m pip install -r tests/requirements-auth.txt
```

Python style is enforced with `ruff check .` and `ruff format --check .` (configuration in `ruff.toml`; the extensionless action and helper scripts are included explicitly). The UI has Jest tests for its pure page logic (`cd ui && yarn test:unit`). The `Test` GitHub Actions workflow runs both suites on every push to `main` and every pull request, together with the UI lint and production build. Keep that workflow green before merging.

The Robot Framework integration suite in `tests/` runs in a QEMU virtual machine on the GitHub runner (`.github/workflows/test-module.yml`). It runs automatically after every published release, and can be started by hand from the Actions tab on any branch that has published images.

The Robot suite provisions a throwaway OpenLDAP user domain on the same node and covers the current contract:

- install produces no active agent runtime and no legacy state files
- zero agents keeps the module idle
- one started, unpublished agent produces one pod, two containers, three units, one subdir inside the shared `hermes-agents-home` volume, `agents/1/*` plus `secrets/1.env`, and no LDAP keys in agent files
- publishing without `allowed_user` fails validation with `agent_allowed_user_required` and leaves the running agent untouched
- publishing with a user domain creates the `<module_id>-hermes-auth` Traefik route and the auth proxy answers the login form, rejects a wrong password, issues a session on a correct one, and serves `/api/auth/me`
- stopping an agent disables the runtime, keeps its generated files and volume subdir, and makes login for its user fail
- removing the last agent cleans its files and volume subdir and removes the shared route and auth service
- removing the module cleans the instance state

For behavior changes, keep the lifecycle tests aligned with install, configure, route reachability, reconfigure, service reconciliation, uninstall, validation failures, and secret non-disclosure where relevant.

## Uninstall

Remove the instance with:

```bash
remove-module --no-preserve hermes-agent1
```
