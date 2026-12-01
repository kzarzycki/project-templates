#!/usr/bin/env bash
# Copier migration (copier.yml), after every update's merge, for a project made with agent_layer_mode=compiled,
# the template's default until #182 removed the mode. Its .apm/instructions files came from the template, and
# copier deletes a file the template stopped rendering without comparing its content, so the update would drop
# the project's own instructions. Run from the project root.
#
# Copier refuses to update a repository with any change or untracked file, so HEAD is the project as it was, and
# no template renders anything under .apm any more: every difference there is copier's deletion. The folder goes
# back to HEAD's copy, which leaves the files the project added alone. Nothing is set aside, so an update that
# fails part-way leaves only deletions that `git checkout` undoes. Idempotent; a project whose HEAD
# has no .apm/instructions (every project made since the mode went) is left alone.
set -euo pipefail

dir=.apm/instructions
git cat-file -e "HEAD:$dir" 2>/dev/null || exit 0
git checkout -q HEAD -- "$dir"
