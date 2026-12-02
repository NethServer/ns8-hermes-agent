# Develop the cluster-admin UI

This Vue 2 application runs inside NS8 cluster-admin. The Settings page manages agents and dashboard access through the [module actions](../imageroot/actions/). For the end-user dashboard and operator instructions, see the [module README](../README.md).

## Set up the project

Use Node.js 24 and Corepack, as in the repository's [test workflow](../.github/workflows/test.yml). From the repository root, install the Yarn version selected by `package.json` and the locked dependencies.

```bash
cd ui
corepack enable
yarn install --immutable
```

## Work on the UI

Run `yarn serve` for the local development server. To exercise cluster-admin tasks, open the UI inside a development NS8 instance. Use `yarn watch` to rebuild `dist/` as you edit and follow the sync steps in the [NS8 module UI development guide](https://nethserver.github.io/ns8-core/ui/modules/#module-ui-development).

From `ui/`, run the same checks as CI. The production build writes the bundle to `dist/`.

```bash
yarn lint --no-fix --max-warnings 0
yarn test:unit
yarn build
```
