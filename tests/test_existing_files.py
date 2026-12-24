"""#186 rule 2, table-driven: after the README's adopt flow and an update, a seed is the repo's byte for byte and a
merge file keeps the repo's lines and takes the template's change."""

from __future__ import annotations

import importlib.util
import os
import re
import unittest
from pathlib import Path, PurePosixPath

import yaml

from tests.test_adopt_merge import NEXT, OWN, TAG, Flow, adopt, commit, git, resolve_toward_the_repo, section_after_intro
from tests.test_agent_layer_generation import ROOT, render, retag_template, template_repo
from tests.test_loop_switch import scratch

LOOP = "templates/_loop"
LEAF = "templates/software/python"  # the flow renders project_type=software/python
# Seeds: the repo rewrites them wholesale. `own` is the repo's text before adopting it, or None when the repo has no
# such file and the template writes it at adoption (the repo rewrites it afterwards).
SEEDS = {
    # the loop's seeds (#252): its policy, its operational config, its prose and the domain facts
    ".gatekeeper.yml": (f"{LOOP}/gatekeeper.yml.jinja", None),
    ".agents/loop.yml": (f"{LOOP}/loop.yml.jinja", None),
    ".agents/guards.yml": (f"{LOOP}/guards.yml.jinja", None),
    ".agents/loop.md": (f"{LOOP}/loop.md.jinja", "# Our loop\n\nOur own text.\n"),
    "docs/coding-standards.md": (f"{LOOP}/coding-standards.md.jinja", "# Our standards\n"),
    # the repo's own cloud setup script (#295), a shared partial the leaf includes
    ".agents/scripts/cloud-setup.sh": ("templates/_base/_claude_cloud_setup.sh", None),
    # #184's seeds in the leaf the flow renders. A leaf file that is one include line has no newline to change, so the
    # row names the shared partial it includes.
    "README.md": (f"{LEAF}/README.md.jinja", OWN["README.md"]),
    "pyproject.toml": ("templates/_lang/python/_pyproject.toml.jinja", OWN["pyproject.toml"]),
    ".env.example": ("templates/_base/_env.example", None),
    "fnox.toml": (f"{LEAF}/fnox.toml.jinja", None),
    "docs/adr/0001-record-architecture-decisions.md": ("templates/_base/_adr_0001.md", None),
    ".github/workflows/ci.yml": (f"{LEAF}/.github/workflows/ci.yml.jinja", OWN[".github/workflows/ci.yml"]),
    ".github/check-paths.yml": (f"{LEAF}/.github/{{% if include_mise %}}check-paths.yml{{% endif %}}.jinja", None),
    # The repo's own template is OWN's lowercase file, which step 0 moves here; writing it at this path too would
    # leave step 0 nothing to move. None: the test then only checks it is there after adopting.
    ".github/PULL_REQUEST_TEMPLATE.md": ("templates/_base/_pull_request_template.md", None),
}
# Merge files: the repo adds its lines in a hunk of their own. (template source, (old, new) the next tag makes there,
# the repo's lines, how the guide resolves the adopt conflict from the template's text and the repo's.)
MERGES = {
    # the repo's own CLAUDE.md, whose lines the guide moves to a section of the template's AGENTS.md
    "AGENTS.md": (
        "templates/_base/_claude_conventions.md.jinja", ("- **Branches:**", "- **Template change.**\n- **Branches:**"),
        "Own rule.", lambda template, own: section_after_intro(template),
    ),
    ".gitignore": (
        "templates/_base/_gitignore.part", ("fnox.local.toml\n", "fnox.local.toml\ntemplate-change/\n"),
        "secrets.json", lambda template, own: f"# This repo\n{own}\n{template}",
    ),
}


