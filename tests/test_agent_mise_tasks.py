from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_agent_layer_generation import ROOT, pin_pack, pinned_pack, render
from tests.test_loop_switch import GIT, IGNORE, commit, copier, publish, scratch
from tests.test_seeds import caller


MISE = shutil.which("mise")
assert MISE is not None


# The template at v0.16.0-dev.1, before ci.yml became a seed (#184): a project rendered there runs the merge checks in
# its own jobs plan, part, lint and check, which post the bare `check` and `lint` (#209).
DEV1 = "63b4df9b692dd21dcb3f30a1897661c056da224e"
CI_CHECK_END = "        run: mise run ci:check\n"  # the last line of the old job `check`


@functools.cache
def dev1_project() -> Path:
    """A software/python project rendered at v0.16.0-dev.1 and committed; its template repo holds this tree as the next tag."""
    work = scratch()
    old = work / "old"
    old.mkdir()
    try:
        archive = subprocess.run(["git", "archive", DEV1], cwd=ROOT, check=True, capture_output=True).stdout
    except subprocess.CalledProcessError:
        raise unittest.SkipTest(f"{DEV1[:7]} is not in this clone's history (a shallow checkout)")
    subprocess.run(["tar", "x", "-C", str(old)], input=archive, check=True)
    template = publish(old, work / "template", "v0.16.0-dev.1")
    project = work / "project"
    copier("copy", "--trust", "--defaults", "--skip-tasks", "-d", "project_name=dev1", "-d", "project_type=software/python",
           str(template), str(project))
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    commit(project, "generated from v0.16.0-dev.1")
    for entry in template.iterdir():
        if entry.name != ".git":
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
    shutil.copytree(ROOT, template, ignore=IGNORE, dirs_exist_ok=True)
    subprocess.run(["git", "add", "-A"], cwd=template, check=True)
    subprocess.run([*GIT, "commit", "--no-verify", "-qm", "this tree"], cwd=template, check=True)
    subprocess.run(["git", "tag", "v0.16.0-dev.99"], cwd=template, check=True)
    return project


def fake_executable(directory: Path, name: str) -> None:
    path = directory / name
    script = (
        "#!/bin/sh\n"
        'printf "%s" "$0" >> "$COMMAND_LOG"\n'
        'printf " %s" "$@" >> "$COMMAND_LOG"\n'
        'printf "\\n" >> "$COMMAND_LOG"\n'
    )
    if name == "apm":
        script += (
            'if [ "${1:-}" = "prune" ] && '
            '[ -n "${FAKE_APM_PRUNE_WRITES:-}" ]; then\n'
            '  printf "changed by prune\\n" > "$FAKE_APM_PRUNE_WRITES"\n'
            "fi\n"
            'if [ "${1:-}" = "prune" ] && '
            '[ -n "${FAKE_APM_PRUNE_REMOVES:-}" ]; then\n'
            '  rm -f "$FAKE_APM_PRUNE_REMOVES"\n'
            "fi\n"
            'if [ "${1:-}" = "install" ] && '
            '[ -n "${FAKE_APM_INSTALL_REFUSES_IF_PRESENT:-}" ] && '
            '[ -e "$FAKE_APM_INSTALL_REFUSES_IF_PRESENT" ]; then\n'
            '  echo "stale path present at install" >&2; exit 9\n'
            "fi\n"
            'if [ "${1:-}" = "install" ] && '
            '[ -n "${FAKE_APM_INSTALL_WRITES:-}" ]; then\n'
            '  mkdir -p "$(dirname "$FAKE_APM_INSTALL_WRITES")"\n'
            '  printf "written by install\\n" > "$FAKE_APM_INSTALL_WRITES"\n'
            "fi\n"
            'if [ "${1:-}" = "audit" ]; then exit "${FAKE_APM_AUDIT_EXIT:-0}"; fi\n'
            # A release deployed over an edited file, then the update fails or its caller dies.
            'if [ "${1:-}" = "update" ] && '
            '[ -n "${FAKE_APM_UPDATE_WRITES:-}" ]; then\n'
            '  printf "new release\\n" > "$FAKE_APM_UPDATE_WRITES"\n'
            '  if [ -n "${FAKE_APM_UPDATE_KILLS_CALLER:-}" ]; then kill -9 "$PPID"; fi\n'
            '  exit "${FAKE_APM_UPDATE_EXIT:-0}"\n'
            "fi\n"
        )
    path.write_text(script)
    path.chmod(0o755)


class AgentMiseTasksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = render(
            include_mise=True,
            include_agent_layer=True,
            include_fnox=True,
        )
        self.bin = Path(tempfile.mkdtemp(prefix="agent-task-bin-"))
        self.log = self.bin / "commands.log"
        for name in ("apm", "fnox", "claude", "codex"):
            fake_executable(self.bin, name)
        # agent:sync runs agent:intake -- --check through mise.
        (self.bin / "mise").symlink_to(MISE)
        # The tasks run the pack's scripts with `uv run`; this one runs a fake script with python3, logging nothing.
        uv = self.bin / "uv"
        uv.write_text('#!/bin/sh\n[ "$1" = run ] || exit 2\nshift\nexec python3 "$@"\n')
        uv.chmod(0o755)
        self.env = os.environ.copy()
        self.env.update(
            {
                "COMMAND_LOG": str(self.log),
                "MISE_CACHE_DIR": str(self.bin / "mise-cache"),
                "MISE_DATA_DIR": str(self.bin / "mise-data"),
                "MISE_OFFLINE": "true",
                "MISE_STATE_DIR": str(self.bin / "mise-state"),
                "MISE_TRUSTED_CONFIG_PATHS": str(self.project),
                "PATH": f"{self.bin}:/usr/bin:/bin",
            }
        )

    def run_task(self, task: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [MISE, "run", "--skip-tools", task, "--", *arguments],
            cwd=self.project,
            env=self.env,
            capture_output=True,
            text=True,
        )

    def commands(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text().splitlines()

    def initialize_git(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        subprocess.run(["git", "add", "."], cwd=self.project, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "--no-verify",
                "-qm",
                "fixture",
            ],
            cwd=self.project,
            check=True,
        )

    def test_pack_lock_accepts_a_range_pin_its_locked_release_satisfies(self) -> None:
        # kzarzycki/flowbench#199: apm resolves a range, so a lock at a release inside it is the pinned pack.
        manifest = self.project / "apm.yml"
        refless = manifest.read_text()
        for ref, locked, passes in (
            ("^0.5.0", "engineering-v0.5.0", True),
            ("~0.5.0", "engineering-v0.5.3", True),
            ("^0.5.0", "engineering-v0.5.4-dev", True),  # the -dev suffix is ignored
            ("^0.5.0", "engineering-v0.6.0", False),  # a caret keeps the leftmost non-zero part
            ("^0.5.0", "engineering-v0.4.9", False),
            ("~0.5.2", "engineering-v0.5.1", False),
            ("^1.2.0", "engineering-v1.9.0", True),
            ("^1.2.0", "engineering-v2.0.0", False),
            ("^0.5.0", "gatekeeper-v0.5.0", False),  # a release of another package
            ("engineering-v0.5.1", "engineering-v0.5.1", True),  # an exact pin is compared as it was
            ("engineering-v0.5.0", "engineering-v0.5.1", False),
        ):
            with self.subTest(ref=ref, locked=locked):
                manifest.write_text(refless)
                pin_pack(self.project, ref)
                (self.project / "apm.lock.yaml").write_text(
                    "lockfile_version: '4'\ndependencies:\n- repo_url: kzarzycki/agent-skills\n  name: engineering\n"
                    f"  resolved_ref: {locked}\n  virtual_path: engineering\n  deployed_files: []\n"
                )
                result = self.run_task("lint:pack-lock")
                self.assertEqual(0 if passes else 1, result.returncode, result.stdout + result.stderr)
                if not passes:
                    self.assertIn(f"lint:pack-lock: apm.yml pins kzarzycki/agent-skills/engineering {ref} "
                                  f"(apm.lock.yaml: {locked})", result.stderr)
                    self.assertIn("run mise run agent:sync", result.stderr)

    def pack_lock(self, ref: str, locked: str) -> subprocess.CompletedProcess[str]:
        """lint:pack-lock on the engineering pin `ref:` (as written) against a lock at `locked`."""
        manifest = self.project / "apm.yml"
        line = "    - kzarzycki/agent-skills/engineering\n"
        manifest.write_text(manifest.read_text().replace(line, f"    - git: kzarzycki/agent-skills/engineering\n      ref: {ref}\n"))
        (self.project / "apm.lock.yaml").write_text(
            "lockfile_version: '4'\ndependencies:\n- repo_url: kzarzycki/agent-skills\n  name: engineering\n"
            f"  resolved_ref: {locked}\n  virtual_path: engineering\n  deployed_files: []\n"
        )
        return self.run_task("lint:pack-lock")

    def test_pack_lock_fails_a_tilde_range_below_its_locked_minor_release(self) -> None:
        # npm's tilde keeps the minor: ~0.5.0 allows 0.5.x, never 0.6.0
        result = self.pack_lock("~0.5.0", "engineering-v0.6.0")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("lint:pack-lock: apm.yml pins kzarzycki/agent-skills/engineering ~0.5.0 (apm.lock.yaml: engineering-v0.6.0)",
                      result.stderr)

    def test_pack_lock_reads_a_quoted_range_pin_as_the_floor_does(self) -> None:
        # YAML's quotes are no part of the ref: `ref: '^0.5.0'` is the range ^0.5.0
        for ref in ("'^0.5.0'", '"^0.5.0"'):
            with self.subTest(ref=ref):
                manifest = self.project / "apm.yml"
                text = manifest.read_text()
                result = self.pack_lock(ref, "engineering-v0.5.0")
                manifest.write_text(text)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_pack_lock_checks_a_pin_whose_lines_carry_an_inline_comment(self) -> None:
        # A YAML comment after the source or the ref is no part of either, as the floor reads them: the pin is checked.
        manifest = self.project / "apm.yml"
        text = manifest.read_text()
        line = "    - kzarzycki/agent-skills/engineering\n"
        commented = ("    - git: kzarzycki/agent-skills/engineering  # the main pack\n"
                     "      ref: engineering-v0.5.0  # pinned by hand\n")
        for locked, exit_code in (("engineering-v0.6.0", 1), ("engineering-v0.5.0", 0)):
            with self.subTest(locked=locked):
                manifest.write_text(text.replace(line, commented))
                (self.project / "apm.lock.yaml").write_text(
                    "lockfile_version: '4'\ndependencies:\n- repo_url: kzarzycki/agent-skills\n  name: engineering\n"
                    f"  resolved_ref: {locked}\n  virtual_path: engineering\n  deployed_files: []\n"
                )
                result = self.run_task("lint:pack-lock")
                self.assertEqual(exit_code, result.returncode, result.stdout + result.stderr)
                if exit_code:
                    self.assertIn("lint:pack-lock: apm.yml pins kzarzycki/agent-skills/engineering engineering-v0.5.0 "
                                  "(apm.lock.yaml: engineering-v0.6.0)", result.stderr)
                else:
                    self.assertIn("apm.lock.yaml holds every pin (1)", result.stdout)

    def test_sync_default_converges_and_validates(self) -> None:
        result = self.run_task("agent-sync")  # the old name runs as an alias

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            [
                f"{self.bin}/apm install --target claude,codex,antigravity",
                f"{self.bin}/apm prune",
                f"{self.bin}/apm audit --ci --no-policy --no-drift",
                f"{self.bin}/fnox check --all --non-interactive --if-missing error",
            ],
            self.commands(),
        )

    def test_sync_missing_apm_explains_how_to_install_it(self) -> None:
        (self.bin / "apm").unlink()

        result = self.run_task("agent:sync")

        self.assertEqual(127, result.returncode)
        self.assertIn(
            "error: apm 0.33.0 is required; run 'mise install'",
            result.stderr,
        )

    def test_sync_targets_manifest_without_agent_clis(self) -> None:
        (self.bin / "claude").unlink()
        (self.bin / "codex").unlink()
        manifest = self.project / "apm.yml"
        manifest.write_text(
            manifest.read_text().replace(
                "targets:\n- claude\n- codex\n- antigravity\n",
                "targets:\n  # Keep this list independent of installed CLIs.\n"
                "  - claude\n"
                "\n"
                "  - codex  # Existing adapter.\n"
                "  - antigravity\n"
                "  - copilot\n",
            )
        )

        result = self.run_task("agent:sync")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            f"{self.bin}/apm install --target claude,codex,antigravity,copilot",
            self.commands()[0],
        )

    def test_sync_refresh_re_resolves_before_convergence(self) -> None:
        result = self.run_task("agent:sync", "--refresh")

        self.assertEqual(0, result.returncode, result.stderr)
        # The install after the update puts back a skill apm 0.35.0's update leaves out (#88).
        self.assertEqual(
            [
                f"{self.bin}/apm update --yes --target claude,codex,antigravity",
                f"{self.bin}/apm install --target claude,codex,antigravity",
                f"{self.bin}/apm prune",
                f"{self.bin}/apm audit --ci --no-policy --no-drift",
                f"{self.bin}/fnox check --all --non-interactive --if-missing error",
            ],
            self.commands(),
        )

    def test_sync_frozen_audits_once_with_the_drift_check(self) -> None:
        (self.project / "apm.lock.yaml").touch()
        self.initialize_git()

        result = self.run_task("agent:sync", "--frozen")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            [
                f"{self.bin}/apm install --frozen --target claude,codex,antigravity",
                f"{self.bin}/apm prune",
                f"{self.bin}/apm audit --ci --no-policy",
                f"{self.bin}/fnox check --all --non-interactive --if-missing error",
            ],
            self.commands(),
        )

    def test_sync_default_drops_apm_modules_only_when_the_pins_changed(self) -> None:
        # A gitignored apm_modules/ filled before a pulled pack bump makes plain apm refuse or redeploy the old release (#376).
        lock = self.project / "apm.lock.yaml"
        lock.write_text("lockfile_version: '1'\n")
        cached = self.project / "apm_modules/owner/pack/apm.yml"

        def fill() -> None:
            """Runs plain sync with an install that puts a package in apm_modules/."""
            self.env["FAKE_APM_INSTALL_WRITES"] = str(cached)
            result = self.run_task("agent:sync")
            del self.env["FAKE_APM_INSTALL_WRITES"]
            self.assertEqual(0, result.returncode, result.stderr)

        def kept(**env: str) -> bool:
            """Runs plain sync and says whether the package is still there."""
            self.env.update(env)
            result = self.run_task("agent:sync")
            self.assertEqual(int(env.get("FAKE_APM_AUDIT_EXIT", "0")), result.returncode, result.stderr)
            return cached.exists()

        cached.parent.mkdir(parents=True)
        cached.write_text("version: 0.0.1\n")
        self.assertFalse(kept(), "a cache without a stamp counts as changed")
        fill()
        self.assertTrue(kept(), "unchanged pins and cache keep it")
        self.assertTrue(kept(), "and keep it again")
        lock.write_text("lockfile_version: '2'\n")
        self.assertFalse(kept(), "a changed lock drops it")
        fill()
        manifest = self.project / "apm.yml"
        manifest.write_text(manifest.read_text() + "# another pin\n")
        self.assertFalse(kept(), "a changed manifest drops it")
        fill()
        kept(FAKE_APM_AUDIT_EXIT="1")
        self.assertFalse(kept(FAKE_APM_AUDIT_EXIT="0"), "a failed sync leaves no stamp")

    def test_sync_default_drops_apm_modules_changed_by_hand_although_the_pins_were_reverted(self) -> None:
        # A hand-run `apm install <source>#<ref>` or `apm update` refills the cache; reverting it restores the pins only (#414).
        lock = self.project / "apm.lock.yaml"
        lock.write_text("lockfile_version: '1'\n")
        manifest = self.project / "apm.yml"
        pins = {path: path.read_text() for path in (manifest, lock)}
        package = self.project / "apm_modules/owner/pack"
        changes = {
            "a changed file": lambda: (package / "apm.yml").write_text("version: 0.0.2\n"),
            "an added file": lambda: (package / "SKILL.md").write_text("newer skill\n"),
            "a removed file": lambda: (package / "apm.yml").unlink(),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.env["FAKE_APM_INSTALL_WRITES"] = str(package / "apm.yml")
                result = self.run_task("agent:sync")
                self.assertEqual(0, result.returncode, result.stderr)
                del self.env["FAKE_APM_INSTALL_WRITES"]
                for path, text in pins.items():
                    path.write_text(text + "# hand-run install\n")
                change()
                for path, text in pins.items():
                    path.write_text(text)

                result = self.run_task("agent:sync")

                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual([".installed-lock", ".installed-tree"], sorted(p.name for p in package.parents[1].iterdir()))

    def test_intake_refresh_drops_the_stamp_so_a_reverted_bump_does_not_keep_its_cache(self) -> None:
        # apm update refills apm_modules/ with the new release; the old stamp would match the pins again after a revert.
        (self.project / "apm.lock.yaml").write_text("lockfile_version: '1'\n")
        stamp = self.project / "apm_modules/.installed-lock"
        for update_exit in ("0", "1"):
            with self.subTest(update_exit=update_exit):
                stamp.parent.mkdir(exist_ok=True)
                stamp.write_text("stamp of the pins before the update\n")
                self.env.update(FAKE_APM_UPDATE_WRITES=str(self.bin / "updated"), FAKE_APM_UPDATE_EXIT=update_exit)

                result = self.run_task("agent:intake", "--refresh")

                self.assertEqual(int(update_exit), result.returncode, result.stdout + result.stderr)
                self.assertFalse(stamp.exists())

    def test_sync_frozen_clears_a_stale_apm_modules_before_installing(self) -> None:
        # A gitignored apm_modules/ left by an older pack makes apm --frozen read its stale apm.yml (#334).
        (self.project / "apm.lock.yaml").touch()
        stale = self.project / "apm_modules/owner/pack/apm.yml"
        stale.parent.mkdir(parents=True)
        stale.write_text("version: 0.0.1\n")
        self.initialize_git()
        self.env["FAKE_APM_INSTALL_REFUSES_IF_PRESENT"] = str(stale)  # the install must already find it gone

        result = self.run_task("agent:sync", "--frozen")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(stale.exists())
        self.assertEqual(
            f"{self.bin}/apm install --frozen --target claude,codex,antigravity", self.commands()[0]
        )
        self.assertIn(f"{self.bin}/apm audit --ci --no-policy", self.commands())

    def test_sync_frozen_without_a_lock_passes_only_when_apm_has_nothing_to_install(self) -> None:
        # apm writes no lock for a manifest that installs nothing, and its --frozen refuses without one.
        self.initialize_git()

        result = self.run_task("agent:sync", "--frozen")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            [
                f"{self.bin}/apm install --target claude,codex,antigravity",
                f"{self.bin}/apm prune",
                f"{self.bin}/apm audit --ci --no-policy",  # frozen: the one audit keeps its drift check (#194)
                f"{self.bin}/fnox check --all --non-interactive --if-missing error",
            ],
            self.commands(),
        )

        self.env["FAKE_APM_INSTALL_WRITES"] = str(self.project / "apm.lock.yaml")  # a dependency, never locked
        result = self.run_task("agent:sync", "--frozen")

        self.assertEqual(1, result.returncode)
        self.assertIn("frozen agent configuration changed", result.stderr)
        self.assertIn("?? apm.lock.yaml", result.stderr)

    def test_sync_frozen_rejects_a_deployed_file_the_sync_changes_or_removes(self) -> None:
        (self.project / "apm.lock.yaml").touch()
        deployed = self.project / ".claude/skills/wayfinder/SKILL.md"
        deployed.parent.mkdir(parents=True, exist_ok=True)
        deployed.write_text("as committed\n")
        self.initialize_git()
        for variable in ("FAKE_APM_PRUNE_WRITES", "FAKE_APM_PRUNE_REMOVES"):
            with self.subTest(variable):
                subprocess.run(["git", "checkout", "-q", "--", "."], cwd=self.project, check=True)
                self.env.pop("FAKE_APM_PRUNE_WRITES", None)
                self.env[variable] = str(deployed)

                result = self.run_task("agent:sync", "--frozen")

                self.assertEqual(1, result.returncode)
                self.assertIn("frozen agent configuration changed", result.stderr)
                self.assertIn(".claude/skills/wayfinder/SKILL.md", result.stderr)

    def test_sync_frozen_leaves_the_root_instructions_to_the_project(self) -> None:
        # CLAUDE.md and AGENTS.md are the project's own: an uncommitted edit is not agent configuration drift.
        (self.project / "apm.lock.yaml").touch()
        self.initialize_git()
        for name in ("CLAUDE.md", "AGENTS.md"):
            (self.project / name).write_text("edited, not committed\n")

        result = self.run_task("agent:sync", "--frozen")

        self.assertEqual(0, result.returncode, result.stderr)

    def test_sync_rejects_unknown_or_combined_modes_without_running_apm(self) -> None:
        for arguments in (("--unknown",), ("--refresh", "--frozen")):
            with self.subTest(arguments=arguments):
                if self.log.exists():
                    self.log.unlink()

                result = self.run_task("agent:sync", *arguments)

                self.assertNotEqual(0, result.returncode)
                if arguments == ("--unknown",):
                    self.assertIn("unexpected word: --unknown", result.stderr)
                else:
                    self.assertIn(
                        "error: --refresh and --frozen cannot be combined",
                        result.stderr,
                    )
                self.assertEqual([], self.commands())

    def test_launch_forwards_arguments_through_fnox(self) -> None:
        result = self.run_task("agent:claude", "--model", "test-model")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            f"{self.bin}/fnox exec --non-interactive --if-missing error -- "
            "claude --model test-model",
            self.commands()[0],
        )

    def test_launch_without_fnox_calls_agent_directly(self) -> None:
        project = render(
            include_mise=True,
            include_agent_layer=True,
            include_fnox=False,
        )

        result = subprocess.run(
            [MISE, "run", "--skip-tools", "agent:codex", "--", "--help"],
            cwd=project,
            env={**self.env, "MISE_TRUSTED_CONFIG_PATHS": str(project)},
            capture_output=True,
            text=True,
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(f"{self.bin}/codex --help", self.commands()[0])

    def use_project_without_fnox(self) -> None:
        self.project = render(include_fnox=False)
        self.env["MISE_TRUSTED_CONFIG_PATHS"] = str(self.project)

    def drift(self, *paths: str) -> None:
        """A lock whose recorded hash of each path is the pack's copy, so the file on disk differs from it.

        Like APM's, it lists each file's directory too."""
        pristine = hashlib.sha256(b"pristine\n").hexdigest()
        (self.project / "apm.lock.yaml").write_text(
            "dependencies:\n- repo_url: test/engineering\n  deployed_files:\n"
            + "".join(f"  - {path}\n" for path in sorted({str(Path(path).parent) for path in paths} | set(paths)))
            + "  deployed_file_hashes:\n"
            + "".join(f"    {path}: sha256:{pristine}\n" for path in paths)
        )

    def test_sync_refuses_over_a_drifted_file_naming_it_and_intake(self) -> None:
        self.use_project_without_fnox()
        self.drift(".claude/skills/wayfinder/SKILL.md")

        for arguments in ((), ("--refresh",), ("--frozen",)):
            with self.subTest(arguments=arguments):
                self.log.unlink(missing_ok=True)

                result = self.run_task("agent:sync", *arguments)

                self.assertEqual(1, result.returncode, result.stderr)
                self.assertIn(".claude/skills/wayfinder/SKILL.md differs from the pack's copy", result.stderr)
                self.assertIn("mise run agent:intake", result.stderr)
                self.assertEqual([], self.commands())

    def test_sync_deploys_a_missing_file_git_ignores_and_refuses_one_it_tracks(self) -> None:
        # #265 (kzarzycki/homelab#441): a project that gitignores .claude/ has none of its deployed files after a clone,
        # and no commit can carry their deletion, so they are no edit. A missing file git doesn't ignore still is one.
        self.use_project_without_fnox()
        path = ".claude/skills/wayfinder/SKILL.md"
        self.drift(path)
        with (self.project / ".gitignore").open("a") as gitignore:
            gitignore.write(".claude/\n")
        self.initialize_git()
        self.assertFalse((self.project / path).exists())

        cloned = self.run_task("agent:sync")

        self.assertEqual(0, cloned.returncode, cloned.stderr)
        self.assertIn(f"{self.bin}/apm install --target claude,codex,antigravity", self.commands())

        def git(*args: str) -> None:
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args], cwd=self.project,
                           check=True, capture_output=True)

        skill, gitignore = self.project / path, self.project / ".gitignore"
        for case in ("changed though .gitignore lists it", "tracked though .gitignore lists it", "no ignore rule"):
            with self.subTest(case=case):
                if case == "changed though .gitignore lists it":  # an edit, whatever git ignores
                    skill.parent.mkdir(parents=True, exist_ok=True)
                    skill.write_text("edited\n")
                elif case == "no ignore rule":
                    git("rm", "-q", "--cached", path)
                    gitignore.write_text(gitignore.read_text().replace(".claude/\n", ""))
                    git("commit", "--no-verify", "-qam", "untrack it, ignore nothing")
                else:
                    skill.write_text("pristine\n")
                    git("add", "-f", path)
                    git("commit", "--no-verify", "-qm", "track it")
                    skill.unlink()  # a deletion a commit can carry
                self.log.unlink(missing_ok=True)

                refused = self.run_task("agent:sync")

                self.assertEqual(1, refused.returncode, refused.stderr)
                self.assertIn(f"{path} differs from the pack's copy", refused.stderr)
                self.assertEqual([], self.commands())

    def test_sync_refuses_while_a_patch_is_unresolved(self) -> None:
        self.use_project_without_fnox()
        path = ".claude/skills/wayfinder/SKILL.md"
        self.drift(path)
        skill = self.project / path
        skill.parent.mkdir(parents=True)
        skill.write_text("edited\n")
        patch = self.project / ".agent-intake" / f"{path}.patch"
        patch.parent.mkdir(parents=True)
        patch.write_text("-pristine\n+edited\n")
        digest = hashlib.sha256(b"edited\n").hexdigest()
        (self.project / ".agent-intake/intaken").write_text(f"{digest}  {path}\n")

        refused = self.run_task("agent:sync")

        self.assertEqual(1, refused.returncode, refused.stderr)
        self.assertIn(f".agent-intake/{path}.patch is unresolved", refused.stderr)
        self.assertNotIn("differs from the pack's copy", refused.stderr)

        patch.unlink()  # dropped: the install restores the pack's copy
        self.log.unlink(missing_ok=True)
        dropped = self.run_task("agent:sync")

        self.assertEqual(0, dropped.returncode, dropped.stderr)
        self.assertIn(f"{self.bin}/apm install --target claude,codex,antigravity", self.commands())
        self.assertFalse((self.project / ".agent-intake").exists())

    def test_sync_refuses_an_edit_made_after_intake(self) -> None:
        self.use_project_without_fnox()
        path = ".claude/skills/wayfinder/SKILL.md"
        self.drift(path)
        skill = self.project / path
        skill.parent.mkdir(parents=True)
        skill.write_text("edited again\n")
        (self.project / ".agent-intake").mkdir()
        digest = hashlib.sha256(b"edited\n").hexdigest()
        (self.project / ".agent-intake/intaken").write_text(f"{digest}  {path}\n")

        result = self.run_task("agent:sync")

        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn(f"{path} differs from the pack's copy", result.stderr)

    def test_intake_refuses_a_lock_without_the_hash_its_drift_check_needs(self) -> None:
        self.use_project_without_fnox()
        path = ".claude/skills/wayfinder/SKILL.md"
        self.drift(path)
        lock = self.project / "apm.lock.yaml"
        lock.write_text(lock.read_text().split("  deployed_file_hashes:")[0])

        for task, arguments in (("agent:sync", ()), ("agent:intake", ()), ("agent:intake", ("--refresh",))):
            with self.subTest(task=task, arguments=arguments):
                self.log.unlink(missing_ok=True)

                result = self.run_task(task, *arguments)

                self.assertEqual(1, result.returncode, result.stderr)
                self.assertIn(f"apm.lock.yaml records no hash for .claude/skills/wayfinder, {path},", result.stderr)
                self.assertNotIn("no unresolved patch", result.stdout)
                self.assertEqual([], self.commands())

    def test_python_tasks_ignore_a_project_script_named_like_a_standard_module(self) -> None:
        self.use_project_without_fnox()
        for name in ("json.py", "re.py"):
            (self.project / "scripts" / name).write_text('if __name__ == "__main__":\n    pass\n')

        for task in ("agent:intake", "lint:pack-lock", "ci:parts"):
            with self.subTest(task=task):
                result = self.run_task(task)

                self.assertEqual(0, result.returncode, result.stderr)

    def test_intake_without_python_explains_how_to_install_it(self) -> None:
        self.use_project_without_fnox()
        (self.bin / "sh").symlink_to("/bin/sh")
        self.env["PATH"] = str(self.bin)

        result = self.run_task("agent:intake")

        self.assertEqual(127, result.returncode, result.stderr)
        self.assertIn("error: python3 is required; run 'mise install'", result.stderr)

    def test_intake_check_wins_over_refresh(self) -> None:
        self.use_project_without_fnox()

        result = self.run_task("agent:intake", "--refresh", "--check")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.commands())

    def test_intake_without_apm_names_the_pinned_release(self) -> None:
        self.use_project_without_fnox()
        (self.bin / "apm").unlink()

        result = self.run_task("agent:intake")

        self.assertEqual(127, result.returncode, result.stderr)
        self.assertIn("error: apm 0.33.0 is required; run 'mise install'", result.stderr)

    def test_intake_refuses_a_lock_hash_line_it_cannot_read(self) -> None:
        self.use_project_without_fnox()
        self.drift(".claude/skills/wayfinder/SKILL.md")
        lock = self.project / "apm.lock.yaml"
        lock.write_text(lock.read_text().replace("sha256:", "md5:"))

        result = self.run_task("agent:intake")

        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("apm.lock.yaml: cannot read the deployed file hash line", result.stderr)

    def dropped_edit(self, edit: bytes, on_disk: bytes) -> Path:
        """A dropped edit to a file the pack no longer ships: the ledger holds it, no patch, the lock omits it.

        The lock deploys one other skill, untouched, so .claude/skills is a skill root."""
        path = ".claude/skills/wayfinder/reference.md"
        other = ".claude/skills/other/SKILL.md"
        self.drift(other)
        (self.project / other).parent.mkdir(parents=True)
        (self.project / other).write_text("pristine\n")
        skill = self.project / path
        skill.parent.mkdir(parents=True)
        skill.write_bytes(on_disk)
        (self.project / ".agent-intake").mkdir()
        (self.project / ".agent-intake/intaken").write_text(f"{hashlib.sha256(edit).hexdigest()}  {path}\n")
        return skill

    def test_sync_refuses_to_remove_a_dropped_file_edited_again(self) -> None:
        self.use_project_without_fnox()
        skill = self.dropped_edit(b"edited\n", b"edited again\n")

        result = self.run_task("agent:sync")

        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn(".claude/skills/wayfinder/reference.md changed after intake took in its dropped edit", result.stderr)
        self.assertEqual(b"edited again\n", skill.read_bytes())
        self.assertNotIn(f"{self.bin}/apm install --target claude,codex,antigravity", self.commands())

    def test_sync_keeps_the_intake_state_until_its_audit_passes(self) -> None:
        self.use_project_without_fnox()
        skill = self.dropped_edit(b"edited\n", b"edited\n")
        self.env["FAKE_APM_AUDIT_EXIT"] = "1"

        failed = self.run_task("agent:sync")

        self.assertEqual(1, failed.returncode, failed.stderr)
        self.assertFalse(skill.parent.exists())
        self.assertTrue((self.project / ".agent-intake/intaken").is_file())

        del self.env["FAKE_APM_AUDIT_EXIT"]
        synced = self.run_task("agent:sync")

        self.assertEqual(0, synced.returncode, synced.stderr)
        self.assertFalse((self.project / ".agent-intake").exists())

    def test_sync_removes_nothing_for_a_ledger_path_outside_the_deployed_skills(self) -> None:
        self.use_project_without_fnox()
        dropped = self.dropped_edit(b"keep\n", b"keep\n")  # a valid removal, held back by the bad one
        outside = Path(tempfile.mkdtemp(prefix="agent-intake-outside-"))
        skills = self.project / ".claude/skills"
        intaken = self.project / ".agent-intake/intaken"
        valid = intaken.read_text()
        cases = {
            "unrelated path": "notes.txt",
            "traversal": ".claude/skills/../../notes.txt",
            "symlinked parent directory": ".claude/skills/old/notes.txt",
            "file symlink": ".claude/skills/linked/ref.md",
            "absolute path": str(outside / "abs.txt"),
        }
        for case, path in cases.items():
            with self.subTest(case=case):
                kept = (dropped, self.project / "notes.txt", outside / "notes.txt", outside / "abs.txt")
                for file in kept:
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(b"keep\n")
                if not os.path.lexists(skills / "old"):
                    (skills / "old").symlink_to(outside, target_is_directory=True)
                (skills / "linked").mkdir(exist_ok=True)
                if not os.path.lexists(skills / "linked/ref.md"):
                    (skills / "linked/ref.md").symlink_to(self.project / "notes.txt")
                intaken.parent.mkdir(exist_ok=True)
                intaken.write_text(valid + f"{hashlib.sha256(b'keep\n').hexdigest()}  {path}\n")
                self.log.unlink(missing_ok=True)

                result = self.run_task("agent:sync")

                self.assertEqual(1, result.returncode, result.stderr)
                self.assertIn(f"agent:sync: {path} is in .agent-intake/intaken but is not a file inside a deployed skill",
                              result.stderr)
                self.assertNotIn("removed", result.stdout)
                self.assertTrue(os.path.lexists(self.project / path))
                for file in kept:
                    self.assertEqual(b"keep\n", file.read_bytes())
                self.assertTrue(intaken.is_file())
                self.assertEqual([], [command for command in self.commands() if " install " in f"{command} "])

    def edited_skill(self) -> tuple[str, Path]:
        path = ".claude/skills/wayfinder/SKILL.md"
        self.drift(path)
        skill = self.project / path
        skill.parent.mkdir(parents=True)
        skill.write_text("edited\n")
        self.env["FAKE_APM_UPDATE_WRITES"] = str(skill)
        return path, skill

    def test_intake_refresh_puts_the_edits_back_when_the_update_fails_after_deploying(self) -> None:
        self.use_project_without_fnox()
        path, skill = self.edited_skill()
        self.env["FAKE_APM_UPDATE_EXIT"] = "7"

        result = self.run_task("agent:intake", "--refresh")

        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("apm update failed; the edits are put back", result.stderr)
        self.assertEqual("edited\n", skill.read_text())
        self.assertFalse((self.project / ".agent-intake/saved.json").exists())
        self.assertIn(f"{path} differs from the pack's copy", self.run_task("agent:sync").stderr)

    def test_intake_refresh_puts_the_edits_back_over_the_release_it_deployed(self) -> None:
        self.use_project_without_fnox()
        path, skill = self.edited_skill()

        result = self.run_task("agent:intake", "--refresh")

        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual("edited\n", skill.read_text())
        self.assertTrue((self.project / ".agent-intake" / f"{path}.patch").is_file())
        self.assertFalse((self.project / ".agent-intake/saved.json").exists())

    def interrupted_refresh(self) -> Path:
        self.env["FAKE_APM_UPDATE_KILLS_CALLER"] = "1"
        interrupted = self.run_task("agent:intake", "--refresh")
        del self.env["FAKE_APM_UPDATE_KILLS_CALLER"]
        saved = self.project / ".agent-intake/saved.json"
        self.assertNotEqual(0, interrupted.returncode)
        self.assertTrue(saved.is_file())
        return saved

    def test_intake_refresh_keeps_the_edits_on_disk_through_an_interrupted_update(self) -> None:
        self.use_project_without_fnox()
        path, skill = self.edited_skill()
        kept = self.project / ".agent-intake" / f"{path}.saved"
        saved = self.interrupted_refresh()
        self.assertEqual("new release\n", skill.read_text())

        self.log.unlink()
        refused = self.run_task("agent:sync")

        self.assertEqual(1, refused.returncode, refused.stderr)
        self.assertIn("interrupted 'agent:intake --refresh'", refused.stderr)
        self.assertEqual([], self.commands())
        self.assertTrue(saved.is_file())

        # The update never finished, so nothing shows the file still holds only what it deployed.
        for retry in ((), ("--refresh",)):
            with self.subTest(retry=retry):
                self.log.unlink(missing_ok=True)

                retried = self.run_task("agent:intake", *retry)

                self.assertEqual(1, retried.returncode, retried.stderr)
                self.assertIn(f"{path} changed after an interrupted --refresh", retried.stderr)
                self.assertIn(f".agent-intake/{path}.saved", retried.stderr)
                self.assertEqual("new release\n", skill.read_text())
                self.assertEqual("edited\n", kept.read_text())
                self.assertTrue(saved.is_file())
                self.assertEqual([], self.commands())

        kept.replace(skill)  # keep the saved edit
        resolved = self.run_task("agent:intake")

        self.assertEqual(1, resolved.returncode, resolved.stderr)
        self.assertEqual("edited\n", skill.read_text())
        self.assertTrue((self.project / ".agent-intake" / f"{path}.patch").is_file())
        self.assertFalse(saved.exists())

    def test_intake_keeps_an_edit_made_after_an_interrupted_refresh_beside_the_saved_one(self) -> None:
        self.use_project_without_fnox()
        path, skill = self.edited_skill()
        kept = self.project / ".agent-intake" / f"{path}.saved"
        saved = self.interrupted_refresh()
        skill.write_text("edited after the interruption\n")

        retried = self.run_task("agent:intake")

        self.assertEqual(1, retried.returncode, retried.stderr)
        self.assertIn(f"{path} changed after an interrupted --refresh", retried.stderr)
        self.assertEqual("edited after the interruption\n", skill.read_text())
        self.assertEqual("edited\n", kept.read_text())
        self.assertTrue(saved.is_file())
        self.assertEqual(1, self.run_task("agent:sync").returncode)

        kept.unlink()  # keep the newer edit
        resolved = self.run_task("agent:intake")

        self.assertEqual(1, resolved.returncode, resolved.stderr)
        self.assertEqual("edited after the interruption\n", skill.read_text())
        self.assertTrue((self.project / ".agent-intake" / f"{path}.patch").is_file())
        self.assertFalse(saved.exists())

    def test_intake_names_how_to_keep_a_saved_deletion_after_an_interrupted_refresh(self) -> None:
        self.use_project_without_fnox()
        path, skill = self.edited_skill()
        skill.unlink()  # the edit is a deletion
        kept = self.project / ".agent-intake" / f"{path}.saved"
        saved = self.interrupted_refresh()

        retried = self.run_task("agent:intake")

        self.assertEqual(1, retried.returncode, retried.stderr)
        self.assertIn(f"to keep the deletion, delete both {path} and the marker", retried.stderr)
        self.assertEqual("new release\n", skill.read_text())
        self.assertEqual(b"", kept.read_bytes())

        skill.unlink()  # keep the deletion, as the message says
        kept.unlink()
        self.run_task("agent:intake")

        self.assertFalse(skill.exists())
        self.assertFalse(saved.exists())

    def test_deps_renovate_refuses_a_gh_token_without_the_workflow_scope(self) -> None:
        gh = self.bin / "gh"
        gh.write_text(
            "#!/bin/sh\n"
            'case "$1 $2" in\n'
            '  "auth token") echo gho_test ;;\n'
            '  "api -i") printf "HTTP/2.0 200 OK\\r\\nX-Oauth-Scopes: read:org, repo\\r\\n\\r\\n{}\\n" ;;\n'
            "  *) exit 9 ;;\n"
            "esac\n"
        )
        gh.chmod(0o755)
        result = self.run_task("deps:renovate")
        self.assertEqual(1, result.returncode)
        self.assertIn("lacks the workflow scope", result.stderr)

    def test_deps_renovate_refuses_without_a_gh_login(self) -> None:
        gh = self.bin / "gh"
        gh.write_text("#!/bin/sh\nexit 1\n")
        gh.chmod(0o755)
        result = self.run_task("deps:renovate")
        self.assertEqual(1, result.returncode)
        self.assertIn("gh is not logged in", result.stderr)

    def test_deps_renovate_branch_dry_runs_that_branch_with_the_local_config(self) -> None:
        gh = self.bin / "gh"
        gh.write_text(
            "#!/bin/sh\n"
            'case "$1 $2" in\n'
            '  "auth token") echo gho_test ;;\n'
            '  "api -i") printf "HTTP/2.0 200 OK\\r\\nX-Oauth-Scopes: repo, workflow\\r\\n\\r\\n{}\\n" ;;\n'
            '  "repo view") echo owner/repo ;;\n'
            "  *) exit 9 ;;\n"
            "esac\n"
        )
        gh.chmod(0o755)
        renovate = self.bin / "mise"  # the task runs Renovate through `mise exec`
        renovate.unlink()  # setUp's link to the real mise: writing through it would overwrite mise itself
        renovate.write_text('#!/bin/sh\nenv | grep ^RENOVATE_ | grep -v TOKEN | sort > "$COMMAND_LOG.env"\necho "$@" >> "$COMMAND_LOG"\n'
                            'case "$*" in *config-validator*) exit "${VALIDATOR_EXIT:-0}" ;; esac\n')
        renovate.chmod(0o755)
        result = self.run_task("deps:renovate", "--branch", "feat/x", "--print-config")
        self.assertEqual(0, result.returncode, result.stderr)
        env = dict(line.split("=", 1) for line in Path(f"{self.log}.env").read_text().splitlines())
        self.assertEqual((f"{self.project.resolve()}/renovate.json", '["feat/x"]', "ignored", "full"),
                         (str(Path(env["RENOVATE_CONFIG_FILE"]).resolve()), env["RENOVATE_BASE_BRANCH_PATTERNS"],
                          env["RENOVATE_REQUIRE_CONFIG"], env["RENOVATE_DRY_RUN"]))
        self.assertEqual(["exec node@24.21.0 -- npx --yes --package renovate@44.145.1 -- renovate-config-validator renovate.json",
                          "exec node@24.21.0 -- npx --yes renovate@44.145.1 --print-config"], self.commands())
        self.assertEqual(2, self.run_task("deps:renovate", "--branch").returncode)
        # Renovate only warns on an invalid config; the validator's failure stops the run.
        self.log.unlink()
        self.env["VALIDATOR_EXIT"] = "1"
        self.assertEqual(1, self.run_task("deps:renovate", "--branch", "feat/x").returncode)
        self.assertEqual(1, len(self.commands()))
        del self.env["VALIDATOR_EXIT"]
        self.log.unlink()
        self.run_task("deps:renovate")
        self.assertEqual(["exec node@24.21.0 -- npx --yes renovate@44.145.1"], self.commands())
        plain = dict(line.split("=", 1) for line in Path(f"{self.log}.env").read_text().splitlines())
        self.assertNotIn("RENOVATE_CONFIG_FILE", plain)
        self.assertEqual("required", plain["RENOVATE_REQUIRE_CONFIG"])

    def test_check_unit_measures_changed_lines_against_the_commit_ci_passes(self) -> None:
        for name in ("uv",):
            fake_executable(self.bin, name)
        self.initialize_git()
        base = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=self.project, check=True, capture_output=True, text=True
        ).stdout.strip()
        # the old tip of a rewritten branch: a commit here that shares no history with HEAD
        rewritten = subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
             "commit-tree", "HEAD^{tree}", "-m", "old"], cwd=self.project, check=True, capture_output=True, text=True
        ).stdout.strip()

        for ref, compared in ((base, base), ("0" * 40, None), ("main", None), (rewritten, None)):
            with self.subTest(ref=ref):
                self.log.unlink(missing_ok=True)
                self.env["BASE_REF"] = ref

                result = self.run_task("check:unit")

                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(f"{self.bin}/uv run pytest --cov --cov-report=xml", self.commands()[0])
                diff_cover = [line for line in self.commands() if "diff_coverage" in line]
                expected = [] if compared is None else [
                    f"{self.bin}/uv run python scripts/diff_coverage.py {compared}"
                ]
                self.assertEqual(expected, diff_cover)

    def fake_github(self, rulesets: dict[str, dict] | None = None, allow_auto_merge: bool = False,
                    delete_branch_on_merge: bool = False, delete_404: bool = False, **extra: object) -> Path:
        """A gh that keeps one repo's rulesets (id -> body), settings, posted statuses and PR edits in a JSON file."""
        state = self.bin / "github.json"
        state.write_text(json.dumps({"rulesets": rulesets or {}, "allow_auto_merge": allow_auto_merge,
                                     "delete_branch_on_merge": delete_branch_on_merge, "delete_404": delete_404,
                                     "statuses": [], "edits": [], "probed": [], "calls": [],
                                     "squash_merge_commit_title": "COMMIT_OR_PR_TITLE", **extra}))
        gh = self.bin / "gh"
        gh.write_text(
            f"#!{sys.executable}\n"
            "import json, re, sys\n"
            "from pathlib import Path\n"
            f"state = Path({str(state)!r})\n"
            "data = json.loads(state.read_text())\n"
            "args = sys.argv[2:]\n"
            "if sys.argv[1] == 'pr':\n"
            "    if args[0] == 'view':\n"
            "        print('\\t'.join(data['pr']))\n"
            "    else:\n"
            "        data['edits'].append(args)\n"
            "    state.write_text(json.dumps(data))\n"
            "    sys.exit(data.get('merge_fails') if args[0] == 'merge' else None)\n"
            "method = args[args.index('-X') + 1] if '-X' in args else 'GET'\n"
            "path = next(a for a in args if a.startswith('repos/'))\n"
            "data['calls'].append([method, path])\n"
            "state.write_text(json.dumps(data))\n"
            "fields = dict(args[i + 1].split('=', 1) for i, a in enumerate(args) if a in ('-f', '-F'))\n"
            "rulesets = data['rulesets']\n"
            "if '/labels/' in path:\n"
            "    data['edits'].append([method, path])\n"
            "    state.write_text(json.dumps(data))\n"
            "    sys.exit({'404': 'gh: Label does not exist (HTTP 404)', '403': 'gh: Resource not accessible by integration (HTTP 403)'}.get(data.get('label_delete')))\n"
            "elif '/statuses/' in path:\n"
            "    data['statuses'].append({'sha': path.rsplit('/', 1)[1], **fields})\n"
            "elif '/rules/branches/' in path:\n"
            "    data['probed'].append(path.rsplit('/', 1)[1])\n"
            "    state.write_text(json.dumps(data))\n"
            "    sys.exit({'free': 'gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)',\n"
            "              'denied': 'gh: Resource not accessible by integration (HTTP 403)'}.get(data.get('rules')))\n"
            "elif '/actions/runs/' in path:\n"
            "    print(''.join(f'{name}\\n' for name in data['failed_jobs']), end='')\n"
            "elif path.endswith('/rulesets') and method == 'GET':\n"
            "    name = re.search(r'\\.name == \"([^\"]+)\"', args[args.index('--jq') + 1]).group(1)\n"
            "    print(''.join(f'{i}\\n' for i, r in rulesets.items() if r['name'] == name), end='')\n"
            "elif method == 'POST':\n"
            "    rulesets['100'] = json.loads(Path(args[args.index('--input') + 1]).read_text())\n"
            "elif method == 'PUT':\n"
            "    rulesets[path.rsplit('/', 1)[1]] = json.loads(Path(args[args.index('--input') + 1]).read_text())\n"
            "elif method == 'DELETE':\n"
            "    if data['delete_404']:\n"
            "        sys.exit('gh: Not Found (HTTP 404)')\n"
            "    del rulesets[path.rsplit('/', 1)[1]]\n"
            "elif method == 'GET' and data.get('settings_read_fails'):\n"
            "    sys.exit('gh: Bad Gateway (HTTP 502)')\n"
            "elif method == 'PATCH':\n"
            "    data.update({key: {'true': True, 'false': False}.get(value, value) for key, value in fields.items()})\n"
            "elif data.get('settings_read_fails'):\n"
            "    sys.exit('gh: Server Error (HTTP 500)')\n"
            "else:\n"
            "    values = [data[key.strip().lstrip('.')] for key in args[args.index('--jq') + 1].split(',')]\n"
            "    print('\\n'.join(str(v).lower() if isinstance(v, bool) else str(v) for v in values))\n"
            "state.write_text(json.dumps(data))\n"
        )
        gh.chmod(0o755)
        # the pack's labels.py, which setup:github only calls: it logs its arguments
        labels = self.project / ".agents/skills/github-tracker/scripts/labels.py"
        labels.parent.mkdir(parents=True, exist_ok=True)
        labels.write_text(
            "import os, sys\n"
            "open(os.environ['COMMAND_LOG'], 'a').write(' '.join(['labels.py', *sys.argv[1:]]) + '\\n')\n"
            "print('labels synced')\n"
        )
        return state

    def applied(self) -> dict:
        return json.loads((self.project / ".github/rulesets/loop-merge-queue.json").read_text())

    def test_setup_github_creates_its_ruleset_sets_branch_deletion_and_leaves_auto_merge_untouched(self) -> None:
        for auto in (False, True):
            with self.subTest(allow_auto_merge=auto):
                state = self.fake_github(allow_auto_merge=auto, delete_branch_on_merge=False)

                result = self.run_task("setup:github")

                self.assertEqual(0, result.returncode, result.stderr)
                github = json.loads(state.read_text())
                self.assertEqual({"100": self.applied()}, github["rulesets"])
                self.assertEqual("loop-merge-queue", self.applied()["name"])
                self.assertIs(auto, github["allow_auto_merge"])  # land merges directly, so the setting stays as it was
                self.assertTrue(github["delete_branch_on_merge"])
                self.assertNotIn("allow_auto_merge", result.stdout)
                [restore] = [line.split("restore: ", 1)[1] for line in result.stdout.splitlines() if "restore: " in line]
                self.assertEqual("PR_TITLE", github["squash_merge_commit_title"])  # a one-commit PR lands its title too
                self.assertEqual("gh api -X PATCH 'repos/{owner}/{repo}' -F delete_branch_on_merge=false"
                                 " -f squash_merge_commit_title=COMMIT_OR_PR_TITLE", restore)
                self.assertIn("revert the ruleset: mise run setup:github --revert", result.stdout)
                self.assertNotIn("enforces nothing", result.stdout)
                self.assertNotIn("APPROVALS_APP", result.stdout)  # the approvals workflow has no App token any more
                subprocess.run(["sh", "-c", restore], env=self.env, check=True)
                github = json.loads(state.read_text())
                self.assertIs(auto, github["allow_auto_merge"])
                self.assertFalse(github["delete_branch_on_merge"])

    def test_setup_github_probes_the_rules_of_the_repos_default_branch(self) -> None:
        # #173: a repo that answered default_branch=dev.
        self.project = render(include_mise=True, include_agent_layer=True, include_fnox=True, default_branch="dev")
        self.env["MISE_TRUSTED_CONFIG_PATHS"] = str(self.project)
        state = self.fake_github()

        result = self.run_task("setup:github")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["dev"], json.loads(state.read_text())["probed"])

    def test_setup_github_syncs_the_labels_with_the_packs_labels_py_after_the_ruleset(self) -> None:
        state = self.fake_github(allow_auto_merge=True)

        result = self.run_task("setup:github")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["labels.py"], self.commands())
        lines = result.stdout.splitlines()
        self.assertLess(lines.index("revert the ruleset: mise run setup:github --revert"), lines.index("labels synced"))

        # --dry-run passes through and writes nothing to GitHub: no ruleset, no settings
        self.log.unlink()
        state = self.fake_github(allow_auto_merge=False)
        dry = self.run_task("setup:github", "--dry-run")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertEqual(["labels.py --dry-run"], self.commands())
        github = json.loads(state.read_text())
        self.assertEqual(({}, False), (github["rulesets"], github["allow_auto_merge"]))

        refused = self.run_task("setup:github", "--dry-run", "--revert")
        self.assertEqual(2, refused.returncode)
        self.assertIn("cannot be combined", refused.stderr)

        # without the installed skill it stops before any write
        (self.project / ".agents/skills/github-tracker/scripts/labels.py").unlink()
        missing = self.run_task("setup:github")
        self.assertEqual(1, missing.returncode)
        self.assertIn("run mise run agent:sync", missing.stderr)
        self.assertEqual({}, json.loads(state.read_text())["rulesets"])

    def fake_issue_forms(self) -> None:
        """The pack's issue_forms.py (#237), which setup:github only calls: it logs its arguments and exits FORMS_EXIT."""
        forms = self.project / ".agents/skills/github-tracker/scripts/issue_forms.py"
        forms.parent.mkdir(parents=True, exist_ok=True)
        forms.write_text(
            "import os, sys\n"
            "open(os.environ['COMMAND_LOG'], 'a').write(' '.join(['issue_forms.py', *sys.argv[1:]]) + '\\n')\n"
            "print('forms checked' if '--check' in sys.argv else 'forms synced')\n"
            "sys.exit(int(os.environ.get('FORMS_EXIT', '0')))\n"
        )

    def test_setup_github_syncs_the_issue_forms_after_the_labels(self) -> None:
        """#237: the forms' dropdowns follow .gatekeeper.yml's tracker as the labels do; a dry run only checks them."""
        for rules in ("rulesets", "free"):
            with self.subTest(rules=rules):
                self.log.unlink(missing_ok=True)
                self.fake_github(rules=rules, allow_merge_commit=True, allow_rebase_merge=True, allow_squash_merge=True)
                self.fake_issue_forms()

                result = self.run_task("setup:github")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(["labels.py", "issue_forms.py --sync"], self.commands())
                lines = result.stdout.splitlines()
                self.assertLess(lines.index("labels synced"), lines.index("forms synced"))

                self.log.unlink()
                self.env["FORMS_EXIT"] = "1"  # a drifted form: the dry run reports it and still exits 0
                dry = self.run_task("setup:github", "--dry-run")
                self.assertEqual(0, dry.returncode, dry.stderr)
                self.assertEqual(["labels.py --dry-run", "issue_forms.py --check"], self.commands())
                self.assertIn("forms checked", dry.stdout)

                failed = self.run_task("setup:github")  # a sync that cannot write a form fails the task
                self.assertEqual(1, failed.returncode)
                del self.env["FORMS_EXIT"]

    def test_setup_github_without_issue_forms_syncs_the_labels_alone(self) -> None:
        """A pack older than issue_forms.py: the labels sync as before and the forms are left alone, silently."""
        self.fake_github()
        result = self.run_task("setup:github")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["labels.py"], self.commands())
        self.assertEqual("labels synced", result.stdout.splitlines()[-1])

    def test_ci_issue_lint_posts_the_lint_and_fails_only_when_it_cannot_run(self) -> None:
        """#237: lint-issue's findings (exit 1) are a nudge in the sticky comment; any other failure fails the job."""
        lint = self.project / ".agents/skills/gatekeeper/scripts/gatekeeper.py"
        self.env["ISSUE_NUMBER"] = "42"
        absent = self.run_task("ci:issue-lint")
        self.assertEqual(0, absent.returncode, absent.stderr)
        self.assertIn("the issue linter is not installed", absent.stdout)
        self.assertEqual([], self.commands())

        lint.parent.mkdir(parents=True, exist_ok=True)
        lint.write_text(
            "import os, sys\n"
            "open(os.environ['COMMAND_LOG'], 'a').write(' '.join(['gatekeeper.py', *sys.argv[1:]]) + '\\n')\n"
            "sys.exit(int(os.environ['LINT_EXIT']))\n"
        )
        (lint.parent / "issue_lint.py").write_text("")  # the linter lint-issue runs, which the pack ships beside it
        for code, expected in ((0, 0), (1, 0), (2, 2), (3, 3)):
            with self.subTest(lint_exit=code):
                self.log.unlink(missing_ok=True)
                self.env["LINT_EXIT"] = str(code)
                result = self.run_task("ci:issue-lint")
                self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
                self.assertEqual(["gatekeeper.py lint-issue 42 --stage auto --post-comment"], self.commands())
                self.assertEqual(code == 1, "::notice::issue #42 has lint findings" in result.stdout)

        del self.env["ISSUE_NUMBER"]
        self.log.unlink()
        missing = self.run_task("ci:issue-lint")
        self.assertEqual(2, missing.returncode)
        self.assertIn("no ISSUE_NUMBER", missing.stderr)
        self.assertEqual([], self.commands())

    def test_ci_issue_lint_passes_untouched_on_a_pack_older_than_the_issue_linter(self) -> None:
        """A repo whose pinned pack has gatekeeper.py but no lint-issue (no issue_lint.py): the job stays green, says
        to upgrade, and never calls gatekeeper.py, which would exit 2 on the unknown verb."""
        lint = self.project / ".agents/skills/gatekeeper/scripts/gatekeeper.py"
        lint.parent.mkdir(parents=True, exist_ok=True)
        lint.write_text(
            "import os, sys\n"
            "open(os.environ['COMMAND_LOG'], 'a').write(' '.join(['gatekeeper.py', *sys.argv[1:]]) + '\\n')\n"
            "if 'lint-issue' in sys.argv:\n"
            "    print(\"gatekeeper.py: error: argument command: invalid choice: 'lint-issue'\", file=sys.stderr)\n"
            "    sys.exit(2)\n"
        )
        self.env["ISSUE_NUMBER"] = "1"
        result = self.run_task("ci:issue-lint")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("upgrade the gatekeeper pack", result.stdout)
        self.assertEqual([], self.commands())

    def test_setup_github_on_a_plan_without_rulesets_sets_squash_only_and_skips_the_ruleset(self) -> None:
        settings = {"allow_merge_commit": True, "allow_rebase_merge": True, "allow_squash_merge": False,
                    "delete_branch_on_merge": False, "squash_merge_commit_title": "COMMIT_OR_PR_TITLE"}
        state = self.fake_github(rules="free", **settings)

        result = self.run_task("setup:github")

        self.assertEqual(0, result.returncode, result.stderr)
        github = json.loads(state.read_text())
        self.assertEqual(({}, False), (github["rulesets"], github["allow_auto_merge"]))
        self.assertEqual({"allow_merge_commit": False, "allow_rebase_merge": False, "allow_squash_merge": True,
                          "delete_branch_on_merge": True, "squash_merge_commit_title": "PR_TITLE"}, {key: github[key] for key in settings})
        self.assertIn("GitHub enforces nothing on the default branch", result.stdout)
        self.assertNotIn("revert the ruleset", result.stdout)
        self.assertEqual(["labels.py"], self.commands())
        [restore] = [line.split("restore: ", 1)[1] for line in result.stdout.splitlines() if "restore: " in line]
        subprocess.run(["sh", "-c", restore], env=self.env, check=True)
        github = json.loads(state.read_text())
        self.assertEqual(settings, {key: github[key] for key in settings})

        # --dry-run writes nothing on this path either; --revert has no ruleset to delete
        self.log.unlink()
        dry = self.run_task("setup:github", "--dry-run")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertEqual(["labels.py --dry-run"], self.commands())
        self.assertEqual(settings, {key: json.loads(state.read_text())[key] for key in settings})
        self.assertIn("dry run: this plan has no rulesets", dry.stdout)
        self.assertNotIn("required checks:", dry.stdout)  # a real run here applies no ruleset, so names none
        revert = self.run_task("setup:github", "--revert")
        self.assertEqual(0, revert.returncode, revert.stderr)
        self.assertIn("nothing to revert", revert.stdout)

    def test_setup_github_on_a_plan_without_rulesets_stops_when_the_settings_read_fails(self) -> None:
        settings = {"allow_merge_commit": True, "allow_rebase_merge": True, "allow_squash_merge": False,
                    "delete_branch_on_merge": False}
        state = self.fake_github(rules="free", settings_read_fails=True, **settings)

        result = self.run_task("setup:github")

        self.assertNotEqual(0, result.returncode)
        self.assertIn("HTTP 502", result.stderr)
        self.assertNotIn("restore: ", result.stdout)
        self.assertEqual(settings, {key: json.loads(state.read_text())[key] for key in settings})
        self.assertEqual([], self.commands())

    def test_setup_github_stops_on_any_other_rules_read_error_before_a_write(self) -> None:
        state = self.fake_github(rules="denied", allow_merge_commit=True)

        result = self.run_task("setup:github")

        self.assertEqual(1, result.returncode)
        self.assertIn("Resource not accessible by integration (HTTP 403)", result.stderr)
        github = json.loads(state.read_text())
        self.assertEqual(({}, False, True), (github["rulesets"], github["allow_auto_merge"], github["allow_merge_commit"]))
        self.assertEqual([], self.commands())

    def test_setup_github_updates_its_ruleset_found_by_name(self) -> None:
        state = self.fake_github({"5": {"name": "loop-merge-queue", "rules": []}}, allow_auto_merge=True)

        result = self.run_task("setup:github")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({"5": self.applied()}, json.loads(state.read_text())["rulesets"])
        gone = self.run_task("merge-queue")  # the alias went with the queue
        self.assertNotEqual(0, gone.returncode)
        self.assertEqual({"5": self.applied()}, json.loads(state.read_text())["rulesets"])

    def test_setup_github_drops_the_queue_from_its_ruleset_found_by_name(self) -> None:
        # A repo rendered with the old default has a queue in its live ruleset; the default render removes it.
        state = self.fake_github({"5": {"name": "loop-merge-queue", "rules": [{"type": "merge_queue"}]}},
                                 allow_auto_merge=True)

        result = self.run_task("setup:github")

        self.assertEqual(0, result.returncode, result.stderr)
        [applied] = json.loads(state.read_text())["rulesets"].values()
        self.assertEqual(self.applied(), applied)
        self.assertNotIn("merge_queue", [rule["type"] for rule in applied["rules"]])

    def test_setup_github_leaves_another_main_ruleset_untouched(self) -> None:
        main = {"name": "main", "rules": [{"type": "pull_request",
                                           "parameters": {"required_approving_review_count": 2}}]}
        state = self.fake_github({"7": main}, allow_auto_merge=True)

        self.assertEqual(0, self.run_task("setup:github").returncode)
        self.assertEqual({"7": main, "100": self.applied()}, json.loads(state.read_text())["rulesets"])
        self.assertEqual(0, self.run_task("setup:github", "--revert").returncode)
        self.assertEqual({"7": main}, json.loads(state.read_text())["rulesets"])

    def test_setup_github_revert_deletes_its_ruleset_by_name_and_is_done_when_gone(self) -> None:
        state = self.fake_github({"5": {"name": "loop-merge-queue", "rules": []}}, allow_auto_merge=True)

        self.assertEqual(0, self.run_task("setup:github", "--revert").returncode)
        self.assertEqual({}, json.loads(state.read_text())["rulesets"])
        again = self.run_task("setup:github", "--revert")
        self.assertEqual(0, again.returncode, again.stderr)
        self.assertIn("nothing to revert", again.stdout)

        self.fake_github({"5": {"name": "loop-merge-queue", "rules": []}}, allow_auto_merge=True, delete_404=True)
        raced = self.run_task("setup:github", "--revert")  # another run deleted it between list and DELETE
        self.assertEqual(0, raced.returncode, raced.stderr)

    def use_dev1_project(self, edit: tuple[str, str] | None = None) -> str:
        """Run the tasks in a copy of dev1_project() with `edit` (old, new) committed in ci.yml, updated to this tree with
        post-gen's _ci_caller.py run as an update runs it; returns the caller's note."""
        project = scratch() / "project"
        shutil.copytree(dev1_project(), project, symlinks=True)
        if edit:
            ci = project / ".github/workflows/ci.yml"
            self.assertIn(edit[0], ci.read_text())
            ci.write_text(ci.read_text().replace(edit[0], edit[1], 1))
            commit(project, "our edit")
        copier("update", "--trust", "--defaults", "--skip-tasks", cwd=project)
        self.project = project
        self.env["MISE_TRUSTED_CONFIG_PATHS"] = str(project)
        return caller(project)

    def required(self, state: Path) -> list[dict]:
        """The required checks of the one ruleset the stub gh holds, whole: each context with its integration_id."""
        [ruleset] = json.loads(state.read_text())["rulesets"].values()
        rule = next(rule for rule in ruleset["rules"] if rule["type"] == "required_status_checks")
        return rule["parameters"]["required_status_checks"]

    @staticmethod
    def checks(*merge: str) -> list[dict]:
        """The ruleset's required checks with `merge` as the merge checks: Actions' checks (integration 15368), then the status."""
        return [*({"context": name, "integration_id": 15368} for name in (*merge, "loop-check")), {"context": "loop:approvals"}]

    def test_setup_github_requires_the_bare_checks_of_a_ci_yml_the_update_could_not_move(self) -> None:
        # #209: ci.yml keeps its own jobs lint and check, which post `check` and `lint`; `loop / check` never comes.
        own = "\n  own:\n    needs: check\n    runs-on: ubuntu-latest\n    steps:\n      - run: mise run own\n"
        for why, edit in (("an edit", ("    timeout-minutes: 45\n", "    timeout-minutes: 60\n")),
                          ("a needs: on check", (CI_CHECK_END, CI_CHECK_END + own))):
            with self.subTest(why):
                self.assertIn("was left as it is", self.use_dev1_project(edit))
                state = self.fake_github()

                result = self.run_task("setup:github")

                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(self.checks("check", "lint"), self.required(state))
                self.assertIn("ci.yml has no job that calls loop-checks.yml", result.stdout)
                self.assertIn("required checks: check, lint, loop-check, loop:approvals", result.stdout)
                self.assertNotIn("warning", result.stdout + result.stderr)
                # the template's file is left as it is: the task derives the contexts each time it applies them
                self.assertIn({"context": "loop / check", "integration_id": 15368},
                              self.applied()["rules"][3]["parameters"]["required_status_checks"])

    def test_setup_github_warns_when_no_job_posts_a_bare_check_it_requires(self) -> None:
        # Four-space indents, and a `check` key outside `jobs:`, which no job posts.
        (self.project / ".github/workflows/ci.yml").write_text(
            "name: CI\non: push\nenv:\n    check: strict\njobs:\n    build:\n        runs-on: ubuntu-latest\n"
            "        steps:\n            - run: make\n    lint:\n        runs-on: ubuntu-latest\n        steps:\n"
            "            - run: make lint\n")
        state = self.fake_github()

        result = self.run_task("setup:github")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.checks("check", "lint"), self.required(state))
        self.assertIn("warning: no job in ci.yml posts the check `check`", result.stdout)
        self.assertNotIn("posts the check `lint`", result.stdout)

    def test_setup_github_requires_the_checks_under_the_key_of_the_job_that_calls_loop_checks(self) -> None:
        ci = self.project / ".github/workflows/ci.yml"
        text = ci.read_text()
        self.assertIn("\n  loop:\n    uses: ./.github/workflows/loop-checks.yml\n", text)
        ci.write_text(text.replace("\n  loop:\n    uses: ./.github/workflows/loop-checks.yml\n",
                                   "\n  'merge-checks': # ours\n    uses: ./.github/workflows/loop-checks.yml # the merge checks\n", 1))
        state = self.fake_github({"5": {"name": "loop-merge-queue", "rules": []}})  # an update, so the PUT carries them too

        result = self.run_task("setup:github")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.checks("merge-checks / check", "merge-checks / lint"), self.required(state))
        self.assertIn("ci.yml's job `merge-checks` calls loop-checks.yml", result.stdout)
        self.assertIn("required checks: merge-checks / check, merge-checks / lint, loop-check, loop:approvals", result.stdout)

    def test_setup_github_requires_loop_check_and_loop_lint_for_a_fresh_and_a_pristine_updated_project(self) -> None:
        for project in ("fresh", "pristine, updated from v0.16.0-dev.1"):
            with self.subTest(project):
                if project != "fresh":
                    self.assertIn("became the job `loop`", self.use_dev1_project())
                state = self.fake_github()

                result = self.run_task("setup:github")

                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(self.checks("loop / check", "loop / lint"), self.required(state))
                self.assertIn("ci.yml's job `loop` calls loop-checks.yml", result.stdout)
                self.assertIn("required checks: loop / check, loop / lint, loop-check, loop:approvals", result.stdout)

    def test_setup_github_names_the_checks_as_github_does_after_each_jobs_name_or_key(self) -> None:
        # GitHub names a job's check after its own `name:`, else its key; a step's name: or uses: and a run: block's
        # text are not the job's. Each case: ci.yml's jobs, the merge checks required, the lines printed, the warnings.
        head = "name: CI\non: push\njobs:\n"
        call = "    uses: ./.github/workflows/loop-checks.yml\n"
        build = ("  build:\n    runs-on: ubuntu-latest\n    steps:\n      - name: Checkout\n        uses: actions/checkout@v6\n"
                 "      - name: check\n        uses: ./.github/workflows/loop-checks.yml\n"
                 "      - run: |\n          uses: ./.github/workflows/loop-checks.yml\n          name: check\n")
        lint = "  lint:\n    runs-on: ubuntu-latest\n    steps:\n      - run: mise run lint\n"
        cases = (
            ("a caller with a name: posts under it", "  loop:\n    name: Merge checks\n" + call,
             ("Merge checks / check", "Merge checks / lint"),
             ["ci.yml's job `loop` (name: `Merge checks`) calls loop-checks.yml, so GitHub names its checks"
              " `Merge checks / check` and `Merge checks / lint`"], []),
            # b's properties sit deeper than a's: each job's own indent counts
            ("every caller is named", "  a:\n" + call + "  b:\n      name: B\n  " + call,
             ("a / check", "B / check", "a / lint", "B / lint"),
             ["ci.yml's job `a` calls loop-checks.yml, so GitHub names its checks `a / check` and `a / lint`",
              "ci.yml's job `b` (name: `B`) calls loop-checks.yml, so GitHub names its checks `B / check` and `B / lint`"], []),
            ("a job named check under another key posts check", "  verify:\n    name: check\n    runs-on: ubuntu-latest\n"
             "    steps:\n      - run: make\n" + lint, ("check", "lint"), ["ci.yml has no job that calls loop-checks.yml"], []),
            ("a job keyed check with another name posts that name", "  check:\n    name: Full Check\n    runs-on: ubuntu-latest\n"
             "    steps:\n      - run: make\n" + lint, ("check", "lint"), [], ["check"]),
            ("a step's name: and uses: and a run: block are not the job's", build + lint, ("check", "lint"),
             ["ci.yml has no job that calls loop-checks.yml"], ["check"]),
            ("a job calling another workflow is no caller", "  check:\n    uses: ./.github/workflows/other.yml\n" + lint,
             ("check", "lint"), ["ci.yml has no job that calls loop-checks.yml"], []),
        )
        ci = self.project / ".github/workflows/ci.yml"
        for why, jobs, merge, said, warned in cases:
            with self.subTest(why):
                ci.write_text(head + jobs)
                state = self.fake_github()

                result = self.run_task("setup:github")

                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(self.checks(*merge), self.required(state))
                for line in said:
                    self.assertIn(line, result.stdout.splitlines() if line.startswith("ci.yml's job") else result.stdout)
                self.assertIn("required checks: " + ", ".join((*merge, "loop-check", "loop:approvals")), result.stdout)
                self.assertEqual([f"warning: no job in ci.yml posts the check `{name}`" for name in warned],
                                 [line.split(" (", 1)[0] for line in result.stdout.splitlines() if line.startswith("warning")])

    def test_setup_github_writes_nothing_when_the_callers_name_is_an_expression(self) -> None:
        # GitHub evaluates the name on the runner: any name written here is a guess, which would block every PR.
        (self.project / ".github/workflows/ci.yml").write_text(
            "name: CI\non: push\njobs:\n  loop:\n    name: ${{ github.workflow }} checks\n"
            "    uses: ./.github/workflows/loop-checks.yml\n")
        state = self.fake_github({"5": {"name": "loop-merge-queue", "rules": []}})

        result = self.run_task("setup:github")

        self.assertEqual(1, result.returncode)
        self.assertIn("its name: `${{ github.workflow }} checks` is an expression", result.stderr)
        self.assertIn("nothing was written", result.stderr)
        github = json.loads(state.read_text())
        self.assertEqual(({"5": {"name": "loop-merge-queue", "rules": []}}, False), (github["rulesets"], github["delete_branch_on_merge"]))
        self.assertEqual([], self.commands())  # labels.py never ran

        dry = self.run_task("setup:github", "--dry-run")  # #216: the dry run stops the same way

        self.assertEqual(1, dry.returncode)
        self.assertIn("its name: `${{ github.workflow }} checks` is an expression", dry.stderr)
        self.assertNotIn("required checks:", dry.stdout)
        github = json.loads(state.read_text())
        self.assertEqual({"5": {"name": "loop-merge-queue", "rules": []}}, github["rulesets"])
        self.assertEqual([], [call for call in github["calls"] if call[0] != "GET"])
        self.assertEqual([], self.commands())

    def test_setup_github_dry_run_prints_the_required_checks_a_real_run_prints_and_writes_nothing(self) -> None:
        # #216: the dry run names the checks from ci.yml as the real run does, then stops before the first write.
        ci = self.project / ".github/workflows/ci.yml"
        cases = (("a job calls loop-checks.yml", None, "required checks: loop / check, loop / lint, loop-check, loop:approvals"),
                 # no caller, and no job posts `check`: the reason and the warning both come out
                 ("no job calls loop-checks.yml", "name: CI\non: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n"
                  "    steps:\n      - run: make\n  lint:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make lint\n",
                  "required checks: check, lint, loop-check, loop:approvals"))
        for why, jobs, required in cases:
            with self.subTest(why):
                if jobs:
                    ci.write_text(jobs)
                self.log.unlink(missing_ok=True)
                state = self.fake_github(delete_branch_on_merge=False)

                dry = self.run_task("setup:github", "--dry-run")

                self.assertEqual(0, dry.returncode, dry.stderr)
                self.assertIn(required, dry.stdout.splitlines())
                github = json.loads(state.read_text())
                self.assertEqual(({}, False), (github["rulesets"], github["delete_branch_on_merge"]))
                self.assertTrue(github["calls"])
                self.assertEqual([], [call for call in github["calls"] if call[0] != "GET"])  # the stub gh sees only reads
                self.assertEqual(["labels.py --dry-run"], self.commands())
                lines = dry.stdout.splitlines()
                self.assertEqual(["dry run: the ruleset and repository settings are left as they are", "labels synced"],
                                 lines[lines.index(required) + 1:])

                self.fake_github()
                real = self.run_task("setup:github")

                self.assertEqual(0, real.returncode, real.stderr)
                said = real.stdout.splitlines()
                # the same lines up to the required checks: the reason, the warnings, the checks
                self.assertEqual(said[:said.index(required) + 1], lines[:lines.index(required) + 1])
                if jobs:
                    self.assertIn("ci.yml has no job that calls loop-checks.yml", dry.stdout)
                    self.assertIn("warning: no job in ci.yml posts the check `check`", dry.stdout)
                else:
                    self.assertIn("ci.yml's job `loop` calls loop-checks.yml", dry.stdout)

    def test_setup_github_without_a_ci_yml(self) -> None:
        # include_ci false renders no ci.yml and a ruleset without the merge checks; a repo that deleted its ci.yml
        # keeps them, and no job posts them.
        for why in ("ci.yml deleted", "include_ci false"):  # the second renders its own project
            with self.subTest(why):
                if why == "include_ci false":
                    self.project = render(include_mise=True, include_agent_layer=True, include_fnox=True, include_ci=False)
                    self.env["MISE_TRUSTED_CONFIG_PATHS"] = str(self.project)
                else:
                    (self.project / ".github/workflows/ci.yml").unlink()
                self.assertFalse((self.project / ".github/workflows/ci.yml").exists())
                state = self.fake_github()

                result = self.run_task("setup:github")

                self.assertEqual(0, result.returncode, result.stderr)
                if why == "include_ci false":
                    self.assertEqual([{"context": "loop:approvals"}], self.required(state))
                    self.assertIn("required checks: loop:approvals\n", result.stdout)
                    self.assertNotIn("loop-checks.yml", result.stdout)
                else:
                    self.assertEqual(self.checks("check", "lint"), self.required(state))
                    self.assertIn("warning: no job in ci.yml posts the check `check`", result.stdout)
                    self.assertIn("warning: no job in ci.yml posts the check `lint`", result.stdout)

    def ci_parts(self, base: str | None) -> list[str]:
        """ci:parts with BASE_REF set to base (unset when None); the parts it lists."""
        self.env.pop("BASE_REF", None)
        if base is not None:
            self.env["BASE_REF"] = base
        result = self.run_task("ci:parts")
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout)

    def ci_parts_repo(self) -> str:
        """The project as a git repo with mise and a python3 that has tomllib on PATH; the first commit's SHA."""
        (self.bin / "python3").symlink_to(sys.executable)  # macOS's /usr/bin/python3 3.9 has no tomllib
        self.initialize_git()
        return self.git("rev-parse", "HEAD")

    def git(self, *arguments: str) -> str:
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *arguments],
                              cwd=self.project, check=True, capture_output=True, text=True).stdout.strip()

    def change_from(self, base: str, edits: dict[str, str | None]) -> None:
        """Checks out a branch at base and commits edits on it: a path's new text, or None to delete it."""
        self.git("checkout", "-q", "-B", "change", base)
        for name, text in edits.items():
            if text is None:
                (self.project / name).unlink()
            else:
                (self.project / name).parent.mkdir(parents=True, exist_ok=True)
                (self.project / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "--no-verify", "--allow-empty", "-qm", "change")

    def edit(self, name: str, old: str, new: str) -> str:
        text = (self.project / name).read_text()
        self.assertIn(old, text)
        return text.replace(old, new, 1)

    PYTHON_LOCK = (
        'version = 1\nrequires-python = ">=3.14"\n\n'
        '[[package]]\nname = "agent-layer-test"\nversion = "0.1.0"\nsource = { editable = "." }\n'
        'dependencies = []\n\n'
        '[[package]]\nname = "pytest"\nversion = "9.1.0"\nsource = { registry = "https://pypi.org/simple" }\n'
    )

    def test_ci_parts_runs_every_part_without_a_base_it_can_compare_with(self) -> None:
        output = self.bin / "github-output"
        self.env["GITHUB_OUTPUT"] = str(output)
        everything = ["check:lint", "check:secrets", "check:unit"]
        self.ci_parts_repo()
        self.change_from("HEAD", {"README.md": "# changed\n"})

        for base in (None, "", "0" * 40, "1" * 40, "main"):  # main: no origin/main in this checkout
            with self.subTest(base=base):
                self.assertEqual(everything, self.ci_parts(base))
        self.assertEqual(f"parts={json.dumps(everything)}\n", output.read_text().splitlines(keepends=True)[-1])

    def test_ci_parts_selects_parts_by_the_files_changed_since_the_merge_base(self) -> None:
        (self.project / "uv.lock").write_text(self.PYTHON_LOCK)
        base = self.ci_parts_repo()
        everything = ["check:lint", "check:secrets", "check:unit"]
        prose = ["check:lint", "check:secrets"]
        module = (self.project / "src/agent_layer_test/__init__.py").read_text()
        self.assertTrue(module)  # git detects a rename only of a file with content
        bump = {"pyproject.toml": self.edit("pyproject.toml", 'version = "0.1.0"', 'version = "0.2.0"'),
                "uv.lock": self.PYTHON_LOCK.replace('version = "0.1.0"', 'version = "0.2.0"'),
                "CHANGELOG.md": "# Changelog\n\n## 0.2.0\n"}
        dependency = {"pyproject.toml": self.edit("pyproject.toml", "dependencies = []", 'dependencies = ["idna>=3"]'),
                      "uv.lock": self.PYTHON_LOCK.replace("dependencies = []", 'dependencies = [{ name = "idna" }]')
                      + '\n[[package]]\nname = "idna"\nversion = "3.10"\nsource = { registry = "https://pypi.org/simple" }\n'}
        for name, edits, expected in (
            ("README only", {"README.md": "# changed\n"}, prose),
            ("version bump", bump, prose),
            ("dependency added", dependency, everything),
            ("src changed", {"src/agent_layer_test/__init__.py": "VALUE = 2\n"}, everything),
            ("a test file changed", {"tests/test_new.py": "def test_it():\n    pass\n"}, everything),
            ("a file moved out of src into docs", {"src/agent_layer_test/__init__.py": None,
                                                   "docs/moved.py": module}, everything),
            ("docs only", {"docs/notes.md": "notes\n", "docs/diagram.svg": "<svg/>\n"}, prose),
            ("a nested Markdown file", {"src/agent_layer_test/NOTES.md": "notes\n"}, prose),
            ("version and another key", {**bump, "pyproject.toml": bump["pyproject.toml"].replace(
                'description = "', 'description = "Now ')}, everything),
            ("version of a dependency", {"uv.lock": self.PYTHON_LOCK.replace('"9.1.0"', '"9.2.0"')}, everything),
            ("lock that fails to parse", {"uv.lock": self.PYTHON_LOCK + "[[package\n"}, everything),
            ("lock deleted", {"uv.lock": None}, everything),
            ("pyproject added in a subfolder", {"sub/pyproject.toml": '[project]\nname = "s"\nversion = "1"\n'},
             everything),
        ):
            with self.subTest(name):
                self.change_from(base, edits)
                self.assertEqual(expected, self.ci_parts(base))

        self.git("update-ref", "refs/remotes/origin/main", base)  # a PR: BASE_REF is its base branch
        self.change_from(base, {"README.md": "# changed\n"})
        self.assertEqual(prose, self.ci_parts("main"))

    def test_ci_parts_drops_a_node_version_bump(self) -> None:
        self.project = render("software/node", include_mise=True, include_agent_layer=True, include_fnox=True)
        self.env["MISE_TRUSTED_CONFIG_PATHS"] = str(self.project)
        lock = {"name": "agent-layer-test", "version": "0.1.0", "lockfileVersion": 3, "requires": True,
                "packages": {"": {"name": "agent-layer-test", "version": "0.1.0"},
                             "node_modules/vitest": {"version": "4.0.0"}}}
        (self.project / "package-lock.json").write_text(json.dumps(lock, indent=2))
        (self.project / "src/release.json").write_text('{"version": "1"}\n')
        base = self.ci_parts_repo()

        def locked(**changes: object) -> str:
            changed = json.loads(json.dumps(lock))
            for path, value in changes.items():
                *parents, key = path.split("/")
                target = changed
                for parent in parents:
                    target = target["packages"][parent.replace("+", "/")] if parent != "root" else target
                target[key] = value
            return json.dumps(changed, indent=2)

        bump = {"package.json": self.edit("package.json", '"version": "0.1.0"', '"version": "0.2.0"'),
                "package-lock.json": locked(**{"version": "0.2.0", "root//version": "0.2.0"})}
        everything = ["check:lint", "check:secrets", "check:unit"]
        for name, edits, expected in (
            ("version bump", bump, ["check:lint", "check:secrets"]),
            ("a dependency's version", {**bump, "package-lock.json": locked(
                **{"version": "0.2.0", "root//version": "0.2.0", "root/node_modules+vitest/version": "4.1.0"})},
             everything),
            ("another JSON file's version", {"src/release.json": '{"version": "2"}\n'}, everything),
            ("another package.json key", {"package.json": self.edit("package.json", '"version": "0.1.0"',
                                                              '"version": "0.1.0", "license": "MIT"')}, everything),
        ):
            with self.subTest(name):
                self.change_from(base, edits)
                self.assertEqual(expected, self.ci_parts(base))

    def test_ci_parts_globs_exclude_with_bang_and_star_stays_in_one_folder(self) -> None:
        (self.project / ".github/check-paths.yml").write_text(
            "# a comment\n"
            '"check:unit":\n  - "src/**"\n  - mise.toml # a plain path\n  - "!src/**/*.md"\n'
            "check:secrets:\n  - '*.toml'\n"
        )
        base = self.ci_parts_repo()
        for name, edits, expected in (
            ("dir/** matches below it", {"src/a/b/c.py": "x\n"}, ["check:lint", "check:unit"]),
            ("! excludes what a glob matched", {"src/a/NOTES.md": "x\n"}, ["check:lint"]),
            ("a plain path", {"mise.toml": self.edit("mise.toml", "[tasks", "# edited\n[tasks")},
             ["check:lint", "check:secrets", "check:unit"]),
            ("* stays within one folder", {"sub/x.toml": "x = 1\n"}, ["check:lint"]),
            ("* at the top", {"x.toml": "x = 1\n"}, ["check:lint", "check:secrets"]),
            ("nothing changed", {}, ["check:lint"]),
        ):
            with self.subTest(name):
                self.change_from(base, edits)
                self.assertEqual(expected, self.ci_parts(base))

    def test_ci_parts_reads_a_one_line_flow_list_as_dorny_did(self) -> None:
        (self.project / ".github/check-paths.yml").write_text('"check:unit": ["src/**", \'!src/**/*.md\']\n')
        base = self.ci_parts_repo()

        for name, edits, expected in (
            ("a source file", {"src/a.py": "x = 1\n"}, ["check:lint", "check:secrets", "check:unit"]),
            ("an excluded Markdown file under src", {"src/notes.md": "x\n"},
             ["check:lint", "check:secrets"]),
        ):
            with self.subTest(name):
                self.change_from(base, edits)
                self.assertEqual(expected, self.ci_parts(base))

    def test_ci_parts_fails_on_a_filter_line_it_cannot_read(self) -> None:
        base = self.ci_parts_repo()
        self.env["BASE_REF"] = base
        for name, text in (
            ("an anchor", '"check:unit": &unit\n  - "src/**"\n'),
            ("a comma inside a quoted flow item", '"check:unit": ["a,b/**"]\n'),
            ("a nested flow list", '"check:unit": [["src/**"]]\n'),
            ("an alias as a flow item", '"check:unit": [*u]\n'),
        ):
            with self.subTest(name):
                (self.project / ".github/check-paths.yml").write_text(text)

                result = self.run_task("ci:parts")

                self.assertNotEqual(0, result.returncode)
                self.assertIn("check-paths.yml:1:", result.stderr)

    def test_ci_parts_on_a_push_the_merge_queue_tested_lists_no_part(self) -> None:
        gh = self.bin / "gh"
        gh.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$COMMAND_LOG"\n[ -n "$GH_COUNT" ] || exit 1\n[ "$GH_COUNT" = 0 ] && exit 0\necho "$GH_COUNT"\n')
        gh.chmod(0o755)
        self.env.update({"GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": "abc",
                         "GITHUB_WORKFLOW_REF": "o/r/.github/workflows/ci.yml@refs/heads/main"})
        everything = ["check:lint", "check:secrets", "check:unit"]
        # A wrong skip leaves main untested, so anything but a found run, the lookup failing included, runs every part.
        for event, count, expected in (("push", "https://github.com/o/r/actions/runs/7", []), ("push", "0", everything), ("push", "", everything),
                                       ("push", "null", everything), ("push", "false", everything),
                                       ("push", "-1", everything), ("push", "error", everything),
                                       ("merge_group", "https://github.com/o/r/actions/runs/7", everything),
                                       ("pull_request", "https://github.com/o/r/actions/runs/7", everything)):
            with self.subTest(event=event, count=count):
                self.env.update({"GITHUB_EVENT_NAME": event, "GH_COUNT": count})
                result = self.run_task("ci:parts")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(expected, json.loads(result.stdout))
        self.assertIn(
            "api repos/o/r/actions/workflows/ci.yml/runs?event=merge_group&status=success&head_sha=abc --jq .workflow_runs[0].html_url // empty",
            self.commands(),
        )

    def test_ci_parts_in_a_monorepo_root_lists_the_roots_own_parts_by_their_bare_names(self) -> None:
        config = self.project / "mise.toml"
        config.write_text("monorepo_root = true\n" + config.read_text() + '\n[monorepo]\nconfig_roots = ["sub"]\n')
        (self.project / "sub").mkdir()
        (self.project / "sub/mise.toml").write_text('[tasks."check:sub"]\nrun = "true"\n')

        result = self.run_task("ci:parts")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["check:lint", "check:secrets", "check:unit"], json.loads(result.stdout))

    def test_ci_check_passes_only_when_plan_and_parts_passed_and_names_a_failed_part(self) -> None:
        self.fake_github(failed_jobs=["loop / check:unit", "loop / test:affected", "loop / plan"])  # ci.yml's job `loop` calls them
        self.env.update({"GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1"})

        for plan, parts, planned, code in (("success", "success", '["check:unit"]', 0),
                                           ("success", "failure", '["check:unit"]', 1),
                                           ("success", "skipped", '["check:unit"]', 1),
                                           ("success", "skipped", "[]", 0),  # nothing to run: a queued commit's push
                                           ("failure", "skipped", "", 1)):
            with self.subTest(plan=plan, parts=parts, planned=planned):
                self.env.update({"PLAN": plan, "PARTS": parts, "PLANNED": planned})
                result = self.run_task("ci:check")
                self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        self.assertIn("::error::check:unit failed; rerun it with: mise run check:unit", result.stdout)
        self.assertIn("::error::test:affected failed; rerun it with: mise run test:affected", result.stdout)  # a narrowed PR's test part
        self.assertNotIn("plan failed", result.stdout)

    def approvals_run(self, code: int, said: bool = True, **env: str) -> tuple[subprocess.CompletedProcess[str], dict]:
        """ci:approvals against a fake approvals.py that prints one line (none when not said) and exits with code."""
        script = self.project / ".agents/skills/gatekeeper/scripts/gatekeeper.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        printed = f"print('approvals said {code}')\n" if said else ""
        script.write_text(f"import sys\n{printed}sys.exit({code})\n")
        state = self.bin / "github.json"
        if not state.exists():
            self.fake_github(pr=["abc123", "false", "owner"], allow_auto_merge=True)
        self.env.update({"GITHUB_REPOSITORY": "o/r", "EVENT": "pull_request", "ACTION": "labeled", "PR": "7",
                         "QUEUE_HEAD": "", "RUN_URL": "https://example.com/run", **env})
        result = self.run_task("ci:approvals")
        return result, json.loads(state.read_text())

    def test_ci_approvals_posts_the_merge_result_as_the_loop_approvals_status(self) -> None:
        # 4 is a PR outside the loop under `required: false`: the gatekeeper doesn't judge it, so it passes;
        # 1 (refused) and any other code fail. Without output, each state posts its own description.
        for code, said, state, exit_code, description in (
            (0, True, "success", 0, "approvals said 0"),
            (3, True, "pending", 0, "approvals said 3"),
            (4, True, "success", 0, "approvals said 4"),
            (4, False, "success", 0, "outside the loop; its checks and labels decide"),
            (1, True, "failure", 1, "approvals said 1"),
            (2, True, "failure", 1, "approvals said 2"),
            (2, False, "failure", 1, "loop:approvals exited 2"),
        ):
            with self.subTest(code=code, said=said):
                (self.bin / "github.json").unlink(missing_ok=True)
                result, github = self.approvals_run(code, said)
                self.assertEqual(exit_code, result.returncode, result.stdout + result.stderr)
                self.assertEqual(
                    [{"sha": "abc123", "state": state, "context": context,
                      "description": description, "target_url": "https://example.com/run"}
                     for context in ("loop:approvals", "gatekeeper")],
                    github["statuses"],
                )
                self.assertEqual([], github["edits"])  # the status only: no merge, whatever the result

    def test_ci_approvals_never_merges_a_green_pr(self) -> None:
        # loop:land gates every landable PR as one batch under a lock; a merge here would skip that gate.
        for auto in (True, False):
            with self.subTest(allow_auto_merge=auto):
                self.fake_github(pr=["abc123", "false", "owner"], allow_auto_merge=auto)
                result, github = self.approvals_run(0)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertEqual([("abc123", "success")] * 2, [(s["sha"], s["state"]) for s in github["statuses"]])
                self.assertEqual([], github["edits"])  # the fake gh records every `gh pr merge` here
                self.assertNotIn("auto-merge", result.stdout + result.stderr)
        self.assertNotIn("gh pr merge", (self.project / "mise.toml").read_text())

    def test_loop_land_runs_approvals_land_on_the_pr_and_keeps_its_exit(self) -> None:
        script = self.project / ".agents/skills/gatekeeper/scripts/gatekeeper.py"
        missing = self.run_task("loop:land", "7")
        self.assertEqual(1, missing.returncode)
        self.assertIn("run mise run agent:sync", missing.stderr)

        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("import sys\nprint(' '.join(sys.argv[1:]))\nsys.exit(3)\n")
        waiting = self.run_task("loop:land", "7")
        self.assertEqual(3, waiting.returncode, waiting.stderr)
        self.assertEqual("land 7", waiting.stdout.strip())
        waited = self.run_task("loop:land", "7", "--wait")
        self.assertEqual(3, waited.returncode, waited.stderr)
        self.assertEqual("land 7 --wait", waited.stdout.strip())

    def test_ci_approvals_on_a_push_removes_the_merge_approval_first(self) -> None:
        for label_delete, code, states in ((None, 0, ["pending"]), ("404", 0, ["pending"]), ("403", 1, ["failure"])):
            with self.subTest(label_delete=label_delete):
                self.fake_github(pr=["abc123", "false", "owner"], label_delete=label_delete)
                result, github = self.approvals_run(3, ACTION="synchronize")
                self.assertEqual(code, result.returncode, result.stdout + result.stderr)
                self.assertEqual([["DELETE", "repos/o/r/issues/7/labels/approved:merge"]], github["edits"])
                self.assertEqual(states * 2, [status["state"] for status in github["statuses"]])
        # Only the label being absent is tolerated; any other failure is printed and fails the job.
        self.assertIn("could not remove approved:merge", result.stderr)
        self.assertIn("HTTP 403", result.stderr)

    def test_ci_approvals_passes_dependabot_and_skips_a_draft_and_a_queue_commit_only_with_the_queue(self) -> None:
        _, unqueued = self.approvals_run(2, EVENT="merge_group", QUEUE_HEAD="q1", PR="")
        self.assertEqual([], unqueued["statuses"])  # without the queue no merge_group run reaches here

        self.fake_github(pr=["abc123", "false", "app/dependabot"])
        _, dependabot = self.approvals_run(2)
        self.assertEqual([("abc123", "success")] * 2, [(s["sha"], s["state"]) for s in dependabot["statuses"]])

        self.fake_github(pr=["abc123", "true", "owner"])
        draft, github = self.approvals_run(2)
        self.assertEqual(0, draft.returncode, draft.stderr)
        self.assertEqual([], github["statuses"])

        self.project = render(merge_queue=True)
        self.env["MISE_TRUSTED_CONFIG_PATHS"] = str(self.project)
        (self.bin / "github.json").unlink()
        _, queued = self.approvals_run(2, EVENT="merge_group", QUEUE_HEAD="q1", PR="")
        self.assertEqual([("q1", "success")] * 2, [(s["sha"], s["state"]) for s in queued["statuses"]])

    def test_check_passes_in_a_generated_python_project_and_check_lint_fails_on_what_a_hook_finds(self) -> None:
        # Real toolchain: the project's mise tools and its hooks' own environments, installed.
        project = render()
        git = lambda *args: subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                                           cwd=project, check=True, capture_output=True, text=True).stdout
        git("init", "-q", "-b", "main")
        git("add", "-A")
        git("commit", "--no-verify", "-qm", "chore: scaffold")
        # The skill agent:sync vendors for lint:loop-config, which fails naming agent:sync without it in a repo with
        # .gatekeeper.yml (#246, #252): the pinned pack's loop_config.py then checks the seeded .gatekeeper.yml and
        # .agents/loop.yml. Left untracked, so the whole-repo lints read only the project's own files.
        shutil.copytree(pinned_pack() / "omnigent/skills/omnigent-agents", project / ".agents/skills/omnigent-agents",
                        ignore=shutil.ignore_patterns("__pycache__", "tests"))
        # zizmor's online audits need GitHub's API, which a test should not
        env = {**os.environ, "MISE_TRUSTED_CONFIG_PATHS": str(project), "ZIZMOR_OFFLINE": "true"}
        run = lambda *args: subprocess.run([MISE, *args], cwd=project, env=env, capture_output=True, text=True)
        installed = run("install")
        self.assertEqual(0, installed.returncode, installed.stderr)

        result = run("run", "check")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"fix end of files\.+Passed")
        self.assertRegex(result.stdout, r"Detect hardcoded secrets\.+Passed")

        # Each of these is committed, so nothing is staged and nobody is inside a merge, as in CI.
        secret = "gh" + "p_" + hashlib.sha256(b"no real key").hexdigest()[:36]
        managed = ".claude/skills/vendored/notes.txt"
        for name, text, failing in (("notes.txt", "no final newline", "end-of-file-fixer"),
                                    ("spaces.txt", "trailing \n", "trailing-whitespace"),
                                    ("bad.json", "{,}\n", "check-json"),
                                    ("merge.txt", "<<<<<<< ours\n", "check-merge-conflict"),
                                    ("large.txt", "x\n" * 600_000, "check-added-large-files"),
                                    (managed, f"no newline {secret} ", "gitleaks")):  # vendored: scanned, never rewritten
            with self.subTest(hook=failing):
                (project / name).parent.mkdir(parents=True, exist_ok=True)
                (project / name).write_text(text)
                git("add", "-f", name)
                git("commit", "--no-verify", "-qm", "chore: a file a hook refuses")
                failed = run("run", "check:lint")
                self.assertNotEqual(0, failed.returncode, failed.stdout)
                found = re.findall(r"^- hook id: (\S+)", failed.stdout, re.M)
                self.assertIn(failing, found)
                self.assertLessEqual(set(found), {failing, "detect-secrets"})
                git("reset", "-q", "--hard", "HEAD~1")

        # CI's lint job sets LINT_BASE: a change that removes only a link's target still fails.
        (project / "target.txt").write_text("x\n")
        (project / "link.txt").symlink_to("target.txt")
        git("add", "target.txt", "link.txt")
        git("commit", "--no-verify", "-qm", "chore: a link")
        base = git("rev-parse", "HEAD").strip()
        git("rm", "-q", "target.txt")
        git("commit", "--no-verify", "-qm", "chore: remove the target")
        ranged = subprocess.run([MISE, "run", "check:lint"], cwd=project, env={**env, "LINT_BASE": base}, capture_output=True, text=True)
        self.assertNotEqual(0, ranged.returncode, ranged.stdout)
        self.assertIn("dangling symlink: link.txt", ranged.stdout + ranged.stderr)
        git("reset", "-q", "--hard", "HEAD~2")

        # On a commit the fixer hook fails it and leaves the file fixed.
        run("exec", "--", "pre-commit", "install")
        (project / "notes.txt").write_text("no final newline")
        git("add", "notes.txt")
        hooked = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "docs: notes"],
                                cwd=project, env=env, capture_output=True, text=True)
        self.assertNotEqual(0, hooked.returncode)
        self.assertIn("end-of-file-fixer", hooked.stdout + hooked.stderr)
        self.assertEqual("no final newline\n", (project / "notes.txt").read_text())


