---
name: update-hermes-image
description: 'Update, bump, pin, or refresh the upstream Hermes base image tag or digest used by the wrapper container. Use when changing docker.io/nousresearch/hermes-agent in containers/hermes/Containerfile and keeping the related test and docs in sync.'
argument-hint: 'Provide the new Hermes tag or digest, or say to look up the latest upstream release or image digest first.'
user-invocable: true
---

# Update the Hermes base image

1. Use the requested tag or digest. For a request to find the latest upstream image, verify it in the upstream registry or release sources in the [Hermes resource map](../../../HERMES_RESOURCE_MAP.md).
2. Update the `FROM` line in the [wrapper Containerfile](../../../containers/hermes/Containerfile) and the matching assertion in the [runtime test](../../../tests/test_runtime_validation.py). Link documentation to the Containerfile for the current pin.
3. Check that the new image still supplies the `hermes` user, dispatcher and s6 init, virtual environment under `/opt/hermes/.venv`, dashboard build sources, and writable home at runtime. Inspect [home seeding](../../../imageroot/actions/configure-module/75seed-agent-home) and [ownership repair](../../../imageroot/bin/ensure-agent-home-ownership) if the image layout or permissions change.
4. From the repository root, run the focused check below. Build the wrapper and exercise affected runtime behavior when a compatibility assumption changes. Update documentation for any resulting change in behavior.

```bash
python3 -m unittest discover -s tests -p test_runtime_validation.py -k hermes_containerfile_uses_expected_base_image
```

Report the pin, changed files, validation results, and any compatibility check still outstanding.
