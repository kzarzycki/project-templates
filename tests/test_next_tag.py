"""#171: the dev tag a green main gets, and that copier follows it."""

from __future__ import annotations

import subprocess
import sys
import unittest

import yaml

from scripts.next_tag import next_tag
from tests.test_loop_switch import GIT, ROOT, copier, publish, scratch

STABLE = ["v0.14.1", "v0.14.2", "v0.9.0"]


class NextTagTest(unittest.TestCase):
    def test_the_first_dev_tag_sits_over_the_next_minor_of_the_newest_stable_tag(self) -> None:
        self.assertEqual("v0.15.0-dev.1", next_tag(STABLE, []))

    def test_the_counter_goes_on_from_the_highest_dev_tag_of_that_base(self) -> None:
        tags = [*STABLE, "v0.15.0-dev.1", "v0.15.0-dev.9", "v0.15.0-dev.10", "v0.14.0-dev.40"]
        self.assertEqual("v0.15.0-dev.11", next_tag(tags, []))

    def test_a_stable_release_starts_the_count_again_one_minor_up(self) -> None:
        self.assertEqual("v0.16.0-dev.1", next_tag([*STABLE, "v0.15.0-dev.3", "v0.15.0"], []))

    def test_a_commit_that_already_has_a_version_tag_gets_none(self) -> None:
        self.assertIsNone(next_tag([*STABLE, "v0.15.0-dev.1"], ["v0.15.0-dev.1"]))
        self.assertIsNone(next_tag(STABLE, ["v0.14.2"]))
        self.assertEqual("v0.15.0-dev.1", next_tag(STABLE, ["not-a-version"]))

    def test_the_script_reads_the_tags_of_its_repository(self) -> None:
        repo = scratch()
        run = lambda *args: subprocess.run(args, cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
        run("git", "init", "-q")
        for tag in ("v0.1.0", None, None):
            run(*GIT, "commit", "--allow-empty", "-qm", "c")
            if tag:
                run("git", "tag", tag)
        script = ROOT / "scripts/next_tag.py"
        self.assertEqual("v0.2.0-dev.1", run(sys.executable, script))
        run("git", "tag", "v0.2.0-dev.1")
        self.assertEqual("", run(sys.executable, script))  # HEAD is tagged now
        tagged = run("git", "rev-parse", "HEAD")
        run(*GIT, "commit", "--allow-empty", "-qm", "d")
        self.assertEqual("v0.2.0-dev.2", run(sys.executable, script))
        self.assertEqual("", run(sys.executable, script, tagged))  # the workflow names the commit by SHA
        run("git", "tag", "-d", "v0.2.0-dev.1")
        run("git", "tag", "v0.1.1", tagged)
        self.assertEqual("", run(sys.executable, script, tagged))  # ... and its tag decides, not HEAD's


class CopierFollowsDevTagsTest(unittest.TestCase):
    """The reason for the `-dev.N` name: copier reads tags as PEP 440 and must be able to pin one."""

    def test_a_project_pins_a_dev_tag_with_vcs_ref_and_a_plain_update_stays_on_stable(self) -> None:
        folder = scratch() / "src"
        folder.mkdir()
        (folder / "copier.yml").write_text("_subdirectory: t\n")
        (folder / "t").mkdir()
        (folder / "t/file.txt").write_text("one\n")
        (folder / "t/{{ _copier_conf.answers_file }}.jinja").write_text("{{ _copier_answers | to_nice_yaml }}")
        template = publish(folder, folder.parent / "template", "v0.14.2")
        project = folder.parent / "project"
        copier("copy", "--defaults", str(template), str(project))
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "gen"], cwd=project, check=True)

        (template / "t/file.txt").write_text("two\n")
        subprocess.run(["git", "add", "-A"], cwd=template, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "dev"], cwd=template, check=True)
        subprocess.run(["git", "tag", "v0.15.0-dev.1"], cwd=template, check=True)

        copier("update", "--defaults", cwd=project)  # a plain update skips pre-releases
        self.assertEqual("one\n", (project / "file.txt").read_text())
        copier("update", "--defaults", "-g", "-r", "v0.15.0-dev.1", cwd=project)
        self.assertEqual("two\n", (project / "file.txt").read_text())
        answers = yaml.safe_load((project / ".copier-answers.yml").read_text())
        self.assertEqual("v0.15.0-dev.1", answers["_commit"])
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)  # copier update wants a clean project
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "dev1"], cwd=project, check=True)

        (template / "t/file.txt").write_text("three\n")
        subprocess.run(["git", "add", "-A"], cwd=template, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "dev2"], cwd=template, check=True)
        subprocess.run(["git", "tag", "v0.15.0-dev.2"], cwd=template, check=True)
        copier("update", "--defaults", "-g", cwd=project)  # -g alone follows the newest dev tag
        self.assertEqual("three\n", (project / "file.txt").read_text())
        answers = yaml.safe_load((project / ".copier-answers.yml").read_text())
        self.assertEqual("v0.15.0-dev.2", answers["_commit"])


if __name__ == "__main__":
    unittest.main()
