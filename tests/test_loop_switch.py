"""The engineering loop is one question: what turning it on or off changes in a project (#164)."""

from __future__ import annotations

import atexit
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import LEAVES, LOOP_LINE_MARK, ROOT, render

GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com"]
SKIP = {".git", "tmp", "apm_modules", "__pycache__", "_out", ".pytest_cache"}
IGNORE = shutil.ignore_patterns(*SKIP)
# main as it was before the loop became one folder: the latest release of the template, for the migration test.
BEFORE = "83ad6114e69b6f353cf8fb670c9e2427779ce2fa"
# `loop:` is the loop's task namespace (loop:approvals); ci.yml's job `loop`, which calls the merge checks in every project, is not.
LOOP_TEXT = re.compile(r"engineering[- ]loop|gatekeeper|approvals|\bloop:(?=\S)|loop\.md|loop\.yml|\bthe loop\b|docs/agents|\bloop-check\b", re.I)
# The files the loop owns: nothing of these paths is in a project made with the loop off.
LOOP_PATHS = (
    ".gatekeeper.yml", ".agents/loop.yml", ".agents/guards.yml", ".agents/loop.md", "docs/coding-standards.md", ".github/rulesets", ".github/workflows/approvals.yml", ".github/workflows/approvals_relay.yml",
    ".github/workflows/loop-ci.yml", ".github/workflows/issue-lint.yml", ".github/ISSUE_TEMPLATE/spec.yml", ".mise",
    ".agents/scripts/gate-check.sh", ".agents/scripts/gate-judge.sh",
)
# Files every project has whose content the loop sets: its issue forms add a kind label and a component dropdown (#237),
# and pre-commit checks .gatekeeper.yml and .agents/loop.yml on commit (lint:loop-config, #252).
LOOP_SHAPED = {"renovate.json", ".github/ISSUE_TEMPLATE/bug.yml", ".github/ISSUE_TEMPLATE/enhancement.yml", ".pre-commit-config.yaml"}
# The shared files the loop edits (#227): its line under AGENTS.md's title, and README.md's Engineering loop section,
# which the update's _loop_docs.py migration adds or removes since README.md is a seed no merge reaches.
LINE_FILE = "AGENTS.md"
README = "README.md"
# A loop file only one toolchain's projects get: the Python selector `test:affected` runs (#189).
TOOLCHAIN_LOOP_FILES = {"scripts/affected_tests.py"}
# scripts/gate-slot is the host gate every project has; it honors the loop's slot variable when the loop sets it.
NOT_SCANNED = {".copier-answers.yml", "scripts/gate-slot", "Scripts/gate-slot", "gradlew"}


def files(project: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(project)): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(project).parts
    }


def loop_files(project: Path) -> set[str]:
    return {name for name in files(project) if name.startswith(LOOP_PATHS) or name in TOOLCHAIN_LOOP_FILES}


def without_the_line(agents: bytes) -> bytes:
    """AGENTS.md with the loop line and the blank line after it taken out: what the loop-off render has."""
    lines = agents.decode().splitlines(keepends=True)
    assert lines[2].startswith(LOOP_LINE_MARK) and lines[3] == "\n", lines[:4]
    return "".join(lines[:2] + lines[4:]).encode()


def required_checks(project: Path) -> list[str]:
    # a project made before #172 keeps the loop's ruleset in main.json
    path = next(p for p in (".github/rulesets/loop-merge-queue.json", ".github/rulesets/main.json") if (project / p).exists())
    ruleset = json.loads((project / path).read_text())
    rule = next(rule for rule in ruleset["rules"] if rule["type"] == "required_status_checks")
    return [check["context"] for check in rule["parameters"]["required_status_checks"]]


def publish(source: Path, destination: Path, tag: str) -> Path:
    """A template folder as a tagged git repository: copier update reads its tags."""
    shutil.copytree(source, destination, ignore=IGNORE)
    subprocess.run(["git", "init", "-q"], cwd=destination, check=True)
    subprocess.run(["git", "add", "-A"], cwd=destination, check=True)
    subprocess.run([*GIT, "commit", "--no-verify", "-qm", tag], cwd=destination, check=True)
    subprocess.run(["git", "tag", tag], cwd=destination, check=True)
    return destination


def copier(*arguments: str, cwd: Path | None = None) -> None:
    subprocess.run(["copier", *arguments], cwd=cwd, check=True, capture_output=True, text=True)


