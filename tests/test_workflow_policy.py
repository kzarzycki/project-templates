"""Every workflow, the template's own and the generated ones, caps its jobs' time, cancels superseded runs and
filters push like pull_request, and ghalint enforces the time limit."""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import mise_config, precommit_hooks, LEAVES, MISE, ROOT, render

GHALINT = "aqua:suzuki-shunsuke/ghalint@1.6.0"
# A release or deploy workflow must not cancel in progress: a run stopped halfway leaves things half-published.
RELEASE_WORDS = ("release", "deploy", "publish")


def workflows(project: Path) -> list[Path]:
    return sorted((project / ".github/workflows").glob("*.y*ml"))


def own_workflows() -> list[Path]:
    return workflows(ROOT) + workflows(ROOT / "examples/agent-layer-mvp")


def generated_workflows() -> list[tuple[str, Path]]:
    found = []
    for project_type, answers in LEAVES:
        for loop in (True, False):
            project = render(project_type, loop=loop, **answers)
            found += [(f"{project_type} loop={loop}", path) for path in workflows(project)]
    return found


def load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text())
    data["on"] = data.pop(True, data.get("on"))  # YAML reads a bare `on` as true
    return data


TOKEN = re.compile(r"\s*(?:'([^']*)'|(&&|\|\||==)|([A-Za-z_][\w.-]*))")
PRECEDENCE = ("||", "&&", "==")  # loosest first, as GitHub binds them


def evaluate(text, context: dict):
    """A workflow value with its ${{ }} parts evaluated against `context`, a flat {"github.ref": ...} dict. Only the
    forms the concurrency blocks use: 'strings', context paths, == between strings (case-insensitive, as GitHub
    compares them), && and || (GitHub's precedence, and they return an operand, not a bool). Any other form raises
    ValueError, so a new one is added here, not misread."""
    if not isinstance(text, str):
        return text
    part = r"\$\{\{((?:(?!\}\}).)*)\}\}"
    whole = re.fullmatch(part, text.strip())
    if whole:
        return expression(whole.group(1), context)
    return re.sub(part, lambda m: interpolated(expression(m.group(1), context)), text)


def interpolated(value) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{value!r} interpolated into a string; only strings are supported")
    return value


def expression(source: str, context: dict):
    tokens, at = [], 0
    while source[at:].strip():
        match = TOKEN.match(source, at)
        if not match:
            raise ValueError(f"unsupported expression form at {source[at:]!r}")
        string, operator, name = match.groups()
        tokens.append(("op", operator) if operator else ("value", string if string is not None else lookup(context, name)))
        at = match.end()

    def binary(level: int):
        operator = PRECEDENCE[level]
        side = (lambda: binary(level + 1)) if level + 1 < len(PRECEDENCE) else operand
        left = side()
        while tokens and tokens[0] == ("op", operator):
            tokens.pop(0)
            right = side()
            if operator == "||":
                left = left or right
            elif operator == "&&":
                left = left and right
            elif isinstance(left, str) and isinstance(right, str):
                left = left.lower() == right.lower()
            else:
                raise ValueError(f"== between {left!r} and {right!r}; only strings are supported")
        return left

    def operand():
        if not tokens or tokens[0][0] != "value":
            raise ValueError(f"a value is missing in {source!r}")
        return tokens.pop(0)[1]

    result = binary(0)
    if tokens:
        raise ValueError(f"unparsed {tokens} in {source!r}")
    return result


def lookup(context: dict, name: str):
    if name not in context:
        raise ValueError(f"no {name!r} in the test context")
    return context[name]


def ci_run(event: str, ref: str, sha: str) -> dict:
    return {"github.workflow": "CI", "github.event_name": event, "github.ref": ref, "github.sha": sha}


