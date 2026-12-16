"""#174: the README's adopt flow, run as written: render on an orphan branch, merge, resolve, update."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import unittest
from collections.abc import Callable
from pathlib import Path

from tests.test_agent_layer_generation import ROOT, retag_template, template_repo
from tests.test_loop_switch import scratch

SECTION = "## Adopt an existing (pre-template) repo"
SOURCE = "gh:your-org/project-templates"
TAG, NEXT, LATER = "v1.1.0-dev.1", "v1.1.0-dev.2", "v1.1.0-dev.3"
# The repo's own files before it adopts the template. The PR template sits at a lowercase path, which step 0 moves.
OWN = {
    "CLAUDE.md": "# own\n\nOwn rule.\n",
    "README.md": "# own readme\n",
    "pyproject.toml": '[project]\nname = "own"\nversion = "1"\n',
    "mise.toml": '[tools]\nuv = "latest"\n',
    ".gitignore": "secrets.json\n",
    ".github/workflows/ci.yml": "name: own-ci\n",
    ".github/pull_request_template.md": "own pr template\n",
    "own.py": "print('own')\n",
}
PR_TEMPLATE = ".github/PULL_REQUEST_TEMPLATE.md"
# Template changes for the later tags, as {path: (old, new)}: a line in AGENTS.md's conventions, then one at its end.
CONVENTIONS = "templates/_base/_claude_conventions.md.jinja"
AGENTS_SOURCE = "templates/software/python/AGENTS.md.jinja"
BRANCHES = "- **Branches:**"
# Each command gets a fixed identity and no git hooks: the machine's own hooks are not part of the flow under test.
ENV = {
    **os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": os.devnull,
}
# The exit code the README gives for a command that does not exit 0.
EXITS = {"git merge": 1, "git grep": 1}


def tasks_env() -> dict[str, str]:
    """ENV where post-gen runs and installs nothing: a mise and a pre-commit that fail, so each step takes its
    fallback, and an offline uv."""
    fake = scratch() / "bin"
    fake.mkdir()
    for tool in ("mise", "pre-commit"):
        (fake / tool).write_text("#!/bin/sh\nexit 1\n")
        (fake / tool).chmod(0o755)
    # No other mise either: a mise shim or binary further down PATH would load the project's own mise.toml and, where a
    # test breaks it on purpose, print its own parse error ahead of the one the update's scripts name.
    path = os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if "mise" not in Path(p).parts)
    return {**ENV, "PATH": f"{fake}:{path}", "UV_OFFLINE": "1", "MISE_NO_CONFIG": "1"}


TASKS_ENV = tasks_env()


def readme_steps(heading: str = SECTION) -> list[list[str]]:
    """The commands of each ```bash block in the README section under `heading` (the adopt section by default), up to
    the next heading of its level or higher, continuation lines joined."""
    level = heading.index(" ")
    section = re.split(rf"\n#{{2,{level}}} ", (ROOT / "README.md").read_text().split(heading, 1)[1], maxsplit=1)[0]
    blocks = re.findall(r"```bash\n(.*?)```", section, re.S)
    return [[line for line in block.replace("\\\n", " ").splitlines() if line.strip() and not line.startswith("#")] for block in blocks]


def sh(command: str, project: Path, env: dict[str, str] = ENV) -> subprocess.CompletedProcess[str]:
    # stdin is closed: a command that needs an answer fails here instead of waiting for one
    return subprocess.run(["bash", "-c", command], cwd=project, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)


def git(project: Path, *arguments: str) -> str:
    result = subprocess.run(["git", *arguments], cwd=project, env=ENV, check=True, capture_output=True, text=True)
    return result.stdout


class Flow:
    """The README's five blocks (0 move the PR template, 1 render, 2 merge, 3 commit and set up, 4 update), filled in."""

    def __init__(self, template: Path) -> None:
        self.steps = readme_steps()
        assert len(self.steps) == 5, self.steps
        self.values = {"<tag>": TAG, "<name>": "own", "<default branch>": "main", SOURCE: str(template)}

    def run(self, test: unittest.TestCase, step: int, project: Path, conflicts: bool = False, clean_merge: bool = False,
            tasks: bool = False, **values: str) -> list[subprocess.CompletedProcess[str]]:
        """Run one block; `conflicts` says the update leaves markers, so its `git grep` finds them (exit 0);
        `clean_merge` says no file conflicts, so the merge exits 0; `tasks` runs the update's post-gen step."""
        exits = {**EXITS, **({"git grep": 0} if conflicts else {}), **({"git merge": 0} if clean_merge else {})}
        results = []
        for line in self.steps[step]:
            if line.startswith("mise run"):
                # ponytail: setup:dev and check:all fetch dependencies and run every check; run by hand, not here. A
                # stand-in for the lock file setup:dev writes keeps the tree as dirty as the real run leaves it.
                if line == "mise run setup:dev":
                    (project / "uv.lock").write_text("# stand-in for the lock file setup:dev writes\n")
                continue
            command = line
            for placeholder, value in {**self.values, **values}.items():
                command = command.replace(placeholder, value)
            if command.startswith("copier update") and not tasks:
                command += " --skip-tasks"  # the post-generation script installs tools; it is not what this test checks
            result = sh(command, project, TASKS_ENV if tasks else ENV)
            test.assertEqual(exits.get(" ".join(command.split()[:2]), 0), result.returncode, f"{command}\n{result.stdout}{result.stderr}")
            results.append(result)
        return results


def seed_repo(project: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(content)
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "seed")
    (project / "secrets.json").write_text('{"token": "ignored by the repo"}\n')  # ignored, so never committed


def section_after_intro(template_text: str) -> str:
    """The template's AGENTS.md with the repo's lines as their own section after the intro: the guide's resolution."""
    return template_text.replace("## Conventions", "## This repo\n\nOwn rule.\n\n## Conventions", 1)


def adopt(test: unittest.TestCase, flow: Flow, project: Path, files: dict[str, str], resolve: Callable[[Path, str], None]) -> None:
    """Steps 0 to 3 on a repo seeded with `files`, each conflict resolved by `resolve(project, path)`."""
    seed_repo(project, files)
    flow.run(test, 0, project)
    flow.run(test, 1, project)
    flow.run(test, 2, project)
    for path in git(project, "diff", "--name-only", "--diff-filter=U").split():
        resolve(project, path)
    flow.run(test, 3, project)


def resolve_toward_the_repo(project: Path, path: str) -> None:
    """The repo's CLAUDE.md lines as a section of the template's AGENTS.md, and the template's CLAUDE.md (the guide's
    resolution); every other file the repo's whole."""
    if path == "CLAUDE.md":
        (project / "AGENTS.md").write_text(section_after_intro(git(project, "show", "template-render:AGENTS.md")))
        git(project, "checkout", "--theirs", "--", "CLAUDE.md")
    else:
        git(project, "checkout", "--ours", "--", path)


def commit(project: Path, message: str) -> None:
    git(project, "add", "-A")
    git(project, "commit", "-q", "--allow-empty", "-m", message)


def keep_before_updating(text: str) -> str:
    """Resolve every `--conflict inline` block toward the repo: keep the `before updating` side."""
    return re.sub(r"<<<<<<< before updating\n(.*?)=======\n.*?>>>>>>> after updating\n", r"\1", text, flags=re.S)


class AdoptMergeTest(unittest.TestCase):
    def test_the_readme_flow_merges_the_render_and_the_next_update_arrives_clean(self) -> None:
        template = template_repo(scratch(), "template", TAG)
        project = scratch() / "project"
        project.mkdir()
        flow = Flow(template)
        seed_repo(project, OWN)
        flow.run(self, 0, project)
        flow.run(self, 1, project)
        rendered = set(git(project, "ls-tree", "-r", "--name-only", "template-render").split())
        self.assertNotIn("secrets.json", rendered, "the render never sees the repo's ignored files")
        merge, unresolved = flow.run(self, 2, project)
        # the files both sides have stop as conflicts, with markers; every other rendered file arrives as a staged add
        own = {PR_TEMPLATE if name == ".github/pull_request_template.md" else name for name in OWN}
        both = own & rendered
        self.assertEqual(both, set(unresolved.stdout.split()), merge.stdout)
        self.assertGreater(len(rendered - both), 20, "the template brings its own files")
        status = git(project, "status", "--porcelain")
        for name in both:
            self.assertIn(f"AA {name}\n", status)
            self.assertIn("<<<<<<< HEAD", (project / name).read_text(), name)
        for name in rendered - both:
            self.assertIn(f"A  {name}\n", status)
        for name in both:
            resolve_toward_the_repo(project, name)
        flow.run(self, 3, project)
        self.assertEqual("", git(project, "status", "--porcelain"), "the adopt commit takes every resolved file")
        self.assertEqual(OWN[".github/pull_request_template.md"], (project / PR_TEMPLATE).read_text())
        self.assertEqual(OWN["own.py"], (project / "own.py").read_text())
        self.assertNotIn("secrets.json", git(project, "ls-files"))
        self.assertNotIn("template-render", git(project, "branch"))
        # a repo that answered agent_layer_mode=compiled updates without error, whether or not the template still asks it
        answers = (project / ".copier-answers.yml").read_text()
        if "agent_layer_mode:" not in answers:
            (project / ".copier-answers.yml").write_text(answers + "agent_layer_mode: compiled\n")
            commit(project, "chore: an answer from before")
        self.assertIn("agent_layer_mode: compiled", (project / ".copier-answers.yml").read_text())
        retag_template(template, NEXT, {CONVENTIONS: (BRANCHES, f"- **Template change.**\n{BRANCHES}")})
        flow.run(self, 4, project, **{"<next tag>": NEXT})
        self.assertEqual("@AGENTS.md\n", (project / "CLAUDE.md").read_text())
        agents = (project / "AGENTS.md").read_text()
        self.assertIn("## This repo\n\nOwn rule.\n", agents)
        self.assertIn("- **Template change.**\n", agents)
        self.assertIn(f"_commit: {NEXT}", (project / ".copier-answers.yml").read_text())

    def test_a_file_the_repo_deleted_stays_deleted_across_an_update_that_changes_it(self) -> None:
        template = template_repo(scratch(), "template", TAG)
        project = scratch() / "project"
        project.mkdir()
        flow = Flow(template)
        adopt(self, flow, project, OWN, resolve_toward_the_repo)
        git(project, "rm", "-q", "AGENTS.md")
        commit(project, "chore: the repo keeps no AGENTS.md")
        retag_template(template, NEXT, {CONVENTIONS: (BRANCHES, f"- **Template change.**\n{BRANCHES}")})
        flow.run(self, 4, project, **{"<next tag>": NEXT})
        self.assertFalse((project / "AGENTS.md").exists())

    def test_a_resolved_agents_md_conflicts_again_only_where_the_repo_and_the_template_change_the_same_lines(self) -> None:
        """Rule 3 of #186: the four ways to resolve AGENTS.md, which holds the template's instructions, each updated across two later tags."""
        template = template_repo(scratch(), "template", TAG)
        base = scratch() / "base"
        base.mkdir()
        flow = Flow(template)
        adopt(self, flow, base, OWN, resolve_toward_the_repo)
        # the template-render branch is gone after step 3; the template's text is the adopted file minus the repo's section
        template_text = (base / "AGENTS.md").read_text().replace("## This repo\n\nOwn rule.\n\n", "", 1)
        self.assertNotIn("Own rule.", template_text)
        # NEXT adds a line inside the conventions list; LATER appends one at the end of the file
        retag_template(template, NEXT, {CONVENTIONS: (BRANCHES, f"- **Template change.**\n{BRANCHES}")})
        retag_template(template, LATER, {AGENTS_SOURCE: ("_claude_tooling.md.jinja\" %}", "_claude_tooling.md.jinja\" %}\n\nTemplate tail.")})
        rows = {
            # resolution: (AGENTS.md after adopting, conflicts at NEXT, conflicts at LATER)
            "whole file the repo's": (OWN["CLAUDE.md"], True, True),
            "repo section after the intro": (section_after_intro(template_text), False, False),
            "repo lines at the end": (template_text + "\nOwn rule.\n", False, True),
        }
        for name, (adopted, *conflicts) in rows.items():
            with self.subTest(name):
                project = scratch() / "project"
                shutil.copytree(base, project)
                (project / "AGENTS.md").write_text(adopted)
                commit(project, "chore: resolve AGENTS.md")
                for tag, conflicted in zip((NEXT, LATER), conflicts, strict=True):
                    flow.run(self, 4, project, conflicted, **{"<next tag>": tag})
                    claude = (project / "AGENTS.md").read_text()
                    self.assertEqual(conflicted, "<<<<<<< before updating" in claude, f"{tag}:\n{claude}")
                    self.assertIn("Own rule.", claude)
                    (project / "AGENTS.md").write_text(keep_before_updating(claude))
                    commit(project, f"chore: update to {tag}")

    def test_a_reworded_line_conflicts_only_when_the_template_changes_that_line(self) -> None:
        template = template_repo(scratch(), "template", TAG)
        project = scratch() / "project"
        project.mkdir()
        flow = Flow(template)
        adopt(self, flow, project, OWN, resolve_toward_the_repo)
        claude = (project / "AGENTS.md").read_text()
        secrets = next(line for line in claude.splitlines() if line.startswith("- **Secrets:**"))
        (project / "AGENTS.md").write_text(claude.replace(secrets, "- **Secrets:** the repo's own wording."))
        commit(project, "chore: reword the secrets line")
        tooling = "templates/_lang/python/_claude_tooling.md.jinja"
        changes = [
            (NEXT, {CONVENTIONS: ("never commit `.env`.", "never commit `.env` (template change one).")}, True),
            (LATER, {tooling: ("— install deps", "— install deps (template change)")}, False),
            ("v1.1.0-dev.4", {CONVENTIONS: ("(template change one).", "(template change two).")}, True),
        ]
        for tag, patch, conflicted in changes:
            with self.subTest(tag):
                retag_template(template, tag, patch)
                flow.run(self, 4, project, conflicted, **{"<next tag>": tag})
                claude = (project / "AGENTS.md").read_text()
                self.assertEqual(conflicted, "<<<<<<< before updating" in claude, claude)
                if conflicted:
                    block = re.search(r"<<<<<<< before updating\n(.*?)=======\n", claude, re.S)[1]
                    self.assertEqual("- **Secrets:** the repo's own wording.\n", block, "the conflict is that line only")
                resolved = keep_before_updating(claude)
                self.assertIn("- **Secrets:** the repo's own wording.\n", resolved)
                (project / "AGENTS.md").write_text(resolved)
                commit(project, f"chore: update to {tag}")
        self.assertIn("— install deps (template change)", (project / "AGENTS.md").read_text())


    def test_a_repo_with_its_own_adrs_ends_the_flow_with_one_0001(self) -> None:
        # #210: no file conflicts, so only --no-commit keeps the merge from committing the seed before step 3 drops it.
        # No PR template either, so step 0 has nothing to move.
        template = template_repo(scratch(), "template", TAG)
        project = scratch() / "project"
        project.mkdir()
        flow = Flow(template)
        own = {"own.py": "print('own')\n", "docs/adr/0001-use-postgres.md": "# 1. Use Postgres\n"}
        seed_repo(project, own)
        flow.run(self, 1, project)
        flow.run(self, 2, project, clean_merge=True)
        self.assertEqual("seed\n", git(project, "log", "-1", "--format=%s"), "the merge stops before its commit")
        drop = re.search(r"`(git rm -f docs/adr/[^`]+)`", (ROOT / "README.md").read_text().split(SECTION, 1)[1]).group(1)
        self.assertEqual(0, sh(drop, project).returncode, drop)
        flow.run(self, 3, project)
        self.assertEqual(["docs/adr/0001-use-postgres.md"], git(project, "ls-files", "docs/adr").split())
        retag_template(template, NEXT, {CONVENTIONS: (BRANCHES, f"- **Template change.**\n{BRANCHES}")})
        flow.run(self, 4, project, tasks=True, **{"<next tag>": NEXT})  # copier writes the seed again; post-gen takes it out
        self.assertEqual(["0001-use-postgres.md"], sorted(path.name for path in (project / "docs/adr").iterdir()))
        self.assertIn(f"_commit: {NEXT}", (project / ".copier-answers.yml").read_text())


if __name__ == "__main__":
    unittest.main()
