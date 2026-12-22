#!/bin/bash
# Setup script of this repo's Claude cloud environment, whose sessions run the gate in .gatekeeper.yml
# (`mise exec github:microsoft/apm@0.33.0 -- uv run --with PyYAML==6.0.3 -- python3 -m unittest ...`).
# It runs once per environment snapshot: it installs mise and uv when the image lacks them, installs the
# copier and pre-commit that CI pins (the gate's tests run both) and pre-warms the gate's apm pin and PyYAML
# pin, so a later session starts with them. Each step is logged to
# /tmp/cloud-setup.log; a failed step is logged as FAILED and the script still exits 0, since a non-zero
# exit fails the whole cloud session. The repo has no root mise.toml, so there is no `mise install`.
set -u
log=${CLOUD_SETUP_LOG:-/tmp/cloud-setup.log}
# uv tool install puts copier and pre-commit in ~/.local/bin; the shims directory is where `mise use -g uv` puts uv, so the later `uv run` finds it
export PATH="$HOME/.local/bin:$HOME/.local/share/mise/shims:$PATH"
step() {  # step <name> <command...>: run it, log its seconds and exit code
  local name=$1 t=$(date +%s) rc; shift
  "$@" >> "$log.out" 2>&1; rc=$?
  echo "$name: $(( $(date +%s) - t )) s, exit $rc" >> "$log"
  [ "$rc" -eq 0 ] || echo "FAILED: $name" >> "$log"
}
command -v mise >/dev/null || step mise sh -c 'curl -fsSL https://mise.run | sh'
command -v uv >/dev/null || step uv mise use -g uv@latest
step copier uv tool install copier==9.17.0
step pre-commit uv tool install pre-commit==4.6.0
step apm mise exec github:microsoft/apm@0.33.0 -- apm --version
step pyyaml uv run --with PyYAML==6.0.3 -- python3 -c 'import yaml'
for tool in mise uv copier pre-commit; do command -v "$tool" >/dev/null || echo "FAILED, missing: $tool" >> "$log"; done
exit 0
