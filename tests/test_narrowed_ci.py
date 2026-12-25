"""Generated CI narrows a PR's and a push's check to the affected tests and runs the full parts nightly."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import mise_config, linter_tool, LEAVES, MISE, ROOT, evaluate, render

sys.path.insert(0, str(ROOT / "scripts"))
import affected_tests as root_selector  # noqa: E402

AFFECTED = ".agents/skills/gatekeeper/scripts/gatekeeper.py affected-tests"
NIGHTLY = ".agents/skills/engineering-loop/scripts/nightly.py red"
SCRIPTS = Path(".agents/skills/gatekeeper/scripts")
# ci.yml calls loop-checks.yml from its job `loop`: a linter reads the pair, so it checks the call too.
CI_PAIR = (".github/workflows/ci.yml", ".github/workflows/loop-checks.yml")

# The pack's reader of .gatekeeper.yml (gatekeeper.py at the pinned release: Policy, settings, narrowing), as far as
# ci:narrowed uses it; the tests run the task against it, so its reading is the pack's, not the task's.
GATEKEEPER = '''\
#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["PyYAML==6.0.3"]
# ///
import sys

try:
    import yaml  # the real module's import-time dependency: a python3 without PyYAML exits here
except ImportError:
    sys.exit("gatekeeper.py needs PyYAML")


class Refused(Exception):
    pass


class Policy(str):
    """.gatekeeper.yml's text, pure YAML, which settings() reads whole."""


def settings(policy):
    data = yaml.safe_load(policy) or {}
    if not isinstance(data, dict):
        raise Refused(f".gatekeeper.yml is not YAML sections of key: value, but {data!r}")
    for name, section in data.items():
        if section is not None and not isinstance(section, dict):
            raise Refused(f".gatekeeper.yml has a setting {name} outside a section")
    return {"affected_tests": (data.get("checks") or {}).get("changed")}


def narrowing(text=None):
    return settings(text).get("affected_tests")
