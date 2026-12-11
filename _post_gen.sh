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

# copier update runs this three times: in the project, and in the two scratch folders where it renders the old and the
# new template to diff them (#265). Neither is a git repository when this runs, so on update a folder outside any git
# work tree is a scratch render. There the steps that touch git or ask a question (git init, the hooks, the first
# commit, the GitHub prompt) are skipped and nothing is printed: the update's output is about the project. The steps
# that write files still run, since copier deletes from the project each file the old render has and the new one lacks.
scratch_render=false
if [ "$operation" = update ] && ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  scratch_render=true
  exec >/dev/null 2>&1
fi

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
if [ "$scratch_render" = true ]; then
  fresh_repo=false
elif [ ! -e .git ]; then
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

# 1c. a ci.yml the template wrote before loop-checks.yml calls it from the job `loop` (_ci_caller.py says how).
python3 "$(dirname "$0")/_ci_caller.py" "$(dirname "$0")/templates/_base/_ci_loop_job.yml" || log "ci.yml not checked: python3 failed"

# 1d. the ADR seed is the first record of a project that has none (#210). copier writes it whenever the file is
#     missing, on copy and at every update, so a repo that keeps its own ADRs would get a second 0001. Take it out
#     again when another docs/adr/NNNN-*.md is there, the file is the template's text, and the repo hasn't committed it.
adr_seed=docs/adr/0001-record-architecture-decisions.md
if cmp -s "$adr_seed" "$(dirname "$0")/templates/_base/_adr_0001.md" \
  && ! git ls-files --error-unmatch -- "$adr_seed" >/dev/null 2>&1 \
  && [ -n "$(find docs/adr -name '[0-9][0-9][0-9][0-9]-*.md' ! -path "$adr_seed")" ]; then
  rm "$adr_seed"
  log "docs/adr/ holds the repo's own ADRs: no seed 0001 added"
fi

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

# 2b. the engineering pack at its pin, before the first commit (#252): with the loop on, the commit hook
#     (lint:loop-config) and the push guards run its scripts, and fail naming agent:sync where they are missing.
#     Best-effort, as the steps around it: offline it says what to run. Never on update, where the project
#     re-vendors itself (lint:pack-lock holds a raised pin until it has).
if [ "$operation" != update ] && [ -f apm.yml ] && command -v mise >/dev/null 2>&1 \
  && grep -q '^\[tasks\."agent:sync"\]' mise.toml 2>/dev/null; then
  if mise run --quiet agent:sync >/dev/null 2>&1; then
    log "engineering pack vendored (mise run agent:sync)"
  else
    log "mise run agent:sync failed (offline?): run it before the first commit; the loop's hooks need the pack"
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
if [ "$scratch_render" = true ]; then
  :
elif [ "$fresh_repo" != true ]; then
  log "hooks not installed: run mise run setup:dev"
elif with_tools pre-commit --version >/dev/null 2>&1; then
  with_tools pre-commit install -f --allow-missing-config --install-hooks >/dev/null 2>&1 && log "pre-commit installed" || true
else
  log "pre-commit not found — run 'uv tool install pre-commit && pre-commit install'"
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
if [ "$scratch_render" != true ] && [ -t 0 ] && command -v gh >/dev/null 2>&1 && ! git remote get-url origin >/dev/null 2>&1; then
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
