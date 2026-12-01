#!/usr/bin/env bash
# Copier migration (copier.yml) for a project made with agent_layer_mode=compiled, the template's
# default until #182 removed the mode. Its .apm/instructions files came from the template, and copier
# deletes a file the template stopped rendering without comparing its content, so the update would
# drop the project's own instructions. Run from the project root.
#   keep     (before the update) .apm/instructions is set aside as .apm/instructions.own
#   restore  (after the update) it is put back
# Only a compiled project ever had the template's .apm/instructions, so the folder being there is the
# test: no answer is read, which also covers projects made before the mode was a question.
set -euo pipefail

dir=.apm/instructions
case "${1:?keep|restore}" in
  keep) if [ -d "$dir" ] && [ ! -e "$dir.own" ]; then mv "$dir" "$dir.own"; fi ;;
  restore) if [ -d "$dir.own" ] && [ ! -e "$dir" ]; then mv "$dir.own" "$dir"; fi ;;
  *) echo "usage: _apm_keep.sh keep|restore" >&2; exit 2 ;;
esac
