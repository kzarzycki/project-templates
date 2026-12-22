#!/bin/bash
# #373: a fresh cloud session of this repo runs the gate with nothing installed first. Starts one on the pushed HEAD
# and runs `gatekeeper.py affected-tests` there. The gatekeeper is the loop's own tool, not part of the environment,
# so the session fetches it from the public pack. Exit: the cloud run's.
# Usage: bash acceptance/373/01-cloud-gate.sh   (OMNIGENT_AGENT: path of orchestrating-agents' omnigent_agent.py)
set -eu
cd "$(dirname "$0")/../.."
agent=${OMNIGENT_AGENT:-$HOME/.agents/skills/omnigent-agents/scripts/omnigent_agent.py}
exec python3 "$agent" claude-cloud-run --checkout "$PWD" --model sonnet -- 'git clone -q --depth 1 https://github.com/kzarzycki/agent-skills /tmp/pack && uv run /tmp/pack/gatekeeper/skills/gatekeeper/scripts/gatekeeper.py affected-tests'
