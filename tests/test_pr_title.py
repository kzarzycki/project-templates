"""#420: on a squash-merged PR the lint checks the PR title, the message that lands, not the branch's commits."""
from __future__ import annotations

import os
import subprocess
import unittest

import yaml

from tests.test_agent_layer_generation import LEAVES, MISE, evaluate, mise_config, render

GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


class LintCommitMessageTest(unittest.TestCase):
    """The rendered task with the real conventional-pre-commit hook."""

    def lint(self, subject: str, title: str | None = None) -> subprocess.CompletedProcess[str]:
        """lint:commit-msg on a branch holding one commit `subject` past origin/main."""
        project = self.project
        env = {**os.environ, **GIT_ENV, "MISE_TRUSTED_CONFIG_PATHS": str(project), "MISE_DISABLE_TOOLS": "pre-commit"}
        env.pop("PR_TITLE", None)
        env.pop("BASE_REF", None)

        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=project, env=env, check=True, capture_output=True)

        git("checkout", "-qB", "topic", "origin/main")
        git("commit", "-q", "--no-verify", "--allow-empty", "-m", subject)
        if title is not None:
            env["PR_TITLE"] = title
        return subprocess.run([MISE, "run", "--skip-tools", "lint:commit-msg"], cwd=project, env=env, capture_output=True, text=True)

    @classmethod
    def setUpClass(cls) -> None:
        cls.project = render("software/python", include_agent_layer=False)
        env = {**os.environ, **GIT_ENV}
        for args in (("-c", "init.templateDir=", "init", "-q", "-b", "main"), ("add", "-A"),
                     ("commit", "-q", "--no-verify", "-m", "chore: base"), ("update-ref", "refs/remotes/origin/main", "HEAD")):
            subprocess.run(["git", *args], cwd=cls.project, env=env, check=True, capture_output=True)

    def test_a_valid_title_passes_over_a_bad_branch_commit(self) -> None:
        done = self.lint("security: rotate the token", "fix(secrets): rotate the token")
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)

    def test_a_bad_title_fails_and_is_named(self) -> None:
        for title in ("security: rotate the token", 'Rotate the "token" $(exit 0)'):
            with self.subTest(title=title):
                done = self.lint("fix: a good commit", title)
                self.assertNotEqual(0, done.returncode)
                self.assertIn(f'the PR title "{title}" is not a Conventional Commit', done.stderr)

    def test_without_a_title_the_branch_commits_are_checked(self) -> None:
        for title in (None, ""):
            with self.subTest(title=title):
                bad = self.lint("security: rotate the token", title)
                self.assertNotEqual(0, bad.returncode)
                self.assertIn("security: rotate the token is not a Conventional Commit", bad.stderr)
                good = self.lint("fix: rotate the token", title)
                self.assertEqual(0, good.returncode, good.stdout + good.stderr)


class WorkflowTest(unittest.TestCase):
    TITLE = "fix: a title"
    RULESET = ".github/rulesets/loop-merge-queue.json"

    def title_passed(self, expression: str, base: str = "main", files: tuple[str, ...] = (), **merge_methods: bool) -> object:
        pull = {"title": self.TITLE, "base": {"repo": merge_methods}}
        return evaluate(expression, {"base_ref": base, "event": {"pull_request": pull}}, files)

    def expressions(self, **answers: object) -> list[str]:
        project = render("software/python", **answers)
        jobs = yaml.safe_load((project / ".github/workflows/loop-checks.yml").read_text())["jobs"]
        # the two jobs that run check:lint: `lint`, and the matrix's `part`
        steps = [step for job in ("lint", "part") for step in jobs[job]["steps"]
                 if step.get("run") in ("mise run check:lint", 'mise run "$PART"')]
        self.assertEqual(2, len(steps))
        return [step["env"]["PR_TITLE"] for step in steps]

    def test_every_leaf_reruns_ci_on_an_edited_title_and_installs_the_message_hooks(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                ci = yaml.safe_load((project / ".github/workflows/ci.yml").read_text())
                self.assertIn("edited", ci[True]["pull_request"]["types"])
                tasks = mise_config(project)["tasks"]
                runs = str([task.get("run") for name, task in tasks.items() if name.startswith("setup")])
                self.assertIn("-t commit-msg -t pre-push", runs)

    def test_the_title_is_passed_only_where_a_squash_lands_the_pr(self) -> None:
        squash_only = {"allow_merge_commit": False, "allow_rebase_merge": False}
        for expression in self.expressions():
            self.assertEqual(self.TITLE, self.title_passed(expression, **squash_only))
            for other in ({"allow_merge_commit": True, "allow_rebase_merge": False},
                          {"allow_merge_commit": False, "allow_rebase_merge": True}, {}):  # {}: an unknown repo
                self.assertEqual("", self.title_passed(expression, **other), other)
            self.assertFalse(evaluate(expression, {"base_ref": "", "event": {}}))  # a push: no PR, no title

    def test_the_loops_ruleset_squashes_into_the_default_branch_whatever_the_repo_allows(self) -> None:
        allows_all = {"allow_merge_commit": True, "allow_rebase_merge": True}
        for expression in self.expressions(default_branch="dev"):
            self.assertEqual(self.TITLE, self.title_passed(expression, "dev", (self.RULESET,), **allows_all))
            self.assertEqual("", self.title_passed(expression, "main", (self.RULESET,), **allows_all))  # dev to main keeps its commits
            self.assertFalse(evaluate(expression, {"base_ref": "", "event": {}}, (self.RULESET,)))


if __name__ == "__main__":
    unittest.main()
