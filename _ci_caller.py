#!/usr/bin/env python3
"""Moves a project's ci.yml onto loop-checks.yml (#184). Run by _post_gen.sh from the project root.

ci.yml is a seed, so copy and update never write over one that exists. The template's merge checks now
live in .github/workflows/loop-checks.yml, which ci.yml's job `loop` calls, so GitHub names their checks
`loop / check` and `loop / lint`; setup:github requires them as ci.yml posts them (#209). A ci.yml the template wrote before that still
runs the jobs plan, part, lint and check itself, so their checks are the bare `check` and `lint`.

ci.yml's jobs become the job `loop` (templates/_base/_ci_loop_job.yml), and its other lines stay, only when
nothing of the repo's would be lost or broken:
- the block from the jobs' opening comment to `run: mise run ci:check` is what the template writes, the
  same lines as the jobs of the freshly rendered loop-checks.yml, with comments, blank lines, action
  versions (which Renovate moves) and a grant of only `contents: read` (#276) left out; and
- no other job's `needs:` may name one of those jobs, since it would need a job that no longer exists.
Otherwise ci.yml stays as it is, and the note says what to change by hand. The note fits the ci.yml it reads (#265):
- a ci.yml with none of the jobs plan, part, lint and check (a release before v0.15.0 wrote one job, `build`, or the
  repo wrote its own) is told to add the job `loop` beside its own jobs; and
- a job with a step that runs pre-commit outside mise (a `run:` calling `pre-commit run` with no `mise exec` in front,
  or the pre-commit/action action) and no jdx/mise-action step is named, whatever else the note says: the hooks are
  mise tasks now, so it fails with "Executable `mise` not found".
A ci.yml that calls loop-checks.yml also gets `edited` added to its `pull_request` types (#420), only when that line is
still the one the template wrote: lint:commit-msg reads the PR title, so fixing a title must re-run CI.
ci.yml is read as text, since this runs on the system's python3, which may lack PyYAML.

ponytail: runs on every copy and update, since a migration's version cannot reach a project pinned to a
-dev tag; delete it once no project predates loop-checks.yml. A block from before v0.15.0 differs from the
template's current jobs, so such a project gets the note.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

CI = Path(".github/workflows/ci.yml")
CALLED = Path(".github/workflows/loop-checks.yml")
START = "  # The merge checks are the mise task group check:*"
END = "        run: mise run ci:check\n"
JOBS = ("plan", "part", "lint", "check")
NOTE = ("ci.yml does not call loop-checks.yml and was left as it is{why}: replace its jobs plan, part, lint and check "
        "with the job `loop` from the template's templates/_base/_ci_loop_job.yml, move any edit of yours in them to "
        "loop-checks.yml, and change a `needs:` on them to `loop`, then rerun mise run setup:github, which requires the "
        "checks as ci.yml posts them: the bare `check` and `lint` until then, `loop / check` and `loop / lint` after")
ADD = ("ci.yml does not call loop-checks.yml and has none of the template's old jobs plan, part, lint and check, so it "
       "was left as it is: add the job `loop` from the template's templates/_base/_ci_loop_job.yml beside its own jobs, "
       "then rerun mise run setup:github, which requires the checks it posts, `loop / check` and `loop / lint`")
PRE_COMMIT = ("ci.yml's {jobs} pre-commit outside mise: the hooks now run mise tasks, so {fails} with \"Executable `mise` "
              "not found\" until {each} installs mise (jdx/mise-action) or the job `loop`, whose lint job runs the same "
              "hooks, replaces {them}")
# Text the template's jobs once wrote, and the text that replaced it: code() reads the old one as the new one, since
# the change was the template's, not the repo's (#299: grep -q read from a pipe fails under pipefail, SC2337); a replacement
# of "" drops the line.
REWRITTEN = {
    "if mise tasks ls --no-header | grep -q '^ci:narrowed '; then":
        "if grep -q '^ci:narrowed ' < <(mise tasks ls --no-header); then",
    # #343: the parts step always runs and reads the mode from NARROWED; both lines read as absent
    "if: ${{ steps.mode.outputs.narrowed != 'true' }}": "",
    "NARROWED: ${{ steps.mode.outputs.narrowed }}": "",
    # #343: the part job of a python project gained test:affected's grant and token
    # (keyed with their comments, which code() reads before it drops comments: the plan job's own lines stay compared)
    "actions: read # a narrowed PR's test part, test:affected, downloads the default branch's testmon data": "",
    "GH_TOKEN: ${{ github.token }} # gh lists the testmon data for test:affected": "",
    # the part and lint jobs gained a cache of the pre-commit hooks' tools
    "- uses: actions/cache": "",
    """with: { path: ~/.cache/pre-commit, key: "pre-commit-${{ runner.os }}-${{ hashFiles('.pre-commit-config.yaml') }}" }""": "",
}
# #420: loop-checks.yml passes the PR title to lint:commit-msg, a line the old jobs never had
PR_TITLE = re.compile(r"\s*PR_TITLE: \$\{\{ .*github\.event\.pull_request\.title.*\}\}")
OLD_TYPES = "    types: [opened, synchronize, reopened, ready_for_review]\n"
NEW_TYPES = "    types: [opened, synchronize, reopened, ready_for_review, edited]\n"
# `pre-commit run` in a step, and the same run through mise (mise exec / mise x), which installs its tools
PRE_COMMIT_RUN = re.compile(r"(?<![\w-])pre-commit\s+run(?![\w-])")
THROUGH_MISE = re.compile(r"(?<![\w-])mise\s+(?:exec|x)(?![\w-]).*?(?<![\w-])pre-commit\s+run(?![\w-])")


def code(lines: list[str]) -> list[str]:
    """The lines without comments, blank lines, the version of each action (`uses: a/b@<sha>` is `uses: a/b`) and a
    `permissions:` block that grants only `contents: read` (#276): the template's jobs gained that grant (#272), and a
    job that has it would get it from the template anyway. A block with any other grant still counts line by line.
    mise-action's `cache: false` beside `install: false` reads as absent too (#422): the template's jobs gained it.
    Text the template once wrote reads as the text that replaced it (REWRITTEN)."""
    found = []
    for line in lines:
        line = re.sub(r"(uses: [^@\s]+)@\S+", r"\1", line.rstrip("\n"))
        for old, new in REWRITTEN.items():
            line = line.replace(old, new)
        line = re.sub(r"(^|\s+)#( .*)?$", "", line)
        if line.strip() and not PR_TITLE.fullmatch(line):
            found.append(line)
    for i in range(len(found) - 1, 0, -1):  # a step whose `env:` held only PR_TITLE is the `- run:` it was
        if found[i - 1].strip() == "- env:" and found[i].strip() == "run: mise run check:lint":
            found[i - 1 : i + 1] = [found[i - 1].replace("env:", "run: mise run check:lint")]
    found = [line for i, line in enumerate(found)
             if not (line.strip() == "cache: false"
                     and "install: false" in (near.strip() for near in found[max(i - 1, 0) : i + 2]))]
    indent = lambda line: len(line) - len(line.lstrip())
    kept, i = [], 0
    while i < len(found):
        line, grant, after = (found[i : i + 3] + ["", ""])[:3]
        if (line.strip() == "permissions:" and grant.strip() == "contents: read" and indent(grant) > indent(line)
                and indent(after) <= indent(line)):
            i += 2
            continue
        kept.append(line)
        i += 1
    return kept


def needs(lines: list[str]) -> set[str]:
    """The old jobs' names that a `needs:` among these lines may name, erring toward a name: a false one costs the repo
    one manual step, a missed one a ci.yml GitHub refuses. A value runs from the `needs:` key to the next key at the
    same or lower indent, comments left out, so every YAML form (quoted, flow over many lines, block list) counts; an
    alias in it (`*name`) counts as a name, since the anchor's list is out of sight."""
    text = [re.sub(r"(^|\s)#.*$", "", line.rstrip("\n")) for line in lines]
    key = re.compile(r"""\s*["']?[\w-]+["']?\s*:(\s|$)""")
    found = set()
    for i, line in enumerate(text):
        for match in re.finditer(r"""(?<![\w-])["']?needs["']?\s*:""", line):
            indent, value = len(line) - len(line.lstrip()), [line[match.end() :]]
            for after in text[i + 1 :]:
                if key.match(after) and len(after) - len(after.lstrip()) <= indent:
                    break
                value.append(after)
            found |= set(re.findall(rf"(?<![\w-])({'|'.join(JOBS)})(?![\w-])", "\n".join(value)))
            found |= set(re.findall(r"\*[\w-]+", "\n".join(value)))
    return found


def jobs(lines: list[str]) -> dict[str, list[str]]:
    """Each job of the top-level `jobs:` block, by name, with its lines, comments left out."""
    text = [re.sub(r"(^|\s)#.*$", "", line.rstrip("\n")) for line in lines]
    start = next((i for i, line in enumerate(text) if re.fullmatch(r"jobs:\s*", line)), None)
    found: dict[str, list[str]] = {}
    if start is None:
        return found
    indent, name = None, None
    for line in text[start + 1 :]:
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip())
        if depth == 0:
            break  # the next top-level key (env:, permissions:, ...): no job's
        indent = depth if indent is None else indent
        key = re.fullmatch(r"""\s*["']?([\w.-]+)["']?\s*:.*""", line)
        if depth == indent and key:
            name = key.group(1)
            found[name] = []
        elif name is not None:
            found[name].append(line)
    return found


