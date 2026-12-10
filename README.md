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

## Publish the webapp and dashboard

1. In **Settings**, enter a hostname such as `agents.example.org` under **Agent dashboard virtualhost**. The hostname must resolve to the NS8 node. Select the **Dashboard user domain** and enable **Request a Let's Encrypt certificate** if NS8 should obtain the certificate.
2. Edit the agent you just created, choose its **Allowed user**, and save the edit. This also applies the shared settings. Each additional agent needs a different user from the same domain.
3. Open `https://agents.example.org/` using your chosen hostname and sign in with the assigned domain account. The shared login opens that user's webapp. Add `/dashboard/` to the hostname to open the existing Hermes dashboard with the same login. The `/hermes-1/` link in Settings leads to the login or session-status page for agent 1.

After upgrading to Hermes v1, update bookmarks to dashboard pages by adding `/dashboard` before the old path.
Signing out of either interface ends the shared session and stops webapp notifications for that browser.

If you publish several existing agents at once or switch them to a different domain, assign a user to every agent in one `configure-module` request. Settings clears the assignments when you switch domains, and saving an individual edit submits the full list. [Command-line configuration](#manage-the-instance-from-the-command-line)

Clear the virtualhost and save to withdraw dashboard access. If the domain's connection details change in NS8, save the module settings again to refresh the dashboard login service. [Dashboard routing](NS8-MODULE.md#dashboard-routing)

## Stop, back up, or remove an agent

- **Stop temporarily.** In the agent's menu, select **Stop** and then **Save**. This retains its settings, secrets, and home directory. Select **Start** and **Save** to resume.
- **Back up and restore.** Include the application instance in an NS8 scheduled backup. Its backup includes the agent files, secrets, and all agent home directories in the shared volume. When restoring to another cluster, make the saved NS8 user domain and assigned accounts available first if the instance uses them. On restore, the module reapplies the saved configuration, recreates services, and restores dashboard routing. [NS8 backup and restore](https://docs.nethserver.org/docs/administrator-manual/configuration/backup)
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

To publish existing agents in one request, set `base_virtualhost` to the dashboard hostname, set `user_domain` to the NS8 domain, and include a unique bare username in `allowed_user` for every agent, including stopped agents.

To publish existing agents in the same request, set `base_virtualhost` to the dashboard hostname and `user_domain` to the NS8 domain. Give each agent entry its own `allowed_user` (for example, `"allowed_user": "alice"`), including entries with `"status": "stop"`.

## Build and test

From the repository root, run `bash build-images.sh` with Buildah installed to build the module, Hermes, auth proxy, and socket relay images. The upstream Hermes image is pinned in the [wrapper Containerfile](containers/hermes/Containerfile).

In a Python virtual environment, run the same backend checks as CI from the repository root.

```bash
python -m pip install -r tests/requirements-auth.txt ruff
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
```

For UI development and tests, follow the [UI guide](ui/README.md). The [module integration workflow](.github/workflows/test-module.yml) exercises the installed application in a QEMU VM. For source navigation and lifecycle details, see the [repository map](STRUCTURE.md) and [module reference](NS8-MODULE.md).
