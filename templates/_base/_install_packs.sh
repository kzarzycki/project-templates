#!/bin/sh
# SessionStart hook (copier `skills: installed`): installs the packs apm.lock.yaml pins when the lock differs from the
# last install, so a fresh clone has its skills before the first prompt. It is committed because a pack's own hook
# can't run before the pack is there. APM overrides the apm command (a test points it at a fake). A failed install
# prints its error to the session and exits 1.
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 1
[ -f apm.lock.yaml ] || exit 0 # nothing pinned yet: there is nothing to install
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
