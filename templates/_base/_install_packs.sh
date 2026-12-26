#!/bin/sh
# SessionStart hook (copier `skills: installed`): installs the packs apm.lock.yaml pins when the lock differs from the
# last install or a file it deployed is gone, so a fresh clone has its skills before the first prompt. It is committed because a pack's own hook
# can't run before the pack is there. APM overrides the apm command (a test points it at a fake). A failed install
# prints its error and exits 0: Claude Code passes a SessionStart hook's output to the session only on exit 0, and the
# session has to learn that its packs are missing. No stamp is written, so the next session installs again.
script_dir=$(cd "$(dirname "$0")" && pwd) || exit 1
script_path="$script_dir/${0##*/}"
# git's hook runs in the new worktree, whatever project a session's CLAUDE_PROJECT_DIR names
[ "${1:-}" != checkout ] || unset CLAUDE_PROJECT_DIR
cd "${CLAUDE_PROJECT_DIR:-$script_dir/../..}" || exit 1
[ -f apm.lock.yaml ] || exit 0 # nothing pinned yet: there is nothing to install
if [ "${1:-}" = checkout ]; then
  [ -z "${CI:-}" ] && [ "${PRE_COMMIT_CHECKOUT_TYPE:-1}" = 1 ] || exit 0
  unset $(git rev-parse --local-env-vars)
fi
# Serialize concurrent installs in the same checkout (e.g. two sessions starting together) without depending on flock(1),
# which macOS lacks. The kernel releases the flock automatically when the process exits or is killed, so no stale lock.
if [ -z "${_INSTALL_PACKS_LOCKED:-}" ] && command -v python3 >/dev/null 2>&1; then
  lock_dir=$(git rev-parse --git-dir 2>/dev/null || true)
  exec python3 - "$lock_dir" "$script_path" "$@" <<'PY'
import fcntl, hashlib, os, shutil, signal, subprocess, sys, tempfile
from pathlib import Path

lock_dir, script, *args = sys.argv[1:]
if lock_dir:
    lock_path = Path(lock_dir) / "install-packs.lock"
else:
    digest = hashlib.sha256(os.path.realpath(".").encode()).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / f"install-packs-{digest}.lock"
lock_path.parent.mkdir(parents=True, exist_ok=True)
with open(lock_path, "a+") as lock_file:
    fcntl.flock(lock_file, fcntl.LOCK_EX)
    env = {**os.environ, "_INSTALL_PACKS_LOCKED": "1"}
    sh = shutil.which("sh") or "/bin/sh"
    proc = subprocess.Popen([sh, script, *args], env=env, stdin=subprocess.DEVNULL)
    signal.signal(signal.SIGTERM, lambda _s, _f: proc.terminate())
    sys.exit(proc.wait())
PY
fi
stamp=apm_modules/.installed-lock
# what an install was made from, the same line _agent_sync.sh writes
now=$(cat apm.yml apm.lock.yaml | cksum)
# apm's merged Codex files, which the lock does not list: their sum at install time tells an edit or a loss
codex_sum() (cd "$1" && cat .codex/apm-hooks.json .codex/config.toml .codex/hooks.json 2>/dev/null | cksum)
# The stamp says the lock was installed, not that the checkout still holds it: a delete or a branch switch (which can
# leave a skill folder with only its __pycache__) takes files away, and a missing hooks folder means its guards can't run.
# So every path the lock lists under deployed_files must exist; edited content is `agent:sync --frozen`'s to find.
deployed_present() {
  # one path a line from the lock's deployed_files lists: 'quoted' and folded YAML scalars are read back; a
  # "double-quoted" one (escapes) is not checked, since a path read wrong would reinstall at every session start
  awk '
    function emit(  q) {
      if (item == "") return
      q = substr(item, 1, 1)
      if (q == "\047") { item = substr(item, 2, length(item) - 2); gsub(/\047\047/, "\047", item) }
      if (q != "\"") print item
      item = ""
    }
    { sub(/\r$/, "") } # a checkout with core.autocrlf holds a CRLF lock
    /^[- ] deployed_files:/ { emit(); listing = 1; next }
    listing && /^  - / { emit(); item = substr($0, 5); next }
    listing && /^    / { sub(/^ +/, ""); item = item " " $0; next }
    { emit(); listing = 0 }
    END { emit() }
  ' apm.lock.yaml | while IFS= read -r path; do [ -e "$path" ] || exit 1; done
}
[ "$(cat "$stamp" 2>/dev/null)" = "$now" ] && deployed_present && exit 0

