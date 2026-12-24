#!/usr/bin/env python3
"""Run the generated workflows on GitHub: render this checkout into a public test repository and wait for its CI.

Usage: ci_check.py [--broken] [--repo OWNER/NAME] [--timeout MINUTES]

Renders the checkout's HEAD (plus uncommitted changes, as copier does) with CI, mise and the loop on, replaces the test
repository's main with that render, opens a PR there and waits for the workflow runs on both commits. The PR is closed
when the run ends. The test repository is public, so it gets rendered files and a generic commit author, nothing else.

  --broken  add a job that always fails to the render, to prove the command reports a failure

Exit status: 0 every workflow passed, 1 a workflow failed, 2 nothing was judged (a PR from another run is open, the
render or a `gh` call failed, or the runs did not finish in time).

It uses the caller's own `gh` login, which needs push access to the test repository and the `workflow` scope. Needs git,
gh, copier, mise, uv and the standard library.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "kzarzycki/project-templates-ci-check"
BRANCH = "ci-check"
BASE = "main"
SOURCE = "gh:kzarzycki/project-templates"  # what the render records, never a local path
# The configuration with the most workflows (CI, loop and mise on).
ANSWERS = {
    "project_name": "ci-check",
    "project_type": "software/python",
    "include_mise": "true",
    "include_agent_layer": "true",
    "include_engineering_workflow": "true",
    "loop": "true",
    "include_ci": "true",
}
AUTHOR = {
    "GIT_AUTHOR_NAME": "ci-check",
    "GIT_AUTHOR_EMAIL": "ci-check@example.invalid",
    "GIT_COMMITTER_NAME": "ci-check",
    "GIT_COMMITTER_EMAIL": "ci-check@example.invalid",
}
PASSED = ("success", "neutral", "skipped")
BROKEN_JOB = """
  broken-on-purpose:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    permissions: {}
    steps:
      - run: exit 1
"""
POLL = 20  # seconds between two looks at the runs
QUIET = 90  # seconds every run must stay finished, so a run that another one starts (workflow_run) is seen
MISSING = 600  # seconds an expected workflow has to start


class Stop(Exception):
    """Nothing was judged: exit 2."""


def run(*cmd: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(cmd, cwd=cwd, env={**os.environ, **(env or {})}, text=True, capture_output=True, check=False,
                          stdin=subprocess.DEVNULL)  # never a prompt: the post-generation task asks one on a terminal
    if done.returncode:
        raise Stop(f"{' '.join(cmd[:3])} failed ({done.returncode}):\n{(done.stdout + done.stderr)[-3000:]}")
    return done.stdout


def api(path: str, *args: str) -> object:
    return json.loads(run("gh", "api", path, *args))


def open_prs(repo: str) -> list[dict]:
    """The open PRs a run of this command left: another author's PR in the test repository does not block it."""
    return api(f"repos/{repo}/pulls?state=open&head={repo.split('/')[0]}:{BRANCH}")


def refuse_while_open(repo: str) -> None:
    if prs := open_prs(repo):
        url = prs[0]["html_url"]
        raise Stop(f"another run's PR is open: {url}\nWait for it, or close it if that run is gone: gh pr close {url}")


