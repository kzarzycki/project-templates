"""#211: the README's steps for a project made in compiled mode, run on one rendered at the last compiled tag and
updated to this tree."""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tarfile
import unittest
from pathlib import Path

from tests.test_adopt_merge import BRANCHES, CONVENTIONS, ENV, git, sh
from tests.test_agent_layer_generation import GIT, ROOT, TEMPLATE_IGNORE, fixture_pack_env, pin_pack, retag_template
from tests.test_loop_switch import scratch

SECTION = "### Updating a project that was compiled"
OLD = "v0.16.0-dev.2"  # the last tag before #182 removed agent_layer_mode=compiled, the default until then
NEW, LATER = "v0.17.0-dev.1", "v0.17.0-dev.2"
SOURCE = "https://fixture.invalid/test/engineering.git"  # the offline fixture pack, which fixture_pack_env resolves
OWN_RULE = "Own rule: every migration gets a rollback."
HAND_RULE = "Hand rule: kept only in the compiled AGENTS.md."
MARKER = re.compile(r"^(<{7}|>{7}) ", re.M)


def readme_steps() -> list[list[str]]:
    section = (ROOT / "README.md").read_text().split(SECTION, 1)[1].split("\n### ", 1)[0]
    return [[line for line in block.splitlines() if line.strip()] for block in re.findall(r"```bash\n(.*?)```", section, re.S)]


def commit(project: Path, message: str) -> None:
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", message)


def template_at_old_tag() -> Path:
    """A git template whose OLD tag is this repo's tree at OLD and whose NEW tag is the tree under test."""
    template = scratch() / "template"
    template.mkdir()
    archive = subprocess.run(["git", "archive", OLD], cwd=ROOT, capture_output=True, check=True)
    tarfile.open(fileobj=io.BytesIO(archive.stdout)).extractall(template, filter="data")
    subprocess.run(["git", "init", "-q"], cwd=template, check=True)
    for tag in (OLD, NEW):
        if tag == NEW:
            for path in template.iterdir():
                if path.name != ".git":
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
            shutil.copytree(ROOT, template, ignore=TEMPLATE_IGNORE, dirs_exist_ok=True)
        subprocess.run(["git", "add", "-A"], cwd=template, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", tag], cwd=template, check=True)
        subprocess.run(["git", "tag", tag], cwd=template, check=True)
    return template


class CompiledUpdateTest(unittest.TestCase):
    def sync(self, project: Path, env: dict[str, str]) -> None:
        result = subprocess.run(["mise", "run", "--skip-tools", "agent:sync"], cwd=project, env=env, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def compiled_project(self, template: Path) -> tuple[Path, dict[str, str]]:
        """A project rendered at OLD with the defaults (compiled), the fixture pack, its own instruction file and a
        line added by hand to the compiled AGENTS.md, synced and committed."""
        project = scratch() / "project"
        subprocess.run(
            ["copier", "copy", "--trust", "--defaults", "--skip-tasks", "--vcs-ref", OLD, "--data", "project_name=demo",
             "--data", "project_type=software/python", "--data", "include_fnox=false",
             "--data", f"engineering_capability_source={SOURCE}", str(template), str(project)],
            check=True, capture_output=True, text=True,
        )
        self.assertIn("agent_layer_mode: compiled", (project / ".copier-answers.yml").read_text())
        pin_pack(project, "^0.2.0", SOURCE)
        (project / ".apm/instructions/own.instructions.md").write_text(f'---\ndescription: Own\napplyTo: "**"\n---\n\n{OWN_RULE}\n')
        git(project, "init", "-q", "-b", "main")
        _, env = fixture_pack_env(project)
        env.update({key: value for key, value in ENV.items() if key.startswith("GIT_")})  # a fixed identity, no hooks
        self.sync(project, env)
        agents = (project / "AGENTS.md").read_text()
        self.assertIn(OWN_RULE, agents, "the old sync compiles the rule into AGENTS.md")
        self.assertIn("Own rule", (project / ".claude/rules/own.md").read_text(), "and deploys it to .claude/rules")
        self.assertNotIn(OWN_RULE, (project / "CLAUDE.md").read_text())
        (project / "AGENTS.md").write_text(f"{agents}\n{HAND_RULE}\n")
        commit(project, "chore: render at the last compiled tag")
        return project, env

    def run_steps(self, project: Path, env: dict[str, str], lines: list[str], tag: str) -> None:
        for line in lines:
            command = line.replace("<tag>", tag)
            if command.startswith("mise run "):
                self.sync(project, env)  # the sync the README names, offline with the fixture pack
                continue
            if command.startswith("copier update"):
                command += " --skip-tasks"  # the post-generation script installs tools; it is not what this test checks
            result = sh(command, project, env)
            expected = 1 if command.startswith("git grep") else 0  # git grep finds no marker
            self.assertEqual(expected, result.returncode, f"{command}\n{result.stdout}{result.stderr}")

    def test_the_readme_steps_move_the_compiled_rules_into_claude_md_and_leave_no_marker(self) -> None:
        steps = readme_steps()
        self.assertEqual(2, len(steps), steps)
        template = template_at_old_tag()
        project, env = self.compiled_project(template)
        # the situation the section describes: AGENTS.md conflicts over the whole file, CLAUDE.md does not
        self.assertTrue(steps[0][0].startswith("copier update"), steps[0])
        self.run_steps(project, env, steps[0][:1], NEW)
        self.assertEqual("AGENTS.md\n", git(project, "diff", "--name-only", "--diff-filter=U"))
        self.assertIn(OWN_RULE, git(project, "show", ":2:AGENTS.md"))
        self.assertTrue((project / ".apm/instructions/own.instructions.md").is_file(), "the update keeps the folder")
        self.assertNotIn("<<<<<<<", (project / "CLAUDE.md").read_text())
        self.run_steps(project, env, steps[0][1:] + steps[1], NEW)
        self.assertEqual("", git(project, "status", "--porcelain"), "the commit takes every change")
        for path in git(project, "ls-files").split():
            if (project / path).is_file():
                self.assertIsNone(MARKER.search((project / path).read_text(errors="replace")), path)
        claude = (project / "CLAUDE.md").read_text()
        for rule in (OWN_RULE, HAND_RULE, "`loop:approvals` rejects a PR"):  # the project's, the hand line, the loop seed
            self.assertIn(rule, claude)
        for header in ("# AGENTS.md\n", "<!-- Generated by APM CLI", "<!-- Build ID"):  # the compiled file's own lines
            self.assertNotIn(header, claude)
        agents = (project / "AGENTS.md").read_text()
        self.assertIn("instructions are in `CLAUDE.md`", agents, "Codex reaches the rules through the pointer")
        self.assertNotIn(OWN_RULE, agents)
        self.assertFalse((project / ".apm/instructions").exists())
        self.assertFalse((project / ".claude/rules").exists(), "no rule deployed twice for Claude Code")
        self.assertNotIn(".claude/rules/", (project / "apm.lock.yaml").read_text())
        # and the next update merges both files like any other
        retag_template(template, LATER, {CONVENTIONS: (BRANCHES, f"- **Template change.**\n{BRANCHES}")})
        self.run_steps(project, env, steps[0][:1], LATER)
        self.assertEqual("", git(project, "diff", "--name-only", "--diff-filter=U"))
        claude = (project / "CLAUDE.md").read_text()
        self.assertIn("- **Template change.**\n", claude)
        self.assertIn(OWN_RULE, claude)


if __name__ == "__main__":
    unittest.main()
