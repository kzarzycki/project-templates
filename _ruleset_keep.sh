#!/usr/bin/env bash
# Copier migration (copier.yml) for a project generated before the loop's ruleset moved from
# `.github/rulesets/main.json` to `loop-merge-queue.json` (#172). Copier removes a file the template stopped
# shipping without comparing its content, so a `main.json` the project made its own would be deleted by the
# update. Run from the project root.
#   keep     (before the update) a `main.json` that is not the loop's ruleset is set aside as `main.json.own`
#   restore  (after the update) it is put back
# The loop's own ruleset is the one that names `loop-merge-queue`; it is left for copier to remove.
set -euo pipefail

file=.github/rulesets/main.json
case "${1:?keep|restore}" in
  keep) if [ -f "$file" ] && ! grep -q loop-merge-queue "$file"; then mv "$file" "$file.own"; fi ;;
  restore) if [ -f "$file.own" ]; then mv "$file.own" "$file"; fi ;;
  *) echo "usage: _ruleset_keep.sh keep|restore" >&2; exit 2 ;;
esac
