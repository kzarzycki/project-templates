"""The Python toolchain's test selector (#189): scripts/affected_tests.py in a rendered project, and the
`test:affected` task that runs what it prints. The selector is checked against `pytest --collect-only`, so the test
files it lists are the ones pytest collects."""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELECTOR = ROOT / "templates/_loop/scripts/affected_tests.py"
# the pytest the comparisons collect with: the one a freshly rendered project resolves (pyproject: pytest>=9.1)
PYTEST = "pytest==9.2.0"
GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
# what puts the selector in a merge queue's mode or widens pytest's collection from outside the repo
# (and the test run's own virtualenv, which the rendered project's `uv run` would warn about)
OUTSIDE = ("GATE_IN_QUEUE", "PYTEST_ADDOPTS", "GATE_BASE", "VIRTUAL_ENV")
TEST = "def test_x():\n    assert True\n"


def scratch(prefix: str) -> Path:
    path = Path(tempfile.mkdtemp(prefix=prefix))
    atexit.register(shutil.rmtree, path, True)
    return path


def clean_env(**extra: str) -> dict[str, str]:
    # no bytecode: pytest's __pycache__ files would be committed as changes by the next `git add -A`
    return {**{k: v for k, v in os.environ.items() if k not in OUTSIDE}, "PYTHONDONTWRITEBYTECODE": "1", **extra}


def git(repo: Path, *args: str) -> str:
    return subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def repo(files: dict[str, str], links: dict[str, str] | None = None) -> Path:
    """A scratch git repo holding `files` and the symlinks `links` (path: target), committed once."""
    root = scratch("selector-")
    write(root, files)
    for name, target in (links or {}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).symlink_to(target)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "--no-verify", "-qm", "chore: base")
    return root


def change(root: Path, *names: str) -> str:
    """Commits a change to each of `names` and returns the commit before it, the base to select against."""
    base = git(root, "rev-parse", "HEAD")
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((path.read_text() if path.exists() else "") + "\n# changed\n")
    git(root, "add", "-A")
    git(root, "commit", "--no-verify", "-qm", "test: change")
    return base


# the oldest Python the selector supports (pytest 9's floor), with what a project's environment holds there: pytest,
# which installs tomli below 3.11, and the PyYAML the task adds
OLDEST = ["uv", "run", "-q", "--no-project", "--python", "3.10", "--with", PYTEST, "--with", "PyYAML==6.0.3", "python"]


