"""copier's `skills: installed` (#336): the repo commits apm.yml and apm.lock.yaml, and the packs are installed at session
start and in CI. `committed` renders as before (the rest of tests.test_agent_layer_generation covers that render)."""

from __future__ import annotations

import fcntl
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

from tests.test_agent_layer_generation import MISE, commit_project, isolated_agent_env, render, run_agent_sync
from tests.test_loop_switch import IGNORE, ROOT, commit, copier, publish, scratch

INSTALL = "apm install --frozen"
HOOK = ".agents/scripts/install-packs.sh"
TREES = (".agents/skills", ".claude/skills", ".claude/hooks", ".codex")
WITHOUT_SKILLS = "v0.29.0-dev.2"  # a release from before copier asked `skills`


# what fake_apm deploys, as a lock lists it: a folder and the files in it
DEPLOYED = (".agents/skills/demo", ".agents/skills/demo/SKILL.md", ".claude/skills/demo", ".claude/skills/demo/SKILL.md",
            ".claude/hooks/demo", ".claude/hooks/demo/guard.sh")


def lock(version: str, *extra: str) -> str:
    """apm.lock.yaml listing DEPLOYED and `extra`, each `extra` written as YAML text after `- `."""
    listed = "".join(f"  - {path}\n" for path in (*DEPLOYED, *extra))
    return (f"lockfile_version: '{version}'\ndependencies:\n- repo_url: o/r\n  deployed_files:\n{listed}"
            "  deployed_file_hashes:\n    .agents/skills/demo/SKILL.md: sha256:0\n")


def fake_apm(directory: Path, exit_code: int) -> Path:
    """An apm that counts its calls in `calls`, deploys DEPLOYED when it succeeds, and exits with exit_code."""
    script = directory / "apm"
    files = " ".join(path for path in DEPLOYED if "." in Path(path).name)
    deploy = f'for f in {files}; do mkdir -p "$(dirname $f)" && touch $f; done' if exit_code == 0 else "true"
    script.write_text(f'#!/bin/sh\necho "$@" >> "{directory}/calls"\n{deploy}\necho apm said no >&2\nexit {exit_code}\n')
    script.chmod(0o755)
    return script


def run_hook(project: Path, apm: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project), "APM": str(apm)}
    return subprocess.run(["sh", str(project / HOOK)], env=env, capture_output=True, text=True)


