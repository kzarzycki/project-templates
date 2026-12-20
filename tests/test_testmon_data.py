"""The python part's scripts/testmon_data.py: the lock key, the restore's failure branches and the mode it picks."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import types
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


def workspace(version: str, requests: str = "2.32.0") -> str:
    """A uv.lock of a workspace: the root and three members at one git version, and requests."""
    own = lambda name, path: f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {{ editable = "{path}" }}\n'
    return lock(own=version, requests=requests) + own("a", "packages/a") + own("b", "packages/b") + own("c", "libs/c") + own("v", "libs/v").replace("editable", "virtual")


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
        for name in ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "GITHUB_BASE_REF", "TESTMON_BASE"):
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


class IgnoredDependenciesTest(unittest.TestCase):
    def test_the_generated_pyproject_has_testmon_ignore_the_project_and_itself(self) -> None:
        text = (ROOT / "templates/_lang/python/_pyproject.toml.jinja").read_text()
        self.assertIn('testmon_ignore_dependencies = ["{{ project_name }}", "pytest-testmon"]', text)


class WorkspaceMembersTest(unittest.TestCase):
    def test_every_member_is_ignored_beside_the_projects_setting_and_the_run_is_told(self) -> None:
        with Project():
            Path("uv.lock").write_text(workspace("0.1+gaaa"))
            self.assertEqual(["a", "b", "c", "demo", "v"], testmon_data.workspace_members())  # the root too
            self.assertEqual(["pytest-testmon", "a", "b", "c", "demo", "v"], testmon_data.ignored_dependencies())
            Path("pyproject.toml").write_text('[tool.pytest.ini_options]\ntestmon_ignore_dependencies = ["demo", "a"]\n')
            self.assertEqual(["demo", "a", "b", "c", "v"], testmon_data.ignored_dependencies())
            with mock.patch.object(subprocess, "run") as run:
                run.return_value.returncode = 0
                testmon_data.pytest("--testmon-noselect", ["t"], ["-q"])
            self.assertEqual(["-o", "testmon_ignore_dependencies=demo a b c v"], run.call_args.args[0][-3:-1])
            out = subprocess.run(["python3", str(ROOT / "templates/_lang/python/_testmon_data.py"), "ignore"],
                                 capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(testmon_data.ignore_option(), out)  # what the CI recording task puts in PYTEST_ADDOPTS
            self.assertEqual(["-o", "testmon_ignore_dependencies=demo a b c v"], shlex.split(out))

    def recording_task_options(self, lock_text: str, inherited: str | None = "--junitxml=r.xml") -> list[str]:
        """The PYTEST_ADDOPTS the real testmon:record command hands to mise, with stand-ins for uv and mise."""
        text = (ROOT / "templates/_lang/python/_mise_tasks.part").read_text()
        command = re.search(r"\[tasks\.\"testmon:record\"\].*?\nrun = '(.*?)' #", text, re.S).group(1)
        with Project() as project:
            Path("uv.lock").write_text(lock_text)
            shutil.copy(ROOT / "templates/_lang/python/_testmon_data.py", "testmon_data.py")
            Path("scripts").mkdir()
            Path("scripts/testmon_data.py").write_text(Path("testmon_data.py").read_text())
            bin = project.path / "bin"
            bin.mkdir()
            (bin / "uv").write_text('#!/bin/sh\nshift 2; exec python3 "$@"\n')  # uv run python ...
            (bin / "mise").write_text('#!/bin/sh\nprintf "%s" "$PYTEST_ADDOPTS"\n')
            for tool in bin.iterdir():
                tool.chmod(0o755)
            env = {**os.environ, "PATH": f"{bin}{os.pathsep}{os.environ['PATH']}"}
            env.pop("PYTEST_ADDOPTS", None)  # CI can start with it unset: the assignment must still reach mise
            if inherited is not None:
                env["PYTEST_ADDOPTS"] = inherited
            out = subprocess.run(["sh", "-c", command], env=env,
                                 capture_output=True, text=True, check=True).stdout
        return shlex.split(out)

    def test_the_ci_recording_task_hands_pytest_the_option_and_keeps_existing_options(self) -> None:
        self.assertEqual(["--junitxml=r.xml", "-o", "testmon_ignore_dependencies=pytest-testmon a b c demo v"],
                         self.recording_task_options(workspace("0.1+gaaa")))

    def test_the_ci_recording_task_exports_the_option_when_nothing_was_inherited(self) -> None:
        self.assertEqual(["-o", "testmon_ignore_dependencies=pytest-testmon a b c demo v"],
                         self.recording_task_options(workspace("0.1+gaaa"), inherited=None))

    def test_the_ci_recording_task_adds_nothing_for_a_single_package(self) -> None:
        self.assertEqual(["--junitxml=r.xml"], self.recording_task_options(lock()))

    def test_a_single_package_adds_nothing(self) -> None:
        with Project(), mock.patch.object(subprocess, "run") as run:
            Path("pyproject.toml").write_text('[tool.pytest.ini_options]\ntestmon_ignore_dependencies = ["demo", "pytest-testmon"]\n')
            run.return_value.returncode = 0
            self.assertEqual([], testmon_data.workspace_members())
            self.assertEqual(["demo", "pytest-testmon"], testmon_data.ignored_dependencies())  # the setting alone
            self.assertEqual("", testmon_data.ignore_option())  # the CI recording task adds nothing
            testmon_data.pytest("--testmon-noselect", [])
            self.assertNotIn("-o", run.call_args.args[0])


class IgnoredDependenciesEnvironmentTest(unittest.TestCase):
    """The environment testmon recorded leaves out `testmon_ignore_dependencies`: the one checked here must too."""

    PACKAGES = (("demo", "0.2.0"), ("pytest-testmon", "2.2.0"), ("requests", "2.32.0"))

    def fake_testmon(self) -> mock._patch_dict:
        """testmon.common with testmon's own get_system_packages and drop_patch_version, over fixed packages."""
        common = types.ModuleType("testmon.common")

        def get_system_packages(ignore=None) -> str:
            ignore = ignore or {"pytest-testmon"}
            return ", ".join(sorted(f"{n} {v}" for n, v in self.PACKAGES if n not in ignore))

        common.get_system_packages = get_system_packages
        common.drop_patch_version = lambda text: re.sub(r"\b([\w_-]+\s\d+\.\d+)\.\w+\b", r"\1", text)
        package = types.ModuleType("testmon")
        package.common = common
        return mock.patch.dict(sys.modules, {"testmon": package, "testmon.common": common})

    def record(self, project: Project, ignore: list[str] | None) -> Path:
        """A .testmondata as testmon records it with `ignore` configured."""
        python = "{}.{}.{}".format(*sys.version_info[:3])
        with self.fake_testmon():
            from testmon.common import drop_patch_version, get_system_packages

            packages = drop_patch_version(get_system_packages(ignore=ignore))
        db = project.path / ".testmondata"
        con = sqlite3.connect(db)
        con.execute("create table environment (system_packages text, python_version text)")
        con.execute("insert into environment values (?, ?)", (packages, python))
        con.commit()
        con.close()
        return db

    def test_data_recorded_with_the_configured_ignored_packages_passes_the_check(self) -> None:
        with Project() as project, self.fake_testmon():
            Path("pyproject.toml").write_text(
                '[tool.pytest.ini_options]\ntestmon_ignore_dependencies = ["demo", "pytest-testmon"]\n'
            )
            self.assertEqual(["demo", "pytest-testmon"], testmon_data.ignored_dependencies())
            db = self.record(project, ["demo", "pytest-testmon"])
            self.assertEqual("requests 2.32", sqlite3.connect(db).execute("select system_packages from environment").fetchone()[0])
            testmon_data.check_environment(db)  # no RuntimeError

    def test_without_the_setting_testmons_default_applies_and_other_data_is_refused(self) -> None:
        with Project() as project, self.fake_testmon():
            self.assertIsNone(testmon_data.ignored_dependencies())
            testmon_data.check_environment(self.record(project, None))
            Path("pyproject.toml").write_text(
                '[tool.pytest.ini_options]\ntestmon_ignore_dependencies = ["demo", "pytest-testmon"]\n'
            )
            with self.assertRaises(RuntimeError):  # recorded with the default, checked with the setting
                testmon_data.check_environment(project.path / ".testmondata")

    def test_a_line_of_names_is_read_as_pytest_reads_an_args_option(self) -> None:
        with Project():
            Path("pyproject.toml").write_text('[tool.pytest.ini_options]\ntestmon_ignore_dependencies = "demo pytest-testmon"\n')
            self.assertEqual(["demo", "pytest-testmon"], testmon_data.ignored_dependencies())
            Path("pyproject.toml").write_text("not = [toml")
            self.assertIsNone(testmon_data.ignored_dependencies())


