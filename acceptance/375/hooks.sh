#!/usr/bin/env bash
# #375: in every rendered template, a seeded lint error and a fake secret make check:lint fail, naming the hook.
# Needs copier, pre-commit, mise, uv, node and a JDK, and the network. Args: the types to run (default: all).
set -uo pipefail

root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
work=$(mktemp -d)
failed=0
types=("$@")
[ ${#types[@]} -gt 0 ] || types=(software/python software/node software/java ai/mcp:python ai/mcp:node ai/skills
  apple/xcode authoring/content data/dbt infra/terraform)

# seed <type>: write the file the type's own linter refuses, and print that hook's name as pre-commit reports it.
seed() {
  case $1 in
    software/python | ai/mcp:python) mkdir -p src && printf 'import os\n' >src/seeded.py && echo "ruff check" ;;
    software/node | ai/mcp:node) mkdir -p src && printf 'export const f = () => {\n  debugger;\n};\n' >src/seeded.ts && echo "biome check" ;;
    software/java) printf 'package com.example.demo;\n\npublic class Seeded {int    x ;}\n' >src/main/java/com/example/demo/Seeded.java && echo "spotless check" ;;
    data/dbt) printf 'SELECT 1 AS id\n' >models/example/seeded.sql && echo "sqlfluff fix" ;;
    authoring/content) printf '#Seeded\n' >seeded.md && echo "markdownlint" ;;
    infra/terraform) printf 'locals {\n      a="b"\n}\n' >seeded.tf && echo "terraform fmt" ;;
    apple/xcode) ln -s nowhere seeded-link && echo "reject broken and absolute symlinks" ;;
    ai/skills) printf 'a: [\n' >seeded.yaml && echo "check yaml" ;;
  esac
}

for spec in "${types[@]}"; do
  type=${spec%%:*}
  dir=$work/$(echo "$spec" | tr '/:' '--')
  # No agent layer: it needs apm, and its hooks are not what this checks.
  data=(-d project_name=demo -d "project_type=$type" -d include_agent_layer=false)
  [ "$spec" = "$type" ] || data+=(-d "language=${spec##*:}")
  copier copy --trust --skip-tasks --defaults -q --vcs-ref HEAD "${data[@]}" "$root" "$dir" || exit 1
  (
    cd "$dir" || exit 1
    git init -q && git config core.hooksPath /dev/null && mise trust -q || exit 1
    if [ -f pyproject.toml ]; then mise exec -- uv sync -q || exit 1; fi
    if [ -f package.json ]; then mise exec -- npm install --silent || exit 1; fi
    git add -A && git -c user.name=t -c user.email=t@example.com commit -qm "chore: scaffold" || exit 1
    mise run check:lint >clean.log 2>&1 || { echo "FAIL $spec: the fresh project does not pass"; tail -30 clean.log; exit 1; }
    hook=$(seed "$spec")
    # Built here, so this repository holds no token-shaped string.
    printf 'token = "ghp_%s"\n' "$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 36)" >seeded.toml
    git add -A
    if mise run check:lint >seeded.log 2>&1; then echo "FAIL $spec: check:lint passed on seeded errors"; exit 1; fi
    for name in "$hook" "Detect hardcoded secrets"; do
      grep -E "^(\[check:lint\] )?$name\.+.*Failed" seeded.log >/dev/null ||
        { echo "FAIL $spec: no failure from '$name'"; tail -40 seeded.log; exit 1; }
    done
    echo "ok $spec: $hook and gitleaks fail"
  ) || failed=1
done
exit $failed
