#!/bin/bash
set -eu
cd "$(dirname "$0")/../.."
exec buildah bud --file upgrades/prepare/Containerfile --tag "${REPOBASE:-ghcr.io/nethserver}/hermes-agent:0.10.0" .
