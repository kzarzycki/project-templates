"""The gate rehearsal and canary (#387): .agents/scripts/gate-check.sh and gate-judge.sh in a rendered project, with
git-ignored packs and, in CommittedSkillsTest (#400), committed ones. The install, mise, apm and the gatekeeper are the real ones; only the forge is fake
(tests/fixtures/gate_forge.py). IncidentTest is acceptance/387/rehearsal.sh."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_agent_layer_generation import PACK_REF, ROOT, pin_pack, render

# the last release before agent-skills#4660: it takes a git-ignored install for drift
OLD_PACK_REF = "engineering-v0.37.95-dev"
CHECK = ".agents/scripts/gate-check.sh"
JUDGE = ".agents/scripts/gate-judge.sh"
GATEKEEPER = ".agents/skills/gatekeeper/scripts/gatekeeper.py"
REASON = "::error::the reason: this job's read-only token refused a write"
POLICY = ".gatekeeper.yml"


class Project:
    """A rendered project as its default branch holds it, with one commit on top: the PR's merge result."""

    def __init__(self, test: unittest.TestCase, ref: str | None = None, skills: str = "installed") -> None:
        self.path = render(skills=skills)
        scratch = Path(tempfile.mkdtemp(prefix="gate-rehearsal-"))
        test.addCleanup(shutil.rmtree, scratch, True)
        (scratch / "bin").mkdir()
        shutil.copy(ROOT / "tests/fixtures/gate_forge.py", scratch / "bin/gh")
        self.writes = scratch / "writes"
        self.origin = scratch / "origin.git"
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(
            PATH=f"{scratch / 'bin'}{os.pathsep}{os.environ['PATH']}", GATE_FORGE_WRITES=str(self.writes),
            GITHUB_REPOSITORY="o/r", GATEKEEPER_REST_ONLY="1", MISE_TRUSTED_CONFIG_PATHS=str(self.path),
            GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.invalid")
        self.git("init", "-q", "-b", "main")
        self.git("config", "core.hooksPath", os.devnull)  # a scratch repo: this machine's hooks are not under test
        if ref:
            pin_pack(self.path, ref)
            self.run("mise", "exec", "github:microsoft/apm", "--", "apm", "install", check=True)
        self.commit("base")

    def run(self, *command: str, check: bool = False, **env: str) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(command, cwd=self.path, env={**self.env, **env}, capture_output=True, text=True)
        if check and done.returncode:
            raise AssertionError(f"{command} exited {done.returncode}:\n{done.stdout}{done.stderr}")
        return done

    def git(self, *args: str) -> str:
        return self.run("git", *args, check=True).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def change(self, name: str, text: str = "# changed\n") -> str:
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((path.read_text() if path.exists() else "") + text)
        return self.commit(f"change {name}")

    def edit(self, name: str, pattern: str, replacement: str) -> None:
        path = self.path / name
        text, found = re.subn(pattern, replacement, path.read_text(), flags=re.DOTALL | re.MULTILINE)
        assert found == 1, f"{pattern!r} is not in {name}"
        path.write_text(text)
        self.commit(f"edit {name}")

    def publish(self) -> None:
        """Push the default branch to an origin, as the checkout of a pushed commit has one."""
        if "origin" not in self.git("remote").split():
            self.git("init", "-q", "--bare", "-b", "main", str(self.origin))
            self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "origin", "main")

    def rehearse(self, **env: str) -> subprocess.CompletedProcess[str]:
        # the workflow's own step, through mise
        return self.run("mise", "run", "--quiet", "ci:gate-rehearsal", **{"PR": "5", "MISE_TASK_RUN_AUTO_INSTALL": "false", **env})

    def canary(self, before: str, **env: str) -> subprocess.CompletedProcess[str]:
        self.publish()
        return self.run("mise", "run", "--quiet", "ci:gate-canary", **{"BEFORE": before, "MISE_TASK_RUN_AUTO_INSTALL": "false", **env})


def said(done: subprocess.CompletedProcess[str]) -> str:
    return done.stdout + done.stderr


