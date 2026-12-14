"""The Issue & Spec Standard's files in a generated project (#237): its issue forms, the issue-lint workflow, the
setup:github form sync and the issue_lint seed; and, end to end, the pack's issue_forms.py and issue linter on them."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import LEAVES, MISE, ROOT, mise_config, render
from tests.test_loop_switch import LOOP_TEXT

FORMS = ".github/ISSUE_TEMPLATE"
KINDS = ["kind:bug", "kind:enhancement", "kind:chore", "kind:documentation"]
SPEC_SECTIONS = ["Problem", "Solution", "Implementation Decisions", "Testing Decisions", "Before merge", "After merge",
                 "Out of Scope"]
# The checkout and mise-action pins every loop workflow shares; approvals.yml is the one the others follow.
PINNED = ("actions/checkout@", "jdx/mise-action@")


def load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text())
    if True in data:  # YAML reads a bare `on` as true
        data["on"] = data.pop(True)
    return data


def dropdown(form: dict, field_id: str) -> list[str] | None:
    found = [field for field in form["body"] if field.get("id") == field_id]
    if not found:
        return None
    [field] = found
    assert field["type"] == "dropdown", field
    return field["attributes"]["options"]


def job_condition(workflow: dict) -> str:
    """The issue-lint job's `if:` condition without its ${{ }}, as the concurrency group repeats it."""
    condition = workflow["jobs"]["issue-lint"]["if"].strip()
    return condition.removeprefix("${{").removesuffix("}}").strip()


def policy(project: Path) -> dict:
    """The project's .gatekeeper.yml, pure YAML, as safe_load reads it."""
    return yaml.safe_load((project / ".gatekeeper.yml").read_text())


def tracker_areas(project: Path) -> list[str]:
    """.gatekeeper.yml's `tracker.components` as the pack reads them, as their sorted `area:` labels."""
    components = policy(project)["tracker"]["components"]
    return sorted(name if name.startswith("area:") else f"area:{name}" for name in components)


class LoopFormsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.projects = [(project_type, answers, render(project_type, **answers)) for project_type, answers in LEAVES]

    def test_every_template_renders_the_four_forms_with_the_trackers_components(self) -> None:
        for project_type, answers, project in self.projects:
            with self.subTest(project_type=project_type, **answers):
                folder = project / FORMS
                self.assertEqual(["bug.yml", "config.yml", "enhancement.yml", "spec.yml"],
                                 sorted(path.name for path in folder.iterdir()))
                forms = {path.stem: yaml.safe_load(path.read_text()) for path in folder.iterdir()}
                self.assertEqual({"blank_issues_enabled": False}, forms["config"])
                areas = tracker_areas(project)
                self.assertIn("area:tooling", areas)
                self.assertIn("area:docs", areas)
                self.assertEqual(sorted(areas), areas)
                for stem, name, labels in (("bug", "Bug report", ["kind:bug"]),
                                           ("enhancement", "Enhancement / Feature", ["kind:enhancement"]),
                                           ("spec", "Ready Spec", None)):
                    form = forms[stem]
                    self.assertEqual(name, form["name"], stem)
                    self.assertEqual(labels, form.get("labels"), stem)
                    self.assertEqual(areas, dropdown(form, "component"), stem)
                    self.assertIn(".gatekeeper.yml's `tracker.components`", (folder / f"{stem}.yml").read_text(), stem)
                    ids = [field["id"] for field in form["body"] if "id" in field]
                    self.assertEqual(len(ids), len(set(ids)), stem)  # GitHub refuses a form with a repeated id
                    for field in form["body"]:
                        if field.get("id") == "component":
                            self.assertIs(True, field["validations"]["required"], stem)

    def test_the_spec_form_asks_the_canonical_sections_and_never_adds_the_approval(self) -> None:
        for project_type, answers, project in self.projects:
            with self.subTest(project_type=project_type, **answers):
                text = (project / FORMS / "spec.yml").read_text()
                spec = yaml.safe_load(text)
                self.assertEqual(KINDS, dropdown(spec, "category"))
                self.assertEqual(["size:S", "size:M", "size:L"], dropdown(spec, "size"))
                areas = [field["attributes"]["label"] for field in spec["body"] if field["type"] == "textarea"]
                self.assertEqual(SPEC_SECTIONS, areas)
                required = {field["attributes"]["label"]: field["validations"]["required"]
                            for field in spec["body"] if field["type"] == "textarea"}
                # size:S asks the base sections; the tiered two are size:M and size:L's
                self.assertEqual({"Implementation Decisions", "Testing Decisions"}, {n for n, r in required.items() if not r})
                self.assertNotIn("labels", spec)
                self.assertNotIn("assignees", spec)
                for form in (project / FORMS).glob("*.yml"):
                    self.assertNotIn("approved:spec", yaml.safe_load(form.read_text()).get("labels") or [], form.name)

    def test_the_issue_lint_workflow_runs_the_task_from_the_default_branch_with_minimal_rights(self) -> None:
        for project_type, answers, project in self.projects:
            with self.subTest(project_type=project_type, **answers):
                workflow = load(project / ".github/workflows/issue-lint.yml")
                approvals = load(project / ".github/workflows/approvals.yml")
                self.assertEqual({"issues": {"types": ["opened", "edited", "labeled", "unlabeled"]},
                                  "issue_comment": {"types": ["created", "edited"]}}, workflow["on"])
                self.assertEqual({}, workflow["permissions"])
                self.assertIs(True, workflow["concurrency"]["cancel-in-progress"])
                # an issue's runs share one group; an event the job skips gets its own, so it never cancels a real run
                group = workflow["concurrency"]["group"]
                self.assertIn("&& format('issue-lint-{0}', github.event.issue.number)", group)
                self.assertIn("|| format('issue-lint-skipped-{0}', github.run_id)", group)
                self.assertIn(job_condition(workflow), group)  # keyed by the job's own condition, so skips match it
                [(name, job)] = workflow["jobs"].items()
                self.assertEqual("issue-lint", name)
                self.assertEqual({"contents": "read", "issues": "write"}, job["permissions"])
                self.assertEqual(10, job["timeout-minutes"])
                condition = job["if"]
                for part in ("github.event_name == 'issues'", "!github.event.issue.pull_request",
                             "github.event.comment.user.type != 'Bot'", "'<!-- issue-lint -->'", "'## Spec'"):
                    self.assertIn(part, condition)
                uses = [step["uses"] for step in job["steps"] if "uses" in step]
                pinned = [step["uses"] for step in approvals["jobs"]["approvals"]["steps"] if "uses" in step]
                self.assertEqual(pinned, uses)  # the same SHA pins as approvals.yml
                self.assertTrue(all(len(use.split("@", 1)[1].split()[0]) == 40 for use in uses))
                checkout = job["steps"][0]["with"]
                self.assertEqual({"ref": "${{ github.event.repository.default_branch }}", "persist-credentials": False}, checkout)
                [run] = [step for step in job["steps"] if "run" in step]
                self.assertEqual("mise run ci:issue-lint", run["run"])
                self.assertEqual("${{ github.event.issue.number }}", run["env"]["ISSUE_NUMBER"])  # no expression in the script
                self.assertNotIn("${{", run["run"])

    def test_a_named_repository_guards_the_issue_lint_job(self) -> None:
        project = render(github_repository="acme/widget")
        condition = load(project / ".github/workflows/issue-lint.yml")["jobs"]["issue-lint"]["if"]
        self.assertTrue(condition.startswith("${{ github.repository == 'acme/widget' && (github.event_name == 'issues'"), condition)
        self.assertNotIn("acme/widget", load(self.projects[0][2] / ".github/workflows/issue-lint.yml")["jobs"]["issue-lint"]["if"])

    def test_setup_github_syncs_the_forms_and_ci_issue_lint_runs_the_linter(self) -> None:
        for project_type, answers, project in self.projects:
            with self.subTest(project_type=project_type, **answers):
                tasks = mise_config(project)["tasks"]
                setup = tasks["setup:github"]["run"]
                self.assertIn("forms=.agents/skills/github-tracker/scripts/issue_forms.py", setup)
                self.assertIn('uv run "$forms" --sync', setup)
                self.assertLess(setup.rindex('uv run "$labels"'), setup.rindex("sync_forms"))
                lint = tasks["ci:issue-lint"]["run"]
                self.assertIn('uv run "$gatekeeper" lint-issue "$ISSUE_NUMBER" --stage auto --post-comment', lint)
                self.assertIn("gatekeeper=.agents/skills/gatekeeper/scripts/gatekeeper.py", lint)

    def test_the_seed_policy_sets_the_issue_linter_to_enforce(self) -> None:
        for project_type, answers, project in self.projects:
            with self.subTest(project_type=project_type, **answers):
                self.assertEqual({"mode": "enforce"}, policy(project)["issue_lint"])
                self.assertIn("off lints nothing, warn reports each", (project / ".gatekeeper.yml").read_text())

    def test_repo_own_policy_enforces_issue_lint_with_quoted_since(self) -> None:
        own_policy = yaml.safe_load((Path(__file__).resolve().parent.parent / ".gatekeeper.yml").read_text())
        self.assertEqual({"mode": "enforce", "since": "2026-12-14"}, own_policy["issue_lint"])
        self.assertIsInstance(own_policy["issue_lint"]["since"], str)

    def test_the_workflow_passes_actionlint_and_zizmor(self) -> None:
        project = self.projects[0][2]
        workflow = project / ".github/workflows/issue-lint.yml"
        tools = mise_config(project)["tools"]
        for tool, command in (("actionlint", ["actionlint", str(workflow)]),
                              ("zizmor", ["zizmor", "--offline", "--no-progress", str(workflow)])):
            with self.subTest(tool=tool):
                done = subprocess.run([MISE, "exec", f"{tool}@{tools[tool]}", "--", *command], capture_output=True, text=True)
                if done.returncode and ("No such file" in done.stderr + done.stdout or "failed to install" in done.stderr):
                    self.skipTest(f"{tool} cannot be installed here: {done.stderr.strip()[-200:]}")
                self.assertEqual(0, done.returncode, done.stdout + done.stderr)


