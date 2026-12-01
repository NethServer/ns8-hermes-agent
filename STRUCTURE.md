# Structure

This document maps the current layout.

## Root files

- `AGENTS.md`: repo-wide instructions.
- `README.md`: operator-facing overview and usage notes.
- `STRUCTURE.md`: this file.
- `NS8-MODULE.md`: implementation-oriented NS8 lifecycle notes.
- `NS8_RESOURCE_MAP.md`: NS8 reference index.
- `HERMES_RESOURCE_MAP.md`: Hermes reference index.
- `build-images.sh`: builds the module image plus the auth proxy, Hermes wrapper, and socket relay component images.
- `renovate.json`: Renovate configuration.
- `ruff.toml`: Python lint/format baseline covering `imageroot/`, `containers/auth/` and `tests/`.
- `.github/`: custom Copilot agents, repository skills, and GitHub Actions workflows.

`.devcontainer/devcontainer.json` builds the UI development container from `ui/Containerfile` for VS Code; it is optional tooling and not part of the module image.

## `imageroot/`

`imageroot/` is copied into the installed NS8 module image.

- `AGENTS.md`: local runtime instructions.

### `imageroot/etc/`

- `state-include.conf`: declares the backup scope consumed by NS8 core: `state/agents`, `state/secrets`, and `volumes/hermes-agents-home`. Derived auth proxy files are regenerated after restore and are intentionally excluded.

There is no `state-exclude.conf` because the current backup scope is explicit and narrow.

### Runtime state layout

- `state/environment`: shared non-secret module environment, including core-managed image references and the reserved `TCP_PORT`.
- `state/secrets/shared.env`: module-wide secrets such as shared SMTP and auth proxy private values.
- `state/secrets/<id>.env`: generated per-agent Hermes secrets, including `API_SERVER_KEY` and the shared `SMTP_PASSWORD`. LDAP bind values are never written here.
- `state/agents/<id>/metadata.json`: canonical per-agent desired configuration.
- `state/agents/<id>/agent.env`: generated per-agent public runtime environment.
- `state/authproxy.env`, `state/authproxy_secrets.env`, `state/authproxy/agents.json`, and `state/dashboard-sockets/`: generated shared auth runtime files that are intentionally regenerated rather than backed up.
- `state/runtime-fingerprints.json`: hashes of the generated inputs each agent unit and the auth service were last started with; derived, not backed up, so a restore restarts everything.
- `volumes/hermes-agents-home`: shared Podman volume with one Hermes home subdir per agent.

### `imageroot/actions/`

Action directories contain numbered executable steps plus JSON schemas for public input and output where needed. Steps read stdin JSON through the NS8 action contract, write machine-readable output on stdout for read actions, write diagnostics to stderr, and keep semantic validation near the beginning of the action flow.

