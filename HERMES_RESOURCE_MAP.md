# Hermes Agent resources

For module-specific behavior, start with the [NS8 lifecycle reference](NS8-MODULE.md). When a question depends on a Hermes release, read the image tag from the [wrapper Containerfile](containers/hermes/Containerfile) and select the corresponding source revision upstream.

| Question | Upstream source |
| --- | --- |
| Where does Hermes read home settings, models, and credentials? | [Configuration guide](https://hermes-agent.nousresearch.com/docs/user-guide/configuration) |
| Which interactive and setup commands are available? | [CLI guide](https://hermes-agent.nousresearch.com/docs/user-guide/cli) |
| How do I connect a messaging platform? | [Messaging gateway](https://hermes-agent.nousresearch.com/docs/user-guide/messaging) |
| How does the upstream container start and persist data? | [Container guide](https://hermes-agent.nousresearch.com/docs/user-guide/docker) |
| What changed in a release, and how is it implemented? | [Release notes](https://github.com/NousResearch/hermes-agent/releases) · [Hermes source](https://github.com/NousResearch/hermes-agent) |
