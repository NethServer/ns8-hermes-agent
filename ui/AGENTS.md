# Admin UI changes

- Use the existing Vue 2, Carbon and NS8 task-service patterns. Check request and response fields against the [module actions and schemas](../imageroot/actions).
- Settings edits the complete desired configuration. Preserve every agent and its desired status on save. Use `get-agent-runtime` for live state. Block saves when metadata is invalid or an agent has an unknown role.
- Use the roles and agent limit returned by `get-configuration`. Keep UI fallbacks and the name pattern aligned with the [backend constants](../imageroot/pypkg/hermes_agent_state.py).
- Keep pure validation and normalization in [agents.js](src/lib/agents.js). [Settings](src/views/Settings.vue) owns task calls and form state for the shared [create/edit modal](src/components/AgentFormModal.vue).
- Update [translations](public/i18n) for interface text and [metadata](public/metadata.json) for Software Center listing changes. See the [UI developer guide](README.md) for local checks.
