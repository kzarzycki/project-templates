"""#174: the README's adoption command leaves a repo's own files alone, and so does its update command."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.test_agent_layer_generation import ROOT, TEMPLATE_IGNORE, retag_template, template_repo
from tests.test_loop_switch import GIT, files, scratch

OWN = {
    "CLAUDE.md": b"# own claude\n",
    "README.md": b"# own readme\n",
    "pyproject.toml": b'[project]\nname = "own"\nversion = "1"\n',
    "uv.lock": b"# own lock\n",
    "mise.toml": b'[tools]\nuv = "latest"\n',
    ".gitignore": b"own\n",
    ".github/workflows/ci.yml": b"name: own-ci\n",
    ".github/PULL_REQUEST_TEMPLATE.md": b"own pr template\n",
}
SOURCE = "gh:your-org/project-templates"


def readme_arguments(subcommand: str) -> list[str]:
    """The `copier <subcommand>` command of the README's adoption section, as an argument list."""
    section = (ROOT / "README.md").read_text().split("## Adopt an existing (pre-template) repo")[1].split("\n## ")[0]
    block = next(b for b in re.findall(r"```bash\n(.*?)```", section, re.S) if f"copier {subcommand}" in b)
    return shlex.split(block.replace("\\\n", " ").split(f"copier {subcommand}", 1)[1])


def seed(project: Path) -> None:
    for name, content in OWN.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_bytes(content)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "--no-verify", "-qm", "seed"], cwd=project, check=True)


def copier(*arguments: str, project: Path) -> subprocess.CompletedProcess[str]:
    # stdin is closed: a command that needs an answer fails here instead of waiting for one
    return subprocess.run(["copier", *arguments], cwd=project, stdin=subprocess.DEVNULL, capture_output=True, text=True)


class AdoptExistingTest(unittest.TestCase):
    def test_the_readme_copy_command_leaves_the_repos_own_files_byte_identical_and_adds_the_loop(self) -> None:
        project = scratch() / "project"
        project.mkdir()
        seed(project)
        template = scratch() / "template"
        shutil.copytree(ROOT, template, ignore=TEMPLATE_IGNORE)  # untagged: copier reads this tree, not the newest tag
        arguments = [str(template) if a == SOURCE else a for a in readme_arguments("copy")]
        self.assertIn(str(template), arguments, "the README names the template source")
        result = copier("copy", "--defaults", "--skip-tasks", *arguments, project=project)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        after = files(project)
        for name, content in OWN.items():
            self.assertEqual(content, after[name], name)
        for name in (".mise/conf.d/loop.toml", ".github/workflows/loop-ci.yml", ".github/rulesets/loop-merge-queue.json", "docs/agents/loop.md", ".copier-answers.yml"):
            self.assertIn(name, after)
        # mise reads the loop's file next to the repo's own mise.toml
        listed = subprocess.run(["mise", "tasks", "ls"], cwd=project, capture_output=True, text=True, stdin=subprocess.DEVNULL, env={**os.environ, "MISE_TRUSTED_CONFIG_PATHS": str(project)})
        self.assertEqual(0, listed.returncode, listed.stderr)
        for task in ("loop:approvals", "loop:land", "setup:github", "test:affected"):
            self.assertIn(task, listed.stdout)
        # the loop's tasks call tasks that only the template's mise.toml defines: the README tells the repo to copy them
        loop = after[".mise/conf.d/loop.toml"].decode()
        for task in ("agent:sync", "check:lint"):
            self.assertIn(task, loop)
            self.assertNotIn(f'[tasks."{task}"]', OWN["mise.toml"].decode())

    def test_the_readme_update_command_keeps_the_skipped_files_and_a_bare_update_changes_them(self) -> None:
        template = template_repo(scratch(), "template", "v1.0.0")
        project = scratch() / "project"
        project.mkdir()
        seed(project)
        arguments = [str(template) if a == SOURCE else a for a in readme_arguments("copy")]
        copy = copier("copy", "--defaults", "--skip-tasks", *arguments, project=project)
        self.assertEqual(0, copy.returncode, copy.stdout + copy.stderr)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "adopt"], cwd=project, check=True)
        retag_template(template, "v1.0.1", {
            "templates/software/python/mise.toml.jinja": ("[tools]\n", "# template change\n[tools]\n"),
            "templates/software/python/CLAUDE.md.jinja": ("# {{ project_name }}\n", "# {{ project_name }}\n\nTemplate change.\n"),
        })
        bare = copier("update", "--defaults", "--skip-tasks", "--trust", project=project)
        self.assertEqual(0, bare.returncode, bare.stdout + bare.stderr)
        self.assertNotEqual(OWN["mise.toml"], (project / "mise.toml").read_bytes(), "a bare update rewrites a skipped file (merged or in conflict)")
        subprocess.run(["git", "reset", "-q", "--hard"], cwd=project, check=True)
        subprocess.run(["git", "clean", "-qfd"], cwd=project, check=True)
        result = copier("update", "--defaults", "--skip-tasks", *readme_arguments("update"), project=project)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        after = files(project)
        for name, content in OWN.items():
            self.assertEqual(content, after[name], name)
        self.assertIn("_commit: v1.0.1", (project / ".copier-answers.yml").read_text())


if __name__ == "__main__":
    unittest.main()
