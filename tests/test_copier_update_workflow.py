"""Tests for the reusable automated Copier update workflow (#228)."""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import LEAVES, ROOT, render
from tests.test_workflow_policy import ghalint, load


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _normalize_src_path(answers: Path, canonical: str = "gh:kzarzycki/project-templates") -> bool:
    text = answers.read_text()
    match = re.search(r"(?m)^(_src_path:\s*)(.+?)\s*$", text)
    if not match:
        return False
    current = match.group(2).strip().strip("'\"")
    if current.startswith(("gh:", "https://", "git@")):
        return False
    answers.write_text(text[: match.start(2)] + canonical + text[match.end(2) :])
    return True


def _detect_conflicts(repo: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "grep", "-l", "-E", "^(<<<<<<<|=======|>>>>>>>)", "--", ":(exclude).github/workflows/copier-update.yml"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if proc.returncode == 1:
        return []
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr)
    return [line for line in proc.stdout.splitlines() if line.strip()]


class CopierUpdateWorkflowTest(unittest.TestCase):
    def test_reusable_workflow_exists_and_passes_ghalint(self) -> None:
        wf = ROOT / ".github/workflows/copier-update.yml"
        self.assertTrue(wf.is_file(), f"missing {wf}")
        data = load(wf)
        self.assertIn("workflow_call", data["on"])
        self.assertEqual("copier-update-${{ github.repository }}", data["concurrency"]["group"])
        self.assertIs(False, data["concurrency"]["cancel-in-progress"])
        job = data["jobs"]["update"]
        self.assertIsInstance(job.get("timeout-minutes"), int)
        self.assertEqual({"contents": "write", "pull-requests": "write"}, job["permissions"])

        result = ghalint(ROOT)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_every_leaf_renders_thin_copier_update_caller(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type):
                project = render(project_type, loop=True, **answers)
                caller = project / ".github/workflows/copier-update.yml"
                self.assertTrue(caller.is_file(), f"missing caller in {project_type}")
                data = load(caller)
                self.assertIn("schedule", data["on"])
                self.assertIn("workflow_dispatch", data["on"])
                job = data["jobs"]["update"]
                self.assertIsInstance(job.get("timeout-minutes"), int)
                self.assertEqual({"contents": "write", "pull-requests": "write"}, job["permissions"])
                result = ghalint(project)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_readme_documents_automated_copier_updates(self) -> None:
        readme = (ROOT / "README.md").read_text()
        self.assertIn("## Automated weekly Copier updates", readme)
        self.assertIn("copier update --defaults --trust --conflict inline", readme)
        self.assertIn("template-sync", readme)
        self.assertIn("COPIER_UPDATE_TOKEN", readme)

    def test_normalize_src_path_rewrites_local_paths_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / ".copier-answers.yml"
            p.write_text("_commit: v0.18.0\n_src_path: /Users/dev/project-templates\n")
            self.assertTrue(_normalize_src_path(p))
            self.assertEqual("gh:kzarzycki/project-templates", yaml.safe_load(p.read_text())["_src_path"])
            self.assertFalse(_normalize_src_path(p))

    def test_copier_update_inline_clean_and_conflicting_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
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

            # Clean consumer + conflicting consumer both copy v1.0.0
            for mode in ("clean", "conflict"):
                dest = root / f"consumer-{mode}"
                subprocess.run(
                    ["copier", "copy", "--defaults", "--trust", "--vcs-ref", "v1.0.0", str(tpl), str(dest)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                _git(dest, "init", "-q", "-b", "main")
                _git(dest, "config", "user.email", "test@example.com")
                _git(dest, "config", "user.name", "Test")
                _git(dest, "add", "-A")
                _git(dest, "commit", "-q", "-m", "init")
                if mode == "conflict":
                    (dest / "notes.txt").write_text("line1: demo\nline2: consumer-custom\n")
                    _git(dest, "add", "notes.txt")
                    _git(dest, "commit", "-q", "-m", "custom edit")

            # Release v1.1.0 modifying line2
            (tpl / "notes.txt.jinja").write_text("line1: {{ name }}\nline2: v2\n")
            _git(tpl, "add", "-A")
            _git(tpl, "commit", "-q", "-m", "v2")
            _git(tpl, "tag", "v1.1.0")

            # Clean update -> 0 conflicts
            clean_dest = root / "consumer-clean"
            subprocess.run(
                ["copier", "update", "--defaults", "--trust", "--conflict", "inline", "--vcs-ref", "v1.1.0"],
                cwd=clean_dest,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual([], _detect_conflicts(clean_dest))
            self.assertIn("line2: v2", (clean_dest / "notes.txt").read_text())

            # Conflicting update -> inline conflict markers detected
            conflict_dest = root / "consumer-conflict"
            subprocess.run(
                ["copier", "update", "--defaults", "--trust", "--conflict", "inline", "--vcs-ref", "v1.1.0"],
                cwd=conflict_dest,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(["notes.txt"], _detect_conflicts(conflict_dest))


if __name__ == "__main__":
    unittest.main()