class IncidentTest(unittest.TestCase):
    """The incident rebuilt: packs git-ignored, and a gatekeeper release from before the fix."""

    def test_the_old_release_fails_with_the_gates_refusal(self) -> None:
        project = Project(self, OLD_PACK_REF)
        project.change(".gitignore")
        done = project.rehearse()
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn("gatekeeper.py, .agents/skills/gatekeeper/scripts/github_adapter.py differ from origin/main", done.stdout)
        self.assertIn("::error::the gate could not judge", done.stdout)

    def test_the_current_release_passes_on_a_missing_proof_and_writes_nothing(self) -> None:
        project = Project(self, PACK_REF)
        project.change(".gitignore")
        done = project.rehearse(MISE_PARANOID="1")  # where mise runs no config it wasn't told to trust, the clone's too
        self.assertEqual(0, done.returncode, said(done))
        self.assertIn("the gate reached a decision on PR #5: refused", done.stdout)
        self.assertFalse(project.writes.exists(), "the rehearsal tried to write")


def rewrites(temp: Path, prefix: str) -> dict[str, dict[str, str]]:
    """A url.*.insteadOf rule that sends every path starting `prefix` elsewhere, in each place git reads one from."""
    (temp / "config").write_text(f'[url "/nowhere/"]\n\tinsteadOf = {prefix}\n')
    return {
        "the global config": {"GIT_CONFIG_GLOBAL": str(temp / "config")},
        "the environment": {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url./nowhere/.insteadOf",
                            "GIT_CONFIG_VALUE_0": prefix},
        "a parent's git -c": {"GIT_CONFIG_PARAMETERS": f"'url./nowhere/.insteadOf'='{prefix}'"},
    }


