#!/bin/sh
# A checkout that installed one pack release pulls the bump to a later one and runs plain `mise run agent:sync`, in both
# skills modes, with the real apm (#376). Needs copier, git, mise and github.com. PACK_FROM and PACK_TO name the releases.
set -eu
root="$(cd "$(dirname "$0")/../.." && pwd)"
from="${PACK_FROM:-engineering-v0.37.123-dev}"
to="${PACK_TO:-engineering-v0.37.176-dev}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
export MISE_TRUSTED_CONFIG_PATHS="$work"

pin() { # <project> <release>: the pack's line in apm.yml, with that release as its ref
    awk -v tag="$2" '/^    - (git: )?kzarzycki\/agent-skills\/engineering$/ { print "    - git: kzarzycki/agent-skills/engineering"; print "      ref: " tag; getline; if ($0 !~ /^      ref:/) print; next } { print }' \
        "$1/apm.yml" >"$1/apm.yml.new"
    mv "$1/apm.yml.new" "$1/apm.yml"
    grep -qF "ref: $2" "$1/apm.yml"
}
sync_in() { (cd "$1" && shift && mise run agent:sync "$@"); }
commit() { git -C "$1" add -A && git -C "$1" commit -q --no-verify -m "$2"; }

for mode in committed installed; do
    echo "== skills: $mode, $from -> $to"
    origin="$work/$mode-origin" checkout="$work/$mode-checkout"
    copier copy --quiet --trust --defaults --skip-tasks --vcs-ref HEAD \
        -d project_name=demo -d project_type=software/python -d skills="$mode" "$root" "$origin"
    git -C "$origin" init -q -b main
    pin "$origin" "$from"
    sync_in "$origin"
    commit "$origin" "install $from"
    git clone -q "$origin" "$checkout"
    sync_in "$checkout" # leaves this release's apm_modules/ behind
    test -d "$checkout/apm_modules"
    # the bump, made where no older cache is, as Renovate's fresh clone is
    pin "$origin" "$to"
    rm -rf "$origin/apm_modules"
    sync_in "$origin" -- --refresh
    commit "$origin" "bump to $to"
    git -C "$checkout" pull -q --no-rebase origin main
    sync_in "$checkout"
    grep -qF "resolved_ref: $to" "$checkout/apm.lock.yaml"
    test -z "$(git -C "$checkout" status --porcelain)" || { git -C "$checkout" status --short; exit 1; }
    echo "ok: skills: $mode synced $from -> $to with plain agent:sync"
done
