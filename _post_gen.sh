#!/usr/bin/env bash
# Post-generation tasks, run by copier from the destination dir. Idempotent:
# every step guards itself so `copier update` re-runs it harmlessly.
#   $1 = project_type (e.g. software/python)   $2 = language (python|node|"")   $3 = copy|update   $4 = default_branch (the initial branch of a fresh repo)
set -euo pipefail

project_type="${1:-}"
language="${2:-}"
operation="${3:-copy}"
default_branch="${4:-main}"
log() { printf '  → %s\n' "$1"; }

# Resolve the toolchain: fixed-language leaves imply it; ai/mcp carries $language.
case "$project_type" in
  software/python) language=python ;;
  software/node)   language=node ;;
  software/java)   language=java ;;
  ai/mcp)          ;;
  *)               language="" ;;  # copier's default answer is python even where it does not apply
esac

# 1. git init (skip if already a repo). fresh_repo distinguishes scaffolding into
#    a new dir from adopting the template onto an existing repo — the force-install
#    and auto-commit below are only safe on a repo we created. Test for .git in THIS
#    directory, not via parent traversal: when the project is generated inside an
#    existing worktree (e.g. CI into _out/), git would otherwise resolve the parent
#    repo and wrongly treat a brand-new project as an adoption.
if [ ! -e .git ]; then
  git init -q
  git branch -m "$default_branch" 2>/dev/null || true
  fresh_repo=true
  log "git initialised (branch: $default_branch)"
else
  fresh_repo=false
  log "git already initialised — adoption mode"
fi

# 1b. the engineering pack's first pin: the template names the pack with no ref, so write the newest
#     stable release tag once, here, at generation (never on update); the project owns it from then on
#     (_pack_pin.sh says how).
[ "$operation" = update ] || bash "$(dirname "$0")/_pack_pin.sh" first || true
#     renovate.json's pack preset follows the pins' release line (a `-next` pin needs renovate/next). On update
#     the tasks see the fresh render, not the project's pin, so a migration in copier.yml runs it after the merge.
[ "$operation" = update ] || bash "$(dirname "$0")/_pack_pin.sh" preset kzarzycki/agent-skills/engineering || true

# 2. pinned tools. The dependencies, the hooks (each a mise task) and the first commit
#    run through the toolchain mise pins, so install it first. Without mise, tools are
#    whatever is on PATH.
with_tools() { "$@"; }
if [ -f mise.toml ] && command -v mise >/dev/null 2>&1; then
  if mise trust -q >/dev/null 2>&1 && mise install >/dev/null 2>&1; then
    with_tools() { mise exec -- "$@"; }
    log "mise tools installed"
  else
    log "mise install failed — run 'mise install' before committing"
  fi
fi

# 3. install dependencies per pack (best-effort; never fail the scaffold), with the
#    pinned toolchain when mise installed it
case "$language" in
  python)
    if with_tools uv --version >/dev/null 2>&1; then
      with_tools uv sync >/dev/null 2>&1 && log "uv sync" || log "uv sync skipped (will run on first use)"
    fi
    ;;
  node)
    if with_tools npm --version >/dev/null 2>&1; then
      with_tools npm install >/dev/null 2>&1 && log "npm install" || log "npm install skipped"
    fi
    ;;
  java)
    # Gradle resolves on first build; nothing to pre-install here.
    log "java project — run ./gradlew build when ready"
    ;;
esac
# dbt is a uv project outside the python leaves, and still needs its lock committed: CI runs
# `uv sync --locked`, which fails without one. Only dbt: another leaf adopted onto a repo whose
# pyproject.toml belongs to Poetry or plain PEP 621 must not get a uv.lock.
if [ "$project_type" = data/dbt ] && [ -f pyproject.toml ] && [ ! -f uv.lock ] && with_tools uv --version >/dev/null 2>&1; then
  with_tools uv lock >/dev/null 2>&1 && log "uv lock" || log "uv lock skipped: run it before the first push"
fi

# 4. install pre-commit hooks on a repo we created only (skip if pre-commit absent). Force
#    (-f): a global git template that seeds .git/hooks would otherwise drop a plain
#    install into "migration mode" and abort every later commit. A repo that already
#    exists (an adoption, or any update) keeps its hooks as they are: pre-commit would
#    move each one to .legacy and chain it, and this task runs with its output hidden.
#    `mise run setup:dev` installs them when the owner chooses.
if [ "$fresh_repo" != true ]; then
  log "hooks not installed: run mise run setup:dev"
elif with_tools pre-commit --version >/dev/null 2>&1; then
  with_tools pre-commit install -f --allow-missing-config --install-hooks >/dev/null 2>&1 && log "pre-commit installed" || true
else
  log "pre-commit not found — run 'uv tool install pre-commit && pre-commit install'"
fi

# 4b. an existing repo's own PR template wins. Copier's exists check follows the filesystem, so on a
#     case-sensitive one (Linux) a tracked `pull_request_template.md` and our `PULL_REQUEST_TEMPLATE.md` sit
#     side by side, and GitHub picks one. On copy only: an update must not delete a file we wrote before.
#     ponytail: sees tracked files only; a template the repo has not committed yet is not detected (a pre-copy
#     hook that records the repo's files would also see untracked ones). On a case-insensitive filesystem (macOS)
#     `ours` and a tracked `.github/pull_request_template.md` are one file: `-ef` stops us deleting the repo's own.
if [ "$operation" = copy ] && [ "$fresh_repo" != true ]; then
  ours=.github/PULL_REQUEST_TEMPLATE.md
  if [ -f "$ours" ] && ! git ls-files --error-unmatch "$ours" >/dev/null 2>&1; then
    theirs="$(git ls-files | grep -iE '^(docs/|\.github/)?pull_request_template\.md$' | head -n 1 || true)"
    if [ -n "$theirs" ] && ! [ "$ours" -ef "$theirs" ]; then
      rm "$ours"
      log "kept the existing PR template $theirs"
    fi
  fi
fi

# 5. first commit — ONLY on a repo we created. On adoption we never auto-commit:
#    a `git add -A` here would sweep the existing repo's own files (tracked or not,
#    even when it has no commits yet) into a "scaffold" commit. Run hooks first so
#    any file they rewrite (EOF/whitespace) is normalised, then re-stage — otherwise
#    the commit aborts on a hook that "modified files".
if [ "$fresh_repo" = true ] && [ "$(git rev-list --all --count 2>/dev/null || echo 0)" -eq 0 ]; then
  git add -A
  if with_tools pre-commit --version >/dev/null 2>&1; then
    with_tools pre-commit run --all-files >/dev/null 2>&1 || true
    git add -A
  fi
  if with_tools git commit -q -m "chore: scaffold project

Co-Authored-By: Claude <noreply@anthropic.com>"; then
    log "initial commit created"
  else
    log "commit failed — files are staged, commit manually"
  fi
else
  log "adoption / existing commits — skipped initial commit"
fi

# 6. optional GitHub remote — only on an interactive TTY, only if no remote yet,
#    and only after explicit confirmation. Non-interactive runs skip silently.
if [ -t 0 ] && command -v gh >/dev/null 2>&1 && ! git remote get-url origin >/dev/null 2>&1; then
  printf '\nCreate a GitHub repo and push? [y/N] '
  read -r reply
  case "$reply" in
    [yY]*)
      gh repo create --source . --private --push && log "pushed to GitHub" \
        || log "gh repo create failed — local commit is intact"
      ;;
    *) log "skipped GitHub remote — local commit is intact" ;;
  esac
fi

printf '\n✓ Project ready.\n'