class TaskTest(unittest.TestCase):
    def test_test_changed_depends_on_a_hook_a_project_redefines_and_reads_pytest_options_from_the_environment(self) -> None:
        tasks = testmon_data.tomllib.loads((ROOT / "templates/_lang/python/_mise_tasks.part").read_text())["tasks"]
        self.assertEqual(["test:changed:before"], tasks["test:changed"]["depends"])
        self.assertEqual("true", tasks["test:changed:before"]["run"])
        self.assertIn("TESTMON_PYTEST_OPTS", tasks["test:changed"]["description"])
        self.assertIn("testmon_data.py run", tasks["test:changed"]["run"])


class OldestPythonTest(unittest.TestCase):
    """`python_version` is free text and the project's `requires-python` is `>=` it, so the script may run on 3.10."""

    def test_the_script_parses_as_python_3_10(self) -> None:
        ast.parse((ROOT / "templates/_lang/python/_testmon_data.py").read_text(), feature_version=(3, 10))

    def test_without_tomllib_it_loads_with_tomli_which_pytest_installs_on_3_10(self) -> None:
        text = (ROOT / "templates/_lang/python/_testmon_data.py").read_text()
        imports = {n.names[0].name for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Import)}
        self.assertLessEqual(imports - set(sys.stdlib_module_names), {"tomli"})  # no other third-party import at load
        fake = types.ModuleType("tomli")
        fake.loads = lambda s: {"marker": s}  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"tomllib": None, "tomli": fake}):
            old = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(old)
        self.assertIs(fake, old.tomllib)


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

    def test_a_dependency_renamed_at_the_same_version_changes_the_key(self) -> None:
        with Project():
            self.assertNotEqual(self.key(lock()), self.key(lock().replace('name = "requests"', 'name = "requests2"')))

    def test_workspace_members_versions_from_git_do_not_move_the_key(self) -> None:
        with Project():
            self.assertEqual(self.key(workspace("0.1+gaaa")), self.key(workspace("0.1+gbbb")))
            self.assertNotEqual(self.key(workspace("0.1+gaaa")), self.key(workspace("0.1+gaaa", requests="2.33.0")))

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

    def test_each_refusal_marker_alone_fails_ci_and_the_line_that_says_so_is_reported(self) -> None:
        for marker in testmon_data.DENIED:
            with self.subTest(marker=marker):
                self.project.gh(f"sys.stderr.write('gh: first line\\n{marker}\\nTry: gh auth refresh\\n'); sys.exit(1)")
                self.ci()
                with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
                    testmon_data.restore()
                self.assertIn(f"({marker})", str(raised.exception))  # the refusal's line, not the advice after it

    def test_a_bare_http_403_or_401_is_a_refusal_in_ci_and_a_fall_back_off_it(self) -> None:
        # literal gh lines, not testmon_data.DENIED: editing the marker list must fail this
        for line in ("gh: HTTP 403", "HTTP 403: Forbidden", "gh: HTTP 401"):
            with self.subTest(line=line):
                self.project.gh(f"sys.stderr.write({line!r} + '\\n'); sys.exit(1)")
                self.ci()
                with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
                    testmon_data.restore()
                self.assertIn(line.removeprefix("gh: ").split(":")[0], str(raised.exception))
                self.assertNotEqual(0, raised.exception.code if not isinstance(raised.exception.code, str) else 1)
                os.environ.pop("GITHUB_ACTIONS")  # off CI: the same refusal falls back and exits zero
                self.assertIn("running the whole tier", testmon_data.restore())

    def test_a_failed_restore_removes_only_what_it_installed_and_never_aborts_off_ci(self) -> None:
        Path(".testmondata.backup").write_text("keep\n")
        Path(".testmondata.cache").mkdir()
        self.project.refuses("HTTP 502: Bad Gateway")
        self.assertIn("HTTP 502", testmon_data.restore())
        self.assertEqual("keep\n", Path(".testmondata.backup").read_text())
        self.assertTrue(Path(".testmondata.cache").is_dir())

    def test_a_wrong_shape_of_input_falls_back_off_ci_with_exit_zero(self) -> None:
        for reply in ("null", '{"artifacts": 1}', '{"artifacts": [1]}', '[]', "not json"):
            with self.subTest(reply=reply):
                self.project.gh(f"print({reply!r})")
                self.assertIn("running the whole tier", testmon_data.restore())
        self.project.gh("print(json.dumps({'artifacts': []}))")
        for text in ("package = 1\n", 'version = 1\n[[package]]\nname = "a"\nsource = "x"\n', "x = = 1"):
            with self.subTest(lock=text):
                Path("uv.lock").write_text(text)
                self.assertIn("running the whole tier", testmon_data.restore())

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

    def test_the_walk_follows_the_first_parent_and_ignores_a_closer_record_on_a_side_branch(self) -> None:
        git("switch", "-q", "-c", "side")
        Path("b.py").write_text("y = 1\n")
        git("add", ".")
        git("commit", "-qm", "side")
        side = git("rev-parse", "HEAD")
        git("switch", "-q", "-")
        Path("a.py").write_text("x = 2\n")
        git("commit", "-qam", "main work")
        git("merge", "-q", "--no-ff", "-m", "merge", "side")
        key = testmon_data.lock_key()
        self.assertEqual(side, git("rev-parse", "HEAD^2"))
        self.assertEqual([git("rev-parse", "HEAD"), git("rev-parse", "HEAD^1"), self.project.sha], testmon_data.history())
        self.project.gh(f"""
if sys.argv[1] == "api":
    print(json.dumps({{"artifacts": [
        {{"name": "testmon-{key}-{side}", "expired": False, "workflow_run": {{"id": 5}}}},
        {{"name": "testmon-{key}-{self.project.sha}", "expired": False, "workflow_run": {{"id": 7}}}}]}}))
else:
    import sqlite3
    assert sys.argv[1:4] == ["run", "download", "7"], sys.argv
    con = sqlite3.connect(sys.argv[sys.argv.index("-D") + 1] + "/.testmondata")
    con.execute("create table environment (system_packages text, python_version text)")
    con.execute("insert into environment values ('pkgs', '3.14.1')")
    con.commit()
""")
        with mock.patch.object(testmon_data, "local_environment", return_value=("pkgs", "3.14.1")):
            self.assertIn(self.project.sha, testmon_data.restore())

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