class RehearsalTest(unittest.TestCase):
    def test_the_gates_own_fetch_reads_the_mirror_whatever_the_git_config_rewrites(self) -> None:
        project = Project(self, PACK_REF)
        project.change(".gitignore")
        temp = Path(tempfile.mkdtemp(prefix="gate-rewrite-"))
        self.addCleanup(shutil.rmtree, temp, True)
        # a work directory named here, so the rule can cover the mirror alone and leave apm's own clones be
        mktemp = shutil.which("mktemp")
        (temp / "mktemp").write_text(f'#!/bin/sh\n[ "$*" = -d ] || exec {mktemp} "$@"\nmkdir {temp}/work && echo {temp}/work\n')
        (temp / "mktemp").chmod(0o755)
        path = f"{temp}{os.pathsep}{project.env['PATH']}"
        for name, rewrite in rewrites(temp, f"{temp}/work/origin").items():
            with self.subTest(rewrite=name):
                done = project.rehearse(PATH=path, **rewrite)
                self.assertEqual(0, done.returncode, said(done))
                self.assertIn("the gate reached a decision on PR #5", done.stdout)
                self.assertFalse((temp / "work").exists())

    def test_a_shallow_checkout_is_refused(self) -> None:
        project = Project(self)
        (project.path / ".git/shallow").write_text(project.git("rev-parse", "HEAD") + "\n")
        done = project.rehearse()
        self.assertEqual(2, done.returncode, said(done))
        self.assertIn("fetch-depth: 0", done.stderr)

    def test_removing_the_install_from_the_approvals_path_fails(self) -> None:
        project = Project(self, PACK_REF)
        project.edit(JUDGE, r"^# apm writes no lock.*?^fi\n", "")
        done = project.rehearse()
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn("the gatekeeper skill is not installed", done.stderr)

    def test_an_unreadable_policy_fails_with_the_refusal(self) -> None:
        project = Project(self, PACK_REF)
        project.change(POLICY, "risk: [unclosed\n")
        done = project.rehearse()
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn(POLICY, done.stdout)
        self.assertIn("::error::the gate could not judge", done.stdout)
        self.assertNotIn(REASON, done.stdout)

    def test_a_refused_approval_record_is_named_with_the_way_out_and_a_refused_read_is_not(self) -> None:
        project = Project(self, PACK_REF)
        project.change(".gitignore")
        labelled = json.dumps({"labels": ["approved:spec"]})
        done = project.rehearse(GATE_FORGE_SPEC=labelled)
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn(REASON, done.stdout)
        self.assertIn("Wait for the Approvals run, then re-run this job.", done.stdout)
        self.assertIn("issues/7/comments", project.writes.read_text())
        done = project.rehearse(GATE_FORGE_SPEC=labelled, GATE_FORGE_REFUSE="pulls/5/files")
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn("Resource not accessible by integration", done.stdout)
        self.assertNotIn(REASON, done.stdout)

    def test_only_a_refused_write_behind_the_gates_error_gets_the_reason(self) -> None:
        project = Project(self)
        base = project.git("rev-parse", "HEAD")
        refused = "gh: Resource not accessible by integration (HTTP 403)"
        route = "repos/{owner}/{repo}/issues/7/comments"
        cases = (  # the judge's gh call, the gate's error, whether the reason is named
            (f"api {route} -F body=x", refused, True), (f"api {route} -f body=x", refused, True),
            (f"api -X DELETE {route}", refused, True), (f"api --method PATCH {route}", refused, True),
            (f"api {route} --field body=x", refused, True), (f"api {route} --raw-field body=x", refused, True),
            (f"api {route} --input x", refused, True), ("api graphql -f query=mutation{x}", refused, True),
            ("api graphql -f query=query{x}", refused, False), ("api repos/{owner}/{repo}/pulls/5/files", refused, False),
            ("api -X GET repos/{owner}/{repo}/pulls/5/files -f per_page=1", refused, False),
            (f"api {route} -F body=x", "the policy is unreadable", False))
        for call, error, named in cases:
            with self.subTest(call=call, error=error):
                project.git("reset", "-q", "--hard", base)
                document = json.dumps({"point": "merge", "pr": 5, "state": "refused", "lines": [error], "errors": [error]})
                (project.path / JUDGE).write_text(f"gh {shlex.join(call.split())}\nprintf '%s\\n' '{document}'\nexit 1\n")
                project.commit("a stub judge that calls gh")
                done = project.rehearse(GATE_FORGE_REFUSE="pulls/5/files")
                self.assertEqual(1, done.returncode, said(done))
                self.assertIn(refused if "api" in call else "", done.stderr)
                self.assertEqual(named, REASON in done.stdout, said(done))

    def test_a_source_only_pr_is_skipped(self) -> None:
        project = Project(self)
        (project.path / JUDGE).write_text('echo "judged" >&2; exit 1\n')
        project.commit("a judge that only says it ran")
        # each commit is a merge result of its own: source, and files that only share a setup path's name
        for name in ("src/agent_layer_test/more.py", "tests/test_more.py", "README.md", "docs/apm.yml",
                     "src/.gitignore", "docs/mise.toml", "src/.agents/scripts/x.sh"):
            with self.subTest(name=name):
                project.change(name)
                done = project.rehearse()
                self.assertEqual(0, done.returncode, said(done))
                self.assertIn("skipped", done.stdout)
                self.assertNotIn("judged", done.stderr)

    def test_each_path_of_the_gates_setup_is_rehearsed(self) -> None:
        project = Project(self)
        (project.path / JUDGE).write_text('echo "judged PR $1" >&2; exit 1\n')
        project.commit("a judge that only says it ran")
        for name in (".github/workflows/approvals.yml", POLICY, ".agents/loop.yml", ".agents/loop.md", ".gitignore",
                     "apm.yml", "apm.lock.yaml", "mise.toml", ".mise/conf.d/loop.toml", ".agents/scripts/other.sh", ".claude/settings.json",
                     ".claude/apm-hooks.json", ".codex/hooks.json", GATEKEEPER, ".agents/skills/github-tracker/scripts/other.py"):
            with self.subTest(name=name):
                (project.path / name).parent.mkdir(parents=True, exist_ok=True)
                with (project.path / name).open("a") as out:
                    out.write("\n")
                project.git("add", "-f", name)
                project.git("commit", "-q", "-m", name)
                done = project.rehearse()
                self.assertNotIn("skipped", done.stdout)
                self.assertIn("judged PR 5", done.stderr)

    def test_a_file_moved_out_of_the_gates_setup_is_rehearsed(self) -> None:
        project = Project(self)
        (project.path / JUDGE).write_text("echo judged >&2; exit 1\n")
        project.commit("a judge that only says it ran")
        project.git("mv", "apm.yml", "apm.yml.old")
        project.git("commit", "-q", "-m", "move the manifest away")
        done = project.rehearse()
        self.assertIn("judged", done.stderr, said(done))

    def test_a_fetch_that_leaves_another_commit_fails_before_judging(self) -> None:
        project = Project(self)
        (project.path / JUDGE).write_text("echo judged >&2; exit 1\n")
        project.commit("a judge that only says it ran")
        fake = Path(tempfile.mkdtemp(prefix="gate-git-"))
        self.addCleanup(shutil.rmtree, fake, True)
        git = shutil.which("git")
        (fake / "git").write_text(  # after the clone's fetch, its default branch is one commit behind
            f'#!/bin/sh\n{git} "$@" || exit\n'
            f'case "$*" in *"/clone fetch"*) {git} -C "$2" update-ref refs/remotes/origin/main HEAD^ ;; esac\n')
        (fake / "git").chmod(0o755)
        done = project.rehearse(PATH=f"{fake}{os.pathsep}{project.env['PATH']}")
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn("not the PR's merge result", done.stdout)
        self.assertNotIn("judged", done.stderr)

    def test_only_a_decision_passes(self) -> None:
        project = Project(self)
        base = project.git("rev-parse", "HEAD")
        cases = (("allowed", 0, [], True), ("refused", 1, [], True), ("waiting", 3, [], True),
                 ("outside", 4, [], True), ("refused", 1, ["policy unreadable"], False), ("refused", 2, [], False),
                 ("refused", 127, [], False), (None, 0, [], False), (None, 1, [], False))
        for state, code, errors, passes in cases:
            with self.subTest(state=state, code=code, errors=errors):
                project.git("reset", "-q", "--hard", base)
                document = json.dumps({"point": "merge", "pr": 5, "state": state, "lines": errors, "errors": errors})
                printed = f"printf '%s\\n' '{document}'\n" if state else "echo a traceback\n"
                (project.path / JUDGE).write_text(f"{printed}exit {code}\n")
                project.commit("a stub judge")
                done = project.rehearse()
                self.assertEqual(0 if passes else 1, done.returncode, said(done))

    def test_the_clone_judges_the_merge_result_whatever_the_git_config_rewrites(self) -> None:
        project = Project(self)
        (project.path / JUDGE).write_text(
            'git rev-parse HEAD "origin/main" >&2\necho "sees $GH_REPO $XDG_CACHE_HOME $APM_CACHE_DIR $PWD" >&2\n'
            'printf \'%s\\n\' \'{"point": "merge", "pr": 5, "state": "allowed", "lines": [], "errors": []}\'\n')
        merge = project.commit("a judge that says what it sees")
        temp = Path(tempfile.mkdtemp(prefix="gate-rewrite-"))
        self.addCleanup(shutil.rmtree, temp, True)
        for name, rewrite in rewrites(temp, f"{temp}/").items():
            with self.subTest(rewrite=name):
                done = project.rehearse(TMPDIR=str(temp), **rewrite)
                self.assertEqual(0, done.returncode, said(done))
                lines = done.stderr.splitlines()
                self.assertEqual(2, lines.count(merge), done.stderr)
                [seen] = [line.split() for line in lines if line.startswith("sees ")]
                repo, cache, apm_cache, clone = seen[1:]
                self.assertEqual("o/r", repo)
                work = Path(clone).parent  # an empty cache of this run's own, gone with it
                self.assertEqual((f"{work}/cache", f"{work}/cache/apm"), (cache, apm_cache))
                self.assertFalse(work.exists())

    def test_a_clone_left_on_another_commit_fails(self) -> None:
        project = Project(self)
        (project.path / JUDGE).write_text(
            'git update-ref refs/remotes/origin/main HEAD^\n'
            'printf \'%s\\n\' \'{"point": "merge", "pr": 5, "state": "allowed", "lines": [], "errors": []}\'\n')
        project.commit("a judge that moves the clone's default branch")
        done = project.rehearse()
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn("not the PR's merge result", done.stdout)