- `create-module/05check-podman-version`: fails early when the installed Podman release is too old for the runtime's required volume `subpath` mounts.
- `create-module/10initialize-state`: initializes `TIMEZONE` and creates the base state directory and shared secrets file.
- `create-module/20discover-smarthost`: refreshes shared SMTP settings after initialization.
- `configure-module/10validate-input`: validates the submitted `base_virtualhost`, optional shared `user_domain`, optional shared `lets_encrypt`, and agent list including per-agent `allowed_user`.
- `configure-module/20persist-shared-env`: persists the shared virtualhost, optional shared `user_domain`, plus `lets_encrypt`, tracks previous route values for cleanup, and backfills `TIMEZONE`.
- `configure-module/25configure-user-domain`: binds or unbinds the module from the selected NS8 user domain after shared settings are persisted.
- `configure-module/40remove-deleted-agents`: stops removed services, removes removed pods and containers including `hermes-socket-<id>`, and delegates generated-state cleanup.
- `configure-module/50write-agent-metadata`: stores one metadata file per desired agent, including persisted `allowed_user`.
- `configure-module/60refresh-shared-settings`: refreshes shared SMTP settings via `discover-smarthost`.
- `configure-module/70sync-agent-runtime`: regenerates `agents/<id>/agent.env` and `secrets/<id>.env`, generates or preserves a unique per-agent `API_SERVER_KEY`, includes `USER_DOMAIN` and per-agent `AGENT_ALLOWED_USER` when a shared `user_domain` is configured, writes the LDAP runtime env and bind secrets only into the auth proxy files, and writes `authproxy/agents.json` `upstream_socket` entries.
- `configure-module/75seed-agent-home`: runs a one-shot Hermes container to seed strict first-write-only `SOUL.md` and `.env` content into the agent's subdir inside the shared `hermes-agents-home` volume from checked-in templates.
- `configure-module/80reload-systemd`: reloads the user systemd manager.
- `configure-module/90reconcile-desired-routes`: creates, updates, or deletes the shared Traefik auth route for the desired configuration.
- `configure-module/95reconcile-agent-services`: enables, starts, stops, or disables `hermes@<id>.service` and `hermes-socket@<id>.service` to match desired state, restarting only agents whose fingerprinted inputs changed or that are not active, and applies the same rule to `hermes-auth.service`.
- `configure-module/validate-input.json`: input schema for the shared `base_virtualhost`, optional `user_domain`, shared `lets_encrypt`, and the Hermes `agents` payload including `allowed_user`.
- `get-configuration/20read`: returns the shared dashboard virtualhost, shared `user_domain`, shared `lets_encrypt` setting, and configured agents with desired persisted status plus `allowed_user`.
- `get-configuration/validate-output.json`: output schema for the shared dashboard virtualhost, shared `user_domain`, shared `lets_encrypt` flag, and the Hermes `agents` response.
- `get-agent-runtime/10read`: returns live per-agent runtime status derived from systemd.
- `get-agent-runtime/validate-output.json`: output schema for the live runtime status response.
- `list-user-domains/10read`: returns the NS8 user domains available through `agent.ldapproxy` for the UI selector.
- `list-user-domains/validate-output.json`: output schema for the shared user-domain selector response.
- `list-domain-users/10read`: returns the sorted users available in the selected NS8 user domain.
- `list-domain-users/validate-input.json`: input schema for the domain-user lookup action.
- `list-domain-users/validate-output.json`: output schema for the domain-user lookup action.
- `destroy-module/10remove-routes`: removes the managed shared Traefik route, including shared certificate cleanup when `lets_encrypt` is enabled.
- `destroy-module/20stop-services`: stops known services and removes known pods and containers, including `hermes-socket-<id>`.
- `destroy-module/30remove-agent-state`: delegates generated file, directory, and volume cleanup for each known agent.
- `destroy-module/40remove-agents-root`: removes the top-level `agents/` directory.
- `restore-module/06copyenv`: restores only Hermes-managed shared keys from `request['environment']` (`TIMEZONE`, `BASE_VIRTUALHOST`, `USER_DOMAIN`, `LETS_ENCRYPT`) and leaves core-managed values alone.
- `restore-module/20configure`: reads the restored `agents/` tree and reruns `configure-module` so restore replays user-domain binding, derived runtime generation, route reconciliation, and service reconciliation from canonical restored state.

Typical NS8 actions that are intentionally absent: `get-status`, which remains inherited from core, and Redis dump/restore helper actions, because this module does not own Redis service-discovery keys.

### `imageroot/bin/`

- `discover-smarthost`: reads cluster smarthost settings and writes public values into `environment` and `SMTP_PASSWORD` into `secrets/shared.env`.
- `ensure-agent-home-ownership`: runs a one-shot root helper container from the configured Hermes image and recursively assigns the per-agent subdir inside `hermes-agents-home` to that image's dynamic `hermes` UID/GID when needed.
- `remove-agent-state`: removes generated per-agent secrets files (`secrets/<id>.env`), dashboard socket files, agent state directories (which include `agents/<id>/agent.env`), and the per-agent subdir inside the shared `hermes-agents-home` volume.
- `sync-agent-runtime`: writes `agents/<id>/agent.env` and `secrets/<id>.env` for each configured agent, generates or preserves a unique per-agent `API_SERVER_KEY`, writes the LDAP env and bind secrets into the auth proxy files only when `USER_DOMAIN` is set, and generates `authproxy/agents.json` `upstream_socket` records.

### `imageroot/update-module.d/`

