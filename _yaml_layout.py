#!/usr/bin/env python3
"""Copier migration, around every update (copier.yml): a project's docs/agents/ files become the YAML layout (#252).

ponytail: temporary and deterministic. Once every project generated from this template has updated past it, remove
this script and its two copier.yml entries: https://github.com/kzarzycki/project-templates/issues/253.

The engineering pack reads its policy from .gatekeeper.yml and its operational config from .agents/loop.yml from
engineering-v0.37.45-dev on, and copier update deletes every file the new template no longer renders, a filled-in
seed included. So `before` runs ahead of the update's merge and writes what the project's old files hold into the files
the pack reads:

- docs/agents/gatekeeper.md's `## Policy` block (or, from before that file, loop.md's `## Settings` block), the
  setting lines and `## Loop settings` block of docs/agents/loop.md and issue-tracker.md's `## Settings` block go to
  .gatekeeper.yml and .agents/loop.yml, each value at the key the pack reads (CONVERSIONS). A key the pack removed is
  dropped and named in one line; `merge: owner` and `spec: owner` become `approval`; a glob naming a moved file
  names its new path too, unless another glob of its list already covers it. A heading with prose and no yaml block
  holds no settings, and says so. Each comment of the old policy block stays beside its key.
- The prose of loop.md, issue-tracker.md and gatekeeper.md goes to .agents/loop.md, less the template's lines,
  docs/agents/coding-standards.md to docs/coding-standards.md, and the project's edits to .claude/claude-cloud-setup.sh
  (or its whole .claude/cloud-setup.sh, the older name) are merged into the new .agents/scripts/cloud-setup.sh, which
  `finish` writes once the merge has rendered it.
- After the merge, `finish` deletes each converted old file the merge left (one the old template never rendered),
  points .agents/loop.yml's `cloud.setup_script` at the moved script when it named an old setup name (#302), lists
  the issue forms' converted components and categories, and prints the project's files and carried sections that
  still name an old path, a dropped key or an old setting line (prose, hooks, tests), which it doesn't rewrite.

Only the project's own content moves. What a file holds is compared with the template's text of the release the
project last updated to (copier's `VERSION_FROM`, else the answers' `_commit`), which this renders with copier itself
from the template's git history and the project's answers, whatever that release's layout: a section or a setting
equal to the template's gives way to the new template's, so an untouched seed becomes the new seed. Where that render
fails (a template without its history), everything in the old files counts as the project's, and it says so.

It stops before writing anything, naming the file and the reason, when a value can't be converted (a malformed
setting line, a key no pack release knows, a list of hosts the pack no longer has) or when an old file and its new
destination both hold the project's own content. Other files the project put under docs/agents/ itself stay. Once the old
files are gone it does nothing. Run with copier's own Python (PyYAML and Jinja2), from the project root.

Usage: _yaml_layout.py convert|finish <template root>

(Not `before` and `after`: copier 9.17 reads a migration command holding either word as its legacy form.)
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

OLD = Path("docs/agents")
GATEKEEPER_MD, LOOP_MD, TRACKER_MD, STANDARDS_MD = (
    OLD / name for name in ("gatekeeper.md", "loop.md", "issue-tracker.md", "coding-standards.md")
)
POLICY, LOOP_YML, LOOP_NEW, STANDARDS = (
    Path(".gatekeeper.yml"), Path(".agents/loop.yml"), Path(".agents/loop.md"), Path("docs/coding-standards.md"),
)
# the old cloud setup script's names, newer first: before .claude/claude-cloud-setup.sh the pack read
# .claude/cloud-setup.sh, a name the template never rendered but projects wrote themselves
OLD_SETUPS = (Path(".claude/claude-cloud-setup.sh"), Path(".claude/cloud-setup.sh"))
OLD_SETUP, NEW_SETUP = OLD_SETUPS[0], Path(".agents/scripts/cloud-setup.sh")
# what `convert` leaves for `finish`: the merged cloud setup script, and what it converted (HANDOFF)
STASH = Path(".copier-yaml-layout")
HANDOFF = STASH / "converted.json"
FORMS = Path(".github/ISSUE_TEMPLATE")
# the loop's four kinds, first in a form's category dropdown (the pack's issue_forms.py, the template's forms)
KINDS = ["kind:bug", "kind:enhancement", "kind:chore", "kind:documentation"]
DEFAULT_LEDGER = "docs/ledger.md"
# the closing note `finish` prints after a converted policy; the README's update paragraph says the same sentence
CLOSING = (
    f"read the converted {Path('.gatekeeper.yml')} before merging this update: until the update's PR merges, the"
    " pack's default policy, not the converted file, decides how that PR merges."
)

# Where each old file's content now lives, for a policy glob that names one (risk.paths, say).
MOVED = {
    str(GATEKEEPER_MD): [str(POLICY)],
    str(TRACKER_MD): [str(POLICY)],
    str(LOOP_MD): [str(LOOP_NEW), str(LOOP_YML)],
    str(STANDARDS_MD): [str(STANDARDS)],
    **{str(old): [str(NEW_SETUP)] for old in OLD_SETUPS},
}
GLOB_KEYS = ("paths", "critical_paths", "merge_paths", "build_inputs", "non_product", "whole_suite", "append_paths")

# .gatekeeper.yml's sections (the gatekeeper skill's policy.md); `carry_over_main` is gone
SECTIONS = (
    "checks", "loop", "tracker", "mutate", "spec", "practice", "risk", "verifier", "levels", "incubating", "plan",
    "signoff", "issue_lint", "bot", "land", "select", "timeouts", "breakglass", "adapters",
)  # fmt: skip
LOOP_KEYS = (
    "cap", "required", "local_ci_env", "forge_remote", "short_seconds", "pre_land", "head_proof", "pack_staleness",
    "stalled_after_hours", "rerun_pusher", "session_field_id",
)  # fmt: skip
# `loop.` keys that are checks now (#4039), by their `checks.` name
TO_CHECKS = {"gate": "gate", "gate_steps": "steps", "machine_exit": "machine_exit", "required_checks": "required"}
# keys the pack removed, with why, each dropped and named
GONE = {
    ("loop", "ci"): "the pack has no CI switch: a project without CI is merged on its local-ci record (#242)",
    ("loop", "batch_queue"): "land merges every landable PR as one batch",
    ("loop", "approvers"): "an approval is the label itself, from whoever GitHub let add it",
    ("loop", "owner"): "an approval is the label itself, from whoever GitHub let add it",
    ("loop", "delegate"): "an approval is the label itself, from whoever GitHub let add it",
    ("loop", "delegate_spec"): "an approval is the label itself, from whoever GitHub let add it",
    ("loop", "gate_exclude_hosts"): "a host says itself what it runs (placement: manual, or the orchestration capability)",
    ("land", "gate_on"): "land runs no gate",
    ("land", "cloud_gate_timeout_seconds"): "land runs no gate",
    ("land", "host_gate"): "land runs no gate",
}
LEVEL_VALUES = {"spec": ("policy", "approval"), "merge": ("gates", "go", "approval")}
WHERE_NEEDS = {"cloud": ["env:loop-work"], "host": ["net:forge-direct"], "both": []}
# checks: keys in the order the pack's policy.md lists them
CHECKS_ORDER = ("gate", "steps", "machine_exit", "required", "affected", "report", "cost", "acceptance", "gate_base", "wall_clock_variable")
TRACKER_KEYS = ("components", "categories", "labels", "renames", "board")
# docs/agents/loop.md's `## Loop settings` keys, which the old pack read in place of the setting lines
LOOP_SETTINGS = (
    "affected_tests", "test_report", "gate", "gate_base", "gate_cost", "wall_clock_variable", "acceptance",
    "cloud_worker", "placement", "lead_autocompact", "tools", "verifier_session", "orchestration_backend",
)  # fmt: skip
BACKENDS = ("native", "omnigent", "herdr-link")
# the loop rule loop.md opened with before AGENTS.md held it (_loop_docs.py): template text, whichever release wrote it
OLD_RULE = re.compile(
    r"Every change that lands as a PR runs the `engineering-loop` skill, unless your personal instructions say "
    r"`Engineering loop: off` and `docs/agents/gatekeeper\.md` sets `(?:opt_out: true|required: false)` under `loop`\. "
    r"Its project facts are in `docs/agents/`\.\s+The `engineering-loop` skill reads this file at every step but the gate\."
)


class Stop(Exception):
    """A value that can't be converted, or two files that both hold the project's content: nothing is written."""


def say(line: str) -> None:
    print(f"  → {line}")


# ---- reading -----------------------------------------------------------------------------------------------------


def read(path: Path) -> str | None:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n") if path.is_file() else None


def normal(text: str | None) -> str | None:
    """`text` as compared: no trailing blanks, one blank line at most between lines, none at either end."""
    if text is None:
        return None
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)$")


def sections(text: str) -> list[tuple[str | None, str]]:
    """`text` split at its `## ` headings outside fenced code: the preamble (None) and each heading with its body."""
    found: list[tuple[str | None, list[str]]] = [(None, [])]
    fence = None
    for line in text.split("\n"):
        mark = FENCE.match(line)
        if fence is not None:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not mark[2].strip():
                fence = None
        elif mark:
            fence = mark[1]
        elif line.startswith("## "):
            found.append((line.rstrip(), []))
            continue
        found[-1][1].append(line)
    return [(heading, "\n".join(body)) for heading, body in found]


def join(parts: list[tuple[str | None, str]]) -> str:
    return "\n".join((f"{heading}\n{body}" if heading else body) for heading, body in parts)


def block(text: str, heading: str, file: Path, notes: list[str]) -> tuple[str | None, str]:
    """The first ```yaml block under `## <heading>` and `text` without that block; (None, text) without the heading, or
    under a heading with only prose, which holds no settings: a note says so and its prose moves as any other."""
    parts = sections(text)
    for index, (name, body) in enumerate(parts):
        if name == f"## {heading}":
            found = re.search(r"^```yaml[ \t]*\n(.*?)^```[ \t]*$", body, re.DOTALL | re.MULTILINE)
            if not found:
                notes.append(f"{file}'s ## {heading} holds prose and no ```yaml block: no settings from it, its prose moves to {LOOP_NEW}")
                return None, text
            prose = body[: found.start()] + body[found.end() :]
            return found[1], join(parts[:index] + [(name, prose)] + parts[index + 1 :])
    return None, text


def load(text: str, where: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise Stop(f"{where} is not YAML: {error}") from None


# ---- comments ---------------------------------------------------------------------------------------------------

# A path into a YAML file: each key, each list item's index, or ("=", value) for an item that is one scalar (a glob,
# whose index moves when a moved file's path is added beside it).
Key = tuple[Any, ...]
KEY_LINE = re.compile(r"""("[^"]*"|'[^']*'|[^\s#"'\[\]{},][^#]*?)[ \t]*:(?=[ \t]|$)""")
BLOCK_SCALAR = re.compile(r"[|>][-+0-9]*$")


