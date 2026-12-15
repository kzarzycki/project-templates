"""The python part's scripts/testmon_data.py: the lock key, the restore's failure branches and the mode it picks."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sqlite3
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("testmon_data", ROOT / "templates/_lang/python/_testmon_data.py")
assert spec and spec.loader
testmon_data = importlib.util.module_from_spec(spec)
spec.loader.exec_module(testmon_data)

LOCK = """\
version = 1
[[package]]
name = "requests"
version = "2.32.0"
source = {{ registry = "https://pypi.org/simple" }}
[[package]]
name = "demo"
version = "{own}"
source = {{ {own_source} }}
"""


def lock(own: str = "0.1.0", requests: str = "2.32.0", own_source: str = 'editable = "."') -> str:
    return LOCK.format(own=own, own_source=own_source).replace("2.32.0", requests)


def git(*args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Project(contextlib.AbstractContextManager):
    """A scratch git checkout, entered, with a stand-in for `gh` the script calls through TESTMON_GH."""

    def __enter__(self) -> "Project":
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name).resolve()
        self._cwd = os.getcwd()
        os.chdir(self.path)
        git("init", "-q")
        Path("uv.lock").write_text(lock())
        Path(".python-version").write_text("3.14\n")
        Path("a.py").write_text("x = 1\n")
        Path(".gitignore").write_text(".testmondata*\nfake-gh\nsummary.md\n")  # as the python part's .gitignore
        git("add", ".")
        git("commit", "-qm", "init")
        self.sha = git("rev-parse", "HEAD")
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for name in ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "TESTMON_BASE"):
            os.environ.pop(name, None)
        return self

    def __exit__(self, *exc: object) -> None:
        self.env.stop()
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def gh(self, script: str) -> None:
        """Replaces `gh` with a python script."""
        stub = self.path / "fake-gh"
        stub.write_text("#!/usr/bin/env python3\nimport json, sys\n" + script)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        patch = mock.patch.object(testmon_data, "GH", str(stub))
        patch.start()
        self._patches = getattr(self, "_patches", []) + [patch]

    def refuses(self, reason: str) -> None:
        self.gh(f"sys.stderr.write('gh: {reason}\\n'); sys.exit(1)")

    def stop(self) -> None:
        for patch in getattr(self, "_patches", []):
            patch.stop()


class KeyTest(unittest.TestCase):
    def key(self, text: str, python: str = "3.14\n") -> str:
        Path("uv.lock").write_text(text)
        Path(".python-version").write_text(python)
        return testmon_data.lock_key()

    def test_a_release_bump_of_the_projects_own_entry_keeps_the_key(self) -> None:
        with Project():
            self.assertEqual(self.key(lock("0.1.0")), self.key(lock("0.2.0")))
            self.assertEqual(self.key(lock("0.1.0", own_source='virtual = "."')), self.key(lock("0.2.0", own_source='virtual = "."')))

    def test_another_dependency_version_or_python_version_changes_the_key(self) -> None:
        with Project():
            base = self.key(lock())
            self.assertNotEqual(base, self.key(lock(requests="2.33.0")))
            self.assertNotEqual(base, self.key(lock(), python="3.13\n"))

    def test_the_key_command_prints_the_key(self) -> None:
        with Project():
            out = subprocess.run(["python3", str(ROOT / "templates/_lang/python/_testmon_data.py"), "key"],
                                 capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(testmon_data.lock_key(), out)


class RestoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project().__enter__()
        self.addCleanup(self.project.__exit__)
        self.addCleanup(self.project.stop)
        self.summary = self.project.path / "summary.md"

    def ci(self) -> None:
        os.environ["GITHUB_ACTIONS"] = "true"
        os.environ["GITHUB_STEP_SUMMARY"] = str(self.summary)

    def test_a_refused_download_in_ci_exits_with_the_reason(self) -> None:
        for reason in ("HTTP 403: Resource not accessible by integration (https://api.github.com/x)",
                       "HTTP 401: Bad credentials", "Resource not accessible by integration"):
            with self.subTest(reason=reason):
                self.project.refuses(reason)
                self.ci()
                out = io.StringIO()
                with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
                    testmon_data.restore()
                self.assertIn("actions: read", str(raised.exception))
                self.assertIn(reason.split(":")[0].split(" (")[0], str(raised.exception))
                self.assertIn("::error::", out.getvalue())

    def test_a_refused_download_off_ci_falls_back_and_never_exits_non_zero(self) -> None:
        self.project.refuses("HTTP 403: Resource not accessible by integration")
        message = testmon_data.restore()
        self.assertIn("running the whole tier", message)
        self.assertIn("actions: read", message)
        self.assertFalse(self.summary.exists())

    def test_no_artifact_in_ci_warns_and_writes_a_summary_line(self) -> None:
        self.project.gh("print(json.dumps({'artifacts': []}))")
        self.ci()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            message = testmon_data.restore()
        self.assertIn("no artifact for dependency key", message)
        self.assertIn(f"::warning::{message}", out.getvalue())
        self.assertEqual(message + "\n", self.summary.read_text())

    def test_a_transient_error_in_ci_falls_back_with_a_warning(self) -> None:
        self.project.refuses("HTTP 502: Bad Gateway")
        self.ci()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            message = testmon_data.restore()
        self.assertIn("HTTP 502", message)
        self.assertIn("::warning::", out.getvalue())
        self.assertIn("HTTP 502", self.summary.read_text())

    def test_no_artifact_off_ci_prints_no_annotation(self) -> None:
        self.project.gh("print(json.dumps({'artifacts': []}))")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            message = testmon_data.restore()
        self.assertIn("running the whole tier", message)
        self.assertEqual("", out.getvalue())
        self.assertFalse(Path(".testmondata").exists())

    def test_the_artifact_of_the_nearest_commit_with_this_key_is_restored_and_dated(self) -> None:
        name = f"testmon-{testmon_data.lock_key()}-{self.project.sha}"
        self.project.gh(f"""