class LoopOffFormsTest(unittest.TestCase):
    def test_a_project_without_the_loop_gets_minimal_forms_and_no_loop_files(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, loop=False, **answers)
                folder = project / FORMS
                self.assertEqual(["bug.yml", "config.yml", "enhancement.yml"], sorted(path.name for path in folder.iterdir()))
                self.assertFalse((project / ".github/workflows/issue-lint.yml").exists())
                forms = {path.stem: yaml.safe_load(path.read_text()) for path in folder.iterdir()}
                self.assertEqual({"blank_issues_enabled": False}, forms["config"])
                self.assertEqual((["bug"], ["enhancement"]), (forms["bug"]["labels"], forms["enhancement"]["labels"]))
                for stem in ("bug", "enhancement"):
                    self.assertIsNone(dropdown(forms[stem], "component"), stem)  # no tracker to name the components
                for path in folder.iterdir():
                    self.assertIsNone(LOOP_TEXT.search(path.read_text()), path.name)


def agent_skills() -> Path | None:
    """The agent-skills checkout the e2e test runs the pack's scripts from: $AGENT_SKILLS_DIR, else a sibling clone."""
    named = os.environ.get("AGENT_SKILLS_DIR")
    for candidate in ([Path(named)] if named else []) + [ROOT.parent / "agent-skills"]:
        if (candidate / "gatekeeper/skills/gatekeeper").is_dir():
            return candidate
    return None