def commit(project: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "--no-verify", "-qm", message, "--allow-empty"], cwd=project, check=True)


def scratch() -> Path:
    path = Path(tempfile.mkdtemp(prefix="loop-switch-"))
    atexit.register(shutil.rmtree, path, True)
    return path


class LoopOffTest(unittest.TestCase):
    def test_a_project_with_the_loop_off_has_no_loop_files_and_no_loop_text(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, loop=False, **answers)
                self.assertEqual(set(), loop_files(project))
                self.assertIn("loop: false", (project / ".copier-answers.yml").read_text())
                for name, data in files(project).items():
                    if name in NOT_SCANNED:
                        continue
                    self.assertIsNone(LOOP_TEXT.search(data.decode(errors="replace")), f"loop text in {name}")

    def test_the_loop_is_on_by_default_and_owns_the_same_files_in_every_template(self) -> None:
        owned = None
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                found = loop_files(project)
                python = project_type == "software/python" or answers.get("language") == "python"
                self.assertEqual(python, "scripts/affected_tests.py" in found)
                found -= TOOLCHAIN_LOOP_FILES
                self.assertIn(".github/workflows/loop-ci.yml", found)
                self.assertIn(".github/rulesets/loop-merge-queue.json", found)  # #172
                self.assertNotIn(".github/rulesets/main.json", found)
                self.assertIn("loop: true", (project / ".copier-answers.yml").read_text())
                owned = found if owned is None else owned
                self.assertEqual(owned, found)

    def test_every_template_reaches_the_one_loop_folder_and_none_holds_a_copy(self) -> None:
        folder = ROOT / "templates/_loop"
        for template in sorted(path.parent for path in (ROOT / "templates").glob("*/*/mise.toml.jinja")):
            links = [path for path in template.rglob("*") if path.is_symlink() and "{% if loop" in path.name]
            with self.subTest(template=str(template.relative_to(ROOT))):
                self.assertTrue(links)
                self.assertTrue(all(folder in path.resolve().parents for path in links))
        copies = [path for path in (ROOT / "templates").rglob("*") if not path.is_symlink() and path.is_file()
                  and re.search(r"approvals|loop\.md|issue-tracker|gatekeeper|loop-ci", path.name)
                  and folder not in path.parents]
        self.assertEqual([], copies)


