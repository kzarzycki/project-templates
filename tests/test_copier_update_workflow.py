"""Tests for the manual Copier update workflow (#228) and Renovate as the scheduled updater (#443).

Executes the rendered `.github/workflows/copier-update.yml` step scripts directly against local git
repos and a stubbed `gh` CLI so mutations to the workflow logic are caught directly.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import LEAVES, ROOT, render
from tests.test_workflow_policy import ghalint, load


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _parse_github_output(path: Path) -> dict[str, str]:
    outputs: dict[str, str] = {}
    if not path.is_file():
        return outputs
    lines = path.read_text().splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if "<<" in line:
            key, delim = line.split("<<", 1)
            buf = []
            i += 1
            while i < len(lines) and lines[i] != delim:
                buf.append(lines[i])
                i += 1
            outputs[key] = "\n".join(buf)
        elif "=" in line:
            key, val = line.split("=", 1)
            outputs[key] = val
        i += 1
    return outputs


def _make_gh_stub(bin_dir: Path, log_path: Path, open_pr_number: str = "", create_error: str = "") -> None:
    stub = bin_dir / "gh"
    stub.write_text(
        f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
log = Path({str(log_path)!r})
args = sys.argv[1:]
with log.open("a") as f:
    f.write(json.dumps(args) + "\\n")
if args[:2] == ["pr", "list"]:
    print({open_pr_number!r})
if args[:2] == ["pr", "create"] and {create_error!r}:
    sys.exit({create_error!r})
"""
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)


def _run_workflow_steps(
    workflow_path: Path,
    consumer: Path,
    canonical_src: str,
    gh_log: Path,
    tmp: Path,
    *,
    open_pr_number: str = "",
    create_error: str = "",
) -> tuple[dict[str, str], list[list[str]]]:
    data = load(workflow_path)
    steps = {s["name"]: s for s in data["jobs"]["update"]["steps"]}
    update_script = steps["Run copier update and classify conflicts"]["run"]
    pr_script = steps["Open or update rolling pull request"]["run"]

    gh_bin = tmp / "gh-bin"
    gh_bin.mkdir(parents=True, exist_ok=True)
    _make_gh_stub(gh_bin, gh_log, open_pr_number=open_pr_number, create_error=create_error)
    gh_out = tmp / "github_output.txt"
    gh_out.write_text("")

    env = {
        **os.environ,
        "PATH": f"{gh_bin}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(gh_out),
        "UPDATE_BRANCH": "chore/copier-update",
        "CANONICAL_SRC_PATH": canonical_src,
        "GH_TOKEN": "test-token",
    }
    subprocess.run(["bash", "-c", update_script], cwd=consumer, env=env, check=True, capture_output=True, text=True)
    outputs = _parse_github_output(gh_out)

    if outputs.get("changed") == "true":
        pr_env = {
            **env,
            "CONFLICT_LABEL": "template-sync",
            "VERSION": outputs.get("version", ""),
            "DEFAULT_BRANCH": outputs.get("default_branch", "main"),
            "HAS_CONFLICTS": outputs.get("has_conflicts", "false"),
            "CONFLICT_FILES": outputs.get("conflict_files", ""),
        }
        subprocess.run(["bash", "-c", pr_script], cwd=consumer, env=pr_env, check=True, capture_output=True, text=True)

    calls = [json.loads(line) for line in gh_log.read_text().splitlines()] if gh_log.is_file() else []
    return outputs, calls


def _setup_template_and_consumer(
    root: Path,
    *,
    consumer_edit: str | None = None,
    readme_text: str | None = None,
    corrupt_src_path: str | None = None,
) -> tuple[Path, Path, Path]:
    tpl = root / "template"
    tpl.mkdir()
    _git(tpl, "init", "-q", "-b", "main")
    _git(tpl, "config", "user.email", "test@example.com")
    _git(tpl, "config", "user.name", "Test")

    (tpl / "copier.yml").write_text("_templates_suffix: .jinja\nname:\n  type: str\n  default: demo\n")
    (tpl / ".copier-answers.yml.jinja").write_text("{{ _copier_answers|to_nice_yaml }}\n")
    (tpl / "notes.txt.jinja").write_text("line1: {{ name }}\nline2: v1\n")
    _git(tpl, "add", "-A")
    _git(tpl, "commit", "-q", "-m", "v1")
    _git(tpl, "tag", "v1.0.0")

    origin = root / "origin.git"
    _git(root, "init", "-q", "--bare", "-b", "main", str(origin))

    dest = root / "consumer"
    subprocess.run(
        ["copier", "copy", "--defaults", "--trust", "--vcs-ref", "v1.0.0", str(tpl), str(dest)],
        check=True,
        capture_output=True,
        text=True,
    )
    _git(dest, "init", "-q", "-b", "main")
    _git(dest, "config", "user.email", "test@example.com")
    _git(dest, "config", "user.name", "Test")
    _git(dest, "remote", "add", "origin", str(origin))
    if readme_text is not None:
        (dest / "README.md").write_text(readme_text)
    if consumer_edit is not None:
        (dest / "notes.txt").write_text(consumer_edit)
    if corrupt_src_path is not None:
        ans = dest / ".copier-answers.yml"
        ans.write_text(ans.read_text().replace(str(tpl), corrupt_src_path))
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", "init")
    _git(dest, "push", "-q", "-u", "origin", "main")

    # Release v1.1.0 modifying line2
    (tpl / "notes.txt.jinja").write_text("line1: {{ name }}\nline2: v2\n")
    _git(tpl, "add", "-A")
    _git(tpl, "commit", "-q", "-m", "v2")
    _git(tpl, "tag", "v1.1.0")

    return tpl, origin, dest


class CopierUpdateWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered_python = render("software/python", loop=True)
        cls.workflow = cls.rendered_python / ".github/workflows/copier-update.yml"

    def test_every_leaf_renders_valid_copier_update_workflow(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type):
                project = render(project_type, loop=True, **answers)
                wf = project / ".github/workflows/copier-update.yml"
                self.assertTrue(wf.is_file(), f"missing workflow in {project_type}")
                data = load(wf)
                self.assertEqual(["workflow_dispatch"], list(data["on"]))
                job = data["jobs"]["update"]
                self.assertIsInstance(job.get("timeout-minutes"), int)
                self.assertEqual({"contents": "write", "pull-requests": "write"}, job["permissions"])
                result = ghalint(project)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_every_leaf_leaves_renovate_copier_manager_enabled(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type):
                project = render(project_type, loop=True, **answers)
                config = json.loads((project / "renovate.json").read_text())
                self.assertNotIn("copier", config)  # no manager-level override, so Renovate's default (on) applies
                self.assertIn("copier", [m for r in config["packageRules"] for m in r.get("matchManagers", [])])

    def test_neither_update_workflow_has_a_schedule(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type):
                project = render(project_type, loop=True, include_agent_layer=True, **answers)
                for name in ("copier-update.yml", "renovate.yml"):
                    self.assertEqual(["workflow_dispatch"], list(load(project / ".github/workflows" / name)["on"]), name)

    def test_readme_documents_setup_and_workflow_permission(self) -> None:
        readme = (ROOT / "README.md").read_text()
        self.assertIn("## Manual Copier update workflow", readme)
        self.assertIn("copier update --defaults --trust --conflict inline", readme)
        self.assertIn("template-sync", readme)
        self.assertIn("COPIER_UPDATE_TOKEN", readme)
        self.assertIn("workflows: write", readme)

    def test_workflow_clean_update_and_setext_heading_open_ready_pr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            tpl, _origin, dest = _setup_template_and_consumer(
                tmp,
                readme_text="My Project\n==========\n\nBody text.\n",
            )
            outputs, calls = _run_workflow_steps(self.workflow, dest, str(tpl), tmp / "gh.log", tmp)
            self.assertEqual("true", outputs["changed"])
            self.assertEqual("false", outputs["has_conflicts"])
            self.assertEqual("v1.1.0", outputs["version"])
            create_calls = [c for c in calls if c[:2] == ["pr", "create"]]
            self.assertEqual(1, len(create_calls), calls)
            self.assertNotIn("--draft", create_calls[0])
            self.assertIn("chore(template): update project-templates to v1.1.0", create_calls[0])

    def test_workflow_conflict_opens_draft_pr_with_template_sync_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            tpl, _origin, dest = _setup_template_and_consumer(
                tmp,
                consumer_edit="line1: demo\nline2: consumer-custom\n",
            )
            outputs, calls = _run_workflow_steps(self.workflow, dest, str(tpl), tmp / "gh.log", tmp)
            self.assertEqual("true", outputs["changed"])
            self.assertEqual("true", outputs["has_conflicts"])
            self.assertEqual("notes.txt", outputs["conflict_files"])
            create_calls = [c for c in calls if c[:2] == ["pr", "create"]]
            self.assertEqual(1, len(create_calls), calls)
            self.assertIn("--draft", create_calls[0])
            self.assertIn("--label", create_calls[0])
            self.assertIn("template-sync", create_calls[0])

    def test_workflow_hooks_cannot_block_the_draft_conflict_pr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            tpl, origin, dest = _setup_template_and_consumer(tmp, consumer_edit="line1: demo\nline2: consumer-custom\n")
            for name in ("pre-commit", "commit-msg", "pre-push"):
                hook = dest / ".git/hooks" / name
                hook.write_text("#!/bin/sh\necho 'InvalidConfigError' >&2\nexit 1\n")
                hook.chmod(0o755)
            outputs, calls = _run_workflow_steps(self.workflow, dest, str(tpl), tmp / "gh.log", tmp)
            self.assertEqual("true", outputs["has_conflicts"])
            self.assertIn("--draft", next(c for c in calls if c[:2] == ["pr", "create"]))
            _git(origin, "rev-parse", "refs/heads/chore/copier-update")

    def test_workflow_names_the_setting_and_secret_when_pr_creation_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            tpl, _origin, dest = _setup_template_and_consumer(tmp)
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                _run_workflow_steps(
                    self.workflow, dest, str(tpl), tmp / "gh.log", tmp,
                    create_error="GraphQL: GitHub Actions is not permitted to create or approve pull requests (createPullRequest)",
                )
            self.assertIn("::error", raised.exception.stdout)
            self.assertIn("Allow GitHub Actions to create and approve pull requests", raised.exception.stdout)
            self.assertIn("COPIER_UPDATE_TOKEN", raised.exception.stdout)

    def test_workflow_names_the_secret_when_the_push_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            tpl, origin, dest = _setup_template_and_consumer(tmp)
            hook = origin / "hooks/pre-receive"
            hook.write_text("#!/bin/sh\necho 'refusing to allow a GitHub App to create or update workflow without `workflows` permission' >&2\nexit 1\n")
            hook.chmod(0o755)
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                _run_workflow_steps(self.workflow, dest, str(tpl), tmp / "gh.log", tmp)
            self.assertIn("::error", raised.exception.stdout)
            self.assertIn("COPIER_UPDATE_TOKEN", raised.exception.stdout)
            self.assertFalse((tmp / "gh.log").is_file())

    def test_workflow_uses_the_update_token_for_checkout_push_and_pr(self) -> None:
        steps = load(self.workflow)["jobs"]["update"]["steps"]
        tokens = [s["with"]["token"] for s in steps if "token" in s.get("with", {})]
        tokens += [s["env"]["GH_TOKEN"] for s in steps if "GH_TOKEN" in s.get("env", {})]
        self.assertEqual(["${{ secrets.COPIER_UPDATE_TOKEN || secrets.RENOVATE_TOKEN || github.token }}"] * 3, tokens)

    def test_workflow_normalizes_local_src_path_before_updating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            tpl, _origin, dest = _setup_template_and_consumer(
                tmp,
                corrupt_src_path="/Users/dev/nonexistent-project-templates",
            )
            outputs, _calls = _run_workflow_steps(self.workflow, dest, str(tpl), tmp / "gh.log", tmp)
            self.assertEqual("true", outputs["changed"])
            self.assertEqual("false", outputs["has_conflicts"])
            answers = yaml.safe_load((dest / ".copier-answers.yml").read_text())
            self.assertEqual(str(tpl), answers["_src_path"])
            self.assertEqual("v1.1.0", answers["_commit"])

    def test_workflow_does_not_clobber_human_resolution_on_rolling_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            tpl, origin, dest = _setup_template_and_consumer(
                tmp,
                consumer_edit="line1: demo\nline2: consumer-custom\n",
            )
            # Run 1 opens the Draft conflict branch on origin
            outputs1, _ = _run_workflow_steps(self.workflow, dest, str(tpl), tmp / "gh1.log", tmp / "run1")
            self.assertEqual("true", outputs1["has_conflicts"])

            # A human resolves the conflict and pushes to chore/copier-update
            (dest / "notes.txt").write_text("line1: demo\nline2: resolved-by-human\n")
            _git(dest, "config", "user.name", "Human Dev")
            _git(dest, "config", "user.email", "human@example.com")
            _git(dest, "add", "notes.txt")
            _git(dest, "commit", "-q", "-m", "resolve template conflict by hand")
            _git(dest, "push", "-q", "origin", "chore/copier-update")
            human_sha = _git(dest, "rev-parse", "HEAD").stdout.strip()

            # Run 2 (a later manual run while PR #42 is still open) — must NOT overwrite human_sha
            _git(dest, "checkout", "-q", "main")
            _git(dest, "fetch", "-q", "origin")
            outputs2, calls2 = _run_workflow_steps(
                self.workflow, dest, str(tpl), tmp / "gh2.log", tmp / "run2", open_pr_number="42"
            )
            self.assertEqual("false", outputs2["changed"])
            self.assertEqual([["pr", "list"]], [c[:2] for c in calls2])
            remote_sha = _git(origin, "rev-parse", "refs/heads/chore/copier-update").stdout.strip()
            self.assertEqual(human_sha, remote_sha)

            # Run 3 (PR #42 merged/closed, remote branch kept on origin as GitHub defaults,
            # and a new template release v1.2.0 ships) — must NOT stay stuck forever (F6)
            (tpl / "notes.txt.jinja").write_text("line1: {{ name }}\nline2: v2\nline3: v3\n")
            _git(tpl, "add", "-A")
            _git(tpl, "commit", "-q", "-m", "v3")
            _git(tpl, "tag", "v1.2.0")

            _git(dest, "checkout", "-q", "main")
            _git(dest, "fetch", "-q", "origin")
            outputs3, calls3 = _run_workflow_steps(
                self.workflow, dest, str(tpl), tmp / "gh3.log", tmp / "run3", open_pr_number=""
            )
            self.assertEqual("true", outputs3["changed"])
            self.assertEqual("v1.2.0", outputs3["version"])
            self.assertIn(["pr", "create"], [c[:2] for c in calls3])
            new_remote_sha = _git(origin, "rev-parse", "refs/heads/chore/copier-update").stdout.strip()
            self.assertNotEqual(human_sha, new_remote_sha)


if __name__ == "__main__":
    unittest.main()
