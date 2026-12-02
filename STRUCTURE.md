# Repository map

Use the [operator guide](README.md) to run an instance and the [lifecycle reference](NS8-MODULE.md) to trace how a settings change reaches the running services.

| To find or change | Start here |
| --- | --- |
| Public action inputs, outputs, validation, and ordered lifecycle steps | [NS8 actions and schemas](imageroot/actions/) · [Configure steps](imageroot/configure/steps/) |
| Agent metadata, runtime fingerprints, directory identity and OIDC integration, and action logging | [Shared Python code](imageroot/pypkg/) |
| Runtime file generation, SMTP discovery, cleanup, and ownership repair | [Installed helpers](imageroot/bin/) |
| Pod, gateway, socket relay, and shared auth service definitions | [User systemd units](imageroot/systemd/user/) |
| Initial agent personality and home settings | [Seed templates](imageroot/templates/) |
| Backup entries, restore flow, upgrade migrations, and smarthost events | [Backup scope](imageroot/etc/state-include.conf) · [Restore steps](imageroot/actions/restore-module/) · [Update migrations](imageroot/upgrade/) · [Preparatory release](upgrades/prepare/) · [Events](imageroot/events/) |
| Module image labels and component builds | [Build script](build-images.sh) · [Hermes wrapper and upstream pin](containers/hermes/Containerfile) · [OIDC gateway](containers/auth/) · [Socket relay](containers/socket/) |
| Cluster-admin settings, form validation, and translations | [Settings view](ui/src/views/Settings.vue) · [Agent form](ui/src/components/AgentFormModal.vue) · [Agent helpers](ui/src/lib/agents.js) · [Translations](ui/public/i18n/) |
| Development commands and checks | [UI development](ui/README.md) · [UI unit tests](ui/tests/unit/) · [Python and Robot tests](tests/) · [CI workflows](.github/workflows/) |
| Repository conventions and agent workflows | [Root instructions](AGENTS.md) · [Runtime instructions](imageroot/AGENTS.md) · [UI instructions](ui/AGENTS.md) · [Image-update skill](.github/skills/update-hermes-image/SKILL.md) |
| Upstream documentation and prior art | [NS8 resources](NS8_RESOURCE_MAP.md) · [Hermes resources](HERMES_RESOURCE_MAP.md) |