def outside_mise(lines: list[str]) -> list[str]:
    """The jobs with a step running pre-commit outside mise, and none installing mise."""
    named = []
    for name, body in jobs(lines).items():
        uses = {re.sub(r"@\S*", "", line.split("uses:", 1)[1]).strip().strip("'\"") for line in body if "uses:" in line}
        if "jdx/mise-action" in uses:
            continue
        if "pre-commit/action" in uses or any(PRE_COMMIT_RUN.search(line) and not THROUGH_MISE.search(line) for line in body):
            named.append(name)
    return named


def pre_commit_note(lines: list[str]) -> str | None:
    if not (named := outside_mise(lines)):
        return None
    one = len(named) == 1
    return PRE_COMMIT.format(jobs=f"job {named[0]} runs" if one else f"jobs {', '.join(named)} run",
                             fails="it fails" if one else "each fails", each="it" if one else "each",
                             them="it" if one else "them")


def move(job: str) -> str | None:
    """What it did to ci.yml and what to change by hand, one line each, or None when there was nothing to do."""
    if not (CI.is_file() and CALLED.is_file()):
        return None
    done = moved(job, CI.read_text().splitlines(keepends=True))
    edited = retitled(CI.read_text().splitlines(keepends=True))
    notes = [note for note in (done, edited, pre_commit_note(CI.read_text().splitlines(keepends=True))) if note]
    return "\n  → ".join(notes) or None