def skips(pattern: str, name: str) -> bool:
    """Whether a `_skip_if_exists` line covers `name`. Copier reads those lines as gitignore patterns: a `/` at the
    start or in the middle anchors the pattern to the project root, one at the end makes it a directory that covers
    every path under it, and a pattern with no other `/` matches at any depth."""
    # ponytail: no `**` and no negation (`!`); copier's own matcher, pathspec, is not in the test env
    body = pattern.strip("/")
    paths = [str(parent) for parent in PurePosixPath(name).parents][:-1] if pattern.endswith("/") else [name]
    if "/" in pattern.rstrip("/"):  # anchored: the whole path matches, segment by segment
        return any(PurePosixPath(path).match(body) and path.count("/") == body.count("/") for path in paths)
    return any(PurePosixPath(path).match(body) for path in paths)


class ExistingFilesTest(unittest.TestCase):
    def test_skips_reads_patterns_the_way_copier_does(self) -> None:
        for pattern, name, expected in [
            ("/README.md", "README.md", True), ("/README.md", "docs/README.md", False),
            ("/src/", "src/own/__init__.py", True), ("/src/", "tests/src/x.py", False), ("/src/", "src.py", False),
            ("/docs/coding-standards.md", "docs/coding-standards.md", True),
            ("/docs/coding-standards.md", "x/docs/coding-standards.md", False),
            ("/.gatekeeper.yml", ".gatekeeper.yml", True), ("/.gatekeeper.yml", "docs/.gatekeeper.yml", False),
            ("/.agents/loop.md", ".agents/loop.md", True), ("/.agents/loop.md", ".agents/loop.local.md", False),
            ("/.agents/loop.yml", "x/.agents/loop.yml", False),
            ("README.md", "docs/README.md", True), ("build/", "a/build/x", True), ("build/", "build", False),
        ]:
            with self.subTest(pattern=pattern, name=name):
                self.assertEqual(expected, skips(pattern, name))

    def test_every_skip_if_exists_path_the_template_renders_is_a_seed_row(self) -> None:
        # ponytail: conditional patterns ({% if %}) are left out; a seed behind one needs its row added by hand. The
        # loop's seeds are patterns while the loop is on (#265), as it is in this render.
        loop_on = re.compile(r"\{% if loop %\}(.*)\{% endif %\}")
        patterns = [loop_on.sub(r"\1", p) for p in yaml.safe_load((ROOT / "copier.yml").read_text())["_skip_if_exists"]]
        patterns = [p for p in patterns if "{%" not in p]
        self.assertTrue(patterns)
        project = scratch() / "repo"
        project.mkdir()
        git(project, "init", "-q", "-b", "main")
        git(project, "commit", "-q", "--allow-empty", "-m", "empty")
        Flow(template_repo(scratch(), "template", TAG)).run(self, 1, project)
        rendered = git(project, "ls-tree", "-r", "--name-only", "template-render").split()
        seeds = {name for name in rendered if any(skips(pattern, name) for pattern in patterns)}
        self.assertTrue(seeds)
        self.assertEqual(set(SEEDS), seeds, "each _skip_if_exists path the template renders has a row in SEEDS")

    def test_seeds_stay_the_repos_and_merge_files_keep_its_lines_after_adopt_and_update(self) -> None:
        template = template_repo(scratch(), "template", TAG)
        project = scratch() / "project"
        project.mkdir()
        flow = Flow(template)
        files = {**OWN, **{path: own for path, (_, own) in SEEDS.items() if own is not None}}

        def resolve(repo: Path, path: str) -> None:
            if path == "CLAUDE.md":
                resolve_toward_the_repo(repo, path)
            elif path in MERGES:
                own = git(repo, "show", f"HEAD:{path}")
                (repo / path).write_text(MERGES[path][3](git(repo, "show", f"template-render:{path}"), own))
            else:
                git(repo, "checkout", "--ours", "--", path)

        adopt(self, flow, project, files, resolve)
        for path, (_, own) in SEEDS.items():
            with self.subTest(path, after="adopt"):
                self.assertTrue((project / path).exists(), "written at adoption when the repo had none")
                if own is not None:
                    self.assertEqual(own, (project / path).read_text())
        # the repo rewrites the seeds the template wrote for it
        for path, (_, own) in SEEDS.items():
            if own is None:
                (project / path).write_text(f"# Ours: {path}\n")
        commit(project, "chore: our own agent docs")
        before = {path: (project / path).read_bytes() for path in SEEDS}
        patch = {source: ("\n", "\n\nTemplate change.\n") for source, _ in SEEDS.values()}
        patch.update({source: change for source, change, _, _ in MERGES.values()})
        retag_template(template, NEXT, patch)
        flow.run(self, 4, project, **{"<next tag>": NEXT})
        for path in SEEDS:
            with self.subTest(path, after="update"):
                self.assertEqual(before[path], (project / path).read_bytes())
        for path, (_, (_, new), own, _) in MERGES.items():
            with self.subTest(path, after="update"):
                text = (project / path).read_text()
                self.assertNotIn("<<<<<<<", text)
                self.assertIn(own, text)
                self.assertIn(new, text)


