#!/bin/sh
# copier update from the latest release tag to this head, in a project that left mise.toml's tasks alone and in one
# that edited agent:sync (#374).
set -eu
root="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
git clone -q "$root" "$work/template"
release="$(git -C "$work/template" tag --list 'v*' --sort=-v:refname | grep -Ev -- '-' | head -1)"
git -C "$work/template" checkout -q --detach "$(git -C "$root" rev-parse HEAD)"
git -C "$work/template" tag v999.0.0
echo "update $release -> $(git -C "$root" rev-parse --short HEAD)"

for name in untouched edited; do
    project="$work/$name"
    copier copy --quiet --trust --defaults --skip-tasks --vcs-ref "$release" \
        -d project_name=demo -d project_type=software/python "$work/template" "$project"
    if [ "$name" = edited ]; then
        sed -i.bak 's/^\( *\)apm prune$/\1apm prune  # project edit/' "$project/mise.toml"
        rm "$project/mise.toml.bak"
        grep -q '# project edit' "$project/mise.toml"
    fi
    git -C "$project" init -q
    git -C "$project" config core.hooksPath /dev/null  # a scratch repo: this machine's hooks are not under test
    git -C "$project" add -A
    git -C "$project" commit -qm render
    (cd "$project" && copier update --quiet --trust --defaults --skip-tasks --vcs-ref v999.0.0)
    test -x "$project/scripts/agent-sync"
done
! grep -q '^<<<<<<< ' "$work/untouched/mise.toml"
grep -q '^run = "scripts/agent-sync"$' "$work/untouched/mise.toml"
grep -q '# project edit' "$work/edited/mise.toml"
grep -q '^<<<<<<< ' "$work/edited/mise.toml"
echo "ok: untouched updates cleanly, the edit is kept in a marked conflict"
