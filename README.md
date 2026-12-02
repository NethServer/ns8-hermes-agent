# Hermes Agent for NethServer 8

Hermes Agent runs up to 30 agents in one NS8 application instance. Each agent has its own settings, conversation history, and optional messaging connections. You can use an agent from the command line or publish a dashboard where each user signs in to their assigned agent.

## Install and start your first agent

1. Choose a node with NS8 core **3.20.1 or later** and **Podman 5.1 or later**. The module checks the Podman version during installation because each agent mounts its own directory from a shared volume.
2. In cluster-admin, enable the **NethForge** repository and install **Hermes Agent** from the **Software Center**. The new instance stays idle until you create an agent. [NS8 application guide](https://docs.nethserver.org/docs/administrator-manual/nethforge/hermes_agent)
3. Open the instance in cluster-admin and go to **Settings**. Leave **Agent dashboard virtualhost** empty to start without publishing a dashboard. A user domain is optional for this setup.
4. Select **Create agent**, enter a name using A–Z, a–z, and spaces, choose a role and confirm. The module starts the agent and uses the role to seed its instructions.

Agent tools can reach services listening on the node's loopback interface. Take this into account when choosing a node that hosts other services. [Agent network access](NS8-MODULE.md#network-exposure-of-agent-pods)

### Connect a model and try the agent

Run the following commands as root on the NS8 node that hosts the instance. The examples use module instance `hermes-agent1` and agent ID `1`. Replace `hermes-agent1` with your instance name. Use the agent ID in `hermes-1` and `hermes@1.service`. To find it, [read the current configuration](#manage-the-instance-from-the-command-line) and match the agent name to its `id`.

Open the Hermes setup wizard and follow the prompts for your model provider. [Hermes provider guide](https://hermes-agent.nousresearch.com/docs/integrations/providers)

```bash
runagent -m hermes-agent1 podman exec -it hermes-1 hermes setup
```

To connect a messaging platform such as Telegram, run the gateway setup wizard in the same container.

```bash
runagent -m hermes-agent1 podman exec -it hermes-1 hermes gateway setup
```

Restart the agent after changing its settings in Hermes, including after connecting its first messaging platform. Saving unchanged settings in cluster-admin leaves a healthy agent running.

```bash
runagent -m hermes-agent1 systemctl --user restart hermes@1.service
```

Open a conversation in the terminal.

```bash
runagent -m hermes-agent1 podman exec -it hermes-1 hermes
```

### Use NethServer skills

New agents have the [NethServer skills repository](https://github.com/NethServer/agents) registered as a skill source, called a *tap*. In a Hermes session, run `/skills tap list` to see it. For an existing agent, run `/skills tap add NethServer/agents` to opt in. Install the individual skills you want to use.

## Publish the dashboard

The OIDC major described here requires a configured NS8 IdP for published dashboards. Headless agents can run without an IdP. For an existing installation, follow the [preparatory upgrade and rollback procedure](upgrades/prepare/README.md) before upgrading.

1. In **Settings**, enter a hostname such as `agents.example.org` under **Agent dashboard virtualhost**. The hostname must resolve to the NS8 node. Select the **Dashboard user domain** and the NS8 identity provider for that domain. Enable **Request a Let's Encrypt certificate** if NS8 should obtain the certificate.
2. Edit the agent you just created, choose its **Allowed user**, and save the edit. This also applies the shared settings. Each additional agent needs a different user from the same domain.
3. Open `https://agents.example.org/` using your chosen hostname and sign in with the assigned domain account. NS8 IdP signs you in, then the root redirects to your assigned agent. You can also bookmark a specific dashboard such as `https://agents.example.org/hermes-2/`. If you sign in with a different owner's account, that link returns HTTP 403.

If you publish several existing agents at once or switch them to a different domain, assign a user to every agent in one `configure-module` request. Settings clears the assignments when you switch domains, and saving an individual edit submits the full list. [Command-line configuration](#manage-the-instance-from-the-command-line)

Clear the virtualhost and save to withdraw dashboard access. An owner's assignment follows the directory UUID. If the account was recreated under the same name, verify the new account and explicitly confirm reassignment in the agent settings. Saving reloads trust for the IdP HTTPS certificate from the node. [Dashboard routing](NS8-MODULE.md#dashboard-routing)

## Stop, back up, or remove an agent

- **Stop temporarily.** In the agent's menu, select **Stop** and then **Save**. This retains its settings, secrets, and home directory. Select **Start** and **Save** to resume.
- **Back up and restore.** Include the application instance in an NS8 scheduled backup. Its backup includes agent metadata, secrets and home directories. To resume publication after recovery, the destination must have the saved IdP, issuer, domain and owner UUIDs. Check Settings after restore. A missing identity leaves the dashboard closed. A second copy must have a separate hostname. [NS8 backup and restore](https://docs.nethserver.org/docs/administrator-manual/configuration/backup)
- **Delete permanently.** Select **Delete agent** and confirm. This removes its metadata, secrets, and home directory, including conversations and Hermes configuration. To remove the entire instance and its local data, run `remove-module --no-preserve hermes-agent1` as root on the NS8 node, substituting your instance name.

## Manage the instance from the command line

After enabling NethForge, run `add-module hermes-agent 1` as root on an NS8 node to install the stable catalog version. Replace the final `1` with the target node ID. Use the `module_id` returned by `add-module` in subsequent commands. [NS8 CLI installation guide](https://nethserver.github.io/ns8-core/quickstart/#applications-install-from-cli)

Read the current configuration and compare it with the running services. `get-configuration` reports each agent's desired `status`. `get-agent-runtime` reports `runtime_status` from systemd.

```bash
api-cli run module/hermes-agent1/get-configuration --data '{}'
api-cli run module/hermes-agent1/get-agent-runtime --data '{}'
```

**`configure-module` replaces the complete agent list.** Omitting an existing ID deletes that agent's secrets and home directory. When editing an existing instance, retain the shared settings and every agent you want to keep. To stop one, retain its entry with `"status": "stop"`. If `get-configuration` reports `invalid_agents`, repair the damaged metadata before submitting changes.

This example starts one unpublished agent on a **fresh, empty instance**. Use only the configuration fields shown in the [action schema](imageroot/actions/configure-module/validate-input.json) when submitting a request.

```bash
api-cli run module/hermes-agent1/configure-module --data '{
  "base_virtualhost": "",
  "user_domain": "",
  "lets_encrypt": false,
  "agents": [{"id": 1, "name": "Support", "role": "default", "status": "start"}]
}'
```

To publish agents, use `list-oidc-providers` to obtain the provider UUID, then set `idp`, `base_virtualhost`, and `user_domain` in the complete configuration. Supply a distinct `allowed_user` for every agent, including stopped agents. A sole available provider can be selected automatically. An operator can explicitly authorize a changed directory identity with `"reassign_owner": true` on the affected agent after reviewing who will receive its existing home.

## Build and test

The [architecture and acceptance plan](PLAN.md) includes migration, isolation, browser and rollback checks. From the repository root, run `bash build-images.sh` with Buildah installed to build the module, Hermes, OIDC gateway, and Unix relay images. The upstream Hermes image is pinned in the [wrapper Containerfile](containers/hermes/Containerfile).

Install HAProxy, Apache and `libapache2-mod-auth-openidc` to run the signed login integration tests. In a Python virtual environment, run the backend checks from the repository root.

```bash
python -m pip install -r tests/requirements-auth.txt ruff
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
```

To exercise the built gateway, relay and Hermes images together in disposable local rootless Podman pods, set the three image names to local build tags and run the integration suite.

```bash
TEST_GATEWAY_IMAGE=localhost/hermes-agent-auth:latest \
TEST_RELAY_IMAGE=localhost/hermes-agent-socket:latest \
TEST_HERMES_IMAGE=localhost/hermes-agent-hermes:latest \
python -m unittest discover -s tests -p test_gateway.py -v
```

For the upstream browser check, also set `TEST_PLAYWRIGHT_MODULE` to an installed Playwright Node module and install `socat` and Chrome. Set `CHROME_BIN` if Chrome is outside `/usr/bin/google-chrome`. The test uses a temporary TLS certificate and test issuer.

For UI development and tests, follow the [UI guide](ui/README.md). The [module integration workflow](.github/workflows/test-module.yml) exercises the installed application in a QEMU VM. For source navigation and lifecycle details, see the [repository map](STRUCTURE.md) and [module reference](NS8-MODULE.md).
