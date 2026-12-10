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
  names its new path too.
- The prose of loop.md, issue-tracker.md and gatekeeper.md goes to .agents/loop.md, docs/agents/coding-standards.md to
  docs/coding-standards.md, and the project's edits to .claude/claude-cloud-setup.sh are merged into the new
  .agents/scripts/cloud-setup.sh, which `finish` writes once the merge has rendered it.

Only the project's own content moves. What a file holds is compared with the template's text of the release the
project last updated to (copier's `VERSION_FROM`, else the answers' `_commit`), which this renders with copier itself
from the template's git history and the project's answers, whatever that release's layout: a section or a setting
equal to the template's gives way to the new template's, so an untouched seed becomes the new seed. Where that render
fails (a template without its history), everything in the old files counts as the project's, and it says so.

It stops before writing anything, naming the file and the reason, when a value can't be converted (a malformed
setting line, a key no pack release knows, a list of hosts the pack no longer has) or when an old file and its new
destination both hold the project's own content. Files the project put under docs/agents/ itself stay. Once the old
files are gone it does nothing. Run with copier's own Python (PyYAML and Jinja2), from the project root.

Usage: _yaml_layout.py convert|finish <template root>

(Not `before` and `after`: copier 9.17 reads a migration command holding either word as its legacy form.)
"""

from __future__ import annotations

import fnmatch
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
OLD_SETUP, NEW_SETUP = Path(".claude/claude-cloud-setup.sh"), Path(".agents/scripts/cloud-setup.sh")
# what `convert` leaves for `finish`: the merged cloud setup script, and a marker that the policy was converted
STASH = Path(".copier-yaml-layout")

# Where each old file's content now lives, for a policy glob that names one (risk.paths, say).
MOVED = {
    str(GATEKEEPER_MD): [str(POLICY)],
    str(TRACKER_MD): [str(POLICY)],
    str(LOOP_MD): [str(LOOP_NEW), str(LOOP_YML)],
    str(STANDARDS_MD): [str(STANDARDS)],
    str(OLD_SETUP): [str(NEW_SETUP)],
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


def block(text: str, heading: str, file: Path) -> tuple[str | None, str]:
    """The first ```yaml block under `## <heading>` and `text` without that section; (None, text) without the heading."""
    parts = sections(text)
    for index, (name, body) in enumerate(parts):
        if name == f"## {heading}":
            found = re.search(r"^```yaml[ \t]*\n(.*?)^```[ \t]*$", body, re.DOTALL | re.MULTILINE)
            if not found:
                raise Stop(f"{file} has a ## {heading} heading but no ```yaml block under it")
            prose = body[: found.start()] + body[found.end() :]
            return found[1], join(parts[:index] + [(name, prose)] + parts[index + 1 :])
    return None, text


