"""#184: seeds, the files a repo rewrites wholesale, are written once when missing and then left alone on copy and on
update; every other file merges; the side files a seed includes (ruff's base, the merge checks) stay the template's."""

from __future__ import annotations

import functools
import importlib.util
import shutil
import subprocess
import sys
import tomllib
import unittest
from collections.abc import Callable
from pathlib import Path

import yaml

from tests.test_adopt_merge import TASKS_ENV
from tests.test_agent_layer_generation import ROOT, render, retag_template, template_from_tag, template_repo
from tests.test_loop_switch import GIT, IGNORE, files, publish, scratch

OWN = b"our own pull request template\n"
CANONICAL = ".github/PULL_REQUEST_TEMPLATE.md"
EDIT = {"README.md": ("# ", "# New "), "templates/_base/_pull_request_template.md": ("## Summary\n", "## Summary\n<!-- changed in v1.0.1 -->\n")}

LEAF = "templates/software/python"
MARK = "changed in v1.0.1"
# rule 2's seeds in the software/python leaf: the repo's own text, and the leaf file v1.0.1 changes so an update would reach it
SEEDS = {
    "README.md": ("# Our product\n", "README.md.jinja"),
    "LICENSE": ("Our licence.\n", "LICENSE.jinja"),
    ".env.example": ("OUR_KEY=\n", ".env.example.jinja"),
    "docs/adr/0001-record-architecture-decisions.md": ("# 1. Our first decision\n", "docs/adr/0001-record-architecture-decisions.md.jinja"),
    CANONICAL: (OWN.decode(), ".github/PULL_REQUEST_TEMPLATE.md.jinja"),
    ".github/workflows/ci.yml": ("name: Our CI\non: push\njobs: {}\n", ".github/workflows/ci.yml.jinja"),
    ".github/check-paths.yml": ("{}\n", ".github/{% if include_mise %}check-paths.yml{% endif %}.jinja"),
    "src/own/__init__.py": ("OURS = 1\n", "src/{{ module_name }}/__init__.py.jinja"),
    "tests/test_smoke.py": ("def test_ours():\n    assert True\n", "tests/test_smoke.py.jinja"),
    # The repo's own pyproject.toml, reading the template's ruff rules through the one extend line.
    "pyproject.toml": ('[project]\nname = "ours"\nversion = "1.0.0"\nrequires-python = ">=3.12"\n\n'
                       '[tool.ruff]\nextend = ".config/ruff-base.toml"\n', "pyproject.toml.jinja"),
}
MISSING = ("fnox.toml", "fnox.toml.jinja")  # a seed the repo lacks: copy writes it, and the update leaves it as copy wrote it
# The other leaves' starter code (include_example): the repo's own file at the path the leaf writes, and that leaf's source.
STARTERS = {
    "software/node": {"tests/smoke.test.ts": "tests/smoke.test.ts.jinja"},
    "data/dbt": {"models/example/my_model.sql": "models/example/my_model.sql"},
    "infra/terraform": {"main.tf": "main.tf.jinja", "versions.tf": "versions.tf.jinja"},
    "apple/xcode": {"Package.swift": "Package.swift.jinja", "Sources/own/Greeting.swift": "Sources/{{ module_name }}/Greeting.swift.jinja",
                    "Tests/own_tests/GreetingTests.swift": "Tests/{{ module_name }}_tests/GreetingTests.swift.jinja",
                    # the gate script's path is an answer: a repo that named its own keeps it
                    "tools/gate.sh": "{% if include_example %}{{ gate_script }}{% endif %}.jinja"},
}
RUFF = "ruff@0.15.22"  # the template's dev dependency floor (_pyproject.toml.jinja)
# PT001 once v1.0.1's base selects PT: ruff prefers @pytest.fixture without parentheses
FIXTURE = "import pytest\n\n\n@pytest.fixture()\ndef value():\n    return 1\n"


def commit(project: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "--no-verify", "-qm", message], cwd=project, check=True)