class CanaryTest(unittest.TestCase):
    def test_it_judges_an_open_pr_and_names_the_commit_to_revert(self) -> None:
        project = Project(self, PACK_REF)
        before = project.git("rev-parse", "HEAD")
        project.change(".gitignore")
        done = project.canary(before)
        self.assertEqual(0, done.returncode, said(done))
        self.assertIn("the gate reached a decision on PR #5", done.stdout)
        pushed = project.git("rev-parse", "HEAD")
        broken = project.change(POLICY, "risk: [unclosed\n")
        done = project.canary(pushed)
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn(f"the gate is broken on main: revert {broken}", done.stdout)
        self.assertNotIn("don't revert yet", done.stdout)
        self.assertFalse(project.writes.exists(), "the canary tried to write")

    def test_a_refused_approval_record_asks_for_a_re_run_before_any_revert(self) -> None:
        project = Project(self, PACK_REF)
        before = project.git("rev-parse", "HEAD")
        pushed = project.change(".gitignore")
        done = project.canary(before, GATE_FORGE_SPEC=json.dumps({"labels": ["approved:spec"]}))
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn(REASON, done.stdout)
        self.assertIn("don't revert yet: wait for the Approvals run on PR #5 and re-run this job; only if it stays red, "
                      f"revert {pushed}", done.stdout)
        self.assertNotIn("the gate is broken", done.stdout)

    def stub_canary(self) -> tuple[Project, str]:
        """A project whose judge can't judge, and the commit before the push under test."""
        project = Project(self)
        (project.path / JUDGE).write_text('echo "judged PR $1" >&2; exit 1\n')
        return project, project.commit("a judge that can't judge")

    def test_it_names_the_commits_that_changed_the_setup_not_the_tip(self) -> None:
        project, before = self.stub_canary()
        setup = project.change(".gitignore")
        tip = project.change("src/agent_layer_test/more.py")
        done = project.canary(before)
        self.assertEqual(1, done.returncode, said(done))
        self.assertIn(f"the gate is broken on main: revert {setup}\n", done.stdout)
        self.assertNotIn(tip, done.stdout)
        second = project.change("apm.yml")
        project.change("README.md")
        done = project.canary(before)
        self.assertIn(f"revert the one that broke it, each of which changed the gate's setup in this push: {second} {setup}\n",
                      done.stdout)

    def rewritten(self, project: Project, previous: str, **env: str) -> str:
        """The canary's output for a push that left the default branch at HEAD from `previous`, a red run's."""
        project.publish()
        done = project.run("mise", "run", "--quiet", "ci:gate-canary",
                           **{"BEFORE": previous, "MISE_TASK_RUN_AUTO_INSTALL": "false", **env})
        self.assertEqual(1, done.returncode, said(done))
        self.assertNotIn("skipped", done.stdout)
        self.assertNotIn("revert ", done.stdout)
        tip = project.git("rev-parse", "HEAD")
        self.assertIn(f"main was rewritten, from {previous} to {tip}", done.stdout)
        return done.stdout

    def test_a_rollback_past_a_repair_says_to_restore_it_not_to_revert_the_tip(self) -> None:
        project, _ = self.stub_canary()
        judge = (project.path / JUDGE).read_text()
        (project.path / JUDGE).unlink()
        project.commit("delete the judge")
        source = project.change("src/agent_layer_test/more.py")
        (project.path / JUDGE).write_text(judge)
        repaired = project.commit("restore the judge")
        project.git("reset", "-q", "--hard", source)
        broken = self.rewritten(project, repaired)
        self.assertIn("the gate is broken on main: main was rewritten", broken)
        self.assertIn(": restore what the push dropped\n", broken)

    def test_a_rewrite_whose_previous_tip_is_gone_is_judged_not_skipped(self) -> None:
        project, _ = self.stub_canary()
        (project.path / JUDGE).unlink()
        project.commit("delete the judge")
        project.change("src/agent_layer_test/more.py")  # the tip alone leaves the setup as it was
        broken = self.rewritten(project, "1" * 40)
        self.assertIn("the gate is broken on main: main was rewritten", broken)
        self.assertIn(": restore what the push dropped\n", broken)
        looked = self.rewritten(project, "1" * 40, GATE_FORGE_REFUSE="pulls")
        self.assertIn("the lookup of an open PR failed", looked)
        self.assertNotIn("the gate is broken", looked)
        self.assertNotIn("restore", looked)  # nothing shows a restore would help

    def test_a_rewrite_that_leaves_the_gate_working_passes(self) -> None:
        project = Project(self)
        (project.path / JUDGE).write_text(
            'printf \'%s\\n\' \'{"point": "merge", "pr": 5, "state": "allowed", "lines": [], "errors": []}\'\n')
        project.commit("a judge that allows")
        done = project.canary("1" * 40)
        self.assertEqual(0, done.returncode, said(done))
        self.assertIn("the gate reached a decision", done.stdout)

    def test_a_new_branch_of_one_commit_names_it(self) -> None:
        project = Project(self)
        (project.path / JUDGE).write_text("exit 1\n")
        project.git("add", "-A")
        project.git("commit", "-q", "--amend", "--no-edit")
        only = project.git("rev-parse", "HEAD")
        done = project.canary("0" * 40)
        self.assertIn(f"the gate is broken on main: revert {only}\n", done.stdout, said(done))

    def test_it_names_the_merge_that_brought_the_setup_change(self) -> None:
        project, before = self.stub_canary()
        project.git("checkout", "-q", "-b", "topic")
        side = project.change(".gitignore")
        project.git("checkout", "-q", "main")
        project.git("merge", "-q", "--no-ff", "-m", "merge topic", "topic")
        merge = project.git("rev-parse", "HEAD")
        done = project.canary(before)
        self.assertIn(f"revert {merge}\n", done.stdout, said(done))
        self.assertNotIn(side, done.stdout)

    def test_a_failed_lookup_is_red_and_names_the_commit_without_calling_the_gate_broken(self) -> None:
        project, before = self.stub_canary()
        setup = project.change(".gitignore")
        tip = project.change("src/agent_layer_test/more.py")
        later = [{"number": n, "draft": True, "user": {"login": "someone"}} for n in range(100)]
        for case, env in (("refused", {"GATE_FORGE_REFUSE": "pulls"}), ("garbled", {"GATE_FORGE_OPEN": "not json"}),
                          ("a later page", {"GATE_FORGE_OPEN": json.dumps(later), "GATE_FORGE_REFUSE": "pulls?page=2"})):
            with self.subTest(case=case):
                done = project.canary(before, **env)
                self.assertEqual(1, done.returncode, said(done))
                self.assertIn("the lookup of an open PR failed", done.stdout)
                self.assertIn(f"Changed the gate's setup: {setup}\n", done.stdout)
                self.assertNotIn("the gate is broken", done.stdout)
                self.assertNotIn(tip, done.stdout)
                self.assertNotIn("judged", done.stderr)

    def test_it_reads_on_to_the_first_pr_the_approvals_path_judges(self) -> None:
        project, before = self.stub_canary()
        project.change(".gitignore")
        skipped = [{"number": 1000 + n, "draft": n % 2 == 0, "user": {"login": "dependabot[bot]" if n % 2 else "someone"}}
                   for n in range(200)]
        eligible = [{"number": n, "draft": False, "user": {"login": "someone"}} for n in (7, 8)]
        for ahead in (0, 99, 100, 200):  # first on a page, last on one, first on the next, on the third
            with self.subTest(ahead=ahead):
                done = project.canary(before, GATE_FORGE_OPEN=json.dumps(skipped[:ahead] + eligible))
                self.assertIn("judged PR 7\n", done.stderr, said(done))
        done = project.canary(before, GATE_FORGE_OPEN=json.dumps(eligible[:1] + skipped[:150]))  # none further on
        self.assertIn("judged PR 7\n", done.stderr, said(done))
        for listed in (100, 200):  # full pages and nothing after them
            done = project.canary(before, GATE_FORGE_OPEN=json.dumps(skipped[:listed]))
            self.assertEqual((0, True), (done.returncode, "::warning::" in done.stdout), said(done))

    def test_it_skips_a_source_push_and_warns_with_no_pr_to_judge(self) -> None:
        project = Project(self)
        before = project.git("rev-parse", "HEAD")
        project.change("src/agent_layer_test/more.py", "MORE = 1\n")
        done = project.canary(before)
        self.assertEqual((0, True), (done.returncode, "skipped" in done.stdout), said(done))
        done = project.canary("0" * 40)  # a new branch's push names no commit: the last one is compared
        self.assertEqual((0, True), (done.returncode, "skipped" in done.stdout), said(done))
        project.change(".gitignore")
        skipped = [{"number": 8, "draft": True, "user": {"login": "someone"}},
                   {"number": 9, "draft": False, "user": {"login": "dependabot[bot]"}}]
        done = project.canary(before, GATE_FORGE_OPEN=json.dumps(skipped))
        self.assertEqual((0, True), (done.returncode, "::warning::" in done.stdout), said(done))


