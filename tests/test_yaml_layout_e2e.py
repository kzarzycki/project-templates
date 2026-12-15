"""A generated project with the pack installed from the floor tag, driven through its real runners (#252).

mise runs the tasks, pre-commit runs the commit and push hooks of a real `git commit` and `git push`, and the pack's
own gatekeeper records and reads the no-CI merge proof. Needs the network once per run: mise's tools and apm's install
of the pack from GitHub.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_agent_layer_generation import MISE, PACK_REF, pin_pack, render

# A stand-in for gh: an open PR #7 on any branch, carrying loop:hold, as hold_guard reads them.
FAKE_GH = """#!/usr/bin/env python3
import json, sys
path = next((a for a in sys.argv[1:] if a.startswith("repos/")), "")
if path.endswith("/pulls"):
    print(json.dumps([{"number": 7, "body": ""}]))
elif path.endswith("/issues/7"):
    print(json.dumps({"number": 7, "labels": [{"name": "loop:hold"}]}))
elif path.endswith("/events"):
    print(json.dumps([{"event": "labeled", "label": {"name": "loop:hold"}, "actor": {"login": "owner"}}]))
else:
    sys.exit(1)
"""
GUARD = ".agents/skills/gatekeeper/scripts/hold_guard.py"
CLAUDE_GUARD = ".claude/skills/gatekeeper/scripts/hold_guard.py"


class Project:
    """A generated software/python project, its pack pinned to PACK_REF and vendored, committed, with a bare origin."""

    def __init__(self, **answers: object) -> None:
        self.path = render("software/python", **answers)
        self.scratch = Path(tempfile.mkdtemp(prefix="yaml-layout-e2e-"))
        (self.scratch / "bin").mkdir()
        gh = self.scratch / "bin/gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.env = {
            **os.environ,
            "MISE_TRUSTED_CONFIG_PATHS": str(self.path),
            # zizmor's online audits need GitHub's API, which a test should not; CI's own runs keep them
            "ZIZMOR_OFFLINE": "true",
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        pin_pack(self.path, PACK_REF)
        self.run("git", "init", "-q", "-b", "main")
        self.mise("install")
        self.mise("run", "agent:sync")
        self.run("uv", "lock", "-q")  # what the setup step's uv sync writes
        self.commit("chore: scaffold the project")
        self.origin = self.scratch / "origin.git"
        self.run("git", "init", "-q", "--bare", str(self.origin))
        self.run("git", "remote", "add", "origin", str(self.origin))
        self.run("git", "push", "-q", "origin", "main")
        self.run("git", "fetch", "-q", "origin")

    def run(self, *argv: str, check: bool = True, **extra: str) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(argv, cwd=self.path, env={**self.env, **extra}, capture_output=True, text=True)
        if check:
            assert done.returncode == 0, f"{argv}: {done.stdout}{done.stderr}"
        return done

    def mise(self, *argv: str, check: bool = True, **extra: str) -> subprocess.CompletedProcess[str]:
        return self.run(MISE, *argv, check=check, **extra)

    def commit(self, message: str) -> None:
        self.run("git", "add", "-A")
        self.run("git", "commit", "-q", "--no-verify", "-m", message)

    def cleanup(self) -> None:
        shutil.rmtree(self.scratch, True)


class YamlLayoutE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.project = Project()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.project.cleanup()

    def test_the_project_passes_a_frozen_agent_sync_and_check_all(self) -> None:
        project = self.project
        frozen = project.mise("run", "agent:sync", "--", "--frozen", check=False)
        self.assertEqual(0, frozen.returncode, frozen.stdout + frozen.stderr)
        checked = project.mise("run", "check:all", check=False)
        self.assertEqual(0, checked.returncode, checked.stdout[-3000:] + checked.stderr[-3000:])
        self.assertIn("lint:loop-config", checked.stdout + checked.stderr)  # check:lint runs it
        self.assertIn("lint:pack-lock: apm.lock.yaml holds every pin", checked.stdout + checked.stderr)

    def test_a_commit_with_an_unknown_key_is_refused_by_lint_loop_config(self) -> None:
        project = self.project
        project.mise("exec", "--", "pre-commit", "install", "-t", "pre-commit", "-t", "commit-msg")
        for name, line in ((".gatekeeper.yml", "\nchecks_gate: mise run check\n"), (".agents/loop.yml", "\nworkers: 3\n")):
            with self.subTest(name):
                path = project.path / name
                before = path.read_text()
                try:
                    path.write_text(before + line)
                    project.run("git", "add", name)
                    refused = project.run("git", "commit", "-m", "chore: a key the pack doesn't know", check=False)
                    output = refused.stdout + refused.stderr  # git hands a hook's output to stderr
                    self.assertNotEqual(0, refused.returncode, output)
                    self.assertIn("lint:loop-config", output)
                    self.assertIn("unknown key", output)
                    self.assertIn(line.strip().split(":")[0], output)
                finally:
                    path.write_text(before)
                    project.run("git", "add", name)
        self.assertEqual("", project.run("git", "status", "--porcelain").stdout)

    def test_the_push_hooks_refuse_a_held_branch_and_fail_naming_agent_sync_when_a_guard_is_missing(self) -> None:
        project = self.project
        project.mise("exec", "--", "pre-commit", "install", "-t", "pre-push")
        # origin is a GitHub repository to the guards, while git redirects both fetch and push to the bare mirror
        project.run("git", "remote", "set-url", "origin", "https://github.com/acme/demo.git")
        project.run("git", "config", f"url.{project.origin}.insteadOf", "https://github.com/acme/demo.git")
        path = f"{project.scratch / 'bin'}{os.pathsep}{os.environ['PATH']}"
        skip = "test:changed,check:secrets"  # the push's other hooks, which this doesn't test
        try:
            project.run("git", "switch", "-q", "-c", "held")
            project.run("git", "commit", "-q", "--allow-empty", "--no-verify", "-m", "chore: work on a held PR")
            held = project.run("git", "push", "origin", "held", check=False, PATH=path, SKIP=skip)
            self.assertNotEqual(0, held.returncode, held.stdout + held.stderr)
            self.assertIn("hold_guard: refused, #7 is held", held.stdout + held.stderr)

            # the pack not vendored (both guard paths missing from the commit): the hook fails and names the fix
            for guard_path in (GUARD, CLAUDE_GUARD):
                if (project.path / guard_path).exists():
                    project.run("git", "rm", "-q", guard_path)
            project.run("git", "commit", "-q", "--no-verify", "-m", "chore: drop the guard")
            missing = project.run("git", "push", "origin", "held", check=False, PATH=path, SKIP=skip)
            self.assertNotEqual(0, missing.returncode, missing.stdout + missing.stderr)
            self.assertIn(f"hold_guard found no {GUARD}", missing.stdout + missing.stderr)
            self.assertIn("run mise run agent:sync", missing.stdout + missing.stderr)

            # a repo without .gatekeeper.yml is no loop repo: a missing guard says nothing and the push goes
            project.run("git", "rm", "-q", ".gatekeeper.yml")
            project.run("git", "commit", "-q", "--no-verify", "-m", "chore: no policy")
            quiet = project.run("git", "push", "origin", "held", check=False, PATH=path, SKIP=skip)
            self.assertEqual(0, quiet.returncode, quiet.stdout + quiet.stderr)
            self.assertNotIn("agent:sync", quiet.stdout + quiet.stderr)
        finally:
            project.run("git", "remote", "set-url", "origin", str(project.origin))
            project.run("git", "switch", "-q", "main")
            project.run("git", "branch", "-q", "-D", "held")

    def test_test_changed_restores_testmon_data_names_what_runs_and_fails_a_refused_download_in_ci(self) -> None:
        """The generated project's `mise run test:changed` through mise and a real pytest-testmon (#294)."""
        project = self.project
        stub = project.scratch / "bin/gh-testmon"
        stub.write_text(
            "#!/usr/bin/env python3\nimport json, os, sys\n"
            "if os.environ.get('STUB_REFUSE'):\n    sys.exit('gh: HTTP 403: Resource not accessible by integration')\n"
            "print(json.dumps({'artifacts': []}))\n"
        )
        stub.chmod(0o755)
        project.run("uv", "sync", "-q")
        tests = project.path / "tests"
        source = next((project.path / "src").glob("*/__init__.py"))
        for leftover in project.path.glob(".testmondata*"):  # the setup's own pre-push run left some
            leftover.unlink()
        try:
            first = project.mise("run", "test:changed", check=False, TESTMON_GH=str(stub))
            output = first.stdout + first.stderr
            self.assertEqual(0, first.returncode, output)
            self.assertIn("no artifact for dependency key", output)  # restore says only that
            self.assertIn("the data has no known base: running the whole tier", output)
            self.assertIn("passed", output)
            head = project.run("git", "rev-parse", "HEAD").stdout.strip()
            self.assertEqual(head, (project.path / ".testmondata.rev").read_text().strip())  # a whole-tier pass dated it

            source.write_text(source.read_text() + "\n# a change testmon can trace\n")
            second = project.mise("run", "test:changed", check=False, TESTMON_GH=str(stub))
            output = second.stdout + second.stderr
            self.assertEqual(0, second.returncode, output)
            self.assertIn("using the .testmondata already here", output)
            self.assertIn("selecting the tests the change affects", output)
            self.assertTrue(tests.is_dir())

            for leftover in project.path.glob(".testmondata*"):
                leftover.unlink()
            refused = project.mise("run", "test:changed", check=False, TESTMON_GH=str(stub), STUB_REFUSE="1", GITHUB_ACTIONS="true")
            output = refused.stdout + refused.stderr
            self.assertNotEqual(0, refused.returncode, output)
            self.assertIn("the token needs `actions: read`", output)
            self.assertNotIn("passed", output)  # it failed before the tests
        finally:
            project.run("git", "checkout", "--", ".")
            for leftover in project.path.glob(".testmondata*"):
                leftover.unlink()

    def test_test_affected_runs_the_selected_tests_through_the_testmon_restore(self) -> None:
        """The generated project's `mise run test:affected`, the loop's PR gate, narrows the path set with the restored data (#294)."""
        project = self.project
        pkg = next((project.path / "src").glob("*/__init__.py")).parent
        (pkg / "alpha.py").write_text("def one() -> int:\n    return 1\n")
        (pkg / "beta.py").write_text("def two() -> int:\n    return 2\n")
        (project.path / "tests/test_alpha.py").write_text(
            f"from {pkg.name} import alpha\n\n\ndef test_one() -> None:\n    assert alpha.one() == 1\n"
        )
        (project.path / "tests/test_beta.py").write_text(
            f"from {pkg.name} import beta\n\n# the alpha module is not used here\n\n\n"
            "def test_two() -> None:\n    assert beta.two() == 2\n\n\ndef test_two_again() -> None:\n    assert beta.two() == 2\n"
        )
        project.commit("test: two modules")
        project.run("git", "push", "-q", "origin", "main")
        project.run("git", "fetch", "-q", "origin")
        bundle = project.scratch / "bundle"
        bundle.mkdir()
        head = project.run("git", "rev-parse", "HEAD").stdout.strip()
        stub = project.scratch / "bin/gh-affected"
        stub.write_text(
            "#!/usr/bin/env python3\nimport json, os, shutil, sys\n"
            "if sys.argv[1] == 'api':\n"
            "    print(json.dumps({'artifacts': json.loads(os.environ['STUB_ARTIFACTS'])}))\n"
            "else:\n"
            "    shutil.copy(os.environ['STUB_BUNDLE'] + '/.testmondata', sys.argv[sys.argv.index('-D') + 1] + '/.testmondata')\n"
        )
        stub.chmod(0o755)

        def clean() -> None:
            for leftover in project.path.glob(".testmondata*"):
                leftover.unlink()

        def passed(done: subprocess.CompletedProcess[str]) -> int:
            found = re.search(r"(\d+) passed", done.stdout + done.stderr)
            self.assertIsNotNone(found, done.stdout[-3000:] + done.stderr[-3000:])
            return int(found.group(1))  # type: ignore[union-attr]

        clean()
        try:
            record = project.mise("run", "test:changed", TESTMON_GH=str(stub), STUB_ARTIFACTS="[]")  # the default branch's whole-tier run
            self.assertEqual(0, record.returncode)
            shutil.copy(project.path / ".testmondata", bundle / ".testmondata")
            key = project.run("uv", "run", "python", "scripts/testmon_data.py", "key").stdout.strip()
            artifacts = json.dumps([{"name": f"testmon-{key}-{head}", "expired": False, "workflow_run": {"id": 7}}])
            env = {"TESTMON_GH": str(stub), "GATE_BASE": head, "STUB_BUNDLE": str(bundle)}

            (pkg / "alpha.py").write_text("def one() -> int:\n    return 2 - 1\n")
            clean()
            path_set = project.run("uv", "run", "--with", "PyYAML==6.0.3", "python", "scripts/affected_tests.py", head).stdout.split()
            collected = project.run("uv", "run", "pytest", "--collect-only", "-q", *path_set).stdout
            total = int(re.search(r"(\d+) tests? collected", collected).group(1))  # type: ignore[union-attr]
            without = project.mise("run", "test:affected", STUB_ARTIFACTS="[]", **env)
            self.assertEqual(total, passed(without), without.stdout + without.stderr)  # no data: exactly the path set

            clean()
            restored = project.mise("run", "test:affected", STUB_ARTIFACTS=artifacts, **env)
            output = restored.stdout + restored.stderr
            self.assertIn(f"testmon: restored testmon-{key}-{head}", output)
            self.assertIn("selecting the tests the change affects", output)
            self.assertLess(passed(restored), total, output)  # beta's tests do not depend on alpha

            clean()
            (pkg / "alpha.py").write_text("def one() -> int:\n    return 1\n")
            (project.path / "docs").mkdir(exist_ok=True)
            (project.path / "docs/note.md").write_text("a note\n")
            nothing = project.mise("run", "test:affected", STUB_ARTIFACTS=artifacts, **env)
            self.assertEqual(0, nothing.returncode)
            self.assertIn("test:affected: no test selected", nothing.stdout + nothing.stderr)
            self.assertNotIn("testmon: restored", nothing.stdout + nothing.stderr)
        finally:
            project.run("git", "checkout", "--", ".")
            project.run("git", "clean", "-fdq", "docs")
            clean()

    def test_a_project_without_ci_has_no_loop_ci_and_merges_on_its_local_ci_record(self) -> None:
        project = Project(include_ci=False)
        self.addCleanup(project.cleanup)
        self.assertNotRegex((project.path / ".gatekeeper.yml").read_text(), r"(?m)^\s*ci:")
        self.assertFalse((project.path / ".github/workflows/ci.yml").exists())
        gatekeeper = ".agents/skills/gatekeeper/scripts/gatekeeper.py"
        recorded = project.run("uv", "run", "-q", gatekeeper, "local-ci", "--record", check=False)
        self.assertEqual(0, recorded.returncode, recorded.stdout[-3000:] + recorded.stderr[-3000:])
        self.assertIn("Local check passed on", recorded.stdout + recorded.stderr)
        head = project.run("git", "rev-parse", "HEAD").stdout.strip()
        # the record the merge check reads for the head: origin's, of the seeded gate
        found = project.run("uv", "run", "-q", gatekeeper, "gate-record", head, check=False)
        self.assertEqual(0, found.returncode, found.stdout + found.stderr)
        self.assertIn("recorded: Tree", found.stdout)
        self.assertIn("mise run check:all", found.stdout)


if __name__ == "__main__":
    unittest.main()
