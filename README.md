# project-templates

One Copier template that scaffolds a new repository of **any kind** — software,
data, docs, or AI — on one shared engineering base: git, pinned pre-commit hooks
(incl. secret scanning + actionlint/zizmor), CI, conventions, `CLAUDE.md`, and a
per-type toolchain. Plus the `bootstrap-project` Claude Code skill that drives it.

This repo is two things at once, read by two consumers that never collide:

- a **Copier template** — `copier copy gh:your-org/project-templates <dest>`
  renders the selected `project_type` subtree under `templates/`.
- a **Claude Code plugin** — `.claude-plugin/` + `skills/bootstrap-project/`,
  loaded via the agent-skills marketplace. Copier never sees `skills/`.

## Use it directly

```bash
uv tool install copier pre-commit
curl -fsSLO https://raw.githubusercontent.com/kzarzycki/project-templates/main/new.sh
sh new.sh my-tool --trust --data project_name=my-tool --data project_type=software/python
```

`new.sh` asks "stable or dev?" (default stable), finds the newest tag of that line and runs
`copier copy --vcs-ref <tag>` with it. `--stable` or `--dev` skips the question, for scripts and agents.
Every other argument goes to `copier copy`. Copier picks the tag before it reads `copier.yml`, so a template
question cannot choose it, which is why the choice lives in a script.

- **stable** (`vX.Y.Z`): a dev tag that rendered and passed every toolchain's checks. The scheduled
  `promote.yml` run tags it, nothing by hand.
  Before a promotion, run the generated workflows on GitHub ([docs/releasing.md](docs/releasing.md)).
- **dev** (`vX.Y.0-dev.N`): every green `main`, tagged by `release-next.yml`.

Plain `copier copy` renders the newest stable tag, so it works without the script:

```bash
copier copy --trust gh:kzarzycki/project-templates my-tool \
  --data project_name=my-tool --data project_type=software/python
```

`project_type` is one of:

| `project_type`      | For                                                   |
|---------------------|-------------------------------------------------------|
| `software/python`   | Python service / library (uv · ruff · pytest)         |
| `software/node`     | Node / TypeScript (npm · biome · vitest)              |
| `software/java`     | Java / JVM (Gradle · Spotless · JaCoCo)               |
| `infra/terraform`   | Infrastructure (Terraform · TFLint)                    |
| `apple/xcode`       | Apple app (Xcode · SwiftPM · its own gate script)     |
| `data/dbt`          | dbt project (sqlfluff · dbt build/test)               |
| `authoring/content` | docs, research, markdown (markdownlint · link-check)  |
| `ai/skills`         | a Claude Code skills / plugin repo                    |
| `ai/mcp`            | an MCP server — python or node toolchain (parametric) |

See `copier.yml` for every question. Post-generation (`_post_gen.sh`) runs git
init, installs deps, installs hooks, and makes the first commit. In a repo that already exists (adopting the
template, or any `copier update`) it installs no hooks and leaves the repo's own as they are; run
`mise run setup:dev` to install them.

## The checks: `mise run check`

Linters are pre-commit hooks, with mise or without. `.pre-commit-config.yaml` is
the one list of them, and pre-commit does what a linter needs around it: it picks
the files, installs the tool at the hook's `rev:` and runs it on a commit's staged
files or, with `--all-files`, on the repo.

- A linter that ships a hook runs from its own repo: the `pre-commit-hooks` checks,
  gitleaks, detect-secrets, actionlint, zizmor, the Conventional Commit check and
  markdownlint. `mise run deps:renovate` moves each `rev:`.
- A linter the project's lock file pins (ruff, biome, spotless) is a `repo: local`
  hook that runs the locked version, so the hook, an editor and `uv run ruff` agree.
  Without mise ruff comes from its own hook repo.