- `15migrate-agents-volume`: NS8 update hook that copies each per-agent `hermes-agent-{id}-home` Podman volume into the shared `hermes-agents-home` volume under `/opt/agents/{id}/`, then removes the old per-agent volume. Idempotent; skips agents whose old volume no longer exists.
- `20migrate-secrets-dir`: NS8 update hook that moves the flat `secrets.env` file to `secrets/shared.env` and each `agent_{N}_secrets.env` file to `secrets/{N}.env`. Idempotent.
- `25migrate-agent-env`: NS8 update hook that moves each root-level `agent_<id>.env` file to `agents/<id>/agent.env`. Idempotent; skips agents whose old file no longer exists.
- `30ensure-agent-home-ownership`: NS8 update hook that repairs every known agent home subdir inside `hermes-agents-home` and clears failed state on any active agent service pair before the later restart step.
- `80restart`: NS8 update hook that restarts enabled `hermes@<id>.service`, `hermes-socket@<id>.service`, and `hermes-auth.service` units so running containers pick up refreshed images.

### `imageroot/events/`

- `smarthost-changed/10reload_services`: refreshes shared SMTP settings and restarts active agent services.

### `imageroot/pypkg/`

- `hermes_agent_state.py`: small shared helper for metadata validation, env/json file handling, dashboard socket naming, named-volume and secrets-directory layout (`SECRETS_DIR`, `AGENTS_HOME_VOLUME`, `SHARED_SECRETS_ENVFILE`), and the `list_known_agent_ids()` scanner.
- `hermes_user_domain.py`: shared helper for user-domain normalization, `Ldapproxy` lookup, LDAP user listing, and generation of the auth proxy LDAP runtime env and bind secrets.

### `imageroot/systemd/user/`

- `hermes@.service`: combined Hermes dashboard and gateway service per configured agent.
- `hermes-socket@.service`: per-agent socket relay sidecar that exposes the dashboard over a Unix socket.
- `hermes-auth.service`: shared authentication proxy service for the shared virtualhost.
- `hermes-pod@.service`: per-agent pod owner unit that supplies the private pod network for Hermes and the socket relay sidecar.

The user units own long-running container lifecycle through `systemctl --user`, use `%S/state` as the working directory, set `PODMAN_SYSTEMD_UNIT=%n`, run rootless Podman, bind the public auth listener only on `127.0.0.1:${TCP_PORT}`, and clean containers or pods through `ExecStop` / `ExecStopPost` paths.

### `imageroot/templates/`

- `SOUL/`: checked-in role-specific templates used to seed managed `SOUL.md` content.
- `home.env.in`: checked-in template used to seed the managed default Hermes home `.env`.

## `containers/`

- `containers/auth/Containerfile`: shared dashboard auth proxy image.
- `containers/auth/authproxy.py`: FastAPI auth proxy that authenticates the shared virtualhost against LDAP, issues a host-wide session cookie, preserves the dashboard upstream `Authorization` header, replaces any inbound `X-Hermes-Authenticated-User` value with a trusted value derived from the authenticated session username, logs auth attempts and outcomes to stdout, and proxies authenticated sessions to the assigned dashboard upstream from `authproxy/agents.json`, including `upstream_socket` records.
- `containers/hermes/Containerfile`: Hermes wrapper image pinned to `docker.io/nousresearch/hermes-agent:v0.23.5@sha256:bc79a80fc9cb97521f4380c5d5b2ad88e2469e50fc1d5027339bbb42cc206854`. It preserves the upstream dispatcher, s6-overlay, and PATH, adds pinned runtime tools into Hermes's Python environment, and overlays the favicon on the prebuilt dashboard. Built with `containers/hermes` as its own context.
- `containers/hermes/favicon.ico`: NethServer favicon installed over the upstream dashboard icons at build time.
- `containers/hermes/ocr-dependencies.patch`: pins the wrapper's OCR and PDF packages in Hermes's managed Python dependencies.
- `containers/socket/Containerfile`: minimal Alpine-based socket relay image that runs `socat` for the per-agent dashboard sidecar.

## `ui/`

