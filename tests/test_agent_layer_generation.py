from __future__ import annotations

import atexit
import io
import json
import os
import re
import subprocess
import shlex
import shutil
import sys
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import yaml


ROOT = Path(__file__).resolve().parents[1]
# A real pack release the tests that read the pack from GitHub run against. The template sets no version.
# Renovate can't bump it (it isn't apm.yml); move it with the README's pack notes, one literal tag.
PACK_REF = "engineering-v0.37.123-dev"
MISE = shutil.which("mise")
UNSET_GIT_ENV = "sh -c 'unset $(git rev-parse --local-env-vars); exec "  # a pre-push test entry's prefix (#25)
assert MISE is not None


def evaluate(expression: str, github: dict, files: tuple[str, ...] = ()) -> object:
    """A GitHub Actions expression (`${{ }}` optional) over a `github` context, for the operators and
    functions the rendered workflows use. Like Actions, && and || return an operand and startsWith ignores
    case; unlike Actions, == compares strings by case."""
    functions = {
        "ctx": lambda path: _lookup(github, path),
        "startsWith": lambda text, prefix: str(text or "").lower().startswith(str(prefix).lower()),
        "fromJSON": json.loads,
        "hashFiles": lambda path: "0" * 64 if path in files else "",  # `files`: the checkout's
        # as Actions prints them: a boolean in lower case, null as nothing
        "format": lambda pattern, *args: pattern.format(*("" if a is None else str(a).lower() if isinstance(a, bool) else a for a in args)),
    }
    parts = re.split(r"('(?:[^']|'')*')", expression.strip().removeprefix("${{").removesuffix("}}"))
    parts[1::2] = ["r" + literal for literal in parts[1::2]]  # Actions strings have no backslash escapes
    for index in range(0, len(parts), 2):  # outside string literals
        code = re.sub(r"\bgithub(?:\.\w+(?:\[\d+\])?)+", lambda match: f"ctx({match.group()!r})", parts[index])
        parts[index] = code.replace("&&", " and ").replace("||", " or ").replace("!=", "\0").replace("!", " not ").replace("\0", "!=")
    return eval("(" + "".join(parts) + ")", {"__builtins__": {}}, functions)


def _lookup(github: dict, path: str) -> object:
    value: object = github
    for key in path.split(".")[1:]:
        key, _, index = key.partition("[")  # `pull_requests[0]`
        value = value.get(key) if isinstance(value, dict) else None
        if index:
            value = value[int(index[:-1])] if isinstance(value, list) and value else None
    return value


def mise_config(project: Path) -> dict:
    """The project's mise config: mise.toml, plus the tasks of each .mise/conf.d file (mise reads that folder too)."""
    config = tomllib.loads((project / "mise.toml").read_text())
    for extra in sorted((project / ".mise" / "conf.d").glob("*.toml")):
        for name, task in tomllib.loads(extra.read_text()).get("tasks", {}).items():
            assert name not in config.get("tasks", {}), f"{extra.name} redefines {name}, which mise.toml outranks"
            config.setdefault("tasks", {})[name] = task
    return config


def precommit_hooks(project: Path) -> dict[str, dict]:
    """Each hook of the project's .pre-commit-config.yaml by its id, with its repo's `repo` and `rev` beside its own keys."""
    config = yaml.safe_load((project / ".pre-commit-config.yaml").read_text())
    return {hook["id"]: {**hook, "repo": repo["repo"], "rev": repo.get("rev")} for repo in config["repos"] for hook in repo["hooks"]}


def linter_tool(project: Path, linter: str) -> str:
    """The mise tool at the version the project's hook of the same name pins, e.g. actionlint@1.7.12."""
    return f"{linter}@{precommit_hooks(project)[linter]['rev'].removeprefix('v')}"


def render(project_type: str = "software/python", existing: dict[str, bytes] | None = None, **answers: object) -> Path:
    scratch = Path(tempfile.mkdtemp(prefix="project-template-test-"))
    atexit.register(shutil.rmtree, scratch, True)
    template = scratch / "template"
    shutil.copytree(
        ROOT,
        template,
        ignore=shutil.ignore_patterns(
            ".git",
            ".superpowers",
            ".pytest_cache",
            ".ruff_cache",
            ".venv",
            "__pycache__",
            "_out",
            "tmp",
            "apm_modules",
            "node_modules",
        ),
    )
    destination = scratch / "project"
    pack_ref = answers.pop("engineering_capability_ref", None)  # no template answer: written the way the setup step does
    for name, content in (existing or {}).items():  # the repo's own files, there before the render
        (destination / name).parent.mkdir(parents=True, exist_ok=True)
        (destination / name).write_bytes(content)
    command = [
        "copier",
        "copy",
        "--trust",
        "--defaults",
        "--skip-tasks",
        "--data",
        "project_name=agent-layer-test",
        "--data",
        f"project_type={project_type}",
    ]
    for key, value in answers.items():
        rendered = str(value).lower() if isinstance(value, bool) else str(value)
        command.extend(("--data", f"{key}={rendered}"))
    command.extend((str(template), str(destination)))
    subprocess.run(command, check=True, capture_output=True, text=True)
    if pack_ref:
        pin_pack(destination, str(pack_ref), str(answers.get("engineering_capability_source", "kzarzycki/agent-skills/engineering")))
    return destination


def pin_pack(project: Path, ref: str, source: str = "kzarzycki/agent-skills/engineering") -> None:
    """Pin the ref-less pack line in apm.yml, as a project's owner (or the setup step) does."""
    manifest = project / "apm.yml"
    text = manifest.read_text()
    assert f"    - {source}\n" in text, text
    manifest.write_text(text.replace(f"    - {source}\n", f"    - git: {source}\n      ref: {ref}\n"))


def isolated_agent_env(project: Path) -> dict[str, str]:
    home = Path(tempfile.mkdtemp(prefix="agent-sync-home-"))
    directories = {
        name: home / name
        for name in (
            "xdg-cache",
            "xdg-config",
            "xdg-data",
            "xdg-state",
            "mise-cache",
            "mise-config",
            "mise-data",
            "mise-state",
            "claude",
            "codex",
        )
    }
    for directory in directories.values():
        directory.mkdir()
    env = {
        key: os.environ[key]
        for key in ("LANG", "LC_ALL", "PATH", "SHELL", "TERM", "TMPDIR")
        if key in os.environ
    }
    env.update(
        {
            "HOME": str(home),
            "XDG_CACHE_HOME": str(directories["xdg-cache"]),
            "XDG_CONFIG_HOME": str(directories["xdg-config"]),
            "XDG_DATA_HOME": str(directories["xdg-data"]),
            "XDG_STATE_HOME": str(directories["xdg-state"]),
            "MISE_CACHE_DIR": str(directories["mise-cache"]),
            "MISE_CONFIG_DIR": str(directories["mise-config"]),
            "MISE_DATA_DIR": str(directories["mise-data"]),
            "MISE_OFFLINE": "true",
            "MISE_STATE_DIR": str(directories["mise-state"]),
            "MISE_TRUSTED_CONFIG_PATHS": str(project),
            "APM_NO_CACHE": "1",
            "CLAUDE_CONFIG_DIR": str(directories["claude"]),
            "CODEX_HOME": str(directories["codex"]),
            "GIT_CONFIG_NOSYSTEM": "1",
            "NO_COLOR": "1",
        }
    )
    return env


def commit_project(project: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--no-verify",
            "-qm",
            message,
        ],
        cwd=project,
        check=True,
    )


def run_agent_sync(
    project: Path, env: dict[str, str], *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [MISE, "run", "--skip-tools", "agent:sync", "--", *arguments],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
    )


def tag_fixture_release(fixture: Path, version: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=fixture, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "commit", "--no-verify", "-qm", f"engineering {version}"],
        cwd=fixture,
        check=True,
    )
    subprocess.run(["git", "tag", f"engineering-v{version}"], cwd=fixture, check=True)


def fixture_pack_env(project: Path) -> tuple[Path, dict[str, str]]:
    """The offline fixture pack as a git repo tagged engineering-v0.2.0, and an env that resolves it."""
    fixture = Path(tempfile.mkdtemp(prefix="engineering-fixture-"))
    shutil.copytree(ROOT / "tests/fixtures/engineering", fixture, dirs_exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=fixture, check=True)
    tag_fixture_release(fixture, "0.2.0")
    env = isolated_agent_env(project)
    git_config = Path(env["HOME"]) / "gitconfig"
    git_config.write_text(
        f'[url "file://{fixture}"]\n'
        "  insteadOf = https://fixture.invalid/test/engineering.git\n"
    )
    env["GIT_CONFIG_GLOBAL"] = str(git_config)
    return fixture, env


def run_mise_task(project: Path, env: dict[str, str], task: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [MISE, "run", "--skip-tools", task, "--", *arguments],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
    )


# The start of the loop line, enough to find it; its full text is checked against the pinned pack's SKILL.md.
LOOP_LINE_MARK = "Before any change, read `CLAUDE.local.md` and `AGENTS.local.md`"
# The loop rule docs/agents/loop.md opened with before the line moved to AGENTS.md (v0.16.0 to v0.18.x)
OLD_LOOP_RULE = "Every change that lands as a PR runs the `engineering-loop` skill"

LEAVES = (
    ("software/python", {}),
    ("software/node", {}),
    ("software/java", {}),
    ("data/dbt", {}),
    ("authoring/content", {}),
    ("ai/skills", {}),
    ("ai/mcp", {"language": "python"}),
    ("ai/mcp", {"language": "node"}),
    ("infra/terraform", {}),
    ("apple/xcode", {}),
)


# The seeded .gatekeeper.yml must satisfy this gatekeeper's policy loader: the floor's gatekeeper, the first release that
# reads .gatekeeper.yml (#252); the template's floor (_pack_pin.sh's FLOOR) is the engineering pack that pins it.
GATEKEEPER_REF = "gatekeeper-v0.37.123-dev"
_GATEKEEPER: list[Path] = []


def gatekeeper_scripts() -> Path:
    """The gatekeeper skill's scripts folder at GATEKEEPER_REF, fetched once per run; the test is skipped without network."""
    if not _GATEKEEPER:
        checkout = Path(tempfile.mkdtemp(prefix="gatekeeper-"))
        atexit.register(shutil.rmtree, checkout, True)
        fetched = subprocess.run(
            ["git", "clone", "-q", "--depth", "1", "--branch", GATEKEEPER_REF, "https://github.com/kzarzycki/agent-skills", str(checkout / "pack")],
            capture_output=True, text=True,
        )
        if fetched.returncode:
            raise unittest.SkipTest(f"cannot fetch {GATEKEEPER_REF}: {fetched.stderr.strip()}")
        _GATEKEEPER.append(checkout / "pack/gatekeeper/skills/gatekeeper/scripts")
    return _GATEKEEPER[0]


_PACK: list[Path] = []
# Pack scripts a project calls only where the installed pack has them, since the pinned tag may predate them: setup:github
# syncs the issue forms with issue_forms.py when github-tracker ships it (#237, kzarzycki/agent-skills#3927), and ci:issue-lint
# lints only where the gatekeeper ships issue_lint.py, which a pack with lint-issue has (agent-skills#3932).
OPTIONAL_PACK_SCRIPTS = {"github-tracker/scripts/issue_forms.py", "gatekeeper/scripts/issue_lint.py"}


def pinned_pack() -> Path:
    """The agent-skills repo at PACK_REF, fetched once per run; the test is skipped without network."""
    if not _PACK:
        tag = PACK_REF
        checkout = Path(tempfile.mkdtemp(prefix="pack-"))
        atexit.register(shutil.rmtree, checkout, True)
        fetched = subprocess.run(
            ["git", "clone", "-q", "--depth", "1", "--branch", tag, "https://github.com/kzarzycki/agent-skills", str(checkout / "pack")],
            capture_output=True, text=True,
        )
        if fetched.returncode:
            raise unittest.SkipTest(f"cannot fetch {tag}: {fetched.stderr.strip()}")
        _PACK.append(checkout / "pack")
    return _PACK[0]


class MiseActionCacheTest(unittest.TestCase):
    def test_only_the_jobs_that_install_the_whole_tool_tree_use_the_mise_cache(self) -> None:
        # jdx/mise-action's cache holds ~/.local/share/mise. With `install: false` it is restored and never saved, and a
        # job with no install_args shares the full jobs' key, so a light job would download every tool to use none (#422).
        light = {
            ("approvals", "approvals"), ("issue-lint", "issue-lint"), ("loop-checks", "plan"), ("loop-checks", "check"),
            ("loop-ci", "narrowed"), ("loop-ci", "nightly-red"), ("loop-ci", "rehearsal"), ("loop-ci", "canary"),
            ("renovate", "renovate"),
        }
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                found = set()
                for path in (render(project_type, **answers) / ".github/workflows").glob("*.yml"):
                    for name, job in yaml.safe_load(path.read_text())["jobs"].items():
                        for step in job.get("steps", []):
                            if not step.get("uses", "").startswith("jdx/mise-action@"):
                                continue
                            inputs = step.get("with", {})
                            if inputs.get("install") is False or inputs.get("install_args") == "uv":
                                found.add((path.stem, name))
                                self.assertIs(False, inputs.get("cache"), (path.name, name))
                            else:
                                self.assertNotIn("cache", inputs, (path.name, name))
                self.assertEqual(light, found)


