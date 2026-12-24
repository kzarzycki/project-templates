"""#192: a green dev tag is promoted to the stable tag, a red one is not, and the workflow around it is shaped for that."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

from scripts.promote import newest_dev, stable_of
from tests.test_loop_switch import GIT, ROOT, scratch
from tests.test_workflow_policy import load

SCRIPT = ROOT / "scripts/promote.py"
STABLE = ["v0.14.1", "v0.14.2", "v0.9.0"]
DEVS = ["v0.15.0-dev.1", "v0.15.0-dev.9", "v0.15.0-dev.10", "v0.14.0-dev.40"]


class DecisionTest(unittest.TestCase):
    def test_the_newest_dev_tag_is_the_highest_counter_of_the_highest_base(self) -> None:
        self.assertEqual("v0.15.0-dev.10", newest_dev([*STABLE, *DEVS]))
        self.assertEqual("v0.16.0-dev.1", newest_dev([*STABLE, *DEVS, "v0.16.0-dev.1"]))
        self.assertIsNone(newest_dev(STABLE))

    def test_a_dev_tag_becomes_its_stable_tag_only_when_that_is_newer_than_every_stable_tag(self) -> None:
        self.assertEqual("v0.15.0", stable_of("v0.15.0-dev.10", [*STABLE, *DEVS]))
        self.assertIsNone(stable_of("v0.15.0-dev.10", [*STABLE, *DEVS, "v0.15.0"]))  # already promoted
        self.assertIsNone(stable_of("v0.14.0-dev.40", [*STABLE, *DEVS]))  # older than the newest stable


class PromoteScriptTest(unittest.TestCase):
    """The script on a scratch repository, with a stand-in `gh` that records the call instead of making it."""

    def setUp(self) -> None:
        self.dir = scratch()
        self.repo = self.dir / "repo"
        self.repo.mkdir()
        self.run_git("init", "-q")
        for tag in ("v0.14.2", "v0.15.0-dev.1", "v0.15.0-dev.2"):
            self.run_git(*GIT[1:], "commit", "--allow-empty", "-qm", tag)
            self.run_git("tag", tag)
        self.sha = self.run_git("rev-parse", "HEAD")
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        self.calls = self.dir / "gh-calls"
        (bin_dir / "gh").write_text(f'#!/bin/sh\necho "$@" >> {self.calls}\n')
        (bin_dir / "gh").chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GH_REPO": "o/r"}

    def run_git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def promote(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.repo, env=self.env, capture_output=True, text=True)

    def test_pick_names_the_newest_dev_tag_and_what_it_becomes(self) -> None:
        self.assertEqual("dev=v0.15.0-dev.2\nstable=v0.15.0\n", self.promote("pick").stdout)

    def test_a_green_run_tags_the_dev_commit_as_stable_and_a_dry_run_only_says_so(self) -> None:
        dry = self.promote("tag", "v0.15.0-dev.2", "success", "--dry-run")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn(f"would tag {self.sha} as v0.15.0", dry.stdout)
        self.assertFalse(self.calls.exists())
        done = self.promote("tag", "v0.15.0-dev.2", "success")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual(
            f"api -X POST repos/o/r/git/refs -f ref=refs/tags/v0.15.0 -f sha={self.sha} --jq .ref\n", self.calls.read_text())

    def test_a_red_run_tags_nothing_and_says_why(self) -> None:
        for result in ("failure", "cancelled", "skipped"):
            done = self.promote("tag", "v0.15.0-dev.2", result)
            self.assertEqual(1, done.returncode)
            self.assertIn(f"checks ended {result}, so no stable tag is made", done.stdout)
        self.assertFalse(self.calls.exists())

    def test_an_unknown_word_is_usage_and_never_a_live_tag(self) -> None:
        for args in (("tag", "v0.15.0-dev.2", "success", "--dry_run"), ("tag", "v0.15.0-dev.2"), ("pick", "--bogus"), ()):
            with self.subTest(args=args):
                self.assertNotEqual(0, self.promote(*args).returncode)
        self.assertFalse(self.calls.exists())

    def test_a_dev_tag_that_is_already_promoted_or_unknown_tags_nothing(self) -> None:
        self.run_git("tag", "v0.15.0")
        self.assertEqual("", self.promote("pick").stdout)
        self.assertEqual(0, self.promote("tag", "v0.15.0-dev.2", "success").returncode)
        self.assertNotEqual(0, self.promote("tag", "v0.99.0-dev.1", "success").returncode)
        self.assertFalse(self.calls.exists())


class WorkflowShapeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.promote = load(ROOT / ".github/workflows/promote.yml")
        cls.ci = load(ROOT / ".github/workflows/ci.yml")

    def test_it_runs_on_a_schedule_and_by_hand_with_a_dry_run_switch(self) -> None:
        self.assertIn("schedule", self.promote["on"])
        self.assertEqual("boolean", self.promote["on"]["workflow_dispatch"]["inputs"]["dry_run"]["type"])

    def test_it_renders_every_toolchain_the_generated_ci_is_checked_on(self) -> None:
        self.assertEqual(self.ci["jobs"]["generate"]["strategy"]["matrix"], self.promote["jobs"]["check"]["strategy"]["matrix"])

    def test_the_render_job_allows_a_slow_macos_runner_and_never_less_time_than_ci(self) -> None:
        limit = self.promote["jobs"]["check"]["timeout-minutes"]
        self.assertGreaterEqual(limit, 10)
        self.assertGreaterEqual(limit, self.ci["jobs"]["generate"]["timeout-minutes"])

    def test_only_the_last_job_writes_and_it_runs_after_a_red_check_to_say_why(self) -> None:
        jobs = self.promote["jobs"]
        self.assertEqual({"promote"}, {n for n, j in jobs.items() if j["permissions"].get("contents") == "write"})
        self.assertEqual(["pick", "check"], jobs["promote"]["needs"])
        self.assertIn("!cancelled()", jobs["promote"]["if"])
        self.assertEqual("${{ needs.pick.outputs.dev }}", jobs["check"]["steps"][0]["with"]["ref"])  # the dev tag is what is rendered
        checkout, tag = jobs["promote"]["steps"]
        self.assertNotIn("ref", checkout["with"])  # the default branch's script runs with contents: write, never the tag's
        self.assertEqual("bash", tag["shell"])  # pipefail, so tee does not hide a red exit
        self.assertEqual("${{ needs.pick.outputs.dev }}", tag["env"]["DEV"])
        self.assertIn("DRY_RUN", tag["run"])  # the dry-run input reaches the script
        self.assertIn("--dry-run", tag["env"]["DRY_RUN"])
        self.assertEqual("bash", jobs["pick"]["steps"][-1]["shell"])


if __name__ == "__main__":
    unittest.main()
