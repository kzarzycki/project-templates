#!/bin/sh
# A rendered project with git-ignored packs: the gate rehearsal fails and prints the gate's refusal with the gatekeeper
# release from before agent-skills#4660, and passes with a release after it (#387). Needs copier, mise, uv and GitHub.
set -eu
cd "$(dirname "$0")/../.."
exec uv run --with PyYAML==6.0.3 -- python3 -m unittest -v tests.test_gate_rehearsal.IncidentTest
