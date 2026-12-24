"""#378: a rendered Python project's diff coverage leaves out a .py file whose code did not change, so a reformat of
code no test runs passes it, and a change to that code still fails it. Both callers run: `mise run check:unit`, and the
Diff coverage step of the CI a project without mise gets."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

from tests.test_python_selector import GIT, ROOT, clean_env, git, scratch, write

LEGACY = """def report(first, second, third):
    return {"first": first, "second": second, "third": third}


def debug():
    return "debug"  # pragma: no cover


def trace():
    return "trace"
"""
REWRAPPED = LEGACY.replace(
    '    return {"first": first, "second": second, "third": third}\n',
    '    return {\n        "first": first,\n        "second": second,\n        "third": third,\n    }\n',
)
CHANGED = REWRAPPED.replace('"third": third,', '"third": third + 1,')
PRAGMA_GONE = LEGACY.replace("  # pragma: no cover", "")
PRAGMA_MOVED = PRAGMA_GONE.replace('return "trace"', 'return "trace"  # pragma: no cover')
PACKAGE = "src/diff_check"


def render(**answers: str) -> Path:
    """A project rendered from this checkout, holding code no test runs, committed once on `main`."""
    project = scratch("diff-cover-") / "project"
    data = {"project_name": "diff-check", "project_type": "software/python", **answers}
    subprocess.run(["copier", "copy", "--trust", "--defaults", "--skip-tasks", "--vcs-ref", "HEAD",
                    *(arg for name, value in data.items() for arg in ("--data", f"{name}={value}")),
                    str(ROOT), str(project)], check=True, capture_output=True, text=True)
    write(project, {f"{PACKAGE}/legacy.py": LEGACY, f"{PACKAGE}/sub/__init__.py": "", f"{PACKAGE}/sub/legacy.py": LEGACY})
    git(project, "init", "-q", "-b", "main")
    subprocess.run(["uv", "lock", "-q"], cwd=project, check=True, capture_output=True, text=True, env=clean_env())
    git(project, "add", "-A")
    git(project, "commit", "--no-verify", "-qm", "chore: generated")
    return project


class Project(unittest.TestCase):
    project: Path
    base: str

    def commit(self, files: dict[str, str]) -> None:
        git(self.project, "checkout", "-q", "-f", "-B", "work", self.base)
        write(self.project, files)
        subprocess.run([*GIT, "commit", "--no-verify", "-qam", "test: change"], cwd=self.project, check=True)


@unittest.skipUnless(shutil.which("mise") and shutil.which("copier"), "needs mise and copier")
class CheckUnitTest(Project):
    @classmethod
    def setUpClass(cls) -> None:
        cls.project = render()
        cls.base = git(cls.project, "rev-parse", "HEAD")

    def check_unit(self, files: dict[str, str]) -> tuple[int, str]:
        self.commit(files)
        env = clean_env(MISE_TRUSTED_CONFIG_PATHS=str(self.project), NO_COLOR="1", BASE_REF=self.base)
        done = subprocess.run(["mise", "run", "--skip-tools", "check:unit"], cwd=self.project, env=env,
                              capture_output=True, text=True, check=False)
        return done.returncode, done.stdout + done.stderr

    def test_rewrapping_an_untested_statement_passes(self) -> None:
        code, output = self.check_unit({f"{PACKAGE}/legacy.py": REWRAPPED})
        self.assertEqual(0, code, output)
        self.assertIn(f"left out, syntax tree unchanged:\n  {PACKAGE}/legacy.py", output)

    def test_changing_its_code_fails_and_names_the_line(self) -> None:
        code, output = self.check_unit({f"{PACKAGE}/legacy.py": CHANGED})
        self.assertNotEqual(0, code, output)
        self.assertRegex(output, rf"{PACKAGE}/legacy\.py \(0(\.0)?%\): Missing lines 2\b")  # coverage names a statement by its first line

    def test_removing_a_pragma_from_an_untested_line_fails_and_names_it(self) -> None:
        code, output = self.check_unit({f"{PACKAGE}/legacy.py": PRAGMA_GONE})
        self.assertNotEqual(0, code, output)
        self.assertRegex(output, rf"{PACKAGE}/legacy\.py \(0(\.0)?%\): Missing lines 6\b")

    def test_a_pragma_moved_to_another_line_is_measured(self) -> None:
        code, output = self.check_unit({f"{PACKAGE}/legacy.py": PRAGMA_MOVED})
        self.assertNotEqual(0, code, output)
        self.assertRegex(output, rf"{PACKAGE}/legacy\.py \(0(\.0)?%\): Missing lines 6\b")

    def test_leaving_one_file_out_still_measures_another_of_the_same_name(self) -> None:
        code, output = self.check_unit({f"{PACKAGE}/legacy.py": REWRAPPED, f"{PACKAGE}/sub/legacy.py": CHANGED})
        self.assertNotEqual(0, code, output)
        self.assertIn(f"{PACKAGE}/sub/legacy.py (0", output)
        self.assertNotIn(f"{PACKAGE}/legacy.py (", output)

    def test_a_file_that_cannot_be_parsed_is_not_left_out(self) -> None:
        broken = f"{PACKAGE}/legacy.py"
        self.commit({broken: "def broken(:\n"})
        done = subprocess.run(["uv", "run", "python", "-c",
                               "import sys; sys.path.insert(0, 'scripts'); import diff_coverage; "
                               f"print(diff_coverage.unchanged_files('{self.base}'))"],
                              cwd=self.project, env=clean_env(), capture_output=True, text=True, check=True)
        self.assertIn(f"measuring {broken}, which could not be compared", done.stdout)
        self.assertEqual("[]", done.stdout.splitlines()[-1])


@unittest.skipUnless(shutil.which("copier"), "needs copier")
class CiStepWithoutMiseTest(Project):
    @classmethod
    def setUpClass(cls) -> None:
        cls.project = render(include_mise="false")
        cls.base = git(cls.project, "rev-parse", "HEAD")

    def test_the_ci_step_passes_a_rewrap_and_fails_a_changed_statement(self) -> None:
        workflow = yaml.safe_load((self.project / ".github/workflows/ci.yml").read_text())
        step = next(s for s in workflow["jobs"]["build"]["steps"] if s.get("name") == "Diff coverage")
        for content, passes in ((REWRAPPED, True), (CHANGED, False)):
            with self.subTest(passes=passes):
                self.commit({f"{PACKAGE}/legacy.py": content})
                git(self.project, "update-ref", "refs/remotes/origin/main", self.base)
                env = clean_env(BASE_REF="main")
                subprocess.run(["uv", "run", "pytest", "-q", "--cov", "--cov-report=xml"], cwd=self.project,
                               env=env, check=True, capture_output=True, text=True)
                done = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=self.project, env=env,
                                      capture_output=True, text=True, check=False)
                self.assertEqual(passes, done.returncode == 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
