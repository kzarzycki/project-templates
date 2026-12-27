"""copier's `skills: installed`: the packs are gitignored, so the post-checkout hook installs them from the lock in a new
worktree (#381). Real git, pre-commit and mise; a fake apm."""

from __future__ import annotations

import fcntl
import hashlib
import shutil
import subprocess
import tempfile
import time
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
# apm's merged Codex hooks, which the lock does not list
mkdir -p .codex && echo '{}' > .codex/hooks.json && echo '{}' > .codex/apm-hooks.json
"""


DEPLOYED = (".agents/skills/demo/SKILL.md", ".claude/skills/demo/SKILL.md", ".claude/hooks/demo.sh")
# as apm writes it: each deployed file, here empty, with its sha256
LOCK = (
    "lockfile_version: '1'\ndependencies:\n- deployed_files:\n"
    + "".join(f"  - {path}\n" for path in DEPLOYED)
    + "  deployed_file_hashes:\n"
    + "".join(f"    {path}: sha256:{hashlib.sha256(b'').hexdigest()}\n" for path in DEPLOYED)
)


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
        (self.project / "apm.lock.yaml").write_text(LOCK)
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

    def add_worktree(self, branch: str = "", **env: str) -> str:
        args = (str(self.worktree), branch) if branch else ("-b", "work", str(self.worktree))
        return self.run_in(self.project, "git", "worktree", "add", *args, **env)

    def install_in_main(self) -> None:
        self.run_in(self.project, "sh", ".agents/scripts/install-packs.sh")
        self.assertEqual(1, self.installs())

    def test_matching_pins_are_copied_from_the_main_checkout_without_apm(self) -> None:
        self.install_in_main()
        (self.project / ".codex").mkdir(exist_ok=True)
        (self.project / ".codex/.env").write_text("secret")
        self.add_worktree()
        self.assertEqual(1, self.installs())
        for path in (*DEPLOYED, ".codex/hooks.json", ".codex/apm-hooks.json", "apm_modules/.installed-lock"):
            self.assertTrue((self.worktree / path).is_file(), path)
            self.assertFalse((self.worktree / path).is_symlink(), path)
        self.assertFalse((self.worktree / ".codex/.env").exists(), "only pack outputs are copied")
        (self.worktree / DEPLOYED[0]).write_text("edited")
        self.assertEqual("", (self.project / DEPLOYED[0]).read_text())

    def test_the_hook_installs_into_the_new_worktree_whatever_claude_project_dir_names(self) -> None:
        self.install_in_main()
        self.add_worktree(CLAUDE_PROJECT_DIR=str(self.project))
        self.assertTrue((self.worktree / DEPLOYED[0]).is_file())

    def check_installs_instead(self) -> None:
        self.add_worktree()
        self.assertEqual(2, self.installs())

    def test_a_file_missing_from_the_main_checkout_installs(self) -> None:
        self.install_in_main()
        (self.project / ".claude/hooks/demo.sh").unlink()
        self.check_installs_instead()

    def test_a_file_edited_in_the_main_checkout_installs(self) -> None:
        self.install_in_main()
        (self.project / DEPLOYED[0]).write_text("edited")
        self.check_installs_instead()

    def test_a_manifest_changed_since_the_last_install_installs(self) -> None:
        self.install_in_main()
        with (self.project / "apm.yml").open("a") as manifest:
            manifest.write("# changed\n")
        commit_project(self.project, "manifest")
        self.check_installs_instead()

    def test_a_lock_changed_since_the_last_install_installs(self) -> None:
        self.install_in_main()
        with (self.project / "apm.lock.yaml").open("a") as lock:
            lock.write("# changed\n")
        commit_project(self.project, "lock")
        self.check_installs_instead()

    def test_a_codex_file_edited_or_missing_in_the_main_checkout_installs(self) -> None:
        self.install_in_main()
        (self.project / ".codex/hooks.json").unlink()
        self.check_installs_instead()

    def test_a_copy_failing_halfway_leaves_no_partial_tree(self) -> None:
        self.install_in_main()
        fake_cp = self.calls.parent / "bin/cp"
        # copies the skills, then fails on apm_modules/, the last tree
        fake_cp.write_text(f'#!/bin/sh\ncase "$*" in *apm_modules*) exit 1 ;; esac\nexec {shutil.which("cp")} "$@"\n')
        fake_cp.chmod(0o755)
        self.add_worktree(APM_FAILS="1")
        self.assertEqual(2, self.installs())
        for path in (*DEPLOYED, ".codex/hooks.json"):
            self.assertFalse((self.worktree / path).exists(), path)

    def commit_on_branch(self, path: str, content: str) -> None:
        self.run_in(self.project, "git", "switch", "-qc", "own", CI="1")  # no post-checkout install
        (self.project / path).parent.mkdir(parents=True, exist_ok=True)
        (self.project / path).write_text(content)
        self.run_in(self.project, "git", "add", "-f", path)
        commit_project(self.project, "own")
        self.run_in(self.project, "git", "switch", "-q", "main", CI="1")  # no post-checkout install

    def test_a_tracked_file_keeps_its_content(self) -> None:
        self.commit_on_branch(".claude/hooks/demo.sh", "own")
        self.install_in_main()
        self.add_worktree("own")
        self.assertEqual("own", (self.worktree / ".claude/hooks/demo.sh").read_text())
        self.assertEqual(1, self.installs())

    def test_the_copy_never_writes_through_a_tracked_folder_link(self) -> None:
        self.run_in(self.project, "git", "switch", "-qc", "linked", CI="1")  # no post-checkout install
        (self.project / "own").mkdir()
        (self.project / "own/keep").touch()
        (self.project / ".claude").mkdir(exist_ok=True)
        shutil.rmtree(self.project / ".claude/hooks", ignore_errors=True)
        (self.project / ".claude/hooks").symlink_to("../own")
        self.run_in(self.project, "git", "add", "-f", "own", ".claude/hooks")
        commit_project(self.project, "link")
        self.run_in(self.project, "git", "switch", "-q", "main", CI="1")  # no post-checkout install
        self.install_in_main()
        self.add_worktree("linked")
        self.assertEqual("", self.run_in(self.worktree, "git", "status", "--porcelain"))

    def test_a_leftover_of_other_pins_installs(self) -> None:
        self.install_in_main()
        self.add_worktree()
        shutil.rmtree(self.worktree / ".agents/skills")
        (self.worktree / DEPLOYED[1]).write_text("older")
        self.run_in(self.worktree, "git", "switch", "-qc", "other")
        self.assertEqual(2, self.installs())

    def test_a_failed_copy_installs(self) -> None:
        self.install_in_main()
        fake_cp = self.calls.parent / "bin/cp"
        fake_cp.write_text("#!/bin/sh\nexit 1\n")
        fake_cp.chmod(0o755)
        self.check_installs_instead()

    def test_other_pins_than_the_main_checkouts_are_installed(self) -> None:
        for name in ("apm.yml", "apm.lock.yaml"):
            with self.subTest(name):
                self.setUp()
                self.install_in_main()
                self.run_in(self.project, "git", "switch", "-qc", "bumped", CI="1")  # no post-checkout install
                with (self.project / name).open("a") as pins:
                    pins.write("# bumped\n")
                commit_project(self.project, "bump")
                self.run_in(self.project, "git", "switch", "-q", "main", CI="1")  # no post-checkout install
                self.add_worktree("bumped")
                self.assertEqual(2, self.installs())

    def test_a_tracked_dangling_link_survives_the_checkout(self) -> None:
        self.install_in_main()
        link = self.project / ".claude/skills/demo"
        self.run_in(self.project, "git", "switch", "-qc", "linked", CI="1")  # no post-checkout install
        shutil.rmtree(link)
        link.symlink_to("../../missing")
        self.run_in(self.project, "git", "add", "-f", str(link))
        commit_project(self.project, "link")
        self.run_in(self.project, "git", "switch", "-q", "main", CI="1")  # no post-checkout install
        link.mkdir(parents=True)
        (link / "SKILL.md").touch()
        self.run_in(self.project, "git", "worktree", "add", str(self.worktree), "linked", APM_FAILS="1")
        self.assertTrue((self.worktree / ".claude/skills/demo").is_symlink())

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

    def test_checkout_restores_missing_deployed_files_even_when_one_skill_md_exists(self) -> None:
        self.install_in_main()
        self.add_worktree()
        self.assertEqual(1, self.installs())
        # Keep .agents/skills/demo/SKILL.md intact, remove another deployed file
        (self.worktree / ".claude/hooks/demo.sh").unlink()
        self.assertTrue((self.worktree / ".agents/skills/demo/SKILL.md").is_file())
        self.run_in(self.worktree, "git", "switch", "-qc", "other")
        self.assertTrue((self.worktree / ".claude/hooks/demo.sh").is_file(), "checkout must copy missing deployed file")
        self.assertEqual(1, self.installs(), "copied from main without invoking apm")

        # When main itself is missing a deployed file (e.g. after switching branches in main), checkout reinstalls
        (self.project / ".claude/hooks/demo.sh").unlink()
        self.assertTrue((self.project / ".agents/skills/demo/SKILL.md").is_file())
        self.run_in(self.project, "git", "switch", "-qc", "main-other")
        self.assertTrue((self.project / ".claude/hooks/demo.sh").is_file(), "checkout must reinstall missing file")
        self.assertEqual(2, self.installs())

        # When stamp matches and all deployed_files exist, checkout skips
        self.run_in(self.project, "git", "switch", "-q", "main")
        self.assertEqual(2, self.installs(), "complete checkout with matching stamp skips")

    def test_checkout_reinstalls_when_one_skill_md_exists_but_stamp_mismatches(self) -> None:
        self.install_in_main()
        self.add_worktree()
        main_stamp = (self.project / "apm_modules/.installed-lock").read_text()
        # Keep all deployed files including SKILL.md, but mismatch the stamp
        (self.worktree / "apm_modules/.installed-lock").write_text("stale-stamp\n")
        self.run_in(self.worktree, "git", "switch", "-qc", "other")
        self.assertEqual(main_stamp, (self.worktree / "apm_modules/.installed-lock").read_text())
        self.assertEqual(1, self.installs(), "copied fresh stamp from main")

        # Same mismatch in main itself must reinstall via agent:sync
        (self.project / "apm_modules/.installed-lock").write_text("stale-stamp\n")
        self.run_in(self.project, "git", "switch", "-qc", "main-stale")
        self.assertEqual(main_stamp, (self.project / "apm_modules/.installed-lock").read_text())
        self.assertEqual(2, self.installs())

    def test_checkout_waits_for_worktree_lock_and_rechecks_completed_install(self) -> None:
        self.install_in_main()
        self.add_worktree()
        self.assertEqual(1, self.installs())
        # Remove a deployed file so checkout needs to wait and recheck
        (self.worktree / ".claude/hooks/demo.sh").unlink()

        wt_git_dir = Path(self.run_in(self.worktree, "git", "rev-parse", "--git-dir").strip())
        if not wt_git_dir.is_absolute():
            wt_git_dir = self.worktree / wt_git_dir
        lock_file = wt_git_dir / "install-packs.lock"
        common_git_dir = Path(self.run_in(self.worktree, "git", "rev-parse", "--git-common-dir").strip())
        if not common_git_dir.is_absolute():
            common_git_dir = self.worktree / common_git_dir
        self.assertNotEqual(wt_git_dir.resolve(), common_git_dir.resolve())

        real_python3 = shutil.which("python3", path=self.env["PATH"])
        self.assertIsNotNone(real_python3)
        lock_attempt = self.calls.parent / "lock-attempt"
        spy_python3 = self.calls.parent / "bin/python3"
        spy_python3.write_text(
            f'#!/bin/sh\n'
            f'if [ "${{1:-}}" = "-c" ]; then\n'
            f'  case "${{3:-}}" in\n'
            f'    *install-packs.lock)\n'
            f'      printf "%s\\n" "$3" > "{lock_attempt}.tmp"\n'
            f'      mv "{lock_attempt}.tmp" "{lock_attempt}"\n'
            f'      ;;\n'
            f'  esac\n'
            f'fi\n'
            f'exec "{real_python3}" "$@"\n'
        )
        spy_python3.chmod(0o755)

        with lock_file.open("a+") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            proc = subprocess.Popen(
                ["git", "switch", "-qc", "contended"],
                cwd=self.worktree,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)

            # 1. Wait for post-checkout hook to actually reach lock acquisition
            deadline = time.monotonic() + 10.0
            while not lock_attempt.exists():
                if proc.poll() is not None:
                    out, err = proc.communicate(timeout=5)
                    self.fail(
                        f"git switch exited early ({proc.returncode}) before reaching lock acquisition:\n{out}{err}"
                    )
                if time.monotonic() >= deadline:
                    proc.kill()
                    out, err = proc.communicate(timeout=5)
                    self.fail(f"timed out waiting for post-checkout hook to attempt lock acquisition:\n{out}{err}")
                time.sleep(0.02)

            # 2. Prove the hook targeted the linked worktree's lock file, not the common .git dir
            recorded_lock = Path(lock_attempt.read_text().strip())
            if not recorded_lock.is_absolute():
                recorded_lock = self.worktree / recorded_lock
            self.assertEqual(
                lock_file.resolve(),
                recorded_lock.resolve(),
                "checkout must lock the linked worktree's git dir, not the common git dir",
            )

            # 3. Prove git switch stays blocked on the held lock and has not restored the missing file
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.wait(timeout=0.3)
            self.assertIsNone(proc.poll(), "checkout must remain blocked while lock is held")
            self.assertFalse((self.worktree / ".claude/hooks/demo.sh").exists(), "checkout must wait for lock")

            # 4. Simulate the lock holder finishing the install in the worktree, and break main so copy_from_main
            # cannot mask a missing post-lock recheck
            shutil.copy(self.project / ".claude/hooks/demo.sh", self.worktree / ".claude/hooks/demo.sh")
            (self.project / ".claude/hooks/demo.sh").unlink()
            fcntl.flock(lf, fcntl.LOCK_UN)

        out, err = proc.communicate(timeout=15)
        self.assertEqual(0, proc.returncode, out + err)
        self.assertEqual(1, self.installs(), "checkout must recheck completed install after lock release")
        self.assertTrue((self.worktree / ".claude/hooks/demo.sh").is_file())

    def test_main_checkout_skips_copy_from_main_without_self_copying(self) -> None:
        # Include an unhashed path in deployed_files so deployed_present fails while all hashed files + stamp match
        lock_with_unhashed = LOCK.replace(
            "  deployed_file_hashes:\n",
            "  - .claude/unhashed-check\n  deployed_file_hashes:\n",
        )
        (self.project / "apm.lock.yaml").write_text(lock_with_unhashed)
        commit_project(self.project, "add unhashed deployed path")
        self.install_in_main()
        self.assertEqual(1, self.installs())

        cp_calls = self.calls.parent / "cp-calls"
        spy_cp = self.calls.parent / "bin/cp"
        spy_cp.write_text(f'#!/bin/sh\necho "$@" >> "{cp_calls}"\nexec {shutil.which("cp")} "$@"\n')
        spy_cp.chmod(0o755)

        self.run_in(self.project, "git", "switch", "-qc", "main-no-self-copy")
        self.assertFalse(cp_calls.exists(), "main checkout must skip copy_from_main without self-copying")
        self.assertEqual(2, self.installs(), "main checkout must fall through to agent:sync instead of self-copying")

    def test_checkout_refreshes_unstamped_apm_modules_directory(self) -> None:
        self.install_in_main()
        (self.project / "apm_modules/fresh-cache.txt").write_text("fresh\n")
        self.add_worktree()
        self.assertEqual(1, self.installs())

        # Leave apm_modules/ present but unstamped and with obsolete contents
        (self.worktree / "apm_modules/.installed-lock").unlink()
        (self.worktree / "apm_modules/fresh-cache.txt").unlink()
        (self.worktree / "apm_modules/obsolete.txt").write_text("stale\n")

        self.run_in(self.worktree, "git", "switch", "-qc", "unstamped-cache")
        self.assertEqual(1, self.installs(), "refreshed unstamped apm_modules/ from main without invoking apm")
        self.assertFalse((self.worktree / "apm_modules/obsolete.txt").exists(), "obsolete cache file must be removed")
        self.assertEqual("fresh\n", (self.worktree / "apm_modules/fresh-cache.txt").read_text())
        self.assertEqual(
            (self.project / "apm_modules/.installed-lock").read_text(),
            (self.worktree / "apm_modules/.installed-lock").read_text(),
        )


if __name__ == "__main__":
    unittest.main()