'''
# .gatekeeper.yml with the narrowed command, with the full gate only, and with no checks section at all.
NARROWED = "checks:\n  full: mise run check:all\n  changed: mise run check-fast\n"
FULL = "checks:\n  full: mise run check:all\n"
NO_CHECKS = "spec:\n  auto:\n    - bug\n"
# A file the pack refuses (`checks` is no section): it cannot answer, so the check runs full and says why.
REFUSED = "checks: mise run check-fast\n"


def tasks_comment(project: Path, name: str) -> str:
    """The comment lines of the rendered mise.toml between a task's header and its `run`."""
    text = "".join(path.read_text() for path in [project / "mise.toml", *sorted((project / ".mise/conf.d").glob("*.toml"))])
    start = text.index(f'[tasks."{name}"]')
    return text[start:text.index("run =", start)]


def workflow(project_type: str, name: str = "ci", **answers: object) -> tuple[dict, str]:
    """A rendered workflow: ci.yml, or loop-checks.yml (`name="loop-checks"`), the merge checks ci.yml's job `loop` calls."""
    text = (render(project_type, **answers) / f".github/workflows/{name}.yml").read_text()
    return yaml.safe_load(text), text


def loop_workflow(project_type: str, **answers: object) -> tuple[dict, str]:
    text = (render(project_type, **answers) / ".github/workflows/loop-ci.yml").read_text()
    return yaml.safe_load(text), text


_TASKS: dict[str, str] = {}


def task(project: Path, name: str) -> str:
    if name not in _TASKS:  # the rendered tasks are the same in every test
        _TASKS[name] = mise_config(project)["tasks"][name]["run"]
    return _TASKS[name]


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                            cwd=cwd, capture_output=True, text=True, check=True)
    return result.stdout.strip()


# what a task needs from the caller's environment to run uv and reach its package index
KEEP = {"PATH", "HOME", "TMPDIR", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "REQUESTS_CA_BUNDLE"}


def sh(script: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["sh", "-c", script], cwd=cwd, capture_output=True, text=True,
                          env={**{k: v for k, v in os.environ.items() if k in KEEP or k.startswith("UV_")}, **env})


class NarrowedCiTest(unittest.TestCase):
    def test_every_leaf_narrows_a_pr_and_a_push_and_runs_the_full_parts_nightly(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                ci, _ = loop_workflow(project_type, **answers)
                jobs = ci["jobs"]
                runs = {step.get("name"): step for step in jobs["affected"]["steps"] if "name" in step}
                pull_request = runs["Affected tests (pull request)"]
                push = runs["Affected tests (push to the default branch)"]
                self.assertEqual(f"uv run {AFFECTED} --base HEAD^1", pull_request["run"])
                self.assertEqual("${{ github.event_name == 'pull_request' }}", pull_request["if"])
                self.assertEqual("${{ github.event.before }}", push["env"]["BEFORE"])
                self.assertEqual(f'uv run {AFFECTED} --base "$BEFORE"', push["run"])
                checkout = jobs["affected"]["steps"][0]
                self.assertEqual(0, checkout["with"]["fetch-depth"])
                self.assertNotIn("pull_request.base.sha", yaml.safe_dump(jobs["affected"]))

                # PyYAML reads the bare key `on` as True.
                self.assertEqual([{"cron": "41 3 * * *"}], ci[True]["schedule"])
                self.assertIn("github.event_name == 'schedule'", jobs["nightly"]["if"])
                self.assertEqual("mise run check:all", jobs["nightly"]["steps"][-1]["run"])
                nightly = jobs["nightly-red"]
                self.assertEqual("nightly", nightly["needs"])
                self.assertIn("needs.nightly.result == 'failure'", nightly["if"])
                self.assertEqual("write", nightly["permissions"]["issues"])
                self.assertNotIn("issues", ci["permissions"])  # that job only
                script = "\n".join(step.get("run", "") for step in nightly["steps"])
                self.assertIn("mise run ci:last-green", script)
                self.assertIn(f'uv run {NIGHTLY} --last-green "$LAST_GREEN" --red "$RED" --run "$RUN_URL"', script)
                self.assertEqual(0, nightly["steps"][0]["with"]["fetch-depth"])

    def test_the_narrowed_run_runs_beside_the_plans_parts_and_the_check_waits_for_it(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                jobs = workflow(project_type, "loop-checks", **answers)[0]["jobs"]
                loop_jobs = loop_workflow(project_type, **answers)[0]["jobs"]
                plan = jobs["plan"]
                steps = plan["steps"]
                mode = next(index for index, step in enumerate(steps) if step.get("id") == "mode")
                parts = next(index for index, step in enumerate(steps) if step.get("id") == "parts")
                # The base asks for the task only when the project has one; the loop provides it.
                self.assertIn("grep -q '^ci:narrowed '", steps[mode]["run"])
                self.assertIn("mise run ci:narrowed", steps[mode]["run"])
                # ci:narrowed runs the pack under uv.
                self.assertTrue([step for step in steps[:mode] if step.get("uses", "").startswith("astral-sh/setup-uv@")])
                self.assertLess(mode, parts)
                # The parts step always runs and learns the mode: ci:parts swaps the test part. The output still falls
                # back to an empty list, since part's fromJSON('') would fail on the unset output.
                self.assertNotIn("if", steps[parts])
                self.assertEqual("${{ steps.mode.outputs.narrowed }}", steps[parts]["env"]["NARROWED"])
                self.assertEqual("${{ steps.parts.outputs.parts || '[]' }}", plan["outputs"]["parts"])
                self.assertIn("needs.plan.outputs.parts != '[]'", jobs["part"]["if"])
                self.assertNotIn("affected", jobs)  # the base knows no narrowed job
                self.assertEqual("${{ steps.mode.outputs.narrowed }}", loop_jobs["narrowed"]["outputs"]["narrowed"])
                self.assertEqual("mise run ci:narrowed", next(s for s in loop_jobs["narrowed"]["steps"] if s.get("id") == "mode")["run"])
                self.assertIn("needs.narrowed.outputs.narrowed == 'true'", loop_jobs["affected"]["if"])
                # loop-check is the loop's own required check: it waits for the narrowed run and reads its result.
                self.assertIn("affected", loop_jobs["loop-check"]["needs"])
                env = loop_jobs["loop-check"]["steps"][0]["env"]
                self.assertEqual("${{ needs.affected.result }}", env["AFFECTED"])

    def ci_parts(self, project: Path | None = None, **env: str) -> list[str]:
        """`mise run -q ci:parts` (CI's own call, so the project's [env] applies) in a rendered python project."""
        project = project or render("software/python")
        env = {"MISE_TRUSTED_CONFIG_PATHS": str(project), "MISE_TASK_RUN_AUTO_INSTALL": "false", **env}
        result = subprocess.run(["mise", "run", "-q", "ci:parts"], cwd=project, capture_output=True, text=True,
                                env={**{k: v for k, v in os.environ.items() if k in KEEP or k.startswith("UV_")}, **env})
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout.splitlines()[0])

    def test_narrowed_keeps_non_test_parts(self) -> None:
        plan = self.ci_parts(NARROWED="true", GITHUB_EVENT_NAME="pull_request")
        self.assertEqual(["check:lint", "check:secrets", "test:affected"], plan)
        self.assertNotIn("check:unit", plan)

    def test_a_project_with_another_test_part_name_says_which(self) -> None:
        # TEST_PART names a part the project has: it is the one swapped; a name it lacks swaps nothing.
        project = render("software/python")
        with (project / "mise.toml").open("a") as file:
            file.write('\n[tasks."check:slow"]\nrun = "true"\n')
        pr = dict(NARROWED="true", GITHUB_EVENT_NAME="pull_request")
        self.assertEqual(["check:lint", "check:secrets", "test:affected", "check:unit"], self.ci_parts(project, TEST_PART="check:slow", **pr))
        self.assertEqual(["check:lint", "check:secrets", "check:slow", "check:unit"], self.ci_parts(project, **{**pr, "NARROWED": "false"}, TEST_PART="check:slow"))
        self.assertEqual(["check:lint", "check:secrets", "check:slow", "test:affected"], self.ci_parts(project, **pr))  # the default name is swapped
        self.assertEqual(["check:lint", "check:secrets", "check:slow", "check:unit"], self.ci_parts(project, TEST_PART="check:other", **pr))

    def test_a_project_s_own_env_sets_the_test_part_for_ci_parts(self) -> None:
        project = render("software/python")
        (project / ".mise/conf.d/test-part.toml").write_text('[env]\nTEST_PART = "check:lint"\n')
        self.assertEqual(["test:affected", "check:secrets", "check:unit"],
                         self.ci_parts(project, NARROWED="true", GITHUB_EVENT_NAME="pull_request"))

    def test_narrowed_push_and_queue_entry_list_no_part(self) -> None:
        for event in ("push", "merge_group"):
            with self.subTest(event=event):
                self.assertEqual([], self.ci_parts(NARROWED="true", GITHUB_EVENT_NAME=event))

    def test_a_project_without_test_affected_keeps_its_test_part(self) -> None:
        self.assertEqual(["check:lint", "check:secrets", "check:unit"],
                         self.ci_parts(render("software/python", loop=False), NARROWED="true", GITHUB_EVENT_NAME="pull_request"))

    def test_narrowed_false_unchanged(self) -> None:
        for narrowed in ("false", ""):
            with self.subTest(narrowed=narrowed):
                self.assertEqual(["check:lint", "check:secrets", "check:unit"],
                                 self.ci_parts(NARROWED=narrowed, GITHUB_EVENT_NAME="pull_request"))

    def test_a_queue_entry_keeps_the_full_parts(self) -> None:
        ci, _ = workflow("software/python", merge_queue=True)
        loop_ci, _ = loop_workflow("software/python", merge_queue=True)
        self.assertIn("merge_group", ci[True])
        self.assertIn("merge_group", loop_ci[True])
        self.assertEqual("mise run ci:narrowed", next(s for s in loop_ci["jobs"]["narrowed"]["steps"] if s.get("id") == "mode")["run"])

    def push_step(self, **answers: object) -> dict:
        jobs = loop_workflow("software/python", **answers)[0]["jobs"]
        return next(s for s in jobs["affected"]["steps"] if s.get("name") == "Affected tests (push to the default branch)")

    def test_a_queue_repo_skips_the_affected_tests_on_a_push_the_queue_tested(self) -> None:
        # #321: without a merge queue the step is the pack's command alone, as before.
        self.assertEqual(f'uv run {AFFECTED} --base "$BEFORE"', self.push_step(merge_queue=False)["run"])
        queue = self.push_step(merge_queue=True)
        self.assertIn("mise run -q ci:queued", queue["run"])
        self.assertIn(f'uv run {AFFECTED} --base "$BEFORE"', queue["run"])
        self.assertEqual("${{ github.token }}", queue["env"]["GH_TOKEN"])
        jobs = loop_workflow("software/python", merge_queue=True)[0]["jobs"]
        self.assertEqual("read", jobs["affected"]["permissions"]["actions"])

        # The step's script, run against a fake `mise` that stands for ci:queued: a found run skips the tests and
        # writes the summary line; no run or a failed lookup (exit 1) runs them.
        for found, skips in (("https://github.com/o/r/actions/runs/7", True), (None, False)):
            with self.subTest(found=found), tempfile.TemporaryDirectory() as tmp:
                bin_dir = Path(tmp, "bin")
                bin_dir.mkdir()
                for name, body in (("mise", f'echo {found}\n' if found else "exit 1\n"), ("uv", 'echo "uv $*" >> "$LOG"\n')):
                    (bin_dir / name).write_text("#!/bin/sh\n" + body)
                    (bin_dir / name).chmod(0o755)
                summary, log = Path(tmp, "summary"), Path(tmp, "log")
                result = sh(queue["run"], Path(tmp), PATH=f"{bin_dir}:/usr/bin:/bin", BEFORE="abc",
                            GITHUB_STEP_SUMMARY=str(summary), LOG=str(log))
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(not skips, log.exists())
                if skips:
                    self.assertEqual(f"- affected tests: skipped, the merge queue tested this commit: {found}\n", summary.read_text())
                else:
                    self.assertFalse(summary.exists())
                    self.assertIn(f"uv run {AFFECTED} --base abc", log.read_text())

    def test_ci_queued_prints_only_a_found_merge_group_run_and_fails_open(self) -> None:
        run = task(render("software/python"), "ci:queued")
        url = "https://github.com/o/r/actions/runs/7"
        for name, gh, found in (("a run", f"echo {url}", True), ("no run", "echo", False), ("a failed lookup", "exit 1", False),
                                ("an error text", "echo 'HTTP 403: rate limited'", False), ("no gh", None, False)):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                bin_dir = Path(tmp, "bin")
                bin_dir.mkdir()
                if gh:
                    (bin_dir / "gh").write_text(f'#!/bin/sh\necho "$*" >> "$LOG"\n{gh}\n')
                    (bin_dir / "gh").chmod(0o755)
                log = Path(tmp, "log")
                result = sh(run, Path(tmp), PATH=f"{bin_dir}:/usr/bin:/bin", LOG=str(log), GITHUB_REPOSITORY="o/r", GITHUB_SHA="abc",
                            GITHUB_WORKFLOW_REF="o/r/.github/workflows/ci.yml@refs/heads/main")
                self.assertEqual(0 if found else 1, result.returncode, result.stderr)
                self.assertEqual(f"{url}\n" if found else "", result.stdout)
                if gh:
                    self.assertIn("repos/o/r/actions/workflows/ci.yml/runs?event=merge_group&status=success&head_sha=abc", log.read_text())

    # What reaches the restore and so needs `actions: read`: the script's restore and run, the tasks that run it
    # (test:changed, test:affected, any testmon: task but key and record, which never download) and the pack's selection.
    RESTORES = re.compile(
        r"testmon_data\.py\s+(restore|run)\b"
        r"|mise\s+run\s+(-\S+\s+)*(test:changed|test:affected|testmon:(?!key\b|record\b))"
        r"|affected-tests"
    )

    def restoring_jobs_without_actions_read(self, jobs: dict) -> list[str]:
        """Jobs with a step that calls the restore (directly, through test:changed or the pack's affected-tests
        selection) and no `actions: read`: the download then fails with a 403 in CI."""
        return [
            name for name, job in jobs.items()
            if any(self.RESTORES.search(step.get("run", "")) for step in job.get("steps", []))
            and job.get("permissions", {}).get("actions") != "read"
        ]

    def test_every_command_that_reaches_the_restore_is_seen_by_the_permission_check(self) -> None:
        for run in ("uv run python scripts/testmon_data.py restore", "python scripts/testmon_data.py run tests",
                    "mise run test:changed", "mise run --skip-tools test:affected", "mise run testmon:restore",
                    "uv run gatekeeper.py affected-tests --base HEAD^1"):
            with self.subTest(run=run):
                jobs = {"j": {"steps": [{"run": f"echo hi\n{run}"}], "permissions": {"contents": "read"}}}
                self.assertEqual(["j"], self.restoring_jobs_without_actions_read(jobs))
                jobs["j"]["permissions"]["actions"] = "read"
                self.assertEqual([], self.restoring_jobs_without_actions_read(jobs))
        for run in ("mise run testmon:key", "mise run testmon:record", "uv run python scripts/testmon_data.py key"):
            with self.subTest(run=run):  # these never download
                self.assertEqual([], self.restoring_jobs_without_actions_read({"j": {"steps": [{"run": run}]}}))

    def test_every_job_that_restores_testmon_data_has_actions_read(self) -> None:
        for merge_queue in (False, True):
            with self.subTest(merge_queue=merge_queue):
                loop_ci, text = loop_workflow("software/python", merge_queue=merge_queue)
                jobs = loop_ci["jobs"]
                self.assertEqual([], self.restoring_jobs_without_actions_read(jobs))
                self.assertEqual("read", jobs["affected"]["permissions"]["actions"])
                self.assertRegex(text, r"actions: read # to list and download")  # with its reason
                self.assertNotIn("actions", loop_ci["permissions"])  # per job, never the workflow
                # the check bites: without the line it names the job
                without = yaml.safe_load(re.sub(r"      actions: read #[^\n]*\n", "", text))
                self.assertEqual(["affected"], self.restoring_jobs_without_actions_read(without["jobs"]))

    def test_the_part_job_that_can_run_test_affected_has_the_grant_and_the_token(self) -> None:
        # A narrowed PR's test part is test:affected, which restores testmon data: gh needs actions: read and a token.
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                python = project_type == "software/python" or answers.get("language") == "python"
                part = workflow(project_type, "loop-checks", **answers)[0]["jobs"]["part"]
                self.assertEqual("read" if python else None, part["permissions"].get("actions"))
                run = next(s for s in part["steps"] if s.get("run") == 'mise run "$PART"')
                self.assertEqual("${{ github.token }}" if python else None, run["env"].get("GH_TOKEN"))
        # the same file with the loop off or on: turning the loop on or off never rewrites loop-checks.yml
        self.assertEqual(workflow("software/python", "loop-checks", loop=False)[1], workflow("software/python", "loop-checks")[1])

    def test_only_the_restoring_steps_of_a_python_project_get_the_github_token_and_the_grant(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                python = project_type == "software/python" or answers.get("language") == "python"
                job = loop_workflow(project_type, **answers)[0]["jobs"]["affected"]
                self.assertEqual("read" if python else None, job["permissions"].get("actions"))
                self.assertNotIn("GH_TOKEN", job.get("env", {}))  # the token is the restoring steps' alone
                with_token = [s["name"] for s in job["steps"] if "GH_TOKEN" in s.get("env", {})]
                self.assertEqual(["Affected tests (pull request)", "Affected tests (push to the default branch)"] if python else [], with_token)
                for step in job["steps"]:
                    if "GH_TOKEN" in step.get("env", {}):
                        self.assertEqual("${{ github.token }}", step["env"]["GH_TOKEN"])

    def test_the_push_to_the_default_branch_records_the_whole_fast_tier_and_uploads_it(self) -> None:
        for merge_queue in (False, True):
            with self.subTest(merge_queue=merge_queue):
                job = loop_workflow("software/python", merge_queue=merge_queue)[0]["jobs"]["testmon-data"]
                self.assertIn("github.event_name == 'push'", job["if"])
                self.assertEqual({"contents": "read"}, job["permissions"])
                runs = [step.get("run", "") for step in job["steps"]]
                self.assertIn("mise run testmon:record", runs)
                self.assertFalse(any("--cov" in run for run in runs))
                upload = job["steps"][-1]
                self.assertEqual("${{ always() }}", upload["if"])
                self.assertRegex(upload["uses"], r"^actions/upload-artifact@[0-9a-f]{40}$")
                self.assertEqual("testmon-${{ steps.key.outputs.key }}-${{ github.sha }}", upload["with"]["name"])
                self.assertEqual(".testmondata", upload["with"]["path"])
                self.assertIs(True, upload["with"]["include-hidden-files"])
                self.assertEqual(7, upload["with"]["retention-days"])
                self.assertIn("mise run testmon:key", "\n".join(runs))

    def test_only_python_projects_record_and_restore_testmon_data(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                python = project_type == "software/python" or answers.get("language") == "python"
                project = render(project_type, **answers)
                self.assertEqual(python, "testmon-data" in loop_workflow(project_type, **answers)[0]["jobs"])
                self.assertEqual(python, (project / "scripts/testmon_data.py").is_file())
                if python:
                    self.assertIn("testmon_data.py run", task(project, "test:changed"))
                    affected = task(project, "test:affected")  # the selector's lint and path set stay; the tests run through the restore
                    self.assertIn("scripts/affected_tests.py", affected)
                    self.assertIn("testmon_data.py run", affected)
                    self.assertIn(".testmondata*", (project / ".gitignore").read_text())

    def test_the_cloud_environment_allows_github_artifact_storage_and_nothing_broader(self) -> None:
        rendered = (render("software/python") / ".claude/claude-cloud-environment.json").read_text()
        hosts = json.loads(rendered)["network"]["allowed_hosts"]
        self.assertNotIn("mise.run", hosts)  # the pack adds mise's hosts itself (agent-skills#4013)
        self.assertTrue(hosts)
        for host in hosts:
            self.assertRegex(host, r"^productionresultssa\d+\.blob\.core\.windows\.net$")  # no wildcard
        self.assertLess(len(rendered.encode()), 9986)

    def narrowed(self, event: str, base: str | None, head: str | None, pack: bool = True,
                 env: dict[str, str] | None = None) -> str:
        """`ci:narrowed`'s answer in a repository whose HEAD^1 holds .gatekeeper.yml `base` and whose HEAD holds `head`."""
        project = render("software/python") if "ci:narrowed" not in _TASKS else Path()
        repo = Path(tempfile.mkdtemp(prefix="narrowed-repo-"))
        self.addCleanup(shutil.rmtree, repo, True)
        git(repo, "init", "-q")
        (repo / SCRIPTS).mkdir(parents=True)
        if pack:
            (repo / SCRIPTS / "gatekeeper.py").write_text(GATEKEEPER)
        for text in (base, head):
            if text is None:
                (repo / ".gatekeeper.yml").unlink(missing_ok=True)
            else:
                (repo / ".gatekeeper.yml").write_text(text)
            (repo / "touch").write_text(str(text))
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "--allow-empty", "-m", "x")
        result = sh(task(project, "ci:narrowed"), repo, GITHUB_EVENT_NAME=event, **(env or {}))
        self.assertEqual(0, result.returncode, result.stderr)
        self.last_stderr = result.stderr
        found = re.fullmatch(r"narrowed=(true|false)\n", result.stdout)
        self.assertIsNotNone(found, result.stdout)
        return found[1]

    def test_narrowing_is_the_packs_reading_of_the_policy_in_every_spelling(self) -> None:
        cases = (
            (NO_CHECKS, "false"),  # no checks section: the full gate
            (FULL, "false"),  # checks without affected: the full gate
            (NARROWED, "true"),
            ("checks:\n  changed: mise run check-fast\n", "true"),  # the gate left at its default
            (FULL + "  # changed: mise run check-fast\n", "false"),  # commented out while the selector is fixed
        )
        for text, expected in cases:
            for event in ("pull_request", "push"):
                with self.subTest(event=event, text=text):
                    self.assertEqual(expected, self.narrowed(event, text, text))

    def test_a_pr_reads_the_policy_from_its_base_and_a_push_from_the_tree(self) -> None:
        # A PR that adds checks.changed does not loosen its own gate.
        self.assertEqual("false", self.narrowed("pull_request", NO_CHECKS, NARROWED))
        self.assertEqual("false", self.narrowed("pull_request", None, NARROWED))  # the base has no .gatekeeper.yml
        self.assertEqual("false", self.narrowed("pull_request", FULL, NARROWED))
        self.assertEqual("true", self.narrowed("pull_request", NARROWED, NO_CHECKS))
        self.assertEqual("true", self.narrowed("push", NO_CHECKS, NARROWED))  # main's own tree
        self.assertEqual("false", self.narrowed("push", NARROWED, None))

    def test_only_a_pr_or_a_push_narrows_and_an_unreadable_pack_means_full(self) -> None:
        for event in ("schedule", "merge_group", "workflow_dispatch"):
            with self.subTest(event=event):
                self.assertEqual("false", self.narrowed(event, NARROWED, NARROWED))
        self.assertEqual("false", self.narrowed("pull_request", NARROWED, NARROWED, pack=False))

    def test_a_python3_without_pyyaml_still_narrows_and_a_failing_pack_warns(self) -> None:
        # The first python3 on PATH cannot import yaml, as on a runner image, a mise python or a clean venv.
        bin_dir = Path(tempfile.mkdtemp(prefix="no-yaml-"))
        self.addCleanup(shutil.rmtree, bin_dir, True)
        (bin_dir / "yaml.py").write_text("raise ImportError('no PyYAML here')\n")
        (bin_dir / "python3").write_text(f'#!/bin/sh\nPYTHONPATH="{bin_dir}" exec "{sys.executable}" "$@"\n')
        (bin_dir / "python3").chmod(0o755)
        path = f"{bin_dir}:{os.environ['PATH']}"
        probe = subprocess.run(["python3", "-c", "import yaml"], env={"PATH": path}, capture_output=True)
        self.assertNotEqual(0, probe.returncode)  # the premise
        for event in ("pull_request", "push"):
            with self.subTest(event=event):
                self.assertEqual("true", self.narrowed(event, NARROWED, NARROWED, env={"PATH": path}))
                self.assertNotIn("::warning::", self.last_stderr)
        # A pack that cannot answer runs the full check, and says why.
        self.assertEqual("false", self.narrowed("push", NARROWED, NARROWED, pack=False))
        self.assertIn("::warning::ci:narrowed ran the full check", self.last_stderr)
        # So does a .gatekeeper.yml the pack refuses: the warning carries the pack's reason.
        for event in ("pull_request", "push"):
            with self.subTest(event=event, text=REFUSED):
                self.assertEqual("false", self.narrowed(event, REFUSED, REFUSED))
                self.assertIn("::warning::ci:narrowed ran the full check", self.last_stderr)
                self.assertIn("outside a section", self.last_stderr)

    def check(self, **env: str) -> subprocess.CompletedProcess[str]:
        run = task(render("software/python") if "ci:check" not in _TASKS else Path(), "ci:check")
        return sh(run, Path(tempfile.gettempdir()), **env)

    def loop_check(self, **env: str) -> subprocess.CompletedProcess[str]:
        steps = loop_workflow("software/python")[0]["jobs"]["loop-check"]["steps"]
        return sh(steps[0]["run"], Path(tempfile.gettempdir()), **env)

    def test_loop_check_fails_when_the_narrowed_run_or_the_nightly_failed_or_was_cancelled(self) -> None:
        for job in ("NARROWED", "AFFECTED", "NIGHTLY"):
            for result in ("failure", "cancelled"):
                with self.subTest(job=job, result=result):
                    env = {"NARROWED": "success", "AFFECTED": "skipped", "NIGHTLY": "skipped", job: result}
                    self.assertNotEqual(0, self.loop_check(**env).returncode)

    def test_loop_check_passes_when_its_jobs_passed_or_did_not_run(self) -> None:
        for affected in ("success", "skipped"):
            done = self.loop_check(NARROWED="success", AFFECTED=affected, NIGHTLY="skipped")
            self.assertEqual(0, done.returncode)

    def test_check_does_not_know_the_narrowed_run(self) -> None:
        # CI's own check reads only the plan and the parts: the narrowed run is the loop's check.
        done = self.check(PLAN="success", PARTS="skipped", PLANNED="[]", AFFECTED="failure")
        self.assertEqual((0, "the plan listed no check: part\n"), (done.returncode, done.stdout))
        done = self.check(PLAN="success", PARTS="success", PLANNED='["check:unit"]')
        self.assertEqual((0, "every check: part passed\n"), (done.returncode, done.stdout))

    def last_green(self, gh: str) -> subprocess.CompletedProcess[str]:
        """`ci:last-green` in a repository of two commits, with a `gh` that runs the shell text `gh`."""
        bin_dir = Path(tempfile.mkdtemp(prefix="stub-gh-"))
        repo = Path(tempfile.mkdtemp(prefix="last-green-repo-"))
        for directory in (bin_dir, repo):
            self.addCleanup(shutil.rmtree, directory, True)
        (bin_dir / "gh").write_text(f"#!/bin/sh\n{gh}\n")
        (bin_dir / "gh").chmod(0o755)
        git(repo, "init", "-q")
        for name in ("first", "second"):
            (repo / name).write_text(name)
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "--allow-empty", "-m", name)
        self.root_commit = git(repo, "rev-list", "--max-parents=0", "HEAD")
        run = task(render("software/python") if "ci:last-green" not in _TASKS else Path(), "ci:last-green")
        return sh(run, repo, **{"PATH": f"{bin_dir}:{os.environ['PATH']}"}, GITHUB_REPOSITORY="o/r",
                  GITHUB_WORKFLOW_REF="o/r/.github/workflows/ci.yml@refs/heads/main", GITHUB_SHA=git(repo, "rev-parse", "HEAD"))

    def test_last_green_is_the_newest_green_nightlys_commit_else_the_first_commit(self) -> None:
        green = "a" * 40
        found = self.last_green(f'echo "$@" >&2; echo {green}')
        self.assertEqual((0, green + "\n"), (found.returncode, found.stdout))
        # It asks for this workflow's successful scheduled runs.
        self.assertIn("repos/o/r/actions/workflows/ci.yml/runs?event=schedule&status=success", found.stderr)
        none = self.last_green("exit 0")  # no earlier green run: the jq filter prints nothing
        self.assertEqual((0, self.root_commit + "\n"), (none.returncode, none.stdout))

    def test_a_failed_lookup_fails_the_step_instead_of_listing_every_merge(self) -> None:
        failed = self.last_green("echo 'HTTP 502' >&2; exit 1")
        self.assertNotEqual(0, failed.returncode)
        self.assertIn("::error::", failed.stderr)
        self.assertEqual("", failed.stdout)

    def test_the_policy_narrows_ci_and_seeds_a_selector_per_language(self) -> None:
        for project_type, answers in (("software/python", {}), ("software/node", {}), ("software/java", {}),
                                      ("ai/mcp", {"language": "python"}), ("ai/mcp", {"language": "node"})):
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                loop = (project / ".agents/loop.md").read_text()
                self.assertIn("`checks.changed`", loop)
                self.assertIn("Without `checks.changed` every gate", loop)  # the way back to the full gate
                self.assertNotIn("which this seed leaves out", loop)
                checks = yaml.safe_load((project / ".gatekeeper.yml").read_text())["checks"]
                self.assertEqual("mise run test:affected", checks["changed"])  # a single mise task
                self.assertEqual("mise run check:all", checks["full"])
                tasks = mise_config(project)["tasks"]
                run = tasks["test:affected"]["run"]
                self.assertIn("mise run --skip-tools check:lint", run)  # the whole-repo lints (and tsc for node)
                node = project_type == "software/node" or answers.get("language") == "node"
                python = project_type == "software/python" or answers.get("language") == "python"
                if node:  # a base-relative selector, no ponytail
                    self.assertIn('npx vitest run --changed "$base"', run)
                    self.assertIn("GATE_BASE", run)
                elif python:  # the rendered selector, no ponytail (#189)
                    self.assertIn('python scripts/affected_tests.py "$base"', run)
                    self.assertIn("GATE_BASE", run)
                    self.assertTrue((project / "scripts/affected_tests.py").is_file())
                    self.assertNotIn("ponytail", tasks_comment(project, "test:affected"))
                    self.assertNotIn("#2217", loop)
                else:  # no base-relative selector: the whole unit suite, ponytail naming the pack's selector
                    self.assertNotIn("testmon", run)
                    self.assertIn("kzarzycki/agent-skills#2217", tasks_comment(project, "test:affected"))

    def test_the_seeded_command_is_left_out_where_no_task_backs_it(self) -> None:
        for project_type, answers in (("data/dbt", {}), ("infra/terraform", {})):
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                checks = yaml.safe_load((project / ".gatekeeper.yml").read_text())["checks"]
                self.assertEqual({"full": "mise run check:all"}, checks)
                self.assertIn("Set your selector's command there", (project / ".agents/loop.md").read_text())

    def test_the_seed_paragraph_is_gone_with_ci_off(self) -> None:
        project = render("software/python", include_ci=False)
        loop = (project / ".agents/loop.md").read_text()
        policy = yaml.safe_load((project / ".gatekeeper.yml").read_text())
        self.assertEqual({"full": "mise run check:all"}, policy["checks"])
        self.assertNotIn("`checks.changed`", loop)
        # No CI is no key: the gatekeeper's local-ci record is the merge proof without one (#252).
        self.assertNotIn("ci", policy.get("loop", {}))
        for name in (".gatekeeper.yml", ".agents/loop.yml", ".agents/loop.md"):
            self.assertIsNone(re.search(r"^\s*(loop\.)?ci:\s*false", (project / name).read_text(), re.M), name)

    def test_without_the_loop_ci_is_unchanged(self) -> None:
        for answers in ({"loop": False}, {"include_engineering_workflow": False}, {"include_agent_layer": False}):
            with self.subTest(**answers):
                ci, text = workflow("software/python", **answers)
                called, called_text = workflow("software/python", "loop-checks", **answers)
                self.assertEqual(["loop"], list(ci["jobs"]))
                self.assertEqual(["plan", "part", "lint", "check"], list(called["jobs"]))
                self.assertNotIn("schedule", ci[True])
                for text in (text, called_text):
                    self.assertNotIn("affected-tests", text)
                    self.assertNotIn("nightly.py", text)

    def test_a_rendered_workflow_passes_actionlint_and_zizmor(self) -> None:
        # The caller and the workflow it calls together: actionlint checks the call against the called file.
        project = render("software/python")
        for linter, args in (("actionlint", ()), ("zizmor", ("--offline",))):
            with self.subTest(linter=linter):
                result = subprocess.run(
                    [MISE, "exec", linter_tool(project, linter), "--", linter, *args, *CI_PAIR],
                    cwd=project, capture_output=True, text=True,
                )
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)


    def test_a_loop_off_workflow_of_every_template_passes_actionlint_and_zizmor(self) -> None:
        seen = set()
        for project_type, answers in LEAVES:
            project = render(project_type, loop=False, **answers)
            if not (project / ".github/workflows/ci.yml").exists():
                continue
            seen.add(project_type)
            for linter, args in (("actionlint", ()), ("zizmor", ("--offline",))):
                with self.subTest(template=project_type, linter=linter):
                    pair = [path for path in CI_PAIR if (project / path).exists()]
                    result = subprocess.run(
                        [MISE, "exec", linter_tool(project, linter), "--", linter, *args, *pair],
                        cwd=project, capture_output=True, text=True,
                    )
                    self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertGreaterEqual(len(seen), 3)

class LintFloorTests(unittest.TestCase):
    """Every PR push lints the changed files: its own job, no tests, no build, whatever gates the rest."""

    def test_lint_job_is_ungated_runs_no_tests_and_is_required(self) -> None:
        for answers in ({}, {"merge_queue": True}, {"loop": False}):
            with self.subTest(**answers):
                project = render("software/python", **answers)
                jobs = yaml.safe_load((project / ".github/workflows/loop-checks.yml").read_text())["jobs"]
                lint = jobs["lint"]
                self.assertNotIn("needs", lint)  # not behind plan, narrowing or a part
                self.assertEqual("${{ !github.event.pull_request.draft }}", lint["if"])
                self.assertEqual(["mise run setup:dev", "mise run check:lint"],
                                 [step["run"] for step in lint["steps"] if "run" in step])
                self.assertIn("LINT_BASE", lint["env"])
                self.assertEqual(0, lint["steps"][0]["with"]["fetch-depth"])
                if not (project / ".github/rulesets/loop-merge-queue.json").exists():
                    continue  # loop off: no ruleset
                ruleset = json.loads((project / ".github/rulesets/loop-merge-queue.json").read_text())
                [checks] = [r["parameters"]["required_status_checks"] for r in ruleset["rules"] if r["type"] == "required_status_checks"]
                self.assertIn("loop / lint", [c["context"] for c in checks])  # ci.yml's job `loop` calls it

    def test_queue_gated_project_keeps_lint_on_pull_requests(self) -> None:
        project = render("software/python", merge_queue=True)
        ci = yaml.safe_load((project / ".github/workflows/ci.yml").read_text())
        self.assertIn("pull_request", ci[True])
        self.assertIn("merge_group", ci[True])
        lint = yaml.safe_load((project / ".github/workflows/loop-checks.yml").read_text())["jobs"]["lint"]
        self.assertIn("github.event.merge_group.base_sha", lint["env"]["LINT_BASE"])
        self.assertNotIn("github.event_name", lint.get("if", ""))

    def test_check_lint_has_no_path_filter(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type):
                filters = yaml.safe_load((render(project_type, **answers) / ".github/check-paths.yml").read_text())
                self.assertNotIn("check:lint", filters)

    def test_check_lint_lints_only_files_changed_since_the_base(self) -> None:
        # a stand-in pre-commit logs its arguments: which files a range or --all-files names is pre-commit's own business
        project = render("software/python", include_agent_layer=False)
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

        def git(*args: str) -> str:
            return subprocess.run(["git", *args], cwd=project, env=env, check=True, capture_output=True, text=True).stdout.strip()

        git("-c", "init.templateDir=", "init", "-q", "-b", "main")
        git("add", "-A")
        git("commit", "-q", "--no-verify", "-m", "chore: base")
        base = git("rev-parse", "HEAD")
        git("checkout", "-qb", "topic")
        git("commit", "-q", "--no-verify", "--allow-empty", "-m", "chore: change")
        git("checkout", "-q", "main")
        git("commit", "-q", "--no-verify", "--allow-empty", "-m", "chore: main moved on")
        git("checkout", "-q", "topic")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp, "log")
            stub = Path(tmp, "pre-commit")
            stub.write_text('#!/bin/sh\necho "$*" >> "$LOG"\ncase "$*" in *commit-msg*) ;; *) exit "${STUB_EXIT:-0}" ;; esac\n')
            stub.chmod(0o755)

            def lint(base: str | None, code: str = "0") -> tuple[int, list[str]]:
                log.unlink(missing_ok=True)
                done = subprocess.run(
                    [MISE, "run", "--skip-tools", "check:lint"], cwd=project, capture_output=True, text=True,
                    env={**env, "PATH": f"{tmp}:{env['PATH']}", "LOG": str(log), "STUB_EXIT": code, "MISE_DISABLE_TOOLS": "pre-commit",
                         "MISE_TRUSTED_CONFIG_PATHS": str(project), **({"LINT_BASE": base} if base else {})})
                return done.returncode, log.read_text().splitlines()

            whole = "run --all-files"
            code, calls = lint("main")
            self.assertEqual((0, f"run --from-ref {base} --to-ref HEAD"), (code, calls[0]))  # the merge base, not main's tip
            self.assertIn("conventional-pre-commit", calls[1])  # then the lint: tasks, here the branch's commit messages
            self.assertEqual((0, whole), (lint(None)[0], lint(None)[1][0]))  # no base: the whole repo, as a local run
            self.assertEqual(whole, lint("0" * 40)[1][0])  # a base git can't resolve: the whole repo
            self.assertEqual(1, lint("main", "1")[0])  # a failed hook fails the range run too
            code, calls = lint(None, "1")
            self.assertEqual((1, 2), (code, len(calls)))  # a failed hook fails it, after the lint: tasks ran


class RootCiTiersTest(unittest.TestCase):
    """The template's own ci.yml (#258): a PR and a push run the fast tier, plus the slow tests a critical path selects;
    a nightly and a manual run run every test. Each job's selection step runs here as the runner runs it."""

    def jobs(self) -> dict:
        return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]

    def selection(self, job: str, event: str, base: str | None = None) -> list[str]:
        """The step's `tests` output, split; its raw value is the selection joined by single spaces, so an empty one
        is `''`, which verify-slow's guard reads."""
        [step] = [step for step in self.jobs()[job]["steps"] if step.get("id") == "select"]
        payload = {"pull_request": {"base": {"sha": base}}} if event == "pull_request" else {"before": base} if event == "push" else {}
        github = {"event_name": event, "event": payload}
        env = {name: "" if (value := evaluate(str(expression), github)) is None else str(value)
               for name, expression in step["env"].items()}
        with tempfile.TemporaryDirectory() as tmp:
            script, output = Path(tmp) / "step.sh", Path(tmp) / "output"
            script.write_text(step["run"])
            output.touch()
            # GitHub's default shell for a run step
            subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)], cwd=ROOT, check=True,
                           capture_output=True, text=True, env={**os.environ, **env, "GITHUB_OUTPUT": str(output)})
            [line] = output.read_text().splitlines()
        name, _, value = line.partition("=")
        self.assertEqual("tests", name)
        self.assertEqual(" ".join(value.split()), value)
        return value.split()

    def test_a_pr_and_a_push_run_the_fast_tier_of_what_their_base_diff_touches(self) -> None:
        head = git(ROOT, "rev-parse", "HEAD")  # no change against itself: the fast tier's fallback, no slow test
        for event in ("pull_request", "push"):
            with self.subTest(event=event):
                self.assertEqual(root_selector.select([], "fast"), self.selection("verify", event, head))
                self.assertEqual([], self.selection("verify-slow", event, head))
                # a base git can't diff against: every module, and so every slow test too
                self.assertEqual(root_selector.select(None, "fast"), self.selection("verify", event, "deadbeef" * 5))
                self.assertEqual(root_selector.select(None, "slow"), self.selection("verify-slow", event, "deadbeef" * 5))

    def test_a_nightly_and_a_manual_run_select_every_test_across_the_two_jobs(self) -> None:
        for event in ("schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                fast, slow = self.selection("verify", event), self.selection("verify-slow", event)
                self.assertEqual(root_selector.select(None, "fast"), fast)
                self.assertEqual(root_selector.select(None, "slow"), slow)
                self.assertTrue(slow)
                self.assertFalse(set(fast) & set(slow))

    def test_each_job_runs_its_selection_and_verify_slow_stops_after_an_empty_one(self) -> None:
        jobs = self.jobs()
        for job in ("verify", "verify-slow"):
            steps = jobs[job]["steps"]
            [run] = [step for step in steps if "unittest" in step.get("run", "")]
            self.assertEqual("${{ steps.select.outputs.tests }}", run["env"]["TESTS"])
            self.assertIn("$TESTS", run["run"])
            self.assertLess([s.get("id") for s in steps].index("select"), steps.index(run))
        steps = jobs["verify-slow"]["steps"]
        after = steps[[step.get("id") for step in steps].index("select") + 1:]
        self.assertTrue(after)
        for step in after:
            with self.subTest(step=step.get("name") or step.get("uses")):
                self.assertEqual("${{ steps.select.outputs.tests != '' }}", step["if"])

    def test_verify_caches_the_hook_environments_per_version_of_the_examples_hook_config(self) -> None:
        [cache] = [step for step in self.jobs()["verify"]["steps"] if step.get("uses", "").startswith("actions/cache@")]
        self.assertEqual("~/.cache/pre-commit", cache["with"]["path"])
        config = "examples/agent-layer-mvp/.pre-commit-config.yaml"
        self.assertTrue((ROOT / config).is_file())
        self.assertIn(f"hashFiles('{config}')", cache["with"]["key"])  # a hook bump builds afresh, not over stale envs

    def test_verify_is_sized_for_the_fast_tier_and_a_red_slow_tier_reports_nightly(self) -> None:
        jobs = self.jobs()
        self.assertLessEqual(jobs["verify"]["timeout-minutes"], 18)
        self.assertLess(jobs["verify"]["timeout-minutes"], jobs["verify-slow"]["timeout-minutes"])
        self.assertIn("verify-slow", jobs["nightly-red"]["needs"])


if __name__ == "__main__":
    unittest.main()