class LoopSwitchTest(unittest.TestCase):
    """One plain copier update, with -d loop=..., turns the loop on or off."""

    OWN_README = "\nOur own paragraph, written after the project was made.\n"

    def setUp(self) -> None:
        self.dir = scratch()
        self.template = publish(ROOT, self.dir / "template", "v1.0.0")
        self.project = self.dir / "project"

    def make(self, loop: bool) -> None:
        copier("copy", "--trust", "--defaults", "--skip-tasks", "-d", "project_name=switch",
               "-d", "project_type=software/python", "-d", f"loop={str(loop).lower()}", str(self.template), str(self.project))
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        commit(self.project, "generated")
        with (self.project / "README.md").open("a") as readme:
            readme.write(self.OWN_README)
        commit(self.project, "our own edit")

    def fresh(self, loop: bool) -> Path:
        project = self.dir / f"fresh-{loop}"
        copier("copy", "--trust", "--defaults", "--skip-tasks", "-d", "project_name=switch",
               "-d", "project_type=software/python", "-d", f"loop={str(loop).lower()}", str(self.template), str(project))
        return project

    def update(self, loop: bool) -> None:
        copier("update", "--trust", "--defaults", "--skip-tasks", "-d", f"loop={str(loop).lower()}", cwd=self.project)

    def changed(self) -> set[str]:
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=self.project,
                                capture_output=True, text=True, check=True).stdout
        return {line[3:] for line in status.splitlines()}

    def test_turning_the_loop_on_adds_exactly_its_files_and_lines_and_keeps_our_edit(self) -> None:
        self.make(loop=False)
        before = files(self.project)
        self.update(loop=True)
        after = files(self.project)
        expected = loop_files(render("software/python"))
        self.assertEqual(expected | LOOP_SHAPED | {".copier-answers.yml", LINE_FILE, README}, self.changed())
        self.assertEqual(expected, set(after) - set(before))
        self.assertEqual(sorted({".copier-answers.yml", LINE_FILE, README} | LOOP_SHAPED), sorted(name for name in before if before[name] != after.get(name)))
        self.assertEqual(before[LINE_FILE], without_the_line(after[LINE_FILE]))  # the line, and nothing else
        self.assertIs(True, yaml.safe_load((self.project / ".copier-answers.yml").read_text())["loop"])
        fresh = files(self.fresh(loop=True))
        # README.md is a fresh loop-on render's, the section included once, with the project's own paragraph kept
        self.assertEqual(fresh[README] + self.OWN_README.encode(), after[README])
        self.assertEqual(1, after[README].decode().count("## Engineering loop\n"))
        skip = {README, ".copier-answers.yml"}
        self.assertEqual({n: d for n, d in fresh.items() if n not in skip}, {n: d for n, d in after.items() if n not in skip})

    def test_turning_the_loop_off_removes_exactly_its_files_and_lines_and_keeps_our_edit(self) -> None:
        self.make(loop=True)
        before = files(self.project)
        self.update(loop=False)
        after = files(self.project)
        removed = set(before) - set(after)
        self.assertEqual(loop_files(render("software/python")), removed)
        self.assertEqual(removed | LOOP_SHAPED | {".copier-answers.yml", LINE_FILE, README}, self.changed())
        self.assertEqual(sorted({".copier-answers.yml", LINE_FILE, README} | LOOP_SHAPED), sorted(name for name in after if before[name] != after[name]))
        self.assertEqual(without_the_line(before[LINE_FILE]), after[LINE_FILE])  # the line, and nothing else
        self.assertIs(False, yaml.safe_load((self.project / ".copier-answers.yml").read_text())["loop"])
        # README.md is a fresh loop-off render's, with the project's own paragraph kept
        self.assertEqual(files(self.fresh(loop=False))[README] + self.OWN_README.encode(), after[README])
        self.assertEqual(set(), loop_files(self.project))

    def test_a_readme_without_a_license_heading_switches_on_and_off_again_unchanged(self) -> None:
        # F2: the section copier's migration appends at the end comes off again on the way back
        self.make(loop=False)
        readme = self.project / README
        readme.write_text("# own\n\nOur text.\n")
        commit(self.project, "own README")
        self.update(loop=True)
        self.assertIn("## Engineering loop\n", readme.read_text())
        commit(self.project, "switch on")
        self.update(loop=False)
        self.assertEqual("# own\n\nOur text.\n", readme.read_text())

    def test_a_project_that_deleted_agents_md_gets_no_readme_section_with_the_loop(self) -> None:
        # F4: AGENTS.md stays deleted, so README must not point to a line the project doesn't have
        self.make(loop=False)
        (self.project / LINE_FILE).unlink()
        commit(self.project, "remove agent instructions")
        before = (self.project / README).read_bytes()
        self.update(loop=True)
        self.assertFalse((self.project / LINE_FILE).exists())
        self.assertEqual(before, (self.project / README).read_bytes())

    def test_the_loop_switches_on_and_off_again_to_where_it_began(self) -> None:
        self.make(loop=False)
        start = files(self.project)
        self.update(loop=True)
        commit(self.project, "loop on")
        self.update(loop=False)
        self.assertEqual(start, files(self.project))


