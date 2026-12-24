#!/bin/sh
# A rendered project ignores every local settings file under .agents/ and still tracks .agents/loop.yml; this repo
# ignores them too (#390). Needs copier and git.
set -eu
root="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
project="$work/demo"
copier copy --quiet --trust --defaults --skip-tasks --vcs-ref HEAD \
    -d project_name=demo -d project_type=software/python "$root" "$project"
# this machine's own excludes are not under test
git -C "$project" init -q
git -C "$project" config core.excludesFile /dev/null
for file in loop.local.yml guards.local.yml cloud-run.local.yml loop.local.md; do
    echo "# local" >"$project/.agents/$file"
    # one path a call: check-ignore with several exits 0 when any one of them is ignored
    git -C "$project" check-ignore -v ".agents/$file"
done
for file in loop.local.yml guards.local.yml cloud-run.local.yml; do
    git -C "$root" -c core.excludesFile=/dev/null check-ignore -v ".agents/$file"
done
# set -e passes over a `!` command, so say it out
if git -C "$project" check-ignore -v .agents/loop.yml; then exit 1; fi
git -C "$project" add -A
git -C "$project" ls-files --error-unmatch .agents/loop.yml
test -z "$(git -C "$project" ls-files '.agents/*.local.*')"
echo "ok: the local files are ignored and .agents/loop.yml is tracked"