class CommittedSkillsTest(unittest.TestCase):
    """The gate runs the committed copy of the gatekeeper, so a change to it is a change to the gate's setup."""

    def committed(self) -> Project:
        project = Project(self, PACK_REF, skills="committed")
        self.assertEqual(GATEKEEPER, project.git("ls-files", GATEKEEPER))
        return project

    def test_a_deleted_gatekeeper_script_fails_the_rehearsal_and_the_canary(self) -> None:
        project = self.committed()
        before = project.git("rev-parse", "HEAD")
        project.git("rm", "-q", GATEKEEPER)
        project.commit("delete only the gatekeeper script")
        for name, done in (("rehearsal", project.rehearse()), ("canary", project.canary(before))):
            with self.subTest(name=name):
                self.assertEqual(1, done.returncode, said(done))
                self.assertNotIn("skipped", done.stdout)
                self.assertIn("the gatekeeper skill is not installed", done.stderr)
                self.assertIn("::error::the gate could not judge", done.stdout)

    def test_a_change_to_the_gatekeepers_scripts_alone_is_judged_and_a_source_change_is_skipped(self) -> None:
        project = self.committed()
        for changed, expected in (("src/agent_layer_test/more.py", "skipped"),
                                  (GATEKEEPER, "the gate reached a decision on PR #5")):
            before = project.git("rev-parse", "HEAD")
            project.change(changed)
            for name, done in (("rehearsal", project.rehearse()), ("canary", project.canary(before))):
                with self.subTest(changed=changed, name=name):
                    self.assertEqual(0, done.returncode, said(done))
                    self.assertIn(expected, done.stdout)