class AgentLayerGenerationTest(unittest.TestCase):
    def test_public_docs_explain_agent_layer_scaffold_and_activation(self) -> None:
        readme = (ROOT / "README.md").read_text()
        skill = (ROOT / "skills/bootstrap-project/SKILL.md").read_text()
        wrapper = (ROOT / "skills/bootstrap-project/scripts/bootstrap.sh").read_text()

        for document in (readme, skill):
            for expected in (
                "include_agent_layer",
                "include_engineering_workflow",
                "include_fnox",
                "mise run agent:sync",
                "mise run agent:sync -- --refresh",
                "mise run agent:sync -- --frozen",
                "mise run agent:claude",
                "mise run agent:codex",
            ):
                self.assertIn(expected, document)
            self.assertIn("project-owned", document)
            self.assertIn("mise install", document)
            self.assertIn("trusted", document.lower())

        self.assertNotIn("apm install", wrapper)
        self.assertNotIn("fnox check", wrapper)

    def test_coding_agent_copy_describes_current_and_planned_integrations(self) -> None:
        readme = (ROOT / "README.md").read_text()
        copier = (ROOT / "copier.yml").read_text()
        skill = (ROOT / "skills/bootstrap-project/SKILL.md").read_text()
        readme_flat = " ".join(readme.split())

        self.assertIn(
            "Claude Code and Codex are the only coding agents currently implemented "
            "and acceptance-tested.",
            readme_flat,
        )
        self.assertIn(
            "GitHub Copilot and Cursor are planned integrations, not supported coding agents.",
            readme_flat,
        )
        for extension_step in (
            "APM mapping",
            "native-output validation",
            "stable CLI",
            "acceptance fixture",
            "product-specific setup docs",
        ):
            self.assertIn(extension_step, readme)

        self.assertIn("coding agent configuration", copier)
        self.assertNotIn(
            "Add the APM source and mise tasks for Claude Code and Codex?",
            copier,
        )
        self.assertIn("coding-agent integration", skill)

    def test_update_docs_state_legacy_agent_answers_are_breaking(self) -> None:
        readme = (ROOT / "README.md").read_text()
        readme_flat = " ".join(readme.split())

        self.assertNotIn("copier update --trust", readme)
        for answer in (
            "shared_apm",
            "toolkit_stack",
            "include_agent_layer",
            "include_engineering_workflow",
            "include_fnox",
        ):
            self.assertIn(answer, readme)
        self.assertIn("not automatically compatible", readme_flat)
        self.assertIn("resolve or replace old coding agent files", readme_flat)

    def test_agent_task_extension_seams_are_local_and_apm_selects_targets(self) -> None:
        apm = (ROOT / "templates/_base/_apm_yml.part").read_text()
        example_apm = (ROOT / "examples/agent-layer-mvp/apm.yml").read_text()
        tasks = "".join((ROOT / "templates/_base" / name).read_text() for name in ("_mise_agent_tasks.part", "_agent_sync.sh"))
        mapping_comment = (
            "# Add each coding agent's APM mapping here. Claude Code and Codex are the\n"
            "# currently implemented and acceptance-tested integrations."
        )

        self.assertIn(mapping_comment, apm)
        self.assertIn(mapping_comment, example_apm)
        self.assertIn("native-output validation", tasks)
        self.assertIn("stable CLI", tasks)
        self.assertNotIn("--target claude,codex", tasks)

    def test_generated_state_comment_uses_coding_agent_term(self) -> None:
        gitignore = (ROOT / "templates/_base/_gitignore.part").read_text()

        self.assertIn("# Coding-agent generated/cache state", gitignore)
        self.assertNotIn("# Agent layer generated/cache state", gitignore)

    def test_ci_covers_every_leaf_and_agent_layer_contract(self) -> None:
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        for project_type in (
            "software/python",
            "software/node",
            "software/java",
            "data/dbt",
            "authoring/content",
            "ai/skills",
            "ai/mcp",
            "infra/terraform",
            "apple/xcode",
        ):
            self.assertIn(f"type: {project_type}", workflow)
        self.assertIn("{ type: apple/xcode, os: macos-latest }", workflow)  # its gate needs Xcode
        self.assertIn("runs-on: ${{ matrix.os || 'ubuntu-latest' }}", workflow)
        self.assertIn("{ type: ai/mcp, language: python }", workflow)
        self.assertIn("{ type: ai/mcp, language: node }", workflow)
        self.assertIn("include_agent_layer=true", workflow)
        self.assertIn("include_fnox=true", workflow)
        self.assertIn("test -f apm.yml", workflow)
        self.assertIn("test -f fnox.toml", workflow)
        self.assertIn("test ! -e .agents-toolkit", workflow)
        self.assertIn("loop=true", workflow)
        self.assertIn("grep -q '^\\[tasks.check\\]$' mise.toml", workflow)
        self.assertIn("run: mise run check:all", workflow)
        self.assertIn("run: mise run ci:parts", workflow)
        self.assertIn("test -f .gatekeeper.yml", workflow)
        self.assertIn("test ! -e docs/agents", workflow)
        self.assertIn("test \"$(cat CLAUDE.md)\" = '@AGENTS.md'", workflow)  # #227: the instructions live in AGENTS.md
        self.assertIn("grep -q '^Before any change, read `CLAUDE.local.md` and `AGENTS.local.md`' AGENTS.md", workflow)
        self.assertNotIn("grep -q 'CLAUDE.md' AGENTS.md", workflow)
        self.assertIn(
            "jdx/mise-action@c2a87611a18de5b3828c5652fe268e992400cb5c", workflow
        )
        self.assertIn(
            "mise exec terraform@1.15.8 tflint@0.63.1 --",
            workflow,
        )
        self.assertIn("verify:", workflow)
        for command in (
            "PyYAML==6.0.3",
            "github:microsoft/apm@0.33.0",
            "python3 -m unittest",
            "python3 scripts/affected_tests.py",
            "python3 -m unittest --durations 0 $TESTS",
            "working-directory: examples/agent-layer-mvp",
            "mise run agent-sync -- --frozen",
            "mise run test",
        ):
            self.assertIn(command, workflow)

    def test_enabled_layer_generates_framework_without_project_policy(self) -> None:
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_fnox=True,
        )

        self.assertTrue((project / "apm.yml").is_file())
        self.assertTrue((project / "fnox.toml").is_file())
        self.assertFalse((project / ".apm").exists())  # nothing compiles instructions: AGENTS.md is the project's
        self.assertEqual("@AGENTS.md\n", (project / "CLAUDE.md").read_text())
        self.assertFalse((project / ".agents-toolkit").exists())
        self.assertFalse((project / "scripts/agent-layer").exists())

        apm = (project / "apm.yml").read_text()
        self.assertEqual(["claude", "codex", "antigravity"], yaml.safe_load(apm)["targets"])
        self.assertEqual(["kzarzycki/agent-skills/engineering"], yaml.safe_load(apm)["dependencies"]["apm"])
        self.assertIn("mcp: []", apm)

        mise = mise_config(project)
        self.assertEqual("0.33.0", mise["tools"].get("github:microsoft/apm"))
        self.assertEqual("1.30.0", mise["tools"]["fnox"])
        self.assertEqual(
            {"agent:sync": "agent-sync", "agent:claude": "agent-claude", "agent:codex": "agent-codex"},
            {name: mise["tasks"][name].get("alias") for name in ("agent:sync", "agent:claude", "agent:codex")},
        )
        rendered = "\n".join(
            path.read_text(errors="ignore")
            for path in project.rglob("*")
            if path.is_file()
        ).lower()
        # agent:sync only asks whether the caller already names a token, before it hands apm one (#371).
        rendered = rendered.replace('("github_apm_pat", "github_token", "gh_token")', "", 1)
        for forbidden in (
            ".agents-toolkit",
            "dotagents",
            "1password",
            "github_token",
        ):
            self.assertNotIn(forbidden, rendered)
        for remediation in (
            'APM_PINNED = "0.33.0"',  # the version agent-sync and agent_intake.py name when apm is missing
            "error: fnox 1.30.0 is required; run 'mise install'",
            "error: python3 is required; run 'mise install'",
            "error: claude is required; install Claude Code and add 'claude' to PATH",
            "error: codex is required; install Codex and add 'codex' to PATH",
        ):
            self.assertIn(remediation, (project / "mise.toml").read_text())

    def test_description_and_author_with_colon_render_valid_apm_yml(self) -> None:
        description, author = "Infra: server, network and DNS", "Doe: Jr"
        project = render("infra/terraform", description=description, author=author)
        manifest = yaml.safe_load((project / "apm.yml").read_text())
        self.assertEqual((description, author), (manifest["description"], manifest["author"]))

    def test_engineering_workflow_is_enabled_by_default(self) -> None:
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_fnox=False,
        )

        manifest = (project / "apm.yml").read_text()
        answers = (project / ".copier-answers.yml").read_text()
        self.assertEqual(1, manifest.count("- kzarzycki/agent-skills/engineering"))
        self.assertNotIn("ref:", manifest)  # the project's, from its first pin
        self.assertIn("include_engineering_workflow: true", answers)
        self.assertNotIn("engineering_capability_source", answers)
        self.assertNotIn("engineering_capability_ref", answers)
        template = (project / ".github/PULL_REQUEST_TEMPLATE.md").read_text()
        self.assertEqual(
            ["## Summary", "## Evidence", "## Merge Danger"],
            [line for line in template.splitlines() if line.startswith("## ")],
        )
        self.assertNotIn("loop:approvals", template)

    def test_engineering_workflow_can_be_disabled(self) -> None:
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_engineering_workflow=False,
            include_fnox=False,
        )

        manifest = (project / "apm.yml").read_text()
        answers = (project / ".copier-answers.yml").read_text()
        self.assertIn("apm: []", manifest)
        self.assertNotIn("agent-skills/engineering", manifest)
        self.assertIn("include_engineering_workflow: false", answers)
        template = (project / ".github/PULL_REQUEST_TEMPLATE.md").read_text()
        self.assertIn("## What & why", template)
        self.assertNotIn("Merge Danger", template)

    def test_disabled_engineering_workflow_converges_and_freezes(self) -> None:
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_engineering_workflow=False,
            include_fnox=False,
        )
        env = isolated_agent_env(project)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "render disabled workflow")

        first = run_agent_sync(project, env)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)  # no pack: nothing to deploy or commit

        second = run_agent_sync(project, env)
        frozen = run_agent_sync(project, env, "--frozen")  # no pack, so apm writes no lock: nothing to verify
        self.assertEqual(0, second.returncode, second.stdout + second.stderr)
        self.assertEqual(0, frozen.returncode, frozen.stdout + frozen.stderr)
        self.assertFalse((project / "apm.lock.yaml").exists())
        self.assertEqual(
            "",
            subprocess.run(
                ["git", "status", "--porcelain=v1", "--untracked-files=all"],
                cwd=project,
                check=True,
                capture_output=True,
                text=True,
            ).stdout,
        )

    def test_additional_agent_adapter_preserves_payload_and_dependency(self) -> None:
        fixture = Path(tempfile.mkdtemp(prefix="engineering-adapter-fixture-"))
        shutil.copytree(
            ROOT / "tests/fixtures/engineering",
            fixture,
            dirs_exist_ok=True,
        )
        subprocess.run(["git", "init", "-q"], cwd=fixture, check=True)
        subprocess.run(["git", "add", "."], cwd=fixture, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "--no-verify",
                "-qm",
                "engineering 0.2.0",
            ],
            cwd=fixture,
            check=True,
        )
        subprocess.run(
            ["git", "tag", "engineering-v0.2.0"],
            cwd=fixture,
            check=True,
        )
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_engineering_workflow=True,
            engineering_capability_source=(
                "https://fixture.invalid/test/engineering.git"
            ),
            engineering_capability_ref="^0.2.0",
            include_fnox=False,
        )
        manifest_path = project / "apm.yml"
        manifest = yaml.safe_load(manifest_path.read_text())
        dependency = manifest["dependencies"]["apm"]
        fixture_before = {
            path.relative_to(fixture).as_posix(): path.read_bytes()
            for path in fixture.rglob("*")
            if path.is_file() and ".git" not in path.relative_to(fixture).parts
        }
        manifest["targets"].append("copilot")
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False))
        env = isolated_agent_env(project)
        git_config = Path(env["HOME"]) / "gitconfig"
        git_config.write_text(
            f'[url "file://{fixture}"]\n'
            "  insteadOf = https://fixture.invalid/test/engineering.git\n"
        )
        env["GIT_CONFIG_GLOBAL"] = str(git_config)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "add synthetic adapter")

        result = run_agent_sync(project, env)

        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(
            dependency, yaml.safe_load(manifest_path.read_text())["dependencies"]["apm"]
        )
        self.assertEqual(
            fixture_before,
            {
                path.relative_to(fixture).as_posix(): path.read_bytes()
                for path in fixture.rglob("*")
                if path.is_file() and ".git" not in path.relative_to(fixture).parts
            },
        )
        expected_skill = (fixture / "skills/wayfinder/SKILL.md").read_bytes()
        for installed in (
            ".claude/skills/wayfinder/SKILL.md",
            ".agents/skills/wayfinder/SKILL.md",
        ):
            self.assertEqual(expected_skill, (project / installed).read_bytes())

    def test_refresh_hands_apm_no_git_rewrite_that_carries_a_credential(self) -> None:
        # Renovate's post-upgrade environment: token-bearing insteadOf rules in GIT_CONFIG_*, which apm 0.42 refuses.
        project = render(include_mise=True, include_agent_layer=True, include_engineering_workflow=False,
                         include_fnox=False)
        env = isolated_agent_env(project)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        fake = Path(env["HOME"]) / "bin"
        fake.mkdir()
        seen = fake / "seen"
        (fake / "apm").write_text(
            "#!/bin/sh\n"
            f"{{ git config --get-regexp '^url[.]'; echo \"pat=$GITHUB_APM_PAT\"; }} > '{seen}'\n"
            # git ignores variables past the count, but apm inherits them: none may still hold a token.
            "! env | grep '^GIT_CONFIG_' | grep -q secret || exit 1\n"
            f"! grep '^url' '{seen}' | grep -q secret-token-value\n"
        )
        (fake / "apm").chmod(0o755)
        rules = [
            ("url.https://ssh:secret-token-value@github.com/.insteadOf", "ssh://git@github.com/"),
            ("url.https://git:secret-token-value@github.com/.insteadOf", "git@github.com:"),
            ("url.https://secret%2Dtoken-value@github.com/.insteadOf", "https://github.com/"),
            ("url.file://secret-token-value-file@localhost/.insteadOf", "https://file.invalid/"),
            ("url.ssh://git@example.invalid/.insteadOf", "https://example.invalid/it's/"),
            ("url.https://x:secret-token-value-elsewhere@example.invalid/.insteadOf", "https://elsewhere.invalid/"),
            ("url.ssh://git:secret-token-value-ssh@example.invalid/.insteadOf", "https://ssh.invalid/"),
        ]
        env["PATH"] = f"{fake}:{env['PATH']}"
        env["GIT_CONFIG_COUNT"] = str(len(rules))
        for index, (key, value) in enumerate(rules):
            env[f"GIT_CONFIG_KEY_{index}"], env[f"GIT_CONFIG_VALUE_{index}"] = key, value

        refresh = run_agent_sync(project, env, "--refresh")

        self.assertEqual(0, refresh.returncode, refresh.stdout + refresh.stderr)
        self.assertNotIn("secret-token-value", refresh.stdout + refresh.stderr)
        self.assertEqual(
            "url.ssh://git@example.invalid/.insteadof https://example.invalid/it's/\npat=secret-token-value\n",
            seen.read_text(),
        )
        # A token the environment already names stays the one apm uses.
        refresh = run_agent_sync(project, {**env, "GH_TOKEN": "callers-own"}, "--refresh")
        self.assertEqual(0, refresh.returncode, refresh.stdout + refresh.stderr)
        self.assertIn("\npat=\n", seen.read_text())
        # A rule that cannot be parsed (a full-width colon) stops the task before apm, without printing it.
        seen.unlink()
        broken = {**env, "GIT_CONFIG_KEY_0": "url.https://secret-token-value@github.com\uff1a443/.insteadOf"}
        refresh = run_agent_sync(project, broken, "--refresh")
        self.assertNotEqual(0, refresh.returncode)
        self.assertIn("cannot read the GIT_CONFIG_* variables", refresh.stderr)
        self.assertNotIn("secret-token-value", refresh.stdout + refresh.stderr)
        self.assertFalse(seen.exists())

    def test_sync_reconciles_a_stale_engineering_hooks_entry_and_then_freezes(self) -> None:
        # An install keeps the hook entries of a script a package renamed away; sync must run the gatekeeper's
        # hook_sync.py after the install, so no entry names the old path and --frozen holds straight after (#330).
        fixture = Path(tempfile.mkdtemp(prefix="engineering-fixture-"))
        shutil.copytree(ROOT / "tests/fixtures/engineering", fixture, dirs_exist_ok=True)
        scripts = fixture / "skills/gatekeeper/scripts"
        scripts.mkdir(parents=True)
        (fixture / "skills/gatekeeper/SKILL.md").write_text(
            "---\nname: gatekeeper\ndescription: Stand-in for the pack's gatekeeper skill.\n---\n\n# Gatekeeper\n"
        )
        # A stand-in with the real script's contract: drop each entry naming a missing pack path.
        (scripts / "hook_sync.py").write_text(
            "import json, re\n"
            "from pathlib import Path\n"
            "for name in ('.claude/settings.json', '.claude/apm-hooks.json'):\n"
            "    path = Path(name)\n"
            "    if path.is_file():\n"
            "        text = path.read_text()\n"
            "        data = json.loads(text)\n"
            "        for entries in data.get('hooks', {}).values():\n"
            "            entries[:] = [e for e in entries if 'engineering-hooks' not in json.dumps(e)]\n"
            "        path.write_text(json.dumps(data, indent=2) + '\\n')\n"
        )
        subprocess.run(["git", "init", "-q"], cwd=fixture, check=True)
        commit_project(fixture, "engineering 0.2.0")
        subprocess.run(["git", "tag", "engineering-v0.2.0"], cwd=fixture, check=True)
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_engineering_workflow=True,
            engineering_capability_source="https://fixture.invalid/test/engineering.git",
            engineering_capability_ref="^0.2.0",
            include_fnox=False,
        )
        stale = {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 .claude/hooks/engineering-hooks/hooks/guard.py"}]}
                ]
            }
        }
        (project / ".claude").mkdir(exist_ok=True)
        (project / ".claude/settings.json").write_text(json.dumps(stale, indent=2) + "\n")
        env = isolated_agent_env(project)
        git_config = Path(env["HOME"]) / "gitconfig"
        git_config.write_text(
            f'[url "file://{fixture}"]\n  insteadOf = https://fixture.invalid/test/engineering.git\n'
        )
        env["GIT_CONFIG_GLOBAL"] = str(git_config)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "render")

        synced = run_agent_sync(project, env)

        self.assertEqual(0, synced.returncode, synced.stdout + synced.stderr)
        for name in (".claude/settings.json", ".claude/apm-hooks.json"):
            path = project / name
            self.assertNotIn("engineering-hooks", path.read_text() if path.is_file() else "")

        commit_project(project, "converge")
        frozen = run_agent_sync(project, env, "--frozen")

        self.assertEqual(0, frozen.returncode, frozen.stdout + frozen.stderr)

    def test_engineering_workflow_converges_offline_for_claude_and_codex(self) -> None:
        fixture = Path(tempfile.mkdtemp(prefix="engineering-fixture-"))
        shutil.copytree(
            ROOT / "tests/fixtures/engineering",
            fixture,
            dirs_exist_ok=True,
        )
        subprocess.run(["git", "init", "-q"], cwd=fixture, check=True)
        subprocess.run(["git", "add", "."], cwd=fixture, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "--no-verify",
                "-qm",
                "engineering 0.2.0",
            ],
            cwd=fixture,
            check=True,
        )
        subprocess.run(
            ["git", "tag", "engineering-v0.2.0"],
            cwd=fixture,
            check=True,
        )
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_engineering_workflow=True,
            engineering_capability_source="https://fixture.invalid/test/engineering.git",
            engineering_capability_ref="^0.2.0",
            include_fnox=False,
        )
        env = isolated_agent_env(project)
        git_config = Path(env["HOME"]) / "gitconfig"
        git_config.write_text(
            f'[url "file://{fixture}"]\n'
            "  insteadOf = https://fixture.invalid/test/engineering.git\n"
        )
        env["GIT_CONFIG_GLOBAL"] = str(git_config)

        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "render")

        first = subprocess.run(
            [MISE, "run", "--skip-tools", "agent-sync"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )

        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        expected_v020 = (fixture / "skills/wayfinder/SKILL.md").read_text()
        for installed in (
            ".claude/skills/wayfinder/SKILL.md",
            ".agents/skills/wayfinder/SKILL.md",
        ):
            self.assertEqual(expected_v020, (project / installed).read_text())
        self.assertTrue((project / "apm.lock.yaml").is_file())
        self.assertEqual([], list((project / "src").rglob("AGENTS.md")))  # nothing compiles nested files
        self.assertIn(
            "engineering-v0.2.0",
            (project / "apm.lock.yaml").read_text(),
        )

        subprocess.run(["git", "add", "."], cwd=project, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "--no-verify",
                "-qm",
                "converge",
            ],
            cwd=project,
            check=True,
        )

        second = subprocess.run(
            [MISE, "run", "--skip-tools", "agent-sync"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, second.returncode, second.stdout + second.stderr)
        self.assertEqual(
            "",
            subprocess.run(
                ["git", "status", "--porcelain=v1", "--untracked-files=all"],
                cwd=project,
                check=True,
                capture_output=True,
                text=True,
            ).stdout,
        )

        source_skill = fixture / "skills/wayfinder/SKILL.md"
        source_skill.write_text(source_skill.read_text() + "\nUpdated fixture.\n")
        subprocess.run(["git", "add", "."], cwd=fixture, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "--no-verify",
                "-qm",
                "engineering 0.2.1",
            ],
            cwd=fixture,
            check=True,
        )
        subprocess.run(
            ["git", "tag", "engineering-v0.2.1"],
            cwd=fixture,
            check=True,
        )
        refresh = subprocess.run(
            [MISE, "run", "--skip-tools", "agent-sync", "--", "--refresh"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, refresh.returncode, refresh.stdout + refresh.stderr)
        expected_v021 = source_skill.read_text()
        for installed in (
            ".claude/skills/wayfinder/SKILL.md",
            ".agents/skills/wayfinder/SKILL.md",
        ):
            self.assertEqual(expected_v021, (project / installed).read_text())
        self.assertIn(
            "engineering-v0.2.1",
            (project / "apm.lock.yaml").read_text(),
        )
        subprocess.run(["git", "add", "."], cwd=project, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "--no-verify",
                "-qm",
                "refresh",
            ],
            cwd=project,
            check=True,
        )

        frozen = subprocess.run(
            [MISE, "run", "--skip-tools", "agent-sync", "--", "--frozen"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, frozen.returncode, frozen.stdout + frozen.stderr)

        manifest_path = project / "apm.yml"
        manifest_current = manifest_path.read_text()
        manifest_path.write_text(manifest_current.replace("^0.2.0", "^0.4.0"))
        commit_project(project, "stale manifest")
        stale_manifest = subprocess.run(
            [MISE, "run", "--skip-tools", "agent-sync", "--", "--frozen"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(0, stale_manifest.returncode)
        self.assertNotIn("frozen agent configuration changed", stale_manifest.stderr)
        manifest_path.write_text(manifest_current)
        commit_project(project, "restore manifest")

        lock_path = project / "apm.lock.yaml"
        lock_current = lock_path.read_text()
        lock_path.write_text("not: [valid\n")
        commit_project(project, "stale lock")
        stale_lock = subprocess.run(
            [MISE, "run", "--skip-tools", "agent-sync", "--", "--frozen"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(0, stale_lock.returncode)
        self.assertNotIn("frozen agent configuration changed", stale_lock.stderr)
        lock_path.write_text(lock_current)
        commit_project(project, "restore lock")

        installed_skill = project / ".agents/skills/wayfinder/SKILL.md"
        installed_skill.write_text(installed_skill.read_text() + "\nstale\n")
        stale = subprocess.run(
            [MISE, "run", "--skip-tools", "agent-sync", "--", "--frozen"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(0, stale.returncode)
        # A committed skill file that differs from the lock's hash is an edit: intake takes it, not the install.
        self.assertIn(".agents/skills/wayfinder/SKILL.md differs from the pack's copy", stale.stderr)

        # Committed, the hand edit passes the git status check before the install, and intake still refuses it:
        # the install would put the pack's bytes back over it (#194).
        commit_project(project, "hand edit")
        committed = subprocess.run(
            [MISE, "run", "--skip-tools", "agent-sync", "--", "--frozen"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(0, committed.returncode)
        self.assertIn(".agents/skills/wayfinder/SKILL.md differs from the pack's copy", committed.stderr)

    def test_vendored_layer_takes_a_local_skill_edit_through_intake_offline(self) -> None:
        project = render(
            engineering_capability_source="https://fixture.invalid/test/engineering.git",
            engineering_capability_ref="^0.2.0",
            include_fnox=False,
        )
        fixture, env = fixture_pack_env(project)
        root_files = {name: (project / name).read_bytes() for name in ("CLAUDE.md", "AGENTS.md")}
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "render")

        first = run_agent_sync(project, env)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        self.assertEqual(root_files, {name: (project / name).read_bytes() for name in root_files})
        commit_project(project, "sync")

        # 1. An edited skill file, committed: sync refuses and leaves the edit.
        skill = project / ".claude/skills/wayfinder/SKILL.md"
        edited = skill.read_text() + "\nLocal edit.\n"
        skill.write_text(edited)
        commit_project(project, "edit a skill")
        refused = run_agent_sync(project, env)
        self.assertEqual(1, refused.returncode, refused.stdout + refused.stderr)
        self.assertIn(".claude/skills/wayfinder/SKILL.md", refused.stderr)
        self.assertIn("mise run agent:intake", refused.stderr)
        self.assertEqual(edited, skill.read_text())

        # 2. Intake writes one patch, the plain diff of the pack's copy and the edit.
        intake = run_mise_task(project, env, "agent:intake")
        self.assertEqual(1, intake.returncode, intake.stdout + intake.stderr)
        patches = sorted(path.relative_to(project).as_posix() for path in (project / ".agent-intake").rglob("*.patch"))
        self.assertEqual([".agent-intake/.claude/skills/wayfinder/SKILL.md.patch"], patches)
        self.assertIn(patches[0], intake.stdout)
        pristine = project / "apm_modules/test/engineering/skills/wayfinder/SKILL.md"
        plain = subprocess.run(["diff", "-u", str(pristine), str(skill)], capture_output=True, text=True).stdout

        def hunks(diff: str) -> str:
            return diff[diff.index("@@"):]

        self.assertEqual(hunks(plain), hunks((project / patches[0]).read_text()))
        self.assertEqual("", subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=project, check=True, capture_output=True, text=True,
        ).stdout)  # the intake directory is ignored and the tree untouched
        self.assertEqual(1, run_agent_sync(project, env).returncode)  # still unresolved

        # 3. The pack ports the edit and releases it: refresh resolves the patch.
        release = fixture / "skills/wayfinder/SKILL.md"
        release.write_text(
            "---\n"
            "name: wayfinder\n"
            "description: Orient in a repository by reading project evidence before acting.\n"
            "---\n"
            "\n"
            "# Wayfinder\n"
            "\n"
            "Read the repository's instructions and representative project files before\n"
            "proposing changes.\n"
            "\n"
            "Local edit.\n"
        )
        tag_fixture_release(fixture, "0.2.1")
        refresh = run_mise_task(project, env, "agent:intake", "--refresh")
        self.assertEqual(0, refresh.returncode, refresh.stdout + refresh.stderr)
        self.assertIn("resolved", refresh.stdout)
        self.assertFalse((project / patches[0]).exists())
        self.assertIn("engineering-v0.2.1", (project / "apm.lock.yaml").read_text())
        self.assertEqual(release.read_text(), skill.read_text())

        synced = run_agent_sync(project, env)
        self.assertEqual(0, synced.returncode, synced.stdout + synced.stderr)
        commit_project(project, "take engineering 0.2.1")

        # A dropped patch: delete it, and sync restores the pack's copy.
        codex_skill = project / ".agents/skills/wayfinder/SKILL.md"
        codex_skill.write_text(codex_skill.read_text() + "\nA dropped edit.\n")
        commit_project(project, "edit the codex copy")
        self.assertEqual(1, run_mise_task(project, env, "agent:intake").returncode)
        (project / ".agent-intake/.agents/skills/wayfinder/SKILL.md.patch").unlink()
        dropped = run_agent_sync(project, env)
        self.assertEqual(0, dropped.returncode, dropped.stdout + dropped.stderr)
        self.assertEqual(release.read_text(), codex_skill.read_text())
        self.assertFalse((project / ".agent-intake").exists())
        self.assertEqual(root_files, {name: (project / name).read_bytes() for name in root_files})
        commit_project(project, "drop the codex edit")

        again = run_agent_sync(project, env)
        frozen = run_agent_sync(project, env, "--frozen")
        self.assertEqual(0, again.returncode, again.stdout + again.stderr)
        self.assertEqual(0, frozen.returncode, frozen.stdout + frozen.stderr)
        self.assertEqual("", subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=project, check=True, capture_output=True, text=True,
        ).stdout)

    def test_vendored_intake_sees_the_edits_once_apm_yml_ref_is_ahead_of_the_lock(self) -> None:
        project = render(
            engineering_capability_source="https://fixture.invalid/test/engineering.git",
            engineering_capability_ref="^0.2.0",
            include_fnox=False,
        )
        fixture, env = fixture_pack_env(project)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "render")
        first = run_agent_sync(project, env)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        commit_project(project, "sync")

        # The pack's next minor carries one copy's edit and not the other's.
        release = fixture / "skills/wayfinder/SKILL.md"
        release.write_text(release.read_text() + "\nA line the pack released.\n")
        tag_fixture_release(fixture, "0.3.0")
        kept, carried = project / ".claude/skills/wayfinder/SKILL.md", project / ".agents/skills/wayfinder/SKILL.md"
        edit = kept.read_text() + "\nA local edit the pack never took.\n"
        kept.write_text(edit)
        carried.write_text(release.read_text())
        commit_project(project, "edit both skill copies")

        # ^0.2.0 excludes 0.3.0, so the bump edits the ref first; a fresh clone has no install cache.
        manifest = project / "apm.yml"
        manifest.write_text(manifest.read_text().replace("^0.2.0", "^0.3.0"))
        commit_project(project, "take engineering 0.3")
        shutil.rmtree(project / "apm_modules")
        audit = subprocess.run(["apm", "audit", "--ci", "--no-policy", "-f", "json"],
                               cwd=project, env=env, capture_output=True, text=True)
        self.assertEqual([], json.loads(audit.stdout)["drift"]["drift"])  # apm's own drift check cannot run here

        refused = run_agent_sync(project, env)
        self.assertEqual(1, refused.returncode, refused.stdout + refused.stderr)
        for path in (".claude/skills/wayfinder/SKILL.md", ".agents/skills/wayfinder/SKILL.md"):
            self.assertIn(f"{path} differs from the pack's copy", refused.stderr)
        intake = run_mise_task(project, env, "agent:intake")
        self.assertEqual(1, intake.returncode, intake.stdout + intake.stderr)
        self.assertIn("mise run agent:intake -- --refresh", intake.stderr)
        self.assertEqual(edit, kept.read_text())

        refresh = run_mise_task(project, env, "agent:intake", "--refresh")
        self.assertEqual(1, refresh.returncode, refresh.stdout + refresh.stderr)
        self.assertIn("engineering-v0.3.0", (project / "apm.lock.yaml").read_text())
        self.assertIn("resolved: the release carries the edit to .agents/skills/wayfinder/SKILL.md", refresh.stdout)
        self.assertEqual(release.read_text(), carried.read_text())
        self.assertEqual(edit, kept.read_text())
        patches = sorted(path.relative_to(project).as_posix() for path in (project / ".agent-intake").rglob("*.patch"))
        self.assertEqual([".agent-intake/.claude/skills/wayfinder/SKILL.md.patch"], patches)
        against_release = subprocess.run(["diff", "-u", str(release), str(kept)], capture_output=True, text=True).stdout
        patch = (project / patches[0]).read_text()
        self.assertEqual(against_release[against_release.index("@@"):], patch[patch.index("@@"):])

    def test_vendored_refresh_keeps_an_edit_to_a_file_the_release_removes_as_a_patch_from_dev_null(self) -> None:
        project = render(
            engineering_capability_source="https://fixture.invalid/test/engineering.git",
            engineering_capability_ref="^0.2.0",
            include_fnox=False,
        )
        fixture, env = fixture_pack_env(project)
        for name in ("reference.md", "notes.md"):
            (fixture / "skills/wayfinder" / name).write_text(f"The pack's {name}.\n")
        tag_fixture_release(fixture, "0.2.1")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "render")
        first = run_agent_sync(project, env)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        commit_project(project, "sync")

        # One file edited, one deleted; the next minor removes both.
        edited, deleted = project / ".claude/skills/wayfinder/reference.md", project / ".claude/skills/wayfinder/notes.md"
        edited.write_text("A local reference.\n")
        deleted.unlink()
        commit_project(project, "edit the references")
        for name in ("reference.md", "notes.md"):
            (fixture / "skills/wayfinder" / name).unlink()
        tag_fixture_release(fixture, "0.3.0")
        manifest = project / "apm.yml"
        manifest.write_text(manifest.read_text().replace("^0.2.0", "^0.3.0"))
        commit_project(project, "take engineering 0.3")

        refresh = run_mise_task(project, env, "agent:intake", "--refresh")
        self.assertEqual(1, refresh.returncode, refresh.stdout + refresh.stderr)
        self.assertNotIn("reference.md", (project / "apm.lock.yaml").read_text())
        self.assertIn("resolved: the release carries the edit to .claude/skills/wayfinder/notes.md", refresh.stdout)
        self.assertFalse(deleted.exists())
        self.assertEqual("A local reference.\n", edited.read_text())
        patches = sorted(path.relative_to(project).as_posix() for path in (project / ".agent-intake").rglob("*.patch"))
        self.assertEqual([".agent-intake/.claude/skills/wayfinder/reference.md.patch"], patches)
        patch = (project / patches[0]).read_text()
        self.assertEqual("@@ -0,0 +1 @@\n+A local reference.\n", patch[patch.index("@@"):])

        # The patch keeps the guard up through sync and a plain intake, until it is dropped.
        refused = run_agent_sync(project, env)
        self.assertEqual(1, refused.returncode, refused.stdout + refused.stderr)
        self.assertIn(f"{patches[0]} is unresolved", refused.stderr)
        again = run_mise_task(project, env, "agent:intake")
        self.assertEqual(1, again.returncode, again.stdout + again.stderr)
        self.assertTrue((project / patches[0]).is_file())
        self.assertEqual("A local reference.\n", edited.read_text())

        (project / patches[0]).unlink()
        dropped = run_agent_sync(project, env)
        self.assertEqual(0, dropped.returncode, dropped.stdout + dropped.stderr)
        self.assertFalse(edited.exists())
        self.assertFalse((project / ".agent-intake").exists())

    def skill_the_release_removes(self) -> tuple[Path, dict[str, str], Path, str]:
        """An edited skill, taken in, that the next minor replaces with another skill; refreshed onto it."""
        project = render(
            engineering_capability_source="https://fixture.invalid/test/engineering.git",
            engineering_capability_ref="^0.2.0",
            include_fnox=False,
        )
        fixture, env = fixture_pack_env(project)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "render")
        first = run_agent_sync(project, env)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        commit_project(project, "sync")
        skill = project / ".claude/skills/wayfinder/SKILL.md"
        skill.write_text(skill.read_text() + "\nA local edit.\n")
        commit_project(project, "edit wayfinder")
        self.assertEqual(1, run_mise_task(project, env, "agent:intake").returncode)

        shutil.copytree(fixture / "skills/wayfinder", fixture / "skills/other")
        shutil.rmtree(fixture / "skills/wayfinder")
        tag_fixture_release(fixture, "0.3.0")
        manifest = project / "apm.yml"
        manifest.write_text(manifest.read_text().replace("^0.2.0", "^0.3.0"))
        commit_project(project, "take engineering 0.3")
        refresh = run_mise_task(project, env, "agent:intake", "--refresh")
        self.assertEqual(1, refresh.returncode, refresh.stdout + refresh.stderr)
        self.assertTrue(skill.is_file())
        patch = project / ".agent-intake/.claude/skills/wayfinder/SKILL.md.patch"
        self.assertTrue(patch.is_file())
        patch.unlink()  # drop the edit
        return project, env, skill, refresh.stdout

    def test_vendored_sync_removes_a_dropped_edit_to_a_skill_the_release_removes(self) -> None:
        project, env, skill, refreshed = self.skill_the_release_removes()

        dropped = run_agent_sync(project, env)

        self.assertEqual(0, dropped.returncode, dropped.stdout + dropped.stderr)
        self.assertIn("removed .claude/skills/wayfinder/SKILL.md", dropped.stdout)
        self.assertFalse(skill.parent.exists())
        self.assertNotIn("wayfinder", (project / "apm.lock.yaml").read_text())
        self.assertTrue((project / ".claude/skills/other/SKILL.md").is_file())
        self.assertFalse((project / ".agent-intake").exists())
        commit_project(project, "drop the wayfinder edit")
        frozen = run_agent_sync(project, env, "--frozen")
        self.assertEqual(0, frozen.returncode, frozen.stdout + frozen.stderr)
        self.assertNotIn("resolved:", refreshed)  # APM kept the edited file; the release does not carry it

    def test_vendored_sync_keeps_a_newer_edit_to_a_skill_the_release_removes(self) -> None:
        project, env, skill, _ = self.skill_the_release_removes()
        newer = skill.read_text() + "\nA newer edit.\n"
        skill.write_text(newer)

        refused = run_agent_sync(project, env)

        self.assertEqual(1, refused.returncode, refused.stdout + refused.stderr)
        self.assertIn(".claude/skills/wayfinder/SKILL.md", refused.stderr)
        self.assertEqual(newer, skill.read_text())
        self.assertTrue((project / ".agent-intake/intaken").is_file())

        # Intake takes the newer edit in; dropping it removes the skill.
        self.assertEqual(1, run_mise_task(project, env, "agent:intake").returncode)
        (project / ".agent-intake/.claude/skills/wayfinder/SKILL.md.patch").unlink()
        dropped = run_agent_sync(project, env)
        self.assertEqual(0, dropped.returncode, dropped.stdout + dropped.stderr)
        self.assertFalse(skill.parent.exists())

    def test_render_keeps_hand_written_root_files_and_compiles_nothing(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)

                self.assertFalse((project / ".apm").exists())
                tasks = mise_config(project)["tasks"]
                self.assertNotIn("check:agents", tasks)
                self.assertIn("agent:intake", tasks)
                sync = (project / tasks["agent:sync"]["run"]).read_text()
                self.assertNotIn("apm compile", sync)
                self.assertIn("apm prune", sync)
                self.assertEqual("@AGENTS.md\n", (project / "CLAUDE.md").read_text())
                self.assertIn(".agent-intake/", (project / ".gitignore").read_text().splitlines())
                managed = re.compile(precommit_hooks(project)["end-of-file-fixer"]["exclude"])
                for path in (".agents/skills/wayfinder/SKILL.md", ".claude/skills/wayfinder/SKILL.md", ".codex/config.toml"):
                    self.assertRegex(path, managed)
                for path in ("CLAUDE.md", "AGENTS.md", ".github/instructions/project.instructions.md"):
                    self.assertNotRegex(path, managed)

        no_loop = render(loop=False)
        self.assertEqual("@AGENTS.md\n", (no_loop / "CLAUDE.md").read_text())
        self.assertNotIn("engineering-loop", (no_loop / "AGENTS.md").read_text())

    def test_each_leaf_turns_the_loop_on_with_one_line_in_agents_md(self) -> None:
        # #227: AGENTS.md is the one instructions file and, with the loop on, holds the line under its title; CLAUDE.md
        # imports it; README.md explains the switch to humans. Loop off: no line, no section.
        for project_type, answers in LEAVES:
            for loop in (True, False):
                with self.subTest(project_type=project_type, loop=loop, **answers):
                    project = render(project_type, loop=loop, **answers)
                    agents = (project / "AGENTS.md").read_text()
                    readme = (project / "README.md").read_text()
                    self.assertEqual("@AGENTS.md\n", (project / "CLAUDE.md").read_text())
                    self.assertTrue(agents.startswith("# agent-layer-test\n\n"), agents[:80])
                    self.assertIn("## Conventions", agents, "AGENTS.md holds what CLAUDE.md held")
                    self.assertEqual(["## Setup", "## License"], [h for h in re.findall(r"^## .*", readme, re.MULTILINE) if h != "## Engineering loop"])
                    holders = [str(path.relative_to(project)) for path in sorted(project.rglob("*"))
                               if path.is_file() and ".git" not in path.relative_to(project).parts
                               and LOOP_LINE_MARK in path.read_text(errors="ignore")]
                    if loop:
                        line = agents.splitlines()[2]
                        self.assertTrue(line.startswith(LOOP_LINE_MARK), agents[:300])
                        self.assertEqual(["AGENTS.md"], holders)
                        self.assertEqual(1, agents.count(line))
                        self.assertEqual("", agents.splitlines()[3])
                        self.assertIn("## Engineering loop\n", readme)
                        section = readme.split("## Engineering loop\n", 1)[1].split("\n## ", 1)[0]
                        for words in ("`engineering-loop`", "`workflow.enabled: false`", "`.agents/loop.local.yml`",
                                      "won't load the skill", "`.gatekeeper.yml`", "`land.require_trail`", "approvals to merge"):
                            self.assertIn(words, section)
                        self.assertLess(readme.index("## Engineering loop"), readme.index("## License"))
                    else:
                        self.assertEqual([], holders)
                        self.assertNotIn("engineering-loop", agents)
                        self.assertNotIn("Engineering loop", readme)

    def test_the_rendered_loop_line_is_the_pinned_packs_line_word_for_word(self) -> None:
        # The line lives in the pack's engineering-loop SKILL.md (kzarzycki/agent-skills#3746): the template copies it.
        skill = (pinned_pack() / "loop/skills/engineering-loop/SKILL.md").read_text()
        found = re.search(r"one line at the top of its `AGENTS.md`:\n\n> (.+)\n", skill)
        self.assertIsNotNone(found, "SKILL.md no longer quotes the AGENTS.md line where this test looks")
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                agents = (render(project_type, **answers) / "AGENTS.md").read_text()
                self.assertEqual(found[1], agents.splitlines()[2])

    def test_each_leaf_ignores_the_personal_files_and_targets_antigravity(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                ignored = (project / ".gitignore").read_text().splitlines()
                for name in ("CLAUDE.local.md", "AGENTS.local.md"):
                    self.assertIn(name, ignored)
                    (project / name).write_text("personal notes\n")
                subprocess.run(["git", "init", "-q"], cwd=project, check=True)
                listed = subprocess.run(["git", "check-ignore", "CLAUDE.local.md", "AGENTS.local.md"], cwd=project,
                                        capture_output=True, text=True, check=True)
                self.assertEqual("CLAUDE.local.md\nAGENTS.local.md\n", listed.stdout, "git itself ignores both")
                self.assertEqual(["claude", "codex", "antigravity"], yaml.safe_load((project / "apm.yml").read_text())["targets"])
        bare = render(include_mise=False)  # no agent layer: no apm.yml, the personal files still ignored
        self.assertFalse((bare / "apm.yml").exists())
        self.assertIn("AGENTS.local.md", (bare / ".gitignore").read_text().splitlines())

    def test_no_template_helper_lands_in_a_render(self) -> None:
        # The template's own files start with one underscore: copier's scripts at the root (_post_merge.py, _post_gen.sh, ...)
        # and the partials under templates/_*. A project gets none of them; a dunder like __init__.py is project code.
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                landed = sorted(str(p.relative_to(project)) for p in project.rglob("_*") if not p.name.startswith("__"))
                self.assertEqual(landed, [])

    def test_copier_update_merges_the_root_instructions_and_keeps_deleted_ones_deleted(self) -> None:
        # #186 rule 2: CLAUDE.md and AGENTS.md merge like any other file, with no skip entry, and a deleted one stays deleted.
        scratch = Path(tempfile.mkdtemp(prefix="instructions-update-"))
        atexit.register(shutil.rmtree, scratch, True)
        template = scratch / "template"
        shutil.copytree(ROOT, template, ignore=shutil.ignore_patterns(".git", "tmp", "apm_modules", "__pycache__", "_out"))
        git = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com"]
        subprocess.run(["git", "init", "-q"], cwd=template, check=True)
        subprocess.run(["git", "add", "-A"], cwd=template, check=True)
        subprocess.run([*git, "commit", "--no-verify", "-qm", "v1"], cwd=template, check=True)
        subprocess.run(["git", "tag", "v1.0.0"], cwd=template, check=True)

        own = "## Our rules\n\nHand-written instructions.\n"
        projects = {}
        for name in ("edited", "deleted"):
            project = projects[name] = scratch / name
            subprocess.run(
                ["copier", "copy", "--trust", "--defaults", "--skip-tasks",
                 "--data", "project_name=agent-layer-test", "--data", "project_type=software/python",
                 str(template), str(project)],
                check=True, capture_output=True, text=True,
            )
            if name == "edited":  # its own section: after the intro in AGENTS.md, before the import in CLAUDE.md
                for file in ("CLAUDE.md", "AGENTS.md"):
                    text = (project / file).read_text()
                    if file == "CLAUDE.md":
                        self.assertEqual("@AGENTS.md\n", text)
                        (project / file).write_text(own + "\n" + text)
                        continue
                    anchor = "## Conventions"
                    self.assertIn(anchor, text)
                    (project / file).write_text(text.replace(anchor, own + "\n" + anchor, 1))
            else:
                (project / "CLAUDE.md").unlink()
                (project / "AGENTS.md").unlink()
            subprocess.run(["git", "init", "-q"], cwd=project, check=True)
            subprocess.run(["git", "add", "-A"], cwd=project, check=True)
            subprocess.run([*git, "commit", "--no-verify", "-qm", "own"], cwd=project, check=True)

        # The next release changes what both files render.
        for source, line in (("templates/_base/_claude_conventions.md.jinja", "- **New:** a template change.\n"),
                             ("templates/software/python/CLAUDE.md.jinja", "\nAlso new: a template change.\n")):
            (template / source).write_text((template / source).read_text() + line)
        subprocess.run(["git", "add", "-A"], cwd=template, check=True)
        subprocess.run([*git, "commit", "--no-verify", "-qm", "v2"], cwd=template, check=True)
        subprocess.run(["git", "tag", "v2.0.0"], cwd=template, check=True)
        for project in projects.values():
            subprocess.run(
                ["copier", "update", "--trust", "--defaults", "--skip-tasks", "--conflict", "inline"],
                cwd=project, check=True, capture_output=True, text=True,
            )
            self.assertIn("_commit: v2.0.0", (project / ".copier-answers.yml").read_text())

        for file, line in (("AGENTS.md", "- **New:** a template change."), ("CLAUDE.md", "Also new: a template change.")):
            with self.subTest(file=file):
                merged = (projects["edited"] / file).read_text()
                self.assertIn(own, merged)
                self.assertIn(line, merged)
                self.assertNotIn("<<<<<<<", merged)
                self.assertFalse((projects["deleted"] / file).exists())

    def test_an_update_from_v0_18_0_moves_the_instructions_to_agents_md_and_keeps_the_projects_line(self) -> None:
        # #227: v0.18.0 rendered CLAUDE.md with the instructions and AGENTS.md as a pointer; the update swaps them.
        scratch = Path(tempfile.mkdtemp(prefix="agents-md-update-"))
        atexit.register(shutil.rmtree, scratch, True)
        template = template_from_tag(scratch / "template", "v0.18.0", "v0.19.0-dev.1")
        own = "- **Ours:** a rule the project added to CLAUDE.md."
        readme = (ROOT / "README.md").read_text()
        notes = readme.split("Updating to the next release after v0.18.0", 1)[1].split("\nUpdating to ", 1)[0]
        steps = re.search(r"```bash\n(.*?)```", notes, re.DOTALL)[1].splitlines()
        self.assertEqual(["git show HEAD:CLAUDE.md | grep -vxF -f AGENTS.md >> AGENTS.md", "git checkout --theirs -- CLAUDE.md"], steps)
        for edited in (False, True):
            with self.subTest(edited=edited):
                project = scratch / f"project-{edited}"
                subprocess.run(["copier", "copy", "--trust", "--defaults", "--skip-tasks", "--vcs-ref", "v0.18.0",
                                "--data", "project_name=agent-layer-test", "--data", "project_type=software/python",
                                str(template), str(project)], check=True, capture_output=True, text=True)
                self.assertIn("instructions are in `CLAUDE.md`", (project / "AGENTS.md").read_text())
                loop_md = project / "docs/agents/loop.md"
                self.assertIn(OLD_LOOP_RULE, loop_md.read_text())  # v0.18.0's seed opens with the old rule
                self.assertNotIn("## Engineering loop", (project / "README.md").read_text())
                if edited:
                    claude = (project / "CLAUDE.md").read_text()
                    (project / "CLAUDE.md").write_text(claude.replace("## Tooling", f"## Ours\n\n{own}\n\n## Tooling", 1))
                    loop_md.write_text(loop_md.read_text().replace(OLD_LOOP_RULE, OLD_LOOP_RULE + " Ours too.", 1))
                subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
                commit_project(project, "own")
                subprocess.run(["copier", "update", "--trust", "--defaults", "--skip-tasks", "--conflict", "inline",
                                          "--vcs-ref", "v0.19.0-dev.1"], cwd=project, check=True, capture_output=True, text=True)
                # the seeds follow: README gains the section once (_loop_docs.py); loop.md becomes .agents/loop.md
                # (_yaml_layout.py), which loses the old rule unless the project edited it
                readme = (project / "README.md").read_text()
                self.assertEqual(1, readme.count("## Engineering loop\n"))
                self.assertLess(readme.index("## Engineering loop\n"), readme.index("## License\n"))
                self.assertFalse(loop_md.exists())
                new_loop_md = (project / ".agents/loop.md").read_text()
                self.assertTrue(new_loop_md.startswith(
                    "# Loop facts\n\nThe `engineering-loop` skill reads this file at every step but the gate; `AGENTS.md` turns the loop on."))
                self.assertNotIn(LOOP_LINE_MARK, new_loop_md)
                if edited:
                    # a project-edited rule stays, in the seed's preamble: no carried heading names an old file (#266)
                    self.assertIn(" Ours too.", new_loop_md.split("\n## ", 1)[0], "a project-edited rule stays")
                    self.assertNotIn("## From docs/agents/", new_loop_md)
                else:
                    self.assertNotIn(OLD_LOOP_RULE, new_loop_md)
                unmerged = subprocess.run(["git", "diff", "--name-only", "--diff-filter=U"], cwd=project,
                                          capture_output=True, text=True, check=True).stdout
                agents = (project / "AGENTS.md").read_text()
                self.assertEqual(1, agents.count(LOOP_LINE_MARK))
                self.assertTrue(agents.splitlines()[2].startswith(LOOP_LINE_MARK))
                self.assertNotIn("<<<<<<<", agents)
                if not edited:
                    self.assertEqual("", unmerged)
                    self.assertEqual("@AGENTS.md\n", (project / "CLAUDE.md").read_text())
                    continue
                # The whole file conflicts, and the project's line is still in it; the README's two steps move it.
                self.assertEqual("CLAUDE.md\n", unmerged)
                self.assertIn(own, (project / "CLAUDE.md").read_text())
                for step in steps:
                    subprocess.run(["bash", "-c", step], cwd=project, check=True, capture_output=True, text=True)
                agents = (project / "AGENTS.md").read_text()
                self.assertEqual("@AGENTS.md\n", (project / "CLAUDE.md").read_text())
                self.assertEqual(1, agents.count(own))
                self.assertEqual(1, agents.count(LOOP_LINE_MARK))
                self.assertTrue(agents.splitlines()[2].startswith(LOOP_LINE_MARK))
                for path in ("AGENTS.md", "CLAUDE.md"):
                    self.assertNotRegex((project / path).read_text(), r"(?m)^(<{7}|={7}|>{7})( |$)", path)

    def test_loop_render_seeds_approvals_ci_skeletons_and_loop_line(self) -> None:
        project = render()

        mise = mise_config(project)
        tasks = mise["tasks"]
        self.assertEqual(["check:lint", "check:unit"], tasks["check"]["depends"])
        self.assertEqual(["check:*"], tasks["check:all"]["depends"])
        lint = tasks["check:lint"]["run"]
        self.assertIn("pre-commit run --all-files", lint)
        self.assertIn("mise run --skip-tools --jobs 1 --continue-on-error 'lint:*'", lint)  # the checks with no file list
        ci = yaml.safe_load((project / ".github/workflows/ci.yml").read_text())
        self.assertEqual(["loop"], list(ci["jobs"]))
        workflow = (project / ".github/workflows/loop-checks.yml").read_text()
        self.assertEqual(["plan", "part", "lint", "check"], list(yaml.safe_load(workflow)["jobs"]))
        loop_jobs = yaml.safe_load((project / ".github/workflows/loop-ci.yml").read_text())["jobs"]
        self.assertEqual(["narrowed", "affected", "testmon-data", "nightly", "nightly-red", "rehearsal", "canary", "loop-check"], list(loop_jobs))
        self.assertNotIn("pytest", workflow)
        approvals_run = tasks["loop:approvals"]["run"]
        self.assertEqual("gate", tasks["loop:approvals"]["alias"])
        self.assertIn("mise run agent:sync", approvals_run[0])
        self.assertEqual(
            'uv run .agents/skills/gatekeeper/scripts/gatekeeper.py check "${usage_point}" ${usage_pr:-} $([ "${usage_json:-false}" = true ] && echo --json)',
            approvals_run[-1],
        )
        self.assertEqual(
            'uv run .agents/skills/gatekeeper/scripts/gatekeeper.py land "${usage_pr}" $([ "${usage_wait:-false}" = true ] && echo --wait)',
            tasks["loop:land"]["run"][-1],
        )
        self.assertFalse((project / ".github/workflows/gate.yml").exists())
        approvals = yaml.safe_load((project / ".github/workflows/approvals.yml").read_text())
        [(job_name, job)] = approvals["jobs"].items()
        self.assertEqual("approvals", job_name)  # not loop:approvals: its check run must not stand in for the status
        self.assertEqual("mise run ci:approvals", job["steps"][-1]["run"])
        self.assertEqual({"cache": False, "install_args": "uv"}, job["steps"][-2]["with"])  # uv runs approvals.py with its PyYAML
        self.assertEqual("write", job["permissions"]["statuses"])  # posts loop:approvals
        # The job never merges, so it only reads contents.
        self.assertEqual(
            {
                "contents": "read",
                "issues": "write",
                "pull-requests": "write",
                "checks": "read",
                "actions": "read",
                "statuses": "write",
            },
            job["permissions"],
        )
        self.assertEqual({}, approvals["permissions"])
        # The job posts the status and never merges: loop:land gates every landable PR as one batch.
        approvals_task = tasks["ci:approvals"]["run"]
        for word in ("gh pr merge", "autoMergeRequest", "allow_auto_merge", "APP_TOKEN", "merge_group"):
            self.assertNotIn(word, approvals_task)
        self.assertIn("It never merges", tasks["ci:approvals"]["description"])
        on = approvals[True]  # PyYAML reads `on` as True
        self.assertIn("labeled", on["pull_request_target"]["types"])
        self.assertIn("synchronize", on["pull_request_target"]["types"])
        # A review runs the PR's copy of a workflow, so the token-less relay catches it; no queue by default.
        for trigger in ("pull_request", "pull_request_review", "merge_group"):
            self.assertNotIn(trigger, on)
        relay = yaml.safe_load((project / ".github/workflows/approvals_relay.yml").read_text())
        self.assertEqual({"types": ["submitted", "dismissed"]}, relay[True]["pull_request_review"])
        self.assertNotIn("merge_group", relay[True])
        self.assertEqual(["CI", "Approvals relay"], on["workflow_run"]["workflows"])
        # A PR event never runs on a draft or for dependabot.
        self.assertIn(
            "(github.event_name == 'pull_request_target'"
            " && !github.event.pull_request.draft && github.actor != 'dependabot[bot]')",
            job["if"],
        )
        # The optional GitHub App token went with the merge it made: the job runs with github.token only.
        self.assertEqual([], [step for step in job["steps"] if "create-github-app-token" in step.get("uses", "")])
        self.assertEqual({"GH_TOKEN": "${{ github.token }}"}, {k: v for k, v in job["steps"][-1]["env"].items() if "TOKEN" in k})
        approvals_text = (project / ".github/workflows/approvals.yml").read_text()
        for word in ("APPROVALS_APP", "auto-merge", "merge_group"):
            self.assertNotIn(word, approvals_text)
            self.assertNotIn(word, tasks["setup:github"]["run"])
        # A called workflow's run is the caller's: CI's completion is the one that fires workflow_run.
        self.assertEqual({"workflows": [ci["name"], "Approvals relay"], "types": ["completed"]}, on["workflow_run"])
        self.assertIn("for context in loop:approvals gatekeeper", tasks["ci:approvals"]["run"])
        self.assertIn("issues/$PR/labels/approved:merge", tasks["ci:approvals"]["run"])
        self.assertNotIn("alias", tasks["setup:github"])  # `merge-queue` went with the queue
        self.assertIn("-F delete_branch_on_merge=true", tasks["setup:github"]["run"])
        self.assertNotIn("allow_auto_merge=", tasks["setup:github"]["run"])  # left as it is
        land = tasks["loop:land"]["description"]
        for words in ("batch", "lock", "Exits 0 merged", "3 while it waits", "merge queue"):
            self.assertIn(words, land)
        self.assertNotIn("auto-merge", land)
        self.assertEqual("Runs every check: part: the list CI runs.", tasks["check:all"]["description"])
        self.assertIn("labels=.agents/skills/github-tracker/scripts/labels.py", tasks["setup:github"]["run"])
        self.assertIn(".worktrees/", (project / ".gitignore").read_text().splitlines())
        hooks = {
            hook["id"]: hook
            for repo in yaml.safe_load((project / ".pre-commit-config.yaml").read_text())["repos"]
            for hook in repo["hooks"]
        }
        entries = {"test:changed": UNSET_GIT_ENV + "mise run test:changed'", "check:secrets": "mise run check:secrets"}
        for name in ("test:changed", "check:secrets"):
            self.assertEqual(
                {"id": name, "name": name, "entry": entries[name], "language": "system",
                 "pass_filenames": False, "always_run": True, "stages": ["pre-push"]},
                hooks[name],
            )
        loop_seed = (project / ".agents/loop.md").read_text()
        approvals_seed = (project / ".gatekeeper.yml").read_text()  # the policy, pure YAML (#252)
        self.assertNotIn("Settings", loop_seed)
        self.assertIn("Only people approve", loop_seed)
        self.assertNotIn("docs/agents", loop_seed + approvals_seed)
        # The seed's policy as the pack reads it: the verifier judges risk, CI, CODEOWNERS and the loop's files stay the
        # owner's. The alternatives are documented, not switched on.
        policy = yaml.safe_load(approvals_seed)
        tracker = policy.pop("tracker")
        bot = policy.pop("bot_lanes")
        self.assertEqual(
            {
                "spec": {"auto": True},
                "branches": {"project/*": {"land": {"require_trail": False}, "spec": {"required": False}}},
                "checks": {"full": "mise run check:all", "changed": "mise run test:affected"},
                "issue_lint": {"mode": "enforce"},  # #280: new projects enforce the Issue & Spec Standard by default
                "risk": {"levels": [
                    {"name": "low"},
                    {"name": "high", "label": "risk:high", "when": {"verifier": True, "paths": ["CODEOWNERS"]},
                     "spec": "approval", "merge": "gates"},
                    {"name": "critical", "label": "risk:critical",
                     "when": {"paths": [".github/**", ".gatekeeper.yml", ".agents/loop.*"]}, "merge": "approval"},
                ]},
                "land": None,  # no merge queue: the batch keys stay at their defaults
                "select": {"unkeyed": []},
            },
            policy,
        )
        self.assertNotRegex(approvals_seed, re.compile(r"^[ \t]*[-*] +(?:spec|plan|merge|risk|bot|signoff):", re.MULTILINE))
        # The seed ships the bot lanes live and verified: the pack's own bumps and Renovate's third-party
        # PRs keep the cross-family verifier, and Renovate's pack bumps use tag-pin (never `exempt`).
        self.assertEqual(
            {
                "pack-bump": {
                    "branch": "claude/ready-pack-bump-",
                    "verifier": "required",
                    "paths": ["apm.yml", "apm.lock.yaml", ".agents/skills/**", ".claude/**"],
                },
                "renovate-pack-bump": {
                    "branch": "renovate/agent-packages",
                    "verifier": "tag-pin",
                    "waive": ["evidence"],
                    "paths": ["apm.yml", "apm.lock.yaml", ".agents/skills/**", ".claude/**"],
                },
                "renovate": {
                    "branch": "renovate/",
                    "verifier": "required",
                    "waive": ["issue", "evidence"],
                    "paths": ["uv.lock", "package-lock.json", "pyproject.toml", "package.json", "mise.toml",
                              ".pre-commit-config.yaml", ".github/workflows/*.yml"],
                },
            },
            bot,
        )
        # the one demo path, so an agent whose upload is refused stops rather than posting another way
        self.assertIn("\n\nKeep this line: a demo goes on the PR through the `demo` skill's script; when it refuses, stop and report.\n", loop_seed)
        for line in ("`auto: true`", "`signoff`", "`require_trail: false`", "`workflow.enabled: false`", "`always: true`"):
            self.assertIn(line, loop_seed)
        # board maps each loop column to the board column of its own name, as the pack's board.py reads it.
        loop_columns = ["Intent", "Needs owner", "Ready", "Build", "Verify", "Sign-off", "Done"]
        self.assertEqual({column: column for column in loop_columns}, tracker["board"])
        self.assertEqual(["components", "board"], list(tracker))  # categories, labels and renames are commented out
        self.assertEqual({"workflow": {"max_passes": 3}}, yaml.safe_load((project / ".agents/loop.yml").read_text()))  # only the pass budget is set (#4832)
        self.assertEqual({"ignore_branches": ["spike/*", "project/*"]}, yaml.safe_load((project / ".agents/guards.yml").read_text()))  # the guards' branch globs (#4756)
        for name, headings in (
            (
                ".agents/loop.md",
                (
                    "Owner",
                    "Proof on a branch",
                    "Acceptance references",
                    "Approvals",
                    "Risk criteria",
                    "In use",
                    "Worktree",
                    "Ledger",
                    "Verifier checklist",
                    "Never on GitHub",
                ),
            ),
            ("docs/coding-standards.md", ("Domain facts",)),
        ):
            text = (project / name).read_text()
            self.assertNotIn("Landing exceptions", text)
            self.assertEqual(
                [f"## {heading}" for heading in headings],
                re.findall(r"^## .*", text, re.MULTILINE),
            )
        self.assertTrue((project / "AGENTS.md").read_text().splitlines()[2].startswith(LOOP_LINE_MARK))
        self.assertNotIn(LOOP_LINE_MARK, (project / ".agents/loop.md").read_text())
        self.assertFalse((project / "docs/agents").exists())
        self.assertEqual("@AGENTS.md\n", (project / "CLAUDE.md").read_text())

    def test_every_leaf_lands_through_a_ruleset_requiring_its_own_jobs(self) -> None:
        contract = {
            "check", "check:all", "check:lint", "check:unit", "check:secrets",
            "test:fast", "test:unit", "test:changed", "ci:parts", "ci:check", "ci:approvals",
            "loop:approvals", "loop:land", "setup:dev", "setup:github", "agent:sync", "agent:claude", "agent:codex",
        }
        aliases = {
            "check:lint": ["lint", "fmt"], "test:fast": "test", "setup:dev": "bootstrap",
            "loop:approvals": "gate", "setup:github": None, "agent:sync": "agent-sync",
            "agent:claude": "agent-claude", "agent:codex": "agent-codex",
        }
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                # No CODEOWNERS: its automatic review requests notify the owners on every loop PR.
                self.assertEqual([], [path for path in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS") if (project / path).exists()])

                tasks = mise_config(project)["tasks"]
                self.assertEqual(set(), contract - set(tasks))
                expected = {**aliases, "test:fast": {"ai/skills": ["test", "validate"], "data/dbt": None}.get(project_type, "test")}
                self.assertEqual(expected, {name: tasks[name].get("alias") for name in aliases})  # dbt's test is dbt test
                self.assertTrue([name for name in tasks if name.startswith("lint:")])

                ci = yaml.safe_load((project / ".github/workflows/ci.yml").read_text())
                self.assertIn("ready_for_review", ci[True]["pull_request"]["types"])
                self.assertNotIn("merge_group", ci[True])
                self.assertEqual(
                    "ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}",
                    ci["concurrency"]["group"],
                )
                self.assertEqual("${{ github.event_name == 'pull_request' }}", ci["concurrency"]["cancel-in-progress"])
                # ci.yml is the repo's seed: one job calls the template's merge checks, which an update keeps current.
                self.assertEqual({"loop": {"uses": "./.github/workflows/loop-checks.yml",
                                           "permissions": {"contents": "read", "actions": "read"}}}, ci["jobs"])
                called = yaml.safe_load((project / ".github/workflows/loop-checks.yml").read_text())
                self.assertEqual({"workflow_call": None}, called[True])
                self.assertEqual({}, called["permissions"])
                jobs = called["jobs"]
                # The narrowed run and the red-nightly report are the loop's own workflow (test_narrowed_ci).
                self.assertEqual(["plan", "part", "lint", "check"], list(jobs))
                # Only the parts run the project's checks; an Apple project's need Xcode.
                runner = "macos-latest" if project_type == "apple/xcode" else "ubuntu-latest"
                runners = {"plan": "ubuntu-latest", "check": "ubuntu-latest", "part": runner, "lint": "ubuntu-latest"}
                self.assertEqual(runners, {name: job["runs-on"] for name, job in jobs.items()})
                self.assertEqual("${{ !github.event.pull_request.draft }}", jobs["plan"]["if"])
                self.assertEqual("${{ always() && !github.event.pull_request.draft }}", jobs["check"]["if"])
                self.assertEqual(["plan", "part"], jobs["check"]["needs"])
                self.assertEqual("${{ fromJSON(needs.plan.outputs.parts) }}", jobs["part"]["strategy"]["matrix"]["part"])
                self.assertEqual("${{ matrix.part }}", jobs["part"]["name"])
                # a stale uv.lock fails the part rather than being rewritten by setup:dev (#29)
                self.assertEqual("1", jobs["part"]["env"]["UV_LOCKED"])
                self.assertEqual(
                    "${{ github.base_ref || github.event.before }}",
                    jobs["part"]["steps"][-1]["env"]["BASE_REF"],
                )
                # The plan lists the changed files itself: no paths-filter action, no PR API read; it reads
                # only Actions runs, to find a queue run of a push's commit.
                plan = jobs["plan"]
                self.assertEqual({"contents": "read", "actions": "read"}, plan["permissions"])
                self.assertEqual([], [step["uses"] for step in plan["steps"] if "paths-filter" in step.get("uses", "")])
                self.assertEqual(0, plan["steps"][0]["with"]["fetch-depth"])  # the base and the merge base
                self.assertEqual(jobs["part"]["steps"][-1]["env"]["BASE_REF"], plan["steps"][-1]["env"]["BASE_REF"])
                # The test part skips prose; check:lint and check:secrets always run.
                code = ["**", "!**/*.md", "!docs/**", "!LICENSE"]
                skill = ["**", "!README.md", "!CHANGELOG.md", "!docs/**", "!LICENSE"]
                tests = {"data/dbt": {"check:unit": ["**", "!*.md", "!docs/**", "!LICENSE"]},
                         "ai/skills": {"check:unit": skill}, "ai/mcp": {"check:smoke": code},
                         "authoring/content": {}}.get(project_type, {"check:unit": code})
                self.assertEqual(tests,
                                 yaml.safe_load((project / ".github/check-paths.yml").read_text()))

                # The tracker's components as the pack's labels.py reads them: each an `area:` label with its text.
                policy = yaml.safe_load((project / ".gatekeeper.yml").read_text())
                components = policy["tracker"]["components"]
                self.assertGreater(len(components), 2)  # the leaf's own parts, then tooling and docs
                self.assertEqual([], [name for name, text in components.items() if not name.startswith("area:") or not text])
                self.assertIs(True, policy["risk"]["levels"][1]["when"]["verifier"])  # the verifier's rating raises a change to `high`

                # Every step that runs a command runs a mise task: the task is the check's one definition.
                for workflow in (project / ".github/workflows").glob("*.yml"):
                    if workflow.name in {"approvals_relay.yml", "copier-update.yml"}:
                        continue  # approvals_relay holds no token; copier-update runs copier directly without mise
                    for job_name, job in yaml.safe_load(workflow.read_text())["jobs"].items():
                        for step in job.get("steps", []):  # ci.yml's `loop` has none: it calls loop-checks.yml
                            if "run" in step and job_name != "loop-check":  # loop-check only reads the results of the jobs it needs
                                # The exceptions: the pack's own scripts, which the loop's narrowed and nightly steps call,
                                # and CI's optional ci:narrowed hook, which runs the task only when the project has one.
                                self.assertRegex(step["run"], r"^(mise run \S+|uv run \.agents/skills/(gatekeeper/scripts/\S+|engineering-loop/scripts/nightly)\.py [^\n]+|if grep -q '\^ci:narrowed ' < <\(mise tasks ls --no-header\); then mise run ci:narrowed; else [^\n]+; fi\n)$", f"{workflow.name} {job_name}")

                # The ruleset's names: CI's aggregate and lint as GitHub names a called job's check (`<caller job> / <job>`),
                # the loop's own check and the status the approvals step posts.
                ruleset = json.loads((project / ".github/rulesets/loop-merge-queue.json").read_text())
                rules = {rule["type"]: rule.get("parameters") for rule in ruleset["rules"]}
                required = [check["context"] for check in rules["required_status_checks"]["required_status_checks"]]
                self.assertEqual(["loop / check", "loop / lint", "loop-check", "loop:approvals"], required)
                for name in ("check", "lint"):  # the check run's name, not just the key
                    self.assertIn(f"loop / {jobs[name].get('name', name)}", required)
                self.assertEqual(15368, rules["required_status_checks"]["required_status_checks"][0]["integration_id"])  # GitHub Actions
                self.assertIn("for context in loop:approvals gatekeeper", tasks["ci:approvals"]["run"])
                self.assertNotIn("merge_queue", rules)  # the default renders no queue (merge_queue: false)
                for workflow in (project / ".github/workflows").glob("*.yml"):
                    self.assertNotIn("merge_group", workflow.read_text(), workflow.name)
                self.assertEqual(["squash"], rules["pull_request"]["allowed_merge_methods"])
                self.assertTrue(rules["pull_request"]["required_review_thread_resolution"])  # an open thread blocks the merge
                self.assertEqual([], ruleset["bypass_actors"])

                # Hooks: the generic linters from their own repos, each at a rev; a hook of the project's own runs through
                # mise, which puts its tool on PATH whatever shell the commit is made from.
                hooks = precommit_hooks(project)
                self.assertLessEqual({"end-of-file-fixer", "trailing-whitespace", "check-yaml", "check-toml", "check-json",
                                      "check-merge-conflict", "check-added-large-files", "detect-secrets", "gitleaks",
                                      "conventional-pre-commit", "actionlint", "zizmor"},
                                     {name for name, hook in hooks.items() if hook["repo"] != "local" and hook["rev"]})
                self.assertLessEqual({"env-untracked", "check-symlinks", "ghalint", "test:changed", "check:secrets"}, set(hooks))
                for hook in hooks.values():
                    if hook["repo"] != "local" or hook["language"] in ("fail", "script"):
                        continue
                    self.assertEqual("system", hook["language"], hook["id"])
                    if hook["id"] in ("push_merge_guard", "hold_guard"):  # the pack's push guards: a script, not a task (#229)
                        self.assertEqual(["pre-push"], hook["stages"])
                    elif hook["id"] == "test:changed":  # tests start without a linked worktree's GIT_DIR (#25)
                        self.assertEqual(UNSET_GIT_ENV + "mise run test:changed'", hook["entry"])
                    elif hook.get("stages") == ["pre-push"]:
                        self.assertEqual(f"mise run {hook['id']}", hook["entry"])
                    elif hook["id"].startswith("lint:"):
                        self.assertEqual(f"mise run {hook['id']} --", hook["entry"])
                        self.assertIn(hook["id"], tasks)
                    else:
                        self.assertTrue(hook["entry"].startswith("mise exec -- "), hook["id"])
                # The scripts the hooks and tasks run exist at the path they call, in the case they call it.
                scripts = (project / hooks["check-symlinks"]["entry"]).parent
                self.assertIn(scripts.name, {path.name for path in project.iterdir()})
                for called in (hooks["check-symlinks"]["entry"], hooks["gitleaks"]["entry"], tasks["agent:sync"]["run"]):
                    self.assertTrue(os.access(project / called, os.X_OK), called)
                for task in ("agent:intake", "lint:pack-lock", "ci:parts"):
                    script = re.search(r"^python3 -I (\S+\.py)", tasks[task]["run"], re.M)[1]
                    self.assertEqual(scripts, (project / script).parent)
                    self.assertTrue((project / script).is_file(), script)
                self.assertFalse((scripts / "files-or-repo").exists())

    def test_ci_skips_a_push_the_queue_tested_whether_or_not_the_queue_was_answered(self) -> None:
        # Only a merge_group run on the commit skips it, so a repo without a queue still tests every push to main.
        queued, unqueued = (yaml.safe_load((render(merge_queue=answer) / ".github/workflows/loop-checks.yml").read_text())["jobs"]
                            for answer in (True, False))
        for jobs in (queued, unqueued):  # BASE_REF names the queue entry's base only with a queue
            jobs["plan"]["steps"][-1]["env"].pop("BASE_REF")
        for job in ("plan", "check"):
            self.assertEqual(queued[job], unqueued[job], job)
        self.assertEqual(queued["part"]["if"], unqueued["part"]["if"])
        jobs = queued
        self.assertEqual("read", jobs["plan"]["permissions"]["actions"])
        self.assertEqual("${{ github.token }}", jobs["plan"]["steps"][-1]["env"]["GH_TOKEN"])
        self.assertEqual("${{ needs.plan.outputs.parts != '[]' }}", jobs["part"]["if"])
        self.assertEqual("${{ needs.plan.outputs.parts }}", jobs["check"]["steps"][-1]["env"]["PLANNED"])

    def test_a_named_repository_guards_every_workflow_job_and_an_empty_one_changes_nothing(self) -> None:
        # A fork or mirror with Actions on would otherwise run CI and post loop:approvals statuses.
        for answers in ({}, {"include_mise": False}, {"include_ci": False}):
            with self.subTest(**answers):
                unguarded = render(**answers) / ".github/workflows"
                guarded = render(github_repository="o/r", **answers) / ".github/workflows"
                names = sorted(path.name for path in unguarded.glob("*.yml"))
                self.assertEqual(names, sorted(path.name for path in guarded.glob("*.yml")))
                for name in names:
                    self.assertNotIn("github.repository ==", (unguarded / name).read_text())
                    for job, spec in yaml.safe_load((guarded / name).read_text())["jobs"].items():
                        if "uses" in spec:  # a caller job runs nothing itself; the jobs it calls carry the guard
                            continue
                        self.assertRegex(spec["if"].strip(), r"^\$\{\{ github\.repository == 'o/r' && ", f"{name} {job}")
        with self.assertRaises(subprocess.CalledProcessError):
            render(github_repository="o/r' || 'x")

    def test_the_default_branch_answer_replaces_main_everywhere_the_loop_names_a_branch(self) -> None:
        # #173: a repo whose default branch is `dev` answers it once; no workflow or mise task keeps `main`.
        for project_type, answers in LEAVES:
            for merge_queue in (False, True):
                with self.subTest(project_type=project_type, merge_queue=merge_queue, **answers):
                    project = render(project_type, merge_queue=merge_queue, default_branch="dev", **answers)
                    files = [*(project / ".github/workflows").glob("*.yml"), project / "mise.toml",
                             *(project / ".mise/conf.d").glob("*.toml"), *project.glob("scripts/check-coverage.mjs")]
                    for path in files:
                        for number, line in enumerate(path.read_text().splitlines(), 1):
                            code = line.split("#", 1)[0]  # a comment may say "main" about something else
                            self.assertNotRegex(code, r"\b(main|master)\b(?!\.json)", f"{path.name}:{number}")
        for workflow in ("ci", "loop-ci"):
            for branch in ("main", "dev"):
                project = render(**({"default_branch": branch} if branch != "main" else {}))
                on = yaml.safe_load((project / f".github/workflows/{workflow}.yml").read_text())[True]
                self.assertEqual({"branches": [branch]}, on["push"], (workflow, branch))  # PyYAML reads `on:` as True
        self.assertIn('ref="${BASE_REF:-dev}"', (render(default_branch="dev") / "mise.toml").read_text())
        with self.assertRaises(subprocess.CalledProcessError):
            render(default_branch="dev' || 'x")

    def test_the_loops_pr_workflows_run_only_for_prs_into_the_default_branch(self) -> None:
        # #187: a release PR between long-lived branches (dev to main) is not the loop's, so neither
        # loop-ci.yml nor the approvals relay runs for it.
        for branch, other in (("main", "dev"), ("dev", "main")):
            for merge_queue in (False, True):
                for guard in ("", "owner/name"):
                    with self.subTest(default_branch=branch, merge_queue=merge_queue, github_repository=guard):
                        project = render(default_branch=branch, merge_queue=merge_queue, github_repository=guard)
                        loop_ci = yaml.safe_load((project / ".github/workflows/loop-ci.yml").read_text())[True]
                        self.assertEqual([branch], loop_ci["pull_request"]["branches"])
                        relay = yaml.safe_load((project / ".github/workflows/approvals_relay.yml").read_text())
                        condition = relay["jobs"]["relay"]["if"]
                        review = lambda base: {"repository": "owner/name", "event_name": "pull_request_review",
                                               "event": {"pull_request": {"base": {"ref": base}}}}
                        self.assertTrue(evaluate(condition, review(branch)))
                        self.assertFalse(evaluate(condition, review(other)))
                        if guard:  # a fork still runs nothing
                            self.assertFalse(evaluate(condition, {**review(branch), "repository": "fork/name"}))
                        if merge_queue:
                            entry = lambda base: {"repository": "owner/name", "event_name": "merge_group",
                                                  "event": {"merge_group": {"base_ref": f"refs/heads/{base}"}}}
                            self.assertTrue(evaluate(condition, entry(branch)))
                            self.assertFalse(evaluate(condition, entry(other)))

    def test_approvals_acts_on_a_relay_that_ran_and_on_ci_only_for_a_pr_into_the_default_branch(self) -> None:
        # #187: a relay run whose job skipped (a review on a release PR) still completes and fires workflow_run.
        for include_ci in (True, False):
            for branch, other in (("main", "dev"), ("dev", "main")):
                with self.subTest(include_ci=include_ci, default_branch=branch):
                    approvals = yaml.safe_load((render(include_ci=include_ci, default_branch=branch) / ".github/workflows/approvals.yml").read_text())
                    condition = approvals["jobs"]["approvals"]["if"]
                    completed = lambda name, event, conclusion, base: {"event_name": "workflow_run", "event": {"workflow_run": {
                        "name": name, "event": event, "conclusion": conclusion, "pull_requests": [{"number": 17, "base": {"ref": base}}]}}}
                    self.assertTrue(evaluate(condition, completed("Approvals relay", "pull_request_review", "success", branch)))
                    self.assertFalse(evaluate(condition, completed("Approvals relay", "pull_request_review", "skipped", other)))
                    self.assertFalse(evaluate(condition, completed("Approvals relay", "pull_request_review", "cancelled", branch)))
                    if include_ci:
                        # CI's completion counts whatever its conclusion (a red check is news too), but only for the loop's PRs.
                        for conclusion in ("success", "failure"):
                            self.assertTrue(evaluate(condition, completed("CI", "pull_request", conclusion, branch)))
                        self.assertFalse(evaluate(condition, completed("CI", "pull_request", "success", other)))
                        fork = {"event_name": "workflow_run", "event": {"workflow_run": {"name": "CI", "event": "pull_request", "conclusion": "success", "pull_requests": []}}}
                        self.assertFalse(evaluate(condition, fork))  # no PR in the payload: ci:approvals had nothing to post anyway

    def test_approvals_pull_request_target_runs_only_for_a_pr_into_the_default_branch(self) -> None:
        # #196: a label, body or push event on a release PR (dev to main) posts no loop:approvals on it.
        pr = lambda base: {"event_name": "pull_request_target", "actor": "owner",
                           "event": {"pull_request": {"number": 17, "draft": False, "base": {"ref": base}}}}
        queued = {"event_name": "workflow_run", "event": {"workflow_run": {
            "name": "Approvals relay", "event": "merge_group", "conclusion": "success", "head_sha": "q1"}}}
        for include_ci in (True, False):
            for branch, other in (("main", "dev"), ("dev", "main")):
                for merge_queue in (False, True) if include_ci else (False,):
                    with self.subTest(include_ci=include_ci, default_branch=branch, merge_queue=merge_queue):
                        project = render(include_ci=include_ci, default_branch=branch, merge_queue=merge_queue)
                        approvals = yaml.safe_load((project / ".github/workflows/approvals.yml").read_text())
                        on = approvals[True]  # PyYAML reads `on` as True
                        condition = approvals["jobs"]["approvals"]["if"]
                        # GitHub applies the trigger's branch filter to the PR's base before the job's condition.
                        reaches = lambda github: (github["event_name"] != "pull_request_target"
                                                  or github["event"]["pull_request"]["base"]["ref"] in on["pull_request_target"]["branches"]
                                                  ) and bool(evaluate(condition, github))
                        self.assertEqual([branch], on["pull_request_target"]["branches"])
                        self.assertTrue(reaches(pr(branch)))
                        self.assertFalse(reaches(pr(other)))
                        if merge_queue:
                            self.assertTrue(reaches(queued))

    def test_merge_queue_true_alone_renders_the_queue_rule_and_merge_group_triggers(self) -> None:
        # The default has no queue; answering true renders the queue rule and its triggers.
        default, queue = render(), render(merge_queue=True)
        ruleset = json.loads((default / ".github/rulesets/loop-merge-queue.json").read_text())
        queued = json.loads((queue / ".github/rulesets/loop-merge-queue.json").read_text())

        self.assertEqual("loop-merge-queue", ruleset["name"])  # setup:github finds its ruleset by this name
        self.assertEqual("loop-merge-queue", queued["name"])
        self.assertEqual(
            {**queued, "rules": [rule for rule in queued["rules"] if rule["type"] != "merge_queue"]}, ruleset
        )
        self.assertEqual(["deletion", "non_fast_forward", "pull_request", "required_status_checks"],
                         [rule["type"] for rule in ruleset["rules"]])
        rules = {rule["type"]: rule.get("parameters") for rule in queued["rules"]}
        self.assertEqual("SQUASH", rules["merge_queue"]["merge_method"])
        self.assertEqual("ALLGREEN", rules["merge_queue"]["grouping_strategy"])

        for name in ("ci.yml", "approvals_relay.yml"):
            with self.subTest(workflow=name):
                self.assertNotIn("merge_group", yaml.safe_load((default / ".github/workflows" / name).read_text())[True])
                self.assertIn("merge_group", yaml.safe_load((queue / ".github/workflows" / name).read_text())[True])
        ci = yaml.safe_load((queue / ".github/workflows/loop-checks.yml").read_text())
        self.assertEqual("${{ github.base_ref || github.event.merge_group.base_sha || github.event.before }}",
                         ci["jobs"]["part"]["steps"][-1]["env"]["BASE_REF"])
        tasks = mise_config(queue)["tasks"]
        self.assertIn('if [ "$EVENT" = merge_group ]', tasks["ci:approvals"]["run"])
        self.assertNotIn("gh pr merge", tasks["ci:approvals"]["run"])
        # Without the loop the question is never asked, and its default leaves CI without a queue trigger.
        bare = render(loop=False)
        self.assertNotIn("merge_group", (bare / ".github/workflows/ci.yml").read_text())

    def test_node_coverage_gate_compares_against_the_commit_ci_passes(self) -> None:
        project = render("software/node")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "scaffold")
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, check=True,
                              capture_output=True, text=True).stdout.strip()
        (project / "src/index.ts").write_text((project / "src/index.ts").read_text() + "export const added = 1;\n")
        commit_project(project, "change")

        def gate(ref: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(["node", "scripts/check-coverage.mjs"], cwd=project,
                                  env={**os.environ, "BASE_REF": ref}, capture_output=True, text=True)

        compared = gate(base)  # the change is seen, so the gate wants its coverage
        self.assertEqual(1, compared.returncode)
        self.assertIn("coverage/coverage-final.json not found", compared.stderr)
        missing = gate("0" * 40)  # a push that created the branch: no commit before it
        self.assertEqual(0, missing.returncode, missing.stderr)
        self.assertIn("no commits to compare against", missing.stdout)

    def test_claude_cloud_setup_runs_the_cloud_run_script(self) -> None:
        run = mise_config(render())["tasks"]["claude-cloud:setup"]["run"]
        new = ".agents/skills/cloud-run/scripts/claude_cloud.py"
        mid = ".agents/skills/omnigent-agents/scripts/claude_cloud.py"
        old = ".agents/skills/orchestrating-agents/scripts/claude_cloud.py"
        self.assertIn(f"script={new}\n", run)
        # the older homes are only the fallbacks for a pack from before #4758 (cloud-run) and before the omnigent-agents split
        self.assertLess(run.index(new), run.index(mid))
        self.assertLess(run.index(mid), run.index(old))
        self.assertIn("is missing; run 'mise run agent:sync'", run)

    def test_without_the_example_an_adopted_repo_gets_no_starter_code(self) -> None:
        project = render(include_example=False)
        self.assertFalse((project / "src").exists())
        self.assertFalse((project / "tests/test_smoke.py").exists())
        self.assertTrue((project / "mise.toml").exists())

    def test_without_the_example_an_mcp_repo_runs_no_starter_smoke_check(self) -> None:
        for language in ("python", "node"):
            with self.subTest(language=language):
                project = render("ai/mcp", language=language, include_example=False)

                self.assertEqual([], list(project.glob("scripts/smoke*")))
                for name in ("mise.toml", ".github/workflows/ci.yml", "package.json"):
                    if (project / name).exists():
                        self.assertNotIn("smoke", (project / name).read_text())

    def test_loop_off_renders_no_loop_files(self) -> None:
        for answers in ({"loop": False}, {"include_engineering_workflow": False}):
            with self.subTest(**answers):
                project = render(**answers)

                tasks = mise_config(project)["tasks"]
                self.assertFalse((project / "docs/agents").exists())
                for name in (".gatekeeper.yml", ".agents/loop.yml", ".agents/loop.md", "docs/coding-standards.md"):
                    self.assertFalse((project / name).exists(), name)
                self.assertEqual(set(), {"loop:approvals", "loop:land", "ci:approvals", "setup:github", "lint:loop-config"} & set(tasks))
                self.assertFalse((project / ".github/workflows/approvals.yml").exists())
                self.assertFalse((project / ".github/workflows/gate.yml").exists())
                self.assertFalse((project / ".github/rulesets").exists())
                for name in ("CLAUDE.md", "AGENTS.md"):
                    self.assertNotIn("engineering-loop", (project / name).read_text(), name)

    def test_without_ci_only_approvals_is_written_and_merges_wait_for_it_alone(self) -> None:
        ship = b"name: Ship\non: workflow_dispatch\njobs: {}\n"  # the repo's own workflow, not valid for any linter
        project = render(existing={".github/workflows/ship.yml": ship}, include_ci=False)

        self.assertEqual(ship, (project / ".github/workflows/ship.yml").read_bytes())
        self.assertEqual(["approvals.yml", "approvals_relay.yml", "copier-update.yml", "issue-lint.yml", "renovate.yml", "ship.yml"], sorted(path.name for path in (project / ".github/workflows").iterdir()))
        self.assertFalse((project / ".github/check-paths.yml").exists())
        self.assertTrue((project / "renovate.json").exists())  # not CI
        tasks = mise_config(project)["tasks"]
        self.assertEqual(set(), {"ci:parts", "ci:check"} & set(tasks))
        self.assertIn("ci:approvals", tasks)

        ruleset = json.loads((project / ".github/rulesets/loop-merge-queue.json").read_text())
        [checks] = [rule["parameters"] for rule in ruleset["rules"] if rule["type"] == "required_status_checks"]
        self.assertEqual([{"context": "loop:approvals"}], checks["required_status_checks"])
        # No `loop.ci`: the pack has none (#242), and with no CI the merge proof is local-ci's record.
        self.assertNotIn("ci", yaml.safe_load((project / ".gatekeeper.yml").read_text()).get("loop", {}))

        # The approvals workflow reruns on local-ci's record, a PR comment, instead of on CI's completion.
        text = (project / ".github/workflows/approvals.yml").read_text()
        approvals = yaml.safe_load(text)
        on = approvals[True]  # PyYAML reads `on` as True
        self.assertEqual(["Approvals relay"], on["workflow_run"]["workflows"])
        self.assertEqual({"types": ["created"]}, on["issue_comment"])
        job = approvals["jobs"]["approvals"]
        # The job runs on a PR comment whose first line is local-ci's record, and on no other comment.
        for body, runs in [
            ("Local check passed\nHead: abc\nCommand: mise run check:all\n", True),
            ("Local check passed\r\nHead: abc", True),
            ("Local check passed", True),
            ("Local check passedXYZ\nHead: abc", False),
            ("Thanks, checking this now", False),
        ]:
            with self.subTest(body=body):
                comment = {"event_name": "issue_comment", "event": {"issue": {"number": 17, "pull_request": {"url": "x"}}, "comment": {"body": body}}}
                self.assertEqual(runs, bool(evaluate(job["if"], comment)))
        issue = {"event_name": "issue_comment", "event": {"issue": {"number": 17}, "comment": {"body": "Local check passed"}}}
        self.assertFalse(evaluate(job["if"], issue))
        self.assertEqual("${{ github.event.pull_request.number || github.event.workflow_run.pull_requests[0].number || github.event.issue.number }}", job["steps"][-1]["env"]["PR"])
        # A run the job skips never cancels one that posts the status: only runs that post share a PR's group.
        pr = {"number": 17, "draft": False}
        events = {
            "local-ci record": ({"event_name": "issue_comment", "event": {"issue": {"number": 17, "pull_request": {"url": "x"}}, "comment": {"body": "Local check passed\nHead: abc"}}}, True),
            "label": ({"event_name": "pull_request_target", "actor": "owner", "event": {"pull_request": pr}}, True),
            "review": ({"event_name": "workflow_run", "event": {"workflow_run": {"event": "pull_request_review", "name": "Approvals relay", "conclusion": "success", "pull_requests": [pr]}}}, True),
            "other comment": ({"event_name": "issue_comment", "event": {"issue": {"number": 17, "pull_request": {"url": "x"}}, "comment": {"body": "Thanks, checking this now"}}}, False),
            "draft label": ({"event_name": "pull_request_target", "actor": "owner", "event": {"pull_request": {"number": 17, "draft": True}}}, False),
            "dependabot label": ({"event_name": "pull_request_target", "actor": "dependabot[bot]", "event": {"pull_request": pr}}, False),
        }
        for name, (github, runs) in events.items():
            with self.subTest(event=name):
                self.assertEqual(runs, bool(evaluate(job["if"], github)))
                group = evaluate(approvals["concurrency"]["group"], {**github, "run_id": name})
                self.assertEqual("approvals-17" if runs else f"approvals-skipped-{name}", group)

        # The project's own workflow linters, at its pinned versions, pass the rendered workflow.
        for linter in ("actionlint", "zizmor"):
            with self.subTest(linter=linter):
                result = subprocess.run(
                    [MISE, "exec", linter_tool(project, linter), "--", linter, ".github/workflows/approvals.yml"],
                    cwd=project, capture_output=True, text=True,
                )
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_every_pack_script_a_rendered_project_calls_exists_at_the_pinned_pack(self) -> None:
        # A rendered project's files call pack scripts at .agents/skills/<skill>/scripts/<file>; apm installs each
        # plugin's skills there, so the script must exist in some plugin of the pack at the pinned tag.
        pack = pinned_pack()
        called = re.compile(r"\.agents/skills/([\w-]+)/scripts/([\w.-]+)")
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                found: set[tuple[str, str]] = set()
                for path in project.rglob("*"):
                    if path.is_file() and ".git" not in path.relative_to(project).parts:
                        found.update(called.findall(path.read_text(errors="ignore")))
                missing = sorted(
                    f"{skill}/scripts/{script}" for skill, script in found
                    if not list(pack.glob(f"*/skills/{skill}/scripts/{script}"))
                )
                self.assertEqual([], [name for name in missing if name not in OPTIONAL_PACK_SCRIPTS])
                # a script newer than the pinned tag runs only where the installed pack has it
                setup = mise_config(project)["tasks"]["setup:github"]["run"]
                self.assertIn('forms=.agents/skills/github-tracker/scripts/issue_forms.py', setup)
                self.assertIn('[ -f "$forms" ] || return 0', setup)
                lint = mise_config(project)["tasks"]["ci:issue-lint"]["run"]
                self.assertIn('linter=.agents/skills/gatekeeper/scripts/issue_lint.py', lint)
                self.assertIn('if [ ! -f "$gatekeeper" ] || [ ! -f "$linter" ]; then', lint)
                if project_type == "software/python":
                    self.assertIn(("gatekeeper", "gatekeeper.py"), found)  # the scan sees the gate's calls

    def test_regeneration_keeps_the_filled_loop_seeds(self) -> None:
        project = render()
        filled = {
            ".gatekeeper.yml": "spec:\n  auto: true\n",
            ".agents/loop.yml": "backend: omnigent\n",
            ".agents/loop.md": "# Loop facts\n\n## Owner\n\n@someone\n",
            "docs/coding-standards.md": "# Coding standards\n\n- Money is integer cents.\n",
        }
        for name, text in filled.items():
            (project / name).write_text(text)

        subprocess.run(
            ["copier", "copy", "--trust", "--defaults", "--skip-tasks", "--overwrite",
             "--data", "project_name=agent-layer-test", "--data", "project_type=software/python",
             str(project.parent / "template"), str(project)],
            check=True, capture_output=True, text=True,
        )

        for name, text in filled.items():
            self.assertEqual(text, (project / name).read_text(), name)

    def test_content_leaf_gate_is_only_mise_run_check(self) -> None:
        project = render("authoring/content")

        mise = mise_config(project)
        self.assertIn("aqua:lycheeverse/lychee", mise["tools"])
        self.assertEqual("lychee --no-progress --extensions md .", mise["tasks"]["test:fast"]["run"])
        self.assertEqual(["test:unit"], mise["tasks"]["check:unit"]["depends"])
        self.assertNotIn("lychee", (project / ".github/workflows/ci.yml").read_text())

        off = render("authoring/content", include_mise=False)
        self.assertIn("lychee-action", (off / ".github/workflows/ci.yml").read_text())

    def test_the_generic_linters_are_one_definition_with_mise_or_without(self) -> None:
        def shared(project: Path) -> list[dict]:
            repos = yaml.safe_load((project / ".pre-commit-config.yaml").read_text())["repos"]
            return repos[:1 + next(i for i, repo in enumerate(repos) if repo["hooks"][0]["id"] == "env-untracked")]

        expected = shared(render())
        for project_type, answers in LEAVES:
            for mise in (True, False):
                with self.subTest(project_type=project_type, mise=mise, **answers):
                    project = render(project_type, include_mise=mise, **answers)
                    scripts = "Scripts" if project_type == "apple/xcode" else "scripts"
                    repos = json.loads(json.dumps(shared(project)).replace("Scripts/", "scripts/"))
                    self.assertEqual(expected, repos)
                    self.assertTrue(os.access(project / scripts / "gitleaks-files", os.X_OK))

    def test_ci_without_mise_keeps_the_per_step_gate(self) -> None:
        project = render(include_mise=False)
        workflow = (project / ".github/workflows/ci.yml").read_text()

        self.assertNotIn("mise run", workflow)
        self.assertFalse((project / "scripts/files-or-repo").exists())
        self.assertFalse((project / ".github/check-paths.yml").exists())
        self.assertIn("rev: v6.0.0", (project / ".pre-commit-config.yaml").read_text())
        self.assertIn("pipx run pre-commit run --all-files", workflow)
        self.assertIn("uv run pytest --cov", workflow)
        # a stale uv.lock fails CI rather than being rewritten (#31)
        for leaf in (project, render("data/dbt", include_mise=False)):
            steps = [step["run"] for job in yaml.safe_load((leaf / ".github/workflows/ci.yml").read_text())["jobs"].values()
                     for step in job["steps"] if step.get("run", "").startswith("uv sync")]
            self.assertEqual(["uv sync --locked"], steps, leaf)

    def test_post_gen_locks_a_uv_project_outside_the_python_leaves(self) -> None:
        # dbt resolves no language, so post-gen's uv sync skips it; CI's `uv sync --locked` needs the lock
        project = render("data/dbt", include_mise=False)
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        subprocess.run(["bash", str(ROOT / "_post_gen.sh"), "data/dbt", "python"], cwd=project, env=env, check=True, capture_output=True)
        self.assertTrue((project / "uv.lock").exists())

    def test_post_gen_starts_a_fresh_repo_on_the_default_branch_answer(self) -> None:
        project = render("data/dbt", include_mise=False)
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        subprocess.run(["bash", str(ROOT / "_post_gen.sh"), "data/dbt", "python", "copy", "dev"], cwd=project, env=env, check=True, capture_output=True, stdin=subprocess.DEVNULL)
        head = subprocess.run(["git", "symbolic-ref", "--short", "HEAD"], cwd=project, check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual("dev", head)

    def test_license_defaults_to_none_and_proprietary_reserves_all_rights(self) -> None:
        # a new repo stays closed unless someone opens it (#2)
        default = render()
        self.assertFalse((default / "LICENSE").exists())
        self.assertNotIn("license =", (default / "pyproject.toml").read_text())
        closed = render(license="Proprietary", author="Ada Lovelace", year="2026")
        self.assertEqual("Copyright (c) 2026 Ada Lovelace. All rights reserved.", (closed / "LICENSE").read_text().strip())
        self.assertEqual("LicenseRef-Proprietary", tomllib.loads((closed / "pyproject.toml").read_text())["project"]["license"])
        self.assertIn("Proprietary © 2026 Ada Lovelace", (closed / "README.md").read_text())
        opened = render(license="MIT", author="Ada Lovelace")
        self.assertTrue((opened / "LICENSE").read_text().startswith("MIT License"))
        self.assertEqual("MIT", tomllib.loads((opened / "pyproject.toml").read_text())["project"]["license"])

    def test_post_gen_leaves_a_foreign_pyproject_unlocked(self) -> None:
        # adopting a non-uv leaf onto a Poetry repo must not add a uv.lock nobody asked for (#34)
        poetry = b'[tool.poetry]\nname = "x"\nversion = "0.1.0"\ndescription = ""\nauthors = []\n'
        project = render("authoring/content", existing={"pyproject.toml": poetry}, include_mise=False)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        subprocess.run(["bash", str(ROOT / "_post_gen.sh"), "authoring/content", "python"], cwd=project, env=env, check=True, capture_output=True)
        self.assertFalse((project / "uv.lock").exists())

    def post_gen(self, project: Path, operation: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
               "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        return subprocess.run(["bash", str(ROOT / "_post_gen.sh"), "authoring/content", "", operation], cwd=project,
                              env=env, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def test_post_gen_leaves_an_existing_repos_hooks_alone_and_a_fresh_repo_gets_its_own(self) -> None:
        # #175: pre-commit install moves a hook to .legacy and chains it, and post-gen hides its output
        own = {"pre-commit": b"#!/bin/sh\necho own pre-commit\n", "pre-push": b"#!/bin/sh\necho own pre-push\n"}
        for operation in ("copy", "update"):
            with self.subTest(operation=operation):
                project = render("authoring/content", include_mise=False,
                                 existing={f".git/hooks/{name}": body for name, body in own.items()})
                subprocess.run(["git", "init", "-q"], cwd=project, check=True)
                result = self.post_gen(project, operation)
                self.assertIn("hooks not installed: run mise run setup:dev", result.stdout)
                for name, body in own.items():
                    self.assertEqual(body, (project / ".git/hooks" / name).read_bytes())
                self.assertEqual([], sorted(path.name for path in (project / ".git/hooks").glob("*.legacy")))
        fresh = render("authoring/content", include_mise=False)
        self.post_gen(fresh, "copy")
        self.assertIn("pre-commit", (fresh / ".git/hooks/pre-commit").read_text())

    def test_post_gen_in_copiers_scratch_render_prints_nothing_and_makes_no_repo(self) -> None:
        # #265 (kzarzycki/flowbench#199): copier update runs post-gen in the folder where it renders the new template,
        # which is no git repository. With include_example=false there is no src, so a first commit there ran a failing
        # lint:ruff into the update's output. A pre-commit that would make that commit fail, an offline uv, and a gh
        # that logs its calls, with stdin a terminal holding a "y": the GitHub prompt must not take it.
        project = render("software/python", include_example=False)
        before = {path.relative_to(project) for path in project.rglob("*")}
        fake = Path(tempfile.mkdtemp(prefix="scratch-render-bin-"))
        atexit.register(shutil.rmtree, fake, True)
        for tool in ("mise", "pre-commit", "gh"):
            (fake / tool).write_text("#!/bin/sh\necho \"$0 $*\" >> \"$CALLS\"\nexit 1\n")
            (fake / tool).chmod(0o755)
        calls = fake / "calls.log"
        env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "UV_OFFLINE": "1", "CALLS": str(calls), "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t"}
        self.assertNotEqual(0, subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=project,
                                              capture_output=True).returncode)
        terminal, user = os.openpty()
        os.write(terminal, b"y\n")
        try:
            result = subprocess.run(["bash", str(ROOT / "_post_gen.sh"), "software/python", "", "update", "main"],
                                    cwd=project, env=env, capture_output=True, text=True, stdin=user, timeout=300)
        finally:
            os.close(user)
            os.close(terminal)
        self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))
        self.assertNotIn(f"{fake}/gh", calls.read_text() if calls.exists() else "")  # no prompt, so no repo created
        self.assertFalse((project / ".git").exists())
        added = {path.relative_to(project) for path in project.rglob("*")} - before
        self.assertEqual(set(), {path for path in added if path.parts[0] not in (".venv", "uv.lock")})  # the dependency install's

    def test_setup_dev_hooks_skip_a_worktree_without_the_config(self) -> None:
        # .git/hooks is shared by every worktree; a branch without .pre-commit-config.yaml must still commit (#14)
        project = render("authoring/content")
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        git = lambda *args, cwd=project: subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)
        git("init", "-q", "--template=", "-b", "main")
        git("commit", "-q", "--allow-empty", "-m", "root")
        other = project.parent / "other"
        git("worktree", "add", "-q", "-b", "bare-branch", str(other))
        git("add", "-A")
        git("commit", "-q", "--no-verify", "-m", "adopt")
        setup = mise_config(project)["tasks"]["setup:dev"]["run"]
        subprocess.run(["sh", "-c", setup], cwd=project, env=env, check=True, capture_output=True)
        (other / "note.txt").write_text("x\n")
        git("add", "note.txt", cwd=other)
        committed = subprocess.run(["git", "commit", "-q", "-m", "note"], cwd=other, env=env, capture_output=True, text=True)
        self.assertEqual(0, committed.returncode, committed.stdout + committed.stderr)
        for leaf in ("software/python", "software/node", "software/java", "data/dbt", "ai/skills", "infra/terraform", "apple/xcode"):
            run = mise_config(render(leaf))["tasks"]["setup:dev"]["run"]
            self.assertIn("pre-commit install --allow-missing-config --install-hooks", run, leaf)
        self.assertEqual(1, (ROOT / "_post_gen.sh").read_text().count("--allow-missing-config --install-hooks"))  # a fresh repo only (#175)

    @unittest.skipUnless(shutil.which("pre-commit"), "needs pre-commit")
    def test_pre_push_tests_run_outside_a_linked_worktrees_git_dir(self) -> None:
        # A push from a linked worktree runs the installed pre-push hook; a test that makes its own repo
        # must not touch the pushing one (#25). Only `mise` is a stand-in: its test:changed is that test.
        # the test's own git calls, render included, must not inherit a caller's GIT_DIR or GIT_INDEX_FILE
        local_vars = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True).stdout.split()
        patch = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if k not in local_vars}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        project = render("software/python", include_agent_layer=False)  # the pack's push guards need its scripts
        scratch = project.parent
        bin_dir, fixture, remote, linked = (scratch / name for name in ("bin", "fixture", "remote.git", "linked"))
        bin_dir.mkdir()
        (bin_dir / "mise").write_text(
            "#!/bin/sh\n"
            '[ "$*" = "run test:changed" ] || exit 0\n'
            f"git init -q --template= {shlex.quote(str(fixture))} && git -C {shlex.quote(str(fixture))} commit -q --allow-empty -m fixture\n")
        (bin_dir / "mise").chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        git = lambda *args, cwd=project: subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)
        git("init", "-q", "--template=", "-b", "main")
        git("add", "-A")
        git("commit", "-q", "--no-verify", "-m", "render")
        git("init", "-q", "--bare", "--template=", str(remote))
        git("remote", "add", "origin", str(remote))
        subprocess.run(["pre-commit", "install", "--hook-type", "pre-push"], cwd=project, env=env, check=True, capture_output=True)
        git("worktree", "add", "-q", "-b", "feature", str(linked))
        head = git("rev-parse", "HEAD", cwd=linked).stdout
        pushed = subprocess.run(["git", "push", "-q", "origin", "feature"], cwd=linked, env=env, capture_output=True, text=True)
        self.assertEqual(0, pushed.returncode, pushed.stdout + pushed.stderr)
        self.assertEqual(head, git("rev-parse", "HEAD", cwd=linked).stdout)
        self.assertTrue((fixture / ".git").is_dir(), "the fixture repo is missing: its git init acted on another repo")
        bare = subprocess.run(["git", "config", "--bool", "core.bare"], cwd=project, env=env, capture_output=True, text=True)
        self.assertIn(bare.stdout.strip(), ("false", ""), bare.stderr)

    def test_without_mise_every_pre_push_test_entry_unsets_git_env(self) -> None:
        for project_type in ("software/python", "software/node", "software/java"):
            with self.subTest(project_type):
                config = yaml.safe_load((render(project_type, include_mise=False) / ".pre-commit-config.yaml").read_text())
                entries = [hook["entry"] for repo in config["repos"] for hook in repo["hooks"] if hook.get("stages") == ["pre-push"]]
                self.assertEqual(1, len(entries), entries)
                self.assertTrue(entries[0].startswith(UNSET_GIT_ENV), entries[0])

    def test_apm_version_has_one_template_source(self) -> None:
        partial = (ROOT / "templates/_base/_mise_agent_tasks.part").read_text()

        self.assertIn('{% set apm_version = "0.33.0" %}', partial)
        self.assertEqual(1, partial.count("0.33.0"))

    def test_renders_need_no_fix_from_the_first_commits_fixers(self) -> None:
        # The first commit's fixer hooks rewrite whatever they would fix, and the next `copier update`
        # re-renders the template's version, a phantom diff (#1). So a render is already what they leave:
        # one final newline, no trailing whitespace, a blank line around a Markdown fence (MD031).
        leaves = [("software/python", {}), ("software/node", {}), ("software/java", {}), ("data/dbt", {}),
                  ("authoring/content", {}), ("authoring/content", {"include_mise": False}), ("ai/skills", {}),
                  ("ai/mcp", {"language": "python"}), ("ai/mcp", {"language": "node"}), ("infra/terraform", {}),
                  ("apple/xcode", {})]
        for leaf, answers in leaves:
            project = render(leaf, **answers)
            for path in project.rglob("*"):
                if not path.is_file() or ".git" in path.parts or path.suffix in {".jar", ".png", ".bat"}:
                    continue
                text = path.read_bytes().decode("utf-8", "replace")
                name = f"{leaf} {answers} {path.relative_to(project)}"
                with self.subTest(file=name):
                    if text:
                        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"), "final newline")
                    self.assertEqual([], [n for n, line in enumerate(text.splitlines(), 1) if line != line.rstrip()],
                                     "trailing whitespace")
                    if path.suffix == ".md":
                        lines, inside = text.splitlines(), False
                        for n, line in enumerate(lines):
                            if line.startswith("```"):
                                edge = n - 1 if not inside else n + 1
                                if 0 <= edge < len(lines):
                                    self.assertEqual("", lines[edge], f"line {n + 1}: fence without a blank line")
                                inside = not inside

    def test_approvals_workflow_runs_main_only_and_triggers_that_run_the_pr_copy_hold_no_token(self) -> None:
        # A PR can edit its own copy of a workflow file and run it, and a checkout without a ref
        # takes the PR's merge commit: either would let a PR approve itself (#112).
        for include_ci in (True, False):
            with self.subTest(include_ci=include_ci):
                project = render(include_ci=include_ci)
                for path in sorted((project / ".github/workflows").glob("approvals*.yml")):
                    text = path.read_text()
                    workflow = yaml.safe_load(text)
                    for job in workflow["jobs"].values():
                        for step in job["steps"]:
                            if step.get("uses", "").startswith("actions/checkout@"):
                                self.assertEqual("${{ github.event.repository.default_branch }}", step["with"]["ref"], path.name)
                    # GitHub runs the PR's copy of the workflow file on these events.
                    pr_copy = {"pull_request", "pull_request_review", "merge_group"} & set(workflow[True])
                    if pr_copy:
                        self.assertEqual({}, workflow["permissions"], path.name)
                        for job in workflow["jobs"].values():
                            self.assertEqual({}, job["permissions"], path.name)  # named, and empty (#234)
                        for word in ("secrets.", "vars.", "github.token", "GH_TOKEN", "permissions: write"):
                            self.assertNotIn(word, text, path.name)
                    else:
                        self.assertEqual("approvals.yml", path.name)
                self.assertNotIn("pull_request", yaml.safe_load((project / ".github/workflows/approvals.yml").read_text())[True])

    def test_with_ci_a_skipped_approvals_run_cancels_nothing(self) -> None:
        # With CI on, a run whose job skips (a draft, dependabot) gets its own group, as without CI (#45)
        approvals = yaml.safe_load((render() / ".github/workflows/approvals.yml").read_text())
        job = approvals["jobs"]["approvals"]
        pr = {"number": 17, "draft": False}
        events = {
            "label": ({"event_name": "pull_request_target", "actor": "owner", "event": {"pull_request": pr}}, True),
            "review": ({"event_name": "workflow_run", "event": {"workflow_run": {"event": "pull_request_review", "name": "Approvals relay", "conclusion": "success", "pull_requests": [pr]}}}, True),
            "draft label": ({"event_name": "pull_request_target", "actor": "owner", "event": {"pull_request": {"number": 17, "draft": True}}}, False),
            "dependabot label": ({"event_name": "pull_request_target", "actor": "dependabot[bot]", "event": {"pull_request": pr}}, False),
            "push run": ({"event_name": "workflow_run", "event": {"pull_request": pr, "workflow_run": {"event": "push"}}}, False),
        }
        for name, (github, runs) in events.items():
            with self.subTest(event=name):
                self.assertEqual(runs, bool(evaluate(job["if"], github)))
                group = evaluate(approvals["concurrency"]["group"], {**github, "run_id": name})
                self.assertEqual("approvals-17" if runs else f"approvals-skipped-{name}", group)
        ci_completion = {"event_name": "workflow_run", "event": {"workflow_run": {"event": "pull_request", "name": "CI", "conclusion": "success", "pull_requests": [{"number": 17, "base": {"ref": "main"}}]}}}
        queue_ci = {"event_name": "workflow_run", "event": {"workflow_run": {"event": "merge_group", "name": "CI"}}}
        self.assertFalse(evaluate(job["if"], queue_ci))  # the queue's own CI run posts nothing; the relay's does
        self.assertTrue(evaluate(job["if"], ci_completion))
        # Two queue entries have no PR; each gets a group of its own, so one never cancels the other's status.
        queued = lambda sha: {"event_name": "workflow_run", "sha": "main-sha", "event": {"workflow_run": {"event": "merge_group", "name": "Approvals relay", "conclusion": "success", "head_sha": sha}}}
        self.assertTrue(evaluate(job["if"], queued("q1")))
        self.assertNotEqual(evaluate(approvals["concurrency"]["group"], queued("q1")), evaluate(approvals["concurrency"]["group"], queued("q2")))
        self.assertIn("github.event.workflow_run.pull_requests[0].number", approvals["concurrency"]["group"])

    def test_disabled_layer_leaves_no_agent_framework(self) -> None:
        project = render(include_mise=True, include_agent_layer=False)

        self.assertFalse((project / "apm.yml").exists())
        self.assertFalse((project / "fnox.toml").exists())
        self.assertFalse((project / ".apm").exists())
        self.assertFalse((project / ".agents-toolkit").exists())
        self.assertNotIn("agent:sync", (project / "mise.toml").read_text())

    def test_agent_layer_pins_python_when_leaf_does_not(self) -> None:
        project = render(
            "software/node",
            include_mise=True,
            include_agent_layer=True,
            include_fnox=False,
        )

        mise = mise_config(project)
        self.assertEqual("3.14", mise["tools"].get("python"))

    def test_task_descriptions_do_not_claim_fnox_when_it_is_disabled(self) -> None:
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_fnox=False,
        )

        tasks = mise_config(project)["tasks"]
        self.assertEqual(
            "Converge project-owned coding agent configuration.",
            tasks["agent:sync"]["description"],
        )
        self.assertEqual("Launch Claude Code.", tasks["agent:claude"]["description"])
        self.assertEqual("Launch Codex.", tasks["agent:codex"]["description"])
        for task in ("agent:claude", "agent:codex"):
            description = tasks[task]["description"].lower()
            self.assertNotIn("fnox", description)
            self.assertNotIn("machine bindings", description)

    def test_agent_layer_is_disabled_without_mise(self) -> None:
        project = render(
            include_mise=False,
            include_agent_layer=True,
            include_fnox=True,
        )

        self.assertFalse((project / "mise.toml").exists())
        self.assertFalse((project / "apm.yml").exists())
        self.assertFalse((project / "fnox.toml").exists())
        self.assertFalse((project / ".apm").exists())

    def test_disabled_layer_is_absent_from_every_leaf(self) -> None:
        leaves = (
            ("software/python", {}),
            ("software/node", {}),
            ("software/java", {}),
            ("data/dbt", {}),
            ("authoring/content", {}),
            ("ai/skills", {}),
            ("ai/mcp", {"language": "python"}),
            ("infra/terraform", {"include_example": False}),
            ("apple/xcode", {}),
        )
        for project_type, extra in leaves:
            with self.subTest(project_type=project_type):
                project = render(
                    project_type,
                    include_mise=True,
                    include_agent_layer=False,
                    **extra,
                )
                self.assertFalse((project / "apm.yml").exists())
                self.assertFalse((project / "fnox.toml").exists())
                self.assertFalse((project / ".apm").exists())
                self.assertFalse((project / ".agents-toolkit").exists())
                self.assertNotIn("agent:sync", (project / "mise.toml").read_text())

    def run_check_unit(self, project: Path) -> subprocess.CompletedProcess[str]:
        scratch = Path(tempfile.mkdtemp(prefix="apple-gate-mise-"))
        atexit.register(shutil.rmtree, scratch, True)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        env = {
            **os.environ,
            "MISE_CACHE_DIR": str(scratch / "cache"),
            "MISE_DATA_DIR": str(scratch / "data"),
            "MISE_STATE_DIR": str(scratch / "state"),
            "MISE_OFFLINE": "true",
            "MISE_TRUSTED_CONFIG_PATHS": str(project),
        }
        return subprocess.run([MISE, "run", "--skip-tools", "check:unit"], cwd=project, env=env,
                              capture_output=True, text=True)

    def test_apple_leaf_check_unit_runs_the_projects_gate_script(self) -> None:
        project = render("apple/xcode", include_example=False, gate_script="Scripts/gate.sh")
        self.assertEqual([], [name for name in ("Package.swift", "Sources", "Tests", "Scripts/gate.sh")
                              if (project / name).exists()])
        gate = project / "Scripts/gate.sh"
        for code in (0, 1):
            with self.subTest(gate_exit=code):
                marker = project / f"gate-ran-{code}"
                gate.write_text(f"#!/bin/sh\ntouch {marker.name}\nexit {code}\n")
                gate.chmod(0o755)

                result = self.run_check_unit(project)

                self.assertTrue(marker.exists(), result.stdout + result.stderr)
                self.assertEqual(code, result.returncode, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("xcrun"), "the starter's gate runs Xcode's swift test")
    def test_apple_starter_passes_its_own_gate(self) -> None:
        project = render("apple/xcode")
        self.assertTrue(os.access(project / "Scripts/gate.sh", os.X_OK))

        result = self.run_check_unit(project)

        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertRegex(result.stdout + result.stderr, r"Test run with 1 test .*passed")

    def test_gate_script_is_asked_only_for_the_apple_leaf(self) -> None:
        self.assertNotIn("gate_script", (render("software/python") / ".copier-answers.yml").read_text())
        project = render("apple/xcode", gate_script="tools/gate.sh")
        self.assertIn("gate_script: tools/gate.sh", (project / ".copier-answers.yml").read_text())
        self.assertEqual("./tools/gate.sh", mise_config(project)["tasks"]["test:fast"]["run"])
        self.assertTrue(os.access(project / "tools/gate.sh", os.X_OK))
        for unsafe in ("Scripts/merge gate.sh", "/abs/gate.sh", "Scripts/gate'.sh", "Scripts/gate.sh\n"):
            with self.subTest(gate_script=unsafe), self.assertRaises(subprocess.CalledProcessError):
                render("apple/xcode", gate_script=unsafe)
        ignored = (project / ".gitignore").read_text().splitlines()
        self.assertEqual([], [entry for entry in (".build/", "DerivedData/", "build/", "xcuserdata/", "*.xcuserstate")
                              if entry not in ignored])

    def test_every_leaf_renders_a_hook_config_that_passes_its_own_eof_lint(self) -> None:
        for project_type, answers in LEAVES:
            for include_mise in (True, False):
                with self.subTest(project_type=project_type, include_mise=include_mise, **answers):
                    text = (render(project_type, include_mise=include_mise, **answers) / ".pre-commit-config.yaml").read_text()
                    self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"), repr(text[-40:]))

    def test_swift_keeps_four_space_indentation_in_every_leaf(self) -> None:
        # Xcode honours .editorconfig, so a 2-space default would reflow every Swift edit.
        def indent_size(editorconfig: str, name: str) -> str:
            size = ""
            sections = re.split(r"^\[(.+)\]$", editorconfig, flags=re.M)
            for glob, body in zip(sections[1::2], sections[2::2]):
                pattern = re.escape(glob).replace(r"\*", "[^/]*").replace(r"\{", "(").replace(r"\}", ")").replace(",", "|")
                if re.fullmatch(pattern, name) and (match := re.search(r"^indent_size = (\S+)", body, re.M)):
                    size = match.group(1)
            return size

        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                editorconfig = (render(project_type, **answers) / ".editorconfig").read_text()
                self.assertEqual("4", indent_size(editorconfig, "App.swift"))
                self.assertEqual("2", indent_size(editorconfig, "ci.yml"))

    def test_autofixing_hooks_skip_apm_managed_trees(self) -> None:
        # APM hash-tracks every file it deploys, so a hook that rewrites one
        # produces drift that only surfaces later as a --frozen failure.
        for project_type, fixers in (
            ("authoring/content", ("end-of-file-fixer", "trailing-whitespace", "markdownlint")),
            ("software/python", ("end-of-file-fixer", "trailing-whitespace", "ruff-check", "ruff-format")),
            ("software/node", ("end-of-file-fixer", "trailing-whitespace", "biome-check")),
        ):
            with self.subTest(project_type=project_type):
                hooks = precommit_hooks(render(project_type=project_type))
                managed = re.compile(hooks["end-of-file-fixer"]["exclude"])
                for fixer in fixers:
                    self.assertEqual(managed.pattern, hooks[fixer]["exclude"], fixer)
                self.assertNotIn("exclude", hooks["gitleaks"])
                # The lockfile is generated hashes, so it cannot carry an inline
                # pragma; everything else — vendored skills included — is scanned.
                secrets = hooks["detect-secrets"]["exclude"]
                self.assertRegex("apm.lock.yaml", secrets)
                self.assertRegex(".copier-answers.yml", secrets)
                self.assertNotRegex(".agents/skills/wayfinder/SKILL.md", secrets)

        for path in (
            ".agents/skills/wayfinder/SKILL.md",
            ".claude/skills/wayfinder/SKILL.md",
            ".claude/rules/project.md",
            ".agents/skills/audit-third-party-software/scripts/extract_strings_urls.py",
            ".codex/config.toml",
        ):
            self.assertRegex(path, managed, f"{path} must be left to APM")

        # Project-owned files stay linted, the instruction files included: the project writes them, not APM.
        for path in (
            "CLAUDE.md",
            "AGENTS.md",
            "src/AGENTS.md",
            "README.md",
            "docs/index.md",
            "src/lego_sorter/__init__.py",
            "apm.yml",
        ):
            self.assertNotRegex(path, managed, f"{path} must stay linted")

    def test_the_loops_scratch_folder_is_ignored(self) -> None:
        project = render()
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        ignored = subprocess.run(["git", "-C", str(project), "check-ignore", "tmp/loop/report.md"], capture_output=True)
        self.assertEqual(0, ignored.returncode)


