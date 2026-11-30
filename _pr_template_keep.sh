#!/usr/bin/env bash
# Copier migration (copier.yml), run after an update has been applied (#184). On a case-insensitive filesystem
# (macOS) a repo's own `.github/pull_request_template.md` is the template's `PULL_REQUEST_TEMPLATE.md`, and
# copier's diff deletes it. An update needs a clean tree, so a tracked PR template that is missing now is one
# copier deleted or, with both names on one file, overwrote with the template's text: put it back. Our own `.github/PULL_REQUEST_TEMPLATE.md` is left alone, since the template may
# drop it on purpose (include_engineering_workflow off). Run from the project root.
set -euo pipefail

{ git ls-files | grep -iE '^(docs/|\.github/)?pull_request_template\.md$' || true; } | while IFS= read -r own; do
  if [ "$own" != .github/PULL_REQUEST_TEMPLATE.md ] && { [ ! -e "$own" ] || ! git diff --quiet HEAD -- "$own"; }; then
    git checkout HEAD -- "$own" && echo "  → kept the existing PR template $own"
  fi
done