class InstallTest(unittest.TestCase):
    """gate-judge.sh's install against a fake mise: which apm command it runs, and that a failed one exits 2."""

    def test_a_failed_or_unpinned_install_is_no_decision(self) -> None:
        project = Project(self)
        fake = Path(tempfile.mkdtemp(prefix="gate-mise-"))
        self.addCleanup(shutil.rmtree, fake, True)
        (fake / "mise").write_text(
            '#!/bin/sh\n[ "$1" = exec ] || { echo judged "$@"; exit 0; }\n'
            'shift 3; echo "$*" >> calls; echo apm-noise\n[ -z "$PACK" ] || echo pinned > apm.lock.yaml\nexit "${APM_EXIT:-0}"\n')
        (fake / "mise").chmod(0o755)
        path = f"{fake}{os.pathsep}{project.env['PATH']}"
        cases = (  # lock, what the plain install writes, apm's exit, the script's exit, the apm call
            (True, "", "0", 0, "apm install --frozen"), (True, "", "3", 2, "apm install --frozen"),
            (False, "", "0", 0, "apm install"), (False, "", "4", 2, "apm install"), (False, "1", "0", 2, "apm install"))
        for lock, pack, apm_exit, code, call in cases:
            with self.subTest(lock=lock, pack=pack, apm_exit=apm_exit):
                (project.path / "calls").unlink(missing_ok=True)
                (project.path / "apm.lock.yaml").unlink(missing_ok=True)
                if lock:
                    (project.path / "apm.lock.yaml").write_text("x\n")
                done = project.run("sh", JUDGE, "5", PATH=path, PACK=pack, APM_EXIT=apm_exit)
                self.assertEqual(code, done.returncode, said(done))
                self.assertEqual([call], (project.path / "calls").read_text().splitlines())
                self.assertNotIn("apm-noise", done.stdout, "ci:approvals reads the first line of stdout")
                self.assertEqual(code == 0, "judged run --quiet --skip-tools loop:approvals merge 5" in done.stdout)