def git(project: Path, *args: str) -> str:
    return run("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args, cwd=project, env=AUTHOR)


def opt_out(policy: Path) -> None:
    """Let the check's PR, with no issue or review, pass Approvals: with `require_trail: false` the gate still runs, and
    posts success for a PR outside the loop instead of refusing it and failing the run."""
    text, found = re.subn(r"(?m)^land:\n", "land:\n  require_trail: false\n", policy.read_text())
    if found != 1:
        raise Stop(f"the render's {policy.name} has no `land:` block to opt the check's PR out in")
    policy.write_text(text)


def render(project: Path, repo: str, broken: bool) -> None:
    """Render ROOT into project as one commit on `main`."""
    data = [arg for key, value in {**ANSWERS, "github_repository": repo}.items() for arg in ("--data", f"{key}={value}")]
    run("copier", "copy", "--trust", "--defaults", "--vcs-ref=HEAD", *data, str(ROOT), str(project), env=AUTHOR)
    # Post-generation is best-effort, so check what CI cannot run without.
    for name in (".git", "uv.lock", "apm.lock.yaml", ".github/workflows/ci.yml", ".github/workflows/loop-ci.yml"):
        if not (project / name).exists():
            raise Stop(f"the render is incomplete: {name} is missing (a post-generation step failed)")
    opt_out(project / ".gatekeeper.yml")
    answers = project / ".copier-answers.yml"
    answers.write_text(re.sub(r"(?m)^_src_path:.*$", f"_src_path: {SOURCE}", answers.read_text()))
    if broken:
        ci = project / ".github/workflows/ci.yml"
        ci.write_text(ci.read_text().rstrip("\n") + "\n" + BROKEN_JOB)
    git(project, "checkout", "-q", "--orphan", "fresh")  # one commit, so no history of an earlier render or task
    git(project, "add", "-A")
    git(project, "commit", "-qm", "chore: render the current template")
    git(project, "branch", "-M", BASE)


def change(project: Path) -> None:
    """A commit on BRANCH for the PR: a test file, so the test and lint parts both run."""
    git(project, "checkout", "-qB", BRANCH)
    (project / "tests/test_ci_check.py").write_text(
        'def test_ci_check() -> None:\n    """The change the check\'s PR makes."""\n    assert True\n')
    git(project, "add", "-A")
    git(project, "commit", "-qm", "test: a change for the PR")


def push(project: Path, repo: str, branch: str) -> None:
    git(project, "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
        "push", "-q", "--force", f"https://github.com/{repo}.git", f"{branch}:{branch}")


def expected(project: Path) -> set[tuple[str, str]]:
    """The runs that must appear, as (workflow name, trigger): a push of main and a PR, whatever else starts later."""
    want = set()
    for path in sorted((project / ".github/workflows").glob("*.yml")):
        text = path.read_text()
        if name := re.search(r"(?m)^name:\s*(.+?)\s*$", text):
            want |= {(name[1], trigger) for trigger in ("push", "pull_request", "pull_request_target")
                     if re.search(rf"(?m)^  {trigger}:", text)}
    return want


def latest(runs: list[dict]) -> list[dict]:
    """The runs that count: a cancelled run that a later one of the same workflow and event replaced does not."""
    return [r for r in runs
            if r["conclusion"] != "cancelled"
            or not any(o["name"] == r["name"] and o["event"] == r["event"] and o["id"] > r["id"] for o in runs)]


def failed(runs: list[dict]) -> list[dict]:
    return [r for r in latest(runs) if r["status"] == "completed" and r["conclusion"] not in PASSED]


def missing(runs: list[dict], want: set[tuple[str, str]]) -> set[str]:
    return {f"{name} ({event})" for name, event in want - {(r["name"], r["event"]) for r in runs}}


def wait(repo: str, want: set[tuple[str, str]], shas: list[str], timeout: float,
         clock=time.monotonic, sleep=time.sleep) -> list[dict]:
    """The runs on both commits, once all are finished and none has started for QUIET seconds."""
    start = clock()
    quiet_since = seen = None
    while True:
        runs = [r for sha in shas
                for r in api(f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100")["workflow_runs"]]
        absent = missing(runs, want)
        now = clock()
        if absent and now - start > MISSING:
            raise Stop(f"never started: {', '.join(sorted(absent))} (https://github.com/{repo}/actions)")
        ids = {r["id"] for r in runs}
        if not absent and all(r["status"] == "completed" for r in runs) and ids == seen:
            if now - quiet_since >= QUIET:
                return runs
        else:
            quiet_since, seen = now, ids
        if now - start > timeout:
            raise Stop(f"the runs did not finish in {timeout / 60:.0f} minutes (https://github.com/{repo}/actions)")
        sleep(POLL)


def check(repo: str, broken: bool, timeout: float) -> int:
    refuse_while_open(repo)
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "project"
        print("rendering the template", flush=True)
        render(project, repo, broken)
        want = expected(project)
        base = git(project, "rev-parse", "HEAD").strip()
        change(project)
        shas = [base, git(project, "rev-parse", "HEAD").strip()]
        refuse_while_open(repo)  # the render takes minutes: another run may have opened its PR meanwhile
        push(project, repo, BASE)
        push(project, repo, BRANCH)
    pr = api(f"repos/{repo}/pulls", "-f", f"head={BRANCH}", "-f", f"base={BASE}",
             "-f", "title=test: check the generated workflows", "-f", "body=Opened by scripts/ci_check.py.")
    try:
        print(f"waiting for the workflows: {pr['html_url']}", flush=True)
        runs = wait(repo, want, shas, timeout)
    finally:
        api(f"repos/{repo}/pulls/{pr['number']}", "-X", "PATCH", "-f", "state=closed")
    for r in sorted(latest(runs), key=lambda r: r["id"]):
        print(f"{r['conclusion']:9} {r['name']} ({r['event']}) {r['html_url']}")
    bad = failed(runs)
    print(f"FAILED: {', '.join(sorted({r['name'] for r in bad}))}" if bad else "every workflow passed", flush=True)
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--broken", action="store_true", help="add a job that always fails")
    parser.add_argument("--repo", default=REPO, help=f"the test repository (default {REPO})")
    parser.add_argument("--timeout", type=float, default=45, help="minutes to wait for the runs (default 45)")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(2))  # so the PR is still closed
    try:
        return check(args.repo, args.broken, args.timeout * 60)
    except Stop as stop:
        print(f"ci_check: {stop}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