class MigrationTest(unittest.TestCase):
    """A project made from the template before this change moves with one plain copier update."""

    NEW = {".github/workflows/loop-ci.yml", ".mise/conf.d/loop.toml", ".github/rulesets/loop-merge-queue.json",
           ".github/workflows/issue-lint.yml", ".github/ISSUE_TEMPLATE/spec.yml",  # #237
           ".agents/scripts/gate-check.sh", ".agents/scripts/gate-judge.sh",  # #387
           *TOOLCHAIN_LOOP_FILES}  # the project is a Python one
    MOVED = ".github/rulesets/main.json"  # the loop's ruleset before #172: copier removes it on update
    LAYOUT = {".gatekeeper.yml", ".agents/loop.yml", ".agents/guards.yml", ".agents/loop.md", "docs/coding-standards.md"}  # docs/agents/'s (#252)

    def setUp(self) -> None:
        self.dir = scratch()
        old = self.dir / "old"
        old.mkdir()
        try:
            archive = subprocess.run(["git", "archive", BEFORE], cwd=ROOT, check=True, capture_output=True).stdout
        except subprocess.CalledProcessError:
            self.skipTest(f"{BEFORE[:7]} is not in this clone's history (a shallow checkout)")
        subprocess.run(["tar", "x", "-C", str(old)], input=archive, check=True)
        self.template = publish(old, self.dir / "template", "v0.14.2")

    def migrate(self, own: dict[str, str] | None = None, edit: Callable[[Path], None] | None = None, **answers: str) -> tuple[Path, Path]:
        """A project from the old release, then the template moved to this tree (and `edit`) and one plain update."""
        project = self.dir / "project"
        copier("copy", "--trust", "--defaults", "--skip-tasks", "-d", "project_name=migrate", "-d", "project_type=software/python",
               *[arg for key, value in answers.items() for arg in ("-d", f"{key}={value}")], str(self.template), str(project))
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit(project, "generated from the old release")
        old_project = self.dir / "as-generated"
        shutil.copytree(project, old_project, ignore=IGNORE)
        if own:
            for name, text in own.items():
                (project / name).parent.mkdir(parents=True, exist_ok=True)
                (project / name).write_text(text)
            commit(project, "our own edits")
        for entry in self.template.iterdir():
            if entry.name != ".git":
                shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
        for entry in ROOT.iterdir():
            if entry.name not in SKIP:
                if entry.is_dir():
                    shutil.copytree(entry, self.template / entry.name, ignore=IGNORE)
                else:
                    shutil.copy2(entry, self.template / entry.name)
        if edit:
            edit(self.template)
        subprocess.run(["git", "add", "-A"], cwd=self.template, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "v2"], cwd=self.template, check=True)
        subprocess.run(["git", "tag", "v0.15.0"], cwd=self.template, check=True)
        copier("update", "--trust", "--defaults", "--skip-tasks", cwd=project)
        return old_project, project

    def test_a_loop_on_project_keeps_its_loop_files_and_checks_and_gains_loop_check(self) -> None:
        old, project = self.migrate()
        answers = yaml.safe_load((project / ".copier-answers.yml").read_text())
        self.assertEqual("v0.15.0", answers["_commit"])
        self.assertIs(True, answers["loop"])
        self.assertNotIn("engineering_loop", answers)
        before = loop_files(old) | {name for name in files(old) if name.startswith("docs/agents/")}
        self.assertIn("docs/agents/loop.md", before)
        # #252: the untouched docs/agents/ seeds give way to the YAML layout's, as a fresh project has them.
        old_layout = {name for name in before if name.startswith("docs/agents/")}
        self.assertEqual({"docs/agents/loop.md", "docs/agents/gatekeeper.md", "docs/agents/issue-tracker.md",
                          "docs/agents/coding-standards.md"}, old_layout)
        self.assertEqual((before - {self.MOVED} - old_layout) | self.NEW | self.LAYOUT, loop_files(project))
        self.assertFalse((project / "docs/agents").exists())
        # The project never edited them, so each is the new seed, as a fresh project has it: the conversion compares
        # them with that release's own render and finds nothing of the project's to carry.
        fresh = render("software/python")
        for name in sorted(self.LAYOUT):
            self.assertEqual((fresh / name).read_text(), (project / name).read_text(), name)
        self.assertEqual(["check", "lint"], required_checks(old)[:2])
        # ci.yml's job `loop` calls the merge checks, so GitHub names them `loop / check` and `loop / lint` (#184).
        self.assertEqual(["loop / check", "loop / lint", "loop-check", "loop:approvals"], required_checks(project))

    def test_the_old_ruleset_file_moves_to_the_new_name(self) -> None:
        """#172: copier removes the loop's old main.json and adds loop-merge-queue.json."""
        old, project = self.migrate()
        self.assertTrue((old / self.MOVED).exists())
        self.assertFalse((project / self.MOVED).exists())
        self.assertEqual("loop-merge-queue", json.loads((project / ".github/rulesets/loop-merge-queue.json").read_text())["name"])

    def test_a_main_ruleset_the_project_made_its_own_stays(self) -> None:
        """#172: a main.json whose content is the project's, not the loop's, survives the update."""
        own = json.dumps({"name": "own-main", "target": "branch", "rules": []})
        _, project = self.migrate(own={self.MOVED: own})
        self.assertEqual(own, (project / self.MOVED).read_text())
        self.assertTrue((project / ".github/rulesets/loop-merge-queue.json").exists())

    INSTRUCTIONS = ".apm/instructions/project.instructions.md"
    OWN = "---\napplyTo: \"**\"\n---\n\nOur own instruction.\n"

    def assert_apm_kept(self, old: Path, project: Path, own: dict[str, str]) -> None:
        """Every .apm file the project had before the update is there, unchanged, and nothing else is left behind."""
        before = {name: text for name, text in files(old).items() if name.startswith(".apm/")}
        before.update({name: text.encode() for name, text in own.items()})
        self.assertIn(self.INSTRUCTIONS, before)  # the file the old release rendered, which copier deletes
        self.assertEqual(before, {name: text for name, text in files(project).items() if name.startswith(".apm/")})
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--", ".apm"],
                                cwd=project, check=True, capture_output=True, text=True).stdout
        self.assertEqual("", status)

    def test_a_compiled_project_keeps_its_apm_instructions_and_drops_the_mode(self) -> None:
        """#182: agent_layer_mode=compiled is gone; the update keeps the project's .apm/instructions."""
        own = {self.INSTRUCTIONS: self.OWN}
        old, project = self.migrate(own=own)
        self.assertIn("agent_layer_mode: compiled", (old / ".copier-answers.yml").read_text())
        self.assert_apm_kept(old, project, own)
        self.assertNotIn("agent_layer_mode", yaml.safe_load((project / ".copier-answers.yml").read_text()))
        mise = (project / "mise.toml").read_text()
        self.assertNotIn("check:agents", mise)
        self.assertIn('[tasks."agent:intake"]', mise)
        self.assertEqual("@AGENTS.md\n", (project / "CLAUDE.md").read_text())
        self.assertIn("## Conventions", (project / "AGENTS.md").read_text())

    def test_a_compiled_project_keeps_the_instructions_it_added_beside_the_templates(self) -> None:
        """The folder outlives the update when the project put its own files in it, flat or in a subfolder."""
        for added in (".apm/instructions/source.instructions.md", ".apm/instructions/sub/nested.instructions.md"):
            with self.subTest(added=added):
                self.setUp()  # a fresh scratch folder and template for each
                own = {self.INSTRUCTIONS: self.OWN, added: "---\napplyTo: \"src/**\"\n---\n\nOurs too.\n"}
                old, project = self.migrate(own=own)
                self.assert_apm_kept(old, project, own)

    def test_a_compiled_project_keeps_its_apm_instructions_across_a_second_update(self) -> None:
        """The migration has no version, so it runs again on every later update: still nothing lost or left over."""
        own = {self.INSTRUCTIONS: self.OWN}
        old, project = self.migrate(own=own)
        commit(project, "first update")
        commit(self.template, "v3")
        subprocess.run(["git", "tag", "v0.15.1"], cwd=self.template, check=True)
        copier("update", "--trust", "--defaults", "--skip-tasks", cwd=project)
        self.assertEqual("v0.15.1", yaml.safe_load((project / ".copier-answers.yml").read_text())["_commit"])
        self.assert_apm_kept(old, project, own)

    def test_an_update_that_fails_after_the_merge_leaves_only_what_git_undoes(self) -> None:
        """A migration ahead of this one fails, so the update stops before the folder is put back."""
        def fail_first(template: Path) -> None:
            config = template / "copier.yml"
            anchor = "  # Every update, after the merge (#265): each seed the project committed"
            self.assertIn(anchor, config.read_text())
            config.write_text(config.read_text().replace(anchor, '  - "exit 42"\n' + anchor))

        own = {self.INSTRUCTIONS: self.OWN}
        project = self.dir / "project"
        with self.assertRaises(subprocess.CalledProcessError):
            self.migrate(own=own, edit=fail_first)
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--", ".apm"],
                                cwd=project, check=True, capture_output=True, text=True).stdout.splitlines()
        self.assertTrue(all(line[:2].strip() == "D" for line in status), status)  # copier's deletions, tracked in HEAD
        subprocess.run(["git", "checkout", "-q", "HEAD", "--", "."], cwd=project, check=True)
        self.assertEqual(self.OWN, (project / self.INSTRUCTIONS).read_text())

    def test_a_loop_off_project_stays_off(self) -> None:
        old, project = self.migrate(engineering_loop="false")
        self.assertEqual(set(), loop_files(old))
        self.assertEqual(set(), loop_files(project))
        answers = yaml.safe_load((project / ".copier-answers.yml").read_text())
        self.assertIs(False, answers["loop"])
        self.assertNotIn("engineering_loop", answers)


if __name__ == "__main__":
    unittest.main()