class TerraformMiseTasksTest(unittest.TestCase):
    """The Terraform tasks against a fake terraform that logs its data dir and arguments."""

    def setUp(self) -> None:
        self.project = render("infra/terraform", include_mise=True, include_agent_layer=False, include_fnox=False)
        for name in ("stacks/a/main.tf", "stacks/a/tests/a.tftest.hcl", "modules/m/main.tf",
                     "modules/m/m.tftest.hcl"):
            (self.project / name).parent.mkdir(parents=True, exist_ok=True)
            (self.project / name).write_text("")
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.project, check=True)
        self.bin = Path(tempfile.mkdtemp(prefix="terraform-task-bin-"))
        self.log = self.bin / "commands.log"
        (self.bin / "terraform").write_text('#!/bin/sh\necho "${TF_DATA_DIR:-} $*" >> "$COMMAND_LOG"\n')
        (self.bin / "terraform").chmod(0o755)
        # Its own mise dirs, so an installed terraform never shadows the fake one.
        self.env = {**os.environ, "COMMAND_LOG": str(self.log), "MISE_OFFLINE": "true",
                    "MISE_CACHE_DIR": str(self.bin / "mise-cache"), "MISE_DATA_DIR": str(self.bin / "mise-data"),
                    "MISE_STATE_DIR": str(self.bin / "mise-state"),
                    "MISE_TRUSTED_CONFIG_PATHS": str(self.project), "PATH": f"{self.bin}:/usr/bin:/bin"}

    def run_task(self, task: str, *arguments: str) -> list[str]:
        self.log.unlink(missing_ok=True)
        result = subprocess.run([MISE, "run", "--skip-tools", task, *arguments], cwd=self.project,
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_validate_runs_offline_in_every_root_module_outside_modules(self) -> None:
        offline = ".terraform/offline"
        self.assertEqual([f"{offline} -chdir=. init -backend=false -input=false", f"{offline} -chdir=. validate",
                          f"{offline} -chdir=stacks/a init -backend=false -input=false",
                          f"{offline} -chdir=stacks/a validate"],
                         self.run_task("lint:terraform-validate"))

        self.env["TF_ROOT_MODULES"] = "stacks/a"
        self.assertEqual([f"{offline} -chdir=stacks/a init -backend=false -input=false",
                          f"{offline} -chdir=stacks/a validate"],
                         self.run_task("lint:terraform-validate"))

    def test_test_fast_runs_terraform_test_in_each_module_with_tests(self) -> None:
        offline = ".terraform/offline"
        self.assertEqual([f"{offline} -chdir=modules/m init -backend=false -input=false",
                          f"{offline} -chdir=modules/m test",
                          f"{offline} -chdir=stacks/a init -backend=false -input=false",
                          f"{offline} -chdir=stacks/a test"],
                         self.run_task("test:fast"))

    def test_plan_and_apply_take_the_root_module_directory(self) -> None:
        self.assertEqual([" -chdir=. init -input=false", " -chdir=. plan"], self.run_task("plan"))
        self.assertEqual([" -chdir=stacks/a init -input=false", " -chdir=stacks/a apply"],
                         self.run_task("apply", "stacks/a"))


class GitleaksFilesTest(unittest.TestCase):
    """scripts/gitleaks-files, the gitleaks hook's entry, scans the files it is given and only those."""

    def test_it_hands_gitleaks_a_tree_of_the_given_files_and_keeps_its_verdict(self) -> None:
        project = render(include_mise=False)
        for name in ("a b.txt", "sub/c.txt", "ignored.txt"):
            (project / name).parent.mkdir(exist_ok=True)
            (project / name).write_text(name)
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp, "gitleaks")
            fake.write_text('#!/bin/sh\nfind . -type f | sort\necho "$*"\nexit 7\n')
            fake.chmod(0o755)
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
            scan = lambda *files: subprocess.run([str(project / "scripts/gitleaks-files"), *files], cwd=project, env=env,
                                                 capture_output=True, text=True)
            found = scan("a b.txt", "sub/c.txt")
            self.assertEqual(7, found.returncode, found.stderr)
            self.assertEqual(["./a b.txt", "./sub/c.txt",
                              f"dir . --redact --verbose --no-banner --config {project.resolve()}/.gitleaks.toml"], found.stdout.splitlines())
            self.assertEqual((0, ""), (scan().returncode, scan().stdout))


if __name__ == "__main__":
    unittest.main()