if sys.argv[1] == "api":
    print(json.dumps({{"artifacts": [
        {{"name": "testmon-other-{self.project.sha}", "expired": False, "workflow_run": {{"id": 1}}}},
        {{"name": "{name}", "expired": False, "workflow_run": {{"id": 7}}}}]}}))
else:
    import sqlite3
    assert sys.argv[1:4] == ["run", "download", "7"], sys.argv
    con = sqlite3.connect(sys.argv[sys.argv.index("-D") + 1] + "/.testmondata")
    con.execute("create table environment (system_packages text, python_version text)")
    con.execute("insert into environment values ('pkgs', '3.14.1')")
    con.commit()
""")
        with mock.patch.object(testmon_data, "local_environment", return_value=("pkgs", "3.14.1")):
            self.assertEqual(f"testmon: restored {name}", testmon_data.restore())
        self.assertEqual(self.project.sha, Path(testmon_data.REV_FILE).read_text().strip())
        self.assertTrue(sqlite3.connect(".testmondata").execute("select 1 from environment").fetchone())
        with mock.patch.object(testmon_data, "local_environment", return_value=("pkgs", "3.14.1")):
            self.assertIn("already here", testmon_data.restore())

    def test_data_recorded_with_other_packages_or_python_is_dropped(self) -> None:
        name = f"testmon-{testmon_data.lock_key()}-{self.project.sha}"
        self.project.gh(f"""
if sys.argv[1] == "api":
    print(json.dumps({{"artifacts": [{{"name": "{name}", "expired": False, "workflow_run": {{"id": 7}}}}]}}))
else:
    import sqlite3
    con = sqlite3.connect(sys.argv[sys.argv.index("-D") + 1] + "/.testmondata")
    con.execute("create table environment (system_packages text, python_version text)")
    con.execute("insert into environment values ('pkgs', '3.14.1')")
    con.commit()
""")
        for local in (("other", "3.14.1"), ("pkgs", "3.14.2")):
            with self.subTest(local=local), mock.patch.object(testmon_data, "local_environment", return_value=local):
                message = testmon_data.restore()
                self.assertIn("another environment", message)
                self.assertIn("running the whole tier", message)
                self.assertEqual([], list(Path().glob(".testmondata*")))


class ModeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project().__enter__()
        self.addCleanup(self.project.__exit__)
        Path(testmon_data.REV_FILE).write_text(self.project.sha + "\n")

    def mode(self) -> tuple[str, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return testmon_data.mode(), err.getvalue()

    def test_a_python_only_change_selects(self) -> None:
        Path("a.py").write_text("x = 2\n")
        self.assertEqual("--testmon-forceselect", self.mode()[0])

    def test_a_change_in_a_layer_no_test_reads_selects(self) -> None:
        for path in ("docs/a.md", ".github/workflows/x.yml", "acceptance/1/check.sh"):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text("x\n")
        self.assertEqual("--testmon-forceselect", self.mode()[0])

    def test_a_file_testmon_cannot_trace_runs_the_whole_tier_and_says_which(self) -> None:
        for path in ("Dockerfile", "tests/fixtures/run.py", "tests/conftest.py", "README.md"):
            with self.subTest(path=path):
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_text("x\n")
                flag, said = self.mode()
                self.assertEqual("--testmon-noselect", flag)
                self.assertIn(path, said)
                Path(path).unlink()

    def test_data_with_no_known_base_runs_the_whole_tier(self) -> None:
        Path(testmon_data.REV_FILE).unlink()
        flag, said = self.mode()
        self.assertEqual("--testmon-noselect", flag)
        self.assertIn("no known base", said)

    def test_a_revision_this_clone_lacks_runs_the_whole_tier(self) -> None:
        Path(testmon_data.REV_FILE).write_text("0" * 40 + "\n")
        self.assertEqual("--testmon-noselect", self.mode()[0])

    def test_testmon_base_names_the_revision_to_compare_with(self) -> None:
        Path(testmon_data.REV_FILE).unlink()
        os.environ["TESTMON_BASE"] = self.project.sha
        self.assertEqual("--testmon-forceselect", self.mode()[0])

    def test_stamp_dates_the_data_to_head(self) -> None:
        Path(testmon_data.REV_FILE).unlink()
        testmon_data.stamp()
        self.assertEqual(self.project.sha, Path(testmon_data.REV_FILE).read_text().strip())


if __name__ == "__main__":
    unittest.main()