def split_comment(line: str) -> tuple[str, str | None]:
    """A YAML line's code and its comment (`#` at the start or after a blank, outside quotes), else None. A quoted
    string holds its escaped quotes: `\\"` in double quotes, `''` in single ones."""
    quote = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote == '"' and char == "\\":
            index += 1  # the escaped character
        elif quote == "'" and char == "'" and line[index + 1 : index + 2] == "'":
            index += 1  # '' is one quote
        elif quote:
            quote = None if char == quote else quote
        elif char in "\"'" and (index == 0 or line[index - 1] in " \t-:[{,"):
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index].rstrip(), line[index:].rstrip()
        index += 1
    return line.rstrip(), None


def scalar(text: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        return text


def line_paths(text: str) -> list[Key | None]:
    """Each line's path in a block-style YAML text: a key line's keys, a list item's; None for a blank line, a comment
    and a line inside a value."""
    return [path for path, _ in walk(text)]


def walk(text: str) -> list[tuple[Key | None, bool]]:
    """Each line's path (line_paths), and whether the line is a block scalar's text (after a key ending in `|` or `>`,
    each line more indented than that key, blank lines included), where a `#` starts no comment."""
    # each open node: its column, its segment, whether it is a list item, and how many items it holds
    stack: list[list[Any]] = []
    root = [-1, None, False, 0]
    out: list[tuple[Key | None, bool]] = []
    inside: int | None = None  # the column of a key whose block scalar the next deeper lines are
    for line in text.split("\n"):
        if inside is not None and (not line.strip() or len(line) - len(line.lstrip(" ")) > inside):
            out.append((None, True))
            continue
        inside = None
        code = split_comment(line)[0]
        if not code.strip():
            out.append((None, False))
            continue
        column = len(code) - len(code.lstrip(" "))
        rest, path = code.strip(), None
        while rest:
            if rest == "-" or rest.startswith("- "):
                while stack and (stack[-1][0] > column or (stack[-1][0] == column and stack[-1][2])):
                    stack.pop()
                parent = stack[-1] if stack else root
                after = rest[1:]
                item = after.strip()
                value = None if not item or KEY_LINE.match(item) or item.startswith("- ") else scalar(item)
                segment: Any = ("=", value) if isinstance(value, (str, int, float, bool)) else parent[3]
                parent[3] += 1
                stack.append([column, segment, True, 0])
                path = tuple(node[1] for node in stack)
                column += 1 + len(after) - len(after.lstrip())
                rest = item
                continue
            key = KEY_LINE.match(rest)
            if key:
                while stack and stack[-1][0] >= column:
                    stack.pop()
                stack.append([column, scalar(key[1]) if key[1][0] in "\"'" else key[1], False, 0])
                path = tuple(node[1] for node in stack)
                if BLOCK_SCALAR.match(rest[key.end() :].strip()):
                    inside = column
            break
        out.append((path, False))
    return out


def comments_of(text: str) -> list[tuple[Key | None, bool, str]]:
    """Each comment of a YAML text: the path it belongs to (a full-line comment's next key or item, an inline one's own
    line; None after the last), whether it is inline, and its text."""
    found: list[tuple[Key | None, bool, str]] = []
    waiting: list[str] = []
    for line, (path, scalar_text) in zip(text.split("\n"), walk(text)):
        if scalar_text:
            continue
        code, comment = split_comment(line)
        if not code.strip():
            if comment:
                waiting.append(comment)
            continue
        if path is None:
            continue
        found.extend((path, False, above) for above in waiting)
        waiting = []
        if comment:
            found.append((path, True, comment))
    found.extend((None, False, below) for below in waiting)
    return found


def renamed(path: Key | None) -> Key | None:
    """Where the conversion puts the value at an old policy path; None for a key the pack dropped."""
    if path is None:
        return None
    head, key, rest = path[0], path[1] if len(path) > 1 else None, path[2:]
    if head == "carry_over_main" or (head, key) in GONE:
        return None
    if head == "loop" and key in TO_CHECKS:
        path = ("checks", TO_CHECKS[key], *rest)
    elif head == "loop" and key == "opt_out":
        path = ("loop", "required", *rest)
    elif head == "land" and key == "where":
        path = ("land", "needs")
    # a glob naming a moved file: the comment goes with its first new path
    return tuple(("=", MOVED[s[1]][0]) if isinstance(s, tuple) and s[1] in MOVED else s for s in path)


def dotted(path: Key) -> str:
    return "".join(f"[{s}]" if isinstance(s, int) else "" if isinstance(s, tuple) else f".{s}" for s in path).lstrip(".")


def placed(text: str, comments: list[tuple[Key | None, Key | None, bool, str]]) -> tuple[str, list[tuple[Key | None, str]]]:
    """`text` with each comment at its new path (above its line, or at its end), and the comments with nowhere to go:
    each (old path, new path, inline, text). A comment `text` already holds is left out."""
    lines = text.split("\n")
    first: dict[Key, int] = {}
    for index, path in enumerate(line_paths(text)):
        if path is not None:
            first.setdefault(path, index)
    above: dict[int, list[str]] = {}
    ends: dict[int, str] = {}
    left: list[tuple[Key | None, str]] = []
    held = {split_comment(line)[1] for line, (_, scalar_text) in zip(lines, walk(text)) if not scalar_text} - {None}
    for old, new, inline, comment in comments:
        if comment in held:
            continue
        at = first.get(new) if new is not None else None
        if at is None:
            left.append((old, comment))
        elif inline and at not in ends and split_comment(lines[at])[1] is None:
            ends[at] = comment
        else:
            above.setdefault(at, []).append(comment)
    out: list[str] = []
    for index, line in enumerate(lines):
        indent = line[: len(line) - len(line.lstrip(" "))]
        out.extend(indent + comment for comment in above.get(index, []))
        out.append(f"{line}  {ends[index]}" if index in ends else line)
    return "\n".join(out), left


# ---- the template's text ---------------------------------------------------------------------------------------


class Template:
    """The new template's loop seeds as this checkout has them, rendered with the project's answers."""

    def __init__(self, root: Path, answers: dict[str, Any]) -> None:
        import jinja2  # copier's own Python has it; the module's converters need only PyYAML

        self.root = root
        self.jinja2 = jinja2
        self.env = jinja2.Environment(loader=jinja2.FunctionLoader(self.source), keep_trailing_newline=True)
        self.context = {
            "project_type": answers.get("project_type", ""),
            "language": answers.get("language") or "python",
            "include_ci": answers.get("include_ci", True),
            "merge_queue": answers.get("merge_queue", False),
            "loop": True,
        }

    def source(self, name: str) -> str | None:
        return read(self.root / name)

    def render(self, name: str) -> str | None:
        try:
            return self.env.get_template(name).render(self.context)
        except self.jinja2.TemplateError:
            return None


def last_release(root: Path, ref: str, given: dict[str, Any], scratch: Path) -> Path | None:
    """The project as the template's release `ref` renders it from the project's answers (copier's own render, as the
    update's old copy is), or None where copier can't."""
    data = scratch / "answers.yml"
    data.write_text(yaml.safe_dump({k: v for k, v in given.items() if not str(k).startswith("_")}))
    done = subprocess.run(
        [sys.executable, "-m", "copier", "copy", "--trust", "--defaults", "--skip-tasks", "--quiet", "--vcs-ref", ref,
         "--data-file", str(data), str(root), str(scratch / "project")],
        capture_output=True, text=True, check=False,
    )
    return scratch / "project" if done.returncode == 0 else None


def answers() -> dict[str, Any]:
    found = load(read(Path(".copier-answers.yml")) or "", ".copier-answers.yml")
    return found if isinstance(found, dict) else {}


def loop_on(given: dict[str, Any]) -> bool:
    return all(given.get(key, True) for key in ("include_mise", "include_agent_layer", "include_engineering_workflow")) and bool(
        given.get("loop", given.get("engineering_loop", True))
    )


# ---- converting --------------------------------------------------------------------------------------------------


def moved(globs: list[Any]) -> list[Any]:
    """`globs` with each moved file's new path beside any glob that names it, the exact old path replaced; a new path
    another glob of the list already covers is not added (fnmatch, as the gatekeeper matches them: `*` crosses `/`)."""
    others = [glob for glob in globs if isinstance(glob, str) and glob not in MOVED]
    out: list[Any] = []
    for glob in globs:
        if not isinstance(glob, str):
            out.append(glob)
            continue
        hits = [old for old in MOVED if fnmatch.fnmatchcase(old, glob)]
        if glob not in MOVED:
            out.append(glob)
        for old in hits:
            out.extend(new for new in MOVED[old] if glob == old or not any(fnmatch.fnmatchcase(new, g) for g in others))
    return list(dict.fromkeys(out))


def with_moves(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: (moved(v) if k in GLOB_KEYS and isinstance(v, list) else with_moves(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [with_moves(item) for item in node]
    return node


def policy(data: Any, file: Path, notes: list[str]) -> dict[str, Any]:
    """The old policy block's settings at the keys .gatekeeper.yml has."""
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise Stop(f"{file}'s policy block is not a map of sections")
    out: dict[str, Any] = {}
    for name, section in data.items():
        if name == "carry_over_main":
            notes.append(f"{file}'s `carry_over_main` is gone from the pack: dropped")
            continue
        if name not in SECTIONS:
            raise Stop(f"{file}'s policy has a section `{name}` no pack release reads: remove or rename it, then update")
        if not isinstance(section, dict) or name in ("practice", "mutate", "verifier", "timeouts", "breakglass", "adapters", "incubating", "plan", "signoff", "spec", "risk", "bot", "select", "issue_lint", "tracker"):
            out[name] = section
            continue
        kept: dict[str, Any] = {}
        for key, value in section.items():
            if (name, key) in GONE:
                notes.append(f"{file}'s `{name}.{key}` is gone from the pack ({GONE[(name, key)]}): dropped")
            elif name == "loop" and key in TO_CHECKS:
                out.setdefault("checks", {})[TO_CHECKS[key]] = value
                notes.append(f"{file}'s `loop.{key}` → .gatekeeper.yml `checks.{TO_CHECKS[key]}`")
            elif name == "loop" and key == "opt_out":
                if not isinstance(value, bool):
                    raise Stop(f"{file}'s `loop.opt_out` is {value!r}, not true or false")
                if "required" in section and section["required"] is value:
                    raise Stop(f"{file} sets both `loop.opt_out` and `loop.required`, which disagree")
                kept["required"] = not value
                notes.append(f"{file}'s `loop.opt_out: {str(value).lower()}` → `loop.required: {str(not value).lower()}`")
            elif name == "checks" and key not in CHECKS_ORDER:
                raise Stop(f"{file}'s policy has a key `checks.{key}` no pack release reads: remove or rename it, then update")
            elif name == "loop" and key not in LOOP_KEYS:
                raise Stop(f"{file}'s policy has a key `loop.{key}` no pack release reads: remove or rename it, then update")
            elif name == "land" and key == "where":
                if value not in WHERE_NEEDS:
                    raise Stop(f"{file}'s `land.where: {value}` is not cloud, host or both")
                needs = list(dict.fromkeys([*(kept.get("needs") or []), *(section.get("needs") or []), *WHERE_NEEDS[value]]))
                if needs:
                    kept["needs"] = needs
                notes.append(f"{file}'s `land.where: {value}` → `land.needs: {needs}`")
            elif name == "levels":
                kept[key] = level(value, f"levels.{key}", file, notes)
            elif name == "land" and key == "needs" and isinstance(value, list):
                # beside `where`, in either order: the needs it gave stay
                kept["needs"] = list(dict.fromkeys([*value, *(kept.get("needs") or [])]))
            else:
                kept[key] = value
        if name == "land" and "where" in section and "needs" in section and "needs" not in kept:
            kept["needs"] = section["needs"]
        if kept or name not in ("loop",):
            out[name] = {**out.get(name, {}), **kept} if isinstance(out.get(name), dict) else kept
    return out


def level(value: Any, where: str, file: Path, notes: list[str]) -> Any:
    if not isinstance(value, dict):
        return value
    out = dict(value)
    for key, allowed in LEVEL_VALUES.items():
        if key not in out:
            continue
        if out[key] == "owner":
            out[key] = "approval"
            notes.append(f"{file}'s `{where}.{key}: owner` → `approval`")
        elif out[key] not in allowed:
            raise Stop(f"{file}'s `{where}.{key}: {out[key]}` is none of {', '.join(allowed)}")
    return out


# each setting line the old pack read (its LOOP_LINES): the line's pattern, as that pack matched it
LINES = {
    "affected_tests": re.compile(r"^Affected tests:[ \t]*(.+?)[ \t]*$", re.MULTILINE),
    "test_report": re.compile(r"^Test report:[ \t]*`?(.+?)`?[ \t]*$", re.MULTILINE),
    "gate": re.compile(r"^Gate:[ \t]*`?full`?[ \t]*$", re.MULTILINE),
    "gate_base": re.compile(r"^Gate base:[ \t]*`?([^\s`]+).*$", re.MULTILINE),
    "gate_cost": re.compile(r"^Gate cost:.*$", re.MULTILINE),
    "wall_clock_variable": re.compile(r"^Wall-clock variable:[ \t]*`?([A-Za-z_]\w*).*$", re.MULTILINE),
    "acceptance.tests": re.compile(r"^Acceptance tests:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE),
    "acceptance.budget": re.compile(r"^\W*Acceptance budget:\s*(.*?)\W*$", re.MULTILINE),
    "cloud_worker": re.compile(r"^Cloud worker:[ \t]*(.*?)[ \t]*$", re.MULTILINE),
    "placement": re.compile(r"^Placement:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE),
    "verifier_hosts": re.compile(r"^Verifier hosts:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE),
    "lead_autocompact": re.compile(r"^Lead autocompact:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE),
    "tools.worker": re.compile(r"^Worker tools:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE),
    "tools.verifier": re.compile(r"^Verifier tools:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE),
    "verifier_session": re.compile(r"^Verifier session:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE),
    "orchestration_backend": re.compile(r"^Orchestration backend:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE),
    "cloud_setup_script": re.compile(r"^Cloud setup script:[ \t]*`?([^`\s]+)`?.*$", re.MULTILINE),
}
GATE_COST = re.compile(
    r"^Gate cost:[ \t]*`?(?P<cores>\d+(?:\.\d+)?) cores?,[ \t]*(?P<gb>\d+(?:\.\d+)?) GB"
    r"(?:,[ \t]*reserve (?P<reserve>\d+(?:\.\d+)?) GB)?`?[ \t]*$"
)


def number(text: str) -> int | float:
    value = float(text)
    return int(value) if value.is_integer() else value


def loop_lines(text: str, file: Path) -> tuple[dict[str, Any], str]:
    """loop.md's setting lines as `## Loop settings` keys, and `text` without them (each line the old pack read)."""
    values: dict[str, Any] = {}
    for key, pattern in LINES.items():
        found = pattern.search(text)
        if not found:
            continue
        text = text[: found.start()] + text[found.end() :].removeprefix("\n")
        raw = found[1] if pattern.groups else "full"
        if key == "affected_tests":
            values[key] = raw.strip("`").strip()
        elif key == "gate_cost":
            cost = GATE_COST.match(found[0].rstrip())
            if not cost or not float(cost["cores"]) or not float(cost["gb"]):
                raise Stop(f"{file}'s {found[0].strip()!r} is not `Gate cost: <cores> cores, <GB> GB` (optional `, reserve <GB> GB`)")
            values[key] = {"cores": number(cost["cores"]), "gb": number(cost["gb"])} | (
                {"reserve_gb": number(cost["reserve"])} if cost["reserve"] else {}
            )
        elif key == "acceptance.tests":
            values.setdefault("acceptance", {})["tests"] = raw.strip("`").strip()
        elif key == "acceptance.budget":
            budget = re.fullmatch(r"(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)", raw.strip("` "))
            if not budget:
                raise Stop(f"{file}'s `Acceptance budget: {raw}` is not `<spec minutes>, <nightly minutes>`")
            values.setdefault("acceptance", {})["budget"] = {"spec": number(budget[1]), "nightly": number(budget[2])}
        elif key == "cloud_worker":
            if re.match(r"none\b", raw, re.IGNORECASE):
                values[key] = "none"
            else:
                agent, *clauses = [c.strip() for c in raw.split(",")]
                pairs = [c.split(None, 1) for c in clauses]
                if not agent or any(len(p) != 2 or p[0] not in ("gate", "env") for p in pairs):
                    raise Stop(
                        f"{file}'s {found[0].strip()!r} is not `Cloud worker: <agent>[, gate <task>][, env <environment>]`"
                        " or `Cloud worker: none`"
                    )
                said = dict(pairs)
                values[key] = {k: v for k, v in {"agent": agent, "gate": said.get("gate"), "env": said.get("env")}.items() if v}
        elif key in ("placement", "verifier_hosts"):
            if key == "verifier_hosts" or raw.lower().startswith("hosts:"):
                raise Stop(
                    f"{file}'s {found[0].strip()!r} names hosts, which the pack no longer reads (kzarzycki/agent-skills#4040):"
                    " a host declares what it offers, the repo what a step needs (.gatekeeper.yml land.needs); replace the"
                    " line with `Placement: auto`, then update"
                )
            values["placement"] = {"ci": "CI", "same machine": "same machine", "auto": "auto"}.get(raw.lower(), raw)
        elif key.startswith("tools."):
            values.setdefault("tools", {})[key.split(".")[1]] = "full" if raw == "full" else [t.strip() for t in raw.split(",") if t.strip()]
        else:
            values[key] = raw
    return values, text


def loop_block(text: str, file: Path) -> tuple[dict[str, Any], str]:
    """loop.md's `## Loop settings` block and `text` without that section."""
    parts = sections(text)
    for index, (name, body) in enumerate(parts):
        if name == "## Loop settings":
            found = re.search(r"^```yaml[ \t]*\n(.*?)^```[ \t]*$", body, re.DOTALL | re.MULTILINE)
            data = load(found[1], f"{file}'s ## Loop settings") if found else None
            if not isinstance(data, dict):
                raise Stop(f"{file}'s ## Loop settings holds no map of settings")
            for key in data:
                if key not in LOOP_SETTINGS:
                    raise Stop(f"{file}'s ## Loop settings has a key `{key}` no pack release reads")
            return data, join(parts[:index] + parts[index + 1 :])
    return {}, text


def operational(values: dict[str, Any], file: Path, notes: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The loop settings split into .gatekeeper.yml's `checks:` and .agents/loop.yml."""
    checks: dict[str, Any] = {}
    ops: dict[str, Any] = {}
    full = values.get("gate") == "full"
    if "gate" in values and not full:
        raise Stop(f"{file}'s `gate: {values['gate']}` is not `full`")
    for key, target in (("affected_tests", "affected"), ("test_report", "report"), ("gate_base", "gate_base"), ("gate_cost", "cost"), ("wall_clock_variable", "wall_clock_variable"), ("acceptance", "acceptance")):
        if key in values and not (key == "affected_tests" and full):
            checks[target] = values[key]
    if full and "affected_tests" in values:
        notes.append(f"{file}'s `Gate: full` keeps every gate on the full check: `checks.affected` left out (its command, {values['affected_tests']!r}, is a comment in .gatekeeper.yml)")
        checks["#affected"] = values["affected_tests"]
    cloud = values.get("cloud_worker")
    if cloud == "none":
        ops["cloud"] = {"worker": "none"}
    elif isinstance(cloud, dict):
        ops["cloud"] = {{"agent": "worker"}.get(k, k): v for k, v in cloud.items() if k in ("agent", "gate", "env") and v}
        if not ops["cloud"]:
            del ops["cloud"]
    if "cloud_setup_script" in values:
        # a line naming an old setup name points at the moved script
        script = values["cloud_setup_script"]
        ops.setdefault("cloud", {})["setup_script"] = str(NEW_SETUP) if script in map(str, OLD_SETUPS) else script
    if "placement" in values:
        if values["placement"] not in ("same machine", "CI", "auto"):
            raise Stop(f"{file}'s placement {values['placement']!r} is not `same machine`, `CI` or `auto`")
        ops["placement"] = values["placement"]
    agents: dict[str, Any] = {}
    if "lead_autocompact" in values:
        agents.setdefault("lead", {})["autocompact"] = values["lead_autocompact"]
    for role, tools in (values.get("tools") or {}).items():
        agents.setdefault(role, {})["tools"] = tools if isinstance(tools, str) else ", ".join(tools)
    if "verifier_session" in values:
        agents.setdefault("verifier", {})["session"] = values["verifier_session"]
    if agents:
        ops["agents"] = agents
    if "orchestration_backend" in values:
        if values["orchestration_backend"] not in BACKENDS:
            raise Stop(f"{file}'s orchestration backend {values['orchestration_backend']!r} is none of {', '.join(BACKENDS)}")
        ops["backend"] = values["orchestration_backend"]
    return checks, ops


PATH_LIKE = re.compile(r"[\w.~-]*(?:/[\w.~-]+)+|[\w~-][\w.~-]*\.[A-Za-z]\w*")


def ledger(loop: str, prompts: tuple[str | None, ...], notes: list[str]) -> str | None:
    """The ledger file loop.md's `## Ledger` names, where it is one file and not the pack's default; else None, with a
    note when the project wrote the section but named no file, or several."""
    body = dict(sections(loop)).get("## Ledger")
    if body is None or normal(body) in {normal(dict(sections(p)).get("## Ledger")) for p in prompts if p is not None}:
        return None
    named = list(dict.fromkeys(token for token in re.findall(r"`([^`\s]+)`", body) if PATH_LIKE.fullmatch(token)))
    if len(named) == 1:
        return None if named[0] == DEFAULT_LEDGER else named[0]
    which = "no file" if not named else "several files (" + ", ".join(named) + ")"
    notes.append(
        f"{LOOP_MD}'s ## Ledger names {which}: `ledger.path` is left unset in {LOOP_YML}, so the pack reads"
        f" {DEFAULT_LEDGER}; set it there if the ledger is elsewhere"
    )
    return None


class Converted:
    """One set of old files (the project's, or the template's at its last release) as the new layout holds them.
    `prompts` are the template's loop.md texts (its last release's, the new seed's), whose `## Ledger` prompt names
    no ledger of the project's."""

    def __init__(
        self, gatekeeper: str | None, loop: str | None, tracker: str | None, notes: list[str], prompts: tuple[str | None, ...] = ()
    ) -> None:
        self.notes = notes
        self.prose: list[tuple[Path, str]] = []
        # each comment of the old policy block: its path there, its path in .gatekeeper.yml, whether inline, its text
        self.comments: list[tuple[Key | None, Key | None, bool, str]] = []
        held = None
        if gatekeeper is not None:
            held, rest = block(gatekeeper, "Policy", GATEKEEPER_MD, notes)
            self.prose.append((GATEKEEPER_MD, rest))
        loop_text = loop
        if loop is not None:
            old, loop_text = block(loop, "Settings", LOOP_MD, notes)
            if old is not None and held is not None:
                raise Stop(f"{LOOP_MD} still has a ## Settings policy block beside {GATEKEEPER_MD}'s ## Policy: keep one, then update")
            if old is not None:
                held = old
        if held is not None:
            self.comments = [(path, renamed(path), inline, text) for path, inline, text in comments_of(held)]
        self.policy = with_moves(policy(load(held, f"{GATEKEEPER_MD if gatekeeper else LOOP_MD}'s policy block") if held else None, GATEKEEPER_MD if gatekeeper else LOOP_MD, notes))
        self.ops: dict[str, Any] = {}
        if loop_text is not None:
            settings, loop_text = loop_block(loop_text, LOOP_MD)
            lines, loop_text = loop_lines(loop_text, LOOP_MD)
            for key in settings:
                if key in lines or (key == "tools" and "tools" in lines):
                    raise Stop(f"{LOOP_MD} sets `{key}` twice: in its ## Loop settings block and as a line")
            checks, self.ops = operational({**lines, **settings}, LOOP_MD, notes)
            path = ledger(loop, prompts, notes)
            if path is not None:
                self.ops["ledger"] = {"path": path}
            if checks:
                merged = {**checks, **self.policy.get("checks", {})}
                self.policy["checks"] = {k: merged[k] for k in sorted(merged, key=lambda k: CHECKS_ORDER.index(k.lstrip("#")))}
            self.prose.insert(0, (LOOP_MD, loop_text))
        if tracker is not None:
            held, rest = block(tracker, "Settings", TRACKER_MD, notes)
            data = load(held, f"{TRACKER_MD}'s ## Settings block") if held else None
            if held is not None and not isinstance(data, dict):
                raise Stop(f"{TRACKER_MD}'s ## Settings block is not a map")
            for key in data or {}:
                if key not in TRACKER_KEYS:
                    raise Stop(f"{TRACKER_MD}'s ## Settings has a key `{key}` no pack release reads")
            if data:
                self.policy["tracker"] = {k: v for k, v in data.items() if v is not None} or None
            self.prose.append((TRACKER_MD, rest))


# ---- writing -----------------------------------------------------------------------------------------------------


class Dumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> Any:
        return super().increase_indent(flow, False)


def dump(data: dict[str, Any]) -> str:
    return yaml.dump(data, Dumper=Dumper, sort_keys=False, default_flow_style=False, width=1000, allow_unicode=True)


def top_blocks(text: str) -> list[tuple[str | None, str]]:
    """A YAML file's text cut at each top-level key: (key, its lines up to the next line at column 0), the comments and
    blank lines between blocks each a (None, text) block."""
    out: list[tuple[str | None, list[str]]] = []
    for row in text.splitlines(keepends=True):
        key = re.match(r"([A-Za-z_][\w-]*):", row)
        if key:
            out.append((key[1], [row]))
        elif out and out[-1][0] is not None and (row.startswith((" ", "\t")) or not row.strip()):
            out[-1][1].append(row)
        elif out and out[-1][0] is None:
            out[-1][1].append(row)
        else:
            out.append((None, [row]))
    blocks = [(key, "".join(rows)) for key, rows in out]
    # a keyed block's trailing blank lines belong between blocks
    fixed: list[tuple[str | None, str]] = []
    for key, body in blocks:
        stripped = body.rstrip("\n") + "\n" if key else body
        fixed.append((key, stripped))
        if key and body != stripped:
            fixed.append((None, body[len(stripped) :]))
    return fixed


def gatekeeper_text(project: Converted, baseline: Converted | None, seed: str) -> str:
    """The new .gatekeeper.yml: the seed, where each section the project's old files set as the template did keeps the
    seed's text, and any other section holds the project's values."""
    values = {k: v for k, v in project.policy.items()}
    checks = dict(values.get("checks") or {})
    commented = checks.pop("#affected", None)
    if "checks" in values:
        values["checks"] = checks
    base = None if baseline is None else {k: v for k, v in baseline.policy.items()}
    if base and isinstance(base.get("checks"), dict):
        base["checks"] = {k: v for k, v in base["checks"].items() if k != "#affected"}
    seeded = load(seed, "the template's .gatekeeper.yml") or {}
    out: list[str] = []
    done: set[str] = set()
    for key, text in top_blocks(seed):
        if key is None:
            out.append(text)
            continue
        done.add(key)
        if key not in values:
            if base is not None and key in base:
                continue  # the project removed a section the template set
            if key == "checks" and commented is not None:
                out.append(dump({"checks": {k: v for k, v in (seeded.get("checks") or {}).items() if k != "affected"}}))
                continue
            out.append(text)
        elif (base is not None and key in base and values[key] == base[key]) or values[key] == seeded.get(key):
            out.append(text)
        else:
            out.append(dump({key: values[key]}))
    extra = [key for key in values if key not in done]
    if extra:
        out.append("\n# Converted from docs/agents/ (#252): the project's own settings the seed doesn't set.\n")
        out.extend(dump({key: values[key]}) for key in extra)
    if commented is not None:
        out.append(f"\n# docs/agents/loop.md had `Gate: full`: uncomment to narrow the gate again\n#  affected: {commented}\n")
    # the project's comments, each beside its key: the template's own stay with the seed's text
    template = {text for *_, text in baseline.comments} if baseline is not None else set()
    text, left = placed("".join(out), [c for c in project.comments if c[3] not in template])
    if left:
        text += "\n# Comments from the old policy block on keys the pack dropped, kept as written:\n" + "".join(
            f"# {dotted(path)}: {comment.lstrip('#').strip()}\n" if path else f"{comment}\n" for path, comment in left
        )
    return text


# where each old file's carried prose goes in .agents/loop.md: its preamble (None: the seed's preamble), and the
# headings that are renamed
PREAMBLES = {LOOP_MD: None, GATEKEEPER_MD: "## Policy notes", TRACKER_MD: "## Tracker notes"}
HEADINGS = {
    LOOP_MD: {"## Settings": "## Policy notes"}, GATEKEEPER_MD: {"## Policy": "## Policy notes"},
    TRACKER_MD: {"## Settings": "## Tracker notes"},
}


def untitled(body: str) -> str:
    """A preamble without its leading blank lines and its `# ` title."""
    lines = body.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and lines[0].startswith("# "):
        lines.pop(0)
    return "\n".join(lines)


def loop_md_text(project: Converted, baseline: Converted | None, seed: str) -> tuple[str | None, list[str]]:
    """The new .agents/loop.md: the seed, where each section of the old files' prose that differs from the template's
    replaces the seed's same-named section or is added at the end, and each preamble's own lines (not a line of the old
    release's preambles or the new seed's) join the seed's preamble or the section PREAMBLES names; None when nothing
    differs. Also the carried headings, the seed's preamble as ``."""
    old = {file: dict(sections(text)) for file, text in (baseline.prose if baseline else [])}
    parts = sections(seed)
    headings = [heading for heading, _ in parts]
    template = {
        line.strip() for text in [parts[0][1], *(found.get(None) or "" for found in old.values())] for line in text.split("\n")
    }
    carried: dict[str | None, list[str]] = {}
    for file, text in project.prose:
        for heading, body in sections(text):
            if heading is None:
                body = untitled(body)
                if OLD_RULE.fullmatch(normal(body) or "") or OLD_RULE.fullmatch((normal(body) or "").split("\nReplace each prompt")[0]):
                    continue
                own = normal("\n".join(line for line in body.split("\n") if not line.strip() or line.strip() not in template))
                if own:
                    carried.setdefault(PREAMBLES[file], []).append(own)
                continue
            if not normal(body):
                continue
            seed_body = old.get(file, {}).get(heading)
            if seed_body is not None and normal(seed_body) == normal(body):
                continue
            name = HEADINGS.get(file, {}).get(heading, heading)
            if seed_body is not None and name not in headings:
                # a section the new seed lacks: only the paragraphs the project wrote, not the old template's
                known = {normal(p) for p in re.split(r"\n\s*\n", seed_body)}
                body = "\n\n".join(p.strip("\n") for p in re.split(r"\n\s*\n", body) if normal(p) and normal(p) not in known)
            if body.strip():
                carried.setdefault(name, []).append(body.strip("\n"))
    if not carried:
        return None, []
    for heading, bodies in carried.items():
        body = "\n\n".join(bodies)
        if heading is None:
            parts[0] = (None, parts[0][1].rstrip("\n") + "\n\n" + body + "\n\n")
        elif heading in headings:
            parts[headings.index(heading)] = (heading, "\n" + body + "\n\n")
        else:
            parts.append((heading, "\n" + body + "\n\n"))
            headings.append(heading)
    text = join(parts)
    return re.sub(r"\n{3,}", "\n\n", text).rstrip("\n") + "\n", [heading or "" for heading in carried]


def merged_setup(project: str, base: str | None, new: str, source: Path = OLD_SETUP) -> str:
    """The project's edits to the old cloud setup script on the new one: a three-way merge from the template's last
    release (else the project's file whole)."""
    if base is None:
        return project
    with tempfile.TemporaryDirectory() as scratch:
        mine, old, theirs = (Path(scratch) / name for name in ("mine", "old", "theirs"))
        mine.write_text(project)
        old.write_text(base)
        theirs.write_text(new)
        done = subprocess.run(["git", "merge-file", "-p", str(mine), str(old), str(theirs)], capture_output=True, check=False)
        if done.returncode:
            raise Stop(f"{source}'s edits conflict with the template's new {NEW_SETUP}: move them there by hand, delete {source}, then update")
        return done.stdout.decode("utf-8")


def convert(root: Path) -> None:
    given = answers()
    old_files = [path for path in (GATEKEEPER_MD, LOOP_MD, TRACKER_MD, STANDARDS_MD) if path.is_file()]
    if not (old_files and loop_on(given)) and not any(path.is_file() for path in OLD_SETUPS):
        return
    ref = os.environ.get("VERSION_FROM") or given.get("_commit")
    scratch = Path(tempfile.mkdtemp(prefix="yaml-layout-"))
    try:
        last = last_release(root, str(ref), given, scratch) if ref else None
        if last is None:
            say(f"the template's release {ref} could not be rendered here: every line of docs/agents/ counts as the project's")
        convert_with(root, given, old_files, last)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def convert_with(root: Path, given: dict[str, Any], old_files: list[Path], last: Path | None) -> None:
    """`convert`'s work, `last` the project as its last release rendered it (None: unknown)."""
    new = Template(root, given)
    writes: dict[Path, str] = {}
    notes: list[str] = []
    # what `finish` needs after the merge (HANDOFF)
    handoff: dict[str, Any] = {"converted": [], "carried": [], "tracker": None}

    def held(path: Path, seed_name: str) -> bool:
        """Whether `path` exists holding more than the template's seed."""
        text = read(path)
        return text is not None and normal(text) != normal(new.render(seed_name))

    if old_files and loop_on(given):
        handoff["converted"] = [str(path) for path in old_files]
        prompts = (read(last / LOOP_MD) if last else None, new.render("templates/_loop/loop.md.jinja"))
        project = Converted(read(GATEKEEPER_MD), read(LOOP_MD), read(TRACKER_MD), notes, prompts)
        baseline = None
        if last is not None:
            try:
                baseline = Converted(read(last / GATEKEEPER_MD), read(last / LOOP_MD), read(last / TRACKER_MD), [])
            except Stop:
                baseline = None
        template = {text for *_, text in baseline.comments} if baseline is not None else set()
        own_policy = baseline is None or project.policy != baseline.policy or any(c[3] not in template for c in project.comments)
        if (GATEKEEPER_MD.is_file() or LOOP_MD.is_file() or TRACKER_MD.is_file()) and own_policy:
            if held(POLICY, "templates/_loop/gatekeeper.yml.jinja"):
                raise Stop(f"{POLICY} and the policy in {OLD} both hold the project's own settings: merge them into {POLICY}, delete the old ones, then update")
            writes[POLICY] = gatekeeper_text(project, baseline, new.render("templates/_loop/gatekeeper.yml.jinja") or "")
            tracker = (load(writes[POLICY], str(POLICY)) or {}).get("tracker")
            if isinstance(tracker, dict):
                handoff["tracker"] = {key: list(tracker.get(key) or []) for key in ("components", "categories")}
        if project.ops:
            if held(LOOP_YML, "templates/_loop/loop.yml.jinja"):
                raise Stop(f"{LOOP_YML} and {LOOP_MD}'s settings both hold the project's own values: merge them into {LOOP_YML}, then update")
            writes[LOOP_YML] = (new.render("templates/_loop/loop.yml.jinja") or "") + "\n# Converted from docs/agents/loop.md (#252):\n" + dump(project.ops)
        prose, handoff["carried"] = loop_md_text(project, baseline, new.render("templates/_loop/loop.md.jinja") or "")
        if prose is not None:
            if held(LOOP_NEW, "templates/_loop/loop.md.jinja"):
                raise Stop(f"{LOOP_NEW} and {OLD}'s prose both hold the project's own text: merge them into {LOOP_NEW}, then update")
            writes[LOOP_NEW] = prose
        standards = read(STANDARDS_MD)
        seed = read(last / STANDARDS_MD) if last else None
        if standards is not None and (seed is None or normal(standards) != normal(seed)):
            if held(STANDARDS, "templates/_loop/coding-standards.md.jinja"):
                raise Stop(f"{STANDARDS} and {STANDARDS_MD} both hold the project's own facts: merge them into {STANDARDS}, then update")
            writes[STANDARDS] = read(STANDARDS_MD) or ""
    setup = source = None
    # each old setup name holding the project's edits: the older name has no template text, so all of it is the project's
    edited = {path: read(path) or "" for path in OLD_SETUPS if path.is_file()}
    handoff["converted"] += [str(path) for path in edited]
    bases = {path: read(last / path) if last else None for path in edited}
    edited = {path: text for path, text in edited.items() if bases[path] is None or text != bases[path]}
    if len(edited) > 1:
        raise Stop(f"{' and '.join(map(str, edited))} both hold the project's own edits: keep one of them, delete the other, then update")
    for source, mine in edited.items():
        if held(NEW_SETUP, "templates/_base/_claude_cloud_setup.sh"):
            raise Stop(f"{NEW_SETUP} and {source} both hold the project's own edits: merge them into {NEW_SETUP}, delete {source}, then update")
        setup = merged_setup(mine, bases[source], new.render("templates/_base/_claude_cloud_setup.sh") or "", source)
    # every check passed: write
    for path, text in writes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    for path in writes:
        what = {POLICY: "the policy and tracker settings", LOOP_YML: "the loop settings", LOOP_NEW: "the prose", STANDARDS: "the domain facts"}[path]
        say(f"{what} of {OLD}/ → {path}")
    for note in notes:
        say(note)
    if writes or setup is not None or handoff["converted"]:
        STASH.mkdir(exist_ok=True)
        handoff["policy"] = POLICY in writes
        HANDOFF.write_text(json.dumps(handoff))
    if setup is not None:
        (STASH / "cloud-setup.sh").write_text(setup)
        say(f"the project's edits to {source} → {NEW_SETUP}")


def forms(components: list[str], categories: list[str]) -> list[Path]:
    """Rewrite the `options:` lists of the issue forms' `id: component` and `id: category` dropdowns to the converted
    tracker's, with the template's and the pack's rule: components as `area:` labels, sorted; the loop's four kinds,
    then the extra categories as `kind:` labels, sorted. The forms that changed."""
    wanted = {
        "component": sorted({"area:" + str(name).removeprefix("area:") for name in components}),
        "category": KINDS + sorted({"kind:" + str(name).removeprefix("kind:") for name in categories} - set(KINDS)),
    }
    changed = []
    for form in sorted(FORMS.glob("*.yml")) if FORMS.is_dir() else []:
        lines = (read(form) or "").split("\n")
        out: list[str] = []
        field = None
        body: str | None = None  # the indent of the top-level `body:` list's items, once known
        in_body = False
        index = 0
        while index < len(lines):
            line = lines[index]
            out.append(line)
            index += 1
            if re.match(r"body:\s*$", line):
                in_body = True
                continue
            item = re.match(r"(\s*)- ", line)
            if item and in_body and body is None:
                body = item[1]
            if item and item[1] == body:
                field = None  # a new body item: a `- ` inside one (a description's bullets) is not
            found = re.match(r"\s*(?:- )?id:\s*(\S+)\s*$", line)
            if found:
                field = found[1]
            option = re.match(r"(\s*)options:\s*$", line)
            if not (option and field in wanted and wanted[field]):
                continue
            indent = None
            while index < len(lines) and (item := re.match(r"(\s*)- ", lines[index])) and len(item[1]) > len(option[1]):
                indent = item[1]
                index += 1
            out.extend(f"{indent or option[1] + '  '}- {name}" for name in wanted[field])
        text = "\n".join(out)
        if text != read(form):
            form.write_text(text)
            changed.append(form)
    return changed


# the free text `finish` lists, which the migration doesn't rewrite: the old files' paths, and the keys the pack
# dropped and the setting lines the old pack read
OLD_PATHS = re.compile(
    "|".join(re.escape(str(path)) for path in (GATEKEEPER_MD, LOOP_MD, TRACKER_MD, STANDARDS_MD, *OLD_SETUPS))
)
GONE_KEYS = "|".join(sorted({key for _, key in GONE} | {"opt_out", "carry_over_main"}))
DROPPED = re.compile(
    rf"(?<![\w.-])(?:loop|land)\.({GONE_KEYS})\b|(?:^[ \t]*(?:[-*][ \t]+)?|`)({GONE_KEYS}):(?:\s|`)"
    r"|(?<![\w-])(Affected tests|Test report|Gate base|Gate cost|Gate|Wall-clock variable|Acceptance tests"
    r"|Acceptance budget|Cloud worker|Cloud setup script|Placement|Verifier hosts|Lead autocompact|Worker tools"
    r"|Verifier tools|Verifier session|Orchestration backend):",
    re.MULTILINE,
)


# the comment lines the conversion itself writes, which name an old file to say where a value came from
OWN_MARKS = re.compile(r"(?m)^# (?:Converted from docs/agents/.*\(#252\)|docs/agents/loop\.md had `Gate: full`).*$")


def stale(carried: list[str]) -> list[str]:
    """Each project file that still names an old path (the old files themselves and vendored skills left out), and
    each carried section of .agents/loop.md that names a dropped key or an old setting line, with what it names."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True, text=True, check=False
    ).stdout.split("\0")
    found = []
    for name in sorted(set(listed) - {""}):
        path = Path(name)
        if path.parts[:1] == (STASH.name,) or path.parts[:2] in ((".agents", "skills"), (".claude", "skills")) or str(path) in MOVED:
            continue
        try:
            text = path.read_text() if path.is_file() else ""
        except (UnicodeDecodeError, OSError):
            continue
        names = list(dict.fromkeys(OLD_PATHS.findall(OWN_MARKS.sub("", text))))
        if names:
            found.append(f"{path}: {', '.join(names)}")
    for heading, body in sections(read(LOOP_NEW) or ""):
        if (heading or "") not in carried:
            continue
        names = list(dict.fromkeys(f"`{dotted or key}`" if dotted or key else f"{line}:" for dotted, key, line in DROPPED.findall(body)))
        if names:
            found.append(f"{LOOP_NEW} {heading or '(its preamble)'}: {', '.join(names)}")
    return found


def repoint_setup() -> None:
    """.agents/loop.yml's `cloud.setup_script`, when it names an old setup name, set to the moved script (#302): the
    pack reads that key, so a cloud session would start without its setup. Only that value changes, comments kept;
    where the line can't be told apart, it names the key for the owner instead."""
    text = read(LOOP_YML)
    if text is None or not NEW_SETUP.is_file():
        return
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return
    cloud = data.get("cloud") if isinstance(data, dict) else None
    script = cloud.get("setup_script") if isinstance(cloud, dict) else None
    if script not in map(str, OLD_SETUPS):
        return
    line = re.compile(rf"""^([ \t]+setup_script[ \t]*:[ \t]*)(["']?){re.escape(script)}\2(?=[ \t]*(?:#|$))""", re.MULTILINE)
    new = line.sub(lambda found: f"{found[1]}{found[2]}{NEW_SETUP}{found[2]}", text)
    expected = {**data, "cloud": {**cloud, "setup_script": str(NEW_SETUP)}}
    try:
        rewritten = yaml.safe_load(new) == expected
    except yaml.YAMLError:
        rewritten = False
    if not rewritten:
        say(f"{LOOP_YML}'s cloud.setup_script names {script}, which moved: set it to {NEW_SETUP}")
        return
    LOOP_YML.write_text(new)
    say(f"{LOOP_YML}: cloud.setup_script {script} → {NEW_SETUP}")


def finish() -> None:
    if not STASH.is_dir():
        return
    handoff = json.loads(read(HANDOFF) or "{}")
    if (STASH / "cloud-setup.sh").is_file():
        # the merge rendered it executable; only its text is the project's
        NEW_SETUP.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(STASH / "cloud-setup.sh", NEW_SETUP)
    repoint_setup()
    # a converted file the merge left (one the old template never rendered) would read as a second source
    for name in handoff.get("converted", []):
        if Path(name).is_file():
            Path(name).unlink()
            say(f"{name}: converted, so deleted")
    if OLD.is_dir() and not any(OLD.iterdir()):
        OLD.rmdir()
    if handoff.get("tracker"):
        for form in forms(handoff["tracker"]["components"], handoff["tracker"]["categories"]):
            say(f"{form}: its component and category dropdowns list the converted tracker's")
    found = stale(handoff.get("carried", []))
    if found:
        say("these still name an old path, a dropped key or an old setting line, which the update doesn't rewrite:")
        for line in found:
            print(f"      {line}")
    if handoff.get("policy"):
        say(CLOSING)
    shutil.rmtree(STASH)


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("convert", "finish"):
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    try:
        convert(Path(argv[2])) if argv[1] == "convert" else finish()
    except Stop as stop:
        print(f"_yaml_layout.py: {stop}. Nothing was changed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