NON_MAJOR_GROUPS = ["other dependencies (non-major)", "github-actions (non-major)",
                    "npm (non-major)", "python (non-major)"]


class RenovateGenerationTest(unittest.TestCase):
    def test_mise_projects_get_renovate_and_no_dependabot(self) -> None:
        project = render(include_mise=True, include_agent_layer=True)
        config = json.loads((project / "renovate.json").read_text())
        self.assertFalse((project / ".github/dependabot.yml").exists())
        self.assertNotIn("customManagers", config)  # the pack's preset carries the manager
        rules = {rule.get("groupName"): rule for rule in reversed(config["packageRules"])}  # the first rule of a group
        # Copier refuses a tree another manager changed, so the template and the agent packages update apart (#88).
        # Copier-template updates stay agent-handled drafts with `verify`; agent-pack updates drop `verify`,
        # un-draft, and automerge once CI and the tag-pin lane pass (#432).
        template_rule = rules["template"]
        self.assertEqual((["copier"], ["verify"], True, False),
                         (template_rule["matchManagers"], template_rule["addLabels"], template_rule["draftPR"], template_rule["automerge"]))
        self.assertEqual("mise run agent:sync -- --refresh", template_rule["postUpgradeTasks"]["commands"][-1])
        pack_rule = rules["agent packages"]
        self.assertEqual((["custom.regex"], False, False, True),
                         (pack_rule["matchManagers"], pack_rule["separateMajorMinor"], pack_rule["draftPR"], pack_rule["automerge"]))
        self.assertNotIn("verify", pack_rule.get("addLabels", []))
        self.assertNotIn("verify", pack_rule.get("labels", []))
        for inherited in ("prConcurrentLimit", "prHourlyLimit", "prPriority"):
            self.assertNotIn(inherited, pack_rule)
        self.assertEqual("mise run agent:sync -- --refresh", pack_rule["postUpgradeTasks"]["commands"][-1])
        maintenance = config["lockFileMaintenance"]
        self.assertEqual((True, rules["python (non-major)"]["schedule"], False),
                         (maintenance["enabled"], maintenance["schedule"], maintenance["automerge"]))
        tasks = mise_config(project)["tasks"]
        self.assertIn("deps:renovate", tasks)
        self.assertIn("^mise run agent:sync -- --refresh$", tasks["deps:renovate"]["run"])

    def test_template_group_checks_for_conflict_markers_before_agent_sync(self) -> None:
        config = json.loads((render(include_mise=True, include_agent_layer=True) / "renovate.json").read_text())
        rules = {rule.get("groupName"): rule for rule in reversed(config["packageRules"])}
        commands = rules["template"]["postUpgradeTasks"]["commands"]
        self.assertEqual(2, len(commands))
        self.assertIn("<<<<<<< ", commands[0])
        self.assertEqual("mise run agent:sync -- --refresh", commands[1])
        self.assertEqual(["mise run agent:sync -- --refresh"], rules["agent packages"]["postUpgradeTasks"]["commands"])

    def test_every_post_upgrade_command_is_allowed_by_the_renovate_runner(self) -> None:
        project = render(include_mise=True, include_agent_layer=True)
        config = json.loads((project / "renovate.json").read_text())
        run = mise_config(project)["tasks"]["deps:renovate"]["run"]
        allowed = json.loads(re.search(r"RENOVATE_ALLOWED_COMMANDS='(\[.*?\])'", run).group(1))
        commands = [c for r in config["packageRules"] for c in r.get("postUpgradeTasks", {}).get("commands", [])]
        self.assertEqual(4, len(commands))
        for command in commands:
            self.assertTrue(any(re.search(pattern, command) for pattern in allowed), command)

    def test_conflict_marker_check_names_conflicted_files_and_passes_a_clean_tree(self) -> None:
        config = json.loads((render(include_mise=True, include_agent_layer=True) / "renovate.json").read_text())
        rules = {rule.get("groupName"): rule for rule in reversed(config["packageRules"])}
        check = rules["template"]["postUpgradeTasks"]["commands"][0]
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            (tree / "sub").mkdir()
            (tree / "mise.toml").write_text("[tools]\n")

            def run() -> subprocess.CompletedProcess:
                return subprocess.run(check, shell=True, cwd=tree, capture_output=True, text=True, check=False)

            self.assertEqual(0, run().returncode)
            (tree / "mise.toml").write_text("<<<<<<< before updating\n[tools]\n=======\n[tasks]\n>>>>>>> after updating\n")
            (tree / "sub" / "a.yml").write_text("x: 1\n<<<<<<< before updating\n")
            result = run()
            self.assertNotEqual(0, result.returncode)
            self.assertIn("./mise.toml", result.stderr)
            self.assertIn("./sub/a.yml", result.stderr)

    def test_conda_tools_are_looked_up_in_conda_forge(self) -> None:
        config = json.loads((render(include_mise=True) / "renovate.json").read_text())
        [rule] = [rule for rule in config["packageRules"] if rule.get("matchDatasources") == ["conda"]]
        self.assertEqual((["mise"], ["!/\\//"], "conda-forge/{{{packageName}}}"),
                         (rule["matchManagers"], rule["matchPackageNames"], rule["overridePackageName"]))

    def test_renovate_extends_the_packs_stable_preset_and_carries_no_pack_regex(self) -> None:
        text = (render(include_mise=True, include_agent_layer=True) / "renovate.json").read_text()
        config = json.loads(text)
        self.assertEqual(["config:recommended", "github>kzarzycki/agent-skills//renovate/stable", ":semanticCommitTypeAll(chore)"],
                         config["extends"])
        self.assertNotIn("matchStrings", text)
        self.assertNotIn("engineering-v", text)
        # The preset line is a line of its own, so moving to the next line edits that one line.
        self.assertIn('\n    "github>kzarzycki/agent-skills//renovate/stable",\n', text)
        without = json.loads((render(include_mise=True, include_agent_layer=False) / "renovate.json").read_text())
        self.assertEqual(["config:recommended", ":semanticCommitTypeAll(chore)"], without["extends"])

    def test_without_the_agent_layer_renovate_has_no_apm_manager_or_task(self) -> None:
        config = json.loads((render(include_mise=True, include_agent_layer=False) / "renovate.json").read_text())
        self.assertNotIn("customManagers", config)
        self.assertNotIn("postUpgradeTasks", json.dumps(config))

    def test_apm_tool_stays_separate_from_agent_packages_with_verify(self) -> None:
        config = json.loads((render(include_mise=True, include_agent_layer=True) / "renovate.json").read_text())
        [rule] = [r for r in config["packageRules"] if r.get("matchDepNames") == ["github:microsoft/apm"]]
        [pack] = [r for r in config["packageRules"] if r.get("matchManagers") == ["custom.regex"]]
        self.assertEqual(["mise"], rule["matchManagers"])
        self.assertEqual("apm tool", rule["groupName"])
        self.assertNotEqual(pack["groupName"], rule["groupName"])
        self.assertEqual(["verify", "risk:critical"], rule["addLabels"])
        self.assertIs(True, rule["draftPR"])
        self.assertIs(False, rule["automerge"])
        self.assertEqual(pack["postUpgradeTasks"], rule["postUpgradeTasks"])
        self.assertNotIn("addLabels", pack)
        # It follows every non-major rule, so its settings win for the apm pin.
        rules = config["packageRules"]
        for name in NON_MAJOR_GROUPS:
            self.assertGreater(rules.index(rule), rules.index(next(r for r in rules if r.get("groupName") == name)))

    def test_non_major_updates_group_weekly_by_ecosystem_and_automerge_on_checks_and_the_verifier(self) -> None:
        for agent_layer in (True, False):
            # a group automerges only where the loop's verifier gate is on, which needs the agent layer
            config = json.loads((render(include_mise=True, include_agent_layer=agent_layer, loop=agent_layer) / "renovate.json").read_text())
            rules = config["packageRules"]
            by_name = {r["groupName"]: r for r in rules if r.get("groupName") in NON_MAJOR_GROUPS}
            self.assertEqual(sorted(NON_MAJOR_GROUPS), sorted(by_name))
            managers = {"github-actions (non-major)": ["github-actions"],
                        "npm (non-major)": ["npm"]}
            for name, rule in by_name.items():
                self.assertEqual(["minor", "patch"], rule["matchUpdateTypes"], name)  # a pin or a digest never automerges
                self.assertEqual((["* 0-5 * * 1"], "3 days", agent_layer), (rule["schedule"], rule["minimumReleaseAge"], rule["automerge"]), name)
                if name in managers:
                    self.assertEqual(managers[name], rule["matchManagers"], name)
            self.assertIn("uv", by_name["python (non-major)"]["matchManagers"])
            self.assertNotIn("matchManagers", by_name["other dependencies (non-major)"])
            fallback = rules.index(by_name["other dependencies (non-major)"])
            for name in NON_MAJOR_GROUPS[1:]:
                self.assertGreater(rules.index(by_name[name]), fallback)
            [major] = [r for r in rules if r.get("matchUpdateTypes") == ["major"]]
            self.assertNotIn("groupName", major)
            self.assertEqual((["verify", "risk:critical"], True, False), (major["addLabels"], major["draftPR"], major["automerge"]))
            self.assertIs(False, config["lockFileMaintenance"]["automerge"])
            # The template and conda/copier overrides keep precedence over the non-major rules.
            last_group = max(rules.index(r) for r in by_name.values())
            for rule in rules:
                if rule.get("groupName") == "template" or "overridePackageName" in rule:
                    self.assertGreater(rules.index(rule), last_group)
            # only the routine non-major groups and agent-pack rule automerge: template, apm tool, and critical rules stay manual
            expected_automerge = sorted([*NON_MAJOR_GROUPS, "agent packages"]) if agent_layer else []
            self.assertEqual(expected_automerge, sorted(r["groupName"] for r in rules if r.get("automerge") is True))

    def test_the_weekly_renovate_workflow_exists_only_with_the_agent_layer(self) -> None:
        workflow = ".github/workflows/renovate.yml"
        project = render(include_mise=True, include_agent_layer=True)
        text = (project / workflow).read_text()
        data = yaml.safe_load(text)
        self.assertEqual(["23 4 * * 1"], [s["cron"] for s in data[True]["schedule"]])
        self.assertIn("workflow_dispatch", data[True])
        self.assertIn("secrets.RENOVATE_TOKEN", text)
        self.assertNotRegex(text, r"\$\{\{[^}]*(github\.token|GITHUB_TOKEN)")
        self.assertIn("run: mise run deps:renovate-weekly", text)
        # #440: a missing secret fails the run, naming it; only the explicit variable skips the job.
        task = mise_config(project)["tasks"]["deps:renovate-weekly"]["run"]
        env = {k: v for k, v in os.environ.items() if k != "RENOVATE_TOKEN"}
        unset = subprocess.run(["sh", "-c", task], cwd=project, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(1, unset.returncode, unset.stdout + unset.stderr)
        self.assertIn("::error", unset.stdout)
        self.assertIn("RENOVATE_TOKEN", unset.stdout)
        self.assertIn("RENOVATE_WORKFLOW", unset.stdout)
        self.assertEqual("${{ vars.RENOVATE_WORKFLOW != 'off' }}", data["jobs"]["renovate"]["if"])
        guarded = yaml.safe_load((render(include_mise=True, include_agent_layer=True, github_repository="o/r") / workflow).read_text())
        self.assertEqual("${{ github.repository == 'o/r' && vars.RENOVATE_WORKFLOW != 'off' }}", guarded["jobs"]["renovate"]["if"])
        self.assertIn("mise run deps:renovate\n", task)
        # #187: the setup steps live in the template's README, which a generated or adopted repo does not have.
        url = "https://github.com/kzarzycki/project-templates#weekly-run-in-github-actions-agent-layer"
        self.assertIn(url, text)
        self.assertIn(url, task)
        self.assertNotIn("Dependency updates: Renovate", text + task)
        headings = re.findall(r"^#+ (.+)$", (ROOT / "README.md").read_text(), re.MULTILINE)
        slug = lambda heading: re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")  # GitHub's heading anchor
        self.assertIn(url.split("#", 1)[1], [slug(heading) for heading in headings])
        for line in re.findall(r"uses: (\S+)", text):
            self.assertRegex(line, r"@[0-9a-f]{40}$")
        for answers in ({"include_agent_layer": False}, {"include_mise": False}):
            with self.subTest(**answers):
                self.assertFalse((render(**answers) / workflow).exists())
        for linter, args in (("actionlint", ()), ("zizmor", ("--offline",))):
            with self.subTest(linter=linter):
                result = subprocess.run(
                    [MISE, "exec", linter_tool(project, linter), "--", linter, *args, workflow],
                    cwd=project, capture_output=True, text=True,
                )
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_without_mise_dependabot_stays(self) -> None:
        project = render(include_mise=False)
        self.assertTrue((project / ".github/dependabot.yml").exists())
        self.assertFalse((project / "renovate.json").exists())


TEMPLATE_IGNORE = shutil.ignore_patterns(".git", ".superpowers", ".pytest_cache", ".ruff_cache", ".venv", "__pycache__", "_out", "tmp", "apm_modules", "node_modules")
GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com"]


def template_repo(scratch: Path, name: str, tag: str, patch: dict[str, tuple[str, str]] | None = None) -> Path:
    """A git copy of this template at `tag`, with `patch` ({path: (old, new)}) applied to it first."""
    template = scratch / name
    shutil.copytree(ROOT, template, ignore=TEMPLATE_IGNORE)
    for path, (old, new) in (patch or {}).items():
        text = (template / path).read_text()
        assert old in text, (path, old)
        (template / path).write_text(text.replace(old, new, 1))
    subprocess.run(["git", "init", "-q"], cwd=template, check=True)
    subprocess.run(["git", "add", "-A"], cwd=template, check=True)
    subprocess.run([*GIT, "commit", "--no-verify", "-qm", tag], cwd=template, check=True)
    subprocess.run(["git", "tag", tag], cwd=template, check=True)
    return template


def template_from_tag(destination: Path, old: str, new: str) -> Path:
    """A git template at `destination` whose `old` tag is this repo's tree at `old` and whose `new` tag is the tree under test."""
    destination.mkdir(parents=True)
    archive = subprocess.run(["git", "archive", old], cwd=ROOT, capture_output=True, check=True)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(destination, filter="data")
    subprocess.run(["git", "init", "-q"], cwd=destination, check=True)
    for tag in (old, new):
        if tag == new:
            for path in destination.iterdir():
                if path.name != ".git":
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
            shutil.copytree(ROOT, destination, ignore=TEMPLATE_IGNORE, dirs_exist_ok=True)
        subprocess.run(["git", "add", "-A"], cwd=destination, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", tag], cwd=destination, check=True)
        subprocess.run(["git", "tag", tag], cwd=destination, check=True)
    return destination


def retag_template(template: Path, tag: str, patch: dict[str, tuple[str, str]]) -> None:
    for path, (old, new) in patch.items():
        text = (template / path).read_text()
        assert old in text, (path, old)
        (template / path).write_text(text.replace(old, new, 1))
    subprocess.run(["git", "add", "-A"], cwd=template, check=True)
    subprocess.run([*GIT, "commit", "--no-verify", "-qm", tag], cwd=template, check=True)
    subprocess.run(["git", "tag", tag], cwd=template, check=True)


def generate_project(template: Path, project: Path) -> None:
    subprocess.run(
        ["copier", "copy", "--trust", "--defaults", "--skip-tasks", "--data", "project_name=pack-pin-test",
         "--data", "project_type=software/python", "--data", "include_mise=true", "--data", "include_agent_layer=true",
         str(template), str(project)],
        check=True, capture_output=True, text=True,
    )
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    commit_project(project, "generate")


def update_project(project: Path) -> None:
    result = subprocess.run(["copier", "update", "--trust", "--defaults", "--skip-tasks"], cwd=project, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


class PackVersionOwnershipTest(unittest.TestCase):
    """The pack's version is the project's: the template sets none, and `copier update` keeps the project's own."""

    def scratch(self) -> Path:
        scratch = Path(tempfile.mkdtemp(prefix="pack-version-"))
        atexit.register(shutil.rmtree, scratch, True)
        return scratch

    def test_a_generated_apm_yml_names_the_pack_with_no_ref_and_renovate_only_extends_the_preset(self) -> None:
        project = render(include_mise=True, include_agent_layer=True)
        manifest = (project / "apm.yml").read_text()
        self.assertEqual(["kzarzycki/agent-skills/engineering"], yaml.safe_load(manifest)["dependencies"]["apm"])
        self.assertNotIn("ref:", manifest)
        self.assertNotIn("engineering_capability_ref", (project / ".copier-answers.yml").read_text())
        renovate = (project / "renovate.json").read_text()
        self.assertIn("github>kzarzycki/agent-skills//renovate/stable", json.loads(renovate)["extends"])
        for regex_part in ("matchStrings", "customManagers", "extractVersionTemplate", "engineering-v"):
            self.assertNotIn(regex_part, renovate)

    def test_a_projects_own_pin_and_preset_line_survive_a_template_update_to_those_files(self) -> None:
        scratch = self.scratch()
        template = template_repo(scratch, "template", "v0.6.0")
        project = scratch / "project"
        generate_project(template, project)
        # The project pins the pack (the setup step, or its owner) and moves to the next line.
        pin_pack(project, "engineering-v0.38.0")  # above the template's floor, which an update would raise it to
        renovate = project / "renovate.json"
        stable = '"github>kzarzycki/agent-skills//renovate/stable"'
        self.assertIn(stable, renovate.read_text())
        renovate.write_text(renovate.read_text().replace(stable, '"github>kzarzycki/agent-skills//renovate/next"'))
        commit_project(project, "own edits")

        retag_template(template, "v0.7.0", {
            "templates/_base/_apm_yml.part": ("integrations.", "integrations (a template change)."),
            "templates/_base/_renovate.json.jinja": ('"timezone": "UTC"', '"timezone": "Europe/Warsaw"'),
        })
        update_project(project)

        manifest = (project / "apm.yml").read_text()
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": "engineering-v0.38.0"}],
                         yaml.safe_load(manifest)["dependencies"]["apm"])
        self.assertIn("(a template change)", manifest)
        config = json.loads(renovate.read_text())
        self.assertIn("github>kzarzycki/agent-skills//renovate/next", config["extends"])
        self.assertNotIn("github>kzarzycki/agent-skills//renovate/stable", config["extends"])
        self.assertEqual("Europe/Warsaw", config["timezone"])
        # A conflict marker starts a line; renovate.json's own postUpgradeTask greps for one inside a string.
        self.assertIsNone(re.search(r"^<<<<<<< ", manifest + renovate.read_text(), re.M))

    def test_a_project_generated_from_the_template_that_set_the_ref_keeps_its_ref_through_update(self) -> None:
        scratch = self.scratch()
        # Today's template: the hidden answer, written into apm.yml, and the regex in renovate.json.
        before = template_repo(scratch, "template", "v0.14.2", {
            "copier.yml": ("_exclude:\n", 'engineering_capability_ref:\n  type: str\n  when: false\n  default: "engineering-v0.38.0"\n\n_exclude:\n'),
            "templates/_base/_apm_yml.part": ("  apm:\n\n    - {{ engineering_capability_source }}\n\n{% else %}", "  apm:\n{% if engineering_capability_ref %}\n    - git: {{ engineering_capability_source }}\n      ref: {{ engineering_capability_ref }}\n{% else %}\n    - {{ engineering_capability_source }}\n{% endif %}\n{% else %}"),
        })
        project = scratch / "project"
        generate_project(before, project)
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": "engineering-v0.38.0"}],
                         yaml.safe_load((project / "apm.yml").read_text())["dependencies"]["apm"])
        # Renovate has moved it since (above the template's floor), and the project added a key of its own.
        manifest = project / "apm.yml"
        manifest.write_text(manifest.read_text().replace("engineering-v0.38.0", "engineering-v0.38.2").replace("mcp: []", "mcp: []\n# project note"))
        commit_project(project, "renovate bump")

        # The template as it is now, one release later.
        for path in ("copier.yml", "templates/_base/_apm_yml.part"):
            shutil.copy(ROOT / path, before / path)
        subprocess.run(["git", "add", "-A"], cwd=before, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "v0.15.0"], cwd=before, check=True)
        subprocess.run(["git", "tag", "v0.15.0"], cwd=before, check=True)
        update_project(project)

        text = manifest.read_text()
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": "engineering-v0.38.2"}],
                         yaml.safe_load(text)["dependencies"]["apm"])
        self.assertIn("# project note", text)
        self.assertNotIn("<<<<<<<", text)
        self.assertIn("_commit: v0.15.0", (project / ".copier-answers.yml").read_text())
        # A second update has nothing to migrate and moves nothing.
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "update"], cwd=project, check=True)
        self.assertEqual(text, manifest.read_text())

    def pack_remote(self, scratch: Path, tags: tuple[str, ...]) -> Path:
        remote = scratch / "agent-skills"
        remote.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=remote, check=True)
        (remote / "README.md").write_text("pack\n")
        subprocess.run(["git", "add", "-A"], cwd=remote, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "pack"], cwd=remote, check=True)
        for tag in tags:
            subprocess.run(["git", "tag", tag], cwd=remote, check=True)
        return remote

    def run_first_pin(self, project: Path, scratch: Path, remote: str) -> subprocess.CompletedProcess:
        config = scratch / "gitconfig"
        config.write_text(f'[url "{remote}"]\n  insteadOf = https://github.com/kzarzycki/agent-skills\n')
        env = {**os.environ, "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(["bash", str(ROOT / "_pack_pin.sh"), "first"], cwd=project, env=env, capture_output=True, text=True)

    def test_setup_pins_the_newest_stable_release_tag_at_or_above_the_floor_once(self) -> None:
        scratch = self.scratch()
        remote = self.pack_remote(scratch, ("engineering-v0.9.1", "engineering-v0.38.0", "engineering-v0.38.1", "engineering-v0.39.0-next",
                                            "engineering-v0.39.0-dev", "gatekeeper-v9.0.0", "engineering-v0.2.0"))
        project = render(include_mise=True, include_agent_layer=True)

        result = self.run_first_pin(project, scratch, f"file://{remote}")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": "engineering-v0.38.1"}],
                         yaml.safe_load((project / "apm.yml").read_text())["dependencies"]["apm"])
        # A later release is the project's (Renovate's) to take: a second run leaves the pin where it is.
        subprocess.run(["git", "tag", "engineering-v0.40.0"], cwd=remote, check=True)
        self.assertEqual(0, self.run_first_pin(project, scratch, f"file://{remote}").returncode)
        self.assertIn("ref: engineering-v0.38.1", (project / "apm.yml").read_text())

    def test_setup_pins_the_floor_when_no_stable_release_reaches_it(self) -> None:
        scratch = self.scratch()
        # every stable release predates the floor (0.37.123-dev); a newer -dev tag is no stable release
        remote = self.pack_remote(scratch, ("engineering-v0.37.67", "engineering-v0.10.0", "engineering-v0.37.70-dev"))
        project = render(include_mise=True, include_agent_layer=True)

        result = self.run_first_pin(project, scratch, f"file://{remote}")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": PACK_REF}],
                         yaml.safe_load((project / "apm.yml").read_text())["dependencies"]["apm"])

    def run_floor(self, project: Path) -> subprocess.CompletedProcess:
        """The floor as copier.yml's migration runs it, on the pack's repo."""
        result = subprocess.run(["bash", str(ROOT / "_pack_pin.sh"), "floor", "kzarzycki/agent-skills"],
                                cwd=project, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)  # the floor reports by message, never by status
        return result

    def lock(self, project: Path, *refs: str) -> None:
        """An apm.lock.yaml as agent:sync writes it, one entry per `<package>-v...` release (deployed files left out)."""
        entries = "".join(f"- repo_url: kzarzycki/agent-skills\n  name: {ref.split('-v')[0]}\n  resolved_ref: {ref}\n"
                          f"  virtual_path: {ref.split('-v')[0]}\n  deployed_files: []\n" for ref in refs)
        (project / "apm.lock.yaml").write_text(f"lockfile_version: '4'\ndependencies:\n{entries}")

    def pins(self, project: Path) -> list:
        return yaml.safe_load((project / "apm.yml").read_text())["dependencies"]["apm"]

    def test_an_update_raises_a_release_pin_below_the_floor_and_leaves_any_other_ref(self) -> None:
        project = render(include_mise=True, include_agent_layer=True)
        manifest = project / "apm.yml"
        refless = manifest.read_text()
        for ref, expected in (
            ("engineering-v0.37.19-dev", PACK_REF),
            ("engineering-v0.36.0", PACK_REF),
            ("engineering-v0.37.67", PACK_REF),
            (PACK_REF, PACK_REF),
            ("engineering-v0.37.123", "engineering-v0.37.123"),  # the stable release of the floor's version is newer
            ("engineering-v0.38.0-next", "engineering-v0.38.0-next"),
            ("main", "main"),  # a branch or a commit is the project's choice
            ("'^0.5.0'", PACK_REF),  # with no lock entry, a range is judged by its own version
            ("~0.38.0", "~0.38.0"),
        ):
            with self.subTest(ref=ref):
                manifest.write_text(refless)
                pin_pack(project, ref)
                result = self.run_floor(project)
                self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": expected}], self.pins(project))
                self.assertEqual(ref != expected, f"raised to {PACK_REF}" in result.stdout, result.stdout)
                # nothing is skipped silently: a ref the floor can't judge is named, a release it keeps is not
                self.assertEqual(ref == "main", "pin main is no release" in result.stdout, result.stdout)
        manifest.write_text(refless)
        result = self.run_floor(project)
        self.assertEqual(refless, manifest.read_text())  # a ref-less line with no lock entry installs the default branch
        self.assertIn("kzarzycki/agent-skills/engineering has no ref and apm.lock.yaml no entry for it", result.stdout)
        manifest.write_text(refless.replace("    - kzarzycki/agent-skills/engineering\n", "    - kzarzycki/agent-skills/engineering#main\n"))
        result = self.run_floor(project)
        self.assertIn("kzarzycki/agent-skills/engineering#main is pinned in the <source>#<ref> form", result.stdout)
        # a range locked at no release (a commit) can't be judged: named, left as it is
        manifest.write_text(refless)
        pin_pack(project, "^0.5.0")
        self.lock(project, "engineering-v0.5.0")
        lock = project / "apm.lock.yaml"
        lock.write_text(lock.read_text().replace("resolved_ref: engineering-v0.5.0", "resolved_ref: 0123abc"))
        pinned = manifest.read_text()
        result = self.run_floor(project)
        self.assertEqual(pinned, manifest.read_text())
        self.assertIn("pin ^0.5.0 (apm.lock.yaml: 0123abc) is locked at no release", result.stdout)
        # a floor that can't write apm.yml still exits 0: the migrations after it have to run
        manifest.write_text(refless)
        pin_pack(project, "engineering-v0.36.0")
        (project / "apm.yml.new").mkdir()
        result = self.run_floor(project)
        self.assertIn("pin engineering-v0.36.0 is below", result.stdout)
        (project / "apm.yml.new").rmdir()

    def test_the_floor_pins_a_ref_less_line_whose_locked_release_is_below_it(self) -> None:
        # kzarzycki/blueprints#7: apm installs the locked release for a ref-less line, so the lock is what is judged.
        project = render(include_mise=True, include_agent_layer=True)
        manifest = project / "apm.yml"
        before = manifest.read_text()
        self.assertIn("    - kzarzycki/agent-skills/engineering\n", before)
        self.lock(project, "engineering-v0.7.0")

        result = self.run_floor(project)

        pinned = "    - git: kzarzycki/agent-skills/engineering\n      ref: engineering-v0.37.123-dev\n"
        self.assertEqual(before.replace("    - kzarzycki/agent-skills/engineering\n", pinned), manifest.read_text())
        self.assertEqual(1, len(result.stdout.splitlines()), result.stdout)
        self.assertRegex(result.stdout, r"kzarzycki/agent-skills/engineering .*engineering-v0\.7\.0.* is below "
                                        r"engineering-v0\.37\.123-dev.*raised to engineering-v0\.37\.123-dev; run mise run agent:sync")

        # the `- git:` form with no ref gains one under it, its other keys kept
        manifest.write_text(before.replace("    - kzarzycki/agent-skills/engineering\n",
                                           "    - git: kzarzycki/agent-skills/engineering\n      alias: eng\n"))
        self.run_floor(project)
        self.assertEqual(before.replace("    - kzarzycki/agent-skills/engineering\n", pinned + "      alias: eng\n"),
                         manifest.read_text())
        # a ref under another key of the same entry is still its ref
        manifest.write_text(before.replace("    - kzarzycki/agent-skills/engineering\n",
                                           "    - git: kzarzycki/agent-skills/engineering\n      alias: eng\n      ref: ^0.5.0\n"))
        self.run_floor(project)
        self.assertEqual(before.replace("    - kzarzycki/agent-skills/engineering\n",
                                        "    - git: kzarzycki/agent-skills/engineering\n      alias: eng\n"
                                        "      ref: engineering-v0.37.123-dev\n"), manifest.read_text())

    def test_the_floor_raises_a_range_pin_whose_locked_release_is_below_it(self) -> None:
        # kzarzycki/flowbench#199: apm resolves `^0.5.0` to the 0.5 line, below the floor.
        project = render(include_mise=True, include_agent_layer=True)
        manifest = project / "apm.yml"
        refless = manifest.read_text()
        pin_pack(project, "^0.5.0  # the 0.5 line")
        self.lock(project, "engineering-v0.5.0")
        result = self.run_floor(project)
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": PACK_REF}], self.pins(project))
        self.assertIn(f"      ref: {PACK_REF}  # the 0.5 line\n", manifest.read_text())  # only the ref changes
        self.assertIn(f"pin ^0.5.0 (apm.lock.yaml: engineering-v0.5.0) is below {PACK_REF}", result.stdout)
        self.assertIn("run mise run agent:sync", result.stdout)

        # a range whose locked release is at or above the floor is the project's choice: no edit, no line
        manifest.write_text(refless)
        pin_pack(project, "^0.38.0")
        self.lock(project, "engineering-v0.38.2")
        pinned = manifest.read_text()
        result = self.run_floor(project)
        self.assertEqual(pinned, manifest.read_text())
        self.assertEqual("", result.stdout)

    def test_the_floor_raises_a_tilde_range_whose_locked_release_is_below_it(self) -> None:
        # npm's `~X.Y.Z`, the other range form the spec names, is judged like a caret: by the locked release.
        project = render(include_mise=True, include_agent_layer=True)
        pin_pack(project, "~0.5.0")
        self.lock(project, "engineering-v0.5.2")
        result = self.run_floor(project)
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": PACK_REF}], self.pins(project))
        self.assertEqual([f"  → apm.yml's kzarzycki/agent-skills/engineering pin ~0.5.0 (apm.lock.yaml: engineering-v0.5.2) is "
                          f"below {PACK_REF}, the oldest release that reads this template's files: raised to {PACK_REF}; run "
                          "mise run agent:sync"], result.stdout.splitlines())

    def test_the_floor_leaves_apm_yml_alone_beside_a_stale_apm_yml_new(self) -> None:
        # a run that stopped between writing apm.yml.new and moving it left the file behind; the next floor, with no pin
        # to change, must not move that stale file over apm.yml
        project = render(include_mise=True, include_agent_layer=True)
        pin_pack(project, PACK_REF)
        manifest = project / "apm.yml"
        pinned = manifest.read_bytes()
        (project / "apm.yml.new").write_text("stale: an older apm.yml\n")
        result = self.run_floor(project)
        self.assertEqual("", result.stdout)
        self.assertEqual(pinned, manifest.read_bytes())

    def test_the_floor_reads_a_source_line_with_an_inline_comment(self) -> None:
        # a `# comment` after the source is YAML's, not part of it: the pin is judged, and the comment stays
        project = render(include_mise=True, include_agent_layer=True)
        manifest = project / "apm.yml"
        refless = manifest.read_text()
        line = "    - kzarzycki/agent-skills/engineering\n"
        self.lock(project, "engineering-v0.5.0")
        for form, before, after in (
            ("git", "    - git: kzarzycki/agent-skills/engineering  # the main pack\n      ref: ^0.5.0\n",
             f"    - git: kzarzycki/agent-skills/engineering  # the main pack\n      ref: {PACK_REF}\n"),
            ("short", "    - kzarzycki/agent-skills/engineering  # the main pack\n",
             f"    - git: kzarzycki/agent-skills/engineering  # the main pack\n      ref: {PACK_REF}\n"),
        ):
            with self.subTest(form=form):
                manifest.write_text(refless.replace(line, before))
                result = self.run_floor(project)
                self.assertEqual(refless.replace(line, after), manifest.read_text())
                self.assertIn(f"apm.yml's kzarzycki/agent-skills/engineering pin", result.stdout)
                self.assertIn(f"raised to {PACK_REF}", result.stdout)
                self.assertNotIn("#<ref> form", result.stdout)

    def test_the_floor_raises_every_agent_skills_pin_to_the_engineering_release(self) -> None:
        # kzarzycki/homelab#441: apm refuses engineering at the floor beside gatekeeper-v0.1.30-next. agent-skills tags
        # every package at each release, so `<package>-v<the engineering version>` exists.
        project = render(include_mise=True, include_agent_layer=True)
        manifest = project / "apm.yml"
        refless = manifest.read_text()

        def siblings(engineering: str, **refs: str) -> None:
            manifest.write_text(refless)
            pin_pack(project, engineering)
            text = manifest.read_text()
            lines = "".join(f"    - git: kzarzycki/agent-skills/{package}\n      ref: {ref}\n" for package, ref in refs.items())
            manifest.write_text(text.replace(f"      ref: {engineering}\n", f"      ref: {engineering}\n{lines}"))

        siblings("engineering-v0.37.19-dev", gatekeeper="gatekeeper-v0.1.30-next", loop="loop-v0.37.19-dev")
        text = manifest.read_text()
        manifest.write_text(text.replace("  mcp:", "    - kzarzycki/agent-skills/engineering-hooks\n  mcp:", 1))
        self.lock(project, "engineering-v0.37.19-dev", "gatekeeper-v0.1.30-next", "loop-v0.37.19-dev",
                  "engineering-hooks-v0.37.19-dev")
        result = self.run_floor(project)
        self.assertEqual([{"git": f"kzarzycki/agent-skills/{package}", "ref": f"{package}-v0.37.123-dev"}
                          for package in ("engineering", "gatekeeper", "loop", "gatekeeper-hooks")], self.pins(project))
        self.assertEqual(4, len(result.stdout.splitlines()), result.stdout)
        for package, old in (("engineering", "engineering-v0.37.19-dev"), ("gatekeeper", "gatekeeper-v0.1.30-next"),
                             ("loop", "loop-v0.37.19-dev")):
            self.assertIn(f"kzarzycki/agent-skills/{package} pin {old}", result.stdout)
            self.assertIn(f"raised to {package}-v0.37.123-dev; run mise run agent:sync", result.stdout)
        self.assertIn("kzarzycki/agent-skills/engineering-hooks pin <no ref>", result.stdout)
        self.assertIn("renamed to kzarzycki/agent-skills/gatekeeper-hooks and raised to gatekeeper-hooks-v0.37.123-dev; run mise run agent:sync", result.stdout)

        # explicit `- git: kzarzycki/agent-skills/engineering-hooks` + `ref:` is also renamed to gatekeeper-hooks
        siblings("engineering-v0.37.19-dev", **{"engineering-hooks": "engineering-hooks-v0.37.19-dev"})
        (project / "apm.lock.yaml").unlink()
        result = self.run_floor(project)
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": "engineering-v0.37.123-dev"},
                          {"git": "kzarzycki/agent-skills/gatekeeper-hooks", "ref": "gatekeeper-hooks-v0.37.123-dev"}], self.pins(project))
        self.assertIn("renamed to kzarzycki/agent-skills/gatekeeper-hooks and raised to gatekeeper-hooks-v0.37.123-dev", result.stdout)

        # above the floor, the engineering release is the target; a sibling pinned newer is the project's choice
        siblings("engineering-v0.38.0", gatekeeper="gatekeeper-v0.1.30-next", loop="loop-v0.39.0")
        (project / "apm.lock.yaml").unlink(missing_ok=True)
        result = self.run_floor(project)
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": "engineering-v0.38.0"},
                          {"git": "kzarzycki/agent-skills/gatekeeper", "ref": "gatekeeper-v0.38.0"},
                          {"git": "kzarzycki/agent-skills/loop", "ref": "loop-v0.39.0"}], self.pins(project))
        self.assertEqual(["  → apm.yml's kzarzycki/agent-skills/gatekeeper pin gatekeeper-v0.1.30-next is below "
                          "engineering-v0.38.0, the engineering pack's release: raised to gatekeeper-v0.38.0; run mise run "
                          "agent:sync"], result.stdout.splitlines())
        siblings("engineering-v0.38.0", gatekeeper="gatekeeper-v0.39.0")
        pinned = manifest.read_text()
        self.assertEqual("", self.run_floor(project).stdout)
        self.assertEqual(pinned, manifest.read_text())

    def test_the_floor_raises_pins_inside_conflict_markers_and_says_so(self) -> None:
        # kzarzycki/flowbench#199: the update's three-way merge left markers around the pin, and the floor said nothing.
        project = render(include_mise=True, include_agent_layer=True)
        manifest = project / "apm.yml"
        line = "    - kzarzycki/agent-skills/engineering\n"
        markers = ("<<<<<<< before updating\n", "||||||| last update\n", "=======\n", ">>>>>>> after updating\n")
        rendered = manifest.read_text()
        conflicted = rendered.replace(line, (
            f"{markers[0]}    - git: kzarzycki/agent-skills/engineering\n      ref: ^0.5.0\n{markers[1]}{line}"
            f"{markers[2]}{line}{markers[3]}"))
        manifest.write_text(conflicted)
        self.lock(project, "engineering-v0.5.0")

        result = self.run_floor(project)

        pinned = f"    - git: kzarzycki/agent-skills/engineering\n      ref: {PACK_REF}\n"
        self.assertEqual(manifest.read_text(), conflicted.replace("      ref: ^0.5.0\n", f"      ref: {PACK_REF}\n")
                         .replace(line, pinned))
        text = manifest.read_text()
        for marker in markers:  # byte for byte, once each, in their places
            self.assertEqual(1, text.count(marker), text)
        self.assertEqual(3, text.count(pinned), text)  # each side, and the base
        self.assertIn("pin ^0.5.0 (apm.lock.yaml: engineering-v0.5.0) is below", result.stdout)
        self.assertIn("pin <no ref> (apm.lock.yaml: engineering-v0.5.0) is below", result.stdout)
        self.assertIn("apm.yml has merge conflict markers", result.stdout)
        self.assertIn("resolve the conflict", result.stdout)

        # markers between the `- git:` line and its ref: each side's ref is still that pack's
        source = "    - git: kzarzycki/agent-skills/engineering\n"
        manifest.write_text(rendered.replace(line, (
            f"{source}{markers[0]}      ref: ^0.5.0\n{markers[2]}      ref: engineering-v0.36.0\n{markers[3]}"
            "    - git: kzarzycki/agent-skills/gatekeeper\n      ref: gatekeeper-v0.1.30-next\n")))
        result = self.run_floor(project)
        self.assertIn(f"{source}{markers[0]}      ref: {PACK_REF}\n{markers[2]}      ref: {PACK_REF}\n{markers[3]}"
                      "    - git: kzarzycki/agent-skills/gatekeeper\n      ref: gatekeeper-v0.37.123-dev\n",
                      manifest.read_text())
        self.assertIn("pin engineering-v0.36.0 is below", result.stdout)
        self.assertIn("apm.yml has merge conflict markers", result.stdout)

    def test_setup_offline_pins_the_floor_and_says_so(self) -> None:
        scratch = self.scratch()
        project = render(include_mise=True, include_agent_layer=True)

        result = self.run_first_pin(project, scratch, f"file://{scratch}/missing")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([{"git": "kzarzycki/agent-skills/engineering", "ref": PACK_REF}],
                         yaml.safe_load((project / "apm.yml").read_text())["dependencies"]["apm"])
        self.assertIn("pinning the floor release", result.stderr)

    def test_a_next_pin_moves_renovate_to_the_packs_next_preset_and_a_stable_pin_leaves_the_line_alone(self) -> None:
        # #187: the stable preset's pattern matches no `-next` ref, so a -next pin under it never gets a bump.
        stable, next_ = "github>kzarzycki/agent-skills//renovate/stable", "github>kzarzycki/agent-skills//renovate/next"
        preset = lambda project: subprocess.run(["bash", str(ROOT / "_pack_pin.sh"), "preset", "kzarzycki/agent-skills/engineering"],
                                                cwd=project, capture_output=True, text=True, check=True)
        extends = lambda project: json.loads((project / "renovate.json").read_text())["extends"]

        on_next = render(include_mise=True, include_agent_layer=True, engineering_capability_ref="engineering-v0.36.6-next")
        before = (on_next / "renovate.json").read_text()
        preset(on_next)
        self.assertEqual(["config:recommended", next_, ":semanticCommitTypeAll(chore)"], extends(on_next))
        self.assertEqual(before.replace(stable, next_), (on_next / "renovate.json").read_text())  # that one line only
        preset(on_next)  # idempotent
        self.assertIn(next_, extends(on_next))

        on_stable = render(include_mise=True, include_agent_layer=True, engineering_capability_ref="engineering-v0.36.2")
        preset(on_stable)
        self.assertIn(stable, extends(on_stable))
        # A project that chose next while on a stable pin keeps that choice.
        renovate = on_stable / "renovate.json"
        renovate.write_text(renovate.read_text().replace(stable, next_))
        preset(on_stable)
        self.assertIn(next_, extends(on_stable))

    def test_a_dev_pin_moves_renovate_to_the_packs_dev_preset(self) -> None:
        # agent-skills#3334 renamed the prerelease suffix -next to -dev: a -dev pin under the stable preset gets no bump.
        stable, dev = "github>kzarzycki/agent-skills//renovate/stable", "github>kzarzycki/agent-skills//renovate/dev"
        project = render(include_mise=True, include_agent_layer=True, engineering_capability_ref=PACK_REF)
        self.assertTrue(PACK_REF.endswith("-dev"), PACK_REF)
        before = (project / "renovate.json").read_text()
        outputs = []
        for _ in range(2):  # idempotent
            outputs.append(subprocess.run(["bash", str(ROOT / "_pack_pin.sh"), "preset", "kzarzycki/agent-skills/engineering"],
                                          cwd=project, capture_output=True, text=True, check=True).stdout)
            self.assertEqual(before.replace(stable, dev), (project / "renovate.json").read_text())  # that one line only
        self.assertIn("follows the pack's dev line, as its -dev pin", outputs[0])
        self.assertEqual("", outputs[1])
        self.assertIn(f"ref: {PACK_REF}", (project / "apm.yml").read_text())

    def test_the_dev_preset_matches_the_pinned_dev_ref(self) -> None:
        # The preset this pin moves to must find the pin and read its version, or Renovate still never bumps it.
        preset = json.loads((pinned_pack() / "renovate/dev.json").read_text())
        manager = preset["customManagers"][0]
        project = render(include_mise=True, include_agent_layer=True, engineering_capability_ref=PACK_REF)
        manifest = (project / "apm.yml").read_text()
        found = re.search(manager["matchStrings"][0].replace("(?<", "(?P<"), manifest)
        self.assertIsNotNone(found, manifest)
        self.assertEqual(PACK_REF.removeprefix("engineering-v"), found["currentValue"])
        extract = manager["extractVersionTemplate"].replace("{{{package}}}", found["package"]).replace("(?<", "(?P<")
        self.assertEqual(found["currentValue"], re.match(extract, PACK_REF)["version"])

    def test_another_packages_next_pin_leaves_a_stable_pack_on_the_stable_preset(self) -> None:
        # The preset follows the pack's own pin, the ref directly under its `- git:` line, not any ref in apm.yml.
        project = render(include_mise=True, include_agent_layer=True, engineering_capability_ref="engineering-v0.36.2")
        manifest = project / "apm.yml"
        pack = "    - git: kzarzycki/agent-skills/engineering\n      ref: engineering-v0.36.2\n"
        self.assertIn(pack, manifest.read_text())
        manifest.write_text(manifest.read_text().replace(pack, pack + "    - git: example/tools/linting\n      ref: linting-v1.2.0-next\n"))
        subprocess.run(["bash", str(ROOT / "_pack_pin.sh"), "preset", "kzarzycki/agent-skills/engineering"], cwd=project,
                       capture_output=True, text=True, check=True)
        extends = json.loads((project / "renovate.json").read_text())["extends"]
        self.assertIn("github>kzarzycki/agent-skills//renovate/stable", extends)
        self.assertNotIn("github>kzarzycki/agent-skills//renovate/next", extends)

    def test_an_update_moves_a_next_pinned_projects_preset_after_the_merge(self) -> None:
        # Copier runs its tasks on the fresh render, before the project's own apm.yml is back, so the step is a migration.
        scratch = self.scratch()
        template = template_repo(scratch, "template", "v0.6.0")
        project = scratch / "project"
        generate_project(template, project)
        pin_pack(project, "engineering-v0.38.6-next")  # above the floor, which an update would raise it to
        commit_project(project, "pin the next line")
        retag_template(template, "v0.7.0", {"templates/_base/_renovate.json.jinja": ('"timezone": "UTC"', '"timezone": "Europe/Warsaw"')})
        update_project(project)

        config = json.loads((project / "renovate.json").read_text())
        self.assertIn("github>kzarzycki/agent-skills//renovate/next", config["extends"])
        self.assertNotIn("github>kzarzycki/agent-skills//renovate/stable", config["extends"])
        self.assertEqual("Europe/Warsaw", config["timezone"])  # the template's change arrived too
        self.assertIn("ref: engineering-v0.38.6-next", (project / "apm.yml").read_text())

    def test_post_gen_follows_the_pins_preset_on_copy(self) -> None:
        lines = (ROOT / "_post_gen.sh").read_text().splitlines()
        self.assertIn('[ "$operation" = update ] || bash "$(dirname "$0")/_pack_pin.sh" preset kzarzycki/agent-skills/engineering || true', lines)

    def test_post_gen_runs_the_first_pin(self) -> None:
        post_gen = (ROOT / "_post_gen.sh").read_text()
        self.assertIn('_pack_pin.sh" first', post_gen)
        self.assertIn('[ "$operation" = update ] ||', post_gen)  # a ref-less pack on update stays the project's choice
        self.assertIn("{{ _copier_operation }}", (ROOT / "copier.yml").read_text())



