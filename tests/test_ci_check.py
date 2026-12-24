"""scripts/ci_check.py (#409): what it refuses, what it counts as a failure and when it stops waiting. GitHub is faked;
acceptance/ci-check/run.sh is the live run."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ci_check

WANT = {("CI", "push"), ("CI", "pull_request")}


def workflow_run(id_, name="CI", event="pull_request", conclusion="success", status="completed"):
    return {"id": id_, "name": name, "event": event, "conclusion": conclusion, "status": status,
            "head_sha": "a", "html_url": f"https://example.invalid/{id_}"}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def wait(runs_at, timeout=3600.0):
    """ci_check.wait over a fake GitHub: runs_at(seconds) is what the runs look like then."""
    clock = Clock()
    with mock.patch.object(ci_check, "api", lambda path, *a: {"workflow_runs": runs_at(clock.now)}):
        return ci_check.wait("o/r", WANT, ["a"], timeout, clock, clock.sleep), clock.now


class VerdictTest(unittest.TestCase):
    def test_a_failed_run_fails_and_passed_or_skipped_ones_do_not(self):
        runs = [workflow_run(1), workflow_run(2, conclusion="skipped"), workflow_run(3, conclusion="failure")]
        self.assertEqual([3], [r["id"] for r in ci_check.failed(runs)])

    def test_a_cancelled_run_counts_only_when_no_later_one_replaced_it(self):
        replaced = [workflow_run(1, conclusion="cancelled"), workflow_run(2)]
        self.assertEqual([], ci_check.failed(replaced))
        self.assertEqual([2], [r["id"] for r in ci_check.failed([workflow_run(1), workflow_run(2, conclusion="cancelled")])])


class WaitTest(unittest.TestCase):
    both: ClassVar = [workflow_run(1, event="push"), workflow_run(2)]

    def test_waits_for_a_run_that_another_one_starts(self):
        later = workflow_run(3, name="Approvals", event="workflow_run", conclusion="failure")
        runs, _ = wait(lambda now: self.both + ([later] if now >= 60 else []))
        self.assertEqual([3], [r["id"] for r in ci_check.failed(runs)])

    def test_a_workflow_that_never_starts_is_not_a_pass(self):
        with self.assertRaisesRegex(ci_check.Stop, r"never started: CI \(push\)"):
            wait(lambda now: [workflow_run(2)])

    def test_runs_that_never_finish_time_out(self):
        running = workflow_run(2, status="in_progress", conclusion=None)
        with self.assertRaisesRegex(ci_check.Stop, "did not finish"):
            wait(lambda now: [self.both[0], running], timeout=300)


class OpenPrTest(unittest.TestCase):
    def test_an_open_pr_stops_the_run_before_it_renders_or_pushes(self):
        asked = []

        def api(path, *args):
            asked.append(path)
            return [{"html_url": "https://github.com/o/r/pull/7"}]

        with mock.patch.object(ci_check, "api", api), mock.patch.object(ci_check, "run", lambda *a, **k: ""), \
                mock.patch.object(ci_check, "render") as render, mock.patch.object(ci_check, "push") as push, \
                mock.patch("sys.stderr") as stderr:
            self.assertEqual(2, ci_check.main(["--repo", "o/r"]))
        self.assertEqual(["repos/o/r/pulls?state=open&head=o:ci-check"], asked)
        render.assert_not_called()
        push.assert_not_called()
        self.assertIn("pull/7", "".join(str(c.args[0]) for c in stderr.write.call_args_list))


class PrClosedTest(unittest.TestCase):
    def check(self, waited):
        calls = []

        def api(path, *args):
            calls.append((path, args))
            return [] if "?state=open" in path else {"number": 7, "html_url": "u"}

        with mock.patch.object(ci_check, "api", api), mock.patch.object(ci_check, "run", lambda *a, **k: ""), \
                mock.patch.object(ci_check, "render"), mock.patch.object(ci_check, "change"), \
                mock.patch.object(ci_check, "push"), mock.patch.object(ci_check, "git", lambda *a: "a\n"), \
                mock.patch.object(ci_check, "wait", **waited), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            code = ci_check.main(["--repo", "o/r"])
        self.assertEqual(("repos/o/r/pulls/7", ("-X", "PATCH", "-f", "state=closed")), calls[-1])
        return code

    def test_exit_status_and_the_pr_is_closed_each_way(self):
        self.assertEqual(0, self.check({"return_value": [workflow_run(1)]}))
        self.assertEqual(1, self.check({"return_value": [workflow_run(1, conclusion="failure")]}))
        self.assertEqual(2, self.check({"side_effect": ci_check.Stop("the runs did not finish")}))


class OptOutTest(unittest.TestCase):
    def opted_out(self, text: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            policy = Path(tmp) / ".gatekeeper.yml"
            policy.write_text(text)
            ci_check.opt_out(policy)
            return policy.read_text()

    def test_the_checks_pr_needs_no_loop_trail(self):
        branch = "branches:\n  x:\n    land: {require_trail: false}\n"
        self.assertEqual(branch + "land:\n  require_trail: false\n  # kept\n",
                         self.opted_out(branch + "land:\n  # kept\n"))

    def test_a_policy_it_cannot_opt_out_is_not_judged(self):
        with self.assertRaisesRegex(ci_check.Stop, "no `land:` block"):
            self.opted_out("select:\n")


class ExpectedTest(unittest.TestCase):
    def test_reads_each_workflows_triggers(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / ".github/workflows"
            folder.mkdir(parents=True)
            (folder / "ci.yml").write_text("name: CI\non:\n  pull_request:\n  push:\n    branches: [main]\n")
            (folder / "nightly.yml").write_text("name: Nightly\non:\n  schedule:\n    - cron: '1 2 * * *'\n")
            self.assertEqual({("CI", "push"), ("CI", "pull_request")}, ci_check.expected(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
