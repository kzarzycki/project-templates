"""copier's `skills: installed`: the packs are gitignored, so the post-checkout hook installs them from the lock in a new
worktree (#381). Real git, pre-commit and mise; a fake apm."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_agent_layer_generation import commit_project, isolated_agent_env, render

FAKE_APM = """#!/bin/sh
# counts its installs, and deploys a skill and a hook script
[ "$1" = install ] || exit 0
# the hook's git variables would point a pack's own clone at this repository
[ -z "${GIT_DIR:-}${GIT_INDEX_FILE:-}" ] || exit 1
echo "$@" >> "$APM_CALLS"
[ -z "${APM_FAILS:-}" ] || exit 1
for tree in .agents .claude; do mkdir -p $tree/skills/demo && touch $tree/skills/demo/SKILL.md; done
mkdir -p .claude/hooks && touch .claude/hooks/demo.sh
"""


class WorktreeAgentSyncTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = render(skills="installed", include_engineering_workflow=False, include_fnox=False)

    def setUp(self) -> None:
        scratch = Path(tempfile.mkdtemp(prefix="worktree-agent-sync-"))
        self.addCleanup(shutil.rmtree, scratch, True)
        self.project = scratch / "project"
        shutil.copytree(self.rendered, self.project, symlinks=True)
        self.worktree, self.calls = scratch / "worktree", scratch / "calls"
        fake = scratch / "bin"
        fake.mkdir()
        (fake / "apm").write_text(FAKE_APM)
        (fake / "apm").chmod(0o755)
        self.env = isolated_agent_env(self.project)
        self.addCleanup(shutil.rmtree, self.env["HOME"], True)
        self.env.update(
            PATH=f"{fake}:{self.env['PATH']}",
            APM_CALLS=str(self.calls),
            MISE_TRUSTED_CONFIG_PATHS=f"{self.project}:{scratch}",
            MISE_AUTO_INSTALL="false",
            MISE_TASK_RUN_AUTO_INSTALL="false",
        )
        self.run_in(self.project, "git", "init", "-qb", "main")
        (self.project / "apm.lock.yaml").write_text("lockfile_version: '1'\n")
        commit_project(self.project, "render")
        self.run_in(self.project, "pre-commit", "install")

    def run_in(self, cwd: Path, *command: str, **env: str) -> str:
        done = subprocess.run(command, cwd=cwd, env={**self.env, **env}, capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def installs(self) -> int:
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def test_a_new_worktree_gets_skills_and_hooks_and_a_branch_switch_installs_nothing(self) -> None:
        output = self.run_in(self.project, "git", "worktree", "add", "-b", "work", str(self.worktree))
        self.assertTrue((self.worktree / ".agents/skills/demo/SKILL.md").is_file(), output)
        self.assertTrue((self.worktree / ".claude/hooks/demo.sh").is_file(), output)
        self.assertIn("install --frozen", self.calls.read_text())
        self.assertEqual(1, self.installs())
        self.assertTrue((self.worktree / "apm_modules/.installed-lock").is_file(), "agent:sync stamps what it installed")
        self.run_in(self.worktree, "git", "switch", "-qc", "other")
        self.assertEqual(1, self.installs(), "the skills are there")
        # git hands a linked worktree's hook GIT_DIR, which worktree add itself does not
        shutil.rmtree(self.worktree / ".agents/skills")
        self.run_in(self.worktree, "git", "switch", "-q", "work")
        self.assertEqual(2, self.installs())
        self.assertTrue((self.worktree / ".agents/skills/demo/SKILL.md").is_file())

    def test_matching_pins_are_copied_from_the_main_checkout_without_apm(self) -> None:
        self.run_in(self.project, "sh", ".agents/scripts/install-packs.sh")
        self.assertEqual(1, self.installs())
        (self.project / ".agents/skills/demo/SKILL.md").write_text("the main checkout's")
        self.run_in(self.project, "git", "worktree", "add", "-b", "work", str(self.worktree))
        self.assertEqual(1, self.installs())
        copied = self.worktree / ".agents/skills/demo/SKILL.md"
        self.assertEqual("the main checkout's", copied.read_text())
        self.assertFalse(copied.is_symlink())
        for path in (".claude/skills/demo/SKILL.md", ".claude/hooks/demo.sh", "apm_modules/.installed-lock"):
            self.assertTrue((self.worktree / path).is_file(), path)

    def test_other_pins_than_the_main_checkouts_are_installed(self) -> None:
        self.run_in(self.project, "sh", ".agents/scripts/install-packs.sh")
        self.run_in(self.project, "git", "switch", "-qc", "bumped")
        (self.project / "apm.lock.yaml").write_text("lockfile_version: '1'\n# bumped\n")
        commit_project(self.project, "bump")
        self.run_in(self.project, "git", "switch", "-q", "main")
        self.run_in(self.project, "git", "worktree", "add", str(self.worktree), "bumped")
        self.assertEqual(2, self.installs())

    def test_ci_and_a_file_checkout_install_nothing(self) -> None:
        self.run_in(self.project, "git", "worktree", "add", "-b", "work", str(self.worktree), CI="true")
        self.run_in(self.worktree, "git", "checkout", "--", "apm.yml")
        self.assertEqual(0, self.installs())

    def test_a_checkout_without_a_lock_installs_nothing(self) -> None:
        self.run_in(self.project, "git", "rm", "-q", "apm.lock.yaml")
        commit_project(self.project, "no lock")
        self.run_in(self.project, "git", "worktree", "add", "-b", "work", str(self.worktree))
        self.assertEqual(0, self.installs())

    def test_committed_skills_have_no_post_checkout_hook(self) -> None:
        config = (render(include_engineering_workflow=False) / ".pre-commit-config.yaml").read_text()
        self.assertNotIn("id: agent:sync", config)

    def test_a_failed_install_names_the_command_and_keeps_the_checkout(self) -> None:
        output = self.run_in(self.project, "git", "worktree", "add", "-b", "work", str(self.worktree), APM_FAILS="1")
        self.assertIn("mise run agent:sync", output)
        self.assertEqual(1, self.installs())


if __name__ == "__main__":
    unittest.main()
