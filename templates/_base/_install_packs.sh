#!/bin/sh
# SessionStart hook (copier `skills: installed`): installs the packs apm.lock.yaml pins when the lock differs from the
# last install, so a fresh clone has its skills before the first prompt. It is committed because a pack's own hook
# can't run before the pack is there. APM overrides the apm command (a test points it at a fake). A failed install
# prints its error to the session and exits 1.
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 1
[ -f apm.lock.yaml ] || exit 0 # nothing pinned yet: there is nothing to install

# The post-checkout hook (`checkout`): a new worktree has no installed skill. It copies the main checkout's installed
# trees when that one installed these very pins, else installs. A failure prints the command and leaves the checkout alone.
# Copies, not symlinks: branches can pin different versions.
if [ "${1:-}" = checkout ]; then
  [ -z "${CI:-}" ] && [ "${PRE_COMMIT_CHECKOUT_TYPE:-1}" = 1 ] || exit 0
  unset $(git rev-parse --local-env-vars)
  for skill in .agents/skills/*/SKILL.md; do [ -f "$skill" ] && exit 0; done
  main=$(git worktree list --porcelain | sed -n '1s/^worktree //p')
  copy_from_main() {
    cmp -s apm.yml "$main/apm.yml" && cmp -s apm.lock.yaml "$main/apm.lock.yaml" || return 1
    [ "$(cat "$main/apm_modules/.installed-lock" 2>/dev/null)" = "$(cksum < apm.lock.yaml)" ] || return 1
    # only what this checkout lacks, so a tracked file (an own skill's link) stays; .agents/skills last, as its
    # SKILL.md files are what says the copy happened
    for from in "$main"/apm_modules "$main"/.claude/hooks "$main"/.codex "$main"/.claude/skills/* "$main"/.agents/skills/*; do
      to=${from#"$main"/}
      [ -e "$from" ] && [ ! -e "$to" ] || continue
      mkdir -p "$(dirname "$to")" || return 1
      # copy-on-write where the filesystem has it: cp -c (macOS), --reflink=auto (GNU)
      cp -cR "$from" "$to" 2>/dev/null || { rm -rf "$to"; cp -R --reflink=auto "$from" "$to" 2>/dev/null; } ||
        { rm -rf "$to"; cp -R "$from" "$to"; } || { rm -rf "$to"; return 1; }
    done
    for skill in .agents/skills/*/SKILL.md; do [ -f "$skill" ] && return 0; done
    return 1
  }
  copy_from_main && exit 0
  mise run agent:sync -- --frozen >/dev/null 2>&1 ||
    echo "skills not installed, run this to see why - mise run agent:sync -- --frozen" >&2
  exit 0
fi
stamp=apm_modules/.installed-lock
now=$(cksum < apm.lock.yaml)
# The stamp says the lock was installed, not that the checkout still holds it: a branch switch can leave a skill folder with only
# its __pycache__, so each folder, in the agents tree and the Claude one, must hold the SKILL.md the install writes (no agents folder at all counts as missing).
whole=1
for skill in .agents/skills/*/ .claude/skills/*/; do [ -f "${skill}SKILL.md" ] || whole=0; done
[ "$(cat "$stamp" 2>/dev/null)" = "$now" ] && [ "$whole" = 1 ] && [ -d .agents/skills ] && exit 0
if [ -n "${APM:-}" ]; then run=$APM; elif command -v apm >/dev/null; then run=apm; else run="mise exec -- apm"; fi
log=$(mktemp)
# apm_modules/ is cache that survives a pack bump; --frozen reads its stale apm.yml instead of the lock's commit and refuses it
rm -rf apm_modules
if $run install --frozen >"$log" 2>&1; then
  mkdir -p apm_modules && echo "$now" > "$stamp"
  rm -f "$log"
  exit 0
fi
{ echo "install-packs: '$run install --frozen' failed, so this checkout has no (or stale) skills. Fix it and run: mise run agent:sync"; tail -n 20 "$log"; } | tee /dev/stderr
rm -f "$log"
exit 1
