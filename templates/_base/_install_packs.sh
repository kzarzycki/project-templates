#!/bin/sh
# SessionStart hook (copier `skills: installed`): installs the packs apm.lock.yaml pins when the lock differs from the
# last install, so a fresh clone has its skills before the first prompt. It is committed because a pack's own hook
# can't run before the pack is there. APM overrides the apm command (a test points it at a fake). A failed install
# prints its error to the session and exits 1.
# git's hook runs in the new worktree, whatever project a session's CLAUDE_PROJECT_DIR names
[ "${1:-}" != checkout ] || unset CLAUDE_PROJECT_DIR
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 1
[ -f apm.lock.yaml ] || exit 0 # nothing pinned yet: there is nothing to install
stamp=apm_modules/.installed-lock
# what an install was made from, the same line _agent_sync.sh writes
now=$(cat apm.yml apm.lock.yaml | cksum)

# The post-checkout hook (`checkout`): a new worktree has no installed skill. It copies the main checkout's installed
# trees when that one installed these very pins and still holds them unchanged, else installs. A failure prints the
# command and leaves the checkout alone. Copies, not symlinks: branches can pin different versions.
if [ "${1:-}" = checkout ]; then
  [ -z "${CI:-}" ] && [ "${PRE_COMMIT_CHECKOUT_TYPE:-1}" = 1 ] || exit 0
  unset $(git rev-parse --local-env-vars)
  for skill in .agents/skills/*/SKILL.md; do [ -f "$skill" ] && exit 0; done
  main=$(git worktree list --porcelain | sed -n '1s/^worktree //p')
  copy_from_main() {
    cmp -s apm.yml "$main/apm.yml" && cmp -s apm.lock.yaml "$main/apm.lock.yaml" || return 1
    [ "$(cat "$main/$stamp" 2>/dev/null)" = "$now" ] || return 1
    python3 - "$main" <<'PY'
import hashlib, re, shutil, subprocess, sys
from pathlib import Path

main = Path(sys.argv[1])
# the lock lists every file a pack deployed, with its sha256: only those are copied, and only unchanged ones
listed = re.findall(r"""(?m)^ +['"]?([^'"\n]*?/[^'"\n]*?)['"]?: sha256:([0-9a-f]{64})$""", Path("apm.lock.yaml").read_text())
for name, digest in listed:
    source = main / name
    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
        sys.exit(1)
if not listed:
    sys.exit(1)
# .codex/ is ignored and holds apm's merged settings, which the lock does not list
names = [name for name, _ in listed] + [n for n in (".codex/config.toml", ".codex/hooks.json") if (main / n).is_file()]
# only what this checkout lacks, so a tracked file or link stays
folders = {}
for name in dict.fromkeys(names):
    target = Path(name)
    if not (target.exists() or target.is_symlink()):
        folders.setdefault(target.parent, []).append(str(main / name))
made = []


def copy(sources, target):
    # copy-on-write where the filesystem has it: cp -c (macOS), --reflink=auto (GNU)
    for flags in (["-cR"], ["-R", "--reflink=auto"], ["-R"]):
        if subprocess.run(["cp", *flags, *sources, str(target)], capture_output=True).returncode == 0:
            return
    raise OSError(f"cp failed: {target}")


try:
    modules = Path("apm_modules")
    if not modules.exists():
        made.append(modules)
        copy([str(main / modules)], modules)
    for folder, sources in folders.items():
        folder.mkdir(parents=True, exist_ok=True)
        made += [folder / Path(source).name for source in sources]
        copy(sources, folder)
except OSError:
    for path in made:  # a half copy would look installed
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    sys.exit(1)
PY
  }
  copy_from_main && exit 0
  mise run agent:sync -- --frozen >/dev/null 2>&1 ||
    echo "skills not installed, run this to see why - mise run agent:sync -- --frozen" >&2
  exit 0
fi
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