def ghalint(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([MISE, "exec", GHALINT, "--", "ghalint", "run", *args], cwd=cwd, capture_output=True, text=True)


class WorkflowPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.generated = generated_workflows()

    def every_workflow(self):
        yield from ((str(path), path) for path in own_workflows())
        yield from ((f"{label}: {path.name}", path) for label, path in self.generated)

    def test_every_job_sets_timeout_minutes(self) -> None:
        for label, path in self.every_workflow():
            for name, job in load(path)["jobs"].items():
                with self.subTest(workflow=label, job=name):
                    if "uses" in job:  # GitHub refuses timeout-minutes on a job that calls a workflow; the called jobs set theirs
                        self.assertNotIn("timeout-minutes", job)
                        continue
                    self.assertIsInstance(job.get("timeout-minutes"), int)

    def test_every_job_names_its_own_permissions(self) -> None:
        # Every workflow sets `permissions: {}` at the top, so a job without its own grant gets a token with no access.
        for label, path in self.every_workflow():
            for name, job in load(path)["jobs"].items():
                with self.subTest(workflow=label, job=name):
                    self.assertIsInstance(job.get("permissions"), dict)
                    if path.name == "approvals_relay.yml":  # it runs the PR's copy of the file, so it holds no token
                        self.assertEqual({}, job["permissions"])

    def test_every_job_that_checks_out_grants_contents(self) -> None:
        # An empty grant still breaks actions/checkout on a private repo.
        for label, path in self.every_workflow():
            for name, job in load(path)["jobs"].items():
                if not any(str(step.get("uses", "")).startswith("actions/checkout@") for step in job.get("steps", [])):
                    continue
                with self.subTest(workflow=label, job=name):
                    self.assertIn((job.get("permissions") or {}).get("contents"), ("read", "write"))

    def test_called_jobs_stay_within_the_caller_grant(self) -> None:
        # GitHub refuses a called workflow whose job asks for more than its caller job grants.
        level = {"none": 0, "read": 1, "write": 2}
        projects: dict[str, dict[str, Path]] = {}
        for label, path in self.generated:
            projects.setdefault(label, {})[path.name] = path
        checked = 0
        for label, files in projects.items():
            for caller_name, caller in load(files["ci.yml"])["jobs"].items() if "ci.yml" in files else ():
                called = Path(str(caller.get("uses", ""))).name
                if called not in files:
                    continue
                granted = caller.get("permissions") or {}
                for name, job in load(files[called])["jobs"].items():
                    with self.subTest(project=label, caller=caller_name, job=name):
                        for scope, access in (job.get("permissions") or {}).items():
                            self.assertLessEqual(level[access], level[granted.get(scope, "none")], scope)
                        checked += 1
        self.assertGreater(checked, 0, "no ci.yml job calls a generated workflow")

    def test_every_workflow_cancels_superseded_runs_except_release_and_deploy(self) -> None:
        for label, path in self.every_workflow():
            data = load(path)
            with self.subTest(workflow=label):
                if any(word in path.stem.lower() or word in str(data.get("name", "")).lower() for word in RELEASE_WORDS):
                    continue
                if data["on"] == {"workflow_call": None}:  # it runs inside its caller's run, which the caller's group cancels
                    self.assertNotIn("concurrency", data)
                    continue
                self.assertIn("cancel-in-progress", data.get("concurrency", {}))

    def test_generated_ci_cancels_only_a_prs_older_run(self) -> None:
        for label, path in self.generated:
            if path.name != "ci.yml":
                continue
            with self.subTest(workflow=label):
                concurrency = load(path)["concurrency"]
                self.assertEqual("${{ github.event_name == 'pull_request' }}", concurrency["cancel-in-progress"])
                self.assertIn("github.sha", concurrency["group"])  # a push to main keeps its own run

    def test_a_push_trigger_filters_paths_as_its_pull_request_trigger_does(self) -> None:
        for label, path in self.every_workflow():
            on = load(path)["on"]
            if not isinstance(on, dict):
                continue
            with self.subTest(workflow=label):
                for key in ("paths", "paths-ignore"):
                    pr = (on.get("pull_request") or {}).get(key)
                    push = (on.get("push") or {}).get(key)
                    if "pull_request" in on and "push" in on:
                        self.assertEqual(pr, push, key)

    def test_ghalint_passes_on_the_template_own_workflows(self) -> None:
        for directory in (ROOT, ROOT / "examples/agent-layer-mvp"):
            with self.subTest(directory=directory.name):
                result = ghalint(directory)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_ghalint_passes_on_a_generated_project_of_every_template(self) -> None:
        seen = set()
        for project_type, answers in LEAVES:
            for loop in (True, False):
                project = render(project_type, loop=loop, **answers)
                seen.add(project_type)
                with self.subTest(template=project_type, loop=loop):
                    result = ghalint(project)
                    self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual({t for t, _ in LEAVES}, seen)

    def test_the_generated_check_fails_on_a_job_without_timeout_minutes(self) -> None:
        project = render("software/python")
        git = lambda *args: subprocess.run(["git", *args], cwd=project, check=True, capture_output=True, text=True)
        git("init", "-q")
        git("add", "-A")
        ci = project / ".github/workflows/loop-checks.yml"
        task = lambda: subprocess.run([MISE, "run", "check:lint"], cwd=project, capture_output=True, text=True)
        subprocess.run([MISE, "trust", "-q"], cwd=project, check=True, capture_output=True)
        subprocess.run([MISE, "install"], cwd=project, check=True, capture_output=True)

        ci.write_text(ci.read_text().replace("    timeout-minutes: 10\n", "", 1))
        git("add", "-A")
        failed = task()
        self.assertNotEqual(0, failed.returncode)
        self.assertIn("job_timeout_minutes_is_required", failed.stdout + failed.stderr)

    def test_the_generated_project_pins_ghalint_and_runs_it_in_check_lint(self) -> None:
        project = render("software/python")
        tools = mise_config(project)
        self.assertEqual("1.6.0", tools["tools"]["ghalint"])
        hook = precommit_hooks(project)["ghalint"]  # check:lint runs every hook
        self.assertEqual("mise exec -- ghalint run", hook["entry"])
        self.assertRegex(".github/workflows/loop-checks.yml", hook["files"])

    def test_renovate_bumps_the_hooks_through_the_loops_bot_lane_and_ci_caches_them(self) -> None:
        project = render("software/python", include_agent_layer=True, include_loop=True)
        policy = load(project / ".gatekeeper.yml")
        self.assertIn(".pre-commit-config.yaml", policy["bot_lanes"]["renovate"]["paths"])
        renovate = json.loads((project / "renovate.json").read_text())
        self.assertEqual({"enabled": True}, renovate["pre-commit"])
        self.assertTrue(any("pre-commit" in rule.get("matchManagers", []) for rule in renovate["packageRules"]))
        lint = load(project / ".github/workflows/loop-checks.yml")["jobs"]["lint"]
        [cache] = [step["with"] for step in lint["steps"] if step.get("uses", "").startswith("actions/cache@")]
        self.assertEqual("~/.cache/pre-commit", cache["path"])
        self.assertIn("hashFiles('.pre-commit-config.yaml')", cache["key"])

    def test_the_readme_gives_the_adopter_step(self) -> None:
        readme = (ROOT / "README.md").read_text()
        self.assertIn("timeout-minutes", readme)
        self.assertIn("gh run list --workflow ci.yml", readme)


class CiConcurrencyTest(unittest.TestCase):
    """The template's own ci.yml concurrency block, evaluated per event: no render, so it runs in a second."""

    def setUp(self) -> None:
        concurrency = load(ROOT / ".github/workflows/ci.yml")["concurrency"]
        self.group = lambda *run: evaluate(concurrency["group"], ci_run(*run))
        self.cancels = lambda *run: evaluate(concurrency["cancel-in-progress"], ci_run(*run))

    def test_the_template_ci_keeps_the_nightly_out_of_the_push_run_group(self) -> None:
        # release-next.yml tags only a push run that passed, so a nightly that cancels one leaves its commit untagged.
        self.assertEqual("CI-nightly", self.group("schedule", "refs/heads/main", "a1"))
        self.assertEqual("CI-refs/heads/main", self.group("push", "refs/heads/main", "a1"))

    def test_the_template_ci_cancels_the_older_run_of_a_pull_request_only(self) -> None:
        self.assertEqual(self.group("pull_request", "refs/pull/7/merge", "b1"), self.group("pull_request", "refs/pull/7/merge", "b2"))
        self.assertIs(True, self.cancels("pull_request", "refs/pull/7/merge", "b2"))
        # A group shared beyond one PR would cancel another PR's run, or a push run on main.
        self.assertNotEqual(self.group("pull_request", "refs/pull/7/merge", "b1"), self.group("pull_request", "refs/pull/8/merge", "b1"))
        self.assertNotEqual(self.group("pull_request", "refs/pull/7/merge", "b1"), self.group("push", "refs/heads/main", "b1"))

    def test_the_expression_evaluator_reads_the_forms_it_claims(self) -> None:
        run = ci_run("schedule", "refs/heads/main", "c1")
        self.assertEqual("CI-nightly", evaluate("${{ github.workflow }}-${{ github.event_name == 'schedule' && 'nightly' || github.ref }}", run))
        self.assertEqual("CI-refs/heads/main", evaluate("${{ github.workflow }}-${{ github.event_name == 'push' && 'x' || github.ref }}", run))
        self.assertIs(True, evaluate("${{ github.event_name == 'Schedule' }}", run))
        self.assertIs(False, evaluate("${{ github.event_name == 'pull_request' }}", run))
        self.assertEqual("c1", evaluate("${{ github.event_name == 'pull_request' && github.ref || github.sha }}", run))
        self.assertIs(True, evaluate(True, run))
        for unsupported in ("${{ startsWith(github.ref, 'refs/') }}", "${{ github.ref != 'x' }}", "${{ true }}",
                            "${{ 'it''s' }}", "${{ }}", "${{ github.ref == }}", "${{ github.ref == 'a' == 'b' }}",
                            "CI-${{ github.ref == 'a' }}"):
            with self.subTest(expression=unsupported), self.assertRaises(ValueError):
                evaluate(unsupported, run)


class NoPipedEarlyExitGrepTest(unittest.TestCase):
    """GitHub runs `run:` blocks under `bash -eo pipefail`. `grep -q`, `-m` and `-L` can exit before the producer has
    written everything, so the producer dies of SIGPIPE and pipefail fails the step on a match (ShellCheck SC2337).
    Feed grep by process substitution instead: `grep -q pat < <(cmd)`."""

    PIPED = re.compile(
        r"\|\s*grep\b[^|\n]*?\s(-[A-Za-z]*[qmL][A-Za-z]*|--quiet|--silent|--max-count\b|--files-without-match)")
    SUFFIXES = {".yml", ".yaml", ".jinja", ".sh"}

    def test_no_workflow_or_template_pipes_into_an_early_exit_grep(self):
        offenders = []
        for base in (ROOT / ".github", ROOT / "templates"):
            for path in sorted(base.rglob("*")):
                if path.is_file() and self.SUFFIXES & set(path.suffixes):
                    for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                        if self.PIPED.search(line):
                            offenders.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
        self.assertEqual(offenders, [], "use `grep -q pat < <(cmd)`, not `cmd | grep -q pat`")


if __name__ == "__main__":
    unittest.main()