def select(root: Path, base: str, python: list[str] | None = None, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([*(python or [sys.executable]), str(SELECTOR), base], cwd=root, env=clean_env(**env),
                          capture_output=True, text=True, check=False)


def selected(root: Path, base: str, python: list[str] | None = None, **env: str) -> set[str]:
    done = select(root, base, python, **env)
    assert done.returncode == 0, done.stderr
    return set(done.stdout.splitlines())


def collected(root: Path, *args: str, **env: str) -> set[str]:
    """The test files `pytest --collect-only -q <args>` reports in `root`."""
    done = subprocess.run(
        ["uv", "run", "-q", "--no-project", "--with", PYTEST, "python", "-m", "pytest", "--collect-only", "-q",
         "-p", "no:cacheprovider", *args],
        cwd=root, env=clean_env(**env), capture_output=True, text=True, check=False,
    )
    assert done.returncode in (0, 5), done.stdout + done.stderr
    return {line.split("::")[0] for line in done.stdout.splitlines() if "::" in line}


def rules(root: Path, scripts: Path = SELECTOR.parent) -> dict:
    """The selector's rules in `root`, from the copy in `scripts` (the template's, or a rendered project's)."""
    done = subprocess.run(
        [sys.executable, "-c", "import json, sys; sys.path.insert(0, sys.argv[1]); import affected_tests as a;"
         " print(json.dumps(a.rules()._asdict()))", str(scripts)],
        cwd=root, env=clean_env(), capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def policy(select_block: str) -> str:
    """.gatekeeper.yml, pure YAML, whose top-level `select:` section holds `select_block` beside the policy's others."""
    return f"# The gatekeeper's policy\n\nchecks:\n  gate: mise run check:all\n\nselect:\n{select_block}"


class Issue3224Test(unittest.TestCase):
    """The three setups where the selector of agent-skills#3202 listed fewer tests than pytest collects
    (agent-skills#3224): each selection now matches `pytest --collect-only`."""

    def test_a_changed_conftest_under_a_path_with_a_space_selects_what_pytest_collects_under_it(self) -> None:
        root = repo({"my tests/unit/conftest.py": "", "my tests/unit/test_a.py": TEST, "tests/test_b.py": TEST})
        base = change(root, "my tests/unit/conftest.py")
        self.assertEqual({"my tests/unit/test_a.py"}, collected(root, "my tests/unit"))
        self.assertEqual(collected(root, "my tests/unit"), selected(root, base))

    def test_collect_in_virtualenv_in_addopts_lists_the_virtualenvs_tests_as_pytest_does(self) -> None:
        names_app = "def test_x():\n    import app\n"
        for where, files, env in (
            ("addopts", {"pyproject.toml": '[tool.pytest.ini_options]\naddopts = "--collect-in-virtualenv"\n'}, {}),
            ("PYTEST_ADDOPTS", {}, {"PYTEST_ADDOPTS": "--collect-in-virtualenv"}),
        ):
            with self.subTest(where=where):
                root = repo({**files, "app.py": "", "myenv/pyvenv.cfg": "home = /x\n",
                             "myenv/lib/test_v.py": names_app, "tests/test_a.py": names_app})
                base = change(root, "app.py")
                self.assertEqual({"myenv/lib/test_v.py", "tests/test_a.py"}, collected(root, **env))
                self.assertEqual(collected(root, **env), selected(root, base, **env))

    def test_a_tracked_symlinked_test_directory_is_followed_as_pytest_follows_it(self) -> None:
        names_app = "def test_x():\n    import app\n"
        root = repo({"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', "app.py": "",
                     "shared/test_s.py": names_app, "tests/test_a.py": names_app},
                    links={"tests/linked": "../shared"})
        self.assertEqual("120000", git(root, "ls-files", "-s", "tests/linked").split()[0])  # tracked as a symlink
        base = change(root, "app.py")
        self.assertEqual({"tests/linked/test_s.py", "tests/test_a.py"}, collected(root))
        self.assertEqual(collected(root), selected(root, base))

    def test_a_change_in_a_symlinked_directorys_target_selects_the_tests_pytest_reaches_through_the_link(self) -> None:
        # git names the target's path (shared/...); pytest collects the same files as tests/linked/...
        root = repo({"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', "shared/conftest.py": "",
                     "shared/test_s.py": TEST, "tests/test_a.py": "def test_something():\n    assert True\n"},
                    links={"tests/linked": "../shared"})
        for changed in ("shared/conftest.py", "shared/test_s.py"):
            with self.subTest(changed=changed):
                self.assertEqual({"tests/linked/test_s.py"}, collected(root, "tests/linked"))
                self.assertEqual(collected(root, "tests/linked"), selected(root, change(root, changed)))

    def test_a_symlink_cycle_ends_and_lists_each_test_once(self) -> None:
        # pytest itself walks such a cycle until the path is too long, so this one is not compared with it
        root = repo({"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', "app.py": "",
                     "tests/sub/test_c.py": "def test_c():\n    import app\n"},
                    links={"tests/sub/back": ".."})
        base = change(root, "app.py")
        done = select(root, base)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual(["tests/sub/test_c.py"], done.stdout.splitlines())


# pytest's collection rules the selector reproduces: (config in pytest.ini, test files, a directory holding a nested
# conftest). Every file is a test pytest may or may not collect; a virtualenv (env/pyvenv.cfg) and a conda env
# (conda/conda-meta/history) are pruned.
COLLECTION = {
    "repo root": ("testpaths = .", {"test_top.py", "pkg/test_p.py", ".hidden/test_h.py", "build/test_x.py",
                                    "env/test_v.py", "__pycache__/test_c.py", "conda/test_k.py"}, "pkg"),
    "file root": ("testpaths = tests/test_one.py", {"tests/test_one.py", "tests/test_two.py"}, "tests"),
    "**/tests glob": ("testpaths = **/tests", {"a/tests/test_a.py", "a/b/tests/test_b.py", "c/test_c.py"},
                      "a/b/tests"),
    "python_files with a /": ("testpaths = tests\npython_files = unit/check_*.py",
                              {"tests/unit/check_a.py", "tests/check_b.py", "tests/unit/test_c.py"}, "tests/unit"),
    "no testpaths": ("", {"test_top.py", "pkg/test_p.py", "node_modules/test_n.py"}, "pkg"),
    "norecursedirs override": ("testpaths = tests\nnorecursedirs = .git",
                               {"tests/build/test_a.py", "tests/test_b.py"}, "tests/build"),
    "*_test.py": ("testpaths = tests", {"tests/unit/a_test.py", "tests/test_b.py"}, "tests/unit"),
    # python_files that match conftest.py too, which pytest still never collects as a test module
    "*test*.py": ("testpaths = tests\npython_files = *test*.py", {"tests/unit/unit_test_cases.py", "tests/test_b.py"},
                  "tests/unit"),
    "*.py": ("testpaths = tests\npython_files = *.py", {"tests/unit/cases.py", "tests/test_b.py"}, "tests/unit"),
}


class PytestCollectionTest(unittest.TestCase):
    def test_the_selector_lists_the_test_files_pytest_collects(self) -> None:
        for case, (config, tests, nested) in COLLECTION.items():
            with self.subTest(case=case):
                files = dict.fromkeys(tests, TEST)
                files.update({"pytest.ini": f"[pytest]\n{config}\n", "conftest.py": "", f"{nested}/conftest.py": "",
                              "env/pyvenv.cfg": "home = /x\n", "conda/conda-meta/history": ""})
                root = repo(files)
                everything = collected(root)
                self.assertTrue(everything)
                # the root conftest is a build input: the whole suite, which pytest collects as it does with no target
                whole = selected(root, change(root, "conftest.py"))
                self.assertEqual(everything, collected(root, *whole))
                # a nested conftest selects exactly the files pytest collects under its directory
                under = {f for f in everything if f.startswith(f"{nested}/")}
                self.assertEqual(under, selected(root, change(root, f"{nested}/conftest.py")))
                test = sorted(under)[0]
                self.assertEqual({test}, selected(root, change(root, test)))  # a changed test selects itself


class SelectionTest(unittest.TestCase):
    SUITE = {
        "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        "uv.lock": 'version = 1\n\n[[package]]\nname = "pyyaml"\nversion = "6.0.2"\n',
        "src/app/billing.py": "",
        "src/app/other.py": "",
        "src/app/data/rates.csv": "",
        "tests/test_billing.py": "from app import billing\n\n\ndef test_b():\n    assert billing\n",
        "tests/test_yaml.py": "import yaml\n\n\ndef test_y():\n    assert yaml\n",
        "tests/test_rates.py": 'RATES = "src/app/data/rates.csv"\n\n\ndef test_r():\n    assert RATES\n',
    }

    def test_an_all_non_product_change_prints_nothing_and_says_why(self) -> None:
        root = repo(self.SUITE)
        done = select(root, change(root, "docs/notes.md", "CHANGELOG.md", ".claude/settings.json"))
        self.assertEqual((0, ""), (done.returncode, done.stdout))
        self.assertIn("0 selected: non-product", done.stderr)

    def test_a_build_input_selects_the_whole_suite_with_a_line_naming_it(self) -> None:
        root = repo(self.SUITE)
        done = select(root, change(root, "uv.lock"))
        self.assertEqual((0, ["tests"]), (done.returncode, done.stdout.splitlines()))
        self.assertIn("uv.lock: a build input, which every test reads: the whole suite", done.stderr)

    def test_in_a_merge_queue_a_lockfile_selects_the_tests_importing_a_moved_package(self) -> None:
        root = repo(self.SUITE)
        lock = root / "uv.lock"
        lock.write_text(lock.read_text().replace("6.0.2", "6.0.3"))
        git(root, "commit", "--no-verify", "-qam", "build: bump pyyaml")
        base = git(root, "rev-parse", "HEAD~1")
        self.assertEqual({"tests/test_yaml.py"}, selected(root, base, GATE_IN_QUEUE="1"))
        write(root, {".gatekeeper.yml": policy("  build_inputs_in_queue: full\n")})
        git(root, "add", "-A")
        git(root, "commit", "--no-verify", "-qm", "docs: queue runs the whole suite")
        self.assertEqual({"tests"}, selected(root, base, GATE_IN_QUEUE="1"))

    def test_a_script_selects_the_tests_naming_it_else_its_nearest_tests(self) -> None:
        root = repo(self.SUITE)
        self.assertEqual({"tests/test_billing.py"}, selected(root, change(root, "src/app/billing.py")))
        everything = {"tests/test_billing.py", "tests/test_yaml.py", "tests/test_rates.py"}
        self.assertEqual(everything, selected(root, change(root, "src/app/other.py")))

    def test_a_file_a_test_reads_by_path_selects_that_test(self) -> None:
        root = repo(self.SUITE)
        self.assertEqual({"tests/test_rates.py"}, selected(root, change(root, "src/app/data/rates.csv")))

    def test_product_prose_runs_the_sweeps_else_the_nearest_tests(self) -> None:
        root = repo(self.SUITE)
        everything = {"tests/test_billing.py", "tests/test_yaml.py", "tests/test_rates.py"}
        self.assertEqual(everything, selected(root, change(root, "src/app/GUIDE.md")))
        write(root, {"pyproject.toml": self.SUITE["pyproject.toml"]
                     + '\n[tool.affected_tests]\nsweeps = ["tests/test_y*.py"]\n'})
        git(root, "commit", "--no-verify", "-qam", "build: a sweep")
        self.assertEqual({"tests/test_yaml.py"}, selected(root, change(root, "src/app/GUIDE.md")))

    def test_an_anchored_non_product_glob_matches_the_top_level_only(self) -> None:
        root = repo({**self.SUITE, ".gatekeeper.yml": policy("  non_product:\n    - /*.txt\n")})
        done = select(root, change(root, "NOTES.txt"))
        self.assertEqual((0, ""), (done.returncode, done.stdout), done.stderr)
        self.assertIn("0 selected: non-product", done.stderr)
        self.assertTrue(selected(root, change(root, "src/NOTES.txt")))  # below the top level: a product file

    def test_a_changed_test_in_a_directory_pytest_prunes_is_not_run_as_a_test(self) -> None:
        # pytest runs a file given by path even where its walk prunes it, so the selector must not name one
        root = repo({"app.py": "", "test_top.py": TEST, "build/test_built.py": TEST, "myenv/pyvenv.cfg": "home = /x\n",
                     "myenv/test_venv.py": TEST})
        for changed in ("build/test_built.py", "myenv/test_venv.py"):
            with self.subTest(changed=changed):
                picked = selected(root, change(root, changed))
                self.assertNotIn(changed, picked)
                self.assertLessEqual(picked, collected(root))

    def test_a_changed_test_the_fast_tier_ignores_is_not_a_target(self) -> None:
        # pytest runs an explicit target despite --ignore, so a test the tier skips must not be named
        files = {"app.py": "", "tests/test_unit.py": TEST, "tests/containers/test_db.py": TEST, "tests/slow/test_s.py": TEST}
        for where, project, env in (
            ("TESTMON_PYTEST_OPTS", {}, {"TESTMON_PYTEST_OPTS": "-n 2 --ignore=tests/containers --ignore tests/slow"}),
            ("PYTEST_ADDOPTS", {}, {"PYTEST_ADDOPTS": "--ignore=./tests/containers/ --ignore-glob=*/slow/*"}),
            ("addopts", {"pyproject.toml": '[tool.pytest.ini_options]\naddopts = "--ignore=tests/containers --ignore-glob \'*/slow/*\'"\n'}, {}),
        ):
            with self.subTest(where=where):
                root = repo({**files, **project})
                base = change(root, "tests/test_unit.py", "tests/containers/test_db.py", "tests/slow/test_s.py")
                done = select(root, base, **env)
                self.assertEqual({"tests/test_unit.py"}, set(done.stdout.splitlines()), done.stderr)
                self.assertIn("left out: the fast tier ignores", done.stderr)

    def test_a_bare_or_root_ignore_is_refused_naming_its_source(self) -> None:
        # either would drop every target, so test:affected would pass running nothing
        files = {"app.py": "", "tests/test_unit.py": TEST, "tests/containers/test_db.py": TEST, "tests/deeper/test_d.py": TEST}
        cases = (
            ("TESTMON_PYTEST_OPTS", {}, {"TESTMON_PYTEST_OPTS": "--ignore"}, "--ignore has no value in TESTMON_PYTEST_OPTS"),
            ("TESTMON_PYTEST_OPTS", {}, {"TESTMON_PYTEST_OPTS": "--ignore-glob="}, "--ignore-glob has no value in TESTMON_PYTEST_OPTS"),
            ("PYTEST_ADDOPTS", {}, {"PYTEST_ADDOPTS": "-q --ignore=."}, "--ignore . is the repo root in PYTEST_ADDOPTS"),
            ("PYTEST_ADDOPTS", {}, {"PYTEST_ADDOPTS": "--ignore ./"}, "--ignore ./ is the repo root in PYTEST_ADDOPTS"),
            ("addopts", {"pyproject.toml": '[tool.pytest.ini_options]\naddopts = "--ignore=."\n'}, {}, "--ignore . is the repo root in addopts"),
            ("TESTMON_PYTEST_OPTS", {}, {"TESTMON_PYTEST_OPTS": "--ignore --ignore=tests"}, "--ignore has no value in TESTMON_PYTEST_OPTS"),
            ("PYTEST_ADDOPTS", {}, {"PYTEST_ADDOPTS": "--ignore-glob --ignore=tests"}, "--ignore-glob has no value in PYTEST_ADDOPTS"),
            ("TESTMON_PYTEST_OPTS", {}, {"TESTMON_PYTEST_OPTS": "--ignore=alias"}, "--ignore alias is the repo root in TESTMON_PYTEST_OPTS"),
            # nested/.. is tests physically but . lexically: the lexical root check alone would see the root
            ("TESTMON_PYTEST_OPTS", {}, {"TESTMON_PYTEST_OPTS": "--ignore=nested/.."}, "--ignore nested/.. is the repo root in TESTMON_PYTEST_OPTS"),
        )
        for where, project, env, message in cases:
            with self.subTest(where=where, message=message):
                root = repo({**files, **project}, {"alias": ".", "nested": "tests/deeper"})
                done = select(root, change(root, "tests/test_unit.py"), **env)
                self.assertNotEqual(0, done.returncode, done.stdout)
                self.assertIn(message, done.stderr)
        # values pytest accepts after a bare --ignore: a negative number's folder and a plain `-`
        for value in ("-1", "-"):
            with self.subTest(value=value):
                root = repo({**files, "-1/test_n.py": TEST})
                done = select(root, change(root, "tests/test_unit.py"), TESTMON_PYTEST_OPTS=f"--ignore {value}")
                self.assertEqual({"tests/test_unit.py"}, set(done.stdout.splitlines()), done.stderr)
        # a normal --ignore still drops only its folder
        root = repo(files)
        base = change(root, "tests/test_unit.py", "tests/containers/test_db.py")
        done = select(root, base, TESTMON_PYTEST_OPTS="--ignore=tests/containers")
        self.assertEqual({"tests/test_unit.py"}, set(done.stdout.splitlines()), done.stderr)

    def test_ignore_glob_matches_as_pytest_matches_it(self) -> None:
        files = {"app.py": "", "tests/test_unit.py": TEST, "tests/slow/test_s.py": TEST, "tests/slow/deep/test_d.py": TEST}
        for opts in ("--ignore-glob=*/slow/*", "--ignore-glob=tests/slow/*", "--ignore-glob=./tests/slow/*",
                     "--ignore-glob=tests/slow", "--ignore-glob=tests/*/test_s.py", "--ignore tests/slow/test_s.py"):
            with self.subTest(opts=opts):
                root = repo(files)
                base = change(root, *(n for n in files if n != "app.py"))
                skipped = collected(root) - collected(root, *opts.split())
                self.assertTrue(skipped)
                self.assertEqual(set(), skipped & selected(root, base, TESTMON_PYTEST_OPTS=opts))
                self.assertIn("tests/test_unit.py", selected(root, base, TESTMON_PYTEST_OPTS=opts))

    def test_a_change_only_to_ignored_tests_selects_nothing(self) -> None:
        root = repo({"app.py": "", "tests/containers/test_db.py": TEST})
        done = select(root, change(root, "tests/containers/test_db.py"), TESTMON_PYTEST_OPTS="--ignore=tests/containers")
        self.assertEqual((0, ""), (done.returncode, done.stdout), done.stderr)

    def test_a_product_change_does_not_select_the_ignored_tests_that_name_it(self) -> None:
        root = repo({"app.py": "", "tests/test_a.py": "def test_x():\n    import app\n",
                     "tests/containers/test_db.py": "def test_x():\n    import app\n"})
        base = change(root, "app.py")
        self.assertEqual({"tests/containers/test_db.py", "tests/test_a.py"}, selected(root, base))
        self.assertEqual({"tests/test_a.py"}, selected(root, base, TESTMON_PYTEST_OPTS="--ignore=tests/containers"))

    def test_uncommitted_and_untracked_changes_are_selected_as_committed_ones_are(self) -> None:
        # pytest runs the working tree, so a change not yet committed selects its tests too
        root = repo(self.SUITE)
        base = git(root, "rev-parse", "HEAD")
        write(root, {"src/app/billing.py": "# edited\n", "tests/test_new.py": TEST})
        self.assertEqual({"tests/test_billing.py", "tests/test_new.py"}, selected(root, base))

    def test_a_base_ahead_of_the_branch_selects_from_their_merge_base(self) -> None:
        # GATE_BASE may be the default branch's tip, which moved on after the branch left it: its own changes are not
        # the branch's, as with `git diff <base>...HEAD`
        root = repo(self.SUITE)
        start = git(root, "rev-parse", "HEAD")
        git(root, "checkout", "-qb", "main-moved")
        change(root, "tests/test_yaml.py")
        git(root, "checkout", "-q", start)
        change(root, "src/app/billing.py")
        self.assertEqual({"tests/test_billing.py"}, selected(root, "main-moved"))

    def test_in_a_merge_queue_an_uncommitted_lockfile_change_selects_its_importers(self) -> None:
        root = repo(self.SUITE)
        base = git(root, "rev-parse", "HEAD")
        lock = root / "uv.lock"
        lock.write_text(lock.read_text().replace("6.0.2", "6.0.3"))
        self.assertEqual({"tests/test_yaml.py"}, selected(root, base, GATE_IN_QUEUE="1"))

    def test_a_base_git_cannot_diff_against_fails_the_run(self) -> None:
        done = select(repo(self.SUITE), "0" * 40)
        self.assertEqual((1, ""), (done.returncode, done.stdout))
        self.assertIn("git can't diff against", done.stderr)


class RulesTest(unittest.TestCase):
    def test_with_no_testpaths_the_root_is_the_project_root(self) -> None:
        root = repo({"pyproject.toml": "[project]\nname = 'x'\n"})
        self.assertEqual(["."], rules(root)["roots"])

    def test_the_policy_and_pyproject_set_the_rules(self) -> None:
        root = repo({
            ".gatekeeper.yml": policy("  build_inputs:\n    - app.cfg\n  non_product:\n    - notes/*\n"),
            "pyproject.toml": '[tool.affected_tests]\ntest_roots = ["checks"]\nsweeps = ["checks/test_s.py"]\n',
            "checks/test_s.py": TEST,
        })
        found = rules(root)
        self.assertEqual(["checks"], found["roots"])
        self.assertEqual(["app.cfg"], found["build_inputs"])
        self.assertEqual(["docs/*", "*CHANGELOG.md", ".agents/*", ".claude/*", "notes/*"], found["non_product"])
        self.assertEqual(["checks/test_s.py"], found["sweeps"])

    def test_an_empty_build_inputs_list_means_none_not_the_defaults(self) -> None:
        root = repo({".gatekeeper.yml": policy("  build_inputs: []\n"), "pyproject.toml": ""})
        self.assertEqual([], rules(root)["build_inputs"])

    def test_a_rule_the_selector_does_not_know_or_of_the_wrong_type_is_refused(self) -> None:
        for files, said in (
            ({"pyproject.toml": '[tool.affected_tests]\ndoc_tests = ["x"]\n'}, "has no key `doc_tests`"),
            ({"pyproject.toml": '[tool.affected_tests]\nsweeps = "tests/test_s.py"\n'}, "`sweeps` must be a list"),
            ({".gatekeeper.yml": policy("  non_product: notes/*\n")}, "`non_product` must be a list"),
            ({".gatekeeper.yml": policy("  build_inputs_in_queue: flor\n")}, "must be floor or full"),
        ):
            with self.subTest(said=said):
                root = repo(files)
                done = select(root, change(root, "app.py"))
                self.assertNotEqual(0, done.returncode)
                self.assertIn(said, done.stderr)
                self.assertEqual("", done.stdout)


class OldestPythonTest(unittest.TestCase):
    """The selector runs on Python 3.10, the oldest a project's pytest 9 supports: the TOML rules come through tomli
    and the anchored-glob match uses no newer builtin."""

    def test_the_selector_reads_its_rules_and_selects_on_python_3_10(self) -> None:
        version = subprocess.run([*OLDEST, "-c", "import sys; print(sys.version_info[:2])"], env=clean_env(),
                                 capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual("(3, 10)", version)
        root = repo({
            ".gatekeeper.yml": policy("  non_product:\n    - /*.txt\n"),
            "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n\n[tool.affected_tests]\n'
                              'sweeps = ["tests/test_sweep.py"]\n',
            "app.py": "", "tests/test_app.py": "import app\n", "tests/test_sweep.py": TEST,
        })
        done = select(root, change(root, "NOTES.txt"), OLDEST)
        self.assertEqual((0, ""), (done.returncode, done.stdout), done.stderr)
        self.assertIn("0 selected: non-product", done.stderr)
        self.assertEqual({"tests/test_app.py", "tests/test_sweep.py"}, selected(root, change(root, "app.py"), OLDEST))


def render_fresh() -> Path:
    """A Python project rendered from this checkout's HEAD (`copier copy --vcs-ref HEAD`), the way a new project is
    made, with the template's tests plus a few of its own, committed once on `main`. The lints `test:affected` runs
    first are stubbed in mise.local.toml: they need every lint tool installed, and CI's generate job runs them on a
    rendered project already."""
    project = scratch("selector-project-") / "project"
    subprocess.run(["copier", "copy", "--trust", "--defaults", "--skip-tasks", "--vcs-ref", "HEAD",
                    "--data", "project_name=selector-check", "--data", "project_type=software/python",
                    str(ROOT), str(project)], check=True, capture_output=True, text=True)
    write(project, {
        "mise.local.toml": '[tasks."check:lint"]\nrun = "echo lints stubbed"\n',
        "tests/my unit/conftest.py": "",
        "tests/my unit/test_unit.py": TEST,
        # fails whenever it runs with TRIPWIRE=1: a run that should run no test shows it did
        "tests/test_tripwire.py": 'import os\n\n\ndef test_tripwire():\n    assert os.environ.get("TRIPWIRE") != "1"\n',
    })
    git(project, "init", "-q", "-b", "main")
    subprocess.run(["uv", "lock", "-q"], cwd=project, check=True, capture_output=True, text=True)
    git(project, "add", "-A")
    git(project, "commit", "--no-verify", "-qm", "chore: generated")
    return project


@unittest.skipUnless(shutil.which("mise") and shutil.which("copier"), "needs mise and copier")
class RenderedProjectTest(unittest.TestCase):
    """`mise run test:affected` in a freshly rendered Python project, against GATE_BASE as the gatekeeper runs it."""

    project: Path
    base: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.project = render_fresh()
        cls.base = git(cls.project, "rev-parse", "HEAD")

    def setUp(self) -> None:
        git(self.project, "checkout", "-q", "-f", "-B", f"work-{self._testMethodName}", self.base)
        git(self.project, "clean", "-fdq")  # untracked files one test leaves (ignored ones, .venv, stay)
        subprocess.run([*GIT, "update-ref", "-d", "refs/remotes/origin/main"], cwd=self.project, check=False)

    def affected(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["mise", "run", "--skip-tools", "test:affected"], cwd=self.project,
                              env=clean_env(MISE_TRUSTED_CONFIG_PATHS=str(self.project), NO_COLOR="1", **env),
                              capture_output=True, text=True, check=False)

    def ran(self, done: subprocess.CompletedProcess[str]) -> set[str]:
        """The test files pytest's progress lines (`tests/test_x.py .F  [ 50%]`) name in the task's output."""
        return set(re.findall(r"^(tests/.+?\.py) [.FEsxX]+ +\[", done.stdout, re.MULTILINE))

    def test_a_conftest_only_change_runs_the_tests_of_that_conftests_directory(self) -> None:
        change(self.project, "tests/my unit/conftest.py")
        done = self.affected(GATE_BASE=self.base)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIn("tests/my unit/conftest.py: test setup: the 1 test files under tests/my unit", done.stderr)
        self.assertEqual({"tests/my unit/test_unit.py"}, self.ran(done))

    def test_a_lockfile_change_runs_the_whole_suite(self) -> None:
        change(self.project, "uv.lock")
        done = self.affected(GATE_BASE=self.base)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIn("uv.lock: a build input, which every test reads: the whole suite", done.stderr)
        self.assertEqual({"tests/test_smoke.py", "tests/my unit/test_unit.py", "tests/test_tripwire.py"},
                         self.ran(done))

    def test_an_empty_selection_runs_no_test(self) -> None:
        change(self.project, "docs/notes.md")
        done = self.affected(GATE_BASE=self.base, TRIPWIRE="1")
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIn("0 selected: non-product", done.stderr)
        self.assertIn("test:affected: no test selected", done.stdout)
        self.assertNotIn("test session starts", done.stdout)

    def test_without_a_base_git_can_resolve_every_test_runs(self) -> None:
        change(self.project, "docs/notes.md")
        everything = {"tests/test_smoke.py", "tests/my unit/test_unit.py", "tests/test_tripwire.py"}
        # the old tip of a rewritten branch: a commit that shares no history with HEAD
        rewritten = git(self.project, "commit-tree", "HEAD^{tree}", "-m", "old")
        # no GATE_BASE and no origin/main yet; a base that is no commit; a base with no merge base
        for env in ({}, {"GATE_BASE": "0" * 40}, {"GATE_BASE": rewritten}):
            with self.subTest(**env):
                done = self.affected(**env)
                self.assertEqual(0, done.returncode, done.stdout + done.stderr)
                self.assertNotIn("affected-tests:", done.stderr)  # the selector never ran
                self.assertEqual(everything, self.ran(done))

    def test_without_gate_base_an_uncommitted_edit_on_the_default_branch_runs_its_tests(self) -> None:
        # a developer's run: HEAD is origin/main and the change is not committed yet
        git(self.project, "update-ref", "refs/remotes/origin/main", self.base)
        write(self.project, {"tests/my unit/test_unit.py": "def test_x():\n    raise AssertionError\n",
                             "tests/test_new.py": TEST})
        done = self.affected()
        self.assertEqual(1, done.returncode, done.stdout + done.stderr)  # the edited test fails
        self.assertEqual({"tests/my unit/test_unit.py", "tests/test_new.py"}, self.ran(done))
        self.assertNotIn("no test selected", done.stdout)

    def test_a_rendered_project_with_no_rules_gets_the_defaults(self) -> None:
        found = rules(self.project, self.project / "scripts")
        self.assertEqual(["tests"], found["roots"])  # pyproject's testpaths
        self.assertEqual(["pyproject.toml", "uv.lock", "conftest.py"], found["build_inputs"])
        self.assertEqual(["docs/*", "*CHANGELOG.md", ".agents/*", ".claude/*"], found["non_product"])
        self.assertEqual([], found["sweeps"])
        self.assertFalse(found["in_venv"])


if __name__ == "__main__":
    unittest.main()