def load(text: str, where: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise Stop(f"{where} is not YAML: {error}") from None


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
    """`globs` with each moved file's new path beside any glob that names it, the exact old path replaced."""
    out: list[Any] = []
    for glob in globs:
        if not isinstance(glob, str):
            out.append(glob)
            continue
        hits = [old for old in MOVED if fnmatch.fnmatchcase(old, glob)]
        if glob not in MOVED:
            out.append(glob)
        for old in hits:
            out.extend(MOVED[old])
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


class Converted:
    """One set of old files (the project's, or the template's at its last release) as the new layout holds them."""

    def __init__(self, gatekeeper: str | None, loop: str | None, tracker: str | None, notes: list[str]) -> None:
        self.notes = notes
        self.prose: list[tuple[Path, str]] = []
        self.comments: list[str] = []
        held = None
        if gatekeeper is not None:
            held, rest = block(gatekeeper, "Policy", GATEKEEPER_MD)
            self.prose.append((GATEKEEPER_MD, rest))
            if held is not None:
                self.comments = [l.strip() for l in held.splitlines() if l.strip().startswith("#")]
        loop_text = loop
        if loop is not None:
            old, loop_text = block(loop, "Settings", LOOP_MD)
            if old is not None and held is not None:
                raise Stop(f"{LOOP_MD} still has a ## Settings policy block beside {GATEKEEPER_MD}'s ## Policy: keep one, then update")
            if old is not None:
                held = old
                self.comments = [l.strip() for l in old.splitlines() if l.strip().startswith("#")]
        self.policy = with_moves(policy(load(held, f"{GATEKEEPER_MD if gatekeeper else LOOP_MD}'s policy block") if held else None, GATEKEEPER_MD if gatekeeper else LOOP_MD, notes))
        self.ops: dict[str, Any] = {}
        if loop_text is not None:
            settings, loop_text = loop_block(loop_text, LOOP_MD)
            lines, loop_text = loop_lines(loop_text, LOOP_MD)
            for key in settings:
                if key in lines or (key == "tools" and "tools" in lines):
                    raise Stop(f"{LOOP_MD} sets `{key}` twice: in its ## Loop settings block and as a line")
            checks, self.ops = operational({**lines, **settings}, LOOP_MD, notes)
            if checks:
                merged = {**checks, **self.policy.get("checks", {})}
                self.policy["checks"] = {k: merged[k] for k in sorted(merged, key=lambda k: CHECKS_ORDER.index(k.lstrip("#")))}
            self.prose.insert(0, (LOOP_MD, loop_text))
        if tracker is not None:
            held, rest = block(tracker, "Settings", TRACKER_MD)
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
    own = [c for c in project.comments if baseline is None or c not in baseline.comments]
    if own:
        out.append("\n# Comments from the old policy block, kept as written:\n" + "".join(f"{c}\n" for c in own))
    return "".join(out)


def loop_md_text(project: Converted, baseline: Converted | None, seed: str) -> str | None:
    """The new .agents/loop.md: the seed, where each section of the old files' prose that differs from the template's
    replaces the seed's same-named section or is added at the end; None when nothing differs."""
    names = {GATEKEEPER_MD: {"## Policy": "## Policy notes"}, TRACKER_MD: {"## Settings": "## Tracker notes"}}
    old = {file: dict(sections(text)) for file, text in (baseline.prose if baseline else [])}
    carried: list[tuple[str, str]] = []
    for file, text in project.prose:
        for heading, body in sections(text):
            body_text = body
            if heading is None:
                lines = body.split("\n")
                while lines and not lines[0].strip():
                    lines.pop(0)
                if lines and lines[0].startswith("# "):
                    lines.pop(0)
                body_text = "\n".join(lines)
                if OLD_RULE.fullmatch(normal(body_text) or "") or OLD_RULE.fullmatch((normal(body_text) or "").split("\nReplace each prompt")[0]):
                    continue
            if not normal(body_text):
                continue
            seed_body = old.get(file, {}).get(heading)
            if heading is None and seed_body is not None:
                seed_lines = [l for l in seed_body.split("\n")]
                while seed_lines and not seed_lines[0].strip():
                    seed_lines.pop(0)
                if seed_lines and seed_lines[0].startswith("# "):
                    seed_lines.pop(0)
                seed_body = "\n".join(seed_lines)
            if seed_body is not None and normal(seed_body) == normal(body_text):
                continue
            name = names.get(file, {}).get(heading or f"## From {file}", heading or f"## From {file}")
            if seed_body is not None and name not in [h for h, _ in sections(seed)]:
                # a section the new seed lacks: only the paragraphs the project wrote, not the old template's
                known = {normal(p) for p in re.split(r"\n\s*\n", seed_body)}
                body_text = "\n\n".join(p.strip("\n") for p in re.split(r"\n\s*\n", body_text) if normal(p) and normal(p) not in known)
            carried.append((name, "\n" + body_text.strip("\n") + "\n"))
    if not carried:
        return None
    parts = sections(seed)
    headings = [heading for heading, _ in parts]
    for heading, body in carried:
        if heading in headings:
            parts[headings.index(heading)] = (heading, body + "\n")
        else:
            parts.append((heading, body + "\n"))
            headings.append(heading)
    text = join(parts)
    return re.sub(r"\n{3,}", "\n\n", text).rstrip("\n") + "\n"


def merged_setup(project: str, base: str | None, new: str) -> str:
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
            raise Stop(f"{OLD_SETUP}'s edits conflict with the template's new {NEW_SETUP}: move them there by hand, delete {OLD_SETUP}, then update")
        return done.stdout.decode("utf-8")


def convert(root: Path) -> None:
    given = answers()
    old_files = [path for path in (GATEKEEPER_MD, LOOP_MD, TRACKER_MD, STANDARDS_MD) if path.is_file()]
    if not (old_files and loop_on(given)) and not OLD_SETUP.is_file():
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

    def held(path: Path, seed_name: str) -> bool:
        """Whether `path` exists holding more than the template's seed."""
        text = read(path)
        return text is not None and normal(text) != normal(new.render(seed_name))

    if old_files and loop_on(given):
        project = Converted(read(GATEKEEPER_MD), read(LOOP_MD), read(TRACKER_MD), notes)
        baseline = None
        if last is not None:
            try:
                baseline = Converted(read(last / GATEKEEPER_MD), read(last / LOOP_MD), read(last / TRACKER_MD), [])
            except Stop:
                baseline = None
        own_policy = baseline is None or project.policy != baseline.policy or any(c not in baseline.comments for c in project.comments)
        if (GATEKEEPER_MD.is_file() or LOOP_MD.is_file() or TRACKER_MD.is_file()) and own_policy:
            if held(POLICY, "templates/_loop/gatekeeper.yml.jinja"):
                raise Stop(f"{POLICY} and the policy in {OLD} both hold the project's own settings: merge them into {POLICY}, delete the old ones, then update")
            writes[POLICY] = gatekeeper_text(project, baseline, new.render("templates/_loop/gatekeeper.yml.jinja") or "")
        if project.ops:
            if held(LOOP_YML, "templates/_loop/loop.yml.jinja"):
                raise Stop(f"{LOOP_YML} and {LOOP_MD}'s settings both hold the project's own values: merge them into {LOOP_YML}, then update")
            writes[LOOP_YML] = (new.render("templates/_loop/loop.yml.jinja") or "") + "\n# Converted from docs/agents/loop.md (#252):\n" + dump(project.ops)
        prose = loop_md_text(project, baseline, new.render("templates/_loop/loop.md.jinja") or "")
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
    setup = None
    if OLD_SETUP.is_file():
        mine = read(OLD_SETUP) or ""
        base = read(last / OLD_SETUP) if last else None
        if base is None or mine != base:
            if held(NEW_SETUP, "templates/_base/_claude_cloud_setup.sh"):
                raise Stop(f"{NEW_SETUP} and {OLD_SETUP} both hold the project's own edits: merge them into {NEW_SETUP}, delete {OLD_SETUP}, then update")
            setup = merged_setup(mine, base, new.render("templates/_base/_claude_cloud_setup.sh") or "")
    # every check passed: write
    for path, text in writes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    for path in writes:
        source = {POLICY: "the policy and tracker settings", LOOP_YML: "the loop settings", LOOP_NEW: "the prose", STANDARDS: "the domain facts"}[path]
        say(f"{source} of {OLD}/ → {path}")
    for note in notes:
        say(note)
    if writes or setup is not None:
        STASH.mkdir(exist_ok=True)
    if setup is not None:
        (STASH / "cloud-setup.sh").write_text(setup)
        say(f"the project's edits to {OLD_SETUP} → {NEW_SETUP}")
    if POLICY in writes:
        (STASH / "policy").write_text("")


def finish() -> None:
    if not STASH.is_dir():
        return
    if (STASH / "cloud-setup.sh").is_file():
        # the merge rendered it executable; only its text is the project's
        NEW_SETUP.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(STASH / "cloud-setup.sh", NEW_SETUP)
    if (STASH / "policy").is_file():
        say(
            f"read the converted {POLICY} before merging this update: its PR is judged against a base with no {POLICY},"
            " so under the pack's default policy"
        )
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