class PackEndToEndTest(unittest.TestCase):
    """The producer-consumer seam: the pack's own issue_forms.py and issue linter on a freshly rendered project."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = agent_skills()
        if cls.pack is None:
            raise unittest.SkipTest("no agent-skills checkout: set AGENT_SKILLS_DIR, or clone it beside this repo")
        if shutil.which("uv") is None:
            raise unittest.SkipTest("uv is not installed: the pack's scripts run with uv run")
        forms = cls.pack / "github/skills/github-tracker/scripts/issue_forms.py"
        assert forms.is_file(), f"{cls.pack} has no issue_forms.py: check out an agent-skills with it (#3927)"

    def install(self, project: Path) -> None:
        """The two skills as APM installs them: sibling folders under .agents/skills/, in a git checkout."""
        for source, name in (("gatekeeper/skills/gatekeeper", "gatekeeper"), ("github/skills/github-tracker", "github-tracker")):
            shutil.copytree(self.pack / source, project / ".agents/skills" / name,
                            ignore=shutil.ignore_patterns("__pycache__", "tests"))
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)

    def forms(self, project: Path, mode: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["uv", "run", "-q", ".agents/skills/github-tracker/scripts/issue_forms.py", mode, "--root", str(project)],
                              cwd=project, capture_output=True, text=True)

    def test_issue_forms_check_passes_on_every_fresh_project_and_sync_changes_nothing(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                self.install(project)
                before = {path.name: path.read_bytes() for path in (project / FORMS).iterdir()}
                check = self.forms(project, "--check")
                self.assertEqual(0, check.returncode, check.stdout + check.stderr)
                self.assertIn("4 file(s) in sync", check.stdout)
                synced = self.forms(project, "--sync")
                self.assertEqual(0, synced.returncode, synced.stdout + synced.stderr)
                self.assertEqual(before, {path.name: path.read_bytes() for path in (project / FORMS).iterdir()})

    def test_issue_forms_check_finds_a_component_the_forms_lack_and_sync_adds_it(self) -> None:
        project = render()
        self.install(project)
        tracker = project / ".gatekeeper.yml"
        tracker.write_text(tracker.read_text().replace("  components:\n", "  components:\n    area:api: the HTTP API\n", 1))
        self.assertIn("area:api", tracker_areas(project))
        check = self.forms(project, "--check")
        self.assertEqual(1, check.returncode, check.stdout + check.stderr)
        self.assertIn("missing area:api", check.stdout)
        self.assertEqual(0, self.forms(project, "--sync").returncode)
        self.assertEqual(["area:api", "area:docs", "area:src", "area:tests", "area:tooling"],
                         dropdown(yaml.safe_load((project / FORMS / "bug.yml").read_text()), "component"))
        self.assertEqual(0, self.forms(project, "--check").returncode)

    def body(self, spec: dict, answers: dict[str, str]) -> str:
        """The issue body GitHub writes from the form: each field's label as a ### heading, then its answer."""
        parts = []
        for field in spec["body"]:
            if field["type"] == "markdown":
                continue
            label = field["attributes"]["label"]
            parts.append(f"### {label}\n\n{answers.get(label, '_No response_')}\n")
        return "\n".join(parts)

    def lint(self, project: Path, body: str, labels: list[str]) -> subprocess.CompletedProcess[str]:
        path = Path(tempfile.mkdtemp(prefix="issue-lint-")) / "issue.md"
        path.write_text(body)
        return subprocess.run(["uv", "run", "-q", ".agents/skills/gatekeeper/scripts/gatekeeper.py", "lint-issue", "--file", str(path),
                               "--stage", "spec", "--title", "Show the widget count on the dashboard", "--labels", ",".join(labels)],
                              cwd=project, capture_output=True, text=True)

    def test_a_spec_filed_through_the_spec_form_passes_the_issue_linter(self) -> None:
        project = render()
        self.install(project)
        spec = yaml.safe_load((project / FORMS / "spec.yml").read_text())
        component = dropdown(spec, "component")[0]
        answers = {
            "Category": "kind:enhancement", "Component": component, "Size": "size:M",
            "Problem": "The dashboard shows no widget count, so owners count them by hand.",
            "Solution": "The dashboard shows the number of widgets beside its title.",
            "Implementation Decisions": "- The count is read from the existing widget list.",
            "Testing Decisions": "- A unit test renders the dashboard with three widgets.",
            "Before merge": "- The dashboard shows the widget count. Check: `tests/test_dashboard.py`",
            "After merge": "none",
            "Out of Scope": "- Counting widgets per owner.",
        }
        labels = ["kind:enhancement", component, "size:M"]
        passed = self.lint(project, self.body(spec, answers), labels)
        self.assertEqual(0, passed.returncode, passed.stdout + passed.stderr)
        self.assertIn("0 error(s)", passed.stdout)

        # The seam is real: the same form with a required section left out fails the linter.
        del answers["Out of Scope"]
        failed = self.lint(project, self.body({"body": [f for f in spec["body"] if f.get("id") != "out-of-scope"]}, answers), labels)
        self.assertEqual(1, failed.returncode, failed.stdout + failed.stderr)
        self.assertIn("SPEC-001", failed.stdout)


if __name__ == "__main__":
    unittest.main()