class SkillsInstalledTest(unittest.TestCase):
    def test_installed_ignores_the_deployed_trees_and_commits_no_skill_files(self) -> None:
        fixture = Path(tempfile.mkdtemp(prefix="skills-installed-fixture-"))
        self.addCleanup(shutil.rmtree, fixture, True)
        shutil.copytree(Path(__file__).parent / "fixtures/engineering", fixture, dirs_exist_ok=True)
        for command in (["init", "-q"], ["add", "."], ["-c", "user.name=T", "-c", "user.email=t@e.x", "commit", "--no-verify", "-qm", "e"], ["tag", "engineering-v0.2.0"]):
            subprocess.run(["git", *command], cwd=fixture, check=True)
        project = render(
            skills="installed",
            include_fnox=False,
            engineering_capability_source="https://fixture.invalid/test/engineering.git",
            engineering_capability_ref="^0.2.0",
        )
        env = isolated_agent_env(project)
        config = Path(env["HOME"]) / "gitconfig"
        config.write_text(f'[url "file://{fixture}"]\n  insteadOf = https://fixture.invalid/test/engineering.git\n')
        env["GIT_CONFIG_GLOBAL"] = str(config)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "render")

        sync = subprocess.run([MISE, "run", "--skip-tools", "agent:sync"], cwd=project, env=env, capture_output=True, text=True)
        self.assertEqual(0, sync.returncode, sync.stdout + sync.stderr)
        self.assertTrue((project / ".claude/skills/wayfinder/SKILL.md").is_file())
        commit_project(project, "converge")
        tracked = subprocess.run(["git", "ls-files"], cwd=project, capture_output=True, text=True).stdout.splitlines()
        self.assertIn("apm.lock.yaml", tracked)
        self.assertEqual([], [name for name in tracked if name.startswith(TREES)], "a deployed tree is committed")

        # a fresh clone's first session: the hook installs from the lock, and nothing it writes is a change
        clone = Path(tempfile.mkdtemp(prefix="skills-installed-clone-"))
        self.addCleanup(shutil.rmtree, clone, True)
        subprocess.run(["git", "clone", "-q", str(project), str(clone / "p")], check=True)
        fresh = clone / "p"
        fresh_env = {
            **env,
            "CLAUDE_PROJECT_DIR": str(fresh),
            "MISE_TRUSTED_CONFIG_PATHS": f"{project}:{fresh}",
            "MISE_AUTO_INSTALL": "false",
        }
        hook = subprocess.run(["sh", HOOK], cwd=fresh, env=fresh_env, capture_output=True, text=True)
        self.assertEqual(0, hook.returncode, hook.stdout + hook.stderr)
        self.assertTrue((fresh / ".claude/skills/wayfinder/SKILL.md").is_file(), hook.stdout + hook.stderr)
        self.assertEqual("", subprocess.run(["git", "status", "--porcelain"], cwd=fresh, capture_output=True, text=True).stdout)

        # against the lock apm really wrote: a whole checkout installs nothing, a deleted skill folder comes back
        def session(**extra: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(["sh", HOOK], cwd=fresh, env={**fresh_env, **extra},
                                  capture_output=True, text=True)

        idle = session(APM="false")  # any install would fail
        self.assertEqual((0, ""), (idle.returncode, idle.stdout + idle.stderr))
        shutil.rmtree(fresh / ".claude/skills/wayfinder")
        again = session()
        self.assertEqual(0, again.returncode, again.stdout + again.stderr)
        self.assertTrue((fresh / ".claude/skills/wayfinder/SKILL.md").is_file())

    def test_the_hook_installs_once_per_lock_and_fails_loudly(self) -> None:
        project = Path(tempfile.mkdtemp(prefix="skills-installed-hook-"))
        self.addCleanup(shutil.rmtree, project, True)
        rendered = render(skills="installed")
        (project / ".agents/scripts").mkdir(parents=True)
        shutil.copy(rendered / HOOK, project / HOOK)
        self.assertEqual(0, run_hook(project, fake_apm(project, 0)).returncode, "no lock: nothing to install")
        self.assertFalse((project / "calls").exists())

        (project / "apm.lock.yaml").write_text(lock("1"))
        ok = fake_apm(project, 0)
        self.assertEqual(0, run_hook(project, ok).returncode)
        self.assertEqual(0, run_hook(project, ok).returncode)
        self.assertEqual(["install --frozen"], (project / "calls").read_text().splitlines(), "the second run saw the same lock")
        (project / "apm.lock.yaml").write_text(lock("2"))
        self.assertEqual(0, run_hook(project, ok).returncode)
        self.assertEqual(2, len((project / "calls").read_text().splitlines()), "a changed lock installs again")

        (project / "apm.lock.yaml").write_text(lock("3"))
        failed = run_hook(project, fake_apm(project, 1))
        self.assertEqual(0, failed.returncode, "Claude Code passes the output to the session only on exit 0")
        self.assertIn("install --frozen' failed", failed.stdout)
        self.assertIn("apm said no", failed.stdout, "the session reads the hook's stdout")
        self.assertIn("apm said no", failed.stderr)
        self.assertFalse((project / "apm_modules/.installed-lock").exists())
        calls = len((project / "calls").read_text().splitlines())
        run_hook(project, fake_apm(project, 1))
        self.assertEqual(calls + 1, len((project / "calls").read_text().splitlines()), "the next session installs again")

    def test_the_hook_prefers_apm_override_then_mise_then_path_apm(self) -> None:
        project = Path(tempfile.mkdtemp(prefix="skills-installed-apm-order-"))
        self.addCleanup(shutil.rmtree, project, True)
        (project / ".agents/scripts").mkdir(parents=True)
        shutil.copy(render(skills="installed") / HOOK, project / HOOK)
        files = " ".join(path for path in DEPLOYED if "." in Path(path).name)
        deploy = f'for f in {files}; do mkdir -p "$(dirname "$f")" && touch "$f"; done'

        def make_stub(path: Path, label: str) -> Path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'#!/bin/sh\necho "{label} $*" >> "{project}/calls"\n{deploy}\n')
            path.chmod(0o755)
            return path

        with_mise = project / "bin-with-mise"
        make_stub(with_mise / "apm", "path-apm")
        make_stub(with_mise / "mise", "mise")
        override = make_stub(project / "override-apm", "override-apm")

        without_mise = project / "bin-without-mise"
        make_stub(without_mise / "apm", "path-apm")
        for tool in ("awk", "cat", "cksum", "dirname", "mkdir", "mktemp", "python3", "rm", "sh", "tail", "tee", "touch"):
            resolved = shutil.which(tool)
            self.assertIsNotNone(resolved, f"{tool} missing from PATH")
            (without_mise / tool).symlink_to(resolved)

        base_env = {k: v for k, v in os.environ.items() if k != "APM"}

        def invoke(path_env: str, **extra: str) -> list[str]:
            done = subprocess.run(
                ["sh", str(project / HOOK)],
                env={**base_env, "CLAUDE_PROJECT_DIR": str(project), "PATH": path_env, **extra},
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, done.returncode, done.stdout + done.stderr)
            return (project / "calls").read_text().splitlines()

        (project / "apm.lock.yaml").write_text(lock("1"))
        self.assertEqual(
            ["mise exec -- apm install --frozen"],
            invoke(f"{with_mise}:{os.environ['PATH']}"),
            "mise-pinned apm must win over an unpinned apm on PATH",
        )

        (project / "apm.lock.yaml").write_text(lock("2"))
        self.assertEqual(
            "override-apm install --frozen",
            invoke(f"{with_mise}:{os.environ['PATH']}", APM=str(override))[-1],
            "explicit APM override must win over mise",
        )

        (project / "apm.lock.yaml").write_text(lock("3"))
        self.assertEqual(
            "path-apm install --frozen",
            invoke(str(without_mise))[-1],
            "PATH apm is the fallback when mise is absent",
        )

    def test_a_skill_folder_holding_only_pycache_is_not_an_install(self) -> None:
        project = Path(tempfile.mkdtemp(prefix="skills-installed-stale-"))
        self.addCleanup(shutil.rmtree, project, True)
        (project / ".agents/scripts").mkdir(parents=True)
        shutil.copy(render(skills="installed") / HOOK, project / HOOK)
        (project / "apm.lock.yaml").write_text(lock("1"))
        ok = fake_apm(project, 0)
        self.assertEqual(0, run_hook(project, ok).returncode)
        run_hook(project, ok)
        self.assertEqual(1, len((project / "calls").read_text().splitlines()), "a whole install is left alone")
        # a branch switch leaves the folder with bytecode only, while the stamp (in the ignored apm_modules) still matches
        skill = project / ".agents/skills/demo"
        (skill / "SKILL.md").unlink()
        (skill / "__pycache__").mkdir()
        (project / "apm_modules/old-pack").mkdir()  # --frozen reads a stale cache instead of the lock's commit
        self.assertEqual(0, run_hook(project, ok).returncode)
        self.assertEqual(2, len((project / "calls").read_text().splitlines()), "the install ran again")
        self.assertTrue((skill / "SKILL.md").is_file())
        self.assertFalse((project / "apm_modules/old-pack").exists(), "the install starts from an empty cache")
        shutil.rmtree(project / ".agents/skills")
        run_hook(project, ok)
        self.assertEqual(3, len((project / "calls").read_text().splitlines()), "no skills folder installs too")

    def test_a_partial_claude_skill_is_not_an_install(self) -> None:
        project = Path(tempfile.mkdtemp(prefix="skills-installed-claude-"))
        self.addCleanup(shutil.rmtree, project, True)
        (project / ".agents/scripts").mkdir(parents=True)
        shutil.copy(render(skills="installed") / HOOK, project / HOOK)
        (project / "apm.lock.yaml").write_text(lock("1"))
        ok = fake_apm(project, 0)
        self.assertEqual(0, run_hook(project, ok).returncode)
        skill = project / ".claude/skills/demo"
        (skill / "SKILL.md").unlink()
        (skill / "__pycache__").mkdir()
        self.assertEqual(0, run_hook(project, ok).returncode)
        self.assertEqual(2, len((project / "calls").read_text().splitlines()), "the Claude tree alone was incomplete")
        self.assertTrue((skill / "SKILL.md").is_file())

    def test_a_deleted_skill_or_hooks_folder_installs_again(self) -> None:
        project = Path(tempfile.mkdtemp(prefix="skills-installed-deleted-"))
        self.addCleanup(shutil.rmtree, project, True)
        (project / ".agents/scripts").mkdir(parents=True)
        shutil.copy(render(skills="installed") / HOOK, project / HOOK)
        # paths YAML quotes or folds over two lines are read back whole
        quoted = project / "notes/a: b.md"
        folded = project / "notes/a long name that yaml folds over two lines.md"
        quoted.parent.mkdir()
        quoted.touch()
        folded.touch()
        (project / "apm.lock.yaml").write_text(
            lock("1", "'notes/a: b.md'", "notes/a long name that yaml folds\n    over two lines.md"))
        ok = fake_apm(project, 0)

        def installs() -> int:
            self.assertEqual(0, run_hook(project, ok).returncode)
            return len((project / "calls").read_text().splitlines())

        self.assertEqual(1, installs())
        self.assertEqual(1, installs(), "a complete checkout installs nothing")
        for number, folder in enumerate((".agents/skills/demo", ".claude/skills/demo", ".claude/hooks/demo"), 2):
            with self.subTest(folder=folder):
                shutil.rmtree(project / folder)
                self.assertEqual(number, installs())
                self.assertTrue((project / folder).is_dir())
        for path in (quoted, folded):
            with self.subTest(path=path.name):
                before = installs()
                path.unlink()
                self.assertEqual(before + 1, installs())
                path.touch()

    def test_a_complete_checkout_installs_nothing_whatever_the_lock_looks_like(self) -> None:
        project = Path(tempfile.mkdtemp(prefix="skills-installed-lock-forms-"))
        self.addCleanup(shutil.rmtree, project, True)
        (project / ".agents/scripts").mkdir(parents=True)
        shutil.copy(render(skills="installed") / HOOK, project / HOOK)
        (project / "notes").mkdir()
        (project / "notes/it's: here.md").touch()
        # a CRLF lock (core.autocrlf), a quote doubled inside a quoted path, and a double-quoted path, which is not checked
        (project / "apm.lock.yaml").write_text(
            lock("1", "'notes/it''s: here.md'", '"notes/caf\\xE9.md"'), newline="\r\n")
        ok = fake_apm(project, 0)
        for _ in range(2):
            self.assertEqual(0, run_hook(project, ok).returncode)
        self.assertEqual(1, len((project / "calls").read_text().splitlines()))
        (project / "notes/it's: here.md").unlink()
        self.assertEqual(0, run_hook(project, ok).returncode)
        self.assertEqual(2, len((project / "calls").read_text().splitlines()), "the CRLF lock is still read")

    def test_claude_settings_run_the_hook_at_session_start(self) -> None:
        settings = yaml.safe_load((render(skills="installed") / ".claude/settings.json").read_text())
        (entry,) = settings["hooks"]["SessionStart"]
        self.assertIn(HOOK, entry["hooks"][0]["command"])

    def test_every_job_that_runs_a_pack_script_installs_the_packs_first(self) -> None:
        workflows = render(skills="installed") / ".github/workflows"
        # approvals.yml installs through gate-judge.sh (tests/test_gate_rehearsal.py)
        pack_jobs = {"issue-lint.yml": {"issue-lint"}, "loop-ci.yml": {"narrowed", "affected", "nightly", "nightly-red"},
                     "loop-checks.yml": {"plan", "part", "lint"}}
        for name, jobs in pack_jobs.items():
            text = (workflows / name).read_text()
            self.assertLess(text.index(INSTALL), text.index(".agents/skills") if ".agents/skills" in text else len(text), name)
            parsed = yaml.safe_load(text)["jobs"]
            for job in jobs:
                steps = [step.get("run", step.get("uses", "")) for step in parsed[job]["steps"]]
                self.assertTrue(any(INSTALL in step for step in steps), f"{name}:{job} never installs the packs")
                first_use = min(i for i, step in enumerate(steps) if INSTALL not in step and (".agents/skills" in step or "mise run" in step or "mise tasks" in step))
                self.assertLess(next(i for i, step in enumerate(steps) if INSTALL in step), first_use, f"{name}:{job} installs after its first pack call")

    def test_ci_installs_nothing_when_the_manifest_has_no_pack(self) -> None:
        project = Path(tempfile.mkdtemp(prefix="skills-installed-ci-"))
        self.addCleanup(shutil.rmtree, project, True)
        rendered = render(skills="installed", include_engineering_workflow=False)
        jobs = yaml.safe_load((rendered / ".github/workflows/loop-checks.yml").read_text())["jobs"]
        commands = {name: next(s["run"] for s in job["steps"] if INSTALL in s.get("run", "")) for name, job in jobs.items() if any(INSTALL in s.get("run", "") for s in job["steps"])}
        self.assertEqual({"plan", "part", "lint"}, set(commands) & {"plan", "part", "lint"})
        bin = project / "bin"
        bin.mkdir()
        (bin / "mise").write_text('#!/bin/sh\nshift 3\nexec "$@"\n')  # `mise exec <tool> -- <command>`
        (bin / "apm").write_text(f'#!/bin/sh\necho "$@" >> "{project}/calls"\n'
                                 f'if [ "$1 $2" = "install --frozen" ] && [ ! -f apm.lock.yaml ]; then exit 1; fi\n'
                                 f'if [ -n "$PACK" ] && [ "$1" = install ]; then echo pinned > apm.lock.yaml; fi\n')
        for name in ("mise", "apm"):
            (bin / name).chmod(0o755)
        env = {**os.environ, "PATH": f"{bin}:{os.environ['PATH']}"}

        def run(cwd: str, **extra: str) -> subprocess.CompletedProcess[str]:
            work = project / cwd
            work.mkdir(exist_ok=True)
            return subprocess.run(["bash", "-e", "-c", commands["plan"]], cwd=work, env={**env, **extra}, capture_output=True, text=True)

        self.assertEqual(0, run("empty").returncode, "no pack, no lock: nothing to install")
        refused = run("unpinned", PACK="1")
        self.assertEqual(1, refused.returncode, "a pack with no lock is an error")
        self.assertIn("apm.lock.yaml is missing", refused.stderr)
        (project / "locked").mkdir()
        (project / "locked/apm.lock.yaml").write_text("x\n")
        self.assertEqual(0, run("locked").returncode)
        self.assertIn("install --frozen", (project / "calls").read_text().splitlines())

    def test_installed_keeps_both_pins_out_of_both_risk_lists_and_committed_is_unchanged(self) -> None:
        policy = yaml.safe_load((render(skills="installed") / ".gatekeeper.yml").read_text())
        pins = {"apm.yml", "apm.lock.yaml"}
        for row in policy["risk"]["levels"]:
            self.assertFalse(pins & set(row.get("when", {}).get("paths", [])), f"risk.levels {row['name']}: a pin change waits for the owner")
        default = render(skills="committed")
        for lane_name in ("pack-bump", "renovate-pack-bump"):
            self.assertEqual(pins, pins & set(policy["bot_lanes"][lane_name]["paths"]), f"the {lane_name} lane owns the pins")
            lane = policy["bot_lanes"][lane_name]["paths"]
            self.assertEqual(["apm.yml", "apm.lock.yaml", ".claude/settings.json", ".claude/apm-hooks.json"], lane)
            self.assertIn(".claude/**", yaml.safe_load((default / ".gatekeeper.yml").read_text())["bot_lanes"][lane_name]["paths"])

    @mock.patch.dict(os.environ)  # without the suite's committed default: what a new project gets
    def test_skills_default_installed_for_a_new_project(self) -> None:
        del os.environ["COPIER_SETTINGS_PATH"]
        project = render()
        self.assertEqual("installed", yaml.safe_load((project / ".copier-answers.yml").read_text())["skills"])
        self.assertIn(".claude/skills/", (project / ".gitignore").read_text())

    @mock.patch.dict(os.environ)
    def test_skills_default_stays_committed_for_a_project_without_the_answer(self) -> None:
        del os.environ["COPIER_SETTINGS_PATH"]
        directory = scratch()
        old = directory / "old"
        old.mkdir()
        archive = subprocess.run(["git", "archive", WITHOUT_SKILLS], cwd=ROOT, check=True, capture_output=True).stdout
        subprocess.run(["tar", "x", "-C", str(old)], input=archive, check=True)
        template = publish(old, directory / "template", WITHOUT_SKILLS)
        project = directory / "project"
        copier("copy", "--trust", "--defaults", "--skip-tasks", "-d", "project_name=skills", "-d", "project_type=software/python", str(template), str(project))
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit(project, "from the release without the question")
        shutil.rmtree(template / "templates")
        shutil.copytree(ROOT, template, ignore=IGNORE, dirs_exist_ok=True)
        commit(template, "this tree")
        subprocess.run(["git", "tag", "v0.99.0"], cwd=template, check=True)

        for _ in range(2):  # the second update finds the recorded answer
            copier("update", "--trust", "--defaults", "--skip-tasks", cwd=project)
            self.assertEqual("committed", yaml.safe_load((project / ".copier-answers.yml").read_text())["skills"])
            self.assertNotIn(".claude/skills/", (project / ".gitignore").read_text())
            commit(project, "updated")

        # a project that answered `installed` keeps it on a later update
        for flags in (("-d", "skills=installed"), ()):
            copier("update", "--trust", "--defaults", "--skip-tasks", *flags, cwd=project)
            self.assertEqual("installed", yaml.safe_load((project / ".copier-answers.yml").read_text())["skills"])
            self.assertIn(".claude/skills/", (project / ".gitignore").read_text())
            commit(project, "switched")

    @mock.patch.dict(os.environ)
    def test_skills_default_ignores_nothing_in_a_project_without_mise(self) -> None:
        del os.environ["COPIER_SETTINGS_PATH"]
        self.assertNotIn(".claude/skills", (render(include_mise=False) / ".gitignore").read_text())

    def test_installed_lets_git_add_the_projects_own_skill_symlink_and_ignores_vendor_skills(self) -> None:
        project = render(skills="installed", own_skills=["review"])
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        skills = project / ".claude/skills"
        skills.mkdir(parents=True, exist_ok=True)
        (skills / "review").symlink_to("../../skills/review")
        (skills / "vendor").mkdir()
        (skills / "vendor/SKILL.md").write_text("x\n")
        add = lambda path: subprocess.run(["git", "add", "--dry-run", path], cwd=project, capture_output=True, text=True).returncode
        self.assertEqual(0, add(".claude/skills/review"), "the own skill's symlink is addable")
        self.assertNotEqual(0, add(".claude/skills/vendor/SKILL.md"), "a vendor skill stays ignored")

    def test_installed_sync_refuses_while_an_intake_edit_is_pending(self) -> None:
        project = render(skills="installed", include_engineering_workflow=False, include_fnox=False)
        env = isolated_agent_env(project)
        for name in ("saved.json", "demo.patch"):
            pending = project / ".agent-intake" / name
            pending.parent.mkdir(exist_ok=True)
            pending.write_text("my only copy\n")
            sync = run_agent_sync(project, env)
            self.assertEqual(1, sync.returncode, sync.stdout + sync.stderr)
            self.assertIn("agent:intake", sync.stderr)
            self.assertEqual("my only copy\n", pending.read_text(), f"{name} survived the sync")
            pending.unlink()

    def test_committed_renders_none_of_it(self) -> None:
        project = render()
        self.assertFalse((project / HOOK).exists())
        self.assertFalse((project / ".claude/settings.json").exists())
        self.assertFalse(any(tree in (project / ".gitignore").read_text() for tree in TREES))
        for workflow in (project / ".github/workflows").glob("*.yml"):
            self.assertNotIn(INSTALL, workflow.read_text(), workflow.name)

    def test_installed_sync_leaves_the_edit_check_to_apm(self) -> None:
        installed = (render(skills="installed") / "scripts/agent-sync").read_text()
        committed = (render() / "scripts/agent-sync").read_text()
        self.assertNotIn("agent:intake -- --check", installed)
        self.assertIn("agent:intake -- --check", committed)

    def _make_restricted_path(
        self, directory: Path, name: str, *, include_python3: bool, include_flock: bool
    ) -> str:
        bin_dir = directory / name
        bin_dir.mkdir(exist_ok=True)
        tools = ["awk", "cat", "cksum", "dirname", "git", "mkdir", "mktemp", "rm", "sh", "sleep", "tail", "tee", "touch"]
        if include_python3:
            tools.append("python3")
        if include_flock:
            tools.append("flock")
        for tool in tools:
            resolved = shutil.which(tool)
            self.assertIsNotNone(resolved, f"{tool} missing from PATH")
            target = bin_dir / tool
            if not target.exists():
                target.symlink_to(resolved)
        if not include_python3:
            self.assertIsNone(shutil.which("python3", path=str(bin_dir)), "python3 must not be on PATH")
        if not include_flock:
            self.assertIsNone(shutil.which("flock", path=str(bin_dir)), "flock must not be on PATH")
        return str(bin_dir)

    def _terminate_group(self, proc: subprocess.Popen[str]) -> None:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for stream in (proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                stream.close()

    def _wait_for_file(self, path: Path, proc: subprocess.Popen[str], timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while not path.exists():
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                self.fail(f"hook exited early ({proc.returncode}) before creating {path.name}:\n{out}{err}")
            if time.monotonic() >= deadline:
                self._terminate_group(proc)
                out, err = proc.communicate(timeout=5)
                self.fail(f"timed out after {timeout}s waiting for {path.name}:\n{out}{err}")
            time.sleep(0.02)

    def _setup_blocking_project(self, prefix: str) -> tuple[Path, Path, Path, Path]:
        project = Path(tempfile.mkdtemp(prefix=prefix))
        self.addCleanup(shutil.rmtree, project, True)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        (project / ".agents/scripts").mkdir(parents=True)
        shutil.copy(render(skills="installed") / HOOK, project / HOOK)
        (project / "apm.yml").write_text("name: demo\n")
        (project / "apm.lock.yaml").write_text(lock("1"))

        entered = project / "entered"
        release = project / "release"
        files = " ".join(path for path in DEPLOYED if "." in Path(path).name)
        blocking_apm = project / "blocking-apm"
        blocking_apm.write_text(
            f'#!/bin/sh\n'
            f'echo "start" >> "{project}/events"\n'
            f'mkdir -p apm_modules && echo "busy" > apm_modules/in-flight\n'
            f'if [ -n "${{BLOCK_ONCE:-}}" ]; then\n'
            f'  printf "%s\\n" "$PPID" > "{entered}"\n'
            f'  i=0\n'
            f'  while [ ! -f "{release}" ] && [ "$i" -lt 300 ]; do\n'
            f'    sleep 0.05\n'
            f'    i=$((i + 1))\n'
            f'  done\n'
            f'fi\n'
            f'test -f apm_modules/in-flight || {{ echo "clobbered" >> "{project}/events"; exit 1; }}\n'
            f'for f in {files}; do mkdir -p "$(dirname "$f")" && touch "$f"; done\n'
            f'echo "end" >> "{project}/events"\n'
        )
        blocking_apm.chmod(0o755)
        self.addCleanup(lambda: release.write_text("cleanup\n") if project.exists() else None)
        return project, blocking_apm, entered, release

    def test_concurrent_hooks_serialize_without_flock_and_second_sees_completed_install(self) -> None:
        project, blocking_apm, entered, release = self._setup_blocking_project("skills-installed-lock-")
        no_flock_path = self._make_restricted_path(project, "bin-no-flock", include_python3=True, include_flock=False)
        base_env = {**os.environ, "PATH": no_flock_path, "CLAUDE_PROJECT_DIR": str(project), "APM": str(blocking_apm)}

        proc_a = subprocess.Popen(
            ["sh", str(project / HOOK)],
            env={**base_env, "BLOCK_ONCE": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._terminate_group, proc_a)

        self._wait_for_file(entered, proc_a)
        # os.execv keeps the shell as the direct lock holder (no separate wrapper parent process)
        self.assertEqual(proc_a.pid, int(entered.read_text().strip()), "shell must hold lock directly via execv")

        # Verify an exclusive lock (LOCK_EX) is held: even a shared nonblocking lock must fail
        lock_file = project / ".git/install-packs.lock"
        self.assertTrue(lock_file.is_file(), "lock file must live under git-dir")
        with lock_file.open("a+") as lf:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lf, fcntl.LOCK_SH | fcntl.LOCK_NB)

        # Launch second concurrent hook while proc_a holds the lock; verify it genuinely waits
        proc_b = subprocess.Popen(
            ["sh", str(project / HOOK)],
            env=base_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._terminate_group, proc_b)
        with self.assertRaises(subprocess.TimeoutExpired):
            proc_b.wait(timeout=0.3)
        self.assertIsNone(proc_b.poll(), "second hook must wait for lock instead of racing")
        self.assertEqual(["start"], (project / "events").read_text().splitlines())

        # Release proc_a; both must finish cleanly, with only one apm invocation
        release.write_text("go\n")

        out_a, err_a = proc_a.communicate(timeout=15)
        out_b, err_b = proc_b.communicate(timeout=15)
        self.assertEqual(0, proc_a.returncode, out_a + err_a)
        self.assertEqual(0, proc_b.returncode, out_b + err_b)
        self.assertEqual(
            ["start", "end"],
            (project / "events").read_text().splitlines(),
            "second hook must see completed stamp/files and skip reinstalling",
        )
        self.assertTrue((project / "apm_modules/.installed-lock").is_file())
        for path in DEPLOYED:
            self.assertTrue((project / path).exists(), path)

    def test_killed_lock_holder_releases_lock_immediately(self) -> None:
        project, blocking_apm, entered, _release = self._setup_blocking_project("skills-installed-kill-")
        no_flock_path = self._make_restricted_path(project, "bin-no-flock", include_python3=True, include_flock=False)
        env_a = {
            **os.environ,
            "PATH": no_flock_path,
            "CLAUDE_PROJECT_DIR": str(project),
            "APM": str(blocking_apm),
            "BLOCK_ONCE": "1",
        }
        proc_a = subprocess.Popen(
            ["sh", str(project / HOOK)],
            env=env_a,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._terminate_group, proc_a)

        self._wait_for_file(entered, proc_a)
        self.assertEqual(proc_a.pid, int(entered.read_text().strip()), "shell must hold lock directly via execv")

        lock_file = project / ".git/install-packs.lock"
        with lock_file.open("a+") as lf:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lf, fcntl.LOCK_SH | fcntl.LOCK_NB)

        # SIGKILL the lock holder process group (simulating a crashed install)
        os.killpg(proc_a.pid, signal.SIGKILL)
        proc_a.communicate(timeout=10)

        # A subsequent hook invocation must acquire the lock immediately and succeed
        ok = fake_apm(project, 0)
        env_b = {**os.environ, "PATH": no_flock_path, "CLAUDE_PROJECT_DIR": str(project), "APM": str(ok)}
        done = subprocess.run(["sh", str(project / HOOK)], env=env_b, capture_output=True, text=True, timeout=15)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertEqual(["install --frozen"], (project / "calls").read_text().splitlines())
        self.assertTrue((project / "apm_modules/.installed-lock").is_file())
        for path in DEPLOYED:
            self.assertTrue((project / path).exists(), path)

    def test_sigterm_to_hook_terminates_child_and_releases_lock(self) -> None:
        project, blocking_apm, entered, _release = self._setup_blocking_project("skills-installed-term-")
        no_flock_path = self._make_restricted_path(project, "bin-no-flock", include_python3=True, include_flock=False)
        env_a = {
            **os.environ,
            "PATH": no_flock_path,
            "CLAUDE_PROJECT_DIR": str(project),
            "APM": str(blocking_apm),
            "BLOCK_ONCE": "1",
        }
        proc_a = subprocess.Popen(
            ["sh", str(project / HOOK)],
            env=env_a,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._terminate_group, proc_a)

        self._wait_for_file(entered, proc_a)

        # Send SIGTERM to the hook shell alone (not the process group); its trap must terminate the child apm
        proc_a.terminate()
        proc_a.communicate(timeout=10)
        self.assertEqual(143, proc_a.returncode)

        # Lock must be released promptly (well under blocking_apm's 15s loop; allow brief time for its sleep(1) child)
        lock_file = project / ".git/install-packs.lock"
        deadline = time.monotonic() + 1.0
        with lock_file.open("a+") as lf:
            while True:
                try:
                    fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(lf, fcntl.LOCK_UN)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        self.fail("lock still held 1s after SIGTERM to hook")
                    time.sleep(0.02)

    def test_install_packs_uses_flock_when_python_missing(self) -> None:
        if shutil.which("flock") is None:
            self.skipTest("flock(1) not installed")
        project, blocking_apm, entered, release = self._setup_blocking_project("skills-installed-no-py-")
        flock_only_path = self._make_restricted_path(project, "bin-flock-only", include_python3=False, include_flock=True)
        base_env = {**os.environ, "PATH": flock_only_path, "CLAUDE_PROJECT_DIR": str(project), "APM": str(blocking_apm)}

        proc_a = subprocess.Popen(
            ["sh", str(project / HOOK)],
            env={**base_env, "BLOCK_ONCE": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._terminate_group, proc_a)
        self._wait_for_file(entered, proc_a)

        lock_file = project / ".git/install-packs.lock"
        with lock_file.open("a+") as lf:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lf, fcntl.LOCK_SH | fcntl.LOCK_NB)

        proc_b = subprocess.Popen(
            ["sh", str(project / HOOK)],
            env=base_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._terminate_group, proc_b)
        with self.assertRaises(subprocess.TimeoutExpired):
            proc_b.wait(timeout=0.3)
        self.assertEqual(["start"], (project / "events").read_text().splitlines())

        release.write_text("go\n")
        out_a, err_a = proc_a.communicate(timeout=15)
        out_b, err_b = proc_b.communicate(timeout=15)
        self.assertEqual(0, proc_a.returncode, out_a + err_a)
        self.assertEqual(0, proc_b.returncode, out_b + err_b)
        self.assertEqual(["start", "end"], (project / "events").read_text().splitlines())

    def test_install_packs_fails_closed_without_python_or_flock(self) -> None:
        project = Path(tempfile.mkdtemp(prefix="skills-installed-no-lock-"))
        self.addCleanup(shutil.rmtree, project, True)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        (project / ".agents/scripts").mkdir(parents=True)
        shutil.copy(render(skills="installed") / HOOK, project / HOOK)
        (project / "apm.yml").write_text("name: demo\n")
        (project / "apm.lock.yaml").write_text(lock("1"))
        (project / "apm_modules").mkdir()
        (project / "apm_modules/existing").write_text("keep\n")
        no_lock_path = self._make_restricted_path(project, "bin-no-lock", include_python3=False, include_flock=False)
        ok = fake_apm(project, 0)
        done = subprocess.run(
            ["sh", str(project / HOOK)],
            env={**os.environ, "PATH": no_lock_path, "CLAUDE_PROJECT_DIR": str(project), "APM": str(ok)},
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertNotEqual(0, done.returncode, "must fail rather than run unlocked")
        self.assertIn("python3", done.stderr)
        self.assertIn("flock", done.stderr)
        self.assertEqual("keep\n", (project / "apm_modules/existing").read_text(), "must not rm -rf apm_modules unlocked")
        self.assertFalse((project / "calls").exists(), "apm must not run unlocked")

    def test_inherited_lock_env_from_other_pid_does_not_bypass_locking(self) -> None:
        project, blocking_apm, entered, release = self._setup_blocking_project("skills-installed-env-")
        no_flock_path = self._make_restricted_path(project, "bin-no-flock", include_python3=True, include_flock=False)
        base_env = {**os.environ, "PATH": no_flock_path, "CLAUDE_PROJECT_DIR": str(project), "APM": str(blocking_apm)}

        proc_a = subprocess.Popen(
            ["sh", str(project / HOOK)],
            env={**base_env, "BLOCK_ONCE": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._terminate_group, proc_a)
        self._wait_for_file(entered, proc_a)

        # Inherit both legacy _INSTALL_PACKS_LOCKED=1 and another PID's _INSTALL_PACKS_LOCK_PID
        poisoned_env = {
            **base_env,
            "_INSTALL_PACKS_LOCKED": "1",
            "_INSTALL_PACKS_LOCK_PID": str(os.getpid()),
        }
        proc_b = subprocess.Popen(
            ["sh", str(project / HOOK)],
            env=poisoned_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._terminate_group, proc_b)
        with self.assertRaises(subprocess.TimeoutExpired):
            proc_b.wait(timeout=0.3)
        self.assertEqual(["start"], (project / "events").read_text().splitlines(), "inherited lock env must not bypass lock")

        release.write_text("go\n")
        out_a, err_a = proc_a.communicate(timeout=15)
        out_b, err_b = proc_b.communicate(timeout=15)
        self.assertEqual(0, proc_a.returncode, out_a + err_a)
        self.assertEqual(0, proc_b.returncode, out_b + err_b)
        self.assertEqual(["start", "end"], (project / "events").read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
