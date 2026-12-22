#!/bin/sh
# Both Before merge lines of #371: apm sees no credential-bearing git URL rewrite, and no token reaches the output.
set -e
exec uv run --with PyYAML==6.0.3 --with copier==9.17.0 -- mise exec github:microsoft/apm@0.33.0 -- python3 -m unittest \
    tests.test_agent_layer_generation.AgentLayerGenerationTest.test_refresh_hands_apm_no_git_rewrite_that_carries_a_credential