def retitled(lines: list[str]) -> str | None:
    if not any(line.strip() == "uses: ./.github/workflows/loop-checks.yml" for line in lines) or lines.count(OLD_TYPES) != 1:
        return None
    lines[lines.index(OLD_TYPES)] = NEW_TYPES
    CI.write_text("".join(lines))
    return "ci.yml: pull_request gained the type `edited`, so fixing a PR title re-runs CI"


def moved(job: str, lines: list[str]) -> str | None:
    """What it did to ci.yml's old jobs, or the note on them; None when there was nothing to do."""
    if any(line.strip() == "uses: ./.github/workflows/loop-checks.yml" for line in lines):
        return None
    starts = [i for i, line in enumerate(lines) if line.startswith(START)]
    ends = [i for i, line in enumerate(lines) if line == END]
    if not (len(starts) == 1 and len(ends) == 1 and starts[0] < ends[0]):
        return NOTE.format(why="") if set(JOBS) & set(jobs(lines)) else ADD
    block, rest = lines[starts[0] : ends[0] + 1], lines[: starts[0]] + lines[ends[0] + 1 :]
    called = CALLED.read_text().splitlines(keepends=True)
    if code(block) != code(called[called.index("jobs:\n") + 1 :]):
        return NOTE.format(why=" (its jobs plan, part, lint and check are not the template's: the repo changed them, "
                               "or they come from a release before v0.15.0)")
    if named := sorted(needs(rest)):
        return NOTE.format(why=f" (another job needs {', '.join(named)})")
    lines[starts[0] : ends[0] + 1] = [job]
    CI.write_text("".join(lines))
    return "ci.yml: the template's jobs plan, part, lint and check became the job `loop`, which calls loop-checks.yml"


if __name__ == "__main__":
    if done := move(Path(sys.argv[1]).read_text()):
        print(f"  → {done}")