def run_copier(project: Path, *arguments: str) -> None:
    # stdin is closed: a prompt on a file that differs fails here instead of waiting for an answer
    result = subprocess.run(["copier", *arguments], cwd=project, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    commit(project, arguments[0])


def repo(own: dict[str, str]) -> Path:
    project = scratch() / "project"
    for name, text in {"x.txt": "x\n", **own}.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(text)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    commit(project, "seed")
    return project


def adopt_then_update(own: str | None) -> dict[str, bytes]:
    """Copy the template into a repo that has `own` (or no PR template), then update to a release that edits the template's own."""
    template = template_repo(scratch(), "template", "v1.0.0")
    project = repo({own: OWN.decode()} if own else {})
    retag_template(template, "v1.0.1", EDIT)
    run_copier(project, "copy", "--defaults", "--trust", "--vcs-ref", "v1.0.0", "--data", "project_name=own",
               "--data", "project_type=software/python", "--data", "loop=false", str(template), ".")  # no --skip: the seed does the skipping
    run_copier(project, "update", "--defaults", "--trust", "--vcs-ref", "v1.0.1")
    return files(project)


class PrTemplateSeedTest(unittest.TestCase):
    def test_a_repo_with_the_canonical_file_keeps_it_through_copy_and_update(self) -> None:
        after = adopt_then_update(CANONICAL)
        self.assertEqual(OWN, after[CANONICAL])
        self.assertEqual([CANONICAL], sorted(n for n in after if n.lower().endswith("pull_request_template.md")))

    def test_a_lowercase_file_is_never_deleted_or_overwritten(self) -> None:
        # macOS: that name is the canonical file, so it is the repo's text throughout. Linux: two files; the rename in the README removes the second.
        after = adopt_then_update(".github/pull_request_template.md")
        self.assertEqual(OWN, after[".github/pull_request_template.md"])

    def test_a_repo_with_none_gets_the_template_once_and_an_update_leaves_it_alone(self) -> None:
        after = adopt_then_update(None)
        self.assertIn(b"## Summary", after[CANONICAL])
        self.assertNotIn(b"changed in v1.0.1", after[CANONICAL])


class SeedTest(unittest.TestCase):
    """One adoption of the software/python leaf, with the starter code on, then an update that changes every seed's source."""

    @classmethod
    def setUpClass(cls) -> None:
        template = template_repo(scratch(), "template", "v1.0.0")
        cls.project = project = repo({name: text for name, (text, _) in SEEDS.items()})
        run_copier(project, "copy", "--defaults", "--trust", "--skip-tasks", "--vcs-ref", "v1.0.0", "--data", "project_name=own",
                   "--data", "project_type=software/python", "--data", "loop=false", "--data", "license=MIT", str(template), ".")
        cls.copied = files(project)
        with (project / ".gitignore").open("a") as gitignore:  # a merge file: the repo adds a line
            gitignore.write("our-own-ignore/\n")
        (project / "tests/test_fixture.py").write_text(FIXTURE)
        commit(project, "our edits")
        for source in [source for _, source in SEEDS.values()] + [MISSING[1]]:
            with (template / LEAF / source).open("a") as leaf:
                leaf.write(f"# {MARK}\n")
        for side in (".gitignore.jinja", ".github/workflows/{% if include_mise %}loop-checks.yml{% endif %}.jinja"):
            with (template / LEAF / side).open("a") as leaf:
                leaf.write(f"# {MARK}\n")
        retag_template(template, "v1.0.1", {"templates/_lang/python/_ruff_base.toml": ('"SIM"]', '"SIM", "PT"]')})
        run_copier(project, "update", "--defaults", "--trust", "--skip-tasks", "--vcs-ref", "v1.0.1")
        cls.updated = files(project)

    def test_every_seed_the_repo_has_is_byte_identical_after_copy_and_after_update(self) -> None:
        for name, (text, _) in SEEDS.items():
            with self.subTest(seed=name):
                self.assertEqual(text.encode(), self.copied[name])
                self.assertEqual(text.encode(), self.updated[name])
        # the starter code is a seed too: the repo had its own tests/test_smoke.py, and src/own stays beside the starter module
        self.assertIn("src/own/__init__.py", self.updated)

    def test_a_missing_seed_is_written_by_copy_and_left_alone_by_the_update(self) -> None:
        self.assertIn(MISSING[0], self.copied)
        self.assertEqual(self.copied[MISSING[0]], self.updated[MISSING[0]])  # v1.0.1 changed its source

    def test_a_merge_file_keeps_the_repos_line_and_gets_the_templates_change(self) -> None:
        gitignore = self.updated[".gitignore"].decode()
        self.assertIn("our-own-ignore/\n", gitignore)
        self.assertIn(MARK, gitignore)

    def test_the_side_files_get_the_update_while_the_seeds_that_include_them_stay(self) -> None:
        self.assertIn(MARK, self.updated[".github/workflows/loop-checks.yml"].decode())
        self.assertIn('"PT"', self.updated[".config/ruff-base.toml"].decode())
        self.assertNotIn(b"loop-checks.yml", self.updated[".github/workflows/ci.yml"])  # the repo's own CI, untouched

    def test_the_repos_own_pyproject_lints_with_the_rules_the_update_brought(self) -> None:
        # rule 2's ruff run: the seed did not change, and ruff now reports the rule the side file added
        result = subprocess.run(["uv", "tool", "run", RUFF, "check", "--no-cache", "--output-format", "concise", "."],
                                cwd=self.project, capture_output=True, text=True)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertEqual(["tests/test_fixture.py PT001"], [f"{line.split(':')[0]} {line.split(': ')[1].split()[0]}"
                                                          for line in result.stdout.splitlines() if ": PT" in line])

    def test_a_fresh_render_reads_ruff_from_the_side_file(self) -> None:
        pyproject = (Path(__file__).resolve().parents[1] / "templates/_lang/python/_pyproject.toml.jinja").read_text()
        self.assertIn('[tool.ruff]\n# The lint rules are the template\'s, kept current in .config/ruff-base.toml; a setting here wins over it.\n'
                      'extend = ".config/ruff-base.toml"\n', pyproject)
        self.assertNotIn("select", pyproject)
        base = tomllib.loads(self.copied[".config/ruff-base.toml"].decode())
        self.assertEqual(["E", "F", "I", "W", "B", "UP", "C4", "SIM"], base["lint"]["select"])
        self.assertNotIn("target-version", base)  # ruff reads pyproject.toml's requires-python
        self.assertEqual({"../tests/*": ["B018"]}, base["lint"]["per-file-ignores"])  # relative to .config/


class StarterSeedTest(unittest.TestCase):
    def test_each_leafs_starter_code_the_repo_has_is_byte_identical_after_copy_and_after_update(self) -> None:
        template = template_repo(scratch(), "template", "v1.0.0")
        for project_type, leaf in STARTERS.items():
            for source in leaf.values():
                with (template / "templates" / project_type / source).open("a") as file:
                    file.write(f"// {MARK}\n")
        retag_template(template, "v1.0.1", {})
        for project_type, leaf in STARTERS.items():
            with self.subTest(project_type=project_type):
                own = {name: f"// our {name}\n" for name in leaf}
                project = repo(own)
                run_copier(project, "copy", "--defaults", "--trust", "--skip-tasks", "--vcs-ref", "v1.0.0", "--data", "project_name=own",
                           "--data", f"project_type={project_type}", "--data", "loop=false", "--data", "gate_script=tools/gate.sh",
                           str(template), ".")
                for step in ("copy", "update"):
                    if step == "update":
                        run_copier(project, "update", "--defaults", "--trust", "--skip-tasks", "--vcs-ref", "v1.0.1")
                    self.assertEqual(own, {name: (project / name).read_text() for name in own}, step)

    @staticmethod
    @functools.cache
    def committed_starter_project(project_type: str = "software/python") -> Path:
        """A project copied with the starter code on and committed, then one starter file edited and committed (#265:
        kzarzycki/flowbench#199). The update re-renders the same tag with other answers."""
        template = template_repo(scratch(), "template", "v1.0.0")
        project = repo({})
        run_copier(project, "copy", "--defaults", "--trust", "--skip-tasks", "--vcs-ref", "v1.0.0", "--data", "project_name=own",
                   "--data", f"project_type={project_type}", "--data", "loop=false", "--data", "gate_script=tools/gate.sh",
                   str(template), ".")
        with (project / STARTER[project_type][0]).open("a") as file:
            file.write("// ours\n")
        commit(project, "our edit of the starter code")
        return project

    def updated_with(self, *answers: str, project_type: str = "software/python") -> tuple[Path, str]:
        """A copy of the committed starter project, updated with its tasks and `answers` (`key=value`); its output."""
        project = scratch() / "project"
        shutil.copytree(self.committed_starter_project(project_type), project, symlinks=True)
        data = [argument for answer in answers for argument in ("--data", answer)]
        return project, copier_with_tasks(project, *update_args("v1.0.0"), *data)

    def test_answering_no_example_on_update_keeps_the_committed_starter_code(self) -> None:
        for project_type, starter in STARTER.items():
            project, output = self.updated_with("include_example=false", project_type=project_type)
            self.assertIs(False, yaml.safe_load((project / ".copier-answers.yml").read_text())["include_example"])
            for name in starter:  # the first edited, the others as the template wrote them
                with self.subTest(project_type=project_type, name=name):
                    self.assertEqual(head(project, name), (project / name).read_bytes())
            # copier's scratch render of the new template has no starter code: post-gen there makes no repo and no
            # commit, so the update's output has no first commit's lint run in it
            self.assertNotIn("git initialised (branch", output)
            self.assertNotIn("initial commit created", output)
            self.assertEqual(1, output.count("✓ Project ready."), output)  # the project's own run only

    def test_an_update_never_deletes_a_seed_the_project_committed(self) -> None:
        # the question's help: "the repo's own workflows stay as they are"
        project, _ = self.updated_with("include_ci=false")
        for name in (".github/workflows/ci.yml", ".github/check-paths.yml"):
            with self.subTest(name=name):
                self.assertEqual(head(project, name), (project / name).read_bytes())
        self.assertEqual("", subprocess.run(["git", "status", "--porcelain", "--", ".github/workflows/ci.yml", "src", "tests"],
                                            cwd=project, check=True, capture_output=True, text=True).stdout)


# The starter files include_example writes, the first one edited by the project. The apple leaf's gate script sits at
# the path the project answered, which the seed pattern fills in from the answers.
STARTER = {"software/python": ("src/own/__init__.py", "tests/test_smoke.py"),
           "apple/xcode": ("Package.swift", "Sources/own/Greeting.swift", "tools/gate.sh")}


def head(project: Path, name: str) -> bytes:
    return subprocess.run(["git", "show", f"HEAD:{name}"], cwd=project, check=True, capture_output=True).stdout


# The template's v0.3.1 tag, which kzarzycki/blueprints#7, kzarzycki/flowbench#199 and kzarzycki/agent-browser-plugin-1password#39
# updated from (#265): its python ci.yml has one job, `build`, running `pipx run pre-commit run --all-files`.
V031 = "v0.3.1"


@functools.cache
def v031_template() -> Path:
    """A template repo whose v0.3.1 tag is that release and whose v0.21.0 tag is this tree."""
    try:
        return template_from_tag(scratch() / "template", V031, "v0.21.0")
    except subprocess.CalledProcessError:
        raise unittest.SkipTest(f"{V031} is not in this clone's history (a shallow checkout)") from None


def v031_project(project_type: str, edit: Callable[[Path], None] | None = None) -> Path:
    """A project rendered at v0.3.1, `edit`ed and committed: a git repository copier update can take to this tree."""
    project = scratch() / "project"
    subprocess.run(["copier", "copy", "--trust", "--defaults", "--skip-tasks", "--vcs-ref", V031, "-d", "project_name=old",
                    "-d", f"project_type={project_type}", str(v031_template()), str(project)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    if edit:
        edit(project)
    commit(project, f"generated from {V031}")
    return project


def update_to_this_tree(project: Path) -> subprocess.CompletedProcess[str]:
    """copier update to this tree with its tasks, as a project runs it."""
    return subprocess.run(["copier", "update", "--trust", "--defaults", "--vcs-ref", "v0.21.0"], cwd=project, env=TASKS_ENV,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)


class MiseMergeTest(unittest.TestCase):
    """#265: the update's merge can set a mise.toml key or table twice with no conflict marker (kzarzycki/blueprints#7):
    the update stops, naming each, and leaves both lines for the owner to choose from."""

    def test_a_tool_pinned_twice_by_the_merge_stops_the_update_naming_the_keys(self) -> None:
        # The project's own pins after the last line of [tools]; the template pins both now (uv installs
        # the pipx: tools), at other lines. gitleaks' two lines are the same: it stops all the same. Each [[entry]] of
        # an array of tables, and a line inside a task's run string, sets nothing twice.
        own = 'uv = "0.10.0"\ngitleaks = "8.30.1"\n'
        entries = '[[ours]]\nname = "a"\n\n[[ours]]\nname = "b"\n\n'

        def pin(project: Path) -> None:
            mise = project / "mise.toml"
            self.assertIn('fnox = "1.30.0"\n\n', mise.read_text())
            mise.write_text(mise.read_text().replace('fnox = "1.30.0"\n', f'fnox = "1.30.0"\n{own}', 1)
                            .replace("\n# Launcher tasks", f"\n{entries}# Launcher tasks", 1))

        project = v031_project("authoring/content", pin)
        result = update_to_this_tree(project)
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        message = [line for line in result.stderr.splitlines() if line.startswith("_post_merge.py: mise.toml")]
        self.assertEqual(1, len(message), result.stderr)
        self.assertTrue(message[0].startswith("_post_merge.py: mise.toml is not valid TOML: Cannot overwrite a value"), message)
        self.assertIn("; the merge set these twice: [tools] sets uv twice; [tools] sets gitleaks twice. Keep one of each",
                      message[0])
        lines = (project / "mise.toml").read_text().splitlines()
        self.assertIn('uv = "0.10.0"', lines)  # the project's
        self.assertEqual(1, sum(line.startswith('uv = "0.11.29"') for line in lines))  # the template's
        self.assertEqual(2, lines.count('gitleaks = "8.30.1"'))

    def test_a_table_declared_twice_by_the_merge_stops_the_update_naming_it(self) -> None:
        # Between v0.3.1's own tasks, where the merge leaves no conflict marker (at the end of the file it would: a file
        # with markers is the owner's to resolve, and mise fails on it loudly).
        def declare(project: Path) -> None:
            mise = project / "mise.toml"
            self.assertIn("\n# Launcher tasks", mise.read_text())
            mise.write_text(mise.read_text().replace("\n# Launcher tasks", '\n[tasks."lint:pack-lock"]\nrun = "echo our own check"\n\n'
                                                     "# Launcher tasks", 1))

        project = v031_project("authoring/content", declare)
        result = update_to_this_tree(project)
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('_post_merge.py: mise.toml is not valid TOML: ', result.stderr)
        self.assertIn('; the merge set these twice: table [tasks."lint:pack-lock"] is declared twice. Keep', result.stderr)
        text = (project / "mise.toml").read_text()
        self.assertNotIn("<<<<<<<", text)
        self.assertEqual(2, text.count('[tasks."lint:pack-lock"]\n'))
        self.assertIn('run = "echo our own check"', text)

    def test_a_key_or_table_set_twice_is_named_however_toml_writes_it(self) -> None:
        # The project's pin quoted, an inline table, after a comment holding a triple quote; its table in single quotes,
        # with a script whose docstring holds lines that read like keys; a multi-line value set twice; a table header
        # naming a key its table set; a quoted key holding `=`; and keys set twice in an array entry and in tables declared
        # twice. TOML reads the file, so the names are TOML's.
        def write_differently(project: Path) -> None:
            mise = project / "mise.toml"
            pin = '# our pins: """ see below\n"uv" = { version = "0.10.0" }\n'
            text = mise.read_text().replace('fnox = "1.30.0"\n', f'fnox = "1.30.0"\n{pin}', 1)
            script = "[tasks.'lint:pack-lock']\nrun = '''\npython3 - <<'EOF'\n\"\"\"Our check.\nx = 1\nx = 2\n\"\"\"\nEOF\n'''\n"
            script += 'description = "ours"\ndescription = "still ours"\n\n'
            script += '[tasks.ours]\nrun = """\necho one\n"""\nrun = """\necho two\n"""\n"a=b" = 1\n"a=b" = 2\n\n'
            script += '[tasks.mine]\nrun = "echo mine"\n\n[tasks.mine.run]\nwait = 1\nwait = 2\n\n'
            script += '[[ours]]\nname = "a"\nname = "b"\n\n'
            mise.write_text(text.replace("\n# Launcher tasks", f"\n{script}# Launcher tasks", 1))

        project = v031_project("authoring/content", write_differently)
        result = update_to_this_tree(project)
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        message = [line for line in result.stderr.splitlines() if line.startswith("_post_merge.py: mise.toml")]
        self.assertEqual(1, len(message), result.stderr)
        named = message[0].split("; the merge set these twice: ")[1].split(". Keep one of each")[0].split("; ")
        self.assertEqual(['[ours] sets name twice', '[tasks."lint:pack-lock"] sets description twice',
                          '[tasks.mine.run] sets wait twice', '[tasks.mine] sets run twice', '[tasks.ours] sets "a=b" twice',
                          '[tasks.ours] sets run twice',
                          '[tools] sets uv twice', 'table [tasks."lint:pack-lock"] is declared twice'], sorted(named))

    def test_a_file_with_conflict_markers_is_left_to_the_owner(self) -> None:
        # The same table at the end of the file, where the template adds its own last tasks: the merge marks a conflict,
        # which the owner resolves (mise fails on the markers loudly), so the update goes on and leaves the file as it is.
        def declare(project: Path) -> None:
            with (project / "mise.toml").open("a") as mise:
                mise.write('\n[tasks."lint:pack-lock"]\nrun = "echo our own check"\n')

        project = v031_project("authoring/content", declare)
        result = update_to_this_tree(project)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn("_post_merge.py: ", result.stderr)
        self.assertIn("<<<<<<< before updating\n", (project / "mise.toml").read_text())

    def test_a_toml_file_the_merge_leaves_unparsable_stops_the_update_with_the_parsers_message(self) -> None:
        # No key set twice: a value of the project's that TOML can't read, in the file the update changes.
        def break_it(project: Path) -> None:
            mise = project / "mise.toml"
            mise.write_text(mise.read_text().replace("\n# Launcher tasks", '\n[tasks.ours]\nrun = echo ours\n\n# Launcher tasks', 1))

        project = v031_project("authoring/content", break_it)
        result = update_to_this_tree(project)
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("_post_merge.py: mise.toml is not valid TOML: Invalid value (at line ", result.stderr)
        self.assertNotIn("set these twice", result.stderr)
        self.assertIn("run = echo ours\n", (project / "mise.toml").read_text())


class RuffSideFileTest(unittest.TestCase):
    """Every leaf with a python pyproject.toml reads ruff's rules from the side file, so a rule the template adds there
    reaches the project (#184)."""

    def test_every_python_leaf_reads_its_rules_from_the_side_file(self) -> None:
        for project_type, answers in (("software/python", {}), ("ai/mcp", {"language": "python"})):
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                pyproject = tomllib.loads((project / "pyproject.toml").read_text())
                self.assertEqual({"extend": ".config/ruff-base.toml"}, pyproject["tool"]["ruff"])
                side = project / ".config/ruff-base.toml"
                side.write_text(side.read_text().replace('"SIM"]', '"SIM", "PT"]'))
                (project / "tests/test_fixture.py").write_text(FIXTURE)
                result = subprocess.run(["uv", "tool", "run", RUFF, "check", "--no-cache", "--output-format", "concise",
                                         "tests/test_fixture.py"], cwd=project, capture_output=True, text=True)
                self.assertIn("PT001", result.stdout, result.stdout + result.stderr)

    def test_a_node_mcp_project_gets_no_ruff_side_file_and_no_empty_folder(self) -> None:
        project = render("ai/mcp", language="node")
        self.assertFalse((project / ".config").exists())


ADR_SEED = "docs/adr/0001-record-architecture-decisions.md"
OWN_ADR = {"docs/adr/0001-use-postgres.md": "# 1. Use Postgres\n"}
# v1.0.1 rewrites the seed's text, so an update has a change to bring into it.
ADR_EDIT = {"templates/_base/_adr_0001.md": ("# 1. Record architecture decisions\n", "# 1. Record architecture decisions\n<!-- v1.0.1 -->\n")}


def adrs(project: Path) -> dict[str, str]:
    return {str(path.relative_to(project)): path.read_text() for path in sorted((project / "docs/adr").rglob("*.md"))}


def copier_with_tasks(cwd: Path, *arguments: str) -> str:
    """copier with post-gen running, as a project runs it; its output."""
    result = subprocess.run(["copier", *arguments], cwd=cwd, env=TASKS_ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout + result.stderr


def copy_args(template: Path, destination: str = ".", tag: str = "v1.0.0") -> tuple[str, ...]:
    # include_mise=false: no apm.yml, so post-gen reads no pack tags from the network
    return ("copy", "--defaults", "--trust", "--vcs-ref", tag, "--data", "project_name=own", "--data", "project_type=software/python",
            "--data", "include_mise=false", str(template), destination)


def update_args(tag: str = "v1.0.1") -> tuple[str, ...]:
    return ("update", "--defaults", "--trust", "--vcs-ref", tag)


class AdrSeedTest(unittest.TestCase):
    """#210: the ADR seed is the first record of a project that has none. A repo that keeps its own ADRs gets no second
    0001, on copy and at every update after it; a fresh project still starts with the seed."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.template = template_repo(scratch(), "template", "v1.0.0")
        retag_template(cls.template, "v1.0.1", ADR_EDIT)
        retag_template(cls.template, "v1.0.2", {"README.md": ("# ", "# New ")})  # the seed's text as v1.0.1 left it

    def test_adopting_into_a_repo_with_its_own_adrs_leaves_the_folder_as_it_was(self) -> None:
        # MADR numbers its first record 0000, so any NNNN counts as the repo's own, and so does one in a subfolder
        for own in (OWN_ADR, {"docs/adr/0000-use-markdown-architectural-decision-records.md": "# Use MADR\n"},
                    {"docs/adr/backend/0001-use-postgres.md": "# 1. Use Postgres\n"}):
            with self.subTest(own=list(own)):
                project = repo(own)
                copier_with_tasks(project, *copy_args(self.template))
                self.assertEqual(own, adrs(project))

    def test_an_update_does_not_add_the_seed_to_an_adopted_repo(self) -> None:
        # The README's adoption renders with --skip-tasks, so the repo drops the seed by hand; copier writes a missing
        # seed again at every update, and post-gen takes it out.
        project = repo(OWN_ADR)
        run_copier(project, "copy", *copy_args(self.template)[1:], "--skip-tasks")
        subprocess.run(["git", "rm", "-q", ADR_SEED], cwd=project, check=True)
        commit(project, "the repo keeps its own ADRs")
        copier_with_tasks(project, *update_args())
        self.assertEqual(OWN_ADR, adrs(project))

    def test_a_fresh_project_gets_the_seed_and_keeps_it_beside_the_adrs_it_adds(self) -> None:
        # The update leaves the seed's text as it was, as most do, so only the commit tells the project's seed apart.
        project = scratch() / "fresh"
        copier_with_tasks(project.parent, *copy_args(self.template, str(project), "v1.0.1"))
        source = (ROOT / "templates/_base/_adr_0001.md").read_text().replace(*ADR_EDIT["templates/_base/_adr_0001.md"])
        self.assertEqual({ADR_SEED: source}, adrs(project))
        (project / "docs/adr/0002-use-postgres.md").write_text("# 2. Use Postgres\n")
        commit(project, "our first decision")
        copier_with_tasks(project, *update_args("v1.0.2"))
        self.assertEqual([ADR_SEED, "docs/adr/0002-use-postgres.md"], list(adrs(project)))

    def test_a_repo_whose_adr_folder_holds_no_adr_gets_the_seed(self) -> None:
        # A README or a template for new records is not a decision record: the folder has no 0001 yet.
        project = repo({"docs/adr/README.md": "# Decisions\n", "docs/adr/template.md": "# NNNN. Title\n"})
        copier_with_tasks(project, *copy_args(self.template))
        self.assertEqual(["docs/adr/0001-record-architecture-decisions.md", "docs/adr/README.md", "docs/adr/template.md"],
                         list(adrs(project)))

    def test_a_file_of_the_repos_at_the_seeds_path_is_never_removed(self) -> None:
        # The repo's own text at the seed's path, not committed yet, beside another ADR: copier skips it as a seed the
        # repo has, and post-gen leaves it, since only the template's own text is the seed.
        project = repo({})
        own = {ADR_SEED: "# 1. Our own first record\n", "docs/adr/0002-use-postgres.md": "# 2. Use Postgres\n"}
        for name, text in own.items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(text)
        copier_with_tasks(project, *copy_args(self.template))
        self.assertEqual(own, adrs(project))


# The template at v0.15.0-dev.4, the last tag whose ci.yml ran the merge checks itself; since v0.15.0-dev.1 its jobs
# differ from loop-checks.yml's only in comments.
OLD_CI = "b24689deaf0c9e363fb5cb8274145346c429f9ca"
OWN_JOB = "\n  own:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    permissions: {}\n    steps:\n      - run: mise run own\n"


def caller(project: Path) -> str:
    return subprocess.run([sys.executable, str(ROOT / "_ci_caller.py"), str(ROOT / "templates/_base/_ci_loop_job.yml")],
                          cwd=project, check=True, capture_output=True, text=True).stdout


class CiCallerTest(unittest.TestCase):
    """A project whose ci.yml the template wrote before loop-checks.yml: post-gen's _ci_caller.py moves its jobs into the
    job `loop` only when nothing of the repo's would be lost or broken, and else leaves ci.yml with a note (#184)."""

    @classmethod
    def setUpClass(cls) -> None:
        old = scratch() / "old"
        old.mkdir()
        try:
            archive = subprocess.run(["git", "archive", OLD_CI], cwd=ROOT, check=True, capture_output=True).stdout
        except subprocess.CalledProcessError:
            raise unittest.SkipTest(f"{OLD_CI[:7]} is not in this clone's history (a shallow checkout)")
        subprocess.run(["tar", "x", "-C", str(old)], input=archive, check=True)
        cls.template = template = publish(old, old.parent / "template", "v0.15.0-dev.4")
        cls.project = project = old.parent / "project"
        run = lambda *args, cwd: subprocess.run(["copier", *args], cwd=cwd, check=True, capture_output=True, text=True)
        run("copy", "--trust", "--defaults", "--skip-tasks", "-d", "project_name=caller", "-d", "project_type=software/python",
            str(template), str(project), cwd=None)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        ci = project / ".github/workflows/ci.yml"
        cls.old = ci.read_text() + OWN_JOB  # the repo's own job, beside the template's
        ci.write_text(cls.old)
        commit(project, "generated from v0.15.0-dev.4, with a job of our own")
        for entry in template.iterdir():
            if entry.name != ".git":
                shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
        shutil.copytree(ROOT, template, ignore=IGNORE, dirs_exist_ok=True)
        subprocess.run(["git", "add", "-A"], cwd=template, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "this tree"], cwd=template, check=True)
        subprocess.run(["git", "tag", "v0.15.0-dev.5"], cwd=template, check=True)

    def updated(self, edit: tuple[str, str] | None = None) -> Path:
        """A copy of the project with `edit` (old, new: a replacement in ci.yml) committed, updated with --skip-tasks: ci.yml as it was."""
        project = scratch() / "project"
        shutil.copytree(self.project, project, symlinks=True)
        ci = project / ".github/workflows/ci.yml"
        if edit:
            self.assertIn(edit[0], ci.read_text())
            ci.write_text(ci.read_text().replace(edit[0], edit[1], 1))
            commit(project, "our edit")
        subprocess.run(["copier", "update", "--trust", "--defaults", "--skip-tasks"], cwd=project, check=True, capture_output=True)
        self.assertTrue((project / ".github/workflows/loop-checks.yml").exists())
        return project

    def test_an_update_with_its_tasks_moves_the_old_jobs_into_the_job_loop(self) -> None:
        # The path every existing project takes: post-gen runs the caller.
        project = scratch() / "project"
        shutil.copytree(self.project, project, symlinks=True)
        self.assertIn("became the job `loop`", copier_with_tasks(project, "update", "--trust", "--defaults"))
        moved = (project / ".github/workflows/ci.yml").read_text()
        workflow = yaml.safe_load(moved)
        self.assertEqual(["loop", "own"], list(workflow["jobs"]))
        self.assertEqual("./.github/workflows/loop-checks.yml", workflow["jobs"]["loop"]["uses"])
        # the header is the repo's, but for the `edited` type a PR title fix needs (#420)
        types = "    types: [opened, synchronize, reopened, ready_for_review]\n"
        header = self.old[:self.old.index("jobs:\n")]
        self.assertIn(types, header)
        self.assertEqual(header.replace(types, types.replace("review]", "review, edited]")), moved[:moved.index("jobs:\n")])
        self.assertTrue(moved.endswith(OWN_JOB))
        self.assertEqual("", caller(project))  # once moved, a later update leaves it alone
        self.assertEqual(moved, (project / ".github/workflows/ci.yml").read_text())

    def test_a_types_line_the_repo_changed_is_left_as_it_is(self) -> None:
        project = self.updated(("ready_for_review]\n", "ready_for_review, labeled]\n"))
        self.assertNotIn("edited", caller(project))
        self.assertIn("ready_for_review, labeled]\n", (project / ".github/workflows/ci.yml").read_text())

    def test_an_action_version_renovate_moved_still_counts_as_the_templates(self) -> None:
        project = self.updated(("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
                                "actions/checkout@0000000000000000000000000000000000000000 # v7.0.2"))
        self.assertIn("became the job `loop`", caller(project))
        self.assertEqual(["loop", "own"], list(yaml.safe_load((project / ".github/workflows/ci.yml").read_text())["jobs"]))

    def test_an_edit_inside_the_old_jobs_keeps_ci_yml_as_it_is(self) -> None:
        # A tuned timeout is the repo's: moving the jobs would drop it without a word.
        project = self.updated(("    timeout-minutes: 45\n", "    timeout-minutes: 60\n"))
        before = (project / ".github/workflows/ci.yml").read_text()
        self.assertIn("are not the template's", caller(project))
        self.assertEqual(before, (project / ".github/workflows/ci.yml").read_text())

    def test_only_a_cache_line_beside_install_false_is_left_out_of_the_comparison(self) -> None:
        spec = importlib.util.spec_from_file_location("_ci_caller", ROOT / "_ci_caller.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        light = ["        with:", "          install: false"]
        self.assertEqual(light, module.code([light[0], "          cache: false", light[1]]))
        full = ["        with:", "          cache: false"]  # a full job's own setting is the repo's
        self.assertEqual(full, module.code(full))

    def test_only_a_grant_of_exactly_contents_read_is_left_out_of_the_comparison(self) -> None:
        spec = importlib.util.spec_from_file_location("_ci_caller", ROOT / "_ci_caller.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        job = ["  lint:", "    runs-on: ubuntu-latest"]
        self.assertEqual(job, module.code(["  lint:", "    permissions:", "      contents: read # why", "    runs-on: ubuntu-latest"]))
        self.assertEqual(job, module.code(["  lint:", "    runs-on: ubuntu-latest", "    permissions:", "      contents: read"]))
        for grant in (["      contents: write"], ["      actions: read"], ["      contents: read", "      actions: read"]):
            with self.subTest(grant=grant):
                lines = ["  lint:", "    permissions:", *grant, "    runs-on: ubuntu-latest"]
                self.assertEqual(lines, module.code(lines))
        flat = ["  lint:", "    permissions:", "    contents: read", "    runs-on: ubuntu-latest"]  # not a grant under it
        self.assertEqual(flat, module.code(flat))

    def test_a_lint_job_with_a_wider_grant_is_left_as_it_is(self) -> None:
        # Only a grant of exactly `contents: read` counts as the template's (#276): a wider one is the repo's, and the
        # move would drop it without a word.
        project = self.updated(('    timeout-minutes: 15\n    env:\n      UV_LOCKED: "1"\n      LINT_BASE:',
                                '    timeout-minutes: 15\n    permissions:\n      contents: write\n    env:\n'
                                '      UV_LOCKED: "1"\n      LINT_BASE:'))
        before = (project / ".github/workflows/ci.yml").read_text()
        self.assertEqual({"contents": "write"}, yaml.safe_load(before)["jobs"]["lint"]["permissions"])
        self.assertIn("are not the template's", caller(project))
        self.assertEqual(before, (project / ".github/workflows/ci.yml").read_text())

    def test_a_job_that_needs_the_old_jobs_keeps_ci_yml_as_it_is(self) -> None:
        # After the move, `needs: check` names a job that no longer exists, and GitHub runs nothing of ci.yml. The update
        # left ci.yml as it was, so each case edits the one updated copy.
        project = self.updated()
        ci = project / ".github/workflows/ci.yml"
        for needs in ("    needs: check\n", "    needs: [plan, check]\n", "    needs:\n      - lint\n",
                      '    needs:\n      - "check"\n', "    needs:\n      - 'lint'\n", "    needs: [\n      check,\n    ]\n",
                      "    needs: #wait\n      - check\n"):
            with self.subTest(needs=needs):
                before = self.old.replace("  own:\n    runs-on", f"  own:\n{needs}    runs-on")
                ci.write_text(before)
                self.assertIn("another job needs", caller(project))
                self.assertEqual(before, ci.read_text())

    @staticmethod
    @functools.cache
    def v031_updated() -> Path:
        """A python project rendered at v0.3.1 (one job, `build`), updated to this tree with --skip-tasks: ci.yml as it was."""
        project = v031_project("software/python")
        subprocess.run(["copier", "update", "--trust", "--defaults", "--skip-tasks", "--vcs-ref", "v0.21.0"], cwd=project,
                       check=True, capture_output=True)
        return project

    def test_a_ci_yml_without_the_old_jobs_is_told_to_add_the_job_loop(self) -> None:
        project = self.v031_updated()
        self.assertEqual(["build"], list(yaml.safe_load((project / ".github/workflows/ci.yml").read_text())["jobs"]))
        before = (project / ".github/workflows/ci.yml").read_bytes()
        note = caller(project)
        self.assertNotIn("replace its jobs plan, part, lint and check", note)
        self.assertIn("add the job `loop` from the template's templates/_base/_ci_loop_job.yml beside its own jobs", note)
        self.assertIn("rerun mise run setup:github", note)
        self.assertEqual(before, (project / ".github/workflows/ci.yml").read_bytes())  # a seed: only the note changes
        # a ci.yml with the old jobs, whose opening comment the repo rewrote, still gets the old advice
        old = self.updated()
        ci = old / ".github/workflows/ci.yml"
        ci.write_text(ci.read_text().replace("  # The merge checks are the mise task group check:*", "  # Our merge checks", 1))
        self.assertIn("replace its jobs plan, part, lint and check", caller(old))

    def test_a_top_level_key_after_the_jobs_is_no_job(self) -> None:
        # a block after jobs: names no job, even with a key at the jobs' indent that is an old job's name
        project = scratch() / "project"
        shutil.copytree(self.v031_updated(), project, symlinks=True)
        ci = project / ".github/workflows/ci.yml"
        ci.write_text(ci.read_text() + "env:\n  lint: strict\n  CMD: pipx run pre-commit run --all-files\n")
        note = caller(project)
        self.assertIn("add the job `loop` from the template's templates/_base/_ci_loop_job.yml beside its own jobs", note)
        self.assertIn("ci.yml's job build runs pre-commit outside mise", note)  # build alone: no `jobs build, lint`

    def test_a_job_running_pre_commit_outside_mise_is_named_in_the_note(self) -> None:
        # kzarzycki/agent-browser-plugin-1password#39: `build` runs `pipx run pre-commit run --all-files`
        project = scratch() / "project"
        shutil.copytree(self.v031_updated(), project, symlinks=True)
        ci = project / ".github/workflows/ci.yml"
        self.assertIn("run: pipx run pre-commit run --all-files", ci.read_text())
        note = caller(project)
        self.assertIn("ci.yml's job build runs pre-commit outside mise: the hooks now run mise tasks", note)
        self.assertIn("installs mise (jdx/mise-action)", note)
        # a job that runs pre-commit through mise is not named: with `mise exec`, or after jdx/mise-action
        # pre-commit's own action runs it outside mise too
        through = ("\n  hooks:\n    runs-on: ubuntu-latest\n    steps:\n      - run: mise exec -- pre-commit run --all-files\n"
                   "  installed:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: jdx/mise-action@v4\n"
                   "      - run: pre-commit run --all-files\n"
                   "  action:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: pre-commit/action@v3.0.1\n")
        ci.write_text(ci.read_text() + through)
        self.assertIn("ci.yml's jobs build, action run pre-commit outside mise: the hooks now run mise tasks, so each fails",
                      caller(project))
        ci.write_text(ci.read_text().replace("pipx run pre-commit run", "mise exec -- pre-commit run")
                      .replace("      - uses: pre-commit/action@v3.0.1\n", "      - run: mise run lint\n"))
        self.assertNotIn("outside mise", caller(project))


if __name__ == "__main__":
    unittest.main()