# The post-checkout hook (`checkout`): a new worktree has no installed skill. It copies the main checkout's installed
# trees when that one installed these very pins and still holds them unchanged, else installs. A failure prints the
# command and leaves the checkout alone. Copies, not symlinks: branches can pin different versions.
if [ "${1:-}" = checkout ]; then
  main=$(git worktree list --porcelain | sed -n '1s/^worktree //p')
  copy_from_main() {
    [ "$main" != "$(pwd -P)" ] || return 1
    cmp -s apm.yml "$main/apm.yml" && cmp -s apm.lock.yaml "$main/apm.lock.yaml" || return 1
    [ "$(cat "$main/$stamp" 2>/dev/null)" = "$now" ] || return 1
    [ "$(codex_sum "$main")" = "$(cat "$main/apm_modules/.installed-codex" 2>/dev/null)" ] || return 1
    python3 - "$main" <<'PY'
import hashlib, re, shutil, subprocess, sys
from pathlib import Path

main = Path(sys.argv[1])
# the lock lists every file a pack deployed, with its sha256 (a long path as `? path` over two lines)
listed = re.findall(r"""(?m)^ +(?:\? )?['"]?([^'"\n]*?/[^'"\n]*?)['"]?(?:\n +)?: sha256:([0-9a-f]{64})$""",
                    Path("apm.lock.yaml").read_text())
if not listed:
    sys.exit(1)
tracked = set(subprocess.run(["git", "ls-files", "-z"], capture_output=True, text=True, check=True).stdout.split("\0"))


def matches(path, digest):
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest


folders = {}
for name, digest in listed + [(n, None) for n in (".codex/apm-hooks.json", ".codex/config.toml", ".codex/hooks.json")]:
    source, target = main / name, Path(name)
    if digest is None and not source.is_file():
        continue
    if digest and not matches(source, digest):
        sys.exit(1)
    if target.exists() or target.is_symlink():
        # only what this checkout lacks; a leftover of other pins means installing
        if digest and name not in tracked and not matches(target, digest):
            sys.exit(1)
    elif not any(parent.is_symlink() for parent in target.parents):  # never write through a link
        folders.setdefault(target.parent, []).append(str(source))
made = []


def remove(paths):
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def copy(sources, target, creates):
    made.extend(creates)
    # copy-on-write where the filesystem has it: cp -c (macOS), --reflink=auto (GNU)
    for flags in (["-cR"], ["-R", "--reflink=auto"], ["-R"]):
        if subprocess.run(["cp", *flags, *sources, str(target)], capture_output=True).returncode == 0:
            return
        remove(creates)  # the next attempt would copy into what this one left
    raise OSError(f"cp failed: {target}")


try:
    for folder, sources in folders.items():
        folder.mkdir(parents=True, exist_ok=True)
        copy(sources, folder, [folder / Path(source).name for source in sources])
    # last: it holds the stamp, so an interrupted copy installs at the next session start
    modules = Path("apm_modules")
    if not modules.exists():
        copy([str(main / modules)], modules, [modules])
    elif (not (modules / ".installed-lock").is_file()
          or (modules / ".installed-lock").read_bytes() != (main / modules / ".installed-lock").read_bytes()):
        shutil.rmtree(modules)
        copy([str(main / modules)], modules, [modules])
except BaseException:
    remove(made)  # a half copy would look installed
    sys.exit(1)
PY
  }
  copy_from_main && exit 0
  mise run agent:sync -- --frozen >/dev/null 2>&1 ||
    echo "skills not installed, run this to see why - mise run agent:sync -- --frozen" >&2
  exit 0
fi
if [ -n "${APM:-}" ]; then run=$APM; elif command -v mise >/dev/null; then run="mise exec -- apm"; else run=apm; fi
log=$(mktemp)
# apm_modules/ is cache that survives a pack bump; --frozen reads its stale apm.yml instead of the lock's commit and refuses it
rm -rf apm_modules
if $run install --frozen >"$log" 2>&1; then
  mkdir -p apm_modules && echo "$now" > "$stamp" && codex_sum . > apm_modules/.installed-codex
  rm -f "$log"
  exit 0
fi
{ echo "install-packs: '$run install --frozen' failed, so this checkout has no (or stale) skills. Fix it and run: mise run agent:sync"; tail -n 20 "$log"; } | tee /dev/stderr
rm -f "$log"
exit 0
