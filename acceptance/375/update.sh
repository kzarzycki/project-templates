#!/bin/sh
# copier update from the latest release tag to this head, in a project that left the hook and lint files alone and in one
# that edited them (#375): the edit stays visible, and each removed task or setting still in use is named.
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
        # a changed hook entry, and the project's own task leaning on the dropped script, task and settings
        sed -i.bak 's/entry: mise run lint:eof --/entry: mise run lint:eof -- # project edit/' "$project/.pre-commit-config.yaml"
        rm "$project/.pre-commit-config.yaml.bak"
        grep -q '# project edit' "$project/.pre-commit-config.yaml"
        printf '\n[tasks."lint:own"]\nrun = "scripts/files-or-repo true && mise run lint:yaml && echo $LINT_JSON_SKIP $APM_MANAGED"\n' >>"$project/mise.toml"
    fi
    git -C "$project" init -q
    git -C "$project" config core.hooksPath /dev/null  # a scratch repo: this machine's hooks are not under test
    git -C "$project" add -A
    git -C "$project" commit -qm render
    (cd "$project" && copier update --trust --defaults --skip-tasks --vcs-ref v999.0.0) >"$work/$name.log" 2>&1 ||
        { cat "$work/$name.log"; exit 1; }
done
# set -e ignores a negated command, so grep's status is read: 1 is "no match", anything else fails
absent() {
    rc=0
    grep "$@" || rc=$?
    [ "$rc" = 1 ] || { echo "grep exit $rc, expected no match: $*"; exit 1; }
}
absent -r '^<<<<<<< ' "$work/untouched"
test ! -e "$work/untouched/scripts/files-or-repo"
absent '^\[tasks."lint:yaml"\]' "$work/untouched/mise.toml"
grep -q '# project edit' "$work/edited/.pre-commit-config.yaml"
grep -q '^<<<<<<< ' "$work/edited/.pre-commit-config.yaml"
test -x "$work/edited/scripts/files-or-repo"
for said in 'kept scripts/files-or-repo' 'lint:yaml (now the hook' 'lint:eof (now the hook' LINT_JSON_SKIP APM_MANAGED; do
    grep -qF "$said" "$work/edited.log" || { echo "not named: $said"; cat "$work/edited.log"; exit 1; }
done
echo "ok: untouched updates cleanly; the edit is kept in a marked conflict and what is gone is named"
