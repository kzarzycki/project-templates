#!/bin/sh
# The generated workflows, run on GitHub from this checkout (#409). Plain: passes when every workflow passes. With
# --broken: passes when the command fails because of the job broken on purpose. Needs a `gh` login that can push to
# the test repository, and what scripts/ci_check.py lists.
set -eu
cd "$(dirname "$0")/../.."
[ "${1:-}" = --broken ] || exec python3 scripts/ci_check.py "$@"
log="$(mktemp)"
trap 'rm -f "$log"' EXIT
rc=0
python3 scripts/ci_check.py "$@" >"$log" 2>&1 || rc=$?
cat "$log"
# 1 is "a workflow failed"; 2 (nothing judged) does not prove the failure path
[ "$rc" = 1 ] || { echo "expected exit 1, got $rc"; exit 1; }
grep -q '^FAILED: .*CI' "$log" || { echo "the broken job's workflow, CI, did not fail"; exit 1; }
echo "ok: a broken workflow makes the command exit 1"
