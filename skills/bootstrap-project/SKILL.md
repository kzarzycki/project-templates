---
name: bootstrap-project
description: >
  Scaffold a brand-new project repository with sensible engineering conventions
  baked in — directory layout, git init, pinned pre-commit hooks (ruff/biome/markdownlint
  + detect-secrets + gitleaks + actionlint/zizmor + dangling-symlink check),
  CLAUDE.md, LICENSE, README, GitHub Actions CI, and a per-type toolchain — then
  make the first commit. Deterministic: a Copier template driven by scripts.
  Supports software (Python · uv/ruff/pytest, Node · npm/biome/vitest, Java ·
  Gradle/Spotless/JaCoCo), infrastructure (Terraform · TFLint), data (dbt),
  authoring (docs/markdown), and AI repos (Claude Code skills, MCP servers).
  Trigger when the user wants to START A NEW PROJECT or REPO from scratch: "new
  project", "start a new project", "scaffold a project", "bootstrap a repo", "set
  up a new python/node/java/terraform project", "create a new repo", "init a
  project", "spin up a repo", "new mcp server", "new dbt project", "new skills
  repo", "kickstart a project". Also trigger when the user names a project and a
  type and asks to begin. Do NOT trigger for changes to an EXISTING project:
  adding a file, module, function, branch, test, or feature to the current repo;
  "new branch", "new file", "new component"; configuring CI or hooks on a repo
  that already exists; or merely discussing a project. This skill creates a
  fresh repo, it does not modify one.
---

# Bootstrap Project

Creates a new repository from the Copier template that ships in this same repo
(the `templates/<project_type>/` subtree, selected by the root `copier.yml`),
applying good engineering conventions. The template is the source of truth; this
skill only recognizes intent, gathers two inputs, and runs the deterministic
script.

## Flow

1. **Gather the two required inputs.** `project_name` (kebab-case) and
   `project_type`, one of:

   | `project_type`      | For                                             |
   |---------------------|-------------------------------------------------|
   | `software/python`   | Python service / library (uv · ruff · pytest)   |
   | `software/node`     | Node / TypeScript (npm · biome · vitest)        |
   | `software/java`     | Java / JVM (Gradle · Spotless · JaCoCo)         |
   | `infra/terraform`   | Infrastructure (Terraform · TFLint)             |
   | `apple/xcode`       | Apple app (Xcode · SwiftPM · its gate script)   |
   | `data/dbt`          | dbt project (sqlfluff · dbt build/test)         |
   | `authoring/content` | docs, research, markdown (markdownlint · links) |
   | `ai/skills`         | a Claude Code skills / plugin repo              |
   | `ai/mcp`            | an MCP server (python or node toolchain)        |

   If the user gave a name and an obvious type, proceed; otherwise ask just for
   what's missing.
2. **For `ai/mcp` only, pick the toolchain.** Pass `--language python` or
   `--language node` (default python). No other type takes `--language`.
3. **Infer optionals from context — don't interrogate.** `description`,
   `license` (default none; Proprietary, MIT or Apache-2.0), `include_mise` (default true),
   `include_agent_layer` (default true with mise), `include_fnox` (default true
   with the coding-agent integration), `include_engineering_workflow` (default
   true with the coding-agent integration), `loop` (default true
   with the pack), and the runtime version
   (`python_version`/`node_version`/`java_version`/`terraform_version`) default
   sensibly — see the root `copier.yml` for the full question set. Pass an
   optional only when the user clearly wants it (e.g. "Apache licensed" →
   `license=Apache-2.0`). Author/email are resolved automatically from
   `git config`. For `apple/xcode`, `gate_script` (default `Scripts/gate.sh`)
   names the script that is the project's merge check; adopting an existing
   repo, pass its gate's path and `include_example=false`.
4. **Run the wrapper** (never re-implement scaffolding, never re-run `_tasks`):

   ```bash
   scripts/bootstrap.sh --name <project_name> --type <project_type> \
     [--dest <dir>] [--language python|node] [terraform_version=1.15.8] \
     [license=Apache-2.0] [include_mise=false]
   ```

   It calls `copier copy --trust --defaults --data ...` so nothing prompts.
   Copier's `_tasks` then run automatically: git init → install deps → install
   pre-commit hooks → first commit. On an interactive terminal it also offers
   to `gh repo create` (confirm-gated; declining leaves the local commit intact).
5. **Relay the result** — the generated path and what was created. Don't dump
   file contents.

## Generated coding-agent integration

The default scaffold includes project-owned coding agent configuration for
Claude Code and Codex, the only currently implemented and acceptance-tested
coding agents. It selects the `agent-skills/engineering` capability pack through
one APM dependency and includes an empty fnox machine-binding contract. Set
`include_engineering_workflow=false` to retain the base agent layer without the
pack.

```bash
mise install
mise run agent:sync
mise run agent:sync -- --refresh
mise run agent:sync -- --frozen
mise run agent:claude
mise run agent:codex
```

The bootstrap wrapper only renders the files. It does not install APM or fnox,
resolve a provider, install skills, or launch a coding agent. The
first default sync creates the APM lock; commit that lock with the manifest
and the deployed Claude/Codex files. `CLAUDE.md` and `AGENTS.md` are the
project's own, and nothing compiles them. The generated project owns its
instructions, skills, MCP definitions, endpoints, fnox profiles/providers, CLI
dependencies, and coding-agent-specific additions.
Native CLI authentication stays native; a working `gh auth login` does not need a
copied token.

Every project with mise gets its checks as mise tasks: `mise run check` (lint and unit tests) before a push, `mise run check:all` for every part CI runs, and `mise run check:lint` for the linters, which are the hooks in `.pre-commit-config.yaml`.
With `loop=true` the scaffold also turns the engineering loop on
and seeds `.gatekeeper.yml` (the policy), `.agents/loop.yml`, `.agents/loop.md` and `docs/coding-standards.md`
for the owner to fill in.

Set `include_agent_layer=false` to omit the coding-agent integration and all four
commands. Set `include_fnox=false` to retain APM and the commands without fnox
configuration or wrapping. Codex loads `.codex/config.toml` only for a trusted
repository; that trust decision belongs to the developer's machine, not the
scaffold.

## Notes

- Requires `copier` (`uv tool install copier`) and, for hooks, `pre-commit`
  (`uv tool install pre-commit`). The script degrades gracefully if a tool is
  missing and tells the user what to install.
- The wrapper points copier at `gh:kzarzycki/project-templates` by default, so a
  generated project records a real template ref. This alpha does not promise
  automatic update compatibility; follow the breaking-update guidance in the
  root README before using Copier update. Override the source with
  `BOOTSTRAP_TEMPLATE_SRC=<path>` to test a local checkout.
- Full template internals and the per-type file inventory live in the root
  `copier.yml` and the `templates/` tree of this repo.