class WorkflowTest(unittest.TestCase):
    def test_the_install_comments_render_only_where_the_install_does(self) -> None:
        for skills, installs in (("installed", True), ("committed", False)):
            with self.subTest(skills=skills):
                project = render(skills=skills)
                judge = (project / JUDGE).read_text()
                head = judge[: judge.index("set -eu")]
                [step] = [line for line in (project / ".github/workflows/approvals.yml").read_text().splitlines()
                          if "run: mise run ci:approvals" in line]
                self.assertEqual(installs, "apm install" in judge)
                self.assertEqual(installs, "install the packs, then judge" in head)
                self.assertEqual(installs, "a failed install exits 2" in head)
                self.assertEqual(installs, "# installs the packs and judges:" in step)
                self.assertEqual(not installs, "judge the PR with the committed skills" in head)
                self.assertEqual(not installs, "# judges with the committed skills:" in step)

    def test_the_pack_install_has_one_body(self) -> None:
        for name in ("templates/_base/_ci_install_packs.part", "templates/_loop/scripts/gate_judge.sh.jinja"):
            text = (ROOT / name).read_text()
            self.assertIn("pack_install(", text, name)
            self.assertNotIn("apm install", text, name)
        project = render(skills="installed")
        workflow = (project / ".github/workflows/loop-ci.yml").read_text()
        step = re.search(r"- name: Install the packs\n +run: \|\n((?: {10}.*\n)+)", workflow)[1]
        judge = (project / JUDGE).read_text()
        body = judge[judge.index("# apm writes no lock"):judge.index('pr="$1"')]
        self.assertEqual("".join(line[10:] + "\n" for line in step.splitlines()),
                         body.replace(" >&2 || exit 2\n", "\n").replace("exit 2; fi", "exit 1; fi"))

    def test_one_script_installs_and_judges_and_the_required_check_needs_the_rehearsal(self) -> None:
        import yaml

        from tests.test_agent_layer_generation import evaluate, mise_config

        project = render(skills="installed")
        self.assertNotIn("apm install", (project / ".github/workflows/approvals.yml").read_text())
        self.assertIn(f"sh {JUDGE} ", mise_config(project)["tasks"]["ci:approvals"]["run"])
        self.assertIn(f"sh {JUDGE} ", (project / CHECK).read_text())
        jobs = yaml.safe_load((project / ".github/workflows/loop-ci.yml").read_text())["jobs"]
        self.assertIn("rehearsal", jobs["loop-check"]["needs"])
        [required] = jobs["loop-check"]["steps"]
        self.assertEqual("${{ needs.rehearsal.result }}", required["env"]["REHEARSAL"])
        passing = {name: "success" for name in required["env"]}
        for result, code in (("success", 0), ("skipped", 0), ("failure", 1), ("cancelled", 1)):
            done = subprocess.run(["bash", "-e", "-c", required["run"]], capture_output=True, text=True,
                                  env={**os.environ, **passing, "REHEARSAL": result})
            self.assertEqual(code, done.returncode, f"REHEARSAL={result}")
        for name, event in (("rehearsal", "pull_request"), ("canary", "push")):
            self.assertIn(f"github.event_name == '{event}'", jobs[name]["if"])
        self.assertIn("!github.event.pull_request.draft", jobs["rehearsal"]["if"])
        for name, mode in (("rehearsal", "rehearse"), ("canary", "canary")):
            self.assertEqual({"read"}, set(jobs[name]["permissions"].values()), name)
            task = f"ci:gate-{name}"
            self.assertEqual(f"mise run {task}", jobs[name]["steps"][-1]["run"])
            self.assertIn(f"sh {CHECK} {mode} ", mise_config(project)["tasks"][task]["run"])
        # each job's step, its bindings resolved as Actions resolves them, then run as the job runs it
        github = {"token": "a-read-token", "event": {"pull_request": {"number": 5}, "before": ""}, "sha": "f" * 40}
        pushed = Project(self)
        (pushed.path / JUDGE).write_text('echo "judged PR $1" >&2; exit 1\n')
        before = pushed.commit("a judge that only says it ran")
        pushed.change(".gitignore")
        github["event"]["before"] = before
        for name, expected in (("rehearsal", {"PR": "${{ github.event.pull_request.number }}"}),
                               ("canary", {"BEFORE": "${{ github.event.before }}"})):
            step = jobs[name]["steps"][-1]
            self.assertEqual({"GH_TOKEN": "${{ github.token }}", "MISE_TASK_RUN_AUTO_INSTALL": "false", **expected}, step["env"])
            checkout = jobs[name]["steps"][0]["with"]
            self.assertEqual({"fetch-depth": 0, "persist-credentials": False}, checkout, name)
            env = {key: str(evaluate(value, github)) if value.startswith("${{") else value for key, value in step["env"].items()}
            pushed.publish()
            done = pushed.run(*shlex.split(step["run"]), **env)
            self.assertIn("judged PR 5", done.stderr, f"{name}: {said(done)}")
        committed = render()
        self.assertNotIn("apm install", (committed / JUDGE).read_text())


if __name__ == "__main__":
    unittest.main()