def post_merge():
    """_post_merge.py as a module: its check-paths step needs only git and the standard library."""
    spec = importlib.util.spec_from_file_location("_post_merge", ROOT / "_post_merge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OWN_CI = "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: mise run check\n"
PARTS = '[tasks."ci:parts"]\nrun = "echo parts"\n'


class CheckPathsSeedTest(unittest.TestCase):
    """#303: an update adds .github/check-paths.yml (a seed) only where the project's CI reads it, `mise run ci:parts`."""

    def run_step(self, head: dict[str, str]) -> tuple[bool, Path]:
        """The post-merge check-paths step in a project whose HEAD holds `head`, with the file the update just added."""
        project = scratch() / "project"
        project.mkdir()
        git(project, "init", "-q")
        for name, text in head.items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(text)
        commit(project, "the project before the update")
        added = project / ".github/check-paths.yml"
        if ".github/check-paths.yml" not in head:
            added.parent.mkdir(parents=True, exist_ok=True)
            added.write_text("check:lint: ['**']\n")  # the update's render of the seed
        here = os.getcwd()
        os.chdir(project)
        self.addCleanup(os.chdir, here)
        return post_merge().drop_unread_check_paths(), added

    def test_check_paths_is_skipped_for_a_projects_own_ci_without_ci_parts(self) -> None:
        dropped, added = self.run_step({"mise.toml": '[tasks.check]\nrun = "true"\n', ".github/workflows/ci.yml": OWN_CI})
        self.assertTrue(dropped)
        self.assertFalse(added.exists())

    def test_check_paths_stays_where_ci_reads_it_or_that_cant_be_told(self) -> None:
        cases = {
            "mise.toml has ci:parts": {"mise.toml": PARTS, ".github/workflows/ci.yml": OWN_CI},
            "the project committed its own": {"mise.toml": "", ".github/workflows/ci.yml": OWN_CI,
                                               ".github/check-paths.yml": "check:unit: [src/**]\n"},
            "no ci.yml at HEAD: the update writes the template's": {"mise.toml": ""},
            "no mise.toml at HEAD": {".github/workflows/ci.yml": OWN_CI},
            "mise.toml doesn't parse": {"mise.toml": "[tasks\n", ".github/workflows/ci.yml": OWN_CI},
        }
        for case, head in cases.items():
            with self.subTest(case):
                dropped, added = self.run_step(head)
                self.assertFalse(dropped)
                self.assertTrue(added.is_file())

    def test_check_paths_step_runs_after_every_update(self) -> None:
        # the step is _post_merge.py's, which copier runs after every update's merge
        self.assertIn("drop_unread_check_paths()", (ROOT / "_post_merge.py").read_text().split("def main(", 1)[1])
        self.assertIn("_post_merge.py' '{{ _copier_conf.src_path }}'", (ROOT / "copier.yml").read_text())


class LintLeftoversTest(unittest.TestCase):
    """An update drops the lint: tasks that became pre-commit hooks, and scripts/files-or-repo: what of the project's
    own still leans on them is kept or named."""

    def leftovers(self, files: dict[str, str]) -> tuple[list[str], Path]:
        """The step's lines in a project that committed `files` and files-or-repo, which the update then deleted."""
        project = scratch() / "project"
        project.mkdir()
        git(project, "init", "-q")
        for name, text in {"scripts/files-or-repo": "#!/bin/sh\n", **files}.items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(text)
        commit(project, "the project before the update")
        hook = project / ".git/hooks/post-checkout"  # as pre-commit's, which refuses mid-update
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        (project / "scripts/files-or-repo").unlink()
        here = os.getcwd()
        os.chdir(project)
        self.addCleanup(os.chdir, here)
        return post_merge().lint_leftovers(), project

    def test_a_projects_own_lint_task_keeps_files_or_repo(self) -> None:
        said, project = self.leftovers({"mise.toml": '[tasks."lint:sh"]\nrun = "scripts/files-or-repo --only x shellcheck --"\n'})
        self.assertTrue((project / "scripts/files-or-repo").is_file())
        self.assertEqual(1, len(said), said)
        self.assertIn("kept scripts/files-or-repo, which mise.toml calls", said[0])

    def test_a_projects_own_fixer_that_skips_apm_managed_hears_that_it_is_unset(self) -> None:
        task = '[tasks."lint:sh"]\nrun = "shfmt --skip ${APM_MANAGED:-}"\n'
        [said] = self.leftovers({"mise.toml": task})[0]
        self.assertIn("mise.toml names APM_MANAGED, which the template no longer sets", said)
        self.assertEqual([], self.leftovers({"mise.toml": f"[env]\nAPM_MANAGED = 'x'\n{task}"})[0])

    def test_a_dropped_task_and_lint_json_skip_are_named_with_what_replaces_them(self) -> None:
        said, project = self.leftovers({"mise.toml": '[env]\nLINT_JSON_SKIP = "x"\n[tasks."lint:yaml"]\nrun = "mine"\n[tasks.a]\ndepends = ["lint:yaml"]\n',
                                        ".github/workflows/own.yml": "run: mise run lint:ruff\n"})
        self.assertFalse((project / "scripts/files-or-repo").exists())
        self.assertEqual(2, len(said), said)
        self.assertIn(".github/workflows/own.yml names lint:ruff (now the hook ruff-check)", said[0])
        self.assertIn("mise.toml names LINT_JSON_SKIP", said[1])  # lint:yaml is the project's own: not named

    def test_a_script_of_the_projects_own_keeps_files_or_repo_wherever_it_lives(self) -> None:
        for script in ("scripts/lint/own", "tools/lint/own"):
            with self.subTest(script):
                said, project = self.leftovers({script: "scripts/files-or-repo true -- && mise run --skip-tools lint:yaml\n",
                                                "docs/how.md": "scripts/files-or-repo\n"})
                self.assertTrue((project / "scripts/files-or-repo").is_file())
                self.assertIn(f"which {script} calls", said[0])
                self.assertIn(f"{script} names lint:yaml (now the hook check-yaml)", said[1])
                self.assertEqual(2, len(said), said)

    def test_a_conflicted_file_still_names_the_dropped_tasks(self) -> None:
        [said] = self.leftovers({"mise.toml": '<<<<<<< before updating\nrun = "mise run lint:eof -- # mine"\n=======\n>>>>>>> after updating\n'})[0]
        self.assertIn("mise.toml has a conflict whose lines name lint:eof (now the hook end-of-file-fixer)", said)

    def test_a_project_on_the_templates_own_files_hears_nothing(self) -> None:
        project = render()
        git(project, "init", "-q")
        commit(project, "a render")
        here = os.getcwd()
        os.chdir(project)
        self.addCleanup(os.chdir, here)
        self.assertEqual([], post_merge().lint_leftovers())


if __name__ == "__main__":
    unittest.main()
