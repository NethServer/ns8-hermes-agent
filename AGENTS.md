# Repository guidelines

- Resolve questions from the checked-in implementation first, then official NS8 documentation, then maintained modules and kickstart examples.
- Keep the runtime rootless and supervised by user systemd units. The embedded administrator UI calls NS8 actions. Publish dashboards through the shared Traefik route and loopback auth listener.
- Follow the [runtime rules](imageroot/AGENTS.md) and [UI rules](ui/AGENTS.md) when working in those subtrees. Use the [file map](STRUCTURE.md) to locate other components.
- Keep operator steps in the [README](README.md) and lifecycle details in the [module reference](NS8-MODULE.md). Add subtree instructions only for rules specific to that subtree.
- Use the shared `nethserver-skills:conventional-commit` skill from NethServer/agents when asked to commit. Use the [image-update skill](.github/skills/update-hermes-image/SKILL.md) when changing the upstream Hermes pin.
