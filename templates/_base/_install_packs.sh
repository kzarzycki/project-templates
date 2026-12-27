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
# Serialize concurrent installs in the same checkout (e.g. two sessions starting together). Prefer Python's fcntl.flock
# (macOS lacks flock(1)), falling back to flock(1) when python3 is absent, and refusing to run unlocked if neither exists.
# os.execv keeps the same PID and open flock FD directly in the shell process (no separate wrapper process), and the
# kernel releases the flock automatically when the process exits or is killed, so no stale lock.
if [ "${_INSTALL_PACKS_LOCK_PID:-}" != "$$" ]; then
  lock_dir=$(git rev-parse --git-dir 2>/dev/null || true)
  if [ -n "$lock_dir" ]; then
    lock_path="$lock_dir/install-packs.lock"
  else
    lock_key=$(pwd -P | cksum | awk '{print $1 "-" $2}')
    lock_path="${TMPDIR:-/tmp}/install-packs-$lock_key.lock"
  fi
  mkdir -p "$(dirname "$lock_path")" || exit 1
  if command -v python3 >/dev/null 2>&1; then
    exec python3 -c '
import fcntl, os, shutil, sys

lock_path, script, *args = sys.argv[1:]
fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o666)
fcntl.flock(fd, fcntl.LOCK_EX)
os.set_inheritable(fd, True)
os.environ["_INSTALL_PACKS_LOCK_PID"] = str(os.getpid())
os.environ["_INSTALL_PACKS_LOCK_FD"] = str(fd)
os.environ["_INSTALL_PACKS_LOCK_PATH"] = lock_path
sh = shutil.which("sh") or "/bin/sh"
os.execv(sh, ["sh", script, *args])
' "$lock_path" "$script_path" "$@"
  elif command -v flock >/dev/null 2>&1; then
    exec 9>>"$lock_path"
    flock 9 || exit 1
    _INSTALL_PACKS_LOCK_PID="$$"
    export _INSTALL_PACKS_LOCK_PID
  else
    echo "install-packs: cannot acquire lock (neither python3 nor flock found on PATH); refusing to modify apm_modules unlocked" >&2
    exit 1
  fi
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
# Keep the lock FD inherited by the installer child: if this shell is SIGKILLed while apm is still
# writing apm_modules/, the child holding the FD prevents another session from racing with it.
# On graceful signals, forward SIGTERM to the child and wait so the lock FD is released immediately.
child=""
cleanup_child() {
  trap - TERM INT HUP
  if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
  fi
  rm -f "$log"
  exit 143
}
trap cleanup_child TERM INT HUP
$run install --frozen >"$log" 2>&1 &
child=$!
if wait "$child"; then
  trap - TERM INT HUP
  mkdir -p apm_modules && echo "$now" > "$stamp" && codex_sum . > apm_modules/.installed-codex
  rm -f "$log"
  exit 0
fi
trap - TERM INT HUP
{ echo "install-packs: '$run install --frozen' failed, so this checkout has no (or stale) skills. Fix it and run: mise run agent:sync"; tail -n 20 "$log"; } | tee /dev/stderr
rm -f "$log"
exit 0