- The project's own checks are `repo: local` hooks too: a tracked `.env`, broken
  symlinks and, with mise, [ghalint](https://github.com/suzuki-shunsuke/ghalint) (it ships no hook)
  and the pre-push checks. Among ghalint's policies, `job_timeout_minutes_is_required`
  ([012](https://github.com/suzuki-shunsuke/ghalint/blob/main/docs/policies/012.md))
  fails a job with no `timeout-minutes`, so a hung job stops at its limit and
  not at GitHub's 6 hours.
- To leave a file out of a hook, add it to that hook's `exclude`: `check-json`
  already leaves out `.jsonc`, and the rewriting hooks the folders APM manages.
- The gitleaks hook scans the files it is given (`scripts/gitleaks-files`), where
  gitleaks' own entry reads staged changes only and so finds nothing in CI.

With `include_mise=true` every check is reached through a mise task:

- `check:lint` (aliases `lint`, `fmt`) runs every pre-commit hook on the whole
  repo, then each `lint:` task. A fixer rewrites the files and fails the run when
  it changed one. One hook alone: `pre-commit run <hook> --all-files`.
- A `lint:` task is a check that is not about a list of files: `lint:commit-msg`
  (the branch's commit messages, or the PR title, below), `lint:pack-lock`, `lint:loop-config`, and a
  type's own `lint:tsc` or `lint:terraform-validate`. A project adds its own the same way.
- On a squash-merged PR the title is the message that lands, so CI passes it as `PR_TITLE` and
  `lint:commit-msg` checks it instead of the branch's commits: a bad commit already pushed needs no
  force push, and fixing a bad title re-runs CI (`ci.yml` listens to `edited`; an update adds it only
  to an unchanged `types:` line, so add it by hand otherwise). CI does this for PRs into the default
  branch of a repo with the loop's ruleset file, and elsewhere only in a repository that allows neither merge commits nor rebase
  merges. By default GitHub titles a one-commit PR's squash with the commit's subject, not the PR
  title: `setup:github` sets the squash title to the PR title; without it, set
  Settings → General → "Default commit message" to the pull request title.
- The rendered CI also has a `lint` job (the check `loop / lint`, which `setup:github` requires
  under the name `ci.yml` gives it) that runs `check:lint` on every PR push (and each queue entry) with
  no tests and no build, whatever the project does to the rest of its gate, such
  as gating only in the merge queue. It sets `LINT_BASE` to the change's base, so
  `check:lint` runs the hooks only on the files changed since the merge base, and on the
  whole repo when the base can't be resolved. `check:lint` has no path filter in
  `.github/check-paths.yml`. Cost: about 1 minute (0.5 to 2) per push. The hooks'
  tools are cached per `.pre-commit-config.yaml`; the first run after a change to that file
  builds gitleaks and actionlint from source, which adds some minutes.
- `check:unit` runs the tests through `scripts/gate-slot`, which holds one of the
  host's `GATE_SLOTS` (default 1) so parallel agents' gates queue instead of
  overloading one machine, and exports `GATE_JOBS` (the free cores; every core under `CI=true`; a value the caller set is kept) for a
  parallel runner (`pytest -n "$GATE_JOBS"`). Under a run that already holds a
  slot and names it in `LOOP_GATE_SLOT_HELD`, as the loop's `local-ci` and
  `land` do and `gate-slot` itself does, it takes none, so a gate never waits on
  its own parent. The content template's `check:unit`, a link check bound by the network rather than the host, runs without one. It runs them with diff coverage against `origin/$BASE_REF`
  (default: the `default_branch` answer, `main` unless you set it) once that branch exists. `test:fast` (alias `test`),
  `test:unit` and `test:changed` (the pre-push hook) run the tests alone.
- `check:secrets` scans the branch's commits with gitleaks.
- `check` runs `check:lint` and `check:unit`; `check:all` runs every `check:`
  part.
- `setup:dev` (alias `bootstrap`) installs the dependencies and the git hooks.

A task's `run` is one command or a few lines. A longer program is a script in `scripts/` (`Scripts/` in an Apple
project), which `copier update` keeps current: `agent-sync` (`agent:sync`), `agent_intake.py` (`agent:intake`),
`pack_lock.py` (`lint:pack-lock`) and `ci_parts.py` (`ci:parts`).

Generated CI runs the same tasks. A `plan` job runs `mise run ci:parts`, which
lists the `check:` parts (all but `check:all`) this change needs. It lists the
changed files with `git diff --name-only <base>...HEAD`: the base is a PR's
base branch, a push's previous commit or a queue entry's base commit. A part
named in `.github/check-paths.yml` runs only when a changed file matches its
filter, and a part the file does not name always runs. With no base to compare
with (a new branch's first push, a commit the checkout lacks, or `BASE_REF`
unset when run locally) every part runs. A matrix job named after each part runs
`mise run <part>`. These jobs (`plan`, the parts, `lint` and the aggregate `check`) are in
`.github/workflows/loop-checks.yml`, which `copier update` keeps current. `ci.yml` is the repo's
own (a seed, below) and calls them from one job, `loop`, so GitHub names their checks
`loop / check`, `loop / lint` and `loop / check:unit`. `mise run setup:github` reads `ci.yml` when it
applies the ruleset and requires the checks as `ci.yml` posts them. GitHub names a job's check after the job's
`name:`, or its key when it has none, so the checks are `<name or key> / check` and `<name or key> / lint` for
each job that calls `loop-checks.yml`, or the bare `check` and `lint` of the repo's own jobs when no job calls
it. A caller whose `name:` is an expression (`${{ ... }}`) stops the task before it writes anything, since only
the runner knows that name. It prints the names it required and why, so a mismatch shows when the ruleset is applied
and not when the first PR waits for a check that never comes.

With the engineering loop on, a PR or a push to the default branch runs narrowed when
`.gatekeeper.yml` sets `checks.changed`: an `affected` job runs the pack's `approvals.py affected-tests` in place of
the parts, against `HEAD^1` on a PR (the first parent of the merge commit
`actions/checkout` makes, so the default branch as it is now) and against the push's previous
commit on the default branch. A new project has no such line, so its CI runs the parts as
above. A merge queue entry and the nightly (a `schedule` trigger) always run
the parts; a red nightly runs the pack's `nightly.py red`, which opens one issue
naming the merges since the last green nightly.

A filter is a part's name over a list of globs: `**` matches across folders,
`*` within one folder, and a glob starting with `!` excludes. A file counts for
the part when it matches one of its globs and none of its `!` globs:

```yaml
"check:unit":
  - "**"
  - "!**/*.md"
  - "!docs/**"
  - "!LICENSE"
```

`ci:parts` reads the file without a YAML library, so it takes the forms above:
a part key over a block list, or a one-line flow list (`"check:unit": ["src/**"]`).
Any other line, an anchor or a multi-line value for example, fails the `plan`
job with the line's number, rather than skipping a part on a misread filter.

The rendered filters give the test part everything but prose
in this way, so a file nobody listed still runs the tests. `check:lint` and
`check:secrets` have no filter: they run on every change, since a README is
where a pasted key lands. A content project's `check:unit` has none either,
since its link check reads every Markdown file.

A version-only edit of a build file is no change. `pyproject.toml`
(`project.version`), `uv.lock` (the `version` of the project's own packages,
whose `source` is `editable` or `virtual`), `package.json` (`version`) and
`package-lock.json` (the top-level `version` and `packages[""].version`) drop
out of the changed files when, parsed at the merge base and at the head, they
differ only in those keys. A file missing on either side, one that fails to
parse, or a change to any other key counts as changed. So a release bump with
its changelog runs only `check:lint` and `check:secrets`.

In a mise monorepo root, which names its own tasks `//:<task>`,
the parts are the root's own `check:` tasks. The aggregate `check` job passes only when the plan and every
part passed, and names a failed part with the command that reruns it. A project
adds a check as a `check:<name>` task in `mise.toml`; CI picks it up with no
workflow change. Without mise, CI keeps its per-step gate and remote-pinned
hooks.

## Coding-agent integration

With `include_mise=true` and `include_agent_layer=true` (both defaults), every
project gets project-owned coding agent configuration. The
`include_engineering_workflow=true` default adds one dependency on the
`agent-skills/engineering` capability pack; set it to false for the base
agent-layer scaffold only.

```bash
mise install
mise run agent:sync
mise run agent:sync -- --refresh
mise run agent:sync -- --frozen
mise run agent:claude
mise run agent:codex
mise run check
```

The old names `agent-sync`, `agent-claude` and `agent-codex` still run, as
aliases.

The first default sync creates `apm.lock.yaml`, installs the selected skills
for both supported coding-agent targets, and audits the result. Commit the
manifest, the lock and the deployed Claude/Codex files. Later default
syncs converge against that lock. Use `--refresh` to seek compatible dependency
updates. `--frozen` installs exactly what the lock records and fails if that
changes the lock or a deployed file under `.agents`, `.claude` or `.codex`. Without the pack there is no
dependency and no lock, so it has nothing to check and passes. A dependency
with no committed lock fails it. The generated CI doesn't run it. Add it to a
CI step to catch a deployed file that drifted from the lock.

`apm.yml` is the single source of configured APM targets: `claude`, `codex`
and `antigravity` (APM's name for Antigravity, `agy`, which it rejects). Claude
Code and Codex are the only coding agents currently implemented and
acceptance-tested. GitHub Copilot and Cursor are planned integrations, not
supported coding agents.

To add another coding-agent integration:

1. Add its APM mapping to `apm.yml`.
2. Add native-output validation for its generated files.
3. Add an optional launcher only when the product has a stable CLI.
4. Add an acceptance fixture for its generated configuration.
5. Add product-specific setup docs.

The template supplies the APM contract and task names. Instructions,
skills, concrete MCP servers, CLI dependencies, endpoints, and coding-agent-specific
additions are project-owned. `include_fnox=true` adds an empty
`fnox.toml` for machine bindings; the project chooses its profiles and providers.
Native CLI credentials such as `gh auth login` remain in the CLI credential
store.

### Instructions and skills are committed files

The people of the repo own the root instructions and edit skills directly.
Nobody there has to know APM: the skills and `AGENTS.md` are ordinary committed
files.

- `AGENTS.md` is the project's one instructions file, which Codex and
  Antigravity read, and `CLAUDE.md` is `@AGENTS.md` alone, since Claude Code
  stops reading `AGENTS.md` by itself once a `CLAUDE.md` exists. Copier writes
  both at generation; `copier update` merges a template change into them like
  into any other file, so the project's own lines stay, and a file the project
  deleted stays deleted. Nothing compiles instructions: there is no
  `.apm/instructions` and no `apm compile`.
- A developer's own instructions go in `CLAUDE.local.md` or `AGENTS.local.md`,
  which `.gitignore` lists.
- The pack's skills are committed under `.claude/skills/` and `.agents/skills/`;
  only `apm_modules/` is ignored. `apm.lock.yaml` records each deployed file's
  hash.
- The skill list is the project's. `apm install <source>#<ref> --skill <name>`
  writes the pin as `skills:` under the dependency in `apm.yml` (it also
  rewrites the entry's `git:` to the short form); editing that list works too.
  `agent:sync` installs from it, and the install removes a skill dropped from
  it. `apm prune` removes a dropped package from `apm_modules/`.

#### Installed skills (`skills: installed`)

The copier question `skills` defaults to `installed`. A project that answered it
keeps its answer, and `copier update` records `committed` for one that never did,
so an update removes no tracked file. With `installed` the repo commits `apm.yml` and `apm.lock.yaml`
and none of the deployed trees: `.gitignore` lists `.agents/skills/`,
`.claude/skills/`, `.claude/hooks/` and `.codex/`, and the lock's
`resolved_commit` pins each pack. A pack bump shows as a lock diff, not
hundreds of vendored files.

- `.claude/settings.json` and `.claude/apm-hooks.json` stay committed. apm merges
  the packs' hooks into the first and tracks them in the second; without both
  it adds those hooks again on every install. Commit them after the first
  `mise run agent:sync`.
- A SessionStart hook in `.claude/settings.json` runs `.agents/scripts/install-packs.sh`,
  which runs `apm install --frozen` when `apm.lock.yaml` differs from the last
  install or a file it deployed is gone, and prints the error into the session
  when the install fails. It is
  committed because a pack can't ship it: the pack isn't there before the
  install. Claude Code on the web runs it too.
- A new worktree gets the packs by itself: a `post-checkout` hook runs
  `.agents/scripts/install-packs.sh checkout` when a branch checkout has no installed skill. It copies the main
  checkout's installed trees (copy-on-write where the filesystem has it) when that checkout installed the same
  `apm.yml` and `apm.lock.yaml`, else runs `mise run agent:sync -- --frozen`, and only prints the command if that fails. A project generated earlier installs the hook with
  `mise run setup:dev` after `copier update`. Projects without `.pre-commit-config.yaml` do not get this `post-checkout` hook (their packs still install at session start).
- Codex cloud has no SessionStart hook: add `apm install --frozen` to the
  environment's setup script in the Codex UI.
- `loop-ci.yml`, `loop-checks.yml` and `issue-lint.yml` install the packs before
  each job that runs a pack script; `approvals.yml` installs them through
  `.agents/scripts/gate-judge.sh`. The pack repo is public, so no token is needed.
- `apm.yml` and `apm.lock.yaml` stay out of `risk.levels` rows' `when.paths`, as in every project:
  a pin change runs through the `pack-bump` lane. That lane's rules, not this
  list, decide how a bump is reviewed.
- `agent:sync` no longer refuses on an edited skill file (there is no committed
  copy to protect; it still refuses while `.agent-intake` holds a pending edit), and `agent:sync -- --frozen` with `apm audit --ci` is the
  drift check. Switch an existing project with `copier update -d skills=installed`, then
  `git rm -r --cached` the trees.

#### Committed skills (`skills: committed`)

Anyone may edit a synced skill file and commit it. A plain `apm install` would
silently put the pack's copy back, so `mise run agent:sync` refuses (exit 1)
while a deployed file differs from the pack's copy, naming each file and
`mise run agent:intake`. An edit is a file whose sha256 differs from the hash
`apm.lock.yaml` records, so it shows whatever `apm.yml` says, and a lock that
records no hash for a deployed file makes both tasks fail rather than pass. The
APM maintainer then runs:

```bash
mise run agent:intake               # one patch per edited file, listed
mise run agent:intake -- --refresh  # take the newer compatible pack first
```

`agent:intake` writes each edit as a patch from the pack's copy to the committed
file under `.agent-intake/` (gitignored) and exits 1 while any patch is left.
The pack's copy is what an install would deploy from the lock, installed into a
scratch directory so the tree keeps its edits. Each patch ends one of two ways:

- Port it into the pack and release it, then run `agent:intake -- --refresh`.
  It takes the newer compatible pack; an edited file the release now matches
  resolves itself and its patch goes. Any other edited file is put back and its
  patch stays, now against the new release. That holds for a file or a whole
  skill the release removes: its patch is against `/dev/null`, and a deletion
  you made resolves.
- Drop it: delete the patch, and the next `agent:sync` restores the pack's
  copy. A file the pack no longer ships is removed instead, with its skill
  directory once empty. APM itself keeps an edited file it no longer deploys.
  Sync removes the file only while it still holds the bytes intake took in, so
  an edit made after intake ran makes sync refuse and name the file; run intake
  again. It removes only a file inside a skill directory the lock deploys
  (`.claude/skills/<skill>/`, `.agents/skills/<skill>/`), reached through no
  symlink. Any other path in `.agent-intake/intaken` makes sync refuse, name it
  and remove nothing.

`.agent-intake/` goes once a sync succeeds, audit included, so a failed sync
keeps it.

A minor pack bump goes the same way: edit the ref in `apm.yml` (a caret on 0.x,
`^0.17.0`, excludes 0.18.0), then run `mise run agent:intake -- --refresh`.
Plain `agent:intake` cannot install the old release once the ref is ahead of
the lock and says so.

`--refresh` writes each edited file's bytes to `.agent-intake/saved.json`
before `apm update` runs, and the hash of what the update deployed once it
finishes. A failed update puts the edits back. After an interrupted one,
`agent:sync` refuses and the next `agent:intake` puts back each edit whose file
still holds what the update deployed. Any other file may hold a newer edit, so
it is left as is, the saved edit goes to `.agent-intake/<path>.saved`, and
intake exits 1 until you keep one: move the `.saved` file over the original (or
port it into the pack first), or delete it to keep the current file. A saved
deletion is an empty `.saved` marker: delete both the file and the marker to
keep the deletion.

Copier does not install APM or fnox, contact a secret provider, install coding
agent configuration, or launch a coding agent. `mise install` installs the
pinned tools after generation. Use `include_agent_layer=false` to omit the
coding-agent integration or `include_fnox=false` to keep APM and the launch tasks
without fnox wrapping. Codex loads the generated `.codex/config.toml` only after
the repository is trusted; the trust decision is machine state and is not
committed to the repo.

## Engineering loop

With the pack on, the question `loop` (default yes) turns on the pack's
`engineering-loop` skill. It is one answer in the project's one `.copier-answers.yml`:
`copier update -d loop=false` turns the loop off and removes its files and lines,
`copier update -d loop=true` turns it back on, and either keeps your own edits to the
template's other files. The loop's files live once, in `templates/_loop/`, and each
template links to them; a loop-off project has no loop, gatekeeper or approvals file
or text. The loop turns itself on with one line, under the title of `AGENTS.md`, word for word the line the pack's
`engineering-loop` `SKILL.md` gives: before any change, read `CLAUDE.local.md` and `AGENTS.local.md` if they exist,
and unless `workflow.enabled: false` is set in `.agents/loop.local.yml`, load the `engineering-loop` skill. A developer who works without the
loop sets `workflow.enabled: false` in that gitignored file, and the agent doesn't load the skill; where
`.gatekeeper.yml` keeps `required` on under `loop`, their PR still needs the loop's approvals to merge. The generated
`README.md` says the same in its `## Engineering loop` section. A loop-off project has neither the line nor the
section. `README.md` is a seed, which no update merges into, so after every update a migration (`_loop_docs.py`)
adds the section when the loop line arrives with that update (the committed `AGENTS.md` lacks it: an update from
before the line moved there, or turning the loop on) and the file has no such heading, and removes it when the loop
is off and it is there as the template renders it. A section the project deleted or reworded, and an adopted repo's
own README, stay as they are. Apart from that line and that
section, the loop adds its own files and edits no shared one:
`.gatekeeper.yml`, `.agents/loop.yml`, `.agents/loop.md`, `docs/coding-standards.md`,
`.mise/conf.d/loop.toml` (its mise tasks, including `ci:narrowed`),
in a Python project `scripts/affected_tests.py` (the pytest selector `test:affected` runs; it reads
`build_inputs` and `non_product` from `.gatekeeper.yml`'s `select:` and `test_roots` and `sweeps` from
`[tool.affected_tests]` in `pyproject.toml`, and its docstring has every rule),
`.github/workflows/loop-ci.yml` (the narrowed run, the nightly and the `loop-check`
required check, which the loop's ruleset lists), the approvals workflows and the
ruleset. CI's own `plan` job calls a `ci:narrowed` task when the project has one. A project that
answered `engineering_loop` before keeps that answer as `loop` with one plain `copier update`;
the update adds `loop-ci.yml` and `.mise/conf.d/loop.toml`, and the
ruleset gains `loop-check` (run `mise run setup:github` to apply it). The loop can be turned on only in
a project made from this template. The loop reads this project's
facts from five seeds, each the project's own once written (`_skip_if_exists`), and needs the engineering pack at
`engineering-v0.37.123-dev` or later, the template's floor (below):

- `.gatekeeper.yml`: the policy, pure YAML, which the pack's gatekeeper reads from the base branch: the spec
  policy, `checks` (the merge check `checks.full`, `mise run check:all`, and in the Python, Node, Java and MCP
  projects with CI the narrowed `checks.changed`), the risk rule, the skill for each stage the project changes,
  `land`, which names GitHub's merge queue when you asked for one, `select.unkeyed`, the checks whose pass is never
  reused, empty until the project has one that reads outside the tree, and `tracker`: the components, extra labels
  and categories, renames and the board's name for each loop column. The Node, Java and Xcode
  seeds also hold a commented `land.head_proof` with the stack's `test_paths`: uncomment it once the project has
  end-to-end tests, and a product change needs one to merge (the pack at `engineering-v0.37.186-dev` or later);
- `.agents/loop.yml`: the loop's operational config (backend, agents, placement, cloud worker), every key a
  commented example, so the pack's defaults apply; one checkout's own values go in the gitignored
  `.agents/loop.local.yml`; its `workflow.max_passes` is the verifier-round budget (`engineering-v0.37.118-dev` moved it
  out of `.gatekeeper.yml`'s `loop.cap`, which the gatekeeper no longer counts);
- `.agents/guards.yml`: the branch globs the pack's guards leave alone (`ignore_branches`, moved here from
  `.agents/loop.yml`'s `loop.ignore_branches`);
- `.agents/loop.md`: in prose the owner, proof on a branch, acceptance references,
  why a person must approve, the project's risk criteria, how a finding is
  judged in use, the worktree command, the ledger path, any extra verifier
  checklist and what never reaches GitHub; no script reads a setting from it;
- `docs/coding-standards.md`: domain facts only.

`lint:loop-config`, a pre-commit hook on `.gatekeeper.yml`, `.agents/loop.yml` and `.agents/loop.local.yml` and a
`lint:` task `mise run check` runs, is the pack's `loop_config.py check`: it refuses a key or a value the pack
doesn't know. In a repo with `.gatekeeper.yml`, the push guards (`push_merge_guard`, `hold_guard`) and
`lint:loop-config` fail naming `mise run agent:sync` when the pack's script is missing, instead of passing unseen
(#246); without `.gatekeeper.yml` they stay quiet.

`mise run loop:approvals <point> [pr]` (alias `gate`) checks the proof each loop
step leaves on GitHub, with the pack's `approvals.py`. The gates are the merge
approval: the verifier's verdict is a review on the PR, and a PR whose proofs
hold needs no person's label. Only people approve: `.gatekeeper.yml` is the
owner's standing policy, and a high-risk PR, one with `risk:high` or matching the `risk` rule, waits for the
owner's `approved:merge` label; a push removes it. The seed's rule is
`verifier: true`, which holds when the verifier's pass on the head says
anything but `Risk: low`, plus the paths no check can settle: `.github/**`,
`CODEOWNERS`, `.gatekeeper.yml`, `.agents/loop.yml` and `.agents/loop.md`. `always: true` asks for the label on
every merge. The `approval_friction` question sets which specs the policy approves
in a new `.gatekeeper.yml`: `low` (the default, `spec.auto: true`: every spec but
one a `spec: approval` level's `when` rule holds or one from an account without
write access, while a risk label holds the merge instead), `routine` (`bug`,
`follow-up`, `sub-issue`) or `manual` (no `spec.auto`). `copier update` keeps an
existing `.gatekeeper.yml`, so change it there by hand. `.agents/loop.md`
§ Approvals explains three settings that change this: `spec.auto`, a `signoff` section and `require_trail: false` under `land`. The
`.github/workflows/approvals.yml` workflow posts the merge result as the
`loop:approvals` commit status on the PR head: pending while it waits for CI's
`loop / check` or a label a rule asks for, failure when a proof is missing, success once every proof
holds. It reruns when a label or the PR body changes and when CI completes. It
only posts the status and never merges, so its job reads `contents` and writes
only statuses, issues (`risk:high`) and pull requests (removing `approved:merge`
on a push); `actions: read` lets it read each check run's workflow (without it
GitHub refuses the merge check's query). With `merge_queue=true` it also posts
success on a merge-queue commit, since a PR is queued only once its status was
green. GitHub's free plan has no protection for private repos, so there the
status is only a mark (pending while it waits, red on a missing proof), not a
block: it catches a forgotten step, not a deliberate one.

The Approvals workflow runs the default branch's code, so a change to how the gate
is installed or configured is first tried on the next PR. Two jobs of `loop-ci.yml`
(with `include_ci`) try it earlier; both run `.agents/scripts/gate-check.sh`, and
both act only on a change to `.github/workflows/`, `.gatekeeper.yml`,
`.agents/loop.*`, `.gitignore`, `apm.yml`, `apm.lock.yaml`, `mise.toml`,
`.mise/conf.d/`, `.agents/scripts/`, `.agents/skills/`, `.claude/settings.json`, `.claude/apm-hooks.json` or
`.codex/hooks.json`. The `rehearsal` job, part of `loop-check`, clones the PR's
merge result as the default branch, installs and judges the PR there with
`.agents/scripts/gate-judge.sh` (which `ci:approvals` calls too), and fails when the
gate can't judge: drift, an unreadable policy, no gatekeeper, a crash. A missing
proof or a wait is a decision, and passes. The `canary` job does the same to one
open PR after the push, and a red run names the commits of the push that changed
that setup, the candidates to revert (a failed PR lookup says so instead). A
push that rewrote the branch is always judged, and a red run then names the two
tips and says to restore what the push dropped, not what to revert. Both tokens only
read, so neither writes a label, comment or status. One known false red: while the
judged PR's issue carries an `approved:spec` or `approved:plan` label with no
record yet, the gatekeeper tries to write that record and the refused write reads
as "could not judge". The red run says so: wait for the Approvals run, which
records it, then re-run the job (kzarzycki/agent-skills#5114). A canary red for
this reason says to revert only if it stays red after that.

The template ships no `CODEOWNERS`. GitHub asks code owners to review every
PR that opens or leaves draft, and the loop can land dozens a day with no other
engineer, so each request is a notification nobody needs to act on. Keep paths
to a team with a push ruleset (a `file_path_restriction` rule with the team as
its bypass) instead, and ask someone for a review by name when it needs one.

`mise run loop:land <pr>` is the one way an agent lands a PR. It runs the pack's
`approvals.py land` (engineering-v0.26.1 and later), the batch land: under a lock,
it gates every landable PR, the named one included, as one batch on their
combined tree, then merges each through GitHub, pinned to its head. It exits 0
once the PR merged, 1 on a missing proof (the PR is left untouched) and 3 while
it waits, for a pending check or for another land holding the lock: run it
again, or pass `--wait` to return only once the PR merges or needs someone. It
runs as you, so a merge it makes starts the default branch's push workflows. Where the default branch
requires GitHub's merge queue, it takes no lock and runs no gate: it enqueues
each landable PR, pinned to its head, and the queue's `merge_group` CI run gates
and merges it.

By default the default branch lands through `loop:land`'s batch, not a merge queue. Generated CI skips
draft PRs (marking one ready starts it) and runs on every push to the default branch, each in
its own run, so a red default branch points at one merge; a push compares changed lines
against the commit before it. `default_branch` (default `main`) names the branch PRs merge into: CI's
push trigger, the diff base of the checks and the loop's rules probe all use it. A repo whose default
branch is `dev` answers `dev` once and `copier update` keeps it. In a dev/main repo the loop works on
`dev` only, and `main` keeps the repo's own rules; a `dev` to `main` PR still runs CI, which has no
branch filter on `pull_request`. A push whose commit already has a passing
`merge_group` run of the same workflow runs no part, since the merge queue lands
exactly the commit it tested; the plan job looks that run up with `actions: read`,
and on any lookup failure the path filters decide, as on any other push. With the loop on, `.github/rulesets/loop-merge-queue.json` is
the `loop-merge-queue` ruleset on the default branch: changes only through a squashed PR with
every review thread resolved, no bypass, and four required names: CI's
`loop / check` and `loop / lint` (as `ci.yml` names them, above), `loop-ci.yml`'s `loop-check` and the `loop:approvals` status. Those two
names need the pack's gatekeeper at gatekeeper-v0.36.10-next or newer (the engineering pack's
engineering-v0.36.10-next): an older one reads `loop / check` as three checks, `loop`, `/` and `check`, waits
for checks that never report, and `loop:approvals` never completes. Its name stays `loop-merge-queue`,
since `setup:github` finds its ruleset by that name, and a rename would leave the
old one, queue included, in place. `merge_queue` defaults to false; answering
true adds GitHub's merge queue (squash, all-green grouping) to the ruleset and a
`merge_group` trigger to CI and the approvals relay, and the pack's `land` then
lands through the queue; GitHub offers merge queues only on organization-owned
repos. `mise run setup:github` creates that ruleset on GitHub, or updates it if
one with that name exists, and sets the repository's `delete_branch_on_merge`
to true, so a merged PR's branch is deleted, and `squash_merge_commit_title` to
`PR_TITLE`; it leaves `allow_auto_merge` as it
is, since `land` does not use it. It never reads or changes another ruleset:
GitHub applies every active ruleset on a branch, so the repo's own rules on the default branch
keep applying alongside it. The task prints the setting's previous value and the
`gh api -X PATCH` command that restores it. `mise run setup:github --revert`
deletes the `loop-merge-queue` ruleset, found by name; when it is already gone,
there is nothing to do. If GitHub rejects the ruleset, the task stops before it
changes the settings. A private repo on GitHub Free has no rulesets: the task
first reads the rules on the default branch, and when GitHub answers that read with its 403
naming the plan (the probe `land` uses), it skips the ruleset, sets squash-only merges (`allow_merge_commit` and
`allow_rebase_merge` false, `allow_squash_merge` true),
`delete_branch_on_merge` and `squash_merge_commit_title`, prints their restore command and that GitHub enforces
nothing on the default branch, so `loop:land`'s proofs are the only gate. Any other error on
that read stops the task before a write.
Last, it runs the pack's `labels.py`, the labels' one definition: renames in
place first (`bug`, `enhancement`, `chore` and `documentation` to their `kind:`
names, and `tracker.renames` in `.gatekeeper.yml`), so every issue
keeps its label, then creates the loop's labels (states, `kind:`, sizes) and an
`area:` label for each component the tracker lists, and deletes an unlisted
label only once nothing carries it. `mise run setup:github --dry-run` prints that
plan and writes nothing to GitHub: no ruleset, settings or labels.

`github_repository` (`owner/name`, default empty) names the project's own
repository: every job of the generated workflows then runs only there, so a fork
or mirror with Actions on runs no CI and posts no `loop:approvals` status. Empty
renders the workflows without the guard.

A project without CI, for example a private repo with GitHub Actions off or one
whose own workflows only release, answers `include_ci=false`. It then gets no CI
workflow and no `.github/check-paths.yml`, and no `ci:parts` or `ci:check` task;
no workflow but `approvals.yml` and `approvals_relay.yml` are written, so the repo's own workflows stay as
they are. The ruleset requires only `loop:approvals`, so the merge approval asks for no green `loop / check`, and
the seeded `.gatekeeper.yml` sets no CI key: the pack has none (#242). Its proof instead is
`uv run .agents/skills/gatekeeper/scripts/gatekeeper.py record checks <pr>`, run
on a clean checkout at the PR's head commit. It runs `mise run check:all` there and,
when the check passes without changing the tree, posts `Local check passed` with
that head on the PR. So anything the project's CI enforced has to be in
`mise run check:all` too, or it stops being enforced.
The approvals workflow then reruns on that comment instead of on CI's completion,
so `loop:approvals` turns green with no other event.

The approvals workflow holds a write token, so it only runs the default branch's copy of itself and
checks out the default branch on every trigger. `pull_request` would run the PR's own copy, so it uses
`pull_request_target`. A review (and, with `merge_queue=true`, a merge-queue entry) has no
such form, so the token-less `approvals_relay.yml` catches it and its completion starts the
approvals run.

## Use it via Claude

Ask Claude to "start a new python project called my-tool" — the
`bootstrap-project` skill gathers name + type and runs the same copier call
non-interactively.

## Update an existing project

This template is alpha, and coding-agent updates can be breaking. Projects with
legacy `shared_apm` or `toolkit_stack` answers are not automatically compatible.
Before running Copier update, choose explicit `include_agent_layer`,
`include_engineering_workflow`, and `include_fnox` values, then resolve or
replace old coding agent files that conflict with the new scaffold.

Review the resulting diff before accepting it. The template does not include a
migration layer for legacy coding-agent configuration.

Until a release newer than v0.8.0 is tagged, reaching anything after v0.8.0,
the `apple/xcode` project type included, needs `--vcs-ref main` (or a commit
SHA) on `copier update`. Without it, Copier
targets the newest tag, v0.8.0:

- A project at v0.8.0 stays there.
- A project generated from a later commit records a version like
  `0.8.0.post4.dev0+92bf097`, newer than v0.8.0. Copier refuses the downgrade
  and exits 1 ("You are downgrading from 0.8.0.post4.dev0+92bf097 to 0.8.0.
  Downgrades are not supported.").

Updating to v0.4.0 asks `engineering_loop`, adds `mise run check` and the CI
gate that calls it, and, with the loop on, the loop line and the `docs/agents/`
skeletons, the `gate` task, its pre-push hook and its workflow.

Updating to v0.4.1 replaces the PR template with the `pr` skill's Summary,
Evidence and Merge Danger when the engineering pack is on, and moves the pack to
`^0.9.0`. A repo that edited its PR template resolves that file once.

Updating to v0.5.0, with mise on:

- Splits `check` into `lint:<tool>` tasks and `check:` parts. `check`,
  `check:all`, `check:lint`, `check:unit`, `check:secrets`, `check:agents`,
  `test:fast`, `test:unit`, `test:changed`, `ci:parts`, `setup:dev`, and with
  the loop on `loop:approvals` and `setup:github`, are the new names. The old
  names (`lint`, `fmt`, `test`, `bootstrap`, `gate`, `merge-queue`,
  `agent-sync`, `agent-claude`, `agent-codex`) still run, as aliases.
- Rewrites `.pre-commit-config.yaml` to local hooks that call
  `mise run lint:<tool> --`, and moves every hook tool's version into
  `mise.toml`. The `.env` check becomes `lint:env`; pre-push runs
  `test:changed` and `check:secrets`.
- Replaces the CI job with the `plan`, part matrix and `check` jobs, and adds
  `.github/check-paths.yml`.
- With the loop on, replaces `.github/workflows/gate.yml` with
  `approvals.yml`. The ruleset now requires `check` and `loop:approvals`:
  delete `gate.yml`, then run `mise run setup:github` to update the ruleset and
  turn on `delete_branch_on_merge`.
- Moves the pack to `^0.12.0` and gitignores `.worktrees/`.

A repo that edited `mise.toml`, its hooks or its CI resolves those files once:
a custom check becomes a `check:<name>` task.

Updating to v0.6.0 moves the pack to `^0.13.1`. With the loop on:

- Adds `mise run loop:land <pr>`, and the approvals workflow turns on auto-merge
  for a ready PR whose proofs hold; its job now needs `contents: write`.
- The gates become the merge approval: `approved:merge` is needed only where a
  `merge:` rule in `docs/agents/loop.md` § Approvals asks. A new project's seed
  asks for it on CI, hook, task, pack and loop-file paths; an existing
  `loop.md` has no rule, so add one, or `- merge: always` to keep a label on
  every merge.
- The verifier's verdict is a PR review; a verdict comment no longer counts.
- The ruleset requires every review thread resolved: run
  `mise run setup:github` to update it.
- The approvals workflow can run with a GitHub App's token, so the merges it
  makes start the default branch's push workflows: set `APPROVALS_APP_CLIENT_ID` and
  `APPROVALS_APP_PRIVATE_KEY` (Engineering loop). Without them it runs with
  `GITHUB_TOKEN`, as before.
- The approvals job also gets `actions: read`: the pack reads each check run's
  workflow, which GitHub refuses without it ("Resource not accessible by
  integration").

Updating to v0.7.0 moves the pack to `^0.15.0`. With the loop on:

- Only people approve: an agent no longer records a spec or merge approval.
  The seed's § Approvals gets `- spec: auto unless risk`,
  `- merge: auto unless risk` and a `risk:` rule; an existing `loop.md` keeps
  its lines, a `merge:` condition read as a `risk:` rule, so add the two policy
  lines to let the policy approve bugs, follow-ups and stories of an approved epic.
- The approvals job gets `issues: write` (and the App `permission-issues:
  write`), so the gate can add `risk:high` to a PR it finds high risk. A repo
  using an App raises the App's Issues permission to write and accepts it on the
  installation first, or the token step fails and `loop:approvals` never posts.
- An optional `cap: <n>` line in loop.md changes the verifier's pass cap.

Updating to v0.8.0 moves the pack to `^0.16.0`. With the loop on:

- `mise run setup:github` ends by syncing the labels with the pack's
  `labels.py`, and takes `--dry-run`, which prints the label plan and writes
  nothing.
- `docs/agents/issue-tracker.md` lists components as `area:<name>` labels, a new
  project's seeded with its leaf's parts plus `area:tooling` and `area:docs`,
  and gets an optional § Renamed labels. An existing tracker keeps its lines:
  write each component as a bullet with its name in backticks, a bare name
  being read as `area:<name>`, and each extra category the same way as
  `kind:<name>`.
- Run the sync once: `mise run agent:sync` for the 0.16.0 pack, then
  `mise run setup:github --dry-run`, read the plan, and `mise run setup:github`.
  Renames happen in place, so issues keep their labels, and a label still on an
  issue is never deleted.

Updating to the next release moves APM to 0.33.0: run `mise install`, then
`mise run agent:sync`, and commit what it changes. (That release also asked
`agent_layer_mode`; the question is gone again, see the note on `compiled` below.)

The next release asks `github_repository` (default empty, which changes
nothing). Answer `owner/name` to run the workflows only in that repository.

The next release asks `merge_queue` (default true) with the loop on. A
user-owned repo, where GitHub rejected the ruleset's merge queue and
`setup:github` stopped before any change, answers false and runs
`mise run setup:github` again. With the default the ruleset is byte-identical.

On the next release, a private repo on GitHub Free, where `setup:github` stopped
at the ruleset's 403, runs `mise run setup:github` again: it now sets
squash-only merges and head branch deletion and syncs the labels.

On the next release, with the loop on and no approvals App configured, the approvals
workflow posts `loop:approvals` and stops: it no longer turns auto-merge on with
`GITHUB_TOKEN`, whose merge-queue entry got no CI. `mise run loop:land <pr>` lands the PR.

Updating to the next release asks `include_ci` (default true; with it true
nothing changes). Answering false, with the loop on:

- Copier no longer writes `.github/workflows/ci.yml` or
  `.github/check-paths.yml`, and `mise.toml` loses `ci:parts` and `ci:check`.
  An update doesn't delete the files an earlier version wrote: delete them by
  hand. Every other workflow is left as it is.
- The approvals workflow reruns on a PR comment whose first line is
  `Local check passed` (the record `approvals.py local-ci` posts) instead of on
  CI's completion.
- The ruleset requires only `loop:approvals`: run `mise run setup:github` to
  update it.
- An existing `docs/agents/loop.md` is the project's and keeps its lines: add
  the line `CI: none` to it.

Without mise, CI's `uv sync` becomes `uv sync --locked`, so a stale `uv.lock`
fails CI there too. A new project gets its `uv.lock` at generation; an existing
repo without mise that has none (dbt) runs `uv lock` and commits it before
updating.

Updating to the next release adds the `apple/xcode` project type and its
`gate_script` question; other project types render as before.

Updating to the next release moves the pack to `^0.18.0`; run
`mise run agent:sync` and commit what it changes. A new project's seeds
explain pack 0.18.0's lines without switching any on, so it behaves as before.
An existing project's `docs/agents/*.md` are its own and keep their lines, so
it adds what it wants by hand:

- loop.md § Approvals: `- spec: auto` in place of `- spec: auto unless risk`
  to approve every spec by policy except one a `risk:` rule holds;
  `- signoff: <condition>` lines for changes the owner signs off in use; and
  the line `Opt-out: allowed` to let a developer whose personal instructions
  set `workflow.enabled: false` work outside the loop.
- issue-tracker.md: a `## Board` section naming the board's column for each
  loop column, such as ``- `Build` is `In progress` ``, when the board's
  names differ from the loop's.
- `CLAUDE.md` is the project's too: add the opt-out clause to its loop line
  by hand.

Updating to the next release sets `indent_size = 4` for `*.swift` in
`.editorconfig`, since Xcode honours the file and would otherwise indent Swift
by 2. An `apple/xcode` project's `.pre-commit-config.yaml` loses its trailing
blank line, which failed its own `lint:eof`. Copier keeps a deleted file
deleted on update, so a project that deleted either file to work around this
copies it back from a fresh render.

Updating to the next release seeds `docs/agents/gatekeeper.md` (`_skip_if_exists`, so
a project that has one keeps it). Move the `## Settings` block of the project's `loop.md` there under
`## Policy`, add `land` (`queue: github` with a merge queue) and `select.unkeyed`, and delete the block from
`loop.md`: the gatekeeper refuses a project with both. Needs gatekeeper 0.1.9 (`engineering-v0.35.7`).

Updating to the next release moves the pack to the exact tag
`engineering-v0.23.2`, which Renovate moves on from there (below): run
`mise run agent:intake -- --refresh`, then `agent:sync`, and commit what they
change. It replaces `.github/dependabot.yml` with `renovate.json`.

Updating to the next release deletes `CODEOWNERS`, even one the project
edited: Copier removes a file the template stopped shipping without comparing
its content. To keep your own, restore it from git in the update commit
(`git checkout HEAD -- CODEOWNERS`).

Updating to the next release moves the pack to `engineering-v0.25.0`. Since
0.24.0 its `approvals.py`, `labels.py` and `board.py` read loop.md's and
issue-tracker.md's settings from a YAML block under `## Settings` and refuse a
file still on the line form (kzarzycki/agent-skills#344, #352). An older
reader finds no lines in the block and runs with no settings, so move both
files in the same commit as the pack, after `mise run agent:sync`. 0.24.1 puts
a `__pycache__` file in each skill's `scripts/`, so a project that ignores
cache folders writes `__pycache__/` with the slash, as the python leaves'
`.gitignore` does. 0.25.0 replaces `post_demo.sh` with `demo.sh`, so a
project task calling `post_demo.sh` moves to `demo.sh`. The pack's 0.24.0 changelog maps every old line to its key:

- loop.md: a `## Settings` heading with a `yaml` block in place of the
  `- spec:`, `- merge:` and `- risk:` lines, as a fresh render writes it.
  `spec: auto unless risk` becomes `spec:` `auto:` with `bug`, `follow-up` and
  `sub-issue`; `merge: auto unless risk` goes; `CI: none`, `cap: <n>` and
  `Opt-out: allowed` become `ci: false`, `cap: <n>` and `required: false` under
  `loop:`; § Practice's lines become `practice:` keys (`spec: brainstorming`);
  each `risk:`, `plan:` and `signoff:` condition becomes that section's
  `paths` and `labels`, one per line, `component billing` written
  `area:billing` and `size:L or larger` `size:L` and `size:XL`. A fresh
  render's rule is `verifier: true` with `.github/**`, `CODEOWNERS` and
  `docs/agents/loop.md`: the verifier now judges a change to `mise.toml`,
  `.pre-commit-config.yaml`, `apm.yml` or the rest of `docs/agents/`, so keep
  those paths if the owner should still see each one.
- issue-tracker.md: a `## Settings` block in place of § Components, § Extra
  labels, § Extra categories, § Renamed labels and § Board: `components:`,
  `labels:`, `categories:`, `renames:` (`frontend: area:web`) and `board:`
  (`Build: In progress`), each item `name: text`. § Never on GitHub stays
  prose.
- The loop line in `CLAUDE.md` names `required: false` instead of
  `Opt-out: allowed`; edit it by hand.
- The tasks call the scripts with `uv run`, which installs their PyYAML, and
  the approvals workflow installs `uv` through mise.

Updating to the next release moves the pack to `engineering-v0.26.1`, whose
`approvals.py land` gates every landable PR as one batch under a lock and refuses
a base whose rules require GitHub's merge queue (kzarzycki/agent-skills#653).
So `merge_queue` now defaults to false: an organization repo that took the old
default answers false (or keeps `true` and lands outside `loop:land`), then runs
`mise run setup:github` to drop the queue from the `loop-merge-queue` ruleset.
The approvals workflow never merges any more: its optional GitHub App token
(`APPROVALS_APP_CLIENT_ID`, `APPROVALS_APP_PRIVATE_KEY`) goes, and its job's
`contents` permission drops to `read`, so delete the variable, the secret and
the App if nothing else uses them. `setup:github` no longer turns on
`allow_auto_merge`, and its `merge-queue` alias goes: run `mise run setup:github`.

A project that keeps `merge_queue: true` and updates from a release before
v0.13.0 lands the update in two PRs. The update PR can't pass the queue on its
own:

- On a queue entry, GitHub runs the PR's copy of `approvals.yml`, and that copy
  no longer listens to `merge_group`. The token-less `approvals_relay.yml`
  takes queue entries instead.
- The relay's completion runs main's old copy, because a `workflow_run`
  trigger always runs the default branch's file. That old copy acts only on
  CI's `pull_request` runs.
- So nothing posts `loop:approvals` on the queue's commit, and the queue drops
  the entry when its timeout runs out.

The way through:

1. The update PR makes three edits to the new
   `.github/workflows/approvals.yml`. On its queue entry, this copy checks out
   main and runs main's old `ci:approvals`, which posts success on the queue's
   commit.
   - Under `on:`, add `merge_group:`.
   - In the `concurrency` group and in the job's `if:`, put
     `github.event_name == 'merge_group' ||` before
     `(github.event_name == 'pull_request_target'`.
   - Set `QUEUE_HEAD` to
     `${{ github.event.workflow_run.head_sha || github.event.merge_group.head_sha }}`.
2. Once the update PR lands, the next PR removes the three edits, so the file
   matches a fresh render. The removal is required: while main's copy listens
   to `merge_group`, every queue entry runs the PR's own copy with a write
   token, so a PR could edit that copy to post its own green status. Its queue
   entry goes through the relay to main's copy.

Updating to the next release moves the pack to `engineering-v0.27.0`. On a base
whose ruleset has a `merge_queue` rule, its `land` enqueues each landable PR,
pinned to its head, and the queue's CI run gates it; on any other base it lands
the batch as before (kzarzycki/agent-skills#1114). Its gatekeeper is
`scripts/gatekeeper.py`; `approvals.py` stays for one release line as a shim
that runs the same verbs, so the `loop:` tasks need no edit.

Updating to the next release brings the path filters in
`.github/check-paths.yml`, and CI's `plan` job matches them itself, without
`dorny/paths-filter` and its `pull-requests: read` permission. If you edited the
file, `copier update` shows a conflict: keep your entries, which work as before
(the same globs, plus `!` to exclude) when written as block lists or one-line
flow lists; `ci:parts` names any other line it can't read. Your build files get the version-only rule
with no edit. Filters now apply on every event CI runs on, so a push to the default branch or
a queue entry also skips a part whose files nothing touched.

Updating to the next release writes the loop's ruleset to
`.github/rulesets/loop-merge-queue.json` instead of `.github/rulesets/main.json`, so
adopting the loop no longer replaces a repo's own `main.json`. Copier removes the old
loop-written `main.json` and adds the new file; a `main.json` that is not the loop's
(it doesn't name `loop-merge-queue`) is set aside during the update and put back.
Run `mise run setup:github` afterwards: it applies the new file to the ruleset of the
same name, so nothing changes on GitHub.

Updating to the next release removes `agent_layer_mode` and its `compiled` layer,
the old default: every project keeps its instructions by hand, as `vendored` did
(see Instructions and skills are committed files). A project that answered
`compiled` updates without a question, and Copier drops the answer.

- `AGENTS.md` conflicts, and the project's rules need a move: see
  [Updating a project that was compiled](#updating-a-project-that-was-compiled).
- `check:agents` goes. `agent:sync` runs `apm prune` in place of
  `apm compile`, and first `agent:intake -- --check`, which refuses while a
  committed skill file differs from the pack's copy; `.agent-intake/` is
  gitignored. Run `mise run agent:sync` and commit the result.

Updating to the next release makes the files listed under Adopt (below) seeds, and moves CI's merge
checks to `.github/workflows/loop-checks.yml`. `ci.yml` is now a seed, so the update itself leaves it.
The post-generation task then replaces the template's old jobs in it (`plan`, `part`, `lint`, `check`)
with the job `loop` and keeps the repo's other lines, but only when nothing of the repo's would be lost or broken:

- Those jobs must be exactly what the template wrote. An edit inside them, such as a tuned `timeout-minutes`,
  would be dropped, and jobs from a release before v0.15.0 differ from the current ones. A changed action
  version (Renovate's) still counts as the template's.
- No other job's `needs:` may name one of them, since after the move it would need a job that no longer
  exists and GitHub would run nothing of `ci.yml`. The task errs toward the note: any mention of `plan`,
  `part`, `lint` or `check` in a `needs:` value, in any YAML form, counts.

Otherwise `ci.yml` stays as it is and the task prints a note. Its own jobs keep posting the bare `check` and
`lint`, and `setup:github` requires those names, since it reads them from `ci.yml`. To take the template's
merge checks, make the change by hand: put the job `loop` from `templates/_base/_ci_loop_job.yml` in place of
the four jobs, move your edits in them to `loop-checks.yml` (it merges, so they survive later updates), and
change a `needs:` on them to `loop`. The new `ci.yml` posts `loop / check` and `loop / lint`, which the ruleset
on GitHub does not require yet, so run `mise run setup:github` from that branch before merging it. Another
open PR then needs a rebase onto the change to report the new names. `pyproject.toml` keeps its
`[tool.ruff]` settings; replace them with `extend = ".config/ruff-base.toml"` to take the template's.

Updating to the next release after v0.18.0 makes `AGENTS.md` the one instructions file: it takes what
`CLAUDE.md` held, and `CLAUDE.md` becomes `@AGENTS.md` alone. With the loop on, `AGENTS.md` gains the loop line
under its title and `docs/agents/loop.md` drops its copy: `docs/agents/*.md` and `README.md` are seeds no merge
reaches, so the update's `_loop_docs.py` migration replaces loop.md's old loop rule with the seed's new opening
sentence and adds README's `## Engineering loop` section (when README has no such heading), each only where the file
holds the template's own text (a reworded rule stays, and the update prints a line saying so: remove it by hand). `.gitignore`
gains `CLAUDE.local.md` and `AGENTS.local.md`, and `apm.yml` the `antigravity` target. A `CLAUDE.md` the project never edited updates
cleanly. A line the project added to `CLAUDE.md` is still there after the update, but Codex doesn't read it:
the whole file conflicts, its `before updating` side your old `CLAUDE.md` and its `after updating` side
`@AGENTS.md`. Move your lines to the end of `AGENTS.md` and take the template's `CLAUDE.md`:

```bash
git show HEAD:CLAUDE.md | grep -vxF -f AGENTS.md >> AGENTS.md
git checkout --theirs -- CLAUDE.md
```

The `grep` keeps each line of your old `CLAUDE.md` that `AGENTS.md` doesn't already have: your own lines, and a
template line the release reworded, which you delete. Read the end of `AGENTS.md`, then `git add -A` and commit.

`claude-cloud:setup` now runs `.agents/skills/omnigent-agents/scripts/claude_cloud.py` (the old
`orchestrating-agents` path is only a fallback for a pack from before the split). The pack's environment registry key
`fnox` was renamed `secret` in `.claude/claude-cloud-environment.json`; migrate with
`sed -i 's/"fnox"/"secret"/' .claude/claude-cloud-environment.json`.

Updating to the next release after v0.20.0 moves the loop to the files the engineering pack reads from
`engineering-v0.37.45-dev` on (#252): `docs/agents/` becomes `.gatekeeper.yml` (the policy, its check commands under
`checks:` and the tracker under `tracker:`), `.agents/loop.yml` (the operational config), `.agents/loop.md` (the
prose) and `docs/coding-standards.md`, and `.claude/claude-cloud-setup.sh` (or the older name the pack read,
`.claude/cloud-setup.sh`, which a project wrote itself) becomes `.agents/scripts/cloud-setup.sh`.
The update converts what the project wrote, with `_yaml_layout.py`, a migration that runs before the merge, since the
merge deletes the old files, filled-in seeds included: every setting keeps its value at the key the pack reads
(`loop.gate`, `gate_steps`, `machine_exit` and `required_checks` under `checks:`; `Affected tests:`, `Test report:`,
`Gate base:`, `Gate cost:` and the other setting lines of `loop.md` under `checks:` or in `.agents/loop.yml`;
`merge: owner` as `approval`; a glob naming a moved file names its new path too), a key the pack removed is dropped and
named in one line, all prose and domain facts move, and the cloud setup script keeps the project's edits. What still
holds the template's own text gives way to the new seed. After the merge, an old file it converted that the merge
left (one the old template never rendered, such as a hand-added `docs/agents/gatekeeper.md` or
`.claude/cloud-setup.sh`) is deleted and named; other files under `docs/agents/` stay. The issue forms' component and
category dropdowns list the converted `tracker.components` and `tracker.categories`. The update doesn't rewrite free
text: it prints one list of the files that still name an old `docs/agents/` file or an old setup name, and of the
sections it carried into `.agents/loop.md` that name a dropped key or an old setting line, for you to reword. The
update stops, changing nothing, where a value can't be converted, an old file and its new destination both hold the
project's own content, or both old setup names hold the project's edits, and says which and why: fix that file,
commit, and update again. It also raises a pack pin below the floor, `engineering-v0.37.123-dev`, to it, in one line: the new files work with no older pack. Then run
`mise run agent:sync` and commit what it changes; until you do, `lint:pack-lock` (in `mise run check:lint`, so CI's
required lint job and the local-ci gate) fails. Read the converted `.gatekeeper.yml` before merging this update:
until the update's PR merges, the pack's default policy, not the converted file, decides how that PR merges. The
conversion is temporary (#253 removes it once adopters have updated).

The release `engineering-v0.37.118-dev` renames keys in the pack's own files (kzarzycki/agent-skills#4753, #4755, #4756,
#4832; its `MIGRATING.md` has every row): `.gatekeeper.yml`'s `checks.gate`, `checks.affected`, `bot`, `targets` and
`levels` and `risk`'s lists become `checks.full`, `checks.changed`, `bot_lanes`, `branches` and `risk.levels`; `loop.cap`
becomes `workflow.max_passes` in `.agents/loop.yml`, and `loop.ignore_branches` becomes `ignore_branches` in
`.agents/guards.yml`. Your seeds are your own, so the update leaves them and `lint:loop-config` refuses an old key,
naming its replacement: convert them with `MIGRATING.md` before the pack moves to the floor. The `docs/agents/`
conversion above still writes the keys of the release before this one (a follow-up moves it), so a project converting
from `docs/agents/` converts those keys the same way.

An update past `v0.31.0-dev.4` moves the programs of `agent:sync`, `agent:intake`, `lint:pack-lock` and `ci:parts` out
of `mise.toml` into `scripts/` (`agent-sync`, `agent_intake.py`, `pack_lock.py`, `ci_parts.py`). The tasks keep their
names, flags and output. A project that edited one of those `run` strings gets a conflict there: move the edit to the script.

The same update makes pre-commit the owner of the linters. With mise on, `.pre-commit-config.yaml` called one
`lint:<tool>` task per linter; now it names each linter's own hook, and those tasks, their tool pins in `mise.toml` and
`scripts/files-or-repo` are gone. `check:lint` stays the entry point and CI's check names stay as they are.

- A project with its own hooks in `.pre-commit-config.yaml` may get a conflict there: take the template's list and add yours.
- A `lint:` task of the project's own still runs in `check:lint`. If it calls `files-or-repo`, the update keeps that script and
  says so; a hook with `files` and `exclude` does the same job.
- `LINT_JSON_SKIP` is no longer read: move its pattern to the `exclude` of the hook `check-json`. The update names
  each file that sets it or that calls a `lint:` task that is gone.
- `APM_MANAGED` is no longer set: a fixer task of yours that skips it needs it under `[env]` again. The update says so.
- Renovate now bumps the hooks' `rev:` lines too. A loop project's `.gatekeeper.yml` is its own, so add
  `.pre-commit-config.yaml` to `bot_lanes.renovate.paths` there by hand.
- Run `mise run setup:dev` once: it installs the hooks' tools. Building gitleaks and actionlint takes some minutes the
  first time and nothing after that.
- The hooks also check more than before when mise is off: the secret scan, the merge-conflict and the 1 MB checks now read the
  whole repo in CI, where they passed unread.

Updating to v0.10.0 moved the pack to `^0.21.0` (a caret on 0.x:
`^0.18.0` never takes 0.19.0, nor `^0.20.0` 0.21.0); run
`mise run agent:intake -- --refresh`, then `agent:sync`, and commit what they
change. 0.19.0 adds the optional `chief-of-staff` skill, and since 0.18.3
`engineering-loop` links to `orchestrating-agents`. A project whose `apm.yml`
lists its skills by name adds `orchestrating-agents`, and `chief-of-staff` if it
wants one; the rendered `apm.yml` lists none and so deploys both. In 0.20.0 a
chief of staff follows its leads through Omnigent session subscriptions, which
need an Omnigent build that has them; on an older build, `start --top-level`
prints `not subscribed` and that lead is followed with `watch`. 0.21.0 archives
a finished sub-agent and needs an Omnigent build with kzarzycki/omnigent 4dd0af32;
on an older build, archiving a sub-agent stops its parent too.

### Updating a project that was compiled

A project made with `agent_layer_mode=compiled` (the default up to `v0.16.0-dev.2`) kept its rules in
`.apm/instructions/*.instructions.md`. `mise run agent:sync` deployed each rule twice:

- `apm install` wrote it to `.claude/rules/<name>.md`, for Claude Code.
- `apm compile` wrote it into a generated `AGENTS.md`, for Codex, under a `## Files matching <glob>` heading. A
  rule for every file (`applyTo: "**"`) went into the root `AGENTS.md`. A rule scoped to a path went into an
  `AGENTS.md` in a folder it covers: `applyTo: "src/**"` into `src/demo/AGENTS.md` in a fresh Python project,
  `applyTo: "tests/**"` into `tests/AGENTS.md`. Each generated file starts with the lines `# AGENTS.md`,
  `<!-- Generated by APM CLI ... -->` and `<!-- Build ID: ... -->`.

`CLAUDE.md` never held the rules. The first update past compiled mode changes that:

- The root `AGENTS.md` conflicts. The old template rendered none, since it was the compile's output; the new one
  renders it as the project's instructions (what `CLAUDE.md` held, with the loop line under the title when the
  loop is on). Both sides added the file, so Copier puts markers around all of it: `before updating` is the
  compiled rules, `after updating` is the template's text. `CLAUDE.md` merges to `@AGENTS.md` without a conflict
  unless the project edited it (then resolve it as the update notes above say), and the nested `AGENTS.md` files
  stay as they are.
- `.apm/instructions` stays: the update puts the folder back as the project last committed it, your own files
  included. But nothing compiles it any more. Left there, `agent:sync` deploys each file to
  `.claude/rules/<name>.md` for the `claude` target only: Codex gets no rule, and none reaches `CLAUDE.md` or
  `AGENTS.md`.

So the rules move to the end of `AGENTS.md`, which Claude Code reads through `CLAUDE.md`'s `@AGENTS.md`: the
root `AGENTS.md` becomes the template's text with the compiled rules added at its end. Take the
rules from the compiled files rather than from `.apm/instructions`: together they hold every rule with its scope
as a heading, and also any line the project added to them by hand. That line needs nothing else: moving it into
an instruction file would no longer get it to Codex. The compiled files are what the last `agent:sync` wrote, so
if `mise run check:agents` fails before the update, run `mise run agent:sync` and commit first.

```bash
copier update --defaults --trust --conflict inline --vcs-ref <tag>
git checkout --theirs -- AGENTS.md
git show HEAD:AGENTS.md | grep -v -e '^# AGENTS.md$' -e '^<!-- Generated by APM CLI' -e '^<!-- Build ID' >> AGENTS.md
git grep -lz '^<!-- Generated by APM CLI' -- '*/AGENTS.md' | while IFS= read -r -d '' f; do printf '\n## Rules for files in `%s/`\n' "${f%/AGENTS.md}"; grep -v -e '^# AGENTS.md$' -e '^<!-- Generated by APM CLI' -e '^<!-- Build ID' "$f"; done >> AGENTS.md
git grep -lz '^<!-- Generated by APM CLI' -- '*/AGENTS.md' | xargs -0 -r git rm -q
git rm -rq .apm/instructions
mise run agent:sync
```

- `git checkout --theirs` takes the template's `AGENTS.md`. If you already resolved and staged `AGENTS.md`, it
  takes what you staged.
- `HEAD:AGENTS.md` is the compiled root file: Copier updates only a clean tree and doesn't commit, so `HEAD`
  still holds it, whether or not the conflict is resolved yet. The `grep` drops its three generated header
  lines, and the rest goes to the end of `AGENTS.md`.
- The loop over `git grep` adds each generated nested `AGENTS.md` under a heading that names its folder, and
  `git rm` deletes those files. A nested `AGENTS.md` without the generated line is the project's own and stays.
  `-z` and `-d ''` pass each path as git stores it, so a folder name with a space or a non-ASCII letter works.
- A project last synced with an `apm` older than 0.33.0 may also hold nested `CLAUDE.md` files that `apm compile`
  wrote; nothing writes them any more, so move what they say into `AGENTS.md` and delete them too.
- With `.apm/instructions` gone, `agent:sync` removes the `.claude/rules/` files it deployed from them and their
  entries in `apm.lock.yaml`, so Claude Code doesn't read each rule twice.

Read the end of `AGENTS.md` before the commit, and delete what the template's seeds put there:

- `project.instructions.md` repeats the project's name and description.
- `loop.instructions.md`, with the loop on, is the old wording of the loop rule (`opt_out: true`); the template
  now keeps the current one as the loop line under `AGENTS.md`'s title.
- Reword a `Files matching` heading if you like; it keeps each rule's scope.

The added block sits at the end of `AGENTS.md`, so a later template change to the file's last lines conflicts
with it; resolve that like any other conflict. Then:

```bash
git grep -n -e '^<<<<<<< ' -e '^>>>>>>> '
git add -A
git commit -m "chore: update to <tag>; the compiled rules move into AGENTS.md"
```

`git grep` prints nothing (and exits 1) once no marker is left. From then on both files merge on update like any
other ([`tests/test_compiled_update.py`](tests/test_compiled_update.py) runs these steps).

### Following the next stream

Every green push to `main` gets a tag `v<next minor>.0-dev.<N>` (for example `v0.15.0-dev.3`), cut by
[`release-next.yml`](.github/workflows/release-next.yml) after CI passes. A project that wants the template's
changes before a stable release pins one:

```bash
copier update -g -r v0.15.0-dev.3
```

`copier update -g` with no `-r` moves to the newest dev tag.

- `-g` (`--prereleases`) is needed because a plain `copier update` skips pre-release tags; a project that
  never passes it stays on the newest stable tag.
- The name is `-dev.N` and not `-next` because Copier reads tags as PEP 440: it rejects `v0.15.0-next`
  ("version from template not detected") and accepts `-dev.N`.
- A dev tag sorts below its stable release, so the migrations (versions 0.14.x) stay in range and a project
  moves from `v0.15.0-dev.3` to `v0.15.0` as an ordinary update.
- The scheduled `promote.yml` tags the newest dev tag as its stable release once every toolchain renders and passes
  its checks from it; nothing is tagged by hand.

## Dependency updates: Renovate

With mise, a project gets `renovate.json` and `mise run deps:renovate`, which runs the
Renovate CLI (free, AGPL-3.0) on the repo with the developer's own `gh` login (scopes
`repo` and `workflow`), so it needs no org admin: its PRs are the developer's, and a PR a
user token opens starts CI. With the agent layer, the project also gets
`.github/workflows/renovate.yml`, which runs the same task weekly in the repo's own Actions
(below). Updates fall in two classes:

- **verify** (label `verify`, draft, no automerge): the template (Renovate's `copier`
  manager, which trusts the template's tasks, one PR a night since copier refuses a tree
  another manager already changed), `mise.toml` tool updates (including the `github:microsoft/apm`
  tool pin in its own `apm tool` group, which runs `agent:sync --refresh` and keeps tool review
  separate from pack pins), core runtime and security-sensitive packages, 0.x minors, and
  every non-pack major update. An agent reviews each before `loop:land`.
- **agent packages** (ready PR, no `verify`, automerge when the loop gate is on): `apm.yml`
  pack pins (`<package>-vX.Y.Z` tags, including 0.x minors and majors) open one PR a night on
  `renovate/agent-packages`, carrying the lock and agent files that `agent:sync --refresh`
  writes, and land through `.gatekeeper.yml`'s `renovate-pack-bump` lane (`verifier: tag-pin`,
  `waive: [evidence]`) once CI and the tag-pin proof pass.
- **routine**: third-party patch and minor updates of libraries and actions, one group a week
  after 3 days, with auto-merge on when the loop gate is on; `.gatekeeper.yml`'s `renovate`
  lane keeps `verifier: required` so a cross-family verifier reviews each PR before landing.

Renovate is the one scheduled source of template updates.
`.github/workflows/copier-update.yml` ([below](#manual-copier-update-workflow)) runs only by hand,
so it opens no duplicate PR. A project that no Renovate run serves gets no scheduled template update.

Mend's hosted Renovate does not fit: its free tier runs no scripts and no
`postUpgradeTasks`, so template and pack updates would fail or leave the lock stale.

### The pack's version and release line (agent layer)

The template states one version of the engineering pack, its floor: `engineering-v0.37.123-dev`
(`FLOOR` in `_pack_pin.sh`), the oldest release that ships `gatekeeper`'s stdlib pre-push guards and reads the files it renders (`.gatekeeper.yml`,
`.agents/loop.yml`). Above the floor, both choices are the project's:

- **The version.** `apm.yml` names the pack as `kzarzycki/agent-skills/engineering`, and apm
  resolves a dependency with no `ref:` to the pack's default branch. So the setup step
  (`_post_gen.sh`, `_pack_pin.sh first`) writes the newest stable `engineering-vX.Y.Z` tag at or
  above the floor under it once, at generation, found with `git ls-remote --tags` on the pack's repo (a `-dev`
  or `-next` tag never counts), else the floor itself, offline too. From then on the ref is the project's
  line in `apm.yml`; Renovate moves it, and so can you. `copier update` raises a release pin below the floor to it
  (`_pack_pin.sh floor`), in one line, and leaves a newer pin alone. A pin with no `ref:`, or a `^X.Y.Z`/`~X.Y.Z`
  range, is judged by the release `apm.lock.yaml` resolved it to (with no lock entry, a range by its own version, and
  a ref-less line stays: apm installs the default branch); below the floor, it gets an exact pin at the floor. The
  sibling packs (`gatekeeper`, `loop`, `gatekeeper-hooks`, any `kzarzycki/agent-skills/*` line; an old `engineering-hooks` pin is renamed to `gatekeeper-hooks`) move to the
  engineering pin's release under their own name (`gatekeeper-vX.Y.Z`), or to the floor's when that pin is not an
  exact release; a sibling pinned newer stays. Pins inside merge conflict markers are raised on each side and the
  markers kept, for you to resolve. A branch or a commit stays, with a line naming it. Each raise prints one line, and
  `lint:pack-lock` then fails until `mise run agent:sync` has re-vendored the pack. The lint accepts a range pin
  whose locked release satisfies it, as npm reads `^` and `~`.
- **The release line.** `renovate.json` extends the pack's preset,
  `github>kzarzycki/agent-skills//renovate/stable`, which holds the manager that finds the pin and
  follows stable tags only. To follow the `-dev` tags too, change that one line to
  `.../renovate/dev` (`.../renovate/next`, its old name from when the dev tags ended in `-next`,
  still works). A `-dev` ref in `apm.yml` moves the line to `renovate/dev` for you at generation
  and at each `copier update` (`_pack_pin.sh preset`), and a `-next` ref to `renovate/next`, since
  the stable preset matches neither and Renovate would never propose their bumps; a stable ref
  leaves the line as the project set it.

`copier update` carries template changes into `apm.yml` and `renovate.json` and keeps those
two lines, but for a pin below the floor. A project generated before this change keeps its ref too: the update's migration
(`_pack_pin.sh strip`, then `restore`) takes the ref out of `apm.yml` for the merge and puts it
back, read from the file as last committed. It handles the plain form the template wrote, a `git:`
line with `ref:` under it; a pack entry edited beyond that is merged like any other file, so
check `apm.yml` for conflict markers after the update.

### Weekly run in GitHub Actions (agent layer)

A project with the agent layer gets `.github/workflows/renovate.yml`: every Monday at 04:23 UTC
(and on demand from the Actions tab) it runs `mise run deps:renovate` from the repo's own
`renovate.json`, so a new pack tag in `apm.yml` opens a ready automerging PR on
`renovate/agent-packages` (carrying the lock and agent files that `agent:sync --refresh` writes)
for the `tag-pin` lane within a week, while `copier` template updates and `mise.toml` tool updates
(including `github:microsoft/apm`) stay `verify`-labeled draft PRs for agent review. A project without the agent layer gets
no workflow. `copier update` brings it to existing projects. It uses only the Renovate CLI and
mise on GitHub's runner, with no third-party GitHub App, and its actions are pinned by commit SHA.

**Owner step, once per repo (or once per org with an org secret):**

1. Create a credential that can open PRs which start CI. A PR opened with the workflow's own
   `github.token` starts no CI, so use one of:
   - a fine-grained personal access token, resource owner the repo's owner, access to this
     repo, with repository permissions **Contents: Read and write** and **Pull requests: Read
     and write** (Metadata read is added for you; add **Workflows: Read and write** if a PR
     should be able to change workflow files); or
   - a GitHub App you own, installed on the repo with the same permissions. Its installation
     tokens expire after an hour, so the secret cannot hold one: the workflow then needs a
     token-minting step in front of the Renovate step, which the template does not ship.
2. Store it as an Actions secret named **`RENOVATE_TOKEN`**: repo Settings, Secrets and
   variables, Actions, New repository secret (or the same page of the organization for an org
   secret). Nobody pastes it anywhere else.
3. Run the workflow once from the Actions tab (Run workflow) to check it.

**Without the secret** the run fails with an error that names `RENOVATE_TOKEN` and points here,
so a broken setup never looks green. In a repo where another Renovate (such as the hosted App)
opens the PRs, set the Actions variable **`RENOVATE_WORKFLOW`** to `off` (repo or org Settings,
Secrets and variables, Actions, Variables): the job then shows as skipped.

**Actions minutes** (estimates for a Linux runner, not measured; measure on one repo first):
a week with nothing to bump takes about 5 minutes, so about 20 a month; each PR Renovate opens
adds about 4 minutes for `agent:sync --refresh`. A run without the secret is well under a
minute. A repo near its minutes cap can lower the cost by removing the schedule and running
the workflow by hand.

## Set each job's time limit (after `copier update`)

Every job in the generated workflows sets `timeout-minutes`, and `ghalint` fails
a job that doesn't. The template can't know your run times, so the values it ships
are generous defaults (10 minutes for the small jobs, 45 for `part` and
`affected`). After `copier update`, set each job's `timeout-minutes` to about 2x
its slowest recent successful run, rounded up. The merge checks' limits are in
`loop-checks.yml`, which merges: an edited limit conflicts only when the template changes that line.

```bash
# Duration in minutes of each recent successful run of the CI workflow.
gh run list --workflow ci.yml --status success --limit 30 --json databaseId,startedAt,updatedAt \
  --jq '.[] | "\(.databaseId) \((((.updatedAt|fromdate) - (.startedAt|fromdate)) / 60) | floor) min"'
# One job's time within a run, for a job that is only part of that total.
gh run view <run-id> --json jobs --jq '.jobs[] | "\(.name) \((((.completedAt|fromdate) - (.startedAt|fromdate)) / 60) | ceil) min"'
```

Keep a limit above the slowest run, since a job that hits it fails. A run that
slows down later then fails instead of using the repo's monthly minutes.

Generated workflows also cancel superseded runs: a PR's newer push cancels its
older CI run, and each push to the default branch keeps its own run, so a red default branch points
at the merge that caused it. A release or deploy job you add should not cancel in
progress, since a run stopped halfway leaves things half-published.

## Adopt an existing (pre-template) repo

A repo that predates the template adopts it with a git merge: render the template on a branch of its own, merge
that branch into the repo's, and resolve each file both sides have. From then on the repo is an ordinary Copier
project, and `copier update` brings in each later template change. No script does this, since every conflict
needs a decision; point an agent at the commands and the guide below.

Start on the repo's default branch with a clean tree, and git 2.42 or newer (for `git worktree add --orphan`).

**0. Move the PR template to its canonical path.** A repo with its own pull request template
(`pull_request_template.md` in any case, in the root, `docs/` or `.github/`) moves it to
`.github/PULL_REQUEST_TEMPLATE.md` first. GitHub uses one template, and on macOS, where file names ignore case, the
merge would see two different paths, report no conflict, and write the template's file over the repo's.

```bash
git mv .github/pull_request_template.md .github/PULL_REQUEST_TEMPLATE.md
git commit -m "chore: move the PR template to .github/PULL_REQUEST_TEMPLATE.md"
```

**1. Render the template on an orphan branch.**

```bash
git worktree add --orphan -b template-render ../template-render
copier copy --defaults --skip-tasks --vcs-ref <tag> \
  --data project_name=<name> --data project_type=software/python \
  --data include_example=false --data default_branch=<default branch> \
  gh:your-org/project-templates ../template-render
git -C ../template-render add -A
git -C ../template-render commit --no-verify -m "chore: render the template at <tag>"
git worktree remove ../template-render
```

- `<tag>` is a release or a `vX.Y.0-dev.N` tag (see [Following the next stream](#following-the-next-stream)).
  `.copier-answers.yml` records it, and each update starts from it.
- The render goes into a worktree of its own. `git checkout --orphan` in the repo would leave the repo's ignored
  files (`.env`, build output) in the tree, and `git add -A` would commit each one the template's `.gitignore`
  does not list.
- `--defaults` answers every question with its default, and each `--data` sets one answer; `copier.yml` lists
  them all. Without `--defaults`, copier asks, and in a shell with no terminal (an agent's) it exits 1 at the first
  question.
- `include_example=false` leaves out the starter code. `default_branch` is the branch the loop and CI work on: a
  dev/main repo answers `dev`. An Xcode repo uses `--data project_type=apple/xcode --data
  gate_script=Scripts/gate.sh`, naming its own gate script, which `mise run check` then runs.
- `--skip-tasks` skips the post-generation script (git init, dependencies, hooks, a first commit), which is for a
  new project; step 3 runs the part an adopted repo needs.
- `--no-verify`: this commit is the template's text. The repo's own git hooks would check it against the repo's
  rules, or miss the tools the template's hooks call.

**2. Merge it into the repo's branch.**

```bash
git merge --allow-unrelated-histories --no-commit template-render
git diff --name-only --diff-filter=U
```

- `--no-commit` stops the merge before its commit, even when no file conflicts, so step 3 sees every file the
  template adds and its commit concludes the merge. The merge exits 1 when a file conflicts, as most adoptions
  do, and 0 when none does. A file only the template has arrives as a staged add. A file both
  sides have stops as a conflict (`AA`, both added) over most of the file, since the two histories share no base:
  only lines both sides share, such as a leading `[tools]` in `mise.toml`, stay outside the markers.
- `git diff --name-only --diff-filter=U` lists the files left to resolve.
- `git merge --abort` undoes the adoption.

**3. Resolve every conflict, commit, set up.** Read each conflict this way:

- **Keep the repo's intent.** Its commands, names, structure and wording stay. Never drop a line the repo wrote
  because the template has a different one.
- **Bring in the template's feature.** Every task, job, hook, pin and instruction the template adds stays, in its
  own hunk, written as the template wrote it. The loop needs the template's `agent:sync`, `check:lint`,
  `setup:dev`, `check:all` and `deps:renovate-weekly` tasks, the `apm` and `fnox` pins in `mise.toml`, and the CI
  job `loop`, whose checks `loop / check` and `loop / lint` `setup:github` requires while `ci.yml` calls
  `loop-checks.yml` from it.
- **A seed file** (below): take the repo's version, then add by hand the template's parts the loop needs: the job
  `loop` in `ci.yml`, and `extend = ".config/ruff-base.toml"` under `[tool.ruff]` in `pyproject.toml`. Later
  updates skip it.
- **The ADR seed** (`docs/adr/0001-record-architecture-decisions.md`): a repo with ADRs of its own
  (`docs/adr/NNNN-*.md`, in any subfolder) keeps its folder as it was, since the seed would be a second 0001. Drop
  it before the commit below with `git rm -f docs/adr/0001-record-architecture-decisions.md`. It arrives as a staged
  add, not a conflict, so the list of files to resolve does not show it. Copier writes it again at each update,
  and the post-generation step takes it out while another ADR is there and the repo has not committed the seed. A
  `copier copy` run with its tasks straight into the repo leaves the folder alone the same way.
- **A merge file**: resolve per hunk, so later updates stay clean. A repo section goes in its own place, for
  example after the intro of `AGENTS.md`; do not interleave its lines with the template's. A repo's own
  `CLAUDE.md` conflicts with the template's `@AGENTS.md`: put its lines in `AGENTS.md` that way and take the
  template's `CLAUDE.md` (`git checkout --theirs -- CLAUDE.md`), so Codex reads them too.
- **Unsure which side a line is from**: `git show template-render:<path>` is the template's text,
  `git show HEAD:<path>` the repo's.

| Files | Rule |
|---|---|
| The paths `_skip_if_exists` lists in `copier.yml`: `README.md`, `LICENSE`, `pyproject.toml`, `.env.example`, `fnox.toml`, `docs/adr/0001-record-architecture-decisions.md`, the loop's `.gatekeeper.yml`, `.agents/loop.yml`, `.agents/loop.md` and `docs/coding-standards.md`, `.github/PULL_REQUEST_TEMPLATE.md`, `.github/workflows/ci.yml`, `.github/check-paths.yml`, and the starter code (`src/`, `tests/test_smoke.py` and each leaf's equivalent, the apple leaf's gate script included) | Seed: `copy` and `update` write one only when it is missing, and never touch one the repo has. A seed the repo deletes comes back at the next update, except the ADR seed while `docs/adr/` holds another ADR, and except `.github/check-paths.yml` while the repo keeps its own `ci.yml` and its `mise.toml` has no `ci:parts` task, the file's only reader. It is for a file the repo rewrites wholesale: merging that would conflict at every template change to it, because the repo's text shares no line with the template's. |
| Every other file the template renders | Merge: `copier update` brings each template change in and keeps the repo's edits. An update never brings back a file the repo deleted. |

Two parts every repo shares stay in a side file the template keeps current, which the seed includes:

- `.config/ruff-base.toml` holds ruff's rules; `pyproject.toml` reads it with
  `extend = ".config/ruff-base.toml"` under `[tool.ruff]`. A setting in `pyproject.toml` wins, and a `select`
  there replaces the base's (`extend-select` adds to it). A repo with its own `ruff.toml` puts the `extend`
  line there, since that file shadows `pyproject.toml`. A rule the template adds can fail the repo's lint at
  the next update.
- `.github/workflows/loop-checks.yml` holds the merge checks; `ci.yml` keeps the repo's own jobs and `on:`
  plus the job `loop` (`uses: ./.github/workflows/loop-checks.yml`), whose checks the loop's ruleset requires.

Then:

```bash
git grep -n '^<<<<<<<'
git add -u
git commit -m "chore: adopt the template at <tag>"
git branch -d template-render
mise run setup:dev
mise run check:all
git add -A
git commit -m "chore: set up the adopted repo"
```

- `git grep` prints nothing (and exits 1) once no conflict is left.
- `git add -u` stages only files git already tracks, so nothing untracked lands in the commit.
- `mise run setup:dev` installs the dependencies and the git hooks that `--skip-tasks` skipped. `mise run
  check:all` runs every check CI runs, and passes before the adoption is done. The template's linters now run on
  the repo's own code too, so expect findings there: a file the formatter would rewrite fails the `ruff-format` hook.
  A repo with no tests yet adds one first, because `check:unit` runs pytest, which exits 5 when it collects none.
- The last commit records what the setup and the checks left behind: the lock file `setup:dev` writes (`uv.lock`,
  or `package-lock.json` on node) and the test and fixes `check:all` asked for. Step 4 needs it, because
  `copier update` refuses a dirty tree (exit 1). `git add -A` here is safe once the merged `.gitignore` holds the
  repo's own lines; check `git status` first if it doesn't.

**4. Prove the next update works.**

```bash
copier update --defaults --trust --conflict inline --vcs-ref <next tag>
git grep -n '^<<<<<<< before updating'
```

- `--trust`: the template runs migrations and tasks on update, and copier refuses (exit 4) without it.
- `--defaults` keeps the recorded answers, and a question the newer template adds takes its default.
- `--conflict inline` writes `<<<<<<< before updating` / `=======` / `>>>>>>> after updating` into a file only
  where the repo and the template changed the same lines. Resolve those the same way as in step 3, then commit.

**Why per hunk.** A file conflicts again exactly when a template change touches lines the repo's file also changed,
or lines right next to them, which is how git merges. Runs on `AGENTS.md` across two later tags, each adding a
template line ([`tests/test_adopt_merge.py`](tests/test_adopt_merge.py)):

- **Whole file the repo's** (`git checkout --ours`): it differs from the template on every line, so every later
  template change to the file conflicts again, around the whole file.
- **The template's text, the repo's lines as their own section after the intro**: both changes arrive clean, and the
  section stays.
- **The repo's lines at the end of the file**: the first change arrives clean; the second, which the template
  appends at the same spot, conflicts.
- **The repo rewords one line**: a template change to that line conflicts on that line only. Resolved toward the
  repo, a change to another line arrives clean and the wording stays; a change to the reworded line again conflicts
  again.

Keeping a whole file as the repo's is allowed: it costs one resolution, toward the repo again, at each update that
changes the file.

## Manual Copier update workflow

Consumer repos stay current with `project-templates` releases via `.github/workflows/copier-update.yml`, which every
leaf with `include_mise=true` renders from `templates/_base/_copier_update_workflow.yml.jinja` and `copier update`
keeps current (every action is pinned by full commit SHA so `zizmor` and `ghalint` pass with zero findings). It runs
only by hand (`workflow_dispatch`, from the Actions tab): the scheduled updater is Renovate's `copier` manager
([above](#dependency-updates-renovate)). Each run:

1. **Preserve human/agent conflict resolutions:** if `origin/chore/copier-update` already exists and its tip commit is
   not authored by `github-actions[bot]`, the run exits cleanly without overwriting the branch.
2. **Normalize `_src_path`:** if `.copier-answers.yml` still points at a local filesystem path, the workflow rewrites
   `_src_path` to `gh:kzarzycki/project-templates` on the rolling branch before updating.
3. **Run Copier:** executes `copier update --defaults --trust --conflict inline` and pushes to a single rolling branch
   (`chore/copier-update`).
4. **Clean vs conflicting split:**
   - **Zero conflict markers:** opens (or marks ready) a rolling PR `chore(template): update project-templates to vX.Y.Z`.
     Once CI and required checks pass, it can land through the repo's normal merge queue.
   - **Conflict markers (`^<<<<<<< `) present:** keeps the PR as a **Draft** with the `template-sync` label and lists
     every conflicted file in the PR body for a person or lightweight agent lead to resolve.

### Adding a consumer repo

1. Ensure `.copier-answers.yml` exists (adopt or update the template first — `copier copy` and `copier update` render
   `.github/workflows/copier-update.yml` automatically).
2. Configure a repository or organization secret `COPIER_UPDATE_TOKEN` (or reuse `RENOVATE_TOKEN`) with:
   - **`contents: write`**
   - **`pull-requests: write`**
   - **`workflows: write`** (`workflow` scope on a classic PAT, or **Workflows: Read and write** on a fine-grained PAT)
     — required because template releases frequently update files under `.github/workflows/`.
   Using a PAT or GitHub App token also ensures PRs opened by the workflow trigger CI checks (`github.token` cannot push
   workflow file changes and suppresses CI triggers on PRs it opens).

Without either secret the workflow uses `github.token`, which opens a PR only where the repository setting
**Allow GitHub Actions to create and approve pull requests** is on (Settings, Actions, General). A refused push or
`gh pr create` fails the run with an error naming that setting or `COPIER_UPDATE_TOKEN`.

## How the template is organized

```
templates/
  _base/              universal governance — included whole by every leaf
  _lang/{python,node,java}/   language toolchains — included by coded leaves
  software/{python,node,java}/
  infra/terraform/
  apple/xcode/
  data/dbt/
  authoring/content/
  ai/{skills,mcp}/
```

`_base` and `_lang` live outside any rendered subtree; leaves pull their content
in with repo-root-relative Jinja `{% include %}`. See
`.workflow/2026-06-25-borrow-feedbacks-app-practices/02-TECH-DESIGN.mdx` for the
full design.