class LoopDocsMigrationTest(unittest.TestCase):
    """_loop_docs.py, the update's migration that brings the seed README.md to the loop (#227, #252)."""

    SECTION = (ROOT / "templates/_loop/_readme_section.md.jinja").read_text().removeprefix("{% if loop %}").removesuffix("{% endif %}")

    def run_it(self, project: Path, loop: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(ROOT / "_loop_docs.py"), str(ROOT), loop], cwd=project, capture_output=True, text=True, check=False)

    LINE = (ROOT / "templates/_loop/_agents_md_line.md.jinja").read_text().removeprefix("{% if loop %}").split("\n")[0]

    def project(self, readme: str | None = None, loop_md: str | None = None, agents: str | None = "# own\n",
                merged: str | None = "line") -> Path:
        """A project repo whose committed AGENTS.md is `agents` (None: no repository at all), then the update's merged
        AGENTS.md (`merged`: "line" for one holding the loop line, None for none on disk) and its other files."""
        project = Path(tempfile.mkdtemp(prefix="loop-docs-"))
        atexit.register(shutil.rmtree, project, True)
        if agents is not None:
            (project / "AGENTS.md").write_text(agents)
            subprocess.run(["git", "init", "-q"], cwd=project, check=True)
            commit_project(project, "own")
        if merged is None:
            (project / "AGENTS.md").unlink(missing_ok=True)
        else:
            (project / "AGENTS.md").write_text(f"# own\n\n{self.LINE}\n" if merged == "line" else merged)
        if readme is not None:
            (project / "README.md").write_text(readme)
        if loop_md is not None:
            (project / "docs/agents").mkdir(parents=True)
            (project / "docs/agents/loop.md").write_text(loop_md)
        return project

    def test_the_section_is_the_partials_text(self) -> None:
        self.assertTrue(self.SECTION.startswith("## Engineering loop\n\n") and self.SECTION.endswith("merge.\n\n"), self.SECTION)
        self.assertIn("`.gatekeeper.yml`", self.SECTION)

    def test_a_released_section_gives_way_to_the_current_one_and_a_reworded_one_stays(self) -> None:
        released = self.before_4595().replace("`land.require_trail` on (the default)", "`loop.required` on")  # before Part D (#4755)
        self.assertNotEqual(released, self.before_4595())
        for old in (released, released.replace("`.gatekeeper.yml`", "`docs/agents/gatekeeper.md`"), self.before_4595()):
            self.check_released_section(old)

    def before_4595(self) -> str:
        """The section as the release before kzarzycki/agent-skills#4595 wrote it: the prose line in the personal files."""
        old = self.SECTION.replace("set `workflow.enabled: false` in your `.agents/loop.local.yml` (gitignored)",
                                   "put `Engineering loop: off` in your `CLAUDE.local.md` or `AGENTS.local.md` (both gitignored)")
        self.assertNotEqual(old, self.SECTION)
        return old

    def check_released_section(self, old: str) -> None:
        for readme, expected in (
            (f"# own\n\n{old}## License\n\nMIT\n", f"# own\n\n{self.SECTION}## License\n\nMIT\n"),
            (f"# own\n\n{old[:-1]}", f"# own\n\n{self.SECTION[:-1]}"),  # the section ends the file
            (f"# own\n\n{old}".replace("\n", "\r\n"), f"# own\n\n{self.SECTION}".replace("\n", "\r\n")),
        ):
            with self.subTest(readme=readme):
                project = self.project(readme=readme, agents=f"# own\n\n{self.LINE}\n")
                (project / "README.md").write_bytes(readme.encode())
                for _ in range(2):  # idempotent
                    result = self.run_it(project, "true")
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertEqual(expected.encode(), (project / "README.md").read_bytes())
        reworded = f"# own\n\n{old.replace('your PR still needs', 'our PRs need')}"
        project = self.project(readme=reworded, agents=f"# own\n\n{self.LINE}\n")
        self.assertEqual(0, self.run_it(project, "true").returncode)
        self.assertEqual(reworded, (project / "README.md").read_text())

    def test_loop_on_adds_the_section_before_license_once(self) -> None:
        readme = "# own\n\nIntro.\n\n## Setup\n\nRun it.\n\n## License\n\nMIT\n"
        project = self.project(readme=readme)
        for _ in range(2):
            self.assertEqual(0, self.run_it(project, "True").returncode)  # copier renders the answer as True
            self.assertEqual(readme.replace("## License\n", self.SECTION + "## License\n"), (project / "README.md").read_text())

    def test_loop_on_appends_the_section_to_a_readme_without_a_license_heading(self) -> None:
        project = self.project(readme="# own\n\nIntro.\n")
        self.assertEqual(0, self.run_it(project, "true").returncode)
        self.assertEqual("# own\n\nIntro.\n\n" + self.SECTION.rstrip("\n") + "\n", (project / "README.md").read_text())

    def test_loop_on_adds_no_section_once_the_project_has_the_line(self) -> None:
        # The committed AGENTS.md already holds the line: a project that deleted the section, or an adopted repo whose
        # README is its own, keeps its README. With no repository the script can't tell, and adds nothing.
        line = self.LINE
        readme = "# own\n\n## License\n\nMIT\n"
        for agents in (f"# own\n\n{line}\n", None):
            with self.subTest(repository=agents is not None):
                project = self.project(readme=readme, agents=agents)
                self.assertEqual(0, self.run_it(project, "true").returncode)
                self.assertEqual(readme, (project / "README.md").read_text())
        # a project that committed no AGENTS.md at all gets the section: the line arrives with this update
        bare = self.project(agents="x\n", merged=None)
        subprocess.run(["git", "rm", "-q", "--cached", "AGENTS.md"], cwd=bare, check=True, capture_output=True)
        commit_project(bare, "no AGENTS.md")
        (bare / "AGENTS.md").write_text(f"# own\n\n{line}\n")  # the update renders it with the line
        (bare / "README.md").write_text(readme)
        self.assertEqual(0, self.run_it(bare, "true").returncode)
        self.assertIn("## Engineering loop\n", (bare / "README.md").read_text())

    def test_loop_on_leaves_a_readme_whose_section_the_project_reworded(self) -> None:
        readme = "# own\n\n## Engineering loop\n\nOur words.\n\n## License\n\nMIT\n"
        project = self.project(readme=readme)
        self.assertEqual(0, self.run_it(project, "true").returncode)
        self.assertEqual(readme, (project / "README.md").read_text())

    def test_loop_off_removes_the_rendered_section_and_leaves_a_reworded_one(self) -> None:
        readme = "# own\n\n" + self.SECTION + "## License\n\nMIT\n"
        project = self.project(readme=readme)
        self.assertEqual(0, self.run_it(project, "false").returncode)
        self.assertEqual("# own\n\n## License\n\nMIT\n", (project / "README.md").read_text())
        reworded = self.project(readme="# own\n\n## Engineering loop\n\nOur words.\n")
        result = self.run_it(reworded, "False")
        self.assertEqual("# own\n\n## Engineering loop\n\nOur words.\n", (reworded / "README.md").read_text())
        self.assertIn("remove it by hand", result.stdout)

    def test_on_then_off_round_trips_a_readme_without_a_license_heading(self) -> None:
        # F2: the appended section is removable exactly, and removal takes back only the blank line the append added
        for readme in ("# own\n\nIntro.\n", "# own\n\nIntro.\n\n\n"):
            with self.subTest(readme=readme):
                project = self.project(readme=readme)
                self.assertEqual(0, self.run_it(project, "true").returncode)
                self.assertIn("## Engineering loop\n", (project / "README.md").read_text())
                commit_project(project, "loop on")
                off = self.run_it(project, "false")
                self.assertEqual(readme, (project / "README.md").read_text())
                self.assertIn("drops the Engineering loop section", off.stdout)

    def test_loop_off_keeps_a_section_the_project_extended_byte_for_byte(self) -> None:
        # F3: the whole section, heading to next heading, must be the template's; an added paragraph makes it the project's
        for tail in ("## License\n\nMIT\n", ""):
            with self.subTest(at_end=not tail):
                readme = "# own\n\n" + self.SECTION + "Our own loop-specific instruction.\n\n" + tail
                project = self.project(readme=readme)
                result = self.run_it(project, "false")
                self.assertEqual(readme.encode(), (project / "README.md").read_bytes())
                self.assertIn("project's own wording: left as it is", result.stdout)

    def test_loop_on_adds_no_section_when_the_project_deleted_agents_md(self) -> None:
        # F4: AGENTS.md stays deleted on update, so there is no line for the section to point to
        project = self.project(readme="# own\n\n## License\n\nMIT\n", merged=None)
        self.assertEqual(0, self.run_it(project, "true").returncode)
        self.assertEqual("# own\n\n## License\n\nMIT\n", (project / "README.md").read_text())

    def test_crlf_files_keep_their_line_endings(self) -> None:
        # F5: the inserted text follows the file's convention and nothing else changes
        for readme in ("# own\r\n\r\n## License\r\n\r\nMIT\r\n", "# own\r\n\r\nIntro.\r\n"):
            with self.subTest(readme=readme):
                project = self.project()
                (project / "README.md").write_bytes(readme.encode())
                self.assertEqual(0, self.run_it(project, "true").returncode)
                data = (project / "README.md").read_bytes()
                self.assertIn(self.SECTION.replace("\n", "\r\n").rstrip("\r\n").encode(), data)
                self.assertNotIn(b"\n", data.replace(b"\r\n", b""), "every line ends in CRLF")
                commit_project(project, "loop on")
                self.assertEqual(0, self.run_it(project, "false").returncode)
                self.assertEqual(readme.encode(), (project / "README.md").read_bytes())

    def readme_after(self, readme: str, loop: str) -> tuple[str, str]:
        project = self.project()
        (project / "README.md").write_bytes(readme.encode())
        result = self.run_it(project, loop)
        self.assertEqual(0, result.returncode, result.stderr)
        return (project / "README.md").read_bytes().decode(), result.stdout

    def test_headings_inside_fenced_code_are_not_headings(self) -> None:
        # F6: a License line or a whole section quoted in fenced code is example text, never a place to insert or delete
        # the inner line comes first: a fence closes only on the same character, at least as long as it opened
        example = "\n## Example\n\n{open}markdown\n{inner}## License\n\nExample license declaration\n{close}\n"
        for open_, inner, close in (("```", "", "```"), ("~~~", "```\n", "~~~"), ("````", "```\n", "````"),
                                    ("```", "~~~~\n", "```")):
            with self.subTest(fence=open_):
                readme = "# Project\n\n## License\n\nMIT\n" + example.format(open=open_, inner=inner, close=close)
                after, _ = self.readme_after(readme, "true")
                self.assertEqual(readme.replace("## License\n", self.SECTION + "## License\n", 1), after)
            with self.subTest(fence=open_, example="before the License heading"):
                readme = "# Project\n" + example.format(open=open_, inner=inner, close=close) + "\n## License\n\nMIT\n"
                after, _ = self.readme_after(readme, "true")
                at = readme.rindex("## License\n")
                self.assertEqual(readme[:at] + self.SECTION + readme[at:], after)
        two = "# Project\n\n## License\n\nMIT\n\n## Vendored code\n\n## License\n\nBSD\n"  # the first real one
        self.assertEqual(two.replace("## License\n", self.SECTION + "## License\n", 1), self.readme_after(two, "true")[0])
        unclosed = "# Project\n\n```markdown\n## License\n"  # an unclosed fence runs to the end: no License heading
        after, _ = self.readme_after(unclosed, "true")
        self.assertEqual(unclosed + "\n" + self.SECTION[:-1], after)
        quoted = "# Project\n\n## Example\n\n```markdown\n" + self.SECTION + "## License\n\nMIT\n```\n"
        self.assertEqual(quoted, self.readme_after(quoted, "false")[0])

    def test_setext_headings_count(self) -> None:
        # F7: an underlined Engineering loop heading is the project's section; an underlined License heading bounds it
        own = "# Project\n\nEngineering loop\n----------------\n\nOur own words.\n\n## License\n\nMIT\n"
        after, out = self.readme_after(own, "true")
        self.assertEqual(own, after)
        self.assertIn("its own (underlined) Engineering loop heading", out)
        self.assertEqual(own, self.readme_after(own, "false")[0])
        bounded = "# Project\n\n" + self.SECTION + "License\n=======\n\nMIT\n"
        self.assertEqual("# Project\n\nLicense\n=======\n\nMIT\n", self.readme_after(bounded, "false")[0])
        licence = "# Project\n\nLicense\n-------\n\nMIT\n"
        self.assertEqual(licence.replace("License\n", self.SECTION + "License\n", 1), self.readme_after(licence, "true")[0])
        # a two-line setext heading is one heading named by both lines: "Our License" is not a License heading
        two = "# Project\n\nOur\nLicense\n-------\n\nMIT\n"
        self.assertEqual(two + "\n" + self.SECTION[:-1], self.readme_after(two, "true")[0])

    def test_on_then_off_round_trips_empty_unterminated_and_mixed_endings(self) -> None:
        # F8: what the append adds is what removal takes back, the original's last line ending included
        self.assertEqual(self.SECTION[:-1], self.readme_after("", "true")[0], "an empty README becomes the section alone")
        for readme in ("", "# Project", "# Project\n", "# Project\r\n\nMixed\n", "# Project\r\nNo end"):
            with self.subTest(readme=readme):
                project = self.project()
                (project / "README.md").write_bytes(readme.encode())
                self.assertEqual(0, self.run_it(project, "true").returncode)
                self.assertIn("## Engineering loop", (project / "README.md").read_text())
                self.assertEqual(0, self.run_it(project, "false").returncode)
                self.assertEqual(readme.encode(), (project / "README.md").read_bytes())
        mixed = "# Project\r\n\r\n" + self.SECTION + "## License\n\nMIT\n"  # LF section in a file with CRLF lines
        self.assertEqual("# Project\r\n\r\n## License\n\nMIT\n", self.readme_after(mixed, "false")[0])

    def test_no_files_is_nothing_to_do_and_a_bad_answer_is_refused(self) -> None:
        project = self.project(agents=None, merged=None)
        self.assertEqual(0, self.run_it(project, "true").returncode)
        self.assertEqual([], list(project.iterdir()))
        refused = self.run_it(project, "yes")
        self.assertNotEqual(0, refused.returncode)
        self.assertIn("true or false", refused.stderr)


if __name__ == "__main__":
    unittest.main()