The embedded admin UI uses Vue 2.7 on Vue CLI 5 (webpack 5), ESLint 8 and Prettier 3; its NS8 UI library and Carbon Vue integration require the Vue 2 stack. Carbon Icons 10.141.0 includes the Vue 2.7 detection fix covered by a regression test. The UI toolchain targets Node 26 LTS, Corepack 0.36.0, and Yarn 4.19.0.

- `AGENTS.md`: local UI instructions.
- `public/metadata.json`: module metadata used by the UI shell.
- `public/i18n/`: translation files.
- `src/router/index.js`: routes for status, settings, and about.
- `src/store/index.js`: embedded module context store.
- `src/views/Settings.vue`: shared dashboard virtualhost, shared `user_domain`, shared `lets_encrypt`, per-agent `allowed_user`, the agent list, the delete modal, start/stop state management, and the task calls; delegates the create/edit form to `AgentFormModal` and all pure logic to `src/lib/agents.js`.
- `src/components/AgentFormModal.vue`: single create/edit agent modal driven by `v-model` and an `errors` object from the parent.
- `src/shims/crypto.js`: browser stand-in for the Node `crypto` module (only `randomBytes`, used by the uuid code bundled in `@nethserver/ns8-ui-lib`), aliased from `vue.config.js` because webpack 5 ships no Node polyfills.
- `vue.config.js`: Vue CLI 5 configuration: image assets always emitted as files (module logo), the `crypto` alias, and the export-presence warning suppression explained inline.
- `src/lib/agents.js`: framework-free helpers (agent normalization, validation mirroring `configure-module`, id allocation, `validation-failed` mapping, domain and user helpers) with the fallback validation constants.
- `tests/unit/agents.spec.js` and `jest.config.js`: Jest unit tests for `src/lib/agents.js`, run with `yarn test:unit`.

## `tests/`

- `__init__.robot`: Robot Framework initialization file.
- `kickstart.robot`: end-to-end module lifecycle checks.
- `pythonreq.txt`: Python dependencies for the test runner.
- `smoke-hermes-ocr.sh`: checks that the OCR and PDF packages remain importable after enabling a Hermes extra in a disposable image.
- `test_runtime_validation.py`: focused unit tests for state helpers, configure-time seeding, route wiring, named-volume lifecycle, and the combined per-agent Hermes runtime contract.

## Standard NS8 Data Flow

`UI/API -> action stdin JSON -> validation -> environment/secret files/generated config -> systemd user unit -> rootless Podman container -> Traefik route`

This module adds a shared auth proxy and per-agent Unix socket relay between Traefik and each Hermes dashboard. It does not publish provider `srv` Redis keys and does not expose direct public TCP/UDP firewall services.

## `.github/`

- `agents/researcher.agent.md`: research-only custom agent for resource-map lookup, upstream documentation checks, kickstart guideline comparison, and prior-art searches before implementation or documentation edits.
- `agents/docs-maintainer.agent.md`: Markdown maintenance custom agent for keeping human-facing docs and agent-facing guidance aligned with code and NS8 conventions.
- `skills/commit/SKILL.md`: Conventional Commit workflow for staging and committing intended changes.
- `skills/update-hermes-image/SKILL.md`: focused workflow for changing the upstream Hermes wrapper image and synchronized tests/docs.
- `workflows/build-apidoc.yml`: builds API documentation artifacts.
- `workflows/build-images.yml`: reusable image build/publish workflow that tags images from the triggering ref or release tag and keeps the `latest` alias for `main`/`master`.
- `workflows/clean-apidoc.yml`: cleans generated API documentation artifacts.
- `workflows/clean-registry.yml`: deletes `ghcr.io` `hermes-agent` package images for deleted refs or manual cleanup runs.
- `workflows/create-testing-release.yml`: creates the next testing release for eligible pushes on `main`, while ignoring workflow-only, test-only, and selected docs-only changes.
- `workflows/publish-images.yml`: publishes module and component images for published GitHub releases and supports manual `workflow_dispatch` runs.
- `workflows/test-module.yml`: runs the Robot Framework suite in a QEMU virtual machine through the shared `test-module-qemu.yml` workflow.
- `workflows/test-ui-build-renovate.yml`: validates UI build behavior for Renovate updates.