class RunTest(unittest.TestCase):
    """`run`: the code test:changed and test:affected share, with pytest replaced by a recorder."""

    def setUp(self) -> None:
        self.project = Project().__enter__()
        self.addCleanup(self.project.__exit__)
        self.project.gh("print(json.dumps({'artifacts': []}))")
        self.addCleanup(self.project.stop)
        self.calls: list[tuple[str, list[str]]] = []

    def run_with(self, codes: list[int], targets: list[str], opts: list[str] = ()) -> int:
        def fake(flag: str, given: list[str], opts: list[str] = ()) -> int:
            self.calls.append((flag, given) if not opts else (flag, given, list(opts)))
            return codes[len(self.calls) - 1]

        with mock.patch.object(testmon_data, "pytest", fake), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return testmon_data.test(targets, opts)

    def test_a_failed_database_read_replaces_only_the_database_and_runs_the_whole_tier_again(self) -> None:
        for name in testmon_data.LIVE:
            Path(name).write_text("old\n")
        Path(testmon_data.REV_FILE).write_text(self.project.sha + "\n")
        Path(".testmondata.backup").write_text("keep\n")
        Path(".testmondata.cache").mkdir()
        self.assertEqual(0, self.run_with([3, 0], []))
        self.assertEqual(["--testmon-forceselect", "--testmon-noselect"], [flag for flag, _ in self.calls])
        self.assertEqual("keep\n", Path(".testmondata.backup").read_text())
        self.assertTrue(Path(".testmondata.cache").is_dir())
        self.assertEqual([".testmondata.backup", ".testmondata.cache", ".testmondata.rev"], sorted(p.name for p in Path().glob(".testmondata*")))
        self.assertEqual(self.project.sha, Path(testmon_data.REV_FILE).read_text().strip())  # the second run passed whole: stamped

    def test_the_restore_line_is_flushed_before_pytest_starts(self) -> None:
        out = io.StringIO()
        flushed = []
        out.flush = lambda: flushed.append(out.getvalue())
        seen = []

        def fake(flag: str, given: list[str], opts: list[str] = ()) -> int:
            seen.append(list(flushed))
            return 0

        with mock.patch.object(testmon_data, "pytest", fake), mock.patch.object(testmon_data, "restore", return_value="testmon: restored"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            testmon_data.test([], [])
        self.assertEqual([["testmon: restored\n"]], seen)

    def test_the_restore_line_precedes_pytests_output_under_a_pipe(self) -> None:
        # as under CI: stdout is a pipe, so python block-buffers it and an unflushed line would come out after pytest's
        fake = Path(self.project.path, "bin/pytest")
        fake.mkdir(parents=True)
        fake.joinpath("__init__.py").write_text("")
        fake.joinpath("__main__.py").write_text("print('PYTEST-OUTPUT')\n")
        Path(".testmondata").write_text("x")  # restore() then answers with a fixed line
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        env.update(PYTHONPATH=str(fake.parent), TESTMON_GH="unused")
        done = subprocess.run(["python3", str(ROOT / "templates/_lang/python/_testmon_data.py"), "run"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        self.assertEqual(0, done.returncode, done.stdout)
        line = "testmon: using the .testmondata already here"
        self.assertIn(line, done.stdout)
        self.assertLess(done.stdout.index(line), done.stdout.index("PYTEST-OUTPUT"), done.stdout)

    def test_the_result_of_the_second_run_is_the_result(self) -> None:
        Path(".testmondata").write_text("old\n")
        Path(testmon_data.REV_FILE).write_text(self.project.sha + "\n")
        self.assertEqual(1, self.run_with([3, 1], []))
        self.assertEqual(2, len(self.calls))
        self.assertFalse(Path(testmon_data.REV_FILE).exists())  # the failed run did not date the new data

    def test_a_failing_first_run_is_not_retried(self) -> None:
        Path(".testmondata").write_text("old\n")
        Path(testmon_data.REV_FILE).write_text(self.project.sha + "\n")
        self.assertEqual(1, self.run_with([1], []))
        self.assertEqual(1, len(self.calls))

    def test_given_targets_pass_through_and_a_whole_run_of_them_does_not_date_the_data(self) -> None:
        self.assertEqual(0, self.run_with([0], ["tests/test_a.py::t", "tests/b c.py"]))
        self.assertEqual([("--testmon-noselect", ["tests/test_a.py::t", "tests/b c.py"])], self.calls)  # no data: exactly the path set
        self.assertFalse(Path(testmon_data.REV_FILE).exists())


    def test_options_reach_pytest_on_both_runs_and_a_whole_tier_pass_still_stamps(self) -> None:
        opts = ["-n", "auto", "--dist", "loadgroup"]
        self.assertEqual(0, self.run_with([3, 0], [], opts))
        self.assertEqual([("--testmon-noselect", [], opts)] * 2, self.calls)
        self.assertEqual(self.project.sha, Path(testmon_data.REV_FILE).read_text().strip())

    def test_the_environment_variable_comes_before_the_options_given(self) -> None:
        with mock.patch.dict(os.environ, {"TESTMON_PYTEST_OPTS": "-n 2 -p 'no cacheprovider'"}):
            self.assertEqual(0, self.run_with([0], [], ["-q"]))
        self.assertEqual([("--testmon-noselect", [], ["-n", "2", "-p", "no cacheprovider", "-q"])], self.calls)

    def test_the_command_line_splits_targets_from_options_at_the_double_dash(self) -> None:
        fake = Path(self.project.path, "bin/pytest")
        fake.mkdir(parents=True)
        fake.joinpath("__init__.py").write_text("")
        fake.joinpath("__main__.py").write_text("import sys, pathlib\npathlib.Path('argv').write_text(repr(sys.argv[1:]))\n")
        self.project.gh("print(json.dumps({'artifacts': []}))")
        env = {**os.environ, "PYTHONPATH": str(fake.parent), "TESTMON_GH": "unused"}
        script = ROOT / "templates/_lang/python/_testmon_data.py"
        stdin = subprocess.run(["python3", str(script), "run", "--", "-n", "auto", "--dist", "loadgroup"],
                               capture_output=True, text=True, env=env)
        self.assertEqual(0, stdin.returncode, stdin.stderr)
        self.assertEqual("['-n', 'auto', '--dist', 'loadgroup', '--testmon-noselect']", Path("argv").read_text())
        self.assertEqual(self.project.sha, Path(testmon_data.REV_FILE).read_text().strip())  # stamped
        subprocess.run(["python3", str(script), "run", "tests/a.py", "--", "-x"], capture_output=True, text=True, env=env, check=True)
        self.assertEqual("['tests/a.py', '-x', '--testmon-noselect']", Path("argv").read_text())


class DefaultBranchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project().__enter__()
        self.addCleanup(self.project.__exit__)
        for name in ("main", "dev"):
            git("update-ref", f"refs/remotes/origin/{name}", self.project.sha)

    def ref(self, **env: str) -> str:
        with mock.patch.dict(os.environ, env):
            return testmon_data.default_branch_ref()

    def test_a_clone_with_no_origin_head_uses_the_pull_requests_base_branch(self) -> None:
        self.assertEqual("origin/dev", self.ref(GITHUB_BASE_REF="dev"))

    def test_a_clone_with_no_origin_head_asks_the_remote_for_its_default_branch(self) -> None:
        remote = Path(self.project.path, "remote.git")
        git("clone", "-q", "--bare", ".", str(remote))
        git("-C", str(remote), "branch", "dev", self.project.sha)
        git("-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/dev")
        git("remote", "add", "origin", str(remote))
        self.assertEqual("origin/dev", self.ref())

    def test_origin_head_wins_and_a_base_this_clone_lacks_falls_back_to_main(self) -> None:
        self.assertEqual("origin/main", self.ref())
        self.assertEqual("origin/main", self.ref(GITHUB_BASE_REF="gone"))
        git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/dev")
        self.assertEqual("origin/dev", self.ref(GITHUB_BASE_REF="main"))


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
        for path in ("Dockerfile", "tests/fixtures/run.py", "fixtures/run.py", "tests/conftest.py", "README.md"):
            with self.subTest(path=path):
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_text("x\n")
                flag, said = self.mode()
                self.assertEqual("--testmon-noselect", flag)
                self.assertIn(path, said)
                Path(path).unlink()

    def commit_release_files(self, version: str = "0.1.0") -> None:
        Path("pyproject.toml").write_text(f'[project]\nname = "demo"\nversion = "{version}"\ndependencies = ["requests"]\n')
        Path("CHANGELOG.md").write_text("# Changes\n")
        git("add", ".")
        git("commit", "-qm", "release files")
        Path(testmon_data.REV_FILE).write_text(git("rev-parse", "HEAD") + "\n")

    def test_a_release_only_change_selects_instead_of_running_the_whole_tier(self) -> None:
        self.commit_release_files()
        Path("pyproject.toml").write_text(Path("pyproject.toml").read_text().replace("0.1.0", "0.2.0"))
        Path("uv.lock").write_text(lock("0.2.0"))
        Path("CHANGELOG.md").write_text("# Changes\n\n## 0.2.0\n")
        flag, said = self.mode()
        self.assertEqual("--testmon-forceselect", flag, said)
        self.assertEqual([], testmon_data.unseen())

    def test_a_dependency_change_beside_a_release_bump_runs_the_whole_tier(self) -> None:
        self.commit_release_files()
        Path("pyproject.toml").write_text(Path("pyproject.toml").read_text().replace("0.1.0", "0.2.0").replace('"requests"', '"requests", "rich"'))
        Path("uv.lock").write_text(lock("0.2.0", requests="2.33.0"))
        flag, said = self.mode()
        self.assertEqual("--testmon-noselect", flag)
        self.assertIn("pyproject.toml", said)
        self.assertIn("uv.lock", said)

    def test_a_lock_change_of_another_package_alone_runs_the_whole_tier(self) -> None:
        Path(testmon_data.REV_FILE).write_text(self.project.sha + "\n")
        Path("uv.lock").write_text(lock(requests="2.33.0"))
        self.assertEqual(["uv.lock"], testmon_data.unseen())

    def test_a_new_pyproject_is_not_a_release_bump(self) -> None:
        Path("pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n')
        self.assertEqual(["pyproject.toml"], testmon_data.unseen())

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
