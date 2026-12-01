"""#192: new.sh asks stable or dev, finds the newest tag of that line, and has copier render it."""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

import yaml

from tests.test_loop_switch import GIT, ROOT, scratch

NEW_SH = ROOT / "new.sh"


class NewShTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dir = scratch()
        cls.src = cls.dir / "template"
        (cls.src / "t").mkdir(parents=True)
        (cls.src / "copier.yml").write_text("_subdirectory: t\nwho:\n  type: str\n  default: nobody\n")
        (cls.src / "t/who.txt.jinja").write_text("{{ who }}")
        (cls.src / "t/{{ _copier_conf.answers_file }}.jinja").write_text("{{ _copier_answers | to_nice_yaml }}")
        cls.git("init", "-q")
        # the order a real history has: stable, then dev tags over it, and later the promotion of the last dev tag
        for tag in ("v0.14.2", "v0.15.0-dev.2", "v0.15.0-dev.10"):
            cls.tag(tag)

    @classmethod
    def git(cls, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cls.src, check=True, capture_output=True)

    @classmethod
    def tag(cls, tag: str) -> None:
        (cls.src / "t/file.txt").write_text(f"{tag}\n")
        cls.git("add", "-A")
        cls.git(*GIT[1:], "commit", "--no-verify", "-qm", tag)
        cls.git("tag", tag)

    def new(self, *args: str, answer: str | None = None) -> tuple[subprocess.CompletedProcess, str]:
        dest = self.dest = scratch() / "project"
        env = {**os.environ, "PROJECT_TEMPLATES_SRC": str(self.src)}
        done = subprocess.run(["sh", NEW_SH, *args, str(dest), "--defaults"], env=env, input=answer or "",
                              capture_output=True, text=True)
        answers = dest / ".copier-answers.yml"
        return done, yaml.safe_load(answers.read_text())["_commit"] if answers.exists() else ""

    def test_dev_renders_the_newest_dev_tag_and_stable_the_newest_stable_tag_without_asking(self) -> None:
        done, commit = self.new("--dev")
        self.assertEqual((0, "v0.15.0-dev.10"), (done.returncode, commit), done.stderr)
        self.assertNotIn("stable or dev", done.stderr)
        done, commit = self.new("--stable")
        self.assertEqual((0, "v0.14.2"), (done.returncode, commit), done.stderr)
        self.assertNotIn("stable or dev", done.stderr)

    def test_a_piped_answer_picks_the_line_and_no_answer_means_stable(self) -> None:
        for answer, tag in (("dev\n", "v0.15.0-dev.10"), ("D\n", "v0.15.0-dev.10"), ("stable\n", "v0.14.2"), ("\n", "v0.14.2"), ("", "v0.14.2")):
            with self.subTest(answer=answer):
                done, commit = self.new(answer=answer)
                self.assertEqual((0, tag), (done.returncode, commit), done.stderr)
                self.assertIn("stable or dev? [stable]", done.stderr)

    def test_other_arguments_reach_copier_and_a_bad_answer_or_flag_pair_stops_before_it_runs(self) -> None:
        done, commit = self.new("--dev", "--data", "who=zed")  # a copier flag and its value after the dev flag
        self.assertEqual((0, "v0.15.0-dev.10"), (done.returncode, commit), done.stderr)
        self.assertEqual("zed", (self.dest / "who.txt").read_text())
        done, commit = self.new("--data", "who=ann", "--stable")  # and before it
        self.assertEqual((0, "v0.14.2", "ann"), (done.returncode, commit, (self.dest / "who.txt").read_text()), done.stderr)
        for args, answer in (((), "nightly\n"), (("--dev", "--stable"), None)):
            done, commit = self.new(*args, answer=answer)
            self.assertEqual((2, ""), (done.returncode, commit))

    def test_dev_follows_a_promotion_to_the_stable_tag_it_became(self) -> None:
        self.tag("v0.15.0")  # newer than every dev tag: the newest tag of the dev line is now the stable one
        self.addCleanup(self.git, "tag", "-d", "v0.15.0")
        self.assertEqual("v0.15.0", self.new("--dev")[1])
        self.assertEqual("v0.15.0", self.new("--stable")[1])


if __name__ == "__main__":
    unittest.main()
